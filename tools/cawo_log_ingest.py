#!/usr/bin/env python3
"""Counts-only daily usage & runner_fit rollup ingest for CAWO (#184 Phase 1).

Design: docs/plans/cawo-184-phase1-design.md.
- Reads Claude Code JSONL, Codex JSONL, and AGY session JSON/transcript logs read-only in memory.
- Keeps ONLY the numeric count columns of `public.cawo_usage_daily` (and `public.cawo_runner_fit_daily`).
- Message bodies, prompts, arguments, and error texts are NEVER stored, logged, or hashed.
- Missing metrics stay `None` (SQL NULL = "not measured"), never `0`.
- Every text token is validated against `^[A-Za-z0-9._:/@-]{1,64}$`; invalid tokens become `'unknown'`
  and increment `rejected_tokens`.
- Default mode is `--dry-run` (prints counts JSON). `--write` upserts rows into existing tables only;
  this tool never runs DDL or creates tables.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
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

TOKEN_RE = re.compile(r"^[A-Za-z0-9._:/@-]{1,64}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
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


def sanitize_token(raw: Any, *, strict: bool = False, stats: dict[str, int] | None = None) -> str:
    """Validate text against DDL regex `^[A-Za-z0-9._:/@-]{1,64}$`."""
    val = str(raw or "").strip()
    if TOKEN_RE.fullmatch(val):
        return val
    if strict:
        raise ValueError(f"invalid_token: rejected by DDL pattern")
    if stats is not None:
        stats["rejected_tokens"] = stats.get("rejected_tokens", 0) + 1
    return "unknown"


def validate_day(day: str) -> str:
    clean = str(day or "").strip()
    if not DAY_RE.fullmatch(clean):
        raise ValueError("invalid_day: expected YYYY-MM-DD")
    datetime.strptime(clean, "%Y-%m-%d")
    return clean


def role_from_session_name(path: Path) -> str:
    """Infer role strictly from session/file path prefix (never reads content)."""
    candidates = (path.stem.lower(), path.parent.name.lower())
    for cand in candidates:
        for prefix in ROLE_PREFIXES:
            if cand == prefix or cand.startswith(prefix + "-") or cand.startswith(prefix + "_"):
                return "coo" if prefix == "cos" else prefix
    return "unknown"


def _event_day(obj: Mapping[str, Any], fallback_day: str) -> str:
    raw = obj.get("timestamp") or obj.get("ts") or obj.get("created_at") or obj.get("createdAt")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        ts = float(raw) / 1000.0 if float(raw) > 1e12 else float(raw)
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    if isinstance(raw, str) and len(raw) >= 10:
        cand = raw[:10]
        if DAY_RE.fullmatch(cand):
            return cand
    return fallback_day


def _file_mtime_day(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")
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
    tool_name: str | None,
    turn_idx: int,
    errored_turns: dict[str, int],
) -> int:
    if not tool_name:
        return 0
    prev_err_turn = errored_turns.get(tool_name)
    if prev_err_turn is not None and 0 < (turn_idx - prev_err_turn) <= 3:
        del errored_turns[tool_name]
        return 1
    return 0


def parse_claude_jsonl(
    path: Path,
    *,
    day: str,
    host: str,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Parse one Claude Code JSONL session log into nullable count rows (zero text kept)."""
    role = sanitize_token(role_from_session_name(path), stats=stats)
    safe_host = sanitize_token(host, stats=stats)
    fallback_day = _file_mtime_day(path)
    by_model: dict[str, dict[str, int | None]] = {}
    tool_id_to_name: dict[str, str] = {}
    errored_turns: dict[str, int] = {}
    turn_idx = 0
    current_model: str | None = None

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

            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            model_raw = msg.get("model") or obj.get("model")
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
            if usage is None and isinstance(obj.get("usage"), dict):
                usage = obj["usage"]

            rec_type = str(obj.get("type") or msg.get("role") or "").strip().lower()
            is_assistant = rec_type == "assistant" or msg.get("role") == "assistant"
            if is_assistant or usage is not None:
                turn_idx += 1
                b = _bucket(model_raw)
                b["turns"] = _add_opt(b["turns"], 1)
                if usage is not None:
                    b["input_tokens"] = _add_opt(b["input_tokens"], _opt_nonneg_int(usage.get("input_tokens")))
                    b["output_tokens"] = _add_opt(b["output_tokens"], _opt_nonneg_int(usage.get("output_tokens")))
                    b["cache_read_tokens"] = _add_opt(
                        b["cache_read_tokens"],
                        _opt_nonneg_int(usage.get("cache_read_input_tokens") if "cache_read_input_tokens" in usage else usage.get("cache_read_tokens")),
                    )
                    b["cache_write_tokens"] = _add_opt(
                        b["cache_write_tokens"],
                        _opt_nonneg_int(usage.get("cache_creation_input_tokens") if "cache_creation_input_tokens" in usage else usage.get("cache_write_tokens")),
                    )

            if _is_rate_limit_event(obj):
                b = _bucket(model_raw)
                b["limit_hits"] = _add_opt(b["limit_hits"], 1)

            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use":
                        b = _bucket(model_raw)
                        b["tool_calls"] = _add_opt(b["tool_calls"], 1)
                        tname = str(block.get("name") or "").strip()[:64] or None
                        tid = str(block.get("id") or "").strip()
                        if tid and tname:
                            tool_id_to_name[tid] = tname
                        if _record_retry_tracker(tname, turn_idx, errored_turns):
                            b["retries"] = _add_opt(b["retries"], 1)
                    elif btype == "tool_result":
                        if block.get("is_error") is True:
                            b = _bucket(model_raw)
                            b["tool_errors"] = _add_opt(b["tool_errors"], 1)
                            tid = str(block.get("tool_use_id") or "").strip()
                            tname = tool_id_to_name.get(tid)
                            if tname:
                                errored_turns[tname] = turn_idx

    rows: list[dict[str, Any]] = []
    for model, metrics in by_model.items():
        rows.append({
            "day": day,
            "host": safe_host,
            "role": role,
            "runner": "claude",
            "model": model,
            **metrics,
        })
    return rows


