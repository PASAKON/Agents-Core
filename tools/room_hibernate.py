#!/usr/bin/env python3
"""Plan-only room hibernate inspector (#186 Part A).

Reads `config/room-lifecycle.yaml` and inspects every Paseo room claim in
`state/locks/*.paseo`, printing `sleep` or `keep` with exact reason(s).

HARD SAFETY CONTRACT (Part A):
- Read-only / plan-only: NEVER sends a message, reloads, archives, sleeps, or
  kills any process or room.
- Fail-closed: if ANY safety check cannot be read or returns unexpected data,
  the room decision is `keep` with the exact `*_unreadable` reason.
- COS (`coo`) is always kept (`always_on: true`, CEO Q-20261231-1215-27da).
- `--log-file` MUST point outside the repository checkout.
- `--watch` is bounded (`--duration-h`, default 24 h) so logs end automatically.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Callable, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mailbox  # noqa: E402
from tools import ask_run, paseo_ph  # noqa: E402

TH = timezone(timedelta(hours=7))
DEFAULT_CONFIG_PATH = ROOT / "config" / "room-lifecycle.yaml"
DEFAULT_RELAY_CLI = Path("/opt/MoonieXHQ/Projects/MoonieX/Console/scripts/relay-request.mjs")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SAFE_BOX_RE = re.compile(r"^[a-z][a-z0-9_]*-[A-Za-z0-9_-]{1,40}$")
_TS_KEYS = (
    "UpdatedAt", "updatedAt",
    "LastActivityAt", "lastActivityAt",
    "LastMessageAt", "lastMessageAt",
    "LastActiveAt", "lastActiveAt",
)
_PERM_KEYS = ("pendingPermissions", "PendingPermissions")
_CHILD_HINTS = ("bash", "sh", "ffmpeg", "pytest", "python", "node", "ssh", "render", "monitor", "tail", "sleep")


def load_lifecycle_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("room-lifecycle.yaml must be a mapping")
    if not isinstance(raw.get("roles"), dict) or not isinstance(raw.get("rooms"), dict):
        raise ValueError("room-lifecycle.yaml must define 'roles' and 'rooms' mappings")
    return raw


def resolve_policy(cfg: Mapping[str, Any], *, role: str, project: str = "") -> dict[str, Any] | None:
    proj = str(project or "").strip()
    rooms = cfg.get("rooms") or {}
    if proj and isinstance(rooms.get(proj), dict):
        return dict(rooms[proj])
    roles = cfg.get("roles") or {}
    rkey = str(role or "").strip().lower()
    if rkey and isinstance(roles.get(rkey), dict):
        return dict(roles[rkey])
    return None


def _parse_ts(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return float(value) / 1000.0 if value > 1e12 else float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _last_activity(info: Mapping[str, Any] | None, row: Mapping[str, Any] | None) -> float | None:
    best: float | None = None
    for src in (info or {}, row or {}):
        for key in _TS_KEYS:
            ts = _parse_ts(src.get(key))
            if ts is not None and (best is None or ts > best):
                best = ts
    return best


def _extract_status(info: Mapping[str, Any] | None, row: Mapping[str, Any] | None) -> str:
    for src in (info or {}, row or {}):
        val = src.get("Status") or src.get("status")
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return ""


def _read_project_label(locks_dir: Path, role: str, sid: str) -> str:
    if role != "project_head":
        return ""
    p = locks_dir / f"{role}-{sid}.project"
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _default_state_dir(repo_root: Path = ROOT) -> Path:
    if repo_root.parent.name == "worktrees" and not (repo_root / "state" / "locks").is_dir():
        main_state = repo_root.parent.parent / "state"
        if main_state.is_dir():
            return main_state
    return paseo_ph.LOCKS_DIR.parent


def _default_list_claims(locks_dir: Path) -> list[dict[str, str]]:
    if not locks_dir.is_dir():
        raise FileNotFoundError(f"locks_dir not found: {locks_dir}")
    out: list[dict[str, str]] = []
    for p in sorted(locks_dir.glob("*.paseo")):
        role, sep, sid = p.stem.rpartition("-")
        if not sep or not role or not sid:
            continue
        box = f"{role}-{sid}"
        if not _SAFE_BOX_RE.fullmatch(box):
            continue
        claim = paseo_ph.read_claim(sid, locks_dir, role)
        out.append({
            "role": role,
            "sid": sid,
            "box": box,
            "claim": claim or "",
            "project": _read_project_label(locks_dir, role, sid),
        })
    return out


def _default_paseo_agents() -> dict[str, dict[str, Any]] | None:
    r = paseo_ph._run("agent", "ls", "--json")
    rows = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    if not isinstance(rows, list):
        return None
    out: dict[str, dict[str, Any]] = {}
    for item in rows:
        if isinstance(item, dict) and item.get("id"):
            out[str(item["id"])] = item
    return out


def _default_paseo_inspect(aid: str) -> dict[str, Any] | None:
    r = paseo_ph._run("agent", "inspect", aid, "--json")
    if r is None or r.returncode != 0:
        return None
    info = paseo_ph._json(r.stdout)
    return info if isinstance(info, dict) else None


def _default_permit_ls() -> list[dict[str, Any]] | None:
    r = paseo_ph._run("permit", "ls", "--json")
    if r is None or r.returncode != 0:
        return None
    rows = paseo_ph._json(r.stdout)
    return [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else None


def _default_unread_letters(role: str, sid: str, inbox_root: Path) -> int | None:
    box_dir = inbox_root / f"{role}-{sid}"
    if not box_dir.exists():
        return 0
    if not box_dir.is_dir():
        return None
    try:
        letters = mailbox.peek(role, sid, root=inbox_root)
        return len(letters)
    except OSError:
        return None


def _default_child_check(role: str, sid: str) -> tuple[bool, str | None]:
    """Return `(has_live_child, error_reason)`. Never kills or signals any PID."""
    unit_pats = (f"org-paseo-{role}-{sid}-*.scope", f"orgjobs-{role}_{sid}.slice")
    try:
        r = subprocess.run(
            ["systemctl", "list-units", "--no-legend", "--plain", "--state=active", *unit_pats],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False, "child_check_unreadable"
    if r.returncode != 0:
        return False, "child_check_unreadable"

    units = [ln.split()[0] for ln in (r.stdout or "").splitlines() if ln.strip()]
    for unit in units:
        try:
            cg = subprocess.run(
                ["systemctl", "show", "-p", "ControlGroup", "--value", unit],
                capture_output=True,
                text=True,
                timeout=10,
            )
            cg_rel = (cg.stdout or "").strip()
            if cg.returncode != 0 or not cg_rel:
                return False, "child_check_unreadable"
            procs_path = Path("/sys/fs/cgroup") / cg_rel.lstrip("/") / "cgroup.procs"
            pids = [ln.strip() for ln in procs_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except (OSError, subprocess.SubprocessError):
            return False, "child_check_unreadable"
        if unit.startswith(f"orgjobs-{role}_{sid}.slice"):
            if pids:
                return True, None
            continue
        if len(pids) > 1:
            return True, None
        for pid in pids:
            try:
                cmd = (Path("/proc") / pid / "cmdline").read_bytes().decode("utf-8", errors="ignore").replace("\x00", " ").lower()
            except OSError:
                return False, "child_check_unreadable"
            if any(h in cmd for h in _CHILD_HINTS) and "acp" not in cmd and "org-claude" not in cmd and "org-other" not in cmd:
                return True, None
    return False, None


def _default_owner_relay_state(state_path: Path) -> dict[str, Any] | None:
    if not state_path.exists():
        return {"pending": {}, "rewake": {}}
    try:
        parsed = json.loads(state_path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def _default_pending_run_cards() -> list[str] | None:
    """Return requester box names for all pending Run command cards and question cards, or None on error."""
    boxes: list[str] = []
    for path, key in (("/api/run/asks", "asks"), (ask_run.QUESTIONS_PATH, "questions")):
        try:
            resp = ask_run._call("GET", path, query={"status": "pending", "limit": "200"})
        except BaseException:  # noqa: BLE001 -- SystemExit/Refused/URLError -> fail closed
            return None
        items = resp.get(key) if isinstance(resp, dict) else resp
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                continue
            req = item.get("requester") if isinstance(item.get("requester"), dict) else {}
            sess = str(req.get("session") or "").strip()
            if sess:
                boxes.append(sess)
    return boxes


def _default_pending_relay_text(relay_cli: Path = DEFAULT_RELAY_CLI) -> str | None:
    if not relay_cli.is_file():
        return None
    try:
        r = subprocess.run(
            ["node", str(relay_cli), "list"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout or ""


def _default_lock_held(locks_dir: Path, aid: str, box: str) -> tuple[bool, str | None]:
    """Non-destructively probe existing reload/send lock files without creating any file."""
    safe_aid = re.sub(r"[^A-Za-z0-9_-]", "_", str(aid))[:80]
    candidates = (
        locks_dir / f".reload-{safe_aid}.lock",
        locks_dir / f".send-{safe_aid}.lock",
        locks_dir / f".send-{box}.lock",
    )
    for fpath in candidates:
        if not fpath.exists():
            continue
        try:
            fh = open(fpath, "rb")
        except OSError:
            return False, "lock_check_unreadable"
        try:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True, None
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()
    return False, None


def _has_pending_permission(aid: str, info: Mapping[str, Any] | None, permits: list[dict[str, Any]] | None) -> list[str]:
    reasons: list[str] = []
    if info is not None:
        for key in _PERM_KEYS:
            val = info.get(key)
            if isinstance(val, list) and val:
                reasons.append("pending_permission")
                break
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                reasons.append("pending_permission")
                break
    if permits is None:
        reasons.append("permission_check_unreadable")
    else:
        for item in permits:
            target = str(item.get("agentId") or item.get("agent") or "")
            if target and (target == aid or aid.startswith(target)):
                if "pending_permission" not in reasons:
                    reasons.append("pending_permission")
                break
    return reasons


def evaluate_room(
    entry: Mapping[str, Any],
    *,
    cfg: Mapping[str, Any],
    now: float,
    locks_dir: Path,
    inbox_root: Path,
    agents: dict[str, dict[str, Any]] | None,
    permits: list[dict[str, Any]] | None,
    relay_state: dict[str, Any] | None,
    pending_run_boxes: list[str] | None,
    pending_relay_text: str | None,
    inspect_fn: Callable[[str], dict[str, Any] | None],
    unread_fn: Callable[[str, str, Path], int | None],
    child_fn: Callable[[str, str], tuple[bool, str | None]],
    lock_fn: Callable[[Path, str, str], tuple[bool, str | None]],
) -> dict[str, Any]:
    """Return one room's plan verdict (`sleep` or `keep`) with explicit reasons."""
    role = str(entry.get("role") or "")
    sid = str(entry.get("sid") or "")
    box = str(entry.get("box") or f"{role}-{sid}")
    aid = str(entry.get("claim") or "")
    project = str(entry.get("project") or "")
    reasons: list[str] = []

    if not _UUID_RE.fullmatch(aid):
        return {
            "box": box,
            "role": role,
            "sid": sid,
            "project": project,
            "agent_id": aid or None,
            "tier": None,
            "status": "unknown",
            "idle_minutes": None,
            "decision": "keep",
            "reasons": ["not_a_paseo_room"],
        }

    policy = resolve_policy(cfg, role=role, project=project)
    tier = policy.get("tier") if policy else None
    if policy is None:
        reasons.append("lifecycle_unknown")
    elif policy.get("always_on") is True or role == "coo":
        reasons.append("cos_always_on" if role == "coo" else "always_on")

    if agents is None:
        reasons.append("paseo_agent_ls_unreadable")
        row = None
    else:
        row = agents.get(aid)
        if row is None or row.get("archivedAt"):
            reasons.append("not_a_paseo_room")

    info = inspect_fn(aid)
    if info is None:
        reasons.append("paseo_inspect_unreadable")
    elif info.get("Archived") is True or info.get("archived") is True:
        reasons.append("not_a_paseo_room")

    status = _extract_status(info, row)
    if not status:
        reasons.append("status_unreadable")
    elif status == "running":
        reasons.append("running")
    elif status == "closed":
        reasons.append("already_closed")
    elif status != "idle":
        reasons.append(f"status_{status}")

    last_ts = _last_activity(info, row)
    idle_min: float | None = None
    if last_ts is None:
        reasons.append("last_activity_unreadable")
    else:
        idle_min = round(max(0.0, (now - last_ts) / 60.0), 1)
        timeout_min = policy.get("idle_minutes") if policy else None
        if policy is not None and not policy.get("always_on") and role != "coo":
            if timeout_min is None or isinstance(timeout_min, bool) or not isinstance(timeout_min, (int, float)):
                reasons.append("lifecycle_unknown")
            elif idle_min < float(timeout_min):
                reasons.append(f"idle_below_threshold:{idle_min:.1f}m<{float(timeout_min):.0f}m")

    reasons.extend(_has_pending_permission(aid, info, permits))

    unread = unread_fn(role, sid, inbox_root)
    if unread is None:
        reasons.append("inbox_unreadable")
    elif unread > 0:
        reasons.append("unread_or_queued_letters")

    has_child, child_err = child_fn(role, sid)
    if child_err:
        reasons.append(child_err)
    elif has_child:
        reasons.append("live_child_process")

    wake_marker = locks_dir / f".paseo-wake-queued-{aid}.json"
    if wake_marker.exists():
        reasons.append("pending_wakeup")

    if relay_state is None:
        reasons.append("owner_relay_unreadable")
    else:
        pend = relay_state.get("pending") if isinstance(relay_state.get("pending"), dict) else {}
        rewake = relay_state.get("rewake") if isinstance(relay_state.get("rewake"), dict) else {}
        if pend.get(box) or rewake.get(box):
            reasons.append("pending_wakeup")

    if pending_run_boxes is None:
        reasons.append("run_card_check_unreadable")
    elif box in pending_run_boxes:
        reasons.append("pending_run_card")

    if pending_relay_text is None:
        reasons.append("relay_check_unreadable")
    elif any("rq-" in ln and box in ln for ln in pending_relay_text.splitlines()):
        reasons.append("pending_relay_request")

    lock_held, lock_err = lock_fn(locks_dir, aid, box)
    if lock_err:
        reasons.append(lock_err)
    elif lock_held:
        reasons.append("open_reload_or_send_lock")

    dedup_reasons = list(dict.fromkeys(reasons))
    return {
        "box": box,
        "role": role,
        "sid": sid,
        "project": project,
        "agent_id": aid,
        "tier": tier,
        "status": status or "unknown",
        "idle_minutes": idle_min,
        "decision": "keep" if dedup_reasons else "sleep",
        "reasons": dedup_reasons or ["eligible_idle"],
    }


