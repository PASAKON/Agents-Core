"""Compatibility tests for COS rename Set 3B (hooks, O-20261227-0235-6bba)."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_audit_hook_shim_and_socket_precedence():
    old_h = _load("_coo_audit_hook_test", "scripts/coo-audit-hook.py")
    new_h = sys.modules["cos_audit_hook"]
    assert old_h.request_from is new_h.request_from
    assert old_h.DEFAULT_SOCKET == new_h.DEFAULT_SOCKET
    assert old_h.SEND_INPUT_CHARS == new_h.SEND_INPUT_CHARS
    assert old_h.MAX_AUDIT_TOOL == new_h.MAX_AUDIT_TOOL
    assert new_h.socket_path({"COS_GATE_SOCKET": "/a", "COO_GATE_SOCKET": "/b"}) == "/a"
    assert new_h.socket_path({"COO_GATE_SOCKET": "/b"}) == "/b"
    assert new_h.socket_path({}) == new_h.DEFAULT_SOCKET

    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "coo-audit-hook.py")],
        input=json.dumps({"tool_name": "Bash", "session_id": "s1", "tool_input": {"command": "ls"}}),
        env={"PATH": "/usr/bin:/bin", "COS_GATE_SOCKET": "/nonexistent/cos.sock"},
        capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 0
    assert r.stdout == ""


def test_hooks_exempt_cos_role_like_coo_role(monkeypatch):
    route_log = _load("_hook_agent_route_log_cos_test", "scripts/hook-agent-route-log.py")
    rename_nudge = _load("_hook_rename_nudge_cos_test", "scripts/hook-rename-nudge.py")
    monkeypatch.setenv("CXO_SESSION", "1")
    monkeypatch.delenv("WORKER_TASK_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")

    for role in ("coo", "cos"):
        monkeypatch.setenv("CXO_ROLE", role)
        assert route_log._exempt({"cwd": "/opt/MoonieXHQ/Agents/Core"}) is True
        assert rename_nudge._exempt({"cwd": "/opt/MoonieXHQ/Agents/Core"}) is True

    monkeypatch.setenv("CXO_ROLE", "cto")
    assert route_log._exempt({"cwd": "/opt/MoonieXHQ/Agents/Core"}) is False
    assert rename_nudge._exempt({"cwd": "/opt/MoonieXHQ/Agents/Core"}) is False
