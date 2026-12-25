"""One command for any C-level to open, list, and close workers of its own lane.

Design: docs/design/worker-placement.md (CEO 2026-12-25, Q-20261225-0752-199c,
order O-20261225-1451-3d6d). Reuses `lib.router.pick_host` (merged PR #1138),
`lib.db.create_task`, `lib.db.update_status`, and `tools.delegate.delegate_task`.

Usage:
    bash scripts/hub/org-python.sh -m tools.lane_worker open --role developer --project CtoTools --kind code --brief-file brief.md
    bash scripts/hub/org-python.sh -m tools.lane_worker list
    bash scripts/hub/org-python.sh -m tools.lane_worker close <task-id>
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path

from lib import db, roles, router

CLOSED_STATUSES = frozenset({"done", "merged", "closed", "cancelled", "failed"})


class Refused(RuntimeError):
    """Expected policy/validation refusal; exits non-zero with a clean message."""


def _caller_identity(caller_role: str | None = None, caller_sid: str | None = None) -> tuple[str, str | None]:
    role = (caller_role or os.environ.get("CXO_ROLE") or "").strip().lower()
    allowed = roles.c_level_roles()
    if role not in allowed:
        raise Refused(
            f"lane_worker requires a C-level caller role ({', '.join(allowed)}; got {role or 'none'!r})"
        )
    sid = (caller_sid or os.environ.get("CXO_SESSION_ID") or os.environ.get("CTO_SESSION_ID") or "").strip() or None
    return role, sid


def _derive_title(brief: str, explicit: str | None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()[:80]
    for line in (brief or "").splitlines():
        clean = line.strip().lstrip("#").strip()
        if clean:
            return clean[:80]
    return "Lane worker task"


def _valid_kinds() -> list[str]:
    place = (router.settings() or {}).get("place") or {}
    return sorted(str(k).strip().lower() for k in place if str(k).strip())


def _unpushed_reason(task: dict) -> str | None:
    """Return a reason string if the task's worktree has uncommitted or unpushed work."""
    wt = (task.get("worktree_path") or "").strip()
    if not wt:
        return None
    wt_path = Path(wt)
    if not wt_path.exists():
        return None
    try:
        st = subprocess.run(
            ["git", "-C", str(wt_path), "status", "--porcelain"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"cannot inspect worktree {wt}: {e}"
    if st.returncode != 0:
        return f"cannot inspect git status in {wt}"
    if st.stdout.strip():
        return f"uncommitted changes in {wt}"
    try:
        rev = subprocess.run(
            ["git", "-C", str(wt_path), "rev-list", "--count", "@{u}..HEAD"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"cannot check upstream push state in {wt}: {e}"
    if rev.returncode != 0:
        return f"branch in {wt} has no upstream tracking branch (work not pushed)"
    try:
        ahead = int((rev.stdout or "0").strip())
    except ValueError:
        return f"unreadable ahead count in {wt}"
    if ahead > 0:
        return f"{ahead} unpushed commit(s) in {wt}"
    return None


def cmd_open(
    *,
    role: str,
    project: str,
    kind: str,
    brief_file: str,
    title: str | None = None,
    dry_run: bool = False,
    caller_role: str | None = None,
    caller_sid: str | None = None,
    pick_fn=None,
    create_fn=None,
    delegate_fn=None,
) -> dict:
    lane, sid = _caller_identity(caller_role, caller_sid)
    norm_kind = (kind or "").strip().lower()
    allowed_kinds = _valid_kinds()
    if norm_kind not in allowed_kinds:
        raise Refused(
            f"unknown kind {kind!r} (expected one of {', '.join(allowed_kinds)})"
        )
    bpath = Path(brief_file)
    if not bpath.is_file():
        raise Refused(f"brief file not found: {brief_file}")
    brief = bpath.read_text(encoding="utf-8")
    if not brief.strip():
        raise Refused(f"brief file is empty: {brief_file}")
    task_title = _derive_title(brief, title)

    picker = pick_fn or router.pick_host
    pick = picker({"role": role, "project": project, "kind": norm_kind, "description": brief})
    if not pick.host:
        raise Refused(pick.line or f"no host fits kind={norm_kind} project={project}")

    creator = create_fn or db.create_task
    task_id = creator(
        project=project,
        role=role,
        title=task_title,
        description=brief,
        owner_cto=sid,
        owner_role=lane,
        host=pick.host,
    )

    if delegate_fn is None:
        from tools import delegate as delegate_mod
        delegate_fn = delegate_mod.delegate_task
    res = delegate_fn(task_id, host=pick.host, dry_run=dry_run)
    if asyncio.iscoroutine(res):
        res = asyncio.run(res)
    return {
        "task_id": task_id,
        "lane": lane,
        "host": pick.host,
        "kind": norm_kind,
        "role": role,
        "project": project,
        "delegate": res,
    }


def cmd_close(
    task_id: str,
    *,
    caller_role: str | None = None,
    caller_sid: str | None = None,
    get_fn=None,
    update_fn=None,
    unpushed_fn=None,
) -> dict:
    lane, sid = _caller_identity(caller_role, caller_sid)
    getter = get_fn or db.get_task
    task = getter(task_id)
    if not task:
        raise Refused(f"task not found: {task_id}")
    owner_lane = (task.get("owner_role") or "").strip().lower()
    if owner_lane != lane:
        owner_name = task.get("owner_cto") or "unknown"
        owner_label = owner_lane.upper() if owner_lane else "UNKNOWN"
        raise Refused(
            f"refused: {task_id} belongs to lane {owner_label} (owner {owner_name}), not {lane.upper()}"
        )
    checker = unpushed_fn or _unpushed_reason
    why = checker(task)
    if why:
        raise Refused(f"refused: cannot close {task_id}: {why}")
    updater = update_fn or db.update_status
    updater(task_id, "closed", actor=f"{lane}-{sid}" if sid else lane)
    return {"task_id": task_id, "lane": lane, "status": "closed"}


def cmd_list(
    *,
    caller_role: str | None = None,
    caller_sid: str | None = None,
    list_fn=None,
) -> list[dict]:
    lane, _sid = _caller_identity(caller_role, caller_sid)
    lister = list_fn or db.list_tasks
    rows = lister() or []
    return [
        t for t in rows
        if (t.get("owner_role") or "").strip().lower() == lane
        and (t.get("status") or "").strip().lower() not in CLOSED_STATUSES
    ]


def _format_row(t: dict) -> str:
    return (
        f"{t.get('id', '?')} · {t.get('role', '?')} · {t.get('project', '?')} · "
        f"{t.get('host') or '-'} · {t.get('status', '?')} · {t.get('title', '')}"
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tools.lane_worker")
    p.add_argument("--caller-role", default=None, help="C-level role (defaults to CXO_ROLE env)")
    p.add_argument("--caller-sid", default=None, help="C-level session id (defaults to CXO_SESSION_ID env)")
    sub = p.add_subparsers(dest="cmd", required=True)

    po = sub.add_parser("open", help="Create and delegate a worker task via lib.router")
    po.add_argument("--role", required=True)
    po.add_argument("--project", required=True)
    po.add_argument("--kind", required=True)
    po.add_argument("--brief-file", required=True)
    po.add_argument("--title", default=None)
    po.add_argument("--dry-run", action="store_true")

    pc = sub.add_parser("close", help="Close an open worker task belonging to your lane")
    pc.add_argument("task_id")

    sub.add_parser("list", help="List open workers belonging to your lane")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "open":
            out = cmd_open(
                role=args.role,
                project=args.project,
                kind=args.kind,
                brief_file=args.brief_file,
                title=args.title,
                dry_run=args.dry_run,
                caller_role=args.caller_role,
                caller_sid=args.caller_sid,
            )
            print(
                f"opened {out['task_id']} · lane {out['lane'].upper()} · host {out['host']} · "
                f"kind {out['kind']} · role {out['role']} · project {out['project']}"
            )
        elif args.cmd == "close":
            out = cmd_close(
                args.task_id,
                caller_role=args.caller_role,
                caller_sid=args.caller_sid,
            )
            print(f"closed {out['task_id']} · lane {out['lane'].upper()}")
        elif args.cmd == "list":
            rows = cmd_list(caller_role=args.caller_role, caller_sid=args.caller_sid)
            if not rows:
                lane, _ = _caller_identity(args.caller_role, args.caller_sid)
                print(f"no open workers for lane {lane.upper()}")
            else:
                for t in rows:
                    print(_format_row(t))
        return 0
    except Refused as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
