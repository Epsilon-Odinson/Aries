"""Free skills for Aries — no new API keys needed.

Money, routine, Bible verse, French practice, CODM, fun, weather /
news and the study timetable. Everything here is pure logic plus
the existing LLM / web-search helpers — no new paid service, no new
secret. All stored rows are per account (``user_key``), so Epsilon's
spending, habits and loadouts never cross into Kelfy's account.

Money is kept in pesewas (integer) so GH₵ amounts never suffer
float rounding. Lucky Draw prices are NEVER hard-coded here: the
checker looks the named draw up live and says so when it cannot
verify a price — a draw's CP cost varies by draw and region.
"""

from __future__ import annotations

import json
import random
import re
from datetime import date, datetime, timedelta

from .search import search_web

CURRENCY = "GH₵"


# ---------------------------------------------------------------- money


def to_pesewas(amount: float | int | str) -> int:
    """GH₵ -> pesewas, rounded. Raises ValueError on nonsense."""
    value = float(str(amount).replace(",", "").strip())
    if value <= 0 or value > 10_000_000:
        raise ValueError("Amount must be between GH₵0.01 and GH₵10,000,000.")
    return int(round(value * 100))


def format_money(pesewas: int) -> str:
    """Pesewas -> 'GH₵1,234.50' (negative keeps its minus)."""
    sign = "-" if pesewas < 0 else ""
    value = abs(pesewas) / 100
    return f"{sign}{CURRENCY}{value:,.2f}"


_AMOUNT_RE = re.compile(
    r"(?:gh[₵¢]|ghc|cedis?|₵)?\s*([\d,]+(?:\.\d{1,2})?)\s*(?:gh[₵¢]|ghc|cedis?)?",
    re.IGNORECASE,
)


