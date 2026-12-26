"""Regression tests for Windows Paseo ACP startup (no SIGHUP, .cmd resolution, PY_ROOT Windows paths)."""
from __future__ import annotations

import importlib.util
import signal
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load_module(rel_path: str, name: str):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_acp_default_mode_runs_when_sighup_missing(monkeypatch):
    mod = _load_module("scripts/paseo/acp-default-mode.py", "acp_default_mode_test")
    monkeypatch.delattr(signal, "SIGHUP", raising=False)

    fake_child = mock.MagicMock()
    fake_child.stdin = mock.MagicMock()
    fake_child.stdout = iter([])
    fake_child.wait.return_value = 0

    registered = []
    monkeypatch.setattr(signal, "signal", lambda s, h: registered.append(s))
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **kw: fake_child)

    rc = mod.run(["agy", "acp"], "pointer text")
    assert rc == 0
    assert signal.SIGTERM in registered
    assert signal.SIGINT in registered


def test_codex_default_mode_runs_when_sighup_missing(monkeypatch):
    mod = _load_module("scripts/paseo/codex-default-mode.py", "codex_default_mode_test")
    monkeypatch.delattr(signal, "SIGHUP", raising=False)

    fake_child = mock.MagicMock()
    fake_child.stdin = mock.MagicMock()
    fake_child.stdout = iter([])
    fake_child.wait.return_value = 0

    registered = []
    monkeypatch.setattr(signal, "signal", lambda s, h: registered.append(s))
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **kw: fake_child)

    rc = mod.run(["codex", "acp"])
    assert rc == 0
    assert signal.SIGTERM in registered
    assert signal.SIGINT in registered


def test_acp_resolve_child_cmd_wraps_cmd_batch_on_nt(monkeypatch, tmp_path):
    mod = _load_module("scripts/paseo/acp-default-mode.py", "acp_default_mode_cmd")
    agy_dir = tmp_path / "agy" / "bin"
    agy_dir.mkdir(parents=True)
    agy_cmd = agy_dir / "agy.cmd"
    agy_cmd.write_text("@echo off\n", encoding="utf-8")

    monkeypatch.setattr(mod.os, "name", "nt")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")
    monkeypatch.setattr(mod.shutil, "which", lambda _x: None)

    resolved = mod._resolve_child_cmd(["agy", "acp"])
    assert resolved[:4] == [r"C:\Windows\System32\cmd.exe", "/d", "/s", "/c"]
    assert resolved[4] == str(agy_cmd)
    assert resolved[5:] == ["acp"]


def test_org_other_uses_py_root_for_python_and_guards():
    txt = (ROOT / "scripts/paseo/org-other.sh").read_text(encoding="utf-8")
    assert 'PY_ROOT="$(cd "$ROOT" && pwd -W 2>/dev/null || printf' in txt
    assert '"$PY_ROOT/scripts/paseo/acp-default-mode.py"' in txt
    assert '--add-dir "$PY_GUARDS"' in txt


def test_paseo_ph_launch_includes_stderr_detail_on_failure(monkeypatch, tmp_path):
    from tools import paseo_ph
    import subprocess

    fake_res = subprocess.CompletedProcess(
        args=["paseo", "run"], returncode=1, stdout="", stderr="ACP provider antigravity failed to start\n"
    )
    monkeypatch.setattr(paseo_ph, "_run", lambda *a, **kw: fake_res)
    monkeypatch.setattr(paseo_ph, "_find_by_label", lambda _sid: [])

    try:
        paseo_ph.launch(
            "a1b2c3d4",
            env={},
            model="gemini-helium",
            title="test",
            prompt="hello",
            locks_dir=tmp_path,
        )
    except paseo_ph.LaunchFailed as exc:
        assert "ACP provider antigravity failed to start" in str(exc)
    else:
        raise AssertionError("expected LaunchFailed")
