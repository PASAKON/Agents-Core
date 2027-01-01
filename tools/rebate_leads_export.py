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

from lib import dm_test_account as dta  # noqa: E402

DEFAULT_KEYWORDS_CONFIG = ROOT / "config" / "tiktok-keywords.yaml"
BKK = timezone(timedelta(hours=7))
SCHEMA_VERSION = "1.1"
UNATTRIBUTED_CLIP_ID = "unattributed_generic"
BROKERS = ("xm", "exness", "unknown")
WINDOWS = ("h24", "h72", "d7", "d30")
_BAD_SOURCE_STATUSES = ("error", "stale", "not_wired", "manual_or_not_wired")
_ITEM_ID_RE = re.compile(r"^\d{10,25}$")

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
        "signup_verified": None,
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
    "exact_unique_clip_keyword": 4,
    "fuzzy_unique_clip_keyword": 3,
    "comment_context_exact": 2,
    "generic_intent_keyword": 1,
}
_TIKTOK_VID_RE = re.compile(r"^\d{18,20}$")


def match_keyword(text: str, cfg: Mapping[str, Any]) -> dict[str, Any] | None:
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
            vid = str(entry["video_id"]).strip() if entry.get("video_id") else None
            return {
                "channel": str(entry.get("channel") or "black_liquidity"),
                "clip_id": str(entry.get("clip_id") or UNATTRIBUTED_CLIP_ID),
                "video_id": vid,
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
                vid = str(entry["video_id"]).strip() if entry.get("video_id") else None
                return {
                    "channel": str(entry.get("channel") or "black_liquidity"),
                    "clip_id": str(entry.get("clip_id") or UNATTRIBUTED_CLIP_ID),
                    "video_id": vid,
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
                    "video_id": None,
                    "arm": str(group.get("arm") or "generic"),
                    "keyword": str(kw),
                    "attribution_type": "generic_intent_keyword",
                }
    return None


def _pick_higher_match(cur: dict[str, Any] | None, cand: dict[str, Any] | None) -> dict[str, Any] | None:
    if cand is None:
        return cur
    if cur is None:
        return cand
    if _ATTR_RANK.get(str(cand["attribution_type"]), 0) > _ATTR_RANK.get(str(cur["attribution_type"]), 0):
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
    match: Mapping[str, Any],
) -> tuple[str, str]:
    key = (str(match["channel"]), str(match["clip_id"]))
    vid = str(match["video_id"]).strip() if match.get("video_id") else None
    if key not in clips:
        clips[key] = {
            "channel": key[0],
            "clip_id": key[1],
            "video_id": vid,
            "arm": str(match["arm"]),
            "keyword": str(match["keyword"]),
            "attribution_type": str(match["attribution_type"]),
            "h24": _empty_bucket(),
            "h72": _empty_bucket(),
            "d7": _empty_bucket(),
            "d30": _empty_bucket(),
        }
    else:
        if _ATTR_RANK.get(str(match["attribution_type"]), 0) > _ATTR_RANK.get(clips[key]["attribution_type"], 0):
            clips[key]["attribution_type"] = str(match["attribution_type"])
            clips[key]["keyword"] = str(match["keyword"])
            clips[key]["arm"] = str(match["arm"])
        if vid and not clips[key].get("video_id"):
            clips[key]["video_id"] = vid
    return key


