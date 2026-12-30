#!/usr/bin/env python3
"""Daily zero-model /run friction & own-scope lane autonomy audit (#159 §2A).

Scans the last 24h and rolling 7d of:
  1. Console Run Inbox SQLite (`run_asks`, `run_questions`, read-only URI `mode=ro`).
  2. Hub `letters` table (`lib.db.get_conn(readonly=True)`, or `--no-db` in offline tests)
     for routine own-scope plumbing handoffs sent by `coo`/`cmo`/`cgo`/`cfo` -> `cto`.

Emits `state/cto/friction-audit-latest.json` with secret redaction, computes
`ceo_noise_ratio` and `cross_lane_plumbing_handoffs`, and with `--wake-on-findings`
sends ONE system letter + wakes the active CTO session ONLY when >= 1 friction
candidate exists (deduped for 24h against `state/cto/friction-audit-last-woke.json`).
On 0 candidates, stays 100% silent (IRON §64).

Usage:
    python -m tools.runcard_friction_audit [--wake-on-findings] [--weekly-summary] [--json]
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.roles import c_level_roles  # noqa: E402

DEFAULT_CONSOLE_DB = Path(os.environ.get("CONSOLE_DB_PATH") or "/opt/MoonieXHQ/Projects/MoonieX/Console/data/console.db")
DEFAULT_OUT_PATH = ROOT / "state" / "cto" / "friction-audit-latest.json"
DEFAULT_DEDUPE_PATH = ROOT / "state" / "cto" / "friction-audit-last-woke.json"
DEDUPE_WINDOW_S = 24 * 3600
NON_CTO_LANES = tuple(r for r in c_level_roles() if r != "cto")

_REDACT_RE = re.compile(
    r"(?:sk-[A-Za-z0-9._-]{8,}|ghp_[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{8,}|AKIA[0-9A-Z]{12,}"
    r"|Bearer\s+[A-Za-z0-9._+/=-]{8,}"
    r"|postgresql://[^\s'\"]+"
    r"|(?:password|secret|token|api[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9._+/=-]{6,}['\"]?)",
    re.IGNORECASE,
)

# Card patterns (command/script cards only) for non-ACL own-lane plumbing.
_ACL_CMD_RE = re.compile(r"^\s*(?:sudo\s+)?(?:setfacl|chmod|chown|chgrp)\b", re.IGNORECASE | re.MULTILINE)
_ACL_WHY_RE = re.compile(r"permission\s+denied|\beacces\b|ไม่มีสิทธิ์อ่าน|เปิดสิทธิ์อ่าน", re.IGNORECASE)
_CTO_DEPLOY_ROLLOUT_RE = re.compile(r"\bgh\s+pr\s+merge\b|\bsha256sum\s+-c\b", re.IGNORECASE)

_CARD_PLUMBING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("browser_relaunch", re.compile(r"relay-home|\b9281\b|\b9282\b|\b9292\b|relaunch.*browser|browser.*(?:home|stopped|down)", re.IGNORECASE)),
    ("g2_queue", re.compile(r"\bg2_queue\b", re.IGNORECASE)),
    ("lead_magnet", re.compile(r"\blead[_ -]?magnet(?:_bind)?\b|ebook\s+keyword|ชีททอง", re.IGNORECASE)),
    ("owner_lane", re.compile(r"\bowner_lane\b|awaiting_api_key", re.IGNORECASE)),
)

_LETTER_COLS: tuple[str, ...] = (
    "id",
    "from_role",
    "from_session",
    "to_role",
    "to_session",
    "body",
    "created_at",
)

# Mailbox patterns for cross-lane routine plumbing handoffs into CTO.
_LETTER_PLUMBING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("g2_queue", re.compile(r"\bg2_queue\b", re.IGNORECASE)),
    ("acl_perms", re.compile(r"\b(?:setfacl|chmod|chown)\b|permission\s+denied", re.IGNORECASE)),
    ("lead_magnet", re.compile(r"lead[_ -]?magnet|ebook\s+keyword", re.IGNORECASE)),
    ("browser_relaunch", re.compile(r"relay-home|\b9282\b|\b9292\b", re.IGNORECASE)),
    ("owner_lane", re.compile(r"\bowner_lane\b", re.IGNORECASE)),
)


def redact_text(text: Any, limit: int = 160) -> str:
    """Collapse whitespace, redact secret-like tokens, and cap length."""
    cleaned = _REDACT_RE.sub("[REDACTED]", str(text or ""))
    collapsed = " ".join(cleaned.splitlines()).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3] + "..."


def _parse_ts(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _extract_requester_role(requester_json: Any) -> str:
    if isinstance(requester_json, Mapping):
        return str(requester_json.get("role") or "unknown").strip().lower() or "unknown"
    raw = str(requester_json or "").strip()
    if not raw:
        return "unknown"
    try:
        obj = json.loads(raw)
        if isinstance(obj, Mapping):
            return str(obj.get("role") or "unknown").strip().lower() or "unknown"
    except ValueError:
        pass
    return raw.lower()[:32]


def _command_prefix(command: Any) -> str:
    s = redact_text(command, limit=200)
    if not s:
        return ""
    toks = s.split()
    kept: list[str] = []
    for tok in toks:
        kept.append(tok)
        if len(kept) >= 2:
            break
    return " ".join(kept)[:64].lower()


def _normalize_why(why: Any) -> str:
    text = redact_text(why, limit=120).lower()
    return re.sub(r"\s+", " ", text)[:80]


def _match_categories(text: str, patterns: Sequence[tuple[str, re.Pattern[str]]]) -> list[str]:
    return [cat for cat, rx in patterns if rx.search(text)]


def _is_command_card(card: Mapping[str, Any], tmpl: str) -> bool:
    return str(card.get("source_table") or "").strip().lower() == "run_asks" or tmpl.startswith("run_ask:")


def _match_card_categories(command: str, why: str) -> list[str]:
    cats: list[str] = []
    if _ACL_CMD_RE.search(command) or _ACL_WHY_RE.search(why):
        cats.append("acl_perms")
    cats.extend(_match_categories(f"{command} {why}", _CARD_PLUMBING_PATTERNS))
    return cats


def _unpack_letter_row(row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    try:
        return {col: row[col] for col in _LETTER_COLS}
    except (TypeError, KeyError, IndexError):
        return dict(zip(_LETTER_COLS, tuple(row)))


def _open_sqlite_ro(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def load_console_cards(
    console_db: Path,
    *,
    since_iso: str,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Read `run_asks` and `run_questions` from Console SQLite in strict read-only mode."""
    if not console_db.is_file():
        return [], [{"source": "console_db", "reason": f"missing:{console_db}"}]
    cards: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []
    try:
        conn = _open_sqlite_ro(console_db)
    except (sqlite3.Error, OSError) as exc:
        return [], [{"source": "console_db", "reason": f"open_failed:{type(exc).__name__}"}]
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "run_asks" in tables:
            for row in conn.execute(
                "SELECT id, requester_json, kind, command, why, status, created_at "
                "FROM run_asks WHERE created_at >= ?",
                (since_iso,),
            ).fetchall():
                cards.append({
                    "id": str(row["id"] or ""),
                    "source_table": "run_asks",
                    "requester_role": _extract_requester_role(row["requester_json"]),
                    "template": f"run_ask:{str(row['kind'] or 'cmd').strip().lower()}",
                    "command": str(row["command"] or ""),
                    "why": str(row["why"] or ""),
                    "status": str(row["status"] or ""),
                    "created_at": str(row["created_at"] or ""),
                })
        else:
            missing.append({"source": "run_asks", "reason": "table_missing"})

        if "run_questions" in tables:
            for row in conn.execute(
                "SELECT id, requester_json, question, why, status, created_at "
                "FROM run_questions WHERE created_at >= ?",
                (since_iso,),
            ).fetchall():
                cards.append({
                    "id": str(row["id"] or ""),
                    "source_table": "run_questions",
                    "requester_role": _extract_requester_role(row["requester_json"]),
                    "template": "run_question",
                    "command": "",
                    "why": str(row["why"] or row["question"] or ""),
                    "question": str(row["question"] or ""),
                    "status": str(row["status"] or ""),
                    "created_at": str(row["created_at"] or ""),
                })
        else:
            missing.append({"source": "run_questions", "reason": "table_missing"})
    except sqlite3.Error as exc:
        missing.append({"source": "console_db", "reason": f"query_failed:{type(exc).__name__}"})
    finally:
        conn.close()
    return cards, missing


