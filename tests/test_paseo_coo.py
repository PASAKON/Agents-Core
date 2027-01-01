"""SomPong under Paseo: tools/paseo_coo.py and scripts/paseo/coo.sh. Paseo, systemd, tmux and runuser are faked."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_paseo_ph import AID, ROOT, SID, Fake
from tools import clevel_gate, paseo_coo, paseo_ph

GATE = '''import json
def run_pretool(call, client):
    return {"hookSpecificOutput": {"permissionDecision": "ask"}}
'''
INBOX = '''class InboxClient:
    def json(self, *a, **k):
        return {"ok": True}
'''
HOOK = 'python3 "$CLAUDE_PROJECT_DIR/hooks/family_gate.py" '


@pytest.fixture
def home(monkeypatch, tmp_path):
    h = tmp_path / "paseo"
    h.mkdir()
    (h / "org-coo-on").touch()
    locks = tmp_path / "locks"
    locks.mkdir()
    fake = Fake()
    monkeypatch.setattr(paseo_ph, "home", lambda: h)
    monkeypatch.setattr(paseo_ph, "_run", fake)
    monkeypatch.setattr(paseo_coo, "LOCKS_DIR", locks)
    monkeypatch.setattr(paseo_coo, "ROOT", tmp_path)
    monkeypatch.setattr(paseo_coo, "old_cos", lambda: None)
    monkeypatch.setattr(clevel_gate, "live_sessions", lambda *a, **k: [])
    monkeypatch.setattr(paseo_coo.shutil, "chown", lambda *a, **k: None)
    fake.locks = locks
    return fake


def state(**kw):
    paseo_coo.save({"phase": "learning", "nonce": "n1", "sid": SID, "agent": AID, **kw})


def test_phase_needs_the_switch_the_right_chat_and_no_old_coo(home, monkeypatch):
    state()
    assert paseo_coo.phase("n1") == f"learning {SID}"
    for token in ("", "n0"):
        with pytest.raises(paseo_coo.Refused):
            paseo_coo.phase(token)
    state(phase="live")
    assert paseo_coo.phase("n1") == f"live {SID}"
    monkeypatch.setattr(paseo_coo, "old_cos", lambda: "tmux session sompong exists")
    with pytest.raises(paseo_coo.Refused, match="one COS only"):
        paseo_coo.phase("n1")
    state()
    assert paseo_coo.phase("n1") == f"learning {SID}"      # it learns while the old one works
    (paseo_ph.home() / "org-coo-on").unlink()
    with pytest.raises(paseo_coo.Refused, match="switched off"):
        paseo_coo.phase("n1")


def test_live_refuses_while_anything_old_runs(home, monkeypatch):
    state()
    monkeypatch.setattr(paseo_coo, "not_ready", lambda: "org-sompong-agy-fallback.service is active, enabled")
    with pytest.raises(paseo_coo.Refused, match="agy-fallback"):
        paseo_coo.live()
    assert paseo_coo.load()["phase"] == "learning" and not list(home.locks.glob("*.paseo"))


def test_not_ready_names_what_is_missing(monkeypatch, tmp_path):
    units = {u: ("inactive", "disabled") for u in paseo_coo.OLD_UNITS}
    monkeypatch.setattr(paseo_coo, "old_cos", lambda: None)
    monkeypatch.setattr(paseo_coo, "_out", lambda *c: (0, units[c[2]][c[1] == "is-enabled"], ""))
    monkeypatch.setattr(paseo_coo, "SOMPONG_DIR", tmp_path)
    monkeypatch.setattr(paseo_coo, "DB_URL_FILE", tmp_path / "url")
    assert "is missing" in paseo_coo.not_ready()
    (tmp_path / "url").touch()
    (tmp_path / "channel").mkdir()
    server = tmp_path / "channel/server.py"
    server.write_text("")
    assert "leave the messages" in paseo_coo.not_ready()
    server.write_text("SOMPONG_DELIVERY")
    assert paseo_coo.not_ready() is None
    for unit in paseo_coo.OLD_UNITS:
        for bad in (("active", "disabled"), ("inactive", "enabled")):
            units[unit] = bad
            assert unit in paseo_coo.not_ready()
        units[unit] = ("inactive", "disabled")


@pytest.mark.parametrize("active,tmux,ok", [
    ("inactive", (1, "", "can't find session: sompong"), True), ("inactive", (1, "", "no current target"), True),
    ("active", (1, "", "can't find session"), False),
    ("", (1, "", "can't find session"), False), ("inactive", (0, "", ""), False), ("inactive", (1, "", "odd"), False)])
def test_only_a_clear_no_means_the_old_coo_is_gone(monkeypatch, active, tmux, ok):
    monkeypatch.setattr(paseo_coo, "_out", lambda *c: (3, active, "") if c[0] == "systemctl" else tmux)
    assert (paseo_coo.old_coo() is None) is ok


def test_no_note_to_the_chat_looks_like_a_message_to_the_family_gate():
    assert "<channel" not in (paseo_coo.LEARN + paseo_coo.LIVE).lower()


def test_restart_note_skips_the_coo(home, monkeypatch):
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", home.locks)
    (home.locks / f"coo-{SID}.paseo").write_text(AID)
    home.answers["agent ls"] = (0, "[]", "")
    paseo_ph.tell_restarted(gap_s=0, wait_s=0)
    assert not any("send" in c for c in home.calls)


@pytest.fixture
def box(tmp_path):
    """coo.sh with a fake root: `runuser -u sompong -- cmd` runs cmd, claude prints what it got."""
    root, repo, user, bin_ = (tmp_path / n for n in ("root", "sompong", "home", "bin"))
    shutil.copytree(ROOT / "scripts", root / "scripts")
    shutil.copytree(ROOT / ".claude", root / ".claude", ignore=shutil.ignore_patterns("skills", "worktrees"))
    (root / "tools").mkdir()
    shutil.copy2(ROOT / "tools/agy_permit.py", root / "tools")   # acp-default-mode.py reads it
    (root / "tools/paseo_coo.py").write_text("import os; print(os.environ['FAKE_PHASE'])")
    if os.geteuid() == 0:      # the fake runuser stays root, which the check would refuse
        for rel in ("scripts/paseo/cos-gate-check.py", "scripts/paseo/coo-gate-check.py"):
            check = root / rel
            check.write_text(check.read_text().replace("os.geteuid() == 0", "False"))
    # The real one needs the org's venv; it has its own tests.
    (root / "scripts/lib/cxo_mcp_config.py").write_text(
        "import sys\nif '--print-allowed' in sys.argv: print('mcp__org__x')\nelse: open(sys.argv[-1], 'w').write('{}')")
    for d in (repo / ".claude", repo / "hooks", repo / "channel", user / ".local/bin", bin_, tmp_path / "coo"):
        d.mkdir(parents=True)
    groups = lambda word: [{"matcher": "", "hooks": [{"type": "command", "command": HOOK + word}]}]  # noqa: E731
    (repo / ".claude/settings.json").write_text(json.dumps(
        {"hooks": {"UserPromptSubmit": groups("prompt"), "PreToolUse": groups("pretool")}}))
    (repo / "hooks/family_gate.py").write_text(GATE)
    (repo / "channel/inbox_client.py").write_text(INBOX)
    (repo / "channel/server.py").write_text("SOMPONG_DELIVERY")
    (repo / ".mcp.json").write_text("{}")
    fakes = {
        bin_ / "id": f'[ "$2" = sompong ] && echo {os.getuid() or 1000} || echo 0',
        bin_ / "getent": f"echo sompong:x:1:1::{user}:/bin/bash",
        bin_ / "runuser": 'echo "runuser $2" >&2; shift 3; exec "$@"',
        bin_ / "chgrp": "exit 0",
        user / ".local/bin/claude": 'env | sed "s/^/ENV /"; printf "ARG %s\\n" "$@"; pwd',
        bin_ / "agy": 'env | sed "s/^/ENV /"; printf "ARG %s\\n" "$@"; pwd',
    }
    for path, body in fakes.items():
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def run(*args, phase=f"live {SID}", script="org-claude.sh", stdin="", **env):
        e = {"PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(tmp_path), "SOMPONG_DIR": str(repo), "FAKE_PHASE": phase,
             "ORG_PASEO_COO_DIR": str(tmp_path / "coo"), "ORG_PASEO_COO": "n1", "ORG_PASEO_HOME": str(tmp_path),
             "ORG_PASEO_COO_AGY_DIR": str(tmp_path / "coo-agy"),
             "ORG_CLAUDE_BIN": "/nonexistent/root-claude",      # root's claude: never the one that starts
             "ORG_DB_URL": "secret-dsn", "PASEO_PASSWORD": "secret-pw", "PASEO_HOME": "/x", **env}
        return subprocess.run(["bash", str(root / "scripts/paseo" / script), *args], env=e, text=True, capture_output=True, input=stdin)

    run.repo, run.coo, run.user, run.root, run.home = repo, tmp_path / "coo", user, root, tmp_path
    return run


def test_live_runs_as_sompong_with_only_the_listed_environment(box):
    r = box("--model=m", "--permission-mode=bypassPermissions", "--allow-dangerously-skip-permissions",
            "--setting-sources=user,project,local", CLAUDE_CODE_ENTRYPOINT="sdk-ts")
    assert r.returncode == 0, r.stderr
    assert "runuser sompong" in r.stderr
    env = {line[4:].split("=")[0] for line in r.stdout.splitlines() if line.startswith("ENV ")}
    assert "secret" not in r.stdout and not {e for e in env if e.startswith("PASEO") or e == "ORG_DB_URL"}
    for want in ("ENV SOMPONG_COO_SESSION=1", "ENV SOMPONG_DELIVERY=paseo", "ENV MCP_TIMEOUT=90000", f"ENV CXO_SESSION_ID={SID}",
                 "ENV CLAUDE_CODE_ENTRYPOINT=sdk-ts", "ARG --permission-mode=auto", "ARG --strict-mcp-config",
                 "ARG mcp__sompong__reply", str(box.repo)):
        assert want in r.stdout
    assert "skip-permissions" not in r.stdout and "development-channels" not in r.stdout
    hooks = json.loads((box.coo / "settings.json").read_text())["hooks"]
    assert "pointer.txt" in json.dumps(hooks["SessionStart"]) and "UserPromptSubmit" in hooks


def test_learning_has_three_reading_tools_and_no_server(box):
    r = box(phase=f"learning {SID}")
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("ARG Read,Grep,Glob") == 2 and "--strict-mcp-config" in r.stdout
    assert "--mcp-config" not in r.stdout.replace("--strict-mcp-config", "") and "CXO_ROLE" not in r.stdout


def test_it_does_not_start_when_something_cannot_be_confirmed(box):
    settings, gate = box.repo / ".claude/settings.json", box.repo / "hooks/family_gate.py"
    good = settings.read_text()

    def refused(*args, why, **env):
        r = box(*args, **env)
        assert r.returncode == 2 and why in r.stderr and "ENV " not in r.stdout, r.stderr

    refused("--mcp-config", "{}", why="its own MCP server")
    refused("--setting-sources=user", why="family gate")
    refused("--setting-sources", "user,local", why="family gate")
    refused(why="two org identities", CXO_ROLE="cto")
    settings.write_text(json.dumps({**json.loads(good), "disableAllHooks": True}))
    refused(why="switches all hooks off")
    settings.write_text(json.dumps({"hooks": {}}))
    refused(why="has no family gate")
    settings.write_text(good)
    gate.write_text("def run_pretool(call, client): return None")
    refused(why="unknown turn")
    gate.write_text(GATE)
    (box.repo / "channel/server.py").write_text("")
    refused(why="SOMPONG_DELIVERY")
    (box.repo / "channel/inbox_client.py").write_text("class InboxClient:\n    def json(self, *a, **k): raise OSError('down')")
    refused(why="down", phase=f"learning {SID}")


@pytest.mark.parametrize("cli", ["opencode"])
def test_no_other_ai(box, cli):
    r = box(cli, "acp", script="org-other.sh")
    assert r.returncode == 2 and "is not allowed" in r.stderr


def agy_login(box, name="antigravity-oauth-token"):
    token = box.user / ".gemini/antigravity-cli" / name
    token.parent.mkdir(parents=True)
    token.write_text("x")


@pytest.mark.parametrize("login", ["antigravity-oauth-token", "antigravity-oauth-token-unified"])
def test_agy_starts_as_sompong_behind_the_filter(box, login):
    (box.home / "org-agy-coo-on").touch()
    agy_login(box, login)
    r = box("agy", "acp", script="org-other.sh")
    assert r.returncode == 0, r.stderr
    assert "runuser sompong" in r.stderr and "secret" not in r.stdout
    for want in ("ENV ORG_PASEO=1", "ENV SOMPONG_DELIVERY=paseo", "ENV SOMPONG_COO_SESSION=1", f"ENV CXO_SESSION_ID={SID}",
                 "ARG acp", f"ARG {box.root}/scripts/paseo/agy-hooks", str(box.repo)):
        assert want in r.stdout, want
    assert (box.home / "coo-agy/agy").samefile(box.home / "bin/agy")
    assert "ORG_AGY_NO_PROMPT" not in r.stdout
    (box.home / "org-agy-no-prompt-on").touch()
    assert "ENV ORG_AGY_NO_PROMPT=1" in box("agy", "acp", script="org-other.sh").stdout


def test_agy_for_the_coo_needs_the_flag_a_login_the_role_and_the_guards(box):
    ask = '{"jsonrpc":"2.0","id":7,"method":"initialize","params":{}}\n'

    def refused(*args, why, **env):
        r = box("agy", "acp", *args, script="org-other.sh", stdin=ask, **env)
        assert r.returncode == 2 and why in r.stderr and "ENV " not in r.stdout, r.stderr
        answer = json.loads(r.stdout)
        assert answer["id"] == 7 and "Claude" in answer["error"]["message"]

    refused(why="switched off for the COS")
    (box.home / "org-agy-coo-on").touch()
    refused(why="no AGY login")
    agy_login(box)
    refused(why="still learns", phase=f"learning {SID}")
    refused(why="not allowed for the COS", CXO_ROLE="cto")
    refused("--dangerously-skip-permissions", why="skip permissions")
    r_auto = box("agy", "acp", "--mode=auto", script="org-other.sh")
    assert r_auto.returncode == 0 and "ARG --mode=default" in r_auto.stdout
    (box.root / "scripts/hook-agy-guard-bridge.py").write_text("raise SystemExit(1)")
    refused(why="guards do not work")