def build_plan(
    *,
    config_path: Path = DEFAULT_CONFIG_PATH,
    locks_dir: Path | None = None,
    inbox_root: Path | None = None,
    relay_state_path: Path | None = None,
    now: float | None = None,
    deps: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    d = dict(deps or {})
    eff_locks = Path(locks_dir) if locks_dir is not None else paseo_ph.LOCKS_DIR
    eff_inbox = Path(inbox_root) if inbox_root is not None else (eff_locks.parent / "inbox")
    eff_relay = Path(relay_state_path) if relay_state_path is not None else (eff_locks.parent / "owner_relay.json")
    eff_now = float(time.time() if now is None else now)
    cfg = load_lifecycle_config(config_path)

    claims = (d.get("list_claims") or _default_list_claims)(eff_locks)
    agents = (d.get("paseo_agents") or _default_paseo_agents)()
    permits = (d.get("permit_ls") or _default_permit_ls)()
    relay_state = (d.get("owner_relay_state") or _default_owner_relay_state)(eff_relay)
    pending_run_boxes = (d.get("pending_run_cards") or _default_pending_run_cards)()
    pending_relay_text = (d.get("pending_relay_text") or _default_pending_relay_text)()
    inspect_fn = d.get("paseo_inspect") or _default_paseo_inspect
    unread_fn = d.get("unread_letters") or _default_unread_letters
    child_fn = d.get("child_check") or _default_child_check
    lock_fn = d.get("lock_held") or _default_lock_held

    rooms = [
        evaluate_room(
            entry,
            cfg=cfg,
            now=eff_now,
            locks_dir=eff_locks,
            inbox_root=eff_inbox,
            agents=agents,
            permits=permits,
            relay_state=relay_state,
            pending_run_boxes=pending_run_boxes,
            pending_relay_text=pending_relay_text,
            inspect_fn=inspect_fn,
            unread_fn=unread_fn,
            child_fn=child_fn,
            lock_fn=lock_fn,
        )
        for entry in claims
    ]
    now_dt = datetime.fromtimestamp(eff_now, tz=timezone.utc)
    return {
        "schema_version": "room-hibernate-plan.v1",
        "mode": "plan_only",
        "ts_utc": now_dt.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "ts_th": now_dt.astimezone(TH).isoformat(timespec="seconds"),
        "counts": {
            "total": len(rooms),
            "sleep": sum(1 for r in rooms if r["decision"] == "sleep"),
            "keep": sum(1 for r in rooms if r["decision"] == "keep"),
        },
        "rooms": rooms,
    }


def _validate_external_log_path(log_file: Path, *, repo_root: Path = ROOT) -> Path:
    resolved = log_file.expanduser().resolve()
    roots = [repo_root.resolve()]
    if repo_root.parent.name == "worktrees":
        roots.append(repo_root.parent.parent.resolve())
    for root_resolved in roots:
        if resolved == root_resolved or root_resolved in resolved.parents:
            raise ValueError(f"--log-file must be outside the repository ({root_resolved})")
    return resolved


def _append_jsonl(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _print_plan(plan: Mapping[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(plan, ensure_ascii=False, indent=2), flush=True)
        return
    c = plan["counts"]
    print(f"[{plan['ts_th']}] plan_only total={c['total']} sleep={c['sleep']} keep={c['keep']}", flush=True)
    for r in plan["rooms"]:
        idle_s = f"{r['idle_minutes']:.1f}m" if r["idle_minutes"] is not None else "?"
        print(
            f"  {r['decision'].upper():<5} {r['box']:<24} tier={r['tier'] or '?'} "
            f"status={r['status']:<8} idle={idle_s:<7} reasons={','.join(r['reasons'])}",
            flush=True,
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Plan-only Paseo room hibernate inspector (#186 Part A)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="Print sleep/keep decision for each Paseo room (changes nothing)")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    p.add_argument(
        "--state-dir",
        type=Path,
        default=_default_state_dir(),
        help="Org state directory holding locks/, inbox/, and owner_relay.json (defaults to main checkout when run from a worktree)",
    )
    p.add_argument("--json", action="store_true")
    p.add_argument("--log-file", type=Path, default=None, help="JSONL log path OUTSIDE the repo")
    p.add_argument("--watch", action="store_true", help="Run bounded plan-only logging loop")
    p.add_argument("--interval-s", type=float, default=300.0)
    p.add_argument("--duration-h", type=float, default=24.0)
    p.add_argument("--max-runs", type=int, default=0, help="Optional cap on iterations (0 = use --duration-h)")
    args = ap.parse_args(argv)

    log_path: Path | None = None
    if args.log_file is not None:
        log_path = _validate_external_log_path(args.log_file)

    state_dir = args.state_dir.expanduser().resolve()
    plan_kwargs = {
        "config_path": args.config,
        "locks_dir": state_dir / "locks",
        "inbox_root": state_dir / "inbox",
        "relay_state_path": state_dir / "owner_relay.json",
    }

    if not args.watch:
        plan = build_plan(**plan_kwargs)
        if log_path is not None:
            _append_jsonl(log_path, plan)
        _print_plan(plan, as_json=args.json)
        return 0

    if args.interval_s <= 0 or args.duration_h <= 0:
        raise ValueError("--interval-s and --duration-h must be positive")
    deadline = time.monotonic() + float(args.duration_h) * 3600.0
    runs = 0
    while True:
        plan = build_plan(**plan_kwargs)
        if log_path is not None:
            _append_jsonl(log_path, plan)
        _print_plan(plan, as_json=args.json)
        runs += 1
        if args.max_runs and runs >= args.max_runs:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(float(args.interval_s), remaining))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
