// Tiny fetch wrapper for the Aries backend.
// In production the backend serves this app, so /api is relative.
// In dev, VITE_API_URL can point at http://localhost:8000.
// In the desktop shell (Electron) the page is a LOCAL file, so there
// is no relative /api — window.ariesDesktop (set by the shell's
// preload) gives the local Python service address and the cloud API
// address, and the app picks an engine:
//
// - "cloud": the Render backend (aries-ahvo.onrender.com), the same
//   one the website uses. The DEFAULT on the desktop too when no
//   engine preference is stored: the cloud already has the engine
//   and voice keys set up, so a fresh user signs up and everything
//   just works — nobody has to paste a key.
// - "local" (desktop only, opt-in): the full backend runs on this
//   PC — chat, memory, tasks, voice, face login, everything —
//   against a local database in ~/.aries. The local service IS the
//   backend; the cloud is not involved. Picked explicitly, in
//   Settings or on the sign-in screen; it needs the user's own keys.
//
// The engine is stored per device in localStorage ("ariesEngine").
// Each engine has its own session token ("ariesToken" for the cloud,
// "ariesTokenLocal" for this PC) — the local and cloud accounts are
// separate accounts, so one token can never be sent to the other.
const DESK =
  (typeof window !== "undefined" && window.ariesDesktop) || null;
export const isDesktop = !!DESK;
const CLOUD_BASE = DESK ? DESK.cloudApi : import.meta.env.VITE_API_URL || "";
const ENGINE_KEY = "ariesEngine";

export function getEngine() {
  if (!DESK) return "local"; // PC app only — no website engine
  try {
    const e = window.localStorage.getItem(ENGINE_KEY);
    if (e === "local") return e;
  } catch { /* ignore */ }
  // PC app only (2026-12-17): default is this PC. A stored cloud
  // preference from the old website era is ignored on purpose.
  return "local";
}
export function setEngine(mode) {
  try {
    window.localStorage.setItem(ENGINE_KEY, mode === "cloud" ? "cloud" : "local");
  } catch { /* ignore */ }
}
// Short label for the UI: where this session's data lives.
export function engineLabel() {
  return getEngine() === "local" ? "on this PC" : "in the cloud";
}
function apiBase() {
  if (!DESK) return CLOUD_BASE;
  if (getEngine() === "local" && DESK.localApi) return DESK.localApi;
  return DESK.cloudApi;
}
export function getApiBase() {
  return apiBase();
}
// A fetch that failed before any HTTP status came back (service down,
// no network) — as opposed to a 401/403/503 from a live server.
export function isNetworkError(err) {
  return !!err && typeof err.status === "undefined";
}

