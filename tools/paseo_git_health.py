#!/usr/bin/env python3
"""Zero-model health guard for Paseo's internal git queue and org-postgres bridge network.

Prevents multi-day mobile `'Reconnecting...'` stalls caused by wedged read/fetch-only `git`
children inside `mooniex-paseo.service` and reconnects `org-postgres` if an unclean reboot
leaves `NetworkSettings.Networks == {}`.

CLI:
    python -m tools.paseo_git_health check [--max-age-s 120] [--container org-postgres] [--json]
    python -m tools.paseo_git_health heal  [--max-age-s 120] [--container org-postgres] [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any, Callable, Iterable

PASEO_CGROUP_MARKER = "mooniex-paseo.service"
PASEO_ANCESTOR_MARKERS = ("@getpaseo/cli", "paseo daemon run")
DEFAULT_MAX_AGE_S = 120.0
KILL_WAIT_S = 1.0

SAFE_READ_SUBCOMMANDS = frozenset({
    "fetch",
    "ls-remote",
    "status",
    "diff",
    "log",
    "rev-parse",
    "ls-files",
    "for-each-ref",
    "worktree",
})
FORBIDDEN_WRITE_SUBCOMMANDS = frozenset({
    "commit",
    "merge",
    "rebase",
    "push",
    "reset",
    "clean",
    "checkout",
    "restore",
    "cherry-pick",
    "revert",
    "am",
    "apply",
    "tag",
})
_GIT_VALUE_OPTS = frozenset({
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
    "--exec-path",
})


def _extract_git_subcommand(cmdline: list[str]) -> str:
    """Return lowercased git subcommand from argv, or '' if not a git invocation."""
    if not cmdline:
        return ""
    exe = os.path.basename(str(cmdline[0] or "")).lower()
    if exe not in ("git", "git.exe"):
        return ""
    i = 1
    n = len(cmdline)
    while i < n:
        tok = str(cmdline[i])
        if tok == "--":
            i += 1
            break
        if tok in _GIT_VALUE_OPTS:
            i += 2
            continue
        if any(tok.startswith(f"{opt}=") for opt in _GIT_VALUE_OPTS if opt.startswith("--")):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok.lower()
    return ""


def _read_cgroup_text(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _is_in_paseo_tree(proc: Any, info: dict[str, Any]) -> bool:
    if "cgroup" in info:
        cg = str(info.get("cgroup") or "")
        if PASEO_CGROUP_MARKER in cg:
            return True
    else:
        pid = int(info.get("pid") or getattr(proc, "pid", 0) or 0)
        if pid > 0:
            cg = _read_cgroup_text(pid)
            if cg and PASEO_CGROUP_MARKER in cg:
                return True
    try:
        parents = proc.parents()
    except Exception:
        return False
    for parent in parents or ():
        try:
            pcmd = " ".join(str(x) for x in (parent.cmdline() or ()))
        except Exception:
            continue
        if any(marker in pcmd for marker in PASEO_ANCESTOR_MARKERS):
            return True
    return False


def reap_stuck_paseo_git(
    *,
    max_age_s: float = DEFAULT_MAX_AGE_S,
    dry_run: bool = False,
    proc_iter: Iterable[Any] | None = None,
    now_ts: float | None = None,
    kill_wait_s: float = KILL_WAIT_S,
) -> list[dict[str, Any]]:
    """Terminate read/fetch-only `git` children of Paseo older than `max_age_s`.

    Never kills write/history-changing subcommands (`commit`, `merge`, `rebase`, `push`, etc.).
    """
    psutil_mod = None
    if proc_iter is None:
        import psutil as psutil_mod  # type: ignore[no-redef]

        candidates = psutil_mod.process_iter(["pid", "name", "cmdline", "create_time"])
    else:
        candidates = proc_iter

    now = float(now_ts if now_ts is not None else time.time())
    reaped: list[dict[str, Any]] = []

    for proc in candidates:
        try:
            info = getattr(proc, "info", None)
            if not isinstance(info, dict):
                info = {}
            cmdline = info.get("cmdline")
            if cmdline is None:
                cmdline = proc.cmdline()
            cmdline_list = [str(x) for x in (cmdline or ())]
            subcmd = _extract_git_subcommand(cmdline_list)
            if not subcmd or subcmd in FORBIDDEN_WRITE_SUBCOMMANDS or subcmd not in SAFE_READ_SUBCOMMANDS:
                continue
            create_time = info.get("create_time")
            if create_time is None:
                create_time = proc.create_time()
            age_s = now - float(create_time)
            if age_s <= float(max_age_s):
                continue
            if not _is_in_paseo_tree(proc, info):
                continue
            pid = int(info.get("pid") or proc.pid)
        except Exception:
            continue

        record: dict[str, Any] = {
            "pid": pid,
            "age_s": round(age_s, 2),
            "subcommand": subcmd,
            "argv": cmdline_list,
            "killed": False,
        }
        if dry_run:
            record["dry_run"] = True
            reaped.append(record)
            continue

        escalated = False
        try:
            proc.terminate()
            try:
                proc.wait(timeout=kill_wait_s)
            except Exception:
                try:
                    if proc.is_running():
                        proc.kill()
                        escalated = True
                        try:
                            proc.wait(timeout=kill_wait_s)
                        except Exception:
                            pass
                except Exception:
                    pass
            record["killed"] = True
            record["escalated_sigkill"] = escalated
        except Exception as exc:
            # Process vanished between scan and signal.
            if exc.__class__.__name__ == "NoSuchProcess":
                record["killed"] = True
                record["escalated_sigkill"] = False
            else:
                record["error"] = f"{type(exc).__name__}: {exc}"
        reaped.append(record)

    return reaped


def ensure_org_postgres_bridge(
    *,
    container: str = "org-postgres",
    dry_run: bool = False,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Ensure `container` is attached to a Docker network (reconnects `bridge` + restarts when `{}`)."""
    try:
        proc = runner(
            ["docker", "inspect", "-f", "{{json .State.Running}}|{{json .NetworkSettings.Networks}}", container],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        return {"healed": False, "ok": False, "container": container, "reason": "docker_not_found"}
    except subprocess.TimeoutExpired:
        return {"healed": False, "ok": False, "container": container, "reason": "docker_inspect_timeout"}
    except OSError as exc:
        return {"healed": False, "ok": False, "container": container, "reason": f"docker_error:{type(exc).__name__}"}

    if int(getattr(proc, "returncode", 1)) != 0:
        err = " ".join(str(getattr(proc, "stderr", "") or "").split())[:160]
        return {"healed": False, "ok": False, "container": container, "reason": err or f"inspect_rc_{proc.returncode}"}

    raw = str(getattr(proc, "stdout", "") or "").strip()
    if "|" not in raw:
        return {"healed": False, "ok": False, "container": container, "reason": "unexpected_inspect_output"}

    running_raw, nets_raw = raw.split("|", 1)
    try:
        running = bool(json.loads(running_raw))
        networks = json.loads(nets_raw)
    except ValueError:
        return {"healed": False, "ok": False, "container": container, "reason": "invalid_inspect_json"}

    if not isinstance(networks, dict):
        return {"healed": False, "ok": False, "container": container, "reason": "unexpected_networks_shape"}

    if len(networks) > 0:
        return {"healed": False, "ok": True, "container": container, "running": running, "networks": sorted(networks.keys())}

    if dry_run:
        return {
            "healed": False,
            "ok": False,
            "would_heal": True,
            "dry_run": True,
            "container": container,
            "running": running,
            "networks": [],
        }

    try:
        c_proc = runner(
            ["docker", "network", "connect", "bridge", container],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if int(getattr(c_proc, "returncode", 1)) != 0:
            err = " ".join(str(getattr(c_proc, "stderr", "") or "").split())[:160]
            return {
                "healed": False,
                "ok": False,
                "container": container,
                "reason": f"network_connect_failed:{err or c_proc.returncode}",
            }
        r_proc = runner(
            ["docker", "restart", container],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if int(getattr(r_proc, "returncode", 1)) != 0:
            err = " ".join(str(getattr(r_proc, "stderr", "") or "").split())[:160]
            return {
                "healed": False,
                "ok": False,
                "container": container,
                "reason": f"restart_failed:{err or r_proc.returncode}",
            }
    except subprocess.TimeoutExpired:
        return {"healed": False, "ok": False, "container": container, "reason": "docker_heal_timeout"}
    except OSError as exc:
        return {"healed": False, "ok": False, "container": container, "reason": f"docker_heal_error:{type(exc).__name__}"}

    return {
        "healed": True,
        "ok": True,
        "container": container,
        "running": running,
        "action": "reconnected_bridge_and_restarted",
    }


def tick(
    *,
    max_age_s: float = DEFAULT_MAX_AGE_S,
    container: str = "org-postgres",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run one zero-model Paseo git reaper + org-postgres bridge check (never raises)."""
    reaped: list[dict[str, Any]] = []
    reap_error = ""
    try:
        reaped = reap_stuck_paseo_git(max_age_s=max_age_s, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 -- never crash pm_watch
        reap_error = f"{type(exc).__name__}: {exc}"

    pg_res: dict[str, Any] = {}
    pg_error = ""
    try:
        pg_res = ensure_org_postgres_bridge(container=container, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 -- never crash pm_watch
        pg_error = f"{type(exc).__name__}: {exc}"

    return {
        "reaped": reaped,
        "reap_error": reap_error,
        "postgres": pg_res,
        "postgres_error": pg_error,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.paseo_git_health")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, hlp in (
        ("check", "read-only check for wedged Paseo git processes and org-postgres bridge"),
        ("heal", "reap stuck read-only Paseo git processes and reconnect org-postgres bridge if empty"),
    ):
        sp = sub.add_parser(name, help=hlp)
        sp.add_argument("--max-age-s", type=float, default=DEFAULT_MAX_AGE_S)
        sp.add_argument("--container", default="org-postgres")
        sp.add_argument("--dry-run", action="store_true")
        sp.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    eff_dry = True if args.cmd == "check" else bool(args.dry_run)
    res = tick(max_age_s=args.max_age_s, container=args.container, dry_run=eff_dry)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"reaped={len(res['reaped'])} postgres_ok={res['postgres'].get('ok')} healed={res['postgres'].get('healed')}")
    return 0 if not res["reap_error"] and not res["postgres_error"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
