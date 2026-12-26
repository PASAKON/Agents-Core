"""scripts/lib/job-scope.sh: a session's jobs have a memory limit of their own.

The last test uses the real kernel limits, so it needs Linux, systemd and root or passwordless
sudo (GitHub's runner has them); elsewhere it is skipped.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "lib" / "job-scope.sh"
SNAP = "source /x/shell-snapshots/none.sh 2>/dev/null || true; "


def _bin(tmp_path: Path, **scripts: str) -> dict:
    d = tmp_path / "bin"
    d.mkdir()
    for name, body in scripts.items():
        (d / name.replace("_", "-")).write_text("#!/bin/bash\n" + body)
        (d / name.replace("_", "-")).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ORG_JOB", "CLAUDE_CODE_SHELL"))}
    env.update(PATH=f"{d}:{env['PATH']}", LOG=str(tmp_path / "log"), TMPDIR=str(tmp_path))
    return env


RUNS = 'echo "$@" >>"$LOG"\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n'


def _job(env: dict, command: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(SCRIPT), command], env=env, capture_output=True, text=True, timeout=30)


def test_bash_command_runs_in_the_slice_and_keeps_output_and_exit_code(tmp_path):
    env = _bin(tmp_path, systemd_run=RUNS) | {"ORG_JOB_SLICE": "orgjobs-cmo_1.slice"}
    r = _job(env, SNAP + "echo \"it's $((1 + 1))\"; exit 7")
    assert (r.returncode, r.stdout, r.stderr) == (7, "it's 2\n", "")
    # Without a description systemd writes the command line, private data included, to the journal.
    assert "--slice=orgjobs-cmo_1.slice --description=org job cmo_1 -- " in (tmp_path / "log").read_text()


def test_hooks_and_mcp_servers_stay_in_the_session(tmp_path):
    env = _bin(tmp_path, systemd_run=RUNS) | {"ORG_JOB_SLICE": "orgjobs-cmo_1.slice"}
    assert _job(env, "echo hook; exit 2").returncode == 2
    assert not (tmp_path / "log").exists()


def test_a_command_runs_once_without_a_limit_when_systemd_run_fails(tmp_path):
    env = _bin(tmp_path, systemd_run="exit 1\n") | {"ORG_JOB_SLICE": "orgjobs-cmo_1.slice"}
    r = _job(env, SNAP + f"echo x >>{tmp_path}/ran; exit 5")
    assert r.returncode == 5 and "without its own memory limit" in r.stderr
    assert (tmp_path / "ran").read_text() == "x\n"


@pytest.mark.parametrize("flag,systemctl,on", [("0", "exit 0", False), ("1", "exit 1", False), ("1", "exit 0", True)])
def test_setup_only_with_the_flag_and_a_working_slice(tmp_path, flag, systemctl, on):
    env = _bin(tmp_path, systemd_run=RUNS, id="echo 0\n", systemctl=f'echo "$@" >>"$LOG"\n{systemctl}\n')
    out = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; org_flag() {{ [ "{flag}" = 1 ]; }}; . "{SCRIPT}"; '
         'job_scope_setup cmo 1a2b3c4d; echo "${CLAUDE_CODE_SHELL_PREFIX:-off} ${ORG_JOB_SLICE:-off}"'],
        env=env, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0
    assert out.stdout.strip() == (f"{SCRIPT} orgjobs-cmo_1a2b3c4d.slice" if on else "off off")
    if on:
        assert "MemoryMax=2048M MemorySwapMax=512M" in (tmp_path / "log").read_text()


def _root() -> list[str] | None:
    if not Path("/run/systemd/system").is_dir() or not shutil.which("systemd-run"):
        return None
    if os.geteuid() == 0:
        return []
    ok = shutil.which("sudo") and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0
    return ["sudo", "-n"] if ok else None


HOG = """python3 -c '
import sys, time
held = []
for _ in range({mb}):
    held.append(bytearray(b"x" * 1048576))
open("{mark}", "w").close()
time.sleep({hold})'"""


@pytest.mark.skipif(_root() is None, reason="needs Linux with systemd and root")
def test_real_limits_the_biggest_job_dies_and_the_room_keeps_answering(tmp_path):
    root, sid = _root(), uuid.uuid4().hex[:8]
    slice_, room = f"orgjobs-test_{sid}.slice", f"org-test-{sid}"
    ticks = tmp_path / "ticks"

    def run(*cmd: str, **kw):
        return subprocess.run([*root, *cmd], capture_output=True, text=True, timeout=90, **kw)

    def job(command: str) -> subprocess.Popen:
        return subprocess.Popen([*root, "env", f"ORG_JOB_SLICE={slice_}", str(SCRIPT), SNAP + command],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def wait_for(path: Path) -> None:
        end = time.monotonic() + 40
        while not path.exists():
            assert time.monotonic() < end, f"{path.name} never appeared"
            time.sleep(0.1)

    done = run("systemctl", "set-property", "--runtime", slice_, "MemoryMax=300M", "MemorySwapMax=0")
    assert done.returncode == 0, done.stderr
    procs = []
    try:
        # The room has less memory than one job uses: a job inside it would throttle it.
        procs.append(subprocess.Popen(
            [*root, "systemd-run", "--scope", "--quiet", "--collect", "--unit", room, "-p", "MemoryHigh=60M",
             "-p", "MemoryMax=100M", "--", "bash", "-c", f"while sleep 0.1; do echo t >>{ticks}; done"]))
        wait_for(ticks)
        # Far below half the limit: the kernel kills the biggest process, which must be the other one.
        small = job(HOG.format(mb=70, mark=tmp_path / "small", hold=30))
        procs.append(small)
        wait_for(tmp_path / "small")
        cgroup = run("systemctl", "show", "-p", "MemoryCurrent", "--value", slice_).stdout.strip()
        assert int(cgroup) > 65 * 1048576, "the job is not counted in the slice"
        before = ticks.read_text().count("t")
        big = job(HOG.format(mb=600, mark=tmp_path / "big", hold=30))
        procs.append(big)
        assert big.wait(timeout=60) != 0
        assert not (tmp_path / "big").exists(), "the job got more than its limit"
        time.sleep(1)
        assert ticks.read_text().count("t") >= before + 5, "the room stopped answering"
        assert run("systemctl", "is-active", f"{room}.scope").stdout.strip() == "active"
        assert small.poll() is None, "the smaller job died too"
        run("journalctl", "--sync")
        log = run("journalctl", "-b", "--no-pager", "-o", "cat", "_PID=1").stdout
        assert f"org job test_{sid}" in log and "bytearray" not in log, "systemd logged the command"
    finally:
        run("systemctl", "stop", f"{room}.scope", slice_)
        for p in procs:
            p.wait(timeout=30)
