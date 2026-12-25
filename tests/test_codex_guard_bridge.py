"""Offline tests for scripts/hook-codex-guard-bridge.py and org-other.sh Codex gating."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BRIDGE = ROOT / "scripts" / "hook-codex-guard-bridge.py"
SPEC = importlib.util.spec_from_file_location("hook_codex_guard_bridge", BRIDGE)
bridge = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(bridge)


def _run_bridge(event_name: str, payload: dict, *, org_paseo: str = "1") -> dict:
    env = {**os.environ, "ORG_PASEO": org_paseo}
    cp = subprocess.run(
        [sys.executable, str(BRIDGE), event_name],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert cp.returncode == 0, cp.stderr
    return json.loads(cp.stdout)


def test_inactive_when_org_paseo_unset():
    out = _run_bridge("PreToolUse", {"tool_name": "shell", "tool_input": {"command": "cat .env"}}, org_paseo="0")
    assert out == {}


@pytest.mark.parametrize("cmd", [
    "cat .env",
    "cat /app/.env.prod",
    "cat /proc/1/environ",
    "ps eww",
    "docker inspect $(docker ps -q)",
])
def test_secret_env_and_dotenv_blocked(cmd: str):
    out = _run_bridge("PreToolUse", {"tool_name": "shell", "tool_input": {"command": cmd}, "cwd": str(ROOT)})
    assert out.get("decision") == "deny"


def test_dotenv_example_allowed():
    out = _run_bridge("PreToolUse", {"tool_name": "read_file", "tool_input": {"path": ".env.example"}, "cwd": str(ROOT)})
    assert out == {}


def test_secret_guard_crash_fails_closed(monkeypatch):
    def boom(script, event, env):
        return ("crash", "", "") if script == bridge.SECRET else ("allow", "", "")

    monkeypatch.setattr(bridge, "run_guard", boom)
    out = bridge.decide_pre_tool({"tool_name": "shell", "tool_input": {"command": "ls"}}, {})
    assert out.get("decision") == "deny"
    assert "secret guard" in out.get("reason", "")


def test_self_repo_guard_denial_propagated(monkeypatch):
    def fake(script, event, env):
        if script == "hook-self-repo-guard.py":
            return ("deny", "blocked by self-repo", "")
        return ("allow", "", "")

    monkeypatch.setattr(bridge, "run_guard", fake)
    out = bridge.decide_pre_tool({"tool_name": "write_file", "tool_input": {"path": "tools/foo.py"}}, {})
    assert out == {"decision": "deny", "reason": "blocked by self-repo"}


def test_inbox_prompt_hook_returns_context_and_never_blocks(monkeypatch):
    monkeypatch.setattr(bridge, "run_guard", lambda s, e, env: ("allow", "", "1 unread letter"))
    assert bridge.decide_prompt({"session_id": "abcd1234"}, {}) == {"additionalContext": "1 unread letter"}

    monkeypatch.setattr(bridge, "run_guard", lambda s, e, env: ("crash", "", ""))
    assert bridge.decide_prompt({"session_id": "abcd1234"}, {}) == {}


def test_phone_only_stop_hook_propagates_block(monkeypatch):
    monkeypatch.setattr(bridge, "run_guard", lambda s, e, env: ("block", "no ! commands", ""))
    assert bridge.decide_stop({"session_id": "abcd1234"}, {}) == {"decision": "block", "reason": "no ! commands"}


def test_org_other_codex_requires_flag_and_blocks_bypass_flags(tmp_path: Path):
    fake_codex = tmp_path / "codex"
    fake_codex.write_text('#!/bin/sh\necho "paseo=$ORG_PASEO bridge=$ORG_CODEX_GUARD_BRIDGE"\n')
    fake_codex.chmod(0o755)
    (tmp_path / "org-on").write_text("")
    base_env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "ORG_PASEO_HOME": str(tmp_path),
        "ORG_PASEO_PH": "abcd1234",
        "CXO_ROLE": "project_head",
        "CXO_SESSION_ID": "abcd1234",
    }
    script = str(ROOT / "scripts" / "paseo" / "org-other.sh")

    # Without org-codex-ph-on -> refused
    r_off = subprocess.run(["bash", script, str(fake_codex), "app-server"], capture_output=True, text=True, env=base_env, timeout=15)
    assert r_off.returncode == 2 and "switched off" in r_off.stderr

    # With org-codex-ph-on -> allowed with ORG_PASEO=1 and guard bridge env
    (tmp_path / "org-codex-ph-on").write_text("")
    r_on = subprocess.run(["bash", script, str(fake_codex), "app-server"], capture_output=True, text=True, env=base_env, timeout=15)
    assert r_on.returncode == 0, r_on.stderr
    assert "paseo=1" in r_on.stdout and "hook-codex-guard-bridge.py" in r_on.stdout

    # Bypass flags refused
    for flag in ("--dangerously-bypass-approvals-and-sandbox", "--full-auto"):
        r_bad = subprocess.run(["bash", script, str(fake_codex), flag], capture_output=True, text=True, env=base_env, timeout=15)
        assert r_bad.returncode == 2 and "skip permissions" in r_bad.stderr
