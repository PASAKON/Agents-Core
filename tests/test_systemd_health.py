"""Regression tests for tools/systemd_health.py, exness hub wait, paseo wake, and worktree guards."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import db as db_mod  # noqa: E402
from lib import db_pg as db_pg_mod  # noqa: E402
from tools import disk_steward as ds  # noqa: E402
from tools import exness_group_bind as ex_bind  # noqa: E402
from tools import gc_stale_tasks as gc  # noqa: E402
from tools import paseo_ph  # noqa: E402
from tools import systemd_health as sh  # noqa: E402
from tools import worktree as wt_mod  # noqa: E402


def _make_locked_worktree(tmp_path: Path, name: str = "spend-guard-deploy", reason: str = "systemd deploy tree") -> Path:
    wt = tmp_path / "worktrees" / name
    wt.mkdir(parents=True)
    gitdir = tmp_path / "repo-git" / "worktrees" / name
    gitdir.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    (gitdir / "locked").write_text(reason + "\n", encoding="utf-8")
    return wt


def test_parse_unit_paths_handles_wrappers_dropins_reset_and_specifiers() -> None:
    base = """
[Service]
WorkingDirectory=-/opt/MoonieXHQ/Agents/Core/optional-missing
ExecStart=/bin/bash /opt/MoonieXHQ/Agents/Core/scripts/hub/with-org-db-env.sh \\
  /opt/MoonieXHQ/Agents/Core/.venv/bin/python \\
  /opt/MoonieXHQ/Agents/Core/worktrees/spend-guard-deploy/tools/spend_guard.py timer --flag=/opt/MoonieXHQ/cfg.yaml
"""
    dropin = """
[Service]
WorkingDirectory=/opt/MoonieXHQ/Agents/Core
ExecStart=
ExecStart=/usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/ok.py %h/ignored /run/dynamic.sock
"""
    paths = sh.parse_unit_paths([base, dropin])
    assert "/opt/MoonieXHQ/Agents/Core/optional-missing" not in paths
    assert "/opt/MoonieXHQ/Agents/Core/worktrees/spend-guard-deploy/tools/spend_guard.py" not in paths
    assert paths == [
        "/opt/MoonieXHQ/Agents/Core",
        "/usr/bin/python3",
        "/opt/MoonieXHQ/Agents/Core/tools/ok.py",
    ]


def test_parse_unit_paths_skips_infisical_folders_and_docker_container_paths() -> None:
    infisical_unit = """
