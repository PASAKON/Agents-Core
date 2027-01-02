"""CLI for the Black Liquidity TikTok DM bot — browser-only, dry-run by default.

    python -m tools.bl_dm probe                      # one command, reads the inbox, sends nothing
    python -m tools.bl_dm offense --from-comment-ledger <ledger.sqlite3>
    python -m tools.bl_dm defense --handle <handle>  # answer one incoming thread
    python -m tools.bl_dm defense --inbox            # answer every unread thread in the inbox
    python -m tools.bl_dm defense-test "<text>"      # what would we answer, and why
    python -m tools.bl_dm report                     # funnel + first messages + needs_human list

Every mode is a dry run unless ``--live`` is passed, and ``--live`` also needs ``BL_DM_LIVE=1`` and
``<state>/LIVE_APPROVED`` (a Q-... id). Nothing here ever sends by accident: the gate lives in
``browser.send_dm``, so no caller can bypass it.

Three CEO rules are enforced here (CTO-FEEDBACK 2026-12-17):
1. DMs are read as DOM text. An image / sticker / video bubble → ``needs_human`` with reason
   ``image``, no reply, and the conversation is listed by ``report``.
2. A long incoming message is matched on the WHOLE text. No intent, or two conflicting intents
   → ``needs_human``. Never a guess.
3. An outgoing script goes out as short messages (<= 300 chars), in order, 3-8 s apart, each one
   written to the ledger.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import difflib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shlex
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

from tools.bl_dm.browser import (
    DEFAULT_CDP,
    EXIT_ERROR,
    EXIT_LIVE_REFUSED,
    EXIT_LOCK_HELD,
    EXIT_OK,
    EXIT_SIGNED_OUT,
    BlDmBrowser,
    DmMessage,
    DmRefused,
    LiveGateBlocked,
    NeverClick,
    OffenseCircuitTripped,
    PaceBlocked,
    SignedOut,
    StepFailed,
    ThreadState,
    VerificationWall,
    check_live_gate,
    split_message,
)
from tools.bl_dm.intent import (
    DEFAULT_CONFIG_PATH,
    detect_broker,
    load_config,
    match_intent,
    rank_intents,
    specific_intents,
)
from tools.bl_dm.ledger import (
    DEFAULT_STATE_DIR,
    REPO_ROOT,
    DMLedger,
    load_private_vars,
    render_script,
    utc_now_iso,
)
from tools.bl_dm.lunar import (
    BANNED_SOCIAL_GLYPHS,
    DOMAIN_OR_URL_RE,
    EMOJI_RE,
    STANDALONE_COPYABLE_BUBBLE_RE,
    _states_a_percentage,
    clean_bubble_text,
    extract_conversation_facts,
    group_turns,
    normalize_messages,
    plan_lunar_followup,
    plan_lunar_turn,
    plan_lunar_turn_or_agno,
    validate_lunar_bubbles,
    validate_lunar_reply,
)
from tools.bl_dm.offense import (
    DEFAULT_OFFENSE_GAP_MAX_S,
    DEFAULT_OFFENSE_GAP_MIN_S,
    DEFAULT_OFFENSE_PER_DAY,
    DEFAULT_OFFENSE_PER_HOUR,
    check_offense_pace,
    generate_offense_opener,
    next_offense_gap_sec,
    read_backfill_comment_ledger,
)
from tools.home_lock import HomeLockHeld, HubError as HomeLockHubError
from lib.care.llm_client import describe_image_for_lunar
from lib.care.spend_handoff import SpendHaltedError, notify_spend_handoff_once
from lib.channel_video_catalog import (
    DEFAULT_VIDEO_CATALOG_DB,
    ChannelVideoCatalogStore,
    match_shared_dm_video,
)

from tools.bl_dm.channel import (
    BL_CLIP_TITLE_EXNESS,
    BL_CLIP_TITLE_XM,
    BL_TUTORIAL_VIDEO_EXNESS,
    BL_TUTORIAL_VIDEO_XM,
    BL_TUTORIAL_VIDEO_XM_PAYOUT,
    DEFAULT_CHANNEL,
    DEFAULT_CHANNEL_SLUG,
    ChannelSettings,
    UnknownChannelError,
    resolve_channel,
)


def _select_tutorial_video_url(
    broker: str,
    reply_kind: str,
    parts: Sequence[str],
    *,
    channel: ChannelSettings | None = None,
) -> tuple[str, str]:
    """Return `(video_url, clip_title)` for `channel` ONLY when `reply_kind` / `parts` is closing-like.

    Never falls back to another channel's links.
    """
    ch = channel or DEFAULT_CHANNEL
    b_norm = str(broker or "").strip().lower()
    rk = str(reply_kind or "").strip().lower()
    joined = "\n".join(str(p) for p in (parts or ()))
    if rk == "kb_payout_channel" and b_norm == "xm":
        return ch.tutorial_link("xm_payout")
    is_closing_like = (
        rk.startswith("stage3")
        or rk in ("kb_migration_failed_fallback", "stage3_lunar_agno_closing")
        or "1076642734510546315" in joined
        or bool(re.search(r"(?m)^\s*898DY\s*$", joined, re.IGNORECASE))
    )
    if not is_closing_like:
        return "", ""
    if b_norm == "xm" or re.search(r"(?m)^\s*898DY\s*$", joined, re.IGNORECASE):
        return ch.tutorial_link("xm")
    if b_norm == "exness" or "1076642734510546315" in joined or "exness" in joined.lower():
        return ch.tutorial_link("exness")
    return "", ""

# Exit codes beyond the browser's: 6 = pacing refused, 7 = the live gate refused.
EXIT_PACE_BLOCKED = 6

# The real bl_comment_reply ledger (task-b6a79000) is one table of actions.
_ACTIONS_TABLE = "actions"
_PREFERRED_COMMENT_TABLES = ("comments", "comment_replies", "replies", "matched_comments", "events")
# "matched 'รีเบต' (edits=0)" — the reason string the comment replier writes for a keyword hit.
_MATCHED_TERM_RE = re.compile(r"matched\s+'([^']+)'")
_KEYWORD_REASON_RE = re.compile(r"\bkeyword:([^\s;]+)")


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 1. Reading the comment replier's ledger (read-only, both shapes)
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def _first(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return None


def _clean_handle(raw: Any) -> str:
    """A bare handle: no '@', no spaces, case preserved (the profile URL is case-insensitive)."""
    return str(raw or "").strip().lstrip("@").strip()


def read_comment_ledger(ledger_path: str | Path) -> dict[str, Any]:
    """Read the comment replier's SQLite ledger WITHOUT writing to it.

    Two shapes are understood. The live one is `actions(account, subject, kind, status, reason,
    author, context, text, ...)`, where `kind='dm'` rows are exactly the commenters the replier
    matched on a keyword and approved for a first DM. A plain comments table (comment_id, handle,
    text, intent) is understood too, so a different shape does not break the run.
    """
    path = Path(ledger_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Comment ledger not found: {path}")

    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = [
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        ]
        if _ACTIONS_TABLE in tables:
            return _read_actions_ledger(conn)
        target = next((t for t in _PREFERRED_COMMENT_TABLES if t in tables), tables[0] if tables else None)
        if target is None:
            return {"shape": "empty", "candidates": [], "keyword_matched_not_dmed": 0, "comments_read": 0}
        return _read_comments_table(conn, target)
    finally:
        conn.close()


def _read_actions_ledger(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{_ACTIONS_TABLE}"')]
    columns = {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{_ACTIONS_TABLE}")')}

    replies: dict[tuple[str, str], str] = {}
    keyword_not_dmed = 0
    candidates: list[dict[str, Any]] = []

    for row in rows:
        kind = str(row.get("kind") or "").strip().lower()
        author = _clean_handle(row.get("author"))
        context = str(row.get("context") or "")
        if kind == "reply" and author:
            replies.setdefault((author.casefold(), context), str(row.get("subject") or ""))
        if kind == "skip" and _MATCHED_TERM_RE.search(str(row.get("reason") or "")):
            keyword_not_dmed += 1

    for row in rows:
        if str(row.get("kind") or "").strip().lower() != "dm":
            continue
        subject = str(row.get("subject") or "")
        handle = _clean_handle(row.get("author")) or _clean_handle(subject.split(":", 1)[-1])
        if not handle:
            continue
        context = str(row.get("context") or "")
        candidates.append(
            {
                "user_handle": handle,
                "source_comment_id": replies.get((handle.casefold(), context), ""),
                "context": context,
                "intent": _intent_from_row(row, columns),
                "comment_text": str(row.get("comment_text") or ""),
                "draft_text": str(row.get("text") or ""),
                "status": str(row.get("status") or ""),
                "ts": str(row.get("updated_at") or row.get("created_at") or ""),
            }
        )
    by_kind: dict[str, int] = {}
    for row in rows:
        key = str(row.get("kind") or "?")
        by_kind[key] = by_kind.get(key, 0) + 1
    return {
        "shape": "actions",
        "candidates": candidates,
        "keyword_matched_not_dmed": keyword_not_dmed,
        "comments_read": len(rows),
        "rows_by_kind": by_kind,
    }


def _read_comments_table(conn: sqlite3.Connection, table: str) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{table}"')]
    columns = {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")')}
    candidates: list[dict[str, Any]] = []
    for row in rows:
        handle = _clean_handle(_first(row, ("user_handle", "username", "author", "author_handle", "commenter")))
        if not handle:
            continue
        candidates.append(
            {
                "user_handle": handle,
                "source_comment_id": str(_first(row, ("comment_id", "id")) or ""),
                "context": str(_first(row, ("context", "clip", "video_id")) or ""),
                "intent": _intent_from_row(row, columns),
                "comment_text": str(_first(row, ("comment_text", "text", "body", "message", "content")) or ""),
                "draft_text": "",
                "status": str(row.get("status") or ""),
                "ts": str(_first(row, ("replied_at", "created_at", "ts", "timestamp")) or ""),
            }
        )
    return {"shape": table, "candidates": candidates, "keyword_matched_not_dmed": 0, "comments_read": len(rows)}


def _intent_from_row(row: dict[str, Any], columns: set[str]) -> str:
    """The intent the comment replier recorded, when its ledger has one. '' when it has not.

    The live ledger does NOT store the matched intent (checked 2026-12-16: `actions` has no intent
    column, and a sent reply's `reason` is just 'verified'), so this returns '' for it and the caller
    must either pass `--intent` or see the candidate listed as `intent_unknown`. Guessing the intent
    from the draft text would send the wrong script, which is worse than saying so.
    """
    if "intent" in columns and str(row.get("intent") or "").strip():
        return str(row["intent"]).strip()
    for field in ("reason", "text"):
        blob = str(row.get(field) or "")
        found = _KEYWORD_REASON_RE.search(blob) or _MATCHED_TERM_RE.search(blob)
        if found:
            return f"term:{found.group(1)}"
    return ""


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 2. Intent resolution, scripts, and the needs_human rules
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def _resolve_intent_by_term(term: str, config: dict[str, Any]) -> str:
    """'term:รีเบต' -> 'rebate': which intent owns the term the replier matched on."""
    wanted = term.strip().strip("'\"").lower()
    for name, spec in (config.get("intents") or {}).items():
        spec = spec or {}
        for bucket in ("keywords", "synonyms", "misspellings"):
            for candidate in spec.get(bucket) or []:
                if str(candidate).strip().lower() == wanted:
                    return str(name)
    return ""


def resolve_offense_intent(candidate: dict[str, Any], config: dict[str, Any], forced: str | None) -> str:
    """Which script a commenter gets: the ledger's intent, then its matched term, then --intent."""
    intents_cfg = config.get("intents") or {}
    raw = (candidate.get("intent") or "").strip()
    if raw in intents_cfg:
        return raw
    if raw.startswith("term:"):
        by_term = _resolve_intent_by_term(raw[5:], config)
        if by_term:
            return by_term
    if candidate.get("comment_text"):
        matched = match_intent(str(candidate["comment_text"]), config)
        if matched.matched:
            return matched.intent
    if forced and forced in intents_cfg:
        return forced
    return ""


def _peer_turn_media(turn: Sequence[DmMessage]) -> tuple[bool, bool, str]:
    """Return `(has_media, has_image, media_kind)` for a single peer turn (never across turns)."""
    has_img = any(m.has_image or m.kind == "image" for m in turn)
    non_text = [m.kind for m in turn if m.kind not in ("text", "")]
    has_med = has_img or bool(non_text)
    kind = "image" if has_img else (non_text[-1] if non_text else "")
    return has_med, has_img, kind


def _last_peer_turn(messages: Sequence[DmMessage]) -> list[DmMessage]:
    """The newest contiguous run of peer ('in') bubbles (even if an 'out' bubble came after it)."""
    turn: list[DmMessage] = []
    started = False
    for m in reversed(messages):
        if m.direction == "in":
            started = True
            turn.append(m)
        elif started:
            break
    turn.reverse()
    return turn


def needs_human_reason(
    text: str,
    config: dict[str, Any],
    *,
    has_media: bool = False,
    has_image: bool | None = None,
    media_kind: str = "",
) -> str:
    """Why a conversation must go to a person instead of the bot answering. '' = the bot may answer.

    CEO 2026-12-17 + live fix: an image/sticker/video with NO text, or an image attachment with no
    clear intent/broker, goes to a person. A shared @black_liquidity video followed by clear text
    (e.g. 'คืนสเปรดยังไงครับ' + 'Xm') is answered from the text rather than false-blocked on video.
    """
    effective_has_image = bool(has_media) if has_image is None else bool(has_image)
    any_media = bool(has_media or effective_has_image or media_kind)
    default_media_reason = "image" if (effective_has_image or not media_kind) else media_kind

    body = (text or "").strip()
    if not body:
        return default_media_reason if any_media else "no_text"

    hits = rank_intents(body, config)
    specific = specific_intents(hits, config)
    broker = detect_broker(body, config)

    if len(specific) > 1:
        return "intent_conflict:" + ",".join(specific)

    has_clear_intent = bool(specific) or bool(broker)
    if effective_has_image and not has_clear_intent:
        return "image"

    if not specific and not hits and not broker:
        return default_media_reason if any_media else "no_intent"
    return ""


def render_closing_script(closing: dict[str, Any], private_vars: dict[str, str] | None) -> str:
    """Render a broker closing script with clean fallback when optional vars (`{exness_partner_id}`,
    `{xm_link}`) are omitted from `private.yaml`, while preserving all `{...}` in diagnostic `{}` mode."""
    raw_steps = [str(s) for s in (closing.get("steps") or []) if str(s).strip()]
    mapping = {
        str(k): str(v).strip()
        for k, v in (private_vars or {}).items()
        if v is not None and str(v).strip()
    }
    if not mapping:
        return render_script("\n\n".join(raw_steps), {})

    all_placeholders = set(re.findall(r"\{([a-zA-Z0-9_]+)\}", "\n".join(raw_steps)))
    present_keys = all_placeholders & set(mapping)
    if not present_keys:
        return render_script("\n\n".join(raw_steps), mapping)

    if (
        "exness_partner_id" in all_placeholders
        and "exness_partner_id" not in mapping
        and closing.get("steps_without_partner_id")
    ):
        selected = [str(s) for s in closing["steps_without_partner_id"] if str(s).strip()]
    elif (
        "xm_code" in all_placeholders
        and "xm_code" not in mapping
        and closing.get("steps_without_code")
    ):
        selected = [str(s) for s in closing["steps_without_code"] if str(s).strip()]
    else:
        filtered = [
            s for s in raw_steps
            if set(re.findall(r"\{([a-zA-Z0-9_]+)\}", s)) <= set(mapping)
        ]
        selected = filtered if filtered else raw_steps

    return render_script("\n\n".join(selected), mapping)


def choose_reply(text: str, config: dict[str, Any], private_vars: dict[str, str]) -> dict[str, Any]:
    """What the bot would answer, and why. Closing script when the broker is known (CEO: close it)."""
    match = match_intent(text, config)
    broker = detect_broker(text, config) or ""
    intents_cfg = config.get("intents") or {}
    closing = (config.get("closing_scripts") or {}).get(broker) if broker else None
    if closing:
        body = render_closing_script(closing, private_vars)
        return {
            "kind": "closing",
            "broker": broker,
            "goal": str(closing.get("goal") or ""),
            "text": body,
            "intent": match.intent,
            "is_closing": True,
        }
    spec = intents_cfg.get(match.intent) or {}
    body = str(spec.get("defense_reply") or config.get("fallback_defense_reply") or "").strip()
    return {
        "kind": "defense",
        "broker": broker,
        "goal": "",
        "text": body,
        "intent": match.intent,
        "is_closing": False,
    }


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 3. OFFENSE — one first DM per commenter the replier matched on a keyword
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def _draft_parts(candidate: dict[str, Any]) -> list[str]:
    """The replier's own first-message draft when its ledger stored one (a JSON list of parts)."""
    raw = (candidate.get("draft_text") or "").strip()
    if not raw.startswith("["):
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if isinstance(parsed, list):
        return [str(p) for p in parsed if str(p).strip()]
    return []


def run_offense(
    comment_ledger_path: str | Path,
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    browser: BlDmBrowser | None = None,
    forced_intent: str | None = None,
    live: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Plan (dry run) or send (live) the first DM for every candidate from the comment ledger."""
    source = read_comment_ledger(comment_ledger_path)
    intents_cfg = config.get("intents") or {}
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    planned: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    stopped: str = ""
    sent_this_run: set[str] = set()

    for candidate in source["candidates"]:
        handle = candidate["user_handle"]
        intent = resolve_offense_intent(candidate, config, forced_intent)
        base = {"user_handle": handle, "source_comment_id": candidate["source_comment_id"]}
        if not intent:
            skipped.append({**base, "reason": "intent_unknown",
                            "note": "the comment ledger records no intent; pass --intent <name>"})
            continue
        if ledger.has_offense_first_message(handle, intent):
            skipped.append({**base, "intent": intent, "reason": "already_dm_sent"})
            continue
        if handle.casefold() in sent_this_run:
            skipped.append({**base, "intent": intent, "reason": "same_user_in_this_run"})
            continue

        parts = _draft_parts(candidate)
        text_source = "comment_ledger_draft"
        if not parts:
            parts = split_message(str((intents_cfg.get(intent) or {}).get("offense_first_message") or ""))
            text_source = "config"
        if not parts:
            skipped.append({**base, "intent": intent, "reason": "no_first_message_text"})
            continue

        entry = {
            **base,
            "intent": intent,
            "first_message_text": "\n".join(parts),
            "parts": parts,
            "text_source": text_source,
            "source_comment_context": candidate.get("context") or "",
        }

        if browser is None:
            planned.append(entry)
            _record_plan(ledger, entry, mode="offense", first_message=True)
            sent_this_run.add(handle.casefold())
            continue

        allowed, reason, wait_s = browser.check_pace(
            hour_count=ledger.count_outbound_since(_iso(ref - timedelta(hours=1))),
            day_count=ledger.count_outbound_since(_iso(ref - timedelta(hours=24))),
            last_out_at=_parse_iso(ledger.last_outbound_at()),
            now=ref,
        )
        if not allowed:
            # Not a skip: this person is still owed a DM, the window is just shut. Say when.
            stopped = reason
            skipped.append({**base, "intent": intent, "reason": f"paced:{reason}", "wait_s": round(wait_s, 1)})
            break

        try:
            result = browser.send_dm(handle, parts)
        except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
            raise
        except DmRefused as exc:
            ledger.mark_needs_human(handle, f"dm_refused:{exc.kind}")
            skipped.append({**base, "intent": intent, "reason": f"refused:{exc.kind}", "detail": exc.detail})
            sent_this_run.add(handle.casefold())
            continue
        except Exception as exc:
            skipped.append({**base, "intent": intent, "reason": f"failed:{type(exc).__name__}"})
            continue

        entry["status"] = result["status"]
        entry["sent_at"] = utc_now_iso()
        planned.append(entry)
        _record_plan(ledger, entry, mode="offense", first_message=True, status=result["status"])
        sent_this_run.add(handle.casefold())

    return {
        "generated_at": utc_now_iso(),
        "mode": "live" if live else "dry_run",
        "dry_run": not live,
        "source_ledger": str(Path(comment_ledger_path)),
        "source_shape": source["shape"],
        "total_comments_read": source["comments_read"],
        "rows_by_kind": source.get("rows_by_kind", {}),
        "keyword_matched_not_dmed": source["keyword_matched_not_dmed"],
        "note": _offense_note(source, planned),
        "planned_count": len(planned),
        "skipped_count": len(skipped),
        "stopped_reason": stopped,
        "planned": planned,
        "skipped": skipped,
    }


def _offense_note(source: dict[str, Any], planned: list[dict[str, Any]]) -> str:
    """Why the run planned nobody, said plainly, so a silent zero is never mistaken for success."""
    if planned:
        return ""
    kinds = source.get("rows_by_kind") or {}
    if source["shape"] == "actions" and not kinds.get("dm"):
        return ("no candidate: the comment replier writes a kind='dm' row only for a user it approved "
                "for a first DM, and this ledger has none yet (a reply or a skip row is NOT an "
                "approval to open a conversation, and a message request to a non-follower is a one-off)")
    if not source["candidates"]:
        return "no candidate rows in this ledger"
    return "every candidate was skipped: see `skipped`"


def _record_plan(
    ledger: DMLedger,
    entry: dict[str, Any],
    *,
    mode: str,
    first_message: bool,
    status: str = "dry_run",
    direction: str = "out",
) -> None:
    """One ledger row per message part. In a dry run every row is status='dry_run' and consumes nothing."""
    handle = entry["user_handle"]
    conv = ledger.upsert_conversation(
        handle,
        external_id=entry.get("conv_id") or None,
        source_comment_id=entry.get("source_comment_id") or None,
        intent=entry.get("intent") or None,
        broker=entry.get("broker") or None,
        stage="dm_first_sent" if (mode == "offense" and status != "dry_run") else "commented",
    )
    for index, part in enumerate(entry.get("parts") or [entry.get("first_message_text", "")]):
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle=handle,
            source_comment_id=entry.get("source_comment_id") or None,
            direction=direction,
            mode=mode,
            first_message=bool(first_message and index == 0),
            intent=entry.get("intent") or None,
            text=str(part),
            status=status,
        )


def format_offense_circuit_breaker_alert(
    *,
    user_handle: str,
    kind: str,
    detail: str,
    breaker: Mapping[str, Any],
    channel_slug: str = DEFAULT_CHANNEL_SLUG,
) -> str:
    host_tag = (os.environ.get("ORG_HOST") or "contabo").strip()
    tag = "MPK-DM" if str(channel_slug or "").strip().lower() == "mypasakon" else "BL-DM"
    return (
        f"[{tag} OFFENSE CIRCUIT BREAKER -> COS] 24-Hour Offense DM Pause Tripped!\n"
        f"- Host: {host_tag}\n"
        f"- Target Handle: @{user_handle.lstrip('@')}\n"
        f"- Trigger: {kind} ({detail})\n"
        f"- Paused Until: {breaker.get('paused_until')}\n"
        "- Action Taken: Stopped proactive Offense DM immediately (0 CAPTCHA interaction, 0 retries for 24h)."
    )


def execute_single_offense_dm(
    user_handle: str,
    *,
    ledger: DMLedger,
    browser: BlDmBrowser,
    intent: str = "rebate",
    comment_text: str = "",
    source_comment_id: str = "",
    context: str = "",
    per_hour: int = DEFAULT_OFFENSE_PER_HOUR,
    per_day: int = DEFAULT_OFFENSE_PER_DAY,
    min_gap_s: float = DEFAULT_OFFENSE_GAP_MIN_S,
    use_llm: bool = True,
    rng: random.Random | None = None,
    now: datetime | None = None,
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    standby_seconds: int = 1200,
    extra_avoid_openers: Sequence[str] = (),
) -> dict[str, Any]:
    """Execute Step 1 Proactive Cold Offense DM for ONE user with full safety/pacing/dedup guards.

    Shared by BOTH:
      1) `bl_comment_reply.py --live --offense-dm-first` (Step 1 before Step 2A/2B comment reply)
      2) `python -m tools.bl_dm offense --backfill-replies` (zero-comment-reply backfill)
    """
    handle = _clean_handle(user_handle)
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = _iso(ref)

    has_history, history_reason = ledger.has_lifetime_cold_dm_or_history(handle)
    if has_history:
        return {
            "user_handle": handle,
            "intent": intent,
            "source_comment_id": source_comment_id,
            "outcome": history_reason,
            "sent": False,
        }

    pace_dec = check_offense_pace(
        ledger=ledger,
        now=ref,
        per_hour=per_hour,
        per_day=per_day,
        min_gap_s=min_gap_s,
    )
    if not pace_dec.allowed:
        return {
            "user_handle": handle,
            "intent": intent,
            "source_comment_id": source_comment_id,
            "outcome": f"paced:{pace_dec.reason}",
            "pace_reason": pace_dec.reason,
            "wait_s": pace_dec.wait_s,
            "detail": pace_dec.detail,
            "sent": False,
        }

    ch = getattr(browser, "channel", None) or DEFAULT_CHANNEL
    avoid_openers = list(extra_avoid_openers) + ledger.recent_offense_openers(limit=30)
    opener_text, writer_src = generate_offense_opener(
        intent=intent,
        comment_text=comment_text,
        avoid_texts=avoid_openers,
        use_llm=use_llm,
        rng=rng,
        channel_slug=ch.slug,
    )

    try:
        send_res = browser.send_offense_dm(handle, opener_text)
    except (OffenseCircuitTripped, VerificationWall) as exc:
        trig_kind = exc.kind if isinstance(exc, OffenseCircuitTripped) else "captcha_or_verification_wall"
        trig_detail = exc.detail if isinstance(exc, OffenseCircuitTripped) else str(exc)
        breaker = ledger.trip_offense_circuit_breaker(
            f"{trig_kind}: {trig_detail}".strip(": "),
            hours=24.0,
            now=ref,
        )
        alert_msg = format_offense_circuit_breaker_alert(
            user_handle=handle,
            kind=trig_kind,
            detail=trig_detail,
            breaker=breaker,
            channel_slug=ch.slug,
        )
        if coo_notifier is not None:
            alert_delivery = coo_notifier(alert_msg)
        else:
            alert_delivery = deliver_coo_escalation_alert(
                alert_msg,
                explicit_recipient=coo_recipient,
            )
        return {
            "user_handle": handle,
            "intent": intent,
            "source_comment_id": source_comment_id,
            "outcome": "circuit_breaker_tripped",
            "trigger": trig_kind,
            "detail": trig_detail,
            "breaker": breaker,
            "coo_alert": alert_delivery,
            "sent": False,
        }

    outcome = str(send_res.get("outcome") or "")
    detail = str(send_res.get("detail") or "")

    if outcome == "dm_privacy_blocked":
        if not browser.dry_run:
            ledger.record_offense_attempt(
                handle,
                status="dm_privacy_blocked",
                reason=detail or "dm_privacy_blocked",
                source_comment_id=source_comment_id,
                context=context,
                intent=intent,
                now_iso=now_iso,
            )
        return {
            "user_handle": handle,
            "intent": intent,
            "source_comment_id": source_comment_id,
            "outcome": "dm_privacy_blocked",
            "detail": detail,
            "sent": False,
        }

    if outcome == "already_has_history":
        if not browser.dry_run:
            ledger.record_offense_attempt(
                handle,
                status="already_has_history",
                reason=detail or "already_has_history",
                source_comment_id=source_comment_id,
                context=context,
                intent=intent,
                now_iso=now_iso,
            )
        return {
            "user_handle": handle,
            "intent": intent,
            "source_comment_id": source_comment_id,
            "outcome": "already_has_history",
            "detail": detail,
            "sent": False,
        }

    if outcome == "would_send":
        return {
            "user_handle": handle,
            "intent": intent,
            "source_comment_id": source_comment_id,
            "outcome": "would_send",
            "opener_text": opener_text,
            "writer": writer_src,
            "sent": False,
        }

    if outcome == "sent":
        conv = ledger.upsert_conversation(
            handle,
            source_comment_id=source_comment_id or None,
            intent=intent or "rebate",
            stage="dm_first_sent",
            now_iso=now_iso,
        )
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle=handle,
            source_comment_id=source_comment_id or None,
            direction="out",
            mode="offense",
            first_message=True,
            intent=intent or "rebate",
            text=opener_text,
            ts=now_iso,
            status="sent",
        )
        ledger.record_offense_attempt(
            handle,
            status="sent",
            reason="proactive_offense_dm",
            source_comment_id=source_comment_id,
            context=context,
            intent=intent or "rebate",
            opener_text=opener_text,
            now_iso=now_iso,
        )
        if standby_seconds > 0:
            ledger.mark_standby(handle, duration_s=standby_seconds, now=ref)
        return {
            "user_handle": handle,
            "intent": intent,
            "source_comment_id": source_comment_id,
            "outcome": "sent",
            "opener_text": opener_text,
            "writer": writer_src,
            "sent_at": now_iso,
            "sent": True,
        }

    return {
        "user_handle": handle,
        "intent": intent,
        "source_comment_id": source_comment_id,
        "outcome": outcome or "unknown",
        "detail": detail,
        "sent": False,
    }


def run_offense_backfill(
    comment_ledger_path: str | Path,
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    browser: BlDmBrowser | None = None,
    browser_factory: Callable[[], BlDmBrowser] | None = None,
    live: bool = False,
    max_per_run: int = 3,
    per_hour: int = DEFAULT_OFFENSE_PER_HOUR,
    per_day: int = DEFAULT_OFFENSE_PER_DAY,
    min_gap_s: float = DEFAULT_OFFENSE_GAP_MIN_S,
    max_gap_s: float = DEFAULT_OFFENSE_GAP_MAX_S,
    use_llm: bool = True,
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    rng: random.Random | None = None,
    channel: ChannelSettings | None = None,
) -> dict[str, Any]:
    """Backfill Offense DMs ONLY (ZERO 2nd comment replies!) for existing keyword-replied users
    in the comment ledger (`kind='reply', status='sent'`)."""
    ch = channel or getattr(browser, "channel", None) or DEFAULT_CHANNEL
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    sleeper = sleep_fn or time.sleep
    r = rng or random.Random()
    scan = read_backfill_comment_ledger(comment_ledger_path, config=config)

    eligible: list[dict[str, Any]] = []
    already_handled: list[dict[str, Any]] = []

    for cand in scan["eligible_candidates"]:
        handle = cand["user_handle"]
        done, why = ledger.has_lifetime_cold_dm_or_history(handle)
        if done:
            already_handled.append({**cand, "skip_reason": why})
        else:
            eligible.append(cand)

    ref_now = clock().astimezone(timezone.utc)
    pace_now = check_offense_pace(
        ledger=ledger,
        now=ref_now,
        per_hour=per_hour,
        per_day=per_day,
        min_gap_s=min_gap_s,
    )

    if not live:
        drafted_openers: list[str] = list(ledger.recent_offense_openers(limit=30))
        planned_preview: list[dict[str, Any]] = []
        for cand in eligible:
            opener, writer_src = generate_offense_opener(
                intent=cand["intent"],
                comment_text=cand.get("comment_text") or "",
                avoid_texts=drafted_openers,
                use_llm=False,
                rng=r,
                channel_slug=ch.slug,
            )
            drafted_openers.append(opener)
            planned_preview.append(
                {
                    **cand,
                    "draft_opener": opener,
                    "draft_writer": writer_src,
                }
            )
        return {
            "generated_at": _iso(ref_now),
            "mode": "dry_run",
            "dry_run": True,
            "comment_replies_posted": 0,
            "source_ledger": str(Path(comment_ledger_path)),
            "total_sent_comment_replies": scan["total_sent_replies"],
            "rejected_non_keyword_count": len(scan["rejected_rows"]),
            "rejected_non_keyword": scan["rejected_rows"],
            "already_in_dm_ledger_count": len(already_handled),
            "already_in_dm_ledger": already_handled,
            "eligible_backfill_count": len(planned_preview),
            "eligible_backfill_users": planned_preview,
            "pace_ready": pace_now.allowed,
            "pace_reason": pace_now.reason,
            "pace_detail": pace_now.detail,
        }

    eff_cap = max(1, int(max_per_run))
    max_inspections = max(eff_cap, eff_cap * 3)
    sent_items: list[dict[str, Any]] = []
    skipped_items: list[dict[str, Any]] = []
    stopped_reason = ""
    prev_gap: float | None = None
    run_openers: list[str] = []

    for idx, cand in enumerate(eligible):
        if len(sent_items) >= eff_cap:
            stopped_reason = "max_per_run_reached"
            break
        if (len(sent_items) + len(skipped_items)) >= max_inspections:
            stopped_reason = "max_inspections_reached"
            break

        cur_now = clock().astimezone(timezone.utc)
        pre_pace = check_offense_pace(
            ledger=ledger,
            now=cur_now,
            per_hour=per_hour,
            per_day=per_day,
            min_gap_s=min_gap_s,
        )
        if not pre_pace.allowed:
            stopped_reason = pre_pace.reason
            break

        active_browser = browser
        created_browser = False
        if active_browser is None:
            if browser_factory is None:
                raise ValueError("Live backfill requires `browser` or `browser_factory`")
            active_browser = browser_factory()
            created_browser = True

        try:
            res = execute_single_offense_dm(
                cand["user_handle"],
                ledger=ledger,
                browser=active_browser,
                intent=cand["intent"],
                comment_text=cand.get("comment_text") or "",
                source_comment_id=cand["source_comment_id"],
                context=cand["context"],
                per_hour=per_hour,
                per_day=per_day,
                min_gap_s=min_gap_s,
                use_llm=use_llm,
                rng=r,
                now=cur_now,
                coo_recipient=coo_recipient,
                coo_notifier=coo_notifier,
                extra_avoid_openers=run_openers,
            )
        finally:
            if created_browser and active_browser is not None:
                active_browser.close()

        outcome = str(res.get("outcome") or "")
        if outcome == "sent":
            sent_items.append(res)
            if res.get("opener_text"):
                run_openers.append(str(res["opener_text"]))
            has_more_eligible = idx + 1 < len(eligible)
            if len(sent_items) < eff_cap and has_more_eligible:
                after_now = clock().astimezone(timezone.utc)
                next_pace = check_offense_pace(
                    ledger=ledger,
                    now=after_now,
                    per_hour=per_hour,
                    per_day=per_day,
                    min_gap_s=0.0,
                )
                if not next_pace.allowed:
                    stopped_reason = next_pace.reason
                    break
                prev_gap = next_offense_gap_sec(
                    rng=r,
                    min_s=min_gap_s,
                    max_s=max_gap_s,
                    prev_gap_s=prev_gap,
                    now=after_now,
                )
                sleeper(prev_gap)
        elif outcome == "circuit_breaker_tripped":
            skipped_items.append(res)
            stopped_reason = f"circuit_breaker_tripped:{res.get('trigger', '')}"
            break
        elif outcome.startswith("paced:"):
            stopped_reason = str(res.get("pace_reason") or outcome)
            break
        else:
            skipped_items.append(res)
            if idx + 1 < len(eligible) and len(sent_items) < eff_cap:
                sleeper(round(r.uniform(3.5, 7.5), 2))

    return {
        "generated_at": _iso(clock()),
        "mode": "live",
        "dry_run": False,
        "comment_replies_posted": 0,
        "source_ledger": str(Path(comment_ledger_path)),
        "total_sent_comment_replies": scan["total_sent_replies"],
        "eligible_before_run": len(eligible),
        "sent_count": len(sent_items),
        "skipped_count": len(skipped_items),
        "remaining_eligible_count": max(0, len(eligible) - len(sent_items) - len(skipped_items)),
        "stopped_reason": stopped_reason,
        "sent": sent_items,
        "skipped": skipped_items,
    }


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 4. DEFENSE — answer a thread the user opened, or escalate it
# ═══════════════════════════════════════════════════════════════════════════════════════════════
_OUTBOUND_PREVIEW_RE = re.compile(r"^\s*(?:you|คุณ)\s*[:：]\s*", re.IGNORECASE)
_COS_TITLE_RE = re.compile(r"(?:^|[^a-z0-9])(?:coo|cos)(?:$|[^a-z0-9])", re.IGNORECASE)
_COS_SENDER_BOX = "project_head-bl-dm"
_COO_TITLE_RE = _COS_TITLE_RE
_COO_SENDER_BOX = _COS_SENDER_BOX
DEFAULT_DM_TYPING_SETTLE_SECONDS = 75.0
DM_HOLDING_SILENCE_SECONDS = 3 * 3600
DM_NEAR_DUPLICATE_RATIO = 0.78
_DM_HOLDING_ACK_RE = re.compile(
    r"(?:เดี๋ยวแอดมินตรวจสอบ|ขอเช็คให้ก่อน|ขอเช็กให้ก่อน|กำลังตรวจสอบให้|แอดมินขอตรวจสอบ|แอดมินขออนุญาตตรวจสอบ|รอแอดมินตรวจสอบ|ตรวจสอบการผูกพาร์ทเนอร์แล้วแจ้งผลกลับ|ระบบเช็กพาร์ทเนอร์ของเราขัดข้องชั่วคราว)",
    re.IGNORECASE,
)


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 4b. APPROVED MANUAL REPLY CARD (`card-reply` / `send-reply` for COS via `/run`)
# ═══════════════════════════════════════════════════════════════════════════════════════════════
APPROVED_REPLY_MAX_BUBBLES = 6
APPROVED_REPLY_MAX_CHARS = 300
APPROVED_REPLY_CARD_TIMEOUT_S = 3600
_CASE_ID_RE = re.compile(r"^#?[A-Za-z0-9_.-]{1,32}$")
_APPROVED_REPLY_LOCK_OWNER = "run-card-bl-dm"
_APPROVED_REPLY_FLOCK_NAME = ".approved_reply_card.flock"


def _norm_ws(text: str | None) -> str:
    return " ".join(str(text or "").split()).strip()


def _normalize_case_id(case_id: str | None) -> str:
    raw = str(case_id or "").strip()
    if not raw:
        return ""
    if not _CASE_ID_RE.fullmatch(raw):
        raise ValueError(f"invalid --case-id {raw!r}: expected #?[A-Za-z0-9_.-]{{1,32}}")
    return raw.lstrip("#")


def _reconciled_marker_path(key: str, state_dir: str | Path) -> Path:
    return Path(state_dir) / "approved_replies" / f"{key}.reconciled"


def mark_approved_reply_reconciled(
    key: str,
    state_dir: str | Path,
    *,
    sent_parts: int = 0,
    reconcile_mode: str = "sent",
) -> Path:
    """Write `<state_dir>/approved_replies/<key>.reconciled` (0o640, O_NOFOLLOW) after full delivery."""
    root = Path(state_dir) / "approved_replies"
    root.mkdir(parents=True, exist_ok=True, mode=0o750)
    marker = root / f"{key}.reconciled"
    payload = (
        json.dumps(
            {
                "key": key,
                "sent_parts": int(sent_parts),
                "reconcile_mode": reconcile_mode,
                "ts": utc_now_iso(),
            },
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(str(root), dir_flags)
    fd = -1
    try:
        file_flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(marker.name, file_flags, 0o640, dir_fd=dir_fd)
        with os.fdopen(fd, "wb", closefd=False) as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.fchmod(fd, 0o640)
        except OSError:
            pass
    finally:
        if fd >= 0:
            os.close(fd)
        os.close(dir_fd)
    return marker


@contextmanager
def approved_reply_card_flock(state_dir: str | Path) -> Iterator[None]:
    """Serialize `/run` approved-reply cards FIFO per channel before launching Playwright/CDP."""
    root = Path(state_dir)
    root.mkdir(parents=True, exist_ok=True, mode=0o750)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(str(root), dir_flags)
    fd = -1
    try:
        file_flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(_APPROVED_REPLY_FLOCK_NAME, file_flags, 0o600, dir_fd=dir_fd)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        if hasattr(fcntl, "flock"):
            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if hasattr(fcntl, "flock"):
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        if fd >= 0:
            os.close(fd)
        os.close(dir_fd)


def _compute_tail_reconcile(messages: Sequence[Any], parts: Sequence[str]) -> tuple[str, int]:
    """Determine Gate-7 reconciliation mode from outbound thread tail (never fooled by peer echo)."""
    norm_parts = [_norm_ws(p) for p in parts if _norm_ws(p)]
    if not norm_parts:
        return "fresh", 0
    msgs = list(messages or ())
    # Case A: all bubbles already sent in order inside the last max(6, len(parts)*2) outbound bubbles.
    out_texts = [
        _norm_ws(getattr(m, "text", ""))
        for m in msgs
        if getattr(m, "direction", "") == "out" and _norm_ws(getattr(m, "text", ""))
    ]
    window = out_texts[-max(6, len(norm_parts) * 2) :]
    idx = 0
    for txt in window:
        if txt == norm_parts[idx]:
            idx += 1
            if idx == len(norm_parts):
                return "already_delivered", len(norm_parts)

    # Case B: longest outbound prefix 1 <= k < len(parts) sitting at the very tail of the live thread.
    for k in range(len(norm_parts) - 1, 0, -1):
        if len(msgs) < k:
            continue
        tail = msgs[-k:]
        if not all(getattr(m, "direction", "") == "out" for m in tail):
            continue
        tail_texts = [_norm_ws(getattr(m, "text", "")) for m in tail]
        if tail_texts == norm_parts[:k]:
            return "resumed", k
    return "fresh", 0


def check_approved_reply_args(
    *,
    conv_id: str | None,
    handle: str | None,
    bubbles: Sequence[str],
) -> str:
    """Validate manual approved BL TikTok DM reply inputs (empty string = OK)."""
    cid = str(conv_id or "").strip()
    h = _clean_handle(handle)
    if not cid and not h:
        return "at least one of --conv-id or --handle is required"
    if not 1 <= len(bubbles) <= APPROVED_REPLY_MAX_BUBBLES:
        return f"1 to {APPROVED_REPLY_MAX_BUBBLES} --bubble arguments are required"
    for idx, raw in enumerate(bubbles, 1):
        b = str(raw or "")
        if not b or b != b.strip():
            return f"bubble {idx} must be non-empty with no leading or trailing whitespace"
        if "\n" in b or "\r" in b:
            return f"bubble {idx} must be a single line (use separate --bubble flags for multi-bubble sends)"
        if len(b) > APPROVED_REPLY_MAX_CHARS:
            return f"bubble {idx} exceeds {APPROVED_REPLY_MAX_CHARS} chars ({len(b)})"
        if any(ord(c) < 32 for c in b) or any(0x202A <= ord(c) <= 0x202E or 0x2066 <= ord(c) <= 0x2069 for c in b):
            return f"bubble {idx} holds a hidden control character"
        if EMOJI_RE.search(b):
            return f"bubble {idx} contains an emoji"
        if DOMAIN_OR_URL_RE.search(b):
            return f"bubble {idx} contains a URL or domain (blocked server-side in TikTok DM)"
        if _states_a_percentage(b):
            return f"bubble {idx} states a percentage rate"
        for g in BANNED_SOCIAL_GLYPHS:
            if g in b:
                return f"bubble {idx} contains banned glyph U+{ord(g):04X}"
    return ""


def approved_reply_key(
    *,
    channel_slug: str,
    conv_id: str | None,
    handle: str | None,
    after: str | None,
    bubbles: Sequence[str],
) -> str:
    payload = [
        str(channel_slug or "").strip().lower(),
        str(conv_id or "").strip(),
        _clean_handle(handle),
        str(after or "").strip(),
        *[str(b) for b in bubbles],
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def claim_approved_reply(key: str, state_dir: str | Path) -> Path:
    """Record a single-attempt claim before sending so a retried card never double-sends."""
    root = Path(state_dir) / "approved_replies"
    root.mkdir(parents=True, exist_ok=True, mode=0o750)
    target = root / key
    try:
        target.mkdir(mode=0o750)
    except FileExistsError:
        raise DmRefused(
            "already_attempted",
            f"approved reply {key} was already attempted once; read the thread before writing a new one",
        ) from None
    return target


def build_send_reply_command(
    *,
    channel_slug: str,
    conv_id: str | None,
    handle: str | None,
    after: str | None,
    bubbles: Sequence[str],
    folder: str = "auto",
    allow_after_out: bool = False,
    case_id: str | None = None,
) -> str:
    """Render the exact quoted `/run` card command so the CEO inspects every bubble before tapping."""
    clean_case = _normalize_case_id(case_id)
    words = [
        ".venv/bin/python",
        "-m",
        "tools.bl_dm",
        "send-reply",
        f"--channel={channel_slug}",
    ]
    cid = str(conv_id or "").strip()
    h = _clean_handle(handle)
    aft = str(after or "").strip()
    if cid:
        words.append(f"--conv-id={cid}")
    if h:
        words.append(f"--handle={h}")
    if aft:
        words.append(f"--after={aft}")
    if clean_case:
        words.append(f"--case-id={clean_case}")
    if folder and folder != "auto":
        words.append(f"--folder={folder}")
    if allow_after_out:
        words.append("--allow-after-out")
    for b in bubbles:
        words.append(f"--bubble={b}")
    words.extend(["--lock-wait=240", "--live", "--from-run-card"])
    # A Run card has no session of its own; without an owner id the browser lock refuses it.
    return f"cd {REPO_ROOT} && BL_DM_LIVE=1 ORG_SESSION_ID={_APPROVED_REPLY_LOCK_OWNER} " + " ".join(shlex.quote(w) for w in words)


def _fit_card_text(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def build_approved_reply_ask_run_argv(
    *,
    channel_slug: str,
    conv_id: str | None,
    handle: str | None,
    after: str | None,
    bubbles: Sequence[str],
    why: str,
    folder: str = "auto",
    allow_after_out: bool = False,
    case_id: str | None = None,
) -> list[str]:
    """Build `tools/ask_run.py create` argv for one red TikTok DM reply card (case-id only, no @handle)."""
    clean_case = _normalize_case_id(case_id)
    cmd = build_send_reply_command(
        channel_slug=channel_slug,
        conv_id=conv_id,
        handle=handle,
        after=after,
        bubbles=bubbles,
        folder=folder,
        allow_after_out=allow_after_out,
        case_id=clean_case or None,
    )
    what_label = f"ส่ง TikTok DM เคส #{clean_case}" if clean_case else f"ส่ง TikTok DM ({channel_slug})"
    return [
        sys.executable,
        str(REPO_ROOT / "tools" / "ask_run.py"),
        "create",
        "--host", "contabo",
        "--risk", "red",
        "--timeout", str(APPROVED_REPLY_CARD_TIMEOUT_S),
        "--no-spend", "approved TikTok DM reply; spends nothing",
        "--what", _fit_card_text(what_label, 40),
        "--does", _fit_card_text(f"{len(bubbles)} ข้อความ - อ่านเต็มในคำสั่งด้านล่าง", 70),
        "--impact", _fit_card_text("ลูกค้าเห็นข้อความทันที", 70),
        "--why", why.strip(),
        "--expected", "ส่งครบและบันทึกลง ledger แล้ว",
        "--command", cmd,
    ]


def _after_matches_thread(state: Any, aft: str, *, allow_after_out: bool) -> tuple[bool, str]:
    msgs = list(getattr(state, "messages", None) or ())
    norm_aft = _norm_ws(aft)
    last_txt = _norm_ws(getattr(msgs[-1], "text", "")) if msgs else ""
    if last_txt == norm_aft:
        return True, last_txt
    inc_txt = _norm_ws(getattr(state, "incoming_text", ""))
    if inc_txt and inc_txt == norm_aft:
        return True, inc_txt
    last_is_out = bool(msgs) and getattr(msgs[-1], "direction", "") == "out"
    last_is_holding_ack = last_is_out and bool(_DM_HOLDING_ACK_RE.search(last_txt))
    if allow_after_out or last_is_holding_ack:
        for m in reversed(msgs):
            if getattr(m, "direction", "") == "in":
                peer_txt = _norm_ws(getattr(m, "text", ""))
                if peer_txt == norm_aft:
                    return True, peer_txt
                break
    return False, last_txt


def run_approved_reply(
    *,
    channel: ChannelSettings,
    state_dir: str | Path,
    ledger: DMLedger,
    browser: Any,
    conv_id: str | None,
    handle: str | None,
    after: str | None,
    bubbles: Sequence[str],
    folder: str = "auto",
    allow_after_out: bool = False,
    case_id: str | None = None,
    live: bool = False,
    from_run_card: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Send ONE approved manual reply on TikTok DM with Gate-7 partial-bubble tail reconciliation."""
    err = check_approved_reply_args(conv_id=conv_id, handle=handle, bubbles=bubbles)
    if err:
        raise ValueError(err)
    clean_case = _normalize_case_id(case_id)

    cid = str(conv_id or "").strip()
    h = _clean_handle(handle)
    aft = str(after or "").strip()
    parts = [str(b) for b in bubbles]
    key = approved_reply_key(
        channel_slug=channel.slug,
        conv_id=cid,
        handle=h,
        after=aft,
        bubbles=parts,
    )
    claim_path = Path(state_dir) / "approved_replies" / key
    reconciled_path = _reconciled_marker_path(key, state_dir)

    if live:
        if not from_run_card:
            raise LiveGateBlocked("send-reply --live runs ONLY from an approved /run reply card (--from-run-card)")
        ok, refusal = check_live_gate(state_dir, dict(env) if env is not None else None)
        if not ok:
            raise LiveGateBlocked(refusal)
        if reconciled_path.exists():
            raise DmRefused(
                "already_reconciled",
                f"approved reply {key} already completed and reconciled",
            )

    if not live or getattr(browser, "dry_run", True):
        if aft:
            state_dry = (
                browser.read_thread(h)
                if (h and (from_run_card or not cid))
                else browser.read_conversation(cid, allow_unread=False, folder=folder)
            )
            if state_dry.exists is None:
                raise DmRefused("unreadable", state_dry.detail or "the thread could not be read")
            matched_dry, seen_dry = _after_matches_thread(state_dry, aft, allow_after_out=allow_after_out)
            if not matched_dry:
                raise DmRefused(
                    "last_message_changed",
                    f"the last message in the room changed (seen {seen_dry[:80]!r}, expected {aft[:80]!r})",
                )
        return {
            "channel": channel.slug,
            "key": key,
            "conv_id": cid,
            "handle": h,
            "case_id": clean_case,
            "parts": parts,
            "sent_parts": 0,
            "status": "dry_run",
            "command": build_send_reply_command(
                channel_slug=channel.slug,
                conv_id=cid,
                handle=h,
                after=aft,
                bubbles=parts,
                folder=folder,
                allow_after_out=allow_after_out,
                case_id=clean_case or None,
            ),
        }

    # Take the browser lock first: a lock refusal sends nothing, so it must not use up the claim.
    acquire = getattr(browser, "_acquire_home_lock", None)
    if callable(acquire):
        acquire()

    # Profile-first live thread read for Gate-7 reconciliation and --after guard.
    state: Any = None
    used_profile_read = False
    read_thread_fn = getattr(browser, "read_thread", None)
    read_conv_fn = getattr(browser, "read_conversation", None)
    need_read = bool(aft or from_run_card or claim_path.exists())
    if need_read:
        if h and (from_run_card or not cid) and callable(read_thread_fn):
            state = read_thread_fn(h)
            used_profile_read = True
            if cid and callable(read_conv_fn) and (
                state is None
                or getattr(state, "exists", None) is None
                or not list(getattr(state, "messages", None) or ())
            ):
                state = read_conv_fn(cid, allow_unread=True, folder=folder)
                used_profile_read = False
        elif cid and callable(read_conv_fn):
            state = read_conv_fn(cid, allow_unread=True, folder=folder)
        elif h and callable(read_thread_fn):
            state = read_thread_fn(h)
            used_profile_read = True

        if state is not None and getattr(state, "exists", None) is None:
            if aft or claim_path.exists():
                raise DmRefused("unreadable", str(getattr(state, "detail", "") or "the thread could not be read"))
        msgs = list(getattr(state, "messages", None) or ()) if state is not None else []
        reconcile_mode, k = _compute_tail_reconcile(msgs, parts)
    else:
        msgs = []
        reconcile_mode, k = "fresh", 0

    if reconcile_mode == "already_delivered":
        if not claim_path.exists():
            claim_approved_reply(key, state_dir)
        mark_approved_reply_reconciled(key, state_dir, sent_parts=0, reconcile_mode="already_delivered")
        eff_handle = _clean_handle(getattr(state, "handle", "") or h) or f"conv:{cid}"
        if ledger is not None:
            _record_plan(
                ledger,
                {
                    "user_handle": eff_handle,
                    "conv_id": cid,
                    "intent": "approved_reply",
                    "first_message_text": "\n".join(parts),
                    "parts": parts,
                    "reply_kind": "approved_run_card_reply",
                    "broker": "",
                },
                mode="defense",
                first_message=False,
                status="sent",
            )
            ledger.clear_needs_human(eff_handle)
            upd_preview = getattr(ledger, "update_last_handled_preview", None)
            if callable(upd_preview):
                upd_preview(eff_handle, parts[-1], external_id=cid)
        return {
            "channel": channel.slug,
            "key": key,
            "conv_id": cid,
            "handle": eff_handle,
            "case_id": clean_case,
            "parts": parts,
            "sent_parts": 0,
            "status": "sent",
            "reconcile_mode": "already_delivered",
        }

    if reconcile_mode == "resumed":
        to_send = parts[k:]
        eff_allow_out = True
        mode_label = f"resumed_from_bubble_{k + 1}"
    else:
        if aft and state is not None:
            matched, seen_txt = _after_matches_thread(state, aft, allow_after_out=allow_after_out)
            if not matched:
                raise DmRefused(
                    "last_message_changed",
                    f"the last message in the room changed (seen {seen_txt[:80]!r}, expected {aft[:80]!r})",
                )
        to_send = parts
        eff_allow_out = allow_after_out
        mode_label = "fresh"

    if not claim_path.exists():
        claim_approved_reply(key, state_dir)

    send_res = (
        browser.send_dm(h, to_send, allow_existing=True, allow_after_out=eff_allow_out)
        if ((used_profile_read and h) or not cid)
        else browser.reply_conversation(cid, to_send, folder=folder, allow_after_out=eff_allow_out)
    )
    eff_handle = _clean_handle(send_res.get("handle") or h) or f"conv:{cid}"
    status_str = str(send_res.get("status") or "sent")
    sent_count = int(send_res.get("sent_parts") or 0)
    if ledger is not None:
        _record_plan(
            ledger,
            {
                "user_handle": eff_handle,
                "conv_id": cid,
                "intent": "approved_reply",
                "first_message_text": "\n".join(parts),
                "parts": parts,
                "reply_kind": "approved_run_card_reply",
                "broker": "",
            },
            mode="defense",
            first_message=False,
            status=status_str,
        )
    # A person has answered: mark reconciled, clear escalation, and update preview only on full send.
    if status_str == "sent":
        mark_approved_reply_reconciled(key, state_dir, sent_parts=sent_count, reconcile_mode=mode_label)
        if ledger is not None:
            ledger.clear_needs_human(eff_handle)
            upd_preview = getattr(ledger, "update_last_handled_preview", None)
            if callable(upd_preview):
                upd_preview(eff_handle, parts[-1], external_id=cid)
    return {
        "channel": channel.slug,
        "key": key,
        "conv_id": cid,
        "handle": eff_handle,
        "case_id": clean_case,
        "parts": parts,
        "sent_parts": sent_count,
        "status": status_str,
        "reconcile_mode": mode_label,
        **(
            {"resumed_from_index": k}
            if k > 0
            else {}
        ),
        **(
            {"total_parts": int(send_res["total_parts"])}
            if send_res.get("total_parts") is not None
            else {}
        ),
        **(
            {"unsent_parts": list(send_res["unsent_parts"])}
            if send_res.get("unsent_parts")
            else {}
        ),
        **(
            {"blocked_bubbles": list(send_res["blocked_bubbles"])}
            if send_res.get("blocked_bubbles")
            else {}
        ),
    }


