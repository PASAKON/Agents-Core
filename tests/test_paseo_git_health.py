"""Unit tests for Paseo reboot, stuck git queue reaper, org-postgres bridge healer, and timeline bloat guard."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from tools import paseo_git_health, ph_cortex_guard

ROOT = Path(__file__).resolve().parent.parent


class _FakeProc:
    def __init__(
        self,
        *,
        pid: int,
        cmdline: list[str],
        create_time: float,
        cgroup: str = "",
        parent_cmdlines: list[list[str]] | None = None,
        survive_terminate: bool = False,
    ) -> None:
        self.pid = pid
        self.info = {
            "pid": pid,
            "name": cmdline[0] if cmdline else "",
            "cmdline": list(cmdline),
            "create_time": create_time,
            "cgroup": cgroup,
        }
        self._parents = [SimpleNamespace(cmdline=lambda c=c: c) for c in (parent_cmdlines or [])]
        self._survive_terminate = survive_terminate
        self.terminated = False
        self.killed = False

    def cmdline(self) -> list[str]:
        return list(self.info["cmdline"])

    def create_time(self) -> float:
        return float(self.info["create_time"])

    def parents(self) -> list[Any]:
        return list(self._parents)

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        if self._survive_terminate and not self.killed:
            raise TimeoutError("still alive")
        return 0

    def is_running(self) -> bool:
        return self._survive_terminate and not self.killed

    def kill(self) -> None:
        self.killed = True


def test_reap_stuck_paseo_git_kills_only_old_readonly_paseo_children() -> None:
    now = 1_800_000_000.0
    cg_paseo = "0::/system.slice/mooniex-paseo.service\n"
    cg_other = "0::/user.slice/org-tmux.scope\n"

    old_fetch = _FakeProc(
        pid=101,
        cmdline=["/usr/bin/git", "-C", "/opt/repo", "fetch", "origin"],
        create_time=now - 300.0,
        cgroup=cg_paseo,
        survive_terminate=True,
    )
    old_status = _FakeProc(
        pid=102,
        cmdline=["git", "-c", "core.quotepath=false", "status", "--porcelain"],
        create_time=now - 180.0,
        cgroup=cg_other,
        parent_cmdlines=[["/opt/mooniex-paseo/node22/bin/node", "/opt/mooniex-paseo/app/node_modules/@getpaseo/cli/bin/paseo", "daemon", "run"]],
    )
    young_fetch = _FakeProc(
        pid=103,
        cmdline=["git", "fetch", "origin"],
        create_time=now - 45.0,
        cgroup=cg_paseo,
    )
    outside_fetch = _FakeProc(
        pid=104,
        cmdline=["git", "fetch", "origin"],
        create_time=now - 999.0,
        cgroup=cg_other,
    )
    old_push = _FakeProc(
        pid=105,
        cmdline=["git", "push", "origin", "main"],
        create_time=now - 999.0,
        cgroup=cg_paseo,
    )
    old_commit = _FakeProc(
        pid=106,
        cmdline=["git", "commit", "-m", "hi"],
        create_time=now - 999.0,
        cgroup=cg_paseo,
    )
    old_merge = _FakeProc(
        pid=107,
        cmdline=["git", "merge", "origin/main"],
        create_time=now - 999.0,
        cgroup=cg_paseo,
    )
    old_rebase = _FakeProc(
        pid=108,
        cmdline=["git", "rebase", "origin/main"],
        create_time=now - 999.0,
        cgroup=cg_paseo,
    )
    procs = [old_fetch, old_status, young_fetch, outside_fetch, old_push, old_commit, old_merge, old_rebase]

    dry = paseo_git_health.reap_stuck_paseo_git(max_age_s=120.0, dry_run=True, proc_iter=procs, now_ts=now)
    assert [r["pid"] for r in dry] == [101, 102]
    assert all(r["dry_run"] is True and r["killed"] is False for r in dry)
    assert not old_fetch.terminated and not old_status.terminated

    reaped = paseo_git_health.reap_stuck_paseo_git(
        max_age_s=120.0,
        dry_run=False,
        proc_iter=procs,
        now_ts=now,
        kill_wait_s=0.01,
    )
    by_pid = {r["pid"]: r for r in reaped}
    assert set(by_pid.keys()) == {101, 102}
    assert by_pid[101]["killed"] is True and by_pid[101]["escalated_sigkill"] is True
    assert old_fetch.terminated and old_fetch.killed
    assert by_pid[102]["killed"] is True and by_pid[102]["escalated_sigkill"] is False
    assert old_status.terminated and not old_status.killed
    for untouched in (young_fetch, outside_fetch, old_push, old_commit, old_merge, old_rebase):
        assert not untouched.terminated and not untouched.killed


def test_ensure_org_postgres_bridge_reconnects_empty_and_skips_attached() -> None:
    calls: list[list[str]] = []

    def fake_empty(cmd: list[str], **_: Any) -> Any:
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "inspect"]:
            return SimpleNamespace(returncode=0, stdout="true|{}\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    dry = paseo_git_health.ensure_org_postgres_bridge(dry_run=True, runner=fake_empty)
    assert dry["healed"] is False and dry["would_heal"] is True
    assert len(calls) == 1

    healed = paseo_git_health.ensure_org_postgres_bridge(dry_run=False, runner=fake_empty)
    assert healed["healed"] is True and healed["ok"] is True
    assert calls[1:] == [
        ["docker", "inspect", "-f", "{{json .State.Running}}|{{json .NetworkSettings.Networks}}", "org-postgres"],
        ["docker", "network", "connect", "bridge", "org-postgres"],
        ["docker", "restart", "org-postgres"],
    ]

    attached_calls: list[list[str]] = []

    def fake_attached(cmd: list[str], **_: Any) -> Any:
        attached_calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout='true|{"bridge":{"IPAddress":"172.17.0.2"}}\n', stderr="")

    ok = paseo_git_health.ensure_org_postgres_bridge(dry_run=False, runner=fake_attached)
    assert ok["healed"] is False and ok["ok"] is True and ok["networks"] == ["bridge"]
    assert len(attached_calls) == 1

    def fake_missing_docker(cmd: list[str], **_: Any) -> Any:
        raise FileNotFoundError("docker")

    miss = paseo_git_health.ensure_org_postgres_bridge(runner=fake_missing_docker)
    assert miss["healed"] is False and miss["ok"] is False and miss["reason"] == "docker_not_found"


def test_contabo_sh_includes_tmux_anchor_and_git_hang_prevention() -> None:
    script_path = ROOT / "scripts" / "paseo" / "contabo.sh"
    assert subprocess.run(["bash", "-n", str(script_path)], capture_output=True, text=True).returncode == 0
    txt = script_path.read_text(encoding="utf-8")
    for needle in (
        "mooniex-tmux-anchor.service",
        "After=network-online.target tailscaled.service $ANCHOR_NAME",
        "Wants=network-online.target $ANCHOR_NAME",
        "systemctl enable --now \"$ANCHOR_NAME\"",
        "Environment=GIT_TERMINAL_PROMPT=0",
        "Environment=GIT_ASKPASS=/bin/false",
        "Environment=GIT_HTTP_LOW_SPEED_LIMIT=1000",
        "Environment=GIT_HTTP_LOW_SPEED_TIME=15",
        "ConnectTimeout=10",
    ):
        assert needle in txt, needle


def test_ph_cortex_guard_rotates_on_timeline_bytes_when_idle(tmp_path: Path) -> None:
    locks = tmp_path / "state" / "locks"
    brain = tmp_path / "brain"
    sid = "19240a71"
    conv_id = "conv-bloat-1111-2222-3333-444444444444"
    locks.mkdir(parents=True, exist_ok=True)
    (locks / f"project_head-{sid}.paseo").write_text("11111111-2222-3333-4444-555555555555\n", encoding="utf-8")
    (locks / f"project_head-{sid}.project").write_text("CtoDesk\n", encoding="utf-8")
    (locks / f"project_head-{sid}.agy_conv").write_text(
        json.dumps({"conversation_id": conv_id}) + "\n", encoding="utf-8"
    )
    logs = brain / conv_id / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "transcript.jsonl").write_text('{"step_index": 12}\n', encoding="utf-8")
    (logs / "transcript_full.jsonl").write_text("x" * 2048, encoding="utf-8")

    idle = ph_cortex_guard.inspect_ph(
        sid,
        locks_dir=locks,
        brain_dir=brain,
        threshold=2800,
        max_timeline_bytes=1024,
        inspect_fn=lambda aid: {"id": aid, "status": "idle", "archived": False},
    )
    assert idle["action_needed"] == "proactive_rotate"
    assert "proactive_timeline_bytes" in idle["reason"]
    assert idle["timeline_bytes"] == 2048

    busy = ph_cortex_guard.inspect_ph(
        sid,
        locks_dir=locks,
        brain_dir=brain,
        threshold=2800,
        max_timeline_bytes=1024,
        inspect_fn=lambda aid: {"id": aid, "status": "running", "archived": False},
    )
    assert busy["action_needed"] == "none"
    assert "above_threshold_but_busy" in busy["reason"]


def _write_fake_proc(
    proc_root: Path,
    *,
    pid: int,
    ppid: int,
    comm: str,
    state: str = "S",
    starttime_ticks: int,
    cmdline: list[str],
    cgroup: str = "",
) -> None:
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    # Fields after ')': 0=state, 1=ppid, ..., 19=starttime (18 filler zeros at indices 2..19 before starttime)
    rest = [state, str(ppid)] + ["0"] * 17 + [str(starttime_ticks)]
    (pdir / "stat").write_text(f"{pid} ({comm}) {' '.join(rest)}\n", encoding="utf-8")
    (pdir / "cmdline").write_bytes(("\0".join(cmdline) + "\0").encode("utf-8"))
    (pdir / "cgroup").write_text(cgroup, encoding="utf-8")


def test_proc_fallback_reaps_without_psutil_and_parses_parenthesized_comm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(os, "sysconf", lambda name: 100 if name == "SC_CLK_TCK" else 0)

    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    (proc_root / "uptime").write_text("1000.00 500.00\n", encoding="utf-8")
    cg_paseo = "0::/system.slice/mooniex-paseo.service\n"
    cg_other = "0::/user.slice/org-tmux.scope\n"

    # Paseo parent daemon for parent-walk test
    _write_fake_proc(
        proc_root,
        pid=200,
        ppid=1,
        comm="node",
        starttime_ticks=100,
        cmdline=["/opt/mooniex-paseo/node22/bin/node", "/opt/mooniex-paseo/app/node_modules/@getpaseo/cli/bin/paseo", "daemon", "run"],
        cgroup=cg_other,
    )
    # Old fetch inside Paseo cgroup with spaces & nested parens in comm (age = 1000 - 700 = 300s)
    _write_fake_proc(
        proc_root,
        pid=1234,
        ppid=100,
        comm="git (fetch)",
        starttime_ticks=70000,
        cmdline=["/usr/bin/git", "-C", "/opt/repo", "fetch", "origin"],
        cgroup=cg_paseo,
    )
    # Old status NOT in Paseo cgroup, child of Paseo daemon pid 200 (age = 1000 - 800 = 200s)
    _write_fake_proc(
        proc_root,
        pid=1235,
        ppid=200,
        comm="git",
        starttime_ticks=80000,
        cmdline=["git", "status", "--porcelain"],
        cgroup=cg_other,
    )
    # Young fetch (age = 50s) -> must stay untouched
    _write_fake_proc(
        proc_root,
        pid=1236,
        ppid=200,
        comm="git",
        starttime_ticks=95000,
        cmdline=["git", "fetch", "origin"],
        cgroup=cg_paseo,
    )
    # Write commands (age = 500s) -> must stay untouched
    for wpid, sub in ((1237, "commit"), (1238, "merge"), (1239, "push")):
        _write_fake_proc(
            proc_root,
            pid=wpid,
            ppid=200,
            comm="git",
            starttime_ticks=50000,
            cmdline=["git", sub],
            cgroup=cg_paseo,
        )

    assert paseo_git_health._parse_proc_stat((proc_root / "1234" / "stat").read_text()) == ("S", 100, 70000)

    signals_sent: list[tuple[int, int]] = []
    alive: set[int] = {200, 1234, 1235, 1236, 1237, 1238, 1239}

    def fake_kill(pid: int, sig: int) -> None:
        if pid not in alive:
            raise ProcessLookupError(pid)
        if sig == 0:
            return
        signals_sent.append((pid, sig))
        if sig == signal.SIGTERM and pid == 1235:
            alive.discard(pid)
        elif sig == signal.SIGKILL:
            alive.discard(pid)

    monkeypatch.setattr(os, "kill", fake_kill)

    reaped = paseo_git_health.reap_stuck_paseo_git(
        max_age_s=120.0,
        dry_run=False,
        proc_root=proc_root,
        now_ts=1_800_000_000.0,
        kill_wait_s=0.01,
    )
    by_pid = {r["pid"]: r for r in reaped}
    assert set(by_pid.keys()) == {1234, 1235}
    assert by_pid[1234]["killed"] is True and by_pid[1234]["escalated_sigkill"] is True
    assert by_pid[1234]["age_s"] == 300.0
    assert by_pid[1235]["killed"] is True and by_pid[1235]["escalated_sigkill"] is False
    assert (1234, signal.SIGTERM) in signals_sent and (1234, signal.SIGKILL) in signals_sent
    assert (1235, signal.SIGTERM) in signals_sent
    assert not any(pid in {1236, 1237, 1238, 1239} for pid, _ in signals_sent)


def test_proc_fallback_missing_proc_and_zombie_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert paseo_git_health.reap_stuck_paseo_git(proc_root=tmp_path / "missing-proc") == []

    # Zombie counts as not running; ProcessLookupError maps to NoSuchProcess
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    _write_fake_proc(proc_root, pid=555, ppid=1, comm="git", state="Z", starttime_ticks=10, cmdline=["git", "fetch"])
    entry = paseo_git_health._ProcEntry(
        pid=555, ppid=1, cmdline=["git", "fetch"], create_time=0.0, cgroup="", proc_root=proc_root
    )
    monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    assert entry.is_running() is False
    assert entry.wait(timeout=0.05) == 0

    def raise_gone(pid: int, sig: int) -> None:
        raise ProcessLookupError(pid)

    monkeypatch.setattr(os, "kill", raise_gone)
    with pytest.raises(paseo_git_health.NoSuchProcess):
        entry.terminate()
