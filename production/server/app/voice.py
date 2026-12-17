"""ElevenLabs text-to-speech for Aries talk-back.

The key lives ONLY in the ELEVENLABS_API_KEY env var on the server
(Render dashboard). It is never accepted from, or sent to, any client,
never logged, never printed. When the key is not set, the endpoints
answer 503 and the frontend falls back to the device's built-in
speechSynthesis voices — chat never breaks because the voice is off.

Default voice is Adam, the premade masculine narrator voice
(voice ID confirmed against ElevenLabs' published voice lists).
The user can pick any voice from his own ElevenLabs account in
Settings, and that pick is saved per device in localStorage.
"""

from __future__ import annotations

import os

import requests

API_BASE = "https://api.elevenlabs.io/v1"
# Adam — premade masculine narrator voice.
DEFAULT_VOICE_ID = "pNInz6obpgDQGcFmaJgB"
DEFAULT_VOICE_NAME = "Adam"
MODEL_ID = "eleven_turbo_v2_5"
TIMEOUT = 60
# One reply is trimmed to this many characters so a long answer does
# not eat a big slice of the free-tier quota in a single call.
MAX_CHARS = 5000


class VoiceNotConfigured(RuntimeError):
    """No ELEVENLABS_API_KEY on the server."""


class VoiceError(RuntimeError):
    """ElevenLabs answered with an error."""


def _api_key() -> str:
    return os.getenv("ELEVENLABS_API_KEY", "").strip()


def _is_local() -> bool:
    """True when this backend is the PC sidecar, not the cloud.

    The sidecar sets ARIES_LOCAL_BACKEND=1; key errors then point at
    the PC's Settings instead of the Render dashboard.
    """
    return bool(os.getenv("ARIES_LOCAL_BACKEND"))


def _not_configured_msg() -> str:
    if _is_local():
        return (
            "No ElevenLabs voice key on this PC yet — add it in "
            "Settings → More → Desktop (Voice key)."
        )
    return (
        "ELEVENLABS_API_KEY is not set on the server. "
        "Add it in the Render dashboard (Environment), never in code."
    )


def _rejected_msg() -> str:
    if _is_local():
        return (
            "ElevenLabs rejected the voice key on this PC (401). "
            "Check it in Settings → More → Desktop (Voice key)."
        )
    return (
        "ElevenLabs rejected the server voice key (401). "
        "Check ELEVENLABS_API_KEY in the Render dashboard."
    )


def _eleven_configured() -> bool:
    return bool(_api_key())


def _eleven_voices() -> list[dict]:
    """Voices on the ElevenLabs account, trimmed to what the UI needs."""
    key = _api_key()
    if not key:
        raise VoiceNotConfigured(_not_configured_msg())
    try:
        resp = requests.get(
            f"{API_BASE}/voices",
            headers={"xi-api-key": key},
            timeout=30,
        )
    except requests.RequestException as exc:
        raise VoiceError(f"Could not reach ElevenLabs: {exc}") from exc
    if resp.status_code == 401:
        raise VoiceError(_rejected_msg())
    if not resp.ok:
        raise VoiceError(
            f"ElevenLabs voices error {resp.status_code}: {resp.text[:200]}"
        )
    voices = resp.json().get("voices", [])
    return [
        {
            "voice_id": v.get("voice_id", ""),
            "name": v.get("name", ""),
            "category": v.get("category", ""),
            "labels": v.get("labels", {}) or {},
            "preview_url": v.get("preview_url", ""),
        }
        for v in voices
    ]