def run_send_reply_card_serialized(
    args: argparse.Namespace,
    config: dict[str, Any],
    *,
    channel: ChannelSettings,
    ledger: DMLedger,
    browser_builder: Callable[..., Any] | None = None,
    lock_releaser: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_lock_attempts: int = 10,
    lock_retry_sleep_s: float = 15.0,
) -> dict[str, Any]:
    """Serialize live `/run` reply cards with flock, auto-clear orphan locks, use own_tab=True, and retry HomeLockHeld."""
    builder = browser_builder or _build_browser
    if lock_releaser is None:
        from tools import home_lock as _hl

        releaser: Callable[..., Any] = _hl.release
    else:
        releaser = lock_releaser

    with approved_reply_card_flock(args.state_dir):
        try:
            releaser(channel.home_lock_key, owner=_APPROVED_REPLY_LOCK_OWNER)
        except Exception:
            pass
        attempts = max(1, int(max_lock_attempts))
        for attempt in range(1, attempts + 1):
            browser = builder(args, config, own_tab=True)
            try:
                return run_approved_reply(
                    channel=channel,
                    state_dir=args.state_dir,
                    ledger=ledger,
                    browser=browser,
                    conv_id=args.conv_id,
                    handle=args.handle,
                    after=args.after,
                    bubbles=args.bubble,
                    folder=args.folder,
                    allow_after_out=bool(args.allow_after_out),
                    case_id=getattr(args, "case_id", ""),
                    live=True,
                    from_run_card=True,
                )
            except HomeLockHeld:
                if attempt >= attempts:
                    raise
                sleep_fn(lock_retry_sleep_s)
            finally:
                browser.close()
    raise RuntimeError("unreachable")


