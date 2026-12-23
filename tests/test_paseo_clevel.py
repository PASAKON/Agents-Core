"""A C-level under Paseo (tools/paseo_clevel.py, scripts/paseo/org-claude.sh). Paseo and tmux are faked."""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from tests.test_paseo_ph import AID, ROOT, SID, Fake, err, ph_repo  # noqa: F401 (fixture)
from tools import clevel_gate, paseo_clevel, paseo_ph

ROLE = "cgo"


@pytest.fixture
def paseo(monkeypatch, tmp_path):
    f = Fake()
    f.rooms = subprocess.CompletedProcess([], 0, "", "")
    f.locks = tmp_path / "locks"
    f.locks.mkdir()
    f.answers["run"] = (0, json.dumps({"agentId": AID}), "")
    (tmp_path / "org-clevel-on").write_text(f"{ROLE}\n")
    monkeypatch.setenv("ORG_PASEO_HOME", str(tmp_path))
    monkeypatch.setenv("ORG_SINGLE_CLEVEL", "0")
    monkeypatch.delenv("ORG_CLEVEL_EMERGENCY", raising=False)
    monkeypatch.setattr(paseo_ph, "_run", f)
    monkeypatch.setattr(paseo_ph, "home", lambda: tmp_path)
    monkeypatch.setattr(paseo_ph, "config_problem", lambda: None)
    monkeypatch.setattr(clevel_gate, "_self_host", lambda: "contabo")
    monkeypatch.setattr(paseo_clevel, "tmux_rooms", lambda role: [])
    for mod in (paseo_ph, paseo_clevel, clevel_gate):
        monkeypatch.setattr(mod, "LOCKS_DIR", f.locks)
    return f


def claim(paseo, sid=SID):
    (paseo.locks / f"{ROLE}-{sid}.paseo").write_text(AID)


def tmux_lock(paseo, sid=SID):
    (paseo.locks / f"{ROLE}-{sid}.lock").write_text(str(os.getpid()))


def test_start_claims_and_names_the_role(paseo):
    out = paseo_clevel.start(ROLE)
    run = next(c for c in paseo.calls if c[0] == "run")
    sid = out["session_id"]
    assert (paseo.locks / f"{ROLE}-{sid}.paseo").read_text() == AID
    for want in (f"ORG_PASEO_CLEVEL={sid}", f"CXO_ROLE={ROLE}", f"CXO_SESSION_ID={sid}", f"org.role={ROLE}"):
        assert want in run
    assert not any("ORG_DB_URL" in a or "ORG_PASEO_PH" in a for a in run)
    with pytest.raises(paseo_clevel.Refused, match="already live"):
        paseo_clevel.start(ROLE)
    assert sum(c[0] == "run" for c in paseo.calls) == 1


@pytest.mark.parametrize("role,why", [("cmo", "switched off"), ("coo", "does not run in Paseo"),
                                      ("project_head", "does not run in Paseo")])
def test_only_listed_roles(paseo, role, why):
    with pytest.raises(paseo_clevel.Refused, match=why):
        paseo_clevel.start(role)
    assert not list(paseo.locks.glob("*.paseo"))


def test_contabo_only(paseo, monkeypatch):
    monkeypatch.setattr(clevel_gate, "_self_host", lambda: "mac")
    assert "Contabo only" in paseo_clevel.refusal(ROLE)


def test_a_tmux_session_blocks_it_under_any_id(paseo, monkeypatch):
    monkeypatch.setattr(clevel_gate, "_pid_is_launcher", lambda pid, role=None: True)
    tmux_lock(paseo)
    assert "already live" in paseo_clevel.refusal(ROLE)
    assert "live in tmux" in paseo_clevel.refusal(ROLE, SID)  # its own id, resumed in tmux


def test_a_tmux_room_without_a_lock_blocks_it(paseo, monkeypatch):
    monkeypatch.setattr(paseo_clevel, "tmux_rooms", lambda role: [f"{role}-ffffffff"])
    assert "exists" in paseo_clevel.refusal(ROLE)


@pytest.mark.parametrize("rc,out,stderr,rooms", [
    (0, "cgo-1\ncmo-2\n", "", ["cgo-1"]), (1, "", "no server running on /tmp/x", []),
    (1, "", "error connecting to /tmp/x (No such file or directory)", []), (1, "", "boom", None)])
def test_tmux_rooms(monkeypatch, rc, out, stderr, rooms):
    monkeypatch.setattr(paseo_clevel.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, rc, out, stderr))
    if rooms is None:
        with pytest.raises(paseo_clevel.Refused):
            paseo_clevel.tmux_rooms(ROLE)
    else:
        assert paseo_clevel.tmux_rooms(ROLE) == rooms


