"""One command for any C-level or scoped Project Head to open, list, and close workers.

Design: docs/design/worker-placement.md (CEO 2026-12-25, Q-20261225-0752-199c,
order O-20261225-1451-3d6d), plus ORG-283133 S5 PR 1 (PH delegation within its
own ORG_PH_PROJECT scope; PM never dispatches). Reuses `lib.router.pick_host`,
`lib.db.create_task`, `lib.db.update_status`, `tools.delegate.delegate_task`,
`tools.worker_reap.close_dev` / `close_remote`, and `scripts/session-kill.sh`.

Caller identity and PH scope come strictly from environment variables
(`CXO_ROLE`, `CXO_SESSION_ID` / `CTO_SESSION_ID`, `ORG_PH_LANE`, `ORG_PH_PROJECT`)
— never from CLI flags or widening arguments.

Usage:
    bash scripts/hub/org-python.sh -m tools.lane_worker open --role developer --project mooniex-agents --kind code --brief-file brief.md --touches '["tools/x.py"]'
    bash scripts/hub/org-python.sh -m tools.lane_worker list
    bash scripts/hub/org-python.sh -m tools.lane_worker close <task-id>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from lib import config, db, roles, router

ROOT = Path(__file__).resolve().parent.parent
PH_PROJECT_MAP = ROOT / "config" / "ph-project-map.yaml"
CLOSED_STATUSES = frozenset({"done", "merged", "closed", "cancelled", "failed"})
KEEP_STATUSES = frozenset({"done", "merged", "review"})


class Refused(RuntimeError):
    """Expected policy/validation refusal; exits non-zero with a clean message."""


def _load_ph_project_map(map_path: Path | None = None) -> dict[str, list[str]]:
    path = map_path or PH_PROJECT_MAP
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = raw.get("projects") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        return {}
    out: dict[str, list[str]] = {}
    for ph_name, keys in entries.items():
        if isinstance(keys, list):
            out[str(ph_name).strip().lower()] = [str(k).strip().lower() for k in keys if str(k).strip()]
    return out


def resolve_ph_project_keys(
    ph_project: str,
    *,
    hub_projects: dict | None = None,
    map_path: Path | None = None,
) -> tuple[str, ...]:
    """Resolve a PH's `ORG_PH_PROJECT` name to allowed `config/projects.yaml` keys.

    Matches an exact hub project key first (case-insensitive), else consults
    `config/ph-project-map.yaml`. Unmapped names raise `Refused` naming the missing project.
    """
    name = (ph_project or "").strip()
    if not name:
        raise Refused("PH scope is missing ORG_PH_PROJECT")
    low = name.lower()
    known = hub_projects if hub_projects is not None else config.projects()
    for key in known:
        if str(key).strip().lower() == low:
            return (str(key).strip().lower(),)
    mapped = _load_ph_project_map(map_path).get(low)
    if mapped:
        return tuple(mapped)
    raise Refused(
        f"no project key mapping for PH project {name!r} (add it to config/ph-project-map.yaml)"
    )


def _caller_identity(
    caller_role: str | None = None,
    caller_sid: str | None = None,
) -> tuple[str, str | None]:
    role = (caller_role if caller_role is not None else os.environ.get("CXO_ROLE", "")).strip().lower()
    sid_raw = caller_sid if caller_sid is not None else (
        os.environ.get("CXO_SESSION_ID") or os.environ.get("CTO_SESSION_ID") or ""
    )
    sid = sid_raw.strip() or None
    allowed = roles.c_level_roles()
    if role in allowed:
        return role, sid
    # Only `project_head` (NEVER `project_manager`) may delegate workers.
    if roles.is_project_head(role):
        if not sid:
            raise Refused(
                f"lane_worker requires a C-level or scoped project_head caller (missing session id for {role!r})"
            )
        sponsor = (os.environ.get("ORG_PH_LANE") or "").strip().lower()
        scope = (os.environ.get("ORG_PH_PROJECT") or "").strip()
        if not sponsor or not scope:
            raise Refused(
                f"lane_worker requires a C-level or scoped project_head caller (missing ORG_PH_LANE/ORG_PH_PROJECT)"
            )
        if sponsor not in allowed:
            raise Refused(f"project_head has invalid ORG_PH_LANE {sponsor!r} (expected {', '.join(allowed)})")
        bad_proj = roles.ph_project_refusal(scope)
        if bad_proj:
            raise Refused(f"project_head has invalid ORG_PH_PROJECT: {bad_proj}")
        return role, sid
    raise Refused(
        f"lane_worker requires a C-level or scoped project_head caller ({', '.join(allowed)}, project_head; got {role or 'none'!r})"
    )


def _ph_cap_precheck(ph_sid: str, *, list_fn=None) -> None:
    """Early cap check using delegate.py's own statuses and cap BEFORE `create_task`.

    This prevents leaving orphan `pending` tasks when already at capacity.
    The locked `_ph_cap_refusal` inside `tools/delegate.py` remains authoritative.
    """
    from tools import delegate as delegate_mod

    live_statuses = delegate_mod._PH_LIVE_STATUSES
    cap = delegate_mod._ph_max_workers()
    live_ids: set[str] = set()
    if list_fn is not None:
        for t in (list_fn() or []):
            if (
                roles.is_project_head(t.get("owner_role"))
                and (t.get("owner_cto") or "").strip() == ph_sid
                and (t.get("status") or "").strip().lower() in live_statuses
            ):
                live_ids.add(str(t.get("id") or len(live_ids)))
    else:
        for status in live_statuses:
            for t in (db.list_tasks(status=status, owner_cto=ph_sid, limit=500) or []):
                if roles.is_project_head(t.get("owner_role")):
                    live_ids.add(str(t.get("id") or len(live_ids)))
    if len(live_ids) >= cap:
        raise Refused(
            f"Project Head worker cap: {len(live_ids)}/{cap} workers live for "
            f"project_head-{ph_sid} (pre-check before create_task)"
        )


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


def _parse_touches(raw: str | None, kind: str) -> list[str]:
    if raw is None or not raw.strip():
        if kind == "code":
            raise Refused("--touches (JSON list of paths) is required for kind 'code'")
        return []
    try:
        parsed = json.loads(raw)
    except ValueError as e:
        raise Refused(f"--touches must be valid JSON list: {e}") from e
    if not isinstance(parsed, list) or not all(isinstance(x, str) and x.strip() for x in parsed):
        raise Refused("--touches must be a JSON list of non-empty path strings")
    items = [x.strip() for x in parsed]
    if kind == "code" and not items:
        raise Refused("--touches must be non-empty for kind 'code'")
    return items


def _check_origin_branch(task: dict, host_note: str) -> str | None:
    branch = (task.get("branch") or "").strip()
    if not branch:
        return f"{host_note} and no branch recorded to verify on origin"
    # Ask the task's own project repo: this process stands in Agents-Core, another project's branch is not there.
    cwd = None
    if task.get("project"):
        try:
            cwd = config.project_path_for_host(task["project"], config.self_host())
        except Exception as e:  # noqa: BLE001
            return f"cannot verify branch {branch!r} on origin: {e}"
    try:
        res = subprocess.run(
            ["git", "ls-remote", "--exit-code", "--heads", "origin", branch],
            capture_output=True, text=True, timeout=20, cwd=cwd,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"cannot verify branch {branch!r} on origin: {e}"
    if res.returncode != 0:
        return f"branch {branch!r} not found on origin (work not pushed)"
    return None


def _unpushed_reason(task: dict, *, this_host: str | None = None) -> str | None:
    """Return a reason string if the task's work is uncommitted, unpushed, or unverifiable."""
    local_host = (this_host or config.self_host()).strip().lower()
    task_host = (task.get("host") or "").strip().lower()
    if task_host and task_host != local_host:
        return _check_origin_branch(task, f"worktree is on remote host {task_host}")

    wt = (task.get("worktree_path") or "").strip()
    if not wt:
        return _check_origin_branch(task, "no local worktree path")
    wt_path = Path(wt)
    if not wt_path.exists():
        return _check_origin_branch(task, f"worktree {wt} is not present on {local_host}")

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


