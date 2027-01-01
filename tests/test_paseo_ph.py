"""Project Head under Paseo (tools/paseo_ph.py, scripts/paseo/org-*.sh). Paseo is faked."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import sys
from pathlib import Path

import pytest

from tools import clevel_gate, paseo_ph, ph_brain, send_to_cxo, spawn_ph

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


def test_launch_timeout_retries_label_lookup_and_writes_claim(monkeypatch, locks):
    calls = []
    ls_answers = [(0, "[]", ""), (0, json.dumps([{"id": AID, "archivedAt": None}]), "")]

    def fake_run(*args, timeout=20):
        calls.append(args)
        if args[0] == "run":
            return None
        rc, out, err_s = ls_answers.pop(0)
        return subprocess.CompletedProcess(args, rc, out, err_s)

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    monkeypatch.setattr(paseo_ph, "LABEL_RETRY_DELAY_S", 0.0)
    from tools import room_hibernate
    monkeypatch.setattr(room_hibernate, "refresh_policy_map_quiet", lambda **_k: True)
    assert launch(locks) == AID
    assert (locks / f"{PH}-{SID}.paseo").read_text(encoding="utf-8") == AID
    assert sum(1 for c in calls if c[0] == "run") == 1
    assert sum(1 for c in calls if c[:2] == ("agent", "ls")) == 2


def test_launch_survives_refresh_failure_and_hang(fake, locks, monkeypatch):
    import time
    from tools import room_hibernate

    fake.answers.update(run=(0, json.dumps({"agentId": AID}), ""))

    def _boom(**_k):
        raise RuntimeError("refresh failed")

    orig_refresh = room_hibernate.refresh_policy_map_quiet
    monkeypatch.setattr(room_hibernate, "refresh_policy_map_quiet", _boom)
    assert launch(locks) == AID

    # Hung build_policy_map inside real refresh_policy_map_quiet returns False within timeout_s.
    monkeypatch.setattr(room_hibernate, "refresh_policy_map_quiet", orig_refresh)
    def _hang(**_k):
        time.sleep(5.0)
        return {}

    monkeypatch.setattr(room_hibernate, "build_policy_map", _hang)
    t0 = time.monotonic()
    assert room_hibernate.refresh_policy_map_quiet(locks_dir=locks, timeout_s=0.1) is False
    assert (time.monotonic() - t0) < 0.8


def test_spawn_from_mesh_retry_recovers_pending_claim_without_second_launch(monkeypatch, locks, tmp_path):
    monkeypatch.setattr(paseo_ph, "LABEL_RETRY_DELAY_S", 0.0)
    monkeypatch.setattr(spawn_ph, "_flag_refusal", lambda: None)
    monkeypatch.setattr(paseo_ph, "preflight", lambda agy=False: None)
    monkeypatch.setattr(paseo_ph, "agy_engine", lambda project, default_model=None: ("gemini-helium", "high"))
    monkeypatch.setattr(spawn_ph, "ceo_hold_refusal", lambda: None)
    monkeypatch.setattr(spawn_ph, "ROLE_DOC", tmp_path / "ph.md")
    (tmp_path / "ph.md").write_text("role", encoding="utf-8")

    # Simulate a prior timed-out spawn on winbox: claim stuck at label:<SID>, agent actually exists
    (locks / f"{PH}-{SID}.project").write_text("CtoWin1", encoding="utf-8")
    (locks / f"{PH}-{SID}.paseo").write_text(f"label:{SID}", encoding="utf-8")
    (locks / f"{PH}-{SID}.spawned_by").write_text("cxo:cto:c93d9ff5", encoding="utf-8")

    calls = []

    def fake_run(*args, timeout=20):
        calls.append(args)
        if args[:2] == ("agent", "ls"):
            return subprocess.CompletedProcess(args, 0, json.dumps([{"id": AID, "archivedAt": None}]), "")
        raise AssertionError(f"must not call paseo run on retry recovery: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    res = spawn_ph.spawn_from_mesh("CtoWin1", "cto", "c93d9ff5", windows=True, runner="paseo")
    assert res["recovered"] is True
    assert res["session_id"] == SID
    assert res["paseo_agent"] == AID
    assert res["room_id"] == AID[:8]
    assert (locks / f"{PH}-{SID}.paseo").read_text(encoding="utf-8") == AID
    assert not any(c[0] == "run" for c in calls)


@pytest.fixture
def gates(monkeypatch, fake, locks, tmp_path):
    monkeypatch.setattr(paseo_ph, "preflight", lambda: None)
    monkeypatch.setattr(spawn_ph, "ROOT", tmp_path)
    monkeypatch.setattr(spawn_ph, "_plan", lambda p, b, card=None: spawn_ph._make_plan(p, "cto", "99999999"))
    monkeypatch.setattr(spawn_ph, "_register_project", lambda plan: "normal")
    monkeypatch.setattr(spawn_ph, "_ph_engine", lambda: ("m", "medium"))
    monkeypatch.setattr(send_to_cxo, "record_spawn",
                        lambda ident, role, sid: (locks / f"{role}-{sid}.spawned_by").write_text("x"))
    return fake


def spawn():
    return spawn_ph._spawn_paseo("Console", "do it", None, {"kind": "loop", "due_at": None, "cadence_h": 24})


def test_spawn_stores_the_agent_with_the_claim(gates, locks, tmp_path):
    gates.answers["run"] = (0, json.dumps({"agentId": AID}), "")
    out = spawn()
    run = next(c for c in gates.calls if c[0] == "run")
    assert run[run.index("--model") + 1] == "m" and run[run.index("--thinking") + 1] == "medium"
    sid = out["session_id"]
    assert out["paseo_agent"] == AID and out["runner"] == "paseo" and "command" not in out
    assert (locks / f"{PH}-{sid}.paseo").read_text() == AID
    brief = (tmp_path / "briefs" / f"{PH}-{sid}.md").read_text()
    assert brief.startswith("tier: normal\ndo it") and f"state/handoff/{PH}-{sid}.md" in brief
    assert f"ORG_PASEO_PH={sid}" in next(c for c in gates.calls if c[0] == "run")
    assert not any("ORG_DB_URL" in a for a in next(c for c in gates.calls if c[0] == "run"))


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


def test_a_project_with_an_agy_model_starts_on_agy(gates, locks, monkeypatch):
    seen = []
    monkeypatch.setattr(paseo_ph, "preflight", lambda agy=False: seen.append(agy))
    monkeypatch.setattr(ph_brain, "project_model", lambda p: "gemini-helium-medium" if p == "Console" else None)
    gates.answers["run"] = (0, json.dumps({"agentId": AID}), "")
    spawn()
    run = next(c for c in gates.calls if c[0] == "run")
    at = {k: run[run.index(k) + 1] for k in ("--provider", "--mode", "--model", "--thinking")}
    assert at == {"--provider": "antigravity", "--mode": "default", "--model": "gemini-helium", "--thinking": "medium"}
    assert seen == [True] and paseo_ph.agy_engine("Other") is None


def test_an_agy_start_needs_its_own_switch(tmp_path, monkeypatch):
    from lib import org_flags
    monkeypatch.setenv("ORG_PASEO_HOME", str(tmp_path))
    monkeypatch.setattr(org_flags, "on", lambda name: name == "ORG_PH_AGY_BRAIN")
    monkeypatch.setattr(paseo_ph, "config_problem", lambda: "reached the next check")
    (tmp_path / "org-on").write_text("")
    assert "org-agy-ph-on" in paseo_ph.preflight(agy=True)
    assert "ORG_PH_AGY_BRAIN" in paseo_ph.preflight()
    (tmp_path / "org-agy-ph-on").write_text("")
    assert paseo_ph.preflight(agy=True) == "reached the next check"
    assert "ORG_PH_AGY_BRAIN" in paseo_ph.preflight()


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

def fake_cli(tmp_path, name="cli"):
    cli = tmp_path / name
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
    (tmp_path / "org-on").write_text("")
    env = {**env, "ORG_PASEO_HOME": str(tmp_path)}
    r = wrapper("org-claude.sh", [], tmp_path, ORG_CLAUDE_BIN=fake_cli(tmp_path), ORG_PASEO_PH=SID, **env)
    assert r.returncode == 2 and r.stdout == ""


@pytest.mark.parametrize("env,rc", [({}, 0), ({"ORG_PASEO_PH": SID}, 2), ({"CXO_ROLE": "cmo"}, 2)])
def test_other_providers_refuse_org_sessions(tmp_path, env, rc):
    r = wrapper("org-other.sh", [fake_cli(tmp_path), "acp"], tmp_path, **env)
    assert r.returncode == rc


def test_a_refusal_answers_paseo_with_its_reason(tmp_path):
    """Without an answer the app shows only "ACP connection closed"."""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CXO_ROLE": "coo"}
    cmd = ["bash", str(ROOT / "scripts" / "paseo" / "org-other.sh"), fake_cli(tmp_path, "agy")]
    ask = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}}) + "\n"
    r = subprocess.run([*cmd, "acp"], input=ask, capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
    answer = json.loads(r.stdout)
    assert r.returncode == 2 and answer["id"] == 7 and "not allowed" in r.stderr
    assert "Claude" in answer["error"]["message"] and "agy is not allowed" in answer["error"]["message"]
    r = subprocess.run([*cmd, "models"], input=ask, capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
    assert r.returncode == 2 and r.stdout == ""


def test_usage_page_can_see_the_logins(tmp_path):
    """Paseo reads a login only when the provider's command file is named exactly like the CLI."""
    block = paseo_ph.providers()
    for name in ("claude", "codex"):
        command = block[name]["command"]
        assert len(command) == 1 and Path(command[0]).name == name and os.access(command[0], os.X_OK)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "ORG_CLAUDE_BIN": fake_cli(tmp_path)}
    r = subprocess.run([*block["claude"]["command"], "--version"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0 and r.stdout.startswith("args=--version")
    fake_cli(tmp_path, "codex")
    env["PATH"] = f"{tmp_path}:{env['PATH']}"
    r = subprocess.run([*block["codex"]["command"], "app-server"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0 and r.stdout.startswith("args=app-server")
    r = subprocess.run([*block["codex"]["command"], "app-server"], capture_output=True, text=True,
                       env={**env, "CXO_ROLE": "cmo"}, timeout=60)
    assert r.returncode == 2 and "args=" not in r.stdout


def test_session_start_points_at_role_brief_and_state(tmp_path):
    r = wrapper("session-start.sh", [], tmp_path, CXO_SESSION_ID=SID, ORG_PH_PROJECT="Console")
    assert "tools.send_to_cxo" not in r.stdout  # Claude has the org MCP tools
    text = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "roles/project_head.md" in text and f"state/handoff/{PH}-{SID}.md" in text


sys.path.insert(0, str(ROOT / "scripts" / "paseo"))
import ph_pointer  # noqa: E402

UUID1, UUID2 = AID, "99999999-2222-3333-4444-555555555555"


def test_the_latest_claude_conversation_is_kept_for_the_hub_row(tmp_path):
    from tools import session_status
    env = {"ORG_PASEO_PH": SID, "CXO_SESSION_ID": SID}
    for uuid in (UUID1, UUID2):
        ph_pointer.record_uuid({"session_id": uuid}, env, tmp_path)
    assert session_status._read_uuid(tmp_path, PH, SID) == UUID2
    assert [f.name for f in tmp_path.iterdir()] == [f"{PH}-{SID}.uuid"]


@pytest.mark.parametrize("event,env", [
    ({"session_id": "x"}, {}), ({}, {}), ({"session_id": UUID1}, {"ORG_PASEO_PH": ""}),
    ({"session_id": UUID1}, {"ORG_PASEO_PH": "../../evil", "CXO_SESSION_ID": "../../evil"})])
def test_no_id_is_recorded_outside_a_paseo_project_head(tmp_path, event, env):
    ph_pointer.record_uuid(event, {"ORG_PASEO_PH": SID, "CXO_SESSION_ID": SID, **env}, tmp_path)
    assert list(tmp_path.iterdir()) == []


def acp_filter(tmp_path, *lines):
    """What a server behind acp-default-mode.py receives."""
    env = {"PATH": os.environ["PATH"], "CXO_SESSION_ID": SID, "ORG_PH_LANE": "cto", "ORG_PH_PROJECT": "Console",
           "ORG_PH_OWNER": "beef0001"}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "paseo" / "acp-default-mode.py"), "cat"],
                       input="".join(x + "\n" for x in lines), capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


@pytest.mark.parametrize("method", ["session/new", "session/load"])
@pytest.mark.parametrize("meta,before", [({}, ""), ({"_meta": None}, ""), (
    {"_meta": {"other": 1, "antigravity": {"systemPrompt": {"append": "HOUSE RULES"}}}}, "HOUSE RULES\n\n")])
def test_agy_gets_the_role_and_the_letter_command(tmp_path, method, meta, before):
    msg = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"cwd": "/x", **meta}}
    [line] = acp_filter(tmp_path, json.dumps(msg))
    got = json.loads(line)["params"]
    append = got["_meta"]["antigravity"]["systemPrompt"]["append"]
    assert append.startswith(before + "You are a Project Head #" + SID) and got["cwd"] == "/x"
    assert "roles/project_head.md" in append and "you report to cto-beef0001" in append
    assert "tools.send_to_cxo" in append and "tools.letters list" in append
    assert ("other" in got["_meta"]) == bool(before)


