#!/usr/bin/env python3
"""Daily zero-model LuNar random chat audit card generator & review ingestor (#162).

Schedule: `08:35 TH` daily (`01:35:00 UTC`, `org-lunar-daily-audit-card.timer`).
Zero LLM tokens. Strictly read-only on Care/DM SQLite databases (`mode=ro`).

Workflow:
  1. Stratified 24h sampling (3-5 chats/day) across:
     - `@black_liquidity` TikTok DM (`bl_dm.sqlite3`)
     - `@mypasakon` TikTok DM (`mpk_dm.sqlite3` when present)
     - `@mooniex` LINE OA (`care_runtime.db`)
     - `@484hmkqs` BL LINE OA (`care_bl_runtime.db`)
     across 4 slots: Turn-1/Requests, Mid-thread/Objection/%, MT4/MT5/Closing, Edge/Low-Conf/Silent.
  2. Deduplicates against `state/lunar-audit/sampled_ids.json` and redacts secrets/phones/passwords.
  3. Renders mobile Dark Chat PNG cards (`1080x1350`, customer left, LuNar right) into
     `/opt/MoonieXHQ/Work/lunar-audit/<YYYY-MM-DD>/` and raises 1 `--quiet` `/run` v2 `review` card.
  4. Closed-loop review ingestion (`ingest-review` / `process-ratings`):
     - `5 ★`   -> append sanitized example to `Work/lunar-audit/gold_voice_bank.jsonl`
     - `3-4 ★` -> queue soft voice-distillation note to `coo` mailbox (`kind="report"`)
     - `1-2 ★` -> immediately wake `coo` + `cto` (`kind="blocker"`) requiring root-cause fix
                  and `tools/lunar_replay_ab.py` replay gate; boosts slot sampling weight.
  5. `--weekly-summary --json` emits per-channel `avg_stars` and `low_star_pct` (`1-2★`).
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
HQ = Path(str(ROOT).replace("\\", "/").split("/worktrees/")[0]).parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WORK_AUDIT_DIR = HQ / "Work" / "lunar-audit"
STATE_AUDIT_DIR = ROOT / "state" / "lunar-audit"
DEFAULT_SAMPLED_IDS = STATE_AUDIT_DIR / "sampled_ids.json"
DEFAULT_SLOT_WEIGHTS = STATE_AUDIT_DIR / "slot_weights.json"
DEFAULT_CARDS_DIR = STATE_AUDIT_DIR / "cards"
DEFAULT_REVIEWS_JSONL = WORK_AUDIT_DIR / "lunar_audit_reviews.jsonl"
DEFAULT_GOLD_BANK_JSONL = WORK_AUDIT_DIR / "gold_voice_bank.jsonl"
DEFAULT_RATINGS_JSONL = HQ / "Projects" / "MoonieX" / "Console" / "state" / "run-ratings" / "outcomes-ratings.jsonl"

BKK = timezone(timedelta(hours=7))
SLOTS = ("slot1_turn1", "slot2_mid", "slot3_mt_closing", "slot4_edge")
CARD_WIDTH = 1080
CARD_HEIGHT = 1350

DEFAULT_SOURCES: tuple[dict[str, Any], ...] = (
    {"channel": "@black_liquidity", "kind": "bl_dm", "db": HQ / "Work" / "bl-dm" / "state" / "bl_dm.sqlite3"},
    {"channel": "@mypasakon", "kind": "bl_dm", "db": HQ / "Work" / "mpk-dm" / "state" / "mpk_dm.sqlite3"},
    {"channel": "@mooniex", "kind": "care", "db": HQ / "Work" / "MoonieXCare" / "state" / "care_runtime.db"},
    {"channel": "@484hmkqs", "kind": "care", "db": HQ / "Work" / "MoonieXCare" / "state" / "care_bl_runtime.db"},
)

_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9._-]{8,}|ghp_[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{8,}|AKIA[0-9A-Z]{12,}"
    r"|Bearer\s+[A-Za-z0-9._+/=-]{8,}"
    r"|(?:password|passwd|pwd|secret|token|api[_-]?key|pin|รหัสผ่าน|รหัส)\s*[:=]\s*[^\s,;]+)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+66[\s-]?|0)[689]\d[\s-]?\d{3}[\s-]?\d{4}(?!\d)|(?<!\d)0\d{1,2}-\d{3}-\d{4}(?!\d)")
_MT_CLOSING_RE = re.compile(r"\b(?:mt4|mt5|mnvip\d*|qphq\d*|mnfunds|898dy)\b|พอร์ต|เลขบัญชี|รีเบต|โค้ด", re.IGNORECASE)
_CLOSING_STAGES = frozenset({"closing", "closed", "verified", "code_sent", "completed"})
_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf",
    "/usr/share/fonts/truetype/tlwg/Garuda.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def redact_pii(text: Any) -> str:
    """Redact secrets, passwords, emails, and Thai/international phone numbers."""
    s = str(text or "")
    s = _SECRET_RE.sub("[REDACTED]", s)
    s = _EMAIL_RE.sub("[EMAIL]", s)
    s = _PHONE_RE.sub("[PHONE]", s)
    return s.strip()


def _parse_ts(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    s = str(raw).strip().replace("Z", "+00:00")
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(row), ensure_ascii=False) + "\n")


def _open_ro(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def load_bl_dm_threads(channel: str, db_path: Path, *, since: datetime, now: datetime) -> list[dict[str, Any]]:
    """Load recent 24h TikTok DM threads from a bl_dm ledger (read-only)."""
    if not db_path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        conn = _open_ro(db_path)
    except (sqlite3.Error, OSError):
        return []
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not {"conversations", "messages"} <= tables:
            return []
        esc_users: set[str] = set()
        if "escalations" in tables:
            for er in conn.execute("SELECT DISTINCT user_handle FROM escalations").fetchall():
                esc_users.add(str(er["user_handle"] or ""))
        convs = conn.execute(
            "SELECT id, user_handle, stage, needs_human, needs_human_reason, updated_at FROM conversations "
            "WHERE updated_at >= ? ORDER BY updated_at DESC LIMIT 80",
            (_iso_utc(since),),
        ).fetchall()
        for c in convs:
            cid = int(c["id"])
            handle = str(c["user_handle"] or "")
            msgs = conn.execute(
                "SELECT direction, text, ts, first_message FROM messages "
                "WHERE conversation_id = ? ORDER BY ts ASC LIMIT 24",
                (cid,),
            ).fetchall()
            if not msgs:
                continue
            bubbles = [
                {"role": "customer" if str(m["direction"]) == "in" else "lunar", "text": redact_pii(m["text"]), "ts": str(m["ts"] or "")}
                for m in msgs
                if str(m["text"] or "").strip()
            ]
            if not bubbles:
                continue
            last_ts = _parse_ts(msgs[-1]["ts"]) or _parse_ts(c["updated_at"]) or now
            silent_after_bot = str(msgs[-1]["direction"]) == "out" and (now - last_ts).total_seconds() >= 4 * 3600
            out.append({
                "channel": channel,
                "thread_id": f"conv-{cid}",
                "stage": str(c["stage"] or ""),
                "escalated": bool(c["needs_human"]) or (handle in esc_users),
                "low_confidence": False,
                "silent_after_bot": silent_after_bot,
                "has_first_message": any(int(m["first_message"] or 0) == 1 for m in msgs),
                "updated_at": _iso_utc(last_ts),
                "messages": bubbles[-10:],
                "turn_count": len(bubbles),
            })
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return out


def _extract_outbox_text(payload_json: Any) -> str:
    try:
        obj = json.loads(str(payload_json or "{}"))
    except ValueError:
        return str(payload_json or "")
    if isinstance(obj, Mapping):
        if isinstance(obj.get("messages"), list):
            return "\n".join(str(m.get("text") or "") for m in obj["messages"] if isinstance(m, Mapping) and m.get("text"))
        if obj.get("text"):
            return str(obj["text"])
    return ""


def load_care_threads(channel: str, db_path: Path, *, since: datetime, now: datetime) -> list[dict[str, Any]]:
    """Load recent 24h LINE OA threads from a Care SQLite DB (read-only)."""
    if not db_path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        conn = _open_ro(db_path)
    except (sqlite3.Error, OSError):
        return []
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        by_cust: dict[str, list[dict[str, Any]]] = defaultdict(list)
        esc_custs: set[str] = set()
        if "care_escalations" in tables:
            for er in conn.execute("SELECT DISTINCT customer_id FROM care_escalations").fetchall():
                esc_custs.add(str(er["customer_id"] or ""))
        if "care_queue" in tables:
            for r in conn.execute(
                "SELECT customer_id, text, received_at FROM care_queue WHERE received_at >= ? ORDER BY received_at ASC LIMIT 200",
                (_iso_utc(since),),
            ).fetchall():
                txt = redact_pii(r["text"])
                if txt:
                    by_cust[str(r["customer_id"])].append({"role": "customer", "text": txt, "ts": str(r["received_at"] or "")})
        if "care_outbox" in tables:
            for r in conn.execute(
                "SELECT recipient_id, payload_json, sent_at, created_at FROM care_outbox "
                "WHERE created_at >= ? ORDER BY created_at ASC LIMIT 200",
                (_iso_utc(since),),
            ).fetchall():
                txt = redact_pii(_extract_outbox_text(r["payload_json"]))
                if txt:
                    by_cust[str(r["recipient_id"])].append({
                        "role": "lunar",
                        "text": txt,
                        "ts": str(r["sent_at"] or r["created_at"] or ""),
                    })
        for cust_id, msgs in by_cust.items():
            msgs.sort(key=lambda m: str(m.get("ts") or ""))
            last_ts = _parse_ts(msgs[-1]["ts"]) or now
            silent_after_bot = msgs[-1]["role"] == "lunar" and (now - last_ts).total_seconds() >= 4 * 3600
            out.append({
                "channel": channel,
                "thread_id": f"cust-{cust_id[:12]}",
                "stage": "",
                "escalated": cust_id in esc_custs,
                "low_confidence": False,
                "silent_after_bot": silent_after_bot,
                "has_first_message": len(msgs) <= 2,
                "updated_at": _iso_utc(last_ts),
                "messages": msgs[-10:],
                "turn_count": len(msgs),
            })
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return out


def load_recent_threads(
    *,
    sources: Sequence[Mapping[str, Any]] = DEFAULT_SOURCES,
    now: datetime | None = None,
    lookback_hours: int = 24,
) -> list[dict[str, Any]]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since = ref_now - timedelta(hours=lookback_hours)
    all_threads: list[dict[str, Any]] = []
    for src in sources:
        ch = str(src["channel"])
        db = Path(src["db"])
        if src["kind"] == "bl_dm":
            all_threads.extend(load_bl_dm_threads(ch, db, since=since, now=ref_now))
        else:
            all_threads.extend(load_care_threads(ch, db, since=since, now=ref_now))
    return all_threads


def classify_slot(thread: Mapping[str, Any]) -> str:
    """Assign a thread to one of the 4 stratified daily audit slots."""
    if thread.get("escalated") or thread.get("low_confidence") or thread.get("silent_after_bot"):
        return "slot4_edge"
    stage = str(thread.get("stage") or "").strip().lower()
    joined = " ".join(str(m.get("text") or "") for m in (thread.get("messages") or ()))
    if stage in _CLOSING_STAGES or _MT_CLOSING_RE.search(joined):
        return "slot3_mt_closing"
    if int(thread.get("turn_count") or len(thread.get("messages") or ())) <= 2 or thread.get("has_first_message"):
        return "slot1_turn1"
    return "slot2_mid"


def sample_threads(
    threads: Iterable[Mapping[str, Any]],
    *,
    sampled_ids: set[str] | None = None,
    slot_weights: Mapping[str, float] | None = None,
    max_cases: int = 5,
) -> list[dict[str, Any]]:
    """Deterministic stratified sampler picking 1 per slot first, then weighted extras."""
    seen = set(sampled_ids or ())
    weights = {s: max(0.1, float((slot_weights or {}).get(s, 1.0))) for s in SLOTS}
    buckets: dict[str, list[dict[str, Any]]] = {s: [] for s in SLOTS}

    for raw in threads:
        key = f"{raw.get('channel')}:{raw.get('thread_id')}"
        if key in seen:
            continue
        item = dict(raw)
        item["messages"] = [
            {**m, "text": redact_pii(m.get("text"))}
            for m in (raw.get("messages") or ())
        ]
        slot = classify_slot(item)
        item["slot"] = slot
        item["dedupe_key"] = key
        buckets[slot].append(item)

    for s in SLOTS:
        buckets[s].sort(key=lambda t: str(t.get("updated_at") or ""), reverse=True)

    picked: list[dict[str, Any]] = []
    used_keys: set[str] = set()
    used_channels: dict[str, int] = defaultdict(int)

    # Pass 1: 1 case from each non-empty slot, prioritizing underrepresented channels.
    for slot in sorted(SLOTS, key=lambda s: (-weights[s], s)):
        if len(picked) >= max_cases:
            break
        candidates = [t for t in buckets[slot] if t["dedupe_key"] not in used_keys]
        if not candidates:
            continue
        candidates.sort(key=lambda t: (used_channels[str(t.get("channel"))], -_ts_sort_key(t.get("updated_at"))))
        chosen = candidates[0]
        picked.append(chosen)
        used_keys.add(chosen["dedupe_key"])
        used_channels[str(chosen.get("channel"))] += 1

    # Pass 2: fill up to max_cases preferring higher slot_weight and channel diversity.
    while len(picked) < max_cases:
        remaining = [
            t for s in SLOTS for t in buckets[s]
            if t["dedupe_key"] not in used_keys
        ]
        if not remaining:
            break
        remaining.sort(
            key=lambda t: (
                -weights[t["slot"]],
                used_channels[str(t.get("channel"))],
                -_ts_sort_key(t.get("updated_at")),
            )
        )
        chosen = remaining[0]
        picked.append(chosen)
        used_keys.add(chosen["dedupe_key"])
        used_channels[str(chosen.get("channel"))] += 1

    return picked


def _ts_sort_key(raw: Any) -> float:
    dt = _parse_ts(raw)
    return dt.timestamp() if dt is not None else 0.0


def _load_font(size: int):
    from PIL import ImageFont

    for cand in _FONT_CANDIDATES:
        if os.path.isfile(cand):
            try:
                return ImageFont.truetype(cand, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap_lines(draw, text: str, font, max_w: int) -> list[str]:
    lines: list[str] = []
    for para in (text or "").splitlines() or [""]:
        if not para:
            lines.append("")
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            bbox = draw.textbbox((0, 0), cand, font=font)
            if (bbox[2] - bbox[0]) <= max_w or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
    return lines[:8]


def render_chat_card_png(case: Mapping[str, Any], out_path: Path) -> Path:
    """Render a 1080x1350 mobile Dark Chat PNG card (customer left, LuNar right)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), (14, 17, 22))
    draw = ImageDraw.Draw(img)

    # Header bar
    draw.rectangle([0, 0, CARD_WIDTH, 136], fill=(23, 28, 36))
    font_title = _load_font(38)
    font_sub = _load_font(24)
    font_msg = _load_font(30)

    channel = str(case.get("channel") or "unknown")
    slot = str(case.get("slot") or "")
    ts_label = str(case.get("updated_at") or "")[:16].replace("T", " ")
    draw.text((48, 28), f"{channel}  ·  {slot}", fill=(240, 244, 248), font=font_title)
    draw.text((48, 84), f"LuNar Daily Audit  ·  {ts_label} UTC", fill=(154, 167, 184), font=font_sub)

    y = 172
    max_bubble_w = 760
    pad_x, pad_y = 26, 18
    for msg in (case.get("messages") or ())[:8]:
        role = str(msg.get("role") or "customer")
        text = redact_pii(msg.get("text"))
        lines = _wrap_lines(draw, text, font_msg, max_bubble_w - pad_x * 2)
        line_h = 40
        text_w = max((draw.textbbox((0, 0), ln, font=font_msg)[2] for ln in lines), default=120)
        bw = min(max_bubble_w, max(180, text_w + pad_x * 2))
        bh = len(lines) * line_h + pad_y * 2
        if y + bh > CARD_HEIGHT - 60:
            break
        if role == "lunar":
            x0 = CARD_WIDTH - 48 - bw
            bg = (21, 76, 59)
            fg = (232, 250, 242)
            label = "LuNar"
            lx = x0
        else:
            x0 = 48
            bg = (35, 42, 53)
            fg = (235, 240, 246)
            label = "Customer"
            lx = x0
        draw.text((lx, y), label, fill=(134, 148, 166), font=font_sub)
        y += 30
        draw.rounded_rectangle([x0, y, x0 + bw, y + bh], radius=24, fill=bg)
        ty = y + pad_y
        for ln in lines:
            draw.text((x0 + pad_x, ty), ln, fill=fg, font=font_msg)
            ty += line_h
        y += bh + 28

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def _default_wake_role(role: str, subject: str, body: str, *, kind: str) -> bool:
    from lib import mailbox, roles
    from tools import agent_transport, mail_wake

    sid = roles.current_lane_clevel(role)
    if not sid:
        return False
    mailbox.send(role, sid, body, "system", "lunar-daily-audit", kind=kind, subject=subject)
    if kind == "blocker":
        woke = agent_transport.paseo_wake(role, sid, "LUNAR-AUDIT", "lunar_daily_audit")
        if woke is None:
            try:
                mail_wake.wake(f"{role}-{sid}", "LUNAR-AUDIT")
            except Exception:
                pass
    return True


