import { useCallback, useEffect, useRef, useState } from "react";
import Veil from "./Veil.jsx";
import Face from "./Face.jsx";
import Horus from "./Horus.jsx";
import { BiometricPanel, captureFaceFrames, captureVoice, useDoubleClap } from "./Biometrics.jsx";
import { api, local, isDesktop, getToken, setToken, getEngine, setEngine, isNetworkError } from "./api.js";

// Desktop shell only: does a message look like a PC action (open an
// app, type, click, shutdown, screenshot, ...)? Port of the Python
// heuristic — those go to the local service (local NVIDIA LLM), since
// the cloud backend does not do PC actions. Everything else goes to
// the cloud chat as normal.
const PC_PATTERNS = [
  /\b(open|launch|start|run)\s+(file\s+explorer|explorer|notepad|calculator|paint|word|excel|powerpoint|chrome|edge|firefox|spotify|vlc|settings|control\s+panel|task\s+manager|cmd|command\s+prompt|terminal|powershell|the\s+(file|folder|app|application|program))\b/i,
  /\b(open|close)\s+(a\s+|the\s+)?(file|folder|app|application|program|window)\b/i,
  /\b(shutdown|restart|reboot|sleep|hibernate|log\s+off|lock\s+(the\s+|my\s+)?(pc|computer|screen))\b/i,
  /\b(take\s+a\s+screenshot|screenshot)\b/i,
  /\b(volume\s+(up|down)|mute|unmute|brightness\s+(up|down))\b/i,
  /\b(type|click|press|move\s+the\s+mouse|scroll)\b/i,
  /\b(delete|create|rename|move|copy)\s+(a\s+|the\s+)?(file|folder)\b/i,
  /[A-Za-z]:\\[^\s]+|\.exe\b|\.txt\b/i,
];
function looksLikePcCommand(text) {
  const t = (text || "").toLowerCase();
  return PC_PATTERNS.some((p) => p.test(t));
}

const PERM_LABELS = {
  microphone: "Microphone",
  web_search: "Web search",
  save_memory: "Save memories",
  delete_memory: "Delete / forget memories",
  clear_chat: "Clear chat history",
  screenshot: "Read screenshots",
  face_login: "Face login",
};

// Talk-back speaks in a masculine English voice — the same kind of fluent
// narrator voice as the study-lesson audios. The browser supplies the
// voices, so pick the best masculine English one available and fall back
// to any English voice that doesn't read female.
const MALE_VOICE_HINTS = ["male", "david", "daniel", "james", "guy", "brian", "alex", "fred", "george", "mark", "aaron", "oliver", "samuel"];
const FEMALE_VOICE_HINTS = ["female", "samantha", "victoria", "karen", "moira", "tessa", "zira", "aria", "susan", "jenny", "sonia", "fiona", "kate", "serena", "linda"];

// ElevenLabs talk-back: when the server has a voice key, Aries speaks
// with a real narrator voice (Adam by default) instead of the phone's
// built-in voices. The chosen ElevenLabs voice_id is saved per device
// in localStorage, like the browser-voice pick.
let elevenConfigured = false;
let savedElevenVoiceId = null;
try { savedElevenVoiceId = window.localStorage.getItem("ariesElevenVoice") || null; } catch { /* ignore */ }

function setSavedElevenVoiceId(id) {
  savedElevenVoiceId = id || null;
  try {
    if (id) window.localStorage.setItem("ariesElevenVoice", id);
    else window.localStorage.removeItem("ariesElevenVoice");
  } catch { /* ignore */ }
}

let elevenAudio = null;
let elevenGen = 0;
let browserGen = 0;
function stopAllSpeech() {
  try { window.speechSynthesis.cancel(); } catch { /* ignore */ }
  elevenGen++;
  browserGen++;
  if (elevenAudio) {
    try { elevenAudio.pause(); } catch { /* ignore */ }
    elevenAudio = null;
  }
}

// Split a reply into speakable chunks (sentences, merged so none is
// tiny). The voice starts on the first chunk instead of waiting for
// the whole reply to be synthesised, which is what made talk-back
// feel slow.
function splitSentences(text) {
  const parts = (text || "")
    .split(/(?<=[.!?])\s+|\n+/)
    .map((s) => s.trim())
    .filter(Boolean);
  const chunks = [];
  let buf = "";
  for (const p of parts) {
    if (buf && buf.length + p.length + 1 > 220) {
      chunks.push(buf);
      buf = p;
    } else {
      buf = buf ? buf + " " + p : p;
    }
  }
  if (buf) chunks.push(buf);
  return chunks.length ? chunks : [text];
}

// Returns "spoke" (talked), "unavailable" (not configured or the
// request failed — the caller falls back to the device's voices), or
// "blocked" (the browser refused to play sound until the user taps
// something — the device fallback would fail the same way, so the
// caller reports it instead of silently falling back and going quiet).
// Speaks chunk by chunk, fetching the next chunk while the current one
// plays, so the first sentence is heard quickly and the rest follow
// without a gap. A failed chunk is skipped, not fatal.
async function speakEleven(text, onErr) {
  if (!elevenConfigured) return "unavailable";
  const chunks = splitSentences(text);
  stopAllSpeech();
  const gen = elevenGen;
  let spokeAny = false;
  let pending = api.tts(chunks[0], savedElevenVoiceId);
  for (let i = 0; i < chunks.length; i++) {
    if (gen !== elevenGen) return spokeAny ? "spoke" : "unavailable";
    let blob;
    try {
      blob = await pending;
    } catch {
      if (!spokeAny) return "unavailable";
      pending = i + 1 < chunks.length ? api.tts(chunks[i + 1], savedElevenVoiceId) : null;
      continue;
    }
    if (gen !== elevenGen) return spokeAny ? "spoke" : "unavailable";
    pending = i + 1 < chunks.length ? api.tts(chunks[i + 1], savedElevenVoiceId) : null;
    const url = URL.createObjectURL(blob);
    const a = new Audio(url);
    elevenAudio = a;
    const ended = new Promise((resolve) => {
      a.onended = () => {
        URL.revokeObjectURL(url);
        if (elevenAudio === a) elevenAudio = null;
        resolve();
      };
      a.onerror = () => {
        URL.revokeObjectURL(url);
        resolve();
      };
    });
    try {
      await a.play();
    } catch (e) {
      URL.revokeObjectURL(url);
      // Autoplay policy: sound is blocked until the user has
      // interacted with the page. Say so plainly instead of going
      // quiet — the device-voice fallback would be blocked too.
      if (e?.name === "NotAllowedError" && !spokeAny) {
        onErr?.("Aries couldn't talk — the browser blocks sound until you tap something on the page. Tap anywhere, then ask again.");
        return "blocked";
      }
      return spokeAny ? "spoke" : "unavailable";
    }
    spokeAny = true;
    await ended;
  }
  return spokeAny ? "spoke" : "unavailable";
}

let cachedVoices = [];
function loadVoices() {
  try {
    cachedVoices = window.speechSynthesis.getVoices() || [];
  } catch { /* ignore */ }
}
if ("speechSynthesis" in window) {
  loadVoices();
  window.speechSynthesis.onvoiceschanged = loadVoices;
}

// The voice the user picked in Settings → Voice, stored per device
// (voices differ by device, so this lives in localStorage, not the server).
let savedVoiceName = null;
try { savedVoiceName = window.localStorage.getItem("ariesVoice") || null; } catch { /* ignore */ }

function setSavedVoiceName(name) {
  savedVoiceName = name || null;
  try {
    if (name) window.localStorage.setItem("ariesVoice", name);
    else window.localStorage.removeItem("ariesVoice");
  } catch { /* ignore */ }
}

function pickVoice() {
  let vs = cachedVoices;
  if (!vs.length) {
    try { vs = window.speechSynthesis.getVoices() || []; } catch { vs = []; }
  }
  // The user's own pick wins when that voice exists on this device.
  if (savedVoiceName) {
    const chosen = vs.find((v) => v.name === savedVoiceName);
    if (chosen) return chosen;
  }
  const isEnglish = (v) => /^en/i.test(v.lang || "");
  const lower = (v) => (v.name || "").toLowerCase();
  const male = vs.find((v) => isEnglish(v) && MALE_VOICE_HINTS.some((h) => lower(v).includes(h)));
  if (male) return male;
  return vs.find((v) => isEnglish(v) && !FEMALE_VOICE_HINTS.some((h) => lower(v).includes(h))) || null;
}

function speakBrowser(text, onErr) {
  if (!("speechSynthesis" in window)) {
    onErr?.("This browser has no built-in voices, and the narrator voice isn't set up — talk-back can't speak here.");
    return;
  }
  // Chrome drops a speak() that follows cancel() too closely, so the
  // reply would go silent with no error at all. Cancel, then speak a
  // beat later. The utterance's own error is reported, not swallowed.
  stopAllSpeech();
  const myGen = ++browserGen;
  const u = new SpeechSynthesisUtterance(text);
  const v = pickVoice();
  if (v) u.voice = v;
  u.rate = 1;
  u.pitch = 0.9;
  u.onerror = (e) => {
    if (e.error && e.error !== "canceled" && e.error !== "interrupted") {
      onErr?.("Talk-back failed in this browser.");
    }
  };
  setTimeout(() => {
    if (myGen !== browserGen) return; // superseded by a newer reply
    try { window.speechSynthesis.speak(u); } catch { /* ignore */ }
  }, 90);
}

// Talk-back: ElevenLabs narrator voice when the server has it,
// the device's built-in voices when it doesn't. onErr is called with
// a plain message when Aries can't speak at all, so the failure is
// visible instead of silent.
async function speak(text, on, onErr) {
  if (!on) return;
  const res = await speakEleven(text, onErr);
  if (res === "spoke" || res === "blocked") return;
  speakBrowser(text, onErr);
}

// Aries' replies appear as you read them — word by word, like he's
// thinking as he speaks. A short beat at a comma, a longer beat at a
// full stop. Never a whole wall of text dumped at once. Tap the reply
// to show it all instantly.
// Types the latest reply word by word. Streaming-aware: when the
// reply is still growing (a streamed chat reply), the new text only
// extends the old one, so the words already shown stay and the new
// words are typed next — instead of restarting from the top on every
// chunk, which would flicker and show almost nothing. A genuinely
// new reply restarts from the top, as before.
function useTypewriter(text, streaming) {
  const [shown, setShown] = useState("");
  const [done, setDone] = useState(true);
  const timerRef = useRef(null);
  const cancelRef = useRef(false);
  const tokensRef = useRef([]);
  const indexRef = useRef(0);
  const textRef = useRef("");

  useEffect(() => {
    if (!text) {
      cancelRef.current = true;
      clearTimeout(timerRef.current);
      tokensRef.current = [];
      indexRef.current = 0;
      textRef.current = "";
      setShown("");
      setDone(true);
      return;
    }
    const prev = textRef.current;
    textRef.current = text;
    tokensRef.current = text.match(/\S+\s*/g) || [];
    cancelRef.current = false;
    // A new reply restarts from the top; a streaming reply only grows.
    if (!prev || !text.startsWith(prev)) {
      indexRef.current = 0;
      setShown("");
    }
    setDone(false);
    const step = () => {
      if (cancelRef.current) return;
      const toks = tokensRef.current;
      if (indexRef.current >= toks.length) {
        // Caught up with the text so far. If the reply is still
        // streaming, more words are coming — wait for them. If it is
        // finished, the typing is done.
        if (!streaming) setDone(true);
        return;
      }
      indexRef.current += 1;
      setShown(toks.slice(0, indexRef.current).join(""));
      if (indexRef.current >= toks.length && !streaming) { setDone(true); return; }
      const last = toks[indexRef.current - 1].trim().slice(-1);
      let delay = 55;
      if (".!?".includes(last)) delay = 320;
      else if (",;:".includes(last)) delay = 150;
      timerRef.current = setTimeout(step, delay);
    };
    timerRef.current = setTimeout(step, 150);
    return () => { cancelRef.current = true; clearTimeout(timerRef.current); };
  }, [text, streaming]);

  const finish = () => {
    cancelRef.current = true;
    clearTimeout(timerRef.current);
    setShown(text || "");
    setDone(true);
  };

  return { shown, done, finish };
}

