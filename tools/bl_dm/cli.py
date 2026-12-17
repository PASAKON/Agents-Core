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
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any

from tools.bl_dm.browser import (
    DEFAULT_CDP,
    EXIT_ERROR,
    EXIT_LIVE_REFUSED,
    EXIT_LOCK_HELD,
    EXIT_OK,
    EXIT_SIGNED_OUT,
    BlDmBrowser,
    DmRefused,
    LiveGateBlocked,
    NeverClick,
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
from tools.home_lock import HomeLockHeld, HubError as HomeLockHubError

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


def needs_human_reason(text: str, config: dict[str, Any], *, has_media: bool = False) -> str:
    """Why a conversation must go to a person instead of the bot answering. '' = the bot may answer.

    CEO 2026-12-17: an image/sticker/video is never guessed at; a long text is matched on the whole
    text; no intent, or two intents at once, is a person's call.
    """
    if has_media:
        return "image"
    body = (text or "").strip()
    if not body:
        return "no_text"
    hits = rank_intents(body, config)
    specific = specific_intents(hits, config)
    if len(specific) > 1:
        return "intent_conflict:" + ",".join(specific)
    if not specific and not hits:
        return "no_intent"
    return ""


def choose_reply(text: str, config: dict[str, Any], private_vars: dict[str, str]) -> dict[str, Any]:
    """What the bot would answer, and why. Closing script when the broker is known (CEO: close it)."""
    match = match_intent(text, config)
    broker = detect_broker(text, config) or ""
    intents_cfg = config.get("intents") or {}
    closing = (config.get("closing_scripts") or {}).get(broker) if broker else None
    if closing:
        steps = closing.get("steps") or []
        body = render_script("\n\n".join(str(s) for s in steps), private_vars)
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
        source_comment_id=entry.get("source_comment_id") or None,
        intent=entry.get("intent") or None,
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


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 4. DEFENSE — answer a thread the user opened, or escalate it
# ═══════════════════════════════════════════════════════════════════════════════════════════════
def _inbound_external_id(handle: str, text: str) -> str:
    """A stable id for an incoming message, so re-reading a thread does not duplicate it."""
    digest = hashlib.sha256(f"{handle.casefold()}\x00{text}".encode("utf-8")).hexdigest()[:20]
    return f"in:{digest}"


def run_defense(
    targets: list[str],
    *,
    ledger: DMLedger,
    config: dict[str, Any],
    browser: BlDmBrowser,
    private_vars: dict[str, str],
    live: bool = False,
) -> dict[str, Any]:
    """Read each thread, then answer it, escalate it, or leave it — never a guess."""
    handled: list[dict[str, Any]] = []
    for handle in targets:
        state = browser.read_thread(handle)
        base = {"user_handle": handle, "exists": state.exists}
        if state.exists is None:
            ledger.upsert_conversation(handle, stage="commented")
            ledger.mark_needs_human(handle, f"thread_unreadable:{state.detail}")
            handled.append({**base, "action": "needs_human", "reason": f"thread_unreadable:{state.detail}"})
            continue
        if not state.exists:
            handled.append({**base, "action": "none", "reason": "no_thread"})
            continue

        incoming = state.incoming_text
        if incoming:
            conv = ledger.upsert_conversation(handle, stage="replied")
            external = _inbound_external_id(handle, incoming)
            if not ledger.has_external_id(external):
                ledger.record_message(
                    conversation_id=conv["id"], user_handle=handle, direction="in", mode="defense",
                    intent=None, text=incoming, status="received", external_id=external,
                )

        reason = needs_human_reason(incoming, config, has_media=state.has_media)
        if reason:
            ledger.upsert_conversation(handle, stage="replied" if incoming else "commented")
            ledger.mark_needs_human(handle, reason)
            handled.append({**base, "action": "needs_human", "reason": reason,
                            "incoming_text": incoming})
            continue

        choice = choose_reply(incoming, config, private_vars)
        parts = split_message(choice["text"])
        if not parts:
            ledger.mark_needs_human(handle, "no_reply_text")
            handled.append({**base, "action": "needs_human", "reason": "no_reply_text"})
            continue

        entry = {
            "user_handle": handle,
            "intent": choice["intent"],
            "first_message_text": "\n".join(parts),
            "parts": parts,
            "reply_kind": choice["kind"],
            "broker": choice["broker"],
        }
        if not live or browser.dry_run:
            _record_plan(ledger, entry, mode="defense", first_message=False)
            handled.append({**base, "action": "would_reply", "reason": "", **entry})
            continue
        try:
            result = browser.send_dm(handle, parts)
        except (LiveGateBlocked, SignedOut, VerificationWall, NeverClick):
            raise
        except DmRefused as exc:
            ledger.mark_needs_human(handle, f"dm_refused:{exc.kind}")
            handled.append({**base, "action": "needs_human", "reason": f"refused:{exc.kind}"})
            continue
        entry["sent_at"] = utc_now_iso()
        _record_plan(ledger, entry, mode="defense", first_message=False, status=result["status"])
        ledger.advance_stage(handle, "closing_sent" if choice["is_closing"] else "intent_matched")
        handled.append({**base, "action": "replied", **entry})

    return {
        "generated_at": utc_now_iso(),
        "mode": "live" if live else "dry_run",
        "dry_run": not live,
        "handled_count": len(handled),
        "needs_human_count": sum(1 for h in handled if h["action"] == "needs_human"),
        "handled": handled,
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


def _build_browser(args: argparse.Namespace, config: dict[str, Any], *, dry_run: bool | None = None,
                   own_tab: bool = False) -> BlDmBrowser:
    return BlDmBrowser(
        cdp_url=args.cdp_url or DEFAULT_CDP,
        state_dir=args.state_dir,
        dry_run=(not args.live) if dry_run is None else dry_run,
        config=config,
        own_tab=own_tab,
        lock_owner=getattr(args, "lock_owner", None) or None,
        lock_purpose=f"bl_dm:{getattr(args, 'command', 'run')}",
        lock_wait_s=float(getattr(args, "lock_wait", 0.0) or 0.0),
    )


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR),
                        help=f"runtime state + sqlite ledger (default {DEFAULT_STATE_DIR})")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="path to bl-dm.yaml")
    parser.add_argument("--cdp-url", default=None, help="Browser Home CDP endpoint")
    parser.add_argument("--lock-wait", type=float, default=0.0,
                        help="seconds to wait for the home:contabo:9282 lock (default 0)")
    parser.add_argument("--lock-owner", default=None,
                        help="override owner id passed to tools/home_lock.py")


