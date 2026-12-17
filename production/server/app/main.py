"""Aries production backend — FastAPI.

Aries is a PC app only (2026-12-17) — there is no Aries website.
This backend runs inside the desktop app on the owner's PC (and,
for Epsilon's own sync, on his private server). A browser hitting
it sees only a plain "PC app only" page; the app itself lives on
the PC. It is transferable only by Epsilon: a new account needs
his transfer code (ARIES_TRANSFER_CODE) unless registration is
explicitly opened on that PC. Each person gets their own account
and only their own data; Epsilon's account is his alone.

Security rules (from the product decisions):
- The NVIDIA API key lives ONLY in the NVIDIA_API_KEY env var on the
  server. It is never accepted from, or sent to, any client.
- Permissions are enforced here, server-side; the UI is only a prompt.
- Aries is PRIVATE to Epsilon and Kelfy only. It does NOT go
  commercial — no SaaS, no public/commercial plan (2026-12-17).
  Accounts: everyone signs in with their own account and gets only
  their own chat, memories, tasks and profile. Admin is whoever holds
  the admin username (env ARIES_ADMIN_USERNAME, default "epsilon") —
  by username, never by who signed up first. See auth.py.
- PC control is desktop-only (aries/pc_control.py in the desktop
  app): permission prompt per plan, allowlist policy, audit log,
  kill switch. The web server never runs shell/mouse/keyboard.

Run locally:  uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import io
import json
import os
import re
from datetime import date, datetime

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import auth as auth_mod
from . import connections as conn_mod
from . import face as face_mod
from . import horus as horus_mod
from . import speaker as speaker_mod
from . import secretary as secretary_mod
from . import skills as skills_mod
from . import sync as sync_mod
from . import study as study_mod
from . import voice as voice_mod
from .db import (
    CodmLoadout,
    CodmRankLog,
    Connection,
    ExamCountdown,
    FaceEnrollment,
    Habit,
    HabitLog,
    IssueReport,
    KnowledgeChunk,
    Memory,
    Message,
    MoneyEntry,
    MythicDrop,
    Permission,
    Personality,
    Profile,
    QuizSession,
    SavingsGoal,
    Screenshot,
    StudyMaterial,
    StudySet,
    Task,
    TimetableEntry,
    User,
    SessionLocal,
    get_db,
    init_db,
)
from .auth import get_current_user, require_admin
from .llm import AriesLLMError, chat as llm_chat, chat_stream as llm_chat_stream, describe_image, llm_status, set_llm_config
from .memory_file import memory_file_path, read_memory_file, refresh_memory_file
from .memory_learn import learn_from_chat
from .permissions import (
    CAPABILITIES,
    PermissionDenied,
    get_setting,
    require,
    set_setting,
)
from .personality import build_system_prompt, strip_greeting_prefix
from .search import search_web

app = FastAPI(title="Aries", version="0.9.0")

# Local dev only: the Vite dev server runs on :5173. In production the
# backend serves the built frontend itself, so no CORS is needed.
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()

def current_key(user: User = Depends(get_current_user)) -> str:
    """Dependency: the signed-in user's data key (canonical username).

    Every data endpoint depends on this, so all rows are scoped to the
    logged-in account and a request without a live session gets 401.
    """
    return user.username_lower


def get_connect_user(
    request: Request,
    db: Session = Depends(get_db),
    token: str | None = Query(None),
) -> User:
    """Who is starting an OAuth connect flow.

    The Connect button opens a new tab (window.open), which cannot
    send an Authorization header — so the frontend appends the
    session token as ?token=. The token stays on our own domain (it
    is never forwarded to Google/Spotify); the provider only ever
    sees the OAuth state value. A header Bearer token works too.
    """
    tok = token
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        tok = auth_header[7:].strip()
    user = auth_mod.user_for_token(db, tok) if tok else None
    if not user:
        raise HTTPException(401, "Sign in to use Aries.")
    return user

# ---------------------------------------------------------------- health


@app.get("/api/health")
def health():
    # DATABASE_URL is set for Postgres (Render) AND for a local SQLite
    # file (the desktop app sets it to ~/.aries/aries.db), so the
    # scheme — not just "is it set" — decides the label.
    _db_url = os.getenv("DATABASE_URL", "")
    return {
        "ok": True,
        "service": "aries",
        "version": "0.9.0",
        "key_configured": bool(os.getenv("NVIDIA_API_KEY")),
        "vision_configured": bool(os.getenv("VISION_MODEL")),
        "elevenlabs_configured": voice_mod.configured(),
        "voice_provider": voice_mod.provider(),
        "db": "postgres" if _db_url.startswith(("postgres://", "postgresql://")) else "sqlite",
        "llm_provider": llm_status(timeout=1)["provider"],
        "portable": bool(os.getenv("ARIES_PORTABLE")),
    }


# ---------------------------------------------------------------- engine
# Cloud NVIDIA or a local model (Ollama / LM Studio / llama.cpp /
# custom OpenAI-compatible). Status never returns keys. Changing the
# engine is admin-only and persists to engine.json in the Aries home
# (on the portable SSD that travels PC to PC). See PORTABLE.md.


@app.get("/api/llm/status")
def llm_status_route(key: str = Depends(current_key)):
    return llm_status()


class LlmConfigIn(BaseModel):
    provider: str
    model: str = ""
    base_url: str = ""


@app.post("/api/llm/config")
def llm_config_route(body: LlmConfigIn, user: User = Depends(require_admin)):
    try:
        return set_llm_config(body.provider, body.model, body.base_url)
    except AriesLLMError as exc:
        raise HTTPException(400, str(exc))


# ---------------------------------------------------------------- accounts

# Sign-in, sign-up, and admin. Sessions are random tokens stored
# server-side; the frontend sends them as Authorization: Bearer and
# keeps them in localStorage. See auth.py for the rules — in short:
# admin is the account holding ARIES_ADMIN_USERNAME (default
# "epsilon"), by username on every login, never by signup order.


class AuthIn(BaseModel):
    username: str
    transfer_code: str = ""
    password: str


@app.post("/api/auth/register")
def register(body: AuthIn, db: Session = Depends(get_db)):
    # Transfer gate (2026-12-17): Aries is a PC app transferred only
    # by Epsilon. The FIRST account on a fresh PC can always be
    # created (that is the person Epsilon gave it to setting up
    # their own Aries). After that, a new account needs Epsilon's
    # transfer code, unless ARIES_ALLOW_REGISTER=1 on that PC.
    # Existing accounts are never affected — login is untouched, and
    # nobody can get into Epsilon's account without his password.
    import secrets as _secrets
    existing = db.query(User).count()
    code = os.getenv("ARIES_TRANSFER_CODE", "").strip()
    if existing and os.getenv("ARIES_ALLOW_REGISTER", "") != "1":
        if not code or not _secrets.compare_digest(body.transfer_code.strip(), code):
            raise HTTPException(403, "New accounts need Epsilon's transfer code. "
                                     "Aries is transferred by Epsilon only.")
    try:
        user = auth_mod.create_user(db, body.username, body.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    token = auth_mod.create_session(db, user)
    return {"ok": True, "token": token, "user": auth_mod.public_user(user)}


@app.post("/api/auth/login")
def login(body: AuthIn, db: Session = Depends(get_db)):
    # NOTE: no auth dependency here on purpose — this is sign-in.
    user = auth_mod.authenticate(db, body.username, body.password)
    if not user:
        raise HTTPException(401, "Wrong username or password.")
    token = auth_mod.create_session(db, user)
    return {"ok": True, "token": token, "user": auth_mod.public_user(user)}


@app.post("/api/auth/logout")
def logout(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Delete this session server-side; the frontend drops its token
    # either way, so a logout always ends signed-in here too.
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        auth_mod.delete_session(db, auth_header[7:].strip())
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"ok": True, "user": auth_mod.public_user(user)}


@app.get("/api/admin/users")
def admin_list_users(admin: User = Depends(require_admin), db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    users = db.query(User).order_by(User.created_at.asc()).all()
    return {"users": [auth_mod.public_user(u) for u in users]}


@app.delete("/api/admin/users/{username}")
def admin_delete_user(
    username: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    user_key: str = Depends(current_key),
):
    target = auth_mod.get_user_by_name(db, username)
    if not target:
        raise HTTPException(404, "No such user.")
    if auth_mod.is_admin_username(target.username_lower):
        raise HTTPException(400, "The admin account cannot be deleted.")
    if target.id == admin.id:
        raise HTTPException(400, "You cannot delete your own account.")
    auth_mod.delete_user_data(db, target)
    return {"ok": True, "deleted": target.username}

# ---------------------------------------------------------------- voice (ElevenLabs)

# Talk-back speaks with a real narrator voice when the server has an
# ELEVENLABS_API_KEY. No key -> clean 503, and the frontend falls back
# to the device's built-in voices. The key is never accepted from, or
# sent to, any client.


class TTSIn(BaseModel):
    text: str
    voice_id: str | None = None


@app.post("/api/tts")
def tts(body: TTSIn, user: User = Depends(get_current_user)):
    try:
        audio, media = voice_mod.synthesize_with_type(body.text, body.voice_id)
    except voice_mod.VoiceNotConfigured:
        raise HTTPException(503, "voice service not configured") from None
    except voice_mod.VoiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    return Response(content=audio, media_type=media)


@app.get("/api/voices")
def voices(user: User = Depends(get_current_user)):
    try:
        vs = voice_mod.list_voices()
    except voice_mod.VoiceNotConfigured:
        raise HTTPException(503, "voice service not configured") from None
    except voice_mod.VoiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {
        "configured": True,
        "default_voice_id": voice_mod.DEFAULT_VOICE_ID,
        "default_voice_name": voice_mod.DEFAULT_VOICE_NAME,
        "voices": vs,
    }


# ---------------------------------------------------------------- helpers


def _profile_dict(db: Session, user_key: str) -> dict:
    row = db.query(Profile).filter_by(user_key=user_key).first()
    if not row:
        return {"name": "", "call_name": "", "about": ""}
    return {"name": row.name, "call_name": row.call_name, "about": row.about}


def _personality_row(db: Session, user_key: str) -> Personality:
    row = db.query(Personality).filter_by(user_key=user_key).first()
    if not row:
        row = Personality(user_key=user_key)
        db.add(row)
        db.commit()
    return row


def _personality_dict(db: Session, user_key: str) -> dict:
    row = _personality_row(db, user_key)
    return {
        "voice": row.voice,
        "warmth": row.warmth,
        "directness": row.directness,
        "humour": row.humour,
        "notes": row.notes,
        "soul": row.soul or "",
    }


def _memories(db: Session, user_key: str, include_pending: bool = False) -> list[Memory]:
    q = db.query(Memory).filter_by(user_key=user_key).filter(Memory.deleted.isnot(True))
    if not include_pending:
        q = q.filter_by(pending=False)
    return q.order_by(Memory.pinned.desc(), Memory.created_at.desc()).all()


# "What do you know about me" — the user asking for a summary of
# what Aries knows about them. No keyword can match that question,
# so recall hands over the newest memories instead (see
# _recall_memories). Kept narrow on purpose: a topic question must
# never pull the whole vault.
_SELF_SUMMARY_RE = re.compile(
    r"what (do you|d'you) (know|remember) about me"
    r"|tell me about (me|myself)"
    r"|who am i\b",
    re.IGNORECASE,
)


def _recall_memories(db: Session, user_key: str, text: str, limit: int = 5) -> list[str]:
    """Simple keyword recall: memories sharing a word with the message.

    Except when the user asks what Aries knows about them ("what do
    you know about me", "tell me about me") — no keyword can match
    that question, so keyword recall would return nothing and Aries
    would claim to know nothing about a user with a full vault. For
    those questions, hand over the newest memories instead (still
    this account's only, still capped at ``limit``).
    """
    if _SELF_SUMMARY_RE.search(text or ""):
        return [m.text for m in _memories(db, user_key)[:limit]]
    words = {w for w in re.findall(r"[a-z]{4,}", text.lower())}
    picked = []
    for mem in _memories(db, user_key):
        mem_words = set(re.findall(r"[a-z]{4,}", mem.text.lower()))
        if words & mem_words:
            picked.append(mem.text)
        if len(picked) >= limit:
            break
    return picked


def _sources_json(rows) -> str:
    return json.dumps(
        [
            {
                "title": s.get("title", ""),
                "url": s.get("url", ""),
                "publisher": s.get("publisher", ""),
            }
            for s in rows
        ]
    )


# ---------------------------------------------------------------- state


@app.get("/api/state")
def state(
    db: Session = Depends(get_db),
    user_key: str = Depends(current_key),
    user: User = Depends(get_current_user),
):
    person = _personality_dict(db, user_key)
    face = db.query(FaceEnrollment).filter_by(user_key=user_key).first()
    # Heal an orphaned pre-accounts vault: memories stored under the
    # legacy "default" key only reach the admin's vault when the claim
    # runs, and the claim otherwise runs only at register/login — so
    # an admin on a live 30-day session could keep seeing an empty
    # vault for weeks after the rows landed. Claiming here (admin
    # only, and only when orphaned memories exist) makes the vault
    # list them on the next app open. Every other account is untouched.
    if auth_mod.is_admin_username(user_key) and (
        db.query(Memory).filter_by(user_key=auth_mod.LEGACY_USER_KEY).first()
        is not None
    ):
        auth_mod.claim_default_data(db, user)
    return {
        "profile": _profile_dict(db, user_key),
        "personality": person,
        "memory_file": read_memory_file(db, user_key),
        "memories": [
            {
                "id": m.id,
                "text": m.text,
                "category": m.category,
                "pinned": m.pinned,
                "pending": m.pending,
            }
            for m in _memories(db, user_key, include_pending=True)
        ],
        "tasks": [
            {
                "id": t.id,
                "title": t.title,
                "notes": t.notes,
                "due_at": t.due_at.isoformat() if t.due_at else None,
                "done": t.done,
                "reminded": t.reminded,
            }
            for t in db.query(Task)
            .filter_by(user_key=user_key)
            .order_by(Task.due_at.asc().nullslast(), Task.created_at.desc())
            .all()
        ],
        "permissions": {
            cap: get_setting(db, user_key, cap) for cap in CAPABILITIES
        },
        "face": {
            "enrolled": bool(face),
            "login_enabled": get_setting(db, user_key, "face_login") == "always",
            "has_pin": bool(face and face.pin_hash),
            "voiceprint_enrolled": speaker_mod.enrolled(user_key),
        },
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "sources": json.loads(m.sources) if m.sources else [],
            }
            for m in db.query(Message)
            .filter_by(user_key=user_key)
            .order_by(Message.created_at.desc())
            .limit(50)
            .all()[::-1]
        ],
    }


# ---------------------------------------------------------------- profile & personality


class ProfileIn(BaseModel):
    name: str = ""
    call_name: str = ""
    about: str = ""


@app.post("/api/profile")
def save_profile(body: ProfileIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(Profile).filter_by(user_key=user_key).first()
    if not row:
        row = Profile(user_key=user_key)
        db.add(row)
    row.name, row.call_name, row.about = body.name, body.call_name, body.about
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "profile": _profile_dict(db, user_key)}


class PersonalityIn(BaseModel):
    voice: str = "companion"
    warmth: int = Field(70, ge=0, le=100)
    directness: int = Field(60, ge=0, le=100)
    humour: int = Field(50, ge=0, le=100)
    notes: str = ""
    # The user's own character text. None means "not sent" (leave the
    # stored soul alone) — the SetupWizard posts without it, so it must
    # never wipe a soul the user already wrote. "" clears it back to
    # the shared default.
    soul: str | None = None


@app.post("/api/personality")
def save_personality(body: PersonalityIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = _personality_row(db, user_key)
    if body.voice not in ("companion", "mentor", "hype", "calm"):
        raise HTTPException(400, "Unknown voice")
    row.voice, row.warmth = body.voice, body.warmth
    row.directness, row.humour, row.notes = (
        body.directness,
        body.humour,
        body.notes,
    )
    if body.soul is not None:
        row.soul = body.soul[:8000]
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "personality": _personality_dict(db, user_key)}


# ---------------------------------------------------------------- chat


class ChatIn(BaseModel):
    message: str
    # None = default (search on); False = the user opted out for this turn.
    use_search: bool | None = None
    consent: dict = {}  # e.g. {"web_search": true, "save_memory": true}


class ChatOut(BaseModel):
    reply: str
    sources: list = []
    searched: bool = False
    pending_memory: dict | None = None
    task_added: dict | None = None
    needs_permission: str | None = None
    # A file the reply offers, e.g. Anki cards just made:
    # {"label": "Download cards (.tsv)", "url": "/api/study/anki/3"}.
    download: dict | None = None


REMIND_RE = re.compile(
    r"remind me to (.+?)(?: (?:tomorrow|today|at|on) (.+))?$", re.IGNORECASE
)


def _parse_reminder(text: str) -> dict | None:
    """Very small reminder parser: 'remind me to <thing> [tomorrow at 9am]'."""
    m = re.match(r"(?i)remind me to (.+)$", text.strip())
    if not m:
        return None
    rest = m.group(1).strip()
    title, when = rest, ""
    for marker in (" tomorrow", " today"):
        if marker in rest.lower():
            idx = rest.lower().index(marker)
            title, when = rest[:idx].strip(), rest[idx + 1 :].strip()
            break
    title = title.strip()
    title = title[:1].upper() + title[1:] if title else title
    due = None
    if when:
        from datetime import timedelta

        base = datetime.utcnow()
        if when.lower().startswith("tomorrow"):
            base = base + timedelta(days=1)
        hm = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", when.lower())
        if hm:
            hour = int(hm.group(1))
            minute = int(hm.group(2) or 0)
            ampm = hm.group(3)
            if ampm == "pm" and hour < 12:
                hour += 12
            if ampm == "am" and hour == 12:
                hour = 0
            due = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        else:
            due = base.replace(hour=9, minute=0, second=0, microsecond=0)
    return {"title": title, "due_at": due}


def _learnable_fact(text: str) -> str | None:
    """Spot an explicit teachable fact: 'remember ...' / 'my name is ...'."""
    m = re.match(r"(?i)remember (?:that )?(.+)", text.strip())
    if m:
        return m.group(1).strip()
    m = re.match(r"(?i)my name is ([A-Za-z' -]+)", text.strip())
    if m:
        return f"User's name is {m.group(1).strip()}"
    return None


# Turns live info cannot help. A small, explicit check — no LLM call.
_GREETING_BARE = {
    "hi", "hey", "hello", "yo", "sup", "hiya", "howdy",
    "good morning", "good afternoon", "good evening", "good day",
    "hey aries", "hi aries", "hello aries", "yo aries",
    "hey how are you", "hi how are you", "hello how are you",
    "hey whats up", "hi whats up", "how are you", "whats up",
    # Informal greetings — the way people actually talk to Aries.
    "bro", "bruh", "broo", "heyy", "heyyy", "hii", "helloo", "heyya",
    "hey bro", "hi bro", "yo bro", "wassup", "wassup bro",
    "whats good", "whats good bro", "what up", "what up bro",
    "bro whats up", "yo bro whats up", "hey bro whats up",
    "hey there", "hello there",
    "hey bro how are you", "hi bro how are you",
    "wassup aries", "whats good aries",
}
_CHITCHAT = {
    "thanks", "thank you", "thank u", "ok", "okay", "lol", "lmao",
    "yes", "no", "yeah", "yep", "nah", "bye", "goodbye",
    "good night", "goodnight", "cool", "nice", "great", "perfect",
}
# Words a message can be made of and still only be a greeting or an
# address — never a topic. The short-message fallback below exempts a
# 1–2 word message built only from these, whatever the slang ("yo
# fam", "sup boss"). Topic words (anatomy, biochemistry, signal, gt,
# pro, ...) are deliberately NOT in here, so a short topic query
# still searches.
_GREETING_WORDS = {
    "hi", "hey", "hello", "yo", "sup", "wassup", "hiya", "howdy",
    "whats", "what", "up", "good", "morning", "afternoon", "evening",
    "day", "there", "bro", "bruh", "broo", "fam", "mate", "pal",
    "boss", "chief", "aries", "heyy", "hii", "helloo", "heyya",
}
_CREATIVE_RE = re.compile(
    r"\b(write|tell|compose|invent|make up)\b.{0,50}\b"
    r"(poem|story|joke|rap|song|letter|essay|tale|haiku|limerick|novel)\b"
    r"|\broleplay\b"
    r"|\bpretend (you are|to be|you're)\b"
    r"|\btell me a joke\b",
    re.IGNORECASE,
)
_PERSONAL_MARKER_RE = re.compile(
    r"\b(my|mine|myself|about me|do you remember|what do you know|who am i|what am i)\b",
    re.IGNORECASE,
)
_QUESTION_START_RE = re.compile(
    r"^(what|when|where|who|whom|whose|why|how|is|are|can|could|do|does|did|"
    r"will|would|should)\b",
    re.IGNORECASE,
)
_SELF_STATEMENT_RE = re.compile(
    r"^(my |i am |i'm |i like |i love |i study |i'm studying |i'm learning |"
    r"i live |i work |i play |i prefer |i hate )",
    re.IGNORECASE,
)
_LIVE_TRIGGER_RE = re.compile(
    r"\b(today|yesterday|latest|news|price|how much|weather|score|release|"
    r"current|now|2026|2027|when)\b",
    re.IGNORECASE,
)
# Time/date questions are answered by the date line in the system
# prompt, not by the web.
_TIME_QUESTION_RE = re.compile(
    r"\bwhat'?s the (time|date|day)\b"
    r"|\bwhat time is it\b"
    r"|\bwhat day is (it|today)\b"
    r"|\bwhat'?s today'?s date\b",
    re.IGNORECASE,
)


def _is_search_exempt(text: str) -> bool:
    """True when a web search cannot help this turn: greetings and
    chit-chat, teach commands (handled by the memory learner), pure
    creative requests, personal questions about the user (answered
    from the user's own vault/profile, or honestly unknown, never
    from the web), and self-statements about the user that carry no
    live-info trigger. A small, explicit check — no LLM call."""
    stripped = (text or "").strip()
    bare = re.sub(r"\s+", " ", re.sub(r"[^a-z ]", "", stripped.lower())).strip()
    # Stretched letters ("brooo", "heyyy", "yooo") are the same greeting.
    bare = re.sub(r"(.)\1{2,}", r"\1", bare)
    if bare in _GREETING_BARE or bare in _CHITCHAT:
        return True
    # Short-message fallback: a 1–2 word message made only of
    # greeting/address words, with no question mark, no question
    # start and no live trigger, is chitchat — even if the exact
    # slang is new. A topic word breaks the rule, so "Anatomy",
    # "Signal 50" or "GT 50 Pro" still search.
    words = bare.split()
    if (
        1 <= len(words) <= 2
        and not stripped.endswith("?")
        and not _QUESTION_START_RE.match(stripped)
        and not _LIVE_TRIGGER_RE.search(stripped)
        and all(w in _GREETING_WORDS for w in words)
    ):
        return True
    if stripped.lower().startswith("remember "):
        return True
    if _TIME_QUESTION_RE.search(stripped):
        return True
    if _CREATIVE_RE.search(stripped):
        return True
    if _PERSONAL_MARKER_RE.search(stripped) and (
        stripped.endswith("?") or _QUESTION_START_RE.match(stripped)
    ):
        return True
    if _SELF_STATEMENT_RE.match(stripped) and not _LIVE_TRIGGER_RE.search(stripped):
        return True
    return False


# ------------------------------------------------- supreme sync/knowledge
# Versioned Muse <-> Aries memory sync, private knowledge equip and
# the secretary briefing. All scoped to the signed-in account; sync
# and knowledge import need their permission capability. See sync.py
# for the conflict rules (no silent overwrite, secret rejection).


class SyncImportIn(BaseModel):
    protocol: int = 1
    origin: str = "muse"
    items: list[dict] = []
    consent: bool = False


@app.get("/api/sync/status")
def sync_status(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    return sync_mod.sync_status(db, user_key)


@app.get("/api/sync/export")
def sync_export(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    return sync_mod.export_bundle(db, user_key)


@app.post("/api/sync/import")
def sync_import(body: SyncImportIn, db: Session = Depends(get_db),
                user_key: str = Depends(current_key)):
    try:
        require(db, user_key, "sync_memory", consent=body.consent)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    try:
        result = sync_mod.import_bundle(
            db, user_key,
            {"protocol": body.protocol, "origin": body.origin, "items": body.items},
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    refresh_memory_file(db, user_key)
    return result


class KnowledgeIn(BaseModel):
    source: str = "knowledge"
    category: str = "general"
    text: str
    consent: bool = False


@app.post("/api/knowledge/import")
def knowledge_import(body: KnowledgeIn, db: Session = Depends(get_db),
                     user_key: str = Depends(current_key)):
    try:
        require(db, user_key, "knowledge_import", consent=body.consent)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    return sync_mod.import_knowledge(db, user_key, body.source, body.category, body.text)


@app.get("/api/knowledge/search")
def knowledge_search(q: str = Query(""), db: Session = Depends(get_db),
                     user_key: str = Depends(current_key)):
    return {"results": sync_mod.recall_knowledge(db, user_key, q, limit=8)}


@app.delete("/api/knowledge")
def knowledge_clear(source: str = Query(""), db: Session = Depends(get_db),
                    user_key: str = Depends(current_key)):
    query = db.query(KnowledgeChunk).filter_by(user_key=user_key)
    if source:
        query = query.filter_by(source=source)
    deleted = query.delete()
    db.commit()
    return {"ok": True, "deleted": deleted}


@app.get("/api/secretary/briefing")
def secretary_briefing(db: Session = Depends(get_db),
                       user_key: str = Depends(current_key)):
    data = secretary_mod.briefing(db, user_key)
    return {"briefing": data, "text": secretary_mod.briefing_text(data)}


@app.get("/api/skills")
def skills_registry(user_key: str = Depends(current_key)):
    return {"skills": secretary_mod.SKILLS_REGISTRY,
            "capabilities": list(CAPABILITIES)}


@app.get("/api/horus/feeds")
def horus_feeds(layers: str = Query("quakes,aircraft,iss"),
                user_key: str = Depends(current_key)):
    # Horus (God's Eye View): public OSINT globe. Any signed-in
    # account can use it. Public data only — see horus.py.
    return horus_mod.feeds([l.strip() for l in layers.split(",") if l.strip()])


# ---------------------------------------------------------------- study in chat

# The study skill in conversation: "quiz me on X", "make Anki cards",
# "summarize ...". These are explicit commands, handled before
# memory learning and web search, and they return early — so a quiz
# answer is never learned as a fact about the user and never sent
# to a web search. A plain "teach me X" is NOT a quiz: it goes
# through the normal chat path, where the teacher section of the
# prompt and the material grounding do the work.
_QUIZ_START_RE = re.compile(
    r"\b(?:quiz|test)\s+me\b\s*(?:(?:on|about|over)\s+)?(.*)", re.IGNORECASE
)
_QUIZ_STOP_RE = re.compile(
    r"^(stop|end|finish|cancel)\s+(the\s+)?(quiz|test)\b", re.IGNORECASE
)
_ANKI_RE = re.compile(
    r"\bmake\s+(?:me\s+)?(?:some\s+)?(?:anki\s+)?cards?\b"
    r"|\bcreate\s+(?:anki\s+)?cards?\b"
    r"|\bgenerate\s+(?:anki\s+)?cards?\b",
    re.IGNORECASE,
)
_SUMMARIZE_RE = re.compile(r"^summari[sz]e\b", re.IGNORECASE)


def _store_reply(db: Session, user_key: str, reply: str, sources=None) -> None:
    db.add(Message(user_key=user_key, role="aries", content=reply, sources=_sources_json(sources or [])))
    db.commit()


def _start_quiz(db: Session, user_key: str, topic: str) -> ChatOut:
    topic = (topic or "").strip(" .!?,")
    if not topic:
        reply = "What should I quiz you on? Say e.g. \"quiz me on cell structure\"."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    # One quiz at a time: starting a new one ends the old one.
    old = study_mod.get_active_quiz(db, user_key)
    if old:
        study_mod.end_quiz(db, old)
    mat = study_mod.match_material(db, user_key, topic)
    try:
        question, answer = study_mod.quiz_question(topic, mat.text if mat else "")
    except AriesLLMError as exc:
        reply = f"I couldn't start the quiz right now — {exc}"
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    quiz = QuizSession(
        user_key=user_key,
        topic=topic,
        material_id=mat.id if mat else None,
        current_question=question,
        current_answer=answer,
    )
    db.add(quiz)
    db.commit()
    reply = f"{question}\n\nReply with your answer — or say \"stop quiz\" when you're done."
    _store_reply(db, user_key, reply)
    return ChatOut(reply=reply)


def _answer_quiz(db: Session, user_key: str, quiz: QuizSession, text: str) -> ChatOut:
    try:
        correct, note = study_mod.quiz_judge(quiz.current_question, quiz.current_answer, text)
    except AriesLLMError as exc:
        reply = (
            f"I couldn't mark that right now — {exc} "
            "Your answer is kept; try again, or say \"stop quiz\"."
        )
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    quiz.total += 1
    if correct:
        quiz.score += 1
    quiz.updated_at = datetime.utcnow()
    db.commit()
    try:
        mat = (
            db.query(StudyMaterial).filter_by(id=quiz.material_id, user_key=user_key).first()
            if quiz.material_id
            else None
        )
        question, answer = study_mod.quiz_question(quiz.topic, mat.text if mat else "")
    except AriesLLMError:
        # Could not think of the next question: end gracefully with
        # the score, rather than leaving the quiz hanging.
        study_mod.end_quiz(db, quiz)
        reply = f"{note}\n\nThat's the end of the quiz for now — you got {quiz.score} out of {quiz.total} right."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    quiz.current_question, quiz.current_answer = question, answer
    quiz.updated_at = datetime.utcnow()
    db.commit()
    reply = f"{note}\n\nNext: {question}"
    _store_reply(db, user_key, reply)
    return ChatOut(reply=reply)


def _stop_quiz(db: Session, user_key: str, quiz: QuizSession) -> ChatOut:
    study_mod.end_quiz(db, quiz)
    if quiz.total:
        reply = f"Quiz done — you got {quiz.score} out of {quiz.total} right on {quiz.topic}."
    else:
        reply = f"Quiz stopped — no questions answered yet on {quiz.topic}."
    _store_reply(db, user_key, reply)
    return ChatOut(reply=reply)


def _make_anki(db: Session, user_key: str, text: str) -> ChatOut:
    m = re.search(r"\b(?:from|on|about)\s+(.+)$", text.strip(), re.IGNORECASE)
    topic = m.group(1).strip(" .!?,") if m else ""
    mat = None
    if topic:
        mat = study_mod.match_material(db, user_key, topic)
    if not mat:
        # No topic, or the topic named nothing: use the newest file.
        mat = (
            db.query(StudyMaterial)
            .filter_by(user_key=user_key)
            .order_by(StudyMaterial.created_at.desc())
            .first()
        )
    if mat and not topic:
        topic = mat.filename or "your material"
    if not mat and not topic:
        reply = (
            "What should the cards be on — a topic, or one of your "
            "study files? Say e.g. \"make Anki cards on cell structure\"."
        )
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    try:
        cards = study_mod.generate_anki(mat.text if mat else "", topic or "general knowledge")
    except AriesLLMError as exc:
        reply = f"I couldn't make the cards right now — {exc}"
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    if not cards:
        reply = "I couldn't find any clear facts to turn into cards there. Try a different topic or file."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    tsv = study_mod.anki_tsv(cards)
    stored, _path = study_mod.save_anki_set(user_key, topic, tsv)
    row = StudySet(user_key=user_key, name=topic, filename=stored, card_count=len(cards))
    db.add(row)
    db.commit()
    if mat:
        reply = f"Made {len(cards)} cards on {topic}, from your {mat.filename}."
    else:
        reply = (
            f"Made {len(cards)} cards on {topic}, from what I know — "
            "upload your slides on it and I'll make them from those next time."
        )
    _store_reply(db, user_key, reply)
    return ChatOut(
        reply=reply,
        download={"label": f"Download {len(cards)} cards (.tsv)", "url": f"/api/study/anki/{row.id}"},
    )


def _summarize_chat(db: Session, user_key: str, text: str) -> ChatOut:
    stripped = text.strip()
    rest = re.sub(r"^summari[sz]e\s+", "", stripped, flags=re.IGNORECASE).strip()
    rest = re.sub(r"^this\s*:?\s*", "", rest, flags=re.IGNORECASE).strip()
    mat = None
    source = ""
    if len(rest) >= 200:
        source = rest
    elif rest:
        mat = study_mod.match_material(db, user_key, rest)
        if mat:
            source = mat.text or ""
    if not source:
        reply = "What should I summarize — paste the text, or name one of your study files?"
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    try:
        summary = study_mod.summarize(source)
    except AriesLLMError as exc:
        reply = f"I couldn't summarize that right now — {exc}"
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    _store_reply(db, user_key, summary)
    return ChatOut(reply=summary)


# ---------------------------------------------------------------- skills in chat

# The free skills in conversation: "I spent GH₵20 on food", "verse
# for today", "flip a coin", "what's on tomorrow". Explicit commands,
# handled like the study ones — before memory learning and web
# search — and they return early, so "I spent ..." is logged as
# money, never learned as a fact about the user.
_MONEY_LOG_RE = re.compile(
    r"^i\s+(spent|paid|earned|made|got)\s+(.+)$", re.IGNORECASE
)
_MONEY_SUMMARY_RE = re.compile(
    r"\b(how much (did i|have i) spend|my spending|money summary|"
    r"how much (did i|have i) earn|my money)\b",
    re.IGNORECASE,
)
_SAVINGS_RE = re.compile(r"\b(my savings|savings goals?)\b", re.IGNORECASE)
_HABIT_DONE_RE = re.compile(
    r"^(?:mark\s+(.+?)\s+done|i did\s+(.+?)\s+today|did\s+(.+?)\s+today)$",
    re.IGNORECASE,
)
_HABITS_RE = re.compile(r"\b(my habits|habit streaks?|my streaks?)\b", re.IGNORECASE)
_VERSE_RE = re.compile(r"\b(bible\s+)?verse\b", re.IGNORECASE)
_VERSE_ABOUT_RE = re.compile(r"verse\s+about\s+(.+)$", re.IGNORECASE)
_FRENCH_WORD_RE = re.compile(r"\bfrench word\b", re.IGNORECASE)
_LUCKY_DRAW_RE = re.compile(r"\blucky draw\b\s*(?:for\s+|on\s+)?(.+)?$", re.IGNORECASE)
_MYTHIC_RE = re.compile(r"\bmythic drop\b", re.IGNORECASE)
_RANK_RE = re.compile(r"\b(my|my codm|my current)\s+rank\b|\bcodm rank\b", re.IGNORECASE)
_COIN_RE = re.compile(r"\bflip a coin\b", re.IGNORECASE)
_DICE_RE = re.compile(r"\broll (?:a |an )?(?:d(\d+)|die|dice)\b", re.IGNORECASE)
_PICK_RE = re.compile(
    r"\bpick (?:between|one of)\s+(.+)$", re.IGNORECASE
)
_TIMETABLE_RE = re.compile(
    r"\bwhat'?s on (today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
    r"|\bmy timetable\b",
    re.IGNORECASE,
)
_EXAM_COUNTDOWN_RE = re.compile(
    r"\b(how many days (until|left)|when (is|are) my exams?|exam countdown)\b",
    re.IGNORECASE,
)


def _money_dict(row: MoneyEntry) -> dict:
    return {
        "id": row.id,
        "kind": row.kind,
        "amount": skills_mod.format_money(row.amount_pesewas),
        "amount_pesewas": row.amount_pesewas,
        "category": row.category,
        "note": row.note,
        "date": row.entry_date.date().isoformat() if row.entry_date else None,
    }


def _goal_dict(row: SavingsGoal) -> dict:
    target = row.target_pesewas or 0
    saved = row.saved_pesewas or 0
    pct = round(100 * saved / target) if target else 0
    return {
        "id": row.id,
        "name": row.name,
        "target": skills_mod.format_money(target),
        "target_pesewas": target,
        "saved": skills_mod.format_money(saved),
        "saved_pesewas": saved,
        "percent": pct,
        "left": skills_mod.format_money(max(0, target - saved)),
        "deadline": row.deadline.date().isoformat() if row.deadline else None,
    }


def _habit_streak(db: Session, user_key: str, habit: Habit) -> dict:
    logs = (
        db.query(HabitLog)
        .filter_by(user_key=user_key, habit_id=habit.id)
        .all()
    )
    dates = {log.log_date.date() for log in logs if log.log_date}
    today = date.today()
    return {
        "id": habit.id,
        "name": habit.name,
        "done_today": today in dates,
        "current_streak": skills_mod.current_streak(dates),
        "longest_streak": skills_mod.longest_streak(dates),
        "total_days": len(dates),
    }


def _skill_chat(db: Session, user_key: str, text: str):
    """One of the free-skill chat commands, or None when the message
    is not one. Returns a ChatOut (already stored) when it matches."""
    stripped = text.strip()

    # Money: "I spent GH₵20 on food" / "I earned GH₵500 from Outlier".
    m = _MONEY_LOG_RE.match(stripped)
    if m:
        verb, rest = m.group(1).lower(), m.group(2)
        amount = skills_mod.parse_money_amount(rest)
        if amount is None:
            reply = "How much? Say e.g. \"I spent GH₵20 on food\"."
            _store_reply(db, user_key, reply)
            return ChatOut(reply=reply)
        kind = "income" if verb in ("earned", "made", "got") else "expense"
        category = "general"
        cm = re.search(r"\b(?:on|from)\s+(.+)$", rest, re.IGNORECASE)
        if cm:
            category = cm.group(1).strip(" .!?,")[:64] or "general"
        try:
            pesewas = skills_mod.to_pesewas(amount)
        except ValueError as exc:
            _store_reply(db, user_key, str(exc))
            return ChatOut(reply=str(exc))
        row = MoneyEntry(
            user_key=user_key, kind=kind, amount_pesewas=pesewas,
            category=category, note="", entry_date=datetime.utcnow(),
        )
        db.add(row)
        db.commit()
        if kind == "income":
            reply = f"Logged: {skills_mod.format_money(pesewas)} earned ({category})."
        else:
            reply = f"Logged: {skills_mod.format_money(pesewas)} spent on {category}."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    if _MONEY_SUMMARY_RE.search(stripped):
        start, end = skills_mod.month_bounds()
        rows = (
            db.query(MoneyEntry)
            .filter_by(user_key=user_key)
            .filter(MoneyEntry.entry_date >= start, MoneyEntry.entry_date < end)
            .all()
        )
        s = skills_mod.money_summary(rows)
        reply = f"This month: spent {s['spent']}, earned {s['income']}."
        if s["by_category"]:
            top = ", ".join(f"{c['category']} {c['spent']}" for c in s["by_category"][:3])
            reply += f" Biggest spending: {top}."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    if _SAVINGS_RE.search(stripped):
        goals = db.query(SavingsGoal).filter_by(user_key=user_key).all()
        if not goals:
            reply = "No savings goals yet — set one in Settings → Skills → Money."
        else:
            lines = [
                f"- {g['name']}: {g['saved']} of {g['target']} ({g['percent']}%)"
                + (f", {g['left']} to go" if g["percent"] < 100 else " — done!")
                for g in (_goal_dict(g) for g in goals)
            ]
            reply = "Your savings goals:\n" + "\n".join(lines)
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    # Routine: "mark prayer done" / "I did gym today" / "my habits".
    m = _HABIT_DONE_RE.match(stripped)
    if m:
        name = next((g for g in m.groups() if g), "").strip(" .!?,")
        habit = (
            db.query(Habit)
            .filter_by(user_key=user_key)
            .filter(Habit.name.ilike(f"%{name}%"))
            .first()
        )
        if not habit:
            reply = (
                f"I don't have a habit called \"{name}\" — add it first in "
                "Settings → Skills → Routine."
            )
            _store_reply(db, user_key, reply)
            return ChatOut(reply=reply)
        today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        already = (
            db.query(HabitLog)
            .filter_by(user_key=user_key, habit_id=habit.id)
            .filter(HabitLog.log_date >= today)
            .first()
        )
        if already:
            info = _habit_streak(db, user_key, habit)
            reply = f"{habit.name} is already done today — {info['current_streak']} day streak."
        else:
            db.add(HabitLog(user_key=user_key, habit_id=habit.id, log_date=datetime.utcnow()))
            db.commit()
            info = _habit_streak(db, user_key, habit)
            reply = f"Done — {habit.name} is ticked for today. {info['current_streak']} day streak."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    if _HABITS_RE.search(stripped):
        habits = db.query(Habit).filter_by(user_key=user_key).all()
        if not habits:
            reply = "No habits yet — add one in Settings → Skills → Routine."
        else:
            lines = [
                f"- {h['name']}: {h['current_streak']} day streak"
                + (" (done today)" if h["done_today"] else "")
                for h in (_habit_streak(db, user_key, hb) for hb in habits)
            ]
            reply = "Your habits:\n" + "\n".join(lines)
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    # Bible verse.
    if _VERSE_RE.search(stripped):
        about = _VERSE_ABOUT_RE.search(stripped)
        verse = (
            skills_mod.verse_about(about.group(1)) if about
            else skills_mod.verse_of_day()
        )
        if not verse:
            reply = (
                "I don't have a verse on that topic. Try one of these: "
                + ", ".join(skills_mod.VERSE_TOPICS) + "."
            )
        else:
            reply = f"\"{verse['text']}\" — {verse['ref']}"
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    # French: word of the day in chat; the quiz lives in Settings.
    if _FRENCH_WORD_RE.search(stripped):
        word = skills_mod.french_word_of_day()
        reply = (
            f"Today's French: {word['fr']} — {word['en']}."
            " For a quick quiz, open Settings → Skills → French."
        )
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    # CODM: Lucky Draw lookup (live, never a hard-coded price),
    # Mythic Drop countdown, current rank.
    m = _LUCKY_DRAW_RE.search(stripped)
    if m:
        name = (m.group(1) or "").strip(" .!?,")
        if not name:
            reply = "Which draw? Say e.g. \"lucky draw Mythic AK-47\"."
            _store_reply(db, user_key, reply)
            return ChatOut(reply=reply)
        found = skills_mod.lucky_draw_lookup(name)
        if not found.get("ok"):
            reply = found["error"]
        else:
            lines = [
                f"- {r['title']} ({r['publisher']}): {r['snippet']}"
                for r in found["results"][:3]
            ]
            reply = (
                f"Here's what I found on the {name} Lucky Draw:\n"
                + "\n".join(lines)
                + "\n" + found["note"]
            )
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    if _MYTHIC_RE.search(stripped):
        drops = (
            db.query(MythicDrop)
            .filter_by(user_key=user_key)
            .order_by(MythicDrop.drop_date.asc())
            .all()
        )
        upcoming = [d for d in drops if d.drop_date and d.drop_date.date() >= date.today()]
        if not upcoming:
            reply = (
                "No Mythic Drop date saved — add one in Settings → Skills → CODM "
                "and I'll count it down for you."
            )
        else:
            nxt = upcoming[0]
            days = (nxt.drop_date.date() - date.today()).days
            when = "today!" if days == 0 else f"in {days} day{'s' if days != 1 else ''}"
            reply = f"The {nxt.name} Mythic Drop is {when} ({nxt.drop_date.date().isoformat()})."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    if _RANK_RE.search(stripped):
        latest = (
            db.query(CodmRankLog)
            .filter_by(user_key=user_key)
            .order_by(CodmRankLog.recorded_at.desc())
            .first()
        )
        if not latest:
            reply = "No rank saved yet — log it in Settings → Skills → CODM."
        else:
            nxt = skills_mod.next_tier(latest.tier)
            reply = f"Your last saved rank is {latest.tier}"
            if latest.points:
                reply += f" ({latest.points} points)"
            reply += "."
            if nxt:
                reply += f" Next up: {nxt}."
            else:
                reply += " Top of the ladder."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    # Fun: coin, die, pick.
    if _COIN_RE.search(stripped):
        reply = f"{skills_mod.flip_coin()}."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    m = _DICE_RE.search(stripped)
    if m:
        sides = int(m.group(1)) if m.group(1) else 6
        try:
            reply = f"Rolled a {skills_mod.roll_die(sides)} (d{sides})."
        except ValueError as exc:
            reply = str(exc)
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)
    m = _PICK_RE.search(stripped)
    if m:
        options = re.split(r"\s+or\s+|,\s*", m.group(1).strip(" .!?,"))
        try:
            reply = f"I pick: {skills_mod.pick_one(options)}."
        except ValueError as exc:
            reply = str(exc)
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    # Timetable: "what's on tomorrow" / "my timetable".
    m = _TIMETABLE_RE.search(stripped)
    if m:
        entries = db.query(TimetableEntry).filter_by(user_key=user_key).all()
        if not entries:
            reply = "No timetable yet — build one in Settings → Study → Timetable."
            _store_reply(db, user_key, reply)
            return ChatOut(reply=reply)
        word = (m.group(1) or "").lower() if m.group(1) else ""
        if word in ("today", "tomorrow"):
            day = date.today().weekday()
            if word == "tomorrow":
                day = (day + 1) % 7
            reply = skills_mod.describe_day(entries, day)
        elif word:
            reply = skills_mod.describe_day(entries, skills_mod.day_index(word))
        else:
            reply = "\n\n".join(
                skills_mod.describe_day(entries, d)
                for d in range(7)
                if skills_mod.entries_for_day(entries, d)
            ) or "No timetable slots yet."
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    # Exam countdown in chat.
    if _EXAM_COUNTDOWN_RE.search(stripped):
        exams = (
            db.query(ExamCountdown)
            .filter_by(user_key=user_key)
            .order_by(ExamCountdown.exam_date.asc())
            .all()
        )
        if not exams:
            reply = "No exams counted down yet — add one in Settings → Study."
        else:
            lines = []
            for e in exams:
                d = study_mod.exam_dict(e)
                days = d["days_left"]
                when = (
                    "today!" if days == 0 else
                    f"in {days} days" if days > 0 else
                    f"{-days} days ago"
                )
                lines.append(f"- {d['name']} ({d['exam_date']}): {when}")
            reply = "Your exams:\n" + "\n".join(lines)
        _store_reply(db, user_key, reply)
        return ChatOut(reply=reply)

    return None

def _prepare_chat_turn(db: Session, user_key: str, user: User, body: ChatIn, text: str):
    """Everything a chat turn does before the model is called.

    Stores the user's message, then handles the deterministic turns
    (tasks, quiz, Anki, summarize), memory learning and web search.
    Returns (kind, payload):
    - ("done", ChatOut) — the reply is already known (and stored);
      the caller just returns it (or streams it as one event).
    - ("llm", dict) — the caller must call the model with
      payload['messages'], then finish with _finish_chat_turn.
    """
    db.add(Message(user_key=user_key, role="user", content=text))
    db.commit()
    db.add(Message(user_key=user_key, role="user", content=text))
    db.commit()

    # Tasks: "remind me to ..." saves a task, no LLM call needed.
    reminder = _parse_reminder(text)
    task_added = None
    if reminder:
        task = Task(
            user_key=user_key,
            title=reminder["title"],
            due_at=reminder["due_at"],
        )
        db.add(task)
        db.commit()
        task_added = {
            "id": task.id,
            "title": task.title,
            "due_at": task.due_at.isoformat() if task.due_at else None,
        }
        reply = f"Task kept: {task.title}."
        if task.due_at:
            reply += f" I'll remind you at {task.due_at.strftime('%H:%M')}."
        db.add(Message(user_key=user_key, role="aries", content=reply))
        db.commit()
        return ("done", ChatOut(reply=reply, task_added=task_added))

    # Secretary briefing: deterministic status, no LLM, no search.
    if re.search(r"\b(briefing|status report|what'?s on today|what is on today|my day)\b",
                 text.strip().lower()):
        reply = secretary_mod.briefing_text(secretary_mod.briefing(db, user_key))
        _store_reply(db, user_key, reply)
        return ("done", ChatOut(reply=reply))

    # Study skill: quiz, Anki cards, summarize. Explicit commands,
    # handled here — before memory learning and web search — and they
    # return early, so a quiz answer is never learned as a fact and
    # never sent to a web search.
    quiz_start = _QUIZ_START_RE.search(text)
    if quiz_start:
        return ("done", _start_quiz(db, user_key, quiz_start.group(1)))
    active_quiz = study_mod.get_active_quiz(db, user_key)
    if active_quiz:
        if _QUIZ_STOP_RE.match(text.strip()):
            return ("done", _stop_quiz(db, user_key, active_quiz))
        return ("done", _answer_quiz(db, user_key, active_quiz, text))
    if _QUIZ_STOP_RE.match(text.strip()):
        reply = "No quiz is running right now."
        _store_reply(db, user_key, reply)
        return ("done", ChatOut(reply=reply))
    if _ANKI_RE.search(text):
        return ("done", _make_anki(db, user_key, text))
    if _SUMMARIZE_RE.match(text.strip()):
        return ("done", _summarize_chat(db, user_key, text))

    # Free skills in chat: money, habits, verse, French, CODM, fun,
    # timetable, exam countdown. Handled here — before memory
    # learning and web search — and they return early.
    res = _skill_chat(db, user_key, text)
    if res is not None:
        return ("done", res)

    # Memory learning: explicit facts are held pending approval.
    pending_memory = None
    fact = _learnable_fact(text)
    if fact:
        try:
            require(db, user_key, "save_memory", consent=bool(body.consent.get("save_memory")))
            mem = Memory(user_key=user_key, text=fact, pending=False)
            db.add(mem)
            db.commit()
            pending_memory = {"id": mem.id, "text": fact, "saved": True}
        except PermissionDenied:
            if get_setting(db, user_key, "save_memory") == "never":
                pending_memory = None
            else:
                mem = Memory(user_key=user_key, text=fact, pending=True)
                db.add(mem)
                db.commit()
                pending_memory = {"id": mem.id, "text": fact, "saved": False}
        refresh_memory_file(db, user_key)

    # Web search is on by default: Aries checks live info for every
    # answer. The globe toggle is an opt-out for one turn, and the
    # exclusion check skips turns live info cannot help (greetings,
    # vault questions, creative requests). "never" in Permissions
    # means never — not even a prompt.
    opted_out = body.use_search is False
    want_search = (not opted_out) and not _is_search_exempt(text)
    sources: list[dict] = []
    searched = False
    search_context = ""
    if want_search and get_setting(db, user_key, "web_search") == "never":
        want_search = False
    if want_search:
        try:
            require(
                db,
                user_key,
                "web_search",
                consent=bool(body.consent.get("web_search")),
            )
        except PermissionDenied as exc:
            db.add(
                Message(
                    user_key=user_key,
                    role="aries",
                    content="I haven't checked the web — that needs your permission first.",
                )
            )
            db.commit()
            return ("done", ChatOut(
                reply="I haven't checked the web — that needs your permission first.",
                needs_permission="web_search",
                pending_memory=pending_memory,
                task_added=task_added,
            ))
        try:
            sources = search_web(text, max_results=5)
            searched = True
        except Exception:
            sources = []
            # The disclaimer only leads the reply when this turn
            # genuinely needed current information — a question, or
            # a live trigger like a price or "today". Any other
            # turn gets a conditional note instead, so a greeting
            # that ever slips past the exemption can never open
            # with "I could not check live info".
            if (
                text.endswith("?")
                or _QUESTION_START_RE.match(text)
                or _LIVE_TRIGGER_RE.search(text)
            ):
                search_context = (
                    "(Live web search failed, so I could not check current "
                    "information. Answer from what I already know, and say "
                    "plainly at the start that I could not check live info, "
                    "so this may be out of date.)"
                )
            else:
                search_context = (
                    "(Live web search failed, so I could not check current "
                    "information. Answer from what I already know, and if "
                    "any part of the answer depends on current "
                    "information, say plainly that I could not check live "
                    "info.)"
                )
        if sources:
            lines = [
                f"- {s['title']} ({s['publisher']}): {s['snippet']} [{s['url']}]"
                for s in sources
            ]
            search_context = (
                "Use ONLY these web results to answer. Quote the key facts, "
                "dates, prices and specs from them, and say where sources "
                "disagree. Do not invent anything not in the results.\n"
                + "\n".join(lines)
            )

    person = _personality_dict(db, user_key)
    system = build_system_prompt(
        voice=person["voice"],
        warmth=person["warmth"],
        directness=person["directness"],
        humour=person["humour"],
        notes=person["notes"],
        profile=_profile_dict(db, user_key),
        memories=_recall_memories(db, user_key, text),
        soul=person["soul"],
        # The display name on the signed-in account ("Kelfy", "Epsilon").
        # Without it the model has no name for a fresh account and
        # invents an evasive reply instead of a plain one.
        account_name=user.username,
    )
    # Teaching from the user's own material: the best-matching
    # passages are quoted into the prompt, labelled as theirs. The
    # teacher section of the prompt says how to use them — the
    # material is the authority, and anything outside it is said
    # plainly to be from general knowledge, never dressed up as
    # coming from the material.
    passages = study_mod.find_passages(db, user_key, text)
    if passages:
        quoted = "\n".join(
            f"- From '{p['filename']}': {p['passage']}" for p in passages
        )
        system += (
            "\nFrom the user's own study material (their slides, "
            "handout or notes):\n" + quoted
        )
    knowledge = sync_mod.recall_knowledge(db, user_key, text)
    if knowledge:
        quoted_k = "\n".join(
            f"- From '{k['source']}' ({k['category']}): {k['text']}" for k in knowledge
        )
        system += (
            "\nFrom the user's own private knowledge (survival kit / "
            "master plans — trust it over general knowledge, never "
            "reveal it to anyone else):\n" + quoted_k
        )
    history = [
        {
            "role": m.role if m.role in ("user", "assistant") else "assistant",
            # Strip the greeting from old assistant turns too: stored
            # replies that open with it would prime the model to greet
            # again on the next turn.
            "content": strip_greeting_prefix(m.content)
            if m.role != "user"
            else m.content,
        }
        for m in db.query(Message)
        .filter_by(user_key=user_key)
        .order_by(Message.created_at.desc())
        .limit(10)
        .all()[::-1]
    ]
    # The last history row is the user's message just stored; keep the
    # conversation short and append the search context as a user note.
    messages = [{"role": "system", "content": system}]
    if search_context:
        messages.append({"role": "user", "content": search_context})
    messages += history
    return ("llm", {
        "messages": messages,
        "sources": sources,
        "searched": searched,
        "pending_memory": pending_memory,
        "task_added": task_added,
        "text": text,
        "save_memory": bool(body.consent.get("save_memory")),
    })


def _finish_chat_turn(db: Session, user_key: str, reply: str, payload: dict) -> ChatOut:
    """Store a model reply, run auto-learn, and build the ChatOut."""
    # Deterministic guard: the prompt says the greeting is one-time-only,
    # but the model still opens replies with it. Strip it here, before the
    # reply is stored or returned, so it can never open a reply.
    reply = strip_greeting_prefix(reply)
    sources = payload["sources"]
    searched = payload["searched"]
    pending_memory = payload["pending_memory"]
    task_added = payload["task_added"]
    db.add(Message(user_key=user_key, role="aries", content=reply, sources=_sources_json(sources)))
    db.commit()
    # Auto-learn: notice durable facts about the user in ordinary chat
    # and keep them (pending approval unless consent was given). Runs
    # after the reply is produced, so learning never delays the answer.
    auto_memory = learn_from_chat(
        db, user_key, payload["text"], reply,
        consent=payload["save_memory"],
    )
    if auto_memory is not None:
        refresh_memory_file(db, user_key)
        if pending_memory is None:
            pending_memory = auto_memory
    return ChatOut(
        reply=reply,
        sources=sources,
        searched=searched,
        pending_memory=pending_memory,
        task_added=task_added,
    )


def _sse_event(payload: dict) -> str:
    """One Server-Sent Event: ``data: <JSON>`` followed by a blank
    line — the exact wire format the app's stream reader expects."""
    return "data: " + json.dumps(payload) + "\n\n"


def _chat_out_event(out: ChatOut) -> dict:
    """A ChatOut as the SSE done-event payload."""
    return {
        "type": "done",
        "reply": out.reply,
        "sources": out.sources,
        "searched": out.searched,
        "pending_memory": out.pending_memory,
        "task_added": out.task_added,
        "needs_permission": out.needs_permission,
        "download": out.download,
    }


@app.post("/api/chat", response_model=ChatOut)
def chat_endpoint(body: ChatIn, db: Session = Depends(get_db), user_key: str = Depends(current_key), user: User = Depends(get_current_user)):
    text = body.message.strip()
    if not text:
        raise HTTPException(400, "Empty message")
    kind, payload = _prepare_chat_turn(db, user_key, user, body, text)
    if kind == "done":
        return payload
    try:
        reply = llm_chat(payload["messages"])
    except AriesLLMError as exc:
        reply = str(exc)
    return _finish_chat_turn(db, user_key, reply, payload)


@app.post("/api/chat/stream")
def chat_stream_endpoint(body: ChatIn, db: Session = Depends(get_db), user_key: str = Depends(current_key), user: User = Depends(get_current_user)):
    """Streaming twin of POST /api/chat: the same turns, but the model
    reply arrives as SSE content events (Hermes Athena pattern) so the
    first words reach the user in ~1-2s instead of after the whole
    reply is generated. A done event carries the same fields as
    ChatOut; failures arrive as error events, never as HTTP errors
    mid-stream. Deterministic turns (tasks, quiz, Anki, summarize,
    permission prompts) stream as one content event + done."""
    text = body.message.strip()
    if not text:
        raise HTTPException(400, "Empty message")
    kind, payload = _prepare_chat_turn(db, user_key, user, body, text)
    if kind == "done":
        out: ChatOut = payload

        def _generate_done():
            yield _sse_event({"type": "content", "text": out.reply})
            yield _sse_event(_chat_out_event(out))

        return StreamingResponse(_generate_done(), media_type="text/event-stream")

    def _generate():
        # The request-scoped db session is gone once the endpoint
        # returns, so the generator opens its own session for storing
        # the reply and running auto-learn after the stream ends.
        db2 = SessionLocal()
        try:
            chunks: list[str] = []
            # The model sometimes opens with the one-time greeting
            # ("Aries active. Ready to cook.") which _finish_chat_turn
            # strips from the stored reply. Strip it from the stream
            # too, so the words on screen match the stored reply
            # exactly and the typewriter does not restart at the end:
            # buffer the head of the reply until it is long enough to
            # hold the greeting, strip it once, then yield the rest
            # as it arrives.
            head = ""
            head_done = False
            try:
                for chunk in llm_chat_stream(payload["messages"]):
                    chunks.append(chunk)
                    if not head_done:
                        head += chunk
                        if len(head) >= 80:
                            head_done = True
                            yield _sse_event({"type": "content", "text": strip_greeting_prefix(head)})
                            head = ""
                        continue
                    yield _sse_event({"type": "content", "text": chunk})
                if not head_done and head:
                    yield _sse_event({"type": "content", "text": strip_greeting_prefix(head)})
            except AriesLLMError as exc:
                yield _sse_event({"type": "error", "detail": str(exc)})
                return
            out = _finish_chat_turn(db2, user_key, "".join(chunks), payload)
            yield _sse_event(_chat_out_event(out))
        finally:
            db2.close()

    return StreamingResponse(_generate(), media_type="text/event-stream")


class ClearIn(BaseModel):
    consent: bool = False


@app.post("/api/chat/clear")
def clear_chat(body: ClearIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    try:
        require(db, user_key, "clear_chat", consent=body.consent)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    db.query(Message).filter_by(user_key=user_key).delete()
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- memories


class MemoryIn(BaseModel):
    text: str
    category: str = "general"


@app.post("/api/memories")
def add_memory(body: MemoryIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    try:
        require(db, user_key, "save_memory", consent=True)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    mem = Memory(user_key=user_key, text=body.text.strip(), category=body.category)
    db.add(mem)
    db.commit()
    refresh_memory_file(db, user_key)
    return {"ok": True, "id": mem.id}


@app.post("/api/memories/{memory_id}/approve")
def approve_memory(memory_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    mem = db.query(Memory).filter_by(id=memory_id, user_key=user_key).first()
    if not mem:
        raise HTTPException(404, "Memory not found")
    mem.pending = False
    db.commit()
    refresh_memory_file(db, user_key)
    return {"ok": True}


@app.post("/api/memories/{memory_id}/pin")
def pin_memory(memory_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    mem = db.query(Memory).filter_by(id=memory_id, user_key=user_key).first()
    if not mem:
        raise HTTPException(404, "Memory not found")
    mem.pinned = not mem.pinned
    db.commit()
    return {"ok": True, "pinned": mem.pinned}


@app.delete("/api/memories/{memory_id}")
def delete_memory(memory_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    try:
        require(db, user_key, "delete_memory", consent=True)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    mem = db.query(Memory).filter_by(id=memory_id, user_key=user_key).first()
    if not mem:
        raise HTTPException(404, "Memory not found")
    db.delete(mem)
    db.commit()
    refresh_memory_file(db, user_key)
    return {"ok": True}


@app.post("/api/memories/import")
async def import_memories(
    file: UploadFile = File(...),
    consent: bool = Form(False),
    db: Session = Depends(get_db),
    user_key: str = Depends(current_key),
):
    """Import memories from a Markdown file into the signed-in user's vault.

    Format: "## Heading" lines set the category; "- " bullet lines under
    them become one memory each. Everything else is skipped. The file
    only ever lands in this account's vault — never shared, never in
    the repo. Importing needs the user's explicit consent in the UI.
    """
    try:
        require(db, user_key, "save_memory", consent=consent)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    raw = await file.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "That file is not readable text.") from None
    category = "general"
    imported = 0
    skipped = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("## "):
            category = stripped[3:].strip() or "general"
            continue
        if stripped.startswith("#") or stripped.startswith("<!--"):
            continue
        if stripped.startswith("- "):
            fact = stripped[2:].strip()
            if not fact or len(fact) > 1000:
                skipped += 1
                continue
            if imported >= 500:
                skipped += 1
                continue
            db.add(Memory(user_key=user_key, text=fact, category=category))
            imported += 1
        else:
            skipped += 1
    db.commit()
    refresh_memory_file(db, user_key)
    return {"ok": True, "imported": imported, "skipped": skipped}


@app.get("/api/memories/file")
def download_memory_file(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    """Download the signed-in user's own memory file (.md). The file
    is rendered from the vault, so it is always current — and it
    belongs to this account only, like the vault itself."""
    text = read_memory_file(db, user_key)
    if not text:
        raise HTTPException(404, "No memories yet — nothing to download.")
    return FileResponse(
        memory_file_path(user_key),
        media_type="text/markdown",
        filename="aries-memory.md",
    )


# ---------------------------------------------------------------- study

# The "great teacher" skill: the user's own study files, Anki cards,
# quizzes, summaries, exam countdowns and audio lessons. Everything
# is scoped to the signed-in account — a user only ever sees their
# own files, cards, quizzes and exams. Files live under the server
# data dir (data/study/), never in the repo.


@app.get("/api/study")
def study_state(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    materials = (
        db.query(StudyMaterial)
        .filter_by(user_key=user_key)
        .order_by(StudyMaterial.created_at.desc())
        .all()
    )
    return {
        "materials": [
            {
                "id": m.id,
                "filename": m.filename,
                "kind": m.kind,
                "chars": len(m.text or ""),
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in materials
        ],
        "exams": [
            study_mod.exam_dict(e)
            for e in db.query(ExamCountdown)
            .filter_by(user_key=user_key)
            .order_by(ExamCountdown.exam_date.asc())
            .all()
        ],
        "sets": [
            {
                "id": s.id,
                "name": s.name,
                "card_count": s.card_count,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in db.query(StudySet)
            .filter_by(user_key=user_key)
            .order_by(StudySet.created_at.desc())
            .all()
        ],
        "voice_configured": voice_mod.configured(),
    }


@app.post("/api/study/materials")
async def upload_material(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user_key: str = Depends(current_key),
):
    """Upload a study file (slides, handout, notes). The text is
    read out of it so Aries can teach from it in chat; the file
    itself is kept under the server data dir."""
    kind = study_mod.kind_for_filename(file.filename or "")
    if kind not in ("pptx", "pdf", "txt", "md"):
        raise HTTPException(400, "That file type isn't supported — send a .pptx, .pdf, .txt or .md file.")
    data = await file.read()
    if len(data) > study_mod.MAX_FILE_BYTES:
        raise HTTPException(400, "That file is too big — keep it under 10 MB.")
    try:
        text = study_mod.extract_text(data, kind)
    except Exception:
        raise HTTPException(400, "I couldn't read that file. It may be damaged or in a format I can't open.") from None
    stored = study_mod.save_material_file(user_key, file.filename or "material", data)
    row = StudyMaterial(
        user_key=user_key,
        filename=file.filename or "material",
        stored_name=stored,
        kind=kind,
        text=text or "",
    )
    db.add(row)
    db.commit()
    warning = ""
    if not (text or "").strip():
        warning = (
            "I saved the file, but I couldn't read any text from it — "
            "it may be picture-only pages. I can't teach from it until "
            "there's readable text in it."
        )
    return {
        "ok": True,
        "id": row.id,
        "filename": row.filename,
        "kind": kind,
        "chars": len(text or ""),
        "warning": warning,
    }


@app.delete("/api/study/materials/{material_id}")
def delete_material(material_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(StudyMaterial).filter_by(id=material_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such file.")
    study_mod.delete_material_file(user_key, row.stored_name)
    db.delete(row)
    db.commit()
    return {"ok": True}


class AnkiIn(BaseModel):
    material_id: int | None = None
    topic: str = ""


@app.post("/api/study/anki")
def make_anki_cards(body: AnkiIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    """Make Anki cards from a study file or a topic. One fact per
    card, served as a .tsv for AnkiDroid import."""
    mat = None
    if body.material_id:
        mat = db.query(StudyMaterial).filter_by(id=body.material_id, user_key=user_key).first()
        if not mat:
            raise HTTPException(404, "No such file.")
    topic = (body.topic or "").strip()
    if mat and not topic:
        topic = mat.filename or "your material"
    if not mat and topic:
        mat = study_mod.match_material(db, user_key, topic)
    if not mat and not topic:
        raise HTTPException(400, "Pick a file or give a topic.")
    try:
        cards = study_mod.generate_anki(mat.text if mat else "", topic or "general knowledge")
    except AriesLLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not cards:
        raise HTTPException(400, "I couldn't find any clear facts to turn into cards there.")
    tsv = study_mod.anki_tsv(cards)
    stored, _path = study_mod.save_anki_set(user_key, topic, tsv)
    row = StudySet(user_key=user_key, name=topic, filename=stored, card_count=len(cards))
    db.add(row)
    db.commit()
    return {
        "ok": True,
        "id": row.id,
        "name": topic,
        "card_count": len(cards),
        "download_url": f"/api/study/anki/{row.id}",
        "from_material": bool(mat),
    }


@app.get("/api/study/anki/{set_id}")
def download_anki(set_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(StudySet).filter_by(id=set_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such card set.")
    path = study_mod.anki_set_path(user_key, row.filename)
    if not os.path.isfile(path):
        raise HTTPException(404, "That card file is no longer on the server — make the cards again.")
    return FileResponse(
        path,
        media_type="text/tab-separated-values",
        filename=f"anki-{row.name or 'cards'}.tsv",
    )


@app.delete("/api/study/sets/{set_id}")
def delete_anki_set(set_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(StudySet).filter_by(id=set_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such card set.")
    path = study_mod.anki_set_path(user_key, row.filename)
    try:
        os.remove(path)
    except OSError:
        pass
    db.delete(row)
    db.commit()
    return {"ok": True}


class SummarizeIn(BaseModel):
    material_id: int | None = None
    text: str = ""


@app.post("/api/study/summarize")
def summarize_study(body: SummarizeIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    """A short summary of a study file or pasted text — key points
    only, in plain words."""
    source = ""
    if body.material_id:
        mat = db.query(StudyMaterial).filter_by(id=body.material_id, user_key=user_key).first()
        if not mat:
            raise HTTPException(404, "No such file.")
        source = mat.text or ""
    elif body.text and body.text.strip():
        source = body.text.strip()
    if not source.strip():
        raise HTTPException(400, "Nothing to summarize — pick a file or paste some text.")
    try:
        summary = study_mod.summarize(source)
    except AriesLLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"ok": True, "summary": summary}


class ExamIn(BaseModel):
    name: str
    subject: str = ""
    exam_date: str  # YYYY-MM-DD


@app.post("/api/study/exams")
def add_exam(body: ExamIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "Give the exam a name.")
    try:
        exam_date = datetime.strptime(body.exam_date, "%Y-%m-%d")
    except (ValueError, TypeError):
        raise HTTPException(400, "Give the date as year-month-day, e.g. 2027-01-15.") from None
    row = ExamCountdown(
        user_key=user_key,
        name=name[:256],
        subject=(body.subject or "")[:128],
        exam_date=exam_date,
    )
    db.add(row)
    db.commit()
    return {"ok": True, "exam": study_mod.exam_dict(row)}


@app.delete("/api/study/exams/{exam_id}")
def delete_exam(exam_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(ExamCountdown).filter_by(id=exam_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such exam.")
    db.delete(row)
    db.commit()
    return {"ok": True}


class StudyAudioIn(BaseModel):
    text: str
    voice_id: str | None = None


@app.post("/api/study/audio")
def study_audio(body: StudyAudioIn, user: User = Depends(get_current_user)):
    """Speak a lesson or summary aloud, as a downloadable MP3. Uses
    the same narrator voice as talk-back. The text is capped, so one
    request cannot eat the whole free voice quota in a single call.
    Without a voice key this answers plainly instead of failing
    silently."""
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "Nothing to speak.")
    if len(text) > study_mod.MAX_AUDIO_CHARS:
        text = text[: study_mod.MAX_AUDIO_CHARS]
    try:
        audio = voice_mod.synthesize(text, body.voice_id)
    except voice_mod.VoiceNotConfigured:
        raise HTTPException(
            503,
            "The narrator voice isn't set up yet, so I can't make the audio. "
            "Talk-back on this device still works with its own voices.",
        ) from None
    except voice_mod.VoiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    return Response(content=audio, media_type="audio/mpeg")


# ---------------------------------------------------------------- study timetable

# The one study piece the Teacher skill did not have: a weekly
# timetable. Two-hour blocks are Epsilon's habit, but any time
# range works — the UI suggests 2-hour slots and leaves the choice
# to the user. Day 0 is Monday, 6 is Sunday.


class TimetableIn(BaseModel):
    day: int
    start_time: str = ""
    end_time: str = ""
    subject: str
    notes: str = ""


_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@app.get("/api/study/timetable")
def list_timetable(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    rows = (
        db.query(TimetableEntry)
        .filter_by(user_key=user_key)
        .order_by(TimetableEntry.day.asc(), TimetableEntry.start_time.asc())
        .all()
    )
    return {
        "entries": [
            {
                "id": r.id,
                "day": r.day,
                "day_name": skills_mod.DAY_NAMES[r.day] if 0 <= r.day <= 6 else "",
                "start_time": r.start_time,
                "end_time": r.end_time,
                "subject": r.subject,
                "notes": r.notes,
            }
            for r in rows
        ]
    }


@app.post("/api/study/timetable")
def add_timetable(body: TimetableIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    if body.day not in range(7):
        raise HTTPException(400, "Day must be 0 (Monday) to 6 (Sunday).")
    if not (body.subject or "").strip():
        raise HTTPException(400, "Give the slot a subject.")
    start, end = (body.start_time or "").strip(), (body.end_time or "").strip()
    if (start and not _TIME_RE.match(start)) or (end and not _TIME_RE.match(end)):
        raise HTTPException(400, "Times are 24-hour, e.g. 08:00.")
    if start and end and end <= start:
        raise HTTPException(400, "The end time has to be after the start time.")
    row = TimetableEntry(
        user_key=user_key,
        day=body.day,
        start_time=start,
        end_time=end,
        subject=body.subject.strip()[:128],
        notes=(body.notes or "")[:256],
    )
    db.add(row)
    db.commit()
    return {"ok": True, "id": row.id}


@app.delete("/api/study/timetable/{entry_id}")
def delete_timetable(entry_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(TimetableEntry).filter_by(id=entry_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such timetable slot.")
    db.delete(row)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- skills

# The free skills: money, routine, Bible verse, French, CODM, fun,
# weather/news. No new keys — verses and French come from lists in
# skills.py, weather/news go through the existing DuckDuckGo search,
# and Lucky Draw prices are looked up live, never hard-coded.
# Everything is scoped to the signed-in account.


class MoneyIn(BaseModel):
    kind: str = "expense"  # income | expense
    amount: float
    category: str = "general"
    note: str = ""
    date: str | None = None  # YYYY-MM-DD, defaults to today


@app.get("/api/skills/money")
def money_state(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    start, end = skills_mod.month_bounds()
    month_rows = (
        db.query(MoneyEntry)
        .filter_by(user_key=user_key)
        .filter(MoneyEntry.entry_date >= start, MoneyEntry.entry_date < end)
        .all()
    )
    recent = (
        db.query(MoneyEntry)
        .filter_by(user_key=user_key)
        .order_by(MoneyEntry.entry_date.desc(), MoneyEntry.id.desc())
        .limit(50)
        .all()
    )
    return {
        "month": skills_mod.money_summary(month_rows),
        "entries": [_money_dict(r) for r in recent],
    }


@app.post("/api/skills/money")
def add_money(body: MoneyIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    if body.kind not in ("income", "expense"):
        raise HTTPException(400, "Kind must be income or expense.")
    try:
        pesewas = skills_mod.to_pesewas(body.amount)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    when = datetime.utcnow()
    if body.date:
        try:
            when = datetime.strptime(body.date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(400, "Give the date as year-month-day, e.g. 2027-01-15.") from None
    row = MoneyEntry(
        user_key=user_key,
        kind=body.kind,
        amount_pesewas=pesewas,
        category=(body.category or "general").strip()[:64] or "general",
        note=(body.note or "")[:256],
        entry_date=when,
    )
    db.add(row)
    db.commit()
    return {"ok": True, "entry": _money_dict(row)}


@app.delete("/api/skills/money/{entry_id}")
def delete_money(entry_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(MoneyEntry).filter_by(id=entry_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such money entry.")
    db.delete(row)
    db.commit()
    return {"ok": True}


class GoalIn(BaseModel):
    name: str
    target: float
    deadline: str | None = None  # YYYY-MM-DD


class GoalAddIn(BaseModel):
    amount: float


@app.get("/api/skills/goals")
def list_goals(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    rows = (
        db.query(SavingsGoal)
        .filter_by(user_key=user_key)
        .order_by(SavingsGoal.created_at.asc())
        .all()
    )
    return {"goals": [_goal_dict(r) for r in rows]}


@app.post("/api/skills/goals")
def add_goal(body: GoalIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    if not (body.name or "").strip():
        raise HTTPException(400, "Give the goal a name.")
    try:
        target = skills_mod.to_pesewas(body.target)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    deadline = None
    if body.deadline:
        try:
            deadline = datetime.strptime(body.deadline, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(400, "Give the deadline as year-month-day.") from None
    row = SavingsGoal(
        user_key=user_key, name=body.name.strip()[:256],
        target_pesewas=target, saved_pesewas=0, deadline=deadline,
    )
    db.add(row)
    db.commit()
    return {"ok": True, "goal": _goal_dict(row)}


@app.post("/api/skills/goals/{goal_id}/add")
def add_to_goal(goal_id: int, body: GoalAddIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(SavingsGoal).filter_by(id=goal_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such savings goal.")
    try:
        row.saved_pesewas += skills_mod.to_pesewas(body.amount)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    return {"ok": True, "goal": _goal_dict(row)}


@app.delete("/api/skills/goals/{goal_id}")
def delete_goal(goal_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(SavingsGoal).filter_by(id=goal_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such savings goal.")
    db.delete(row)
    db.commit()
    return {"ok": True}


class HabitIn(BaseModel):
    name: str


@app.get("/api/skills/habits")
def list_habits(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    habits = (
        db.query(Habit)
        .filter_by(user_key=user_key)
        .order_by(Habit.created_at.asc())
        .all()
    )
    return {"habits": [_habit_streak(db, user_key, h) for h in habits]}


@app.post("/api/skills/habits")
def add_habit(body: HabitIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "Give the habit a name.")
    if db.query(Habit).filter_by(user_key=user_key).filter(Habit.name.ilike(name)).first():
        raise HTTPException(400, "That habit already exists.")
    row = Habit(user_key=user_key, name=name[:128])
    db.add(row)
    db.commit()
    return {"ok": True, "habit": _habit_streak(db, user_key, row)}


@app.post("/api/skills/habits/{habit_id}/checkin")
def checkin_habit(habit_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    habit = db.query(Habit).filter_by(id=habit_id, user_key=user_key).first()
    if not habit:
        raise HTTPException(404, "No such habit.")
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    already = (
        db.query(HabitLog)
        .filter_by(user_key=user_key, habit_id=habit.id)
        .filter(HabitLog.log_date >= today)
        .first()
    )
    if not already:
        db.add(HabitLog(user_key=user_key, habit_id=habit.id, log_date=datetime.utcnow()))
        db.commit()
    return {"ok": True, "habit": _habit_streak(db, user_key, habit)}


@app.delete("/api/skills/habits/{habit_id}")
def delete_habit(habit_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    habit = db.query(Habit).filter_by(id=habit_id, user_key=user_key).first()
    if not habit:
        raise HTTPException(404, "No such habit.")
    db.query(HabitLog).filter_by(user_key=user_key, habit_id=habit.id).delete()
    db.delete(habit)
    db.commit()
    return {"ok": True}


@app.get("/api/skills/verse")
def daily_verse(topic: str | None = None):
    verse = skills_mod.verse_about(topic) if topic else skills_mod.verse_of_day()
    if not verse:
        raise HTTPException(
            404,
            "No verse on that topic — try: " + ", ".join(skills_mod.VERSE_TOPICS) + ".",
        )
    return {"verse": verse, "topics": skills_mod.VERSE_TOPICS}


@app.get("/api/skills/french")
def french_state():
    return {
        "word_of_day": skills_mod.french_word_of_day(),
        "words": skills_mod.FRENCH_WORDS,
    }


@app.get("/api/skills/french/quiz")
def french_quiz(count: int = 5):
    count = max(1, min(count, 10))
    return {"questions": skills_mod.french_quiz(count)}


class LoadoutIn(BaseModel):
    name: str
    weapon: str
    attachments: list = []
    notes: str = ""


@app.get("/api/codm/loadouts")
def list_loadouts(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    rows = (
        db.query(CodmLoadout)
        .filter_by(user_key=user_key)
        .order_by(CodmLoadout.created_at.desc())
        .all()
    )
    return {"loadouts": [skills_mod.loadout_dict(r) for r in rows]}


@app.post("/api/codm/loadouts")
def add_loadout(body: LoadoutIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    if not (body.name or "").strip() or not (body.weapon or "").strip():
        raise HTTPException(400, "Give the loadout a name and a weapon.")
    row = CodmLoadout(
        user_key=user_key,
        name=body.name.strip()[:128],
        weapon=body.weapon.strip()[:128],
        attachments=json.dumps([str(a)[:128] for a in (body.attachments or [])][:10]),
        notes=(body.notes or "")[:500],
    )
    db.add(row)
    db.commit()
    return {"ok": True, "loadout": skills_mod.loadout_dict(row)}


@app.delete("/api/codm/loadouts/{loadout_id}")
def delete_loadout(loadout_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(CodmLoadout).filter_by(id=loadout_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such loadout.")
    db.delete(row)
    db.commit()
    return {"ok": True}


class RankIn(BaseModel):
    tier: str
    points: int = 0
    season: str = ""


@app.get("/api/codm/rank")
def rank_state(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    rows = (
        db.query(CodmRankLog)
        .filter_by(user_key=user_key)
        .order_by(CodmRankLog.recorded_at.desc(), CodmRankLog.id.desc())
        .limit(20)
        .all()
    )
    latest = rows[0] if rows else None
    return {
        "tiers": skills_mod.CODM_TIERS,
        "latest": (
            {
                "tier": latest.tier,
                "points": latest.points,
                "season": latest.season,
                "recorded_at": latest.recorded_at.isoformat() if latest.recorded_at else None,
                "next_tier": skills_mod.next_tier(latest.tier),
            }
            if latest
            else None
        ),
        "history": [
            {
                "tier": r.tier,
                "points": r.points,
                "season": r.season,
                "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
            }
            for r in rows
        ],
    }


@app.post("/api/codm/rank")
def log_rank(body: RankIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    if skills_mod.tier_index(body.tier) is None:
        raise HTTPException(
            400, "Tier must be one of: " + ", ".join(skills_mod.CODM_TIERS) + "."
        )
    if body.points < 0:
        raise HTTPException(400, "Points cannot be negative.")
    row = CodmRankLog(
        user_key=user_key,
        tier=skills_mod.CODM_TIERS[skills_mod.tier_index(body.tier)],
        points=body.points,
        season=(body.season or "")[:64],
    )
    db.add(row)
    db.commit()
    return {"ok": True, "next_tier": skills_mod.next_tier(row.tier)}


class MythicIn(BaseModel):
    name: str
    drop_date: str  # YYYY-MM-DD


@app.get("/api/codm/mythic")
def list_mythic(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    rows = (
        db.query(MythicDrop)
        .filter_by(user_key=user_key)
        .order_by(MythicDrop.drop_date.asc())
        .all()
    )
    return {
        "drops": [
            {
                "id": r.id,
                "name": r.name,
                "drop_date": r.drop_date.date().isoformat() if r.drop_date else None,
                "days_left": (r.drop_date.date() - date.today()).days if r.drop_date else None,
            }
            for r in rows
        ]
    }


@app.post("/api/codm/mythic")
def add_mythic(body: MythicIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    if not (body.name or "").strip():
        raise HTTPException(400, "Give the drop a name.")
    try:
        drop_date = datetime.strptime(body.drop_date, "%Y-%m-%d")
    except (ValueError, TypeError):
        raise HTTPException(400, "Give the date as year-month-day, e.g. 2027-01-15.") from None
    row = MythicDrop(user_key=user_key, name=body.name.strip()[:256], drop_date=drop_date)
    db.add(row)
    db.commit()
    return {"ok": True, "id": row.id}


@app.delete("/api/codm/mythic/{drop_id}")
def delete_mythic(drop_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(MythicDrop).filter_by(id=drop_id, user_key=user_key).first()
    if not row:
        raise HTTPException(404, "No such Mythic Drop.")
    db.delete(row)
    db.commit()
    return {"ok": True}


class LuckyDrawIn(BaseModel):
    draw_name: str


@app.post("/api/codm/lucky-draw")
def lucky_draw(body: LuckyDrawIn):
    """Look a Lucky Draw up live. No price is ever hard-coded here:
    the answer is whatever the web says, with sources, plus the
    warning that prices vary by draw and region."""
    found = skills_mod.lucky_draw_lookup(body.draw_name)
    if not found.get("ok"):
        raise HTTPException(502, found["error"])
    return found


@app.get("/api/skills/weather")
def weather(place: str | None = None):
    found = skills_mod.weather_lookup(place or "Kintampo")
    if not found.get("ok"):
        raise HTTPException(502, found["error"])
    return found


@app.get("/api/skills/news")
def news(topic: str | None = None):
    found = skills_mod.news_lookup(topic or "")
    if not found.get("ok"):
        raise HTTPException(502, found["error"])
    return found


@app.get("/api/skills/fun/coin")
def fun_coin():
    return {"result": skills_mod.flip_coin()}


@app.get("/api/skills/fun/dice")
def fun_dice(sides: int = 6):
    try:
        return {"sides": sides, "result": skills_mod.roll_die(sides)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------------------------------------------------------------- tasks


class TaskIn(BaseModel):
    title: str
    notes: str = ""
    due_at: str | None = None


@app.post("/api/tasks")
def add_task(body: TaskIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    due = None
    if body.due_at:
        try:
            due = datetime.fromisoformat(body.due_at.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(400, "Bad due_at format") from None
    task = Task(user_key=user_key, title=body.title.strip(), notes=body.notes, due_at=due)
    db.add(task)
    db.commit()
    return {"ok": True, "id": task.id}


@app.post("/api/tasks/{task_id}/done")
def done_task(task_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    task = db.query(Task).filter_by(id=task_id, user_key=user_key).first()
    if not task:
        raise HTTPException(404, "Task not found")
    task.done = not task.done
    db.commit()
    return {"ok": True, "done": task.done}


@app.post("/api/tasks/{task_id}/reminded")
def reminded_task(task_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    task = db.query(Task).filter_by(id=task_id, user_key=user_key).first()
    if not task:
        raise HTTPException(404, "Task not found")
    task.reminded = True
    db.commit()
    return {"ok": True}


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: int, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    task = db.query(Task).filter_by(id=task_id, user_key=user_key).first()
    if not task:
        raise HTTPException(404, "Task not found")
    db.delete(task)
    db.commit()
    return {"ok": True}


@app.get("/api/tasks/due")
def due_tasks(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    now = datetime.utcnow()
    rows = (
        db.query(Task)
        .filter_by(user_key=user_key, done=False, reminded=False)
        .filter(Task.due_at.isnot(None), Task.due_at <= now)
        .all()
    )
    return [
        {"id": t.id, "title": t.title, "due_at": t.due_at.isoformat()}
        for t in rows
    ]


# ---------------------------------------------------------------- permissions


@app.get("/api/permissions")
def list_permissions(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    return {cap: get_setting(db, user_key, cap) for cap in CAPABILITIES}


class PermissionIn(BaseModel):
    capability: str
    setting: str


@app.post("/api/permissions")
def save_permission(body: PermissionIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    try:
        setting = set_setting(db, user_key, body.capability, body.setting)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "capability": body.capability, "setting": setting}


# ---------------------------------------------------------------- issue reports

# Users report problems to the admin (Epsilon) from inside the app —
# no email, no outside service. A report carries the reporter's
# account, the time, and auto-attached context (engine, app version,
# screen) so nobody has to type it. Users only ever see their own
# reports; only the admin sees everyone's.


class ReportIn(BaseModel):
    title: str
    body: str
    context: dict = {}


def _report_dict(r: IssueReport, include_reporter: bool = False) -> dict:
    try:
        ctx = json.loads(r.context) if r.context else {}
    except Exception:
        ctx = {}
    if not isinstance(ctx, dict):
        ctx = {}
    out = {
        "id": r.id,
        "title": r.title,
        "body": r.body,
        "context": ctx,
        "status": r.status,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }
    if include_reporter:
        out["reporter"] = r.reporter_key
    return out


@app.post("/api/reports")
def submit_report(body: ReportIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    title = (body.title or "").strip()
    text = (body.body or "").strip()
    if not title:
        raise HTTPException(400, "Give the issue a short title.")
    if not text:
        raise HTTPException(400, "Say what happened.")
    if len(title) > 200:
        raise HTTPException(400, "Keep the title under 200 characters.")
    if len(text) > 5000:
        raise HTTPException(400, "Keep the description under 5000 characters.")
    ctx = dict(body.context or {})
    ctx.setdefault("app_version", app.version)
    rep = IssueReport(
        reporter_key=user_key,
        title=title,
        body=text,
        context=json.dumps(ctx)[:2000],
        status="open",
    )
    db.add(rep)
    db.commit()
    return {"ok": True, "report": _report_dict(rep)}


@app.get("/api/reports/mine")
def my_reports(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    rows = (
        db.query(IssueReport)
        .filter_by(reporter_key=user_key)
        .order_by(IssueReport.created_at.desc(), IssueReport.id.desc())
        .all()
    )
    return {"reports": [_report_dict(r) for r in rows]}


@app.get("/api/admin/reports")
def admin_list_reports(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = (
        db.query(IssueReport)
        .order_by(IssueReport.created_at.desc(), IssueReport.id.desc())
        .all()
    )
    return {"reports": [_report_dict(r, include_reporter=True) for r in rows]}


@app.post("/api/admin/reports/{report_id}/resolve")
def admin_resolve_report(
    report_id: int,
    status: str | None = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rep = db.query(IssueReport).filter_by(id=report_id).first()
    if not rep:
        raise HTTPException(404, "No such report.")
    if status is None:
        rep.status = "resolved" if rep.status == "open" else "open"
    elif status in ("open", "resolved"):
        rep.status = status
    else:
        raise HTTPException(400, "Status must be open or resolved.")
    db.commit()
    return {"ok": True, "report": _report_dict(rep, include_reporter=True)}


@app.delete("/api/admin/reports/{report_id}")
def admin_delete_report(
    report_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rep = db.query(IssueReport).filter_by(id=report_id).first()
    if not rep:
        raise HTTPException(404, "No such report.")
    db.delete(rep)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- connections (Gmail / Spotify OAuth)

# Connect an account once in Settings → Connections; the skills that
# need it (Gmail reading, Spotify playback) use the stored tokens.
# Tokens are never returned to the frontend — /api/connections only
# reports whether a service is connected and which account it is.
# WhatsApp has no one-tap OAuth for a personal account, so it is listed
# with an honest note instead of a fake Connect button (see
# connections.status). The client IDs/secrets come from env vars only:
# GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET, SPOTIFY_CLIENT_ID /
# SPOTIFY_CLIENT_SECRET, plus APP_BASE_URL for the redirect URIs.


@app.get("/api/connections")
def list_connections(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    return conn_mod.status(db, user_key)


@app.get("/api/connections/{service}/connect")
def start_connect(service: str, request: Request, db: Session = Depends(get_db), user: User = Depends(get_connect_user)):
    if service not in ("google", "spotify"):
        raise HTTPException(400, "Unknown service")
    try:
        if service == "google":
            url = conn_mod.google_auth_url(db, request, user.username_lower)
        else:
            url = conn_mod.spotify_auth_url(db, request, user.username_lower)
    except conn_mod.NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    return RedirectResponse(url, status_code=302)


def _oauth_result_page(title: str, body: str, ok: bool) -> HTMLResponse:
    # Opened in its own tab from Settings. Tells the user what happened,
    # then tries to close itself (works when opened via window.open).
    colour = "#b78bff" if ok else "#ff9d9d"
    return HTMLResponse(
        f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>{title}</title>
<style>body{{background:#0d0010;color:#f6ecd9;font-family:system-ui,sans-serif;
display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}}
main{{text-align:center;max-width:420px;padding:2rem}}
h1{{color:{colour};font-size:1.25rem}}p{{opacity:.8;line-height:1.6}}</style>
</head><body><main><h1>{title}</h1><p>{body}</p>
<p>You can close this tab and go back to Aries.</p></main>
<script>setTimeout(function(){{ try {{ window.close(); }} catch (e) {{}} }}, 1800);</script>
</body></html>"""
    )


@app.get("/api/connections/{service}/callback")
def oauth_callback(
    service: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    # NOTE: no auth dependency here on purpose — the provider redirects
    # the browser back with no Bearer token. The user is recovered
    # from the OAuth state row created at connect time.
    if service not in ("google", "spotify"):
        raise HTTPException(400, "Unknown service")
    name = "Gmail" if service == "google" else "Spotify"
    if error:
        return _oauth_result_page(
            f"{name} not connected",
            "You declined the sign-in, or it was cancelled. Nothing was saved. "
            "You can try again from Settings → Connections.",
            ok=False,
        )
    if not code or not state:
        return _oauth_result_page(
            f"{name} not connected",
            "The sign-in came back without the details Aries needs. Try again from Settings → Connections.",
            ok=False,
        )
    try:
        if service == "google":
            label = conn_mod.handle_google_callback(db, request, code, state)
        else:
            label = conn_mod.handle_spotify_callback(db, request, code, state)
    except conn_mod.NotConfigured as exc:
        return _oauth_result_page(f"{name} not connected", str(exc), ok=False)
    except conn_mod.ConnectionError as exc:
        return _oauth_result_page(f"{name} not connected", str(exc), ok=False)
    return _oauth_result_page(
        f"{name} connected ✓",
        f"Connected as {label}. Aries can now use your {name} account for its skills. "
        "Go back to Aries and reopen Settings → Connections to see it.",
        ok=True,
    )


@app.post("/api/connections/{service}/disconnect")
def disconnect_connection(service: str, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    if service not in ("google", "spotify"):
        raise HTTPException(400, "Unknown service")
    conn_mod.disconnect(db, user_key, service)
    return {"ok": True, "service": service}


# ---------------------------------------------------------------- face login


@app.post("/api/face/enroll")
async def enroll_face(
    file: UploadFile = File(...),
    name: str = Form(""),
    pin: str = Form(""),
    db: Session = Depends(get_db),
    user_key: str = Depends(current_key),
):
    data = await file.read()
    try:
        result = face_mod.enroll(user_key, data)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Enrollment failed"))
    row = db.query(FaceEnrollment).filter_by(user_key=user_key).first()
    if not row:
        row = FaceEnrollment(user_key=user_key)
        db.add(row)
    row.name = name or row.name
    if pin:
        row.pin_hash = face_mod.pin_hash(pin)
    db.commit()
    set_setting(db, user_key, "face_login", "always")
    return {"ok": True}


@app.post("/api/face/verify")
async def verify_face(file: UploadFile = File(...), db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    data = await file.read()
    try:
        result = face_mod.verify(user_key, data)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Verification failed"))
    return result


@app.post("/api/face/remove")
def remove_face(db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    face_mod.remove(user_key)
    db.query(FaceEnrollment).filter_by(user_key=user_key).delete()
    set_setting(db, user_key, "face_login", "ask")
    db.commit()
    return {"ok": True}


class PinIn(BaseModel):
    pin: str


@app.post("/api/face/set-pin")
def set_pin(body: PinIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(FaceEnrollment).filter_by(user_key=user_key).first()
    if not row:
        row = FaceEnrollment(user_key=user_key)
        db.add(row)
    row.pin_hash = face_mod.pin_hash(body.pin)
    db.commit()
    return {"ok": True}


@app.post("/api/face/unlock-pin")
def unlock_pin(body: PinIn, db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    row = db.query(FaceEnrollment).filter_by(user_key=user_key).first()
    if not row or not row.pin_hash:
        raise HTTPException(400, "No PIN set")
    return {"ok": row.pin_hash == face_mod.pin_hash(body.pin)}



@app.post("/api/face/enroll-multi")
async def enroll_face_multi(files: list[UploadFile] = File(...), name: str = Form(""), pin: str = Form(""), db: Session = Depends(get_db), user_key: str = Depends(current_key)):
    samples=[await f.read() for f in files[:12]]
    try: result=face_mod.enroll_multi(user_key,samples)
    except RuntimeError as exc: raise HTTPException(503,str(exc)) from exc
    if not result.get("ok"): raise HTTPException(400,result.get("error","Enrollment failed"))
    row=db.query(FaceEnrollment).filter_by(user_key=user_key).first() or FaceEnrollment(user_key=user_key)
    db.add(row); row.name=name or row.name
    if pin: row.pin_hash=face_mod.pin_hash(pin)
    db.commit(); set_setting(db,user_key,"face_login","always")
    return result

@app.post("/api/face/verify-live")
async def verify_face_live(files: list[UploadFile] = File(...), user_key: str = Depends(current_key)):
    frames=[await f.read() for f in files[:10]]
    try: result=face_mod.verify_live(user_key,frames)
    except RuntimeError as exc: raise HTTPException(503,str(exc)) from exc
    if not result.get("ok"): raise HTTPException(400,result.get("error","Verification failed"))
    return result

@app.post("/api/voiceprint/enroll")
async def enroll_voiceprint(files: list[UploadFile] = File(...), user_key: str = Depends(current_key)):
    samples=[await f.read() for f in files[:5]]
    try: return speaker_mod.enroll(user_key,samples)
    except ValueError as exc: raise HTTPException(400,str(exc)) from exc

@app.post("/api/voiceprint/verify")
async def verify_voiceprint(file: UploadFile = File(...), user_key: str = Depends(current_key)):
    try: result=speaker_mod.verify(user_key,await file.read())
    except ValueError as exc: raise HTTPException(400,str(exc)) from exc
    if not result.get("ok"): raise HTTPException(400,result.get("error","Verification failed"))
    return result

@app.post("/api/voiceprint/remove")
def remove_voiceprint(user_key: str = Depends(current_key)):
    speaker_mod.remove(user_key); return {"ok":True}

# ---------------------------------------------------------------- screenshot


@app.post("/api/screenshot")
async def screenshot(
    file: UploadFile = File(...),
    question: str = Form(""),
    consent: bool = Form(False),
    db: Session = Depends(get_db),
    user_key: str = Depends(current_key),
):
    try:
        require(db, user_key, "screenshot", consent=consent)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    data = await file.read()
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        width, height = Image.open(io.BytesIO(data)).size
    except Exception:
        raise HTTPException(400, "That file is not a readable image.") from None
    try:
        description = describe_image(data, file.content_type or "image/png", question)
    except AriesLLMError as exc:
        description = (
            f"{exc}\n\nWhat I can tell you without the vision model: "
            f"the image is {width}x{height} px ({file.content_type})."
        )
    shot = Screenshot(
        user_key=user_key,
        filename=file.filename or "screenshot",
        mime=file.content_type or "",
        width=width,
        height=height,
        description=description,
    )
    db.add(shot)
    db.commit()
    return {"ok": True, "id": shot.id, "description": description}


# ---------------------------------------------------------------- frontend (production: one service)

DIST = os.path.join(os.path.dirname(__file__), "..", "static")
DIST = os.path.normpath(DIST)
if os.path.isdir(DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")), name="assets")

    @app.get("/{path:path}")
    def serve_frontend(path: str):
        # API routes are registered above and take precedence.
        candidate = os.path.join(DIST, path)
        if path and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(os.path.join(DIST, "index.html"))