def test_agy_filter_leaves_other_lines_alone(tmp_path):
    lines = ['{"jsonrpc": "2.0",  "id": 2, "method": "session/prompt", "params": {"prompt": []}}', "not json",
             '{"id": 3, "method": "session/new"}']
    assert acp_filter(tmp_path, *lines) == lines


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
    monkeypatch.setattr(paseo_ph, "alive", lambda sid, d=None, role=PH: live)
    assert len(rec.reconcile()["marked"]) == marked


def ph_env(tmp_path, *files):
    for name in files:
        (tmp_path / name).write_text("")
    return {"ORG_PASEO_PH": SID, "CXO_ROLE": PH, "CXO_SESSION_ID": SID, "ORG_PASEO_HOME": str(tmp_path)}


def test_switched_off_claude_wrapper_refuses(tmp_path):
    r = wrapper("org-claude.sh", [], tmp_path, ORG_CLAUDE_BIN=fake_cli(tmp_path), **ph_env(tmp_path))
    assert r.returncode == 2 and "switched off" in r.stderr and r.stdout == ""


@pytest.mark.parametrize("files,why", [((), "switched off"), (("org-on",), "switched off for Project Heads")])
def test_agy_for_a_project_head_is_off_by_default(tmp_path, files, why):
    r = wrapper("org-other.sh", [fake_cli(tmp_path, "agy"), "acp"], tmp_path, **ph_env(tmp_path, *files))
    assert r.returncode == 2 and why in r.stderr and r.stdout == ""


