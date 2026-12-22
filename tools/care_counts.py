#!/usr/bin/env python3
"""LINE care counts for the COO: numbers only, no names, no ids, no chat text (CEO order 2026-12-23).

The care databases are root-only because they hold customer chats. This job reads them read-only and writes
one JSON file that the group `sompong` may read. Run by deploy/systemd/care-counts.timer.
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
        "open_handoffs": sorted(handoffs, key=lambda h: h["opened"] or ""),
    }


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
    failed = [k for k, v in data["accounts"].items() if "error" in v]
    print(f"wrote {a.out}" + (f"; unreadable: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
