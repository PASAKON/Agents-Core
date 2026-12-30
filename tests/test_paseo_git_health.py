"""Unit tests for Paseo reboot, stuck git queue reaper, org-postgres bridge healer, and timeline bloat guard."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any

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
