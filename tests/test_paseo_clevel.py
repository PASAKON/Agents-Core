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
    f.answers["create"] = (0, json.dumps({"workspaceId": "wks_own"}), "")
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


def test_each_c_level_opens_in_a_room_of_its_own(paseo, monkeypatch):
    title = paseo_clevel.paseo_names.clevel(ROLE)
    rows = {"agent": [{"id": "x", "workspaceId": "wks_busy"}], "workspace": [{"workspaceId": "wks_busy", "name": title}]}
    monkeypatch.setattr(paseo_clevel.paseo_names, "_rows", lambda kind: rows[kind])
    assert paseo_clevel.own_room(title) == "wks_own"  # the namesake holds another chat
    rows["workspace"].append({"workspaceId": "wks_empty", "name": title})
    paseo_clevel.start(ROLE, agy=True, note="Spend nothing.")
    run = next(c for c in paseo.calls if c[0] == "run")
    for flag, want in (("--workspace", "wks_empty"), ("--provider", "antigravity"), ("--model", "gemini-helium"),
                       ("--thinking", "medium")):
        assert run[run.index(flag) + 1] == want
    assert run[-1].endswith("Spend nothing.")


def test_no_room_no_start(paseo):
    paseo.answers["create"] = (1, "", "no")
    with pytest.raises(paseo_clevel.Refused, match="no room of its own"):
        paseo_clevel.start(ROLE)
    assert not list(paseo.locks.glob("*.paseo")) and not any(c[0] == "run" for c in paseo.calls)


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
    (ph_repo / "claude").write_text('#!/bin/sh\necho "${CTO_SESSION_ID:-none} $MCP_TIMEOUT"\nprintf "%s\\n" "$@"\n')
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
        assert argv[0] == f"{cto_id} 90000"      # and the time claude gives the org MCP server
        assert argv[argv.index("--effort") + 1] == paseo_clevel.engine(role)[1]
        assert (locks / f"{role}-active").read_text().strip() == SID


