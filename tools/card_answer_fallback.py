"""Best-effort routing for CEO answers whose requester could not be woken."""
from __future__ import annotations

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


def deliver(box: str, letters: list[dict]) -> list[dict]:
    """Keep originals unread; forward full answers and report each route's result.

    Console letters may omit requester metadata, in which case read the card
    from the hub. Forwarded letters use a distinct sender to prevent recursion.
    Failure of one route must not prevent the other from receiving the answer.
    """
    from tools import mail_wake

    results = []
    for letter in letters:
        if letter.get("from", {}).get("role") != "run-inbox":
            continue
        match = re.search(r"\bQ(?:G)?-\d{8}-\d{4}-[0-9a-f]{4}\b",
                          str(letter.get("card_id") or letter.get("id") or ""))
        if not match:
            match = re.search(r"\bQ(?:G)?-\d{8}-\d{4}-[0-9a-f]{4}\b",
                              str(letter.get("body") or ""))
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
        message = (f"CEO card answer for unreachable requester {box}: {card_id}\n"
                   + json.dumps({"letter": letter, "card": rec}, ensure_ascii=False))
        if lane in c_level_roles():
            try:
                sid = agent_transport._active_session_id(lane)
                target = f"{lane}-{sid}" if sid else None
                if target and target != box:
                    mailbox.send(lane, sid, message, "card-fallback", "hub")
                    results.append({"card_id": card_id, "route": "lane",
                                    **mail_wake.wake(target)})
            except Exception as exc:
                results.append({"card_id": card_id, "route": "lane", "error": str(exc)})
        try:
            conv_id = (requester.get("agy_conversation_id") or rec.get("agy_conversation_id")
                       or requester.get("conversation_id") or rec.get("conversation_id"))
            target = conv_id
            if not target:
                rooms = send_to_agy.list_conversations(hosts=("mac",))
                target = next((room["box"] for room in rooms.get("conversations", [])
                               if room.get("box") == box), None)
            if target:
                host = requester.get("host") if conv_id else "mac"
                if host not in {"mac", "winbox", "contabo"}:
                    host = "mac"
                result = send_to_agy.send(target, message, from_box="run-inbox-hub", host=host)
                results.append({"card_id": card_id, "route": "agy", "result": result})
        except Exception as exc:
            results.append({"card_id": card_id, "route": "agy", "error": str(exc)})
    return results