def _scan_tiktok_comments(
    db_path: Path,
    cfg: Mapping[str, Any],
    bounds: Mapping[str, tuple[datetime, datetime]],
    end_utc: datetime,
    stale_after_h: float,
    clips: dict[tuple[str, str], dict[str, Any]],
    totals: dict[str, dict[str, Any]],
    *,
    default_channel: str = "black_liquidity",
    excluded_viewer: str | None = None,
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
            "id", "account", "subject", "kind", "status", "reason", "author",
            "context", "comment_text", "text", "text_norm", "created_at", "updated_at",
        )
        sel = [c for c in wanted if c in cols]
        rows = con.execute(f"SELECT {', '.join(sel)} FROM actions").fetchall()
        watermark_ids: set[str] = set()
        wm_cols = _table_columns(con, "clip_watermarks")
        if "item_id" in wm_cols:
            for wr in con.execute("SELECT item_id FROM clip_watermarks").fetchall():
                item = str(wr[0] or "").strip()
                if _ITEM_ID_RE.match(item):
                    watermark_ids.add(item)
    except sqlite3.Error as exc:
        return _source_status(None, end_utc=end_utc, stale_after_h=stale_after_h, err=f"sqlite_error:{type(exc).__name__}")
    finally:
        con.close()

    from tools.bl_dm.offense import classify_offense_interest

    last_ts: datetime | None = None
    for r in rows:
        ts_c = _parse_ts_utc(r["created_at"] if "created_at" in r.keys() else None)
        ts_u = _parse_ts_utc(r["updated_at"] if "updated_at" in r.keys() else None)
        row_latest = max((t for t in (ts_c, ts_u) if t is not None), default=None)
        if row_latest is not None and (last_ts is None or row_latest > last_ts):
            last_ts = row_latest

    status_obj = _source_status(last_ts, end_utc=end_utc, stale_after_h=stale_after_h, err=None)
    if status_obj["status"] != "ok":
        return status_obj

    seen: set[tuple[str, str, str, str]] = set()
    for r in rows:
        d = dict(r)
        ts_c = _parse_ts_utc(d.get("created_at"))
        ts_u = _parse_ts_utc(d.get("updated_at"))

        # Count only real sent replies/DMs (never kind='like', dry_run, skipped, or failed rows).
        status = _norm_text(d.get("status"))
        kind = _norm_text(d.get("kind"))
        if status != "sent" or kind not in ("reply", "dm"):
            continue

        ts_ev = ts_c or ts_u
        if dta.is_excluded_test_account(d.get("author"), ts_ev, excluded_handle=excluded_viewer):
            continue
        wins = _windows_for_ts(ts_ev, bounds)
        if not wins:
            continue

        comment_text = str(d.get("comment_text") or "")
        reason_text = str(d.get("reason") or "")
        reply_text = str(d.get("text") or d.get("text_norm") or "")
        context_text = str(d.get("context") or "")

        # Production `actions` rows store the bot's public reply (no rebate/XM words) in `text`,
        # so search comment_text -> reason -> text -> context, preferring unique clip matches.
        match: dict[str, Any] | None = None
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
                        "channel": default_channel,
                        "clip_id": UNATTRIBUTED_CLIP_ID,
                        "video_id": None,
                        "arm": "generic",
                        "keyword": cls.matched_term or f"{cls.intent or 'rebate'}_reply",
                        "attribution_type": "generic_intent_keyword",
                    }

        if match is None:
            continue
        account = str(d.get("account") or default_channel or match["channel"]).strip().lstrip("@")
        vid = match.get("video_id")
        clip_id = str(match["clip_id"])
        attr_type = str(match["attribution_type"])
        if not vid:
            ctx_clean = context_text.strip()
            if _TIKTOK_VID_RE.fullmatch(ctx_clean):
                vid = ctx_clean
                if clip_id == UNATTRIBUTED_CLIP_ID:
                    clip_id = f"vid:{vid}"
                    attr_type = "comment_context_exact"
        if not vid and clip_id != UNATTRIBUTED_CLIP_ID:
            subj = str(d.get("subject") or "").strip()
            if subj in watermark_ids:
                vid = subj
        match = dict(match, channel=account or default_channel, clip_id=clip_id, video_id=vid, attribution_type=attr_type)
        author_key = str(d.get("author") or f"row:{d.get('id')}")
        broker = _detect_broker(" ".join((comment_text, reason_text, reply_text, context_text)), None, broker_kws)
        ck = _record_clip_meta(clips, match)

        for w in wins:
            dedup_key = (w, account, author_key, str(match["clip_id"]))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            totals[w]["comment_matches"] += 1
            totals[w]["broker_split"][broker] += 1
            clips[ck][w]["comment_matches"] += 1
            clips[ck][w]["broker_split"][broker] += 1

    return status_obj


