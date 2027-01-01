"""D008 Executive Assistant to the CEO (EA) Mode B helpers.

Provides:
- Strictly closed-schema, read-only Console SQLite reader + sanitizer for EA_RUNCARD_BOARD.md
  (zero command, script, customer fields, QR, payout, output, or approval token/link).
- Fail-closed validation, 7-day idempotency dedupe, hourly rate limits (6/hr total, 2/hr per lane),
  EA-note delivery envelope, and 0600 O_NOFOLLOW JSONL audit logger for audited Mode B direct
  EA -> C-level coordination notes.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any, Callable

ALLOWED_D008_LANES: dict[str, str] = {
    "cto": "cto",
    "cmo": "cmo",
    "cgo": "cgo",
    "cfo": "cfo",
    "cawo": "cawo",
    "coo": "coo",
    "cos": "coo",
}
ALLOWED_D008_INTENTS = frozenset({"status_check", "followup", "brief_draft", "coordination", "info"})
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{4,80}$")

IDEMPOTENCY_WINDOW_S = 7 * 86400
RATE_WINDOW_S = 3600
RATE_MAX_TOTAL_PER_HOUR = 6
RATE_MAX_PER_LANE_PER_HOUR = 2

EA_BOARD_MAX_CHARS = 4500
EA_BOARD_TTL_MINUTES = 15
EA_BOARD_PENDING_LIMIT = 15
EA_BOARD_RECENT_LIMIT = 10
_BKK_TZ = timezone(timedelta(hours=7))

DEFAULT_CONSOLE_DB_PATH = Path(
    os.environ.get("ADVISOR_CONSOLE_DB_PATH", "/opt/MoonieXHQ/Projects/MoonieX/Console/data/console.db")
)

# Closed allowlist of columns read from Console SQLite (NEVER command/script/fields/output/answer_text/why).
_RUN_ASKS_SAFE_COLS = (
    "id",
    "host",
    "requester_json",
    "requester_session",
    "template",
    "what",
    "risk",
    "status",
    "created_at",
    "expires_at",
)
_RUN_QUESTIONS_SAFE_COLS = (
    "id",
    "requester_json",
    "requester_session",
    "template",
    "what",
    "question",
    "status",
    "created_at",
    "expires_at",
)


def _lane_from_requester(requester_json: Any, requester_session: Any) -> str:
    if isinstance(requester_json, str) and requester_json.strip():
        try:
            obj = json.loads(requester_json)
            if isinstance(obj, dict):
                for key in ("lane", "role"):
                    val = str(obj.get(key) or "").strip().lower()
                    if val:
                        return re.sub(r"[^a-z0-9_.-]", "", val)[:24] or "-"
        except ValueError:
            pass
    sess = str(requester_session or "").strip().lower()
    if sess:
        prefix = sess.split("-", 1)[0]
        cleaned = re.sub(r"[^a-z0-9_.-]", "", prefix)[:24]
        if cleaned:
            return cleaned
    return "-"


def _clean_cell(value: Any, sanitizer: Callable[[str], str], limit: int = 80) -> str:
    raw = str(value or "")
    san = sanitizer(raw)
    one_line = " ".join(san.replace("|", "/").replace("`", "'").split())
    return one_line[:limit] if one_line else "-"


def read_console_runcard_rows(db_path: Path = DEFAULT_CONSOLE_DB_PATH) -> list[dict[str, Any]]:
    """Read strictly closed-schema RunCard metadata from Console SQLite in read-only mode."""
    path = Path(db_path)
    if not path.exists() or path.is_symlink():
        return []
    try:
        st = os.lstat(path)
    except OSError:
        return []
    if not stat.S_ISREG(st.st_mode):
        return []

    rows: list[dict[str, Any]] = []
    uri = f"file:{path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        for table, kind, allowed_cols in (
            ("run_asks", "command", _RUN_ASKS_SAFE_COLS),
            ("run_questions", "question", _RUN_QUESTIONS_SAFE_COLS),
        ):
            info = conn.execute(f"PRAGMA table_info({table})").fetchall()
            if not info:
                continue
            existing = {str(r["name"]) for r in info}
            cols = [c for c in allowed_cols if c in existing]
            if "id" not in cols or "status" not in cols:
                continue
            order_col = "created_at" if "created_at" in cols else "id"
            sql = f"SELECT {', '.join(cols)} FROM {table} ORDER BY {order_col} DESC LIMIT 100"
            for rec in conn.execute(sql).fetchall():
                d = {c: rec[c] for c in cols}
                status = str(d.get("status") or "-").strip().lower()
                raw_title = d.get("what") or (d.get("question") if kind == "question" else "") or "-"
                rows.append({
                    "card_id": str(d.get("id") or "-"),
                    "kind": kind,
                    "template": str(d.get("template") or "-") if d.get("template") else "-",
                    "title_raw": str(raw_title),
                    "status": status,
                    "lane": _lane_from_requester(d.get("requester_json"), d.get("requester_session")),
                    "host": str(d.get("host") or "-") if kind == "command" else "-",
                    "risk": str(d.get("risk") or "-") if kind == "command" else "-",
                    "created_at": str(d.get("created_at") or "-"),
                    "expires_at": str(d.get("expires_at") or "-"),
                    "needs_ceo_tap": "yes" if status == "pending" else "no",
                })
    finally:
        conn.close()
    return rows


def _fmt_card_line(card: dict[str, Any], sanitizer: Callable[[str], str]) -> str:
    card_id = _clean_cell(card.get("card_id"), sanitizer, 36)
    kind = _clean_cell(card.get("kind"), sanitizer, 12)
    template = _clean_cell(card.get("template") or "-", sanitizer, 24)
    title = _clean_cell(card.get("title_sanitized") or card.get("title_raw") or "-", sanitizer, 80)
    status = _clean_cell(card.get("status"), sanitizer, 20)
    lane = _clean_cell(card.get("lane") or card.get("role") or "-", sanitizer, 20)
    host = _clean_cell(card.get("host") or "-", sanitizer, 16)
    risk = _clean_cell(card.get("risk") or "-", sanitizer, 12)
    created = _clean_cell(card.get("created_at") or "-", sanitizer, 25)
    expires = _clean_cell(card.get("expires_at") or "-", sanitizer, 25)
    needs_tap = "yes" if str(card.get("status") or "").strip().lower() == "pending" else "no"
    return (
        f"- {card_id} | {kind} | tpl={template} | {status} | tap={needs_tap} | "
        f"lane={lane} | host={host} | risk={risk} | created={created} | exp={expires} | {title}"
    )


def build_ea_runcard_board(
    cards: list[dict[str, Any]],
    *,
    sanitizer: Callable[[str], str],
    now_dt: datetime | None = None,
) -> str:
    """Build sanitized, closed-schema EA_RUNCARD_BOARD.md (<= 4500 chars, zero approval rights)."""
    now_utc = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    updated_utc = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    updated_th = now_utc.astimezone(_BKK_TZ).strftime("%Y-%m-%d %H:%M ICT")

    pending = [c for c in cards if str(c.get("status") or "").strip().lower() == "pending"]
    recent = [c for c in cards if str(c.get("status") or "").strip().lower() != "pending"]
    pending.sort(key=lambda c: str(c.get("created_at") or ""), reverse=True)
    recent.sort(key=lambda c: str(c.get("created_at") or ""), reverse=True)
    pending = pending[:EA_BOARD_PENDING_LIMIT]
    recent = recent[:EA_BOARD_RECENT_LIMIT]

    frontmatter = "\n".join([
        "---",
        'board_version: "1.0"',
        'owner: "EA"',
        'title: "Executive Assistant to the CEO (EA)"',
        'authority: "read_only_no_approval_rights"',
        f'updated_at_th: "{updated_th}"',
        f'updated_at_utc: "{updated_utc}"',
        f"ttl_fresh_minutes: {EA_BOARD_TTL_MINUTES}",
        "zero_command_zero_pii_zero_qr: true",
        "---",
    ])
    header = (
        "# EA RunCard Board\n\n"
        f"Updated `{updated_th}` (TTL {EA_BOARD_TTL_MINUTES}m). "
        "Read-only closed schema (`card_id`, `kind`, `template`, `title_sanitized`, `status`, "
        "`lane`, `host`, `risk`, `created_at`, `expires_at`, `needs_ceo_tap`). "
        "Zero command, script, PII, QR, payout, output, or approval link/token."
    )
    pending_lines = [_fmt_card_line(c, sanitizer) for c in pending] or ["- none"]
    recent_lines = [_fmt_card_line(c, sanitizer) for c in recent] or ["- none"]

    body = (
        f"{header}\n\n"
        f"## Pending CEO Tap ({len(pending)})\n" + "\n".join(pending_lines) + "\n\n"
        f"## Recent Completed / Answered ({len(recent)})\n" + "\n".join(recent_lines)
    )
    doc = f"{frontmatter}\n\n{body}\n"
    if len(doc) > EA_BOARD_MAX_CHARS:
        kept: list[str] = []
        total = 0
        for line in doc.splitlines(keepends=True):
            if total + len(line) > EA_BOARD_MAX_CHARS - 20:
                break
            kept.append(line)
            total += len(line)
        doc = "".join(kept).rstrip() + "\n[truncated]\n"
    return doc


def prune_d008_state(
    state: dict[str, Any],
    ts_now: float,
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """Prune 7-day idempotency ledger and 1-hour rate-limit history in place."""
    idem_cutoff = ts_now - IDEMPOTENCY_WINDOW_S
    raw_idem = state.get("d008_idempotency")
    idem: dict[str, float] = {}
    if isinstance(raw_idem, dict):
        for k, v in raw_idem.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) >= idem_cutoff:
                idem[str(k)] = float(v)
    state["d008_idempotency"] = idem

    rate_cutoff = ts_now - RATE_WINDOW_S
    raw_rate = state.get("d008_rate_history")
    rate_hist: list[dict[str, Any]] = []
    if isinstance(raw_rate, list):
        for item in raw_rate:
            if not isinstance(item, dict):
                continue
            ts_val = item.get("ts")
            lane_val = str(item.get("lane") or "").strip().lower()
            if (
                isinstance(ts_val, (int, float))
                and not isinstance(ts_val, bool)
                and float(ts_val) >= rate_cutoff
                and lane_val
            ):
                rate_hist.append({"ts": float(ts_val), "lane": lane_val})
    state["d008_rate_history"] = rate_hist
    return idem, rate_hist


def validate_d008_request(
    frontmatter: dict[str, Any],
    *,
    idempotency: dict[str, float],
    rate_history: list[dict[str, Any]],
) -> dict[str, Any]:
    """Fail-closed validator for D008 Mode B inbound docs carrying target_lane."""
    raw_lane = str(frontmatter.get("target_lane") or "").strip().lower()
    canon_lane = ALLOWED_D008_LANES.get(raw_lane)
    if not canon_lane:
        return {
            "ok": False,
            "outcome": "refused_invalid_lane",
            "target_lane": raw_lane[:32],
            "reason": f"target_lane {raw_lane!r} is not an authorized D008 lane",
        }

    idem_key = str(frontmatter.get("idempotency_key") or "").strip()
    if not IDEMPOTENCY_KEY_RE.fullmatch(idem_key):
        return {
            "ok": False,
            "outcome": "refused_invalid_idempotency_key",
            "target_lane": canon_lane,
            "idempotency_key": idem_key[:80],
            "reason": "idempotency_key missing or does not match ^[A-Za-z0-9_.:-]{4,80}$",
        }

    intent = str(frontmatter.get("intent") or "coordination").strip().lower()
    if intent not in ALLOWED_D008_INTENTS:
        return {
            "ok": False,
            "outcome": "refused_invalid_intent",
            "target_lane": canon_lane,
            "idempotency_key": idem_key,
            "intent": intent[:32],
            "reason": f"intent {intent!r} is not in {sorted(ALLOWED_D008_INTENTS)}",
        }

    if idem_key in idempotency:
        return {
            "ok": False,
            "outcome": "deduped_idempotency_key",
            "target_lane": canon_lane,
            "idempotency_key": idem_key,
            "intent": intent,
            "reason": f"idempotency_key {idem_key!r} already processed within 7d",
        }

    total_last_hour = len(rate_history)
    lane_last_hour = sum(1 for item in rate_history if item.get("lane") == canon_lane)
    if total_last_hour >= RATE_MAX_TOTAL_PER_HOUR or lane_last_hour >= RATE_MAX_PER_LANE_PER_HOUR:
        return {
            "ok": False,
            "outcome": "rate_limited",
            "target_lane": canon_lane,
            "idempotency_key": idem_key,
            "intent": intent,
            "reason": (
                f"rate limit reached (total={total_last_hour}/{RATE_MAX_TOTAL_PER_HOUR}, "
                f"{canon_lane}={lane_last_hour}/{RATE_MAX_PER_LANE_PER_HOUR} per hour)"
            ),
        }

    return {
        "ok": True,
        "ui_lane": raw_lane,
        "canon_lane": canon_lane,
        "idempotency_key": idem_key,
        "intent": intent,
    }


def build_d008_delivery_body(
    *,
    fid: str,
    name: str,
    ui_lane: str,
    canon_lane: str,
    idempotency_key: str,
    intent: str,
    local_path: Path,
    text: str,
    escape_text_fn: Callable[[str], str],
    escape_attr_fn: Callable[[str], str],
    preview_chars: int = 3000,
) -> str:
    esc_fid = escape_attr_fn(fid)
    esc_name = escape_attr_fn(name)
    esc_lane = escape_attr_fn(canon_lane)
    esc_idem = escape_attr_fn(idempotency_key)
    esc_text = escape_text_fn(text[:preview_chars])
    return (
        f"[EA note · Executive Assistant to the CEO (Dot) · lane={ui_lane} · "
        f"idempotency={idempotency_key} · intent={intent} · CC: COS]\n"
        "Advisory coordination note only (D008 Mode B) — zero command, spend, secret, or RunCard approval authority.\n"
        f"Local file: {local_path}\n"
        f'<external-advisor-data source="ea_dot" id="{esc_fid}" name="{esc_name}" '
        f'target_lane="{esc_lane}" idempotency_key="{esc_idem}">\n'
        f"{esc_text}\n"
        "</external-advisor-data>"
    )


def append_d008_audit(log_path: Path, record: dict[str, Any]) -> None:
    """Append one 0600 O_NOFOLLOW JSONL audit row (zero PII / doc body)."""
    if log_path.parent.is_symlink():
        raise RuntimeError(f"refusing symlink audit dir: {log_path.parent}")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.is_symlink():
        raise RuntimeError(f"refusing symlink audit log: {log_path}")
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(log_path), flags, 0o600)
    line = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"audit log is not a regular file: {log_path}")
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        os.write(fd, line)
    finally:
        os.close(fd)