def load_hub_letters(*, since_iso: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Read `coo`/`cmo`/`cgo`/`cfo` -> `cto` letters from the org hub DB (read-only)."""
    try:
        from lib import db as hub_db
    except Exception as exc:  # noqa: BLE001
        return [], [{"source": "hub_letters", "reason": f"import_failed:{type(exc).__name__}"}]
    rows: list[dict[str, Any]] = []
    try:
        with hub_db.get_conn(readonly=True) as conn:
            placeholders = ",".join("?" for _ in NON_CTO_LANES)
            cols_sql = ", ".join(_LETTER_COLS)
            cur = conn.execute(
                f"SELECT {cols_sql} "
                "FROM letters "
                f"WHERE to_role = 'cto' AND from_role IN ({placeholders}) "
                "AND created_at >= ? "
                "ORDER BY created_at DESC",
                (*NON_CTO_LANES, since_iso),
            )
            for r in cur.fetchall():
                rows.append(_unpack_letter_row(r))
    except Exception as exc:  # noqa: BLE001 -- hub down must surface in missing_sources
        return [], [{"source": "hub_letters", "reason": f"query_failed:{type(exc).__name__}"}]
    return rows, []


def _candidate_fingerprint(candidates: Sequence[Mapping[str, Any]]) -> str:
    keys = sorted(str(c.get("signature") or "") for c in candidates)
    digest = hashlib.sha256(json.dumps(keys, ensure_ascii=False).encode("utf-8")).hexdigest()
    return digest[:16]


def run_audit(
    *,
    console_db: Path = DEFAULT_CONSOLE_DB,
    out_path: Path | None = DEFAULT_OUT_PATH,
    no_db: bool = False,
    card_rows: Iterable[Mapping[str, Any]] | None = None,
    letter_rows: Iterable[Mapping[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute the 24h + 7d friction report without any LLM call."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_7d = ref_now - timedelta(days=7)
    cutoff_24h = ref_now - timedelta(hours=24)
    since_7d_iso = _iso_utc(cutoff_7d)
    # Console uses ISO UTC strings; also allow space-separated timestamps when comparing parsed dates.
    missing_sources: list[dict[str, str]] = []

    if card_rows is not None:
        cards = [dict(r) for r in card_rows]
    else:
        cards, m_cards = load_console_cards(console_db, since_iso=since_7d_iso)
        missing_sources.extend(m_cards)

    if letter_rows is not None:
        letters = [dict(r) for r in letter_rows]
    elif no_db:
        letters = []
    else:
        letters, m_letters = load_hub_letters(since_iso=since_7d_iso)
        missing_sources.extend(m_letters)

    total_cards_7d = 0
    total_cards_24h = 0
    routine_cards_7d = 0
    routine_cards_24h = 0
    card_groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    for card in cards:
        ts = _parse_ts(card.get("created_at"))
        if ts is None or ts < cutoff_7d or ts > ref_now + timedelta(minutes=5):
            continue
        in_24h = ts >= cutoff_24h
        total_cards_7d += 1
        if in_24h:
            total_cards_24h += 1

        role = str(card.get("requester_role") or "unknown").strip().lower() or "unknown"
        tmpl = str(card.get("template") or "unknown").strip().lower() or "unknown"
        cmd_text = str(card.get("command") or "")
        why_text = str(card.get("why") or card.get("question") or "")
        why_norm = _normalize_why(why_text)
        cmd_pref = _command_prefix(cmd_text)
        is_cmd = _is_command_card(card, tmpl)
        is_cto_deploy = is_cmd and role == "cto" and bool(
            _CTO_DEPLOY_ROLLOUT_RE.search(f"{cmd_text}\n{why_text}")
        )
        cats = _match_card_categories(cmd_text, why_text) if (is_cmd and not is_cto_deploy) else []
        is_plumbing = bool(cats)
        if is_plumbing:
            routine_cards_7d += 1
            if in_24h:
                routine_cards_24h += 1

        key = (role, tmpl, why_norm, cmd_pref)
        grp = card_groups.get(key)
        if grp is None:
            grp = {
                "requester_role": role,
                "template": tmpl,
                "is_command_card": is_cmd,
                "why_reason": why_norm,
                "command_prefix": cmd_pref,
                "categories": set(),
                "count_7d": 0,
                "count_24h": 0,
                "sample_ids": [],
            }
            card_groups[key] = grp
        grp["is_command_card"] = grp["is_command_card"] or is_cmd
        grp["count_7d"] += 1
        if in_24h:
            grp["count_24h"] += 1
        grp["categories"].update(cats)
        cid = str(card.get("id") or "").strip()
        if cid and len(grp["sample_ids"]) < 5 and cid not in grp["sample_ids"]:
            grp["sample_ids"].append(cid)

    candidates: list[dict[str, Any]] = []
    for key, grp in sorted(card_groups.items()):
        cats_sorted = sorted(grp["categories"])
        flagged_repeat = grp["is_command_card"] and grp["count_7d"] >= 2
        flagged_plumbing = bool(cats_sorted) and grp["count_7d"] >= 1
        if not (flagged_repeat or flagged_plumbing):
            continue
        sig = f"card:{'|'.join(key)}"
        candidates.append({
            "kind": "run_card_friction",
            "signature": sig,
            "requester_role": grp["requester_role"],
            "template": grp["template"],
            "why_reason": grp["why_reason"],
            "command_prefix": grp["command_prefix"],
            "categories": cats_sorted,
            "reason": "repeated_7d" if flagged_repeat and not flagged_plumbing else (
                "repeated_and_plumbing" if flagged_repeat else "own_lane_plumbing"
            ),
            "count_7d": grp["count_7d"],
            "count_24h": grp["count_24h"],
            "sample_ids": grp["sample_ids"],
        })

    handoffs_7d = 0
    handoffs_24h = 0
    letter_groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"count_7d": 0, "count_24h": 0, "sample_ids": [], "sample_snippets": []}
    )
    for row in letters:
        from_role = str(row.get("from_role") or "").strip().lower()
        to_role = str(row.get("to_role") or "").strip().lower()
        if to_role != "cto" or from_role not in NON_CTO_LANES:
            continue
        ts = _parse_ts(row.get("created_at"))
        if ts is None or ts < cutoff_7d or ts > ref_now + timedelta(minutes=5):
            continue
        body = str(row.get("body") or "")
        cats = _match_categories(body, _LETTER_PLUMBING_PATTERNS)
        if not cats:
            continue
        in_24h = ts >= cutoff_24h
        handoffs_7d += 1
        if in_24h:
            handoffs_24h += 1
        lid = str(row.get("id") or "")
        snippet = redact_text(body, limit=120)
        for cat in cats:
            g = letter_groups[(from_role, cat)]
            g["count_7d"] += 1
            if in_24h:
                g["count_24h"] += 1
            if lid and len(g["sample_ids"]) < 5 and lid not in g["sample_ids"]:
                g["sample_ids"].append(lid)
            if snippet and len(g["sample_snippets"]) < 2 and snippet not in g["sample_snippets"]:
                g["sample_snippets"].append(snippet)

    for (from_role, cat), g in sorted(letter_groups.items()):
        candidates.append({
            "kind": "cross_lane_plumbing_handoff",
            "signature": f"letter:{from_role}|{cat}",
            "from_role": from_role,
            "to_role": "cto",
            "category": cat,
            "count_7d": g["count_7d"],
            "count_24h": g["count_24h"],
            "sample_ids": g["sample_ids"],
            "sample_snippets": g["sample_snippets"],
        })

    ceo_noise_ratio = round(routine_cards_7d / max(1, total_cards_7d), 4)
    ceo_noise_ratio_24h = round(routine_cards_24h / max(1, total_cards_24h), 4)
    report: dict[str, Any] = {
        "schema_version": "runcard-friction-audit.v1",
        "generated_at": _iso_utc(ref_now),
        "window_24h_since": _iso_utc(cutoff_24h),
        "window_7d_since": since_7d_iso,
        "total_cards_24h": total_cards_24h,
        "total_cards_7d": total_cards_7d,
        "routine_plumbing_cards_24h": routine_cards_24h,
        "routine_plumbing_cards_7d": routine_cards_7d,
        "ceo_noise_ratio": ceo_noise_ratio,
        "ceo_noise_ratio_24h": ceo_noise_ratio_24h,
        "cross_lane_plumbing_handoffs": handoffs_7d,
        "cross_lane_plumbing_handoffs_24h": handoffs_24h,
        "candidates": candidates,
        "candidates_count": len(candidates),
        "fingerprint": _candidate_fingerprint(candidates),
        "missing_sources": missing_sources,
    }
    if out_path is not None:
        _write_json_atomic(out_path, report)
    return report


def weekly_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Compact summary object for Monday 07:35 TH tool_value rollup."""
    return {
        "generated_at": report.get("generated_at"),
        "period_days": 7,
        "ceo_noise_ratio": report.get("ceo_noise_ratio", 0.0),
        "routine_plumbing_cards_7d": report.get("routine_plumbing_cards_7d", 0),
        "total_cards_7d": report.get("total_cards_7d", 0),
        "cross_lane_plumbing_handoffs": report.get("cross_lane_plumbing_handoffs", 0),
        "candidates_count": report.get("candidates_count", 0),
        "missing_sources": report.get("missing_sources") or [],
    }


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(data), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o640)
    except OSError:
        pass
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def _default_wake_cto(subject: str, body: str) -> bool:
    from lib import mailbox, roles
    from tools import agent_transport, mail_wake

    sid = roles.current_lane_clevel("cto")
    if not sid:
        return False
    mailbox.send("cto", sid, body, "system", "runcard-friction-audit", kind="report", subject=subject)
    woke = agent_transport.paseo_wake("cto", sid, "FRICTION-AUDIT", "runcard_friction_audit")
    if woke is None:
        try:
            mail_wake.wake(f"cto-{sid}", "FRICTION-AUDIT")
        except Exception:
            pass
    return True


