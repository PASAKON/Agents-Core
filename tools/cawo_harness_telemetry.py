#!/usr/bin/env python3
"""Read-only normalized harness error-rate telemetry (D012 P1, Q-20270102-1022-7b80).

Computes ``errors_per_1000_calls`` per ``(harness, model, job_type)`` and harness-level
``harness_summaries`` per ``(harness, job_type)`` with explicit ``rate_reason``
(``"measured"`` vs ``"not_measured"``), ``low_sample_under_30_calls`` flags, and
CAWO §A's closed 10-class diagnosis taxonomy (plus ``unclassified`` — never guessed into
``model_behavior``).

Counts strictly from one canonical JSONL file per conversation (e.g.
``transcript_full.jsonl`` for AGY, skipping summary and chunk copies), never invents
tool calls for error-only records, keeps ``"unknown"`` model separate and visible,
and tracks secondary error/refusal signals separately in ``other_error_signals``.
Zero writes to source transcripts, zero prompt prose, zero customer PII, zero secrets.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

ERROR_TAXONOMY: tuple[str, ...] = (
    "wrong_role",
    "missing_memory",
    "stale_knowledge",
    "chat_truncation",
    "hook_dropped",
    "unsupported_feature",
    "wrong_routing",
    "model_behavior",
    "permission",
    "quota",
)
LOW_SAMPLE_THRESHOLD = 30
ALLOWED_OUT_ROOTS: tuple[Path, ...] = (
    Path("/tmp"),
    Path("/opt/MoonieXHQ/Work"),
)
SUPPORTED_TIMEZONES: tuple[str, ...] = ("UTC", "Asia/Bangkok")

ERROR_COUNTING_RULES: dict[str, str] = {
    "agy": (
        "tool_calls = len(rec['tool_calls']) (or int fixture); "
        "error_calls = 1 when status == 'ERROR' (or explicit int error_calls); "
        "error records without tool_calls add 0 to tool_calls"
    ),
    "claude": (
        "tool_calls = count of message.content tool_use blocks on type=='assistant' (or flat fixture); "
        "error_calls = count of message.content tool_result blocks with is_error===true on type=='user', "
        "or type=='error'/status in ('ERROR','FAILED') (or explicit int error_calls); "
        "error records without tool_calls add 0 to tool_calls"
    ),
    "codex": (
        "tool_calls = 1 on response_item payload.type in (function_call, custom_tool_call, "
        "local_shell_call, mcp_tool_call) or item.completed item.type in (command_execution, "
        "mcp_tool_call, function_call) (or flat fixture); "
        "error_calls = 1 on status in ('ERROR','FAILED'), type in ('error','turn.failed'), "
        "item.status=='failed', or non-zero exit_code on command_execution/call output "
        "(or explicit int error_calls); error records without tool_calls add 0 to tool_calls"
    ),
    "other_error_signals": (
        "Secondary non-primary error/refusal signals (AGY non-ERROR status FAILED/REFUSED/DENIED, "
        "is_error==true, non-empty error/error_message, non-zero exit_code, or denial-prefixed "
        "GENERIC output; Codex non-empty error field outside primary error conditions). "
        "Tracked separately and never added to error_calls or tool_calls."
    ),
    "rate_rule": (
        "errors_per_1000_calls = round(error_calls * 1000.0 / tool_calls, 2) with rate_reason='measured' "
        "only when tool_calls > 0 and error attribution is measured for that bucket; otherwise null "
        "with rate_reason='not_measured' (including known-model buckets when errors in the same "
        "(harness, job_type) lack a model field or AGY uses split PLANNER_RESPONSE/GENERIC schema). "
        "See harness_summaries for cross-model totals per (harness, job_type)."
    ),
}

_CODEX_CALL_PAYLOAD_TYPES: frozenset[str] = frozenset({
    "function_call",
    "custom_tool_call",
    "local_shell_call",
    "mcp_tool_call",
})
_CODEX_CALL_OUTPUT_TYPES: frozenset[str] = frozenset({
    "function_call_output",
    "custom_tool_call_output",
})
_CODEX_ITEM_CALL_TYPES: frozenset[str] = frozenset({
    "command_execution",
    "mcp_tool_call",
    "function_call",
})
_REFUSAL_CONTENT_PREFIXES: tuple[str, ...] = (
    "refused:",
    "error:",
    "permission denied",
    "command denied",
    "tool call denied",
    "pre-tool",
    "blocked by",
)

_SCRUB_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bBearer\s+\S+", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}"),
    re.compile(r"\bya29\.[A-Za-z0-9._-]+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"https?://[^\s\"'<>]+\?[^\s\"'<>]*(?:token|key|sig|secret|auth|code|jwt)=", re.IGNORECASE),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"(?:\+66|(?<!\d)0)[689]\d[- ]?\d{3}[- ]?\d{4}(?!\d)"),
    re.compile(r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_.]{3,}"),
    re.compile(r"(?<!\d)\d{8,20}(?!\d)"),
)

_CAUSE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("quota", ("quota", "rate limit", "rate_limit", "429", "resource_exhausted", "weekly limit", "usage limit", "limit reached")),
    ("permission", ("permission", "denied", "forbidden", "403", "allow-list", "allowlist", "not permitted", "operator_only", "sandbox", "unauthorized", "401", "refused", "blocked by", "pre-tool")),
    ("chat_truncation", ("truncat", "context length", "context_length", "max tokens", "token limit", "compacted", "cutoff", "too long")),
    ("hook_dropped", ("hook_dropped", "hook dropped", "sessionstart", "pretooluse", "posttooluse", "pointer not injected")),
    ("unsupported_feature", ("unsupported", "not supported", "no such tool", "unknown flag", "not implemented")),
    ("wrong_role", ("wrong role", "wrong_role", "role mismatch", "two org identities")),
    ("missing_memory", ("missing memory", "missing_memory", "memory not found", "no handoff")),
    ("stale_knowledge", ("stale", "outdated", "kit stale", "expired cache")),
    ("wrong_routing", ("wrong routing", "wrong_routing", "wrong host", "wrong room", "misrouted")),
)


def _resolve_tz(tz_name: str) -> tzinfo:
    if tz_name == "UTC":
        return timezone.utc
    if tz_name == "Asia/Bangkok":
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo("Asia/Bangkok")
        except Exception:
            return timezone(timedelta(hours=7))
    raise ValueError(f"unsupported_timezone:{tz_name}")


def sanitize_error_signal(raw: Any) -> str:
    """Scrub secret/PII shapes before in-memory classification; never emitted in output."""
    text = str(raw or "")
    for pat in _SCRUB_PATTERNS:
        text = pat.sub("<REDACTED>", text)
    return text


def classify_error_cause(error_text: Any, explicit_class: str = "") -> str:
    """Map error signals to CAWO §A's closed 10-class taxonomy or ``unclassified``."""
    exp = str(explicit_class or "").strip().lower()
    if exp in ERROR_TAXONOMY:
        return exp
    cleaned = sanitize_error_signal(error_text).lower()
    if not cleaned:
        return "unclassified"
    for cause, keywords in _CAUSE_RULES:
        if any(kw in cleaned for kw in keywords):
            return cause
    return "unclassified"


