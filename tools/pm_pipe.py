#!/usr/bin/env python3
"""Short CLI pipe for Project Manager Worker (`coo-pm-pipe`).

Single door for C-levels, Project Heads, and the `project_manager` worker to manage
`pm_tasks`, `pm_events`, and anti-spam status nudges (CEO Q-20261226-1700-e065).

Examples:
    pm_pipe.py add --lane cto --owner cto --title "Fix disk cleanup" --tags "infra,disk" --due "2026-12-27 18:00" --order-sample "CEO ordered..."
    pm_pipe.py update PM-20261226-001 --state in_progress --pct 40 --note "PR open"
    pm_pipe.py done PM-20261226-001 --result "PR merged" --proof "PR #1185"
    pm_pipe.py list --lane cto --state in_progress --json
    pm_pipe.py nudge PM-20261226-001 --message "Check-in: progress % and blocker?"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.pm_registry import (
    LANES,
    MAX_NUDGES,
    STATES,
    open_registry,
)


def _actor_label() -> str:
    role = (os.environ.get("CXO_ROLE") or "cli").strip().lower()
    sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
    return f"{role}-{sid}" if sid else role


def _default_nudge_sender(task: dict[str, Any], message: str, nudge_number: int) -> str:
    from tools import send_to_cxo

    owner = str(task["owner_session"] or task["lane"]).strip()
    target = owner.split("-", 1)[0].lower() if owner.split("-", 1)[0].lower() in LANES else task["lane"]
    body = (
        f"[PM Nudge {nudge_number}/{MAX_NUDGES}] {task['pm_id']} ({task['title']})\n"
        f"{message}"
    )
    return str(
        send_to_cxo.send(
            target,
            body,
            kind="report",
            prio="normal",
            subject=f"PM check-in {task['pm_id']} ({nudge_number}/{MAX_NUDGES})",
        )
    )


def _default_escalation_sender(task: dict[str, Any], reason: str) -> str:
    from tools import send_to_cxo

    body = (
        f"[PM Escalation] {task['pm_id']} ({task['lane']} / {task['owner_session']})\n"
        f"Title: {task['title']}\n"
        f"Reason: {reason}"
    )
    return str(
        send_to_cxo.send(
            "coo",
            body,
            kind="blocker",
            prio="normal",
            subject=f"PM stale_escalated: {task['pm_id']}",
        )
    )


def _format_task_table(tasks: list[dict[str, Any]]) -> str:
    if not tasks:
        return "no pm tasks"
    lines: list[str] = []
    for t in tasks:
        tags = ",".join(t["tags"]) if t["tags"] else "-"
        due = t["due_at"] or "-"
        lines.append(
            f"{t['pm_id']}  {t['priority_rank']}({t['priority_score']})  {t['lane']}  "
            f"{t['state']}  {t['pct']}%  nudges={t['nudge_count']}/{MAX_NUDGES}  "
            f"tags={tags}  due={due}  {t['title']}"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Project Manager Registry CLI pipe (coo-pm-pipe)")
    p.add_argument("--db", default=None, help="optional SQLite db path (defaults to ORG_DB_URL Postgres Hub)")
    sub = p.add_subparsers(dest="command", required=True)

    pa = sub.add_parser("add", help="add a new PM task from an order/source")
    pa.add_argument("--lane", required=True, choices=sorted(LANES))
    pa.add_argument("--owner", required=True, help="owner session or role (e.g. cto-c93d9ff5 or cto)")
    pa.add_argument("--title", required=True, help="short task title (<=60 chars)")
    pa.add_argument("--tags", default="", help="comma-separated tags")
    pa.add_argument("--due", default=None, help="ISO-8601 or 'YYYY-MM-DD HH:MM' (TH)")
    pa.add_argument("--order-sample", required=True, help="short verbatim snippet of the order")
    pa.add_argument("--source", default="", help="source reference (e.g. Q-id, Paseo, LINE)")
    pa.add_argument("--json", action="store_true", help="output JSON")

    pu = sub.add_parser("update", help="update a PM task (resets nudge_count to 0)")
    pu.add_argument("pm_id", help="PM-YYYYMMDD-NNN")
    pu.add_argument("--state", default=None, choices=sorted(STATES))
    pu.add_argument("--pct", type=int, default=None, help="completion percent 0..100")
    pu.add_argument("--tags", default=None, help="comma-separated replacement tags")
    pu.add_argument("--note", default="", help="short progress note")
    pu.add_argument("--due", default=None, help="updated due timestamp")
    pu.add_argument("--owner", default=None, help="updated owner session or role")
    pu.add_argument("--json", action="store_true", help="output JSON")

    pd = sub.add_parser("done", help="close a PM task with mandatory result and proof")
    pd.add_argument("pm_id", help="PM-YYYYMMDD-NNN")
    pd.add_argument("--result", required=True, help="1-line outcome")
    pd.add_argument("--proof", required=True, help="PR number, RUN card id, Drive link, or path")
    pd.add_argument("--json", action="store_true", help="output JSON")

    pl = sub.add_parser("list", help="list PM tasks sorted by priority")
    pl.add_argument("--lane", default=None, choices=sorted(LANES))
    pl.add_argument("--state", default=None, choices=sorted(STATES))
    pl.add_argument("--tag", default=None, help="filter by single tag")
    pl.add_argument("--json", action="store_true", help="output JSON")

    pn = sub.add_parser("nudge", help="send check-in (max 2 per task; 3rd escalates to coo)")
    pn.add_argument("pm_id", help="PM-YYYYMMDD-NNN")
    pn.add_argument("--message", required=True, help="short 3-line check-in")
    pn.add_argument("--dry-run", action="store_true", help="record nothing and send nothing")
    pn.add_argument("--json", action="store_true", help="output JSON")

    return p


def main(
    argv: list[str] | None = None,
    *,
    sender: Callable[[dict[str, Any], str, int], Any] | None = None,
    escalator: Callable[[dict[str, Any], str], Any] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    actor = _actor_label()
    try:
        reg = open_registry(args.db)
        if args.command == "add":
            task = reg.add_task(
                lane=args.lane,
                owner_session=args.owner,
                title=args.title,
                tags=args.tags,
                due_at=args.due,
                order_example=args.order_sample,
                source_ref=args.source,
                actor=actor,
            )
            print(json.dumps(task, ensure_ascii=False) if args.json else _format_task_table([task]))
            return 0

        if args.command == "update":
            is_pm_actor = actor.startswith("project_manager")
            task = reg.update_task(
                args.pm_id,
                state=args.state,
                pct=args.pct,
                tags=args.tags,
                note=args.note,
                due_at=args.due,
                owner_session=args.owner,
                actor=actor,
                reset_nudges=not is_pm_actor,
            )
            print(json.dumps(task, ensure_ascii=False) if args.json else _format_task_table([task]))
            return 0

        if args.command == "done":
            task = reg.complete_task(
                args.pm_id,
                result=args.result,
                proof=args.proof,
                actor=actor,
            )
            print(json.dumps(task, ensure_ascii=False) if args.json else _format_task_table([task]))
            return 0

        if args.command == "list":
            tasks = reg.list_tasks(lane=args.lane, state=args.state, tag=args.tag)
            print(json.dumps(tasks, ensure_ascii=False) if args.json else _format_task_table(tasks))
            return 0

        if args.command == "nudge":
            if args.dry_run:
                task = reg.get_task(args.pm_id)
                if task is None:
                    raise KeyError(f"PM task not found: {args.pm_id}")
                out = {
                    "action": "would_escalate_to_coo" if int(task["nudge_count"]) >= MAX_NUDGES else "would_nudge",
                    "pm_id": task["pm_id"],
                    "nudge_count": int(task["nudge_count"]),
                    "max_nudges": MAX_NUDGES,
                    "dry_run": True,
                }
                print(json.dumps(out, ensure_ascii=False))
                return 0
            eff_sender = sender if sender is not None else _default_nudge_sender
            eff_escalator = escalator if escalator is not None else _default_escalation_sender
            res = reg.record_nudge(
                args.pm_id,
                message=args.message,
                sender=eff_sender,
                escalator=eff_escalator,
                actor=actor,
            )
            print(json.dumps(res, ensure_ascii=False))
            return 0
    except (ValueError, KeyError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        if "reg" in locals() and hasattr(reg, "close"):
            reg.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