def _scan_tiktok_dms(
    db_path: Path,
    cfg: Mapping[str, Any],
    bounds: Mapping[str, tuple[datetime, datetime]],
    end_utc: datetime,
    stale_after_h: float,
    clips: dict[tuple[str, str], dict[str, Any]],
    totals: dict[str, dict[str, Any]],
    *,
    default_channel: str = "black_liquidity",
    excluded_viewer: str | None = None,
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
        csel = [
            c for c in ("id", "user_handle", "intent", "broker", "stage", "needs_human", "last_user_msg_at", "created_at", "updated_at")
            if c in conv_cols
        ]
        conv_rows = [dict(r) for r in con.execute(f"SELECT {', '.join(csel)} FROM conversations").fetchall()]
        msg_rows: list[dict[str, Any]] = []
        if "conversation_id" in msg_cols:
            msel = [c for c in ("conversation_id", "user_handle", "direction", "intent", "text", "ts", "status") if c in msg_cols]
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
        conv_latest_ts: datetime | None = None
        for k in ("last_user_msg_at", "updated_at", "created_at"):
            t = _parse_ts_utc(c.get(k))
            if t is not None and (last_ts is None or t > last_ts):
                last_ts = t
            if t is not None and (conv_latest_ts is None or t > conv_latest_ts):
                conv_latest_ts = t
        if int(c.get("needs_human") or 0) == 1:
            if not dta.is_excluded_test_account(c.get("user_handle"), conv_latest_ts, excluded_handle=excluded_viewer):
                open_handoffs += 1
    for m in msg_rows:
        t = _parse_ts_utc(m.get("ts"))
        if t is not None and (last_ts is None or t > last_ts):
            last_ts = t

    status_obj = _source_status(last_ts, end_utc=end_utc, stale_after_h=stale_after_h, err=None)
    status_obj["open_handoffs"] = open_handoffs
    if status_obj["status"] != "ok":
        return status_obj

    for w in WINDOWS:
        totals[w]["human_handoffs_open"] += open_handoffs

    msgs_by_conv: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    excluded_msg_convs: set[Any] = set()
    for m in msg_rows:
        direction = _norm_text(m.get("direction"))
        status = _norm_text(m.get("status"))
        if direction == "in" and status != "dry_run":
            cid_m = m.get("conversation_id")
            conv_handle = (conv_by_id.get(cid_m) or {}).get("user_handle")
            eff_handle = m.get("user_handle") or conv_handle
            if dta.is_excluded_test_account(eff_handle, m.get("ts"), excluded_handle=excluded_viewer):
                excluded_msg_convs.add(cid_m)
                continue
            msgs_by_conv[cid_m].append(m)

    seen: set[tuple[str, str, str]] = set()
    for cid, c in conv_by_id.items():
        in_msgs = msgs_by_conv.get(cid) or []
        best_match: dict[str, Any] | None = None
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

        if not msg_ts_list:
            if cid in excluded_msg_convs:
                continue
            fallback_ts = _parse_ts_utc(c.get("last_user_msg_at")) or _parse_ts_utc(c.get("created_at"))
            if dta.is_excluded_test_account(c.get("user_handle"), fallback_ts, excluded_handle=excluded_viewer):
                continue
            all_ts = [fallback_ts] if fallback_ts is not None else []
        else:
            all_ts = msg_ts_list
        if not all_ts:
            continue

        if best_match is None:
            intent = _norm_text(c.get("intent"))
            if intent == "rebate" or any(_norm_text(m.get("intent")) == "rebate" for m in in_msgs):
                best_match = {
                    "channel": default_channel,
                    "clip_id": UNATTRIBUTED_CLIP_ID,
                    "video_id": None,
                    "arm": "generic",
                    "keyword": "rebate",
                    "attribution_type": "generic_intent_keyword",
                }
        if best_match is None:
            best_match = {
                "channel": default_channel,
                "clip_id": UNATTRIBUTED_CLIP_ID,
                "video_id": None,
                "arm": "generic",
                "keyword": "unmatched_dm",
                "attribution_type": "generic_intent_keyword",
            }
        else:
            best_match = dict(best_match, channel=default_channel)

        broker = _detect_broker(" ".join(texts), c.get("broker"), broker_kws)
        ck = _record_clip_meta(clips, best_match)

        for w in WINDOWS:
            if not any(bounds[w][0] <= t < bounds[w][1] for t in all_ts):
                continue
            dedup_key = (w, str(cid), str(best_match["clip_id"]))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            totals[w]["dm_inquiries"] += 1
            totals[w]["broker_split"][broker] += 1
            clips[ck][w]["dm_inquiries"] += 1
            clips[ck][w]["broker_split"][broker] += 1

    return status_obj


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

    last_ts: datetime | None = None
    for tr in th_rows:
        t = _parse_ts_utc(tr.get("last_received"))
        if t is not None and (last_ts is None or t > last_ts):
            last_ts = t
    for qr in q_rows:
        t = _parse_ts_utc(qr.get("received_at"))
        if t is not None and (last_ts is None or t > last_ts):
            last_ts = t

    gen_ts = _parse_ts_utc(sanity.get("generated")) if sanity is not None else None
    if gen_ts is not None:
        gen_age_h = (end_utc - gen_ts).total_seconds() / 3600.0
        if gen_age_h <= stale_after_h:
            st = {"status": "ok", "last_ts_utc": _iso_utc(last_ts)}
        else:
            st = {
                "status": "stale",
                "last_ts_utc": _iso_utc(last_ts),
                "note": f"collector_older_than_{int(stale_after_h)}h",
            }
    else:
        st = _source_status(last_ts, end_utc=end_utc, stale_after_h=stale_after_h, err=None)
    st["open_handoffs"] = open_esc
    if sanity is not None:
        st["counts_sanity"] = sanity
    if st["status"] != "ok":
        return st

    for w in WINDOWS:
        totals[w]["human_handoffs_open"] += open_esc

    by_customer_window: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for qr in q_rows:
        t = _parse_ts_utc(qr.get("received_at"))
        cid = str(qr.get("customer_id") or "")
        if not cid:
            continue
        for w in _windows_for_ts(t, bounds):
            by_customer_window[(w, cid)].append(qr)

    for (w, _cid), msgs in by_customer_window.items():
        best_match: dict[str, Any] | None = None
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
                "video_id": None,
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
    channel: str | None = None,
    mpk_comments_db: Path | None = None,
    mpk_dm_db: Path | None = None,
    viewer_config: Path | None = None,
) -> dict[str, Any]:
    excluded_viewer, viewer_warn = dta.load_excluded_test_viewer(viewer_config, warn=True)
    eff_cfg = dict(cfg) if cfg is not None else load_keywords_config(keywords_config)
    settings = eff_cfg.get("settings") or {}
    src_cfg = eff_cfg.get("sources") or {}
    channels_cfg = eff_cfg.get("channels") or {}
    sel_channel = str(channel or "").strip().lower() or None

    anchor_h = int(settings.get("anchor_hour_th", 6))
    anchor_m = int(settings.get("anchor_minute_th", 30))
    stale_h = float(settings.get("stale_after_hours", 24))

    end_utc = _anchor_utc(date_str, anchor_hour_th=anchor_h, anchor_minute_th=anchor_m)
    bounds = {
        "h24": (end_utc - timedelta(hours=24), end_utc),
        "h72": (end_utc - timedelta(hours=72), end_utc),
        "d7": (end_utc - timedelta(days=7), end_utc),
        "d30": (end_utc - timedelta(days=30), end_utc),
    }

    bl_cfg = channels_cfg.get("black_liquidity") if isinstance(channels_cfg, Mapping) else {}
    bl_cfg = bl_cfg if isinstance(bl_cfg, Mapping) else {}
    mpk_cfg = channels_cfg.get("mypasakon") if isinstance(channels_cfg, Mapping) else {}
    mpk_cfg = mpk_cfg if isinstance(mpk_cfg, Mapping) else {}

    p_comments = comments_db or _resolve_path(
        root, str(bl_cfg.get("comments_db") or src_cfg.get("comments_db") or "state/bl-comment-reply/ledger.sqlite3")
    )
    p_dm = dm_db or _resolve_path(
        root, str(bl_cfg.get("dm_db") or src_cfg.get("dm_db") or "/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3")
    )
    p_care = care_db or _resolve_path(
        root, str(bl_cfg.get("care_db") or src_cfg.get("care_db") or "/opt/MoonieXHQ/Work/MoonieXCare/state/care_runtime.db")
    )
    p_line_counts = line_counts_json or _resolve_path(
        root, str(src_cfg.get("line_counts_json") or "/opt/MoonieXHQ/Work/MoonieXCare/coo-report/line-counts.json")
    )

    p_mpk_comments = mpk_comments_db or (
        _resolve_path(root, str(mpk_cfg["comments_db"])) if mpk_cfg.get("comments_db") else None
    )
    p_mpk_dm = mpk_dm_db or (
        _resolve_path(root, str(mpk_cfg["dm_db"])) if mpk_cfg.get("dm_db") else None
    )

    totals = {w: _empty_bucket(include_handoffs=True) for w in WINDOWS}
    clips: dict[tuple[str, str], dict[str, Any]] = {}
    by_channel: dict[str, dict[str, Any]] = {}

    if sel_channel == "mypasakon":
        mpk_c_path = comments_db or p_mpk_comments or _resolve_path(root, "state/mpk-comment-reply/ledger.sqlite3")
        mpk_d_path = dm_db or p_mpk_dm or _resolve_path(root, "/opt/MoonieXHQ/Work/mpk-dm/state/mpk_dm.sqlite3")
        mpk_c_st = _scan_tiktok_comments(
            mpk_c_path, eff_cfg, bounds, end_utc, stale_h, clips, totals,
            default_channel="mypasakon", excluded_viewer=excluded_viewer,
        )
        mpk_d_st = _scan_tiktok_dms(
            mpk_d_path, eff_cfg, bounds, end_utc, stale_h, clips, totals,
            default_channel="mypasakon", excluded_viewer=excluded_viewer,
        )
        line_st = _scan_line_care(p_care, p_line_counts, eff_cfg, bounds, end_utc, stale_h, clips, totals)
        sources: dict[str, Any] = {
            "tiktok_comments": mpk_c_st,
            "tiktok_dm": mpk_d_st,
            "line_mooniex": line_st,
            "mypasakon_dm": mpk_d_st,
            "partner_verify": {"status": "manual_or_not_wired", "note": "XM/Exness API match pending"},
        }
        by_channel["mypasakon"] = {
            "sources": {"tiktok_comments": mpk_c_st, "tiktok_dm": mpk_d_st},
        }
    else:
        bl_c_st = _scan_tiktok_comments(
            p_comments, eff_cfg, bounds, end_utc, stale_h, clips, totals,
            default_channel="black_liquidity", excluded_viewer=excluded_viewer,
        )
        bl_d_st = _scan_tiktok_dms(
            p_dm, eff_cfg, bounds, end_utc, stale_h, clips, totals,
            default_channel="black_liquidity", excluded_viewer=excluded_viewer,
        )
        line_st = _scan_line_care(p_care, p_line_counts, eff_cfg, bounds, end_utc, stale_h, clips, totals)
        by_channel["black_liquidity"] = {
            "sources": {"tiktok_comments": bl_c_st, "tiktok_dm": bl_d_st},
        }
        mpk_dm_st: dict[str, Any] = {"status": "not_wired", "note": "no ledger yet"}
        mpk_should_scan = sel_channel == "all" or mpk_comments_db is not None or mpk_dm_db is not None
        if mpk_should_scan:
            mpk_c_path = p_mpk_comments or _resolve_path(root, "state/mpk-comment-reply/ledger.sqlite3")
            mpk_d_path = p_mpk_dm or _resolve_path(root, "/opt/MoonieXHQ/Work/mpk-dm/state/mpk_dm.sqlite3")
            mpk_c_st = _scan_tiktok_comments(
                mpk_c_path, eff_cfg, bounds, end_utc, stale_h, clips, totals,
                default_channel="mypasakon", excluded_viewer=excluded_viewer,
            )
            mpk_dm_st = _scan_tiktok_dms(
                mpk_d_path, eff_cfg, bounds, end_utc, stale_h, clips, totals,
                default_channel="mypasakon", excluded_viewer=excluded_viewer,
            )
            by_channel["mypasakon"] = {
                "sources": {"tiktok_comments": mpk_c_st, "tiktok_dm": mpk_dm_st},
            }
        sources = {
            "tiktok_comments": bl_c_st,
            "tiktok_dm": bl_d_st,
            "line_mooniex": line_st,
            "mypasakon_dm": mpk_dm_st,
            "partner_verify": {"status": "manual_or_not_wired", "note": "XM/Exness API match pending"},
        }

    # Fail-loud rule (v1.1): emit `null` (NEVER fake `0`) for any metric whose upstream source is not "ok".
    c_ok = sources["tiktok_comments"]["status"] == "ok"
    d_ok = sources["tiktok_dm"]["status"] == "ok"
    l_ok = sources["line_mooniex"]["status"] == "ok"
    p_ok = sources["partner_verify"]["status"] == "ok"
    mpk_c_ok = (
        by_channel.get("mypasakon", {}).get("sources", {}).get("tiktok_comments", {}).get("status") == "ok"
    )
    mpk_d_ok = sources["mypasakon_dm"]["status"] == "ok"

    for w in WINDOWS:
        if not c_ok:
            totals[w]["comment_matches"] = None
        if not d_ok:
            totals[w]["dm_inquiries"] = None
        if not l_ok:
            totals[w]["line_inquiries"] = None
            totals[w]["signup_submitted"] = None
        if not p_ok:
            totals[w]["signup_verified"] = None
        if not (d_ok and l_ok):
            totals[w]["human_handoffs_open"] = None
        if not (c_ok or d_ok or l_ok):
            totals[w]["broker_split"] = {b: None for b in BROKERS}
        for c in clips.values():
            if c["channel"] == "mypasakon":
                if not mpk_c_ok:
                    c[w]["comment_matches"] = None
                if not mpk_d_ok:
                    c[w]["dm_inquiries"] = None
            else:
                if not c_ok:
                    c[w]["comment_matches"] = None
                if not d_ok:
                    c[w]["dm_inquiries"] = None
            if not l_ok:
                c[w]["line_inquiries"] = None
                c[w]["signup_submitted"] = None
            if not p_ok:
                c[w]["signup_verified"] = None
            if not (c_ok or d_ok or l_ok):
                c[w]["broker_split"] = {b: None for b in BROKERS}

    # Numeric leakage metric: unattributed_generic_share_pct.{h24,h72,d7,d30} (float | null)
    any_src_error = any(sources[k]["status"] == "error" for k in ("tiktok_comments", "tiktok_dm", "line_mooniex"))
    generic_share_by_w: dict[str, float | None] = {}
    for w in WINDOWS:
        if any_src_error:
            generic_share_by_w[w] = None
            continue
        denom = sum(int(totals[w][m]) for m in ("comment_matches", "dm_inquiries", "line_inquiries") if totals[w][m] is not None)
        if denom <= 0:
            generic_share_by_w[w] = None
            continue
        gen_num = sum(
            int(c[w][m])
            for c in clips.values()
            if c["clip_id"] == UNATTRIBUTED_CLIP_ID
            for m in ("comment_matches", "dm_inquiries", "line_inquiries")
            if c[w][m] is not None
        )
        generic_share_by_w[w] = round((gen_num / denom) * 100.0, 1)

    flags: list[str] = []
    if viewer_warn:
        flags.append(f"warn:{viewer_warn}")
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
            "d30_start": _iso_th(bounds["d30"][0]),
            "end": _iso_th(end_utc),
        },
        "unattributed_generic_share_pct": generic_share_by_w,
        "sources": sources,
        "by_channel": by_channel,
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
    channel: str | None = None,
    mpk_comments_db: Path | None = None,
    mpk_dm_db: Path | None = None,
    viewer_config: Path | None = None,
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
        channel=channel,
        mpk_comments_db=mpk_comments_db,
        mpk_dm_db=mpk_dm_db,
        viewer_config=viewer_config,
    )
    target = out_path or (root / "state" / "cgo" / "daily" / date_str / "rebate_leads.json")
    _write_json_atomic(target, payload)
    return payload, target


