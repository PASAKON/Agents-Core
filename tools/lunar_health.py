#!/usr/bin/env python3
"""Health check for LuNar's TikTok browser (port 9282) and LuNar's own stuck Python jobs.

HOW THE 9282 CHROME IS STARTED (looked up on Contabo, 2026-12-22)
  It is a MoonieX Console "Browser Home" with the id `tiktok-bl`:
    /opt/MoonieXHQ/Projects/MoonieX/Console/data/browser-homes/tiktok-bl/{home.json,pid,profile}
  home.json names port 9282. The normal start and stop, run in the Console repo, are
    node scripts/relay-home.mjs launch tiktok-bl
    node scripts/relay-home.mjs quit tiktok-bl
  (flags from `homeFlags()` in src/relay/homes.js; profile = the folder above). The browser that
  was running that day had not been started by `launch`: its command line carried those flags with
  a different start URL, and the home's `pid` file named an older, dead process. The Console then
  takes the home for stopped, so `quit` would not have stopped it.
  A restart here therefore finds the browser by its own command line (debugging port AND profile
  folder), stops that one process, and starts the same command line again, which keeps the
  profile. Only when no such browser is running does it use `relay-home.mjs launch`.

WHAT COUNTS AS A LUNAR JOB
  All of these at once: run by the org venv's python; the command line is exactly
  `<repo>/tools/bl_comment_reply.py ...` or `-m tools.bl_dm defense|followup|offense ...`; and the
  process sits in the cgroup of org-lunar-gateway.service, which starts the jobs. A run started by
  hand, a tmux pane and another service's process are in other cgroups and are never matched.
  The gateway itself has another command line.

MODES
  Report only by default. `--act` restarts the browser (after 2 failed checks in a row) and stops
  jobs older than 30 minutes. Exit 0 = healthy, 1 = something was found.
  A timer that runs `--act` must let the browser outlive it: the restart starts it in its own
  systemd scope when `systemd-run` is available.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

ROOT = Path(__file__).resolve().parent.parent
LIVE_ROOT = Path("/opt/MoonieXHQ/Agents/Core")
CONSOLE = Path("/opt/MoonieXHQ/Projects/MoonieX/Console")
PORT = 9282
HOME_ID = "tiktok-bl"
PROFILE = CONSOLE / "data" / "browser-homes" / HOME_ID / "profile"
JOB_UNIT = "org-lunar-gateway.service"
MAX_JOB_AGE_S = 30 * 60
FAILS_BEFORE_RESTART = 2
STOP_WAIT_S = 15.0
DM_JOBS = ("defense", "followup", "offense")


@dataclass(frozen=True)
class Proc:
    pid: int
    argv: tuple[str, ...]
    age_s: float
    cgroup: str
    start_ticks: int = 0


def list_processes(proc_root: Path = Path("/proc")) -> list[Proc]:
    ticks = os.sysconf("SC_CLK_TCK")
    uptime = float((proc_root / "uptime").read_text().split()[0])
    out: list[Proc] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
            if not raw:
                continue
            argv = tuple(raw.rstrip(b"\0").decode("utf-8", "replace").split("\0"))
            # field 22 of stat; the fields after the last ")" start at field 3
            start = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[19])
            cgroup = (entry / "cgroup").read_text().strip().splitlines()[-1].split(":", 2)[-1]
        except (OSError, ValueError, IndexError):
            continue                                    # gone while we were reading it
        out.append(Proc(int(entry.name), argv, uptime - start / ticks, cgroup, start))
    return out


def is_lunar_job(p: Proc, root: Path = LIVE_ROOT) -> bool:
    a = p.argv
    if len(a) < 2 or a[0] not in (str(root / ".venv/bin/python"), str(root / ".venv/bin/python3")):
        return False
    if p.cgroup.rsplit("/", 1)[-1] != JOB_UNIT:
        return False
    if a[1] == str(root / "tools" / "bl_comment_reply.py"):
        return True
    return len(a) >= 4 and a[1:3] == ("-m", "tools.bl_dm") and a[3] in DM_JOBS


def is_lunar_browser(p: Proc) -> bool:
    """The browser's main process: this port and this profile, and not one of its children."""
    a = p.argv
    return (f"--remote-debugging-port={PORT}" in a and f"--user-data-dir={PROFILE}" in a
            and not any(x.startswith("--type=") for x in a))