def parse_money_amount(text: str) -> float | None:
    """The first money amount in a phrase like 'GH₵20' or '20 cedis'."""
    m = _AMOUNT_RE.search(text or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def month_bounds(today: date | None = None) -> tuple[datetime, datetime]:
    """Start (inclusive) and end (exclusive) of this calendar month."""
    today = today or date.today()
    start = datetime(today.year, today.month, 1)
    if today.month == 12:
        end = datetime(today.year + 1, 1, 1)
    else:
        end = datetime(today.year, today.month + 1, 1)
    return start, end


def money_summary(entries) -> dict:
    """Totals for a list of MoneyEntry rows (any period)."""
    income = sum(e.amount_pesewas for e in entries if e.kind == "income")
    spent = sum(e.amount_pesewas for e in entries if e.kind == "expense")
    by_category: dict[str, int] = {}
    for e in entries:
        if e.kind == "expense":
            by_category[e.category or "general"] = (
                by_category.get(e.category or "general", 0) + e.amount_pesewas
            )
    return {
        "income_pesewas": income,
        "spent_pesewas": spent,
        "balance_pesewas": income - spent,
        "income": format_money(income),
        "spent": format_money(spent),
        "balance": format_money(income - spent),
        "by_category": [
            {"category": c, "spent": format_money(v), "spent_pesewas": v}
            for c, v in sorted(by_category.items(), key=lambda kv: -kv[1])
        ],
    }


# ---------------------------------------------------------------- routine


def current_streak(log_dates: set[date], today: date | None = None) -> int:
    """Consecutive days up to today (or yesterday, if today is not
    logged yet — missing today does not break a live streak)."""
    today = today or date.today()
    if today not in log_dates:
        today = today - timedelta(days=1)
    streak = 0
    while today in log_dates:
        streak += 1
        today -= timedelta(days=1)
    return streak


def longest_streak(log_dates: set[date]) -> int:
    """Longest run of consecutive days in the whole log."""
    if not log_dates:
        return 0
    best = run = 1
    ordered = sorted(log_dates)
    for prev, cur in zip(ordered, ordered[1:]):
        if (cur - prev).days == 1:
            run += 1
            best = max(best, run)
        else:
            run = 1
    return best


# ---------------------------------------------------------------- Bible verse

# Short, well-known verses in the public-domain King James wording.
# Topics are plain words the user might ask for; a verse can sit
# under more than one. The verse of the day is picked by the date,
# so everyone reading on the same day gets the same verse.
VERSES: list[dict] = [
    {"ref": "Philippians 4:13", "text": "I can do all things through Christ which strengtheneth me.", "topics": ["strength", "courage", "exams"]},
    {"ref": "Jeremiah 29:11", "text": "For I know the thoughts that I think toward you, saith the LORD, thoughts of peace, and not of evil, to give you an expected end.", "topics": ["hope", "future", "guidance"]},
    {"ref": "Psalm 23:1", "text": "The LORD is my shepherd; I shall not want.", "topics": ["peace", "trust", "guidance"]},
    {"ref": "Proverbs 3:5", "text": "Trust in the LORD with all thine heart; and lean not unto thine own understanding.", "topics": ["trust", "guidance", "wisdom"]},
    {"ref": "Isaiah 41:10", "text": "Fear thou not; for I am with thee: be not dismayed; for I am thy God: I will strengthen thee; yea, I will help thee.", "topics": ["strength", "courage", "fear"]},
    {"ref": "Romans 8:28", "text": "And we know that all things work together for good to them that love God.", "topics": ["hope", "trust"]},
    {"ref": "Psalm 27:1", "text": "The LORD is my light and my salvation; whom shall I fear?", "topics": ["courage", "fear", "strength"]},
    {"ref": "Joshua 1:9", "text": "Be strong and of a good courage; be not afraid, neither be thou dismayed: for the LORD thy God is with thee whithersoever thou goest.", "topics": ["courage", "strength"]},
    {"ref": "Matthew 11:28", "text": "Come unto me, all ye that labour and are heavy laden, and I will give you rest.", "topics": ["rest", "peace", "worry"]},
    {"ref": "Philippians 4:6", "text": "Be careful for nothing; but in every thing by prayer and supplication with thanksgiving let your requests be made known unto God.", "topics": ["worry", "peace", "prayer"]},
    {"ref": "Proverbs 18:10", "text": "The name of the LORD is a strong tower: the righteous runneth into it, and is safe.", "topics": ["strength", "trust"]},
    {"ref": "Psalm 46:1", "text": "God is our refuge and strength, a very present help in trouble.", "topics": ["strength", "trouble", "peace"]},
    {"ref": "Isaiah 40:31", "text": "But they that wait upon the LORD shall renew their strength; they shall mount up with wings as eagles.", "topics": ["strength", "patience", "hope"]},
    {"ref": "2 Timothy 1:7", "text": "For God hath not given us the spirit of fear; but of power, and of love, and of a sound mind.", "topics": ["courage", "fear", "strength"]},
    {"ref": "Psalm 119:105", "text": "Thy word is a lamp unto my feet, and a light unto my path.", "topics": ["guidance", "wisdom"]},
    {"ref": "Matthew 6:33", "text": "But seek ye first the kingdom of God, and his righteousness; and all these things shall be added unto you.", "topics": ["guidance", "trust", "priorities"]},
    {"ref": "Romans 15:13", "text": "Now the God of hope fill you with all joy and peace in believing.", "topics": ["hope", "peace", "joy"]},
    {"ref": "Psalm 34:8", "text": "O taste and see that the LORD is good: blessed is the man that trusteth in him.", "topics": ["trust", "gratitude"]},
    {"ref": "Galatians 6:9", "text": "And let us not be weary in well doing: for in due season we shall reap, if we faint not.", "topics": ["patience", "strength", "hope"]},
    {"ref": "Hebrews 11:1", "text": "Now faith is the substance of things hoped for, the evidence of things not seen.", "topics": ["hope", "trust", "faith"]},
    {"ref": "1 Peter 5:7", "text": "Casting all your care upon him; for he careth for you.", "topics": ["worry", "peace", "trust"]},
    {"ref": "Psalm 37:4", "text": "Delight thyself also in the LORD; and he shall give thee the desires of thine heart.", "topics": ["hope", "trust", "joy"]},
    {"ref": "James 1:5", "text": "If any of you lack wisdom, let him ask of God, that giveth to all men liberally.", "topics": ["wisdom", "guidance", "prayer"]},
    {"ref": "Lamentations 3:22-23", "text": "It is of the LORD's mercies that we are not consumed, because his compassions fail not. They are new every morning: great is thy faithfulness.", "topics": ["hope", "gratitude", "morning"]},
    {"ref": "Psalm 121:1-2", "text": "I will lift up mine eyes unto the hills, from whence cometh my help. My help cometh from the LORD.", "topics": ["hope", "help", "trust"]},
    {"ref": "John 14:27", "text": "Peace I leave with you, my peace I give unto you: not as the world giveth, give I unto you. Let not your heart be troubled, neither let it be afraid.", "topics": ["peace", "worry", "fear"]},
    {"ref": "Proverbs 16:3", "text": "Commit thy works unto the LORD, and thy thoughts shall be established.", "topics": ["guidance", "work", "trust"]},
    {"ref": "Ecclesiastes 3:1", "text": "To every thing there is a season, and a time to every purpose under the heaven.", "topics": ["patience", "hope"]},
    {"ref": "Psalm 118:24", "text": "This is the day which the LORD hath made; we will rejoice and be glad in it.", "topics": ["gratitude", "morning", "joy"]},
    {"ref": "Colossians 3:23", "text": "And whatsoever ye do, do it heartily, as to the Lord, and not unto men.", "topics": ["work", "strength"]},
    {"ref": "Micah 6:8", "text": "He hath shewed thee, O man, what is good; and what doth the LORD require of thee, but to do justly, and to love mercy, and to walk humbly with thy God?", "topics": ["guidance", "wisdom"]},
    {"ref": "Psalm 19:14", "text": "Let the words of my mouth, and the meditation of my heart, be acceptable in thy sight, O LORD, my strength, and my redeemer.", "topics": ["prayer", "morning"]},
]

VERSE_TOPICS = sorted({t for v in VERSES for t in v["topics"]})


def verse_of_day(on: date | None = None) -> dict:
    """Same verse all day, rotating through the list by date."""
    on = on or date.today()
    return VERSES[on.toordinal() % len(VERSES)]


def verse_about(topic: str) -> dict | None:
    """First verse tagged with the topic (or a word inside a topic)."""
    topic = (topic or "").strip().lower()
    if not topic:
        return None
    for verse in VERSES:
        if any(topic in t or t in topic for t in verse["topics"]):
            return verse
    return None


# ---------------------------------------------------------------- French

# Everyday French, with the English beside it. No API, no key — the
# list is the lesson. The quiz draws from this same list, so every
# question has exactly one right answer from here.
FRENCH_WORDS: list[dict] = [
    {"fr": "bonjour", "en": "hello / good morning", "cat": "greetings"},
    {"fr": "bonsoir", "en": "good evening", "cat": "greetings"},
    {"fr": "merci", "en": "thank you", "cat": "greetings"},
    {"fr": "s'il vous plaît", "en": "please", "cat": "greetings"},
    {"fr": "au revoir", "en": "goodbye", "cat": "greetings"},
    {"fr": "comment ça va ?", "en": "how are you?", "cat": "greetings"},
    {"fr": "je m'appelle…", "en": "my name is…", "cat": "greetings"},
    {"fr": "enchanté(e)", "en": "nice to meet you", "cat": "greetings"},
    {"fr": "oui", "en": "yes", "cat": "basics"},
    {"fr": "non", "en": "no", "cat": "basics"},
    {"fr": "peut-être", "en": "maybe", "cat": "basics"},
    {"fr": "toujours", "en": "always", "cat": "basics"},
    {"fr": "jamais", "en": "never", "cat": "basics"},
    {"fr": "un", "en": "one", "cat": "numbers"},
    {"fr": "deux", "en": "two", "cat": "numbers"},
    {"fr": "trois", "en": "three", "cat": "numbers"},
    {"fr": "quatre", "en": "four", "cat": "numbers"},
    {"fr": "cinq", "en": "five", "cat": "numbers"},
    {"fr": "dix", "en": "ten", "cat": "numbers"},
    {"fr": "vingt", "en": "twenty", "cat": "numbers"},
    {"fr": "cent", "en": "one hundred", "cat": "numbers"},
    {"fr": "le pain", "en": "bread", "cat": "food"},
    {"fr": "l'eau", "en": "water", "cat": "food"},
    {"fr": "le riz", "en": "rice", "cat": "food"},
    {"fr": "le poulet", "en": "chicken", "cat": "food"},
    {"fr": "le petit-déjeuner", "en": "breakfast", "cat": "food"},
    {"fr": "le déjeuner", "en": "lunch", "cat": "food"},
    {"fr": "le dîner", "en": "dinner", "cat": "food"},
    {"fr": "la maison", "en": "house / home", "cat": "everyday"},
    {"fr": "l'école", "en": "school", "cat": "everyday"},
    {"fr": "le livre", "en": "book", "cat": "everyday"},
    {"fr": "le téléphone", "en": "phone", "cat": "everyday"},
    {"fr": "l'ami(e)", "en": "friend", "cat": "everyday"},
    {"fr": "la famille", "en": "family", "cat": "everyday"},
    {"fr": "le temps", "en": "time / weather", "cat": "everyday"},
    {"fr": "aujourd'hui", "en": "today", "cat": "everyday"},
    {"fr": "demain", "en": "tomorrow", "cat": "everyday"},
    {"fr": "hier", "en": "yesterday", "cat": "everyday"},
    {"fr": "je t'aime", "en": "I love you", "cat": "phrases"},
    {"fr": "je ne comprends pas", "en": "I don't understand", "cat": "phrases"},
    {"fr": "parlez-vous anglais ?", "en": "do you speak English?", "cat": "phrases"},
    {"fr": "où est… ?", "en": "where is…?", "cat": "phrases"},
    {"fr": "combien ça coûte ?", "en": "how much does it cost?", "cat": "phrases"},
]


def french_word_of_day(on: date | None = None) -> dict:
    """Same word all day, rotating by date."""
    on = on or date.today()
    return FRENCH_WORDS[on.toordinal() % len(FRENCH_WORDS)]


def french_quiz(count: int = 5, rng: random.Random | None = None) -> list[dict]:
    """Multiple-choice quiz from the word list: 'what does X mean?'
    Each question carries its options and the correct one — the UI
    only reveals the answer after the user picks."""
    rng = rng or random.Random()
    words = rng.sample(FRENCH_WORDS, min(count, len(FRENCH_WORDS)))
    questions = []
    for word in words:
        wrong = rng.sample(
            [w["en"] for w in FRENCH_WORDS if w["en"] != word["en"]], 3
        )
        options = wrong + [word["en"]]
        rng.shuffle(options)
        questions.append(
            {
                "fr": word["fr"],
                "options": options,
                "answer": word["en"],
                "category": word["cat"],
            }
        )
    return questions


# ---------------------------------------------------------------- CODM

# Global-version ranked tiers, lowest first. The order is what
# matters: it is how progress ("one tier from Master") is worked out.
CODM_TIERS = ["Rookie", "Veteran", "Elite", "Pro", "Master", "Legendary"]


def tier_index(tier: str) -> int | None:
    """0 for Rookie … 5 for Legendary; None when not a real tier."""
    lowered = (tier or "").strip().lower()
    for idx, name in enumerate(CODM_TIERS):
        if name.lower() == lowered:
            return idx
    return None


def next_tier(tier: str) -> str | None:
    """The tier above this one, or None at Legendary."""
    idx = tier_index(tier)
    if idx is None or idx >= len(CODM_TIERS) - 1:
        return None
    return CODM_TIERS[idx + 1]


def lucky_draw_lookup(draw_name: str) -> dict:
    """Look a Lucky Draw up live and report what the web says.

    Prices are deliberately NOT in this codebase: a draw's CP cost
    depends on the draw and the region, and a hard-coded number goes
    stale. When the search finds nothing usable, the result says so
    honestly instead of guessing a price.
    """
    name = (draw_name or "").strip()
    if not name:
        return {"ok": False, "error": "Give the draw a name — e.g. the Mythic weapon or the draw's title."}
    try:
        results = search_web(f"Call of Duty Mobile Lucky Draw {name} CP cost", max_results=5)
    except Exception as exc:
        return {
            "ok": False,
            "error": (
                "I couldn't check the web for that draw right now "
                f"({exc}). Try again later — I won't guess a price."
            ),
        }
    if not results:
        return {
            "ok": False,
            "error": (
                f"I couldn't find that draw ({name}) on the web. Check the "
                "spelling, or the draw may have ended."
            ),
        }
    return {
        "ok": True,
        "draw": name,
        "note": (
            "Prices vary by draw and region — check the numbers in "
            "these results against the in-game price before spending CP."
        ),
        "results": results,
    }


# ---------------------------------------------------------------- weather / news

# No weather or news key: both go through the existing DuckDuckGo
# search, with sources attached, and say so plainly when the search
# itself is blocked.


def weather_lookup(place: str) -> dict:
    place = (place or "").strip() or "Kintampo"
    try:
        results = search_web(f"weather {place} today", max_results=3)
    except Exception as exc:
        return {"ok": False, "error": f"I couldn't check the weather right now ({exc})."}
    if not results:
        return {"ok": False, "error": f"No weather found for {place} right now."}
    return {"ok": True, "place": place, "results": results}


def news_lookup(topic: str = "") -> dict:
    query = f"{topic} news today".strip() if (topic or "").strip() else "latest news today"
    try:
        results = search_web(query, max_results=5)
    except Exception as exc:
        return {"ok": False, "error": f"I couldn't check the news right now ({exc})."}
    if not results:
        return {"ok": False, "error": "No news found right now."}
    return {"ok": True, "topic": topic or "latest", "results": results}


# ---------------------------------------------------------------- fun


def flip_coin(rng: random.Random | None = None) -> str:
    return (rng or random.Random()).choice(["Heads", "Tails"])


def roll_die(sides: int = 6, rng: random.Random | None = None) -> int:
    if sides < 2 or sides > 100:
        raise ValueError("Pick a die between 2 and 100 sides.")
    return (rng or random.Random()).randint(1, sides)


def pick_one(options: list[str], rng: random.Random | None = None) -> str:
    cleaned = [o.strip() for o in options if o and o.strip()]
    if len(cleaned) < 2:
        raise ValueError("Give me at least two things to pick from.")
    return (rng or random.Random()).choice(cleaned)


# ---------------------------------------------------------------- timetable


DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def day_index(name: str) -> int | None:
    """'monday' -> 0 … 'sunday' -> 6; None when not a weekday."""
    lowered = (name or "").strip().lower()
    for idx, day in enumerate(DAY_NAMES):
        if day.lower().startswith(lowered) and lowered:
            return idx
    return None


def entries_for_day(entries, day: int) -> list:
    """Timetable rows for one weekday, earliest first."""
    return sorted(
        [e for e in entries if e.day == day],
        key=lambda e: (e.start_time or "", e.subject or ""),
    )


def describe_day(entries, day: int) -> str:
    """One plain line per slot, or an honest 'nothing' line."""
    rows = entries_for_day(entries, day)
    if not rows:
        return f"Nothing on {DAY_NAMES[day]} — no timetable slots yet."
    lines = [f"{DAY_NAMES[day]}:"]
    for e in rows:
        span = f"{e.start_time}–{e.end_time}" if e.start_time else ""
        lines.append(f"- {span} {e.subject}".strip() + (f" ({e.notes})" if e.notes else ""))
    return "\n".join(lines)


def loadout_dict(row) -> dict:
    try:
        attachments = json.loads(row.attachments) if row.attachments else []
    except (ValueError, TypeError):
        attachments = []
    if not isinstance(attachments, list):
        attachments = []
    return {
        "id": row.id,
        "name": row.name,
        "weapon": row.weapon,
        "attachments": attachments,
        "notes": row.notes,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