def test_agy_switched_on_needs_the_guards_and_adds_them(tmp_path):
    """Run from a copy of the repo scripts, so the guard folder can be present or not."""
    root = tmp_path / "repo"
    shutil.copytree(ROOT / "scripts" / "paseo", root / "scripts" / "paseo",
                    ignore=shutil.ignore_patterns("app", "agy-hooks"))
    (root / "scripts" / "lib").mkdir(exist_ok=True)
    (root / "scripts" / "lib" / "ph-prepare.sh").write_text("org_flag() { false; }\n")
    shutil.copy2(ROOT / "scripts" / "lib" / "job-scope.sh", root / "scripts" / "lib")
    (root / "scripts" / "hub").mkdir()
    shutil.copy2(ROOT / "scripts" / "hub" / "with-org-db-env.sh", root / "scripts" / "hub")
    (root / "tools").mkdir()
    shutil.copy2(ROOT / "tools" / "agy_permit.py", root / "tools")
    probe = tmp_path / "probe.env"
    probe.write_text("PROBE=1\nORG_DB_URL=probe-not-a-url\n")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "MOONIEX_ORG_DB_ENV": str(probe),
           **ph_env(tmp_path, "org-on", "org-agy-ph-on")}
    cli = tmp_path / "agy"
    cli.write_text('#!/bin/sh\necho "args=$*"\necho "guard=$ORG_PASEO probe=$PROBE tmux=$TMUX_BIN"\n')
    cli.chmod(0o755)

    def run(*args):
        return subprocess.run(["bash", str(root / "scripts" / "paseo" / "org-other.sh"), str(cli), *args],
                              capture_output=True, text=True, env=env, timeout=60)

    assert run("acp").returncode == 2  # no guard folder
    guards = root / "scripts" / "paseo" / "agy-hooks"
    (guards / ".agents").mkdir(parents=True)
    (guards / ".agents" / "hooks.json").write_text("{}")
    r = run("acp")
    assert r.returncode == 0, r.stderr
    assert f"args=acp --add-dir {guards}" in r.stdout
    assert "guard=1 probe=1" in r.stdout
    r_plan = run("acp", "--mode", "plan")
    assert r_plan.returncode == 0 and f"args=acp --mode default --add-dir {guards}" in r_plan.stdout
    r_ae = run("acp", "--mode=accept-edits")
    assert r_ae.returncode == 0 and f"args=acp --mode=default --add-dir {guards}" in r_ae.stdout
    assert f"tmux={root / 'scripts' / 'paseo' / 'bin' / 'tmux'}" in r.stdout
    assert run("acp", "--dangerously-skip-permissions").returncode == 2


GUARD = ROOT / "scripts" / "paseo" / "bin" / "tmux"
NO_SERVER = "no server running on /x"


def guard(tmp_path, args, server=False, real=None, path=None):
    """Run the guard against a fake tmux that logs what reaches it."""
    if real is None:
        real = tmp_path / "real"
        answer = "exit 0" if server else f'echo "{NO_SERVER}" >&2; exit 1'
        real.write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/ran\n'
                        f'case "$*" in *list-sessions*) {answer};; esac\nexit 0\n')
        real.chmod(0o755)
    r = subprocess.run([str(GUARD), *args], capture_output=True, text=True,
                       env={"PATH": path or os.environ["PATH"], "ORG_REAL_TMUX": str(real)}, timeout=5)
    log = tmp_path / "ran"
    return r, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("args,starts", [
    ([], True), (["-2"], True), (["-L", "x"], True), (["new-s", "-d"], True), (["start-s"], True),
    (["-L", "x", "new", "-s", "a"], True), (["has-session", "-t", "a"], False), (["ls", ";", "new"], False),
    (["capture-pane", "-t", "new"], False), (["list-keys"], False)])