def _stop_worker(task: dict, lane: str, *, this_host: str | None = None) -> dict:
    """Stop a worker using existing org helpers: close_remote, session-kill.sh, or close_dev."""
    from tools import worker_reap

    task_id = task["id"]
    local_host = (this_host or config.self_host()).strip().lower()
    task_host = (task.get("host") or "").strip().lower()
    reason = f"lane_worker close by {lane}"

    if task_host and task_host != local_host:
        res = worker_reap.close_remote(task, reason=reason, allow_review=True)
        if res.get("refused"):
            raise Refused(f"cannot stop remote worker {task_id} on {task_host}: {res['refused']}")
        return res

    tmux_name = (task.get("tmux_session") or "").strip()
    if tmux_name and not tmux_name.startswith("wd-"):
        kill_sh = ROOT / "scripts" / "session-kill.sh"
        proc = subprocess.run(
            ["bash", str(kill_sh), "--status", "saved", "--note", reason, tmux_name],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise Refused(f"session-kill.sh failed for {tmux_name}: {err or proc.returncode}")
        return {"tmux_killed": True, "tmux_session": tmux_name}

    res = worker_reap.close_dev(task_id, reason=reason)
    if res.get("refused"):
        raise Refused(f"cannot stop worker {task_id}: {res['refused']}")
    return res


def _delegate_failed(res) -> str | None:
    if isinstance(res, dict):
        if res.get("error"):
            return str(res["error"])
        if res.get("ok") is False:
            return str(res.get("message") or res.get("reason") or "delegate returned ok=False")
    elif res is False:
        return "delegate returned False"
    return None


def cmd_open(
    *,
    role: str,
    project: str,
    kind: str,
    brief_file: str,
    touches: str | None = None,
    title: str | None = None,
    dry_run: bool = False,
    caller_role: str | None = None,
    caller_sid: str | None = None,
    list_fn=None,
    pick_fn=None,
    create_fn=None,
    delegate_fn=None,
    map_path: Path | None = None,
) -> dict:
    lane, sid = _caller_identity(caller_role, caller_sid)
    if roles.is_project_head(lane):
        # Scope comes ONLY from launch env (ORG_PH_PROJECT); never widened by an argument.
        ph_project = (os.environ.get("ORG_PH_PROJECT") or "").strip()
        allowed_keys = resolve_ph_project_keys(ph_project, map_path=map_path)
        req_proj = (project or "").strip().lower()
        if req_proj not in allowed_keys:
            raise Refused(
                f"project_head scoped to {ph_project!r} (keys: {', '.join(allowed_keys)}) "
                f"cannot delegate outside its scope ({project!r})"
            )
        try:
            target_type = roles.role_type(role)
        except ValueError as e:
            raise Refused(str(e)) from e
        if target_type != "worker":
            raise Refused(
                f"project_head may delegate only worker roles (got {role!r} of type {target_type!r})"
            )
        # Early cap pre-check BEFORE create_task (locked _ph_cap_refusal in delegate.py decides).
        _ph_cap_precheck(sid or "", list_fn=list_fn)

    norm_kind = (kind or "").strip().lower()
    allowed_kinds = _valid_kinds()
    if norm_kind not in allowed_kinds:
        raise Refused(
            f"unknown kind {kind!r} (expected one of {', '.join(allowed_kinds)})"
        )
    touches_list = _parse_touches(touches, norm_kind)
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
        touches=touches_list,
        owner_cto=sid,
        owner_role=lane,
        host=pick.host,
    )

    if delegate_fn is None:
        from tools import delegate as delegate_mod
        delegate_fn = delegate_mod.delegate_task
    try:
        res = delegate_fn(task_id, host=pick.host, dry_run=dry_run)
        if asyncio.iscoroutine(res):
            res = asyncio.run(res)
    except Exception as e:
        raise Refused(f"delegate failed for {task_id}: {type(e).__name__}: {e}") from e
    err = _delegate_failed(res)
    if err:
        raise Refused(f"delegate failed for {task_id}: {err}")

    return {
        "task_id": task_id,
        "lane": lane,
        "host": pick.host,
        "kind": norm_kind,
        "role": role,
        "project": project,
        "touches": touches_list,
        "delegate": res,
    }


