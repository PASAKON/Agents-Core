#!/usr/bin/env python3
"""Counts-only daily usage & runner_fit rollup ingest for CAWO (#184 Phase 1).

Design: docs/plans/cawo-184-phase1-design.md.
- Day bucketing uses Asia/Bangkok (UTC+7).
- Reads Claude Code JSONL, Codex JSONL, and AGY session JSON/transcript logs read-only in memory.
- Skips files whose mtime is before the start of the requested Asia/Bangkok day.
- Maps session UUIDs to org roles via `state/locks/<role>-<sid>.uuid` (fallback: path prefix, else `'unknown'`).
- Claude Code: deduplicates assistant usage and turns by `message.id` across lines and files (keeping the
  last line's usage), deduplicates `tool_use` by `block.id` and `tool_result` by `tool_use_id`.
- Codex: stores `input_tokens - cached_input_tokens` (clamped >= 0) so `input_tokens` excludes cache reads
  for every runner, reads `cache_write_input_tokens` (fallback `cache_write_tokens`), and avoids
  double-counting `token_usage_record` alongside `token_count`.
- Keeps ONLY the numeric count columns of `public.cawo_usage_daily` and `public.cawo_runner_fit_daily`.
- Message bodies, prompts, arguments, and error texts are NEVER stored, logged, or hashed.
- Missing metrics stay `None` (SQL NULL = "not measured"), never `0`.
- Every text token is validated against `^[A-Za-z0-9._:/@-]{1,64}$`; invalid tokens become `'unknown'`
  and increment `rejected_tokens`.
- Default mode is `--dry-run` (prints counts JSON). `--write` upserts rows into existing tables only;
  this tool never runs DDL or creates tables.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import db  # noqa: E402
from tools import runner_fit  # noqa: E402

TH = timezone(timedelta(hours=7))
TOKEN_RE = re.compile(r"^[A-Za-z0-9._:/@-]{1,64}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
EMBEDDED_UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
ROLE_PREFIXES = (
    "project_head",
    "project_manager",
    "script_writer",
    "capture_operator",
    "data_analyst",
    "browser_operator",
    "security_engineer",
    "devops_engineer",
    "content_strategist",
    "prompt_engineer",
    "video_editor",
    "web_designer",
    "ads_manager",
    "researcher",
    "developer",
    "objector",
    "tester",
    "cawo",
    "cto",
    "cmo",
    "cgo",
    "cfo",
    "coo",
    "cos",
)
USAGE_METRICS = (
    "sessions",
    "turns",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "tool_calls",
    "tool_errors",
    "retries",
    "limit_hits",
)
VALID_SIZES = frozenset({"S", "M", "L", "-"})
VALID_SOURCES = frozenset({"review", "merge_ci"})
_RATE_LIMIT_KINDS = frozenset({"rate_limit", "rate_limit_error", "overloaded", "overloaded_error", "too_many_requests", "429"})


def _default_host() -> str:
    try:
        from lib.config import self_host
        return str(self_host() or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def _default_locks_dir() -> Path:
    if ROOT.parent.name == "worktrees" and not (ROOT / "state" / "locks").is_dir():
        main_locks = ROOT.parent.parent / "state" / "locks"
        if main_locks.is_dir():
            return main_locks
    return ROOT / "state" / "locks"


def sanitize_token(raw: Any, *, strict: bool = False, stats: dict[str, int] | None = None) -> str:
    """Validate text against DDL regex `^[A-Za-z0-9._:/@-]{1,64}$`."""
    val = str(raw or "").strip()
    if TOKEN_RE.fullmatch(val):
        return val
    if strict:
        raise ValueError("invalid_token: rejected by DDL pattern")
    if stats is not None:
        stats["rejected_tokens"] = stats.get("rejected_tokens", 0) + 1
    return "unknown"


def validate_day(day: str) -> str:
    clean = str(day or "").strip()
    if not DAY_RE.fullmatch(clean):
        raise ValueError("invalid_day: expected YYYY-MM-DD (Asia/Bangkok)")
    datetime.strptime(clean, "%Y-%m-%d")
    return clean


def day_bounds_bangkok(day: str) -> tuple[float, float, str, str]:
    """Return (start_epoch, end_epoch, start_utc_iso, end_utc_iso) for an Asia/Bangkok day."""
    clean = validate_day(day)
    start_th = datetime.strptime(clean, "%Y-%m-%d").replace(tzinfo=TH)
    end_th = start_th + timedelta(days=1)
    start_utc = start_th.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_utc = end_th.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return start_th.timestamp(), end_th.timestamp(), start_utc, end_utc


def load_uuid_role_map(locks_dir: Path | None) -> dict[str, str]:
    """Map lowercase session UUIDs to org roles using `state/locks/<role>-<sid>.uuid`."""
    out: dict[str, str] = {}
    if locks_dir is None:
        return out
    ldir = Path(locks_dir)
    if not ldir.is_dir():
        return out
    for p in sorted(ldir.glob("*.uuid")):
        if not p.is_file() or p.is_symlink():
            continue
        role_raw, sep, _sid = p.stem.rpartition("-")
        if not sep or not role_raw:
            continue
        role = role_raw.strip().lower()
        if role == "cos":
            role = "coo"
        if role not in ROLE_PREFIXES:
            continue
        try:
            uid = p.read_text(encoding="utf-8", errors="ignore").strip().lower()
        except OSError:
            continue
        if UUID_RE.fullmatch(uid):
            out[uid] = role
    return out


def _extract_uuid(raw: Any) -> str | None:
    s = str(raw or "").strip().lower()
    if UUID_RE.fullmatch(s):
        return s
    m = EMBEDDED_UUID_RE.search(s)
    return m.group(1).lower() if m else None


def role_from_session_name(path: Path) -> str:
    """Infer role strictly from session/file path prefix (never reads content)."""
    candidates = (path.stem.lower(), path.parent.name.lower())
    for cand in candidates:
        for prefix in ROLE_PREFIXES:
            if cand == prefix or cand.startswith(prefix + "-") or cand.startswith(prefix + "_"):
                return "coo" if prefix == "cos" else prefix
    return "unknown"


def resolve_role(
    path: Path,
    *,
    session_uuid: str | None = None,
    uuid_role_map: Mapping[str, str] | None = None,
) -> str:
    """Resolve role via UUID lock map first (session_uuid / filename UUID), then path prefix."""
    umap = uuid_role_map or {}
    for cand in (session_uuid, path.stem, path.name):
        uid = _extract_uuid(cand)
        if uid and uid in umap:
            return umap[uid]
    return role_from_session_name(path)


def _event_day(obj: Mapping[str, Any], fallback_day: str) -> str:
    """Bucket event timestamp into Asia/Bangkok (UTC+7) YYYY-MM-DD."""
    raw = obj.get("timestamp") or obj.get("ts") or obj.get("created_at") or obj.get("createdAt")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        ts = float(raw) / 1000.0 if float(raw) > 1e12 else float(raw)
        return datetime.fromtimestamp(ts, tz=TH).strftime("%Y-%m-%d")
    if isinstance(raw, str) and raw.strip():
        s = raw.strip()
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        try:
            parsed = datetime.fromisoformat(iso)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(TH).strftime("%Y-%m-%d")
        except ValueError:
            if len(s) >= 10 and DAY_RE.fullmatch(s[:10]):
                return s[:10]
    return fallback_day


def _file_mtime_day(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=TH).strftime("%Y-%m-%d")
    except OSError:
        return "1970-01-01"


def _opt_nonneg_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        ival = int(val)
        return ival if ival >= 0 else None
    return None


def _add_opt(cur: int | None, val: int | None) -> int | None:
    if val is None:
        return cur
    return val if cur is None else cur + val


def _is_rate_limit_event(obj: Mapping[str, Any]) -> bool:
    for key in ("error_type", "error_kind", "kind", "code", "status", "status_code"):
        raw = obj.get(key)
        if raw is None:
            continue
        low = str(raw).strip().lower()
        if low in _RATE_LIMIT_KINDS:
            return True
    err = obj.get("error")
    if isinstance(err, Mapping):
        for key in ("type", "code", "status"):
            raw = err.get(key)
            if raw is not None and str(raw).strip().lower() in _RATE_LIMIT_KINDS:
                return True
    return False


def _record_retry_tracker(
    key: tuple[str, str] | None,
    turn_idx: int,
    errored_turns: dict[tuple[str, str], int],
) -> int:
    if not key:
        return 0
    prev_err_turn = errored_turns.get(key)
    if prev_err_turn is not None and 0 < (turn_idx - prev_err_turn) <= 3:
        del errored_turns[key]
        return 1
    return 0


def _file_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


@dataclass
class ClaudeDedupState:
    """Cross-file deduplication state for Claude JSONL logs on one Bangkok day."""

    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_uses: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_id_to_name: dict[str, str] = field(default_factory=dict)
    tool_errors: dict[str, dict[str, Any]] = field(default_factory=dict)
    limit_hits: dict[str, dict[str, Any]] = field(default_factory=dict)
    session_order: list[str] = field(default_factory=list)


def _claude_rows_from_state(
    state: ClaudeDedupState,
    *,
    day: str,
    host: str,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    safe_host = sanitize_token(host, stats=stats)
    buckets: dict[tuple[str, str], dict[str, int | None]] = {}
    session_sets: dict[tuple[str, str], set[str]] = {}

    def _get_bucket(role: str, model: str, session_key: str) -> dict[str, int | None]:
        k = (role, model)
        if k not in buckets:
            buckets[k] = {m: None for m in USAGE_METRICS}
            session_sets[k] = set()
        if session_key:
            session_sets[k].add(session_key)
        return buckets[k]

    turn_by_msg: dict[str, int] = {}
    ordered_msgs = sorted(state.messages.values(), key=lambda r: (r["ts_sort"], r["seq"]))
    turn_idx_by_session: dict[str, int] = {}
    for rec in ordered_msgs:
        skey = rec["session_key"]
        turn_idx_by_session[skey] = turn_idx_by_session.get(skey, 0) + 1
        turn_by_msg[rec["msg_key"]] = turn_idx_by_session[skey]
        b = _get_bucket(rec["role"], rec["model"], skey)
        b["turns"] = _add_opt(b["turns"], 1)
        b["input_tokens"] = _add_opt(b["input_tokens"], rec["input_tokens"])
        b["output_tokens"] = _add_opt(b["output_tokens"], rec["output_tokens"])
        b["cache_read_tokens"] = _add_opt(b["cache_read_tokens"], rec["cache_read_tokens"])
        b["cache_write_tokens"] = _add_opt(b["cache_write_tokens"], rec["cache_write_tokens"])

    # Merge tool_use and tool_error events in turn order to compute retries accurately.
    events: list[tuple[int, int, str, dict[str, Any]]] = []
    for rec in state.tool_uses.values():
        t_idx = turn_by_msg.get(rec["msg_key"], rec["fallback_turn"])
        events.append((t_idx, rec["seq"], "use", rec))
    for rec in state.tool_errors.values():
        ref_use = state.tool_uses.get(rec["tool_use_id"])
        t_idx = (
            turn_by_msg.get(ref_use["msg_key"], ref_use["fallback_turn"])
            if ref_use is not None
            else turn_by_msg.get(rec["msg_key"], rec["fallback_turn"])
        )
        events.append((t_idx, rec["seq"], "err", rec))
    events.sort(key=lambda item: (item[0], item[1], 0 if item[2] == "use" else 1))

    errored_turns: dict[tuple[str, str], int] = {}
    for t_idx, _seq, kind, rec in events:
        b = _get_bucket(rec["role"], rec["model"], rec["session_key"])
        if kind == "use":
            b["tool_calls"] = _add_opt(b["tool_calls"], 1)
            tname = rec.get("tool_name")
            if tname and _record_retry_tracker((rec["session_key"], tname), t_idx, errored_turns):
                b["retries"] = _add_opt(b["retries"], 1)
        else:
            b["tool_errors"] = _add_opt(b["tool_errors"], 1)
            tname = state.tool_id_to_name.get(rec["tool_use_id"])
            if tname:
                errored_turns[(rec["session_key"], tname)] = t_idx

    for rec in state.limit_hits.values():
        b = _get_bucket(rec["role"], rec["model"], rec["session_key"])
        b["limit_hits"] = _add_opt(b["limit_hits"], 1)

    rows: list[dict[str, Any]] = []
    for (role, model) in sorted(buckets):
        metrics = dict(buckets[(role, model)])
        metrics["sessions"] = len(session_sets[(role, model)]) or 1
        rows.append({
            "day": day,
            "host": safe_host,
            "role": role,
            "runner": "claude",
            "model": model,
            **metrics,
        })
    return rows


def ingest_claude_file_into_state(
    path: Path,
    state: ClaudeDedupState,
    *,
    day: str,
    uuid_role_map: Mapping[str, str] | None = None,
    stats: dict[str, int] | None = None,
) -> None:
    """Parse one Claude Code JSONL file into shared cross-file deduplication state."""
    fallback_day = _file_mtime_day(path)
    default_role = sanitize_token(resolve_role(path, uuid_role_map=uuid_role_map), stats=stats)
    current_model: str | None = None
    seq_base = len(state.messages) + len(state.tool_uses) + len(state.tool_errors) + len(state.limit_hits)
    local_seq = 0
    local_turn = 0

    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with fh:
        for line_no, line in enumerate(fh, start=1):
            raw = line.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if _event_day(obj, fallback_day) != day:
                continue

            local_seq += 1
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            sess_uid = _extract_uuid(obj.get("sessionId") or obj.get("session_id"))
            session_key = sess_uid or path.stem
            role = default_role
            if sess_uid and uuid_role_map and sess_uid in uuid_role_map:
                role = sanitize_token(uuid_role_map[sess_uid], stats=stats)

            model_raw = msg.get("model") or obj.get("model")
            if model_raw:
                current_model = str(model_raw)
            model = sanitize_token(model_raw if model_raw else (current_model or "unknown"), stats=stats)
            ts_sort = str(obj.get("timestamp") or obj.get("ts") or "")
            msg_id_raw = msg.get("id") or obj.get("message_id")
            msg_key = str(msg_id_raw).strip() if msg_id_raw else f"{path.stem}:line:{line_no}"

            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
            if usage is None and isinstance(obj.get("usage"), dict):
                usage = obj["usage"]

            rec_type = str(obj.get("type") or msg.get("role") or "").strip().lower()
            is_assistant = rec_type == "assistant" or msg.get("role") == "assistant"
            if is_assistant or usage is not None:
                local_turn += 1
                prev = state.messages.get(msg_key)
                if usage is not None:
                    in_tok = _opt_nonneg_int(usage.get("input_tokens"))
                    out_tok = _opt_nonneg_int(usage.get("output_tokens"))
                    cr_tok = _opt_nonneg_int(
                        usage.get("cache_read_input_tokens") if "cache_read_input_tokens" in usage else usage.get("cache_read_tokens")
                    )
                    cw_tok = _opt_nonneg_int(
                        usage.get("cache_creation_input_tokens") if "cache_creation_input_tokens" in usage else usage.get("cache_write_tokens")
                    )
                elif prev is not None:
                    in_tok = prev["input_tokens"]
                    out_tok = prev["output_tokens"]
                    cr_tok = prev["cache_read_tokens"]
                    cw_tok = prev["cache_write_tokens"]
                else:
                    in_tok = out_tok = cr_tok = cw_tok = None

                eff_role = prev["role"] if (prev is not None and role == "unknown" and prev["role"] != "unknown") else role
                eff_model = model if model_raw else (prev["model"] if prev is not None else model)
                eff_session = prev["session_key"] if (prev is not None and not sess_uid) else session_key
                state.messages[msg_key] = {
                    "msg_key": msg_key,
                    "session_key": eff_session,
                    "role": eff_role,
                    "model": eff_model,
                    "ts_sort": ts_sort or (prev["ts_sort"] if prev is not None else ""),
                    "seq": seq_base + local_seq,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "cache_read_tokens": cr_tok,
                    "cache_write_tokens": cw_tok,
                }

            if _is_rate_limit_event(obj):
                lh_key = str(msg_id_raw or obj.get("requestId") or obj.get("uuid") or f"{path.stem}:lh:{line_no}").strip()
                prev_lh = state.limit_hits.get(lh_key)
                if prev_lh is None:
                    state.limit_hits[lh_key] = {
                        "session_key": session_key,
                        "role": role,
                        "model": model,
                    }
                elif prev_lh["role"] == "unknown" and role != "unknown":
                    prev_lh["role"] = role

            content = msg.get("content")
            if isinstance(content, list):
                for b_idx, block in enumerate(content):
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use":
                        tid = str(block.get("id") or "").strip()
                        tname = str(block.get("name") or "").strip()[:64] or None
                        if tid and tname:
                            state.tool_id_to_name[tid] = tname
                        use_key = tid or f"{msg_key}:use:{b_idx}"
                        prev_u = state.tool_uses.get(use_key)
                        if prev_u is None:
                            state.tool_uses[use_key] = {
                                "msg_key": msg_key,
                                "fallback_turn": local_turn,
                                "seq": seq_base + local_seq,
                                "session_key": session_key,
                                "role": role,
                                "model": model,
                                "tool_name": tname,
                            }
                        elif prev_u["role"] == "unknown" and role != "unknown":
                            prev_u["role"] = role
                    elif btype == "tool_result" and block.get("is_error") is True:
                        tid = str(block.get("tool_use_id") or "").strip()
                        err_key = tid or f"{msg_key}:err:{b_idx}"
                        prev_e = state.tool_errors.get(err_key)
                        if prev_e is None:
                            state.tool_errors[err_key] = {
                                "msg_key": msg_key,
                                "fallback_turn": local_turn,
                                "seq": seq_base + local_seq,
                                "session_key": session_key,
                                "role": role,
                                "model": model,
                                "tool_use_id": tid,
                            }
                        elif prev_e["role"] == "unknown" and role != "unknown":
                            prev_e["role"] = role


def parse_claude_jsonl(
    path: Path,
    *,
    day: str,
    host: str,
    uuid_role_map: Mapping[str, str] | None = None,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Parse one Claude Code JSONL session log into deduplicated count rows (zero text kept)."""
    state = ClaudeDedupState()
    ingest_claude_file_into_state(path, state, day=day, uuid_role_map=uuid_role_map, stats=stats)
    return _claude_rows_from_state(state, day=day, host=host, stats=stats)


