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
import signal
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


def _read_cgroup_text(pid: int, proc_root: Path = Path("/proc")) -> str | None:
    try:
        return (proc_root / str(pid) / "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


class NoSuchProcess(ProcessLookupError):
    """Process vanished; class name matches psutil.NoSuchProcess for reap error handling."""


def _clk_tck() -> int:
    try:
        hz = int(os.sysconf("SC_CLK_TCK"))
        return hz if hz > 0 else 100
    except (AttributeError, OSError, ValueError):
        return 100


def _parse_proc_stat(stat_text: str) -> tuple[str, int, int] | None:
    """Parse (state, ppid, starttime_ticks) from /proc/<pid>/stat using rsplit(')', 1)."""
    if ")" not in stat_text:
        return None
    fields = stat_text.rsplit(")", 1)[1].split()
    if len(fields) <= 19:
        return None
    try:
        return fields[0], int(fields[1]), int(fields[19])
    except ValueError:
        return None


def _read_proc_cmdline(proc_dir: Path) -> list[str]:
    try:
        raw = (proc_dir / "cmdline").read_bytes()
    except OSError:
        return []
    parts = raw.decode("utf-8", errors="replace").split("\0")
    while parts and parts[-1] == "":
        parts.pop()
    return parts


def _read_proc_uptime(proc_root: Path) -> float | None:
    try:
        first = (proc_root / "uptime").read_text(encoding="utf-8", errors="replace").split()[0]
        return float(first)
    except (IndexError, OSError, ValueError):
        return None


class _ProcParent:
    def __init__(self, cmdline: list[str]) -> None:
        self._cmdline = cmdline

    def cmdline(self) -> list[str]:
        return list(self._cmdline)


class _ProcEntry:
    """Pure-stdlib Linux /proc/<pid> process wrapper matching the methods reap_stuck_paseo_git uses."""

    def __init__(
        self,
        *,
        pid: int,
        ppid: int,
        cmdline: list[str],
        create_time: float,
        cgroup: str,
        proc_root: Path,
    ) -> None:
        self.pid = pid
        self._ppid = ppid
        self._proc_root = proc_root
        self.info: dict[str, Any] = {
            "pid": pid,
            "name": os.path.basename(cmdline[0]) if cmdline else "",
            "cmdline": list(cmdline),
            "create_time": create_time,
            "cgroup": cgroup,
        }

    def cmdline(self) -> list[str]:
        return list(self.info["cmdline"])

    def create_time(self) -> float:
        return float(self.info["create_time"])

    def parents(self) -> list[_ProcParent]:
        out: list[_ProcParent] = []
        seen: set[int] = {self.pid}
        cur = self._ppid
        while cur > 1 and cur not in seen:
            seen.add(cur)
            pdir = self._proc_root / str(cur)
            out.append(_ProcParent(_read_proc_cmdline(pdir)))
            try:
                parsed = _parse_proc_stat((pdir / "stat").read_text(encoding="utf-8", errors="replace"))
            except OSError:
                break
            if parsed is None:
                break
            cur = parsed[1]
        return out

    def _signal(self, sig: int) -> None:
        try:
            os.kill(self.pid, sig)
        except ProcessLookupError as exc:
            raise NoSuchProcess(self.pid) from exc

    def terminate(self) -> None:
        self._signal(signal.SIGTERM)

    def kill(self) -> None:
        self._signal(signal.SIGKILL)

    def is_running(self) -> bool:
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        try:
            parsed = _parse_proc_stat((self._proc_root / str(self.pid) / "stat").read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return False
        if parsed is None or parsed[0] == "Z":
            return False
        return True

    def wait(self, timeout: float | None = None) -> int:
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while self.is_running():
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"pid {self.pid} still running")
            time.sleep(0.05)
        return 0


def _iter_linux_proc(proc_root: Path, now_ts: float) -> list[_ProcEntry]:
    if not proc_root.is_dir():
        return []
    uptime_s = _read_proc_uptime(proc_root)
    if uptime_s is None:
        return []
    hz = _clk_tck()
    entries: list[_ProcEntry] = []
    try:
        children = list(proc_root.iterdir())
    except OSError:
        return []
    for pdir in children:
        if not pdir.name.isdigit():
            continue
        pid = int(pdir.name)
        try:
            stat_text = (pdir / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        parsed = _parse_proc_stat(stat_text)
        if parsed is None:
            continue
        state, ppid, starttime_ticks = parsed
        if state == "Z":
            continue
        cmdline = _read_proc_cmdline(pdir)
        cgroup = _read_cgroup_text(pid, proc_root=proc_root) or ""
        age_s = max(0.0, uptime_s - (starttime_ticks / hz))
        entries.append(
            _ProcEntry(
                pid=pid,
                ppid=ppid,
                cmdline=cmdline,
                create_time=now_ts - age_s,
                cgroup=cgroup,
                proc_root=proc_root,
            )
        )
    return entries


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
    proc_root: Path = Path("/proc"),
    now_ts: float | None = None,
    kill_wait_s: float = KILL_WAIT_S,
) -> list[dict[str, Any]]:
    """Terminate read/fetch-only `git` children of Paseo older than `max_age_s`.

    Never kills write/history-changing subcommands (`commit`, `merge`, `rebase`, `push`, etc.).
    Uses `psutil` when installed and falls back cleanly to pure-stdlib Linux `/proc` scanning.
    """
    now = float(now_ts if now_ts is not None else time.time())
    if proc_iter is not None:
        candidates = proc_iter
    elif Path(proc_root) != Path("/proc"):
        candidates = _iter_linux_proc(Path(proc_root), now)
    else:
        try:
            import psutil as psutil_mod  # type: ignore[no-redef]
        except ImportError:
            candidates = _iter_linux_proc(Path(proc_root), now)
        else:
            candidates = psutil_mod.process_iter(["pid", "name", "cmdline", "create_time"])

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
