#!/usr/bin/env python3
"""Dry-run weekly LINE OpenChat post generator (MoonieX VIP + TradeTech, Gob & G voice) via OpenRouter.

Nothing is posted and nothing is queued. It writes <out>/week.jsonl, <out>/compare.md and
<out>/summary.json. Each slot costs one OpenRouter call, and a second one only when the first reply
fails the schema. Every call is priced BEFORE it is sent (worst case: UTF-8 bytes of the prompt as
tokens, plus max_tokens at the pinned endpoint's own prices) and the run stops before --max-usd
with "spend cap reached: spent X of N USD" and exit 3.

Usage: python3 scripts/line_autopost/gen_week.py --start 2026-12-16 --end 2026-12-21 --rooms VIP,TradeTech
       --model deepseek/deepseek-v4.1-flash --max-usd 1 --out /opt/MoonieXHQ/Work/<job>/week --dry-run

Stdlib only and no relative imports: a spend card runs this file's bytes from `git show <sha>:<path>`
with no cwd, so the repo, the skills and queue.db are found by absolute path, never by __file__.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

OPENROUTER = "https://openrouter.ai/api/v1"
CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CORE_DEFAULT = Path("/opt/MoonieXHQ/Agents/Core")
QUEUE_DB = Path("/opt/MoonieXHQ/Projects/MoonieX/LineAutomation/queue.db")
KEY_NAME = "OPENROUTER_API_KEY"
KEY_PROJECT, KEY_ENV, KEY_PATH = "MoonieX-Option", "prod", "/"
KEY_RE = re.compile(r"^[!-~]{8,1024}$")
USER_AGENT = "line-autopost-dryrun/1"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"
DEFAULT_PROVIDER = "wafer/us"  # $0.05 in / $0.48 out per MTok, structured outputs, the price in the brief
TH = timezone(timedelta(hours=7))  # Thailand has no DST
EXIT_BAD, EXIT_CAP, EXIT_KEY = 2, 3, 4

MAX_TOKENS = 900
TEMPERATURE = 0.7
TRANSPORT_SLEEPS = (2, 6)  # seconds before the 2nd and 3rd try of one call
MAX_CONSECUTIVE_TRANSPORT_FAILS = 3
SCHEMA_ATTEMPTS = 2  # first reply + one retry, then the slot is malformed
DUP_THRESHOLD = 0.85  # skill CMO_Standard_GobAndG_LineVoice: no near-duplicate across rooms or within the run

MAX_BUBBLES, MAX_BUBBLE_CHARS = 3, 200
POST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["bubbles", "topic", "event_ids"],
    "properties": {
        "bubbles": {"type": "array", "minItems": 1, "maxItems": MAX_BUBBLES,
                    "items": {"type": "string", "minLength": 2, "maxLength": MAX_BUBBLE_CHARS}},
        "topic": {"type": "string", "minLength": 2, "maxLength": 80},
        "event_ids": {"type": "array", "maxItems": 6, "items": {"type": "string", "pattern": r"^E[0-9]{1,2}$"}},
    },
}
_WIRE_DROP = {"minItems", "maxItems", "minLength", "maxLength", "pattern"}

ROOMS = {"VIP": "MoonieX VIP", "TradeTech": "MoonieX TradeTech"}  # TTTM is parked (Phase 3)
ROOM_BRIEF = {
    "VIP": "MoonieX VIP: verified active traders who already opened accounts through @mooniex. Talk about live "
           "XAUUSD session rhythm (sideway vs breakout), tonight's red-folder news window, spread and whipsaw "
           "caution, calm evening reminders. No hard-sell signup call to action.",
    "TradeTech": "MoonieX TradeTech: general prospects interested in gold, forex and tech who have not opened an "
                 "account through us yet. Talk about practical beginner mindset and mechanics (Lot sizing, SL) "
                 "and the soft value of low-cost setups. Topic and wording must be 100% different from VIP.",
}
DAILY_AT = {"VIP": dtime(9, 5), "TradeTech": dtime(9, 25)}  # nominal; the queue adds jitter and the 12-35 min stagger
WEEKEND_AT = {"VIP": dtime(11, 5), "TradeTech": dtime(11, 25)}
PRENEWS_LEAD = timedelta(minutes=30)
PRENEWS_CLUSTER = timedelta(minutes=60)
MATCH_WINDOW = timedelta(hours=3)  # a queue.db row counts as "the real post for this slot" within this distance
POST_WINDOW = (dtime(8, 0), dtime(23, 30))
WEEKDAY_TH = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
AFFECTS = {"USD": "ทองคำ (XAUUSD) และทุกคู่ที่มี USD", "CAD": "USDCAD", "GBP": "GBPUSD", "EUR": "EURUSD",
           "JPY": "USDJPY", "AUD": "AUDUSD", "NZD": "NZDUSD", "CHF": "USDCHF"}

# (skill, heading prefixes dropped before the text goes to the model). Section 3 of the Gob & G skill is
# platform-safety and dispatch detail a text model does not need; the Mimi worked examples of the Thai
# skill are about another page.
VOICE_SKILLS = [
    ("CMO_Standard_HumanVoice_TH", ("## When to run", "## The pass", "## Before and after", "## The check",
                                    "## Good vs bad", "## Field notes")),
    ("CMO_Standard_GobAndG_LineVoice", ("## When to invoke", "### 3.", "## Field notes")),
]
BANNED_GLYPHS = re.compile("[\u2014\u2013\u2026\u201c\u201d\u2018\u2019\u00ab\u00bb\u00b7\u2192\u2190\u00d7]")
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
CAP_RE = re.compile(r"^[0-9]+(\.[0-9]{1,4})?$")

_secret = ""  # the API key once known; every line that leaves the process is passed through redact()


def redact(s: str) -> str:
    return s.replace(_secret, "<redacted>") if _secret else s


def say(msg: str) -> None:
    print(redact(msg), flush=True)


class SetupError(Exception):
    """Bad input or an unusable provider, found before any paid call."""


class CapReached(Exception):
    pass


class FatalApi(Exception):
    """A reply that every later call would also get (bad key, no credit, bad request): stop the run."""

    def __init__(self, status: int, text: str):
        super().__init__(f"HTTP {status}: {text}")
        self.status, self.text = status, text


class ApiError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"HTTP {status}: {text}")
        self.status, self.text = status, text


# ---------------------------------------------------------------- HTTP (the one place that touches the network)

def http_json(url: str, payload: dict | None = None, key: str | None = None, timeout: int = 120) -> object:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    if key:  # unredirected: urllib would copy an ordinary header to a redirect target on another host
        req.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read(2000).decode("utf-8", "replace")) from None
    except (urllib.error.URLError, OSError, ValueError) as e:  # ValueError: bad JSON in a 200
        raise ApiError(0, type(e).__name__) from None


# ---------------------------------------------------------------- schema

def wire_schema(schema: dict = POST_SCHEMA) -> dict:
    """The schema sent to the provider: only keywords every strict-mode backend accepts. The length and
    count limits are enforced locally by validate_schema, so a backend that ignores them changes nothing."""
    if isinstance(schema, dict):
        return {k: wire_schema(v) for k, v in schema.items() if k not in _WIRE_DROP}
    return schema


def validate_schema(v: object, s: dict, path: str = "$") -> list[str]:
    """The few JSON-Schema keywords POST_SCHEMA uses; returns the list of problems (empty = valid)."""
    t = s["type"]
    if not isinstance(v, {"object": dict, "array": list, "string": str}[t]):
        return [f"{path}: expected {t}"]
    errs: list[str] = []
    if t == "object":
        props = s.get("properties", {})
        errs += [f"{path}.{k}: missing" for k in s.get("required", ()) if k not in v]
        if s.get("additionalProperties") is False:
            errs += [f"{path}.{k}: not allowed" for k in v if k not in props]
        for k, sub in props.items():
            if k in v:
                errs += validate_schema(v[k], sub, f"{path}.{k}")
    elif t == "array":
        if len(v) < s.get("minItems", 0):
            errs.append(f"{path}: fewer than {s['minItems']} items")
        if len(v) > s.get("maxItems", 10**9):
            errs.append(f"{path}: more than {s['maxItems']} items")
        for i, item in enumerate(v):
            errs += validate_schema(item, s["items"], f"{path}[{i}]")
    else:
        if len(v) < s.get("minLength", 0):
            errs.append(f"{path}: shorter than {s['minLength']} chars")
        if len(v) > s.get("maxLength", 10**9):
            errs.append(f"{path}: longer than {s['maxLength']} chars")
        if "pattern" in s and not re.search(s["pattern"], v):
            errs.append(f"{path}: does not match {s['pattern']}")
    return errs


def validate_post(obj: object, allowed_ids: set[str], kind: str) -> list[str]:
    errs = validate_schema(obj, POST_SCHEMA)
    if errs:
        return errs
    errs = [f"$.bubbles[{i}]: contains a line break" for i, b in enumerate(obj["bubbles"]) if "\n" in b or "\r" in b]
    ids = obj["event_ids"]
    errs += [f"$.event_ids: {i} is not in this slot's calendar" for i in ids if i not in allowed_ids]
    if kind == "prenews" and not ids:
        errs.append("$.event_ids: a pre-news post must cite the event it warns about")
    if kind == "weekend" and ids:
        errs.append("$.event_ids: a weekend post must not cite events")
    return errs


def extract_json(text: str) -> object:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(t)
    except ValueError:
        i, j = t.find("{"), t.rfind("}")
        if 0 <= i < j:
            return json.loads(t[i:j + 1])
        raise ValueError("no JSON object in the reply") from None


def policy_flags(bubbles: list[str]) -> list[str]:
    """Hard rules of CMO_Standard_GobAndG_LineVoice that a regex can see. The character gate is separate."""
    text = "\n".join(bubbles)
    flags = []
    if re.search(r"(?i)https?://|\bwww\.", text):
        flags.append("url")
    if re.search(r"(?i)(?<![a-z])(buy|sell)(?![a-z])", text):  # \b fails next to Thai letters (they are \w too)
        flags.append("trade_call")
    if "ไม่จำกัด" in text:
        flags.append("unlimited_claim")
    if EMOJI.search(text):
        flags.append("emoji")
    if "**" in text:
        flags.append("bold")
    if re.search(r"\d{1,2}[:.]\d{2}\s*น\.", text):
        flags.append("formal_clock")
    return flags


def similarity(a: list[str], b: list[str]) -> float:
    return difflib.SequenceMatcher(None, "\n".join(a), "\n".join(b), autojunk=False).ratio()


# ---------------------------------------------------------------- calendar

@dataclass
class Event:
    title: str
    currency: str
    impact: str
    when: datetime  # Bangkok time
    forecast: str = ""
    previous: str = ""


def parse_calendar(raw: object) -> tuple[list[Event], int]:
    if not isinstance(raw, list):
        raise SetupError("the calendar feed is not a list")
    events, bad = [], 0
    for r in raw:
        try:
            when = datetime.fromisoformat(r["date"])
            if when.tzinfo is None:
                raise ValueError("no timezone")
            events.append(Event(str(r["title"]).strip(), str(r["country"]).strip().upper(), str(r["impact"]).strip(),
                                when.astimezone(TH), str(r.get("forecast") or "").strip(),
                                str(r.get("previous") or "").strip()))
        except (KeyError, TypeError, ValueError, AttributeError):
            bad += 1
    return events, bad


def spoken_th(h: int, m: int) -> str:
    """Bangkok clock time the way the CEO types it: 20:30 -> 2 ทุ่มครึ่ง, 15:00 -> บ่าย 3, 19:00 -> ทุ่มนึง."""
    if h == 0:
        base = "เที่ยงคืน"
    elif h <= 5:
        base = f"ตี {h}"
    elif h <= 11:
        base = f"{h} โมงเช้า"
    elif h == 12:
        base = "เที่ยง"
    elif h == 13:
        base = "บ่ายโมง"
    elif h <= 15:
        base = f"บ่าย {h - 12}"
    elif h <= 18:
        base = f"{h - 12} โมงเย็น"
    elif h == 19:
        base = "ทุ่ม"
    else:
        base = f"{h - 18} ทุ่ม"
    if m == 0:
        return "ทุ่มนึง" if h == 19 else base
    return base + (" ครึ่ง" if m == 30 else f" {m}")


def event_line(i: int, e: Event) -> str:
    bits = [f"E{i}", f"{e.when:%H:%M} ({spoken_th(e.when.hour, e.when.minute)})", e.currency, e.title]
    if e.forecast:
        bits.append(f"forecast {e.forecast}")
    if e.previous:
        bits.append(f"previous {e.previous}")
    bits.append("affects: " + AFFECTS.get(e.currency, f"คู่ที่มี {e.currency}"))
    return " | ".join(bits)


# ---------------------------------------------------------------- slots

@dataclass
class Slot:
    room: str
    day: date
    kind: str  # daily | weekend | prenews
    at: datetime
    events: list[Event] = field(default_factory=list)
    holidays: list[Event] = field(default_factory=list)
    covered: bool = True

    @property
    def slot_id(self) -> str:
        return f"{self.day:%Y%m%d}-{self.room}-{self.kind}" + (f"-{self.at:%H%M}" if self.kind == "prenews" else "")

    @property
    def pair_key(self) -> tuple:
        """Slots with the same key are the same moment in the two rooms (they must read differently)."""
        return (self.day, self.kind, self.at.replace(second=0) if self.kind == "prenews" else None)

    def ids(self) -> dict[str, Event]:
        return {f"E{i}": e for i, e in enumerate(self.events, 1)}


def plan_slots(days: list[date], rooms: list[str], events: list[Event]) -> tuple[list[Slot], list[str]]:
    dates = {e.when.date() for e in events}
    lo, hi = (min(dates), max(dates)) if dates else (None, None)
    slots: list[Slot] = []
    notes: list[str] = []
    for d in days:
        covered = lo is not None and lo <= d <= hi
        day_ev = sorted((e for e in events if e.when.date() == d), key=lambda e: e.when)
        red = [e for e in day_ev if e.impact == "High"]
        holidays = [e for e in day_ev if e.impact == "Holiday"]
        weekend = d.weekday() >= 5
        for room in rooms:
            at = datetime.combine(d, (WEEKEND_AT if weekend else DAILY_AT)[room], TH)
            later = [e for e in red if e.when > at]  # an event before the post time is already history
            slots.append(Slot(room, d, "weekend" if weekend else "daily", at, [] if weekend else later,
                              [] if weekend else holidays, covered))
        clusters: list[list[Event]] = []
        for e in red:
            if clusters and e.when - clusters[-1][0].when <= PRENEWS_CLUSTER:
                clusters[-1].append(e)
            else:
                clusters.append([e])
        for c in clusters:
            post_at = c[0].when - PRENEWS_LEAD
            if post_at.date() != d or not POST_WINDOW[0] <= post_at.time() <= POST_WINDOW[1]:
                notes.append(f"no pre-news post for {c[0].when:%Y-%m-%d %H:%M} {c[0].currency} {c[0].title}: "
                             f"its slot {post_at:%H:%M} is outside {POST_WINDOW[0]:%H:%M}-{POST_WINDOW[1]:%H:%M} Bangkok")
                continue
            for room in rooms:
                slots.append(Slot(room, d, "prenews", post_at, c, [], True))
        if not covered:
            notes.append(f"{d}: the calendar feed has no data for this day (it covers {lo} to {hi})")
    order = {r: i for i, r in enumerate(rooms)}
    slots.sort(key=lambda s: (s.at, order[s.room]))
    return slots, notes


# ---------------------------------------------------------------- inputs: skills, queue.db, endpoint, key

def find_core() -> Path:
    here = Path(__file__).resolve().parents
    for c in ([here[2]] if len(here) > 2 else []) + [CORE_DEFAULT]:
        if (c / "scripts" / "check-post-text.sh").is_file():
            return c
    return CORE_DEFAULT


def child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k != KEY_NAME}


def git_show(core: Path, rel: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(core), "show", "origin/main:" + rel], capture_output=True,
                           timeout=30, env=child_env())
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def read_pinned(core: Path, rel: str) -> tuple[str | None, str]:
    """(text, source): origin/main first, the working tree second, (None, "missing") otherwise."""
    text = git_show(core, rel)
    if text is not None:
        return text, "origin/main"
    p = core / rel
    if p.is_file():
        return p.read_text(encoding="utf-8"), "working-tree"
    return None, "missing"


def drop_sections(md: str, prefixes: tuple[str, ...]) -> str:
    out, skip, fence = [], None, False
    for line in md.splitlines():
        if line.startswith("```"):
            fence = not fence
        m = None if fence else re.match(r"(#{1,6}) ", line)
        if m:
            level = len(m.group(1))
            if skip is not None and level <= skip:
                skip = None
            if skip is None and line.startswith(prefixes):
                skip = level
        if skip is None:
            out.append(line)
    return "\n".join(out)


def load_voice(core: Path) -> tuple[str, list[dict]]:
    parts, sources = [], []
    for name, drops in VOICE_SKILLS:
        text, src = read_pinned(core, f".claude/skills/{name}/SKILL.md")
        if text is None:
            sources.append({"skill": name, "source": "missing"})
            say(f"WARNING: skill {name} is missing on origin/main and in the working tree")
            continue
        body = re.sub(r"\A---\n.*?\n---\n", "", text, count=1, flags=re.S)
        parts.append(f"=== SKILL {name} ===\n{drop_sections(body, drops).strip()}")
        sources.append({"skill": name, "source": src, "sha256": hashlib.sha256(text.encode()).hexdigest()[:16]})
    if not any(s["skill"] == "CMO_Standard_HumanVoice_TH" and s["source"] != "missing" for s in sources):
        raise SetupError("CMO_Standard_HumanVoice_TH is missing: no voice rules to build the prompt from")
    return "\n\n".join(parts), sources


def open_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    con.execute("PRAGMA query_only=ON")
    return con


def load_queue(path: Path) -> list[dict]:
    try:
        con = open_ro(path)
        try:
            rows = con.execute("SELECT id, group_name, message, due_at, status FROM posts").fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        say(f"WARNING: queue.db unreadable ({type(e).__name__}); no examples and no real posts to compare")
        return []
    out = []
    for i, g, msg, due, st in rows:
        try:
            when = datetime.fromisoformat(str(due).replace("Z", "+00:00"))
            when = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(TH)
        except ValueError:
            continue
        out.append({"id": i, "group": g, "message": msg, "when": when, "status": st})
    return out


def pick_examples(queue: list[dict], rooms: list[str], per_room: int) -> dict[str, list[str]]:
    """Posted messages that already follow the current voice (1-3 short lines, no banned glyph, no flag)."""
    ex: dict[str, list[str]] = {}
    for r in rooms:
        good = []
        for q in sorted((q for q in queue if q["group"] == ROOMS[r] and q["status"] == "posted"),
                        key=lambda q: q["when"], reverse=True):
            lines = [x.strip() for x in q["message"].splitlines() if x.strip()]
            if (1 <= len(lines) <= MAX_BUBBLES and all(len(x) <= MAX_BUBBLE_CHARS for x in lines)
                    and not BANNED_GLYPHS.search(q["message"]) and not policy_flags(lines)):
                good.append("\n".join(lines))
        ex[r] = good[:per_room]
    return ex


@dataclass
class Endpoint:
    tag: str
    price_in: float
    price_out: float
    response_format: dict | None
    reasoning: bool
    modalities: list[str]


def resolve_endpoint(model: str, wanted: str) -> Endpoint:
    if not re.fullmatch(r"[a-z0-9._-]+/[a-z0-9._:-]+", model):
        raise SetupError(f"model id {model!r} does not look like author/slug")
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,64}", wanted):
        raise SetupError(f"provider {wanted!r} does not look like an OpenRouter provider tag")
    try:
        data = http_json(f"{OPENROUTER}/models/{urllib.parse.quote(model, safe='/')}/endpoints")["data"]
        eps = data["endpoints"]
    except (ApiError, KeyError, TypeError) as e:
        raise SetupError(f"cannot read the endpoints of {model} from OpenRouter ({type(e).__name__}); "
                         "without the pinned provider's prices the cap cannot be enforced") from None
    hit = [e for e in eps if e.get("tag") == wanted] or [e for e in eps if str(e.get("provider_name", "")).lower() == wanted.lower()]
    if len(hit) != 1:
        raise SetupError(f"provider {wanted!r} matches {len(hit)} endpoints of {model}; tags: "
                         + ", ".join(sorted(str(e.get("tag")) for e in eps)))
    e = hit[0]
    sp = e.get("supported_parameters") or []
    try:
        pin, pout = float(e["pricing"]["prompt"]), float(e["pricing"]["completion"])
    except (KeyError, TypeError, ValueError):
        raise SetupError(f"endpoint {wanted} has no usable prices") from None
    rf = None
    if "structured_outputs" in sp:
        rf = {"type": "json_schema", "json_schema": {"name": "line_post", "strict": True, "schema": wire_schema()}}
    elif "response_format" in sp:
        rf = {"type": "json_object"}
    mods = ((data.get("architecture") or {}).get("input_modalities")) or []
    return Endpoint(e["tag"], pin, pout, rf, "reasoning" in sp, list(mods))


def fetch_key() -> str | None:
    key = os.environ.get(KEY_NAME, "").strip()
    if not key:
        try:
            core = find_core()
            if str(core) not in sys.path:
                sys.path.insert(0, str(core))
            from tools import infisical_setup as inf  # the same lookup tools/fal_tts.py uses
            org = inf.Org(inf.self_host())
            secret = inf._get_secret(org, inf._project(org, KEY_PROJECT)["id"], KEY_ENV, KEY_NAME, KEY_PATH)
        except (Exception, SystemExit) as e:  # _project() exits when the project is missing
            print(f"no key: {KEY_NAME} is not in the environment and the Infisical lookup failed "
                  f"({e.__class__.__name__})", file=sys.stderr)
            return None
        value = (secret or {}).get("secretValue")
        key = value.strip() if isinstance(value, str) else ""
    if not KEY_RE.fullmatch(key):
        print(f"no key: {KEY_NAME} is empty or not one line of printable ASCII", file=sys.stderr)
        return None
    return key


# ---------------------------------------------------------------- prompts

def build_system(voice: str, examples: dict[str, list[str]]) -> str:
    ex = []
    for room, items in examples.items():
        for t in items:
            ex.append(f"[{ROOMS[room]}]\n{t}")
    ex_block = ("\n\n=== PAST POSTED MESSAGES (same rooms; follow the voice, never copy) ===\n" + "\n\n".join(ex)) if ex else ""
    return (
        "You write the text of LINE OpenChat messages for the MoonieX trading rooms, in Thai, as the persona "
        "Mentor.G, in the exact voice the skills below define. Where the two skills differ, the Gob & G skill wins.\n\n"
        "OUTPUT CONTRACT (hard):\n"
        '- Reply with ONE JSON object and nothing else: {"bubbles": [...], "topic": "...", "event_ids": [...]}. '
        "No markdown fence, no commentary.\n"
        f"- bubbles: 1 to {MAX_BUBBLES} strings. Each is exactly one line (no line break), 3 to 14 spoken words, "
        f"at most {MAX_BUBBLE_CHARS} characters. The pipeline adds any image itself; write text bubbles only.\n"
        "- Zero emoji, zero ** bold, zero full stop or comma inside Thai prose, none of these glyphs: "
        "\u2014 \u2013 \u2026 \u201c \u201d \u2018 \u2019 \u00ab \u00bb \u00b7 \u2192 \u2190 \u00d7. "
        "Zero http:// https:// www. . Never BUY or SELL. No promise of profit, no rebate percentage, never ไม่จำกัด.\n"
        "- Say clock times the spoken way (2 ทุ่มครึ่ง, บ่าย 3), never 20:30 น.\n"
        "- Use only facts that appear in the slot data. Never invent an event, number, price, level or news item. "
        "If the data lists no event, do not mention any.\n"
        "- topic: a short label (at most 80 characters) of what the post is about. event_ids: the ids (E1, E2, ...) "
        "of the calendar events the post relies on; [] when it uses none.\n\n"
        + voice + ex_block)


KIND_NOTE = {
    "daily": "One daily burst. If red-folder events are listed you may mention the most relevant one (USD first, "
             "with its spoken Thai time) as the skill describes; if none are listed, talk about session rhythm or "
             "discipline without inventing any news.",
    "weekend": "The market is closed on Saturday and Sunday. No live-market, price or news claim of any kind. "
               "A short human check-in in the room's voice (patience, review, learning). event_ids must be [].",
    "prenews": "A 30-minute pre-news warning, structured like Golden 5: the image is added by the pipeline, you "
               "write the text bubbles. Name the exact asset or pairs the listed event affects, warn about "
               "spread and volatility, never tell anyone to buy or sell. Word it differently from the Golden "
               "example. event_ids must list the event(s) you warn about.",
}


def build_user(slot: Slot, other: list[str] | None, earlier: list[str]) -> str:
    lines = [f"Slot: {slot.slot_id}",
             f"Room: {ROOM_BRIEF[slot.room]}",
             f"Date (Bangkok): วัน{WEEKDAY_TH[slot.day.weekday()]} {slot.day.isoformat()}, planned about {slot.at:%H:%M}",
             f"Kind: {slot.kind}. {KIND_NOTE[slot.kind]}"]
    if slot.kind == "weekend":
        pass
    elif not slot.covered:
        lines.append("Calendar: NO DATA for this day. Do not mention any specific news event or release time.")
    elif slot.events:
        lines.append("Red-folder (High impact) events, Bangkok time:")
        lines += ["  " + event_line(i, e) for i, e in enumerate(slot.events, 1)]
        if slot.kind == "daily" and not any(e.currency == "USD" for e in slot.events):
            lines.append("USD has no red folder later today.")
    else:
        lines.append("Calendar: no red-folder events left today after the planned time.")
    if slot.holidays:
        lines.append("Bank holidays today (mention only if it matters to traders): "
                     + ", ".join(f"{e.currency} {e.title}" for e in slot.holidays))
    if other:
        lines.append("The other room's post for this same slot (yours must have a different topic and wording):\n  "
                     + "\n  ".join(other))
    if earlier:
        lines.append("Earlier posts in this room this week (do not repeat their angle or wording):\n  "
                     + "\n  ".join(earlier))
    lines.append("Reply with the JSON object only.")
    return "\n".join(lines)


# ---------------------------------------------------------------- the run

@dataclass
class Run:
    key: str
    model: str
    ep: Endpoint
    cap: float
    system: str
    spent: float = 0.0
    calls: int = 0
    use_reasoning_off: bool = True

    def reserve(self, messages: list[dict]) -> float:
        """Upper bound of one call: a byte-level tokenizer never gives more tokens than UTF-8 bytes."""
        n_in = sum(len(m["content"].encode("utf-8")) + 64 for m in messages)
        return n_in * self.ep.price_in + MAX_TOKENS * self.ep.price_out

    def body(self, messages: list[dict]) -> dict:
        b = {"model": self.model, "messages": messages, "max_tokens": MAX_TOKENS, "temperature": TEMPERATURE,
             "usage": {"include": True}, "provider": {"order": [self.ep.tag], "allow_fallbacks": False}}
        if self.ep.response_format:
            b["response_format"] = self.ep.response_format
        if self.ep.reasoning and self.use_reasoning_off:
            b["reasoning"] = {"enabled": False}
        return b

    def call(self, messages: list[dict]) -> dict:
        """One admitted call. Raises CapReached before sending, FatalApi to stop the run, ApiError when the
        provider kept failing (the slot is a transport error, not malformed)."""
        reserve = self.reserve(messages)
        if self.spent + reserve > self.cap:
            raise CapReached()
        last: ApiError | None = None
        for attempt in range(len(TRANSPORT_SLEEPS) + 1):
            if attempt:
                time.sleep(TRANSPORT_SLEEPS[attempt - 1])
            try:
                resp = http_json(f"{OPENROUTER}/chat/completions", self.body(messages), key=self.key)
            except ApiError as e:
                if e.status == 400 and "reasoning" in e.text.lower() and self.use_reasoning_off and self.ep.reasoning:
                    self.use_reasoning_off = False  # the endpoint refuses the switch: ask without it, once
                    continue
                if e.status in (401, 402, 403) or (400 <= e.status < 500 and e.status != 429):
                    raise FatalApi(e.status, e.text) from None
                last = e
                continue
            self.calls += 1
            err = resp.get("error") if isinstance(resp, dict) else None
            if isinstance(err, dict) and "choices" not in resp:
                code = err.get("code")
                if code in (401, 402, 403):
                    raise FatalApi(code, str(err.get("message", ""))[:300])
                last = ApiError(code if isinstance(code, int) else 0, str(err.get("message", ""))[:300])
                continue
            if not isinstance(resp, dict):
                last = ApiError(0, "reply is not a JSON object")
                continue
            resp["_reserve"] = reserve
            return resp
        raise last or ApiError(0, "no reply")

    def cost_of(self, resp: dict) -> float:
        u = resp.get("usage") or {}
        c = u.get("cost")
        if isinstance(c, (int, float)) and not isinstance(c, bool) and c >= 0:
            return float(c)
        pt, ct = u.get("prompt_tokens"), u.get("completion_tokens")
        if isinstance(pt, int) and isinstance(ct, int):
            return pt * self.ep.price_in + ct * self.ep.price_out
        return float(resp["_reserve"])  # no usage at all: charge the worst case


def reply_text(resp: dict) -> tuple[str, str]:
    try:
        ch = resp["choices"][0]
        return (ch["message"].get("content") or ""), str(ch.get("finish_reason"))
    except (KeyError, IndexError, TypeError, AttributeError):
        return "", "none"


def run_gate(bubbles: list[str], checker: Path | None) -> dict:
    if checker is None:
        return {"ran": False}
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "post.txt"
        f.write_text("\n".join(bubbles) + "\n", encoding="utf-8")
        try:
            p = subprocess.run(["bash", str(checker), str(f)], capture_output=True, text=True, timeout=60,
                               env=child_env())
        except (OSError, subprocess.SubprocessError) as e:
            return {"ran": False, "error": type(e).__name__}
    out = ANSI.sub("", p.stdout + p.stderr)
    return {"ran": True, "exit": p.returncode, "warnings": [x.strip() for x in out.splitlines() if "[WARN]" in x],
            "detail": [x.strip() for x in out.splitlines() if x.strip()][:6] if p.returncode else []}


def stage_checker(core: Path, tmp: Path) -> tuple[Path | None, str]:
    text, src = read_pinned(core, "scripts/check-post-text.sh")
    if text is None:
        say("WARNING: scripts/check-post-text.sh not found: posts are not run through it")
        return None, "missing"
    p = tmp / "check-post-text.sh"
    p.write_text(text, encoding="utf-8")
    return p, f"{src} sha256:{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def generate_slot(slot: Slot, run: Run, other: list[str] | None, earlier: list[str], checker: Path | None) -> dict:
    ids = slot.ids()
    row = {"slot_id": slot.slot_id, "room": slot.room, "group": ROOMS[slot.room], "date": slot.day.isoformat(),
           "kind": slot.kind, "planned_at": slot.at.isoformat(), "status": "pending", "bubbles": None, "topic": None,
           "event_ids": [], "events": {k: event_line(int(k[1:]), e) for k, e in ids.items()},
           "needs_image": slot.kind == "prenews",
           "image_note": "ForexFactory red-folder crop, red rows only" if slot.kind == "prenews" else None,
           "attempts": 0, "first_attempt_valid": None, "errors": [], "flags": [], "gate": {"ran": False},
           "cost_usd": 0.0, "model": run.model, "provider": run.ep.tag}
    base = [{"role": "system", "content": run.system}, {"role": "user", "content": build_user(slot, other, earlier)}]
    messages = list(base)
    for attempt in range(1, SCHEMA_ATTEMPTS + 1):
        try:
            resp = run.call(messages)
        except CapReached:
            row["status"] = "skipped_cap"  # keeps the first invalid reply's cost and datapoint
            raise CapReached(row) from None
        except ApiError as e:
            row["status"], row["errors"] = "transport_error", [redact(str(e))[:300]]
            return row
        row["attempts"] = attempt
        cost = run.cost_of(resp)
        run.spent += cost
        row["cost_usd"] = round(row["cost_usd"] + cost, 8)
        text, finish = reply_text(resp)
        try:
            if not text.strip():
                raise ValueError(f"empty reply (finish_reason {finish})")
            obj = extract_json(text)
            errs = validate_post(obj, set(ids), slot.kind)
        except ValueError as e:
            errs = [f"reply is not valid JSON: {e}"]
        if row["first_attempt_valid"] is None:
            row["first_attempt_valid"] = not errs
        if not errs:
            row["errors"] = []
            break
        row["errors"] = errs
        row["rejected_reply_tail"] = redact(text.strip()[-300:])
        messages = base + [{"role": "assistant", "content": text.strip()[:600] or "(empty)"},
                           {"role": "user", "content": "That reply was rejected: " + "; ".join(errs[:4])
                            + ". Reply again with only the JSON object."}]
    else:
        row["status"] = "malformed"
        return row
    row["bubbles"] = [b.strip() for b in obj["bubbles"]]
    row["topic"], row["event_ids"] = obj["topic"].strip(), list(obj["event_ids"])
    row["flags"] = policy_flags(row["bubbles"])
    row["gate"] = run_gate(row["bubbles"], checker)
    row["status"] = "ok"
    return row


def finish_row(row: dict, done: list[dict]) -> None:
    """Checks that need the other rows: near-duplicate text. Then ok -> rejected when any hard check failed."""
    if row["status"] != "ok":
        return
    for d in done:
        if d["status"] == "ok" and d["slot_id"] != row["slot_id"] and similarity(row["bubbles"], d["bubbles"]) >= DUP_THRESHOLD:
            row["flags"].append(f"near_duplicate:{d['slot_id']}")
    if row["flags"] or (row["gate"].get("ran") and row["gate"].get("exit") != 0):
        row["status"] = "rejected"


def malformed_rates(rows: list[dict]) -> dict:
    first = [r for r in rows if r.get("first_attempt_valid") is not None]
    final = [r for r in rows if r["status"] in ("ok", "rejected", "malformed")]
    fb = sum(1 for r in first if r["first_attempt_valid"] is False)
    mb = sum(1 for r in final if r["status"] == "malformed")
    return {"first_try_answered": len(first), "first_try_malformed": fb,
            "first_try_malformed_rate": round(fb / len(first), 4) if first else None,
            "final_answered": len(final), "final_malformed": mb,
            "final_malformed_rate": round(mb / len(final), 4) if final else None}


# ---------------------------------------------------------------- outputs

def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", "<br>")


def write_text(path: Path, text: str) -> None:
    path.write_text(redact(text), encoding="utf-8")


def write_compare(path: Path, rows: list[dict], queue: list[dict], summary: dict) -> None:
    used: set[int] = set()  # one real post beside one slot, never the same one beside two
    found = 0
    body: list[str] = []
    cur = None
    for r in sorted(rows, key=lambda r: (r["planned_at"], r["room"] != "VIP")):
        if r["date"] != cur:
            cur = r["date"]
            body.append(f"\n## {cur} (วัน{WEEKDAY_TH[date.fromisoformat(cur).weekday()]})\n")
        planned = datetime.fromisoformat(r["planned_at"])
        cands = [q for q in queue if q["group"] == r["group"] and q["status"] in ("pending", "posted")
                 and q["id"] not in used and abs(q["when"] - planned) <= MATCH_WINDOW]
        real = min(cands, key=lambda q: abs(q["when"] - planned)) if cands else None
        if real:
            used.add(real["id"])
        found += bool(real)
        gen = "<br>".join(cell(b) for b in r["bubbles"]) if r["bubbles"] else f"({r['status']}) " + cell("; ".join(r["errors"])[:200])
        if r["status"] == "rejected":
            gen += cell(f"\n[rejected: {', '.join(r['flags']) or 'check-post-text.sh exit ' + str(r['gate'].get('exit'))}]")
        rl = (cell(f"[#{real['id']} {real['status']} {real['when']:%H:%M}]\n{real['message']}") if real
              else "no real queued or posted post for this room within 3 h of this slot")
        body += [f"### {r['room']} {r['kind']} {planned:%H:%M} ({r['slot_id']}) {r['status']}", "",
                 "| Generated (this run) | Real (LineAutomation queue.db) |", "|---|---|", f"| {gen} | {rl} |", ""]
    rng = f"{min(q['when'] for q in queue):%Y-%m-%d} to {max(q['when'] for q in queue):%Y-%m-%d}" if queue else "empty"
    head = [f"# LINE autopost dry run {summary['start']} to {summary['end']}", "",
            f"- model {summary['model']} pinned to {summary['provider']}; spent ${summary['spent_usd']:.4f} of cap ${summary['cap_usd']:g}",
            "- slots: " + ", ".join(f"{v} {k}" for k, v in sorted(summary["status_counts"].items())),
            f"- malformed rate: first reply {summary['rates']['first_try_malformed']}/{summary['rates']['first_try_answered']}, "
            f"after the retry {summary['rates']['final_malformed']}/{summary['rates']['final_answered']}",
            f"- queue.db (read-only) holds {len(queue)} rows dated {rng}; a real post exists for {found} of {len(rows)} slots "
            "(a pending or posted row of the same room, due within 3 h of the slot, one row per slot)",
            "- nothing was posted or queued by this run"]
    write_text(path, "\n".join(head + body) + "\n")


# ---------------------------------------------------------------- main

def cap_number(s: str) -> float:
    if not CAP_RE.fullmatch(s) or float(s) <= 0:
        raise argparse.ArgumentTypeError("a plain positive number such as 1 or 0.5")
    return float(s)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--start", required=True, type=date.fromisoformat, help="first day, YYYY-MM-DD (Bangkok)")
    ap.add_argument("--end", required=True, type=date.fromisoformat, help="last day, YYYY-MM-DD (Bangkok)")
    ap.add_argument("--rooms", default="VIP,TradeTech", help="comma list of VIP, TradeTech")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--provider", default=DEFAULT_PROVIDER, help="OpenRouter endpoint tag to pin, e.g. wafer/us")
    ap.add_argument("--max-usd", required=True, type=cap_number, help="never spend more than this, in USD")
    ap.add_argument("--out", required=True, help="output directory (must not hold a week.jsonl yet)")
    ap.add_argument("--dry-run", action="store_true", help="required: this tool never posts or queues anything")
    ap.add_argument("--plan-only", action="store_true", help="print the slot plan and the worst-case cost; call no model")
    ap.add_argument("--calendar-file", help="read the ForexFactory JSON from this file instead of the public feed")
    ap.add_argument("--queue-db", default=str(QUEUE_DB), help="LineAutomation queue.db, opened read-only")
    ap.add_argument("--examples", type=int, default=4, help="past posted messages per room to show the model")
    return ap


def main(argv: list[str] | None = None) -> int:
    global _secret
    raw = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    a = ap.parse_args(raw)
    if sum(v == "--max-usd" or v.startswith("--max-usd=") for v in raw) != 1:
        ap.error("--max-usd must occur exactly once")
    if not a.dry_run:
        ap.error("--dry-run is required: this tool never posts or queues anything")
    if a.end < a.start or (a.end - a.start).days > 13:
        ap.error("--end must be on or after --start, and at most 14 days later")
    names = [x.strip() for x in a.rooms.split(",") if x.strip()]
    lowered = {k.lower(): k for k in ROOMS}
    if not names or any(n.lower() not in lowered for n in names) or len({n.lower() for n in names}) != len(names):
        ap.error(f"--rooms takes {' and/or '.join(ROOMS)} (TTTM is parked until Phase 3)")
    rooms = [lowered[n.lower()] for n in names]
    out = Path(a.out)
    if (out / "week.jsonl").exists():
        print(f"{out}/week.jsonl already exists: use a new --out so a second paid run cannot mix with the first", file=sys.stderr)
        return EXIT_BAD
    core = find_core()
    try:
        if a.calendar_file:
            raw_cal = json.loads(Path(a.calendar_file).read_text(encoding="utf-8"))
        else:
            try:
                raw_cal = http_json(CALENDAR_URL)
            except ApiError as e:
                raise SetupError(f"cannot read the ForexFactory feed ({type(e).__name__}, HTTP {e.status})") from None
        events, bad = parse_calendar(raw_cal)
        ep = resolve_endpoint(a.model, a.provider)
        voice, sources = load_voice(core)
    except (SetupError, OSError, ValueError) as e:
        print(f"setup failed: {e}", file=sys.stderr)
        return EXIT_BAD
    days = [a.start + timedelta(n) for n in range((a.end - a.start).days + 1)]
    slots, notes = plan_slots(days, rooms, events)
    queue = load_queue(Path(a.queue_db))
    examples = pick_examples(queue, rooms, a.examples)
    system = build_system(voice, examples)
    say(f"calendar: {len(events)} events ({bad} unreadable rows skipped), Bangkok time")
    say(f"endpoint: {a.model} pinned to {ep.tag}, ${ep.price_in * 1e6:g} in / ${ep.price_out * 1e6:g} out per MTok, "
        f"response_format={ep.response_format['type'] if ep.response_format else 'none'}, input {','.join(ep.modalities)}")
    say(f"voice: " + ", ".join(f"{s['skill']}={s['source']}" for s in sources) + f"; system prompt {len(system)} chars")
    say(f"examples: {sum(len(v) for v in examples.values())} usable of {sum(1 for q in queue if q['status'] == 'posted' and q['group'] in ROOMS.values())} "
        f"posted room rows in queue.db ({len(queue)} rows)")
    for n in notes:
        say("note: " + n)
    say(f"plan: {len(slots)} slots " + ", ".join(f"{k} {sum(1 for s in slots if s.kind == k)}" for k in ("daily", "weekend", "prenews")))
    probe = Run("", a.model, ep, a.max_usd, system)
    worst = sum(probe.reserve([{"role": "system", "content": system}, {"role": "user", "content": build_user(s, ["x" * 400], ["x" * 600])}])
                for s in slots) * SCHEMA_ATTEMPTS
    say(f"worst case if every slot needs both attempts: ${worst:.4f} (cap ${a.max_usd:g})")
    if a.plan_only:
        for s in slots:
            say(f"  {s.slot_id} {s.at:%a %H:%M} events={len(s.events)}")
        return 0
    key = fetch_key()
    if not key:
        return EXIT_KEY
    _secret = key
    out.mkdir(parents=True, exist_ok=True)
    run = Run(key, a.model, ep, a.max_usd, system)
    rows: list[dict] = []
    paired: dict[tuple, dict[str, list[str]]] = {}  # slot.pair_key -> room -> bubbles already written
    exit_code, fails_in_a_row, abort = 0, 0, ""
    with tempfile.TemporaryDirectory() as tmpd:
        checker, checker_src = stage_checker(core, Path(tmpd))
        for n, slot in enumerate(slots, 1):
            other = next((b for rm, b in paired.get(slot.pair_key, {}).items() if rm != slot.room), None)
            earlier = [r["bubbles"][0] for r in rows if r["room"] == slot.room and r["status"] == "ok"][-4:]
            try:
                row = generate_slot(slot, run, other, earlier, checker)
            except CapReached as e:
                if e.args:  # the first reply of this slot was invalid and the retry no longer fits the cap
                    rows.append(e.args[0])
                say(f"spend cap reached: spent {run.spent:.4f} of {a.max_usd:g} USD")
                exit_code = EXIT_CAP
                break
            except FatalApi as e:
                abort = redact(f"OpenRouter refused the call and every later call would be refused too: {e}")
                exit_code = EXIT_KEY if e.status in (401, 402, 403) else EXIT_BAD
                break
            finish_row(row, rows)
            rows.append(row)
            if row["status"] == "ok":
                paired.setdefault(slot.pair_key, {})[slot.room] = row["bubbles"]
            say(f"[{n}/{len(slots)}] {row['slot_id']} {row['status']} attempts={row['attempts']} "
                f"cost=${row['cost_usd']:.5f} spent=${run.spent:.5f}")
            fails_in_a_row = fails_in_a_row + 1 if row["status"] == "transport_error" else 0
            if fails_in_a_row >= MAX_CONSECUTIVE_TRANSPORT_FAILS:
                abort = f"{fails_in_a_row} slots in a row got no reply from the provider; stopping"
                exit_code = EXIT_BAD
                break
        done_ids = {r["slot_id"] for r in rows}
        for s in slots:  # slots the run never reached stay visible
            if s.slot_id not in done_ids:
                rows.append({"slot_id": s.slot_id, "room": s.room, "group": ROOMS[s.room], "date": s.day.isoformat(),
                             "kind": s.kind, "planned_at": s.at.isoformat(),
                             "status": "skipped_cap" if exit_code == EXIT_CAP else "skipped_abort", "bubbles": None,
                             "topic": None, "event_ids": [], "attempts": 0, "first_attempt_valid": None,
                             "errors": [abort] if abort else [], "flags": [], "gate": {"ran": False}, "cost_usd": 0.0,
                             "model": a.model, "provider": ep.tag})
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    summary = {"start": a.start.isoformat(), "end": a.end.isoformat(), "rooms": rooms, "model": a.model,
               "provider": ep.tag, "response_format": ep.response_format["type"] if ep.response_format else None,
               "input_modalities": ep.modalities, "cap_usd": a.max_usd, "spent_usd": round(run.spent, 6), "calls": run.calls,
               "slots": len(slots), "status_counts": counts, "rates": malformed_rates(rows),
               "gate_rejected": sum(1 for r in rows if r["status"] == "rejected"), "voice_sources": sources,
               "checker": checker_src, "examples_used": {k: len(v) for k, v in examples.items()}, "notes": notes,
               "aborted": abort or None, "dry_run": True, "posted": 0}
    write_text(out / "week.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    write_text(out / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    write_compare(out / "compare.md", rows, queue, summary)
    r = summary["rates"]
    say(f"malformed rate: first reply {r['first_try_malformed']}/{r['first_try_answered']} "
        f"({r['first_try_malformed_rate']}), after retry {r['final_malformed']}/{r['final_answered']} ({r['final_malformed_rate']})")
    say(f"spent ${run.spent:.4f} of ${a.max_usd:g} over {run.calls} calls; slots {counts}; wrote {out}/week.jsonl compare.md summary.json")
    if abort:
        print(abort, file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
