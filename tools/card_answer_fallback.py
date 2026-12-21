"""Best-effort routing for CEO card results whose local requester could not be woken."""
from __future__ import annotations

import contextlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lib import mailbox
from lib.roles import c_level_roles
from tools import agent_transport, ask_run, send_to_agy

DONE_DIR = Path(__file__).resolve().parent.parent / "state" / "card-fallback"
# An answer older than this is history, not news: forwarding it makes a live room
# redo month-old work (4 Dec: four 9 Nov MYPASAKON answers replayed into the Mac room).
MAX_AGE = timedelta(hours=48)

_CARD_ID_RE = re.compile(
    r"\b(?:Q(?:G)?-\d{8}-\d{4}-[0-9a-f]{4}|RUN-[A-Za-z0-9][A-Za-z0-9-]{3,63})\b"
)
_BOX_HEX8_RE = re.compile(r"(?:^|-)(?:agy-)?([0-9a-f]{8})$")


def _stale(letter: dict, now: datetime | None = None) -> bool:
    """True when the letter's sent_at is older than MAX_AGE. No or bad timestamp = fresh."""
    raw = str(letter.get("sent_at") or "")
    try:
        sent = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - sent > MAX_AGE


def _done(box: str) -> set[str]:
    try:
        return set(json.loads((DONE_DIR / f"{box}.json").read_text()))
    except (OSError, ValueError):
        return set()


def _mark(box: str, card_id: str) -> None:
    """Forward each card answer once; repeated failed wakes must not resend it."""
    try:
        DONE_DIR.mkdir(parents=True, exist_ok=True)
        ids = sorted(_done(box) | {card_id})
        (DONE_DIR / f"{box}.json").write_text(json.dumps(ids))
    except OSError:
        pass


def _lane(rec: dict) -> str | None:
    requester = rec.get("requester") or {}
    return next((value for value in (requester.get("lane"), rec.get("lane"),
                                     requester.get("role"), rec.get("role"))
                 if value in c_level_roles()), None)


def _resolve_agy_target(box: str, requester: dict, rec: dict) -> tuple[str | None, str]:
    """Resolve `(target_box_or_uuid, host)` for an AGY room across `mac`/`contabo`/`winbox`."""
    conv_id = (
        requester.get("agy_conversation_id")
        or rec.get("agy_conversation_id")
        or requester.get("conversation_id")
        or rec.get("conversation_id")
    )
    if conv_id:
        host = str(requester.get("host") or rec.get("host") or "mac").lower()
        if host not in {"mac", "winbox", "contabo"}:
            host = "mac"
        return str(conv_id), host

    rooms = send_to_agy.list_conversations(hosts=("mac",)).get("conversations", [])
    for room in rooms:
        if room.get("box") == box:
            rhost = str(room.get("host") or "mac").lower()
            return str(room["box"]), (rhost if rhost in {"mac", "winbox", "contabo"} else "mac")

    # Match `<role>-agy-<8hex>` or `project_head-<8hex>` against live unparked Mac AGY UUID prefix
    m = _BOX_HEX8_RE.search(box or "")
    if m:
        hex8 = m.group(1).lower()
        for room in rooms:
            if room.get("parked"):
                continue
            cid = str(room.get("conversation_id") or room.get("uuid") or "").lower()
            if cid.startswith(hex8):
                rhost = str(room.get("host") or "mac").lower()
                return str(room.get("box") or cid), (rhost if rhost in {"mac", "winbox", "contabo"} else "mac")

    return None, "mac"


def _answer_summary(card_id: str, letter: dict, rec: dict, *, max_note: int = 200) -> str:
    """Compact single-line summary of a Q- or RUN- card outcome (never raw JSON)."""
    ans = rec.get("answer") if isinstance(rec.get("answer"), dict) else (
        letter.get("answer") if isinstance(letter.get("answer"), dict) else {}
    )
    if ans:
        label = " ".join(str(ans.get("label") or "").split())
        choice = ans.get("choice")
        note = " ".join(str(ans.get("text") or "").split())
        if note and len(note) > max_note:
            note = note[: max_note - 1] + "…"
        head = f"choice={choice} ({label})" if (choice is not None and label) else (
            label or (f"choice={choice}" if choice is not None else "comment")
        )
        return f"{head} — {note}" if note else head

    status = " ".join(str(rec.get("status") or letter.get("status") or "completed").split())
    exit_code = rec.get("exit_code") if "exit_code" in rec else letter.get("exit_code")
    if exit_code is not None:
        return f"{status} (exit={exit_code})"
    body_line = " ".join(str(letter.get("body") or "").split())
    if body_line:
        return body_line[:max_note]
    return status


