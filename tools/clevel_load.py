#!/usr/bin/env python3
"""One line when a C-level has more waiting work than one session should hold.

    bash scripts/hub/org-python.sh -m tools.clevel_load --role cto --session c93d9ff5 [--json]

CEO, 24 Dec 2026 (Q-20261223-2227-709b): a C-level opens Project Heads by topic and keeps the overview itself. This
counts what waits for one C-level session and says when it should hand work over. It only reads and uses no model.

Waiting work is:
- a letter in its box that is unread and needs an action (every kind except fyi, report and answer);
- a task it owns that is in review.

Over the limit means ORG_LOAD_MAX_WAITING (3) or more items, or one that waited ORG_LOAD_MAX_WAIT_MIN (15) minutes or
longer. The limits are the PH's first proposal, not a CEO number.

An item older than ORG_LOAD_STALE_DAYS (2) days is a leftover to clean up. It is counted apart and never puts a C-level
over the limit: on 24 Dec 2026 the COO's box held 44 letters since October, and an alarm that is always on is not read.

Exit: 0 within the limits (prints nothing without --json) · 1 over a limit (prints the line) · 2 could not count. A
source that cannot be read is never counted as empty.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NO_ACTION_KINDS = ("fyi", "report", "answer")


def _limit(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def _when(text) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def letters(role: str, sid: str) -> list[dict]:
    from lib import mailbox
    found = []
    for x in mailbox.list_letters(role, sid, include_read=False, limit=500):
        kind = mailbox.letter_kind(x["kind"], x["subject"])
        if kind not in NO_ACTION_KINDS:
            found.append({"what": "letter", "id": x["id"], "title": x["subject"], "since": x["sent_at"]})
    return found


def reviews(sid: str) -> list[dict]:
    from lib import db
    with db.get_conn(readonly=True) as c:
        rows = c.execute("SELECT id, title, updated_at FROM tasks WHERE status = 'review' AND owner_cto = ?",
                         (sid,)).fetchall()
    return [{"what": "review", "id": r["id"], "title": r["title"], "since": r["updated_at"]} for r in rows]


def count(role: str, sid: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    items = letters(role, sid) + reviews(sid)
    for x in items:
        since = _when(x["since"])
        x["minutes"] = max(0, int((now - since).total_seconds() // 60)) if since else None
    items.sort(key=lambda x: -(x["minutes"] or 0))
    stale_from = _limit("ORG_LOAD_STALE_DAYS", 2) * 1440
    stale = [x for x in items if (x["minutes"] or 0) >= stale_from]
    items = items[len(stale):]
    oldest = items[0]["minutes"] or 0 if items else 0
    over = (len(items) >= _limit("ORG_LOAD_MAX_WAITING", 3)
            or bool(items) and oldest >= _limit("ORG_LOAD_MAX_WAIT_MIN", 15))
    return {"role": role, "session": sid, "waiting": len(items), "oldest_min": oldest, "over": over, "items": items,
            "stale": len(stale)}


def line(load: dict) -> str:
    first = load["items"][0]
    title = " ".join(str(first["title"] or "").split())[:60]
    old = f" Also {load['stale']} old leftovers to clean up." if load["stale"] else ""
    return (f"LOAD {load['role'].upper()}: {load['waiting']} waiting, oldest {load['oldest_min']} min "
            f"({first['what']} {first['id']}: {title}). Hand a topic to a Project Head before you start your own work.{old}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m tools.clevel_load", description=__doc__.split("\n", 1)[0])
    p.add_argument("--role", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    if not re.fullmatch(r"[a-z_]{2,20}", a.role) or not re.fullmatch(r"[0-9a-zA-Z-]{6,40}", a.session):
        print("clevel_load: bad role or session", file=sys.stderr)
        return 2
    try:
        load = count(a.role, a.session)
    except Exception as e:  # noqa: BLE001 - "could not count" must never read as "nothing waits"
        print(f"clevel_load: could not count: {type(e).__name__}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(load, ensure_ascii=False))
    elif load["over"]:
        print(line(load))
    return 1 if load["over"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