def _extract_error_text(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        for key in ("message", "error", "detail", "reason", "text"):
            if raw.get(key):
                return _extract_error_text(raw[key])
        return ""
    if isinstance(raw, list):
        parts = [_extract_error_text(item) for item in raw]
        return " ".join(p for p in parts if p)
    return ""


def _is_non_zero_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val != 0


def _record_date(rec: dict[str, Any], tz_obj: tzinfo) -> str:
    for key in ("created_at", "timestamp", "ts", "created_at_utc"):
        val = rec.get(key)
        if not isinstance(val, str):
            continue
        s = val.strip()
        if not s:
            continue
        if len(s) == 10 and s[4:5] == "-" and s[7:8] == "-":
            try:
                datetime.strptime(s, "%Y-%m-%d")
                return s
            except ValueError:
                continue
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz_obj).strftime("%Y-%m-%d")
    return ""


def _extract_counts(
    rec: dict[str, Any],
    default_harness: str,
) -> tuple[str, str, str, int, int, list[str], int, list[str], str]:
    """Return ``(harness, model, job_type, calls, errors, causes, other_errors, other_causes, rec_type)``."""
    harness = str(rec.get("harness") or rec.get("runner") or default_harness).strip().lower() or default_harness
    job_type = str(rec.get("job_type") or "general").strip() or "general"
    rec_type = str(rec.get("type") or "").strip().lower()
    status = str(rec.get("status") or rec.get("outcome") or "").strip().upper()
    explicit_class = str(rec.get("error_class") or rec.get("cause_class") or "").strip().lower()
    raw_tc = rec.get("tool_calls")
    raw_err_count = rec.get("error_calls")

    calls = 0
    errors = 0
    causes: list[str] = []
    other_errors = 0
    other_causes: list[str] = []

    if harness == "claude":
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        model = str(msg.get("model") or rec.get("model") or "unknown").strip() or "unknown"
        content = msg.get("content")
        err_payload = _extract_error_text(rec.get("error") or rec.get("error_message") or "")

        if rec_type == "assistant" and isinstance(content, list):
            calls = sum(1 for b in content if isinstance(b, dict) and b.get("type") == "tool_use")
        elif isinstance(raw_tc, list):
            calls = len(raw_tc)
        elif isinstance(raw_tc, int) and not isinstance(raw_tc, bool):
            calls = max(0, raw_tc)
        elif rec_type in ("tool_call", "function_call", "tool_use"):
            calls = 1

        if isinstance(raw_err_count, int) and not isinstance(raw_err_count, bool):
            errors = max(0, raw_err_count)
            if errors > 0:
                causes.extend([classify_error_cause(err_payload, explicit_class)] * errors)
        elif rec_type == "user" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error") is True:
                    errors += 1
                    b_text = _extract_error_text(b.get("content")) or err_payload
                    causes.append(classify_error_cause(b_text, explicit_class))
        elif rec_type == "error" or status in ("ERROR", "FAILED") or rec.get("is_error") is True or bool(err_payload):
            errors = 1
            causes.append(classify_error_cause(err_payload, explicit_class))

        return harness, model, job_type, calls, errors, causes, other_errors, other_causes, rec_type

    if harness == "codex":
        pay = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
        itm = rec.get("item") if isinstance(rec.get("item"), dict) else {}
        model = str(rec.get("model") or pay.get("model") or "unknown").strip() or "unknown"
        pay_type = str(pay.get("type") or "").strip().lower()
        itm_type = str(itm.get("type") or "").strip().lower()
        itm_status = str(itm.get("status") or "").strip().upper()
        err_payload = _extract_error_text(
            rec.get("error") or rec.get("error_message") or pay.get("error") or itm.get("error") or ""
        )
        exit_code = rec.get("exit_code")
        if exit_code is None:
            exit_code = itm.get("exit_code")
        if exit_code is None:
            exit_code = pay.get("exit_code")

        if isinstance(raw_tc, list):
            calls = len(raw_tc)
        elif isinstance(raw_tc, int) and not isinstance(raw_tc, bool):
            calls = max(0, raw_tc)
        elif rec_type == "response_item" and pay_type in _CODEX_CALL_PAYLOAD_TYPES:
            calls = 1
        elif rec_type == "item.completed" and itm_type in _CODEX_ITEM_CALL_TYPES:
            calls = 1
        elif rec_type in ("tool_call", "function_call", "tool_use"):
            calls = 1

        if isinstance(raw_err_count, int) and not isinstance(raw_err_count, bool):
            errors = max(0, raw_err_count)
            if errors > 0:
                causes.extend([classify_error_cause(err_payload, explicit_class)] * errors)
        elif (
            status in ("ERROR", "FAILED")
            or rec_type in ("error", "turn.failed")
            or itm_status == "FAILED"
            or rec.get("is_error") is True
            or (itm_type == "command_execution" and _is_non_zero_int(exit_code))
            or (rec_type == "response_item" and pay_type in _CODEX_CALL_OUTPUT_TYPES and _is_non_zero_int(exit_code))
        ):
            errors = 1
            causes.append(classify_error_cause(err_payload, explicit_class))
        elif err_payload:
            other_errors = 1
            other_causes.append(classify_error_cause(err_payload, explicit_class))

        return harness, model, job_type, calls, errors, causes, other_errors, other_causes, rec_type

    if harness == "agy":
        model = str(rec.get("model") or "unknown").strip() or "unknown"
        err_payload = _extract_error_text(rec.get("error") or rec.get("error_message") or "")

        if isinstance(raw_tc, list):
            calls = len(raw_tc)
        elif isinstance(raw_tc, int) and not isinstance(raw_tc, bool):
            calls = max(0, raw_tc)
        elif rec_type in ("tool_call", "function_call", "tool_use"):
            calls = 1

        if isinstance(raw_err_count, int) and not isinstance(raw_err_count, bool):
            errors = max(0, raw_err_count)
            if errors > 0:
                causes.extend([classify_error_cause(err_payload, explicit_class)] * errors)
        elif status == "ERROR":
            errors = 1
            causes.append(classify_error_cause(err_payload, explicit_class))
        else:
            # Track secondary error/refusal signals separately without inflating error_calls or tool_calls.
            raw_content = rec.get("content")
            content_head = raw_content.strip()[:80].lower() if isinstance(raw_content, str) else ""
            is_refusal_prefix = (
                rec_type == "generic"
                and not content_head.startswith("showing lines ")
                and content_head.startswith(_REFUSAL_CONTENT_PREFIXES)
            )
            if (
                status in ("FAILED", "REFUSED", "DENIED")
                or rec.get("is_error") is True
                or bool(err_payload)
                or _is_non_zero_int(rec.get("exit_code"))
                or is_refusal_prefix
            ):
                other_errors = 1
                sig_text = err_payload or (content_head if is_refusal_prefix else "")
                other_causes.append(classify_error_cause(sig_text, explicit_class))

        return harness, model, job_type, calls, errors, causes, other_errors, other_causes, rec_type

    # Default / delegation harness fallback — still never invents tool calls on error-only records.
    model = str(rec.get("model") or "unknown").strip() or "unknown"
    err_payload = _extract_error_text(rec.get("error") or rec.get("error_message") or "")
    if isinstance(raw_tc, list):
        calls = len(raw_tc)
    elif isinstance(raw_tc, int) and not isinstance(raw_tc, bool):
        calls = max(0, raw_tc)
    elif rec_type in ("tool_call", "function_call", "tool_use", "delegation_attempt"):
        calls = 1
    elif default_harness == "delegation" and rec_type != "error":
        calls = 1

    if isinstance(raw_err_count, int) and not isinstance(raw_err_count, bool):
        errors = max(0, raw_err_count)
        if errors > 0:
            causes.extend([classify_error_cause(err_payload, explicit_class)] * errors)
    elif rec.get("is_error") is True or status in ("ERROR", "FAILED", "REFUSED", "DENIED") or bool(err_payload):
        errors = 1
        causes.append(classify_error_cause(err_payload, explicit_class))

    return harness, model, job_type, calls, errors, causes, other_errors, other_causes, rec_type


