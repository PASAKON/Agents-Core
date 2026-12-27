"""COS (SomPong) on Codex: scripts/paseo/org-other.sh, cos.sh, cos-codex.py."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SID = "11223344"

GATE = """import json
def run_pretool(call, client):
    return {"hookSpecificOutput": {"permissionDecision": "ask"}}
"""
INBOX = """class InboxClient:
    def json(self, *a, **k):
        return {"ok": True, "events": []}
"""
HOOK = 'python3 "$CLAUDE_PROJECT_DIR/hooks/family_gate.py" '

# Minimal fake codex binary that:
#  - answers `app-server` initialize + hooks/list with managed/trusted guards (unless FAKE_UNTRUSTED=1)
#  - otherwise prints ENV/ARG/cwd for launch assertions
FAKE_CODEX_PY = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

if "app-server" in sys.argv[1:] and os.environ.get("FAKE_CODEX_PRINT") != "1":
    bridge = os.environ.get("ORG_CODEX_GUARD_BRIDGE", "")
    untrusted = os.environ.get("FAKE_UNTRUSTED") == "1"
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("id") == 1:
            print(json.dumps({"id": 1, "result": {}}), flush=True)
        elif msg.get("id") == 2:
            hooks = []
            for ev in ("preToolUse", "userPromptSubmit", "stop"):
                hooks.append({
                    "eventName": ev,
                    "enabled": True,
                    "trustStatus": "untrusted" if untrusted else "managed",
                    "command": f"python3 {bridge} {ev}",
                })
            print(json.dumps({"id": 2, "result": {"data": [{"hooks": hooks}]}}), flush=True)
            break
    sys.exit(0)

for k, v in sorted(os.environ.items()):
    print(f"ENV {k}={v}")
for a in sys.argv[1:]:
    print(f"ARG {a}")
print(os.getcwd())
"""