def test_other_ai_stays_refused(tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "ORG_PASEO_HOME": str(tmp_path),
           "ORG_PASEO_CLEVEL": SID, "CXO_ROLE": ROLE, "CXO_SESSION_ID": SID}
    for flag in ("org-on", "org-agy-ph-on", "org-clevel-on"):
        (tmp_path / flag).write_text(ROLE)
    # Without org-agy-clevel-on, AGY stays refused for C-level.
    r = subprocess.run(["bash", str(ROOT / "scripts" / "paseo" / "org-other.sh"), "agy", "acp"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2 and "switched off for C-level" in r.stderr
    # Even with org-agy-clevel-on, Codex stays refused for C-level until org-codex-clevel-on exists.
    (tmp_path / "org-agy-clevel-on").write_text("")
    r = subprocess.run(["bash", str(ROOT / "scripts" / "paseo" / "org-other.sh"), "codex", "acp"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2 and "switched off for C-level" in r.stderr
    # With org-agy-clevel-on and no claim, paseo_clevel check refuses it.
    r = subprocess.run(["bash", str(ROOT / "scripts" / "paseo" / "org-other.sh"), "agy", "acp"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2 and "C-level check failed" in r.stderr


def test_clevel_agy_passes_when_opted_in(tmp_path):
    import shutil
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "scripts" / "paseo", repo / "scripts" / "paseo")
    (repo / "scripts" / "lib").mkdir(exist_ok=True)
    (repo / "scripts" / "lib" / "ph-prepare.sh").write_text("org_flag() { false; }\n")
    shutil.copy2(ROOT / "scripts" / "lib" / "job-scope.sh", repo / "scripts" / "lib")
    (repo / "scripts" / "hub").mkdir(parents=True)
    wrapper_db = repo / "scripts" / "hub" / "with-org-db-env.sh"
    wrapper_db.write_text('#!/bin/sh\nexec "$@"\n')
    wrapper_db.chmod(0o755)
    (repo / "scripts" / "paseo" / "ph-env.sh").write_text("# noop\n")
    (repo / "scripts" / "paseo" / "acp-default-mode.py").write_text(
        "import os, sys; print(os.environ.get('ORG_PASEO'), os.environ.get('CTO_SESSION_ID', 'none'), *sys.argv[1:])\n"
    )
    (repo / "tools").mkdir()
    (repo / "tools" / "paseo_clevel.py").write_text("import sys; sys.exit(0)\n")
    (tmp_path / "org-clevel-on").write_text("cto\ncmo\n")
    (tmp_path / "org-agy-clevel-on").write_text("")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "ORG_PASEO_HOME": str(tmp_path),
           "ORG_PASEO_CLEVEL": SID, "CXO_ROLE": "cto", "CXO_SESSION_ID": SID}
    r = subprocess.run(["bash", str(repo / "scripts" / "paseo" / "org-other.sh"), "agy", "acp"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    assert f"1 {SID} agy acp --add-dir {repo}/scripts/paseo/agy-hooks" == r.stdout.strip()


def test_pointer_and_conversation_id(tmp_path):
    script = ROOT / "scripts" / "paseo" / "ph_pointer.py"
    code = ("import runpy, sys; from pathlib import Path; m = runpy.run_path(sys.argv[1]); "
            "env = dict(ORG_PASEO_CLEVEL=sys.argv[2], CXO_ROLE='cgo', CXO_SESSION_ID=sys.argv[2]); "
            "print(m['text'](env)); print('AGY:', m['text'](env, agy=True)); "
            "m['record_uuid']({'session_id': '11111111-2222-3333-4444-555555555555'}, "
            "env, Path(sys.argv[3]))")
    r = subprocess.run(["python3", "-c", code, str(script), SID, str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert f"CGO #{SID}" in r.stdout and "roles/cgo.md" in r.stdout and f"state/handoff/cgo-{SID}.md" in r.stdout
    assert "no org MCP tools here" in r.stdout and "tools.send_to_cxo" in r.stdout
    assert (tmp_path / f"cgo-{SID}.uuid").read_text().strip() == "11111111-2222-3333-4444-555555555555"


# --- step 2: liveness, wake, letters --------------------------------------------------

def test_a_letter_wakes_the_paseo_chat(paseo):
    from tools import agent_transport
    claim(paseo)
    assert agent_transport.paseo_wake(ROLE, SID, "x", "t") is True
    assert next(c for c in paseo.calls if c[1] == "send")[5] == AID
    paseo.calls.clear()
    assert agent_transport.paseo_wake("cmo", SID, "x", "t") is None and paseo.calls == []


@pytest.mark.parametrize("answer,live", [((0, json.dumps({"Archived": False}), ""), True),
                                         (err("AGENT_NOT_FOUND"), False)])
def test_every_liveness_check_knows_it(paseo, monkeypatch, tmp_path, answer, live):
    from runners import relay_mcp_server as relay
    from tools import node_dispatch, send_to_cto, tmux_session
    monkeypatch.setattr(tmux_session, "has_session", lambda s: False)
    monkeypatch.setattr(node_dispatch, "_is_windows", lambda: False)
    monkeypatch.setattr(send_to_cto, "STATE_DIR", tmp_path)
    monkeypatch.setattr(relay, "LOCKS_DIR", paseo.locks)
    claim(paseo)
    (paseo.locks / f"{ROLE}-active").write_text(SID)
    paseo.answers["inspect"] = answer
    assert node_dispatch._clevel_session_live(ROLE, SID) is live
    assert send_to_cto._paseo_alive(ROLE, SID) is live
    assert relay._active_contabo_tmux_session(ROLE) == (f"{ROLE}-{SID}" if live else None)
    # A worker's letter to an ended id goes to the live one, or stays with the recorded owner.
    assert send_to_cto.resolve_owner(ROLE, "ffffffff") == (SID if live else "ffffffff")


@pytest.mark.parametrize("live,marked", [(True, []), (False, [(ROLE, SID)])])
def test_reconcile_asks_paseo(paseo, monkeypatch, live, marked):
    from tools import session_reconcile as sr
    claim(paseo)
    paseo.answers["inspect"] = (0, json.dumps({"Archived": not live}), "")

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, args=()):
            row = {"role": ROLE, "session_id": SID, "host": "contabo", "note": None}
            return type("R", (), {"fetchall": lambda s: [row]})()

    monkeypatch.setattr(sr, "get_conn", Conn)
    monkeypatch.setattr(sr, "_this_host", lambda: "contabo")
    monkeypatch.setattr(sr, "tmux_lock_live", lambda role, sid: False)
    assert sr.reconcile(apply=False)["marked"] == marked


def test_the_live_list_names_it(paseo, monkeypatch):
    from tools import live_sessions as ls
    uuid = "11111111-2222-3333-4444-555555555555"
    monkeypatch.setattr(ls, "LOCKS_DIR", paseo.locks)
    data = {"pid": os.getpid(), "sessionId": uuid, "status": "idle"}
    assert ls._row_from_data(data, check_alive=False) is None
    claim(paseo)
    (paseo.locks / f"{ROLE}-{SID}.uuid").write_text(uuid)
    row = ls._row_from_data(data, check_alive=False)
    assert (row["role"], row["sid"], row["name"], row["verified"]) == (ROLE, SID, f"{ROLE}-{SID}", True)
    other = ls._row_from_data({**data, "name": "CGO", "tmux": "wd-12345678:0"}, check_alive=False)
    assert other["role"] == "unknown"


@pytest.mark.parametrize("row,kind,prio", [
    ({"kind": "blocker", "prio": "normal"}, "blocker", "normal"),
    ({"kind": "ask"}, "ask", "urgent"),
    ({"kind": "message", "prio": "urgent"}, "message", "urgent"),
    ({"kind": "order", "prio": "x"}, "message", "normal"),   # the CEO's kind is never taken from a row
    ({}, "message", "normal")])
def test_a_letter_from_another_host_keeps_kind_and_prio(paseo, monkeypatch, tmp_path, row, kind, prio):
    from lib import mailbox
    from tools import node_dispatch
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.setattr(mailbox, "envelope_on", lambda: True)
    monkeypatch.setattr(mailbox, "wake_due", lambda *a, **k: False)
    monkeypatch.setattr(node_dispatch, "_is_windows", lambda: False)
    sent = {}
    real = mailbox.send
    monkeypatch.setattr(mailbox, "send", lambda *a, **k: sent.update(k) or real(*a, **k))
    claim(paseo)
    node_dispatch._write_clevel_letter({"to_session": SID, "body": "hello", "from_role": "cto",
                                        "from_session": "99999999", **row}, ROLE)
    assert (sent["kind"], sent["prio"]) == (kind, prio)


def test_the_hub_row_carries_kind_once_it_has_the_columns(monkeypatch):
    import contextlib
    import sqlite3
    from lib import db
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE letters (id INTEGER PRIMARY KEY, to_host, to_role, to_session, from_role, "
                 "from_session, from_host, body, status, created_at, attempts)")
    monkeypatch.setattr(db, "get_conn", lambda: contextlib.nullcontext(conn))
    db.create_letter("mac", ROLE, "x", kind="blocker", prio="urgent")
    assert not db.letters_carry_kind()
    for col in ("kind", "prio"):
        conn.execute(f"ALTER TABLE letters ADD COLUMN {col}")
    lid = db.create_letter("mac", ROLE, "x", kind="blocker", prio="urgent")
    assert db.letters_carry_kind()
    assert tuple(conn.execute("SELECT kind, prio FROM letters WHERE id=?", (lid,)).fetchone()) == ("blocker", "urgent")


# --- steps 3 and 4: the daemon restarts, and one chat cannot slow another ------------

def test_every_org_session_is_told_about_a_restart(paseo, monkeypatch, capsys):
    monkeypatch.setattr(paseo_ph.time, "sleep", lambda s: None)
    claim(paseo)
    (paseo.locks / f"project_head-{SID}.paseo").write_text(AID)
    assert paseo_ph.main(["restarted"]) == 0
    sends = [c for c in paseo.calls if c[1] == "send"]
    assert len(sends) == 2 and all("Paseo was restarted" in c[-1] for c in sends)
    assert f"{ROLE}-{SID}: told" in capsys.readouterr().out
    paseo.answers["inspect"] = err("AGENT_NOT_FOUND")
    paseo.calls.clear()
    assert paseo_ph.main(["restarted"]) == 0 and not any(c[1] == "send" for c in paseo.calls)
    paseo.answers["ls"] = None
    monkeypatch.setattr(paseo_ph.time, "monotonic", iter([0, 1, 999]).__next__)
    assert paseo_ph.tell_restarted() == 1


def test_the_paseo_home_of_this_host(monkeypatch, tmp_path):
    mine, shared = tmp_path / ".local/share/mooniex-paseo/home", tmp_path / "opt"
    monkeypatch.delenv("ORG_PASEO_HOME", raising=False)
    monkeypatch.setattr(paseo_ph.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(paseo_ph, "SHARED_HOME", shared)

    def both():
        r = subprocess.run(["bash", "-c", f". {ROOT}/scripts/paseo/room.sh; paseo_home"], capture_output=True, text=True,
                           env={"HOME": str(tmp_path), "PATH": os.environ["PATH"], "ORG_PASEO_SHARED_HOME": str(shared)})
        assert r.stdout == str(paseo_ph.home())
        return paseo_ph.home()

    assert both() == mine
    shared.mkdir()
    assert both() == shared
    mine.mkdir(parents=True)
    assert both() == mine


@pytest.mark.parametrize("cgroup,bound", [("0::/system.slice/mooniex-paseo.service\n", True), ("0::/user.slice/x.scope\n", False)])
def test_a_chat_gets_a_memory_limit_of_its_own(ph_repo, tmp_path, cgroup, bound):  # noqa: F811
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name, body in (("id", "echo 0"), ("systemctl", "exit 0"),
                       ("systemd-run", 'echo "scope: $*" >&2; while [ "$1" != -- ]; do shift; done; shift; exec "$@"')):
        (fakes / name).write_text(f"#!/bin/sh\n{body}\n")
        (fakes / name).chmod(0o755)
    prepare = ph_repo / "scripts" / "lib" / "ph-prepare.sh"
    prepare.write_text(prepare.read_text().replace("org_flag() { false; }", 'org_flag() { [ "${!1:-}" = 1 ]; }'))
    (ph_repo / "claude").write_text('#!/bin/sh\necho "prefix=${CLAUDE_CODE_SHELL_PREFIX##*/} slice=$ORG_JOB_SLICE"\n')
    (ph_repo / "org-clevel-on").write_text(ROLE)
    (ph_repo / "state" / "locks" / f"{ROLE}-{SID}.paseo").write_text(AID)
    (tmp_path / "cgroup").write_text(cgroup)
    env = {"PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}", "ORG_CGROUP_FILE": str(tmp_path / "cgroup")}
    r = _open_chat(ph_repo, ORG_SESSION_SCOPE="1", ORG_JOB_SCOPE="1", **env)
    assert r.returncode == 0, r.stderr
    [line] = [x for x in r.stderr.splitlines() if x.startswith("scope: ")]
    assert f"--unit org-paseo-{ROLE}-{SID}-" in line and "MemoryMax=2560M" in line
    assert ("BindsTo=mooniex-paseo.service" in line) is bound
    assert r.stdout == f"prefix=job-scope.sh slice=orgjobs-{ROLE}_{SID}.slice\n"
    r = _open_chat(ph_repo, **env)
    assert "scope: " not in r.stderr and r.stdout == "prefix= slice=\n"


@pytest.mark.parametrize("stubborn", [False, True])
def test_leftovers_end_before_the_daemon_starts(tmp_path, stubborn):
    active, log, locks = tmp_path / "active", tmp_path / "log", tmp_path / "locks"
    for d in (active, locks, tmp_path / "bin"):
        d.mkdir()
    chat, ours, tmux = f"org-paseo-{ROLE}-{SID}-77.scope", f"orgjobs-project_head_{SID}.slice", "orgjobs-cto_ffffffff.slice"
    for unit in (chat, ours, tmux):
        (active / unit).touch()
    (locks / f"project_head-{SID}.paseo").write_text(AID)
    (locks / f"{ROLE}-{SID}.paseo").write_text(AID)       # it has no jobs
    fake = tmp_path / "bin" / "systemctl"
    fake.write_text(f'''#!/bin/bash
cd {active}
case "$1" in
  list-units) for u in org-paseo-*.scope; do [ -e "$u" ] && echo "$u loaded active running x"; done; exit 0 ;;
  is-active) [ -e "$2" ] && echo active || {{ echo inactive; exit 3; }} ;;
  stop) echo "$2" >> {log}; {":" if stubborn else 'rm "$2"'} ;;
esac
''')
    fake.chmod(0o755)
    r = subprocess.run(["bash", str(ROOT / "scripts" / "paseo" / "stop-leftovers.sh")], capture_output=True, text=True,
                       env={"PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}", "ORG_LOCKS_DIR": str(locks)}, timeout=30)
    assert r.returncode == int(stubborn), r.stderr
    assert log.read_text().split() == [chat, ours]
    assert (active / tmux).exists()