def _classify_for_draft(
    text: str,
    config: dict[str, Any],
    *,
    has_media: bool = False,
    media_kind: str = "",
) -> dict[str, Any]:
    """Classify one peer message and compute the template draft reply it WOULD send (no model, no secrets)."""
    if has_media:
        reason = media_kind or "image"
        return {
            "match": {},
            "broker": "",
            "needs_human": reason,
            "reply_kind": "",
            "draft_reply": "",
            "reply_text": "",
            "reply_parts": [],
        }
    reason = needs_human_reason(text, config, has_media=False)
    choice = {} if reason else choose_reply(text, config, {})
    draft = str(choice.get("text") or "")
    return {
        "match": match_intent(text, config).to_dict() if text else {},
        "broker": detect_broker(text, config) or "" if text else "",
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
) -> dict[str, Any]:
    """Build one report row from an opened conversation, classifying from the last peer message."""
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
    elif last_peer.has_image or last_peer.kind != "text":
        classified = _classify_for_draft(
            "",
            config,
            has_media=True,
            media_kind="image" if last_peer.has_image else last_peer.kind,
        )
        last_peer_text = last_peer.text
    else:
        # Use the newest contiguous peer text run when the peer sent the last message,
        # otherwise classify the last peer message itself.
        peer_text = state.incoming_text or last_peer.text
        classified = _classify_for_draft(peer_text, config, has_media=False)
        last_peer_text = peer_text

    return {
        "index": index,
        "conv_id": state.conv_id,
        "display_name": state.display_name,
        "peer_handle": state.handle,
        "unread": bool(unread),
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


def _defense_test_inbox(args: argparse.Namespace, config: dict[str, Any]) -> int:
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

        if conv_id:
            try:
                state = browser.read_conversation(conv_id, allow_unread=allow_unread)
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

            row_entry = _row_report_from_thread(state, config, index=0, unread=False)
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
            rows = browser.read_inbox(args.limit)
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
                if open_read and row_conv_id:
                    if is_unread:
                        classified = _classify_for_draft(preview, config, has_media=False)
                        items.append({
                            "index": row.get("index"),
                            "conv_id": row_conv_id,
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
                        state = browser.read_conversation(row_conv_id, allow_unread=False)
                        opened_count += 1
                        items.append(_row_report_from_thread(
                            state, config, index=int(row.get("index") or 0), unread=False,
                        ))
                        continue
                    except (SignedOut, VerificationWall, NeverClick):
                        raise
                    except DmRefused as exc:
                        classified = _classify_for_draft(preview, config, has_media=False)
                        items.append({
                            "index": row.get("index"),
                            "conv_id": row_conv_id,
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
    probe.add_argument("--out", default=None,
                       help="write full probe JSON to this path (must be outside the repo, e.g. /opt/MoonieXHQ/Work/...)")
    _add_readonly_tab(probe)

    offense = sub.add_parser("offense", help="first DM to every commenter the replier matched")
    _add_common(offense)
    offense.add_argument("--from-comment-ledger", required=True, help="bl_comment_reply ledger.sqlite3")
    offense.add_argument("--intent", default=None, help="script to use when the ledger has no intent")
    offense.add_argument("--live", action="store_true", help="actually send (needs the live gate)")

    defense = sub.add_parser("defense", help="answer incoming DMs (one handle, or every unread thread)")
    _add_common(defense)
    defense.add_argument("--handle", action="append", default=[], help="repeatable")
    defense.add_argument("--inbox", action="store_true", help="every unread thread in the inbox")
    defense.add_argument("--limit", type=int, default=10, help="max threads from --inbox")
    defense.add_argument("--live", action="store_true", help="actually send (needs the live gate)")

    test = sub.add_parser("defense-test", help="what would we answer this text (or the live inbox), "
                                               "and why — sends nothing")
    _add_common(test)
    test.add_argument("text", nargs="?", default=None,
                      help="the incoming text to try; omit it with --inbox to read the live rows")
    test.add_argument("--inbox", action="store_true",
                      help="read the LIVE inbox rows (read-only, own tab) and write the template draft "
                           "reply it WOULD send; never types or sends")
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

    report = sub.add_parser("report", help="funnel stages, first messages, needs_human list")
    _add_common(report)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config(args.config)
    if args.cdp_url:
        config = {**config, "cdp_url": args.cdp_url}

    if args.command == "defense-test":
        if args.inbox:
            return _defense_test_inbox(args, config)
        if not args.text:
            _print({"error": "defense-test needs a text argument, or --inbox to read the live rows"})
            return EXIT_ERROR
        private_vars = load_private_vars(args.state_dir)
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
        with DMLedger(args.state_dir) as ledger:
            _print(ledger.build_report())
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
        with DMLedger(args.state_dir) as ledger:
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
        with DMLedger(args.state_dir) as ledger:
            browser = _build_browser(args, config)
            try:
                if args.live:
                    ok, refusal = check_live_gate(args.state_dir)
                    if not ok:
                        _print({"error": f"live refused: {refusal}"})
                        return EXIT_LIVE_REFUSED
                targets = list(args.handle)
                if args.inbox:
                    for item in browser.read_inbox(args.limit):
                        handle = item.get("handle") or ""
                        if handle and item.get("unread"):
                            targets.append(handle)
                targets = list(dict.fromkeys(t for t in targets if t))
                if not targets:
                    _print({"mode": "live" if args.live else "dry_run", "handled_count": 0,
                            "needs_human_count": 0, "handled": [],
                            "note": "no target: pass --handle <handle> or --inbox"})
                    return EXIT_OK
                out = run_defense(
                    targets,
                    ledger=ledger,
                    config=config,
                    browser=browser,
                    private_vars=load_private_vars(args.state_dir),
                    live=args.live,
                )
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
            except (NeverClick, PaceBlocked) as exc:
                _print({"error": f"{type(exc).__name__}: {exc}"})
                return EXIT_ERROR
            finally:
                browser.close()

    return EXIT_ERROR


def _print(payload: dict[str, Any]) -> None:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, default=str)
    sys.stdout.write("\n")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
