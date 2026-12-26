"""Unit tests for smoke workspace cleanup in scripts/paseo/test_3provider_switch.py."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "paseo" / "test_3provider_switch.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("test_3provider_switch_mod", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_clean_smoke_workspaces_archives_only_smoke_agents_and_empty_smoke_ws(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_mod()
    archived_agents: set[str] = set()
    archived_ws: list[str] = []
    calls: list[list[str]] = []

    agents_state = [
        {"id": "smoke-1", "title": "smoke-3p-tmp", "cwd": "/tmp/paseo-3p-smoke", "workspaceId": "ws-smoke-empty"},
        {"id": "smoke-2", "title": "other", "cwd": "/tmp/paseo-3p-smoke", "workspaceId": "ws-smoke-mixed"},
        {"id": "real-1", "title": "cto-main", "cwd": "/opt/MoonieXHQ/Agents/Core", "workspaceId": "ws-real"},
        {"id": "real-in-mixed", "title": "real-chat", "cwd": "/opt/MoonieXHQ/Agents/Core", "workspaceId": "ws-smoke-mixed"},
    ]
    workspaces_state = [
        {"workspaceId": "ws-smoke-empty", "cwd": "/tmp/paseo-3p-smoke", "name": "paseo-3p-smoke"},
        {"workspaceId": "ws-smoke-mixed", "cwd": "/tmp/paseo-3p-smoke", "name": "paseo-3p-smoke"},
        # Even if named paseo-3p-smoke, non-smoke cwd must NEVER be archived.
        {"workspaceId": "ws-spoofed", "cwd": "/opt/MoonieXHQ/Agents/Core", "name": "paseo-3p-smoke"},
        {"workspaceId": "ws-real", "cwd": "/opt/MoonieXHQ/Agents/Core", "name": "Agents-Core"},
    ]

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        if cmd[1:3] == ["agent", "ls"]:
            live = [a for a in agents_state if a["id"] not in archived_agents]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(live), "")
        if cmd[1:3] == ["workspace", "ls"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(workspaces_state), "")
        if cmd[1:3] == ["agent", "archive"]:
            aid = cmd[-1]
            archived_agents.add(aid)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[1:3] == ["workspace", "archive"]:
            wid = cmd[-1]
            archived_ws.append(wid)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    res = mod.clean_smoke_workspaces("/usr/bin/paseo", "/tmp/home")

    assert res == {
        "ok": True,
        "archived_agents": ["smoke-1", "smoke-2"],
        "archived_workspaces": ["ws-smoke-empty"],
    }
    assert archived_agents == {"smoke-1", "smoke-2"}
    assert archived_ws == ["ws-smoke-empty"]


def test_clean_smoke_workspaces_fails_closed_when_list_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_mod()
    writes: list[list[str]] = []

    def fake_run(cmd, **_kw):
        if cmd[1:3] == ["agent", "ls"]:
            return subprocess.CompletedProcess(cmd, 1, "", "daemon down")
        if cmd[1:3] == ["workspace", "ls"]:
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps([{"workspaceId": "ws-smoke", "cwd": "/tmp/paseo-3p-smoke"}]), ""
            )
        writes.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    res = mod.clean_smoke_workspaces("/usr/bin/paseo", "/tmp/home")

    assert res["ok"] is False
    assert res["archived_workspaces"] == []
    assert writes == []


def test_step_b_finally_cleans_workspace_on_pass_and_on_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import tools
    import tools.paseo_ph  # simulate earlier tests having bound tools.paseo_ph

    mod = _load_mod()
    fake_paseo_ph = SimpleNamespace(_cli=lambda: "/usr/bin/paseo", home=lambda: tmp_path / "paseo-home")
    monkeypatch.setitem(sys.modules, "tools.paseo_ph", fake_paseo_ph)
    monkeypatch.setattr(tools, "paseo_ph", fake_paseo_ph, raising=False)
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(mod, "_wait_reply", lambda _cli, _home, _aid, expect="OK": expect)

    cleaned: list[tuple[str, str, tuple[str, ...]]] = []
    monkeypatch.setattr(
        mod,
        "clean_smoke_workspaces",
        lambda cli, home, extra_agent_ids=(): (
            cleaned.append((cli, home, extra_agent_ids))
            or {"ok": True, "archived_agents": list(extra_agent_ids), "archived_workspaces": ["ws-1"]}
        ),
    )

    # Case 1: pass path
    def fake_run_pass(cmd, **_kw):
        if cmd[0] == "/usr/bin/paseo" and cmd[1] == "run":
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"agentId": "aid-pass-1234"}), "")
        if cmd[0] == "node":
            return subprocess.CompletedProcess(cmd, 0, '{"ok": true, "switched_provider": true}', "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run_pass)
    out = mod.run_step_b()
    assert out["ok"] is True
    assert cleaned[-1][2] == ("aid-pass-1234",)

    # Case 2: exception mid-Step-B still triggers workspace cleanup in finally
    def fake_run_boom(cmd, **_kw):
        if cmd[0] == "/usr/bin/paseo" and cmd[1] == "run":
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"agentId": "aid-boom-5678"}), "")
        if cmd[0] == "node":
            raise RuntimeError("simulated switch crash")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run_boom)
    with pytest.raises(RuntimeError, match="simulated switch crash"):
        mod.run_step_b()
    assert cleaned[-1][2] == ("aid-boom-5678",)


def test_cli_cleanup_smoke_flag_prints_json_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    import tools
    import tools.paseo_ph

    mod = _load_mod()
    fake_paseo_ph = SimpleNamespace(_cli=lambda: "/usr/bin/paseo", home=lambda: tmp_path / "paseo-home")
    monkeypatch.setitem(sys.modules, "tools.paseo_ph", fake_paseo_ph)
    monkeypatch.setattr(tools, "paseo_ph", fake_paseo_ph, raising=False)
    monkeypatch.setattr(
        mod,
        "clean_smoke_workspaces",
        lambda _cli, _home: {"ok": True, "archived_agents": ["a1"], "archived_workspaces": ["w1"]},
    )
    rc = mod.main(["--cleanup-smoke"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"ok": True, "archived_agents": ["a1"], "archived_workspaces": ["w1"]}