def chrome_answers(port: int = PORT, timeout: float = 15.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            return bool(json.load(r).get("Browser"))
    except Exception:
        return False


def _read_fails(path: Path) -> int:
    try:
        return int(json.loads(path.read_text()).get("chrome_fails", 0))
    except (OSError, ValueError, AttributeError, TypeError):
        return 0


def _write_fails(path: Path, fails: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"chrome_fails": fails}))
    os.replace(tmp, path)


def stop_process(p: Proc, *, lister: Callable[[], list[Proc]], kill: Callable[[int, int], None],
                 sleep: Callable[[float], None], wait_s: float = STOP_WAIT_S) -> bool:
    """SIGTERM, then SIGKILL. The process is matched again before each signal, so a reused pid
    is never signalled."""
    def alive() -> bool:
        return any(q.pid == p.pid and q.start_ticks == p.start_ticks and q.argv == p.argv for q in lister())

    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not alive():
            return True
        try:
            kill(p.pid, sig)
        except ProcessLookupError:
            return True
        waited = 0.0
        while waited < wait_s and alive():
            sleep(1.0)
            waited += 1.0
    return not alive()


def start_command(argv: Sequence[str] | None) -> tuple[list[str], str | None]:
    """(command, cwd) that starts the browser with the same profile."""
    if not argv:
        return ["node", "scripts/relay-home.mjs", "launch", HOME_ID], str(CONSOLE)
    cmd = list(argv)
    if shutil.which("systemd-run") and os.geteuid() == 0:
        cmd = ["systemd-run", "--scope", "--collect", "--quiet", "--", *cmd]
    return cmd, None


def spawn_detached(cmd: list[str], cwd: str | None) -> None:
    subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def run_check(state_file: Path, *, act: bool = False, probe: Callable[[], bool] = chrome_answers,
              lister: Callable[[], list[Proc]] = list_processes,
              kill: Callable[[int, int], None] = os.kill,
              spawn: Callable[[list[str], str | None], None] = spawn_detached,
              sleep: Callable[[float], None] = time.sleep, root: Path = LIVE_ROOT) -> dict[str, Any]:
    answers = probe()
    fails = 0 if answers else _read_fails(state_file) + 1
    _write_fails(state_file, fails)
    chrome: dict[str, Any] = {"port": PORT, "answers": answers, "failed_in_a_row": fails,
                              "restart_wanted": fails >= FAILS_BEFORE_RESTART, "restart": "not needed"}
    if chrome["restart_wanted"]:
        running = [p for p in lister() if is_lunar_browser(p)]
        if not act:
            chrome["restart"] = "wanted (report only)"
        elif len(running) > 1:
            chrome["restart"] = f"not done: {len(running)} browsers match, a person has to look"
        elif running and not stop_process(running[0], lister=lister, kill=kill, sleep=sleep):
            chrome["restart"] = f"not done: browser pid {running[0].pid} did not stop"
        else:
            try:
                spawn(*start_command(running[0].argv if running else None))
                chrome["restart"] = "started again with the same profile"
                _write_fails(state_file, 0)             # two new failures before another restart
            except OSError as exc:
                chrome["restart"] = f"start failed: {type(exc).__name__}"

    old_jobs = []
    for p in lister():
        if not is_lunar_job(p, root) or p.age_s <= MAX_JOB_AGE_S:
            continue
        row = {"pid": p.pid, "age_min": round(p.age_s / 60), "command": " ".join(p.argv[1:4])}
        if act:
            row["stopped"] = stop_process(p, lister=lister, kill=kill, sleep=sleep)
        old_jobs.append(row)
    return {"ok": answers and not old_jobs, "act": act, "chrome": chrome, "old_jobs": old_jobs}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--act", action="store_true", help="restart the browser / stop old jobs (default: report)")
    ap.add_argument("--state-file", type=Path, default=ROOT / "state" / "lunar-health.json",
                    help="where the count of failed checks is kept")
    args = ap.parse_args(argv)
    report = run_check(args.state_file, act=args.act)
    print(json.dumps(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
