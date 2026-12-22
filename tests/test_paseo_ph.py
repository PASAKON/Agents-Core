"""Project Head under Paseo (tools/paseo_ph.py, scripts/paseo/org-*.sh). Paseo is faked."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tools import clevel_gate, paseo_ph, send_to_cxo, spawn_ph

ROOT = Path(__file__).resolve().parent.parent
PH = "project_head"
SID = "0a1b2c3d"
AID = "11111111-2222-3333-4444-555555555555"


class Fake:
    """Stands in for the paseo CLI: a table of (rc, stdout, stderr) by subcommand."""

    def __init__(self):
        self.calls, self.answers = [], {}

    def __call__(self, *args, timeout=20):
        self.calls.append(args)
        key = args[0] if args[0] == "run" else args[1]
        got = self.answers.get(key, (0, "[]", ""))
        return None if got is None else subprocess.CompletedProcess(args, *got)


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(paseo_ph, "_run", f)
    return f


@pytest.fixture
def locks(tmp_path, monkeypatch):
    d = tmp_path / "locks"
    d.mkdir()
    for mod in (paseo_ph, spawn_ph, clevel_gate):
        monkeypatch.setattr(mod, "LOCKS_DIR", d)
    monkeypatch.setattr(spawn_ph, "BRIEFS_DIR", tmp_path / "briefs")
    return d


def claim(locks, value=AID):
    (locks / f"{PH}-{SID}.paseo").write_text(value)


def err(code):
    return (1, "", json.dumps({"error": {"code": code}}))


def test_no_claim_asks_nothing(fake, locks):
    assert not paseo_ph.alive(SID)
    assert paseo_ph.wake(SID, "hi") is None
    assert clevel_gate.live_lock(PH, SID, locks) is None
    assert fake.calls == []


@pytest.mark.parametrize("answer,live", [
    ((0, json.dumps({"Status": "idle", "Archived": False}), ""), True),
    ((0, json.dumps({"Status": "closed", "Archived": False}), ""), True),
    ((0, json.dumps({"Status": "closed", "Archived": True}), ""), False),
    (err("AGENT_NOT_FOUND"), False),
    (err("DAEMON_NOT_RUNNING"), True),
    ((1, "", "boom"), True),
    (None, True),
])
def test_only_archived_or_not_found_is_dead(fake, locks, answer, live):
    claim(locks)
    fake.answers["inspect"] = answer
    assert paseo_ph.alive(SID) is live
    assert bool(clevel_gate.live_lock(PH, SID, locks)) is live
    assert bool(clevel_gate.live_sessions(PH, locks)) is live


def test_alive_claim_holds_the_project(fake, locks, monkeypatch):
    claim(locks)
    (locks / f"{PH}-{SID}.project").write_text("Console")
    os.utime(locks / f"{PH}-{SID}.project", (0, 0))  # long past the claim grace
    fake.answers["inspect"] = err("DAEMON_NOT_RUNNING")
    assert spawn_ph.live_projects(locks) == {"console": SID}


@pytest.mark.parametrize("answer,live", [
    ((0, "[]", ""), False), ((0, json.dumps([{"id": AID, "archivedAt": None}]), ""), True), (None, True)])
def test_unconfirmed_claim_is_looked_up_by_label(fake, locks, answer, live):
    claim(locks, f"label:{SID}")
    fake.answers["ls"] = answer
    assert paseo_ph.alive(SID) is live


def launch(locks):
    return paseo_ph.launch(SID, env={"CXO_ROLE": PH}, model="m", title="t", prompt="p", locks_dir=locks)


def test_launch_records_the_agent_id(fake, locks):
    fake.answers["run"] = (0, "Created workspace x\n" + json.dumps({"agentId": AID}), "")
    assert launch(locks) == AID
    assert (locks / f"{PH}-{SID}.paseo").read_text() == AID
    run = fake.calls[0]
    assert run[-2:] == ("--", "p") and f"CXO_ROLE={PH}" in run and f"org.sid={SID}" in run


@pytest.mark.parametrize("run,ls,exc", [
    ((1, "", "no"), (0, "[]", ""), paseo_ph.LaunchFailed),
    ((1, "", "no"), None, paseo_ph.LaunchUnknown),
    (None, (0, "[]", ""), paseo_ph.LaunchUnknown),
])
def test_launch_failures(fake, locks, run, ls, exc):
    fake.answers.update(run=run, ls=ls)
    with pytest.raises(exc):
        launch(locks)


def test_launch_that_timed_out_but_started_is_kept(fake, locks):
    fake.answers.update(run=None, ls=(0, json.dumps([{"id": AID}]), ""))
    assert launch(locks) == AID


@pytest.fixture
def gates(monkeypatch, fake, locks, tmp_path):
    monkeypatch.setattr(paseo_ph, "preflight", lambda: None)
    monkeypatch.setattr(spawn_ph, "ROOT", tmp_path)
    monkeypatch.setattr(spawn_ph, "_plan", lambda p, b, card=None: spawn_ph._make_plan(p, "cto", "99999999"))
    monkeypatch.setattr(spawn_ph, "_register_project", lambda plan: "normal")
    monkeypatch.setattr(spawn_ph, "_ph_model", lambda: "m")
    monkeypatch.setattr(send_to_cxo, "record_spawn",
                        lambda ident, role, sid: (locks / f"{role}-{sid}.spawned_by").write_text("x"))
    return fake


def spawn():
    return spawn_ph._spawn_paseo("Console", "do it", None, {"kind": "loop", "due_at": None, "cadence_h": 24})


def test_spawn_stores_the_agent_with_the_claim(gates, locks, tmp_path):
    gates.answers["run"] = (0, json.dumps({"agentId": AID}), "")
    out = spawn()
    sid = out["session_id"]
    assert out["paseo_agent"] == AID and out["runner"] == "paseo" and "command" not in out
    assert (locks / f"{PH}-{sid}.paseo").read_text() == AID
    brief = (tmp_path / "briefs" / f"{PH}-{sid}.md").read_text()
    assert brief.startswith("tier: normal\ndo it") and f"state/handoff/{PH}-{sid}.md" in brief
    assert f"ORG_PASEO_PH={sid}" in gates.calls[0]
    assert not any("ORG_DB_URL" in a for a in gates.calls[0])


def test_failed_run_releases_the_claim(gates, locks):
    gates.answers["run"] = (1, "", "no")
    with pytest.raises(spawn_ph.Refused, match="paseo spawn failed"):
        spawn()
    assert [p.name for p in locks.iterdir() if p.name.startswith(PH)] == []


def test_unconfirmed_run_keeps_the_claim(gates, locks):
    gates.answers.update(run=None, ls=None)
    with pytest.raises(spawn_ph.Refused, match="claim .* is kept"):
        spawn()
    assert len(list(locks.glob(f"{PH}-*.project"))) == 1 and len(list(locks.glob(f"{PH}-*.paseo"))) == 1


def test_preflight_refusal_claims_nothing(gates, locks, monkeypatch):
    monkeypatch.setattr(paseo_ph, "preflight", lambda: "daemon down")
    with pytest.raises(spawn_ph.Refused, match="daemon down"):
        spawn()
    assert list(locks.iterdir()) == []


def test_spawn_refuses_unknown_runner_and_cards():
    with pytest.raises(spawn_ph.Refused, match="unknown runner"):
        spawn_ph.spawn("Console", runner="x")
    with pytest.raises(spawn_ph.Refused, match="not by card"):
        spawn_ph.spawn("Console", card=["--project"], runner="paseo")


def test_wake_queues_in_the_paseo_chat(fake, locks, monkeypatch):
    claim(locks)
    fake.answers["inspect"] = (0, "{}", "")
    typed = []
    monkeypatch.setattr(send_to_cxo, "_wake_tmux_send", lambda *a: typed.append(a))
    assert send_to_cxo.attempt_wake(PH, SID, "CTO")
    send = fake.calls[-1]
    assert send[:2] == ("agent", "send") and "queue" in send and AID in send and typed == []
    fake.answers["send"] = (1, "", "no")
    assert not send_to_cxo.attempt_wake(PH, SID, "CTO")


def test_config_must_wrap_every_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("ORG_PASEO_HOME", str(tmp_path))
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"daemon": {"listen": "x"}}))
    assert "claude" in paseo_ph.config_problem()
    assert paseo_ph.main(["configure"]) == 0
    assert paseo_ph.config_problem() is None
    data = json.loads(cfg.read_text())
    assert data["daemon"] == {"listen": "x"}
    data["agents"]["providers"]["agy-api"] = {"extends": "acp", "command": ["agy"]}
    cfg.write_text(json.dumps(data))
    assert "agy-api" in paseo_ph.config_problem()


# --- the wrappers, run for real with a fake CLI -----------------------------

def fake_cli(tmp_path):
    cli = tmp_path / "cli"
    cli.write_text('#!/bin/sh\necho "args=$*"\necho "probe=${PROBE:-none}"\n')
    cli.chmod(0o755)
    return str(cli)


def wrapper(name, args, tmp_path, **env):
    base = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), **env}
    return subprocess.run(["bash", str(ROOT / "scripts" / "paseo" / name), *args],
                          capture_output=True, text=True, env=base, cwd=ROOT, timeout=60)


def test_claude_wrapper_passes_other_chats_through(tmp_path):
    r = wrapper("org-claude.sh", ["--model=x"], tmp_path, ORG_CLAUDE_BIN=fake_cli(tmp_path), CXO_ROLE="cto")
    assert r.returncode == 0 and r.stdout == "args=--model=x\nprobe=none\n"


@pytest.mark.parametrize("env", [{"CXO_ROLE": "cto", "CXO_SESSION_ID": SID},
                                 {"CXO_ROLE": PH, "CXO_SESSION_ID": "ffffffff"},
                                 {"CXO_ROLE": PH, "CXO_SESSION_ID": SID, "ORG_PH_ROLES": "1",
                                  "ORG_PH_LANE": "cto", "ORG_PH_PROJECT": "Console"}])
def test_claude_wrapper_refuses_without_an_owner_record(tmp_path, env):
    r = wrapper("org-claude.sh", [], tmp_path, ORG_CLAUDE_BIN=fake_cli(tmp_path), ORG_PASEO_PH=SID, **env)
    assert r.returncode == 2 and r.stdout == ""


@pytest.mark.parametrize("env,rc", [({}, 0), ({"ORG_PASEO_PH": SID}, 2), ({"CXO_ROLE": "cmo"}, 2)])
def test_other_providers_refuse_org_sessions(tmp_path, env, rc):
    r = wrapper("org-other.sh", [fake_cli(tmp_path), "acp"], tmp_path, **env)
    assert r.returncode == rc


def test_session_start_points_at_role_brief_and_state(tmp_path):
    r = wrapper("session-start.sh", [], tmp_path, CXO_SESSION_ID=SID, ORG_PH_PROJECT="Console")
    text = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "roles/project_head.md" in text and f"state/handoff/{PH}-{SID}.md" in text


@pytest.mark.parametrize("live,marked", [(True, 0), (False, 1)])
def test_reconcile_asks_paseo_about_a_project_head(monkeypatch, live, marked):
    from tools import session_reconcile as rec

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            return type("Rows", (), {"fetchall": lambda _: [
                {"role": PH, "session_id": SID, "host": None, "note": None}]})()

    monkeypatch.setattr(rec, "get_conn", Conn)
    monkeypatch.setattr(rec, "_this_host", lambda: "mac")
    monkeypatch.setattr(rec, "tmux_lock_live", lambda role, sid: False)
    monkeypatch.setattr(paseo_ph, "alive", lambda sid, d=None: live)
    assert len(rec.reconcile()["marked"]) == marked