[Service]
ExecStart=/usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/infisical_setup.py run MoonieX-SomPong prod --as contabo --path /gmail-broker -- /usr/bin/python3 /opt/MoonieXHQ/Agents/Core/runners/gmail_broker.py
ExecStart=/usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/infisical_setup.py run MoonieX-SomPong prod --as contabo --path=/drive-share -- /usr/bin/python3 /opt/MoonieXHQ/Agents/Core/runners/share_broker.py
ExecStart=/usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/infisical_setup.py run Agents-Core prod --path /org-join -- /usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/join_api.py
ExecStart=/usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/infisical_setup.py run Agents-Core prod -p /node-token -- /usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/node_token_api.py
ExecStart=/usr/bin/python3 /opt/MoonieXHQ/Agents/Core/tools/infisical_setup.py run Org-Coo prod --path /gate -- /usr/bin/docker run --rm --env-file /opt/cfg/app.env -w /app -v /opt/host-a:/gmail-broker:ro --volume=/opt/host-b:/drive-share --mount type=bind,source=/opt/host-c,target=/gate --mount type=volume,src=pgdata,target=/var/lib/postgresql/data -v namedvol:/node-token myimg:latest /usr/local/bin/container-only /org-join
ExecStart=/usr/bin/docker restart org-postgres
"""
    paths = sh.parse_unit_paths([infisical_unit])
    for false_path in ("/gmail-broker", "/drive-share", "/gate", "/org-join", "/node-token", "/app", "/usr/local/bin/container-only", "/var/lib/postgresql/data"):
        assert false_path not in paths, f"unexpected false path: {false_path}"
    assert "/usr/bin/docker" in paths
    assert "/opt/cfg/app.env" in paths
    assert "/opt/host-a" in paths
    assert "/opt/host-b" in paths
    assert "/opt/host-c" in paths


def test_check_systemd_health_detects_missing_paths_failed_and_waiting_live_approved(tmp_path: Path) -> None:
    unit_dir = tmp_path / "systemd"
    unit_dir.mkdir()
    missing_script = tmp_path / "worktrees" / "spend-guard-deploy" / "tools" / "spend_guard.py"
    existing_bin = tmp_path / "python"
    existing_bin.write_text("", encoding="utf-8")

    (unit_dir / "spend-guard.service").write_text(
        f"[Service]\nWorkingDirectory={tmp_path}\nExecStart={existing_bin} {missing_script} timer\n",
        encoding="utf-8",
    )
    (unit_dir / "vendor-unrelated.service").write_text(
        "[Service]\nExecStart=/nonexistent/vendor-bin\n",
        encoding="utf-8",
    )

    def fake_run(cmd, **_kw):
        if cmd[:3] == ["systemctl", "list-units", "--state=failed"]:
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    "org-cgo-daily.service loaded failed failed CGO Pull\n"
                    "org-mpk-dm.service loaded failed failed MPK DM\n"
                    "org-mpk-comment-delta.service loaded failed failed MPK Comments\n"
                    "org-other-five.service loaded failed failed Real exit 5\n"
                    "org-wrong-rc.service loaded failed failed Wrong rc\n"
                    "ssh.service loaded failed failed SSH\n"
                ),
                stderr="",
            )
        if cmd[:4] == ["systemctl", "show", "-p", "ExecMainStatus"]:
            unit = cmd[-1]
            rc_map = {
                "org-mpk-dm.service": "5",
                "org-mpk-comment-delta.service": "5",
                "org-other-five.service": "5",
                "org-wrong-rc.service": "1",
                "org-cgo-daily.service": "1",
            }
            return SimpleNamespace(returncode=0, stdout=rc_map.get(unit, "1") + "\n", stderr="")
        if cmd[0] == "journalctl":
            unit = cmd[2]
            if unit in ("org-mpk-dm.service", "org-mpk-comment-delta.service", "org-wrong-rc.service"):
                return SimpleNamespace(returncode=0, stdout="/opt/state/LIVE_APPROVED is missing (it holds approval)\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="boom\n", stderr="")
        raise AssertionError(f"unexpected cmd: {cmd}")

    res = sh.check_systemd_health(unit_dir=unit_dir, deploy_dir=tmp_path / "empty-deploy", runner=fake_run, check_timers=False)
    assert res["ok"] is False
    keys = {f["key"] for f in res["findings"]}
    assert f"missing_path:spend-guard.service:{missing_script}" in keys
    assert "failed_unit:org-cgo-daily.service" in keys
    assert "failed_unit:org-other-five.service" in keys
    assert "failed_unit:org-wrong-rc.service" in keys
    assert "failed_unit:org-mpk-dm.service" not in keys
    assert "failed_unit:org-mpk-comment-delta.service" not in keys
    assert res["waiting_units"] == ["org-mpk-comment-delta.service", "org-mpk-dm.service"]
    assert not any("vendor-unrelated" in k or "ssh.service" in k for k in keys)


def test_check_stuck_timers_looks_twice_and_ignores_running_services() -> None:
    calls: dict[str, int] = {"timer": 0}

    def fake_run(cmd, **_kw):
        assert cmd[:2] == ["systemctl", "show"]
        if "NextElapseUSecRealtime" in cmd:
            calls["timer"] += 1
            if calls["timer"] == 1:
                stdout = "\n\n".join([
                    "Id=org-advisor-bridge-poll.timer\nUnitFileState=enabled\nActiveState=active\nSubState=waiting\nNextElapseUSecRealtime=n/a\nNextElapseUSecMonotonic=infinity\nTriggers=org-advisor-bridge-poll.service",
                    "Id=node-probe.timer\nUnitFileState=enabled\nActiveState=active\nSubState=waiting\nNextElapseUSecRealtime=n/a\nNextElapseUSecMonotonic=infinity\nTriggers=node-probe.service",
                    "Id=org-flake.timer\nUnitFileState=enabled\nActiveState=active\nSubState=waiting\nNextElapseUSecRealtime=n/a\nNextElapseUSecMonotonic=infinity\nTriggers=org-flake.service",
                    "Id=org-disabled.timer\nUnitFileState=disabled\nActiveState=active\nSubState=waiting\nNextElapseUSecRealtime=n/a\nNextElapseUSecMonotonic=infinity\nTriggers=org-disabled.service",
                ])
            else:
                stdout = "\n\n".join([
                    "Id=org-advisor-bridge-poll.timer\nUnitFileState=enabled\nActiveState=active\nSubState=waiting\nNextElapseUSecRealtime=n/a\nNextElapseUSecMonotonic=infinity\nTriggers=org-advisor-bridge-poll.service",
                    "Id=org-flake.timer\nUnitFileState=enabled\nActiveState=active\nSubState=waiting\nNextElapseUSecRealtime=Thu 2026-12-31 02:00:00 UTC\nNextElapseUSecMonotonic=infinity\nTriggers=org-flake.service",
                ])
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        return SimpleNamespace(
            returncode=0,
            stdout="\n\n".join([
                "Id=org-advisor-bridge-poll.service\nActiveState=inactive",
                "Id=node-probe.service\nActiveState=activating",
                "Id=org-flake.service\nActiveState=inactive",
            ]),
            stderr="",
        )

    sleeps: list[float] = []
    findings, err = sh.check_stuck_timers(
        ["org-advisor-bridge-poll.timer", "node-probe.timer", "org-flake.timer", "org-disabled.timer"],
        runner=fake_run,
        recheck_delay_s=2.0,
        sleep_fn=lambda s: sleeps.append(s),
    )
    assert err == ""
    assert sleeps == [2.0]
    assert [f["key"] for f in findings] == ["stuck_timer:org-advisor-bridge-poll.timer"]


def test_notify_findings_batches_one_letter_per_run_dedupes_and_realerts(tmp_path: Path) -> None:
    state_path = tmp_path / "alerts.json"
    sent: list[tuple[str, str]] = []

    assert sh.notify_findings([], state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True) == []
    assert sent == []

    batch = [
        {"key": "missing_path:spend-guard.service:/x", "unit": "spend-guard.service", "kind": "missing_path", "path": "/x"},
        {"key": "stuck_timer:org-advisor-bridge-poll.timer", "unit": "org-advisor-bridge-poll.timer", "kind": "stuck_timer", "path": "org-advisor-bridge-poll.service"},
        {"key": "failed_unit:exness-group-check.service", "unit": "exness-group-check.service", "kind": "failed_unit", "path": ""},
    ]
    out = sh.notify_findings(batch, state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True)
    assert len(out) == 3
    # Exactly ONE letter for all three new findings.
    assert len(sent) == 1
    assert "3 new findings" in sent[0][0]
    assert "spend-guard.service" in sent[0][1]
    assert "org-advisor-bridge-poll.timer" in sent[0][1]
    assert "exness-group-check.service" in sent[0][1]
    # Duplicate tick stays silent
    assert sh.notify_findings(batch, state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True) == []
    assert len(sent) == 1
    # Recovery clears active keys
    assert sh.notify_findings([], state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True) == []
    # Re-break alerts again (1 single-finding letter)
    assert len(sh.notify_findings(batch[:1], state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True)) == 1
    assert len(sent) == 2
    assert "spend-guard.service" in sent[1][0]


def test_exness_crm_claims_waits_for_hub_never_reads_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(db_mod, "pg_url", lambda: "postgresql://example/org")
    monkeypatch.setattr(
        db_mod,
        "get_conn",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must never fall back to snapshot get_conn")),
    )
    attempts = {"n": 0}
    now = {"t": 0.0}
    sleeps: list[float] = []

    class FakeConn:
        def execute(self, sql):
            assert "crm_cases" in sql
            return SimpleNamespace(fetchall=lambda: [("black_liquidity", "12345678")])

        def commit(self):
            return None

    def fake_pooled(_url, timeout=None):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise db_pg_mod.HubConnectError("connection refused")
        return FakeConn()

    monkeypatch.setattr(db_pg_mod, "get_pooled", fake_pooled)
    monkeypatch.setattr(db_pg_mod, "evict", lambda _u: None)

    def fake_sleep(dt):
        sleeps.append(dt)
        now["t"] += dt

    claims = ex_bind.crm_claims(wait_max_s=600.0, wait_step_s=15.0, sleep_fn=fake_sleep, monotonic_fn=lambda: now["t"])
    assert claims == {"12345678": {"black_liquidity"}}
    assert attempts["n"] == 3
    assert sleeps == [15.0, 15.0]

    # Exceeding deadline raises "hub unreachable"
    now["t"] = 0.0
    monkeypatch.setattr(db_pg_mod, "get_pooled", lambda _u, timeout=None: (_ for _ in ()).throw(db_pg_mod.HubConnectError("down")))
    with pytest.raises(ex_bind.HubUnreachableError, match="hub unreachable"):
        ex_bind.crm_claims(wait_max_s=30.0, wait_step_s=15.0, sleep_fn=fake_sleep, monotonic_fn=lambda: now["t"])


def test_paseo_tell_restarted_does_not_hide_other_rooms(tmp_path: Path, monkeypatch, capsys) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    for name in ("cto-11111111", "project_head-22222222", "project_manager-955699f1", "project_head-33333333"):
        (locks / f"{name}.paseo").write_text("aid\n", encoding="utf-8")
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    monkeypatch.setattr(paseo_ph, "_run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="[]", stderr=""))

    def fake_wake_detail(sid, _text, locks_dir=None, role=None):
        if sid == "22222222":
            raise RuntimeError("boom")
        if sid == "955699f1":
            return {"woke": False, "error": "rc=1: room missing"}
        if sid == "33333333":
            return None
        return {"woke": True, "error": None}

    monkeypatch.setattr(paseo_ph, "wake_detail", fake_wake_detail)
    rc = paseo_ph.tell_restarted(gap_s=0, wait_s=5)
    out = capsys.readouterr().out
    assert rc == 1
    assert "cto-11111111: told" in out
    assert "project_head-22222222: NOT told (RuntimeError: boom)" in out
    assert "project_manager-955699f1: NOT told (rc=1: room missing)" in out
    assert "project_head-33333333: closed" in out
    assert "summary: told=1 closed=1 not_told=2" in out


def test_locked_and_unit_referenced_worktrees_refused_by_gc_steward_and_worktree(tmp_path: Path, monkeypatch) -> None:
    locked_wt = _make_locked_worktree(tmp_path, "spend-guard-deploy")
    assert sh.is_worktree_locked(locked_wt) == "systemd deploy tree"

    unit_dir = tmp_path / "systemd"
    unit_dir.mkdir()
    ref_wt = tmp_path / "worktrees" / "tool-value-deploy"
    ref_wt.mkdir(parents=True)
    other_wt = tmp_path / "worktrees" / "tool-value-deploy-2"
    other_wt.mkdir(parents=True)
    (unit_dir / "tool-value-collect.service").write_text(
        f"[Service]\nExecStart=/usr/bin/python3 {ref_wt}/tools/tool_value.py collect\n",
        encoding="utf-8",
    )
    assert sh.systemd_unit_mentions_path(ref_wt, unit_dir=unit_dir) == ["tool-value-collect.service"]
    assert sh.systemd_unit_mentions_path(other_wt, unit_dir=unit_dir) == []

    # disk_steward.guard_path refuses locked worktree and child, plus systemd-referenced worktree
    with pytest.raises(ds.ProtectedPath, match="locked worktree"):
        ds.guard_path(locked_wt, cwds=[], unit_dir=unit_dir)
    with pytest.raises(ds.ProtectedPath, match="locked worktree"):
        ds.guard_path(locked_wt / "tools" / "spend_guard.py", cwds=[], unit_dir=unit_dir)
    with pytest.raises(ds.ProtectedPath, match="systemd unit tool-value-collect.service"):
        ds.guard_path(ref_wt, cwds=[], unit_dir=unit_dir)
    assert ds.guard_path(other_wt, cwds=[], unit_dir=unit_dir) == other_wt.resolve()

    # gc_stale_tasks._reclaim_worktree refuses both locked and systemd-referenced
    monkeypatch.setattr(sh, "DEFAULT_UNIT_DIR", unit_dir)
    r_locked = gc._reclaim_worktree({"id": "task-1", "project": "p", "role": "dev", "worktree": str(locked_wt)}, dry_run=False)
    assert r_locked and r_locked["action"] == "skipped_locked"
    r_ref = gc._reclaim_worktree({"id": "task-2", "project": "p", "role": "dev", "worktree": str(ref_wt)}, dry_run=False)
    assert r_ref and r_ref["action"] == "skipped_systemd_unit"
    assert locked_wt.exists() and ref_wt.exists()

    # gc_stale_tasks._removal_check refuses both
    monkeypatch.setattr(gc, "_verified_path", lambda t: (Path(t["worktree"]), None))
    assert gc._removal_check({"id": "task-1", "worktree": str(locked_wt)}, tmp_path)[0] == "skipped_locked"
    assert gc._removal_check({"id": "task-2", "worktree": str(ref_wt)}, tmp_path)[0] == "skipped_systemd_unit"

    # worktree.remove_worktree refuses both WITHOUT calling rmtree
    monkeypatch.setattr(wt_mod, "_repo_path", lambda _p: tmp_path)
    monkeypatch.setattr(wt_mod, "worktree_path", lambda _p, _r, tid: locked_wt if tid == "locked" else ref_wt)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("git must not run")))
    with pytest.raises(wt_mod.GitError, match="locked worktree"):
        wt_mod.remove_worktree("p", "dev", "locked")
    with pytest.raises(wt_mod.GitError, match="referenced by systemd"):
        wt_mod.remove_worktree("p", "dev", "ref")
    assert locked_wt.exists() and ref_wt.exists()