def cmd_close(
    task_id: str,
    *,
    caller_role: str | None = None,
    caller_sid: str | None = None,
    force_cancel: bool = False,
    cancel_reason: str | None = None,
    get_fn=None,
    update_fn=None,
    unpushed_fn=None,
    stop_fn=None,
    event_fn=None,
) -> dict:
    lane, sid = _caller_identity(caller_role, caller_sid)
    getter = get_fn or db.get_task
    task = getter(task_id)
    if not task:
        raise Refused(f"task not found: {task_id}")
    owner_lane = (task.get("owner_role") or "").strip().lower()
    owner_sid = (task.get("owner_cto") or "").strip()
    if owner_lane != lane or (roles.is_project_head(lane) and owner_sid != (sid or "")):
        owner_name = owner_sid or "unknown"
        owner_label = owner_lane.upper() if owner_lane else "UNKNOWN"
        raise Refused(
            f"refused: {task_id} belongs to lane {owner_label} (owner {owner_name}), not {lane.upper()}"
        )
    checker = unpushed_fn or _unpushed_reason
    why = checker(task)
    if why:
        raise Refused(f"refused: cannot close {task_id}: {why}")

    clean_cancel = (cancel_reason or "").strip()
    do_cancel = bool(force_cancel or clean_cancel)
    if cancel_reason is not None and not clean_cancel:
        raise Refused('refused: --cancel requires a non-empty reason (e.g. --cancel "<why>")')

    # ORG-283133 S5 PR 3: shared guard — never cancel an unfinished/unaccepted job by accident.
    # Review 1 #4: pass process_busy=None (nobody inspected the pane here).
    if not do_cancel:
        from lib import job_guard
        allowed_end, guard_reason = job_guard.may_end_worker(
            task,
            owner_accepted=(task.get("release_state") == "accepted"),
            process_busy=None,
        )
        if not allowed_end:
            raise Refused(
                f'refused: cannot close {task_id}: {guard_reason} '
                f'(to explicitly cancel, pass --cancel "<why>")'
            )

    # Stop the running worker surface FIRST, then update status if unfinished.
    stopper = stop_fn or _stop_worker
    stopper(task, lane)

    current_status = (task.get("status") or "").strip().lower()
    actor = f"{lane}-{sid}" if sid else lane
    if current_status in KEEP_STATUSES:
        final_status = current_status
    elif current_status in ("cancelled", "failed"):
        final_status = current_status
    else:
        final_status = "cancelled"
        updater = update_fn or db.update_status
        updater(task_id, final_status, actor=actor)
    if clean_cancel:
        try:
            if event_fn is not None:
                event_fn(task_id, actor, "cancel_reason", {"reason": clean_cancel})
            else:
                with db.get_conn() as conn:
                    db.log_event(conn, task_id, actor, "cancel_reason", {"reason": clean_cancel})
        except Exception:
            pass
    return {"task_id": task_id, "lane": lane, "status": final_status}