def parse_codex_jsonl(
    path: Path,
    *,
    day: str,
    host: str,
    uuid_role_map: Mapping[str, str] | None = None,
    seen_usage_keys: set[tuple[Any, ...]] | None = None,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Parse one Codex JSONL session log into nullable count rows (zero text kept).

    - Subtracts `cached_input_tokens` from `input_tokens` (OpenAI format includes cache reads).
    - Reads `cache_write_input_tokens` (fallback: `cache_write_tokens`).
    - Handles both top-level `token_count` and `event_msg` -> `payload.type == token_count`.
    - Prefers `token_count` over `token_usage_record` when both appear in the same file.
    """
    fallback_day = _file_mtime_day(path)
    safe_host = sanitize_token(host, stats=stats)
    role = sanitize_token(resolve_role(path, uuid_role_map=uuid_role_map), stats=stats)
    dedup = seen_usage_keys if seen_usage_keys is not None else set()
    by_model: dict[str, dict[str, int | None]] = {}
    errored_turns: dict[tuple[str, str], int] = {}
    turn_idx = 0
    current_model: str | None = None
    session_key = _extract_uuid(path.stem) or path.stem

    token_count_events: list[tuple[str, str, int | None, int | None, int | None, int | None, tuple[Any, ...]]] = []
    token_record_events: list[tuple[str, str, int | None, int | None, int | None, int | None, tuple[Any, ...]]] = []

    def _bucket(model_raw: Any) -> dict[str, int | None]:
        model = sanitize_token(model_raw if model_raw else (current_model or "unknown"), stats=stats)
        if model not in by_model:
            by_model[model] = {k: None for k in USAGE_METRICS}
            by_model[model]["sessions"] = 1
        return by_model[model]

    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return []
    with fh:
        for line in fh:
            raw = line.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue

            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
            top_type = str(obj.get("type") or "").strip().lower()
            payload_type = str(payload.get("type") or "").strip().lower()

            if top_type == "session_meta" or payload_type == "session_meta":
                sid_uid = _extract_uuid(payload.get("id") or obj.get("id"))
                if sid_uid:
                    session_key = sid_uid
                    if role == "unknown" and uuid_role_map and sid_uid in uuid_role_map:
                        role = sanitize_token(uuid_role_map[sid_uid], stats=stats)

            if _event_day(obj, fallback_day) != day:
                continue

            if obj.get("model"):
                current_model = str(obj["model"])
            if payload.get("model"):
                current_model = str(payload["model"])

            is_tc = top_type == "token_count" or payload_type == "token_count" or isinstance(payload.get("token_count"), dict)
            is_tur = top_type == "token_usage_record" or payload_type == "token_usage_record"
            if is_tc or is_tur:
                tc = payload.get("token_count") if isinstance(payload.get("token_count"), dict) else payload
                info = tc.get("info") if isinstance(tc.get("info"), dict) else tc
                usage = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else info
                if isinstance(usage, dict):
                    raw_in = _opt_nonneg_int(usage.get("input_tokens"))
                    raw_out = _opt_nonneg_int(usage.get("output_tokens"))
                    cr_raw = usage.get("cached_input_tokens") if "cached_input_tokens" in usage else usage.get("cache_read_tokens")
                    cache_read = _opt_nonneg_int(cr_raw)
                    # OpenAI/Codex `input_tokens` includes cached reads; normalize to match Claude.
                    in_tok = max(0, raw_in - cache_read) if (raw_in is not None and cache_read is not None) else raw_in
                    cw_raw = (
                        usage.get("cache_write_input_tokens")
                        if "cache_write_input_tokens" in usage
                        else usage.get("cache_write_tokens")
                    )
                    cache_write = _opt_nonneg_int(cw_raw)
                    ts_key = str(obj.get("timestamp") or obj.get("ts") or "")
                    ev_id = str(payload.get("id") or obj.get("id") or "")
                    model_str = str(payload.get("model") or current_model or "unknown")
                    ukey = (ev_id,) if ev_id else (day, session_key, ts_key, raw_in, raw_out, cache_read, cache_write)
                    item = (model_str, ts_key, in_tok, raw_out, cache_read, cache_write, ukey)
                    if is_tc:
                        token_count_events.append(item)
                    else:
                        token_record_events.append(item)

            if _is_rate_limit_event(obj) or _is_rate_limit_event(payload):
                b = _bucket(payload.get("model"))
                b["limit_hits"] = _add_opt(b["limit_hits"], 1)

            if "exit_code" in payload or top_type in ("tool_call", "function_call", "command_execution") or payload_type in ("tool_call", "function_call", "command_execution"):
                b = _bucket(payload.get("model"))
                tname = str(payload.get("tool") or payload.get("name") or "shell").strip()[:64]
                is_call_ev = top_type in ("tool_call", "function_call", "command_execution") or payload_type in ("tool_call", "function_call", "command_execution")
                if is_call_ev:
                    b["tool_calls"] = _add_opt(b["tool_calls"], 1)
                    if _record_retry_tracker((session_key, tname), turn_idx, errored_turns):
                        b["retries"] = _add_opt(b["retries"], 1)
                ec = payload.get("exit_code")
                if isinstance(ec, int) and not isinstance(ec, bool):
                    if not is_call_ev:
                        b["tool_calls"] = _add_opt(b["tool_calls"], 1)
                    if ec != 0:
                        b["tool_errors"] = _add_opt(b["tool_errors"], 1)
                        errored_turns[(session_key, tname)] = turn_idx

    chosen = token_count_events if token_count_events else token_record_events
    for model_str, _ts_key, in_tok, raw_out, cache_read, cache_write, ukey in chosen:
        if ukey in dedup:
            continue
        dedup.add(ukey)
        turn_idx += 1
        b = _bucket(model_str)
        b["turns"] = _add_opt(b["turns"], 1)
        b["input_tokens"] = _add_opt(b["input_tokens"], in_tok)
        b["output_tokens"] = _add_opt(b["output_tokens"], raw_out)
        b["cache_read_tokens"] = _add_opt(b["cache_read_tokens"], cache_read)
        b["cache_write_tokens"] = _add_opt(b["cache_write_tokens"], cache_write)

    rows: list[dict[str, Any]] = []
    for model, metrics in by_model.items():
        rows.append({
            "day": day,
            "host": safe_host,
            "role": role,
            "runner": "codex",
            "model": model,
            **metrics,
        })
    return rows


def parse_agy_session(
    path: Path,
    *,
    day: str,
    host: str,
    uuid_role_map: Mapping[str, str] | None = None,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Parse one AGY session JSON or JSONL transcript into nullable count rows (zero text kept)."""
    role = sanitize_token(resolve_role(path, uuid_role_map=uuid_role_map), stats=stats)
    safe_host = sanitize_token(host, stats=stats)
    fallback_day = _file_mtime_day(path)
    if path.suffix == ".json":
        try:
            obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return []
        if not isinstance(obj, dict):
            return []
        if _event_day(obj, fallback_day) != day:
            return []
        sess_uid = _extract_uuid(obj.get("session_id") or obj.get("conversation_id") or obj.get("id"))
        if obj.get("role"):
            role = sanitize_token(obj["role"], stats=stats)
        elif role == "unknown" and sess_uid and uuid_role_map and sess_uid in uuid_role_map:
            role = sanitize_token(uuid_role_map[sess_uid], stats=stats)
        model = sanitize_token(obj.get("model") or "unknown", stats=stats)
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else obj
        row: dict[str, Any] = {
            "day": day,
            "host": safe_host,
            "role": role,
            "runner": "agy",
            "model": model,
            "sessions": 1,
            "turns": _opt_nonneg_int(obj.get("turns")),
            "input_tokens": _opt_nonneg_int(usage.get("input_tokens")),
            "output_tokens": _opt_nonneg_int(usage.get("output_tokens")),
            "cache_read_tokens": _opt_nonneg_int(usage.get("cache_read_tokens")),
            "cache_write_tokens": _opt_nonneg_int(usage.get("cache_write_tokens")),
            "tool_calls": _opt_nonneg_int(obj.get("tool_calls")),
            "tool_errors": _opt_nonneg_int(obj.get("tool_errors")),
            "retries": _opt_nonneg_int(obj.get("retries")),
            "limit_hits": _opt_nonneg_int(obj.get("limit_hits")),
        }
        return [row]

    by_model: dict[str, dict[str, int | None]] = {}
    errored_turns: dict[tuple[str, str], int] = {}
    turn_idx = 0
    current_model: str | None = None
    session_key = _extract_uuid(path.stem) or path.stem

    def _bucket(model_raw: Any) -> dict[str, int | None]:
        nonlocal current_model
        if model_raw:
            current_model = str(model_raw)
        model = sanitize_token(model_raw if model_raw else (current_model or "unknown"), stats=stats)
        if model not in by_model:
            by_model[model] = {k: None for k in USAGE_METRICS}
            by_model[model]["sessions"] = 1
        return by_model[model]

    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return []
    with fh:
        for line in fh:
            raw = line.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if _event_day(obj, fallback_day) != day:
                continue
            model_raw = obj.get("model")
            ev_type = str(obj.get("type") or "").strip().upper()
            if ev_type in ("PLANNER_RESPONSE", "ASSISTANT") or isinstance(obj.get("usage"), dict):
                turn_idx += 1
                b = _bucket(model_raw)
                b["turns"] = _add_opt(b["turns"], 1)
                usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else None
                if usage is not None:
                    b["input_tokens"] = _add_opt(b["input_tokens"], _opt_nonneg_int(usage.get("input_tokens")))
                    b["output_tokens"] = _add_opt(b["output_tokens"], _opt_nonneg_int(usage.get("output_tokens")))
                    b["cache_read_tokens"] = _add_opt(b["cache_read_tokens"], _opt_nonneg_int(usage.get("cache_read_tokens")))
                    b["cache_write_tokens"] = _add_opt(b["cache_write_tokens"], _opt_nonneg_int(usage.get("cache_write_tokens")))
            if _is_rate_limit_event(obj):
                b = _bucket(model_raw)
                b["limit_hits"] = _add_opt(b["limit_hits"], 1)
            tcalls = obj.get("tool_calls")
            if isinstance(tcalls, list):
                b = _bucket(model_raw)
                for tc in tcalls:
                    if not isinstance(tc, dict):
                        continue
                    b["tool_calls"] = _add_opt(b["tool_calls"], 1)
                    tname = str(tc.get("name") or "").strip()[:64] or None
                    if tname and _record_retry_tracker((session_key, tname), turn_idx, errored_turns):
                        b["retries"] = _add_opt(b["retries"], 1)
                    if tc.get("status") == "ERROR" or tc.get("is_error") is True:
                        b["tool_errors"] = _add_opt(b["tool_errors"], 1)
                        if tname:
                            errored_turns[(session_key, tname)] = turn_idx

    rows: list[dict[str, Any]] = []
    for model, metrics in by_model.items():
        rows.append({
            "day": day,
            "host": safe_host,
            "role": role,
            "runner": "agy",
            "model": model,
            **metrics,
        })
    return rows


def aggregate_usage_rows(
    raw_rows: Iterable[Mapping[str, Any]],
    *,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Aggregate by (day, host, role, runner, model), keeping NULL when never measured."""
    buckets: dict[tuple[str, str, str, str, str], dict[str, int | None]] = {}
    for row in raw_rows:
        day = validate_day(str(row["day"]))
        key = (
            day,
            sanitize_token(row.get("host"), stats=stats),
            sanitize_token(row.get("role"), stats=stats),
            sanitize_token(row.get("runner"), stats=stats),
            sanitize_token(row.get("model"), stats=stats),
        )
        if key not in buckets:
            buckets[key] = {m: None for m in USAGE_METRICS}
        b = buckets[key]
        for m in USAGE_METRICS:
            b[m] = _add_opt(b[m], _opt_nonneg_int(row.get(m)))
    out: list[dict[str, Any]] = []
    for (day, host, role, runner, model) in sorted(buckets):
        out.append({
            "day": day,
            "host": host,
            "role": role,
            "runner": runner,
            "model": model,
            **buckets[(day, host, role, runner, model)],
        })
    return out


def aggregate_runner_fit_rows(
    events: Iterable[Mapping[str, Any]],
    *,
    day: str,
    source: str = "review",
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Roll up runner_fit event payloads into `cawo_runner_fit_daily` rows."""
    clean_day = validate_day(day)
    if source not in VALID_SOURCES:
        raise ValueError(f"invalid_source: {source!r}")
    grouped: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for ev in events:
        if not isinstance(ev, Mapping):
            continue
        runner = sanitize_token(ev.get("runner") or "unknown", stats=stats).lower()
        model = sanitize_token(ev.get("model") or "unknown", stats=stats)
        raw_job = str(ev.get("job_type") or "other").strip().lower()
        job_type = raw_job if raw_job in runner_fit.JOB_TYPES else "other"
        raw_size = str(ev.get("size") or "-").strip().upper()
        size = raw_size if raw_size in VALID_SIZES else "-"
        res = str(ev.get("result") or "").strip().lower()
        if res not in ("pass", "redo", "fail"):
            continue
        key = (clean_day, runner, model, job_type, size, source)
        if key not in grouped:
            grouped[key] = {
                "day": clean_day,
                "runner": runner,
                "model": model,
                "job_type": job_type,
                "size": size,
                "source": source,
                "n_total": 0,
                "n_pass": 0,
                "n_redo": 0,
                "n_fail": 0,
                "n_first_pass": 0,
                "minutes_sum": None,
            }
        g = grouped[key]
        g["n_total"] += 1
        if res == "pass":
            g["n_pass"] += 1
            if ev.get("first_pass") is True:
                g["n_first_pass"] += 1
        elif res == "redo":
            g["n_redo"] += 1
        else:
            g["n_fail"] += 1
        mins = ev.get("minutes")
        if isinstance(mins, (int, float)) and not isinstance(mins, bool) and mins >= 0:
            g["minutes_sum"] = round((g["minutes_sum"] or 0.0) + float(mins), 2)
    return [grouped[k] for k in sorted(grouped)]


def collect_runner_fit_for_day(
    conn: Any,
    *,
    day: str,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Read `runner_fit` events for one Asia/Bangkok day and roll them up."""
    clean_day = validate_day(day)
    _start_ep, _end_ep, start_utc, end_utc = day_bounds_bangkok(clean_day)
    rows = conn.execute(
        "SELECT payload, ts FROM events WHERE kind = ? AND ts >= ? AND ts < ? ORDER BY ts, id",
        (runner_fit.KIND, start_utc, end_utc),
    ).fetchall()
    payloads: list[Mapping[str, Any]] = []
    for row in rows:
        if _event_day({"ts": row["ts"]}, "") != clean_day:
            continue
        raw_p = row["payload"]
        try:
            obj = json.loads(raw_p) if isinstance(raw_p, str) else raw_p
        except ValueError:
            continue
        if isinstance(obj, Mapping):
            payloads.append(obj)
    return aggregate_runner_fit_rows(payloads, day=clean_day, source="review", stats=stats)


def upsert_usage_rows(conn: Any, rows: Iterable[Mapping[str, Any]], *, table_prefix: str = "public.") -> int:
    """Idempotent upsert into existing `public.cawo_usage_daily` (no DDL)."""
    sql = (
        f"INSERT INTO {table_prefix}cawo_usage_daily ("
        "day, host, role, runner, model, sessions, turns, input_tokens, output_tokens, "
        "cache_read_tokens, cache_write_tokens, tool_calls, tool_errors, retries, limit_hits"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (day, host, role, runner, model) DO UPDATE SET "
        "sessions = excluded.sessions, turns = excluded.turns, "
        "input_tokens = excluded.input_tokens, output_tokens = excluded.output_tokens, "
        "cache_read_tokens = excluded.cache_read_tokens, cache_write_tokens = excluded.cache_write_tokens, "
        "tool_calls = excluded.tool_calls, tool_errors = excluded.tool_errors, "
        "retries = excluded.retries, limit_hits = excluded.limit_hits, "
        "ingested_at = CURRENT_TIMESTAMP"
    )
    count = 0
    for row in rows:
        params = (
            validate_day(str(row["day"])),
            sanitize_token(row["host"], strict=True),
            sanitize_token(row["role"], strict=True),
            sanitize_token(row["runner"], strict=True),
            sanitize_token(row["model"], strict=True),
            _opt_nonneg_int(row.get("sessions")),
            _opt_nonneg_int(row.get("turns")),
            _opt_nonneg_int(row.get("input_tokens")),
            _opt_nonneg_int(row.get("output_tokens")),
            _opt_nonneg_int(row.get("cache_read_tokens")),
            _opt_nonneg_int(row.get("cache_write_tokens")),
            _opt_nonneg_int(row.get("tool_calls")),
            _opt_nonneg_int(row.get("tool_errors")),
            _opt_nonneg_int(row.get("retries")),
            _opt_nonneg_int(row.get("limit_hits")),
        )
        conn.execute(sql, params)
        count += 1
    return count


def upsert_runner_fit_rows(conn: Any, rows: Iterable[Mapping[str, Any]], *, table_prefix: str = "public.") -> int:
    """Idempotent upsert into existing `public.cawo_runner_fit_daily` (no DDL)."""
    sql = (
        f"INSERT INTO {table_prefix}cawo_runner_fit_daily ("
        "day, runner, model, job_type, size, source, "
        "n_total, n_pass, n_redo, n_fail, n_first_pass, minutes_sum"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (day, runner, model, job_type, size, source) DO UPDATE SET "
        "n_total = excluded.n_total, n_pass = excluded.n_pass, n_redo = excluded.n_redo, "
        "n_fail = excluded.n_fail, n_first_pass = excluded.n_first_pass, "
        "minutes_sum = excluded.minutes_sum, ingested_at = CURRENT_TIMESTAMP"
    )
    count = 0
    for row in rows:
        source = str(row.get("source") or "review").strip().lower()
        if source not in VALID_SOURCES:
            raise ValueError(f"invalid_source: {source!r}")
        size = str(row.get("size") or "-").strip().upper()
        if size not in VALID_SIZES:
            raise ValueError(f"invalid_size: {size!r}")
        mins = row.get("minutes_sum")
        if mins is not None and (isinstance(mins, bool) or not isinstance(mins, (int, float)) or mins < 0):
            raise ValueError("invalid_minutes_sum")
        params = (
            validate_day(str(row["day"])),
            sanitize_token(row["runner"], strict=True),
            sanitize_token(row["model"], strict=True),
            sanitize_token(row["job_type"], strict=True),
            size,
            source,
            int(row["n_total"]),
            int(row["n_pass"]),
            int(row["n_redo"]),
            int(row["n_fail"]),
            int(row["n_first_pass"]),
            None if mins is None else float(mins),
        )
        conn.execute(sql, params)
        count += 1
    return count


def collect_usage_for_day(
    *,
    day: str,
    host: str,
    claude_dir: Path | None = None,
    codex_dir: Path | None = None,
    agy_dir: Path | None = None,
    locks_dir: Path | None = None,
) -> dict[str, Any]:
    """Scan configured log dirs read-only in memory and return aggregated Bangkok-day count rows."""
    clean_day = validate_day(day)
    day_start_ts, _day_end_ts, _s_utc, _e_utc = day_bounds_bangkok(clean_day)
    uuid_role_map = load_uuid_role_map(locks_dir)
    stats = {"rejected_tokens": 0, "files_scanned": 0, "files_skipped_mtime": 0}
    raw_rows: list[dict[str, Any]] = []

    if claude_dir is not None and Path(claude_dir).is_dir():
        claude_files = [
            p for p in Path(claude_dir).rglob("*.jsonl")
            if p.is_file() and not p.is_symlink()
        ]
        claude_files.sort(key=lambda p: (_file_mtime(p), str(p)))
        c_state = ClaudeDedupState()
        for p in claude_files:
            if _file_mtime(p) < day_start_ts:
                stats["files_skipped_mtime"] += 1
                continue
            stats["files_scanned"] += 1
            ingest_claude_file_into_state(p, c_state, day=clean_day, uuid_role_map=uuid_role_map, stats=stats)
        raw_rows.extend(_claude_rows_from_state(c_state, day=clean_day, host=host, stats=stats))

    if codex_dir is not None and Path(codex_dir).is_dir():
        codex_files = [
            p for p in Path(codex_dir).rglob("*.jsonl")
            if p.is_file() and not p.is_symlink()
        ]
        codex_files.sort(key=lambda p: (_file_mtime(p), str(p)))
        seen_codex: set[tuple[Any, ...]] = set()
        for p in codex_files:
            if _file_mtime(p) < day_start_ts:
                stats["files_skipped_mtime"] += 1
                continue
            stats["files_scanned"] += 1
            raw_rows.extend(
                parse_codex_jsonl(
                    p, day=clean_day, host=host, uuid_role_map=uuid_role_map, seen_usage_keys=seen_codex, stats=stats
                )
            )

    if agy_dir is not None and Path(agy_dir).is_dir():
        agy_files = [
            p for p in Path(agy_dir).rglob("*")
            if p.is_file() and not p.is_symlink() and p.suffix in (".json", ".jsonl")
        ]
        agy_files.sort(key=lambda p: (_file_mtime(p), str(p)))
        for p in agy_files:
            if _file_mtime(p) < day_start_ts:
                stats["files_skipped_mtime"] += 1
                continue
            stats["files_scanned"] += 1
            raw_rows.extend(parse_agy_session(p, day=clean_day, host=host, uuid_role_map=uuid_role_map, stats=stats))

    rows = aggregate_usage_rows(raw_rows, stats=stats)
    return {
        "day": clean_day,
        "timezone": "Asia/Bangkok",
        "host": sanitize_token(host, stats=stats),
        "files_scanned": stats["files_scanned"],
        "files_skipped_mtime": stats["files_skipped_mtime"],
        "rejected_tokens": stats["rejected_tokens"],
        "uuid_roles_loaded": len(uuid_role_map),
        "rows": rows,
    }


def _is_missing_table_error(exc: BaseException) -> bool:
    """Return True when Postgres/SQLite reports that a cawo rollup table does not exist yet."""
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if getattr(cur, "sqlstate", None) == "42P01" or type(cur).__name__ == "UndefinedTable":
            return True
        msg = str(cur).lower()
        for tbl in ("cawo_usage_daily", "cawo_runner_fit_daily"):
            if tbl in msg and ("does not exist" in msg or "no such table" in msg or "undefined table" in msg):
                return True
        if "no such table" in msg:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--day", required=True, help="Asia/Bangkok (UTC+7) day YYYY-MM-DD")
    ap.add_argument("--host", default="", help="Host key (defaults to lib.config.self_host)")
    ap.add_argument("--claude-dir", type=Path, default=Path.home() / ".claude" / "projects")
    ap.add_argument("--codex-dir", type=Path, default=Path.home() / ".codex" / "sessions")
    ap.add_argument("--agy-dir", type=Path, default=ROOT / "state" / "agy-sessions")
    ap.add_argument("--locks-dir", type=Path, default=_default_locks_dir(), help="Directory holding <role>-<sid>.uuid lock files")
    ap.add_argument("--skip-runner-fit", action="store_true", help="Skip reading runner_fit events from hub")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print counts only (default)")
    mode.add_argument("--write", action="store_true", help="Upsert rows into existing public.cawo_usage_daily and public.cawo_runner_fit_daily")
    args = ap.parse_args(argv)

    try:
        host = args.host.strip() or _default_host()
        result = collect_usage_for_day(
            day=args.day,
            host=host,
            claude_dir=args.claude_dir,
            codex_dir=args.codex_dir,
            agy_dir=args.agy_dir,
            locks_dir=args.locks_dir,
        )
        result["mode"] = "write" if args.write else "dry-run"
        if args.write:
            try:
                with db.get_conn() as conn:
                    conn.execute("SELECT 1 FROM public.cawo_usage_daily LIMIT 0")
                    conn.execute("SELECT 1 FROM public.cawo_runner_fit_daily LIMIT 0")
                    rf_rows = [] if args.skip_runner_fit else collect_runner_fit_for_day(conn, day=result["day"])
                    result["runner_fit_rows"] = rf_rows
                    result["rows_written"] = upsert_usage_rows(conn, result["rows"])
                    result["runner_fit_rows_written"] = upsert_runner_fit_rows(conn, rf_rows)
            except Exception as exc:  # noqa: BLE001
                if _is_missing_table_error(exc):
                    print(
                        "ERROR: table public.cawo_usage_daily (or public.cawo_runner_fit_daily) does not exist yet. "
                        "Apply docs/design/cawo-usage-ddl.sql via scripts/hub/apply-ddl.sh "
                        "(requires CEO card) before running --write.",
                        file=sys.stderr,
                    )
                    return 3
                raise
        else:
            if args.skip_runner_fit:
                result["runner_fit_rows"] = None
            else:
                try:
                    with db.get_conn() as conn:
                        result["runner_fit_rows"] = collect_runner_fit_for_day(conn, day=result["day"])
                except Exception:  # noqa: BLE001 — dry-run of local logs stays usable if hub unreachable
                    result["runner_fit_rows"] = None
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (db.HubUnavailable, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