def test_tmux_guard_without_a_server_runs_nothing(tmp_path, args, starts):
    r, ran = guard(tmp_path, args)
    assert r.returncode == 1 and r.stderr.startswith(NO_SERVER + "\n")
    assert all(line.endswith("list-sessions") for line in ran) and len(ran) == 1
    assert ("must not be started" in r.stderr) is starts


def test_tmux_guard_passes_everything_to_a_running_server(tmp_path):
    r, ran = guard(tmp_path, ["new-session", "-d"], server=True)
    assert r.returncode == 0 and ran[-1] == "new-session -d"


def test_tmux_guard_asks_the_named_server_only(tmp_path):
    """-S before the command names a socket; after it, it is a start line."""
    _, ran = guard(tmp_path, ["-S", "/s", "capture-pane", "-S", "-100"], server=True)
    assert ran == ["-S /s list-sessions", "-S /s capture-pane -S -100"]
    (tmp_path / "ran").unlink()
    _, ran = guard(tmp_path, ["capture-pane", "-S", "-100"], server=True)
    assert ran[0] == "list-sessions"


def test_tmux_guard_answers_version_without_a_server(tmp_path):
    r, ran = guard(tmp_path, ["-V"])
    assert r.returncode == 0 and ran == ["-V"]


@pytest.mark.parametrize("real", ["no-such-tmux", "tmux", str(GUARD)])
def test_tmux_guard_without_a_real_tmux_exits_127(tmp_path, real):
    """`tmux` with the guard first in PATH resolves to the guard: it used to exec itself for ever."""
    link = tmp_path / "bin"
    link.mkdir()
    (link / "tmux").symlink_to(GUARD)
    r, _ = guard(tmp_path, ["ls"], real=real, path=f"{link}:/usr/bin:/bin" if real == "tmux" else "/usr/bin:/bin")
    assert r.returncode == 127 and r.stderr.count("\n") == 1


def test_ph_env_skips_guards_when_it_looks_for_tmux(tmp_path):
    real = tmp_path / "tmux"
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    env = {"PATH": f"{GUARD.parent}:{tmp_path}:/usr/bin:/bin"}
    r = subprocess.run(["bash", "-c", f'ROOT={ROOT}; . "$ROOT/scripts/paseo/ph-env.sh"; echo "$ORG_REAL_TMUX"'],
                       capture_output=True, text=True, env=env, timeout=5)
    assert r.stdout.strip() == str(real)


@pytest.mark.skipif(not shutil.which("tmux"), reason="no tmux here")
@pytest.mark.parametrize("args", [["has-session", "-t", "a"], ["list-panes", "-a"], ["ls"],
                                  ["capture-pane", "-p", "-t", "a"], ["kill-session", "-t", "a"]])
def test_tmux_guard_sounds_like_tmux_when_no_server_runs(tmp_path, args):
    real, socket = shutil.which("tmux"), ["-S", str(tmp_path / "s")]
    want = subprocess.run([real, *socket, *args], capture_output=True, text=True, timeout=5)
    got, _ = guard(tmp_path, [*socket, *args], real=real)
    assert (got.returncode, got.stderr) == (want.returncode, want.stderr)


def test_an_effort_paseo_does_not_offer_is_left_out(fake, locks):
    fake.answers["models"] = (0, json.dumps([{"id": "claude-opus-5-5", "thinkingOptionIds": ["low", "medium"]}]), "")
    fake.answers["run"] = (0, json.dumps({"agentId": AID}), "")
    assert paseo_ph.thinking("claude-opus-5-5[1m]", "medium") == "medium"
    assert paseo_ph.thinking("claude-opus-5-5[1m]", "max") is None
    assert paseo_ph.thinking("unlisted", "bogus") is None and paseo_ph.thinking("unlisted", "max") == "max"


def test_claim_that_cannot_be_read_counts_as_alive(fake, locks):
    claim(locks, "")
    assert paseo_ph.alive(SID) and clevel_gate.live_lock(PH, SID, locks)
    assert paseo_ph.wake(SID, "x") is False
    assert fake.calls == []


def test_the_switch_gates_the_spawn(tmp_path, monkeypatch):
    monkeypatch.setenv("ORG_PASEO_HOME", str(tmp_path))
    assert "switched off" in paseo_ph.preflight()
    (tmp_path / "org-on").write_text("")
    assert "switched off" not in paseo_ph.preflight()


# --- every wake path reaches a Paseo Project Head ----------------------------

@pytest.fixture
def paseo_chat(fake, locks, monkeypatch, tmp_path):
    """A live Paseo PH and no tmux session anywhere. Returns the queued sends."""
    from tools import tmux_session
    claim(locks)
    fake.answers["inspect"] = (0, "{}", "")
    monkeypatch.setattr(tmux_session, "has_session", lambda s: False)
    return lambda: [c for c in fake.calls if c[:2] == ("agent", "send")]


def test_worker_report_wakes_a_paseo_project_head(paseo_chat, monkeypatch):
    from tools import mail_wake, send_to_cto
    order = []
    monkeypatch.setattr(mail_wake, "handle_ph", lambda sid: order.append("handle_ph"))
    send_to_cto._attempt_wake(PH, SID, "Dev task-1")
    assert order == ["handle_ph"] and len(paseo_chat()) == 1


def test_handle_ph_still_comes_before_paseo(paseo_chat, monkeypatch):
    from tools import mail_wake, send_to_cto
    monkeypatch.setattr(mail_wake, "handle_ph", lambda sid: {"woke": True})
    send_to_cto._attempt_wake(PH, SID, "Dev")
    assert paseo_chat() == []


def test_escalation_watch_wakes_it(paseo_chat, monkeypatch):
    from tools import escalation_watch, mail_wake
    monkeypatch.setattr(mail_wake, "handle_ph", lambda sid: None)
    escalation_watch._wake(PH, SID)
    assert len(paseo_chat()) == 1


