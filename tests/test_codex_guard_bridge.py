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


def _is_denied(reply: dict) -> bool:
    hso = reply.get("hookSpecificOutput") or {}
    return hso.get("hookEventName") == "PreToolUse" and hso.get("permissionDecision") == "deny"


def _write_hooks(codex_home: Path, events=("PreToolUse", "UserPromptSubmit", "Stop")) -> None:
    codex_home.mkdir(parents=True, exist_ok=True)
    hooks = {
        ev: [{"hooks": [{"type": "command", "command": f"python3 scripts/hook-codex-guard-bridge.py {ev}"}]}]
        for ev in events
    }
    (codex_home / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")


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
def test_secret_env_and_dotenv_blocked_with_codex_reply_shape(cmd: str):
    out = _run_bridge("PreToolUse", {"tool_name": "shell", "tool_input": {"command": cmd}, "cwd": str(ROOT)})
    assert _is_denied(out), out


def test_dotenv_example_allowed():
    out = _run_bridge("PreToolUse", {"tool_name": "read_file", "tool_input": {"path": ".env.example"}, "cwd": str(ROOT)})
    assert out == {}


def test_unknown_tool_and_unreadable_args_denied():
    assert _is_denied(bridge.decide_pre_tool({"tool_name": "some_unknown_tool", "tool_input": {}}, {}))
    assert _is_denied(bridge.decide_pre_tool({"tool_name": "shell", "tool_input": {"wrong": 1}}, {}))
    assert bridge.decide_pre_tool({"tool_name": "update_plan", "tool_input": {"plan": []}}, {}) == {}


def test_apply_patch_checks_every_file_and_move_target(monkeypatch):
    def fake(script, event, env):
        if script == "hook-self-repo-guard.py" and event["tool_input"]["file_path"].endswith("tools/secret.py"):
            return ("deny", "blocked by self-repo", "")
        return ("allow", "", "")

    monkeypatch.setattr(bridge, "run_guard", fake)

    # No headers -> deny
    assert _is_denied(bridge.decide_pre_tool({"tool_name": "apply_patch", "tool_input": {"patch": "garbage"}}, {}))

    # Two files, second is forbidden -> deny
    patch_two = "*** Begin Patch\n*** Update File: README.md\n*** Update File: tools/secret.py\n*** End Patch\n"
    assert _is_denied(bridge.decide_pre_tool({"tool_name": "apply_patch", "tool_input": {"patch": patch_two}}, {}))

    # Move target is forbidden -> deny
    patch_move = "*** Begin Patch\n*** Update File: safe.txt\n*** Move to: .env.prod\n*** End Patch\n"
    assert _is_denied(bridge.decide_pre_tool({"tool_name": "apply_patch", "tool_input": {"patch": patch_move}}, {}))

    # Clean file -> allow
    patch_ok = "*** Begin Patch\n*** Add File: docs/note.md\n*** End Patch\n"
    assert bridge.decide_pre_tool({"tool_name": "apply_patch", "tool_input": {"patch": patch_ok}}, {}) == {}


def test_secret_guard_crash_fails_closed(monkeypatch):
    monkeypatch.setattr(bridge, "run_guard", lambda s, e, env: ("crash", "", "") if s == bridge.SECRET else ("allow", "", ""))
    out = bridge.decide_pre_tool({"tool_name": "shell", "tool_input": {"command": "ls"}}, {})
    assert _is_denied(out)
    assert "secret guard" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_inbox_prompt_hook_uses_codex_additional_context(monkeypatch):
    monkeypatch.setattr(bridge, "run_guard", lambda s, e, env: ("allow", "", "1 unread letter"))
    assert bridge.decide_prompt({"session_id": "abcd1234"}, {}) == {
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "1 unread letter"}
    }
    monkeypatch.setattr(bridge, "run_guard", lambda s, e, env: ("crash", "", ""))
    assert bridge.decide_prompt({"session_id": "abcd1234"}, {}) == {}


def test_phone_only_stop_hook_and_error_returns_no_objection(monkeypatch):
    monkeypatch.setattr(bridge, "run_guard", lambda s, e, env: ("block", "no ! commands", ""))
    assert bridge.decide_stop({"session_id": "abcd1234"}, {}) == {"decision": "block", "reason": "no ! commands"}

    # Malformed stdin during Stop -> {} (never deny/block loop)
    cp = subprocess.run(
        [sys.executable, str(BRIDGE), "Stop"],
        input="not-json",
        capture_output=True,
        text=True,
        env={**os.environ, "ORG_PASEO": "1"},
        timeout=15,
    )
    assert cp.returncode == 0 and json.loads(cp.stdout) == {}


def test_org_other_codex_requires_hooks_and_blocks_all_bypass_flags(tmp_path: Path):
    fake_codex = tmp_path / "codex"
    fake_codex.write_text('#!/bin/sh\necho "paseo=$ORG_PASEO bridge=$ORG_CODEX_GUARD_BRIDGE"\n')
    fake_codex.chmod(0o755)
    codex_home = tmp_path / "codex-home"
    (tmp_path / "org-on").write_text("")
    base_env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CODEX_HOME": str(codex_home),
        "ORG_PASEO_HOME": str(tmp_path),
        "ORG_PASEO_PH": "abcd1234",
        "CXO_ROLE": "project_head",
        "CXO_SESSION_ID": "abcd1234",
    }
    script = str(ROOT / "scripts" / "paseo" / "org-other.sh")

    # Flag off -> refused
    r_off = subprocess.run(["bash", script, str(fake_codex), "app-server"], capture_output=True, text=True, env=base_env, timeout=15)
    assert r_off.returncode == 2 and "switched off" in r_off.stderr

    # Flag on + NO hooks.json -> refused
    (tmp_path / "org-codex-ph-on").write_text("")
    r_no_hook = subprocess.run(["bash", script, str(fake_codex), "app-server"], capture_output=True, text=True, env=base_env, timeout=15)
    assert r_no_hook.returncode == 2 and "hooks.json" in r_no_hook.stderr

    # Flag on + incomplete hooks.json (missing Stop) -> refused
    _write_hooks(codex_home, events=("PreToolUse", "UserPromptSubmit"))
    r_inc = subprocess.run(["bash", script, str(fake_codex), "app-server"], capture_output=True, text=True, env=base_env, timeout=15)
    assert r_inc.returncode == 2 and "hooks.json" in r_inc.stderr

    # Flag on + all 3 events wired -> allowed
    _write_hooks(codex_home)
    r_on = subprocess.run(["bash", script, str(fake_codex), "app-server"], capture_output=True, text=True, env=base_env, timeout=15)
    assert r_on.returncode == 0, r_on.stderr
    assert "paseo=1" in r_on.stdout and "hook-codex-guard-bridge.py" in r_on.stdout

    # All bypass flags refused
    for argv in (
        ["--yolo"],
        ["--full-auto"],
        ["--dangerously-bypass-approvals-and-sandbox"],
        ["-a", "never"],
        ["--ask-for-approval=never"],
        ["-s", "danger-full-access"],
        ["--sandbox=danger-full-access"],
        ["-c", "approval_policy=never"],
        ["--config=sandbox_mode=danger-full-access"],
    ):
        r_bad = subprocess.run(["bash", script, str(fake_codex), *argv], capture_output=True, text=True, env=base_env, timeout=15)
        assert r_bad.returncode == 2 and "skip permissions" in r_bad.stderr, (argv, r_bad.stderr)