def test_a_silent_daemon_leaves_no_claim(paseo):
    paseo.answers["ls"] = None
    with pytest.raises(paseo_clevel.Refused, match="does not answer"):
        paseo_clevel.start(ROLE)
    assert not list(paseo.locks.glob("*.paseo"))


def test_failed_start_frees_the_role_and_an_unconfirmed_one_keeps_it(paseo):
    paseo.answers["run"] = (1, "", "no")
    with pytest.raises(paseo_clevel.Refused, match="start failed"):
        paseo_clevel.start(ROLE)
    assert not list(paseo.locks.glob("*.paseo"))
    paseo.answers["run"] = None
    with pytest.raises(paseo_clevel.Refused, match="not confirmed"):
        paseo_clevel.start(ROLE)
    assert len(list(paseo.locks.glob("*.paseo"))) == 1


@pytest.mark.parametrize("sid", [SID, "ffffffff"])
def test_tmux_launchers_see_the_paseo_session(paseo, monkeypatch, capsys, sid):
    monkeypatch.setenv("ORG_SINGLE_CLEVEL", "1")
    claim(paseo)
    argv = ["check", "--role", ROLE, "--session", sid, "--host", "contabo", "--locks-dir", str(paseo.locks)]
    assert clevel_gate.main(argv) == 1
    assert "Paseo" in capsys.readouterr().err
    paseo.answers["inspect"] = err("AGENT_NOT_FOUND")
    assert clevel_gate.main(argv) == 0


def _open_chat(repo, role=ROLE, **extra):
    env = {"PATH": os.environ["PATH"], "HOME": str(repo), "ORG_PASEO_HOME": str(repo), "ORG_HOST": "contabo",
           "ORG_SINGLE_CLEVEL": "0", "ORG_CLAUDE_BIN": str(repo / "claude"), "ORG_PASEO_CLEVEL": SID,
           "CXO_ROLE": role, "CXO_SESSION_ID": SID, **extra}
    return subprocess.run(["bash", str(repo / "scripts" / "paseo" / "org-claude.sh"), "--model", "m"],
                          capture_output=True, text=True, env=env, cwd=repo, timeout=60)


def test_the_wrapper_opens_a_claimed_c_level_only(ph_repo):  # noqa: F811
    locks, flag = ph_repo / "state" / "locks", ph_repo / "org-clevel-on"
    (ph_repo / "claude").write_text('#!/bin/sh\necho "${CTO_SESSION_ID:-none}"\nprintf "%s\\n" "$@"\n')
    r = _open_chat(ph_repo)
    assert r.returncode == 2 and "switched off" in r.stderr
    flag.write_text(f"{ROLE} cto")
    r = _open_chat(ph_repo)
    assert r.returncode == 2 and "no claim" in r.stderr
    assert _open_chat(ph_repo, ORG_PASEO_PH=SID).returncode == 2
    assert not (locks / f"{ROLE}-active").exists()
    for role, cto_id in ((ROLE, "none"), ("cto", SID)):
        (locks / f"{role}-{SID}.paseo").write_text(AID)
        r = _open_chat(ph_repo, role)
        assert r.returncode == 0, r.stderr
        argv = r.stdout.splitlines()
        assert argv[0] == cto_id
        assert argv[argv.index("--effort") + 1] == paseo_clevel.engine(role)[1]
        assert (locks / f"{role}-active").read_text().strip() == SID


def test_other_ai_stays_refused(tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "ORG_PASEO_HOME": str(tmp_path),
           "ORG_PASEO_CLEVEL": SID, "CXO_ROLE": ROLE, "CXO_SESSION_ID": SID}
    for flag in ("org-on", "org-agy-ph-on", "org-clevel-on"):
        (tmp_path / flag).write_text(ROLE)
    r = subprocess.run(["bash", str(ROOT / "scripts" / "paseo" / "org-other.sh"), "agy", "acp"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2 and "not allowed" in r.stderr


def test_pointer_and_conversation_id(tmp_path):
    script = ROOT / "scripts" / "paseo" / "ph_pointer.py"
    code = ("import runpy, sys; from pathlib import Path; m = runpy.run_path(sys.argv[1]); "
            "env = dict(ORG_PASEO_CLEVEL=sys.argv[2], CXO_ROLE='cgo', CXO_SESSION_ID=sys.argv[2]); "
            "print(m['text'](env)); m['record_uuid']({'session_id': '11111111-2222-3333-4444-555555555555'}, "
            "env, Path(sys.argv[3]))")
    r = subprocess.run(["python3", "-c", code, str(script), SID, str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert f"CGO #{SID}" in r.stdout and "roles/cgo.md" in r.stdout and f"state/handoff/cgo-{SID}.md" in r.stdout
    assert (tmp_path / f"cgo-{SID}.uuid").read_text().strip() == "11111111-2222-3333-4444-555555555555"
