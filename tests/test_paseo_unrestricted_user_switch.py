"""Regression tests for unrestricted User model switching in Paseo UI (Q-20270101-1325-021b).

Verifies that User switches across all Claude, Codex, and Antigravity models/modes/thinking options
succeed cleanly while keeping org tool/sandbox guards active underneath:
  1. AGY `acp-default-mode.py` clamps Paseo UI `full-access` / `auto` / `plan` / `accept-edits`
     requests to `default` instead of failing the switch with JSON-RPC -32602.
  2. Codex `codex-default-mode.py` clamps Paseo UI `auto-review` and `full-access` presets to
     `approvalPolicy="on-request"`, `sandbox="workspace-write"`, and `approvalsReviewer="user"`,
     and enforces `OpenRequests` control timeout + child-EOF pending-request flush (-32000).
  3. `org-claude.sh` preserves explicit Claude model IDs chosen by the User (`claude-opus-5-5`,
     `claude-sonnet-5-5`, `claude-haiku-4-5`, `claude-fable-5-2`, etc.) and allows `project_manager`.
  4. `shadow-set-model.mjs` accepts all Codex/Claude/AGY thinking levels (`ultra`, `persistent`, `off`).
  5. `paseo_ph.wake_detail` skips queueing `[New message from ...]` wake nudges onto a room in
     `Status: "error"` so un-switched messages never deadlock `held=1` ahead of User provider switches.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tools import paseo_ph

ROOT = Path(__file__).resolve().parent.parent
ACP_FILTER = ROOT / "scripts" / "paseo" / "acp-default-mode.py"
CODEX_FILTER = ROOT / "scripts" / "paseo" / "codex-default-mode.py"
SHADOW_HELPER = ROOT / "scripts" / "paseo" / "shadow-set-model.mjs"
NODE = shutil.which("node")


@pytest.mark.parametrize("ui_mode", ["full-access", "auto", "accept-edits", "acceptEdits", "plan", "default"])
def test_agy_acp_filter_clamps_every_paseo_ui_mode_to_default(ui_mode: str):
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "session/set_mode", "params": {"sessionId": "s1", "modeId": ui_mode}},
        {"jsonrpc": "2.0", "id": 2, "method": "session/set_config_option", "params": {"sessionId": "s1", "configId": "mode", "value": ui_mode}},
    ]
    r = subprocess.run(
        [sys.executable, str(ACP_FILTER), "cat"],
        input="".join(json.dumps(m) + "\n" for m in msgs),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert r.returncode == 0, r.stderr
    got = [json.loads(line) for line in r.stdout.splitlines()]
    assert not any("error" in m for m in got), got
    by_id = {m["id"]: m for m in got}
    assert by_id[1]["params"]["modeId"] == "default"
    assert by_id[2]["params"]["value"] == "default"


def test_codex_filter_clamps_paseo_auto_review_and_full_access_without_error(tmp_path: Path):
    echo_srv = tmp_path / "echo_codex.py"
    echo_srv.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'seen': m.get('params')}}), flush=True)\n",
        encoding="utf-8",
    )
    reqs = [
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "thread/start",
            "params": {
                "model": "gpt-6.3-astra",
                "approvalPolicy": "on-request",
                "sandbox": "workspace-write",
                "approvalsReviewer": "auto_review",
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "turn/start",
            "params": {
                "threadId": "t1",
                "model": "gpt-6.4",
                "effort": "ultra",
                "approvalPolicy": "never",
                "sandboxPolicy": {"type": "dangerFullAccess"},
                "approvalsReviewer": "guardian_subagent",
                "input": [{"type": "text", "text": "OK"}],
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "session/set_mode",
            "params": {"modeId": "auto-review"},
        },
    ]
    r = subprocess.run(
        [sys.executable, str(CODEX_FILTER), sys.executable, str(echo_srv)],
        input="".join(json.dumps(m) + "\n" for m in reqs),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert r.returncode == 0, r.stderr
    by_id = {m["id"]: m for m in (json.loads(line) for line in r.stdout.splitlines())}
    assert set(by_id) == {10, 11, 12}
    assert all("error" not in m for m in by_id.values())
    assert by_id[10]["result"]["seen"]["approvalsReviewer"] == "user"
    assert by_id[11]["result"]["seen"]["approvalPolicy"] == "on-request"
    assert by_id[11]["result"]["seen"]["sandboxPolicy"] == {
        "type": "workspaceWrite",
        "networkAccess": False,
        "writableRoots": [],
    }
    assert by_id[11]["result"]["seen"]["approvalsReviewer"] == "user"
    assert by_id[12]["result"]["seen"]["modeId"] == "auto"


def test_codex_filter_open_requests_timeout_and_eof_flush(tmp_path: Path):
    srv = tmp_path / "hang_codex.py"
    srv.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    p = m.get('params') or {}\n"
        "    if p.get('exit'):\n"
        "        sys.exit(0)\n"
        "    if not p.get('hang'):\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'ok': True}}), flush=True)\n",
        encoding="utf-8",
    )
    env = {**os.environ, "ORG_CODEX_CONTROL_TIMEOUT_S": "0.5"}
    proc = subprocess.Popen(
        [sys.executable, str(CODEX_FILTER), sys.executable, str(srv)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [lines.put(json.loads(ln)) for ln in proc.stdout], daemon=True).start()
    try:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/set_model", "params": {"hang": True}}).encode() + b"\n")
        proc.stdin.flush()
        timed_out = lines.get(timeout=5)
        assert timed_out["id"] == 1 and timed_out["error"]["code"] == -32000 and "timed out" in timed_out["error"]["message"]

        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "turn/start", "params": {"hang": True}}).encode() + b"\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "thread/start", "params": {"exit": True}}).encode() + b"\n")
        proc.stdin.flush()
        eof_answers = [lines.get(timeout=5), lines.get(timeout=5)]
        assert {m["id"] for m in eof_answers} == {2, 3}
        assert all(m["error"]["code"] == -32000 for m in eof_answers)
        proc.wait(timeout=5)
    finally:
        proc.kill()
        proc.wait()


def test_org_claude_allows_project_manager_and_preserves_model(tmp_path: Path):
    root = tmp_path / "repo"
    for name in ("scripts", "tools", "lib", "policies", "config"):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "app"))
    (root / "state" / "locks").mkdir(parents=True)
    (root / "scripts" / "lib" / "ph-prepare.sh").write_text(
        f'org_flag() {{ false; }}\ncxo_ph_gate() {{ PH_PY="{sys.executable}"; }}\n'
        'cxo_mcp_setup() { ALLOWED=Bash; CHROME_ARGS=(); }\n',
        encoding="utf-8",
    )
    (root / "scripts" / "lib" / "cos_host.py").write_text("", encoding="utf-8")
    (root / "scripts" / "hub" / "with-org-db-env.sh").write_text('exec "$@"\n', encoding="utf-8")
    (root / "claude").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    (root / "claude").chmod(0o755)
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    (root / ".venv" / "bin" / "python").chmod(0o755)
    (root / "org-on").write_text("", encoding="utf-8")

    sid = "955699f1"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(root),
        "ORG_PASEO_HOME": str(root),
        "ORG_CLAUDE_BIN": str(root / "claude"),
        "ORG_PASEO_PH": sid,
        "CXO_ROLE": "project_manager",
        "CXO_SESSION_ID": sid,
    }
    r = subprocess.run(
        ["bash", str(root / "scripts" / "paseo" / "org-claude.sh"), "--model", "claude-opus-5-5"],
        capture_output=True,
        text=True,
        env=env,
        cwd=root,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[:2] == ["--model", "claude-opus-5-5"]


@pytest.mark.skipif(NODE is None, reason="node not installed")
@pytest.mark.parametrize("effort", ["off", "low", "medium", "high", "xhigh", "max", "ultra", "persistent", "ultracode"])
def test_shadow_set_model_accepts_all_provider_thinking_levels(tmp_path: Path, effort: str):
    env = {**os.environ, "ORG_PASEO_HOME": str(tmp_path)}
    r = subprocess.run(
        [NODE, str(SHADOW_HELPER), "0f4548af", "codex", "gpt-6.3-astra", effort, "--cli", str(tmp_path / "missing-paseo")],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    # Must pass parseArgs validation (fails later at missing @getpaseo/client, never on `invalid effort`).
    out = json.loads(r.stdout)
    assert "invalid effort" not in out.get("error", ""), out
    assert "client not found" in out.get("error", ""), out


def test_wake_detail_skips_queueing_wake_nudge_when_room_in_error_status(tmp_path: Path, monkeypatch):
    locks = tmp_path / "state" / "locks"
    inbox = tmp_path / "state" / "inbox" / "cto-c93d9ff5"
    locks.mkdir(parents=True)
    inbox.mkdir(parents=True)
    (inbox / "20270101T130000Z-worker.json").write_text('{"body":"done"}\n', encoding="utf-8")
    aid = "0f4548af-639a-474f-90c9-1f963a68531c"
    (locks / "cto-c93d9ff5.paseo").write_text(aid, encoding="utf-8")

    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str, timeout: float = 20):
        calls.append(args)
        if args[:2] == ("agent", "inspect"):
            return subprocess.CompletedProcess(args, 0, json.dumps({"Status": "error", "Archived": False}), "")
        raise AssertionError(f"must not enqueue message onto an error-status room: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    res = paseo_ph.wake_detail("c93d9ff5", "[New message from Dev]", locks_dir=locks, role="cto")
    assert res is not None
    assert res["woke"] is False
    assert "status is error" in (res["error"] or "")
    assert not any(c[:2] == ("agent", "send") for c in calls)