def test_a_c_level_wake_does_not_ask_paseo(fake, locks):
    from tools import agent_transport
    claim(locks)
    assert agent_transport.paseo_wake("cto", SID, "x", "t") is None and fake.calls == []


def test_mail_wake_reaches_it(paseo_chat, monkeypatch, tmp_path):
    from lib import mailbox
    from tools import mail_wake
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.setattr(mail_wake, "handle_ph", lambda sid, **k: None)
    monkeypatch.setattr(mail_wake, "handle_agy", lambda box: None)
    monkeypatch.setattr(mail_wake, "_claude_spent", lambda: False)
    monkeypatch.setattr(mail_wake, "_park_agy_marker", lambda box: None)
    mailbox.send(PH, SID, "hello", "cto", "99999999")
    assert mail_wake._wake(f"{PH}-{SID}", "CTO")["woke"] is True
    assert len(paseo_chat()) == 1


def test_node_dispatch_delivers_to_it(paseo_chat, monkeypatch, tmp_path):
    from lib import mailbox
    from tools import node_dispatch
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.setattr(mailbox, "envelope_on", lambda: False)
    monkeypatch.setattr(node_dispatch, "_is_windows", lambda: False)
    out = node_dispatch._write_clevel_letter(
        {"to_session": SID, "body": "hello", "from_role": "cto", "from_session": "99999999"}, PH)
    assert out["woke"] is True and len(paseo_chat()) == 1


def test_node_dispatch_refuses_a_dead_one(fake, locks, monkeypatch):
    from tools import node_dispatch, tmux_session
    claim(locks)
    fake.answers["inspect"] = err("AGENT_NOT_FOUND")
    monkeypatch.setattr(tmux_session, "has_session", lambda s: False)
    monkeypatch.setattr(node_dispatch, "_is_windows", lambda: False)
    assert not node_dispatch._clevel_session_live(PH, SID)


@pytest.mark.parametrize("parent,state", [
    ("Paseo Daemon ", "paseo"),
    ("/x/.local/share/mooniex-paseo/app/node x.mjs", "paseo"),
    ("node /y/node_modules/@getpaseo/cli/bin/paseo daemon run", "paseo"),
    ("/sbin/launchd", "ORPHAN")])
def test_orphan_reaper_leaves_paseo_chats(monkeypatch, parent, state):
    import importlib.util
    spec = importlib.util.spec_from_file_location("session_orphans", ROOT / "scripts" / "session_orphans.py")
    so = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(so)

    def ps(cmd, timeout=15):
        pid = cmd[-1]
        if "ppid=,comm=" in cmd:
            return "500 claude" if pid == "900" else "1 x"
        if "ppid=" in cmd:
            return "500" if pid == "900" else "1"
        return parent

    monkeypatch.setattr(so, "_run", ps)
    assert so.classify([{"pid": 900, "tty": ""}], set())[0]["state"] == state


def test_acp_filter_keeps_mode_default(tmp_path):
    """The server is `cat`: non-default Paseo UI modes (`accept-edits`, `plan`, `full-access`) are clamped to `default`."""
    msgs = [{"id": 1, "method": "session/set_mode", "params": {"modeId": "default"}},
            {"id": 2, "method": "session/set_mode", "params": {"modeId": "accept-edits"}},
            {"id": 3, "method": "session/set_config_option", "params": {"configId": "mode", "value": "plan"}},
            {"id": 4, "method": "session/set_config_option", "params": {"configId": "model", "value": "g"}},
            {"id": 5, "method": "session/prompt", "params": {}}]
    r = subprocess.run(["python3", str(ROOT / "scripts" / "paseo" / "acp-default-mode.py"), "cat"],
                       input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True,
                       text=True, timeout=30)
    got = {m["id"]: m for m in (json.loads(line) for line in r.stdout.splitlines()) if "method" in m}
    assert sorted(got) == [1, 2, 3, 4, 5]
    assert got[2]["params"]["modeId"] == "default"
    assert got[3]["params"]["value"] == "default"
    assert got[4]["params"]["value"] == "g"


# --- the role's effort, when Paseo passes none (after a switch of AI) --------

@pytest.fixture(scope="module")
def ph_repo(tmp_path_factory):
    """A copy of the repo code where the wrapper's whole Project Head path runs. The gates, the MCP set,
    the hub and claude are stubs; the effort is read by the real code from the copy's policies."""
    root = tmp_path_factory.mktemp("repo")
    for name in ("scripts", "tools", "lib", "policies", "config"):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "app"))
    (root / "state" / "locks").mkdir(parents=True)
    (root / "scripts" / "lib" / "ph-prepare.sh").write_text(
        f'org_flag() {{ false; }}\ncxo_ph_gate() {{ PH_PY="{sys.executable}"; }}\n'
        'cxo_mcp_setup() { ALLOWED=Bash; CHROME_ARGS=(); }\n')
    (root / "scripts" / "lib" / "coo_host.py").write_text("")
    (root / "scripts" / "hub" / "with-org-db-env.sh").write_text('exec "$@"\n')
    (root / "claude").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (root / "claude").chmod(0o755)
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (root / ".venv" / "bin" / "python").chmod(0o755)
    (root / "org-on").write_text("")
    return root