def raise_audit_card(
    cases: Sequence[Mapping[str, Any]],
    png_paths: Sequence[Path],
    *,
    date_str: str,
    dry_run: bool = False,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Raise 1 --quiet /run v2 review card carrying the rendered Dark Chat PNGs."""
    fields = {
        "title": f"LuNar Daily Audit {date_str}",
        "duration": f"{len(cases)} chats",
        "checks": "Swipe chat PNGs, tap 1-5 stars, add brief voice note",
    }
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "ask_run.py"),
        "ask",
        "--template", "review",
        "--fields", json.dumps(fields, ensure_ascii=False),
        "--quiet",
        "--question", f"LuNar Daily Chat Audit {date_str} ({len(cases)} chats)",
        "--why", "Daily 08:35 TH voice audit (#162): rate 1-5 stars and note tone tweaks.",
        "--pick", "one",
        "--json",
    ]
    for c, p in zip(cases, png_paths):
        cmd.extend(["--media", str(p)])
        cmd.extend(["--caption", f"{c.get('channel')} ({c.get('slot')})"])
    if dry_run:
        return {"dry_run": True, "card_id": f"DRY-{date_str}", "cmd": cmd}
    run_fn = runner or subprocess.run
    cp = run_fn(cmd, capture_output=True, text=True, timeout=60, check=False)
    if getattr(cp, "returncode", 1) != 0:
        return {"ok": False, "card_id": None, "error": str(getattr(cp, "stderr", "") or "")[:200]}
    try:
        resp = json.loads(str(getattr(cp, "stdout", "") or "{}"))
    except ValueError:
        resp = {}
    return {"ok": True, "card_id": resp.get("id") or resp.get("card_id"), "response": resp}


def run_daily(
    *,
    date_str: str | None = None,
    threads: Iterable[Mapping[str, Any]] | None = None,
    sources: Sequence[Mapping[str, Any]] = DEFAULT_SOURCES,
    out_dir: Path | None = None,
    sampled_path: Path = DEFAULT_SAMPLED_IDS,
    weights_path: Path = DEFAULT_SLOT_WEIGHTS,
    cards_dir: Path = DEFAULT_CARDS_DIR,
    max_cases: int = 5,
    dry_run: bool = False,
    no_raise: bool = False,
    now: datetime | None = None,
    card_raiser: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    eff_date = date_str or ref_now.astimezone(BKK).strftime("%Y-%m-%d")
    sampled_raw = _read_json(sampled_path, [])
    sampled_ids = {str(x) for x in sampled_raw} if isinstance(sampled_raw, list) else set()
    weights = _read_json(weights_path, {})
    if not isinstance(weights, dict):
        weights = {}

    pool = list(threads) if threads is not None else load_recent_threads(sources=sources, now=ref_now)
    picked = sample_threads(pool, sampled_ids=sampled_ids, slot_weights=weights, max_cases=max_cases)
    if not picked:
        return {"status": "no_new_chats", "date": eff_date, "count": 0, "pngs": [], "card": None}

    day_dir = Path(out_dir) if out_dir is not None else (WORK_AUDIT_DIR / eff_date)
    png_paths: list[Path] = []
    manifest_cases: list[dict[str, Any]] = []
    for idx, case in enumerate(picked, start=1):
        ch_slug = re.sub(r"[^a-z0-9]+", "_", str(case.get("channel") or "ch").lower()).strip("_")
        png = day_dir / f"case-{idx}-{ch_slug}.png"
        if not dry_run:
            render_chat_card_png(case, png)
        png_paths.append(png)
        manifest_cases.append({
            "index": idx,
            "channel": case.get("channel"),
            "thread_id": case.get("thread_id"),
            "slot": case.get("slot"),
            "dedupe_key": case.get("dedupe_key"),
            "updated_at": case.get("updated_at"),
            "png_path": str(png),
            "messages": case.get("messages"),
        })

    card_res: dict[str, Any] | None = None
    if not no_raise:
        raiser = card_raiser or raise_audit_card
        card_res = raiser(manifest_cases, png_paths, date_str=eff_date, dry_run=dry_run)

    if not dry_run:
        new_ids = sorted(sampled_ids | {c["dedupe_key"] for c in manifest_cases if c.get("dedupe_key")})
        _write_json_atomic(sampled_path, new_ids)
        card_id = (card_res or {}).get("card_id")
        if card_id:
            _write_json_atomic(cards_dir / f"{card_id}.json", {"card_id": card_id, "date": eff_date, "cases": manifest_cases})

    return {
        "status": "ok",
        "date": eff_date,
        "count": len(manifest_cases),
        "pngs": [str(p) for p in png_paths],
        "card": card_res,
        "cases": manifest_cases,
    }


def _route_star_feedback(
    stars: int,
    comment: str,
    meta: Mapping[str, Any],
    *,
    gold_bank_path: Path,
    weights_path: Path,
    sender_fn: Callable[[str, str, str, str], bool] | None = None,
) -> str:
    send = sender_fn or (lambda role, subj, body, kind: _default_wake_role(role, subj, body, kind=kind))
    card_id = str(meta.get("card_id") or "")
    cases = list(meta.get("cases") or ())
    channels = sorted({str(c.get("channel") or "unknown") for c in cases}) or ["unknown"]
    slots = sorted({str(c.get("slot") or "") for c in cases if c.get("slot")})
    note_clean = redact_pii(comment)

    if stars == 5:
        for c in cases:
            _append_jsonl(gold_bank_path, {
                "recorded_at": _iso_utc(datetime.now(timezone.utc)),
                "card_id": card_id,
                "channel": c.get("channel"),
                "slot": c.get("slot"),
                "stars": 5,
                "messages": [
                    {"role": m.get("role"), "text": redact_pii(m.get("text"))}
                    for m in (c.get("messages") or ())
                ],
                "voice_note": note_clean,
            })
        return "gold_voice_bank"

    if stars in (3, 4):
        subj = f"LuNar audit {stars}/5 ({','.join(channels)}): soft voice distillation"
        body = (
            f"Card {card_id} rated {stars}/5 across {', '.join(channels)} ({', '.join(slots)}).\n"
            f"Distill into flexible voice principles in COS_Standard_LunarChatClosing (do NOT hardcode verbatim).\n"
            f"CEO voice note: {note_clean or '(none)'}"
        )
        send("coo", subj, body, "report")
        if stars == 3:
            _bump_slot_weights(weights_path, slots, delta=0.25)
        return "soft_voice_distillation"

    # 1-2 stars: immediate blocker wake to coo + cto + replay gate requirement.
    _bump_slot_weights(weights_path, slots, delta=0.5)
    subj = f"URGENT LuNar audit {stars}/5 ({','.join(channels)}): root-cause fix + replay gate"
    body = (
        f"Card {card_id} rated {stars}/5 across {', '.join(channels)} ({', '.join(slots)}).\n"
        "Required: root-cause fix in SKILL.md or Code Gate AND run tools/lunar_replay_ab.py before shipping.\n"
        f"CEO note: {note_clean or '(none)'}"
    )
    send("coo", subj, body, "blocker")
    send("cto", subj, body, "blocker")
    return "blocker_wake_coo_cto"


def _bump_slot_weights(weights_path: Path, slots: Sequence[str], *, delta: float) -> None:
    cur = _read_json(weights_path, {})
    if not isinstance(cur, dict):
        cur = {}
    for s in slots:
        if s in SLOTS:
            cur[s] = round(min(5.0, max(0.5, float(cur.get(s, 1.0)) + delta)), 2)
    _write_json_atomic(weights_path, cur)


def ingest_review(
    *,
    card_id: str,
    stars: int,
    comment: str = "",
    cards_dir: Path = DEFAULT_CARDS_DIR,
    reviews_path: Path = DEFAULT_REVIEWS_JSONL,
    gold_bank_path: Path = DEFAULT_GOLD_BANK_JSONL,
    weights_path: Path = DEFAULT_SLOT_WEIGHTS,
    sender_fn: Callable[[str, str, str, str], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(stars, int) or stars < 1 or stars > 5:
        raise ValueError(f"stars must be integer 1..5 (got {stars!r})")
    existing_ids: set[str] = set()
    if reviews_path.is_file():
        for line in reviews_path.read_text(encoding="utf-8").splitlines():
            try:
                obj = json.loads(line)
                if obj.get("card_id"):
                    existing_ids.add(str(obj["card_id"]))
            except ValueError:
                continue
    if card_id in existing_ids:
        return {"status": "skipped_duplicate", "card_id": card_id}

    meta_path = cards_dir / f"{card_id}.json"
    meta = _read_json(meta_path, {"card_id": card_id, "cases": []})
    if not isinstance(meta, dict):
        meta = {"card_id": card_id, "cases": []}
    action = _route_star_feedback(
        stars,
        comment,
        meta,
        gold_bank_path=gold_bank_path,
        weights_path=weights_path,
        sender_fn=sender_fn,
    )
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    channels = sorted({str(c.get("channel") or "unknown") for c in (meta.get("cases") or ())}) or ["unknown"]
    row = {
        "recorded_at": _iso_utc(ref_now),
        "card_id": card_id,
        "stars": stars,
        "channels": channels,
        "slots": sorted({str(c.get("slot") or "") for c in (meta.get("cases") or ()) if c.get("slot")}),
        "voice_note": redact_pii(comment),
        "action": action,
    }
    _append_jsonl(reviews_path, row)
    return {"status": "ok", **row}


def process_ratings(
    *,
    ratings_path: Path = DEFAULT_RATINGS_JSONL,
    cards_dir: Path = DEFAULT_CARDS_DIR,
    reviews_path: Path = DEFAULT_REVIEWS_JSONL,
    gold_bank_path: Path = DEFAULT_GOLD_BANK_JSONL,
    weights_path: Path = DEFAULT_SLOT_WEIGHTS,
    sender_fn: Callable[[str, str, str, str], bool] | None = None,
) -> dict[str, Any]:
    if not ratings_path.is_file():
        return {"status": "missing_ratings", "processed": 0}
    processed = 0
    skipped = 0
    for line in ratings_path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        cid = str(rec.get("id") or rec.get("card_id") or "").strip()
        stars = rec.get("rating_stars") if rec.get("rating_stars") is not None else rec.get("stars")
        if not cid or not isinstance(stars, int) or not (1 <= stars <= 5):
            continue
        if not (cards_dir / f"{cid}.json").is_file():
            continue
        res = ingest_review(
            card_id=cid,
            stars=stars,
            comment=str(rec.get("note") or rec.get("comment") or ""),
            cards_dir=cards_dir,
            reviews_path=reviews_path,
            gold_bank_path=gold_bank_path,
            weights_path=weights_path,
            sender_fn=sender_fn,
        )
        if res["status"] == "ok":
            processed += 1
        else:
            skipped += 1
    return {"status": "ok", "processed": processed, "skipped": skipped}


def weekly_summary(
    *,
    reviews_path: Path = DEFAULT_REVIEWS_JSONL,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref_now - timedelta(days=7)
    by_ch: dict[str, list[int]] = defaultdict(list)
    overall: list[int] = []
    if reviews_path.is_file():
        for line in reviews_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            ts = _parse_ts(row.get("recorded_at"))
            stars = row.get("stars")
            if ts is None or ts < cutoff or not isinstance(stars, int):
                continue
            overall.append(stars)
            for ch in (row.get("channels") or ["unknown"]):
                by_ch[str(ch)].append(stars)
    per_channel = {
        ch: {
            "count": len(vals),
            "avg_stars": round(sum(vals) / len(vals), 2),
            "low_star_pct": round(sum(1 for v in vals if v <= 2) / len(vals) * 100.0, 2),
            "meets_target": (sum(vals) / len(vals)) >= 4.2,
        }
        for ch, vals in sorted(by_ch.items())
    }
    avg_all = round(sum(overall) / len(overall), 2) if overall else None
    low_all = round(sum(1 for v in overall if v <= 2) / len(overall) * 100.0, 2) if overall else None
    return {
        "generated_at": _iso_utc(ref_now),
        "period_days": 7,
        "count": len(overall),
        "avg_stars": avg_all,
        "low_star_pct": low_all,
        "target_avg_stars": 4.2,
        "channels": per_channel,
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--weekly-summary", action="store_true", help="emit 7d per-channel avg_stars and low_star_pct")
    ap.add_argument("--reviews-path", type=Path, default=DEFAULT_REVIEWS_JSONL)
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="verb")

    p_run = sub.add_parser("run", help="sample 24h chats, render Dark Chat PNGs, raise 1 --quiet /run v2 card")
    p_run.add_argument("--date", default=None)
    p_run.add_argument("--max-cases", type=int, default=5)
    p_run.add_argument("--out-dir", type=Path, default=None)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--no-raise", action="store_true")
    p_run.add_argument("--json", action="store_true")

    p_ing = sub.add_parser("ingest-review", help="ingest CEO 1-5 star rating for a daily audit card")
    p_ing.add_argument("--card-id", required=True)
    p_ing.add_argument("--stars", type=int, required=True)
    p_ing.add_argument("--comment", default="")
    p_ing.add_argument("--json", action="store_true")

    p_pr = sub.add_parser("process-ratings", help="process outcomes-ratings.jsonl for daily audit cards")
    p_pr.add_argument("--ratings-path", type=Path, default=DEFAULT_RATINGS_JSONL)
    p_pr.add_argument("--json", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.weekly_summary:
        print(json.dumps(weekly_summary(reviews_path=args.reviews_path), ensure_ascii=False, indent=2))
        return 0
    if args.verb == "run":
        out = run_daily(date_str=args.date, max_cases=args.max_cases, out_dir=args.out_dir, dry_run=args.dry_run, no_raise=args.no_raise)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.verb == "ingest-review":
        out = ingest_review(card_id=args.card_id, stars=args.stars, comment=args.comment, reviews_path=args.reviews_path)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.verb == "process-ratings":
        out = process_ratings(ratings_path=args.ratings_path, reviews_path=args.reviews_path)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"error": "specify verb (run | ingest-review | process-ratings) or --weekly-summary"}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