def _eleven_synthesize(text: str, voice_id: str | None = None) -> bytes:
    """Turn text into MP3 audio bytes with the chosen ElevenLabs voice."""
    key = _api_key()
    if not key:
        raise VoiceNotConfigured(_not_configured_msg())
    vid = (voice_id or "").strip() or DEFAULT_VOICE_ID
    text = (text or "").strip()
    if not text:
        raise VoiceError("Nothing to say.")
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]
    try:
        resp = requests.post(
            f"{API_BASE}/text-to-speech/{vid}",
            headers={
                "xi-api-key": key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
            json={
                "text": text,
                "model_id": MODEL_ID,
                "voice_settings": {
                    # Stability 0.4 (a touch below the 0.5 default) so the
                    # spoken voice carries a little more feeling and
                    # variation, while staying natural and steady.
                    "stability": 0.4,
                    "similarity_boost": 0.75,
                },
            },
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        raise VoiceError(f"Could not reach ElevenLabs: {exc}") from exc
    if resp.status_code == 401:
        raise VoiceError(_rejected_msg())
    if resp.status_code == 402:
        raise VoiceError(
            "ElevenLabs voice quota is used up (402). "
            "Check the ElevenLabs dashboard — the free tier is limited."
        )
    if resp.status_code == 404:
        raise VoiceError(
            f"ElevenLabs has no voice '{vid}' on this account (404). "
            "Pick another voice in Settings."
        )
    if not resp.ok:
        raise VoiceError(
            f"ElevenLabs speech error {resp.status_code}: {resp.text[:200]}"
        )
    return resp.content


# --- Free/open voice providers (checked GitHub 2026-12-17) ----------
# Kokoro-82M: Apache-2.0 code+weights, 54 voices, CPU/Windows, best
# free quality, no cloning. Piper: GPL-3.0 engine, per-voice licence,
# fastest offline. Coqui XTTS-v2: cloning but CPML non-commercial
# weights + GPU-heavy, so not bundled. ElevenLabs remains optional.
import io, shutil, subprocess, tempfile, wave

KOKORO_VOICES=[("kokoro:am_adam","Kokoro Adam (free)"),("kokoro:am_michael","Kokoro Michael (free)"),("kokoro:af_heart","Kokoro Heart (free)"),("kokoro:bf_emma","Kokoro Emma (free)")]

def provider() -> str:
    forced=os.getenv("ARIES_TTS_PROVIDER","").strip().lower()
    if forced in ("kokoro","piper","elevenlabs"): return forced
    try:
        import kokoro  # noqa
        return "kokoro"
    except Exception: pass
    if shutil.which("piper") and os.getenv("ARIES_PIPER_MODEL"): return "piper"
    if _eleven_configured(): return "elevenlabs"
    return "browser"

def configured() -> bool: return provider()!="browser"

def list_voices():
    out=[{"voice_id":v,"name":n,"category":"free-open","labels":{"provider":"kokoro"},"preview_url":""} for v,n in KOKORO_VOICES]
    if shutil.which("piper") and os.getenv("ARIES_PIPER_MODEL"):
        out.append({"voice_id":"piper:local","name":"Piper local (free)","category":"free-open","labels":{"provider":"piper"},"preview_url":""})
    if _eleven_configured():
        try: out += _eleven_voices()
        except VoiceError: pass
    if not out: raise VoiceNotConfigured("No free voice installed yet — install Kokoro (pip install kokoro) or Piper; browser voices still work.")
    return out

def _wav_bytes(samples,sr=24000):
    import numpy as np
    x=np.clip(np.asarray(samples,dtype=float),-1,1)
    buf=io.BytesIO()
    with wave.open(buf,"wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((x*32767).astype("<i2").tobytes())
    return buf.getvalue()

def _kokoro(text,voice_id):
    try:
        from kokoro import KPipeline
    except Exception as exc:
        raise VoiceNotConfigured("Kokoro is not installed. On Windows: pip install kokoro, install espeak-ng, restart Aries.") from exc
    voice=(voice_id or "kokoro:am_adam").split(":",1)[-1]
    lang="b" if voice.startswith("b") else "a"
    pipe=KPipeline(lang_code=lang)
    chunks=[audio for _,_,audio in pipe(text[:MAX_CHARS],voice=voice)]
    if not chunks: raise VoiceError("Kokoro produced no audio")
    import numpy as np
    return _wav_bytes(np.concatenate(chunks)),"audio/wav"

def _piper(text):
    model=os.getenv("ARIES_PIPER_MODEL","")
    if not shutil.which("piper") or not model: raise VoiceNotConfigured("Piper/model not installed; set ARIES_PIPER_MODEL.")
    with tempfile.NamedTemporaryFile(suffix=".wav",delete=False) as f: out=f.name
    try:
        subprocess.run(["piper","--model",model,"--output_file",out],input=text[:MAX_CHARS].encode(),check=True,timeout=TIMEOUT)
        with open(out,"rb") as f: return f.read(),"audio/wav"
    finally:
        try: os.remove(out)
        except OSError: pass

def synthesize_with_type(text,voice_id=None):
    vid=(voice_id or "").strip()
    if vid.startswith("kokoro:") or (not vid and provider()=="kokoro"): return _kokoro(text,vid)
    if vid.startswith("piper:") or (not vid and provider()=="piper"): return _piper(text)
    if _eleven_configured(): return _eleven_synthesize(text,vid or None),"audio/mpeg"
    # Default free attempt gives a plain install instruction.
    return _kokoro(text,"kokoro:am_adam")

def synthesize(text,voice_id=None): return synthesize_with_type(text,voice_id)[0]