export default function App() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [messages, setMessages] = useState([]);
  const lastAries = messages.filter((m) => m.role === "aries").slice(-1)[0];
  const typed = useTypewriter(lastAries?.content || "", !!lastAries?.streaming);
  const [input, setInput] = useState("");
  const [faceState, setFaceState] = useState("idle");
  const [status, setStatus] = useState("READY");
  const [useSearch, setUseSearch] = useState(true);
  const [showMore, setShowMore] = useState(false);
  const [horus, setHorus] = useState(false);
  const [moreTab, setMoreTab] = useState("aries");
  const [mini, setMini] = useState(false);
  const [talkBack, setTalkBack] = useState(true);
  const [wakeOn, setWakeOn] = useState(false);
  const [clapOn, setClapOn] = useState(() => localStorage.getItem("aries-clap-wake") === "1");
  const [listening, setListening] = useState(false);
  const [permPrompt, setPermPrompt] = useState(null);
  const [due, setDue] = useState([]);
  const [locked, setLocked] = useState(false);
  const [setupOpen, setSetupOpen] = useState(false);
  const [notice, setNotice] = useState("");
  // This-PC engine with no engine key: offer the one-tap switch to
  // the cloud (which already has the keys) instead of only telling
  // the user to paste one. Covers the chat reply ("No engine key on
  // this PC…") and the PC-actions notice ("PC actions need the engine
  // key…"). It clears itself once a real reply comes back.
  const keyMissing = isDesktop && getEngine() === "local" && (
    (lastAries && lastAries.content.includes("No engine key on this PC")) ||
    notice.includes("engine key")
  );
  // Accounts: nobody sees chat before signing in. user is null until
  // /api/auth/me confirms the stored token; authReady says the check
  // has run, so the login screen never flashes over a signed-in app.
  const [user, setUser] = useState(null);
  const [authReady, setAuthReady] = useState(false);
  // Desktop shell: a PC plan waiting for the user to confirm it.
  const [pcPlan, setPcPlan] = useState(null);
  // ElevenLabs voices from the server (empty until the key is set).
  const [eleven, setEleven] = useState({ configured: false, voices: [], defaultVoiceId: null, defaultVoiceName: "" });
  // Grain toggle swaps which baked grain image the veil shows.
  const [grain, setGrain] = useState("fine");
  // Burst button: each increment fires one burst from the veil's centre.
  const [burstSignal, setBurstSignal] = useState(0);
  const wakeRef = useRef(null);
  const inputRef = useRef(null);
  // Last "Hey Aries" trigger — one greeting per trigger, not one per
  // interim result. wakeOnRef mirrors the toggle for closures that
  // outlive their render (dictation resuming the wake listener).
  const lastWakeAt = useRef(0);
  const wakeOnRef = useRef(false);
  useEffect(() => { wakeOnRef.current = wakeOn; }, [wakeOn]);

  // Mini mode is the web front's body class: the visor shrinks, the
  // greeting and status fade out, and the stage moves to the bottom.
  // Pressing the face toggles it; Expand returns to full size.
  // In the desktop shell the window itself also shrinks to the
  // face-only mini window (and back), via the shell's IPC.
  useEffect(() => {
    document.body.classList.toggle("mini", mini);
    document.body.classList.toggle("desktop-mini", mini && isDesktop);
    if (isDesktop && window.ariesDesktop?.setMini) {
      window.ariesDesktop.setMini(mini).catch(() => {});
    }
    return () => document.body.classList.remove("mini");
  }, [mini]);

  const load = useCallback(async () => {
    try {
      const s = await api.state();
      setData(s);
      setMessages(s.messages || []);
      if (s.face?.enrolled && s.permissions?.face_login === "always") setLocked(true);
      if (!localStorage.getItem("aries-setup-done") && !s.profile?.name) setSetupOpen(true);
    } catch (e) {
      // 401 means the session died (logged out elsewhere, expired,
      // or the account was deleted) — back to the login screen.
      if (e.status === 401) {
        setToken(null);
        setUser(null);
        setData(null);
      } else {
        setError(e.message);
      }
    }
  }, []);

  // Sign-in check first: no token, or a dead token, means the login
  // screen. Only a confirmed account loads chat, voices and reminders.
  useEffect(() => {
    if (!getToken()) { setAuthReady(true); return; }
    api.me()
      .then((r) => {
        setUser(r.user);
        setAuthReady(true);
        load();
      })
      .catch((e) => {
        // 401 means the token is dead — back to login. Anything else
        // (server down, network) keeps the token and shows the error
        // screen instead, so a blip doesn't sign the user out.
        if (e.status === 401) setToken(null);
        else if (isDesktop && getEngine() === "local" && isNetworkError(e)) {
          // The local service on this PC isn't answering — fall back
          // to the cloud instead of stranding the user on an error
          // screen. The note survives the reload via sessionStorage
          // and is shown once after sign-in (see the effect below).
          try { sessionStorage.setItem("ariesEngineNote", "The local service on this PC wasn't reachable, so Aries switched to the cloud for now. Your chats on this PC stay on this PC."); } catch { /* ignore */ }
          setEngine("cloud");
          window.location.reload();
          return;
        } else setError(e.message);
        setAuthReady(true);
      });
  }, [load]);

  useEffect(() => {
    if (!user) return;
    // One-off note from an engine fallback (see the bootstrap above).
    try {
      const note = sessionStorage.getItem("ariesEngineNote");
      if (note) {
        sessionStorage.removeItem("ariesEngineNote");
        setNotice(note);
      }
    } catch { /* ignore */ }
    // ElevenLabs voices: success means the server has a voice key.
    // 503 means it doesn't — talk-back stays on the device's voices.
    api.voices()
      .then((v) => {
        elevenConfigured = true;
        setEleven({
          configured: true,
          voices: v.voices || [],
          defaultVoiceId: v.default_voice_id || null,
          defaultVoiceName: v.default_voice_name || "Adam",
        });
      })
      .catch(() => { elevenConfigured = false; });
    const t = setInterval(async () => {
      try {
        const d = await api.dueTasks();
        if (d.length) setDue(d);
      } catch { /* ignore */ }
    }, 30000);
    return () => clearInterval(t);
  }, [user]);

  async function handleLogout() {
    try { await api.logout(); } catch { /* token dies locally either way */ }
    stopAllSpeech();
    setToken(null);
    setUser(null);
    setData(null);
    setMessages([]);
    setShowMore(false);
    setLocked(false);
  }

  function askPermission(capability, why) {
    return new Promise((resolve) => {
      setPermPrompt({ capability, why, resolve });
    });
  }
  function answerPerm(choice) {
    const p = permPrompt;
    if (!p) return;
    setPermPrompt(null);
    if (choice === "deny") return p.resolve(false);
    if (choice === "always") {
      api.savePermission(p.capability, "always").catch(() => {});
      load();
    }
    p.resolve(true);
  }

  async function send(text, opts = {}) {
    const msg = (text ?? input).trim();
    if (!msg) return;
    // Horus switch: typed or spoken, it never reaches chat/LLM and
    // changes nothing about the main Aries UI.
    if (/^(switch to horus|open horus|horus mode|god'?s eye( view)?)[.!]?$/i.test(msg)) {
      setInput("");
      setMessages((m) => [...m, { role: "user", content: msg },
        { role: "aries", content: "Horus. The eye is open — public data only." }]);
      setHorus(true);
      return;
    }
    setInput("");
    setMessages((m) => [...m, { role: "user", content: msg }]);
    // Desktop shell: PC actions go to the local service (local LLM
    // plans the steps, the user confirms, then they run). Everything
    // else goes to the cloud chat, exactly like the web.
    if (isDesktop && looksLikePcCommand(msg)) {
      setFaceState("thinking");
      setStatus("THINKING");
      let plan;
      try {
        plan = await local.localChat(msg);
      } catch (e) {
        setFaceState("error");
        setStatus("ERROR");
        setMessages((m) => [...m, { role: "aries", content: `Something went wrong: ${e.message}` }]);
        return;
      }
      if (plan.needs_key) {
        setFaceState("idle");
        setStatus("READY");
        setMessages((m) => [...m, { role: "aries", content: plan.reply }]);
        setNotice("PC actions need the engine key — add it in Settings → More → Desktop.");
        return;
      }
      if (plan.needs_pc) {
        setFaceState("idle");
        setStatus("READY");
        setMessages((m) => [...m, { role: "aries", content: plan.reply }]);
        return;
      }
      if (plan.is_pc && plan.steps?.length) {
        // Show the plan and ask — nothing runs until the user says yes.
        // Destructive plans (shutdown, restart, delete) get a second
        // ask in the dialog itself.
        setPcPlan({
          msg,
          lines: plan.lines || [],
          steps: plan.steps,
          destructive: !!plan.destructive,
          warned: false,
        });
        setFaceState("idle");
        setStatus("READY");
        return;
      }
      // The local model answered in plain words — show it like a reply.
      setFaceState("speaking");
      setStatus("SPEAKING");
      setMessages((m) => [...m, { role: "aries", content: plan.reply || "Hey." }]);
      speak(plan.reply || "Hey.", talkBack, (m) => setNotice(m));
      setTimeout(() => { setFaceState("idle"); setStatus("READY"); }, 2500);
      return;
    }
    setFaceState("thinking");
    setStatus("THINKING");
    // Stream the reply into a placeholder bubble, so the first words
    // appear as soon as the model starts answering (Hermes-style),
    // instead of waiting for the whole reply. chatOnce returns
    // { res, streamed } — streamed=true means the reply text is already
    // in the placeholder (update it in place); false means the plain
    // JSON chat answered and the reply still has to be appended.
    let gotTokens = false;
    let speaking = false;
    const appendToken = (tok) => {
      if (!tok) return;
      gotTokens = true;
      if (!speaking) {
        speaking = true;
        setFaceState("speaking");
        setStatus("SPEAKING");
      }
      setMessages((m) => {
        const copy = [...m];
        const last = copy[copy.length - 1];
        if (last && last.streaming) {
          copy[copy.length - 1] = { ...last, content: last.content + tok };
        }
        return copy;
      });
    };
    const ensurePlaceholder = () => {
      setMessages((m) => {
        const last = m[m.length - 1];
        if (last && last.streaming) return m;
        return [...m, { role: "aries", content: "", streaming: true, sources: [], download: null }];
      });
    };
    const resetPlaceholder = () => {
      setMessages((m) => {
        const copy = [...m];
        const last = copy[copy.length - 1];
        if (last && last.streaming) copy[copy.length - 1] = { ...last, content: "" };
        return copy;
      });
    };
    const chatOnce = async (useSearch, consent) => {
      ensurePlaceholder();
      gotTokens = false;
      try {
        const res = await api.chatStream(msg, useSearch, consent, appendToken);
        return { res, streamed: true };
      } catch (e) {
        if (gotTokens) {
          // The stream died part-way: keep the words that arrived and
          // let the outer catch report the failure.
          throw e;
        }
        // Nothing arrived: drop the empty placeholder and fall back to
        // the plain JSON chat, so the user still gets an answer.
        setMessages((m) => {
          const copy = [...m];
          const last = copy[copy.length - 1];
          if (last && last.streaming && !last.content) copy.pop();
          return copy;
        });
        const res = await api.chat(msg, useSearch, consent);
        return { res, streamed: false };
      }
    };
    const finishReply = (res, streamed) => {
      setFaceState(res.searched ? "idle" : "speaking");
      setStatus(res.searched ? "READY" : "SPEAKING");
      if (streamed) {
        setMessages((m) => {
          const copy = [...m];
          const last = copy[copy.length - 1];
          if (last && last.streaming) {
            copy[copy.length - 1] = {
              ...last,
              content: res.reply,
              sources: res.sources || [],
              download: res.download || null,
              streaming: false,
            };
          }
          return copy;
        });
      } else {
        setMessages((m) => [
          ...m,
          { role: "aries", content: res.reply, sources: res.sources || [], download: res.download || null },
        ]);
      }
      if (res.pending_memory && !res.pending_memory.saved) {
        setNotice(`Aries learned: "${res.pending_memory.text}" — approve it in Memory.`);
      }
      if (res.task_added) setNotice(`Task kept: ${res.task_added.title}`);
      speak(res.reply, talkBack, (m) => setNotice(m));
      setTimeout(() => {
        setFaceState("idle");
        setStatus("READY");
      }, 2500);
      load();
    };
    try {
      let { res, streamed } = await chatOnce(opts.useSearch ?? useSearch, opts.consent || {});
      if (res.needs_permission) {
        const ok = await askPermission(
          res.needs_permission,
          `Aries wants to use ${PERM_LABELS[res.needs_permission] || res.needs_permission} to answer this.`
        );
        if (ok) {
          // Retry with permission: clear the first reply and stream the
          // real answer into the same placeholder.
          resetPlaceholder();
          ({ res, streamed } = await chatOnce(opts.useSearch ?? useSearch, {
            [res.needs_permission]: true,
          }));
        } else {
          // Declined: still answer the question, just without live info.
          resetPlaceholder();
          ({ res, streamed } = await chatOnce(false, {}));
        }
      }
      finishReply(res, streamed);
    } catch (e) {
      setFaceState("error");
      setStatus("ERROR");
      setMessages((m) => {
        const copy = [...m];
        const last = copy[copy.length - 1];
        if (last && last.streaming) {
          if (last.content) {
            // Keep the words that arrived; report the failure after them.
            copy[copy.length - 1] = { ...last, streaming: false };
            return [...copy, { role: "aries", content: `Something went wrong: ${e.message}` }];
          }
          // The stream (and the JSON fallback) failed: show the error
          // in the placeholder instead of leaving an empty bubble.
          copy[copy.length - 1] = { ...last, content: `Something went wrong: ${e.message}`, streaming: false };
          return copy;
        }
        return [...m, { role: "aries", content: `Something went wrong: ${e.message}` }];
      });
    }
  }

  // PC plan confirmation (desktop shell only). Nothing runs until
  // the user confirms; a destructive plan asks a second time.
  async function confirmPcPlan() {
    const plan = pcPlan;
    if (!plan) return;
    if (plan.destructive && !plan.warned) {
      setPcPlan({ ...plan, warned: true });
      return;
    }
    setPcPlan(null);
    setFaceState("thinking");
    setStatus("THINKING");
    try {
      const res = await local.pcExecute(plan.steps);
      const text = res.done?.length
        ? `Done — ${res.done.join(" ")}`
        : "Done.";
      setMessages((m) => [...m, { role: "aries", content: text }]);
      speak(text, talkBack, (m) => setNotice(m));
    } catch (e) {
      setMessages((m) => [...m, { role: "aries", content: `Sorry — ${e.message}` }]);
    }
    setFaceState("idle");
    setStatus("READY");
  }
  function denyPcPlan() {
    setPcPlan(null);
    setMessages((m) => [...m, { role: "aries", content: "Okay — I didn't do anything." }]);
  }

  // The web wake-phrase listener. Its own function so the wake effect
  // and the dictation pause/resume can both start one. Fatal errors
  // (mic blocked, no mic) turn the toggle OFF and say so — the old
  // code swallowed them (onerror = () => {}) and restarted in a
  // silent loop. A 5-second guard stops one "Hey Aries" greeting
  // twice on the interim results.
  function startWakeRecognition() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      setNotice("Wake phrase needs speech recognition, which this browser doesn't have.");
      setWakeOn(false);
      return;
    }
    const rec = new SR();
    rec.lang = "en-US";
    rec.continuous = true;
    rec.interimResults = true;
    let fatal = false;
    rec.onresult = (e) => {
      const said = Array.from(e.results).map((r) => r[0].transcript).join(" ").toLowerCase();
      if (said.includes("hey aries")) {
        const now = Date.now();
        if (now - lastWakeAt.current < 5000) return;
        lastWakeAt.current = now;
        setMini(false);
        const greet = "Aries active. Ready to cook.";
        setMessages((m) => [...m, { role: "aries", content: greet }]);
        speak(greet, true, (m) => setNotice(m));
        setTimeout(startDictation, 900);
      }
    };
    rec.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        fatal = true;
        setNotice("Microphone is blocked, so the wake phrase can't listen. Allow the microphone for this site, then turn the wake phrase back on.");
        setWakeOn(false);
      } else if (e.error === "audio-capture") {
        fatal = true;
        setNotice("No microphone was found on this device, so the wake phrase is off.");
        setWakeOn(false);
      }
      // "no-speech" and "aborted" are routine — onend restarts below.
    };
    rec.onend = () => {
      if (!fatal && wakeRef.current === rec) {
        try { rec.start(); } catch { /* stopped */ }
      }
    };
    wakeRef.current = rec;
    try { rec.start(); } catch { /* ignore */ }
  }

  function startDictation() {
    // Desktop shell: dictation goes through the local service, whose
    // mic capture runs in a helper process — a bad audio driver can
    // never close the app. The service reports plainly when the mic
    // is unusable, and the app stays open.
    if (isDesktop) {
      if (listening) return;
      setListening(true);
      setFaceState("listening");
      setStatus("LISTENING");
      local.listen()
        .then((r) => {
          setListening(false);
          setFaceState("idle");
          setStatus("READY");
          if (r.heard && r.text) {
            setInput((v) => (v ? `${v} ${r.text}` : r.text));
            inputRef.current?.focus();
          } else {
            setNotice("Didn't catch that — try again, or type it.");
          }
        })
        .catch((e) => {
          setListening(false);
          setFaceState("idle");
          setStatus("READY");
          setNotice(`${e.message} Typing works as normal.`);
        });
      return;
    }
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      setNotice("This browser has no speech recognition. Use your keyboard's mic key instead — it dictates straight into the box.");
      return;
    }
    // Don't start a second recognition while one is already running —
    // Chrome throws and the tap silently does nothing.
    if (listening) return;
    // The wake phrase holds a recognition open; starting dictation
    // while it listens throws "recognition already started" and both
    // go silent. Pause the wake listener and resume it when dictation
    // ends (once, whether it ended cleanly or with an error, and only
    // if the wake phrase is still switched on).
    const resumeWake = wakeOn && wakeRef.current;
    if (resumeWake) {
      try { wakeRef.current.stop(); } catch { /* ignore */ }
      wakeRef.current = null;
    }
    let wakeResumed = false;
    const maybeResumeWake = () => {
      if (resumeWake && !wakeResumed && wakeOnRef.current) {
        wakeResumed = true;
        startWakeRecognition();
      }
    };
    const rec = new SR();
    rec.lang = "en-US";
    rec.interimResults = false;
    rec.onresult = (e) => {
      const text = e.results[0][0].transcript;
      setInput((v) => (v ? `${v} ${text}` : text));
      inputRef.current?.focus();
    };
    rec.onerror = (e) => {
      setListening(false);
      setFaceState("idle");
      setStatus("READY");
      if (e.error === "not-allowed") {
        setNotice("Microphone is blocked for this site. In Chrome: lock/tune icon → Site settings → Microphone → Allow, then reload. Or use your keyboard's mic key.");
      } else if (e.error === "no-speech") {
        setNotice("Didn't catch that — try again.");
      } else if (e.error === "aborted") {
        // Started over by something else — no need to alarm anyone.
      } else {
        setNotice("The microphone had a problem. Typing works as normal.");
      }
      maybeResumeWake();
    };
    rec.onend = () => {
      setListening(false);
      setFaceState("idle");
      setStatus("READY");
      maybeResumeWake();
    };
    try {
      rec.start();
      setListening(true);
      setFaceState("listening");
      setStatus("LISTENING");
    } catch {
      setListening(false);
      setFaceState("idle");
      setStatus("READY");
      setNotice("The microphone wouldn't start — try again in a moment.");
      maybeResumeWake();
    }
  }

  useDoubleClap(clapOn && !locked, () => {
    const now = Date.now(); if (now - lastWakeAt.current < 5000) return; lastWakeAt.current = now;
    setMini(false); const greet = "Aries active. Ready to cook.";
    setMessages((m) => [...m, { role: "aries", content: greet }]);
    speak(greet, true, (m) => setNotice(m)); setTimeout(startDictation, 900);
  });
  useEffect(() => { localStorage.setItem("aries-clap-wake", clapOn ? "1" : "0"); }, [clapOn]);

  useEffect(() => {
    if (!wakeOn) {
      wakeRef.current?.stop?.();
      wakeRef.current = null;
      if (isDesktop) local.wakeStop().catch(() => {});
      return;
    }
    // Desktop shell: the wake phrase is listened for by the local
    // service (mic capture in a helper process, so a bad driver can
    // never close the app). Poll for hearings once a second.
    if (isDesktop) {
      let stopped = false;
      local.wakeStart()
        .then(() => {
          const poll = async () => {
            if (stopped) return;
            try {
              const r = await local.wakePoll();
              if (r.wakes > 0) {
                setMini(false);
                const greet = "Aries active. Ready to cook.";
                setMessages((m) => [...m, { role: "aries", content: greet }]);
                speak(greet, true, (m) => setNotice(m));
                setTimeout(startDictation, 900);
              }
            } catch { /* service down — keep polling quietly */ }
            if (!stopped) wakeRef.current = setTimeout(poll, 1000);
          };
          wakeRef.current = setTimeout(poll, 1000);
        })
        .catch((e) => {
          setNotice(`${e.message} Wake phrase is off for now.`);
          setWakeOn(false);
        });
      return () => {
        stopped = true;
        clearTimeout(wakeRef.current);
        wakeRef.current = null;
        local.wakeStop().catch(() => {});
      };
    }
    startWakeRecognition();
    return () => {
      try { wakeRef.current?.stop?.(); } catch { /* ignore */ }
      wakeRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wakeOn]);

  async function dismissDue(task) {
    await api.markReminded(task.id).catch(() => {});
    setDue((d) => d.filter((t) => t.id !== task.id));
  }

  // Nobody sees chat before signing in — the login screen gates the
  // whole app. authReady says the token check has run, so a signed-in
  // user never sees the login screen flash by.
  // PC app only (2026-12-17): no Aries website. A browser gets a
  // plain notice; the app itself runs on the PC Epsilon gave it to.
  if (!isDesktop) {
    return (
      <div className="aries-error">
        <h1>ARIES</h1>
        <p>Aries is a PC app. There is no website.</p>
        <p>It is transferred by Epsilon only — install it on your PC,
           create your own account there, and your Aries is yours alone.</p>
      </div>
    );
  }
  if (!authReady) return <div className="aries-loading">ARIES — waking up…</div>;
  if (error && !data && !user) {
    return (
      <div className="aries-error">
        <h1>ARIES</h1>
        <p>Could not reach Aries.</p>
        <p>Check your connection, then reload.</p>
        {isDesktop && getEngine() === "local" && (
          <button onClick={() => { setEngine("cloud"); window.location.reload(); }}>Use the cloud instead</button>
        )}
      </div>
    );
  }
  if (!user) {
    return (
      <AuthScreen
        onAuthed={(u) => {
          setUser(u);
          load();
        }}
      />
    );
  }
  if (error && !data) {
    return (
      <div className="aries-error">
        <h1>ARIES</h1>
        <p>Could not reach Aries.</p>
        <p>Check your connection, then reload.</p>
        {isDesktop && getEngine() === "local" && (
          <button onClick={() => { setEngine("cloud"); window.location.reload(); }}>Use the cloud instead</button>
        )}
      </div>
    );
  }
  if (!data) return <div className="aries-loading">ARIES — waking up…</div>;

  return (
    <div className="aries-app">
      <Veil grain={grain} burstSignal={burstSignal} />

      <div className="made-by" aria-hidden="true">© Made by Epsilon</div>

      <div className="topline">
        <span className="state-label">ARIES</span>
      </div>

      {!locked && (
        <button className="horus-btn" type="button" onClick={() => setHorus(true)}
          title="Switch to Horus — God's Eye View" aria-label="Switch to Horus">𓂀</button>
      )}
      {!locked && (
        <button
          className="gear-btn"
          type="button"
          onClick={() => { setMoreTab("aries"); setShowMore(true); }}
          title="Settings"
          aria-label="Open settings"
        >⚙</button>
      )}

      {locked ? (
        <LockScreen data={data} onUnlock={() => setLocked(false)} />
      ) : (
        <main className="stage">
          <Face
            state={faceState}
            onClick={() => setMini((v) => !v)}
            label={mini ? "Aries face, mini mode. Press to return to full size." : "Aries face. Press to toggle mini mode."}
          />
          <div className="greeting">
            <h1>
              <span className="word-aries">ARIES</span>
              <span className="word-active">active</span>
              <span className="cook">Ready to cook.</span>
            </h1>
            <p className="status">
              <span className="dot" aria-hidden="true" />
              <span>{status}</span>
            </p>
          </div>

          {due.length > 0 && (
            <div className="due-card" role="alert">
              <strong>Reminder:</strong> {due[0].title}
              <button onClick={() => dismissDue(due[0])}>Done</button>
              <button onClick={() => dismissDue(due[0])}>Dismiss</button>
            </div>
          )}

          <LatestReply message={lastAries} typed={typed} />
        </main>
      )}

      {!locked && (
        <div className="dock">
          {notice && <p className="notice" onClick={() => setNotice("")}>{notice} ✕</p>}
          {keyMissing && (
            <div className="toggle-row" role="group" aria-label="Switch to the cloud">
              <span className="fine">No key needed on the cloud — it is already set up there.</span>
              <button type="button" className="pill" onClick={() => { setEngine("cloud"); window.location.reload(); }}>Use the cloud instead</button>
            </div>
          )}
          <div className="composer-row">
            <input
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") send(); }}
              placeholder="Type a message…"
              aria-label="Message Aries"
            />
            <button className="mic" onClick={startDictation} title="Dictate with microphone" aria-label="Dictate with microphone">
              {listening ? "●" : "🎙"}
            </button>
            <button className="send" onClick={() => send()}>Send</button>
          </div>
        </div>
      )}

      {/* Mini mode: the face tap restores full size, and so does this
          button — a second, obvious way back, so mini can never trap
          the app again. */}
      {mini && !locked && (
        <button
          className="expand-btn"
          type="button"
          onClick={() => setMini(false)}
          aria-label="Return to full size"
        >
          ⤢ Full screen
        </button>
      )}

      {pcPlan && (
        <div className="perm-modal" role="dialog" aria-label="PC action confirmation">
          <div className="perm-card">
            <h2>{pcPlan.warned ? "Are you sure?" : "Aries wants to do this on your PC"}</h2>
            {pcPlan.warned ? (
              <p>This plan {pcPlan.destructive ? "shuts something down, restarts, or deletes" : "does something"} — it cannot be undone easily. Confirm a second time to run it.</p>
            ) : (
              <ul className="pc-plan">
                {pcPlan.lines.map((line, i) => <li key={i}>{line}</li>)}
              </ul>
            )}
            <div className="perm-actions">
              <button onClick={confirmPcPlan}>{pcPlan.warned ? "Yes, run it" : pcPlan.destructive ? "Continue…" : "Allow"}</button>
              <button onClick={denyPcPlan}>Don't run it</button>
            </div>
          </div>
        </div>
      )}

      {permPrompt && (
        <div className="perm-modal" role="dialog" aria-label="Permission request">
          <div className="perm-card">
            <h2>Aries is asking permission</h2>
            <p>{permPrompt.why}</p>
            <div className="perm-actions">
              <button onClick={() => answerPerm("once")}>Allow once</button>
              <button onClick={() => answerPerm("always")}>Allow always</button>
              <button onClick={() => answerPerm("deny")}>Deny</button>
            </div>
          </div>
        </div>
      )}

      {horus && !locked && <Horus onExit={() => setHorus(false)} />}
      {showMore && (
        <MoreSheet
          data={data}
          user={user}
          onLogout={handleLogout}
          tab={moreTab}
          setTab={setMoreTab}
          onClose={() => { setShowMore(false); load(); }}
          useSearch={useSearch}
          setUseSearch={setUseSearch}
          talkBack={talkBack}
          setTalkBack={setTalkBack}
          wakeOn={wakeOn}
          setWakeOn={setWakeOn}
          clapOn={clapOn}
          setClapOn={setClapOn}
          grain={grain}
          setGrain={setGrain}
          onBurst={() => setBurstSignal((n) => n + 1)}
          elevenVoices={eleven.voices}
          elevenConfigured={eleven.configured}
          elevenDefaultId={eleven.defaultVoiceId}
          elevenDefaultName={eleven.defaultVoiceName}
        />
      )}

      {setupOpen && (
        <SetupWizard
          onDone={() => { localStorage.setItem("aries-setup-done", "1"); setSetupOpen(false); load(); }}
          onSkip={() => { localStorage.setItem("aries-setup-done", "1"); setSetupOpen(false); }}
        />
      )}
    </div>
  );
}