// Accounts: the session token lives in localStorage and rides on
// every API call as Authorization: Bearer. The server rejects any
// data call without a live token (401) and scopes every row to the
// signed-in account — Epsilon's chats and memories are his, Kelfy's
// are hers. OAuth connect opens a new tab, which cannot send a
// header, so the token travels as ?token= on that one same-origin
// URL only — it is never forwarded to Google or Spotify.
function tokenKey() {
  return getEngine() === "local" && DESK ? "ariesTokenLocal" : "ariesToken";
}
export function getToken() {
  try { return window.localStorage.getItem(tokenKey()) || null; } catch { return null; }
}
export function setToken(token) {
  try {
    if (token) window.localStorage.setItem(tokenKey(), token);
    else window.localStorage.removeItem(tokenKey());
  } catch { /* ignore */ }
}
function authHeaders() {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

async function call(path, opts = {}) {
  const res = await fetch(`${apiBase()}${path}`, {
    headers: { "Content-Type": "application/json", ...authHeaders(), ...(opts.headers || {}) },
    ...opts,
  });
  const text = await res.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    const err = new Error(data.detail || `Request failed (${res.status})`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

// Local service (desktop shell only): PC control, microphone, wake
// phrase. These never run on the web — the functions throw a plain
// error there so a desktop-only call can never silently do nothing.
async function localCall(path, opts = {}) {
  if (!DESK || !DESK.localApi) {
    throw new Error("That only works in the desktop app.");
  }
  const res = await fetch(`${DESK.localApi}${path}`, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const text = await res.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    data = { ok: false, error: text };
  }
  if (!res.ok || data.ok === false) {
    throw new Error(data.error || data.why || `Local service failed (${res.status})`);
  }
  return data;
}

export const local = {
  // The sidecar may take a moment to start; health says if it is up.
  health: () => localCall("/health"),
  micAvailable: () => localCall("/mic/available"),
  // One dictation. Returns {text} or {heard: false}; throws a plain
  // error when the mic is unusable — the shell stays open either way.
  listen: (timeout = 12) =>
    localCall("/mic/listen", {
      method: "POST",
      body: JSON.stringify({ timeout }),
    }),
  wakeStart: () => localCall("/mic/wake/start", { method: "POST" }),
  wakeStop: () => localCall("/mic/wake/stop", { method: "POST" }),
  wakePoll: () => localCall("/mic/wake/poll"),
  // PC flow: local NVIDIA LLM plans the steps; the app confirms them,
  // then executes. Returns {is_pc, reply, steps, lines, destructive,
  // needs_key, needs_pc}.
  localChat: (message) =>
    localCall("/local/chat", {
      method: "POST",
      body: JSON.stringify({ message }),
    }),
  pcDescribe: (steps) =>
    localCall("/local/pc/describe", {
      method: "POST",
      body: JSON.stringify({ steps }),
    }),
  pcExecute: (steps) =>
    localCall("/local/pc/execute", {
      method: "POST",
      body: JSON.stringify({ steps }),
    }),
  pcEnabled: () => localCall("/local/pc/enabled"),
  setPcEnabled: (enabled) =>
    localCall("/local/pc/enabled", {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  keyStatus: () => localCall("/local/key/status"),
  saveKey: (key) =>
    localCall("/local/key", {
      method: "POST",
      body: JSON.stringify({ key }),
    }),
  // ElevenLabs voice key for talk-back on this PC (optional — without
  // it talk-back uses the device's built-in voices).
  elevenKeyStatus: () => localCall("/local/elevenlabs/key/status"),
  saveElevenKey: (key) =>
    localCall("/local/elevenlabs/key", {
      method: "POST",
      body: JSON.stringify({ key }),
    }),
};

export const api = {
  health: () => call("/api/health"),
  // Accounts. register/login return {token, user}; the caller stores
  // the token with setToken(). me() 401s when the token is dead.
  register: (username, password, transfer_code = "") =>
    call("/api/auth/register", { method: "POST", body: JSON.stringify({ username, password, transfer_code }) }),
  // Horus — God's Eye View public OSINT feeds (any account).
  horusFeeds: () => call("/api/horus/feeds"),
  login: (username, password) =>
    call("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  logout: () => call("/api/auth/logout", { method: "POST", body: JSON.stringify({}) }),
  me: () => call("/api/auth/me"),
  // Admin only (the account holding the admin username).
  adminUsers: () => call("/api/admin/users"),
  adminDeleteUser: (username) =>
    call(`/api/admin/users/${encodeURIComponent(username)}`, { method: "DELETE" }),
  // Issue reports (Settings → More). Anyone signed in can file one
  // and see their own; only the admin sees everyone's.
  submitReport: (title, body, context) =>
    call("/api/reports", { method: "POST", body: JSON.stringify({ title, body, context }) }),
  myReports: () => call("/api/reports/mine"),
  adminReports: () => call("/api/admin/reports"),
  adminResolveReport: (id, status) =>
    call(`/api/admin/reports/${id}/resolve${status ? `?status=${status}` : ""}`, { method: "POST" }),
  adminDeleteReport: (id) =>
    call(`/api/admin/reports/${id}`, { method: "DELETE" }),
  state: () => call("/api/state"),
  // ElevenLabs voices on the server. 503 when the voice key is not set.
  voices: () => call("/api/voices"),
  // Talk-back audio as an MP3 blob. Throws on 503 (not configured) or
  // any ElevenLabs error — the caller falls back to browser voices.
  tts: async (text, voiceId) => {
    const res = await fetch(`${apiBase()}/api/tts`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({ text, voice_id: voiceId || undefined }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      const err = new Error(data.detail || `Voice failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return res.blob();
  },
  chat: (message, useSearch, consent) =>
    call("/api/chat", {
      method: "POST",
      body: JSON.stringify({ message, use_search: useSearch, consent }),
    }),
  // Streaming chat (SSE, Hermes Athena pattern): the reply arrives as
  // content events so the UI can show the first words immediately
  // instead of waiting for the whole reply. Resolves to the same
  // shape as api.chat (ChatOut) once the done event lands, so the
  // caller treats both paths identically. onToken(text) is called for
  // every content chunk. Rejects on an error event, on a failed fetch,
  // or when the browser cannot read a response stream — the caller
  // falls back to the plain JSON chat in those cases.
  chatStream: async (message, useSearch, consent, onToken) => {
    const res = await fetch(`${apiBase()}/api/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({ message, use_search: useSearch, consent }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      const err = new Error(data.detail || `Stream failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    if (!res.body || typeof res.body.getReader !== "function") {
      throw new Error("This browser cannot read a streaming reply");
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    let reply = "";
    let done = null;
    const handleEvent = (payload) => {
      if (payload.type === "content") {
        const text = payload.text || "";
        reply += text;
        if (onToken) onToken(text);
      } else if (payload.type === "done") {
        done = payload;
      } else if (payload.type === "error") {
        const err = new Error(payload.detail || "Chat stream failed");
        err.status = payload.status;
        throw err;
      }
    };
    try {
      for (;;) {
        const { value, done: readerDone } = await reader.read();
        if (value) buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const raw = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          for (const line of raw.split("\n")) {
            if (!line.startsWith("data:")) continue;
            const text = line.slice(5).trim();
            if (!text) continue;
            try {
              handleEvent(JSON.parse(text));
            } catch {
              // A malformed event line is skipped, never fatal.
            }
          }
        }
        if (readerDone) break;
      }
    } finally {
      try { await reader.cancel(); } catch { /* already closed */ }
    }
    if (done) {
      return {
        reply: done.reply ?? reply,
        sources: done.sources || [],
        searched: !!done.searched,
        pending_memory: done.pending_memory || null,
        task_added: done.task_added || null,
        needs_permission: done.needs_permission || null,
        download: done.download || null,
      };
    }
    // Stream ended without a done event — the text so far is the reply.
    if (reply) {
      return {
        reply,
        sources: [],
        searched: false,
        pending_memory: null,
        task_added: null,
        needs_permission: null,
        download: null,
      };
    }
    throw new Error("Chat stream ended with no reply");
  },
  clearChat: (consent) =>
    call("/api/chat/clear", { method: "POST", body: JSON.stringify({ consent }) }),
  saveProfile: (profile) =>
    call("/api/profile", { method: "POST", body: JSON.stringify(profile) }),
  savePersonality: (p) =>
    call("/api/personality", { method: "POST", body: JSON.stringify(p) }),
  addMemory: (text, category) =>
    call("/api/memories", { method: "POST", body: JSON.stringify({ text, category }) }),
  approveMemory: (id) => call(`/api/memories/${id}/approve`, { method: "POST" }),
  pinMemory: (id) => call(`/api/memories/${id}/pin`, { method: "POST" }),
  deleteMemory: (id) => call(`/api/memories/${id}`, { method: "DELETE" }),
  importMemories: (file) => {
    const form = new FormData();
    form.append("file", file);
    form.append("consent", "true");
    return api.upload("/api/memories/import", form);
  },
  // The signed-in user's own memory file, as a download.
  downloadMemoryFile: async () => {
    const res = await fetch(`${apiBase()}/api/memories/file`, {
      headers: { ...authHeaders() },
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || `Download failed (${res.status})`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "aries-memory.md";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
  // Study skill (Settings → Study): the user's own files, Anki
  // cards, summaries, exam countdowns and audio lessons. All scoped
  // to the signed-in account by the server.
  study: () => call("/api/study"),
  uploadMaterial: (file) => {
    const form = new FormData();
    form.append("file", file);
    return api.upload("/api/study/materials", form);
  },
  deleteMaterial: (id) =>
    call(`/api/study/materials/${id}`, { method: "DELETE" }),
  makeAnki: (materialId, topic) =>
    call("/api/study/anki", {
      method: "POST",
      body: JSON.stringify({ material_id: materialId || null, topic: topic || "" }),
    }),
  deleteAnkiSet: (id) => call(`/api/study/sets/${id}`, { method: "DELETE" }),
  summarizeMaterial: (materialId, text) =>
    call("/api/study/summarize", {
      method: "POST",
      body: JSON.stringify({ material_id: materialId || null, text: text || "" }),
    }),
  addExam: (exam) =>
    call("/api/study/exams", { method: "POST", body: JSON.stringify(exam) }),
  deleteExam: (id) => call(`/api/study/exams/${id}`, { method: "DELETE" }),
  // Weekly study timetable (Settings → Study).
  timetable: () => call("/api/study/timetable"),
  addTimetable: (slot) =>
    call("/api/study/timetable", { method: "POST", body: JSON.stringify(slot) }),
  deleteTimetable: (id) => call(`/api/study/timetable/${id}`, { method: "DELETE" }),
  // Free skills (Settings → Skills): money, savings goals, routine,
  // Bible verse, French, CODM, weather/news. All scoped to the
  // signed-in account by the server.
  money: () => call("/api/skills/money"),
  addMoney: (entry) =>
    call("/api/skills/money", { method: "POST", body: JSON.stringify(entry) }),
  deleteMoney: (id) => call(`/api/skills/money/${id}`, { method: "DELETE" }),
  goals: () => call("/api/skills/goals"),
  addGoal: (goal) =>
    call("/api/skills/goals", { method: "POST", body: JSON.stringify(goal) }),
  addToGoal: (id, amount) =>
    call(`/api/skills/goals/${id}/add`, { method: "POST", body: JSON.stringify({ amount }) }),
  deleteGoal: (id) => call(`/api/skills/goals/${id}`, { method: "DELETE" }),
  habits: () => call("/api/skills/habits"),
  addHabit: (name) =>
    call("/api/skills/habits", { method: "POST", body: JSON.stringify({ name }) }),
  checkinHabit: (id) => call(`/api/skills/habits/${id}/checkin`, { method: "POST" }),
  deleteHabit: (id) => call(`/api/skills/habits/${id}`, { method: "DELETE" }),
  verse: (topic) =>
    call(`/api/skills/verse${topic ? `?topic=${encodeURIComponent(topic)}` : ""}`),
  french: () => call("/api/skills/french"),
  frenchQuiz: (count) => call(`/api/skills/french/quiz?count=${count || 5}`),
  loadouts: () => call("/api/codm/loadouts"),
  addLoadout: (loadout) =>
    call("/api/codm/loadouts", { method: "POST", body: JSON.stringify(loadout) }),
  deleteLoadout: (id) => call(`/api/codm/loadouts/${id}`, { method: "DELETE" }),
  rankState: () => call("/api/codm/rank"),
  logRank: (rank) =>
    call("/api/codm/rank", { method: "POST", body: JSON.stringify(rank) }),
  mythicDrops: () => call("/api/codm/mythic"),
  addMythic: (drop) =>
    call("/api/codm/mythic", { method: "POST", body: JSON.stringify(drop) }),
  deleteMythic: (id) => call(`/api/codm/mythic/${id}`, { method: "DELETE" }),
  // Lucky Draw lookup: the server checks the web live — no price is
  // ever hard-coded, and the answer says so when it can't verify one.
  luckyDraw: (drawName) =>
    call("/api/codm/lucky-draw", { method: "POST", body: JSON.stringify({ draw_name: drawName }) }),
  weather: (place) =>
    call(`/api/skills/weather?place=${encodeURIComponent(place || "Kintampo")}`),
  news: (topic) =>
    call(`/api/skills/news${topic ? `?topic=${encodeURIComponent(topic)}` : ""}`),
  funCoin: () => call("/api/skills/fun/coin"),
  funDice: (sides) => call(`/api/skills/fun/dice?sides=${sides || 6}`),
  // A file download with the session token (the server only serves
  // the signed-in account's own files).
  downloadFile: async (path, filename) => {
    const res = await fetch(`${apiBase()}${path}`, { headers: { ...authHeaders() } });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || `Download failed (${res.status})`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
  // An audio lesson as an MP3, from the narrator voice. 503 when the
  // voice key is not set — the caller says so plainly.
  studyAudio: async (text, voiceId) => {
    const res = await fetch(`${apiBase()}/api/study/audio`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({ text, voice_id: voiceId || undefined }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      const err = new Error(data.detail || `Audio failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return res.blob();
  },
  addTask: (task) => call("/api/tasks", { method: "POST", body: JSON.stringify(task) }),
  toggleTask: (id) => call(`/api/tasks/${id}/done`, { method: "POST" }),
  deleteTask: (id) => call(`/api/tasks/${id}`, { method: "DELETE" }),
  markReminded: (id) => call(`/api/tasks/${id}/reminded`, { method: "POST" }),
  dueTasks: () => call("/api/tasks/due"),
  savePermission: (capability, setting) =>
    call("/api/permissions", {
      method: "POST",
      body: JSON.stringify({ capability, setting }),
    }),
  // Connections (Settings → Connections). Tokens never leave the server;
  // this only reports which services are connected and which account.
  connections: () => call("/api/connections"),
  // The connect page opens in a new tab (no Authorization header
  // possible), so the session token rides as ?token= on this
  // same-origin URL. The provider never sees it.
  connectUrl: (service) =>
    `${apiBase()}/api/connections/${service}/connect?token=${encodeURIComponent(getToken() || "")}`,
  disconnectConnection: (service) =>
    call(`/api/connections/${service}/disconnect`, { method: "POST" }),
  // Multipart endpoints use fetch directly (no JSON content-type).
  upload: async (path, form) => {
    const res = await fetch(`${apiBase()}${path}`, { method: "POST", headers: { ...authHeaders() }, body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.detail || `Upload failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return data;
  },
  enrollFace: (file, name, pin) => {
    const form = new FormData();
    form.append("file", file);
    form.append("name", name || "");
    form.append("pin", pin || "");
    return api.upload("/api/face/enroll", form);
  },
  verifyFace: (file) => {
    const form = new FormData();
    form.append("file", file);
    return api.upload("/api/face/verify", form);
  },
  removeFace: () => call("/api/face/remove", { method: "POST" }),
  enrollFaceFrames: (frames, name, pin) => { const f=new FormData(); frames.forEach((x,i)=>f.append("files",x,`face-${i}.jpg`)); f.append("name",name||""); f.append("pin",pin||""); return api.upload("/api/face/enroll-multi",f); },
  verifyFaceFrames: (frames) => { const f=new FormData(); frames.forEach((x,i)=>f.append("files",x,`face-${i}.jpg`)); return api.upload("/api/face/verify-live",f); },
  enrollVoiceprint: (samples) => { const f=new FormData(); samples.forEach((x,i)=>f.append("files",x,`voice-${i}.wav`)); return api.upload("/api/voiceprint/enroll",f); },
  verifyVoiceprint: (sample) => { const f=new FormData(); f.append("file",sample,"voice.wav"); return api.upload("/api/voiceprint/verify",f); },
  removeVoiceprint: () => call("/api/voiceprint/remove",{method:"POST"}),
  setPin: (pin) =>
    call("/api/face/set-pin", { method: "POST", body: JSON.stringify({ pin }) }),
  unlockPin: (pin) =>
    call("/api/face/unlock-pin", { method: "POST", body: JSON.stringify({ pin }) }),
  describeScreenshot: (file, question, consent) => {
    const form = new FormData();
    form.append("file", file);
    form.append("question", question || "");
    form.append("consent", consent ? "true" : "false");
    return api.upload("/api/screenshot", form);
  },
};