def _load_cos_codex():
    path = ROOT / "scripts" / "paseo" / "cos-codex.py"
    spec = importlib.util.spec_from_file_location("cos_codex_mod", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["cos_codex_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_hooks_json(codex_home: Path, bridge: Path) -> None:
    codex_home.mkdir(parents=True, exist_ok=True)
    data = {
        "hooks": {
            ev: [{"matcher": "*", "hooks": [{"type": "command", "command": f"python3 {bridge} {ev}"}]}]
            for ev in ("PreToolUse", "UserPromptSubmit", "Stop")
        }
    }
    (codex_home / "hooks.json").write_text(json.dumps(data), encoding="utf-8")


def _write_config_toml(codex_home: Path, text: str = "[features]\nhooks = true\n") -> None:
    codex_home.mkdir(parents=True, exist_ok=True)
    (codex_home / "config.toml").write_text(text, encoding="utf-8")


@pytest.fixture
def cos_box(tmp_path: Path):
    root, repo, user, bin_, fake_root_home = (
        tmp_path / n for n in ("root", "sompong", "home", "bin", "root-home")
    )
    shutil.copytree(ROOT / "scripts", root / "scripts")
    shutil.copytree(ROOT / ".claude", root / ".claude", ignore=shutil.ignore_patterns("skills", "worktrees"))
    (root / "tools").mkdir()
    shutil.copy2(ROOT / "tools" / "agy_permit.py", root / "tools")
    (root / "tools" / "paseo_coo.py").write_text("import os; print(os.environ['FAKE_PHASE'])", encoding="utf-8")
    (root / "scripts" / "lib" / "cxo_mcp_config.py").write_text(
        "import sys\nif '--print-allowed' in sys.argv: print('mcp__org__x')\nelse: open(sys.argv[-1], 'w').write('{}')",
        encoding="utf-8",
    )
    # In root-owned CI containers, fake runuser stays uid 0, so only patch euid check when euid==0.
    if os.geteuid() == 0:
        gate_check = root / "scripts/paseo/cos-gate-check.py"
        gate_check.write_text(gate_check.read_text(encoding="utf-8").replace("os.geteuid() == 0", "False"), encoding="utf-8")
        cc = root / "scripts/paseo/cos-codex.py"
        cc.write_text(cc.read_text(encoding="utf-8").replace("eff_euid == 0", "False"), encoding="utf-8")

    for d in (
        repo / ".claude", repo / "hooks", repo / "channel",
        user / ".local" / "bin", user / ".codex",
        fake_root_home / ".codex",
        bin_, tmp_path / "coo",
    ):
        d.mkdir(parents=True)

    groups = lambda word: [{"matcher": "", "hooks": [{"type": "command", "command": HOOK + word}]}]  # noqa: E731
    (repo / ".claude" / "settings.json").write_text(json.dumps(
        {"hooks": {"UserPromptSubmit": groups("prompt"), "PreToolUse": groups("pretool")}}
    ), encoding="utf-8")
    (repo / "hooks" / "family_gate.py").write_text(GATE, encoding="utf-8")
    (repo / "channel" / "inbox_client.py").write_text(INBOX, encoding="utf-8")
    (repo / "channel" / "server.py").write_text("SOMPONG_DELIVERY", encoding="utf-8")
    (repo / ".mcp.json").write_text("{}", encoding="utf-8")

    bridge = root / "scripts" / "hook-codex-guard-bridge.py"
    _write_hooks_json(user / ".codex", bridge)
    _write_config_toml(user / ".codex")

    fakes = {
        bin_ / "id": f'#!/bin/bash\n[ "$2" = sompong ] && echo "${{FAKE_SOMPONG_UID:-{os.getuid() or 1000}}}" || echo 0\n',
        bin_ / "getent": f"#!/bin/bash\necho sompong:x:1:1::{user}:/bin/bash\n",
        bin_ / "runuser": '#!/bin/bash\necho "runuser $2" >&2; shift 3; exec "$@"\n',
        bin_ / "chgrp": "#!/bin/bash\nexit 0\n",
        user / ".local" / "bin" / "claude": '#!/bin/bash\nenv | sed "s/^/ENV /"; printf "ARG %s\\n" "$@"; pwd\n',
        bin_ / "agy": '#!/bin/bash\nenv | sed "s/^/ENV /"; printf "ARG %s\\n" "$@"; pwd\n',
        bin_ / "codex": FAKE_CODEX_PY,
    }
    for path, body in fakes.items():
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def run(*args, phase=f"live {SID}", stdin="", **env):
        e = {
            "PATH": f"{bin_}:{os.environ['PATH']}",
            "HOME": str(fake_root_home),
            "SOMPONG_DIR": str(repo),
            "FAKE_PHASE": phase,
            "ORG_PASEO_COS_DIR": str(tmp_path / "coo"),
            "ORG_PASEO_COS": "n1",
            "ORG_PASEO_HOME": str(tmp_path),
            "ORG_PASEO_COS_AGY_DIR": str(tmp_path / "coo-agy"),
            "ORG_PASEO_COS_CODEX_DIR": str(tmp_path / "coo-codex"),
            "ORG_DB_URL": "secret-dsn",
            "PASEO_PASSWORD": "secret-pw",
            **env,
        }
        return subprocess.run(
            ["bash", str(root / "scripts" / "paseo" / "org-other.sh"), *args],
            env=e, text=True, capture_output=True, input=stdin, timeout=30,
        )

    run.root, run.repo, run.user, run.home, run.root_home, run.bridge = (
        root, repo, user, tmp_path, fake_root_home, bridge
    )
    return run


def test_cos_codex_refused_without_switch(cos_box):
    (cos_box.user / ".codex" / "auth.json").write_text('{"token":"ok"}', encoding="utf-8")
    r = cos_box("codex", "acp")
    assert r.returncode == 2
    assert "switched off for the COS" in r.stderr
    assert "ENV " not in r.stdout


def test_cos_codex_refused_without_bridge_or_login_or_learning_or_root_user(cos_box):
    (cos_box.home / "org-codex-cos-on").touch()
    # Even if root has a Codex login, sompong MUST have its own.
    (cos_box.root_home / ".codex" / "auth.json").write_text('{"token":"root"}', encoding="utf-8")
    r_nologin = cos_box("codex", "acp")
    assert r_nologin.returncode == 2 and "no Codex login" in r_nologin.stderr

    (cos_box.user / ".codex" / "auth.json").write_text('{"token":"sompong"}', encoding="utf-8")
    assert cos_box("codex", "acp", phase=f"learning {SID}").returncode == 2
    assert cos_box("codex", "acp", CXO_ROLE="cto").returncode == 2

    # Unix user resolving to uid 0 must be refused.
    r_root = cos_box("codex", "acp", FAKE_SOMPONG_UID="0")
    assert r_root.returncode == 2 and "is root" in r_root.stderr

    # Missing bridge must be refused.
    cos_box.bridge.unlink()
    r_nobridge = cos_box("codex", "acp")
    assert r_nobridge.returncode == 2 and "guard bridge is missing" in r_nobridge.stderr


@pytest.mark.parametrize("bad_toml", [
    'approval_policy = "never"\n[features]\nhooks = true\n',
    'sandbox_mode = "danger-full-access"\n[features]\nhooks = true\n',
    '[profiles.fast]\napproval_policy = "never"\n[features]\nhooks = true\n',
    '[profiles.open]\nsandbox_mode = "danger-full-access"\n[features]\nhooks = true\n',
    "[features]\nhooks = false\n",
])
def test_cos_codex_refuses_unsafe_config_toml(cos_box, bad_toml):
    (cos_box.home / "org-codex-cos-on").touch()
    (cos_box.user / ".codex" / "auth.json").write_text('{"token":"sompong"}', encoding="utf-8")
    _write_config_toml(cos_box.user / ".codex", bad_toml)
    r = cos_box("codex", "acp")
    assert r.returncode == 2 and "failed org guard check" in r.stderr


@pytest.mark.parametrize("flag_args", [
    ["-a", "never"],
    ["--ask-for-approval=never"],
    ["-s", "danger-full-access"],
    ["--sandbox=danger-full-access"],
    ["-c", "approval_policy=never"],
    ["-c", "sandbox_mode=danger-full-access"],
    ["--dangerously-bypass-approvals-and-sandbox"],
])
def test_cos_codex_refuses_unsafe_cli_flags(cos_box, flag_args):
    (cos_box.home / "org-codex-cos-on").touch()
    (cos_box.user / ".codex" / "auth.json").write_text('{"token":"sompong"}', encoding="utf-8")
    r = cos_box("codex", "acp", *flag_args)
    assert r.returncode == 2 and "skip permissions" in r.stderr


def test_cos_codex_problem_before_start_checks_root_trust_and_bridge(tmp_path: Path):
    mod = _load_cos_codex()
    codex_home = tmp_path / "codex_home"
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    bridge = root / "scripts" / "hook-codex-guard-bridge.py"
    bridge.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    _write_hooks_json(codex_home, bridge)
    _write_config_toml(codex_home)
    env = {"SOMPONG_COO_SESSION": "1"}

    # root (euid=0) refused
    assert "root" in mod.problem_before_start(
        tmp_path, "codex", root=root, codex_home=codex_home, system_dir=tmp_path / "sys",
        euid=0, env=env, bridge_check=lambda _r: True, trust_check=lambda *_a: None,
    )
    # missing bridge failure check refused
    assert "do not work" in mod.problem_before_start(
        tmp_path, "codex", root=root, codex_home=codex_home, system_dir=tmp_path / "sys",
        euid=1001, env=env, bridge_check=lambda _r: False, trust_check=lambda *_a: None,
    )
    # untrusted hooks refused (never skip)
    assert "not trust" in mod.problem_before_start(
        tmp_path, "codex", root=root, codex_home=codex_home, system_dir=tmp_path / "sys",
        euid=1001, env=env, bridge_check=lambda _r: True,
        trust_check=lambda *_a: "Codex does not trust org hooks: preToolUse",
    )
    # real bridge denies .env read check
    assert mod.guards_work(ROOT) is True
    # all checks pass -> None
    assert mod.problem_before_start(
        tmp_path, "codex", root=root, codex_home=codex_home, system_dir=tmp_path / "sys",
        euid=1001, env=env, bridge_check=lambda _r: True, trust_check=lambda *_a: None,
    ) is None


def test_cos_codex_filter_blocks_family_message_and_bypass_requests():
    mod = _load_cos_codex()

    class FakeInbox:
        def ceo(self, ids):
            return set()

    filt = mod.CosCodexFilter(mod.cos_agy.Filter(FakeInbox(), []), "COS note")
    # Non-CEO <channel ...> message never reaches Codex
    line = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "session/prompt",
        "params": {"prompt": [{"type": "text", "text": '<channel event_id="ev-fam">hi</channel>'}]},
    }).encode()
    out, reply = filt.to_agent(line)
    assert out is None and reply["error"]["code"] == -32001

    # Bypass request refused immediately without forwarding
    bypass = json.dumps({
        "jsonrpc": "2.0", "id": 2, "method": "session/set_config_option",
        "params": {"configId": "approval_policy", "value": "never"},
    }).encode()
    out2, reply2 = filt.to_agent(bypass)
    assert out2 is None and reply2["error"]["code"] == -32602