def ph_claude(root, *args):
    env = {"PATH": os.environ["PATH"], "HOME": str(root), "ORG_PASEO_HOME": str(root),
           "ORG_CLAUDE_BIN": str(root / "claude"), "ORG_PASEO_PH": SID, "CXO_ROLE": PH, "CXO_SESSION_ID": SID}
    r = subprocess.run(["bash", str(root / "scripts" / "paseo" / "org-claude.sh"), *args],
                       capture_output=True, text=True, env=env, cwd=root, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines(), r.stderr


def efforts(argv):
    return [a if "=" in a else argv[i + 1] for i, a in enumerate(argv)
            if a == "--effort" or a.startswith("--effort=")]


def role_effort():
    return spawn_ph._ph_engine()[1]


def test_a_missing_effort_becomes_the_roles(ph_repo):
    argv, stderr = ph_claude(ph_repo, "--model", "claude-x")
    assert efforts(argv) == [role_effort()] and "effort" not in stderr


@pytest.mark.parametrize("stored", [
    "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5-5[1m]", "claude-opus-5",
    "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-haiku-4-5",
    "opus[1m]", "claude-fable-5-2", "claude-fable-5", "opus-nope"])
def test_an_org_chat_preserves_explicit_user_model_selection(ph_repo, stored):
    argv, _ = ph_claude(ph_repo, "--model", stored)
    assert argv[:2] == ["--model", stored]
    argv, _ = ph_claude(ph_repo, f"--model={stored}", "--append-system-prompt", "claude-opus-5-5")
    assert argv[:3] == [f"--model={stored}", "--append-system-prompt", "claude-opus-5-5"]


@pytest.mark.parametrize("args,left", [(("--effort", "low"), ["low"]), (("--effort=low",), ["--effort=low"]),
                                       (("--thinking=disabled",), []), (("--thinking", "disabled"), [])])
def test_what_the_chat_chose_wins(ph_repo, args, left):
    argv, _ = ph_claude(ph_repo, *args)
    assert efforts(argv) == left


def test_a_role_effort_that_cannot_be_read_warns_once_and_starts(ph_repo, tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(ph_repo, root, ignore=shutil.ignore_patterns("tasks.db*"))  # its -shm/-wal files can vanish mid-copy
    (root / "policies" / "agents.yaml").write_text("roles: {}\n")
    argv, stderr = ph_claude(root, "--model", "claude-x")
    assert efforts(argv) == [] and argv[:2] == ["--model", "claude-x"]
    assert stderr.count("cannot read the role's effort") == 1


def test_a_plain_chat_gets_its_arguments_untouched(ph_repo):
    args = ["--model", "claude-x", "--permission-mode=bypassPermissions", "--verbose"]
    env = {"PATH": os.environ["PATH"], "HOME": str(ph_repo), "ORG_CLAUDE_BIN": str(ph_repo / "claude")}
    r = subprocess.run(["bash", str(ph_repo / "scripts" / "paseo" / "org-claude.sh"), *args],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.stdout.splitlines() == args and r.stderr == ""


def test_agy_version_is_kept_so_a_busy_host_does_not_lose_agy(tmp_path):
    agy, calls = tmp_path / "bin" / "agy", tmp_path / "calls"
    agy.parent.mkdir()

    def program(version, sleep=0, code=0):
        agy.write_text(f"#!/bin/sh\necho x >>'{calls}'\nsleep {sleep}\necho {version}\nexit {code}\n")
        agy.chmod(0o755)

    def ask(home=tmp_path, **kw):
        env = {"PATH": f"{agy.parent}:{os.environ['PATH']}", "HOME": str(tmp_path), "ORG_PASEO_HOME": str(home)}
        return subprocess.Popen(["bash", str(ROOT / "scripts" / "paseo" / "org-other.sh"), "agy", "--version"],
                                env=env, stdout=subprocess.PIPE, text=True, **kw)

    program("1.6.3", code=3)
    failed = ask()
    failed.communicate(timeout=20)
    assert failed.returncode == 3 and not (tmp_path / "agy-version.cache").exists()
    program("1.6.3", sleep=2)
    late = ask()
    time.sleep(1)
    late.terminate()                                    # what Paseo does after 5 s
    late.communicate(timeout=20)
    before = len(calls.read_text())
    assert [ask().communicate(timeout=20)[0] for _ in range(2)] == ["1.6.3\n"] * 2
    assert len(calls.read_text()) == before             # not asked again
    program("1.7.10")
    assert ask().communicate(timeout=20)[0] == "1.7.10\n"
    assert ask(tmp_path / "missing").communicate(timeout=20)[0] == "1.7.10\n"


def test_a_local_worker_launcher_keeps_what_the_tmux_guard_needs(tmp_path, monkeypatch):
    """#1076: tools/delegate.py ran the launcher with PATH but without ORG_REAL_TMUX, so the guard
    stopped at its first line and no worker could start on the host of a Paseo chat."""
    from tools import delegate
    real = tmp_path / "tmux"
    real.write_text('#!/bin/sh\necho "real $*"\n')
    real.chmod(0o755)
    monkeypatch.setenv("ORG_REAL_TMUX", str(real))
    monkeypatch.setenv("PATH", f"{ROOT}/scripts/paseo/bin:{os.environ['PATH']}")
    monkeypatch.setenv("ORG_DB_URL", "x")
    env = delegate._local_launcher_env()
    assert "ORG_DB_URL" not in env
    r = subprocess.run(["bash", "-c", "tmux new-session -d -s w"], env=env,
                       capture_output=True, text=True, timeout=5)
    assert (r.returncode, r.stdout.strip()) == (0, "real new-session -d -s w"), r.stderr


def test_initialize_is_answered_at_once_from_the_kept_answer(tmp_path):
    """Paseo gives `initialize` 10 s; a slow agy got the COO's switch refused (24 Dec). The second start answers
    from the kept answer before the server does, and the server's own answer does not reach Paseo twice."""
    slow = tmp_path / "slow.py"
    slow.write_text(
        "import json, os, sys, time\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('method') == 'initialize':\n"
        "        time.sleep(float(os.environ['SLOW_DELAY']))\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'protocolVersion': 1, 'n': os.environ['SLOW_N']}}),"
        " flush=True)\n"
        "    else:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'echo': m['method']}}), flush=True)\n")
    env = {"PATH": os.environ["PATH"], "CXO_SESSION_ID": SID, "ORG_PH_LANE": "cto", "ORG_PH_PROJECT": "Console",
           "ORG_PH_OWNER": "beef0001", "ORG_ACP_INIT_CACHE": str(tmp_path / "cache")}
    init = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": 1}}) + "\n"
    nxt = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/list", "params": {}}) + "\n"

    def start(delay, n):
        p = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "paseo" / "acp-default-mode.py"),
                              sys.executable, str(slow)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             env={**env, "SLOW_DELAY": str(delay), "SLOW_N": n})
        t = time.monotonic()
        p.stdin.write(init)
        p.stdin.flush()
        first = json.loads(p.stdout.readline())
        took = time.monotonic() - t
        p.stdin.write(nxt)
        p.stdin.close()
        rest = [json.loads(x) for x in p.stdout.read().splitlines()]
        assert p.wait(30) == 0
        return first, took, rest

    first, _, rest = start(0, "a")                     # nothing kept yet: the server answers
    assert first["result"] == {"protocolVersion": 1, "n": "a"} and [m["id"] for m in rest] == [1]
    assert [p.stat().st_mode & 0o777 for p in (tmp_path / "cache").iterdir()] == [0o600]
    first, took, rest = start(3, "b")                  # slow server: the kept answer goes at once
    assert first == {"jsonrpc": "2.0", "id": 0, "result": {"protocolVersion": 1, "n": "a"}} and took < 2
    assert [m["id"] for m in rest] == [1]              # its own answer to id 0 is not passed on
    first, _, _ = start(0, "c")                        # and it replaced the kept one
    assert first["result"]["n"] == "b"


@pytest.mark.parametrize("change,ok", [
    ({}, True),
    ({"env": {"PYTHONPATH": "/tmp"}}, False),
    ({"extends": "claude"}, False),
    ({"command": ["agy", "acp"]}, False),
    ({"command": ["/usr/bin/python3", str(paseo_ph.ROOT / "scripts/paseo/shadow-acp.py"), "--room", "578274eb"]}, False),
    ({"command": [str(paseo_ph.ROOT / ".venv/bin/python"), str(paseo_ph.ROOT / "scripts/paseo/shadow-acp.py"),
                  "--room", "578274eb", "--x"]}, False),
])
def test_only_the_exact_shadow_tab_passes_the_config_check(tmp_path, monkeypatch, change, ok):
    spec = {"extends": "acp", "label": "BL on the Mac",
            "command": [str(paseo_ph.ROOT / ".venv/bin/python"),
                        str(paseo_ph.ROOT / "scripts/paseo/shadow-acp.py"), "--room", "578274eb"]} | change
    cfg = {"agents": {"providers": paseo_ph.providers() | {"shadow-bl": spec}}}
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(paseo_ph, "home", lambda: tmp_path)
    assert (paseo_ph.config_problem() is None) is ok


def test_shadow_providers_unified_labels_and_order(tmp_path, monkeypatch):
    provs = paseo_ph.shadow_providers()
    assert list(provs.keys()) == [
        "mac-claude", "mac-codex", "mac-agy",
        "win-claude", "win-codex", "win-agy",
    ]
    assert [provs[k]["label"] for k in provs] == [
        "Claude \u00b7 Mac", "Codex \u00b7 Mac", "Antigravity \u00b7 Mac",
        "Claude \u00b7 Windows", "Codex \u00b7 Windows", "Antigravity \u00b7 Windows",
    ]
    for spec in provs.values():
        assert "AGY" not in spec["label"]
        assert "Win " not in spec["label"]
        assert "\U0001f4bb" not in spec["label"]
        assert "\U0001f5a5" not in spec["label"]

    # ensure_shadow_providers reorders old shadow keys after built-in entries without removing legacy rooms.
    py = str(paseo_ph.ROOT / ".venv/bin/python")
    script = str(paseo_ph.ROOT / "scripts/paseo/shadow-acp.py")
    cfg = {
        "agents": {
            "providers": {
                **paseo_ph.providers(),
                "shadow-bl": {"extends": "acp", "label": "BL", "command": [py, script, "--room", "578274eb"]},
                "mac-agy": {"extends": "acp", "label": "old mac agy", "command": [py, script, "--host", "mac", "--family", "agy"]},
                "mac-claude": {"extends": "acp", "label": "old mac claude", "command": [py, script, "--host", "mac", "--family", "claude"]},
            }
        }
    }
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(paseo_ph, "home", lambda: tmp_path)
    paseo_ph.ensure_shadow_providers(reload=False)
    saved = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["agents"]["providers"]
    assert "shadow-bl" in saved
    assert list(saved.keys())[-6:] == [
        "mac-claude", "mac-codex", "mac-agy",
        "win-claude", "win-codex", "win-agy",
    ]
    assert saved["mac-agy"]["label"] == "Antigravity \u00b7 Mac"


# --- a room that is open can be switched to every AI (CEO 2026-12-26) --------

def test_the_agy_brain_flag_does_not_stop_a_switch_to_claude(ph_repo, tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(ph_repo, root, ignore=shutil.ignore_patterns("tasks.db*"))  # its -shm/-wal files can vanish mid-copy
    prepare = (ROOT / "scripts" / "lib" / "ph-prepare.sh").read_text(encoding="utf-8")
    prepare = prepare.replace("ORG_FLAGS_DIR=/etc/org-flags", f"ORG_FLAGS_DIR={root}/flags")
    stub = 'cxo_ph_gate() { IS_PH=1; PH_PY="%s"; }\n' % sys.executable
    (root / "scripts" / "lib" / "ph-prepare.sh").write_text(prepare + stub, encoding="utf-8")
    (root / "flags").mkdir()
    (root / "flags" / "ORG_PH_AGY_BRAIN").write_text("")
    argv, _ = ph_claude(root, "--model", "claude-x")
    assert argv[:2] == ["--model", "claude-x"]
    # The full tool set of a Project Head, not the shell's lone Bash.
    assert "--chrome" in argv and argv[argv.index("--allowed-tools") + 1:] != ["Bash"]


def windows_venv(root):
    """A Git Bash checkout: the venv's python sits in Scripts, and a bare python3 is the Store stub."""
    scripts, stub = root / ".venv" / "Scripts", root / "WindowsApps"
    scripts.mkdir(parents=True)
    stub.mkdir()
    real = f'#!/bin/sh\nexec "{sys.executable}" "$@"\n'
    # Git Bash finds python3.exe under the name python3; Linux needs the plain name too.
    for path, body in ((scripts / "python.exe", real), (scripts / "python3", real),
                       (stub / "python3", '#!/bin/sh\necho "Python was not found" >&2\nexit 49\n')):
        path.write_text(body)
        path.chmod(0o755)
    return stub


def test_on_windows_a_claude_room_finds_the_venv_python(ph_repo, tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(ph_repo, root, ignore=shutil.ignore_patterns("tasks.db*"))  # its -shm/-wal files can vanish mid-copy
    shutil.rmtree(root / ".venv")
    stub = windows_venv(root)
    (root / "claude").write_text('#!/bin/sh\npython3 -c "print(\'hook ran\')"\n')
    env = {"PATH": f"{stub}:{os.environ['PATH']}", "HOME": str(root), "ORG_PASEO_HOME": str(root),
           "ORG_CLAUDE_BIN": str(root / "claude"), "ORG_PASEO_PH": SID, "CXO_ROLE": PH, "CXO_SESSION_ID": SID}
    r = subprocess.run(["bash", str(root / "scripts" / "paseo" / "org-claude.sh"), "--model", "claude-x"],
                       capture_output=True, text=True, env=env, cwd=root, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "hook ran", r.stderr


@pytest.mark.parametrize("prefix", [[], ["env", "HUB=1"]])
def test_org_python_on_windows(tmp_path, prefix):
    """#1201: the venv python runs, behind the command windows_hub_prefix() names."""
    root = tmp_path / "repo"
    (root / "scripts" / "hub").mkdir(parents=True)
    (root / "scripts" / "lib").mkdir()
    shutil.copy2(ROOT / "scripts" / "hub" / "org-python.sh", root / "scripts" / "hub")
    (root / "scripts" / "lib" / "cxo_mcp_config.py").write_text(f"def windows_hub_prefix(root): return {prefix!r} or None\n")
    env = {"PATH": f"{windows_venv(root)}:{os.environ['PATH']}", "HOME": str(root)}
    r = subprocess.run(["bash", str(root / "scripts" / "hub" / "org-python.sh"), "-c",
                        "import os, sys; print(os.environ.get('HUB'), sys.argv[1])", "a b"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.stdout.strip() == ("1 a b" if prefix else "None a b"), r.stderr


def test_codex_guards_are_installed_and_other_hooks_kept(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts" / "paseo").mkdir(parents=True)
    for name in ("paseo/enable-codex-paseo.sh", "paseo/room.sh", "hook-codex-guard-bridge.py"):
        shutil.copy2(ROOT / "scripts" / name, root / "scripts" / name)
    stub = windows_venv(root)
    # Codex as it answers hooks/list: whatever the system folder holds, with the trust the test names.
    (stub / "codex").write_text(f"""#!{sys.executable}
import json, os, sys
if "app-server" not in sys.argv:
    sys.exit(print("codex-cli 1"))
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("id") == 1:
        print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
    if msg.get("id") == 2:
        hooks = json.load(open(os.environ["PROGRAMDATA"] + "/OpenAI/Codex/hooks.json"))["hooks"]
        print(json.dumps({{"id": 2, "result": {{"data": [{{"hooks": [
            {{"eventName": ev[0].lower() + ev[1:], "enabled": True, "trustStatus": os.environ["TRUST"],
              "command": v[0]["hooks"][0]["command"]}} for ev, v in hooks.items()]}}]}}}}), flush=True)
""")
    (stub / "cygpath").write_text('#!/bin/sh\necho "$2"\n')
    for name in ("codex", "cygpath"):
        (stub / name).chmod(0o755)
    # `pwd -W` is Git Bash's; here the plain path stands in for it.
    script = root / "scripts" / "paseo" / "enable-codex-paseo.sh"
    script.write_text(script.read_text(encoding="utf-8").replace("pwd -W", "pwd"), encoding="utf-8")
    home, codex, system = root / "paseo-home", root / "codex-home", root / "pd" / "OpenAI" / "Codex"
    env = {"PATH": f"{stub}:{os.environ['PATH']}", "HOME": str(root), "ORG_PASEO_HOME": str(home), "CODEX_HOME": str(codex),
           "PROGRAMDATA": str(root / "pd"), "TRUST": "managed"}

    def apply():
        return subprocess.run(["bash", str(script), "apply"], capture_output=True, text=True, env=env, timeout=60)

    r = apply()
    assert r.returncode == 0, r.stderr
    hooks = json.loads((system / "hooks.json").read_text())["hooks"]
    command = hooks["PreToolUse"][0]["hooks"][0]["command"]
    assert command == f"{root}/.venv/Scripts/python.exe {root}/scripts/hook-codex-guard-bridge.py PreToolUse"
    assert set(hooks) == {"PreToolUse", "UserPromptSubmit", "Stop"} and (home / "org-codex-ph-on").exists()
    assert not (home / "org-codex-clevel-on").exists()   # no C-level runs on winbox
    assert not (codex / "hooks.json").exists()   # Codex skips the user's own file until somebody trusts it
    env["TRUST"] = "untrusted"
    r = apply()
    assert r.returncode == 2 and "NOT TRUSTED" in r.stderr and not (home / "org-codex-ph-on").exists()
    (system / "hooks.json").write_text('{"hooks": {"Stop": []}}')
    r = apply()
    assert r.returncode == 2 and "REFUSED" in r.stderr
    assert json.loads((system / "hooks.json").read_text()) == {"hooks": {"Stop": []}}


def test_home_prefers_shared_home_when_only_shared_has_org_on(tmp_path, monkeypatch):
    fake_user_home = tmp_path / "user"
    mine = fake_user_home / ".local" / "share" / "mooniex-paseo" / "home"
    shared = tmp_path / "shared"
    mine.mkdir(parents=True)
    shared.mkdir(parents=True)
    monkeypatch.delenv("ORG_PASEO_HOME", raising=False)
    monkeypatch.setattr(paseo_ph, "_is_nt", lambda: False)
    monkeypatch.setattr(paseo_ph.Path, "home", staticmethod(lambda: fake_user_home))
    monkeypatch.setattr(paseo_ph, "SHARED_HOME", shared)

    # Neither has org-on -> mine wins
    assert paseo_ph.home() == mine
    # Only shared has org-on -> shared wins
    (shared / "org-on").write_text("1", encoding="utf-8")
    assert paseo_ph.home() == shared
    # Both have org-on -> mine wins
    (mine / "org-on").write_text("1", encoding="utf-8")
    assert paseo_ph.home() == mine
