#!/usr/bin/env python3
"""Two read-only LINE reports for the COO (CEO order 2026-12-23). Run by deploy/systemd/care-counts.timer.

The care databases are root-only because they hold customer chats. This job reads them and writes two JSON files
that the group `sompong` may read:
- line-counts.json: numbers only, no names, no ids, no chat text;
- open-handoffs.json: the cases waiting for a person, with the customer's display name and the handoff reason.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TH = timezone(timedelta(hours=7))
STATE = Path("/opt/MoonieXHQ/Work/MoonieXCare/state")
OUT = Path("/opt/MoonieXHQ/Work/MoonieXCare/coo-report/line-counts.json")
ACCOUNTS = {"mooniex": "care_runtime.db", "black_liquidity": "care_bl_runtime.db"}
HANDOFFS = "open-handoffs.json"
_LINE_ID_RE = re.compile(r"\bU[0-9a-f]{8,32}\b")
_CODE_RE = re.compile(r"[a-z][a-z0-9_]{2,59}")


def when(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(TH)


def error_code(text: str) -> str:
    """Only our own code word: whatever follows it can quote a customer."""
    head = str(text).split(":", 1)[0].strip()
    return head if _CODE_RE.fullmatch(head) else "other"


def account_counts(db: Path, *, now: datetime, days: int) -> dict[str, Any]:
    since = (now.astimezone(TH) - timedelta(days=days - 1)).date()
    by_day: dict[str, Counter] = {}
    customers: dict[str, set] = {"sent_to": set(), "wrote_in": set()}
    errors: Counter = Counter()
    last: dict[str, datetime] = {}

    def add(t: datetime | None, key: str) -> bool:
        if t is None or t.date() < since:
            return False
        by_day.setdefault(t.date().isoformat(), Counter())[key] += 1
        return True

    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)) as conn:
        for state, created, sent, who, err in conn.execute(
                "SELECT state, created_at, sent_at, recipient_id, last_error FROM care_outbox"):
            t = when(sent or created)
            if state == "sent" and t:
                last["sent"] = max(t, last.get("sent", t))
            if add(t, f"replies_{error_code(state)}"):
                if state == "sent":
                    customers["sent_to"].add(who)
                elif err:
                    errors[error_code(err)] += 1
        for received, who in conn.execute("SELECT received_at, customer_id FROM care_queue"):
            t = when(received)
            if t:
                last["received"] = max(t, last.get("received", t))
            if add(t, "messages_received"):
                customers["wrote_in"].add(who)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        followups = None
        if "care_followups" in tables:
            n, total, newest = conn.execute(
                "SELECT count(*), coalesce(sum(followup_count), 0), max(last_followup_at) FROM care_followups"
            ).fetchone()
            t = when(newest) if newest else None
            followups = {"customers_tracked": n, "sent_total": total,
                         "last_sent": t.isoformat(timespec="minutes") if t else None}
        follow_events = None
        if "care_follow_event_counts" in tables:
            u_total = 0
            f_total = 0
            since_iso = since.isoformat()
            for ev_date, ev_type, cnt in conn.execute(
                "SELECT event_date_th, event_type, count(*) FROM care_follow_event_counts "
                "WHERE event_date_th >= ? GROUP BY event_date_th, event_type",
                (since_iso,),
            ):
                if ev_type == "unfollow":
                    by_day.setdefault(str(ev_date), Counter())["unfollows"] += int(cnt)
                    u_total += int(cnt)
                elif ev_type == "follow":
                    by_day.setdefault(str(ev_date), Counter())["follows"] += int(cnt)
                    f_total += int(cnt)
            follow_events = {"unfollows": u_total, "follows": f_total}
        handoffs = []
        for (round_id,) in conn.execute("SELECT round_id FROM care_escalations WHERE state='pending'"):
            t = when(round_id)                       # a round's id is the time it started
            handoffs.append({"opened": t.isoformat(timespec="minutes") if t else None,
                             "age_hours": round((now - t).total_seconds() / 3600, 1) if t else None})
    return {
        "days": {d: dict(sorted(c.items())) for d, c in sorted(by_day.items())},
        "customers": {k: len(v) for k, v in customers.items()},
        "errors": dict(errors.most_common()),
        "last_reply_sent": last["sent"].isoformat(timespec="minutes") if "sent" in last else None,
        "last_message_received": last["received"].isoformat(timespec="minutes") if "received" in last else None,
        "followups": followups,
        "follow_events": follow_events,
        "open_handoffs": sorted(handoffs, key=lambda h: h["opened"] or ""),
    }


def open_handoffs(db: Path, channel: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)) as conn:
        names = dict(conn.execute("SELECT customer_id, display_name FROM care_queue "
                                  "WHERE display_name <> '' ORDER BY received_at"))
        rows = conn.execute("SELECT round_id, customer_id, reason FROM care_escalations "
                            "WHERE state='pending' ORDER BY round_id").fetchall()
    return [{"case_id": f"{channel}/{round_id}", "channel": channel, "opened": str(round_id)[:16],
             "customer": names.get(who, "unknown"),
             "reason": _LINE_ID_RE.sub("[line-id]", str(reason or ""))[:1000]} for round_id, who, reason in rows]


def build(state: Path, *, now: datetime, days: int) -> dict[str, Any]:
    out: dict[str, Any] = {"generated": now.astimezone(TH).isoformat(timespec="seconds"), "days_covered": days,
                           "note": "replies_sent = what the sender recorded, not re-checked in LINE", "accounts": {}}
    for slug, name in ACCOUNTS.items():
        try:
            out["accounts"][slug] = account_counts(state / name, now=now, days=days)
        except sqlite3.Error as exc:
            out["accounts"][slug] = {"error": type(exc).__name__}
    return out


def write_private(path: Path, text: str, group: str) -> None:
    path.parent.mkdir(mode=0o750, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    if group:
        shutil.chown(path.parent, group=group)
        shutil.chown(tmp, group=group)
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state-dir", type=Path, default=STATE)
    p.add_argument("--out", type=Path, default=OUT)
    p.add_argument("--group", default="sompong", help="group that may read the file; '' leaves it alone")
    p.add_argument("--days", type=int, default=7)
    a = p.parse_args(argv)
    data = build(a.state_dir, now=datetime.now(timezone.utc), days=max(1, a.days))
    write_private(a.out, json.dumps(data, ensure_ascii=False, indent=1) + "\n", a.group)
    cases: list[dict[str, Any]] = []
    for slug, name in ACCOUNTS.items():
        if "error" not in data["accounts"][slug]:
            cases += open_handoffs(a.state_dir / name, slug)
    write_private(a.out.with_name(HANDOFFS),
                  json.dumps({"generated": data["generated"], "cases": cases}, ensure_ascii=False, indent=1) + "\n",
                  a.group)
    failed = [k for k, v in data["accounts"].items() if "error" in v]
    print(f"wrote {a.out}" + (f"; unreadable: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
