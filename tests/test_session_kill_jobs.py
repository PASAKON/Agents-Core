"""scripts/session-kill.sh ends the session's jobs too, as its last step."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STOP = "systemctl stop --no-block orgjobs-cmo_1a2b3c4d.slice"


def _kill(tmp_path: Path, inside: bool, **extra: str) -> list[str]:
    """Run the script on cmo-1a2b3c4d with stand-ins; returns the tmux and systemctl calls in order."""
    (tmp_path / "scripts" / "hub").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "session-kill.sh", tmp_path / "scripts")
    (tmp_path / "scripts" / "hub" / "org-python.sh").write_text("exit 0\n")
    (tmp_path / "bin").mkdir()
    log = tmp_path / "log"
    for name in ("tmux", "systemctl", "osascript", "python3"):
        exe = tmp_path / "bin" / name
        exe.write_text(f'#!/bin/bash\ncase "$1" in display-message) echo cmo-1a2b3c4d ;; '
                       f'kill-session|stop) echo "{name} $*" >>"{log}" ;; esac\n')
        exe.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "ORG_KEEP_JOBS")}
    env.update(PATH=f"{tmp_path}/bin:{env['PATH']}", TMPDIR=str(tmp_path), **extra)
    if inside:
        env["TMUX"] = "/tmp/x,1,0"
    r = subprocess.run(["bash", str(tmp_path / "scripts" / "session-kill.sh"), "--delay", "0", "cmo-1a2b3c4d"],
                       env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    time.sleep(1 if inside else 0)  # a session that ends itself does it in the background
    return log.read_text().splitlines()


@pytest.mark.parametrize("inside", [False, True])
def test_jobs_end_after_the_session(tmp_path, inside):
    assert _kill(tmp_path, inside) == ["tmux kill-session -t cmo-1a2b3c4d", STOP]


@pytest.mark.parametrize("inside", [False, True])
def test_a_restart_keeps_the_job_that_brings_the_session_back(tmp_path, inside):
    assert _kill(tmp_path, inside, ORG_KEEP_JOBS="1") == ["tmux kill-session -t cmo-1a2b3c4d"]
    assert "ORG_KEEP_JOBS=1 bash" in (ROOT / "scripts" / "session-restart.sh").read_text()
