"""Regression tests for tools/systemd_health.py and locked/unit-referenced worktree guards."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import disk_steward as ds  # noqa: E402
from tools import gc_stale_tasks as gc  # noqa: E402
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


def test_check_systemd_health_detects_missing_paths_and_failed_org_units(tmp_path: Path) -> None:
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
        assert cmd[:3] == ["systemctl", "list-units", "--state=failed"]
        return SimpleNamespace(
            returncode=0,
            stdout="org-cgo-daily.service loaded failed failed CGO Pull\nssh.service loaded failed failed SSH\n",
            stderr="",
        )

    res = sh.check_systemd_health(unit_dir=unit_dir, deploy_dir=tmp_path / "empty-deploy", runner=fake_run)
    assert res["ok"] is False
    keys = {f["key"] for f in res["findings"]}
    assert f"missing_path:spend-guard.service:{missing_script}" in keys
    assert "failed_unit:org-cgo-daily.service" in keys
    assert not any("vendor-unrelated" in k or "ssh.service" in k for k in keys)


def test_notify_findings_silent_at_zero_dedupes_and_realerts_after_recovery(tmp_path: Path) -> None:
    state_path = tmp_path / "alerts.json"
    sent: list[tuple[str, str]] = []

    assert sh.notify_findings([], state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True) == []
    assert sent == []

    f1 = [{"key": "missing_path:spend-guard.service:/x", "unit": "spend-guard.service", "kind": "missing_path", "path": "/x"}]
    assert len(sh.notify_findings(f1, state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True)) == 1
    assert len(sent) == 1
    # Duplicate tick stays silent
    assert sh.notify_findings(f1, state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True) == []
    assert len(sent) == 1
    # Recovery clears active key
    assert sh.notify_findings([], state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True) == []
    # Re-break alerts again
    assert len(sh.notify_findings(f1, state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True)) == 1
    assert len(sent) == 2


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
