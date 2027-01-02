#!/usr/bin/env python3
"""Read-only normalized harness error-rate telemetry (D012 P1, Q-20270102-1022-7b80).

Computes ``errors_per_1000_calls`` per ``(harness, model, job_type)`` with explicit
``low_sample_under_30_calls`` flags and CAWO §A's closed 10-class diagnosis taxonomy
(plus ``unclassified`` — never guessed into ``model_behavior``). Zero writes to source
transcripts, zero prompt prose, zero customer PII, zero secrets in output.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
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
    ("permission", ("permission", "denied", "forbidden", "403", "allow-list", "allowlist", "not permitted", "operator_only", "sandbox", "unauthorized", "401")),
    ("chat_truncation", ("truncat", "context length", "context_length", "max tokens", "token limit", "compacted", "cutoff", "too long")),
    ("hook_dropped", ("hook_dropped", "hook dropped", "sessionstart", "pretooluse", "posttooluse", "pointer not injected")),
    ("unsupported_feature", ("unsupported", "not supported", "no such tool", "unknown flag", "not implemented")),
    ("wrong_role", ("wrong role", "wrong_role", "role mismatch", "two org identities")),
    ("missing_memory", ("missing memory", "missing_memory", "memory not found", "no handoff")),
    ("stale_knowledge", ("stale", "outdated", "kit stale", "expired cache")),
    ("wrong_routing", ("wrong routing", "wrong_routing", "wrong host", "wrong room", "misrouted")),
)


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


def _record_date(rec: dict[str, Any]) -> str:
    for key in ("ts", "timestamp", "created_at", "created_at_utc"):
        val = rec.get(key)
        if isinstance(val, str) and len(val) >= 10 and val[4:5] == "-" and val[7:8] == "-":
            return val[:10]
    return ""


def _extract_counts(rec: dict[str, Any], default_harness: str) -> tuple[str, str, str, int, int, list[str]]:
    harness = str(rec.get("harness") or rec.get("runner") or default_harness).strip().lower() or default_harness
    model = str(rec.get("model") or "unknown").strip() or "unknown"
    job_type = str(rec.get("job_type") or "general").strip() or "general"

    calls = 0
    errors = 0
    causes: list[str] = []

    raw_tc = rec.get("tool_calls")
    if isinstance(raw_tc, list):
        calls = len(raw_tc)
    elif isinstance(raw_tc, int) and not isinstance(raw_tc, bool):
        calls = max(0, raw_tc)
    elif str(rec.get("type") or "").lower() in ("tool_call", "function_call", "tool_use", "delegation_attempt"):
        calls = 1
    elif default_harness == "delegation":
        calls = 1

    raw_err_count = rec.get("error_calls")
    explicit_class = str(rec.get("error_class") or rec.get("cause_class") or "").strip().lower()
    err_payload = rec.get("error") or rec.get("error_message") or ""
    status = str(rec.get("status") or rec.get("outcome") or "").strip().upper()
    is_err = bool(rec.get("is_error")) or status in ("ERROR", "FAILED", "REFUSED", "DENIED") or bool(err_payload)

    if isinstance(raw_err_count, int) and not isinstance(raw_err_count, bool):
        errors = max(0, raw_err_count)
        if errors > 0:
            cause = classify_error_cause(err_payload, explicit_class)
            causes.extend([cause] * errors)
    elif is_err:
        if calls == 0:
            # Error-only record with no separate call count counts conservatively as 1 call? No: keep denominator explicit
            # when raw tool_calls=0 unless this is a standalone error event without a tool_calls field.
            if raw_tc is None:
                calls = 1
        errors = 1
        causes.append(classify_error_cause(err_payload, explicit_class))

    return harness, model, job_type, calls, errors, causes


def _iter_jsonl_files(root_dir: Path | None) -> list[Path]:
    if root_dir is None or not root_dir.exists():
        return []
    if root_dir.is_file():
        return [root_dir]
    return sorted(p for p in root_dir.rglob("*.jsonl") if p.is_file() and not p.is_symlink())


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
) -> dict[str, Any]:
    """Read local/fixture JSONL sources strictly read-only and compute normalized error rates."""
    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    skipped_bad_lines = 0
    files_read = 0

    sources: tuple[tuple[str, Path | None], ...] = (
        ("agy", agy_dir),
        ("codex", codex_dir),
        ("claude", claude_dir),
        ("delegation", delegation_log),
    )
    for default_harness, src_path in sources:
        for fp in _iter_jsonl_files(src_path):
            files_read += 1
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
                    if date_filter and _record_date(rec) != date_filter:
                        continue
                    harness, model, job_type, calls, errors, causes = _extract_counts(rec, default_harness)
                    if calls == 0 and errors == 0:
                        continue
                    bkey = (harness, model, job_type)
                    bucket = buckets.setdefault(
                        bkey,
                        {"tool_calls": 0, "error_calls": 0, "causes": {}},
                    )
                    bucket["tool_calls"] += calls
                    bucket["error_calls"] += errors
                    for cause in causes:
                        bucket["causes"][cause] = bucket["causes"].get(cause, 0) + 1

    rows: list[dict[str, Any]] = []
    for (harness, model, job_type) in sorted(buckets.keys()):
        b = buckets[(harness, model, job_type)]
        tc = int(b["tool_calls"])
        ec = int(b["error_calls"])
        rate = round(ec * 1000.0 / tc, 2) if tc > 0 else None
        low_sample = tc < LOW_SAMPLE_THRESHOLD
        ordered_causes = {
            k: b["causes"][k]
            for k in (*ERROR_TAXONOMY, "unclassified")
            if b["causes"].get(k, 0) > 0
        }
        rows.append({
            "date": date_filter or "all",
            "harness": harness,
            "model": model,
            "job_type": job_type,
            "tool_calls": tc,
            "error_calls": ec,
            "errors_per_1000_calls": rate,
            "low_sample": low_sample,
            "sample_note": "low_sample_under_30_calls" if low_sample else None,
            "errors_by_cause_class": ordered_causes,
        })

    return {
        "schema_version": "1.0",
        "date_filter": date_filter or "all",
        "files_read": files_read,
        "skipped_bad_lines": skipped_bad_lines,
        "taxonomy": list(ERROR_TAXONOMY) + ["unclassified"],
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--agy-dir", type=Path, default=None)
    ap.add_argument("--codex-dir", type=Path, default=None)
    ap.add_argument("--claude-dir", type=Path, default=None)
    ap.add_argument("--delegation-log", type=Path, default=None)
    ap.add_argument("--date", default=None, help="Filter records by YYYY-MM-DD")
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
