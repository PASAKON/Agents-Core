"""Offline unit tests for Order O-20261226-0640-c681 (7 Codex guard conditions + C-level 3-provider)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BRIDGE_PATH = ROOT / "scripts" / "hook-codex-guard-bridge.py"
FILTER_PATH = ROOT / "scripts" / "paseo" / "codex-default-mode.py"
SMOKE_PATH = ROOT / "scripts" / "paseo" / "test_3provider_switch.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bridge = _load("hook_codex_guard_bridge_3p", BRIDGE_PATH)
cfilter = _load("codex_default_mode_3p", FILTER_PATH)
smoke = _load("test_3provider_switch_3p", SMOKE_PATH)


def _is_denied(reply: dict) -> bool:
    hso = reply.get("hookSpecificOutput") or {}
    return hso.get("hookEventName") == "PreToolUse" and hso.get("permissionDecision") == "deny"


def _write_structural_hooks(codex_home: Path, *, command: str | None = None, matcher: str = "*", enabled: bool = True) -> None:
    codex_home.mkdir(parents=True, exist_ok=True)
    hooks = {}
    for ev in ("PreToolUse", "UserPromptSubmit", "Stop"):
        cmd = command or f"python3 {BRIDGE_PATH} {ev}"
        entry: dict = {"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]}
        if not enabled:
            entry["enabled"] = False
        hooks[ev] = [entry]
    (codex_home / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")


def test_apply_patch_leading_spaces_unparsed_and_shell_paths(monkeypatch, tmp_path: Path):
    seen_paths: list[tuple[str, str]] = []

    def fake_guard(script, event, env):
        if script == bridge.SELF_REPO and event["tool_name"] == "Edit":
            seen_paths.append((event["cwd"], event["tool_input"]["file_path"]))
            if event["tool_input"]["file_path"].endswith("CLAUDE.md"):
                return ("deny", "blocked self-repo", "")
        return ("allow", "", "")

    monkeypatch.setattr(bridge, "run_guard", fake_guard)

    # Leading spaces on header still parsed and checked
    indented = "*** Begin Patch\n   *** Update File: CLAUDE.md\n*** End Patch\n"
    assert _is_denied(bridge.decide_pre_tool(
        {"tool_name": "apply_patch", "tool_input": {"patch": indented}, "cwd": str(tmp_path)},
        {},
    ))

    # Unparsed *** ... File header fails closed
    weird = "*** Begin Patch\n*** Rename File foo to bar\n*** End Patch\n"
    out_weird = bridge.decide_pre_tool(
        {"tool_name": "apply_patch", "tool_input": {"patch": weird}, "cwd": str(tmp_path)},
        {},
    )
    assert _is_denied(out_weird)
    assert "unparsed" in out_weird["hookSpecificOutput"]["permissionDecisionReason"]

    # apply_patch invoked via Bash extracts paths and resolves relative to workdir
    sub = tmp_path / "sub"
    sub.mkdir()
    seen_paths.clear()
    shell_patch = "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: ../CLAUDE.md\n*** End Patch\nEOF"
    out_sh = bridge.decide_pre_tool(
        {"tool_name": "shell", "tool_input": {"command": shell_patch, "workdir": "sub"}, "cwd": str(tmp_path)},
        {},
    )
    assert _is_denied(out_sh)
    assert seen_paths[-1] == (str(sub), str(tmp_path / "CLAUDE.md"))


def test_codex_default_mode_refuses_bypass_and_answers_permits(monkeypatch):
    for req in (
        {"jsonrpc": "2.0", "id": 1, "method": "thread/start", "params": {"approvalPolicy": "never"}},
        {"jsonrpc": "2.0", "id": 2, "method": "turn/start", "params": {"sandboxPolicy": {"type": "dangerFullAccess"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "session/set_mode", "params": {"modeId": "bypass"}},
        {"jsonrpc": "2.0", "id": 4, "method": "session/set_config_option", "params": {"configId": "sandbox_mode", "value": "danger-full-access"}},
    ):
        err = cfilter.refused_request(json.dumps(req).encode())
        assert err is not None and err["error"]["code"] == -32602

    # Clean default mode passes
    ok_req = {"jsonrpc": "2.0", "id": 5, "method": "session/set_mode", "params": {"modeId": "default"}}
    assert cfilter.refused_request(json.dumps(ok_req).encode()) is None

    # App-server approval auto-answered via agy_permit (accept safe, decline .env)
    monkeypatch.setattr(cfilter.agy_permit, "refusal", lambda name, args, cwd, role="": "no" if ".env" in str(args) else None)
    fwd, rep_ok = cfilter.answered_by_rule(
        json.dumps({"jsonrpc": "2.0", "id": 10, "method": "item/commandExecution/requestApproval", "params": {"command": "ls"}}).encode(),
        force_on=True,
    )
    assert fwd is None and rep_ok["result"]["decision"] == "accept"
    _fwd, rep_bad = cfilter.answered_by_rule(
        json.dumps({"jsonrpc": "2.0", "id": 11, "method": "item/commandExecution/requestApproval", "params": {"command": "cat .env"}}).encode(),
        force_on=True,
    )
    assert rep_bad["result"]["decision"] == "decline"
    _fwd, rep_file = cfilter.answered_by_rule(
        json.dumps({"jsonrpc": "2.0", "id": 12, "method": "applyPatchApproval", "params": {"files": ["/tmp/.env"]}}).encode(),
        force_on=True,
    )
    assert rep_file["result"]["decision"] == "denied"


def test_org_other_short_flags_profiles_structural_hooks_and_clevel_codex(tmp_path: Path):
    fake_codex = tmp_path / "codex"
    fake_codex.write_text('#!/bin/sh\necho "paseo=$ORG_PASEO"\n')
    fake_codex.chmod(0o755)
    codex_home = tmp_path / "codex-home"
    (tmp_path / "org-on").touch()
    (tmp_path / "org-codex-ph-on").touch()
    script = str(ROOT / "scripts" / "paseo" / "org-other.sh")
    base_env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CODEX_HOME": str(codex_home),
        "ORG_PASEO_HOME": str(tmp_path),
        "ORG_PASEO_PH": "abcd1234",
        "CXO_ROLE": "project_head",
        "CXO_SESSION_ID": "abcd1234",
    }

    # Structural hooks rejection: wrong path / narrow matcher / disabled entry
    _write_structural_hooks(codex_home, command="python3 /tmp/hook-codex-guard-bridge.py PreToolUse")
    assert subprocess.run(["bash", script, str(fake_codex)], capture_output=True, text=True, env=base_env).returncode == 2
    _write_structural_hooks(codex_home, matcher="Bash")
    assert subprocess.run(["bash", script, str(fake_codex)], capture_output=True, text=True, env=base_env).returncode == 2
    _write_structural_hooks(codex_home, enabled=False)
    assert subprocess.run(["bash", script, str(fake_codex)], capture_output=True, text=True, env=base_env).returncode == 2

    # Valid structural hooks + config.toml profile bypass -> refused
    _write_structural_hooks(codex_home)
    (codex_home / "config.toml").write_text('[profiles.fast]\napproval_policy = "never"\n', encoding="utf-8")
    assert subprocess.run(["bash", script, str(fake_codex)], capture_output=True, text=True, env=base_env).returncode == 2

    # Clean config.toml -> attached short flags refused
    (codex_home / "config.toml").write_text("[features]\nhooks = true\n", encoding="utf-8")
    for argv in (["-anever"], ["-sdanger-full-access"], ["-capproval_policy=never"], ["-csandbox_mode=danger-full-access"]):
        r = subprocess.run(["bash", script, str(fake_codex), *argv], capture_output=True, text=True, env=base_env)
        assert r.returncode == 2 and "skip permissions" in r.stderr, (argv, r.stderr)

    # COS refused on codex when org-codex-cos-on is off even with PH/C-level flags on
    (tmp_path / "org-codex-clevel-on").touch()
    (tmp_path / "org-clevel-on").write_text("cto\n")
    r_coo = subprocess.run(
        ["bash", script, str(fake_codex)],
        capture_output=True, text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CODEX_HOME": str(codex_home), "ORG_PASEO_HOME": str(tmp_path), "ORG_PASEO_COO": "1"},
    )
    assert r_coo.returncode == 2 and "switched off for the COS" in r_coo.stderr


def test_smoke_script_step_a_passes():
    res = smoke.run_step_a()
    assert res["ok"] is True, res


def test_paseo_clevel_codex_flag_and_mutual_exclusion(monkeypatch, tmp_path: Path):
    from tools import clevel_gate, paseo_clevel, paseo_ph
    locks = tmp_path / "locks"
    locks.mkdir()
    (tmp_path / "org-clevel-on").write_text("cgo\n")
    monkeypatch.setattr(paseo_ph, "home", lambda: tmp_path)
    monkeypatch.setattr(paseo_ph, "config_problem", lambda: None)
    monkeypatch.setattr(clevel_gate, "_self_host", lambda: "contabo")
    monkeypatch.setattr(paseo_clevel, "tmux_rooms", lambda _r: [])
    monkeypatch.setattr(paseo_clevel, "own_room", lambda _t: "wks_codex")
    for mod in (paseo_ph, paseo_clevel, clevel_gate):
        monkeypatch.setattr(mod, "LOCKS_DIR", locks)

    with pytest.raises(paseo_clevel.Refused, match="not both"):
        paseo_clevel.start("cgo", agy=True, codex=True)
    with pytest.raises(paseo_clevel.Refused, match="switched off"):
        paseo_clevel.start("cgo", codex=True)

    (tmp_path / "org-codex-clevel-on").touch()
    launched: dict = {}
    monkeypatch.setattr(paseo_ph, "_run", lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "[]", "stderr": ""})())
    monkeypatch.setattr(paseo_clevel, "refusal", lambda *_a, **_kw: None)
    monkeypatch.setattr(paseo_ph, "launch", lambda sid, **kw: (launched.update(kw), "11111111-2222-3333-4444-555555555555")[1])
    res = paseo_clevel.start("cgo", codex=True)
    assert res["role"] == "cgo"
    assert launched["provider"] == "codex"
    assert launched["mode"] == "default"
    assert launched["workspace"] == "wks_codex"
    assert (locks / "cgo-active").read_text(encoding="utf-8").strip() == res["session_id"]

    # _active_session_id falls back to newest .paseo claim when -active pointer is absent
    from tools import agent_transport
    (locks / "cgo-active").unlink()
    (locks / "cgo-feedbeef.paseo").write_text("11111111-2222-3333-4444-555555555555", encoding="utf-8")
    assert agent_transport._active_session_id("cgo", locks_dir=locks) == "feedbeef"
