"""Supreme secretary brain: versioned memory sync + private knowledge.

Muse <-> Aries sync protocol (v1)
---------------------------------
A bundle is JSON: {"protocol": 1, "origin": "muse"|"aries",
"exported_at": iso, "items": [{uid, text, category, pinned,
version, updated_at, deleted, origin}]}.

Rules — deterministic, no silent overwrite:
- uid is stable. Legacy rows get a content-derived uid on export.
- Same uid + same text hash  -> unchanged (idempotent re-sync).
- Incoming version > stored  -> incoming wins (update/tombstone).
- Incoming version <= stored and text differs -> CONFLICT, reported
  back with both versions; stored text is kept. The caller resolves
  by re-sending with version = stored+1. Nothing is silently lost.
- deleted=true is a tombstone: the row stays (so the delete syncs
  onward) but is excluded from recall, files and briefings.
- Secret-looking lines are REJECTED on import, never stored:
  API keys, tokens, passwords, database URLs, private keys.
  The private vault lives in the database, never in the public repo.

Knowledge equip: documents (survival kit, master plans) are chunked
into KnowledgeChunk rows for ONE account, recalled in chat by keyword
overlap and labelled as the user's own knowledge — same grounding
rule as study material.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime

from sqlalchemy.orm import Session

from .db import KnowledgeChunk, Memory

PROTOCOL = 1

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_\S+|"
    r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"postgres(?:ql)?://[^\s]*:[^\s@]+@|"
    r"(?i:\b(api[_ ]?key|secret|password|passwd|token|credential)\b)\s*[:=]\s*\S{8,})"
)


def looks_secret(text: str) -> bool:
    return bool(_SECRET_RE.search(text or ""))


def content_uid(category: str, text: str) -> str:
    raw = f"{(category or 'general').strip().lower()}\n{(text or '').strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def text_hash(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()[:16]


def _ensure_uid(mem: Memory) -> str:
    if not mem.uid:
        mem.uid = content_uid(mem.category, mem.text)
    return mem.uid


def export_bundle(db: Session, user_key: str, origin: str = "aries") -> dict:
    rows = db.query(Memory).filter_by(user_key=user_key).all()
    items = []
    for mem in rows:
        if mem.pending:
            continue  # unapproved learning never syncs out
        items.append({
            "uid": _ensure_uid(mem),
            "text": mem.text,
            "category": mem.category or "general",
            "pinned": bool(mem.pinned),
            "version": int(mem.version or 1),
            "updated_at": (mem.updated_at or mem.created_at).isoformat()
            if (mem.updated_at or mem.created_at) else None,
            "deleted": bool(mem.deleted),
            "origin": mem.origin or "aries",
            "hash": text_hash(mem.text),
        })
    db.commit()  # persist any newly-derived uids
    return {
        "protocol": PROTOCOL,
        "origin": origin,
        "exported_at": datetime.utcnow().isoformat() + "Z",
        "count": len(items),
        "vault_hash": hashlib.sha256(
            "".join(sorted(i["uid"] + i["hash"] + str(i["version"]) for i in items)).encode()
        ).hexdigest()[:16],
        "items": items,
    }


def import_bundle(db: Session, user_key: str, bundle: dict) -> dict:
    """Apply an incoming bundle. Returns counts + conflicts (no text
    of rejected secrets is echoed back)."""
    if int(bundle.get("protocol") or 0) != PROTOCOL:
        raise ValueError(f"Unsupported sync protocol: {bundle.get('protocol')!r}")
    origin = str(bundle.get("origin") or "muse")[:32]
    added = updated = unchanged = rejected = 0
    conflicts: list[dict] = []
    by_uid = {}
    for mem in db.query(Memory).filter_by(user_key=user_key).all():
        by_uid[_ensure_uid(mem)] = mem
    for item in (bundle.get("items") or [])[:2000]:
        text = str(item.get("text") or "").strip()
        category = str(item.get("category") or "general")[:64]
        uid = str(item.get("uid") or "")[:64] or content_uid(category, text)
        version = int(item.get("version") or 1)
        if not text or len(text) > 4000:
            rejected += 1
            continue
        if looks_secret(text):
            rejected += 1  # never store, never echo
            continue
        existing = by_uid.get(uid)
        if existing is None:
            mem = Memory(
                user_key=user_key, text=text, category=category,
                pinned=bool(item.get("pinned")), pending=False,
                uid=uid, version=version, origin=origin,
                deleted=bool(item.get("deleted")),
                updated_at=datetime.utcnow(),
            )
            db.add(mem)
            by_uid[uid] = mem
            added += 1
            continue
        same = text_hash(existing.text) == text_hash(text) and bool(existing.deleted) == bool(item.get("deleted"))
        if same:
            unchanged += 1
            continue
        if version > int(existing.version or 1):
            existing.text = text
            existing.category = category
            existing.pinned = bool(item.get("pinned"))
            existing.version = version
            existing.origin = origin
            existing.deleted = bool(item.get("deleted"))
            existing.pending = False
            existing.updated_at = datetime.utcnow()
            updated += 1
        else:
            conflicts.append({
                "uid": uid,
                "stored_version": int(existing.version or 1),
                "incoming_version": version,
                "stored_hash": text_hash(existing.text),
                "incoming_hash": text_hash(text),
                "resolution": "Re-send with version = stored_version + 1 to overwrite, or keep stored.",
            })
    db.commit()
    return {
        "ok": True, "added": added, "updated": updated,
        "unchanged": unchanged, "rejected": rejected,
        "conflicts": conflicts,
    }


def sync_status(db: Session, user_key: str) -> dict:
    bundle = export_bundle(db, user_key)
    return {
        "protocol": PROTOCOL,
        "memories": bundle["count"],
        "vault_hash": bundle["vault_hash"],
        "max_version": max((i["version"] for i in bundle["items"]), default=0),
        "tombstones": sum(1 for i in bundle["items"] if i["deleted"]),
        "knowledge_chunks": db.query(KnowledgeChunk).filter_by(user_key=user_key).count(),
    }


# ---------------------------------------------------------- knowledge

def chunk_text(text: str, size: int = 900) -> list[str]:
    """Paragraph-aware chunks; headings stay with their section."""
    chunks: list[str] = []
    current = ""
    for para in re.split(r"\n\s*\n", text or ""):
        para = para.strip()
        if not para:
            continue
        if len(current) + len(para) + 2 <= size:
            current = f"{current}\n\n{para}" if current else para
        else:
            if current:
                chunks.append(current)
            while len(para) > size:
                chunks.append(para[:size])
                para = para[size:]
            current = para
    if current:
        chunks.append(current)
    return chunks


def import_knowledge(db: Session, user_key: str, source: str,
                     category: str, text: str, origin: str = "import") -> dict:
    source = (source or "knowledge")[:256]
    category = (category or "general")[:64]
    added = unchanged = rejected = 0
    clean_lines = []
    for line in (text or "").splitlines():
        if looks_secret(line):
            rejected += 1
        else:
            clean_lines.append(line)
    text = "\n".join(clean_lines)
    existing = {
        c.uid for c in db.query(KnowledgeChunk).filter_by(user_key=user_key).all() if c.uid
    }
    for chunk in chunk_text(text):
        if looks_secret(chunk):
            rejected += 1
            continue
        uid = content_uid(f"{source}:{category}", chunk)
        if uid in existing:
            unchanged += 1
            continue
        db.add(KnowledgeChunk(
            user_key=user_key, source=source, category=category,
            text=chunk, uid=uid, version=1, origin=origin,
            updated_at=datetime.utcnow(),
        ))
        existing.add(uid)
        added += 1
        if added >= 2000:
            break
    db.commit()
    return {"ok": True, "added": added, "unchanged": unchanged, "rejected": rejected}


_WORD_RE = re.compile(r"[a-z0-9]{3,}")


def recall_knowledge(db: Session, user_key: str, query: str, limit: int = 4) -> list[dict]:
    words = set(_WORD_RE.findall((query or "").lower()))
    if not words:
        return []
    scored = []
    for chunk in db.query(KnowledgeChunk).filter_by(user_key=user_key).all():
        hay = set(_WORD_RE.findall(chunk.text.lower()))
        score = len(words & hay)
        if score:
            scored.append((score, chunk))
    scored.sort(key=lambda pair: -pair[0])
    return [
        {"source": c.source, "category": c.category, "text": c.text[:900]}
        for _, c in scored[:limit]
    ]
