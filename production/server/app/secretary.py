"""Supreme's secretary: deterministic briefing + free-skills registry.

The briefing is built from the account's own rows only — tasks due,
exam countdowns, timetable today, habits, money this month, savings
goals, pending memories awaiting approval, sync/knowledge status.
No LLM call, so it is exact and free. Chat turns like "briefing",
"what's on today" or "status report" answer from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from . import skills as skills_mod
from .db import (
    ExamCountdown, Habit, HabitLog, Memory, MoneyEntry, SavingsGoal,
    Task, TimetableEntry,
)
from .sync import sync_status

# Every free skill Aries ships, named for the registry endpoint and
# for "what can you do?" answers. Free only — no paid skill, ever,
# until the owner decides otherwise.
SKILLS_REGISTRY = [
    {"id": "chat", "name": "Chat + voice", "free": True,
     "does": "Warm pal chat, streaming replies, mic in, narrator voice out."},
    {"id": "memory_vault", "name": "Private memory vault", "free": True,
     "does": "Per-account memories, approve/pin/delete, import/export .md."},
    {"id": "sync", "name": "Muse <-> Aries sync", "free": True,
     "does": "Versioned memory bundles, conflict report, tombstone deletes, secret rejection."},
    {"id": "knowledge", "name": "Knowledge equip", "free": True,
     "does": "Private documents (survival kit, master plans) chunked and recalled in chat."},
    {"id": "secretary", "name": "Secretary briefing", "free": True,
     "does": "Tasks, exams, timetable, habits, money, goals, pending approvals — one status."},
    {"id": "web_search", "name": "Web search with sources", "free": True,
     "does": "DuckDuckGo search, every answer names and links its sources."},
    {"id": "study", "name": "Great teacher", "free": True,
     "does": "Teaches from own slides, Anki cards, quizzes on request, summaries, exam countdowns, audio lessons."},
    {"id": "money", "name": "Money + savings goals", "free": True,
     "does": "Entries, monthly summary, goal progress in GH₵."},
    {"id": "habits", "name": "Habits + streaks", "free": True,
     "does": "Check-ins, current/longest streaks, shrink-don't-skip."},
    {"id": "tasks", "name": "Tasks + reminders", "free": True,
     "does": "'Remind me to…' in chat, due list, done/reminded states."},
    {"id": "timetable", "name": "Timetable", "free": True,
     "does": "Weekly lectures by day, today view in the briefing."},
    {"id": "verse_french", "name": "Verse + French", "free": True,
     "does": "Verse of the day/by topic, French word + quiz."},
    {"id": "codm", "name": "CODM", "free": True,
     "does": "Loadouts, rank log, mythic drops, lucky-draw CP lookup."},
    {"id": "weather_news", "name": "Weather + news", "free": True,
     "does": "Free lookups, sources named."},
    {"id": "connections", "name": "Connections (OAuth)", "free": True,
     "does": "Google/Spotify connect flows, tokens server-side only."},
    {"id": "face_pin", "name": "Face + PIN lock", "free": True,
     "does": "Face enroll/verify and PIN unlock for the account."},
    {"id": "permissions", "name": "Permission prompts", "free": True,
     "does": "Ask/always/never per capability, enforced server-side."},
    {"id": "pc_control", "name": "Enhanced PC control (desktop)", "free": True,
     "does": "Windows local agent: files/apps/terminal/browser, keyboard/mouse, screenshot vision; permission prompt per plan, allowlist policy, audit log, kill switch. Private only."},
    {"id": "horus", "name": "Horus — God's Eye View", "free": True,
     "does": "'Switch to Horus': public OSINT globe (aircraft, earthquakes, ISS, places). Separate mode, main Aries UI unchanged, every account can use it."},
    {"id": "screenshot", "name": "Screenshot help", "free": True,
     "does": "Vision description when a vision model is configured; honest fallback otherwise."},
]


def briefing(db: Session, user_key: str, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    today_end = now.replace(hour=23, minute=59, second=59)
    tasks = (
        db.query(Task).filter_by(user_key=user_key, done=False)
        .order_by(Task.due_at.asc()).all()
    )
    due_today = [t for t in tasks if t.due_at and t.due_at <= today_end]
    overdue = [t for t in tasks if t.due_at and t.due_at < now]
    exams = (
        db.query(ExamCountdown).filter_by(user_key=user_key)
        .order_by(ExamCountdown.exam_date.asc()).all()
    )
    timetable = skills_mod.entries_for_day(
        db.query(TimetableEntry).filter_by(user_key=user_key).all(),
        now.weekday(),
    )
    habits = db.query(Habit).filter_by(user_key=user_key).all()
    habit_rows = []
    for habit in habits:
        logs = db.query(HabitLog).filter_by(user_key=user_key, habit_id=habit.id).all()
        days = {log.log_date.date() for log in logs if log.log_date}
        habit_rows.append({
            "name": habit.name,
            "streak": skills_mod.current_streak(days, now.date()),
            "done_today": now.date() in days,
        })
    entries = db.query(MoneyEntry).filter_by(user_key=user_key).all()
    money = skills_mod.money_summary(entries)
    goals = db.query(SavingsGoal).filter_by(user_key=user_key).all()
    pending = (
        db.query(Memory)
        .filter_by(user_key=user_key, pending=True)
        .filter(Memory.deleted.isnot(True))
        .count()
    )
    return {
        "generated_at": now.isoformat() + "Z",
        "tasks_open": len(tasks),
        "tasks_due_today": [
            {"title": t.title, "due_at": t.due_at.isoformat() if t.due_at else None}
            for t in due_today
        ],
        "tasks_overdue": len(overdue),
        "exams": [
            {"subject": e.subject,
             "exam_date": e.exam_date.isoformat() if e.exam_date else None,
             "days_left": (e.exam_date.date() - now.date()).days if e.exam_date else None}
            for e in exams if e.exam_date and e.exam_date.date() >= now.date() - timedelta(days=1)
        ],
        "timetable_today": [
            {"subject": entry.subject or "", "starts": entry.start_time or "",
             "ends": entry.end_time or ""} for entry in timetable
        ],
        "habits": habit_rows,
        "money": money,
        "goals": [
            {"name": g.name, "target": getattr(g, "target_pesewas", None),
             "saved": getattr(g, "saved_pesewas", None)}
            for g in goals
        ],
        "pending_memories": pending,
        "sync": sync_status(db, user_key),
    }


def briefing_text(data: dict) -> str:
    lines = ["Secretary briefing:"]
    if data["timetable_today"]:
        lines.append("Today: " + ", ".join(
            f"{t['subject']} {t['starts']}".strip() for t in data["timetable_today"]))
    else:
        lines.append("Today: no lectures on the timetable.")
    lines.append(
        f"Tasks: {data['tasks_open']} open, {len(data['tasks_due_today'])} due today"
        + (f", {data['tasks_overdue']} overdue." if data["tasks_overdue"] else "."))
    for task in data["tasks_due_today"][:5]:
        lines.append(f"- {task['title']}")
    for exam in data["exams"][:4]:
        if exam["days_left"] is not None:
            lines.append(f"Exam: {exam['subject']} in {exam['days_left']} day(s).")
    for habit in data["habits"]:
        lines.append(
            f"Habit {habit['name']}: streak {habit['streak']}"
            + (", done today." if habit["done_today"] else ", not yet today."))
    if data["pending_memories"]:
        lines.append(f"{data['pending_memories']} learned memor"
                     f"{'y' if data['pending_memories'] == 1 else 'ies'} awaiting your approval.")
    sync = data["sync"]
    lines.append(
        f"Vault: {sync['memories']} memories, {sync['knowledge_chunks']} knowledge chunks, "
        f"sync v{sync['protocol']} hash {sync['vault_hash']}.")
    return "\n".join(lines)