function LatestReply({ message, typed }) {
  if (!message) return <p className="latest-hint">Ask Aries anything — or tap the mic and talk.</p>;
  return (
    <div className="latest-reply hud-panel">
      <div className="hud-tag">ARIES // RESPONSE {message.streaming ? "STREAMING" : "DECODED"}</div>
      <p className="decode-text" onClick={typed.finish} title="Tap to show the full reply">
        {typed.shown}
        {!typed.done && <span className="type-caret">▍</span>}
      </p>
      {typed.done && message.sources?.length > 0 && <Sources sources={message.sources} />}
      {typed.done && message.download && (
        <button
          className="pill"
          type="button"
          onClick={async () => {
            try {
              await api.downloadFile(message.download.url, "anki-cards.tsv");
            } catch (e) {
              alert(e.message);
            }
          }}
        >
          {message.download.label}
        </button>
      )}
    </div>
  );
}

function Sources({ sources }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="sources">
      <button
        type="button"
        className="sources-btn"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        Sources ({sources.length}) {open ? "▴" : "▾"}
      </button>
      {open && (
        <ul>
          {sources.map((s, i) => (
            <li key={i}>
              <a href={s.url} target="_blank" rel="noreferrer">
                {s.title || s.url}
              </a>
              {s.publisher ? ` — ${s.publisher}` : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function LockScreen({ data, onUnlock }) {
  const [file, setFile] = useState(null);
  const [pin, setPin] = useState("");
  const [msg, setMsg] = useState("Aries is locked. Show your face, or enter your PIN.");
  async function verify() {
    if (!file) { setMsg("Choose a photo of your face first."); return; }
    setMsg("Checking…");
    try {
      const r = await api.verifyFace(file);
      if (r.match) { setMsg("Welcome back."); onUnlock(); }
      else setMsg("That face doesn't match. Try again, or use your PIN.");
    } catch (e) { setMsg(e.message); }
  }
  async function unlockPin() {
    try {
      const r = await api.unlockPin(pin);
      if (r.ok) onUnlock();
      else setMsg("Wrong PIN.");
    } catch (e) { setMsg(e.message); }
  }
  return (
    <div className="lock-screen">
      <Face state="idle" />
      <h1>ARIES</h1>
      <p>{msg}</p>
      <button onClick={async()=>{setMsg("Scanning live face — move naturally…");try{const r=await api.verifyFaceFrames(await captureFaceFrames());if(r.match){setMsg("Welcome back, Supreme.");onUnlock();}else setMsg(r.error||"That face doesn't match. Try again, or use your PIN.");}catch(e){setMsg(e.message);}}}>Unlock with camera face</button>
      <button onClick={async()=>{setMsg("Listening — say your phrase…");try{const r=await api.verifyVoiceprint(await captureVoice());if(r.match){setMsg("Voice recognised. Welcome back.");onUnlock();}else setMsg("Voice did not match. Use face or PIN.");}catch(e){setMsg(e.message);}}}>Unlock with my voice</button>
      <input type="file" accept="image/*" onChange={(e) => setFile(e.target.files[0])} />
      <button onClick={verify}>Unlock with face photo</button>
      <div className="pin-row">
        <input type="password" value={pin} onChange={(e) => setPin(e.target.value)} placeholder="Unlock PIN" />
        <button onClick={unlockPin}>Unlock with PIN</button>
      </div>
      <p className="fine">Face login is a convenience lock, not high security.</p>
    </div>
  );
}

// Let the user pick Aries' talk-back voice himself. When the server has
// an ElevenLabs key, the ElevenLabs voices come first — a real narrator
// voice (Adam by default) that speaks every reply. Below them, the
// voices on this device, which Aries uses only when ElevenLabs is off.
// Tap Hear to try one, tap Use this voice to make Aries speak with it.
// Both picks are saved per device in localStorage.
function VoicePicker({ elevenVoices, elevenConfigured, elevenDefaultId, elevenDefaultName }) {
  const [voices, setVoices] = useState([]);
  const [selected, setSelected] = useState(savedVoiceName);
  const [previewing, setPreviewing] = useState("");
  const [elevenSelected, setElevenSelected] = useState(savedElevenVoiceId);
  const [elevenPreviewing, setElevenPreviewing] = useState("");

  useEffect(() => {
    const refresh = () => {
      try {
        const vs = (window.speechSynthesis.getVoices() || []).filter((v) => /^en/i.test(v.lang || ""));
        setVoices(vs);
      } catch { /* ignore */ }
    };
    refresh();
    if ("speechSynthesis" in window) {
      window.speechSynthesis.addEventListener("voiceschanged", refresh);
      return () => window.speechSynthesis.removeEventListener("voiceschanged", refresh);
    }
  }, []);

  const preview = (v) => {
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance("Aries active. Ready to cook.");
    u.voice = v;
    u.rate = 1;
    u.pitch = 0.9;
    setPreviewing(v.name);
    u.onend = () => setPreviewing("");
    u.onerror = () => setPreviewing("");
    window.speechSynthesis.speak(u);
  };

  const choose = (name) => {
    setSavedVoiceName(name);
    setSelected(name);
  };

  const previewEleven = async (voiceId) => {
    setElevenPreviewing(voiceId);
    try {
      const blob = await api.tts("Aries active. Ready to cook.", voiceId);
      const url = URL.createObjectURL(blob);
      stopAllSpeech();
      const a = new Audio(url);
      elevenAudio = a;
      a.onended = () => { URL.revokeObjectURL(url); setElevenPreviewing(""); };
      a.onerror = () => setElevenPreviewing("");
      await a.play();
    } catch { setElevenPreviewing(""); }
  };

  const chooseEleven = (id) => {
    setSavedElevenVoiceId(id);
    setElevenSelected(id);
  };

  const elevenNow = elevenSelected
    ? (elevenVoices || []).find((v) => v.voice_id === elevenSelected)?.name || "Narrator voice"
    : `${elevenDefaultName || "Adam"} (default)`;

  return (
    <div className="voice-picker">
      <h3>Talk-back voice</h3>
      {elevenConfigured ? (
        <>
          <h4>Narrator voices</h4>
          <p className="fine">A real narrator voice. Tap Hear to try one, then Use this voice — this is the voice Aries speaks with.</p>
          <p>Now using: <strong>{elevenNow}</strong></p>
          <button onClick={() => chooseEleven(null)}>Use {elevenDefaultName || "Adam"} (default)</button>
          {(elevenVoices || []).length === 0 && <p className="fine">No narrator voices listed yet.</p>}
          <ul className="voice-list">
            {(elevenVoices || []).map((v) => (
              <li key={v.voice_id} className={elevenSelected === v.voice_id ? "on" : ""}>
                <span>{v.name}{" "}
                  <span className="fine">
                    {v.labels?.gender ? `(${v.labels.gender}${v.labels?.accent ? `, ${v.labels.accent}` : ""})` : ""}
                  </span>
                </span>
                <span>
                  <button onClick={() => previewEleven(v.voice_id)}>{elevenPreviewing === v.voice_id ? "Playing…" : "Hear"}</button>
                  <button onClick={() => chooseEleven(v.voice_id)}>{elevenSelected === v.voice_id ? "✓ Using" : "Use this voice"}</button>
                </span>
              </li>
            ))}
          </ul>
          <h4>Voices on this device</h4>
          <p className="fine">Used only when the narrator voice is unavailable.</p>
        </>
      ) : (
        <p className="fine">The narrator voice isn't set up yet. Until it is, these are the voices on this device.</p>
      )}
      <p className="fine">Tap Hear to try one, then tap Use this voice to make Aries speak with it. Your pick is saved on this device only.</p>
      <p>Now using: <strong>{selected || "Aries' default (masculine)"}</strong></p>
      <button onClick={() => choose(null)}>Use Aries' default</button>
      {voices.length === 0 && <p>No English voices found on this device yet — try closing and reopening Settings.</p>}
      <ul className="voice-list">
        {voices.map((v) => (
          <li key={v.name + v.lang} className={selected === v.name ? "on" : ""}>
            <span>{v.name} <span className="fine">({v.lang})</span></span>
            <span>
              <button onClick={() => preview(v)}>{previewing === v.name ? "Playing…" : "Hear"}</button>
              <button onClick={() => choose(v.name)}>{selected === v.name ? "✓ Using" : "Use this voice"}</button>
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// Settings → Connections: link the accounts the skills need.
// Gmail and Spotify use real OAuth — Connect opens the provider's
// sign-in in a new tab; the server stores the tokens, and this UI only
// ever sees "connected" and the account name. WhatsApp has no one-tap
// sign-in for a personal account, so it is listed honestly with an
// explanation instead of a fake Connect button.
function ConnectionsSection() {
  const [conns, setConns] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setErr("");
      setConns(await api.connections());
    } catch (e) {
      setErr(e.message || "Could not load connections.");
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function disconnect(service) {
    const label = service === "google" ? "Gmail" : "Spotify";
    if (!confirm(`Disconnect ${label}? Aries will no longer be able to use that account.`)) return;
    setBusy(true);
    try {
      await api.disconnectConnection(service);
      await load();
    } catch (e) { setErr(e.message); }
    setBusy(false);
  }

  const rows = conns ? [
    { key: "google", desc: "Let Aries read and summarise your email.", ...conns.google },
    { key: "spotify", desc: "Let Aries play your music.", ...conns.spotify },
    { key: "whatsapp", desc: "Send and read your WhatsApp messages.", ...conns.whatsapp },
  ] : [];

  return (
    <section>
      <h3>Connections</h3>
      <p className="fine">Connect an account once and the skills that need it just work. Your password never appears here.</p>
      {isDesktop && getEngine() === "local" && (
        <p className="notice">On this PC, Gmail and Spotify connect through the web app instead — the sign-in has to happen there. Your connection lives in your cloud account; chats and memories on this PC stay on this PC.</p>
      )}
      {err && <p className="notice">{err}</p>}
      {!conns && !err && <p className="fine">Loading…</p>}
      {rows.map((r) => (
        <div key={r.key} className="conn-row">
          <div className="conn-info">
            <strong>{r.name}</strong>
            <span className="conn-status">{r.connected ? `Connected${r.account ? ` — ${r.account}` : ""}` : "Not connected"}</span>
            <span className="fine">{r.desc}</span>
            {r.note && <span className="fine">{r.note}</span>}
            {!r.connected && !r.note && !r.configured && (
              <span className="fine">Not set up yet — it needs a bit of setup first (see below).</span>
            )}
          </div>
          <div className="conn-actions">
            {r.connected ? (
              <button disabled={busy} onClick={() => disconnect(r.key)}>Disconnect</button>
            ) : !r.note && (
              <button
                disabled={busy || !r.configured || (isDesktop && getEngine() === "local")}
                onClick={() => window.open(api.connectUrl(r.key), "_blank", "noopener")}
              >
                Connect
              </button>
            )}
          </div>
        </div>
      ))}
      <button disabled={busy} onClick={load}>Check again</button>
      {isDesktop && getEngine() === "local" && (
        <button onClick={() => window.open("https://aries-ahvo.onrender.com", "_blank", "noopener")}>Open the web app</button>
      )}
      <p className="fine">Connecting Gmail or Spotify takes a bit of setup first — a free developer app with Google or Spotify. If you want to set it up, ask Aries and it will walk you through it.</p>
    </section>
  );
}

// Desktop shell only (hidden on the web): the local backend —
// engine switch (this PC / cloud), PC control master toggle, the
// NVIDIA engine key (for chat and local PC actions) and the ElevenLabs
// voice key (for talk-back). Keys are saved to the OS credential store
// on this PC, never in code or in the cloud.
function DesktopSection() {
  const [pcOn, setPcOn] = useState(false);
  const [keyState, setKeyState] = useState({ has_key: false, source: null });
  const [elevenState, setElevenState] = useState({ has_key: false, source: null });
  const [svc, setSvc] = useState(null);
  const [key, setKey] = useState("");
  const [elevenKey, setElevenKey] = useState("");
  const [msg, setMsg] = useState("");
  const [engine, setEngineState] = useState(getEngine());

  useEffect(() => {
    local.health().then((h) => setSvc(h)).catch(() => setSvc(null));
    local.pcEnabled().then((r) => setPcOn(r.enabled)).catch(() => {});
    local.keyStatus().then(setKeyState).catch(() => {});
    local.elevenKeyStatus().then(setElevenState).catch(() => {});
  }, []);

  function switchEngine(mode) {
    setEngine(mode);
    setEngineState(mode);
    window.location.reload();
  }
  async function togglePc() {
    const next = !pcOn;
    try {
      await local.setPcEnabled(next);
      setPcOn(next);
      setMsg(next ? "PC control is on. Aries will ask before acting." : "PC control is off.");
    } catch (e) { setMsg(e.message); }
  }
  async function saveKey() {
    if (!key.trim()) { setMsg("Paste a key first."); return; }
    try {
      await local.saveKey(key.trim());
      setKey("");
      setKeyState(await local.keyStatus());
      setMsg("Engine key saved on this PC.");
    } catch (e) { setMsg(e.message); }
  }
  async function saveElevenKey() {
    if (!elevenKey.trim()) { setMsg("Paste a key first."); return; }
    try {
      await local.saveElevenKey(elevenKey.trim());
      setElevenKey("");
      setElevenState(await local.elevenKeyStatus());
      setMsg("Voice key saved on this PC.");
    } catch (e) { setMsg(e.message); }
  }
  return (
    <section>
      <h3>Desktop</h3>
      <p className="fine">Engine: {engine === "local"
        ? "on this PC — chats, memories and tasks live on this PC."
        : "Cloud — chats, memories and tasks live in your cloud account."}</p>
      <div className="toggle-row">
        <button className="pill" type="button" aria-pressed={engine === "local"} disabled={!svc} onClick={() => switchEngine("local")}>
          This PC
        </button>
        <button className="pill" type="button" aria-pressed={engine === "cloud"} onClick={() => switchEngine("cloud")}>
          Cloud
        </button>
      </div>
      <p className="fine">Local service: {svc
        ? "running."
        : "not running — PC control, mic and wake phrase need it. Restart the app."}</p>
      <div className="toggle-row">
        <button className="pill" type="button" aria-pressed={pcOn} onClick={togglePc}>
          PC control {pcOn ? "(on)" : "(off)"}
        </button>
      </div>
      <p className="fine">PC control is off by default. When on, Aries asks before acting on your PC — and asks a second time before anything destructive (shutdown, restart, delete).</p>
      <label>Engine key — for chat and PC actions
        <input type="password" value={key} onChange={(e) => setKey(e.target.value)} placeholder="Paste your key here" />
      </label>
      <p className="fine">Status: {keyState.has_key ? "saved on this PC" : "no key on this PC yet"}. The key is saved securely on this PC.</p>
      <button onClick={saveKey}>Save engine key</button>
      <label>Voice key — for talk-back
        <input type="password" value={elevenKey} onChange={(e) => setElevenKey(e.target.value)} placeholder="Paste your key here" />
      </label>
      <p className="fine">Status: {elevenState.has_key ? "saved on this PC" : "no voice key on this PC yet — talk-back uses the device's built-in voices"}. The key is saved securely on this PC.</p>
      <button onClick={saveElevenKey}>Save voice key</button>
      {msg && <p className="notice">{msg}</p>}
    </section>
  );
}

// Sign-in / sign-up gate: the whole app sits behind this until the
// server confirms a token. Each account gets only its own data —
// Epsilon signs in as "Epsilon" (the admin account, by username);
// Kelfy makes her own account and sees only hers.
function AuthScreen({ onAuthed }) {
  const [mode, setMode] = useState("login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [transferCode, setTransferCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [showInfo, setShowInfo] = useState(false);
  // Where Aries runs — chosen here, before signing up, so nobody
  // has to paste a key to get started. Cloud is the default: the
  // keys are already set up there. "On this PC" is the offline
  // option and needs the user's own keys.
  const [engine, setEngineState] = useState(getEngine());
  function pickEngine(mode) {
    setEngine(mode);
    setEngineState(mode);
  }
  async function submit(e) {
    e.preventDefault();
    if (!username.trim() || !password) { setErr("Enter a username and a password."); return; }
    setErr("");
    setBusy(true);
    try {
      const r = mode === "login"
        ? await api.login(username.trim(), password)
        : await api.register(username.trim(), password, transferCode.trim());
      setToken(r.token);
      onAuthed(r.user);
    } catch (e2) {
      setErr(e2.message);
    }
    setBusy(false);
  }
  return (
    <div className="auth-screen">
      <Face state="idle" label="Aries" />
      <div className="auth-title">
        <h1>ARIES</h1>
        <button
          type="button"
          className="info-btn"
          aria-expanded={showInfo}
          aria-label="What can Aries do?"
          onClick={() => setShowInfo((v) => !v)}
        >
          i
        </button>
      </div>
      {showInfo && (
        <div className="auth-info" role="region" aria-label="What Aries can do">
          <p>Aries is your personal AI pal. It chats with you, remembers what matters to you, searches the live web for current answers, keeps your tasks and reminders, talks back out loud, and runs on your PC too. Your chats, memories and tasks are yours alone — nobody else sees them.</p>
          <button type="button" className="link-btn" onClick={() => setShowInfo(false)}>Close</button>
        </div>
      )}
      <p className="auth-sub">Sign in to your own Aries. Your chats, memories and tasks are yours alone.</p>
            <p className="fine">On this PC only. Your account, chats and memories live here — nobody else can sign in as you.</p>
      <form onSubmit={submit}>
        <input
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          placeholder="Username"
          autoComplete="username"
          aria-label="Username"
        />
        <input
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Password"
          autoComplete={mode === "login" ? "current-password" : "new-password"}
          aria-label="Password"
        />
        {mode !== "login" && (
          <input value={transferCode} onChange={(e) => setTransferCode(e.target.value)}
            placeholder="Transfer code from Epsilon (new accounts after the first)"
            aria-label="Transfer code" />
        )}
        {err && <p className="notice">{err}</p>}
        <button className="auth-btn" type="submit" disabled={busy}>
          {busy ? "…" : mode === "login" ? "Sign in" : "Create account"}
        </button>
      </form>
      <button
        type="button"
        className="link-btn"
        onClick={() => { setMode(mode === "login" ? "signup" : "login"); setErr(""); }}
      >
        {mode === "login" ? "No account yet? Create one" : "Already have an account? Sign in"}
      </button>
    </div>
  );
}

// Admin panel (Settings → More): only the account holding the admin
// username sees this. Lists every account; deleting one removes the
// account and all of its chats, memories, tasks and profile. The
// admin account itself can't be deleted from here.
function AdminPanel() {
  const [users, setUsers] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const loadUsers = useCallback(async () => {
    try {
      setErr("");
      setUsers((await api.adminUsers()).users || []);
    } catch (e) {
      setErr(e.message || "Could not load users.");
    }
  }, []);
  useEffect(() => { loadUsers(); }, [loadUsers]);
  async function remove(username) {
    if (!confirm(`Delete ${username}'s account? Their chats, memories and tasks go with it. This can't be undone.`)) return;
    setBusy(true);
    try {
      await api.adminDeleteUser(username);
      await loadUsers();
    } catch (e) { setErr(e.message); }
    setBusy(false);
  }
  return (
    <section>
      <h3>Accounts</h3>
      <p className="fine">Everyone gets their own account and their own data.</p>
      {err && <p className="notice">{err}</p>}
      {!users && !err && <p className="fine">Loading…</p>}
      <ul className="user-list">
        {(users || []).map((u) => (
          <li key={u.username}>
            <span><strong>{u.username}</strong>{u.created_at ? ` · since ${new Date(u.created_at).toLocaleDateString()}` : ""}</span>
            {u.role !== "admin" && (
              <button disabled={busy} onClick={() => remove(u.username)}>Delete</button>
            )}
          </li>
        ))}
      </ul>
      <button disabled={busy} onClick={loadUsers}>Refresh</button>
    </section>
  );
}

// Skills (Settings → Skills): money, routine, Bible verse, French,
// CODM, weather/news and a bit of fun. Everything here is the
// signed-in account's own; nothing is shared. Gmail, Spotify and
// WhatsApp are deliberately NOT here — Gmail/Spotify need their
// OAuth apps set up first, and personal WhatsApp has no one-tap
// sign-in at all (see Settings → Connections).
function SkillsSection() {
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [money, setMoney] = useState(null);
  const [mKind, setMKind] = useState("expense");
  const [mAmount, setMAmount] = useState("");
  const [mCategory, setMCategory] = useState("");
  const [goals, setGoals] = useState([]);
  const [gName, setGName] = useState("");
  const [gTarget, setGTarget] = useState("");
  const [gDeadline, setGDeadline] = useState("");
  const [gAdd, setGAdd] = useState({});
  const [habits, setHabits] = useState([]);
  const [hName, setHName] = useState("");
  const [verse, setVerse] = useState(null);
  const [verseTopic, setVerseTopic] = useState("");
  const [french, setFrench] = useState(null);
  const [quiz, setQuiz] = useState(null);
  const [picked, setPicked] = useState({});
  const [loadouts, setLoadouts] = useState([]);
  const [loName, setLoName] = useState("");
  const [loWeapon, setLoWeapon] = useState("");
  const [loAttach, setLoAttach] = useState("");
  const [rank, setRank] = useState(null);
  const [rTier, setRTier] = useState("Master");
  const [rPoints, setRPoints] = useState("");
  const [mythic, setMythic] = useState([]);
  const [mdName, setMdName] = useState("");
  const [mdDate, setMdDate] = useState("");
  const [drawName, setDrawName] = useState("");
  const [drawResult, setDrawResult] = useState(null);
  const [place, setPlace] = useState("Kintampo");
  const [weather, setWeather] = useState(null);
  const [newsTopic, setNewsTopic] = useState("");
  const [news, setNews] = useState(null);
  const [funResult, setFunResult] = useState("");

  const loadAll = useCallback(async () => {
    try { setMoney(await api.money()); } catch { /* next time */ }
    try { setGoals((await api.goals()).goals || []); } catch { /* next time */ }
    try { setHabits((await api.habits()).habits || []); } catch { /* next time */ }
    try { setVerse((await api.verse()).verse); } catch { /* next time */ }
    try { setFrench(await api.french()); } catch { /* next time */ }
    try { setLoadouts((await api.loadouts()).loadouts || []); } catch { /* next time */ }
    try { setRank(await api.rankState()); } catch { /* next time */ }
    try { setMythic((await api.mythicDrops()).drops || []); } catch { /* next time */ }
  }, []);
  useEffect(() => { loadAll(); }, [loadAll]);

  return (
    <section>
      <h3>Skills</h3>
      <p className="fine">Money, routine, a daily verse, French, CODM and more — all yours, all free, no extra accounts. In chat you can also say “I spent GH₵20 on food”, “mark prayer done”, “verse for today” or “flip a coin”.</p>
      {msg && <p className="notice">{msg}</p>}

      <h3>Money</h3>
      {money && (
        <p>This month: spent <strong>{money.month.spent}</strong>, earned <strong>{money.month.income}</strong>.
          {money.month.by_category.length > 0 && ` Biggest: ${money.month.by_category.slice(0, 3).map((c) => `${c.category} ${c.spent}`).join(", ")}.`}</p>
      )}
      <div className="mem-add">
        <select value={mKind} onChange={(e) => setMKind(e.target.value)}>
          <option value="expense">Spent</option>
          <option value="income">Earned</option>
        </select>
        <input value={mAmount} onChange={(e) => setMAmount(e.target.value)} placeholder="Amount — e.g. 20" inputMode="decimal" />
        <input value={mCategory} onChange={(e) => setMCategory(e.target.value)} placeholder="On what? — e.g. food" />
        <button disabled={busy} onClick={async () => {
          if (!mAmount.trim()) { setMsg("How much?"); return; }
          setBusy(true);
          try {
            await api.addMoney({ kind: mKind, amount: Number(mAmount), category: mCategory.trim() || "general" });
            setMAmount(""); setMCategory("");
            setMsg("Logged.");
            await loadAll();
          } catch (e) { setMsg(e.message || "Could not log that."); }
          setBusy(false);
        }}>Log it</button>
      </div>
      {(money?.entries || []).length > 0 && (
        <ul className="mem-list">
          {money.entries.slice(0, 10).map((e) => (
            <li key={e.id}>
              <span>{e.kind === "income" ? "＋" : "－"} {e.amount} · {e.category} · {e.date}</span>
              <span className="mem-actions">
                <button onClick={async () => { await api.deleteMoney(e.id).catch((err) => setMsg(err.message)); await loadAll(); }}>Delete</button>
              </span>
            </li>
          ))}
        </ul>
      )}

      <h3>Savings goals</h3>
      <div className="mem-add">
        <input value={gName} onChange={(e) => setGName(e.target.value)} placeholder="Goal — e.g. Phone fund" />
        <input value={gTarget} onChange={(e) => setGTarget(e.target.value)} placeholder="Target GH₵" inputMode="decimal" />
        <input type="date" value={gDeadline} onChange={(e) => setGDeadline(e.target.value)} />
        <button disabled={busy} onClick={async () => {
          if (!gName.trim() || !gTarget.trim()) { setMsg("Give the goal a name and a target."); return; }
          setBusy(true);
          try {
            await api.addGoal({ name: gName.trim(), target: Number(gTarget), deadline: gDeadline || null });
            setGName(""); setGTarget(""); setGDeadline("");
            await loadAll();
          } catch (e) { setMsg(e.message || "Could not add the goal."); }
          setBusy(false);
        }}>Add goal</button>
      </div>
      {goals.length === 0 && <p className="fine">No goals yet.</p>}
      <ul className="mem-list">
        {goals.map((g) => (
          <li key={g.id}>
            <span><strong>{g.name}</strong> · {g.saved} of {g.target} ({g.percent}%){g.deadline ? ` · by ${g.deadline}` : ""}</span>
            <span className="mem-actions">
              <input
                style={{ width: "90px" }}
                value={gAdd[g.id] || ""}
                onChange={(e) => setGAdd({ ...gAdd, [g.id]: e.target.value })}
                placeholder="Add GH₵"
                inputMode="decimal"
              />
              <button disabled={busy} onClick={async () => {
                if (!gAdd[g.id]) return;
                setBusy(true);
                try {
                  await api.addToGoal(g.id, Number(gAdd[g.id]));
                  setGAdd({ ...gAdd, [g.id]: "" });
                  await loadAll();
                } catch (e) { setMsg(e.message || "Could not add to the goal."); }
                setBusy(false);
              }}>Add</button>
              <button onClick={async () => { if (confirm(`Delete the ${g.name} goal?`)) { await api.deleteGoal(g.id).catch((e) => setMsg(e.message)); await loadAll(); } }}>Delete</button>
            </span>
          </li>
        ))}
      </ul>

      <h3>Routine</h3>
      <p className="fine">Habits you want to keep — Aries counts the streak. Say “mark prayer done” in chat too.</p>
      <div className="mem-add">
        <input value={hName} onChange={(e) => setHName(e.target.value)} placeholder="A habit — e.g. Prayer" />
        <button disabled={busy} onClick={async () => {
          if (!hName.trim()) return;
          setBusy(true);
          try {
            await api.addHabit(hName.trim());
            setHName("");
            await loadAll();
          } catch (e) { setMsg(e.message || "Could not add the habit."); }
          setBusy(false);
        }}>Add habit</button>
      </div>
      {habits.length === 0 && <p className="fine">No habits yet.</p>}
      <ul className="mem-list">
        {habits.map((h) => (
          <li key={h.id}>
            <span><strong>{h.name}</strong> · {h.current_streak} day streak · longest {h.longest_streak}{h.done_today ? " · done today ✓" : ""}</span>
            <span className="mem-actions">
              {!h.done_today && <button disabled={busy} onClick={async () => { setBusy(true); try { await api.checkinHabit(h.id); await loadAll(); } catch (e) { setMsg(e.message); } setBusy(false); }}>Done today</button>}
              <button onClick={async () => { if (confirm(`Delete the ${h.name} habit?`)) { await api.deleteHabit(h.id).catch((e) => setMsg(e.message)); await loadAll(); } }}>Delete</button>
            </span>
          </li>
        ))}
      </ul>

      <h3>Bible verse</h3>
      {verse && (
        <div className="shot-desc">
          <p>“{verse.text}”</p>
          <p><strong>— {verse.ref}</strong></p>
        </div>
      )}
      <div className="mem-add">
        <input value={verseTopic} onChange={(e) => setVerseTopic(e.target.value)} placeholder="A topic — e.g. strength, peace, hope" />
        <button disabled={busy} onClick={async () => {
          setBusy(true);
          try { setVerse((await api.verse(verseTopic.trim() || null)).verse); }
          catch (e) { setMsg(e.message || "No verse on that topic."); }
          setBusy(false);
        }}>Find a verse</button>
      </div>

      <h3>French practice</h3>
      {french && <p>Word of the day: <strong>{french.word_of_day.fr}</strong> — {french.word_of_day.en}.</p>}
      <button disabled={busy} onClick={async () => {
        setBusy(true);
        try {
          setQuiz((await api.frenchQuiz(5)).questions || []);
          setPicked({});
        } catch (e) { setMsg(e.message || "Could not start the quiz."); }
        setBusy(false);
      }}>Start a quick quiz (5 words)</button>
      {quiz && quiz.map((q, qi) => (
        <div key={qi} className="shot-desc">
          <p><strong>What does “{q.fr}” mean?</strong></p>
          {q.options.map((opt) => {
            const chosen = picked[qi];
            const isAnswer = opt === q.answer;
            const label = chosen
              ? (isAnswer ? "✓ " : (chosen === opt ? "✗ " : ""))
              : "";
            return (
              <button key={opt} disabled={!!chosen} onClick={() => setPicked({ ...picked, [qi]: opt })} style={chosen && isAnswer ? { outline: "2px solid green" } : undefined}>
                {label}{opt}
              </button>
            );
          })}
          {picked[qi] && (
            <p>{picked[qi] === q.answer ? "Correct." : `Not quite — “${q.fr}” means ${q.answer}.`}</p>
          )}
        </div>
      ))}

      <h3>CODM</h3>
      <p className="fine">Your loadouts, rank and Mythic Drop countdowns. Lucky Draw prices are looked up live — never guessed, never hard-coded.</p>
      {rank?.latest
        ? <p>Current rank: <strong>{rank.latest.tier}</strong>{rank.latest.points ? ` (${rank.latest.points} points)` : ""}{rank.latest.next_tier ? ` — next up: ${rank.latest.next_tier}.` : " — top of the ladder."}</p>
        : <p className="fine">No rank saved yet.</p>}
      <div className="mem-add">
        <select value={rTier} onChange={(e) => setRTier(e.target.value)}>
          {(rank?.tiers || ["Rookie", "Veteran", "Elite", "Pro", "Master", "Legendary"]).map((t) => (
            <option key={t} value={t}>{t}</option>
          ))}
        </select>
        <input value={rPoints} onChange={(e) => setRPoints(e.target.value)} placeholder="Points (optional)" inputMode="numeric" />
        <button disabled={busy} onClick={async () => {
          setBusy(true);
          try {
            await api.logRank({ tier: rTier, points: Number(rPoints) || 0 });
            setRPoints("");
            await loadAll();
          } catch (e) { setMsg(e.message || "Could not save the rank."); }
          setBusy(false);
        }}>Log rank</button>
      </div>
      <h3>Loadouts</h3>
      <div className="mem-add">
        <input value={loName} onChange={(e) => setLoName(e.target.value)} placeholder="Loadout name — e.g. Ranked AR" />
        <input value={loWeapon} onChange={(e) => setLoWeapon(e.target.value)} placeholder="Weapon — e.g. AK-47" />
        <input value={loAttach} onChange={(e) => setLoAttach(e.target.value)} placeholder="Attachments, comma-separated" />
        <button disabled={busy} onClick={async () => {
          if (!loName.trim() || !loWeapon.trim()) { setMsg("Give the loadout a name and a weapon."); return; }
          setBusy(true);
          try {
            await api.addLoadout({
              name: loName.trim(),
              weapon: loWeapon.trim(),
              attachments: loAttach.split(",").map((a) => a.trim()).filter(Boolean),
            });
            setLoName(""); setLoWeapon(""); setLoAttach("");
            await loadAll();
          } catch (e) { setMsg(e.message || "Could not save the loadout."); }
          setBusy(false);
        }}>Save loadout</button>
      </div>
      {loadouts.length === 0 && <p className="fine">No loadouts yet.</p>}
      <ul className="mem-list">
        {loadouts.map((l) => (
          <li key={l.id}>
            <span><strong>{l.name}</strong> · {l.weapon}{l.attachments?.length ? ` — ${l.attachments.join(", ")}` : ""}</span>
            <span className="mem-actions">
              <button onClick={async () => { if (confirm(`Delete the ${l.name} loadout?`)) { await api.deleteLoadout(l.id).catch((e) => setMsg(e.message)); await loadAll(); } }}>Delete</button>
            </span>
          </li>
        ))}
      </ul>
      <h3>Mythic Drop countdown</h3>
      <div className="mem-add">
        <input value={mdName} onChange={(e) => setMdName(e.target.value)} placeholder="Drop name — e.g. Mythic AK-47" />
        <input type="date" value={mdDate} onChange={(e) => setMdDate(e.target.value)} />
        <button disabled={busy} onClick={async () => {
          if (!mdName.trim() || !mdDate) { setMsg("Give the drop a name and a date."); return; }
          setBusy(true);
          try {
            await api.addMythic({ name: mdName.trim(), drop_date: mdDate });
            setMdName(""); setMdDate("");
            await loadAll();
          } catch (e) { setMsg(e.message || "Could not add the drop."); }
          setBusy(false);
        }}>Add drop</button>
      </div>
      {mythic.length === 0 && <p className="fine">No drops counted down yet.</p>}
      <ul className="mem-list">
        {mythic.map((d) => (
          <li key={d.id}>
            <span><strong>{d.name}</strong> · {d.drop_date} · {d.days_left === 0 ? "today!" : d.days_left === 1 ? "1 day left" : d.days_left > 1 ? `${d.days_left} days left` : `${-d.days_left} days ago`}</span>
            <span className="mem-actions">
              <button onClick={async () => { if (confirm(`Remove ${d.name}?`)) { await api.deleteMythic(d.id).catch((e) => setMsg(e.message)); await loadAll(); } }}>Remove</button>
            </span>
          </li>
        ))}
      </ul>
      <h3>Lucky Draw checker</h3>
      <p className="fine">Name the draw and Aries checks the web live for it — prices vary by draw and region, so it shows its sources instead of quoting a fixed number.</p>
      <div className="mem-add">
        <input value={drawName} onChange={(e) => setDrawName(e.target.value)} placeholder="Draw name — e.g. Mythic AK-47" />
        <button disabled={busy} onClick={async () => {
          if (!drawName.trim()) { setMsg("Which draw?"); return; }
          setBusy(true);
          setDrawResult(null);
          try { setDrawResult(await api.luckyDraw(drawName.trim())); }
          catch (e) { setMsg(e.message || "Could not check that draw."); }
          setBusy(false);
        }}>Check the draw</button>
      </div>
      {drawResult && (
        <div className="shot-desc">
          <p><strong>{drawResult.draw}</strong></p>
          {drawResult.results.map((r, i) => (
            <p key={i}><a href={r.url} target="_blank" rel="noreferrer">{r.title}</a> ({r.publisher}) — {r.snippet}</p>
          ))}
          <p className="fine">{drawResult.note}</p>
        </div>
      )}

      <h3>Weather &amp; news</h3>
      <p className="fine">No extra key — these go through Aries' web search, with sources.</p>
      <div className="mem-add">
        <input value={place} onChange={(e) => setPlace(e.target.value)} placeholder="Place — e.g. Kintampo" />
        <button disabled={busy} onClick={async () => {
          setBusy(true);
          try { setWeather(await api.weather(place.trim() || "Kintampo")); }
          catch (e) { setMsg(e.message || "Could not check the weather."); }
          setBusy(false);
        }}>Weather</button>
        <input value={newsTopic} onChange={(e) => setNewsTopic(e.target.value)} placeholder="News topic (optional)" />
        <button disabled={busy} onClick={async () => {
          setBusy(true);
          try { setNews(await api.news(newsTopic.trim() || null)); }
          catch (e) { setMsg(e.message || "Could not check the news."); }
          setBusy(false);
        }}>News</button>
      </div>
      {weather?.results?.map((r, i) => (
        <p key={i}><a href={r.url} target="_blank" rel="noreferrer">{r.title}</a> ({r.publisher}) — {r.snippet}</p>
      ))}
      {news?.results?.map((r, i) => (
        <p key={i}><a href={r.url} target="_blank" rel="noreferrer">{r.title}</a> ({r.publisher}) — {r.snippet}</p>
      ))}

      <h3>Fun</h3>
      <div className="mem-add">
        <button disabled={busy} onClick={async () => { try { setFunResult(`Coin: ${(await api.funCoin()).result}.`); } catch (e) { setMsg(e.message); } }}>Flip a coin</button>
        <button disabled={busy} onClick={async () => { try { const r = await api.funDice(6); setFunResult(`Rolled a ${r.result} (d6).`); } catch (e) { setMsg(e.message); } }}>Roll a die</button>
      </div>
      {funResult && <p>{funResult}</p>}
      <p className="fine">In chat you can also say “pick between jollof or waakye” and Aries will choose.</p>
    </section>
  );
}

// Study (Settings → Study): the "great teacher" skill. The user's
// own slides, handouts and notes — Aries teaches from these first.
// From here they can upload a file, make Anki cards from it, get a
// summary, keep an exam countdown, and listen to a lesson. Everything
// here is the signed-in account's own; nothing is shared.
function StudySection() {
  const [study, setStudy] = useState(null);
  const [msg, setMsg] = useState("");
  const [topic, setTopic] = useState("");
  const [summary, setSummary] = useState("");
  const [summaryFor, setSummaryFor] = useState("");
  const [lastSet, setLastSet] = useState(null);
  const [examName, setExamName] = useState("");
  const [examSubject, setExamSubject] = useState("");
  const [examDate, setExamDate] = useState("");
  const [timetable, setTimetable] = useState([]);
  const [ttDay, setTtDay] = useState((new Date().getDay() + 6) % 7);
  const [ttStart, setTtStart] = useState("08:00");
  const [ttEnd, setTtEnd] = useState("10:00");
  const [ttSubject, setTtSubject] = useState("");
  const [listenText, setListenText] = useState("");
  const [busy, setBusy] = useState(false);

  const loadStudy = useCallback(async () => {
    try {
      setStudy(await api.study());
    } catch (e) {
      setMsg(e.message || "Could not load your study files.");
    }
    try {
      setTimetable((await api.timetable()).entries || []);
    } catch { /* timetable loads next time */ }
  }, []);
  useEffect(() => { loadStudy(); }, [loadStudy]);

  async function upload(f) {
    if (!f) return;
    setBusy(true);
    setMsg("");
    try {
      const res = await api.uploadMaterial(f);
      setMsg(res.warning || `Added “${res.filename}” — Aries can teach from it now.`);
      await loadStudy();
    } catch (e) {
      setMsg(e.message || "Upload failed.");
    }
    setBusy(false);
  }
  async function makeCards(materialId, topicText) {
    setBusy(true);
    setMsg("");
    try {
      const res = await api.makeAnki(materialId, topicText);
      setLastSet(res);
      setMsg(
        `Made ${res.card_count} cards on ${res.name}${res.from_material ? "" : " (from what Aries knows — upload your slides on it and the cards will come from those next time)"}.`
      );
      await loadStudy();
    } catch (e) {
      setMsg(e.message || "Could not make the cards.");
    }
    setBusy(false);
  }
  async function summarize(materialId, label) {
    setBusy(true);
    setMsg("");
    try {
      const res = await api.summarizeMaterial(materialId, "");
      setSummary(res.summary);
      setSummaryFor(label);
    } catch (e) {
      setMsg(e.message || "Could not summarize that.");
    }
    setBusy(false);
  }
  async function addExam() {
    if (!examName.trim() || !examDate) {
      setMsg("Give the exam a name and a date.");
      return;
    }
    setBusy(true);
    setMsg("");
    try {
      await api.addExam({ name: examName.trim(), subject: examSubject.trim(), exam_date: examDate });
      setExamName("");
      setExamSubject("");
      setExamDate("");
      setMsg("Exam added.");
      await loadStudy();
    } catch (e) {
      setMsg(e.message || "Could not add the exam.");
    }
    setBusy(false);
  }

  const materials = study?.materials || [];
  const exams = study?.exams || [];
  const sets = study?.sets || [];
  return (
    <section>
      <h3>Study</h3>
      <p className="fine">Your slides, handouts and notes. Aries teaches from these first — upload a file, then ask about it in chat. In chat you can also say “quiz me on …”, “make Anki cards on …” or “summarize …”. Aries never quizzes you unless you ask.</p>
      {msg && <p className="notice">{msg}</p>}

      <h3>Your study files</h3>
      <div className="mem-add">
        <label className="fine">Upload slides, a handout or notes (.pptx, .pdf, .txt, .md):</label>
        <input type="file" accept=".pptx,.pdf,.txt,.md" disabled={busy} onChange={(e) => {
          const f = e.target.files && e.target.files[0];
          e.target.value = "";
          upload(f);
        }} />
      </div>
      {materials.length === 0 && <p className="fine">No files yet.</p>}
      <ul className="mem-list">
        {materials.map((m) => (
          <li key={m.id}>
            <span><strong>{m.filename}</strong>{m.chars ? ` · ${m.chars} characters read` : " · no readable text yet"}</span>
            <span className="mem-actions">
              <button disabled={busy} onClick={() => makeCards(m.id, "")}>Make cards</button>
              <button disabled={busy} onClick={() => summarize(m.id, m.filename)}>Summarize</button>
              <button disabled={busy} onClick={async () => { if (confirm(`Remove ${m.filename}?`)) { await api.deleteMaterial(m.id).catch((e) => setMsg(e.message)); await loadStudy(); } }}>Remove</button>
            </span>
          </li>
        ))}
      </ul>
      {summary && (
        <div className="shot-desc">
          <p><strong>Summary — {summaryFor}</strong></p>
          <p style={{ whiteSpace: "pre-wrap" }}>{summary}</p>
          <button onClick={() => { setListenText(summary); setMsg("Summary copied to the listen box below."); }}>Listen to this</button>
        </div>
      )}

      <h3>Anki cards</h3>
      <div className="mem-add">
        <input value={topic} onChange={(e) => setTopic(e.target.value)} placeholder="A topic — e.g. cell structure" />
        <button disabled={busy} onClick={() => { if (topic.trim()) makeCards(null, topic.trim()); }}>Make cards on this topic</button>
      </div>
      <p className="fine">One fact per card. Download the file and import it in AnkiDroid (Import → tab-separated, Basic). Your cards are listed below.</p>
      {lastSet && (
        <p>
          <button onClick={async () => {
            try { await api.downloadFile(lastSet.download_url, "anki-cards.tsv"); }
            catch (e) { setMsg(e.message); }
          }}>
            Download {lastSet.card_count} cards (.tsv)
          </button>
        </p>
      )}
      {sets.length > 0 && (
        <ul className="mem-list">
          {sets.map((s) => (
            <li key={s.id}>
              <span><strong>{s.name}</strong> · {s.card_count} cards</span>
              <span className="mem-actions">
                <button onClick={async () => {
                  try { await api.downloadFile(`/api/study/anki/${s.id}`, "anki-cards.tsv"); }
                  catch (e) { setMsg(e.message); }
                }}>Download</button>
                <button onClick={async () => { if (confirm(`Delete the ${s.name} cards?`)) { await api.deleteAnkiSet(s.id).catch((e) => setMsg(e.message)); await loadStudy(); } }}>Delete</button>
              </span>
            </li>
          ))}
        </ul>
      )}

      <h3>Exam countdown</h3>
      <div className="mem-add">
        <input value={examName} onChange={(e) => setExamName(e.target.value)} placeholder="Exam name — e.g. Anatomy paper 1" />
        <input value={examSubject} onChange={(e) => setExamSubject(e.target.value)} placeholder="Subject (optional)" />
        <input type="date" value={examDate} onChange={(e) => setExamDate(e.target.value)} />
        <button disabled={busy} onClick={addExam}>Add exam</button>
      </div>
      {exams.length === 0 && <p className="fine">No exams counted down yet.</p>}
      <ul className="mem-list">
        {exams.map((x) => (
          <li key={x.id}>
            <span><strong>{x.name}</strong>{x.subject ? ` — ${x.subject}` : ""} · {x.exam_date} · {x.days_left === 0 ? "today!" : x.days_left === 1 ? "1 day left" : x.days_left > 1 ? `${x.days_left} days left` : `${-x.days_left} days ago`}</span>
            <span className="mem-actions">
              <button onClick={async () => { if (confirm(`Remove ${x.name}?`)) { await api.deleteExam(x.id).catch((e) => setMsg(e.message)); await loadStudy(); } }}>Remove</button>
            </span>
          </li>
        ))}
      </ul>

      <h3>Timetable</h3>
      <p className="fine">Your weekly study plan — 2-hour blocks work well, but any time range goes. In chat you can ask “what's on tomorrow?” and Aries will read this back.</p>
      <div className="mem-add">
        <select value={ttDay} onChange={(e) => setTtDay(Number(e.target.value))}>
          {["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].map((d, i) => (
            <option key={d} value={i}>{d}</option>
          ))}
        </select>
        <input type="time" value={ttStart} onChange={(e) => setTtStart(e.target.value)} aria-label="Start time" />
        <input type="time" value={ttEnd} onChange={(e) => setTtEnd(e.target.value)} aria-label="End time" />
        <input value={ttSubject} onChange={(e) => setTtSubject(e.target.value)} placeholder="Subject — e.g. Anatomy" />
        <button disabled={busy} onClick={async () => {
          if (!ttSubject.trim()) { setMsg("Give the slot a subject."); return; }
          setBusy(true);
          try {
            await api.addTimetable({ day: ttDay, start_time: ttStart, end_time: ttEnd, subject: ttSubject.trim() });
            setTtSubject("");
            setMsg("Slot added.");
            await loadStudy();
          } catch (e) { setMsg(e.message || "Could not add the slot."); }
          setBusy(false);
        }}>Add slot</button>
      </div>
      {timetable.length === 0 && <p className="fine">No slots yet.</p>}
      {["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].map((dayName, d) => {
        const slots = timetable.filter((t) => t.day === d);
        if (!slots.length) return null;
        return (
          <div key={dayName}>
            <p><strong>{dayName}</strong></p>
            <ul className="mem-list">
              {slots.map((t) => (
                <li key={t.id}>
                  <span>{t.start_time}{t.end_time ? `–${t.end_time}` : ""} · <strong>{t.subject}</strong>{t.notes ? ` — ${t.notes}` : ""}</span>
                  <span className="mem-actions">
                    <button onClick={async () => { if (confirm(`Remove ${t.subject} on ${dayName}?`)) { await api.deleteTimetable(t.id).catch((e) => setMsg(e.message)); await loadStudy(); } }}>Remove</button>
                  </span>
                </li>
              ))}
            </ul>
          </div>
        );
      })}

      <h3>Listen</h3>
      <p className="fine">Paste a lesson or summary and hear it read aloud — same narrator voice as talk-back. Download keeps it as an MP3 you can listen to on the go (up to about 4,000 characters at a time).</p>
      {!study?.voice_configured && <p className="fine">The narrator voice isn't set up yet — Listen uses your device's own voice for now, and the MP3 download needs the narrator voice.</p>}
      <textarea value={listenText} onChange={(e) => setListenText(e.target.value)} placeholder="Paste a lesson or summary here…" rows={5} />
      <button disabled={busy} onClick={() => { if (listenText.trim()) speak(listenText.trim(), true, (m) => setMsg(m)); }}>Listen</button>
      <button disabled={busy} onClick={async () => {
        if (!listenText.trim()) { setMsg("Type or paste the lesson first."); return; }
        setBusy(true);
        setMsg("");
        try {
          const blob = await api.studyAudio(listenText.trim());
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = "aries-lesson.mp3";
          document.body.appendChild(a);
          a.click();
          a.remove();
          URL.revokeObjectURL(url);
          setMsg("Audio downloaded.");
        } catch (e) {
          setMsg(e.message || "Could not make the audio.");
        }
        setBusy(false);
      }}>Download audio (.mp3)</button>
    </section>
  );
}

// Report an issue (Settings → More): anyone can tell the admin
// something is wrong, in plain words. The engine, app version and
// screen are attached automatically — nobody has to type them.
// The user also sees their own past reports and whether each one
// is fixed yet.
function ReportIssue() {
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [mine, setMine] = useState(null);
  const [sent, setSent] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState("");
  const loadMine = useCallback(async () => {
    try { setMine((await api.myReports()).reports || []); } catch { setMine([]); }
  }, []);
  useEffect(() => { loadMine(); }, [loadMine]);
  useEffect(() => {
    api.health().then((h) => setVersion(h.version || "")).catch(() => {});
  }, []);
  async function send() {
    if (!title.trim() || !body.trim()) {
      setErr("Give it a short title and say what happened.");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      await api.submitReport(title.trim(), body.trim(), {
        engine: getEngine(),
        screen: "Settings → More",
        app_version: version || undefined,
      });
      setTitle("");
      setBody("");
      setSent("Thanks — Epsilon will see this.");
      await loadMine();
    } catch (e) {
      setErr(e.message || "Could not send the report.");
    }
    setBusy(false);
  }
  return (
    <section>
      <h3>Report an issue</h3>
      <p className="fine">Something wrong? Tell Epsilon — what happened, and what you were doing when it happened.</p>
      <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Short title — e.g. Mini mode won't open" />
      <textarea value={body} onChange={(e) => setBody(e.target.value)} placeholder="What happened? What were you doing?" rows={3} />
      <button disabled={busy} onClick={send}>Send report</button>
      {sent && <p className="notice">{sent}</p>}
      {err && <p className="notice">{err}</p>}
      {(mine || []).length > 0 && (
        <>
          <h3>Your reports</h3>
          <ul className="report-list">
            {mine.map((r) => (
              <li key={r.id}>
                <span><strong>{r.title}</strong>{r.created_at ? ` · ${new Date(r.created_at).toLocaleDateString()}` : ""}</span>
                <span>{r.status === "resolved" ? "Fixed" : "Open"}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

// Reports inbox (Settings → More, admin only): every issue anyone
// reported, newest first, with who sent it and when. Resolve marks
// it fixed — the reporter sees "Fixed" on their side. Delete
// removes it for good.
function ReportsInbox() {
  const [reports, setReports] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const loadReports = useCallback(async () => {
    try {
      setErr("");
      setReports((await api.adminReports()).reports || []);
    } catch (e) {
      setErr(e.message || "Could not load reports.");
    }
  }, []);
  useEffect(() => { loadReports(); }, [loadReports]);
  const openCount = (reports || []).filter((r) => r.status === "open").length;
  async function resolve(id, status) {
    setBusy(true);
    try { await api.adminResolveReport(id, status); await loadReports(); }
    catch (e) { setErr(e.message); }
    setBusy(false);
  }
  async function remove(id) {
    if (!confirm("Delete this report? It goes away for good.")) return;
    setBusy(true);
    try { await api.adminDeleteReport(id); await loadReports(); }
    catch (e) { setErr(e.message); }
    setBusy(false);
  }
  return (
    <section>
      <h3>Reports</h3>
      <p className="fine">{reports === null ? "Loading…" : `${openCount} open · ${reports.length} total`}</p>
      {err && <p className="notice">{err}</p>}
      <ul className="report-list">
        {(reports || []).map((r) => (
          <li key={r.id}>
            <span>
              <strong>{r.reporter}</strong>
              {r.created_at ? ` · ${new Date(r.created_at).toLocaleString()}` : ""}
              {r.context?.engine ? ` · ${r.context.engine === "local" ? "on this PC" : "in the cloud"}` : ""}
              <br />
              <strong>{r.title}</strong> — {r.body}
            </span>
            <span>
              {r.status === "open"
                ? <button disabled={busy} onClick={() => resolve(r.id, "resolved")}>Resolve</button>
                : <button disabled={busy} onClick={() => resolve(r.id, "open")}>Reopen</button>}
              <button disabled={busy} onClick={() => remove(r.id)}>Delete</button>
            </span>
          </li>
        ))}
      </ul>
      {(reports || []).length === 0 && reports !== null && <p className="fine">No reports yet.</p>}
      <button disabled={busy} onClick={loadReports}>Refresh</button>
    </section>
  );
}

// Voice self-test (Settings → Aries): checks each voice path one by
// one and says plainly what works and what doesn't, instead of
// leaving the user guessing why the mic or talk-back is quiet. The
// microphone test asks the browser for the mic — that prompt is the
// test, and the stream is stopped straight away.
function VoiceSelfTest({ elevenConfigured, elevenDefaultName }) {
  const [results, setResults] = useState(null);
  const [running, setRunning] = useState(false);

  async function run() {
    setRunning(true);
    const r = {};
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    r.recognition = SR
      ? { ok: true, text: "Speech recognition is available in this browser — dictation and the wake phrase can work." }
      : { ok: false, text: "No speech recognition in this browser — dictation and the wake phrase can't work here. Chrome on Android or desktop works; the Muse preview frame does not." };
    try {
      if (navigator.permissions?.query) {
        const st = await navigator.permissions.query({ name: "microphone" });
        r.mic = st.state === "granted"
          ? { ok: true, text: "Microphone permission: granted." }
          : st.state === "denied"
            ? { ok: false, text: "Microphone permission: blocked for this site. Allow it in the browser's site settings, then test again." }
            : { ok: null, text: "Microphone permission: not decided yet — the mic test below will ask." };
      } else {
        r.mic = { ok: null, text: "This browser doesn't report microphone permission — the mic test below will tell you." };
      }
    } catch {
      r.mic = { ok: null, text: "Microphone permission couldn't be checked in this browser." };
    }
    try {
      if (navigator.mediaDevices?.getUserMedia) {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((t) => t.stop());
        r.micLive = { ok: true, text: "Microphone test: the mic opened fine — Aries can hear you." };
      } else {
        r.micLive = { ok: false, text: "Microphone test: this browser gives no microphone access." };
      }
    } catch (e) {
      r.micLive = {
        ok: false,
        text: e?.name === "NotAllowedError"
          ? "Microphone test: blocked. Allow the microphone for this site in the browser's site settings, then test again."
          : "Microphone test failed — try again.",
      };
    }
    try {
      const vs = ("speechSynthesis" in window) ? window.speechSynthesis.getVoices() || [] : [];
      const en = vs.filter((v) => /^en/i.test(v.lang || ""));
      r.voices = vs.length
        ? { ok: true, text: `Talk-back voices: ${en.length} English voice(s) on this device (${vs.length} total).` }
        : { ok: false, text: "Talk-back voices: none loaded yet — close Settings and reopen it; voices load a moment after the page opens." };
    } catch {
      r.voices = { ok: false, text: "Talk-back voices: speech synthesis isn't available in this browser." };
    }
    r.eleven = elevenConfigured
      ? { ok: true, text: `Narrator voice: set up — Aries talks back with ${elevenDefaultName || "Adam"}.` }
      : { ok: false, text: "Narrator voice: not set up — talk-back uses the device's voices." };
    setResults(r);
    setRunning(false);
  }

  const rows = results ? [
    ["Speech recognition", results.recognition],
    ["Microphone permission", results.mic],
    ["Microphone test", results.micLive],
    ["Talk-back voices", results.voices],
    ["Narrator voice", results.eleven],
  ] : [];

  return (
    <div className="voice-test">
      <h3>Voice self-test</h3>
      <p className="fine">Checks the microphone, recognition and talk-back, and says plainly what works. The microphone test asks the browser for the mic — that prompt is the test.</p>
      <button disabled={running} onClick={run}>{running ? "Testing…" : "Run voice test"}</button>
      {rows.map(([label, res]) => (
        <p key={label} className="test-row">
          <span className={res.ok === true ? "ok" : res.ok === false ? "bad" : ""}>
            {res.ok === true ? "✓ " : res.ok === false ? "✗ " : "• "}
          </span>
          <span><strong>{label}:</strong> {res.text}</span>
        </p>
      ))}
    </div>
  );
}


// Chat history, decluttered: search, newest first, 20 at a time,
// long messages collapsed until tapped. Was one giant wall of text.
function HistoryList({ messages, onClear }) {
  const [q, setQ] = useState("");
  const [shown, setShown] = useState(20);
  const [openId, setOpenId] = useState(null);
  const all = [...messages].reverse().filter(
    (m) => !q || m.content.toLowerCase().includes(q.toLowerCase()));
  return (
    <details className="set-group">
      <summary>Chat history ({messages.length})</summary>
      <input value={q} onChange={(e) => { setQ(e.target.value); setShown(20); }}
        placeholder="Search history…" aria-label="Search chat history" />
      <div className="history">
        {all.slice(0, shown).map((m) => {
          const long = m.content.length > 220;
          const open = openId === m.id;
          return (
            <div key={m.id} className={`hist-msg ${m.role}`}
              onClick={() => long && setOpenId(open ? null : m.id)}>
              <strong>{m.role === "user" ? "You" : "Aries"}:</strong>{" "}
              {long && !open ? m.content.slice(0, 220) + "… (tap to expand)" : m.content}
              {open && m.sources?.length > 0 && <Sources sources={m.sources} />}
            </div>
          );
        })}
        {all.length === 0 && <p className="fine">Nothing matches.</p>}
      </div>
      {all.length > shown && (
        <button className="pill" onClick={() => setShown((n) => n + 30)}>
          Show older ({all.length - shown} more)
        </button>
      )}
      <button onClick={onClear}>Clear chat history</button>
    </details>
  );
}

function MoreSheet({ data, user, onLogout, tab, setTab, onClose, useSearch, setUseSearch, talkBack, setTalkBack, wakeOn, setWakeOn, clapOn, setClapOn, grain, setGrain, onBurst, elevenVoices, elevenConfigured, elevenDefaultId, elevenDefaultName }) {
  const [person, setPerson] = useState(data.personality);
  const [profile, setProfile] = useState(data.profile);
  const [memText, setMemText] = useState("");
  const [memFilter, setMemFilter] = useState("");
  const [taskTitle, setTaskTitle] = useState("");
  const [taskDue, setTaskDue] = useState("");
  const [shotFile, setShotFile] = useState(null);
  const [shotQ, setShotQ] = useState("");
  const [shotDesc, setShotDesc] = useState("");
  const [faceFile, setFaceFile] = useState(null);
  const [facePin, setFacePin] = useState("");
  const [msg, setMsg] = useState("");
  const [perms, setPerms] = useState(data.permissions);
  const [memShown, setMemShown] = useState(15);

  const memories = (data.memories || []).filter((m) =>
    !memFilter || m.text.toLowerCase().includes(memFilter.toLowerCase())
  );

  async function savePerson() {
    await api.savePersonality(person);
    setMsg("Personality saved.");
  }
  async function resetSoul() {
    const cleared = { ...person, soul: "" };
    setPerson(cleared);
    await api.savePersonality(cleared);
    setMsg("Back to the usual Aries.");
  }
  async function saveProfile() {
    await api.saveProfile(profile);
    setMsg("Profile saved.");
  }
  async function addMem() {
    if (!memText.trim()) return;
    await api.addMemory(memText.trim(), "general");
    setMemText("");
    setMsg("Memory saved.");
    onClose();
  }
  async function addTask() {
    if (!taskTitle.trim()) return;
    await api.addTask({ title: taskTitle.trim(), due_at: taskDue || null });
    setTaskTitle("");
    setTaskDue("");
    setMsg("Task added.");
    onClose();
  }
  async function describeShot() {
    if (!shotFile) { setMsg("Choose an image first."); return; }
    setMsg("Looking at the image…");
    try {
      const r = await api.describeScreenshot(shotFile, shotQ, true);
      setShotDesc(r.description);
      setMsg("");
    } catch (e) { setMsg(e.message); }
  }
  async function enroll() {
    if (!faceFile) { setMsg("Choose a photo of your face first."); return; }
    setMsg("Enrolling…");
    try {
      await api.enrollFace(faceFile, profile.name, facePin);
      setMsg("Face enrolled. Face login is on.");
    } catch (e) { setMsg(e.message); }
  }

  const tabs = ["aries", "memory", "study", "skills", "more", "connections"];
  return (
    <div className="more-sheet" role="dialog" aria-label="Settings and more">
      <div className="more-head">
        <h2>Settings / More</h2>
        <button onClick={onClose}>Close ✕</button>
      </div>
      <div className="more-tabs">
        {tabs.map((t) => (
          <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
            {t[0].toUpperCase() + t.slice(1)}
          </button>
        ))}
      </div>
      {msg && <p className="notice">{msg}</p>}

      {tab === "aries" && (<>
        <details className="set-group"><summary>Personality</summary>
          <label>Voice
            <select value={person.voice} onChange={(e) => setPerson({ ...person, voice: e.target.value })}>
              {["companion", "mentor", "hype", "calm"].map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
          </label>
          {["warmth", "directness", "humour"].map((k) => (
            <label key={k}>{k} — {person[k]}
              <input type="range" min="0" max="100" value={person[k]}
                onChange={(e) => setPerson({ ...person, [k]: Number(e.target.value) })} />
            </label>
          ))}
          <label>Character notes
            <textarea value={person.notes} onChange={(e) => setPerson({ ...person, notes: e.target.value })}
              placeholder="How should Aries act?" rows="3" />
          </label>
          <h3>How Aries is for you</h3>
          <p className="fine">This is your own Aries. Write here how you want Aries to be for you — how it talks, what it calls you, what matters to it. Leave it blank and you get the usual Aries. Nobody else sees what you write here.</p>
          <label>Your Aries
            <textarea value={person.soul || ""} onChange={(e) => setPerson({ ...person, soul: e.target.value })}
              placeholder="e.g. Talk to me like a close friend. Call me by my name. Keep answers short unless I ask for more." rows="5" />
          </label>
          <button onClick={savePerson}>Save personality</button>
          <button onClick={resetSoul}>Reset to default</button>
          </details>
          <details className="set-group"><summary>Profile</summary>
          <label>Name <input value={profile.name} onChange={(e) => setProfile({ ...profile, name: e.target.value })} /></label>
          <label>Call me <input value={profile.call_name} onChange={(e) => setProfile({ ...profile, call_name: e.target.value })} /></label>
          <label>About me
            <textarea value={profile.about} onChange={(e) => setProfile({ ...profile, about: e.target.value })} rows="3" />
          </label>
          <button onClick={saveProfile}>Save profile</button>
          <VoicePicker
            elevenVoices={elevenVoices}
            elevenConfigured={elevenConfigured}
            elevenDefaultId={elevenDefaultId}
            elevenDefaultName={elevenDefaultName}
          />
          </details>
          <details className="set-group"><summary>Talk &amp; search</summary>
          <div className="toggle-row">
            <button className="pill" type="button" aria-pressed={talkBack} onClick={() => setTalkBack((v) => !v)}>
              Talk back
            </button>
            <button className="pill" type="button" aria-pressed={wakeOn} onClick={() => setWakeOn((v) => !v)}>
              Wake phrase (“Hey Aries”)
            </button>
            <button className="pill" type="button" aria-pressed={clapOn} onClick={() => setClapOn((v) => !v)}>
              Clap twice to wake
            </button>
            <button className="pill" type="button" aria-pressed={useSearch} onClick={() => setUseSearch((v) => !v)}>
              Search the web
            </button>
          </div>
          <p className="fine">Talk back reads Aries' replies aloud. Wake phrase listens for “Hey Aries”; clap twice also wakes Aries. Web search is on — Aries checks live info for each answer. Turn it off to answer from what it already knows.</p>
          <VoiceSelfTest elevenConfigured={elevenConfigured} elevenDefaultName={elevenDefaultName} />
        </details>
      </>)}

      {tab === "memory" && (<>
        <details className="set-group"><summary>Memory vault</summary>
          <input value={memFilter} onChange={(e) => setMemFilter(e.target.value)} placeholder="Filter memories…" />
          <div className="mem-add">
            <input value={memText} onChange={(e) => setMemText(e.target.value)} placeholder="Teach Aries something…" />
            <button onClick={addMem}>Remember</button>
          </div>
          <div className="mem-add">
            <label className="fine">Import memories from a file:</label>
            <input type="file" accept=".md,.txt" onChange={async (e) => {
              const f = e.target.files && e.target.files[0];
              if (!f) return;
              if (!confirm("Import the memories in this file into your account? They stay in your account only.")) { e.target.value = ""; return; }
              try {
                const res = await api.importMemories(f);
                setMsg(`Imported ${res.imported} memories into your account.`);
              } catch (err) {
                setMsg(`Import failed: ${err.message}`);
              }
              e.target.value = "";
              onClose();
            }} />
          </div>
          <ul className="mem-list">
            {memories.slice(0, memShown).map((m) => (
              <li key={m.id} className={m.pending ? "pending" : ""}>
                <span>{m.pending ? "⏳ Awaiting approval — " : ""}{m.pinned ? "📌 " : ""}{m.text}</span>
                <span className="mem-actions">
                  {m.pending && <button onClick={() => api.approveMemory(m.id).then(onClose)}>Approve</button>}
                  <button onClick={() => api.pinMemory(m.id).then(onClose)}>{m.pinned ? "Unpin" : "Pin"}</button>
                  <button onClick={() => { if (confirm("Forget this memory?")) api.deleteMemory(m.id).then(onClose); }}>Forget</button>
                </span>
              </li>
            ))}
          </ul>
          {memories.length > memShown && (
            <button className="pill" onClick={() => setMemShown((n) => n + 25)}>
              Show more memories ({memories.length - memShown} hidden)
            </button>
          )}
          {memories.length === 0 && <p>No memories yet. Aries learns from your chats on its own — or teach it something above.</p>}
          </details>
          <details className="set-group"><summary>About you — from Aries' memory file</summary>
          <p className="fine">Your own file, kept by Aries from what it learns about you in chat. Only you can see it.</p>
          {data.memory_file ? (
            <div className="memory-file">{data.memory_file}</div>
          ) : (
            <p className="fine">Nothing here yet.</p>
          )}
          {data.memory_file && (
            <button onClick={async () => {
              try {
                await api.downloadMemoryFile();
              } catch (err) {
                setMsg(`Download failed: ${err.message}`);
              }
            }}>
              Download my memory file
            </button>
          )}
          <HistoryList messages={data.messages || []} onClear={async () => { if (confirm("Clear all chat history?")) { await api.clearChat(true); onClose(); } }} />
        </details>
      </>)}

      {tab === "study" && <StudySection />}

      {tab === "skills" && <SkillsSection />}

      {tab === "more" && (
        <>
        <details className="set-group"><summary>Account</summary>
          <p>Signed in as <strong>{user?.username}</strong>. Your chats, memories and tasks are yours alone.</p>
          <button onClick={onLogout}>Log out</button>
        </details>
        <ReportIssue />
        {user?.role === "admin" && <ReportsInbox />}
        {user?.role === "admin" && <AdminPanel />}
        <details className="set-group"><summary>Veil</summary>
          <p className="fine">The veil is the dithered grain over the mountains. Tap the veil itself for a burst, or use these.</p>
          <div className="grain-group" role="group" aria-label="Veil grain">
            <button className="pill" type="button" aria-pressed={grain === "fine"} onClick={() => setGrain("fine")}>
              Fine grain
            </button>
            <button className="pill" type="button" aria-pressed={grain === "coarse"} onClick={() => setGrain("coarse")}>
              Coarse grain
            </button>
          </div>
          <button className="pill" type="button" onClick={onBurst}>
            Release a burst
          </button>
        </details>
        <details className="set-group"><summary>Tasks &amp; reminders</summary>
          <div className="task-add">
            <input value={taskTitle} onChange={(e) => setTaskTitle(e.target.value)} placeholder="New task…" />
            <input type="datetime-local" value={taskDue} onChange={(e) => setTaskDue(e.target.value)} />
            <button onClick={addTask}>Add</button>
          </div>
          <ul className="task-list">
            {(data.tasks || []).map((t) => (
              <li key={t.id} className={t.done ? "done" : ""}>
                <span>{t.done ? "✓ " : ""}{t.title}{t.due_at ? ` — due ${new Date(t.due_at).toLocaleString()}` : ""}</span>
                <span>
                  <button onClick={() => api.toggleTask(t.id).then(onClose)}>{t.done ? "Undo" : "Done"}</button>
                  <button onClick={() => { if (confirm("Delete this task?")) api.deleteTask(t.id).then(onClose); }}>Delete</button>
                </span>
              </li>
            ))}
          </ul>
          <p className="fine">Tip: in chat, say “remind me to call Mum tomorrow at 9am” and Aries saves it.</p>
        </details>

        <details className="set-group"><summary>Permissions</summary>
          <p className="fine">Aries asks before anything sensitive. Setting something to “Never” blocks it completely.</p>
          {Object.entries(perms).map(([cap, setting]) => (
            <label key={cap}>{PERM_LABELS[cap] || cap}
              <select
                value={setting}
                onChange={async (e) => {
                  const s = e.target.value;
                  await api.savePermission(cap, s);
                  setPerms({ ...perms, [cap]: s });
                }}
              >
                <option value="ask">Ask me</option>
                <option value="always">Always allow</option>
                <option value="never">Never</option>
              </select>
            </label>
          ))}
        </details>

        <details className="set-group"><summary>Face ID &amp; Voice ID</summary>
          <p>Status: {data.face?.enrolled ? "Enrolled" : "Not enrolled"}</p>
          <input type="file" accept="image/*" onChange={(e) => setFaceFile(e.target.files[0])} />
          <input type="password" value={facePin} onChange={(e) => setFacePin(e.target.value)} placeholder="Unlock PIN (optional)" />
          <button onClick={enroll}>Enroll my face</button>
          <BiometricPanel data={data} name={profile.name} pin={facePin} onMsg={setMsg} />
          {data.face?.enrolled && <button onClick={() => { if (confirm("Remove face enrollment?")) api.removeFace().then(onClose); }}>Remove enrollment</button>}
          <p className="fine">Face login is a convenience lock, not high security. Set a PIN as a backup way to unlock.</p>
        </details>

        <details className="set-group"><summary>Screenshot</summary>
          <p className="fine">Aries asks permission before reading any image.</p>
          <input type="file" accept="image/*" onChange={(e) => setShotFile(e.target.files[0])} />
          <input value={shotQ} onChange={(e) => setShotQ(e.target.value)} placeholder="Ask about the image (optional)" />
          <button onClick={describeShot}>Describe this image</button>
          {shotDesc && <div className="shot-desc"><p>{shotDesc}</p></div>}
        </details>

        <details className="set-group"><summary>PC app &amp; transfer</summary>
          <p>The desktop app is the same Aries, installed on your PC. It fills
            the full screen when activated, is freely resizable, and tapping
            the bot drops it into mini mode floating bottom-right, just
            above the taskbar. On your PC, your chats and memories stay on
            your PC — the cloud is only a backup.</p>
          <p><strong>Engine key:</strong> on this PC it's saved securely on your
            PC; in the cloud you never have to think about it. Aries is private
            to Epsilon and Kelfy only — never commercial.</p>
          <a className="download-btn" href="https://github.com/Epsilon-Odinson/Aries/releases/download/v0.9.0-desktop/Aries-Setup.exe">Download for Windows (Installer)</a>
          <p style={{ marginTop: "8px" }}>The installer sets up Aries, offers a desktop shortcut and a taskbar pin. Prefer the portable single file instead? Get <a href="https://github.com/Epsilon-Odinson/Aries/releases/download/v0.9.0-desktop/Aries.exe">Aries.exe</a>.</p>
        </details>

        {isDesktop && <DesktopSection />}
        </>
      )}

      {tab === "connections" && <ConnectionsSection />}
    </div>
  );
}

function SetupWizard({ onDone, onSkip }) {
  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [voice, setVoice] = useState("companion");
  const [perms, setPerms] = useState({ web_search: "ask", save_memory: "ask", microphone: "ask" });
  const steps = ["Welcome", "Who you are", "Voice", "Permissions"];
  async function finish() {
    await api.saveProfile({ name, call_name: name, about: "" }).catch(() => {});
    await api.savePersonality({ voice, warmth: 70, directness: 60, humour: 50, notes: "" }).catch(() => {});
    for (const [cap, setting] of Object.entries(perms)) {
      await api.savePermission(cap, setting).catch(() => {});
    }
    onDone();
  }
  return (
    <div className="wizard" role="dialog" aria-label="Setup wizard">
      <div className="wizard-card">
        <h2>Welcome to Aries</h2>
        <p className="fine">Step {step + 1} of {steps.length}: {steps[step]}</p>
        <p className="fine">Setup never asks for any keys — they stay out of the app entirely.</p>
        {step === 1 && (
          <label>What should Aries call you?
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Your name" />
          </label>
        )}
        {step === 2 && (
          <label>Pick a voice
            <select value={voice} onChange={(e) => setVoice(e.target.value)}>
              {["companion", "mentor", "hype", "calm"].map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
          </label>
        )}
        {step === 3 && (
          <div>
            <p>Permission defaults — change any of these later in Settings → More.</p>
            {Object.entries(perms).map(([cap, s]) => (
              <label key={cap}>{PERM_LABELS[cap] || cap}
                <select value={s} onChange={(e) => setPerms({ ...perms, [cap]: e.target.value })}>
                  <option value="ask">Ask me</option>
                  <option value="always">Always allow</option>
                  <option value="never">Never</option>
                </select>
              </label>
            ))}
          </div>
        )}
        <div className="wizard-actions">
          <button onClick={onSkip}>Skip setup</button>
          {step > 0 && <button onClick={() => setStep(step - 1)}>Back</button>}
          {step < steps.length - 1
            ? <button onClick={() => setStep(step + 1)}>Next</button>
            : <button onClick={finish}>Finish — Aries active. Ready to cook.</button>}
        </div>
      </div>
    </div>
  );
}