def _iter_jsonl_files(root_dir: Path | None, default_harness: str) -> list[Path]:
    if root_dir is None or not root_dir.exists() or root_dir.is_symlink():
        return []
    if root_dir.is_file():
        return [root_dir]

    candidates: list[Path] = []
    seen_resolved: set[Path] = set()
    for sub, dirnames, filenames in os.walk(root_dir, followlinks=False):
        dirnames.sort()
        sub_path = Path(sub)
        for fn in sorted(filenames):
            if not fn.endswith(".jsonl"):
                continue
            fp = sub_path / fn
            if fp.is_symlink() or not fp.is_file():
                continue
            resolved = fp.resolve()
            if resolved in seen_resolved:
                continue
            seen_resolved.add(resolved)
            candidates.append(fp)

    if default_harness == "agy":
        full_files = [p for p in candidates if p.name == "transcript_full.jsonl"]
        if full_files:
            return sorted(full_files)
        non_chunk: list[Path] = []
        for p in candidates:
            rel_parts = [part.lower() for part in p.relative_to(root_dir).parts]
            if "chunks" in rel_parts or "steps" in rel_parts or p.name.lower().startswith("chunk"):
                continue
            non_chunk.append(p)
        transcript_files = [p for p in non_chunk if p.name == "transcript.jsonl"]
        if transcript_files:
            return sorted(transcript_files)
        return sorted(non_chunk)

    if default_harness in ("claude", "codex"):
        canonical: list[Path] = []
        for p in candidates:
            rel_parts = [part.lower() for part in p.relative_to(root_dir).parts]
            if "chunks" in rel_parts or "steps" in rel_parts or "subagents" in rel_parts:
                continue
            if p.name.lower().startswith("chunk"):
                continue
            canonical.append(p)
        return sorted(canonical)

    return sorted(candidates)


