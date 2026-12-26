"""Shared stdlib-only token usage parsers for Claude Code, AGY, and Codex transcripts.

Order O-20261226-0753-f840 (state/cfo/token-usage-design-2026-12-26.md §9.5 & §9.7).
SECURITY INVARIANT: emits counts and opaque IDs ONLY. Never stores or returns
prompt text, assistant text, tool outputs, file paths from prompts, or secrets.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _read_complete_lines(path: Path, start_offset: int) -> tuple[list[bytes], int]:
    """Read complete newline-terminated lines from `start_offset`.

    If the file shrank (rotated/truncated), start from 0. Any trailing partial
    line without `\n` is left unread so it is re-read whole on the next tick.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return [], start_offset
    offset = 0 if start_offset < 0 or size < start_offset else start_offset
    try:
        with path.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
    except OSError:
        return [], offset
    last_nl = chunk.rfind(b"\n")
    if last_nl == -1:
        return [], offset
    complete = chunk[: last_nl + 1]
    return complete.splitlines(), offset + len(complete)


def _to_int(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (ValueError, TypeError):
        return 0


def parse_claude_jsonl(
    path: Path,
    start_offset: int = 0,
    *,
    seen_ids: set[str] | None = None,
    session_uuid: str | None = None,
) -> tuple[list[dict[str, Any]], int, set[str]]:
    """Parse Claude Code assistant usage records incrementally, deduplicating per message.id."""
    lines, new_offset = _read_complete_lines(path, start_offset)
    seen = set(seen_ids or ())
    sess = session_uuid or path.stem
    rows: list[dict[str, Any]] = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(rec, dict) or rec.get("type") != "assistant":
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        mid = msg.get("id")
        usage = msg.get("usage")
        if not isinstance(mid, str) or not mid or not isinstance(usage, dict):
            continue
        if mid in seen:
            continue
        seen.add(mid)
        rec_sid = rec.get("sessionId")
        eff_sess = str(rec_sid) if isinstance(rec_sid, str) and rec_sid else sess
        model = str(msg.get("model") or "").strip() or "unknown"
        ts = str(rec.get("timestamp") or "").strip()
        rows.append({
            "call_id": f"claude:{eff_sess}:{mid}",
            "ts": ts,
            "app": "claude",
            "surface": "cli",
            "model": model,
            "transcript_id": eff_sess,
            "input_tokens": _to_int(usage.get("input_tokens")),
            "cache_write_tokens": _to_int(usage.get("cache_creation_input_tokens")),
            "cache_read_tokens": _to_int(usage.get("cache_read_input_tokens")),
            "output_tokens": _to_int(usage.get("output_tokens")),
            "thinking_tokens": _to_int(usage.get("thinking_tokens")),
            "source_version": "claude-jsonl-v1",
        })
    return rows, new_offset, seen


def parse_agy_transcript_jsonl(
    path: Path,
    conv_uuid: str,
    surface: str = "cli",
    start_offset: int = 0,
    *,
    seen_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int, set[str]]:
    """Parse AGY `transcript.jsonl` PLANNER_RESPONSE lines (§9.7 verified).

    Historical rows without a `model` field are ALWAYS stored as `"unknown"`, never dropped.
    """
    lines, new_offset = _read_complete_lines(path, start_offset)
    seen = set(seen_ids or ())
    rows: list[dict[str, Any]] = []
    for idx, raw in enumerate(lines):
        try:
            rec = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(rec, dict) or rec.get("type") != "PLANNER_RESPONSE":
            continue
        step = rec.get("step_index")
        step_key = str(step) if step is not None else f"line-{start_offset}-{idx}"
        if step_key in seen:
            continue
        seen.add(step_key)
        model = str(rec.get("model") or "").strip() or "unknown"
        ts = str(rec.get("created_at") or rec.get("timestamp") or "").strip()
        rows.append({
            "call_id": f"agy:{conv_uuid}:{step_key}",
            "ts": ts,
            "app": "agy",
            "surface": surface,
            "model": model,
            "transcript_id": conv_uuid,
            "input_tokens": _to_int(rec.get("input_tokens")),
            "cache_write_tokens": 0,
            "cache_read_tokens": _to_int(rec.get("cache_read_tokens")),
            "output_tokens": _to_int(rec.get("output_tokens")),
            "thinking_tokens": 0,
            "source_version": "agy-transcript-jsonl-v1",
        })
    return rows, new_offset, seen


def parse_codex_jsonl(
    path: Path,
    start_offset: int = 0,
    *,
    prev_total: dict[str, int] | None = None,
    thread_id: str | None = None,
    model_hint: str | None = None,
    event_count: int = 0,
) -> tuple[list[dict[str, Any]], int, dict[str, int], str, str, int]:
    """Parse Codex `token_count` events incrementally without double-counting.

    Uses `last_token_usage` when present; otherwise computes per-turn deltas from
    cumulative `total_token_usage` (matching tools/tool_value.py).
    OpenAI/Codex reports `input_tokens` as TOTAL input (including cached tokens),
    whereas Claude and AGY report `input_tokens` as UNCACHED new input. We subtract
    `cached_input_tokens` (`uncached_in = max(0, raw_in - raw_cr)`) so `input_tokens`
    has identical uncached-input semantics across all three providers.
    """
    lines, new_offset = _read_complete_lines(path, start_offset)
    tot = dict(prev_total or {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0, "reasoning_output_tokens": 0})
    tid = thread_id or path.stem
    model = (model_hint or "").strip() or "unknown"
    idx = int(event_count)
    rows: list[dict[str, Any]] = []

    for raw in lines:
        try:
            rec = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(rec, dict):
            continue
        pl = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
        rtype = str(rec.get("type") or "")
        ptype = str(pl.get("type") or "")

        if rtype == "session_meta":
            meta_id = pl.get("id") or pl.get("session_id") or pl.get("thread_id")
            if isinstance(meta_id, str) and meta_id.strip():
                tid = meta_id.strip()
            meta_model = pl.get("model")
            if isinstance(meta_model, str) and meta_model.strip():
                model = meta_model.strip()
            continue

        if rtype == "turn_context" or ptype == "turn_context":
            m = pl.get("model") or rec.get("model")
            if isinstance(m, str) and m.strip():
                model = m.strip()
            continue

        if ptype != "token_count" and rtype != "token_count":
            continue

        info = pl.get("info") if isinstance(pl.get("info"), dict) else {}
        last_u = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else None
        total_u = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else None

        if last_u is not None:
            raw_in = _to_int(last_u.get("input_tokens"))
            raw_cr = _to_int(last_u.get("cached_input_tokens") or last_u.get("cache_read_input_tokens"))
            raw_out = _to_int(last_u.get("output_tokens"))
            raw_th = _to_int(last_u.get("reasoning_output_tokens") or last_u.get("thinking_tokens"))
            if total_u is not None:
                for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"):
                    if k in total_u:
                        tot[k] = _to_int(total_u.get(k))
        elif total_u is not None:
            cur_in = _to_int(total_u.get("input_tokens"))
            cur_cr = _to_int(total_u.get("cached_input_tokens") or total_u.get("cache_read_input_tokens"))
            cur_out = _to_int(total_u.get("output_tokens"))
            cur_th = _to_int(total_u.get("reasoning_output_tokens") or total_u.get("thinking_tokens"))
            raw_in = max(0, cur_in - tot.get("input_tokens", 0))
            raw_cr = max(0, cur_cr - tot.get("cached_input_tokens", 0))
            raw_out = max(0, cur_out - tot.get("output_tokens", 0))
            raw_th = max(0, cur_th - tot.get("reasoning_output_tokens", 0))
            tot = {
                "input_tokens": cur_in,
                "cached_input_tokens": cur_cr,
                "output_tokens": cur_out,
                "reasoning_output_tokens": cur_th,
            }
        else:
            continue

        if raw_in == 0 and raw_cr == 0 and raw_out == 0 and raw_th == 0:
            continue

        # Normalize OpenAI/Codex total input_tokens -> uncached new input_tokens.
        uncached_in = max(0, raw_in - raw_cr)
        idx += 1
        ts = str(rec.get("timestamp") or pl.get("timestamp") or "").strip()
        call_key = str(idx) if not ts else f"{idx}:{ts}"
        ev_model = str(pl.get("model") or info.get("model") or model or "unknown").strip() or "unknown"
        rows.append({
            "call_id": f"codex:{tid}:{call_key}",
            "ts": ts,
            "app": "codex",
            "surface": "cli",
            "model": ev_model,
            "transcript_id": tid,
            "input_tokens": uncached_in,
            "cache_write_tokens": 0,
            "cache_read_tokens": raw_cr,
            "output_tokens": raw_out,
            "thinking_tokens": raw_th,
            "source_version": "codex-jsonl-v1",
        })

    return rows, new_offset, tot, tid, model, idx