def parse_codex_jsonl(
    path: Path,
    *,
    day: str,
    host: str,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Parse one Codex JSONL session log into nullable count rows (zero text kept)."""
    role = sanitize_token(role_from_session_name(path), stats=stats)
    safe_host = sanitize_token(host, stats=stats)
    fallback_day = _file_mtime_day(path)
    by_model: dict[str, dict[str, int | None]] = {}
    errored_turns: dict[str, int] = {}
    turn_idx = 0
    current_model: str | None = None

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
            if _event_day(obj, fallback_day) != day:
                continue

            if obj.get("model"):
                current_model = str(obj["model"])
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
            if payload.get("model"):
                current_model = str(payload["model"])

            ev_type = str(obj.get("type") or payload.get("type") or "").strip().lower()
            if ev_type == "token_count" or isinstance(payload.get("token_count"), dict):
                tc = payload.get("token_count") if isinstance(payload.get("token_count"), dict) else payload
                info = tc.get("info") if isinstance(tc.get("info"), dict) else tc
                usage = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else info
                if isinstance(usage, dict):
                    turn_idx += 1
                    b = _bucket(payload.get("model"))
                    b["turns"] = _add_opt(b["turns"], 1)
                    b["input_tokens"] = _add_opt(b["input_tokens"], _opt_nonneg_int(usage.get("input_tokens")))
                    b["output_tokens"] = _add_opt(b["output_tokens"], _opt_nonneg_int(usage.get("output_tokens")))
                    cache_read = usage.get("cached_input_tokens") if "cached_input_tokens" in usage else usage.get("cache_read_tokens")
                    b["cache_read_tokens"] = _add_opt(b["cache_read_tokens"], _opt_nonneg_int(cache_read))
                    b["cache_write_tokens"] = _add_opt(b["cache_write_tokens"], _opt_nonneg_int(usage.get("cache_write_tokens")))

            if _is_rate_limit_event(obj) or _is_rate_limit_event(payload):
                b = _bucket(payload.get("model"))
                b["limit_hits"] = _add_opt(b["limit_hits"], 1)

            if "exit_code" in payload or ev_type in ("tool_call", "function_call", "command_execution"):
                b = _bucket(payload.get("model"))
                tname = str(payload.get("tool") or payload.get("name") or "shell").strip()[:64]
                if ev_type in ("tool_call", "function_call", "command_execution"):
                    b["tool_calls"] = _add_opt(b["tool_calls"], 1)
                    if _record_retry_tracker(tname, turn_idx, errored_turns):
                        b["retries"] = _add_opt(b["retries"], 1)
                ec = payload.get("exit_code")
                if isinstance(ec, int) and not isinstance(ec, bool):
                    if ev_type not in ("tool_call", "function_call", "command_execution"):
                        b["tool_calls"] = _add_opt(b["tool_calls"], 1)
                    if ec != 0:
                        b["tool_errors"] = _add_opt(b["tool_errors"], 1)
                        errored_turns[tname] = turn_idx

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
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Parse one AGY session JSON or JSONL transcript into nullable count rows (zero text kept)."""
    role = sanitize_token(role_from_session_name(path), stats=stats)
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
        if obj.get("role"):
            role = sanitize_token(obj["role"], stats=stats)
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
    errored_turns: dict[str, int] = {}
    turn_idx = 0
    current_model: str | None = None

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
                    if _record_retry_tracker(tname, turn_idx, errored_turns):
                        b["retries"] = _add_opt(b["retries"], 1)
                    if tc.get("status") == "ERROR" or tc.get("is_error") is True:
                        b["tool_errors"] = _add_opt(b["tool_errors"], 1)
                        if tname:
                            errored_turns[tname] = turn_idx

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


def collect_usage_for_day(
    *,
    day: str,
    host: str,
    claude_dir: Path | None = None,
    codex_dir: Path | None = None,
    agy_dir: Path | None = None,
) -> dict[str, Any]:
    """Scan configured log dirs read-only in memory and return aggregated count rows."""
    clean_day = validate_day(day)
    stats = {"rejected_tokens": 0, "files_scanned": 0}
    raw_rows: list[dict[str, Any]] = []

    if claude_dir is not None and Path(claude_dir).is_dir():
        for p in sorted(Path(claude_dir).rglob("*.jsonl")):
            if p.is_file() and not p.is_symlink():
                stats["files_scanned"] += 1
                raw_rows.extend(parse_claude_jsonl(p, day=clean_day, host=host, stats=stats))
    if codex_dir is not None and Path(codex_dir).is_dir():
        for p in sorted(Path(codex_dir).rglob("*.jsonl")):
            if p.is_file() and not p.is_symlink():
                stats["files_scanned"] += 1
                raw_rows.extend(parse_codex_jsonl(p, day=clean_day, host=host, stats=stats))
    if agy_dir is not None and Path(agy_dir).is_dir():
        for p in sorted(Path(agy_dir).rglob("*")):
            if p.is_file() and not p.is_symlink() and p.suffix in (".json", ".jsonl"):
                stats["files_scanned"] += 1
                raw_rows.extend(parse_agy_session(p, day=clean_day, host=host, stats=stats))

    rows = aggregate_usage_rows(raw_rows, stats=stats)
    return {
        "day": clean_day,
        "host": sanitize_token(host, stats=stats),
        "files_scanned": stats["files_scanned"],
        "rejected_tokens": stats["rejected_tokens"],
        "rows": rows,
    }


def _is_missing_table_error(exc: BaseException) -> bool:
    """Return True when Postgres/SQLite reports that cawo_usage_daily does not exist yet."""
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if getattr(cur, "sqlstate", None) == "42P01" or type(cur).__name__ == "UndefinedTable":
            return True
        msg = str(cur).lower()
        if "cawo_usage_daily" in msg and ("does not exist" in msg or "no such table" in msg or "undefined table" in msg):
            return True
        if "no such table" in msg or "relation \"public.cawo_usage_daily\" does not exist" in msg:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--day", required=True, help="UTC day YYYY-MM-DD")
    ap.add_argument("--host", default="", help="Host key (defaults to lib.config.self_host)")
    ap.add_argument("--claude-dir", type=Path, default=Path.home() / ".claude" / "projects")
    ap.add_argument("--codex-dir", type=Path, default=Path.home() / ".codex" / "sessions")
    ap.add_argument("--agy-dir", type=Path, default=ROOT / "state" / "agy-sessions")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print counts only (default)")
    mode.add_argument("--write", action="store_true", help="Upsert rows into existing public.cawo_usage_daily")
    args = ap.parse_args(argv)

    try:
        host = args.host.strip() or _default_host()
        result = collect_usage_for_day(
            day=args.day,
            host=host,
            claude_dir=args.claude_dir,
            codex_dir=args.codex_dir,
            agy_dir=args.agy_dir,
        )
        result["mode"] = "write" if args.write else "dry-run"
        if args.write:
            try:
                with db.get_conn() as conn:
                    conn.execute("SELECT 1 FROM public.cawo_usage_daily LIMIT 0")
                    result["rows_written"] = upsert_usage_rows(conn, result["rows"])
            except Exception as exc:  # noqa: BLE001
                if _is_missing_table_error(exc):
                    print(
                        "ERROR: table public.cawo_usage_daily does not exist yet. "
                        "Apply docs/design/cawo-usage-ddl.sql via scripts/hub/apply-ddl.sh "
                        "(requires CEO card) before running --write.",
                        file=sys.stderr,
                    )
                    return 3
                raise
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
