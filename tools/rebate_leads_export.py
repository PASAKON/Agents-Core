#!/usr/bin/env python3
"""Zero-model read-only exporter for `state/cgo/daily/<YYYY-MM-DD>/rebate_leads.json` (#107).

Deterministic SQL/regex aggregation over:
  - TikTok Comments: `state/bl-comment-reply/ledger.sqlite3` (`actions`)
  - TikTok DMs: `/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3` (`conversations`, `messages`, `escalations`)
  - LINE OA @mooniex: `/opt/MoonieXHQ/Work/MoonieXCare/state/care_runtime.db` (`care_queue`, `care_threads`, `care_turns`, `care_escalations`)
  - LINE OA aggregate counts sanity check: `/opt/MoonieXHQ/Work/MoonieXCare/coo-report/line-counts.json`

Safety invariants:
  - STRICTLY read-only SQLite (`?mode=ro`, `uri=True`, `PRAGMA query_only = ON`).
  - ZERO PII in output JSON: aggregate counts, timestamps, status strings, and registered keyword/clip labels ONLY.
    Never emits `user_handle`, `author`, `customer_id`, `display_name`, MT4/MT5 IDs, or raw message text.
  - Fail-loud, never fake zeros: missing/unreadable/locked DB -> `status: "error"` and listed in `data_quality_flags`;
    `last_ts_utc` older than `stale_after_hours` (default 24h) -> `status: "stale"`.
  - Attribution precedence: `exact_unique_clip_keyword` > `fuzzy_unique_clip_keyword` > `generic_intent_keyword`.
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
import sys
from typing import Any, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_KEYWORDS_CONFIG = ROOT / "config" / "tiktok-keywords.yaml"
BKK = timezone(timedelta(hours=7))
SCHEMA_VERSION = "1.0"
UNATTRIBUTED_CLIP_ID = "unattributed_generic"
BROKERS = ("xm", "exness", "unknown")
WINDOWS = ("h24", "h72", "d7")

_ASCII_WORD_RE = re.compile(r"^[a-z0-9_]+$")
_WS_RE = re.compile(r"\s+")


def load_keywords_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path is not None else DEFAULT_KEYWORDS_CONFIG
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"invalid keywords YAML at {cfg_path}")
    return raw


def _resolve_path(root: Path, raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (root / p)


def _norm_text(raw: Any) -> str:
    if raw is None:
        return ""
    return _WS_RE.sub(" ", str(raw).strip().casefold())


def _compact_text(norm: str) -> str:
    return norm.replace(" ", "")


def _kw_matches(norm_text: str, compact_text: str, keyword: str) -> bool:
    kw_norm = _norm_text(keyword)
    if not kw_norm:
        return False
    if _ASCII_WORD_RE.match(kw_norm):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(kw_norm)}(?![a-z0-9])", norm_text))
    if kw_norm in norm_text:
        return True
    kw_compact = _compact_text(kw_norm)
    return bool(kw_compact and kw_compact in compact_text)


def _parse_ts_utc(raw: Any) -> datetime | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        if val > 1e12:
            val /= 1000.0
        try:
            return datetime.fromtimestamp(val, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        return _parse_ts_utc(int(s))
    iso = s.replace("Z", "+00:00")
    if " " in iso and "T" not in iso:
        iso = iso.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(iso)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _iso_th(dt: datetime) -> str:
    return dt.astimezone(BKK).isoformat(timespec="seconds")


def _anchor_utc(date_str: str, *, anchor_hour_th: int = 6, anchor_minute_th: int = 30) -> datetime:
    d = datetime.strptime(date_str, "%Y-%m-%d").date()
    dt_th = datetime(d.year, d.month, d.day, anchor_hour_th, anchor_minute_th, 0, tzinfo=BKK)
    return dt_th.astimezone(timezone.utc)


def _empty_bucket(*, include_handoffs: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "comment_matches": 0,
        "dm_inquiries": 0,
        "line_inquiries": 0,
        "signup_submitted": 0,
        "signup_verified": 0,
    }
    if include_handoffs:
        out["human_handoffs_open"] = 0
    out["broker_split"] = {b: 0 for b in BROKERS}
    return out


def _open_sqlite_ro(path: Path) -> tuple[sqlite3.Connection | None, str | None]:
    if not path.exists():
        return None, "missing_db"
    if not path.is_file():
        return None, "not_a_file"
    last_exc: sqlite3.Error | None = None
    for uri in (f"file:{path}?mode=ro", f"file:{path}?mode=ro&immutable=1"):
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(uri, uri=True, timeout=3.0)
            con.execute("PRAGMA query_only = ON")
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
            con.row_factory = sqlite3.Row
            return con, None
        except sqlite3.OperationalError as exc:
            last_exc = exc
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
            continue
        except sqlite3.Error as exc:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
            return None, f"sqlite_error:{type(exc).__name__}"
    return None, f"sqlite_error:{type(last_exc).__name__ if last_exc else 'OperationalError'}"


def _table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(r[1]) for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _detect_broker(
    text: str,
    explicit_broker: Any,
    broker_keywords: Mapping[str, list[str]],
) -> str:
    eb = _norm_text(explicit_broker)
    if eb in ("xm", "exness"):
        return eb
    norm = _norm_text(text)
    if not norm:
        return "unknown"
    compact = _compact_text(norm)
    for broker_key in ("xm", "exness"):
        for kw in broker_keywords.get(broker_key) or ():
            if _kw_matches(norm, compact, str(kw)):
                return broker_key
    return "unknown"


_ATTR_RANK = {
    "exact_unique_clip_keyword": 3,
    "fuzzy_unique_clip_keyword": 2,
    "generic_intent_keyword": 1,
}


def match_keyword(text: str, cfg: Mapping[str, Any]) -> dict[str, str] | None:
    """Match text against registered keywords with precedence:
    exact_unique_clip_keyword > fuzzy_unique_clip_keyword > generic_intent_keyword.
    """
    norm = _norm_text(text)
    if not norm:
        return None
    compact = _compact_text(norm)

    # 1. Exact unique clip keyword
    for entry in cfg.get("unique_clip_keywords") or ():
        if not isinstance(entry, Mapping):
            continue
        kw = str(entry.get("keyword") or "")
        if kw and _kw_matches(norm, compact, kw):
            return {
                "channel": str(entry.get("channel") or "black_liquidity"),
                "clip_id": str(entry.get("clip_id") or UNATTRIBUTED_CLIP_ID),
                "arm": str(entry.get("arm") or "unknown"),
                "keyword": kw,
                "attribution_type": "exact_unique_clip_keyword",
            }

    # 2. Fuzzy unique clip keyword alias
    for entry in cfg.get("unique_clip_keywords") or ():
        if not isinstance(entry, Mapping):
            continue
        for alias in entry.get("fuzzy_aliases") or ():
            if alias and _kw_matches(norm, compact, str(alias)):
                return {
                    "channel": str(entry.get("channel") or "black_liquidity"),
                    "clip_id": str(entry.get("clip_id") or UNATTRIBUTED_CLIP_ID),
                    "arm": str(entry.get("arm") or "unknown"),
                    "keyword": str(entry.get("keyword") or alias),
                    "attribution_type": "fuzzy_unique_clip_keyword",
                }

    # 3. Generic overlapping intent keyword -> unattributed_generic
    for group in cfg.get("generic_intent_keywords") or ():
        if not isinstance(group, Mapping):
            continue
        for kw in group.get("keywords") or ():
            if kw and _kw_matches(norm, compact, str(kw)):
                return {
                    "channel": str(group.get("channel") or "black_liquidity"),
                    "clip_id": str(group.get("clip_id") or UNATTRIBUTED_CLIP_ID),
                    "arm": str(group.get("arm") or "generic"),
                    "keyword": str(kw),
                    "attribution_type": "generic_intent_keyword",
                }
    return None


def _pick_higher_match(cur: dict[str, str] | None, cand: dict[str, str] | None) -> dict[str, str] | None:
    if cand is None:
        return cur
    if cur is None:
        return cand
    if _ATTR_RANK.get(cand["attribution_type"], 0) > _ATTR_RANK.get(cur["attribution_type"], 0):
        return cand
    return cur


def _windows_for_ts(ts_utc: datetime | None, bounds: Mapping[str, tuple[datetime, datetime]]) -> list[str]:
    if ts_utc is None:
        return []
    return [w for w in WINDOWS if bounds[w][0] <= ts_utc < bounds[w][1]]


def _source_status(last_ts_utc: datetime | None, *, end_utc: datetime, stale_after_h: float, err: str | None) -> dict[str, Any]:
    if err:
        return {"status": "error", "last_ts_utc": None, "note": err}
    if last_ts_utc is None:
        return {"status": "stale", "last_ts_utc": None, "note": "no_timestamps"}
    age_h = (end_utc - last_ts_utc).total_seconds() / 3600.0
    if age_h > stale_after_h:
        return {"status": "stale", "last_ts_utc": _iso_utc(last_ts_utc), "note": f"older_than_{int(stale_after_h)}h"}
    return {"status": "ok", "last_ts_utc": _iso_utc(last_ts_utc)}


def _record_clip_meta(
    clips: dict[tuple[str, str], dict[str, Any]],
    match: Mapping[str, str],
) -> tuple[str, str]:
    key = (match["channel"], match["clip_id"])
    if key not in clips:
        clips[key] = {
            "channel": match["channel"],
            "clip_id": match["clip_id"],
            "arm": match["arm"],
            "keyword": match["keyword"],
            "attribution_type": match["attribution_type"],
            "h24": _empty_bucket(),
            "h72": _empty_bucket(),
            "d7": _empty_bucket(),
        }
    elif _ATTR_RANK.get(match["attribution_type"], 0) > _ATTR_RANK.get(clips[key]["attribution_type"], 0):
        clips[key]["attribution_type"] = match["attribution_type"]
        clips[key]["keyword"] = match["keyword"]
        clips[key]["arm"] = match["arm"]
    return key


def _scan_tiktok_comments(
    db_path: Path,
    cfg: Mapping[str, Any],
    bounds: Mapping[str, tuple[datetime, datetime]],
    end_utc: datetime,
    stale_after_h: float,
    clips: dict[tuple[str, str], dict[str, Any]],
    totals: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    broker_kws = cfg.get("broker_keywords") or {}
    con, err = _open_sqlite_ro(db_path)
    if con is None:
        return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err=err)
    try:
        cols = _table_columns(con, "actions")
        if "id" not in cols:
            return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err="missing_actions_table")
        wanted = (
            "id", "account", "kind", "status", "reason", "author",
            "context", "comment_text", "text", "text_norm", "created_at", "updated_at",
        )
        sel = [c for c in wanted if c in cols]
        rows = con.execute(f"SELECT {', '.join(sel)} FROM actions").fetchall()
    except sqlite3.Error as exc:
        return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err=f"sqlite_error:{type(exc).__name__}")
    finally:
        con.close()

    from tools.bl_dm.offense import classify_offense_interest

    last_ts: datetime | None = None
    seen: set[tuple[str, str, str, str]] = set()
    for r in rows:
        d = dict(r)
        ts_c = _parse_ts_utc(d.get("created_at"))
        ts_u = _parse_ts_utc(d.get("updated_at"))
        row_latest = max((t for t in (ts_c, ts_u) if t is not None), default=None)
        if row_latest is not None and (last_ts is None or row_latest > last_ts):
            last_ts = row_latest

        # Count only real sent replies/DMs (never kind='like', dry_run, skipped, or failed rows).
        status = _norm_text(d.get("status"))
        kind = _norm_text(d.get("kind"))
        if status != "sent" or kind not in ("reply", "dm"):
            continue

        ts_ev = ts_c or ts_u
        wins = _windows_for_ts(ts_ev, bounds)
        if not wins:
            continue

        comment_text = str(d.get("comment_text") or "")
        reason_text = str(d.get("reason") or "")
        reply_text = str(d.get("text") or d.get("text_norm") or "")
        context_text = str(d.get("context") or "")

        # Production `actions` rows store the bot's public reply (no rebate/XM words) in `text`,
        # so search comment_text -> reason -> text -> context, preferring unique clip matches.
        match: dict[str, str] | None = None
        for candidate in (comment_text, reason_text, reply_text, context_text):
            if candidate:
                match = _pick_higher_match(match, match_keyword(candidate, cfg))

        if match is None and kind == "reply":
            cls = classify_offense_interest(comment_text, reply_text=reply_text, reason=reason_text)
            if cls.eligible:
                ctx_match = match_keyword(context_text, cfg) if context_text else None
                if ctx_match is not None:
                    match = ctx_match
                else:
                    match = {
                        "channel": "black_liquidity",
                        "clip_id": UNATTRIBUTED_CLIP_ID,
                        "arm": "generic",
                        "keyword": cls.matched_term or f"{cls.intent or 'rebate'}_reply",
                        "attribution_type": "generic_intent_keyword",
                    }

        if match is None:
            continue
        account = str(d.get("account") or match["channel"] or "black_liquidity").strip().lstrip("@")
        match = dict(match, channel=account or match["channel"])
        author_key = str(d.get("author") or f"row:{d.get('id')}")
        broker = _detect_broker(" ".join((comment_text, reason_text, reply_text, context_text)), None, broker_kws)
        ck = _record_clip_meta(clips, match)

        for w in wins:
            dedup_key = (w, account, author_key, match["clip_id"])
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            totals[w]["comment_matches"] += 1
            totals[w]["broker_split"][broker] += 1
            clips[ck][w]["comment_matches"] += 1
            clips[ck][w]["broker_split"][broker] += 1

    return _source_status(last_ts, end_utc=end_utc, stale_after_h=stale_after_h, err=None)


def _scan_tiktok_dms(
    db_path: Path,
    cfg: Mapping[str, Any],
    bounds: Mapping[str, tuple[datetime, datetime]],
    end_utc: datetime,
    stale_after_h: float,
    clips: dict[tuple[str, str], dict[str, Any]],
    totals: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    broker_kws = cfg.get("broker_keywords") or {}
    con, err = _open_sqlite_ro(db_path)
    if con is None:
        return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err=err)
    try:
        conv_cols = _table_columns(con, "conversations")
        msg_cols = _table_columns(con, "messages")
        if "id" not in conv_cols:
            return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err="missing_conversations_table")
        csel = [c for c in ("id", "intent", "broker", "stage", "needs_human", "last_user_msg_at", "created_at", "updated_at") if c in conv_cols]
        conv_rows = [dict(r) for r in con.execute(f"SELECT {', '.join(csel)} FROM conversations").fetchall()]
        msg_rows: list[dict[str, Any]] = []
        if "conversation_id" in msg_cols:
            msel = [c for c in ("conversation_id", "direction", "intent", "text", "ts", "status") if c in msg_cols]
            msg_rows = [dict(r) for r in con.execute(f"SELECT {', '.join(msel)} FROM messages").fetchall()]
    except sqlite3.Error as exc:
        return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err=f"sqlite_error:{type(exc).__name__}")
    finally:
        con.close()

    last_ts: datetime | None = None
    open_handoffs = 0
    conv_by_id: dict[Any, dict[str, Any]] = {}
    for c in conv_rows:
        cid = c["id"]
        conv_by_id[cid] = c
        if int(c.get("needs_human") or 0) == 1:
            open_handoffs += 1
        for k in ("last_user_msg_at", "updated_at", "created_at"):
            t = _parse_ts_utc(c.get(k))
            if t is not None and (last_ts is None or t > last_ts):
                last_ts = t

    for w in WINDOWS:
        totals[w]["human_handoffs_open"] += open_handoffs

    msgs_by_conv: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for m in msg_rows:
        t = _parse_ts_utc(m.get("ts"))
        if t is not None and (last_ts is None or t > last_ts):
            last_ts = t
        direction = _norm_text(m.get("direction"))
        status = _norm_text(m.get("status"))
        if direction == "in" and status != "dry_run":
            msgs_by_conv[m.get("conversation_id")].append(m)

    seen: set[tuple[str, str, str]] = set()
    for cid, c in conv_by_id.items():
        in_msgs = msgs_by_conv.get(cid) or []
        best_match: dict[str, str] | None = None
        texts: list[str] = []
        msg_ts_list: list[datetime] = []
        for m in in_msgs:
            txt = str(m.get("text") or "")
            if txt:
                texts.append(txt)
                best_match = _pick_higher_match(best_match, match_keyword(txt, cfg))
            mt = _parse_ts_utc(m.get("ts"))
            if mt is not None:
                msg_ts_list.append(mt)

        fallback_ts = _parse_ts_utc(c.get("last_user_msg_at")) or _parse_ts_utc(c.get("created_at"))
        all_ts = msg_ts_list if msg_ts_list else ([fallback_ts] if fallback_ts is not None else [])
        if not all_ts:
            continue

        if best_match is None:
            intent = _norm_text(c.get("intent"))
            if intent == "rebate" or any(_norm_text(m.get("intent")) == "rebate" for m in in_msgs):
                best_match = {
                    "channel": "black_liquidity",
                    "clip_id": UNATTRIBUTED_CLIP_ID,
                    "arm": "generic",
                    "keyword": "rebate",
                    "attribution_type": "generic_intent_keyword",
                }
        if best_match is None:
            best_match = {
                "channel": "black_liquidity",
                "clip_id": UNATTRIBUTED_CLIP_ID,
                "arm": "generic",
                "keyword": "unmatched_dm",
                "attribution_type": "generic_intent_keyword",
            }

        broker = _detect_broker(" ".join(texts), c.get("broker"), broker_kws)
        ck = _record_clip_meta(clips, best_match)

        for w in WINDOWS:
            if not any(bounds[w][0] <= t < bounds[w][1] for t in all_ts):
                continue
            dedup_key = (w, str(cid), best_match["clip_id"])
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            totals[w]["dm_inquiries"] += 1
            totals[w]["broker_split"][broker] += 1
            clips[ck][w]["dm_inquiries"] += 1
            clips[ck][w]["broker_split"][broker] += 1

    return _source_status(last_ts, end_utc=end_utc, stale_after_h=stale_after_h, err=None)


def _read_line_counts_sanity(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, Mapping):
        return None
    accts = raw.get("accounts")
    mooniex = accts.get("mooniex") if isinstance(accts, Mapping) else None
    if not isinstance(mooniex, Mapping):
        return None
    handoffs = mooniex.get("open_handoffs")
    customers = mooniex.get("customers") if isinstance(mooniex.get("customers"), Mapping) else {}
    return {
        "generated": raw.get("generated"),
        "days_covered": raw.get("days_covered"),
        "customers_wrote_in": customers.get("wrote_in"),
        "customers_sent_to": customers.get("sent_to"),
        "open_handoffs_count": len(handoffs) if isinstance(handoffs, list) else None,
    }


def _scan_line_care(
    db_path: Path,
    line_counts_path: Path,
    cfg: Mapping[str, Any],
    bounds: Mapping[str, tuple[datetime, datetime]],
    end_utc: datetime,
    stale_after_h: float,
    clips: dict[tuple[str, str], dict[str, Any]],
    totals: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    broker_kws = cfg.get("broker_keywords") or {}
    sanity = _read_line_counts_sanity(line_counts_path)
    con, err = _open_sqlite_ro(db_path)
    if con is None:
        st = _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err=err)
        if sanity is not None:
            st["counts_sanity"] = sanity
        return st
    try:
        q_cols = _table_columns(con, "care_queue")
        th_cols = _table_columns(con, "care_threads")
        esc_cols = _table_columns(con, "care_escalations")
        q_rows: list[dict[str, Any]] = []
        if {"customer_id", "received_at"}.issubset(q_cols):
            qsel = [c for c in ("customer_id", "text", "received_at", "round_id") if c in q_cols]
            q_rows = [dict(r) for r in con.execute(f"SELECT {', '.join(qsel)} FROM care_queue").fetchall()]
        else:
            return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err="missing_care_queue_table")

        th_rows: list[dict[str, Any]] = []
        if "last_received" in th_cols:
            th_rows = [dict(r) for r in con.execute("SELECT last_received FROM care_threads").fetchall()]

        open_esc = 0
        if {"customer_id", "state"}.issubset(esc_cols):
            row = con.execute("SELECT COUNT(DISTINCT customer_id) FROM care_escalations WHERE LOWER(state) = 'pending'").fetchone()
            open_esc = int(row[0] or 0) if row else 0
    except sqlite3.Error as exc:
        return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err=f"sqlite_error:{type(exc).__name__}")
    finally:
        con.close()

    for w in WINDOWS:
        totals[w]["human_handoffs_open"] += open_esc

    last_ts: datetime | None = None
    for tr in th_rows:
        t = _parse_ts_utc(tr.get("last_received"))
        if t is not None and (last_ts is None or t > last_ts):
            last_ts = t

    by_customer_window: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for qr in q_rows:
        t = _parse_ts_utc(qr.get("received_at"))
        if t is not None and (last_ts is None or t > last_ts):
            last_ts = t
        cid = str(qr.get("customer_id") or "")
        if not cid:
            continue
        for w in _windows_for_ts(t, bounds):
            by_customer_window[(w, cid)].append(qr)

    for (w, _cid), msgs in by_customer_window.items():
        best_match: dict[str, str] | None = None
        texts: list[str] = []
        for m in msgs:
            txt = str(m.get("text") or "")
            if txt:
                texts.append(txt)
                best_match = _pick_higher_match(best_match, match_keyword(txt, cfg))
        if best_match is None:
            best_match = {
                "channel": "line_mooniex",
                "clip_id": UNATTRIBUTED_CLIP_ID,
                "arm": "generic",
                "keyword": "unmatched_line",
                "attribution_type": "generic_intent_keyword",
            }
        broker = _detect_broker(" ".join(texts), None, broker_kws)
        ck = _record_clip_meta(clips, best_match)
        totals[w]["line_inquiries"] += 1
        totals[w]["broker_split"][broker] += 1
        clips[ck][w]["line_inquiries"] += 1
        clips[ck][w]["broker_split"][broker] += 1

    st = _source_status(last_ts, end_utc=end_utc, stale_after_h=stale_after_h, err=None)
    if sanity is not None:
        st["counts_sanity"] = sanity
    return st


def build_rebate_leads(
    *,
    date_str: str,
    cfg: Mapping[str, Any] | None = None,
    keywords_config: Path | None = None,
    root: Path = ROOT,
    comments_db: Path | None = None,
    dm_db: Path | None = None,
    care_db: Path | None = None,
    line_counts_json: Path | None = None,
) -> dict[str, Any]:
    eff_cfg = dict(cfg) if cfg is not None else load_keywords_config(keywords_config)
    settings = eff_cfg.get("settings") or {}
    src_cfg = eff_cfg.get("sources") or {}

    anchor_h = int(settings.get("anchor_hour_th", 6))
    anchor_m = int(settings.get("anchor_minute_th", 30))
    stale_h = float(settings.get("stale_after_hours", 24))

    end_utc = _anchor_utc(date_str, anchor_hour_th=anchor_h, anchor_minute_th=anchor_m)
    bounds = {
        "h24": (end_utc - timedelta(hours=24), end_utc),
        "h72": (end_utc - timedelta(hours=72), end_utc),
        "d7": (end_utc - timedelta(days=7), end_utc),
    }

    p_comments = comments_db or _resolve_path(root, str(src_cfg.get("comments_db") or "state/bl-comment-reply/ledger.sqlite3"))
    p_dm = dm_db or _resolve_path(root, str(src_cfg.get("dm_db") or "/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3"))
    p_care = care_db or _resolve_path(root, str(src_cfg.get("care_db") or "/opt/MoonieXHQ/Work/MoonieXCare/state/care_runtime.db"))
    p_line_counts = line_counts_json or _resolve_path(
        root, str(src_cfg.get("line_counts_json") or "/opt/MoonieXHQ/Work/MoonieXCare/coo-report/line-counts.json")
    )

    totals = {w: _empty_bucket(include_handoffs=True) for w in WINDOWS}
    clips: dict[tuple[str, str], dict[str, Any]] = {}

    sources = {
        "tiktok_comments": _scan_tiktok_comments(p_comments, eff_cfg, bounds, end_utc, stale_h, clips, totals),
        "tiktok_dm": _scan_tiktok_dms(p_dm, eff_cfg, bounds, end_utc, stale_h, clips, totals),
        "line_mooniex": _scan_line_care(p_care, p_line_counts, eff_cfg, bounds, end_utc, stale_h, clips, totals),
        "mypasakon_dm": {"status": "not_wired", "note": "no ledger yet"},
        "partner_verify": {"status": "manual_or_not_wired", "note": "XM/Exness API match pending"},
    }

    # Compute unattributed_generic share over d7 inquiries/comments
    d7_total = totals["d7"]["comment_matches"] + totals["d7"]["dm_inquiries"] + totals["d7"]["line_inquiries"]
    d7_generic = sum(
        c["d7"]["comment_matches"] + c["d7"]["dm_inquiries"] + c["d7"]["line_inquiries"]
        for c in clips.values()
        if c["clip_id"] == UNATTRIBUTED_CLIP_ID
    )
    generic_share = round((d7_generic / d7_total) * 100.0, 1) if d7_total > 0 else 0.0

    flags: list[str] = [f"unattributed_generic_share_pct:{generic_share}"]
    missing_sources = [k for k, v in sources.items() if v.get("status") in ("error", "not_wired", "manual_or_not_wired")]
    if missing_sources:
        flags.append(f"missing_sources_list:{','.join(missing_sources)}")
    stale_sources = [k for k, v in sources.items() if v.get("status") == "stale"]
    if stale_sources:
        flags.append(f"stale_source_gt_24h:{','.join(stale_sources)}")

    by_channel_clip = sorted(
        clips.values(),
        key=lambda c: (c["channel"], 1 if c["clip_id"] == UNATTRIBUTED_CLIP_ID else 0, c["clip_id"]),
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_th": _iso_th(end_utc),
        "generated_at_utc": _iso_utc(end_utc),
        "windows_th": {
            "h24_start": _iso_th(bounds["h24"][0]),
            "h72_start": _iso_th(bounds["h72"][0]),
            "d7_start": _iso_th(bounds["d7"][0]),
            "end": _iso_th(end_utc),
        },
        "sources": sources,
        "totals": totals,
        "by_channel_clip": by_channel_clip,
        "data_quality_flags": flags,
    }


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(data), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def export_rebate_leads(
    *,
    date_str: str,
    out_path: Path | None = None,
    cfg: Mapping[str, Any] | None = None,
    keywords_config: Path | None = None,
    root: Path = ROOT,
    comments_db: Path | None = None,
    dm_db: Path | None = None,
    care_db: Path | None = None,
    line_counts_json: Path | None = None,
) -> tuple[dict[str, Any], Path]:
    payload = build_rebate_leads(
        date_str=date_str,
        cfg=cfg,
        keywords_config=keywords_config,
        root=root,
        comments_db=comments_db,
        dm_db=dm_db,
        care_db=care_db,
        line_counts_json=line_counts_json,
    )
    target = out_path or (root / "state" / "cgo" / "daily" / date_str / "rebate_leads.json")
    _write_json_atomic(target, payload)
    return payload, target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-model read-only rebate_leads.json exporter (#107)")
    ap.add_argument("--date", default=None, help="Bangkok date YYYY-MM-DD (default: today BKK)")
    ap.add_argument("--config", type=Path, default=DEFAULT_KEYWORDS_CONFIG, help="path to config/tiktok-keywords.yaml")
    ap.add_argument("--out", type=Path, default=None, help="output JSON path (default: state/cgo/daily/<date>/rebate_leads.json)")
    ap.add_argument("--dry-run", action="store_true", help="print JSON without writing")
    args = ap.parse_args(argv)
    eff_date = args.date or datetime.now(BKK).strftime("%Y-%m-%d")
    if args.dry_run:
        payload = build_rebate_leads(date_str=eff_date, keywords_config=args.config)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    payload, target = export_rebate_leads(date_str=eff_date, out_path=args.out, keywords_config=args.config)
    print(f"Wrote {target} (flags={payload['data_quality_flags']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