def maybe_wake_on_findings(
    report: Mapping[str, Any],
    *,
    dedupe_path: Path = DEFAULT_DEDUPE_PATH,
    sender_fn: Callable[[str, str], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Wake CTO ONLY when >= 1 friction candidate exists and not already sent in last 24h."""
    candidates = list(report.get("candidates") or ())
    if not candidates:
        return {"woken": False, "action": "silent_no_findings"}

    active_24h = [c for c in candidates if int(c.get("count_24h") or 0) >= 1]
    if not active_24h:
        return {"woken": False, "action": "silent_no_24h_findings"}

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    fp = _candidate_fingerprint(active_24h)
    last = _read_json(dedupe_path) or {}
    last_fp = str(last.get("fingerprint") or "")
    last_ts = _parse_ts(last.get("woke_at"))
    if last_fp == fp and last_ts is not None and (ref_now - last_ts).total_seconds() < DEDUPE_WINDOW_S:
        return {"woken": False, "action": "skipped_dedupe", "fingerprint": fp}

    older_7d = [c for c in candidates if int(c.get("count_24h") or 0) < 1]
    ordered = active_24h + older_7d

    subject = (
        f"Friction audit: {len(active_24h)} active 24h ({len(candidates)} in 7d) "
        f"(noise {report.get('ceo_noise_ratio_24h', report.get('ceo_noise_ratio', 0.0)):.0%}, "
        f"handoffs {report.get('cross_lane_plumbing_handoffs_24h', 0)})"
    )
    lines = [
        f"Zero-model /run friction audit ({report.get('generated_at')}) found "
        f"{len(active_24h)} active 24h candidate(s) ({len(candidates)} total in 7d):",
        f"- CEO noise ratio (24h): {report.get('routine_plumbing_cards_24h', 0)}/{max(1, int(report.get('total_cards_24h', 0)))} ({report.get('ceo_noise_ratio_24h', 0.0):.2%})",
        f"- CEO noise ratio (7d): {report.get('routine_plumbing_cards_7d', 0)}/{max(1, int(report.get('total_cards_7d', 0)))} ({report.get('ceo_noise_ratio', 0.0):.2%})",
        f"- Cross-lane plumbing handoffs: {report.get('cross_lane_plumbing_handoffs_24h', 0)} (24h) / {report.get('cross_lane_plumbing_handoffs', 0)} (7d)",
    ]
    for c in ordered[:10]:
        if c.get("kind") == "run_card_friction":
            lines.append(
                f"  * card {c.get('requester_role')} {c.get('template')} "
                f"x{c.get('count_7d')} (24h={c.get('count_24h')}) [{','.join(c.get('categories') or [])}] "
                f"why={c.get('why_reason')!r}"
            )
        else:
            lines.append(
                f"  * letter {c.get('from_role')}->cto {c.get('category')} "
                f"x{c.get('count_7d')} (24h={c.get('count_24h')})"
            )
    if len(ordered) > 10:
        lines.append(f"  * ... and {len(ordered) - 10} more in state/cto/friction-audit-latest.json")
    body = "\n".join(lines)

    ok = bool(sender_fn(subject, body)) if sender_fn is not None else _default_wake_cto(subject, body)
    if not ok:
        return {"woken": False, "action": "cto_unavailable", "fingerprint": fp}
    _write_json_atomic(
        dedupe_path,
        {
            "fingerprint": fp,
            "woke_at": _iso_utc(ref_now),
            "active_24h_count": len(active_24h),
            "candidates_count": len(candidates),
        },
    )
    return {"woken": True, "action": "woke_cto", "fingerprint": fp}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--console-db", type=Path, default=DEFAULT_CONSOLE_DB, help="path to Console SQLite DB (read-only)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH, help="output JSON path")
    ap.add_argument("--dedupe-state", type=Path, default=DEFAULT_DEDUPE_PATH, help="24h wake dedupe JSON path")
    ap.add_argument("--no-db", action="store_true", help="skip hub Postgres letters query")
    ap.add_argument("--wake-on-findings", action="store_true", help="send 1 system letter + wake CTO only when >= 1 finding")
    ap.add_argument("--weekly-summary", action="store_true", help="print compact 7d summary for Monday tool_value rollup")
    ap.add_argument("--json", action="store_true", help="print JSON output")
    ap.add_argument("--now", default=None, help="optional ISO UTC timestamp override")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ref_now = _parse_ts(args.now) if args.now else None
    report = run_audit(
        console_db=args.console_db,
        out_path=args.out,
        no_db=bool(args.no_db),
        now=ref_now,
    )
    if args.wake_on_findings:
        wake_res = maybe_wake_on_findings(report, dedupe_path=args.dedupe_state, now=ref_now)
        report["wake"] = wake_res
    if args.weekly_summary:
        print(json.dumps(weekly_summary(report), ensure_ascii=False, indent=2))
    elif args.json or not args.wake_on_findings:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
