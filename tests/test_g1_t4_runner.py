"""Offline unit tests for tools/g1_t4_runner.py safety guards (zero Colab calls, 0 CU)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import g1_t4_runner as t4  # noqa: E402


def _cp(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_refuses_when_active_assignments_nonzero(tmp_path: Path):
    calls: list[list[str]] = []

    def fake(args, **_kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 8.90\nActive assignments: 1\n")
        return _cp("No active sessions found on server.\n")

    res = t4.run_t4([], tmp_path, runner=fake, sleep_fn=lambda _s: None, tail_wait_s=0)
    assert res["ok"] is False and res["exit_code"] == 3
    assert all(c[0] != "new" for c in calls)


def test_refuses_non_t4_and_deletes_only_its_own_runtime(tmp_path: Path):
    calls: list[list[str]] = []

    def fake(args, **_kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if any(c[0] == "new" for c in calls):
                return _cp("[my-t4] ep-ours | Hardware: L4 | Shape: std | Variant: GPU\n")
            return _cp("No active sessions found on server.\n")
        return _cp("")

    res = t4.run_t4([], tmp_path, runner=fake, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4")
    assert res["ok"] is False and res["exit_code"] == 4
    assert res["runtime_deleted"] is True
    assert ["stop", "-s", "my-t4"] in calls
    assert all(c[0] != "upload" and c[0] != "exec" for c in calls)


def test_deletes_runtime_on_error_and_flags_drop_over_0_1_cu(tmp_path: Path):
    calls: list[list[str]] = []
    usage_n = {"n": 0}
    clip = tmp_path / "S3.mp4"
    clip.write_bytes(b"fake")

    def fake(args, **_kw):
        calls.append(args)
        if args[0] == "usage":
            usage_n["n"] += 1
            bal = "2499.86" if usage_n["n"] == 1 else "2499.50"
            return _cp(f"Current balance: {bal}\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if any(c[0] == "new" for c in calls):
                return _cp("[my-t4] ep-123 | Hardware: T4 | Shape: std | Variant: GPU\n")
            return _cp("No active sessions found on server.\n")
        if args[0] == "exec" and "g1_t4_remote.py" in (_kw.get("stdin") or ""):
            return _cp("boom", returncode=1)
        if args[0] == "stop":
            return _cp("", returncode=1)  # force endpoint fallback
        return _cp("")

    unassigned: list[str] = []
    res = t4.run_t4(
        [clip], tmp_path / "out", runner=fake,
        unassign_fn=lambda ep: (unassigned.append(ep), True)[1],
        sleep_fn=lambda _s: None, tail_wait_s=180, session_name="my-t4",
    )
    assert res["ok"] is False
    assert res["runtime_deleted"] is True
    assert unassigned == ["ep-123"]
    assert res["balance_drop_cu"] == 0.36
    assert res["stop_over_0_1_cu"] is True


def test_happy_path_t4_only_and_cleans_up(tmp_path: Path):
    calls: list[list[str]] = []
    clip = tmp_path / "S2.mp4"
    clip.write_bytes(b"fake")

    def fake(args, **_kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if any(c[0] == "new" for c in calls):
                return _cp("[my-t4] ep-ok | Hardware: T4 | Shape: std | Variant: GPU\n")
            return _cp("No active sessions found on server.\n")
        if args[0] == "download":
            Path(args[-1]).write_text('{"ok": true}\n', encoding="utf-8")
        return _cp("ok")

    res = t4.run_t4([clip], tmp_path / "out", runner=fake, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4")
    assert res["ok"] is True and res["exit_code"] == 0
    assert res["runtime_deleted"] is True
    assert res["balance_drop_cu"] == 0.0
    assert ["new", "-s", "my-t4", "--gpu", "T4"] in calls
    assert ["stop", "-s", "my-t4"] in calls