def _format_agy_message(card_id: str, box: str, letter: dict, rec: dict) -> str:
    """Full human-readable card result delivered directly to the target AGY room."""
    ans = rec.get("answer") if isinstance(rec.get("answer"), dict) else (
        letter.get("answer") if isinstance(letter.get("answer"), dict) else {}
    )
    lines = [f"[RUN-INBOX CARD RESULT] {card_id} (requester `{box}`)"]
    status = str(rec.get("status") or letter.get("status") or "").strip()
    if status:
        lines.append(f"Status: {status}")
    if ans:
        if ans.get("choice") is not None or ans.get("label"):
            lines.append(f"Choice: {ans.get('choice')} — {ans.get('label') or ''}".rstrip(" —"))
        if ans.get("text"):
            lines.append(f"CEO Notes: {ans['text']}")
    else:
        if "exit_code" in rec or "exit_code" in letter:
            ec = rec.get("exit_code") if "exit_code" in rec else letter.get("exit_code")
            lines.append(f"Exit code: {ec}")
        cmd_comment = rec.get("comment") or letter.get("comment")
        if isinstance(cmd_comment, str) and cmd_comment.strip():
            lines.append(f"CEO Notes: {cmd_comment.strip()}")
        out = str(rec.get("stdout") or letter.get("stdout") or letter.get("body") or "").strip()
        if out:
            lines.append(f"Output:\n{out[:2000]}")
    img_source = rec if ask_run.extract_comment_image_items(rec) else letter
    img_paths = ask_run.ensure_record_comment_images(img_source, best_effort=True)
    if img_paths:
        lines.append(ask_run.format_attached_images_line(img_paths))
    return "\n".join(lines)


def _format_lane_one_liner(card_id: str, box: str, letter: dict, rec: dict, room_status: str) -> str:
    """Single-line C-level fallback summary: card id + answer label + room delivery status."""
    summary = _answer_summary(card_id, letter, rec, max_note=200)
    line = f"[CARD-FALLBACK] {card_id} (requester {box}) | answer: {summary} | room_delivered: {room_status}"
    return " ".join(line.splitlines())


def deliver(box: str, letters: list[dict]) -> list[dict]:
    """Route card results directly to remote AGY rooms first; escalate a 1-line summary to C-level only if unreachable."""
    from tools import mail_wake

    results = []
    for letter in letters:
        if letter.get("from", {}).get("role") != "run-inbox":
            continue
        match = _CARD_ID_RE.search(str(letter.get("card_id") or letter.get("id") or ""))
        if not match:
            match = _CARD_ID_RE.search(str(letter.get("body") or ""))
        if not match:
            continue
        card_id = match.group()
        if card_id in _done(box):
            continue
        _mark(box, card_id)
        if _stale(letter):
            continue
        rec = letter
        requester = rec.get("requester") or {}
        if not _lane(rec):
            try:
                rec = ask_run._unwrap(ask_run._call("GET", ask_run._record_path(card_id)))
                requester = rec.get("requester") or {}
            except Exception as exc:
                results.append({"card_id": card_id, "route": "metadata", "error": str(exc)})
        lane = _lane(rec)

        # 1. Primary cross-host path: deliver straight to the AGY room first (`agentapi` <0.2s).
        agy_woke = False
        room_status = "no (no matching AGY room)"
        try:
            target, host = _resolve_agy_target(box, requester, rec)
            if target:
                agy_msg = _format_agy_message(card_id, box, letter, rec)
                agy_res = send_to_agy.send(target, agy_msg, from_box="run-inbox-hub", host=host)
                results.append({"card_id": card_id, "route": "agy", "result": agy_res})
                if isinstance(agy_res, dict):
                    agy_woke = agy_res.get("woke") is True or (
                        agy_res.get("ok") is True and "woke" not in agy_res
                    )
                    via = agy_res.get("method") or agy_res.get("status") or "ok"
                    if agy_woke:
                        room_status = f"yes ({target} on {host}, woke=True · {via})"
                        if agy_res.get("woke") is True:
                            r_part, sep, s_part = box.partition("-")
                            if sep and r_part and s_part:
                                with contextlib.suppress(Exception):
                                    mailbox.drain(r_part, s_part)
                    else:
                        why = agy_res.get("error") or agy_res.get("status") or "room_idle"
                        room_status = f"queued_unconfirmed ({target} on {host}: {why})"
        except Exception as exc:
            room_status = f"no (error: {type(exc).__name__})"
            results.append({"card_id": card_id, "route": "agy", "error": str(exc)})

        # 2. Escalate to C-level Claude ONLY when the AGY room could not be woken directly.
        if not agy_woke and lane in c_level_roles():
            try:
                sid = agent_transport._active_session_id(lane)
                target_lane = f"{lane}-{sid}" if sid else None
                if target_lane and target_lane != box:
                    one_line = _format_lane_one_liner(card_id, box, letter, rec, room_status)
                    mailbox.send(lane, sid, one_line, "card-fallback", "hub")
                    results.append({"card_id": card_id, "route": "lane",
                                    **mail_wake.wake(target_lane)})
            except Exception as exc:
                results.append({"card_id": card_id, "route": "lane", "error": str(exc)})
    return results