def test_cos_codex_starts_as_sompong_when_all_guards_pass(cos_box):
    (cos_box.home / "org-codex-cos-on").touch()
    (cos_box.user / ".codex" / "auth.json").write_text('{"token":"sompong"}', encoding="utf-8")
    r = cos_box("codex", "acp", FAKE_CODEX_PRINT="1", stdin="")
    assert r.returncode == 0, r.stderr
    assert "runuser sompong" in r.stderr
    assert "secret" not in r.stdout
    assert f"ENV CODEX_HOME={cos_box.user / '.codex'}" in r.stdout
    assert "ENV SOMPONG_COO_SESSION=1" in r.stdout
    assert "ENV ORG_PASEO=1" in r.stdout
    assert f"ENV CXO_SESSION_ID={SID}" in r.stdout


def test_cos_agy_still_works_unchanged(cos_box):
    (cos_box.home / "org-agy-coo-on").touch()
    tok = cos_box.user / ".gemini" / "antigravity-cli" / "antigravity-oauth-token-unified"
    tok.parent.mkdir(parents=True, exist_ok=True)
    tok.write_text("x", encoding="utf-8")
    r = cos_box("agy", "acp")
    assert r.returncode == 0, r.stderr
    assert "runuser sompong" in r.stderr
    assert "ENV ORG_PASEO=1" in r.stdout