def _is_near_duplicate_dm_outbound(
    candidate_text: str,
    last_outbound_text: str,
    *,
    ratio_threshold: float = DM_NEAR_DUPLICATE_RATIO,
) -> tuple[bool, str]:
    cand_norm = " ".join(str(candidate_text or "").split()).strip().casefold()
    prev_norm = " ".join(str(last_outbound_text or "").split()).strip().casefold()
    if not cand_norm or not prev_norm:
        return False, ""
    if cand_norm == prev_norm:
        return True, "exact_duplicate_outbound"
    if _DM_HOLDING_ACK_RE.search(cand_norm) and _DM_HOLDING_ACK_RE.search(prev_norm):
        return True, "duplicate_holding_ack_pattern"
    sim = difflib.SequenceMatcher(None, cand_norm, prev_norm).ratio()
    if sim >= float(ratio_threshold):
        return True, f"near_duplicate_outbound({sim:.2f})"
    return False, ""


def filter_settled_inbox_rows(
    inbox_rows: Sequence[Mapping[str, Any]],
    ledger: DMLedger,
    *,
    settle_seconds: float,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Filter `should_inspect_inbox_row` candidates through an adaptive 35s/75s quiet typing-settle debounce."""
    ready: list[dict[str, Any]] = []
    debounced = 0
    for item in inbox_rows:
        if not should_inspect_inbox_row(item, ledger):
            continue
        if settle_seconds <= 0:
            ready.append(dict(item))
            continue
        cid = str(item.get("conv_id") or "").strip()
        handle = _clean_handle(item.get("handle"))
        conv_key = cid or handle
        preview_raw = str(
            item.get("preview_text")
            or item.get("snippet")
            or item.get("preview")
            or ""
        ).strip()
        pnorm = normalize_preview_text(preview_raw) or "unread_no_preview"
        is_media_preview = preview_raw.startswith("[") and preview_raw.endswith("]")
        eff_settle = (
            min(float(settle_seconds), 35.0)
            if (float(settle_seconds) >= 75.0 and not is_media_preview and 0 < len(preview_raw) <= 24)
            else float(settle_seconds)
        )
        settled, _rem = ledger.check_typing_settled(
            conv_key,
            pnorm,
            settle_seconds=eff_settle,
            now=now,
        )
        if settled:
            ready.append(dict(item))
        else:
            debounced += 1
    return ready, debounced


def is_outbound_preview(raw: str | None) -> bool:
    """True when TikTok's inbox snippet explicitly carries an outbound prefix ('You: ...' / 'คุณ: ...')."""
    return bool(_OUTBOUND_PREVIEW_RE.match(str(raw or "")))


def normalize_preview_text(raw: str | None) -> str:
    """Normalize an inbox row preview or recorded message line for unread-race diffing."""
    if not raw:
        return ""
    stripped = _OUTBOUND_PREVIEW_RE.sub("", str(raw))
    cleaned = clean_bubble_text(stripped)
    collapsed = " ".join(cleaned.split())
    collapsed = re.sub(r"(?:\.{2,}|\u2026)+\s*$", "", collapsed).strip()
    return collapsed.casefold()


def preview_matches_recorded(
    preview_raw: str | None,
    *,
    last_handled_preview: str | None = None,
    recent_messages: Sequence[Mapping[str, Any]] = (),
) -> bool:
    """True when the sidebar snippet matches the latest recorded/handled message in `bl_dm.sqlite3`.

    Handles multi-bubble inbound turns (where `incoming_text` joined bubbles with `\\n` while the
    sidebar snippet shows only the last bubble), multi-line outbound replies, and sidebar ellipsis
    truncation so:
      - A split-second customer reply arriving while the thread was open (`unread == 0`, sidebar
        shows new reply != DB's last outbound message) returns `False` -> selected & answered!
      - An already-recorded `needs_human` / escalated thread (`unread == 0`, sidebar still shows
        the same escalated inbound message) returns `True` -> NOT re-opened on every 5-minute tick!
    """
    raw = str(preview_raw or "").strip()
    norm_p = normalize_preview_text(raw)
    if not norm_p:
        return True
    was_truncated = raw.rstrip().endswith(("...", "\u2026")) or len(raw) >= 75

    candidates: list[str] = []
    if last_handled_preview:
        candidates.append(str(last_handled_preview))
        candidates.extend(ln for ln in str(last_handled_preview).splitlines() if ln.strip())

    if recent_messages:
        newest = recent_messages[0]
        newest_dir = str(newest.get("direction") or "")
        turn_msgs: list[Mapping[str, Any]] = []
        for m in recent_messages:
            if str(m.get("direction") or "") != newest_dir:
                break
            turn_msgs.append(m)
        for m in turn_msgs:
            txt = str(m.get("text") or "")
            if txt:
                candidates.append(txt)
                candidates.extend(ln for ln in txt.splitlines() if ln.strip())

    for cand in candidates:
        norm_c = normalize_preview_text(cand)
        if not norm_c:
            continue
        if norm_p == norm_c:
            return True
        if (was_truncated or len(norm_p) >= 16) and norm_c.startswith(norm_p):
            return True
    return False


# Holds the planner has since learned to answer: the chat is tried again, once. A second hold is
# recorded as `retried:<reason>`, which no longer matches, so a chat is never re-opened every tick.
_RETRY_ONCE_HOLD_RE = re.compile(r"unsupported_media|lunar_agno_policy_rejected\(too_many_questions:\d+\).*", re.S)


def _hold_is_retryable(conv: Mapping[str, Any] | None) -> bool:
    return bool(
        conv
        and int(conv.get("needs_human") or 0) == 1
        and _RETRY_ONCE_HOLD_RE.fullmatch(str(conv.get("needs_human_reason") or ""))
    )


def should_inspect_inbox_row(item: Mapping[str, Any], ledger: DMLedger) -> bool:
    """Decide whether `defense --inbox` should open & inspect a visible inbox/requests row."""
    is_unread = bool(
        item.get("unread")
        or item.get("has_unread")
        or int(item.get("unread_count") or 0) > 0
    )
    if is_unread:
        return True

    preview_raw = str(
        item.get("preview_text")
        or item.get("snippet")
        or item.get("preview")
        or ""
    ).strip()
    if bool(item.get("preview_is_outbound")) or is_outbound_preview(preview_raw):
        return False
    if re.search(r"unlock a streak|keep interacting with each other", preview_raw, re.I):
        return False

    cid = str(item.get("conv_id") or "").strip()
    handle = _clean_handle(item.get("handle"))
    folder = str(item.get("folder") or "inbox")

    conv, recent_msgs = ledger.get_conversation_and_recent_messages(
        external_id=cid or None,
        user_handle=handle or None,
    )
    if conv is not None:
        # Auto-heal legacy `needs_human_reason == 'video'` threads (frozen before Shared-Video Matcher existed)
        if (
            int(conv.get("needs_human") or 0) == 1
            and str(conv.get("needs_human_reason") or "") == "video"
            and str(conv.get("user_handle") or handle).casefold() != "mypasakon"
        ):
            return True
        if _hold_is_retryable(conv):
            return True
        # CEO Rule (2026-12-19): in `folder == "requests"` (`คำขอส่งข้อความ`), NEVER require a red
        # unread dot — inspect every non-escalated Message Request with 0 outbound admin replies so
        # replying automatically Accepts & moves the trader into the main Inbox!
        if (
            folder == "requests"
            and int(conv.get("needs_human") or 0) == 0
            and not any(str(m.get("direction") or "") == "out" for m in recent_msgs)
        ):
            return True
        if not normalize_preview_text(preview_raw):
            return False
        return not preview_matches_recorded(
            preview_raw,
            last_handled_preview=conv.get("last_handled_preview"),
            recent_messages=recent_msgs,
        )

    # Unrecorded conversation with unread == 0: inspect if in Message requests OR if visible in
    # main inbox with a non-outbound peer preview (catches first-turn split-second replies too;
    # `_handle_opened_defense_thread` stamps `last_handled_preview` so historical threads open once).
    if folder == "requests":
        return True
    return bool(normalize_preview_text(preview_raw))


def _parse_recipient_spec(spec: str) -> tuple[str, str | None]:
    raw = (spec or "").strip()
    if ":" in raw:
        maybe_host, rest = raw.split(":", 1)
        if maybe_host.lower() in ("mac", "contabo", "winbox") and rest.strip():
            return rest.strip(), maybe_host.lower()
    return raw, None


def resolve_cos_recipient(
    explicit: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    allow_remote_scan: bool = True,
    agy_sessions_dir: Path | None = None,
) -> tuple[str, str | None]:
    """Discover the active COS session (`(box, host)`), prioritizing:
    1. `--cos-recipient` / `--coo-recipient` CLI option, `BL_DM_COS_RECIPIENT`/`BL_DM_COO_RECIPIENT`
       or `LUNAR_COS_BOX`/`LUNAR_COO_BOX` env var (supports `mac:project_head-...`; `coo` is the local
       mailbox, never an AGY room).
    2. Local `state/agy-sessions/*.json` with `lane == 'coo'` or `role == 'coo'`.
    3. Cross-host `tools.send_to_agy.list_conversations(hosts=('contabo', 'mac'))` matching
       `lane == 'coo'`, `role == 'coo'`, `coo-*`, or `project_head-*` with `COO`/`COS` in title.
    4. Fallback `('coo', None)` (local Claude `coo` mailbox + `mail_wake`).
    """
    eff_env = os.environ if env is None else env
    configured = (
        explicit
        or eff_env.get("BL_DM_COS_RECIPIENT")
        or eff_env.get("BL_DM_COO_RECIPIENT")
        or eff_env.get("LUNAR_COS_BOX")
        or eff_env.get("LUNAR_COO_BOX")
        or ""
    ).strip()
    if configured:
        return _parse_recipient_spec(configured)

    sess_dir = agy_sessions_dir or (REPO_ROOT / "state" / "agy-sessions")
    if sess_dir.is_dir():
        candidates: list[tuple[str, float, str, str | None]] = []
        for f in sess_dir.glob("*.json"):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                mtime = f.stat().st_mtime
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            box = str(rec.get("box") or f.stem).strip()
            lane = str(rec.get("lane") or "").strip().lower()
            role = str(rec.get("role") or "").strip().lower()
            host = str(rec.get("host") or "").strip().lower() or None
            updated = str(rec.get("updated_at") or "")
            if box and (lane == "coo" or role == "coo" or box.lower().startswith("coo-")):
                candidates.append((updated, mtime, box, host))
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return candidates[0][2], candidates[0][3]

    if allow_remote_scan:
        try:
            from tools import send_to_agy

            convs = send_to_agy.list_conversations(hosts=("contabo", "mac"), limit=25)
            for c in convs:
                box = str(c.get("box") or "").strip()
                lane = str(c.get("lane") or "").strip().lower()
                role = str(c.get("role") or "").strip().lower()
                title = str(c.get("title") or "")
                host = str(c.get("host") or "").strip().lower() or None
                if not box:
                    continue
                if (
                    lane == "coo"
                    or role == "coo"
                    or box.lower().startswith("coo-")
                    or (box.startswith("project_head-") and bool(_COO_TITLE_RE.search(title)))
                ):
                    return box, host
        except Exception:
            pass

    return "coo", None


def export_dm_case_file(
    *,
    user_handle: str,
    display_name: str,
    round_id: str,
    reason: str,
    messages: Sequence[DmMessage],
    screenshot_path: str = "",
    case_root: Path | None = None,
    channel: ChannelSettings | None = None,
) -> str:
    """Export a BL TikTok DM escalation into a group-readable case folder for the COS.

    Uses an in-memory SQLite shim matching the tables `lib.care.case_file.write` queries so
    `case_file.py` stays untouched for LINE. Never raises: returns "" on any export failure.
    """
    import sqlite3

    from lib.care import case_file

    clean_handle = user_handle.lstrip("@").strip()
    cid = f"tiktok:{clean_handle}"
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE care_queue (customer_id TEXT, text TEXT, media TEXT, received_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE care_outbox (recipient_id TEXT, payload_json TEXT, state TEXT, sent_at TEXT, created_at TEXT)"
        )
        for m in messages:
            ts = str(getattr(m, "timestamp", "") or "")
            txt = str(m.text or "")
            if m.direction == "out":
                payload = json.dumps([{"type": "text", "text": txt}], ensure_ascii=False)
                conn.execute(
                    "INSERT INTO care_outbox(recipient_id, payload_json, state, sent_at, created_at) VALUES (?,?,?,?,?)",
                    (cid, payload, "sent", ts, ts),
                )
            else:
                kinds = [{"type": str(m.kind)}] if getattr(m, "kind", "text") not in ("", "text") else []
                conn.execute(
                    "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?,?,?,?)",
                    (cid, txt, json.dumps(kinds, ensure_ascii=False), ts),
                )
        conn.commit()
        ch = channel or DEFAULT_CHANNEL
        path = case_file.write(
            conn,
            customer_id=cid,
            display_name=display_name,
            account_slug=ch.account_slug,
            round_id=round_id,
            reason=reason,
            media=[screenshot_path] if screenshot_path else (),
            root=case_root,
        )
        return str(path)
    except Exception as exc:  # noqa: BLE001 -- export failure must never stop the escalation
        print(f"bl_dm: case file not written: {type(exc).__name__}", file=sys.stderr)
        return ""
    finally:
        conn.close()


def backfill_broker_labels(
    ledger: DMLedger,
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """Idempotently audit/fix pre-PR #1109 `conversations.broker` labels using post-PR #1109 logic.

    Re-runs `extract_conversation_facts(group_turns(normalize_messages(...)))` on non-`dry_run`
    messages for every conversation that has a stored `broker`:
      - If facts yield an unambiguous `'xm'` or `'exness'` different from the stored label
        (e.g. an Exness thread mislabeled `'xm'`), updates it to the verified broker.
      - If facts yield `None` / `'other'` (e.g. multi-broker disambiguation prompt `"Exness หรือ XM"`
        or generic admin mention that pre-PR #1109 guessed as `'xm'`), clears `broker` to `NULL`.
      - Conversations with zero non-`dry_run` messages are left untouched.
    """
    conversations = ledger.list_conversations()
    changes: list[dict[str, Any]] = []
    unchanged = 0
    skipped_no_messages = 0
    scanned = 0

    for conv in conversations:
        old_raw = str(conv.get("broker") or "").strip().lower()
        if not old_raw:
            continue
        scanned += 1
        msgs = [
            m
            for m in ledger.list_messages(conversation_id=int(conv["id"]))
            if str(m.get("status") or "") != "dry_run"
        ]
        if not msgs:
            skipped_no_messages += 1
            continue
        norm_msgs = normalize_messages(msgs)
        facts = extract_conversation_facts(group_turns(norm_msgs))
        verified = facts.broker if facts.broker in ("xm", "exness") else None
        if verified == old_raw:
            unchanged += 1
            continue
        reason = "reclassified" if verified is not None else "cleared_ambiguous"
        changes.append(
            {
                "user_handle": str(conv["user_handle"]),
                "old_broker": old_raw,
                "new_broker": verified,
                "reason": reason,
            }
        )
        if apply:
            ledger.set_broker(str(conv["user_handle"]), verified)

    return {
        "mode": "apply" if apply else "dry_run",
        "dry_run": not apply,
        "scanned": scanned,
        "unchanged": unchanged,
        "skipped_no_messages": skipped_no_messages,
        "changed_count": len(changes),
        "changes": changes,
    }


def export_escalation_cases(
    ledger: DMLedger,
    *,
    case_root: Path | None = None,
    channel: ChannelSettings | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Idempotently export existing `bl_dm` escalation rows and screenshots into `/var/lib/org-care-cases/`."""
    ch = channel or DEFAULT_CHANNEL
    rows = ledger.list_escalations()
    exported: list[dict[str, Any]] = []
    with_screenshot = 0
    missing_screenshot = 0
    failed_count = 0

    for row in rows:
        handle = str(row.get("user_handle") or "").strip()
        if not handle:
            continue
        raw_shot = str(row.get("screenshot_path") or "").strip()
        shot_path = ""
        if raw_shot:
            cand = Path(raw_shot)
            if cand.is_file() and not cand.is_symlink():
                shot_path = str(cand)
                with_screenshot += 1
            else:
                missing_screenshot += 1
        conv = ledger.get_conversation(
            user_handle=handle,
            external_id=str(row.get("external_id") or "").strip() or None,
        )
        dm_messages: list[DmMessage] = []
        if conv is not None:
            for m in ledger.list_messages(conversation_id=int(conv["id"])):
                if str(m.get("status") or "") == "dry_run":
                    continue
                direction = "out" if str(m.get("direction") or "") == "out" else "in"
                dm_messages.append(
                    DmMessage(
                        direction=direction,
                        text=str(m.get("text") or ""),
                        kind="text",
                    )
                )
        round_id = str(row.get("inbound_key") or row.get("created_at") or "").strip() or "export"
        reason = str(row.get("reason") or "escalation").strip()
        if not apply:
            exported.append(
                {
                    "user_handle": handle,
                    "round_id": round_id,
                    "has_screenshot": bool(shot_path),
                    "message_count": len(dm_messages),
                    "case_file_path": "",
                }
            )
            continue
        out_path = export_dm_case_file(
            user_handle=handle,
            display_name=handle,
            round_id=round_id,
            reason=reason,
            messages=dm_messages,
            screenshot_path=shot_path,
            case_root=case_root,
            channel=ch,
        )
        if not out_path:
            failed_count += 1
        exported.append(
            {
                "user_handle": handle,
                "round_id": round_id,
                "has_screenshot": bool(shot_path),
                "message_count": len(dm_messages),
                "case_file_path": out_path,
            }
        )

    return {
        "mode": "apply" if apply else "dry_run",
        "dry_run": not apply,
        "scanned": len(rows),
        "with_screenshot": with_screenshot,
        "missing_screenshot": missing_screenshot,
        "exported_count": sum(1 for item in exported if item["case_file_path"]) if apply else len(exported),
        "failed_count": failed_count,
        "exported": exported,
    }


def format_cos_escalation_alert(
    *,
    user_handle: str,
    display_name: str,
    conv_id: str,
    folder: str,
    latest_message: str,
    stage: str,
    reason: str,
    facts: Mapping[str, Any],
    messages: Sequence[DmMessage],
    screenshot_path: str | None,
    case_file_path: str | None = None,
) -> str:
    """Build a structured, human-readable escalation payload for COS."""
    host_tag = (os.environ.get("ORG_HOST") or "").strip()
    shot_display = "(not captured)"
    if screenshot_path:
        shot_display = f"{host_tag}:{screenshot_path}" if host_tag else screenshot_path

    transcript_lines: list[str] = []
    for m in list(messages)[-10:]:
        who = "ADMIN" if m.direction == "out" else "PEER"
        body = (m.text or "").strip() or f"[{m.kind}]"
        transcript_lines.append(f"  [{who}] {body}")
    transcript = "\n".join(transcript_lines) if transcript_lines else "  (empty)"

    name_part = f" ({display_name})" if display_name and display_name != user_handle else ""
    facts_json = json.dumps(dict(facts or {}), ensure_ascii=False, sort_keys=True)
    case_line = f"- Case File: {case_file_path}\n" if case_file_path else ""
    return (
        "[BL-DM AUTO-ESCALATION -> COS] Untaught customer question (reply held — zero guessing)\n"
        f"- Customer: @{user_handle.lstrip('@')}{name_part}\n"
        f"- Conv ID / Folder: {conv_id or '(handle)'} ({folder})\n"
        f"- Stage / Reason: {stage} ({reason})\n"
        f"- Facts: {facts_json}\n"
        f"- Latest Message: {latest_message}\n"
        f"- Chat Screenshot: {shot_display}\n"
        f"{case_line}"
        "- Recent Thread Transcript:\n"
        f"{transcript}"
    )


def deliver_cos_escalation_alert(
    alert_text: str,
    *,
    explicit_recipient: str | None = None,
    snippet: str = "",
) -> dict[str, Any]:
    """Deliver an escalation alert to the active COS AGY room (cross-host Mac/Contabo via
    `tools.send_to_agy.send`), falling back to local Claude `coo` mailbox + `mail_wake`.

    The fallback says `delivered` only when the session it wakes can read the letter: a box on
    this machine, named for one live session, written in full, and a wake that reached it.
    Anything else is `delivered: False` with the reason, also printed to stderr."""
    if not (alert_text or "").strip():
        detail = "empty alert text: nothing sent"
        print(f"bl_dm: COS escalation NOT delivered: {detail}", file=sys.stderr)
        return {"delivered": False, "recipient": "", "channel": "refused", "detail": detail}
    target_box, target_host = resolve_coo_recipient(explicit_recipient, allow_remote_scan=True)
    recipient_label = f"{target_host}:{target_box}" if target_host else target_box
    errors: list[str] = []

    if target_box and target_box != "coo":
        try:
            from tools import send_to_agy

            res = send_to_agy.send(
                target_box,
                alert_text,
                from_box=_COO_SENDER_BOX,
                host=target_host,
            )
            resolved_host = str(res.get("host") or target_host or "")
            resolved_box = str(res.get("to") or target_box)
            label = f"{resolved_host}:{resolved_box}" if resolved_host else resolved_box
            return {
                "delivered": True,
                "recipient": label,
                "channel": "send_to_agy",
                "detail": str(res.get("wake") or res.get("id") or "sent"),
            }
        except Exception as exc:
            # Type only: a subprocess error's text holds the ssh command line, and with it the letter.
            errors.append(f"send_to_agy({recipient_label}):{type(exc).__name__}")

    def failed(why: str) -> dict[str, Any]:
        detail = "; ".join([why, *errors])[:500]
        print(f"bl_dm: COS escalation NOT delivered: {detail}", file=sys.stderr)
        return {"delivered": False, "recipient": recipient_label, "channel": "failed", "detail": detail}

    fallback_role, fallback_sid = "coo", ""
    if target_box and "-" in target_box:
        cand_role, cand_sid = target_box.split("-", 1)
        if re.fullmatch(r"[a-z][a-z_]*", cand_role) and cand_sid.strip():
            fallback_role, fallback_sid = cand_role, cand_sid.strip()

    try:
        if target_host:
            from tools import send_to_agy

            here = send_to_agy.current_host()
            if target_host != here:
                return failed(f"mailbox fallback refused: a letter on {here} cannot be read on {target_host}")
        if not fallback_sid or fallback_sid == "fresh":
            from tools import send_to_cxo

            fallback_role = "coo"
            fallback_sid = send_to_cxo._active_session_id("coo") or ""
            if not fallback_sid or fallback_sid == "fresh":
                return failed("mailbox fallback refused: no live COS session to read the letter")
        fallback_box = f"{fallback_role}-{fallback_sid}"

        from lib import mailbox

        msg_path = mailbox.send(
            fallback_role,
            fallback_sid,
            alert_text,
            "project_head",
            "bl_dm",
        )
        if json.loads(Path(msg_path).read_text(encoding="utf-8")).get("body") != alert_text:
            return failed(f"mailbox({fallback_box}): the saved letter does not hold the alert text")
        from tools import mail_wake

        w = mail_wake.wake(fallback_box, label="BL-DM-ESCALATE")
        if not w.get("woke"):
            return failed(f"letter saved in {fallback_box} but no session was woken: {w.get('reason')}")
    except Exception as exc:
        return failed(f"mailbox:{type(exc).__name__}:{exc}")

    wake_detail = f"mailbox+wake:{w.get('reason', 'ok')}"
    if errors:
        wake_detail = f"{wake_detail}; prior={'; '.join(errors)}"
    return {
        "delivered": True,
        "recipient": fallback_box,
        "channel": "mailbox",
        "detail": f"{Path(msg_path).name}:{wake_detail}",
    }


def _safe_handle_slug(handle: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (handle or "").lstrip("@")).strip("._-")
    return cleaned[:40] or "unknown"
def _inbound_external_id(handle: str, text: str) -> str:
    """A stable id for an incoming message, so re-reading a thread does not duplicate it."""
    digest = hashlib.sha256(f"{handle.casefold()}\x00{text}".encode("utf-8")).hexdigest()[:20]
    return f"in:{digest}"


def _reconcile_dm_messages_with_ledger(
    dom_messages: Sequence[DmMessage],
    ledger_messages_newest_first: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Reconcile live DOM bubbles with `bl_dm.sqlite3` message ledger:
    1. Re-tag any DOM bubble whose normalized text matches a recorded `direction=='out'` admin message
       (fixes consecutive TikTok Web DM bubbles where TikTok hides our avatar link).
    2. Prepend earlier recorded ledger messages that scrolled above TikTok's virtualized DOM viewport
       so LuNar Agno receives the complete room transcript without context amnesia."""
    known_out_norms: set[str] = set()
    chron_ledger: list[dict[str, Any]] = []
    for rm in reversed(list(ledger_messages_newest_first or [])):
        r_dir = str(rm.get("direction") or "").strip().lower()
        r_txt = str(rm.get("text") or "").strip()
        if not r_txt or r_dir not in ("in", "out"):
            continue
        for line_part in [ln.strip() for ln in r_txt.splitlines() if ln.strip()] or [r_txt]:
            norm_p = normalize_preview_text(line_part)
            if r_dir == "out" and len(norm_p) >= 4:
                known_out_norms.add(norm_p)
            chron_ledger.append(
                {
                    "direction": r_dir,
                    "text": line_part,
                    "is_text": True,
                    "has_image": False,
                    "has_video": False,
                }
            )

    dom_items: list[dict[str, Any]] = []
    dom_norms_seen: set[str] = set()
    for m in dom_messages:
        txt = m.text if m.kind in ("text", "") else ""
        norm_t = normalize_preview_text(txt) if txt else ""
        eff_dir = m.direction
        if eff_dir == "in" and norm_t and len(norm_t) >= 4 and norm_t in known_out_norms:
            eff_dir = "out"
        if norm_t:
            dom_norms_seen.add(norm_t)
        dom_items.append(
            {
                "direction": eff_dir,
                "text": txt,
                "is_text": m.kind in ("text", "") and bool(m.text),
                "has_image": bool(m.has_image or m.kind == "image"),
                "has_video": bool(m.kind == "video"),
            }
        )

    if not chron_ledger:
        return dom_items

    # Prepend earlier ledger turns that occurred BEFORE the earliest visible DOM bubble
    first_dom_norm = next(
        (normalize_preview_text(d["text"]) for d in dom_items if d.get("text") and normalize_preview_text(d["text"])),
        "",
    )
    prefix: list[dict[str, Any]] = []
    for lm in chron_ledger:
        lnorm = normalize_preview_text(lm["text"])
        if first_dom_norm and lnorm == first_dom_norm:
            break
        if lnorm and lnorm not in dom_norms_seen:
            prefix.append(lm)
    return prefix + dom_items


def _dm_messages_for_lunar(messages: Sequence[DmMessage]) -> list[dict[str, Any]]:
    return [
        {
            "direction": m.direction,
            "text": m.text if m.kind in ("text", "") else "",
            "is_text": m.kind in ("text", "") and bool(m.text),
            "has_image": bool(m.has_image or m.kind == "image"),
            "has_video": bool(m.kind == "video"),
        }
        for m in messages
    ]


_CLIP_VID_ID_RE = re.compile(r"^\d{10,25}$")


def _default_comment_ledger_path(channel_slug: str) -> Path | None:
    slug = str(channel_slug or "").strip().lower()
    if slug == "black_liquidity":
        return REPO_ROOT / "state" / "bl-comment-reply" / "ledger.sqlite3"
    if slug == "mypasakon":
        return REPO_ROOT / "state" / "mpk-comment-reply" / "ledger.sqlite3"
    return None


def _lookup_comment_context_video_id(
    source_comment_id: str,
    *,
    channel_slug: str,
    comment_ledger_path: Path | None = None,
) -> str:
    """Resolve `source_comment_id` -> `actions.context` video_id strictly within `channel_slug`."""
    cid = str(source_comment_id or "").strip()
    ch = str(channel_slug or "").strip().lower()
    if not cid or not ch:
        return ""
    db_path = Path(comment_ledger_path) if comment_ledger_path is not None else _default_comment_ledger_path(ch)
    if db_path is None or not db_path.is_file():
        return ""
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        row = con.execute(
            "SELECT context FROM actions WHERE subject = ? AND LOWER(account) = ? ORDER BY id DESC LIMIT 1",
            (cid, ch),
        ).fetchone()
    except sqlite3.Error:
        return ""
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
    ctx = str(row[0] or "").strip() if row else ""
    return ctx if _CLIP_VID_ID_RE.fullmatch(ctx) else ""


def _resolve_dm_clip_video_id(
    messages: Sequence[DmMessage],
    *,
    shared_video_match: Mapping[str, Any] | None,
    source_comment_id: str,
    channel_slug: str,
    comment_ledger_path: Path | None = None,
) -> str:
    """Part C resolution order: shared clip id in chat -> source_comment_id -> comment ledger context."""
    for m in reversed(list(messages or ())):
        if getattr(m, "direction", "") != "in":
            continue
        vid = str(getattr(m, "shared_video_id", "") or "").strip()
        if _CLIP_VID_ID_RE.fullmatch(vid):
            return vid
    if isinstance(shared_video_match, Mapping):
        mv = str(shared_video_match.get("video_id") or "").strip()
        if _CLIP_VID_ID_RE.fullmatch(mv):
            return mv
    return _lookup_comment_context_video_id(
        source_comment_id,
        channel_slug=channel_slug,
        comment_ledger_path=comment_ledger_path,
    )


def _handle_opened_defense_thread(
    state: ThreadState,
    *,
    fallback_handle: str,
    conv_id: str,
    folder: str,
    ledger: DMLedger,
    config: dict[str, Any],
    browser: BlDmBrowser,
    private_vars: dict[str, str],
    live: bool,
    engine: str = "template",
    sidebar_preview: str = "",
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    standby_seconds: int = 1200,
    channel: ChannelSettings | None = None,
    test_viewer_config: Path | None = None,
    comment_ledger_path: Path | None = None,
    clip_video_ids_path: Path | None = None,
    clip_keywords_path: Path | None = None,
) -> dict[str, Any]:
    """Evaluate one opened ThreadState for defense and plan or send its reply."""
    ch = channel or getattr(browser, "channel", None) or DEFAULT_CHANNEL
    handle = (state.handle or fallback_handle or f"conv:{conv_id}").strip()
    base: dict[str, Any] = {"user_handle": handle, "exists": state.exists, "engine": engine}
    if conv_id:
        base["conv_id"] = conv_id
        base["folder"] = state.folder or folder

    if state.exists and state.messages:
        from tools.dm_test_pipe import slice_after_case_separator

        sliced_msgs, sep_active = slice_after_case_separator(
            state.messages,
            sender_handle=state.handle,
            fallback_handle=fallback_handle,
            viewer_config=test_viewer_config,
        )
        if sep_active:
            if not sliced_msgs:
                return {**base, "action": "none", "reason": "test_case_separator"}
            state = replace(state, messages=sliced_msgs)
    else:
        sep_active = False

    last_msg_text = state.messages[-1].text.strip() if (state.messages and state.messages[-1].text) else ""
    effective_preview = (last_msg_text if sep_active else (sidebar_preview or last_msg_text)).strip()

    if state.exists is None:
        ledger.upsert_conversation(handle, external_id=conv_id or None, stage="commented")
        ledger.mark_needs_human(handle, f"thread_unreadable:{state.detail}")
        if effective_preview:
            ledger.update_last_handled_preview(handle, effective_preview, external_id=conv_id or None)
        return {**base, "action": "needs_human", "reason": f"thread_unreadable:{state.detail}"}
    if not state.exists:
        return {**base, "action": "none", "reason": "no_thread"}

    if sep_active:
        existing_conv_before, recent_msgs_before = None, []
    else:
        existing_conv_before, recent_msgs_before = ledger.get_conversation_and_recent_messages(
            external_id=conv_id or None,
            user_handle=handle or None,
            limit=30,
        )
    reconciled_lunar_msgs = _reconcile_dm_messages_with_ledger(state.messages, recent_msgs_before)

    # Hard P0 Guard: NEVER double-reply in defense mode when the latest message in the thread is ours
    # (checks DOM direction=='out', 'You:'/'คุณ:' sidebar preview, AND ledger-reconciled trailing bubble).
    last_is_our_outbound = bool(
        (state.messages and state.messages[-1].direction == "out")
        or (reconciled_lunar_msgs and reconciled_lunar_msgs[-1]["direction"] == "out")
        or (not sep_active and is_outbound_preview(sidebar_preview))
    )
    if last_is_our_outbound:
        if (live and not browser.dry_run) or existing_conv_before is not None:
            ledger.upsert_conversation(handle, external_id=conv_id or None, stage="replied")
            # Operator manually answered in DOM -> clear any open `needs_human` lock!
            if not _DM_HOLDING_ACK_RE.search(last_msg_text or ""):
                ledger.clear_needs_human(handle)
            if effective_preview:
                ledger.update_last_handled_preview(handle, effective_preview, external_id=conv_id or None)
        return {**base, "action": "none", "reason": "already_replied", "last_direction": "out"}

    had_open_needs_human = bool(
        existing_conv_before
        and int(existing_conv_before.get("needs_human") or 0) == 1
        and not (
            engine == "lunar"
            and str(existing_conv_before.get("needs_human_reason") or "") == "video"
        )
        and not (engine == "lunar" and _hold_is_retryable(existing_conv_before))
    )

    last_out_texts: list[str] = []
    started_out = False
    for dm_m in reversed(list(state.messages)):
        if dm_m.direction == "out":
            started_out = True
            if dm_m.text and dm_m.text.strip():
                last_out_texts.append(dm_m.text.strip())
        elif started_out:
            break
    last_out_texts.reverse()
    if not last_out_texts and recent_msgs_before:
        for rm in recent_msgs_before:
            if str(rm.get("direction") or "") == "out" and str(rm.get("text") or "").strip():
                last_out_texts.append(str(rm["text"]).strip())
                break
    last_out_joined = "\n".join(last_out_texts).strip()
    recent_holding_within_3h = False
    if last_out_joined and _DM_HOLDING_ACK_RE.search(last_out_joined):
        last_out_dt = _parse_iso(existing_conv_before.get("last_out_at") if existing_conv_before else None)
        if last_out_dt is None or (datetime.now(timezone.utc) - last_out_dt).total_seconds() <= DM_HOLDING_SILENCE_SECONDS:
            recent_holding_within_3h = True

    ledger.reset_followup(handle)
    turn = state.newest_peer_turn
    incoming = state.incoming_text
    inbound_external = ""
    if incoming:
        conv = ledger.upsert_conversation(handle, external_id=conv_id or None, stage="replied")
        inbound_external = _inbound_external_id(handle, incoming)
        if not ledger.has_external_id(inbound_external):
            ledger.record_message(
                conversation_id=conv["id"],
                user_handle=handle,
                direction="in",
                mode="defense",
                intent=None,
                text=incoming,
                status="received",
                external_id=inbound_external,
            )

    # CEO UX Rule (ข): One-Holding-Ack / Pending-Escalation Silence — if the thread already has an open
    # escalation (`needs_human == 1`) or we already sent a holding ack within 3h, NEVER send a 2nd holding/auto
    # bubble when the customer types follow-up lines; append silently for COS and wait for human reply!
    if had_open_needs_human or recent_holding_within_3h:
        hold_reason = (
            f"followup_while_open_escalation:{existing_conv_before.get('needs_human_reason') or 'pending'}"
            if had_open_needs_human and existing_conv_before
            else "followup_after_recent_holding_ack_3h"
        )
        ledger.upsert_conversation(handle, external_id=conv_id or None, stage="replied" if incoming else "commented")
        ledger.mark_needs_human(handle, hold_reason)
        if effective_preview or incoming:
            ledger.update_last_handled_preview(
                handle,
                effective_preview or incoming,
                external_id=conv_id or None,
            )
        conv_key_hold = (conv_id or handle).strip()
        ikey_hold = inbound_external or _inbound_external_id(handle, incoming or last_msg_text)
        esc_mode_hold = "live" if (live and not browser.dry_run) else "dry_run"
        esc_meta_hold: dict[str, Any] = {"coo_escalated": False, "coo_escalation_deduped": True}
        if not ledger.has_escalation(
            inbound_key=ikey_hold,
            conv_key=conv_key_hold,
            user_handle=handle,
            external_id=conv_id or None,
            mode=esc_mode_hold,
        ):
            if esc_mode_hold == "dry_run":
                box_h, host_h = resolve_coo_recipient(coo_recipient, allow_remote_scan=False)
                label_h = f"{host_h}:{box_h}" if host_h else box_h
                ledger.record_escalation(
                    conv_key=conv_key_hold,
                    user_handle=handle,
                    external_id=conv_id or None,
                    inbound_key=ikey_hold,
                    stage="holding_silence",
                    reason=hold_reason,
                    mode="dry_run",
                    coo_recipient=label_h,
                    screenshot_path=None,
                    delivered=False,
                    delivery_detail="dry_run",
                )
                esc_meta_hold = {
                    "coo_escalated": False,
                    "coo_would_escalate": True,
                    "coo_escalation_deduped": False,
                    "coo_recipient": label_h,
                }
            else:
                alert_hold = format_coo_escalation_alert(
                    user_handle=handle,
                    display_name=state.display_name,
                    conv_id=conv_id,
                    folder=state.folder or folder,
                    latest_message=incoming or last_msg_text,
                    stage="holding_silence",
                    reason=hold_reason,
                    facts={},
                    messages=state.messages,
                    screenshot_path=None,
                )
                delivery_hold = (
                    coo_notifier(alert_hold)
                    if coo_notifier is not None
                    else deliver_coo_escalation_alert(
                        alert_hold,
                        explicit_recipient=coo_recipient,
                        snippet=(incoming or last_msg_text)[:140],
                    )
                )
                ledger.record_escalation(
                    conv_key=conv_key_hold,
                    user_handle=handle,
                    external_id=conv_id or None,
                    inbound_key=ikey_hold,
                    stage="holding_silence",
                    reason=hold_reason,
                    mode="live",
                    coo_recipient=str(delivery_hold.get("recipient") or ""),
                    screenshot_path=None,
                    delivered=bool(delivery_hold.get("delivered")),
                    delivery_detail=str(delivery_hold.get("detail") or ""),
                )
                esc_meta_hold = {
                    "coo_escalated": bool(delivery_hold.get("delivered")),
                    "coo_escalation_deduped": False,
                    "coo_recipient": str(delivery_hold.get("recipient") or ""),
                }
        return {
            **base,
            "action": "needs_human",
            "reason": hold_reason,
            "lunar_stage": "holding_silence",
            "incoming_text": incoming,
            **esc_meta_hold,
        }

    if engine == "lunar":
        turn_has_image = any(m.has_image or m.kind == "image" for m in turn)
        turn_videos = [m for m in turn if m.kind == "video"]
        vision_summary = ""
        vision_media_paths: list[str] = []
        if turn_has_image:
            unblur_fn = getattr(browser, "unblur_and_capture_latest_peer_images", None)
            if callable(unblur_fn):
                try:
                    vision_media_paths = list(
                        unblur_fn(
                            Path(ledger.state_dir) / "vision_media" / _safe_handle_slug(handle),
                            conv_id=conv_id,
                            folder=state.folder or folder,
                        )
                        or []
                    )
                except NeverClick:
                    raise
                except Exception:
                    vision_media_paths = []
            if vision_media_paths:
                try:
                    vision_summary = describe_image_for_lunar(vision_media_paths)
                except SpendHaltedError as exc:
                    alert_res = notify_spend_handoff_once(
                        state_file=Path(ledger.state_dir) / "spend_handoff_alerts.json",
                        channel=f"tiktok_dm:{ch.slug}",
                        providers=exc.providers,
                        reason=exc.reason,
                        detail=exc.detail,
                        dry_run=not live,
                        sender=coo_notifier,
                    )
                    return {
                        **base,
                        "action": "spend_halted_handoff",
                        "providers": list(exc.providers),
                        "reason": exc.reason,
                        "handoff_alert": alert_res,
                    }
                if vision_summary:
                    base["vision_summary"] = vision_summary

        shared_video_match_dict: dict[str, Any] | None = None
        if turn_videos:
            latest_vid_msg = turn_videos[-1]
            had_prior_admin = any(m.direction == "out" for m in state.messages) or any(
                str(rm.get("direction") or "") == "out" for rm in (recent_msgs_before or ())
            )
            cat_db_path = (
                DEFAULT_VIDEO_CATALOG_DB
                if DEFAULT_VIDEO_CATALOG_DB.parent.is_dir()
                else (Path(ledger.state_dir) / "channel_videos.sqlite3")
            )
            cat_store = ChannelVideoCatalogStore(cat_db_path)
            # Tier 1 (`0 Token`): match straight from shared-video card DOM attributes / React props
            v_match = match_shared_dm_video(
                cat_store,
                channel_slug=ch.slug,
                shared_video_id=getattr(latest_vid_msg, "shared_video_id", ""),
                shared_video_author=getattr(latest_vid_msg, "shared_video_author", ""),
                shared_video_title=getattr(latest_vid_msg, "shared_video_title", ""),
                had_admin_turn=had_prior_admin,
            )
            # Tier 2 (`Gemini Vision Fallback`): capture first-frame cover thumbnail when DOM lacked video_id/author
            if v_match.tier == "fallback_safety_buffer":
                cap_vid_fn = getattr(browser, "capture_latest_shared_video_cover", None)
                cover_path = ""
                if callable(cap_vid_fn):
                    try:
                        cover_path = str(
                            cap_vid_fn(
                                Path(ledger.state_dir) / "vision_media" / _safe_handle_slug(handle),
                                conv_id=conv_id,
                                folder=state.folder or folder,
                            )
                            or ""
                        )
                    except NeverClick:
                        raise
                    except Exception:
                        cover_path = ""
                if cover_path:
                    v_match = match_shared_dm_video(
                        cat_store,
                        channel_slug=ch.slug,
                        shared_video_id=getattr(latest_vid_msg, "shared_video_id", ""),
                        shared_video_author=getattr(latest_vid_msg, "shared_video_author", ""),
                        shared_video_title=getattr(latest_vid_msg, "shared_video_title", ""),
                        cover_image_path=cover_path,
                        had_admin_turn=had_prior_admin,
                    )
            shared_video_match_dict = v_match.to_dict()
            base["shared_video_match"] = shared_video_match_dict

        if turn_has_image and not vision_summary and not incoming and shared_video_match_dict is None:
            # Image remained blurred / unreadable and user typed no text -> clean 2-bubble invite to channel LINE OA!
            default_line_id = "@484hmkqs" if ch.slug == "black_liquidity" else ("@mooniex" if ch.slug == "mypasakon" else "")
            fb_line_id = str(private_vars.get("line_oa_basic_id") or private_vars.get("line_oa_id") or default_line_id).strip() or default_line_id
            fb_parts = [
                "ในแชท TikTok ระบบเบลอรูปภาพทำให้แอดมินเปิดดูไม่ได้ครับ รบกวนส่งรูปนี้มาที่ไลน์ไอดีด้านล่าง เดี๋ยวแอดมินเช็กหน้าจอให้ทันทีครับ",
                fb_line_id,
            ]
            choice = {
                "intent": "rebate",
                "text": "\n".join(fb_parts),
                "parts": fb_parts,
                "kind": "tiktok_image_unblur_fallback",
                "broker": (existing_conv_before or {}).get("broker") or "",
                "is_closing": False,
            }
        else:
            dm_clip_video_id = _resolve_dm_clip_video_id(
                state.messages,
                shared_video_match=shared_video_match_dict,
                source_comment_id=str((existing_conv_before or {}).get("source_comment_id") or ""),
                channel_slug=ch.slug,
                comment_ledger_path=comment_ledger_path,
            )
            if dm_clip_video_id:
                base["clip_video_id"] = dm_clip_video_id
            lunar_decision = plan_lunar_turn_or_agno(
                reconciled_lunar_msgs,
                customer_id=conv_id or handle,
                display_name=state.display_name or handle,
                user_handle=handle,
                vision_summary=vision_summary,
                shared_video_match=shared_video_match_dict,
                clip_video_id=dm_clip_video_id,
                clip_video_ids_path=clip_video_ids_path,
                clip_keywords_path=clip_keywords_path,
                private_vars=private_vars,
                channel_slug=ch.slug,
                folder=state.folder or folder,
            )
            if lunar_decision.model_used:
                base["model_used"] = lunar_decision.model_used
            if lunar_decision.tool_calls:
                base["tool_calls"] = list(lunar_decision.tool_calls)
            if lunar_decision.crm_patch:
                base["crm_patch"] = dict(lunar_decision.crm_patch)
            if lunar_decision.action == "skip":
                if effective_preview and ledger.get_conversation(
                    user_handle=handle,
                    external_id=conv_id or None,
                ) is not None:
                    ledger.update_last_handled_preview(handle, effective_preview, external_id=conv_id or None)
                return {
                    **base,
                    "action": "none",
                    "reason": lunar_decision.reason or lunar_decision.stage,
                    "lunar_stage": lunar_decision.stage,
                }
            if lunar_decision.action == "needs_human":
                reason = lunar_decision.reason or lunar_decision.stage or "needs_human"
                if _hold_is_retryable(existing_conv_before):
                    reason = f"retried:{reason}"
                is_sponsor_handoff = lunar_decision.stage == "escalate_sponsor_handoff"
                hold_parts = [p for b in (lunar_decision.bubbles or ()) for p in split_message(b)]
                hold_sent = False

                def _send_hold_parts() -> bool:
                    if not (hold_parts and not _is_near_duplicate_dm_outbound("\n".join(hold_parts), last_out_joined)[0]):
                        return False
                    hold_entry: dict[str, Any] = {
                        "user_handle": handle,
                        "conv_id": conv_id,
                        "intent": lunar_decision.intent or "rebate",
                        "first_message_text": "\n".join(hold_parts),
                        "parts": hold_parts,
                        "reply_kind": lunar_decision.stage,
                        "broker": lunar_decision.broker or "",
                    }
                    if live and not browser.dry_run:
                        try:
                            h_res = (
                                browser.reply_conversation(conv_id, hold_parts, folder=state.folder or folder)
                                if conv_id
                                else browser.send_dm(handle, hold_parts, allow_existing=True)
                            )
                            _record_plan(ledger, hold_entry, mode="defense", first_message=False, status=h_res["status"])
                            return True
                        except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
                            raise
                        except DmRefused:
                            return False
                    _record_plan(ledger, hold_entry, mode="defense", first_message=False)
                    return False

                if not is_sponsor_handoff:
                    hold_sent = _send_hold_parts()

                esc_meta: dict[str, Any] = {}
                if lunar_decision.stage in ("escalate_coo_unknown_question", "escalate_sponsor_handoff"):
                    conv_key = (conv_id or handle).strip()
                    ikey = inbound_external or _inbound_external_id(handle, incoming or last_msg_text)
                    esc_mode = "live" if (live and not browser.dry_run) else "dry_run"
                    if ledger.has_escalation(
                        inbound_key=ikey,
                        conv_key=conv_key,
                        user_handle=handle,
                        external_id=conv_id or None,
                        mode=esc_mode,
                    ):
                        esc_meta = {
                            "coo_escalated": False,
                            "coo_escalation_deduped": True,
                        }
                    elif esc_mode == "dry_run":
                        box, host = resolve_coo_recipient(coo_recipient, allow_remote_scan=False)
                        target_label = f"{host}:{box}" if host else box
                        ledger.record_escalation(
                            conv_key=conv_key,
                            user_handle=handle,
                            external_id=conv_id or None,
                            inbound_key=ikey,
                            stage=lunar_decision.stage,
                            reason=reason,
                            mode="dry_run",
                            coo_recipient=target_label,
                            screenshot_path=None,
                            delivered=False,
                            delivery_detail="dry_run",
                        )
                        esc_meta = {
                            "coo_escalated": False,
                            "coo_would_escalate": True,
                            "coo_escalation_deduped": False,
                            "coo_recipient": target_label,
                        }
                    else:
                        ts_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                        shot_file = (
                            Path(ledger.state_dir)
                            / "escalations"
                            / f"bl_dm_{_safe_handle_slug(handle)}_{ts_slug}.png"
                        )
                        screenshot_path = ""
                        shot_err = ""
                        capture_fn = getattr(browser, "capture_chat_pane_screenshot", None)
                        if capture_fn is not None:
                            try:
                                screenshot_path = (
                                    capture_fn(
                                        shot_file,
                                        conv_id=conv_id,
                                        folder=state.folder or folder,
                                    )
                                    or ""
                                )
                            except NeverClick:
                                raise
                            except Exception as exc:
                                shot_err = f"screenshot_err:{type(exc).__name__}:{exc}"

                        case_file_path = export_dm_case_file(
                            user_handle=handle,
                            display_name=state.display_name,
                            round_id=ts_slug,
                            reason=reason,
                            messages=state.messages,
                            screenshot_path=screenshot_path,
                            channel=ch,
                        )
                        alert_text = format_coo_escalation_alert(
                            user_handle=handle,
                            display_name=state.display_name,
                            conv_id=conv_id,
                            folder=state.folder or folder,
                            latest_message=incoming or last_msg_text,
                            stage=lunar_decision.stage,
                            reason=reason,
                            facts=lunar_decision.facts,
                            messages=state.messages,
                            screenshot_path=screenshot_path or None,
                            case_file_path=case_file_path or None,
                        )
                        if coo_notifier is not None:
                            delivery = coo_notifier(alert_text)
                        else:
                            delivery = deliver_coo_escalation_alert(
                                alert_text,
                                explicit_recipient=coo_recipient,
                                snippet=(incoming or last_msg_text)[:140],
                            )
                        detail_str = str(delivery.get("detail") or "")
                        if shot_err:
                            detail_str = f"{detail_str}; {shot_err}".strip("; ")
                        ledger.record_escalation(
                            conv_key=conv_key,
                            user_handle=handle,
                            external_id=conv_id or None,
                            inbound_key=ikey,
                            stage=lunar_decision.stage,
                            reason=reason,
                            mode="live",
                            coo_recipient=str(delivery.get("recipient") or ""),
                            screenshot_path=screenshot_path or None,
                            delivered=bool(delivery.get("delivered")),
                            delivery_detail=detail_str,
                        )
                        esc_meta = {
                            "coo_escalated": bool(delivery.get("delivered")),
                            "coo_escalation_deduped": False,
                            "coo_recipient": str(delivery.get("recipient") or ""),
                            "screenshot_path": screenshot_path,
                            "case_file_path": case_file_path,
                        }
                        # Point 3: sponsor handoff says "แจ้งคุณกอล์ฟเรียบร้อยแล้ว" — send ONLY after COS alert succeeded.
                        if is_sponsor_handoff and bool(delivery.get("delivered")):
                            hold_sent = _send_hold_parts()

                ledger.upsert_conversation(
                    handle,
                    external_id=conv_id or None,
                    intent=lunar_decision.intent or None,
                    broker=lunar_decision.broker if lunar_decision.broker in ("xm", "exness") else None,
                    stage="replied" if (incoming or hold_sent) else "commented",
                )
                ledger.mark_needs_human(handle, reason)
                ledger.clear_standby(handle, external_id=conv_id or None)
                last_hold_preview = hold_parts[-1].strip() if (hold_sent and hold_parts) else (effective_preview or incoming)
                if last_hold_preview:
                    ledger.update_last_handled_preview(
                        handle,
                        last_hold_preview,
                        external_id=conv_id or None,
                    )

                return {
                    **base,
                    "action": "needs_human",
                    "reason": reason,
                    "lunar_stage": lunar_decision.stage,
                    "incoming_text": incoming,
                    **esc_meta,
                }
            violations = (
                validate_lunar_bubbles(lunar_decision.bubbles)
                if lunar_decision.bubbles
                else validate_lunar_reply(lunar_decision.reply_text)
            )
            if violations:
                v_reason = "lunar_validation_failed:" + ",".join(violations)
                ledger.upsert_conversation(handle, external_id=conv_id or None, stage="replied")
                ledger.mark_needs_human(handle, v_reason)
                if effective_preview or incoming:
                    ledger.update_last_handled_preview(
                        handle,
                        effective_preview or incoming,
                        external_id=conv_id or None,
                    )
                return {
                    **base,
                    "action": "needs_human",
                    "reason": v_reason,
                    "lunar_stage": lunar_decision.stage,
                }
            is_closing_stage = lunar_decision.stage.startswith(("stage3", "stage5"))
            explicit_parts: list[str] | None = None
            if lunar_decision.bubbles:
                explicit_parts = [p for b in lunar_decision.bubbles for p in split_message(b)]
            else:
                raw_lines = [ln.strip() for ln in lunar_decision.reply_text.splitlines() if ln.strip()]
                if len(raw_lines) >= 2 and STANDALONE_COPYABLE_BUBBLE_RE.fullmatch(raw_lines[-1]):
                    explicit_parts = [p for b in raw_lines for p in split_message(b)]
            choice = {
                "intent": lunar_decision.intent or "rebate",
                "text": lunar_decision.reply_text,
                "parts": explicit_parts,
                "kind": lunar_decision.stage,
                "broker": lunar_decision.broker,
                "is_closing": is_closing_stage,
            }
    else:
        turn_has_media, turn_has_image, turn_media_kind = _peer_turn_media(turn)
        reason = needs_human_reason(
            incoming,
            config,
            has_media=turn_has_media,
            has_image=turn_has_image,
            media_kind=turn_media_kind,
        )
        if reason:
            ledger.upsert_conversation(
                handle,
                external_id=conv_id or None,
                stage="replied" if incoming else "commented",
            )
            ledger.mark_needs_human(handle, reason)
            if effective_preview or incoming:
                ledger.update_last_handled_preview(
                    handle,
                    effective_preview or incoming,
                    external_id=conv_id or None,
                )
            return {**base, "action": "needs_human", "reason": reason, "incoming_text": incoming}

        choice = choose_reply(incoming, config, private_vars)
    parts = list(choice.get("parts") or []) if choice.get("parts") else split_message(choice["text"])
    if not parts:
        ledger.upsert_conversation(handle, external_id=conv_id or None, stage="replied")
        ledger.mark_needs_human(handle, "no_reply_text")
        return {**base, "action": "needs_human", "reason": "no_reply_text"}

    is_dup_dm, dup_dm_why = _is_near_duplicate_dm_outbound("\n".join(parts), last_out_joined)
    if is_dup_dm:
        dup_reason = f"suppressed_duplicate_outbound:{dup_dm_why}"
        ledger.upsert_conversation(handle, external_id=conv_id or None, stage="replied")
        ledger.mark_needs_human(handle, dup_reason)
        if effective_preview or incoming:
            ledger.update_last_handled_preview(
                handle,
                effective_preview or incoming,
                external_id=conv_id or None,
            )
        return {**base, "action": "needs_human", "reason": dup_reason, "incoming_text": incoming}

    entry: dict[str, Any] = {
        "user_handle": handle,
        "conv_id": conv_id,
        "intent": choice["intent"],
        "first_message_text": "\n".join(parts),
        "parts": parts,
        "reply_kind": choice["kind"],
        "broker": choice["broker"],
    }
    if not live or browser.dry_run:
        _record_plan(ledger, entry, mode="defense", first_message=False)
        return {**base, "action": "would_reply", "reason": "", **entry}

    target_video_url, target_clip_title = _select_tutorial_video_url(
        choice.get("broker", ""),
        choice.get("kind", ""),
        parts,
        channel=ch,
    )
    video_share_meta: dict[str, Any] | None = None
    if (
        live
        and not browser.dry_run
        and target_video_url
        and not ledger.has_shared_tutorial_video(handle, external_id=conv_id or None)
    ):
        share_fn = getattr(browser, "share_video_to_dm", None)
        if callable(share_fn):
            try:
                video_share_meta = share_fn(target_video_url, handle)
            except NeverClick:
                raise
            except Exception as exc:
                video_share_meta = {"ok": False, "shared": False, "reason": f"err:{type(exc).__name__}"}
            if video_share_meta and video_share_meta.get("shared"):
                ledger.record_tutorial_video_shared(handle, target_video_url, external_id=conv_id or None)
                if "ทำตามคลิปนี้" not in "\n".join(parts) and len(parts) < 4:
                    parts = ["ทำตามคลิปนี้ได้เลยนะครับ", *parts]
                    entry["parts"] = parts
                    entry["first_message_text"] = "\n".join(parts)
        if video_share_meta is not None:
            entry["video_share"] = video_share_meta
            entry["tutorial_clip_title"] = target_clip_title

    try:
        if conv_id:
            result = browser.reply_conversation(conv_id, parts, folder=state.folder or folder)
        else:
            result = browser.send_dm(handle, parts, allow_existing=True)
    except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
        raise
    except DmRefused as exc:
        if exc.kind == "already_replied":
            return {**base, "action": "none", "reason": "already_replied"}
        ledger.upsert_conversation(handle, external_id=conv_id or None, stage="replied")
        ledger.mark_needs_human(handle, f"dm_refused:{exc.kind}")
        if effective_preview or incoming:
            ledger.update_last_handled_preview(
                handle,
                effective_preview or incoming,
                external_id=conv_id or None,
            )
        return {**base, "action": "needs_human", "reason": f"refused:{exc.kind}"}

    entry["sent_at"] = utc_now_iso()
    send_status = str(result.get("status") or "sent")
    _record_plan(ledger, entry, mode="defense", first_message=False, status=send_status)
    if send_status == "partial_send_blocked":
        sent_p = int(result.get("sent_parts") or 0)
        tot_p = int(result.get("total_parts") or len(parts))
        unsent_p = list(result.get("unsent_parts") or result.get("blocked_bubbles") or ())
        warn_reason = f"partial_send_blocked:{sent_p}/{tot_p}"
        ledger.mark_needs_human(handle, warn_reason)
        if sent_p > 0 and sent_p <= len(parts):
            sent_preview = parts[sent_p - 1].splitlines()[-1].strip()
            if sent_preview:
                ledger.update_last_handled_preview(handle, sent_preview, external_id=conv_id or None)
        return {
            **base,
            "action": "partial_send_blocked",
            "reason": warn_reason,
            "sent_parts": sent_p,
            "total_parts": tot_p,
            "unsent_parts": unsent_p,
            **entry,
        }
    ledger.clear_needs_human(handle)
    last_sent_line = parts[-1].splitlines()[-1].strip() if parts else ""
    if last_sent_line:
        ledger.update_last_handled_preview(handle, last_sent_line, external_id=conv_id or None)
    ledger.advance_stage(handle, "closing_sent" if choice["is_closing"] else "intent_matched")
    standby_until = ""
    if str(choice.get("kind") or "").startswith("stage5"):
        ledger.clear_standby(handle, external_id=conv_id or None)
    elif standby_seconds > 0:
        standby_until = ledger.mark_standby(
            handle,
            external_id=conv_id or None,
            duration_s=standby_seconds,
        )
    return {**base, "action": "replied", "standby_until": standby_until, **entry}


def run_defense(
    targets: list[str],
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    browser: BlDmBrowser,
    private_vars: dict[str, str],
    live: bool = False,
    conv_targets: Sequence[str | dict[str, Any]] | None = None,
    allow_unread: bool = False,
    engine: str = "template",
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    standby_seconds: int = 1200,
    channel: ChannelSettings | None = None,
    open_failed_counted_cids: set[str] | None = None,
) -> dict[str, Any]:
    """Read each thread (by `@handle` or `data-conv-id`), then answer it, escalate it, or leave it."""
    ch = channel or getattr(browser, "channel", None) or DEFAULT_CHANNEL
    handled: list[dict[str, Any]] = []
    counted_cids = open_failed_counted_cids if open_failed_counted_cids is not None else set()
    consecutive_open_failures = 0
    stopped_reason = ""
    exit_nonzero = False
    for handle in targets:
        state = browser.read_thread(handle)
        handled.append(
            _handle_opened_defense_thread(
                state,
                fallback_handle=handle,
                conv_id="",
                folder="inbox",
                ledger=ledger,
                config=config,
                browser=browser,
                private_vars=private_vars,
                live=live,
                engine=engine,
                coo_recipient=coo_recipient,
                coo_notifier=coo_notifier,
                standby_seconds=standby_seconds,
                channel=ch,
            )
        )

    for raw_target in conv_targets or []:
        if isinstance(raw_target, str):
            conv_id = raw_target.strip()
            folder = "auto"
            is_unread = False
            preview = ""
            row_handle = ""
        else:
            conv_id = str(raw_target.get("conv_id") or "").strip()
            folder = str(raw_target.get("folder") or "auto")
            is_unread = bool(
                raw_target.get("unread")
                or raw_target.get("has_unread")
                or int(raw_target.get("unread_count") or 0) > 0
            )
            preview = str(
                raw_target.get("preview_text")
                or raw_target.get("snippet")
                or raw_target.get("preview")
                or ""
            )
            row_handle = _clean_handle(raw_target.get("handle"))
        if not conv_id:
            continue

        open_unread_ok = bool((live and not browser.dry_run) or allow_unread)
        if is_unread and not open_unread_ok and preview:
            # Dry-run without --allow-unread: classify from preview without marking the thread read.
            pseudo_handle = row_handle or f"conv:{conv_id}"
            if engine == "lunar":
                lunar_dec = plan_lunar_turn(
                    [{"direction": "in", "text": preview}],
                    private_vars=private_vars,
                    channel_slug=ch.slug,
                )
                if lunar_dec.action != "reply":
                    handled.append({
                        "user_handle": pseudo_handle,
                        "conv_id": conv_id,
                        "folder": folder,
                        "exists": True,
                        "engine": engine,
                        "match_is_preview": True,
                        "action": "needs_human" if lunar_dec.action == "needs_human" else "none",
                        "reason": lunar_dec.reason or lunar_dec.stage,
                        "lunar_stage": lunar_dec.stage,
                        "incoming_text": preview,
                    })
                else:
                    parts = split_message(lunar_dec.reply_text)
                    handled.append({
                        "user_handle": pseudo_handle,
                        "conv_id": conv_id,
                        "folder": folder,
                        "exists": True,
                        "engine": engine,
                        "match_is_preview": True,
                        "action": "would_reply",
                        "reason": "",
                        "intent": lunar_dec.intent or "rebate",
                        "first_message_text": "\n".join(parts),
                        "parts": parts,
                        "reply_kind": lunar_dec.stage,
                        "broker": lunar_dec.broker,
                    })
                continue
            reason = needs_human_reason(preview, config, has_media=False)
            if reason:
                handled.append({
                    "user_handle": pseudo_handle,
                    "conv_id": conv_id,
                    "folder": folder,
                    "exists": True,
                    "match_is_preview": True,
                    "action": "needs_human",
                    "reason": reason,
                    "incoming_text": preview,
                })
            else:
                choice = choose_reply(preview, config, private_vars)
                parts = split_message(choice["text"])
                handled.append({
                    "user_handle": pseudo_handle,
                    "conv_id": conv_id,
                    "folder": folder,
                    "exists": True,
                    "match_is_preview": True,
                    "action": "would_reply",
                    "reason": "",
                    "intent": choice["intent"],
                    "first_message_text": "\n".join(parts),
                    "parts": parts,
                    "reply_kind": choice["kind"],
                    "broker": choice["broker"],
                })
            continue

        try:
            state = browser.read_conversation(conv_id, allow_unread=open_unread_ok, folder=folder)
        except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
            raise
        except DmRefused as exc:
            consecutive_open_failures = 0
            handled.append({
                "user_handle": row_handle or f"conv:{conv_id}",
                "conv_id": conv_id,
                "folder": folder,
                "exists": True,
                "action": "none" if exc.kind == "unread_refused" else "needs_human",
                "reason": exc.kind if exc.kind == "unread_refused" else f"refused:{exc.kind}",
            })
            continue
        except StepFailed:
            consecutive_open_failures += 1
            streak_key = f"open_failed_streak:{conv_id}"
            raw_streak = ledger.get_meta(streak_key) if conv_id else ""
            parts_s = raw_streak.split(":")
            try:
                streak = int(parts_s[0]) if parts_s and parts_s[0] else 0
            except ValueError:
                streak = 0
            already_alerted = len(parts_s) > 1 and parts_s[1] == "alerted"
            if conv_id and conv_id not in counted_cids:
                streak += 1
                counted_cids.add(conv_id)
            raise_human = bool(conv_id and streak >= 3 and not already_alerted)
            if raise_human:
                already_alerted = True
                existing_conv = ledger.get_conversation(
                    user_handle=row_handle or None,
                    external_id=conv_id or None,
                )
                if existing_conv is not None:
                    ledger.mark_needs_human(existing_conv["user_handle"], "open_failed_3_runs")
                if coo_notifier is not None:
                    coo_notifier(
                        f"DM defense ({ch.slug}): conversation {conv_id} failed to open in 3 runs in a row"
                    )
            if conv_id:
                ledger.set_meta(streak_key, f"{streak}:alerted" if already_alerted else str(streak))
            handled.append({
                "user_handle": row_handle or f"conv:{conv_id}",
                "conv_id": conv_id,
                "folder": folder,
                "exists": None,
                "action": "needs_human" if raise_human else "none",
                "reason": "open_failed_3_runs" if raise_human else "open_failed",
                "open_failed_streak": streak,
            })
            if consecutive_open_failures >= 2:
                stopped_reason = "consecutive_open_failures"
                exit_nonzero = True
                break
            continue

        consecutive_open_failures = 0
        if conv_id and ledger.get_meta(f"open_failed_streak:{conv_id}"):
            ledger.set_meta(f"open_failed_streak:{conv_id}", "")

        handled.append(
            _handle_opened_defense_thread(
                state,
                fallback_handle=row_handle or f"conv:{conv_id}",
                conv_id=conv_id,
                folder=folder,
                ledger=ledger,
                config=config,
                browser=browser,
                private_vars=private_vars,
                live=live,
                engine=engine,
                sidebar_preview=preview,
                coo_recipient=coo_recipient,
                coo_notifier=coo_notifier,
                standby_seconds=standby_seconds,
                channel=ch,
            )
        )

    res: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "mode": "live" if live else "dry_run",
        "dry_run": not live,
        "engine": engine,
        "handled_count": len(handled),
        "needs_human_count": sum(1 for h in handled if h["action"] == "needs_human"),
        "handled": handled,
    }
    if stopped_reason:
        res["stopped_reason"] = stopped_reason
    if exit_nonzero:
        res["exit_nonzero"] = True
    return res


@contextmanager
def single_instance_defense_lock(state_dir: str | Path) -> Iterator[bool]:
    """Non-blocking `flock` on `<state_dir>/defense_runner.lock` so overlapping timer ticks exit cleanly
    while Gear-2 20-minute holdtime standby is active."""
    sdir = Path(state_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    lock_path = sdir / "defense_runner.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()} {utc_now_iso()}\n".encode("utf-8"))
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def run_two_gear_defense_loop(
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    browser_factory: Callable[[], BlDmBrowser],
    private_vars: dict[str, str],
    live: bool,
    limit: int = 10,
    include_requests: bool = True,
    allow_unread: bool = False,
    engine: str = "lunar",
    coo_recipient: str | None = None,
    coo_notifier: Callable[[str], dict[str, Any]] | None = None,
    gear2_seconds: int = 1200,
    gear2_interval_s: float = 25.0,
    typing_settle_seconds: float = 0.0,
    max_gear2_ticks: int | None = None,
    clock_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    sleep_fn: Callable[[float], None] = time.sleep,
    channel: ChannelSettings | None = None,
    open_failed_counted_cids: set[str] | None = None,
) -> dict[str, Any]:
    """Gear-2 0-token watcher for BL TikTok DM: polls inbox every ~25s while `standby_until > now`
    (or while a burst DM is settling), releasing `home:contabo:9282` during every sleep (24/7 Always-On)."""
    ticks = 0
    replied_in_gear2 = 0
    exit_nonzero = False
    stopped_reason = ""
    counted_cids = open_failed_counted_cids if open_failed_counted_cids is not None else set()
    if gear2_seconds <= 0 and typing_settle_seconds <= 0:
        return {"gear2_ticks": 0, "gear2_replied_count": 0, "active_standby_remaining": 0}

    while True:
        now_dt = clock_fn().astimezone(timezone.utc)
        active = ledger.list_active_standby(now=now_dt)
        pending_settle = ledger.count_pending_typing_settle(now=now_dt)
        if not active and pending_settle == 0:
            break
        if max_gear2_ticks is not None and ticks >= max_gear2_ticks:
            break

        sleep_fn(max(1.0, float(gear2_interval_s)))
        ticks += 1
        now_wake = clock_fn().astimezone(timezone.utc)
        if not ledger.list_active_standby(now=now_wake) and ledger.count_pending_typing_settle(now=now_wake) == 0:
            break

        browser = browser_factory()
        try:
            inbox_rows = browser.read_inbox(limit, include_requests=include_requests)
            settled_rows, _debounced = filter_settled_inbox_rows(
                inbox_rows,
                ledger,
                settle_seconds=typing_settle_seconds,
                now=now_wake,
            )
            conv_targets: list[dict[str, Any]] = []
            targets: list[str] = []
            seen_cids: set[str] = set()
            for item in settled_rows:
                cid = str(item.get("conv_id") or "").strip()
                folder = str(item.get("folder") or "inbox")
                if cid:
                    if cid not in seen_cids:
                        seen_cids.add(cid)
                        conv_targets.append({**item, "conv_id": cid, "folder": folder})
                else:
                    h = _clean_handle(item.get("handle"))
                    if h and h not in targets:
                        targets.append(h)
            if not targets and not conv_targets:
                continue
            tick_out = run_defense(
                targets,
                ledger=ledger,
                config=config,
                browser=browser,
                private_vars=private_vars,
                live=live,
                conv_targets=conv_targets,
                allow_unread=allow_unread,
                engine=engine,
                coo_recipient=coo_recipient,
                coo_notifier=coo_notifier,
                standby_seconds=gear2_seconds,
                channel=channel,
                open_failed_counted_cids=counted_cids,
            )
            replied_in_gear2 += sum(
                1 for h in (tick_out.get("handled") or []) if h.get("action") in ("replied", "would_reply")
            )
            if tick_out.get("exit_nonzero"):
                exit_nonzero = True
                stopped_reason = str(tick_out.get("stopped_reason") or "consecutive_open_failures")
                break
        except HomeLockHeld:
            # Yield gracefully if org-bl-comment-delta briefly holds home:contabo:9282
            continue
        finally:
            browser.close()

    g2_out: dict[str, Any] = {
        "gear2_ticks": ticks,
        "gear2_replied_count": replied_in_gear2,
        "active_standby_remaining": len(ledger.list_active_standby(now=clock_fn())),
    }
    if stopped_reason:
        g2_out["stopped_reason"] = stopped_reason
    if exit_nonzero:
        g2_out["exit_nonzero"] = True
    return g2_out


def _followup_elapsed_hours(conv: Mapping[str, Any], ref_utc: datetime) -> tuple[float, bool]:
    """Compute `(elapsed_hours, has_anchor)` from SQLite timestamps BEFORE opening any browser tab."""
    followup_count = int(conv.get("followup_count") or 0)
    anchor_raw = (
        conv.get("last_followup_at")
        if followup_count > 0 and conv.get("last_followup_at")
        else (conv.get("last_out_at") or conv.get("updated_at"))
    )
    anchor_dt = _parse_iso(str(anchor_raw or ""))
    if anchor_dt is None:
        return 0.0, False
    return ((ref_utc - anchor_dt).total_seconds() / 3600.0), True


# How long after it falls due a follow-up may still go out. Later than this the chat is cold: it is dropped,
# not opened, so a backlog of old threads can never again use up every run (24 Dec: 70 due, 0 sent in a week).
FOLLOWUP_GRACE_H = 48.0


def _followup_dead_reason(conv: Mapping[str, Any]) -> str:
    """Why this thread gets no follow-up whatever its age, from SQLite alone; "" when it may get one."""
    if str(conv.get("stage") or "") == "dm_first_sent":
        return "first_dm_unanswered"        # one message request per person, ever
    last_in = _parse_iso(str(conv.get("last_user_msg_at") or ""))
    last_out = _parse_iso(str(conv.get("last_out_at") or ""))
    if last_in is not None and (last_out is None or last_in > last_out):
        return "peer_replied_last"
    return ""


def filter_due_followup_candidates(
    candidates: Sequence[Mapping[str, Any]],
    ref_utc: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split follow-up candidates in SQLite into `(due_for_dom_check, skipped_not_yet_due)` in 0ms.

    Due: the one that goes cold first comes first. Cold, answered and never-answered threads are in neither.
    """
    due: list[tuple[float, dict[str, Any]]] = []
    not_due: list[dict[str, Any]] = []
    for raw_conv in candidates:
        conv = dict(raw_conv)
        handle = str(conv.get("user_handle") or "").strip()
        if not handle:
            continue
        followup_count = int(conv.get("followup_count") or 0)
        elapsed_hours, has_anchor = _followup_elapsed_hours(conv, ref_utc)
        min_req_h = 24.0 if followup_count == 0 else 47.0
        if not has_anchor or _followup_dead_reason(conv) or elapsed_hours > min_req_h + FOLLOWUP_GRACE_H:
            continue
        if elapsed_hours < min_req_h:
            not_due.append(
                {
                    "user_handle": handle,
                    "conv_id": str(conv.get("external_id") or "").strip(),
                    "followup_count_before": followup_count,
                    "action": "skipped",
                    "reason": f"not_due_yet:{elapsed_hours:.2f}h<{min_req_h:.0f}h",
                    "stage": "wait_followup_window",
                    "elapsed_hours": round(elapsed_hours, 2),
                }
            )
        else:
            due.append((min_req_h - elapsed_hours, conv))
    due.sort(key=lambda item: item[0])
    return [conv for _, conv in due], not_due


# The gateway kills the follow-up at 240 s; it stops itself first and carries on next run.
DEFAULT_FOLLOWUP_TIME_BUDGET_S = 200.0
FOLLOWUP_HARD_GRACE_S = 15.0        # a page call that never returns: exit anyway this long after the budget
FOLLOWUP_READ_RESERVE_S = 60.0      # do not open another thread with less than this left
FOLLOWUP_SEND_RESERVE_S = 45.0      # do not start a send with less than this left
FOLLOWUP_CURSOR_KEY = "followup_cursor"
_hard_exit = os._exit


def _process_age_s() -> float:
    """Seconds since this process started; 0.0 where /proc is absent."""
    try:
        stat = Path("/proc/self/stat").read_text(encoding="utf-8")
        ticks = float(stat.rsplit(")", 1)[1].split()[19])
        uptime = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        return max(0.0, uptime - ticks / os.sysconf("SC_CLK_TCK"))
    except Exception:
        return 0.0


def _is_page_error(exc: BaseException) -> bool:
    return type(exc).__module__.startswith("playwright")


def _start_followup_hard_stop(
    seconds: float, progress: dict[str, Any], browser: Any
) -> Callable[[], None]:
    """Exit 0 with what is done if the run is still going after `seconds`. Never cuts a send in two.
    Returns the function that disarms it."""
    timers: list[threading.Timer] = []
    done = threading.Event()

    def arm(delay: float) -> None:
        timer = threading.Timer(delay, stop)
        timer.daemon = True
        timers.append(timer)
        timer.start()

    def stop() -> None:
        if done.is_set():
            return
        if progress.get("sending"):
            arm(2.0)
            return
        checked = list(progress.get("checked") or [])
        _print({"mode": "live" if progress.get("live") else "dry_run", "stopped_reason": "time_budget",
                "hard_stop": True, "checked_count": len(checked), "checked": checked})
        sys.stdout.flush()
        target_browser = browser if browser is not None else progress.get("browser")
        release = getattr(target_browser, "_release_home_lock", None)
        if callable(release):
            try:
                release()
            except Exception:
                pass
        _hard_exit(EXIT_OK)

    def cancel() -> None:
        done.set()
        for timer in timers:
            timer.cancel()

    arm(max(1.0, seconds))
    return cancel


def run_followup(
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    browser: BlDmBrowser | None,
    private_vars: dict[str, str],
    live: bool = False,
    now: datetime | None = None,
    limit: int = 20,
    max_dom_reads: int = 3,
    max_wall_seconds: float = 75.0,
    time_left: Callable[[], float] | None = None,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send at most 2 follow-ups (+24h and +47h before TikTok's 48h DM window closes) to unanswered threads.

    Filters candidates by SQLite `elapsed_hours` FIRST (0 browser opens when none due, hard <=90s runtime cap),
    then re-reads the LIVE DOM thread before every decision: if the customer replied (`direction == 'in'`),
    immediately resets `followup_count = 0` in SQLite and suppresses any follow-up.
    """
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cap = max(1, int(limit))
    all_due, all_not_due = filter_due_followup_candidates(ledger.list_followup_candidates(), ref)
    # Carry on after the thread the last run got to, or the same oldest few are read for ever.
    cursor = ledger.get_meta(FOLLOWUP_CURSOR_KEY)
    start = next((i for i, c in enumerate(all_due) if str(c.get("user_handle") or "") == cursor), 0)
    all_due = all_due[start:] + all_due[:start]
    due_candidates, skipped_not_due = all_due[:cap], all_not_due[:cap]
    candidate_count = len(due_candidates) + len(skipped_not_due)
    checked: list[dict[str, Any]] = list(skipped_not_due)
    progress = {} if progress is None else progress
    progress.update(checked=checked, sending=False, live=live)
    stopped = ""
    t_start = time.monotonic()
    dom_reads = 0

    for conv_no, conv in enumerate(due_candidates):
        if time_left is not None and time_left() < FOLLOWUP_READ_RESERVE_S:
            stopped = "time_budget"
            break
        if max_wall_seconds > 0 and (time.monotonic() - t_start) >= float(max_wall_seconds):
            stopped = "wall_clock_budget_75s"
            break
        if max_dom_reads > 0 and dom_reads >= int(max_dom_reads):
            stopped = f"max_dom_reads_{max_dom_reads}"
            break
        if browser is None:
            break

        handle = str(conv.get("user_handle") or "").strip()
        conv_id = str(conv.get("external_id") or "").strip()
        followup_count = int(conv.get("followup_count") or 0)
        base: dict[str, Any] = {
            "user_handle": handle,
            "conv_id": conv_id,
            "followup_count_before": followup_count,
        }
        if not handle:
            continue

        inflight_key = f"followup_inflight:{handle}"
        if live:     # written before the read, so a killed run still moves on next time
            ledger.set_meta(FOLLOWUP_CURSOR_KEY, str(all_due[(conv_no + 1) % len(all_due)].get("user_handle") or ""))
            if ledger.get_meta(inflight_key):
                # A run died between send and record: it may have gone out, so count it. Never send twice.
                ledger.record_followup(handle, now_iso=_iso(ref))
                ledger.set_meta(inflight_key, "")
                checked.append({**base, "action": "skipped", "reason": "needs_person:interrupted_send"})
                continue

        dom_reads += 1
        try:
            if conv_id:
                state = browser.read_conversation(conv_id, allow_unread=True, folder="auto")
            else:
                state = browser.read_thread(handle)
        except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
            raise
        except DmRefused as exc:
            checked.append({**base, "action": "skipped", "reason": f"refused:{exc.kind}"})
            continue
        except Exception as exc:
            if not _is_page_error(exc):
                raise
            checked.append({**base, "action": "skipped", "reason": f"page_error:{type(exc).__name__}"})
            stopped = "page_error"
            break

        if not state.exists or not state.messages:
            checked.append({**base, "action": "skipped", "reason": "thread_not_found_or_empty"})
            continue

        # Mandatory live DOM check: if the customer replied, suppress follow-up & reset count to 0!
        if state.messages[-1].direction == "in":
            ledger.reset_followup(handle, now_iso=_iso(ref))
            checked.append({
                **base,
                "action": "suppressed_peer_replied",
                "reason": "peer_replied_in_dom",
                "followup_count_after": 0,
            })
            continue

        elapsed_hours, _ = _followup_elapsed_hours(conv, ref)

        decision = plan_lunar_followup(
            _dm_messages_for_lunar(state.messages),
            followup_count=followup_count,
            elapsed_hours=elapsed_hours,
        )
        if decision.action != "reply":
            checked.append({
                **base,
                "action": "skipped",
                "reason": decision.reason or decision.stage,
                "stage": decision.stage,
                "elapsed_hours": round(elapsed_hours, 2),
            })
            continue

        violations = validate_lunar_reply(decision.reply_text)
        if violations:
            checked.append({
                **base,
                "action": "skipped",
                "reason": "lunar_validation_failed:" + ",".join(violations),
                "stage": decision.stage,
            })
            continue

        parts = split_message(decision.reply_text)
        entry: dict[str, Any] = {
            "user_handle": handle,
            "intent": decision.intent or conv.get("intent") or "rebate",
            "first_message_text": "\n".join(parts),
            "parts": parts,
            "reply_kind": decision.stage,
            "broker": decision.broker or conv.get("broker") or "",
            "elapsed_hours": round(elapsed_hours, 2),
        }

        if not live or browser.dry_run:
            _record_plan(ledger, entry, mode="defense", first_message=False, status="dry_run")
            checked.append({**base, "action": "would_followup", **entry})
            continue

        allowed, pace_reason, wait_s = browser.check_pace(
            hour_count=ledger.count_replies_since(_iso(ref - timedelta(hours=1))),
            day_count=ledger.count_replies_since(_iso(ref - timedelta(hours=24))),
            last_out_at=_parse_iso(ledger.last_outbound_at()),
            now=ref,
        )
        if not allowed:
            stopped = pace_reason
            checked.append({
                **base,
                "action": "skipped",
                "reason": f"paced:{pace_reason}",
                "wait_s": round(wait_s, 1),
            })
            break

        if time_left is not None and time_left() < FOLLOWUP_SEND_RESERVE_S:
            stopped = "time_budget"
            break
        ledger.set_meta(inflight_key, str(followup_count + 1))    # write-ahead: cleared once recorded
        progress["sending"] = True
        try:
            if conv_id:
                result = browser.reply_conversation(
                    conv_id,
                    parts,
                    folder=state.folder or "auto",
                    allow_after_out=True,
                )
            else:
                result = browser.send_dm(handle, parts, allow_existing=True, allow_after_out=True)
        except TypeError:
            if conv_id:
                result = browser.reply_conversation(conv_id, parts, folder=state.folder or "auto")
            else:
                result = browser.send_dm(handle, parts, allow_existing=True)
        except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
            raise
        except DmRefused as exc:
            ledger.set_meta(inflight_key, "")             # refused before anything was typed
            progress["sending"] = False
            checked.append({**base, "action": "skipped", "reason": f"refused:{exc.kind}"})
            continue
        except Exception as exc:
            progress["sending"] = False
            if not _is_page_error(exc):
                raise
            checked.append({**base, "action": "skipped", "reason": f"needs_person:send_{type(exc).__name__}"})
            stopped = "page_error"                        # the marker stays: this one is never re-sent
            break

        _record_plan(ledger, entry, mode="defense", first_message=False, status=result["status"])
        updated_conv = ledger.record_followup(handle, now_iso=_iso(ref))
        ledger.set_meta(inflight_key, "")
        ledger.mark_standby(handle, external_id=conv_id or None, duration_s=1200, now=ref)
        checked.append({
            **base,
            "action": "followed_up",
            "followup_count_after": int(updated_conv.get("followup_count") or 0),
            **entry,
        })
        progress["sending"] = False

    return {
        "generated_at": utc_now_iso(),
        "mode": "live" if live else "dry_run",
        "dry_run": not live,
        "candidate_count": candidate_count,
        "checked_count": len(checked),
        "followed_up_count": sum(1 for c in checked if c["action"] in ("followed_up", "would_followup")),
        "stopped_reason": stopped,
        "checked": checked,
    }


def run_video_share_backfill(
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    browser: BlDmBrowser,
    private_vars: dict[str, str],
    live: bool = False,
    group: str = "all",
    handles_filter: Sequence[str] | None = None,
    max_per_run: int = 30,
    min_gap_s: float = 30.0,
    max_gap_s: float = 65.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    channel: ChannelSettings | None = None,
) -> dict[str, Any]:
    """Paced tutorial video-card / pinned-clip follow-up backfill (Group B `intent_matched` -> Group A `closing_sent`).

    Idempotent via `tutorial_video_shared_at`: never sends twice to the same user, and always checks
    live DOM first so if the customer replied (`direction == 'in'`), `_handle_opened_defense_thread`
    (`LuNar Agno`) answers their actual message instead of sending a blind backfill.
    """
    ch = channel or getattr(browser, "channel", None) or DEFAULT_CHANNEL
    want_set = {h.strip().lstrip("@").casefold() for h in (handles_filter or ()) if h and h.strip()}
    all_convs = ledger.list_conversations()

    group_b: list[dict[str, Any]] = []
    group_a: list[dict[str, Any]] = []
    for c in all_convs:
        h = str(c.get("user_handle") or "").strip()
        if not h or h.casefold() == ch.self_handle.casefold() or (ch.slug == "black_liquidity" and h.casefold() == "mypasakon"):
            continue
        if want_set and h.casefold() not in want_set:
            continue
        if int(c.get("needs_human") or 0) == 1:
            continue
        if str(c.get("tutorial_video_shared_at") or "").strip():
            continue
        st = str(c.get("stage") or "")
        brk = str(c.get("broker") or "").strip().lower()
        if brk not in ("exness", "xm"):
            continue
        if st == "intent_matched" and group in ("b", "all"):
            group_b.append(c)
        elif st == "closing_sent" and group in ("a", "all"):
            group_a.append(c)

    ordered = group_b + group_a
    results: list[dict[str, Any]] = []
    sent_count = 0
    exness_pid = str(private_vars.get("exness_partner_id") or ("1076642734510546315" if ch.slug == "black_liquidity" else "")).strip()
    xm_code = str(private_vars.get("xm_rebate_code") or private_vars.get("xm_code") or ("898DY" if ch.slug == "black_liquidity" else "")).strip()

    for idx, conv in enumerate(ordered[: max(1, int(max_per_run))]):
        handle = str(conv["user_handle"]).strip()
        conv_id = str(conv.get("external_id") or "").strip()
        brk = str(conv.get("broker") or "").strip().lower()
        st = str(conv.get("stage") or "")
        bucket = "B" if st == "intent_matched" else "A"
        video_url, clip_title = ch.tutorial_link("xm" if brk == "xm" else "exness")
        if not video_url:
            results.append({"user_handle": handle, "group": bucket, "action": "skipped", "reason": "no_tutorial_link"})
            continue

        if live and sent_count > 0 and max_gap_s > 0:
            gap = random.uniform(max(5.0, float(min_gap_s)), max(float(min_gap_s), float(max_gap_s)))
            sleep_fn(gap)

        try:
            if conv_id:
                state = browser.read_conversation(conv_id, allow_unread=True, folder="auto")
            else:
                state = browser.read_thread(handle)
        except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
            raise
        except Exception as exc:
            results.append({"user_handle": handle, "group": bucket, "action": "skipped", "reason": f"read_err:{type(exc).__name__}"})
            continue

        if not state.exists or not state.messages:
            results.append({"user_handle": handle, "group": bucket, "action": "skipped", "reason": "thread_not_found"})
            continue

        # If customer replied in live DOM, route straight through LuNar Agno defense!
        if state.messages[-1].direction == "in":
            def_res = _handle_opened_defense_thread(
                state,
                fallback_handle=handle,
                conv_id=conv_id,
                folder=state.folder or "auto",
                ledger=ledger,
                config=config,
                browser=browser,
                private_vars=private_vars,
                live=live,
                engine="lunar",
                channel=ch,
            )
            if def_res.get("action") in ("replied", "would_reply"):
                sent_count += 1
            results.append({"user_handle": handle, "group": bucket, "routed_to_lunar_defense": True, **def_res})
            continue

        video_res: dict[str, Any] = {"ok": False, "shared": False, "reason": "dry_run"}
        if live and not browser.dry_run:
            share_fn = getattr(browser, "share_video_to_dm", None)
            if callable(share_fn):
                video_res = share_fn(video_url, handle)

        if bucket == "B":
            if brk == "xm":
                if video_res.get("shared"):
                    parts = [
                        "ส่งขั้นตอนเปิดพอร์ตเพิ่ม XM ให้เลยนะครับ ทำตามคลิปนี้ได้เลยครับ ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กได้เลยครับ",
                        xm_code,
                    ]
                else:
                    parts = [
                        f"ส่งขั้นตอนเปิดพอร์ตเพิ่ม XM ให้เลยนะครับ ดูคลิปปักหมุดหน้าช่องเรื่อง {clip_title} ได้เลยครับ ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กได้เลยครับ",
                        xm_code,
                    ]
            else:
                if video_res.get("shared"):
                    parts = [
                        "ส่งขั้นตอนและเลขพาร์ทเนอร์ Exness ให้เลยนะครับ ทำตามคลิปนี้ได้เลยครับ เข้าหน้าสมาชิกกดแชทซัพพอร์ต พิมพ์คำว่า เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ",
                        "ช่องพาร์ทเนอร์ใหม่คัดลอกเลขด้านล่างไปวาง (หรือถ้าติดเงื่อนไขย้ายไม่ได้ ใช้อีเมลใหม่สมัครผ่านลิงก์หน้าโปรไฟล์ช่อง 5 นาทีจบ) เปิดพอร์ต MT5 เพิ่มเสร็จส่งเลขมาให้ผมเช็กครับ",
                        exness_pid,
                    ]
                else:
                    parts = [
                        f"ส่งขั้นตอนและเลขพาร์ทเนอร์ Exness ให้เลยนะครับ (ดูคลิปปักหมุดหน้าช่องเรื่อง {clip_title} ประกอบได้เลยครับ) เข้าหน้าสมาชิกกดแชทซัพพอร์ต พิมพ์คำว่า เปลี่ยน Partner เลือกเหตุผล รีเบท ครับ",
                        "ช่องพาร์ทเนอร์ใหม่คัดลอกเลขด้านล่างไปวาง (หรือถ้าติดเงื่อนไขย้ายไม่ได้ ใช้อีเมลใหม่สมัครผ่านลิงก์หน้าโปรไฟล์ช่อง 5 นาทีจบ) เปิดพอร์ต MT5 เพิ่มเสร็จส่งเลขมาให้ผมเช็กครับ",
                        exness_pid,
                    ]
        else:
            if video_res.get("shared"):
                parts = [
                    "ส่งคลิปวิธีทำให้เพิ่มเติมครับ ทำตามคลิปนี้ได้เลยนะครับ เปิดพอร์ตเสร็จส่งเลข MT5 มาให้ผมเช็กได้เลยครับ",
                ]
            else:
                parts = [
                    f"แจ้งคลิปวิธีทำทีละปุ่มเพิ่มเติมครับ ดูได้ที่คลิปปักหมุดหน้าช่องเรื่อง {clip_title} ได้เลยนะครับ เปิดพอร์ตเสร็จส่งเลข MT5 มาให้ผมเช็กได้เลยครับ",
                ]

        violations = validate_lunar_bubbles(parts)
        if violations:
            results.append({"user_handle": handle, "group": bucket, "action": "skipped", "reason": f"validation:{violations}"})
            continue

        entry = {
            "user_handle": handle,
            "conv_id": conv_id,
            "intent": conv.get("intent") or "rebate",
            "broker": brk,
            "parts": parts,
            "first_message_text": "\n".join(parts),
            "reply_kind": f"video_backfill_group_{bucket.lower()}",
        }
        if not live or browser.dry_run:
            results.append({"user_handle": handle, "group": bucket, "action": "would_backfill", "parts": parts})
            continue

        try:
            if conv_id:
                send_res = browser.reply_conversation(conv_id, parts, folder=state.folder or "auto", allow_after_out=True)
            else:
                send_res = browser.send_dm(handle, parts, allow_existing=True, allow_after_out=True)
        except TypeError:
            # Backward compatibility with reply_conversation signature without allow_after_out
            if conv_id:
                send_res = browser.reply_conversation_followup_append(conv_id, parts, folder=state.folder or "auto")
            else:
                send_res = browser.send_dm(handle, parts, allow_existing=True)
        except DmRefused as exc:
            results.append({"user_handle": handle, "group": bucket, "action": "skipped", "reason": f"refused:{exc.kind}"})
            continue

        send_status = str(send_res.get("status") or "sent")
        _record_plan(ledger, entry, mode="defense", first_message=False, status=send_status)
        if send_status == "partial_send_blocked":
            sent_p = int(send_res.get("sent_parts") or 0)
            tot_p = int(send_res.get("total_parts") or len(parts))
            unsent_p = list(send_res.get("unsent_parts") or send_res.get("blocked_bubbles") or ())
            ledger.mark_needs_human(handle, f"partial_send_blocked:{sent_p}/{tot_p}")
            results.append(
                {
                    "user_handle": handle,
                    "group": bucket,
                    "broker": brk,
                    "action": "partial_send_blocked",
                    "sent_parts": sent_p,
                    "total_parts": tot_p,
                    "unsent_parts": unsent_p,
                    "parts": parts,
                }
            )
            continue
        ledger.record_tutorial_video_shared(handle, video_url, external_id=conv_id or None)
        if bucket == "B":
            ledger.advance_stage(handle, "closing_sent")
        last_line = parts[-1].strip()
        if last_line:
            ledger.update_last_handled_preview(handle, last_line, external_id=conv_id or None)
        sent_count += 1
        results.append(
            {
                "user_handle": handle,
                "group": bucket,
                "broker": brk,
                "action": "backfilled",
                "video_shared_card": bool(video_res.get("shared")),
                "video_share_reason": video_res.get("reason", ""),
                "parts": parts,
            }
        )

    return {
        "generated_at": utc_now_iso(),
        "mode": "live" if live else "dry_run",
        "group": group,
        "group_b_candidates": len(group_b),
        "group_a_candidates": len(group_a),
        "sent_count": sent_count,
        "results": results,
    }


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 5. CLI
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def validate_out_path(out_path: str | Path) -> Path:
    """Resolve `--out` and refuse any path inside the git repository (real names/messages never enter the repo)."""
    resolved = Path(out_path).expanduser().resolve()
    try:
        resolved.relative_to(REPO_ROOT.resolve())
    except ValueError:
        return resolved
    raise ValueError(
        f"Refusing --out inside the repository: {resolved} "
        "(use a path outside the repo, e.g. under /opt/MoonieXHQ/Work)"
    )


def _write_report_out(out_path: str | Path, payload: dict[str, Any]) -> Path:
    target = validate_out_path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return target


def _build_browser(
    args: argparse.Namespace,
    config: dict[str, Any],
    *,
    dry_run: bool | None = None,
    own_tab: bool = False,
    channel: ChannelSettings | None = None,
) -> BlDmBrowser:
    ch = channel or getattr(args, "_channel", None) or DEFAULT_CHANNEL
    lock_owner = (getattr(args, "lock_owner", None) or "").strip() or None
    if (
        not lock_owner
        and getattr(args, "command", "") == "probe"
        and os.environ.get("BL_DM_LIVE") != "1"
    ):
        lock_owner = (
            (os.environ.get("ORG_SESSION_ID") or "").strip()
            or (os.environ.get("WORKER_TASK_ID") or "").strip()
            or (os.environ.get("RUN_CARD_ID") or "").strip()
            or "bl-dm-readonly-probe"
        )
    return BlDmBrowser(
        channel=ch,
        cdp_url=args.cdp_url or ch.cdp_url,
        state_dir=args.state_dir or ch.state_dir,
        dry_run=(not args.live) if dry_run is None else dry_run,
        config=config,
        own_tab=own_tab,
        lock_owner=lock_owner,
        lock_purpose=f"{ch.lock_purpose_prefix}:{getattr(args, 'command', 'run')}",
        lock_wait_s=float(getattr(args, "lock_wait", 0.0) or 0.0),
    )


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--channel", default=None,
                        help=f"channel slug (default {DEFAULT_CHANNEL_SLUG})")
    parser.add_argument("--state-dir", default=None,
                        help=f"runtime state + sqlite ledger (default {DEFAULT_STATE_DIR})")
    parser.add_argument("--config", default=None, help="path to bl-dm.yaml (default: channel config)")
    parser.add_argument("--cdp-url", default=None, help="Browser Home CDP endpoint")
    parser.add_argument("--lock-wait", type=float, default=0.0,
                        help="seconds to wait for the channel home lock (default 0)")
    parser.add_argument("--lock-owner", "--owner", dest="lock_owner", default=None,
                        help="override owner id passed to tools/home_lock.py")


def _classify_for_draft(
    text: str,
    config: dict[str, Any],
    *,
    has_media: bool = False,
    has_image: bool | None = None,
    media_kind: str = "",
) -> dict[str, Any]:
    """Classify one peer turn and compute the template draft reply it WOULD send (no model, no secrets)."""
    reason = needs_human_reason(
        text,
        config,
        has_media=has_media,
        has_image=has_image,
        media_kind=media_kind,
    )
    choice = {} if reason else choose_reply(text, config, {})
    draft = str(choice.get("text") or "")
    body = (text or "").strip()
    return {
        "match": match_intent(body, config).to_dict() if body else {},
        "broker": (detect_broker(body, config) or "") if body else "",
        "needs_human": reason,
        "reply_kind": str(choice.get("kind") or ""),
        "draft_reply": draft,
        "reply_text": draft,
        "reply_parts": split_message(draft) if draft else [],
    }


def _row_report_from_thread(
    state: ThreadState,
    config: dict[str, Any],
    *,
    index: int = 0,
    unread: bool = False,
    engine: str = "template",
    private_vars: Mapping[str, str] | None = None,
    channel_slug: str = DEFAULT_CHANNEL_SLUG,
) -> dict[str, Any]:
    """Build one report row from an opened conversation, classifying from the newest/last peer turn."""
    last_peer = state.last_peer_message
    if last_peer is None:
        classified = {
            "match": {},
            "broker": "",
            "needs_human": "no_peer_message",
            "reply_kind": "",
            "draft_reply": "",
            "reply_text": "",
            "reply_parts": [],
        }
        last_peer_text = ""
    elif engine == "lunar":
        turn = state.newest_peer_turn or _last_peer_turn(state.messages)
        last_peer_text = "\n".join(m.text.strip() for m in turn if m.text and m.text.strip()).strip()
        decision = plan_lunar_turn_or_agno(
            state.messages,
            customer_id=state.conv_id or state.handle,
            display_name=state.display_name or state.handle,
            private_vars=private_vars,
            channel_slug=channel_slug,
        )
        parts = (
            [p for b in decision.bubbles for p in split_message(b)]
            if decision.bubbles
            else (split_message(decision.reply_text) if decision.reply_text else [])
        )
        classified = {
            "engine": "lunar",
            "stage": decision.stage,
            "action": decision.action,
            "match": decision.facts,
            "broker": decision.broker,
            "needs_human": decision.reason if decision.action == "needs_human" else None,
            "reply_kind": decision.stage if decision.action == "reply" else "",
            "draft_reply": decision.reply_text,
            "reply_text": decision.reply_text,
            "reply_parts": parts,
            "model_used": decision.model_used,
            "tool_calls": list(decision.tool_calls),
        }
    else:
        turn = state.newest_peer_turn or _last_peer_turn(state.messages)
        peer_text = "\n".join(m.text.strip() for m in turn if m.text and m.text.strip()).strip()
        turn_has_media, turn_has_image, turn_media_kind = _peer_turn_media(turn)
        classified = _classify_for_draft(
            peer_text,
            config,
            has_media=turn_has_media,
            has_image=turn_has_image,
            media_kind=turn_media_kind,
        )
        last_peer_text = peer_text

    return {
        "index": index,
        "conv_id": state.conv_id,
        "folder": state.folder,
        "display_name": state.display_name,
        "peer_handle": state.handle,
        "unread": bool(unread),
        "already_replied": bool(state.messages and state.messages[-1].direction == "out"),
        "opened": True,
        "open_failed": False,
        "click_rung": state.click_rung,
        "went_back": state.went_back,
        "match_is_preview": False,
        "message_count": len(state.messages),
        "last_peer_message": last_peer.to_dict() if last_peer is not None else None,
        "last_peer_text": last_peer_text,
        "messages": [m.to_dict() for m in state.messages],
        "chatbox_census": state.chatbox_census,
        **classified,
    }


def _defense_test_inbox(args: argparse.Namespace, config: dict[str, Any], *, channel: ChannelSettings | None = None) -> int:
    """READ ONLY / NO-SEND: classify live inbox rows (or one opened conversation via `--conv-id`,
    or read rows via `--open-read`) and write the template draft reply it WOULD send into JSON.

    Opening a chat marks it read on the account: unread rows are REFUSED by default unless
    `--allow-unread` is passed alongside `--conv-id`. Never types in the composer, never sends.

    Private placeholders are deliberately NOT filled here: `private.yaml` holds the partner code and
    the broker link, so `{xm_code}` / `{exness_link}` stay intact. When `--out` is passed, real
    names/handles/messages are written ONLY to `--out` (refused inside the repo) and stdout prints
    a PII-free summary.
    """
    out_path: Path | None = None
    if getattr(args, "out", None):
        try:
            out_path = validate_out_path(args.out)
        except ValueError as exc:
            _print({"error": str(exc), "sent": 0, "typed": 0})
            return EXIT_ERROR

    browser = _build_browser(args, config, dry_run=True, own_tab=not args.reuse_tab)
    try:
        conv_id = getattr(args, "conv_id", None)
        open_read = bool(getattr(args, "open_read", False))
        allow_unread = bool(getattr(args, "allow_unread", False))
        include_requests = bool(getattr(args, "include_requests", True))
        engine = str(getattr(args, "engine", "template") or "template")

        if conv_id:
            try:
                state = browser.read_conversation(conv_id, allow_unread=allow_unread, folder="auto")
            except HomeLockHeld as exc:
                _print({"error": f"HomeLockHeld: {exc}", "sent": 0, "typed": 0})
                return EXIT_LOCK_HELD
            except HomeLockHubError as exc:
                _print({"error": f"HubError: {exc}", "sent": 0, "typed": 0})
                return EXIT_ERROR
            except DmRefused as exc:
                _print({"error": f"DmRefused: {exc}", "sent": 0, "typed": 0})
                return EXIT_ERROR
            except (SignedOut, VerificationWall) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}", "sent": 0, "typed": 0})
                return EXIT_SIGNED_OUT
            except Exception as exc:
                _print({"error": f"{type(exc).__name__}: {exc}", "sent": 0, "typed": 0})
                return EXIT_ERROR

            row_entry = _row_report_from_thread(
                state, config, index=0, unread=False, engine=engine,
                channel_slug=(channel or DEFAULT_CHANNEL).slug,
            )
            payload: dict[str, Any] = {
                "generated_at": utc_now_iso(),
                "source": "live_inbox_conversation",
                "match_is_preview": False,
                "own_tab": browser.own_tab,
                "row_count": 1,
                "opened_count": 1,
                "unread_count": 0,
                "sent": 0,
                "typed": 0,
                "rows": [row_entry],
            }
            if out_path is not None:
                _write_report_out(out_path, payload)
                _print({
                    "source": payload["source"],
                    "out_path": str(out_path),
                    "row_count": 1,
                    "opened_count": 1,
                    "unread_count": 0,
                    "sent": 0,
                    "typed": 0,
                })
            else:
                _print(payload)
            return EXIT_OK

        try:
            rows = browser.read_inbox(args.limit, include_requests=include_requests)
        except HomeLockHeld as exc:
            _print({"error": f"HomeLockHeld: {exc}", "sent": 0, "typed": 0})
            return EXIT_LOCK_HELD
        except HomeLockHubError as exc:
            _print({"error": f"HubError: {exc}", "sent": 0, "typed": 0})
            return EXIT_ERROR
        except (SignedOut, VerificationWall) as exc:
            _print({"error": f"{type(exc).__name__}: {exc}", "sent": 0, "typed": len(browser.page.typed)
                    if hasattr(browser.page, "typed") else 0})
            return EXIT_SIGNED_OUT
        except Exception as exc:
            _print({"error": f"{type(exc).__name__}: {exc}",
                    "network": browser.network.to_dict()})
            return EXIT_ERROR

        items: list[dict[str, Any]] = []
        opened_count = 0
        open_failed_count = 0
        try:
            for row in rows:
                preview = str(row.get("preview") or "")
                is_unread = bool(row.get("unread"))
                row_conv_id = str(row.get("conv_id") or "")
                row_folder = str(row.get("folder") or "inbox")
                if open_read and row_conv_id:
                    if is_unread:
                        classified = _classify_for_draft(preview, config, has_media=False)
                        items.append({
                            "index": row.get("index"),
                            "conv_id": row_conv_id,
                            "folder": row_folder,
                            "display_name": row.get("display_name", ""),
                            "peer_handle": row.get("handle", ""),
                            "unread": True,
                            "opened": False,
                            "open_failed": False,
                            "click_rung": "",
                            "skipped_reason": "unread_refused",
                            "match_is_preview": True,
                            "preview": preview,
                            "preview_chars": len(preview),
                            **classified,
                        })
                        continue
                    try:
                        state = browser.read_conversation(
                            row_conv_id,
                            allow_unread=False,
                            folder=row_folder,
                        )
                        opened_count += 1
                        items.append(_row_report_from_thread(
                            state, config, index=int(row.get("index") or 0), unread=False, engine=engine,
                            channel_slug=(channel or DEFAULT_CHANNEL).slug,
                        ))
                        continue
                    except (SignedOut, VerificationWall, NeverClick):
                        raise
                    except DmRefused as exc:
                        classified = _classify_for_draft(preview, config, has_media=False)
                        items.append({
                            "index": row.get("index"),
                            "conv_id": row_conv_id,
                            "folder": row_folder,
                            "display_name": row.get("display_name", ""),
                            "peer_handle": row.get("handle", ""),
                            "unread": is_unread,
                            "opened": False,
                            "open_failed": False,
                            "click_rung": "",
                            "skipped_reason": exc.kind,
                            "match_is_preview": True,
                            "preview": preview,
                            "preview_chars": len(preview),
                            **classified,
                        })
                        continue
                    except (StepFailed, Exception) as exc:
                        # A failed open of one row must not abort the run: record `open_failed`
                        # for this row and continue to the remaining rows (CTO iter 7).
                        open_failed_count += 1
                        classified = _classify_for_draft(preview, config, has_media=False)
                        items.append({
                            "index": row.get("index"),
                            "conv_id": row_conv_id,
                            "folder": row_folder,
                            "display_name": row.get("display_name", ""),
                            "peer_handle": row.get("handle", ""),
                            "unread": is_unread,
                            "opened": False,
                            "open_failed": True,
                            "click_rung": "",
                            "skipped_reason": "open_failed",
                            "open_error": f"{type(exc).__name__}: {exc}",
                            "match_is_preview": True,
                            "preview": preview,
                            "preview_chars": len(preview),
                            **classified,
                        })
                        continue

                classified = _classify_for_draft(preview, config, has_media=False)
                entry: dict[str, Any] = {
                    "index": row.get("index"),
                    "conv_id": row_conv_id,
                    "folder": row_folder,
                    "display_name": row.get("display_name", ""),
                    "peer_handle": row.get("handle", ""),
                    "unread": is_unread,
                    "opened": False,
                    "open_failed": False,
                    "click_rung": "",
                    "preview_chars": len(preview),
                    **classified,
                }
                if out_path is not None:
                    entry["preview"] = preview
                items.append(entry)
        except (SignedOut, VerificationWall) as exc:
            _print({"error": f"{type(exc).__name__}: {exc}", "sent": 0, "typed": 0})
            return EXIT_SIGNED_OUT
        except NeverClick as exc:
            _print({"error": f"NeverClick: {exc}", "sent": 0, "typed": 0})
            return EXIT_ERROR

        payload = {
            "generated_at": utc_now_iso(),
            "source": "live_inbox_opened_read" if open_read else "live_inbox_rows",
            "match_is_preview": not open_read,
            "caveat": (
                "already-read rows were opened to classify from the last peer message; unread rows "
                "were refused by default so nothing was marked read."
                if open_read
                else "the intent is matched on the row's preview, not the whole thread: opening a "
                     "conversation marks its messages read on the account, and this run is "
                     "read-only. Pass --conv-id <id> or --open-read to open read conversations."
            ),
            "own_tab": browser.own_tab,
            "row_count": len(rows),
            "opened_count": opened_count,
            "open_failed_count": open_failed_count,
            "unread_count": sum(1 for r in rows if r.get("unread")),
            "sent": 0, "typed": 0,
            "rows": items,
        }
        if out_path is not None:
            _write_report_out(out_path, payload)
            _print({
                "source": payload["source"],
                "out_path": str(out_path),
                "row_count": payload["row_count"],
                "opened_count": opened_count,
                "open_failed_count": open_failed_count,
                "unread_count": payload["unread_count"],
                "sent": 0,
                "typed": 0,
            })
        else:
            _print(payload)
        return EXIT_OK
    finally:
        browser.close()


def _add_readonly_tab(parser: argparse.ArgumentParser) -> None:
    """The read-only commands open their own tab by default, so a probe never navigates the page
    another session is working in (two TikTok Studio tabs were open on the home, 2026-12-17)."""
    parser.add_argument("--reuse-tab", action="store_true",
                        help="read the messages page in the tab that is already open, instead of a "
                             "fresh one (the lock holder's choice)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bl_dm", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser("probe", help="read the inbox (and one thread) and send NOTHING")
    _add_common(probe)
    probe.add_argument("--handle", default=None, help="also read this thread via profile route")
    probe.add_argument("--conv-id", default=None,
                       help="open this one conversation by data-conv-id (refuses unread rows by default)")
    probe.add_argument("--allow-unread", action="store_true",
                       help="allow opening an unread conversation with --conv-id (marks it read)")
    probe.add_argument("--include-requests", action="store_true",
                       help="also read TikTok Message requests (DivRequestGroup)")
    probe.add_argument("--out", default=None,
                       help="write full probe JSON to this path (must be outside the repo, e.g. /opt/MoonieXHQ/Work/...)")
    _add_readonly_tab(probe)

    offense = sub.add_parser("offense", help="first DM to every commenter the replier matched")
    _add_common(offense)
    offense.add_argument("--from-comment-ledger", required=True, help="bl_comment_reply ledger.sqlite3")
    offense.add_argument("--intent", default=None, help="script to use when the ledger has no intent")
    offense.add_argument("--backfill-replies", action="store_true",
                         help="backfill Offense DMs ONLY (0 comment replies!) for existing kind='reply',status='sent' "
                              "keyword commenters not yet in DMLedger")
    offense.add_argument("--max-per-run", type=int, default=3,
                         help="with --backfill-replies --live: max Offense DMs to send in this run (default 3)")
    offense.add_argument("--per-hour", type=int, default=DEFAULT_OFFENSE_PER_HOUR,
                         help=f"with --backfill-replies: hourly Offense DM cap (default {DEFAULT_OFFENSE_PER_HOUR}, max 4)")
    offense.add_argument("--per-day", type=int, default=DEFAULT_OFFENSE_PER_DAY,
                         help=f"with --backfill-replies: daily Offense DM cap (default {DEFAULT_OFFENSE_PER_DAY}, max 15)")
    offense.add_argument("--min-gap-s", type=float, default=DEFAULT_OFFENSE_GAP_MIN_S,
                         help=f"with --backfill-replies: min inter-DM delay seconds (default {DEFAULT_OFFENSE_GAP_MIN_S})")
    offense.add_argument("--max-gap-s", type=float, default=DEFAULT_OFFENSE_GAP_MAX_S,
                         help=f"with --backfill-replies: max inter-DM delay seconds (default {DEFAULT_OFFENSE_GAP_MAX_S})")
    offense.add_argument("--no-model", action="store_true",
                         help="with --backfill-replies: use deterministic template pool instead of Gemini/OpenRouter")
    offense.add_argument("--cos-recipient", "--coo-recipient", dest="coo_recipient", default=None,
                         help="override COS AGY recipient for 24h circuit breaker alerts")
    offense.add_argument("--live", action="store_true", help="actually send (needs the live gate)")

    defense = sub.add_parser("defense", help="answer incoming DMs (handle, conv-id, or every unread thread)")
    _add_common(defense)
    defense.add_argument("--handle", action="append", default=[], help="repeatable")
    defense.add_argument("--conv-id", action="append", default=[],
                         help="repeatable data-conv-id (Inbox or Message requests)")
    defense.add_argument("--inbox", action="store_true",
                         help="every unread thread in the inbox (and Message requests by default)")
    defense.add_argument("--include-requests", dest="include_requests", action="store_true", default=True,
                         help="with --inbox: also inspect TikTok Message requests (default)")
    defense.add_argument("--no-requests", dest="include_requests", action="store_false",
                         help="with --inbox: inspect main inbox only, skipping Message requests")
    defense.add_argument("--allow-unread", action="store_true",
                         help="in dry-run mode: allow opening unread conversations to read full thread")
    defense.add_argument("--engine", choices=("template", "lunar"), default="template",
                         help="reply engine: 'lunar' (MoonieX LuNar Agent multi-turn) or 'template'")
    defense.add_argument("--cos-recipient", "--coo-recipient", dest="coo_recipient", default=None,
                         help="override COS AGY box / host:box for untaught-question auto-escalation "
                              "(default: env BL_DM_COS_RECIPIENT/BL_DM_COO_RECIPIENT or active lane=coo session)")
    defense.add_argument("--limit", type=int, default=10, help="max threads from --inbox")
    defense.add_argument("--gear2-seconds", type=int, default=0,
                         help="enable Gear-2 20m holdtime watcher after Gear-1 sweep (e.g. 1200; 0 disables)")
    defense.add_argument("--gear2-interval", type=float, default=25.0,
                         help="Gear-2 0-token inbox poll interval in seconds (default 25s)")
    defense.add_argument("--settle-seconds", type=float, default=None,
                         help=f"quiet typing-settle debounce in seconds for live --inbox (default {DEFAULT_DM_TYPING_SETTLE_SECONDS}s when --live --gear2-seconds > 0, else 0)")
    defense.add_argument("--max-gear2-ticks", type=int, default=None,
                         help="optional cap on Gear-2 ticks")
    defense.add_argument("--live", action="store_true", help="actually send (needs the live gate)")

    test = sub.add_parser("defense-test", help="what would we answer this text (or the live inbox), "
                                               "and why — sends nothing")
    _add_common(test)
    test.add_argument("text", nargs="?", default=None,
                      help="the incoming text to try; omit it with --inbox to read the live rows")
    test.add_argument("--engine", choices=("template", "lunar"), default="template",
                      help="reply engine: 'lunar' (MoonieX LuNar Agent multi-turn) or 'template'")
    test.add_argument("--inbox", action="store_true",
                      help="read the LIVE inbox rows (read-only, own tab) and write the template draft "
                           "reply it WOULD send; never types or sends")
    test.add_argument("--include-requests", dest="include_requests", action="store_true", default=True,
                      help="with --inbox: also read TikTok Message requests when present (default)")
    test.add_argument("--no-requests", dest="include_requests", action="store_false",
                      help="with --inbox: read main inbox only, skipping Message requests")
    test.add_argument("--conv-id", default=None,
                      help="with --inbox: open this one conversation by data-conv-id (refuses unread by default)")
    test.add_argument("--open-read", action="store_true",
                      help="with --inbox: open each already-read row by data-conv-id (refuses unread rows) "
                           "to classify from the last peer message")
    test.add_argument("--allow-unread", action="store_true",
                      help="with --inbox --conv-id: explicitly allow opening an unread conversation (marks it read)")
    test.add_argument("--out", default=None,
                      help="write full report JSON (with real names/handles/messages) ONLY to this path "
                           "outside the repo (e.g. /opt/MoonieXHQ/Work/...)")
    test.add_argument("--limit", type=int, default=3, help="max inbox rows to read with --inbox")
    _add_readonly_tab(test)

    followup = sub.add_parser("followup", help="+24h and +47h auto follow-up (max 2, DOM-rechecked)")
    _add_common(followup)
    followup.add_argument("--limit", type=int, default=20, help="max candidate conversations to inspect")
    followup.add_argument("--live", action="store_true", help="actually send (needs the live gate)")
    followup.add_argument(
        "--time-budget-sec", type=float, default=None,
        help="stop cleanly after this many seconds and carry on next run (default: "
             f"$BL_DM_TIME_BUDGET_SEC, else {DEFAULT_FOLLOWUP_TIME_BUDGET_S:.0f}; 0 = no limit)",
    )

    vbackfill = sub.add_parser(
        "video-backfill",
        help="paced Group B (intent_matched) + Group A (closing_sent) tutorial video/clip backfill",
    )
    _add_common(vbackfill)
    vbackfill.add_argument("--group", choices=("b", "a", "all"), default="all")
    vbackfill.add_argument("--handles", default="", help="optional comma-separated handles filter")
    vbackfill.add_argument("--max-per-run", type=int, default=30)
    vbackfill.add_argument("--min-gap-s", type=float, default=30.0)
    vbackfill.add_argument("--max-gap-s", type=float, default=65.0)
    vbackfill.add_argument("--live", action="store_true", help="actually send (needs the live gate)")

    report = sub.add_parser("report", help="funnel stages, first messages, needs_human list")
    _add_common(report)

    bb = sub.add_parser(
        "backfill-broker",
        help="idempotently re-check/fix pre-PR #1109 broker labels from stored messages (dry-run by default)",
    )
    _add_common(bb)
    bb.add_argument("--apply", action="store_true", help="write fixes to the ledger (default: dry-run)")

    ec = sub.add_parser(
        "export-cases",
        help="idempotently export escalation transcripts and screenshots to /var/lib/org-care-cases/ (dry-run by default)",
    )
    _add_common(ec)
    ec.add_argument("--case-root", default=None, help="override destination root (default: /var/lib/org-care-cases)")
    ec.add_argument("--apply", action="store_true", help="write case folders (default: dry-run)")

    card_reply = sub.add_parser(
        "card-reply",
        help="validate and print (or raise) a /run reply card command for a BL TikTok DM (sends nothing)",
    )
    _add_common(card_reply)
    card_reply.add_argument("--conv-id", default="", help="target conversation data-conv-id")
    card_reply.add_argument("--handle", default="", help="target TikTok handle (@ optional)")
    card_reply.add_argument("--after", default="", help="expected last message in the room before sending")
    card_reply.add_argument("--case-id", default="", help="optional case id shown in card title (no customer handle)")
    card_reply.add_argument("--folder", choices=("auto", "inbox", "requests"), default="auto")
    card_reply.add_argument("--allow-after-out", action="store_true",
                            help="allow sending even if the last message in the thread is ours")
    card_reply.add_argument("--bubble", action="append", required=True,
                            help="one single-line bubble (repeatable, 1-6 bubbles, <=300 chars each)")
    card_reply.add_argument("--raise-card", action="store_true",
                            help="raise a red Run Inbox card via tools/ask_run.py (requires --why)")
    card_reply.add_argument("--why", default="", help="one-line reason shown on the Run card")

    send_reply = sub.add_parser(
        "send-reply",
        help="send one approved TikTok DM reply (dry-run by default; --live requires --from-run-card + live gate)",
    )
    _add_common(send_reply)
    send_reply.add_argument("--conv-id", default="", help="target conversation data-conv-id")
    send_reply.add_argument("--handle", default="", help="target TikTok handle (@ optional)")
    send_reply.add_argument("--after", default="", help="expected last message in the room before sending")
    send_reply.add_argument("--case-id", default="", help="optional case id for card logging (no customer handle)")
    send_reply.add_argument("--folder", choices=("auto", "inbox", "requests"), default="auto")
    send_reply.add_argument("--allow-after-out", action="store_true",
                            help="allow sending even if the last message in the thread is ours")
    send_reply.add_argument("--bubble", action="append", required=True,
                            help="one single-line bubble (repeatable, 1-6 bubbles, <=300 chars each)")
    send_reply.add_argument("--from-run-card", action="store_true",
                            help="must be set when invoked from an approved /run reply card")
    send_reply.add_argument("--live", action="store_true", help="actually send (needs --from-run-card + live gate)")

    return parser


def main(argv: list[str] | None = None) -> int:
    spent_s = _process_age_s() if argv is None else 0.0   # the real CLI: startup counts against the budget
    t_start = time.monotonic() - spent_s
    args = build_parser().parse_args(argv)
    try:
        channel = resolve_channel(getattr(args, "channel", None))
    except UnknownChannelError as exc:
        _print({"error": str(exc)})
        return EXIT_ERROR
    args.state_dir = args.state_dir or str(channel.state_dir)
    args.config = args.config or str(channel.config_path)
    args._channel = channel
    config = load_config(args.config)
    if args.cdp_url:
        config = {**config, "cdp_url": args.cdp_url}

    def _open_ledger() -> DMLedger:
        return DMLedger(args.state_dir, ledger_filename=channel.ledger_filename)

    if args.command == "defense-test":
        if args.inbox:
            return _defense_test_inbox(args, config, channel=channel)
        if not args.text:
            _print({"error": "defense-test needs a text argument, or --inbox to read the live rows"})
            return EXIT_ERROR
        private_vars = load_private_vars(args.state_dir)
        if getattr(args, "engine", "template") == "lunar":
            dec = plan_lunar_turn_or_agno(
                [{"direction": "in", "text": args.text}],
                customer_id="cli_defense_test",
                display_name="Trader",
                private_vars=private_vars,
                channel_slug=channel.slug,
            )
            parts = (
                [p for b in dec.bubbles for p in split_message(b)]
                if dec.bubbles
                else (split_message(dec.reply_text) if dec.reply_text else [])
            )
            _print({
                "text": args.text,
                "engine": "lunar",
                "lunar_stage": dec.stage,
                "action": dec.action,
                "needs_human": dec.reason if dec.action == "needs_human" else "",
                "broker": dec.broker,
                "intent": dec.intent,
                "reply_text": dec.reply_text,
                "reply_parts": parts,
                "model_used": dec.model_used,
                "tool_calls": list(dec.tool_calls),
            })
            return EXIT_OK
        hits = rank_intents(args.text, config)
        reason = needs_human_reason(args.text, config)
        choice = choose_reply(args.text, config, private_vars) if not reason else {}
        _print({
            "text": args.text,
            "match": match_intent(args.text, config).to_dict(),
            "all_matches": [m.to_dict() for m in hits],
            "specific_intents": specific_intents(hits, config),
            "needs_human": reason,
            "broker": detect_broker(args.text, config) or "",
            "reply_kind": choice.get("kind", ""),
            "is_closing": bool(choice.get("is_closing")),
            "reply_text": choice.get("text", ""),
            "reply_parts": split_message(choice.get("text", "")) if choice else [],
        })
        return EXIT_OK

    if args.command == "report":
        with _open_ledger() as ledger:
            _print(ledger.build_report())
        return EXIT_OK

    if args.command == "backfill-broker":
        with _open_ledger() as ledger:
            _print(backfill_broker_labels(ledger, apply=bool(args.apply)))
        return EXIT_OK

    if args.command == "card-reply":
        err = check_approved_reply_args(
            conv_id=args.conv_id,
            handle=args.handle,
            bubbles=args.bubble,
        )
        if err:
            _print({"error": f"REFUSED: {err}"})
            return EXIT_ERROR
        try:
            cmd = build_send_reply_command(
                channel_slug=channel.slug,
                conv_id=args.conv_id,
                handle=args.handle,
                after=args.after,
                bubbles=args.bubble,
                folder=args.folder,
                allow_after_out=bool(args.allow_after_out),
                case_id=args.case_id,
            )
        except ValueError as exc:
            _print({"error": f"REFUSED: {exc}"})
            return EXIT_ERROR
        key = approved_reply_key(
            channel_slug=channel.slug,
            conv_id=args.conv_id,
            handle=args.handle,
            after=args.after,
            bubbles=args.bubble,
        )
        if args.raise_card:
            why_raw = str(args.why or "")
            if not why_raw.strip() or "\n" in why_raw or "\r" in why_raw:
                _print({"error": "REFUSED: --why must be a non-empty single line"})
                return EXIT_ERROR
            argv_run = build_approved_reply_ask_run_argv(
                channel_slug=channel.slug,
                conv_id=args.conv_id,
                handle=args.handle,
                after=args.after,
                bubbles=args.bubble,
                why=why_raw,
                folder=args.folder,
                allow_after_out=bool(args.allow_after_out),
                case_id=args.case_id,
            )
            cp = subprocess.run(argv_run, capture_output=True, text=True, timeout=60, check=False)
            if cp.returncode != 0:
                _print({"error": f"ask_run failed ({cp.returncode}): {(cp.stderr or cp.stdout).strip()}"})
                return EXIT_ERROR
            out_txt = (cp.stdout or "").strip()
            m_run = re.search(r"RUN-\d{8}-\d{4}-[0-9a-f]{4}", out_txt)
            _print({"key": key, "card_id": m_run.group(0) if m_run else out_txt, "command": cmd})
            return EXIT_OK
        _print({"key": key, "command": cmd})
        return EXIT_OK

    if args.command == "send-reply":
        err = check_approved_reply_args(
            conv_id=args.conv_id,
            handle=args.handle,
            bubbles=args.bubble,
        )
        if err:
            _print({"error": f"REFUSED: {err}"})
            return EXIT_ERROR
        try:
            _normalize_case_id(args.case_id)
        except ValueError as exc:
            _print({"error": f"REFUSED: {exc}"})
            return EXIT_ERROR
        if args.live:
            if not args.from_run_card:
                _print({"error": "live refused: send-reply --live runs ONLY from an approved /run reply card (--from-run-card)"})
                return EXIT_LIVE_REFUSED
            ok, refusal = check_live_gate(args.state_dir)
            if not ok:
                _print({"error": f"live refused: {refusal}"})
                return EXIT_LIVE_REFUSED
        with _open_ledger() as ledger:
            try:
                if args.live and args.from_run_card:
                    out = run_send_reply_card_serialized(args, config, channel=channel, ledger=ledger)
                else:
                    browser = _build_browser(args, config)
                    try:
                        out = run_approved_reply(
                            channel=channel,
                            state_dir=args.state_dir,
                            ledger=ledger,
                            browser=browser,
                            conv_id=args.conv_id,
                            handle=args.handle,
                            after=args.after,
                            bubbles=args.bubble,
                            folder=args.folder,
                            allow_after_out=bool(args.allow_after_out),
                            case_id=args.case_id,
                            live=bool(args.live),
                            from_run_card=bool(args.from_run_card),
                        )
                    finally:
                        browser.close()
                _print(out)
                return EXIT_OK
            except HomeLockHeld as exc:
                _print({"error": f"HomeLockHeld: {exc}"})
                return EXIT_LOCK_HELD
            except HomeLockHubError as exc:
                _print({"error": f"HubError: {exc}"})
                return EXIT_ERROR
            except LiveGateBlocked as exc:
                _print({"error": str(exc)})
                return EXIT_LIVE_REFUSED
            except (SignedOut, VerificationWall) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}"})
                return EXIT_SIGNED_OUT
            except (DmRefused, ValueError, NeverClick, PaceBlocked) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}"})
                return EXIT_ERROR

    if args.command == "export-cases":
        case_root = Path(args.case_root) if args.case_root else None
        with _open_ledger() as ledger:
            _print(
                export_escalation_cases(
                    ledger,
                    case_root=case_root,
                    channel=channel,
                    apply=bool(args.apply),
                )
            )
        return EXIT_OK

    if args.command == "probe":
        out_path: Path | None = None
        if args.out:
            try:
                out_path = validate_out_path(args.out)
            except ValueError as exc:
                _print({"error": str(exc), "typed": 0, "sent": 0})
                return EXIT_ERROR
        # A probe never sends, so it is a dry run whatever the environment says; it reports what a
        # live run would need (browser.probe carries the gate's answer).
        browser = _build_browser(args, config, dry_run=True, own_tab=not args.reuse_tab)
        try:
            out = browser.probe(
                args.handle,
                conv_id=args.conv_id,
                allow_unread=bool(args.allow_unread),
                include_requests=bool(getattr(args, "include_requests", False)),
            )
            if out_path is not None:
                _write_report_out(out_path, out)
                _print({
                    "out_path": str(out_path),
                    "frame_ready": bool(out.get("frame_ready")),
                    "frame_row_count": out.get("frame_row_count", 0),
                    "inbox_count": out.get("inbox_count", 0),
                    "unread_count": out.get("unread_count", 0),
                    "conversation_opened": bool(out.get("conversation")),
                    "typed": out.get("typed", 0),
                    "sent": out.get("sent", 0),
                    "error": str(out.get("error") or ""),
                })
            else:
                _print(out)
            # A probe that could not read anything must not exit 0, or a caller reads "no error"
            # as "the inbox is empty" (found by running it against a dead CDP port, 2026-12-17).
            error = str(out.get("error") or "")
            if not error:
                return EXIT_OK
            if "HomeLockHeld" in error:
                return EXIT_LOCK_HELD
            return EXIT_SIGNED_OUT if "SignedOut" in error else EXIT_ERROR
        except HomeLockHeld as exc:
            _print({"error": f"HomeLockHeld: {exc}", "typed": 0, "sent": 0})
            return EXIT_LOCK_HELD
        except HomeLockHubError as exc:
            _print({"error": f"HubError: {exc}", "typed": 0, "sent": 0})
            return EXIT_ERROR
        except (SignedOut, VerificationWall) as exc:
            _print({"error": f"{type(exc).__name__}: {exc}"})
            return EXIT_SIGNED_OUT
        except LiveGateBlocked as exc:
            _print({"error": str(exc)})
            return EXIT_LIVE_REFUSED
        finally:
            browser.close()

    if args.command == "offense":
        if getattr(args, "backfill_replies", False):
            with _open_ledger() as ledger:
                try:
                    if args.live:
                        ok, refusal = check_live_gate(args.state_dir)
                        if not ok:
                            _print({"error": f"live refused: {refusal}"})
                            return EXIT_LIVE_REFUSED
                    out = run_offense_backfill(
                        args.from_comment_ledger,
                        ledger=ledger,
                        config=config,
                        browser_factory=(
                            None
                            if not args.live
                            else (lambda: _build_browser(args, config, dry_run=False, own_tab=True))
                        ),
                        live=bool(args.live),
                        max_per_run=int(getattr(args, "max_per_run", 3) or 3),
                        per_hour=int(getattr(args, "per_hour", DEFAULT_OFFENSE_PER_HOUR) or DEFAULT_OFFENSE_PER_HOUR),
                        per_day=int(getattr(args, "per_day", DEFAULT_OFFENSE_PER_DAY) or DEFAULT_OFFENSE_PER_DAY),
                        min_gap_s=float(getattr(args, "min_gap_s", DEFAULT_OFFENSE_GAP_MIN_S) or DEFAULT_OFFENSE_GAP_MIN_S),
                        max_gap_s=float(getattr(args, "max_gap_s", DEFAULT_OFFENSE_GAP_MAX_S) or DEFAULT_OFFENSE_GAP_MAX_S),
                        use_llm=not bool(getattr(args, "no_model", False)),
                        coo_recipient=getattr(args, "coo_recipient", None),
                        channel=channel,
                    )
                    _print(out)
                    if args.live and out.get("stopped_reason") and not out.get("sent_count"):
                        if str(out["stopped_reason"]).startswith("circuit_breaker"):
                            return EXIT_ERROR
                        return EXIT_PACE_BLOCKED
                    return EXIT_OK
                except HomeLockHeld as exc:
                    _print({"error": f"HomeLockHeld: {exc}"})
                    return EXIT_LOCK_HELD
                except HomeLockHubError as exc:
                    _print({"error": f"HubError: {exc}"})
                    return EXIT_ERROR
                except LiveGateBlocked as exc:
                    _print({"error": str(exc)})
                    return EXIT_LIVE_REFUSED
                except (SignedOut, VerificationWall) as exc:
                    _print({"error": f"{type(exc).__name__}: {exc}"})
                    return EXIT_SIGNED_OUT
                except (FileNotFoundError, NeverClick, PaceBlocked) as exc:
                    _print({"error": f"{type(exc).__name__}: {exc}"})
                    return EXIT_ERROR

        with _open_ledger() as ledger:
            browser = _build_browser(args, config)
            try:
                if args.live:
                    # Fail before reading anything if the live gate is shut: never a half-run.
                    ok, refusal = check_live_gate(args.state_dir)
                    if not ok:
                        _print({"error": f"live refused: {refusal}"})
                        return EXIT_LIVE_REFUSED
                out = run_offense(
                    args.from_comment_ledger,
                    ledger=ledger,
                    config=config,
                    browser=None if not args.live else browser,
                    forced_intent=args.intent,
                    live=args.live,
                )
                _print(out)
                return EXIT_PACE_BLOCKED if out["stopped_reason"] and not out["planned_count"] else EXIT_OK
            except HomeLockHeld as exc:
                _print({"error": f"HomeLockHeld: {exc}"})
                return EXIT_LOCK_HELD
            except HomeLockHubError as exc:
                _print({"error": f"HubError: {exc}"})
                return EXIT_ERROR
            except LiveGateBlocked as exc:
                _print({"error": str(exc)})
                return EXIT_LIVE_REFUSED
            except (SignedOut, VerificationWall) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}"})
                return EXIT_SIGNED_OUT
            except (FileNotFoundError, NeverClick, PaceBlocked) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}"})
                return EXIT_ERROR
            finally:
                browser.close()

    if args.command == "defense":
        gear2_s = int(getattr(args, "gear2_seconds", 0) or 0)
        with (single_instance_defense_lock(args.state_dir) if gear2_s > 0 else nullcontext(True)) as lock_ok:
            if not lock_ok:
                _print({"mode": "live" if args.live else "dry_run", "skipped": "gear2_already_running",
                        "handled_count": 0, "needs_human_count": 0, "handled": []})
                return EXIT_OK
            with _open_ledger() as ledger:
                browser = _build_browser(args, config)
                out: dict[str, Any] | None = None
                try:
                    if args.live:
                        ok, refusal = check_live_gate(args.state_dir)
                        if not ok:
                            _print({"error": f"live refused: {refusal}"})
                            return EXIT_LIVE_REFUSED
                    targets = list(dict.fromkeys(_clean_handle(t) for t in args.handle if _clean_handle(t)))
                    conv_targets: list[dict[str, Any]] = []
                    seen_conv_ids: set[str] = set()
                    for raw_cid in getattr(args, "conv_id", []) or []:
                        cid = str(raw_cid or "").strip()
                        if cid and cid not in seen_conv_ids:
                            seen_conv_ids.add(cid)
                            conv_targets.append({"conv_id": cid, "folder": "auto"})
                    raw_settle = getattr(args, "settle_seconds", None)
                    eff_settle_s = (
                        float(raw_settle)
                        if raw_settle is not None
                        else (DEFAULT_DM_TYPING_SETTLE_SECONDS if (args.live and args.inbox and gear2_s > 0) else 0.0)
                    )
                    debounced_inbox_count = 0
                    if args.inbox:
                        inbox_rows = browser.read_inbox(
                            args.limit,
                            include_requests=bool(getattr(args, "include_requests", True)),
                        )
                        settled_rows, debounced_inbox_count = filter_settled_inbox_rows(
                            inbox_rows,
                            ledger,
                            settle_seconds=eff_settle_s,
                        )
                        # `read_inbox(..., include_requests=True)` leaves the browser on `requests`;
                        # handling `requests` rows first avoids an extra reload and immediately accepts new leads!
                        settled_rows.sort(key=lambda r: 0 if str(r.get("folder") or "") == "requests" else 1)
                        for item in settled_rows:
                            cid = str(item.get("conv_id") or "").strip()
                            folder = str(item.get("folder") or "inbox")
                            if cid:
                                if cid not in seen_conv_ids:
                                    seen_conv_ids.add(cid)
                                    conv_targets.append({**item, "conv_id": cid, "folder": folder})
                            else:
                                handle = _clean_handle(item.get("handle"))
                                if handle and handle not in targets:
                                    targets.append(handle)
                    open_failed_seen: set[str] = set()
                    if not targets and not conv_targets:
                        out = {
                            "mode": "live" if args.live else "dry_run",
                            "handled_count": 0,
                            "needs_human_count": 0,
                            "debounced_typing_settle_count": debounced_inbox_count,
                            "handled": [],
                            "note": (
                                f"debounced_typing_settle:{debounced_inbox_count}"
                                if debounced_inbox_count > 0
                                else (
                                    "inbox empty: nothing new"
                                    if args.inbox
                                    else "no target: pass --handle <handle>, --conv-id <id>, or --inbox"
                                )
                            ),
                        }
                    else:
                        out = run_defense(
                            targets,
                            ledger=ledger,
                            config=config,
                            browser=browser,
                            private_vars=load_private_vars(args.state_dir),
                            live=args.live,
                            conv_targets=conv_targets,
                            allow_unread=bool(getattr(args, "allow_unread", False)),
                            engine=str(getattr(args, "engine", "template") or "template"),
                            coo_recipient=getattr(args, "coo_recipient", None),
                            standby_seconds=gear2_s if gear2_s > 0 else 0,
                            channel=channel,
                            open_failed_counted_cids=(open_failed_seen := set()),
                        )
                except HomeLockHeld as exc:
                    _print({"error": f"HomeLockHeld: {exc}"})
                    return EXIT_LOCK_HELD
                except HomeLockHubError as exc:
                    _print({"error": f"HubError: {exc}"})
                    return EXIT_ERROR
                except LiveGateBlocked as exc:
                    _print({"error": str(exc)})
                    return EXIT_LIVE_REFUSED
                except (SignedOut, VerificationWall) as exc:
                    _print({"error": f"{type(exc).__name__}: {exc}"})
                    return EXIT_SIGNED_OUT
                except (NeverClick, PaceBlocked) as exc:
                    _print({"error": f"{type(exc).__name__}: {exc}"})
                    return EXIT_ERROR
                finally:
                    browser.close()

                if out is not None and not out.get("exit_nonzero") and args.live and args.inbox and gear2_s > 0:
                    g2_stats = run_two_gear_defense_loop(
                        ledger=ledger,
                        config=config,
                        browser_factory=lambda: _build_browser(args, config),
                        private_vars=load_private_vars(args.state_dir),
                        live=args.live,
                        limit=args.limit,
                        include_requests=bool(getattr(args, "include_requests", True)),
                        allow_unread=bool(getattr(args, "allow_unread", False)),
                        engine=str(getattr(args, "engine", "template") or "template"),
                        coo_recipient=getattr(args, "coo_recipient", None),
                        gear2_seconds=gear2_s,
                        gear2_interval_s=float(getattr(args, "gear2_interval", 25.0) or 25.0),
                        typing_settle_seconds=eff_settle_s,
                        max_gear2_ticks=getattr(args, "max_gear2_ticks", None),
                        channel=channel,
                        open_failed_counted_cids=open_failed_seen,
                    )
                    out = {**out, **g2_stats}
                _print(out or {})
                return EXIT_ERROR if (out or {}).get("exit_nonzero") else EXIT_OK

    if args.command == "followup":
        with _open_ledger() as ledger:
            if args.live:
                ok, refusal = check_live_gate(args.state_dir)
                if not ok:
                    _print({"error": f"live refused: {refusal}"})
                    return EXIT_LIVE_REFUSED
            ref_now = datetime.now(timezone.utc)
            cands = ledger.list_followup_candidates()
            due_now, _ = filter_due_followup_candidates(cands, ref_now)
            if not due_now:
                # Zero due follow-ups -> 0 browser opens and 0 `home:contabo:9282` lock acquisition!
                out = run_followup(
                    ledger=ledger,
                    config=config,
                    browser=None,
                    private_vars=load_private_vars(args.state_dir),
                    live=args.live,
                    now=ref_now,
                    limit=args.limit,
                )
                _print(out)
                return EXIT_OK
            budget_s = args.time_budget_sec
            if budget_s is None:
                budget_s = float(os.environ.get("BL_DM_TIME_BUDGET_SEC", "").strip() or DEFAULT_FOLLOWUP_TIME_BUDGET_S)
            time_left: Callable[[], float] | None = None
            progress: dict[str, Any] = {"live": args.live, "checked": []}
            disarm: Callable[[], None] = lambda: None
            browser: BlDmBrowser | None = None
            if budget_s > 0:
                time_left = lambda: budget_s - (time.monotonic() - t_start)
                # Arm before _build_browser and disarm after browser.close() so neither can hang past proc_timeout.
                disarm = _start_followup_hard_stop(time_left() + FOLLOWUP_HARD_GRACE_S, progress, None)
            try:
                browser = _build_browser(args, config)
                progress["browser"] = browser
                out = run_followup(
                    ledger=ledger,
                    config=config,
                    browser=browser,
                    private_vars=load_private_vars(args.state_dir),
                    live=args.live,
                    now=ref_now,
                    limit=args.limit,
                    time_left=time_left,
                    progress=progress,
                )
                _print(out)
                reason = out["stopped_reason"]
                looked = [c for c in out["checked"]
                          if not str(c.get("reason") or "").startswith(("not_due", "page_error"))]
                if reason == "page_error" and not looked:
                    return EXIT_ERROR                         # nothing could be read: a real failure
                if reason in ("page_error", "time_budget") or reason.startswith("wall_clock"):
                    return EXIT_OK                            # a clean stop: the next run carries on
                return EXIT_PACE_BLOCKED if reason and not out["followed_up_count"] else EXIT_OK
            except HomeLockHeld as exc:
                _print({"error": f"HomeLockHeld: {exc}"})
                return EXIT_LOCK_HELD
            except HomeLockHubError as exc:
                _print({"error": f"HubError: {exc}"})
                return EXIT_ERROR
            except LiveGateBlocked as exc:
                _print({"error": str(exc)})
                return EXIT_LIVE_REFUSED
            except (SignedOut, VerificationWall) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}"})
                return EXIT_SIGNED_OUT
            except (NeverClick, PaceBlocked) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}"})
                return EXIT_ERROR
            except Exception as exc:
                if not _is_page_error(exc):
                    raise
                first = (str(exc).strip().splitlines() or [""])[0]
                _print({"error": f"page_error: {type(exc).__name__}: {first[:200]}"})
                return EXIT_ERROR
            finally:
                if browser is not None:
                    browser.close()
                disarm()

    if args.command == "video-backfill":
        with _open_ledger() as ledger:
            if args.live:
                ok, refusal = check_live_gate(args.state_dir)
                if not ok:
                    _print({"error": f"live refused: {refusal}"})
                    return EXIT_LIVE_REFUSED
            browser = _build_browser(args, config)
            try:
                filter_handles = [
                    _clean_handle(h)
                    for h in str(getattr(args, "handles", "") or "").split(",")
                    if _clean_handle(h)
                ]
                out = run_video_share_backfill(
                    ledger=ledger,
                    config=config,
                    browser=browser,
                    private_vars=load_private_vars(args.state_dir),
                    live=bool(args.live),
                    group=str(getattr(args, "group", "all") or "all"),
                    handles_filter=filter_handles or None,
                    max_per_run=int(getattr(args, "max_per_run", 30) or 30),
                    min_gap_s=float(getattr(args, "min_gap_s", 30.0) or 30.0),
                    max_gap_s=float(getattr(args, "max_gap_s", 65.0) or 65.0),
                    channel=channel,
                )
                _print(out)
                return EXIT_OK
            finally:
                browser.close()

    return EXIT_ERROR


def _print(payload: dict[str, Any]) -> None:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, default=str)
    sys.stdout.write("\n")
    sys.stdout.flush()


# Legacy aliases kept until Phase C completes (O-20261227-0235-6bba).
resolve_coo_recipient = resolve_cos_recipient
format_coo_escalation_alert = format_cos_escalation_alert
deliver_coo_escalation_alert = deliver_cos_escalation_alert


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