def _ordered_causes(cause_map: dict[str, int]) -> dict[str, int]:
    return {
        k: cause_map[k]
        for k in (*ERROR_TAXONOMY, "unclassified")
        if cause_map.get(k, 0) > 0
    }


def validate_out_path(out_path: str | Path) -> Path:
    raw = Path(out_path)
    if raw.is_symlink():
        raise ValueError("path_denied")
    resolved = raw.resolve()
    if not any(resolved.is_relative_to(a.resolve()) for a in ALLOWED_OUT_ROOTS):
        raise ValueError("path_denied")
    return resolved


def collect_telemetry(
    *,
    agy_dir: Path | None = None,
    codex_dir: Path | None = None,
    claude_dir: Path | None = None,
    delegation_log: Path | None = None,
    date_filter: str | None = None,
    tz_name: str = "UTC",
) -> dict[str, Any]:
    """Read local/fixture JSONL sources strictly read-only and compute normalized error rates."""
    tz_obj = _resolve_tz(tz_name)
    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    summary_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    unattributed_error_keys: set[tuple[str, str]] = set()
    agy_split_schema_keys: set[tuple[str, str]] = set()
    skipped_bad_lines = 0
    files_read = 0

    sources: tuple[tuple[str, Path | None], ...] = (
        ("agy", agy_dir),
        ("codex", codex_dir),
        ("claude", claude_dir),
        ("delegation", delegation_log),
    )
    for default_harness, src_path in sources:
        for fp in _iter_jsonl_files(src_path, default_harness):
            files_read += 1
            file_saw_planner = False
            file_saw_generic = False
            file_job_types: set[str] = set()
            with fp.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        rec = json.loads(stripped)
                    except json.JSONDecodeError:
                        skipped_bad_lines += 1
                        continue
                    if not isinstance(rec, dict):
                        continue
                    if date_filter and _record_date(rec, tz_obj) != date_filter:
                        continue
                    (
                        harness,
                        model,
                        job_type,
                        calls,
                        errors,
                        causes,
                        other_errors,
                        other_causes,
                        rec_type,
                    ) = _extract_counts(rec, default_harness)

                    if harness == "agy":
                        if rec_type == "planner_response":
                            file_saw_planner = True
                            file_job_types.add(job_type)
                        elif rec_type == "generic":
                            file_saw_generic = True

                    if calls == 0 and errors == 0 and other_errors == 0:
                        continue

                    bkey = (harness, model, job_type)
                    bucket = buckets.setdefault(
                        bkey,
                        {"tool_calls": 0, "error_calls": 0, "causes": {}, "other_error_signals": 0, "other_causes": {}},
                    )
                    bucket["tool_calls"] += calls
                    bucket["error_calls"] += errors
                    bucket["other_error_signals"] += other_errors
                    for cause in causes:
                        bucket["causes"][cause] = bucket["causes"].get(cause, 0) + 1
                    for cause in other_causes:
                        bucket["other_causes"][cause] = bucket["other_causes"].get(cause, 0) + 1

                    skey = (harness, job_type)
                    sb = summary_buckets.setdefault(
                        skey,
                        {
                            "models": set(),
                            "tool_calls": 0,
                            "error_calls": 0,
                            "causes": {},
                            "other_error_signals": 0,
                            "other_causes": {},
                        },
                    )
                    sb["models"].add(model)
                    sb["tool_calls"] += calls
                    sb["error_calls"] += errors
                    sb["other_error_signals"] += other_errors
                    for cause in causes:
                        sb["causes"][cause] = sb["causes"].get(cause, 0) + 1
                    for cause in other_causes:
                        sb["other_causes"][cause] = sb["other_causes"].get(cause, 0) + 1

                    if model == "unknown" and errors > 0:
                        unattributed_error_keys.add(skey)

            if file_saw_planner and file_saw_generic:
                for jt in file_job_types:
                    agy_split_schema_keys.add(("agy", jt))

    rows: list[dict[str, Any]] = []
    for (harness, model, job_type) in sorted(buckets.keys()):
        b = buckets[(harness, model, job_type)]
        tc = int(b["tool_calls"])
        ec = int(b["error_calls"])
        other_ec = int(b["other_error_signals"])
        skey = (harness, job_type)
        unattributed_for_known = (
            model != "unknown"
            and ec == 0
            and (skey in unattributed_error_keys or skey in agy_split_schema_keys)
        )
        if tc > 0 and not unattributed_for_known:
            rate: float | None = round(ec * 1000.0 / tc, 2)
            rate_reason = "measured"
        else:
            rate = None
            rate_reason = "not_measured"
        low_sample = tc < LOW_SAMPLE_THRESHOLD
        rows.append({
            "date": date_filter or "all",
            "harness": harness,
            "model": model,
            "job_type": job_type,
            "tool_calls": tc,
            "error_calls": ec,
            "errors_per_1000_calls": rate,
            "rate_reason": rate_reason,
            "low_sample": low_sample,
            "sample_note": "low_sample_under_30_calls" if low_sample else None,
            "errors_by_cause_class": _ordered_causes(b["causes"]),
            "other_error_signals": other_ec,
            "other_errors_by_cause_class": _ordered_causes(b["other_causes"]),
        })

    harness_summaries: list[dict[str, Any]] = []
    for (harness, job_type) in sorted(summary_buckets.keys()):
        sb = summary_buckets[(harness, job_type)]
        tc = int(sb["tool_calls"])
        ec = int(sb["error_calls"])
        other_ec = int(sb["other_error_signals"])
        if tc > 0:
            rate = round(ec * 1000.0 / tc, 2)
            rate_reason = "measured"
        else:
            rate = None
            rate_reason = "not_measured"
        low_sample = tc < LOW_SAMPLE_THRESHOLD
        harness_summaries.append({
            "date": date_filter or "all",
            "harness": harness,
            "job_type": job_type,
            "models_seen": sorted(sb["models"]),
            "tool_calls": tc,
            "error_calls": ec,
            "errors_per_1000_calls": rate,
            "rate_reason": rate_reason,
            "low_sample": low_sample,
            "sample_note": "low_sample_under_30_calls" if low_sample else None,
            "errors_by_cause_class": _ordered_causes(sb["causes"]),
            "other_error_signals": other_ec,
            "other_errors_by_cause_class": _ordered_causes(sb["other_causes"]),
        })

    return {
        "schema_version": "1.1",
        "date_filter": date_filter or "all",
        "date_timezone": tz_name,
        "files_read": files_read,
        "skipped_bad_lines": skipped_bad_lines,
        "taxonomy": list(ERROR_TAXONOMY) + ["unclassified"],
        "error_counting_rules": ERROR_COUNTING_RULES,
        "rows": rows,
        "harness_summaries": harness_summaries,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--agy-dir", type=Path, default=None)
    ap.add_argument("--codex-dir", type=Path, default=None)
    ap.add_argument("--claude-dir", type=Path, default=None)
    ap.add_argument("--delegation-log", type=Path, default=None)
    ap.add_argument("--date", default=None, help="Filter records by YYYY-MM-DD")
    ap.add_argument("--tz", choices=SUPPORTED_TIMEZONES, default="UTC", help="Timezone for --date filtering")
    ap.add_argument("--out", type=Path, default=None, help="Optional output path under /tmp or /opt/MoonieXHQ/Work/")
    args = ap.parse_args(argv)

    safe_out: Path | None = None
    if args.out is not None:
        try:
            safe_out = validate_out_path(args.out)
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2

    report = collect_telemetry(
        agy_dir=args.agy_dir,
        codex_dir=args.codex_dir,
        claude_dir=args.claude_dir,
        delegation_log=args.delegation_log,
        date_filter=args.date,
        tz_name=args.tz,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if safe_out is not None:
        safe_out.parent.mkdir(parents=True, exist_ok=True)
        safe_out.write_text(rendered, encoding="utf-8")
        os.chmod(safe_out, 0o644)
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