def cmd_list(
    *,
    caller_role: str | None = None,
    caller_sid: str | None = None,
    list_fn=None,
) -> list[dict]:
    lane, sid = _caller_identity(caller_role, caller_sid)
    lister = list_fn or db.list_tasks
    rows = lister() or []
    is_ph = roles.is_project_head(lane)
    return [
        t for t in rows
        if (t.get("owner_role") or "").strip().lower() == lane
        and (not is_ph or (t.get("owner_cto") or "").strip() == (sid or ""))
        and (t.get("status") or "").strip().lower() not in CLOSED_STATUSES
    ]


def _format_row(t: dict) -> str:
    return (
        f"{t.get('id', '?')} · {t.get('role', '?')} · {t.get('project', '?')} · "
        f"{t.get('host') or '-'} · {t.get('status', '?')} · {t.get('title', '')}"
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tools.lane_worker")
    sub = p.add_subparsers(dest="cmd", required=True)

    po = sub.add_parser("open", help="Create and delegate a worker task via lib.router")
    po.add_argument("--role", required=True)
    po.add_argument("--project", required=True)
    po.add_argument("--kind", required=True)
    po.add_argument("--brief-file", required=True)
    po.add_argument("--touches", default=None, help="JSON list of touched paths (required for kind code)")
    po.add_argument("--title", default=None)
    po.add_argument("--dry-run", action="store_true")

    pc = sub.add_parser("close", help="Close an open worker task belonging to your lane")
    pc.add_argument("task_id")
    pc.add_argument("--cancel", dest="cancel_reason", default=None, help="Explicitly cancel an unfinished task with a required reason")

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
                touches=args.touches,
                title=args.title,
                dry_run=args.dry_run,
            )
            print(
                f"opened {out['task_id']} · lane {out['lane'].upper()} · host {out['host']} · "
                f"kind {out['kind']} · role {out['role']} · project {out['project']}"
            )
        elif args.cmd == "close":
            out = cmd_close(args.task_id, cancel_reason=args.cancel_reason)
            print(f"closed {out['task_id']} · lane {out['lane'].upper()} · status {out['status']}")
        elif args.cmd == "list":
            rows = cmd_list()
            if not rows:
                lane, _ = _caller_identity()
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