def export_cta_comment_funnel_events(
    *,
    comments_db: Path,
    out_jsonl: Path,
    cfg: Mapping[str, Any] | None = None,
    default_channel: str = "black_liquidity",
    env: Mapping[str, str] | None = None,
    viewer_config: Path | None = None,
) -> dict[str, Any]:
    """Read-only, idempotent `cta_comment_matched` emission from comment ledger (`actions.context`).

    Fails closed when `CGO_FUNNEL_HMAC_KEY` is missing or unreadable without raising.
    """
    from lib import cgo_funnel_events as cfe
    from tools.bl_dm.offense import classify_offense_interest

    try:
        key = cfe.load_hmac_key(env)
    except cfe.MissingHmacKeyError as exc:
        return {"ok": False, "emitted": 0, "inserted": 0, "reason": str(exc)}

    excluded_viewer, viewer_warn = dta.load_excluded_test_viewer(viewer_config, warn=True)

    eff_cfg = dict(cfg) if cfg is not None else load_keywords_config()
    con, err = _open_sqlite_ro(comments_db)
    if con is None:
        return {"ok": False, "emitted": 0, "inserted": 0, "reason": err or "db_unavailable"}
    try:
        cols = _table_columns(con, "actions")
        if "id" not in cols:
            return {"ok": False, "emitted": 0, "inserted": 0, "reason": "missing_actions_table"}
        wanted = ("id", "account", "subject", "kind", "status", "reason", "author", "context", "comment_text", "text", "text_norm", "created_at", "updated_at")
        sel = [c for c in wanted if c in cols]
        rows = con.execute(f"SELECT {', '.join(sel)} FROM actions").fetchall()
    except sqlite3.Error as exc:
        return {"ok": False, "emitted": 0, "inserted": 0, "reason": f"sqlite_error:{type(exc).__name__}"}
    finally:
        con.close()

    sink = cfe.JsonlFunnelSink(out_jsonl)
    emitted = 0
    inserted = 0
    skipped = 0
    for r in rows:
        d = dict(r)
        if _norm_text(d.get("status")) != "sent" or _norm_text(d.get("kind")) not in ("reply", "dm"):
            continue
        author = str(d.get("author") or "").strip()
        if not author:
            skipped += 1
            continue
        ts_ev = _parse_ts_utc(d.get("created_at")) or _parse_ts_utc(d.get("updated_at"))
        if ts_ev is None:
            skipped += 1
            continue
        if dta.is_excluded_test_account(author, ts_ev, excluded_handle=excluded_viewer):
            skipped += 1
            continue
        comment_text = str(d.get("comment_text") or "")
        reason_text = str(d.get("reason") or "")
        reply_text = str(d.get("text") or d.get("text_norm") or "")
        context_text = str(d.get("context") or "").strip()

        match: dict[str, Any] | None = None
        for cand in (comment_text, reason_text, reply_text, context_text):
            if cand:
                match = _pick_higher_match(match, match_keyword(cand, eff_cfg))
        if match is None and _norm_text(d.get("kind")) == "reply":
            cls = classify_offense_interest(comment_text, reply_text=reply_text, reason=reason_text)
            if cls.eligible:
                match = {
                    "channel": default_channel,
                    "clip_id": UNATTRIBUTED_CLIP_ID,
                    "video_id": None,
                    "arm": "generic",
                    "keyword": cls.matched_term or f"{cls.intent or 'rebate'}_reply",
                    "attribution_type": "generic_intent_keyword",
                }
        if match is None:
            continue

        ch = cfe.canonicalize_channel(str(d.get("account") or default_channel or match["channel"]), tags_text=comment_text)
        comment_id = str(d.get("subject") or d.get("id") or "").strip()
        if not comment_id:
            skipped += 1
            continue
        vid = match.get("video_id")
        if vid and _TIKTOK_VID_RE.fullmatch(str(vid)):
            link_method = "unique_keyword_exact"
        elif _TIKTOK_VID_RE.fullmatch(context_text):
            vid = context_text
            link_method = "comment_context_exact"
        else:
            vid = None
            link_method = "shared_magnet_keyword" if match["clip_id"] != UNATTRIBUTED_CLIP_ID else "unattributed_generic"

        tier = "unique_kw" if match["attribution_type"] in ("exact_unique_clip_keyword", "fuzzy_unique_clip_keyword") else "generic_kw"
        kw_raw = str(match.get("keyword") or "").strip()
        kw_cta = kw_raw if kw_raw and not re.search(r"\d{5,14}|@", kw_raw) else None
        ep_code = str(match["clip_id"]) if (vid and match["clip_id"] != UNATTRIBUTED_CLIP_ID and not str(match["clip_id"]).startswith("vid:")) else None
        lh = cfe.compute_lead_hash("tiktok", ch, author, key=key)
        res = cfe.emit_safe(
            sink,
            lambda ch=ch, comment_id=comment_id, ts_ev=ts_ev, lh=lh, vid=vid, ep_code=ep_code, kw_cta=kw_cta, link_method=link_method, tier=tier: {
                "idempotency_key": cfe.build_idempotency_key("cta_comment_matched", channel_id=ch, comment_id=comment_id),
                "occurred_at_utc": ts_ev.isoformat(),
                "event_type": "cta_comment_matched",
                "channel_id": ch,
                "platform": "tiktok",
                "lead_hash": lh,
                "trader_hash": None,
                "video_id": vid,
                "ep_code": ep_code,
                "keyword_cta": kw_cta,
                "broker": None,
                "campaign_code": None,
                "link_method": link_method,
                "props_json": {"attribution_tier": tier},
            },
        )
        if res["emitted"]:
            emitted += 1
            if res["inserted"]:
                inserted += 1
        else:
            skipped += 1
    out_res: dict[str, Any] = {"ok": True, "emitted": emitted, "inserted": inserted, "skipped": skipped}
    if viewer_warn:
        out_res["viewer_warning"] = viewer_warn
    return out_res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-model read-only rebate_leads.json exporter (#107)")
    ap.add_argument("--date", default=None, help="Bangkok date YYYY-MM-DD (default: today BKK)")
    ap.add_argument("--channel", default=None, help="channel slug (black_liquidity, mypasakon, or all)")
    ap.add_argument("--config", type=Path, default=DEFAULT_KEYWORDS_CONFIG, help="path to config/tiktok-keywords.yaml")
    ap.add_argument("--out", type=Path, default=None, help="output JSON path (default: state/cgo/daily/<date>/rebate_leads.json)")
    ap.add_argument("--emit-funnel-events", type=Path, default=None, help="optional JSONL path for T003 cta_comment_matched events (fails closed if CGO_FUNNEL_HMAC_KEY absent)")
    ap.add_argument("--dry-run", action="store_true", help="print JSON without writing")
    args = ap.parse_args(argv)
    eff_date = args.date or datetime.now(BKK).strftime("%Y-%m-%d")
    if args.dry_run:
        payload = build_rebate_leads(date_str=eff_date, keywords_config=args.config, channel=args.channel)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    payload, target = export_rebate_leads(
        date_str=eff_date, out_path=args.out, keywords_config=args.config, channel=args.channel
    )
    if args.emit_funnel_events is not None:
        cfg_loaded = load_keywords_config(args.config)
        src_cfg = cfg_loaded.get("sources") or {}
        ch_key = str(args.channel or "black_liquidity").strip().lower()
        c_db = _resolve_path(ROOT, str(src_cfg.get("comments_db") or "state/bl-comment-reply/ledger.sqlite3"))
        f_res = export_cta_comment_funnel_events(
            comments_db=c_db,
            out_jsonl=args.emit_funnel_events,
            cfg=cfg_loaded,
            default_channel="black_liquidity" if ch_key == "all" else ch_key,
        )
        print(f"Funnel export: {f_res}")
    print(f"Wrote {target} (flags={payload['data_quality_flags']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
