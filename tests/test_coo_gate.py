"""SomPong's research workers (CEO card Q-20261013-1948-4a33): the role allowlist at each of its
enforcement points, the COO gate's ops and uid check, the dispatcher's holds, the research box,
and the coo branch of the MCP config.

SQLite only (tests/test_db_hosts_letters.py convention): lib.db points at a tmp_path ledger. The
hub-side trigger is checked by reading deploy/coo-gate/org_coo_role.sql; its live proof is that
file's own section 6, which ran on the hub.

Run:  .venv/bin/python -m pytest tests/test_coo_gate.py
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from lib import coo_policy
from lib import db as db_mod
from lib import portfolio as pf
from runners import coo_dispatch, coo_gate, coo_mcp_server, coo_worker
from scripts.lib import cxo_mcp_config
from test_projecttrack_p1 import ACTOR, T, project, store  # noqa: F401 -- `store`: p1's in-memory hub
from tools import coo_field_notes, portfolio_push

ROOT = Path(__file__).resolve().parents[1]
SID = "cootest1"


@pytest.fixture(autouse=True)
def _isolated_db(monkeypatch, tmp_path):
    monkeypatch.delenv("ORG_DB_URL", raising=False)
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "tasks.db")
    db_mod.init()
    with db_mod.get_conn() as conn:
        conn.execute("CREATE VIEW coo_respawn_events AS SELECT id, kind, payload, ts "
                     "FROM events WHERE kind IN ('coo_respawn_request', 'coo_respawn_done')")
        conn.execute("CREATE VIEW coo_letter_events AS SELECT id, kind, payload, ts "
                     "FROM events WHERE kind IN ('coo_letter_request', 'coo_letter_done')")
        conn.execute("CREATE VIEW coo_agy_events AS SELECT id, kind, payload, ts "
                     "FROM events WHERE kind IN ('coo_agy_request', 'coo_agy_done')")
    for var in ("CTO_SESSION_ID", "CXO_SESSION_ID", "CXO_ROLE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ORG_CHARTER_GATE", "off")
    monkeypatch.setenv("ORG_HOST", "contabo")
    db_mod.register_cxo_session("coo", SID, "contabo")
    coo_gate._recent.clear()


def _events(tid: str, kind: str) -> list[dict]:
    with db_mod.get_conn() as conn:
        rows = conn.execute("SELECT payload FROM events WHERE task_id=? AND kind=?", (tid, kind)).fetchall()
    return [json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"] for r in rows]


def _create(role="researcher", sid=SID) -> dict:
    return coo_gate.handle({"op": "create_task", "session_id": sid, "role": role,
                            "title": "t", "description": "brief"}, 994)


# --------------------------------------------------------------------------- policy, 3 places

@pytest.mark.parametrize("role", coo_policy.COO_WORKER_ROLES)
def test_policy_passes_the_three_roles(role):
    coo_policy.check_role("coo", role)


@pytest.mark.parametrize("role", ["developer", "devops_engineer", "security_engineer", "tester", "", "Researcher"])
def test_policy_refuses_every_other_role_for_coo(role):
    with pytest.raises(coo_policy.CooRoleRefused, match="Q-20261013-1948-4a33"):
        coo_policy.check_role("coo", role)


def test_policy_leaves_other_owners_alone():
    coo_policy.check_role("cto", "developer")
    coo_policy.check_role(None, "developer")


def test_db_create_task_refuses_a_coo_developer():
    """CTO_Gate_MergeChecklist §4b: the entry point every Python path shares has the guard."""
    with pytest.raises(coo_policy.CooRoleRefused):
        db_mod.create_task("mooniex-agents", "developer", "t", "d", owner_cto=SID, owner_role="coo")
    with db_mod.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 0


def test_sql_trigger_lists_exactly_the_policy_roles():
    sql = (ROOT / "deploy" / "coo-gate" / "org_coo_role.sql").read_text()
    m = re.search(r"NEW\.role NOT IN \(([^)]*)\)", sql)
    assert m, "the tasks guard's role list moved: update this test with it"
    assert tuple(re.findall(r"'([a-z_]+)'", m.group(1))) == coo_policy.COO_WORKER_ROLES
    start = sql.index("IF NEW.kind = 'coo_letter_request' THEN")
    letter_block = sql[start:sql.index("RETURN NEW;", start)]
    role_m = re.search(r"\(NEW\.payload::jsonb ->> 'role'\) IN \(([^)]*)\)", letter_block)
    assert role_m and tuple(re.findall(r"'([a-z_]+)'", role_m.group(1))) == coo_policy.COO_LETTER_ROLES
    kind_m = re.search(r"\(NEW\.payload::jsonb ->> 'kind'\) IN \(([^)]*)\)", letter_block)
    assert kind_m and tuple(re.findall(r"'([a-z_]+)'", kind_m.group(1))) == coo_policy.COO_LETTER_KINDS
    subj_m = re.search(r"->> 'subject'\), 0\) NOT BETWEEN 1 AND (\d+)", letter_block)
    assert subj_m and int(subj_m.group(1)) == coo_policy.COO_LETTER_SUBJECT_MAX
    msg_m = re.search(r"->> 'message'\), 0\) NOT BETWEEN 1 AND (\d+)", letter_block)
    assert msg_m and int(msg_m.group(1)) == coo_policy.COO_LETTER_MESSAGE_MAX
    assert "PASSWORD '" not in sql.upper()   # never a literal in this file


# --------------------------------------------------------------------------- gate ops

def test_gate_creates_a_coo_researcher_task():
    out = _create()
    assert out["ok"], out
    task = db_mod.get_task(out["task_id"])
    assert (task["owner_role"], task["owner_cto"], task["role"], task["status"]) == ("coo", SID, "researcher", "pending")
    assert task["runner"] in (None, "")   # coo_worker routes it, outside runners first


def test_gate_refuses_a_code_role_before_writing():
    out = _create("developer")
    assert not out["ok"] and "refused" in out["error"]
    with db_mod.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 0


def test_gate_refuses_a_session_that_is_not_coo():
    db_mod.register_cxo_session("cto", "ctoabc12", "contabo")
    out = _create(sid="ctoabc12")
    assert not out["ok"] and "not a coo session" in out["error"]


def test_gate_delegate_files_a_request_once_and_only_for_pending():
    tid = _create()["task_id"]
    out = coo_gate.handle({"op": "delegate_task", "task_id": tid}, 994)
    assert out["ok"] and out["queued"]
    assert _events(tid, "coo_delegate_request") == [{"uid": 994}]
    assert db_mod.get_task(tid)["status"] == "pending"          # the gate never changes status
    db_mod.update_status(tid, "in_progress", actor="test", force=True)
    again = coo_gate.handle({"op": "delegate_task", "task_id": tid}, 994)
    assert not again["ok"] and "only a pending task" in again["error"]


def test_gate_hides_tasks_that_are_not_coo():
    other = db_mod.create_task("mooniex-agents", "developer", "t", "d", owner_cto="ctoabc12", owner_role="cto")
    for op in ("get_task", "delegate_task", "close_task"):
        out = coo_gate.handle({"op": op, "task_id": other}, 994)
        assert out == {"ok": False, "error": f"{other} is not a coo task"}


def test_gate_close_takes_a_verdict():
    tid = _create()["task_id"]
    db_mod.update_status(tid, "review", actor="test", force=True)
    bad = coo_gate.handle({"op": "close_task", "task_id": tid, "result": "maybe"}, 994)
    assert not bad["ok"]
    ok = coo_gate.handle({"op": "close_task", "task_id": tid, "result": "fail", "why": " off topic "}, 994)
    assert ok["ok"]
    assert _events(tid, "coo_close_request") == [{"uid": 994, "result": "fail", "why": "off topic"}]


@pytest.mark.parametrize("req", [None, [], {"op": 3}, {"op": "drop_table"},
                                 {"op": "list_tasks", "limit": 999},
                                 {"op": "get_task", "task_id": "../etc"}])
def test_gate_bad_requests_get_an_answer_not_an_exception(req):
    assert coo_gate.handle(req, 994)["ok"] is False


def test_gate_answers_only_allowed_uids():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with a, b:
        b.sendall(b'{"op": "ping"}\n')
        coo_gate.serve_one(a, frozenset({os.getuid() + 12345}))
        assert json.loads(b.recv(4096))["error"] == "this uid may not use the COS gate"
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with a, b:
        b.sendall(b'{"op": "ping"}\n')
        coo_gate.serve_one(a, frozenset({os.getuid()}))
        assert json.loads(b.recv(4096))["ok"] is True


def test_allowed_uids_always_include_root_and_reject_junk():
    assert coo_gate.allowed_uids({"COO_GATE_ALLOWED_UIDS": "994"}) == frozenset({0, 994})
    with pytest.raises(SystemExit):
        coo_gate.allowed_uids({"COO_GATE_ALLOWED_UIDS": "sompong"})


# --------------------------------------------------------------------------- dispatcher

def _delegated(role: str) -> str:
    tid = _create(role)["task_id"]
    assert coo_gate.handle({"op": "delegate_task", "task_id": tid}, 994)["ok"]
    return tid


@pytest.fixture
def _host_ok(monkeypatch):
    started = []
    monkeypatch.setattr(coo_dispatch, "mem_available_mb", lambda *a: 4096)
    monkeypatch.setattr(coo_dispatch, "tmux_server_up", lambda: True)
    monkeypatch.setattr(coo_dispatch, "start_researcher", lambda tid: started.append(tid) or True)
    monkeypatch.setattr(coo_dispatch, "start_root_role", lambda tid: started.append(tid) or True)
    return started


def test_dispatch_holds_shell_roles_until_they_have_a_box(_host_ok):
    tid = _delegated("data_analyst")
    coo_dispatch.dispatch_once({})
    coo_dispatch.dispatch_once({})
    assert _host_ok == []
    held = _events(tid, "coo_dispatch_held")
    assert len(held) == 1 and "Q-20261013-2111-5ff5" in held[0]["why"]


def test_dispatch_starts_a_researcher(_host_ok):
    tid = _delegated("researcher")
    coo_dispatch.dispatch_once({})
    assert _host_ok == [tid]


def test_dispatch_cancels_a_code_role_that_got_past_the_gate(_host_ok):
    tid = _delegated("researcher")
    with db_mod.get_conn() as conn:       # as if a row reached the ledger some other way
        conn.execute("UPDATE tasks SET role='developer' WHERE id=?", (tid,))
    coo_dispatch.dispatch_once({})
    assert _host_ok == [] and db_mod.get_task(tid)["status"] == "cancelled"


def test_dispatch_waits_for_memory_and_one_worker(monkeypatch, _host_ok):
    _delegated("researcher")
    monkeypatch.setattr(coo_dispatch, "mem_available_mb", lambda *a: 900)
    coo_dispatch.dispatch_once({})
    assert _host_ok == []
    monkeypatch.setattr(coo_dispatch, "mem_available_mb", lambda *a: 4096)
    busy = _create()["task_id"]
    db_mod.update_status(busy, "in_progress", actor="test", force=True)
    coo_dispatch.dispatch_once({})
    assert _host_ok == []


def test_mem_available_parses_meminfo():
    assert coo_dispatch.mem_available_mb("MemTotal: 8000000 kB\nMemAvailable:    2097152 kB\n") == 2048


# --------------------------------------------------------------------------- research box

def test_box_drops_env_caps_and_maps_root_away(tmp_path):
    argv = coo_worker.box_argv("codex", ["codex", "exec", "x"], tmp_path, read_roots=())
    for flag in ("--clearenv", "--unshare-user", "--die-with-parent", "--new-session"):
        assert flag in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--uid") + 1] == str(coo_worker.BOX_UID)
    set_vars = {argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"}
    assert not set_vars & {"ORG_DB_URL", "INFISICAL_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"}
    assert argv[-3:] == ["codex", "exec", "x"]
    assert "/etc/infisical" not in " ".join(argv)


def test_claude_runner_gets_no_shell_no_edit_and_no_mcp():
    inner = coo_worker.runner_inner(coo_worker.Candidate("claude", "claude-sonnet-5-5"), "p")
    allowed = inner[inner.index("--allowed-tools") + 1]
    assert set(allowed.split(",")) <= {"Read", "Grep", "Glob", "WebSearch", "WebFetch"}
    assert "Bash" in inner[inner.index("--disallowed-tools") + 1]
    assert json.loads(inner[inner.index("--mcp-config") + 1]) == {"mcpServers": {}}


def test_codex_runner_searches_read_only():
    inner = coo_worker.runner_inner(coo_worker.Candidate("codex", None), "p")
    assert inner[:2] == ["codex", "--search"]
    assert inner[inner.index("-s") + 1] == "read-only"


def test_agy_box_settings_read_and_fetch_only():
    rules = json.loads(coo_worker.AGY_SETTINGS.read_text())["permissions"]
    assert all(r.startswith(("read_file(", "read_url(")) for r in rules["allow"])
    assert "command(*)" in rules["deny"]


def test_secret_hits_catch_a_dsn_and_pass_prose():
    assert coo_worker.secret_hits("see postgresql://org_coo:hunter2hunter2@db.example:5432/org")
    assert coo_worker.secret_hits("# Answer\nPostgreSQL 18 shipped on 2025-09-25.") == []


def test_is_report_rejects_a_status_line():
    assert not coo_worker.is_report("Waiting for the research subagent to complete its inspection.")
    assert coo_worker.is_report("# PostgreSQL 18\n## Findings\n" + "x" * 250)


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to chown a dir to an unmapped uid")
def test_box_cannot_reach_a_dir_closed_to_others(tmp_path):
    closed = tmp_path / "closed"
    (closed / "inner").mkdir(parents=True)
    os.chown(closed, 54321, 54321)
    closed.chmod(0o700)
    assert not coo_worker.box_can_reach(closed / "inner" / "f")
    closed.chmod(0o711)
    assert coo_worker.box_can_reach(closed / "inner" / "f")


def test_gate_unit_makes_the_socket_dir_its_own():
    # systemd chowns a RuntimeDirectory back to the unit's User= before every command, which undid a
    # chown pre-step on the first install (RUN-20261013-2142-7e3b): the dir comes from a "+" step.
    unit = (ROOT / "deploy" / "coo-gate" / "org-coo-gate.service").read_text()
    sock_dir = os.path.dirname(coo_gate.DEFAULT_SOCKET)
    assert not re.search(r"^RuntimeDirectory", unit, re.M)
    assert f"ExecStartPre=+/usr/bin/install -d -o org-coo-gate -g org-coo-gate -m 0755 {sock_dir}\n" in unit
    # "-": a missing entry would fail the "+" pre-step's namespace before it creates the directory
    # (226/NAMESPACE, RUN-20261014-0237-2c9e)
    assert re.search(rf"^ReadWritePaths=(.* )?-{re.escape(sock_dir)}( |$)", unit, re.M)


# --------------------------------------------------------------------------- MCP side

def test_mcp_wait_task_polls_until_the_report(monkeypatch):
    answers = iter([{"ok": True, "task": {"status": "in_progress"}},
                    {"ok": True, "task": {"status": "review", "report": "# r"}}])
    monkeypatch.setattr(coo_mcp_server, "get_task", lambda tid: next(answers))
    clock = iter([0, 5, 15])
    out = coo_mcp_server.wait_task("task-1", 600, sleep=lambda s: None, clock=lambda: next(clock))
    assert out["task"]["status"] == "review"


def test_mcp_without_the_gate_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(coo_mcp_server, "SOCKET_PATH", str(tmp_path / "none.sock"))
    out = coo_mcp_server.call("ping")
    assert out["ok"] is False and "not running" in out["error"]


def test_cxo_config_gives_coo_the_gate_server_and_only_its_tools(tmp_path):
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("")
    (tmp_path / "runners").mkdir()
    shutil.copy(ROOT / "runners" / "cos_mcp_server.py", tmp_path / "runners" / "cos_mcp_server.py")
    shutil.copy(ROOT / "runners" / "coo_mcp_server.py", tmp_path / "runners" / "coo_mcp_server.py")
    entry = cxo_mcp_config._build("org", str(tmp_path), "coo")
    assert entry["args"] == ["-m", "runners.coo_mcp_server"]
    assert "with-org-db-env" not in json.dumps(entry)
    allowed = cxo_mcp_config._allowed_for(["org"], str(tmp_path), False, "coo")
    assert allowed == [f"mcp__org__{n}" for n in coo_mcp_server.TOOL_NAMES]
    assert "mcp__org__portfolio" in allowed          # the coo session may call it, nothing else is added
    assert "mcp__org__merge_task" not in allowed


# --------------------------------------------------------------------------- Run Inbox on the COO server
# SomPong's root work goes through a Run card (CEO 2026-10-01) and its questions through question
# cards; the gate server must serve ask_run / ask_ceo / ask_run_wait itself (PH #adb2edb0, 2026-10-14).

def test_coo_server_serves_the_run_inbox_tools():
    assert {"ask_run", "ask_ceo", "ask_run_wait"} <= set(coo_mcp_server.TOOL_NAMES)


def test_coo_server_loads_with_the_stdlib_only(tmp_path):
    # cxo_mcp_config reads TOOL_NAMES under the launcher's system python3: the import must not pull
    # tools.ask_run, mcp or the hub db in at load time.
    code = ("import importlib.util, sys; "
            f"spec = importlib.util.spec_from_file_location('m', {str(ROOT / 'runners' / 'coo_mcp_server.py')!r}); "
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
            "bad = [k for k in sys.modules if k.split('.')[0] in ('tools', 'mcp', 'lib', 'psycopg')]; "
            "print(len(m.TOOL_NAMES), bad)")
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"{len(coo_mcp_server.TOOL_NAMES)} []"


def test_run_inbox_path_holds_no_hub_credential():
    # The ask tools are HTTPS to the Run Inbox with the session user's own token; nothing on the way
    # reads the Postgres hub or its DSN.
    src = (ROOT / "tools" / "ask_run.py").read_text()
    assert "ORG_DB_URL" not in src and "from lib import db" not in src and "psycopg" not in src


def test_coo_ask_run_dry_run_builds_the_card_and_sends_nothing(monkeypatch):
    from tools import ask_run as ask_run_tool
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "coo-test0001")
    monkeypatch.delenv("WORKER_TASK_ID", raising=False)
    monkeypatch.delenv("WORKER_ROLE", raising=False)
    monkeypatch.setattr(ask_run_tool, "submit", lambda payload: pytest.fail("dry_run posted"))
    out = coo_mcp_server.ask_run(host="contabo", why="restart the inbox after a deploy",
                                 command="systemctl status mooniex-sompong.service", dry_run=True)
    assert out["ok"] is True and out["dry_run"] is True
    assert out["payload"]["command"] == "systemctl status mooniex-sompong.service"


def test_coo_ask_run_refusal_comes_back_as_ok_false(monkeypatch):
    from tools import ask_run as ask_run_tool
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "coo-test0001")
    monkeypatch.setattr(ask_run_tool, "submit", lambda payload: pytest.fail("a refused ask posted"))
    out = coo_mcp_server.ask_run(host="contabo", why="x",
                                 command="echo ghp_" + "A" * 36, dry_run=False)
    assert out["ok"] is False and "refused" in out["error"]
    assert "A" * 36 not in out["error"]


def test_coo_ask_ceo_and_wait_go_to_ask_run(monkeypatch):
    from tools import ask_run as ask_run_tool
    seen = {}
    monkeypatch.setattr(ask_run_tool, "mcp_ask_ceo",
                        lambda arguments: seen.setdefault("ask", arguments) and {"id": "Q-1", "url": "u"})
    monkeypatch.setattr(ask_run_tool, "wait_result",
                        lambda i, **kw: {"terminal": True, "status": "answered", "id": i, **kw})
    out = coo_mcp_server.ask_ceo(question="Which one?", options=["a", "b"], why="w")
    assert out == {"ok": True, "id": "Q-1", "url": "u"} and seen["ask"]["options"] == ["a", "b"]
    w = coo_mcp_server.ask_run_wait("Q-1", max_wait_s=30)
    assert w["ok"] is True and w["status"] == "answered" and w["max_wait_s"] == 30
    assert w["tail_lines_n"] == 40


def test_coo_ask_run_hub_error_comes_back_as_ok_false(monkeypatch):
    from tools import ask_run as ask_run_tool

    def boom(payload):
        raise ask_run_tool.HubError("the hub is unreachable")
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "coo-test0001")
    monkeypatch.setattr(ask_run_tool, "submit", boom)
    out = coo_mcp_server.ask_run(host="contabo", why="check the unit", command="uptime")
    assert out == {"ok": False, "error": "the hub is unreachable"}


# --------------------------------------------------------------------------- respawn_clevel (CEO pick #18)

def _respawn(role="cto", host="contabo", sid=SID, **extra) -> dict:
    return coo_gate.handle(
        {"op": "respawn_clevel", "session_id": sid, "role": role, "host": host, **extra},
        994,
    )


@pytest.mark.parametrize('stamp', ['2026-10-26T04:00:01Z', 'invalid', None])
def test_respawn_clock_skew_fails_closed(stamp):
    events = [{'id': 1, 'payload': {'role': 'cto'}, 'ts': stamp}]
    assert '10 minutes' in coo_policy.respawn_rate_limit_reason(
        events, 'cto', now='2026-10-26T04:00:00Z')


def test_respawn_global_daily_cap_and_start_deduplication():
    events = [{'id': i, 'kind': 'coo_respawn_request', 'payload': {'role': role},
               'ts': '2026-10-26T01:00:00Z'} for i, role in enumerate(['cto', 'cmo', 'cto'], 1)]
    assert 'Thai day' in coo_policy.respawn_rate_limit_reason(
        events, 'cfo', now='2026-10-26T04:00:00Z')
    events = events[:2] + [{'id': 4, 'kind': 'coo_respawn_done',
                           'payload': {'role': 'cto', 'started': True, 'request_id': 1},
                           'ts': '2026-10-26T03:59:00Z'}]
    assert coo_policy.respawn_rate_limit_reason(events, 'cfo', now='2026-10-26T04:00:00Z') is None
    assert '10 minutes' in coo_policy.respawn_rate_limit_reason(events, 'cto', now='2026-10-26T04:00:00Z')


def test_refused_attempts_do_not_use_the_daily_start_budget():
    # Three requests the dispatcher refused before launch (started: false) start nothing, so a
    # fourth role that is really gone can still be started the same day (re-review task-7de606ca).
    events = []
    for i, role in enumerate(['cto', 'cmo', 'cgo']):
        events.append({'id': 2 * i + 1, 'kind': 'coo_respawn_request', 'payload': {'role': role},
                       'ts': '2026-10-26T01:00:00Z'})
        events.append({'id': 2 * i + 2, 'kind': 'coo_respawn_done',
                       'payload': {'role': role, 'started': False, 'request_id': 2 * i + 1},
                       'ts': '2026-10-26T01:00:05Z'})
    assert coo_policy.respawn_rate_limit_reason(events, 'cfo', now='2026-10-26T04:00:00Z') is None
    # A request with no done event yet is unsettled and keeps its slot (fail closed).
    events.append({'id': 7, 'kind': 'coo_respawn_request', 'payload': {'role': 'cfo'},
                   'ts': '2026-10-26T03:59:00Z'})
    assert '10 minutes' in coo_policy.respawn_rate_limit_reason(events, 'cfo', now='2026-10-26T04:00:00Z')


def _respawn_events() -> list[dict]:
    with db_mod.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, task_id, actor, kind, payload, ts FROM events WHERE kind='coo_respawn_request' ORDER BY id"
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d["payload"]) if isinstance(d["payload"], str) else d["payload"]
        out.append(d)
    return out


@pytest.mark.parametrize("role", ["cto", "cmo", "cgo", "cfo"])
def test_respawn_policy_and_gate_allow_four_peer_c_levels(role):
    assert coo_policy.COO_RESPAWN_ROLES == ("cto", "cmo", "cgo", "cfo")
    coo_policy.check_respawn(role, "contabo")
    out = _respawn(role=role)
    assert out["ok"] is True and out["queued"] is True and out["role"] == role and out["host"] == "contabo"
    assert isinstance(out["request_id"], int) and out["request_id"] >= 1
    evs = [e for e in _respawn_events() if e["id"] == out["request_id"]]
    assert len(evs) == 1
    assert evs[0]["task_id"] is None
    assert evs[0]["actor"] == "coo_gate"
    assert evs[0]["payload"] == {"role": role, "host": "contabo", "by_session": SID}


@pytest.mark.parametrize("bad_role", ["coo", "researcher", "developer", "project_head", "CTO", ""])
def test_respawn_gate_refuses_bad_roles(bad_role):
    out = _respawn(role=bad_role)
    assert out["ok"] is False
    assert _respawn_events() == []


@pytest.mark.parametrize("bad_host", ["mac", "winbox", "CONTABO", "localhost", ""])
def test_respawn_gate_refuses_non_contabo_hosts(bad_host):
    out = _respawn(host=bad_host)
    assert out["ok"] is False
    if bad_host.strip():
        assert "other hosts wait for Run Inbox P2" in out["error"]
    assert _respawn_events() == []


@pytest.mark.parametrize("extra_field,val", [
    ("prompt", "do something"),
    ("brief", "secret instructions"),
    ("argv", ["--dangerously-skip-permissions"]),
    ("id", "deadbeef"),
    ("uuid", "d405e3e2-1111-2222-3333-a6f2f69c4825"),
    ("initial_prompt", "hi"),
    ("session", "override"),
])
def test_respawn_gate_rejects_any_extra_field(extra_field, val):
    out = _respawn(**{extra_field: val})
    assert out["ok"] is False and extra_field in out["error"]
    assert _respawn_events() == []


def test_respawn_gate_refuses_non_coo_session():
    db_mod.register_cxo_session("cto", "ctosess1", "contabo")
    out = _respawn(sid="ctosess1")
    assert out["ok"] is False and "not a coo session" in out["error"]
    assert _respawn_events() == []


def test_respawn_gate_rate_limit_one_per_10_min_and_three_per_thai_day(monkeypatch):
    # 2026-10-26 02:00 UTC == 09:00 Asia/Bangkok.
    now = "2026-10-26T02:00:00+00:00"
    with db_mod.get_conn() as conn:
        conn.execute(
            "INSERT INTO events (task_id, actor, kind, payload, ts) VALUES (NULL, 'coo_gate', 'coo_respawn_request', ?, ?)",
            (json.dumps({"role": "cto", "host": "contabo", "by_session": SID}), "2026-10-26T01:55:00+00:00"),
        )
    # 5 min later: refused for cto (10-min cooldown), but cmo is independent and allowed.
    refused_10m = _respawn_at(now, role="cto")
    assert refused_10m["ok"] is False and "10 min" in refused_10m["error"]
    allowed_cmo = _respawn_at(now, role="cmo")
    assert allowed_cmo["ok"] is True

    # 15 min after first cto request (02:10 UTC == 09:10 BKK): 2nd cto request today succeeds.
    now = "2026-10-26T02:10:00+00:00"
    with db_mod.get_conn() as conn:
        conn.execute(
            "INSERT INTO events (task_id, actor, kind, payload, ts) VALUES (NULL, 'coo_gate', 'coo_respawn_request', ?, ?)",
            (json.dumps({"role": "cto", "host": "contabo", "by_session": SID}), "2026-10-26T02:10:00+00:00"),
        )
        conn.execute(
            "INSERT INTO events (task_id, actor, kind, payload, ts) VALUES (NULL, 'coo_gate', 'coo_respawn_request', ?, ?)",
            (json.dumps({"role": "cto", "host": "contabo", "by_session": SID}), "2026-10-26T02:30:00+00:00"),
        )
    # At 03:00 UTC (10:00 BKK), 3 cto requests already exist in the current Thai day -> 4th refused.
    now = "2026-10-26T03:00:00+00:00"
    refused_day = _respawn_at(now, role="cto")
    assert refused_day["ok"] is False and "Thai day" in refused_day["error"]

    # At 17:05 UTC == 2026-10-27 00:05 Asia/Bangkok (next Thai day, still 2026-10-26 in UTC!): allowed!
    now = "2026-10-26T17:05:00+00:00"
    allowed_next_thai_day = _respawn_at(now, role="cto")
    assert allowed_next_thai_day["ok"] is True


def test_sql_events_guard_allows_only_narrow_coo_respawn_request():
    sql = (ROOT / "deploy" / "coo-gate" / "org_coo_role.sql").read_text()
    assert "IF NEW.kind = 'coo_respawn_request' THEN" in sql
    assert "IF NEW.task_id IS NOT NULL THEN" in sql
    assert "ARRAY['by_session', 'host', 'role']" in sql
    m = re.search(r"\(NEW\.payload::jsonb ->> 'role'\) IN \(([^)]*)\)", sql)
    assert m, "coo_respawn_request role allowlist missing in org_coo_events_guard"
    assert tuple(re.findall(r"'([a-z_]+)'", m.group(1))) == coo_policy.COO_RESPAWN_ROLES
    assert "((NEW.payload::jsonb ->> 'host') = 'contabo') IS DISTINCT FROM TRUE" in sql
    for field in ('role', 'host', 'by_session'):
        assert f"jsonb_typeof(NEW.payload::jsonb -> '{field}') IS DISTINCT FROM 'string'" in sql
    assert "((NEW.payload::jsonb ->> 'role') IN ('cto', 'cmo', 'cgo', 'cfo')) IS DISTINCT FROM TRUE" in sql
    assert "SET LOCAL ROLE org_coo" in sql
    assert "ARRAY['coo_respawn_done', 'coo_respawn_request']" in sql
    assert '"role":null' in sql
    assert "WHEN SQLSTATE 'ZX001' THEN accepted := true" in sql
    assert "GRANT INSERT (task_id, actor, kind, payload, ts) ON events TO org_coo;" in sql
    assert "CREATE OR REPLACE VIEW coo_respawn_events WITH (security_barrier)" in sql
    assert "GRANT SELECT ON coo_respawn_events TO org_coo;" in sql
    assert "'tasks', 'coo_respawn_events', 'c_level_sessions'" in sql
    assert "GRANT SELECT (id, kind, payload, ts)" not in sql


# --------------------------------------------------------------------------- CEO-order mirror (CO-<n>)
# org_coo mirrors SomPong's relayed CEO orders into the hub `orders` table (lib/portfolio order_take
# / order_close). Column grants cannot limit rows, so section 5's triggers do; these tests state each
# grant, each guard condition and each proof case of org_coo_role.sql. The same file is run against a
# real Postgres by tests/test_coo_orders_pg.py.

ORDER_INSERT_COLS = ("id", "words", "channel", "taken_by", "taken_at", "project_id", "due_at", "due_set_by")
ORDER_UPDATE_COLS = ("closed_at", "outcome")
EVENT_INSERT_COLS = ("project_id", "at", "kind", "actor", "body")


def _sql_flat() -> str:
    """The role file with every run of whitespace squeezed to one space, so a wrapped statement matches."""
    return " ".join((ROOT / "deploy" / "coo-gate" / "org_coo_role.sql").read_text().split())


def _sql_function(name: str) -> str:
    flat = _sql_flat()
    m = re.search(rf"CREATE OR REPLACE FUNCTION {name}\(\) RETURNS trigger .*? \$fn\$;", flat)
    assert m, f"{name} is missing from org_coo_role.sql"
    return m.group(0)


def test_sql_grants_the_order_mirror_exactly_what_order_take_and_order_close_use():
    flat = _sql_flat()
    assert ("GRANT SELECT, INSERT (id, words, channel, taken_by, taken_at, project_id, due_at, due_set_by), "
            "UPDATE (closed_at, outcome) ON orders TO org_coo;") in flat
    assert "GRANT INSERT (project_id, at, kind, actor, body) ON project_events TO org_coo;" in flat
    # orders: the one grant. project_events: that INSERT and the portfolio read's SELECT (below).
    assert flat.count("ON orders TO org_coo") == 1 and flat.count("ON project_events TO org_coo") == 2
    # The grants are the columns lib/portfolio actually writes: a changed INSERT there fails here first.
    src = (ROOT / "lib" / "portfolio.py").read_text()
    take = re.search(r"INSERT INTO orders \(([^)]*)\)", src)
    assert tuple(c.strip() for c in take.group(1).split(",")) == ORDER_INSERT_COLS
    assert "UPDATE orders SET closed_at = ?, outcome = ? WHERE id = ?" in src
    event = re.search(r"INSERT INTO project_events \(([^)]*)\)", src)
    assert tuple(c.strip() for c in event.group(1).split(",")) == EVENT_INSERT_COLS
    # Nothing destructive, nothing on the portfolio tables the Project Monitor does not read, and the
    # ones it does read are SELECT only (test_sql_grants_select_only_on_the_tables_monitor_payload_reads).
    for table in ("ceo_gos", "resource_locks", "post_ledger"):
        assert f"ON {table} TO org_coo" not in flat
    for table in ("projects", "milestones", "session_heartbeats"):
        (privs,) = re.findall(rf"GRANT ([^;]*?) ON {table} TO org_coo;", flat)
        assert privs.startswith("SELECT") and not re.search(r"INSERT|UPDATE", privs), table
    assert not re.search(r"GRANT [^;]*\b(DELETE|TRUNCATE|TRIGGER|ALL)\b", flat)


def test_sql_orders_guard_holds_inserts_to_co_rows_and_updates_to_closing_them():
    fn = _sql_function("org_coo_orders_guard")
    assert "IF current_user <> 'org_coo' THEN RETURN NEW;" in fn
    # INSERT
    assert "IF TG_OP = 'INSERT' THEN" in fn
    assert "(NEW.id ~ '^CO-[0-9]+$') IS DISTINCT FROM TRUE" in fn
    assert "NEW.taken_by IS DISTINCT FROM 'sompong'" in fn
    assert "NEW.channel IS DISTINCT FROM ('sompong:' || substr(NEW.id, 4))" in fn
    assert "NEW.project_id IS NOT NULL" in fn
    assert "NEW.due_at IS NOT NULL" in fn
    # UPDATE
    assert "(OLD.id ~ '^CO-[0-9]+$') IS DISTINCT FROM TRUE OR OLD.closed_at IS NOT NULL" in fn
    assert "NEW.closed_at IS NULL" in fn
    assert ("(to_jsonb(NEW) - 'closed_at' - 'outcome') IS DISTINCT FROM "
            "(to_jsonb(OLD) - 'closed_at' - 'outcome')") in fn
    assert "SET search_path = pg_catalog" in fn
    flat = _sql_flat()
    assert ("DROP TRIGGER IF EXISTS org_coo_guard ON orders; CREATE TRIGGER org_coo_guard "
            "BEFORE INSERT OR UPDATE ON orders FOR EACH ROW EXECUTE FUNCTION org_coo_orders_guard();") in flat


def test_sql_project_events_guard_holds_org_coo_to_the_close_event_of_its_closed_order():
    fn = _sql_function("org_coo_project_events_guard")
    assert "IF current_user <> 'org_coo' THEN RETURN NEW;" in fn
    assert "NEW.kind IS DISTINCT FROM 'order'" in fn
    assert "(NEW.body ->> 'op') IS DISTINCT FROM 'close'" in fn
    assert "((NEW.body ->> 'id') ~ '^CO-[0-9]+$') IS DISTINCT FROM TRUE" in fn
    assert "(NEW.actor ~ '^COO#[0-9a-f]{8}$') IS DISTINCT FROM TRUE" in fn
    # The order must exist, belong to this project and already be closed (order_close updates first).
    assert ("SELECT 1 FROM public.orders o WHERE o.id = (NEW.body ->> 'id') "
            "AND o.project_id = NEW.project_id AND o.closed_at IS NOT NULL") in fn
    assert "SET search_path = pg_catalog" in fn
    flat = _sql_flat()
    assert ("DROP TRIGGER IF EXISTS org_coo_guard ON project_events; CREATE TRIGGER org_coo_guard "
            "BEFORE INSERT ON project_events FOR EACH ROW EXECUTE FUNCTION org_coo_project_events_guard();") in flat


@pytest.mark.parametrize("session_id", ["abcd1234", "00000000", "f66280fc", "0badc0de"])
def test_sql_event_actor_pattern_matches_the_label_report_to_ceo_writes_for_the_coo(session_id):
    """lib/ceo_report passes identity.label() as the actor; for SomPong that is "COO#<CXO_SESSION_ID>",
    and cxo-claude.sh mints or adopts that id as 8 lowercase hex digits."""
    from tools.agent_transport import Identity
    label = Identity("cxo", "coo", session_id).label()
    assert label == f"COO#{session_id}"
    pattern = re.search(r"NEW\.actor ~ '([^']+)'", _sql_function("org_coo_project_events_guard")).group(1)
    pattern = pattern.replace("$", r"\Z")       # Postgres' $ is end of string; Python's also matches before a final newline
    assert re.search(pattern, label)
    for other in (Identity("cxo", "cto", session_id).label(), Identity("cxo", "project_head", session_id).label(),
                  "COO#ABCD1234", "COO#abcd123", "COO#abcd12345", "COO#abcd123g", "sompong", f"{label}\n"):
        assert not re.search(pattern, other), other


def test_sql_order_mirror_proof_cases_and_privilege_lists():
    sql = (ROOT / "deploy" / "coo-gate" / "org_coo_role.sql").read_text()
    flat = _sql_flat()
    # Section 6 knows the new privileges and the one new readable table.
    want = re.search(r"want text := (.*?);\s*BEGIN", sql, re.S).group(1)
    tokens = set(re.findall(r"[a-z_]+\.[a-z_]+:[A-Z]+", want))
    assert {f"orders.{c}:INSERT" for c in ORDER_INSERT_COLS} <= tokens
    assert {f"orders.{c}:UPDATE" for c in ORDER_UPDATE_COLS} <= tokens
    assert {f"project_events.{c}:INSERT" for c in EVENT_INSERT_COLS} <= tokens
    assert not {t for t in tokens if t.startswith(("orders.", "project_events.")) and t.endswith(":REFERENCES")}
    assert ("'tasks', 'coo_respawn_events', 'c_level_sessions', 'live_hosts', 'live_sessions', 'orders', "
            "'projects', 'milestones', 'session_heartbeats', 'project_events', 'coo_letter_events', 'coo_agy_events')") in flat
    assert "session_heartbeats and project_events, nothing destructive" in flat
    # The behavioural proof: a separate block, so the audit / field-note proof above it is untouched.
    proof = sql.split("DO $orders_proof$")[1].split("$orders_proof$;")[0]
    for case in (
        "A valid CO order, taken and closed",              # accepted
        "A CO order of a project, closed with its event",  # accepted
        "An O- id", "A taken_by other than sompong", "A channel that is not the id",
        "A due date on insert", "A project on insert",
        "An update of a closed CO order", "An update that changes words",
        "An update that does not set closed_at", "An update of an order that is not CO-<n>",
        "A project_events row of another kind", "A close event under another actor", "A take event",
        "A close event for an order that is still open", "A close event for another project''s order",
        "A close event for an order that is not CO-<n>",
    ):
        assert f"('{case}" in proof, case
    assert proof.count(", true,") == 2          # the two accepted cases; everything else is refused
    assert "SET LOCAL ROLE org_coo" in proof
    assert "WHEN SQLSTATE 'ZX001' THEN accepted := true" in proof
    assert "IF NOT switched OR proof_step < proof_last THEN" in proof     # a broken setup step fails the run
    assert "GRANT UPDATE (words) ON public.orders TO org_coo" in proof     # so the trigger, not the grant, refuses
    # Rolled back as the existing cases do: every case ends in the ZX001 raise, never a COMMIT.
    assert "RAISE EXCEPTION USING ERRCODE = 'ZX001'" in proof and "COMMIT" not in proof


def test_respawn_status_and_mcp_tool_roundtrip(monkeypatch):
    assert "respawn_clevel" in coo_mcp_server.TOOL_NAMES
    monkeypatch.setenv("CXO_SESSION_ID", SID)
    monkeypatch.setattr(
        coo_mcp_server,
        "call",
        lambda op, **fields: coo_gate.handle({"op": op, **fields}, 994),
    )
    queued = coo_mcp_server.respawn_clevel("cto", "contabo")
    assert queued["ok"] is True and queued["queued"] is True
    req_id = queued["request_id"]

    pending_status = coo_mcp_server.respawn_status(req_id)
    assert pending_status["ok"] is True and pending_status["done"] is False

    with db_mod.get_conn() as conn:
        db_mod.log_event(
            conn, None, "coo_dispatch", "coo_respawn_done",
            {
                "request_id": req_id,
                "role": "cto",
                "host": "contabo",
                "ok": True,
                "mode": "resume",
                "sid": "f69c4825",
                "uuid": "d405e3e2-1111-2222-3333-a6f2f69c4825",
                "reason": "resume session started in tmux cto-f69c4825",
            },
        )
    done_status = coo_mcp_server.respawn_clevel(request_id=req_id)
    assert done_status["ok"] is True and done_status["done"] is True
    assert done_status["respawn_ok"] is True
    assert done_status["mode"] == "resume"
    assert done_status["sid"] == "f69c4825"
    assert done_status["uuid"] == "d405e3e2-1111-2222-3333-a6f2f69c4825"


@pytest.mark.parametrize("other_session,other_role", [(SID, "cmo"), ("othercoo", "cto")])
def test_respawn_request_id_ignores_interleaved_requests(monkeypatch, other_session, other_role):
    original = db_mod.log_event

    def interleaved(conn, task_id, actor, kind, payload):
        original(conn, task_id, actor, kind, payload)
        original(conn, None, actor, kind,
                 {"role": other_role, "host": "contabo", "by_session": other_session})

    monkeypatch.setattr(db_mod, "log_event", interleaved)
    result = _respawn()
    assert result["ok"] is True
    events = _respawn_events()
    assert len(events) == 2
    assert result["request_id"] == events[0]["id"]


@pytest.mark.parametrize("done_id", [None, 999999])
def test_respawn_status_requires_matching_request_id(done_id):
    result = _respawn()
    payload = {"role": "cto", "host": "contabo", "ok": True}
    if done_id is not None:
        payload["request_id"] = done_id
    with db_mod.get_conn() as conn:
        db_mod.log_event(conn, None, "coo_dispatch", "coo_respawn_done", payload)
    status = coo_gate.op_respawn_status({"request_id": result["request_id"]}, 994)
    assert status["done"] is False


def test_respawn_view_excludes_unrelated_payloads():
    with db_mod.get_conn() as conn:
        db_mod.log_event(conn, None, "test", "private_event", {"private": "secret"})
        assert conn.execute("SELECT * FROM coo_respawn_events").fetchall() == []
    assert "FROM events" not in (ROOT / "runners/cos_gate.py").read_text()


def _respawn_at(now, role):
    try:
        return {"ok": True, **coo_gate.op_respawn_clevel(
            {"op": "respawn_clevel", "session_id": SID, "role": role, "host": "contabo"},
            994, now=now)}
    except coo_gate.Refused as exc:
        return {"ok": False, "error": str(exc)}


# --------------------------------------------------------------------------- audit log (#38)

SQL = ROOT / "deploy" / "coo-gate" / "org_coo_role.sql"
HOOK = ROOT / "scripts" / "coo-audit-hook.py"


def _audit(**over) -> dict:
    req = {"op": "audit_append", "session_id": SID, "tool": "Bash", "input": '{"command": "ls"}', "ok": True}
    req.update(over)
    return coo_gate.handle(req, 994)


def _rows(kind: str) -> list[dict]:
    with db_mod.get_conn() as conn:
        rows = conn.execute("SELECT task_id, actor, payload, ts FROM events WHERE kind=? ORDER BY id", (kind,)).fetchall()
    return [{"task_id": r["task_id"], "actor": r["actor"], "ts": r["ts"], "payload": json.loads(r["payload"])}
            for r in rows]


def test_audit_appends_one_taskless_row_with_exactly_four_keys():
    out = _audit(tool="mcp__org__ask_run", input='{"host": "contabo"}', ok=False)
    assert out == {"ok": True, "recorded": True}
    (row,) = _rows("coo_audit")
    assert row["task_id"] is None and row["actor"] == "coo_gate"
    assert row["payload"] == {"session_id": SID, "tool": "mcp__org__ask_run",
                              "input": '{"host": "contabo"}', "ok": False}


def _fake(*parts: str) -> str:
    """A credential-shaped value built at run time, so no token-shaped literal sits in the repo."""
    return "".join(parts)


REDACT_CASES = [
    (_fake("ghp_", "Ab1" * 13), 'git push https://x:{s}@github.com/o/r'),
    (_fake("sk-", "Zz9" * 15), 'export OPENAI_API_KEY={s} && run'),
    (_fake("sk-ant-", "Qq7" * 15), '{{"env": {{"ANTHROPIC_API_KEY": "{s}"}}}}'),
    ("hunter2 hunter3", '{{"password": "{s}", "user": "u"}}'),
    ("Xq9" * 8, 'curl -H \\"Authorization: Bearer {s}\\" https://api.example/v1'),
    ("Sup3rS3cretPw", 'psql postgresql://org:{s}@db.example:5432/org'),
    ("abc123def456", 'curl "https://api.example/x?access_token={s}&b=1"'),
    (_fake("eyJhbGciOiJI", "UzI1NiJ9.eyJzdWIiOiIx", "MjM0NTY3ODkw.SflKxwRJSMeKKF2QT4"), 'jwt {s} sent'),
    ("dXNlcjpwYXNzd29yZDEyMw==", 'curl -H "Authorization: Basic {s}"'),
    ("Ab3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dE3fG5", 'key is {s} here'),
    ("MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", '-----BEGIN PRIVATE KEY-----\\n{s}\\n-----END PRIVATE KEY----- after'),
]


def test_audit_redacts_what_looks_like_a_credential():
    for secret, text in REDACT_CASES:
        assert _audit(input=text.format(s=secret))["ok"]
        stored = _rows("coo_audit")[-1]["payload"]["input"]
        for piece in secret.split():
            assert piece not in stored, (text, stored)
        assert "<redacted>" in stored or "***" in stored, (text, stored)


def test_audit_keeps_paths_uuids_and_env_references():
    text = ('{"command": "cd /opt/MoonieXHQ/Agents/Core/worktrees/mooniex-agents__developer__task-503505d8 '
            '&& GH_TOKEN=\\"$GH_TOKEN\\" gh pr view d405e3e2-1111-2222-3333-a6f2f69c4825"}')
    assert _audit(input=text)["ok"]
    assert _rows("coo_audit")[0]["payload"]["input"] == text


def test_audit_cuts_to_2000_and_a_secret_on_the_cut_does_not_leak():
    key = _fake("sk-", "Q9" * 20)
    assert _audit(input="a " * 995 + key + " tail")["ok"]
    stored = _rows("coo_audit")[0]["payload"]["input"]
    assert len(stored) == 2000 and "Q9Q9Q9" not in stored
    assert _audit(input="y" * 5000)["ok"] and len(_rows("coo_audit")[1]["payload"]["input"]) == 2000


def test_audit_survives_a_nul_and_a_lone_surrogate():
    """Postgres refuses both in a jsonb string, which would otherwise be a way to skip the log."""
    assert _audit(input="a\x00b \ud800 c")["ok"]
    stored = _rows("coo_audit")[0]["payload"]["input"]
    assert stored == "ab ? c"
    stored.encode("utf-8")


def test_audit_cuts_a_long_tool_name_instead_of_losing_the_row():
    assert _audit(tool="t" * 150)["ok"]
    assert _rows("coo_audit")[0]["payload"]["tool"] == "t" * 100


AUDIT_REFUSALS = [
    ({"extra": 1}, "unexpected: extra"),
    ({"input": {"command": "ls"}}, "input must be a string"),
    ({"input": None}, "input must be a string"),
    ({"ok": "yes"}, "ok must be true or false"),
    ({"ok": 1}, "ok must be true or false"),
    ({"tool": ""}, "tool is required"),
    ({"tool": "\x00"}, "tool is required"),
    ({"tool": 5}, "tool is required"),
    ({"session_id": "nosuchsession"}, "not a coo session"),
    ({"session_id": ""}, "session_id is required"),
]


def test_audit_refuses_a_bad_request_and_writes_nothing():
    for over, why in AUDIT_REFUSALS:
        out = _audit(**over)
        assert out["ok"] is False and why in out["error"], (over, out)
    assert _rows("coo_audit") == []


def test_audit_refuses_a_session_that_is_not_coo():
    db_mod.register_cxo_session("cto", "ctoabc12", "contabo")
    assert "not a coo session" in _audit(session_id="ctoabc12")["error"]
    assert _rows("coo_audit") == []


def test_audit_cap_is_600_per_session_per_hour(monkeypatch):
    assert coo_gate.AUDIT_MAX_PER_HOUR == 600 and coo_gate.RATE_WINDOW_S == 3600
    monkeypatch.setattr(coo_gate, "AUDIT_MAX_PER_HOUR", 5)   # same code path, without 600 writes
    db_mod.register_cxo_session("coo", "coo-other", "contabo")
    req = {"op": "audit_append", "session_id": SID, "tool": "Bash", "input": "{}", "ok": True}
    t0 = time.time() - 60       # handle() below reads the real clock: stay inside the same hour
    for i in range(5):
        coo_gate.op_audit_append(req, 994, now=t0 + i)
    with pytest.raises(coo_gate.Refused) as refused:
        coo_gate.op_audit_append(req, 994, now=t0 + 10)
    assert str(refused.value) == "audit rate cap: at most 5 rows per session per hour"
    handled = coo_gate.handle(req, 994)
    assert handled["ok"] is False and "audit rate cap" in handled["error"]
    coo_gate.op_audit_append({**req, "session_id": "coo-other"}, 994, now=t0 + 10)   # another session
    coo_gate.op_audit_append(req, 994, now=t0 + 3600)   # the first row has aged out
    assert len(_rows("coo_audit")) == 7


def test_audit_refusals_do_not_use_up_the_cap(monkeypatch):
    monkeypatch.setattr(coo_gate, "AUDIT_MAX_PER_HOUR", 2)
    for _ in range(5):
        assert _audit(ok="maybe")["ok"] is False
    assert _audit()["ok"] and _audit()["ok"] and _audit()["ok"] is False


# --------------------------------------------------------------------------- the PostToolUse hook

@pytest.fixture
def gate_sock(tmp_path):
    """A real unix socket served by coo_gate.serve_one on this test's ledger."""
    path = str(tmp_path / "g.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(8)
    srv.settimeout(0.2)
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                try:
                    coo_gate.serve_one(conn, frozenset({os.getuid()}))
                except OSError:
                    pass

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    yield path
    stop.set()
    t.join(2)
    srv.close()


def _hook(stdin: str, sock: str, session: str | None = None, timeout: float = 15):
    env = {"PATH": os.environ.get("PATH", ""), "COO_GATE_SOCKET": sock}
    if session:
        env["CXO_SESSION_ID"] = session
    t0 = time.monotonic()
    done = subprocess.run([sys.executable, "-I", str(HOOK)], input=stdin, env=env,
                          capture_output=True, text=True, timeout=timeout)
    return done, time.monotonic() - t0


def _event(**over) -> str:
    ev = {"session_id": "claude-uuid-1", "hook_event_name": "PostToolUse", "tool_name": "Bash",
          "tool_input": {"command": "ls /tmp"}, "tool_response": {"stdout": "x", "interrupted": False}}
    ev.update(over)
    return json.dumps(ev)


def test_hook_writes_the_audit_row_through_the_gate(gate_sock):
    done, _ = _hook(_event(), gate_sock, session=SID)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    (row,) = _rows("coo_audit")
    assert row["payload"] == {"session_id": SID, "tool": "Bash", "input": '{"command": "ls /tmp"}', "ok": True}


def test_hook_takes_the_hook_session_id_when_the_env_has_none(gate_sock):
    done, _ = _hook(_event(session_id=SID), gate_sock)
    assert done.returncode == 0
    assert _rows("coo_audit")[0]["payload"]["session_id"] == SID


def test_hook_env_session_wins_over_the_hook_session_id(gate_sock):
    _hook(_event(session_id="somebody-else"), gate_sock, session=SID)
    assert [r["payload"]["session_id"] for r in _rows("coo_audit")] == [SID]


@pytest.mark.parametrize("over", [
    {"hook_event_name": "PostToolUseFailure"},
    {"tool_response": {"is_error": True}},
    {"tool_response": {"error": "boom"}},
    {"tool_response": {"success": False}},
])
def test_hook_records_a_failed_call_as_ok_false(gate_sock, over):
    _hook(_event(**over), gate_sock, session=SID)
    assert _rows("coo_audit")[0]["payload"]["ok"] is False


def test_hook_cuts_a_huge_input_to_fit_one_request(gate_sock):
    big = {"file_path": "/tmp/x", "content": "z" * 500_000}
    done, _ = _hook(_event(tool_name="Write", tool_input=big), gate_sock, session=SID)
    assert done.returncode == 0
    (row,) = _rows("coo_audit")
    assert row["payload"]["tool"] == "Write" and len(row["payload"]["input"]) == 2000


def test_hook_fails_open_on_junk_input(gate_sock):
    for stdin in ("", "not json", "[]", "null", '{"tool_input": {}}', '{"tool_name": 5}'):
        done, _ = _hook(stdin, gate_sock, session=SID)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", ""), stdin
    assert _rows("coo_audit") == []


def test_hook_fails_open_with_no_gate(tmp_path):
    done, took = _hook(_event(), str(tmp_path / "missing.sock"), session=SID)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert took < 5


def test_hook_fails_open_when_the_gate_refuses(gate_sock):
    done, _ = _hook(_event(), gate_sock, session="nosuchsession")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert _rows("coo_audit") == []


def test_hook_gives_up_after_two_seconds_on_a_gate_that_never_answers(tmp_path):
    path = str(tmp_path / "hung.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)       # accepts the connection in the kernel and never reads or answers
    try:
        done, took = _hook(_event(), path, session=SID)
    finally:
        srv.close()
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert 1.5 < took < 4.5, took


def test_hook_gives_up_after_two_seconds_when_stdin_never_closes(tmp_path):
    env = {"PATH": os.environ.get("PATH", ""), "COO_GATE_SOCKET": str(tmp_path / "none.sock")}
    t0 = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-I", str(HOOK)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        proc.wait(timeout=6)          # stdin stays open (communicate() would close it): only the alarm ends this
        took = time.monotonic() - t0
        out, err = proc.stdout.read(), proc.stderr.read()
    finally:
        proc.kill()
        for f in (proc.stdin, proc.stdout, proc.stderr):
            f.close()
    assert (proc.returncode, out, err) == (0, b"", b"")
    assert 1.5 < took < 4.5


def test_hook_and_gate_agree_on_the_limits():
    import importlib.util
    spec = importlib.util.spec_from_file_location("coo_audit_hook", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    assert hook.MAX_AUDIT_TOOL == coo_gate.MAX_AUDIT_TOOL
    assert coo_gate.MAX_AUDIT_INPUT <= hook.SEND_INPUT_CHARS < coo_gate.MAX_REQUEST_BYTES // 4
    assert hook.DEFAULT_SOCKET == coo_gate.DEFAULT_SOCKET


# --------------------------------------------------------------------------- field notes (#24b)

@pytest.fixture
def skills(tmp_path, monkeypatch):
    d = tmp_path / "skills"
    for name in ("ALL_Rules_Approvals", "CTO_Gate_MergeChecklist", "abc"):
        (d / name).mkdir(parents=True)
    (d / "a_file").write_text("not a skill")
    monkeypatch.setattr(coo_gate, "SKILLS_DIR", d)
    return d


def _note(**over) -> dict:
    req = {"op": "field_note", "session_id": SID, "skill": "ALL_Rules_Approvals", "tag": "MISSING",
           "text": "it never says a card expires after 24 h"}
    req.update(over)
    return coo_gate.handle(req, 994)


def test_field_note_default_skills_dir_is_this_repos():
    assert coo_gate.SKILLS_DIR == ROOT / ".claude" / "skills" and coo_gate.SKILLS_DIR.is_dir()


def test_field_note_writes_one_taskless_row_per_tag(skills):
    for tag in ("MISSING", "WRONG", "COSTLY", "CONFIRMED"):
        out = _note(tag=tag)
        assert out == {"ok": True, "recorded": True, "skill": "ALL_Rules_Approvals", "tag": tag}
    rows = _rows("coo_field_note")
    assert [r["payload"]["tag"] for r in rows] == ["MISSING", "WRONG", "COSTLY", "CONFIRMED"]
    assert all(r["task_id"] is None and r["actor"] == "coo_gate" for r in rows)
    assert rows[0]["payload"] == {"session_id": SID, "skill": "ALL_Rules_Approvals", "tag": "MISSING",
                                  "text": "it never says a card expires after 24 h"}


NOTE_REFUSALS = [
    ({"skill": "../etc"}, "skill must match"),
    ({"skill": "ab"}, "skill must match"),
    ({"skill": "a" * 81}, "skill must match"),
    ({"skill": "ALL_Rules_Approvals\n"}, "skill must match"),
    ({"skill": "ALL Rules"}, "skill must match"),
    ({"skill": "..."}, "skill must match"),
    ({"skill": ".hidden-dir"}, "skill must match"),
    ({"skill": None}, "skill must match"),
    ({"skill": "Nonexistent_Skill"}, "not a directory under .claude/skills"),
    ({"skill": "a_file"}, "not a directory under .claude/skills"),
    ({"tag": "OTHER"}, "tag must be one of"),
    ({"tag": "missing"}, "tag must be one of"),
    ({"tag": None}, "tag must be one of"),
    ({"text": "two\nlines"}, "single line"),
    ({"text": "carriage\rreturn inside"}, "single line"),
    ({"text": "x" * 601}, "longer than 600"),
    ({"text": ""}, "text is required"),
    ({"text": "\x00"}, "single line"),
    ({"text": 5}, "text is required"),
    ({"extra": "x"}, "unexpected: extra"),
    ({"session_id": "nosuchsession"}, "not a coo session"),
]


def test_field_note_refuses_a_bad_request_and_writes_nothing(skills):
    for over, why in NOTE_REFUSALS:
        out = _note(**over)
        assert out["ok"] is False and why in out["error"], (over, out)
    assert _rows("coo_field_note") == []


def test_field_note_takes_a_600_character_line(skills):
    assert _note(text="y" * 600)["ok"]
    assert len(_rows("coo_field_note")[0]["payload"]["text"]) == 600


def test_field_note_masks_a_credential_in_the_text(skills):
    key = _fake("ghp_", "Ab1" * 13)
    assert _note(text=f"the skill told me to put {key} in the card")["ok"]
    assert key not in _rows("coo_field_note")[0]["payload"]["text"]


def test_field_note_cap_is_per_session_per_hour(skills, monkeypatch):
    assert coo_gate.FIELD_NOTE_MAX_PER_HOUR == 30
    req = {"op": "field_note", "session_id": SID, "skill": "abc", "tag": "WRONG", "text": "t"}
    monkeypatch.setattr(coo_gate, "FIELD_NOTE_MAX_PER_HOUR", 2)
    coo_gate.op_field_note(req, 994, now=10.0)
    coo_gate.op_field_note(req, 994, now=11.0)
    with pytest.raises(coo_gate.Refused, match="field note rate cap: at most 2 per session per hour"):
        coo_gate.op_field_note(req, 994, now=12.0)
    # the audit cap and the note cap do not share a counter
    assert _audit()["ok"]


def test_gate_serves_the_two_new_ops_and_no_others_were_added():
    assert {"audit_append", "field_note", "clevel_letter", "letter_status"} <= set(coo_gate.OPS)
    assert set(coo_gate.OPS) == {"ping", "set_charter", "create_task", "delegate_task", "get_task",
                                 "list_tasks", "close_task", "live_sessions", "respawn_clevel",
                                 "respawn_status", "clevel_letter", "letter_status",
                                 "agy_list", "agy_send", "agy_status",
                                 "audit_append", "field_note",
                                 "order_open", "order_close", "portfolio"}


# --------------------------------------------------------------------------- the reader

def _put_note(ts: str, text: str, skill="ALL_Rules_Approvals", tag="WRONG") -> None:
    with db_mod.get_conn() as conn:
        conn.execute("INSERT INTO events (task_id, actor, kind, payload, ts) VALUES (NULL, 'coo_gate', 'coo_field_note', ?, ?)",
                     (json.dumps({"session_id": SID, "skill": skill, "tag": tag, "text": text}), ts))


def test_reader_prints_skill_tag_ts_text_oldest_first(capsys):
    _put_note("2026-10-26T10:00:00+00:00", "first")
    _put_note("2026-10-27T10:00:00+00:00", "second", skill="CTO_Gate_MergeChecklist", tag="COSTLY")
    assert coo_field_notes.main(["list"]) == 0
    cap = capsys.readouterr()
    assert cap.out.splitlines() == [
        "ALL_Rules_Approvals · WRONG · 2026-10-26T10:00:00+00:00 · first",
        "CTO_Gate_MergeChecklist · COSTLY · 2026-10-27T10:00:00+00:00 · second"]
    assert cap.err.strip() == "2 field note(s)"


@pytest.mark.parametrize("since,lines", [
    ("2026-10-27", ["second"]),
    ("2026-10-27T10:00:00Z", ["second"]),
    ("2026-10-27T17:00:00+07:00", ["second"]),      # the same instant, written in Thai time
    ("2026-10-27T10:00:01Z", []),
    ("2026-01-01", ["first", "second"]),
])
def test_reader_since_filters_on_the_instant(capsys, since, lines):
    _put_note("2026-10-26T10:00:00+00:00", "first")
    _put_note("2026-10-27T10:00:00+00:00", "second")
    assert coo_field_notes.main(["list", "--since", since]) == 0
    assert [l.rsplit(" · ", 1)[1] for l in capsys.readouterr().out.splitlines()] == lines


def test_reader_rejects_a_bad_since():
    with pytest.raises(SystemExit):
        coo_field_notes.main(["list", "--since", "yesterday"])


def test_reader_strips_control_characters_from_what_the_coo_wrote(capsys):
    _put_note("2026-10-27T10:00:00+00:00", "a\x1b[31mred\x1b[0m\nfake   line\x07")
    coo_field_notes.main(["list"])
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and " " not in out
    assert len(out.splitlines()) == 1


def test_reader_tolerates_a_row_it_cannot_parse(capsys):
    with db_mod.get_conn() as conn:
        conn.execute("INSERT INTO events (task_id, actor, kind, payload, ts) VALUES (NULL, 'x', 'coo_field_note', 'not json', '2026-10-27T10:00:00+00:00')")
    assert coo_field_notes.main(["list"]) == 0
    assert capsys.readouterr().out.strip() == "·  · 2026-10-27T10:00:00+00:00 ·"


def test_a_note_filed_through_the_gate_is_readable(skills, capsys):
    assert _note(tag="COSTLY", text="lost 20 minutes to the cwd guard")["ok"]
    coo_field_notes.main(["list"])
    line = capsys.readouterr().out.strip()
    assert line.startswith("ALL_Rules_Approvals · COSTLY · 20") and line.endswith(" · lost 20 minutes to the cwd guard")


# --------------------------------------------------------------------------- the SQL guard for both kinds

def _sql_block(kind: str) -> str:
    sql = SQL.read_text()
    start = sql.index(f"IF NEW.kind = '{kind}' THEN")
    return sql[start:sql.index("RETURN NEW;", start)]


def test_sql_audit_block_matches_the_gate():
    b = _sql_block("coo_audit")
    assert "NEW.task_id IS NOT NULL OR NEW.actor IS DISTINCT FROM 'coo_gate'" in b
    assert "ARRAY['input', 'ok', 'session_id', 'tool']" in b
    for field, kind in (("session_id", "string"), ("tool", "string"), ("input", "string"), ("ok", "boolean")):
        assert f"jsonb_typeof(NEW.payload::jsonb -> '{field}') IS DISTINCT FROM '{kind}'" in b
    assert f"->> 'input'), 2001) > {coo_gate.MAX_AUDIT_INPUT}" in b
    assert f"->> 'tool'), 0) NOT BETWEEN 1 AND {coo_gate.MAX_AUDIT_TOOL}" in b
    assert "->> 'session_id'), 0) NOT BETWEEN 1 AND 64" in b


def test_sql_field_note_block_matches_the_gate():
    b = _sql_block("coo_field_note")
    assert "NEW.task_id IS NOT NULL OR NEW.actor IS DISTINCT FROM 'coo_gate'" in b
    assert "ARRAY['session_id', 'skill', 'tag', 'text']" in b
    for field in ("session_id", "skill", "tag", "text"):
        assert f"jsonb_typeof(NEW.payload::jsonb -> '{field}') IS DISTINCT FROM 'string'" in b
    m = re.search(r"\(NEW\.payload::jsonb ->> 'tag'\) IN \(([^)]*)\)", b)
    assert m and tuple(re.findall(r"'([A-Z]+)'", m.group(1))) == coo_gate.FIELD_NOTE_TAGS
    m = re.search(r"'\^(\[[^']*\]\{3,80\})\$'", b)
    assert m and m.group(1).replace("\\", "") == coo_gate.SKILL_NAME.pattern.replace("\\", "")
    assert f"->> 'text'), 0) NOT BETWEEN 1 AND {coo_gate.MAX_FIELD_NOTE}" in b
    assert "position(E'\\n' IN" in b and "position(E'\\r' IN" in b


def test_sql_grants_and_privilege_list_are_unchanged_by_the_two_kinds():
    sql = SQL.read_text()
    assert sql.count("ON events TO org_coo") == 1                      # the one INSERT grant, no SELECT
    assert "GRANT INSERT (task_id, actor, kind, payload, ts) ON events TO org_coo;" in sql
    assert "coo_audit" not in sql.split("CREATE OR REPLACE VIEW coo_respawn_events")[1].split("GRANT SELECT ON coo_respawn_events")[0]
    assert "('coo_audit'" not in sql.split("-- 5. Row guards")[0]
    assert "events.payload:INSERT" in sql and "events.id" not in sql.split("want text :=")[1].split(";")[0]
    # section 6 proves both directions for both kinds
    proof = sql.split("FOR proof_kind")[1].split("END LOOP")[0]
    for kind in ("coo_audit", "coo_field_note"):
        assert proof.count(f"('{kind}', 'coo_gate',") == 2 and proof.count(f"('{kind}', 'someone_else',") == 1
    assert "true)" in proof and "false)" in proof


# --------------------------------------------------------------------------- order_open / order_close (ProjectTrack P6)
# The gate's SQL lives in the hub; here the real lib/portfolio runs against p1's in-memory `orders`
# table and the session check against the tmp ledger, so no Postgres is needed. The role guard that
# backs these two ops is in org_coo_role.sql and tests/test_coo_orders_pg.py.

OSID, OSID2 = "c0de0001", "c0de0002"        # coo sessions whose ids are 8 lowercase hex, as COO#<sid> needs
ORDER_ID_RE = re.compile(r"^O-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}$")


@pytest.fixture
def orders(store):
    for sid in (OSID, OSID2):
        db_mod.register_cxo_session("coo", sid, "contabo")
    return store


def _open(n=7, words="ship the film by friday", sid=OSID, **extra) -> dict:
    return coo_gate.handle({"op": "order_open", "session_id": sid, "n": n, "words": words, **extra}, 994)


def _close(order_id, outcome="done: film shipped", sid=OSID, **extra) -> dict:
    return coo_gate.handle({"op": "order_close", "session_id": sid, "order_id": order_id,
                            "outcome": outcome, **extra}, 994)


def _order_rows(store) -> list[dict]:
    return [dict(r) for r in store.execute("SELECT * FROM orders ORDER BY id").fetchall()]


def test_order_channel_accepts_coo_n_and_nothing_wider(orders):
    assert ORDER_ID_RE.match(pf.order_take("x", "coo:123456", actor="COO#c0de0001", now=T))
    for bad in ("coo:", "coo:x", "coo:1234567", "coo:-1", "coo:1:2", "COO:1", "relay"):
        with pytest.raises(pf.PortfolioError, match="channel must be"):
            pf.order_take("x", bad, actor="COO#c0de0001", now=T)


def test_order_open_records_a_coo_order_with_no_project_and_no_due(orders):
    out = _open()
    assert out["ok"] and out["existing"] is False and ORDER_ID_RE.match(out["order_id"]), out
    (row,) = _order_rows(orders)
    assert (row["id"], row["words"], row["channel"], row["taken_by"]) == (
        out["order_id"], "ship the film by friday", "coo:7", f"COO#{OSID}")
    assert (row["project_id"], row["due_at"], row["due_set_by"], row["closed_at"], row["outcome"]) == (
        None, None, None, None, None)


@pytest.mark.parametrize("due,stored", [("2026-10-30T17:00:00+07:00", "2026-10-30T10:00:00Z"),
                                        ("2026-10-30T10:00:00Z", "2026-10-30T10:00:00Z")])
def test_order_open_with_a_due_date_is_the_ceos_date(orders, due, stored):
    assert _open(due_at=due)["ok"]
    (row,) = _order_rows(orders)
    assert (row["due_at"], row["due_set_by"]) == (stored, "ceo")


def test_order_open_null_due_is_no_due(orders):
    assert _open(due_at=None)["ok"]
    assert [(r["due_at"], r["due_set_by"]) for r in _order_rows(orders)] == [(None, None)]


def test_order_open_again_for_the_same_n_returns_the_open_order_and_writes_nothing(orders):
    first = _open()
    again = _open(words="a different sentence", due_at="2026-10-30T17:00:00+07:00")
    from_other_coo = _open(sid=OSID2)
    assert again == {"ok": True, "order_id": first["order_id"], "existing": True}
    assert from_other_coo == again                      # any COO session's open order for coo:<n> counts
    (row,) = _order_rows(orders)
    assert (row["words"], row["due_at"], row["due_set_by"]) == ("ship the film by friday", None, None)
    assert _open(n=8)["order_id"] != first["order_id"] and len(_order_rows(orders)) == 2


def test_order_open_after_a_close_starts_a_new_order(orders):
    first = _open()
    assert _close(first["order_id"])["ok"]
    second = _open()
    assert second["ok"] and second["existing"] is False and second["order_id"] != first["order_id"]


def test_order_open_ignores_a_non_coo_order_on_the_same_channel(orders):
    # taken_by is not COO#...: it is not the COO's order, so a COO open must not return (or adopt) it
    pf.order_take("someone else's", "coo:7", actor="sompong", now=T)
    out = _open()
    assert out["ok"] and out["existing"] is False
    assert sorted(r["taken_by"] for r in _order_rows(orders)) == [f"COO#{OSID}", "sompong"]


@pytest.mark.parametrize("fields", [
    {"n": 0}, {"n": 1_000_000}, {"n": -3}, {"n": "7"}, {"n": 7.0}, {"n": True}, {"n": None},
    {"due_at": "tomorrow"}, {"due_at": "2026-10-30T17:00:00"}, {"due_at": "2026-10-30"},
    {"due_at": ""}, {"due_at": 20261030}, {"due_at": ["2026-10-30T17:00:00+07:00"]},
    {"words": ""}, {"words": "   "}, {"words": "x" * 2001}, {"words": 7}, {"words": None},
    {"project_id": "p"}, {"channel": "coo:7"}, {"due_set_by": "ceo"}, {"taken_by": "COO#c0de0001"},
    {"session_id": "cootest1"}, {"session_id": "C0DE0001"}, {"session_id": "c0de00011"}, {"session_id": ""},
])
def test_order_open_refuses_a_bad_request_and_writes_nothing(orders, fields):
    req = {"op": "order_open", "session_id": OSID, "n": 7, "words": "w", **fields}
    out = coo_gate.handle(req, 994)
    assert out["ok"] is False and out["error"], out
    assert _order_rows(orders) == []


def test_order_open_takes_the_longest_words_and_the_last_row(orders):
    assert _open(n=999_999, words="w" * 2000)["ok"]
    assert [r["channel"] for r in _order_rows(orders)] == ["coo:999999"]


def test_order_open_refuses_a_session_that_is_not_coo(orders):
    db_mod.register_cxo_session("cto", "ab12cd34", "contabo")
    for sid in ("ab12cd34", "deadbeef"):                # a C-level session, and one the hub never saw
        out = _open(sid=sid)
        assert out["ok"] is False and "not a coo session" in out["error"]
    assert _order_rows(orders) == []


def test_order_close_closes_an_order_a_coo_opened(orders):
    oid = _open()["order_id"]
    out = _close(oid, sid=OSID2)                        # closing needs a COO session, not the same one
    assert out["ok"] and out["order_id"] == oid and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out["closed_at"])
    (row,) = _order_rows(orders)
    assert (row["closed_at"], row["outcome"], row["words"]) == (out["closed_at"], "done: film shipped",
                                                               "ship the film by friday")


def test_order_close_of_a_linked_order_files_the_project_event_as_the_closing_coo(orders):
    project()
    oid = _open()["order_id"]
    pf.order_link(oid, "p", actor=ACTOR, now=T)
    assert _close(oid)["ok"]
    (event,) = orders.execute("SELECT actor, body FROM project_events WHERE kind='order' AND body LIKE '%close%'").fetchall()
    assert event["actor"] == f"COO#{OSID}"
    assert json.loads(event["body"]) == {"op": "close", "id": oid, "outcome": "done: film shipped"}


@pytest.mark.parametrize("taken_by", ["sompong", "cto-abcdef12", "CTO#c34459eb", "COO#c0de001", "COO#C0DE0001", "coo#c0de0001"])
def test_order_close_refuses_an_order_no_coo_session_took(orders, taken_by):
    oid = pf.order_take("not the COO's", "sompong:5", actor=taken_by, now=T)
    out = _close(oid)
    assert out == {"ok": False, "error": f"no open COS order {oid}"}
    assert [r["closed_at"] for r in _order_rows(orders)] == [None]


def test_order_close_gives_the_same_answer_for_a_missing_order_and_a_closed_foreign_one(orders):
    foreign = pf.order_take("x", "sompong:5", actor="sompong", now=T)
    pf.order_close(foreign, "done", actor="sompong", now=T)
    for oid in (foreign, "O-20261027-1403-ab12"):
        assert _close(oid) == {"ok": False, "error": f"no open COS order {oid}"}


def test_order_close_twice_is_refused_and_keeps_the_first_outcome(orders):
    oid = _open()["order_id"]
    assert _close(oid, "first")["ok"]
    again = _close(oid, "second")
    assert again == {"ok": False, "error": f"order {oid} is already closed"}
    assert [r["outcome"] for r in _order_rows(orders)] == ["first"]


@pytest.mark.parametrize("fields", [
    {"order_id": "CO-7"}, {"order_id": "O-20261027-1403-AB12"}, {"order_id": "O-20261027-1403-ab1"},
    {"order_id": "O-20261027-1403-ab12\n"}, {"order_id": " O-20261027-1403-ab12"}, {"order_id": None},
    {"order_id": 7}, {"outcome": ""}, {"outcome": "x" * 501}, {"outcome": None},
    {"project_id": "p"}, {"closed_at": "2026-10-30T10:00:00Z"}, {"taken_by": "sompong"},
    {"session_id": "cootest1"}, {"session_id": "C0DE0001"},
])
def test_order_close_refuses_a_bad_request_and_closes_nothing(orders, fields):
    oid = _open()["order_id"]
    req = {"op": "order_close", "session_id": OSID, "order_id": oid, "outcome": "done", **fields}
    out = coo_gate.handle(req, 994)
    assert out["ok"] is False and out["error"], out
    assert [r["closed_at"] for r in _order_rows(orders)] == [None]


def test_order_close_refuses_a_session_that_is_not_coo(orders):
    oid = _open()["order_id"]
    db_mod.register_cxo_session("cto", "ab12cd34", "contabo")
    for sid in ("ab12cd34", "deadbeef"):
        out = _close(oid, sid=sid)
        assert out["ok"] is False and "not a coo session" in out["error"]
    assert [r["closed_at"] for r in _order_rows(orders)] == [None]


def test_order_ops_roundtrip_through_the_mcp_tools(orders, monkeypatch):
    monkeypatch.setenv("CXO_SESSION_ID", OSID)
    monkeypatch.setattr(coo_mcp_server, "call", lambda op, **fields: coo_gate.handle({"op": op, **fields}, 994))
    opened = coo_mcp_server.order_open(7, "ship the film", "2026-10-30T17:00:00+07:00")
    assert opened["ok"] and opened["existing"] is False
    assert coo_mcp_server.order_open(7, "ship the film")["existing"] is True
    assert coo_mcp_server.order_close(opened["order_id"], "shipped")["ok"]
    assert coo_mcp_server.order_close(opened["order_id"], "shipped")["ok"] is False


# --------------------------------------------------------------------------- portfolio (the Project Monitor read)
# CEO 2026-10-27: SomPong reads the rows Console /portfolio shows. The real lib/portfolio runs against p1's
# in-memory hub with the clock frozen, so no Postgres is needed. The grants it needs are read from the role
# file below, and on a real Postgres, as org_coo, in tests/test_coo_orders_pg.py.

NOW = T + timedelta(hours=1)               # T is p1's 2026-10-26 12:00Z
LEAKS = ("db.internal", "100.64", "s3cret", "postgresql://", "org_coo", "5432", "ORG_DB_URL")


@pytest.fixture
def board(store, monkeypatch):
    """Three projects at a frozen clock: a finite one at 50%, a loop on its first round, a parked one."""
    orig = pf._utc
    monkeypatch.setattr(pf, "_utc", lambda now=None: orig(now) if now is not None else NOW)
    kw = {"actor": ACTOR, "now": T}
    pf.open_project("alpha", "Alpha film", "cmo", stage="active", due_at=T + timedelta(days=3), due_set_by="ceo", **kw)
    pf.milestone_add("alpha", "script", due_at=T + timedelta(days=1), **kw)
    pf.milestone_add("alpha", "cut", due_at=T + timedelta(days=2), **kw)
    pf.milestone_done("alpha", 1, "sha abc1234", **kw)
    pf.set_plan("alpha", next_step="record  the\nvoice", next_owner="cmo", **kw)
    pf.open_project("beta", "Beta loop", "cgo", stage="active", kind="loop", cadence_h=24, **kw)
    pf.beat("beta", "episode 1", **kw)
    pf.open_project("gamma", "Gamma shelf", "cto", stage="active", **kw)
    pf.park("gamma", **kw)
    return store


def _portfolio(sid=SID, **extra) -> dict:
    return coo_gate.handle({"op": "portfolio", "session_id": sid, **extra}, 994)


def test_portfolio_op_is_served_and_listed():
    assert "portfolio" in coo_gate.OPS and "portfolio" in coo_mcp_server.TOOL_NAMES
    assert "portfolio" in coo_gate.handle({"op": "nope"}, 994)["error"]          # the unknown-op answer lists it


def test_portfolio_returns_the_payload_console_gets_and_one_line_per_project(board):
    out = _portfolio()
    assert out["ok"] is True and set(out) == {"ok", "payload", "text"}
    # The same call that feeds Console (tools/portfolio_push), so the same rows and the same %.
    assert out["payload"] == json.loads(json.dumps(portfolio_push.build_payload()))
    assert [(r["id"], r["pct"], r["state"]) for r in out["payload"]["projects"]] == [
        ("alpha", 50, "stalled"), ("beta", 0, "stalled"), ("gamma", 0, "parked")]
    assert out["text"] == [
        "Alpha film · cmo · 50% · stalled · record the voice · 2026-10-28T12:00:00Z",
        "Beta loop · cgo · 0% (รอบที่ 1) · stalled · — · 2026-10-27T12:00:00Z",
        "Gamma shelf · cto · 0% · parked · — · —",
    ]
    assert all("\n" not in line for line in out["text"])


def test_portfolio_with_no_projects_is_an_empty_list_not_an_error(store):
    out = _portfolio()
    assert out["ok"] is True and out["text"] == [] and out["payload"]["projects"] == []


def test_portfolio_refuses_a_session_that_is_not_coo_and_builds_nothing(board, monkeypatch):
    monkeypatch.setattr(portfolio_push, "build_payload", lambda: pytest.fail("built for a non-coo session"))
    db_mod.register_cxo_session("cto", "ctoabc12", "contabo")
    for sid in ("ctoabc12", "deadbeef"):
        out = _portfolio(sid)
        assert out["ok"] is False and "not a coo session" in out["error"]


@pytest.mark.parametrize("fields", [{"session_id": None}, {"session_id": ""}, {"session_id": "x" * 65},
                                    {"all": True}, {"limit": 5}, {"project": "alpha"}])
def test_portfolio_refuses_a_bad_request_and_builds_nothing(board, monkeypatch, fields):
    monkeypatch.setattr(portfolio_push, "build_payload", lambda: pytest.fail("built for a bad request"))
    out = coo_gate.handle({"op": "portfolio", "session_id": SID, **fields}, 994)
    assert out["ok"] is False and out["error"]
    assert coo_gate.handle({"op": "portfolio"}, 994)["ok"] is False             # no session_id at all


def test_portfolio_is_read_only_it_issues_only_selects_and_changes_no_row(board, monkeypatch):
    seen = []

    class Spy:
        def execute(self, sql, params=()):
            seen.append(sql)
            return board.execute(sql, params)

    @contextlib.contextmanager
    def tx(conn=None):
        yield conn or Spy()

    tables = ("projects", "milestones", "project_events", "orders", "session_heartbeats", "tasks")

    def counts():
        return [board.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables]

    before = counts()
    monkeypatch.setattr(pf, "_tx", tx)
    assert _portfolio()["ok"] is True
    assert seen and all(q.lstrip().upper().startswith("SELECT") for q in seen), seen
    assert not [q for q in seen if "FOR UPDATE" in q.upper()]
    assert counts() == before


@pytest.mark.parametrize("exc", [
    RuntimeError('connection to server at "db.internal.example" (100.64.0.9), port 5432 failed: FATAL: password '
                 'authentication failed for user "org_coo" ' + _fake("postgresql", "://org_coo:", "s3cret", "@db.internal.example:5432/org")),
    OSError("[Errno 111] Connection refused 100.64.0.9:5432"),
    pf.PortfolioError("the portfolio lives in the hub: ORG_DB_URL is unset"),
])
@pytest.mark.parametrize("where", ["session check", "payload"])
def test_portfolio_hub_down_is_a_plain_error_without_host_url_or_secret(board, monkeypatch, caplog, exc, where):
    def boom(*args):
        raise exc

    if where == "session check":                       # the first hub touch of the op
        monkeypatch.setattr(coo_gate, "_coo_session", boom)
    else:
        monkeypatch.setattr(portfolio_push, "build_payload", boom)
    with caplog.at_level("DEBUG", logger="coo_gate"):
        out = _portfolio()
    assert out == {"ok": False, "error": f"the portfolio could not be read from the hub ({type(exc).__name__})"}
    blob = json.dumps(out) + caplog.text
    assert not [leak for leak in LEAKS if leak in blob], blob


def test_portfolio_hub_error_names_the_cause_class_only(board, monkeypatch):
    err = RuntimeError("wrapper at db.internal.example")
    err.__cause__ = OSError("100.64.0.9 refused")
    monkeypatch.setattr(portfolio_push, "build_payload", lambda: (_ for _ in ()).throw(err))
    assert _portfolio() == {"ok": False, "error": "the portfolio could not be read from the hub (OSError)"}


def test_portfolio_round_trips_through_the_socket_and_the_cli(board, gate_sock, monkeypatch, capsys):
    """The done-when: `coo_mcp_server --cli portfolio` over the real socket prints the rows the gate built.
    The payload is built here, on this thread (p1's in-memory hub is single-thread); the socket, the uid
    check, the session check, the op and the CLI are all real."""
    payload = portfolio_push.build_payload()
    monkeypatch.setattr(portfolio_push, "build_payload", lambda: payload)
    monkeypatch.setattr(coo_mcp_server, "SOCKET_PATH", gate_sock)
    monkeypatch.setenv("CXO_SESSION_ID", SID)
    assert coo_mcp_server._cli(["portfolio"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3 and lines[0].startswith("Alpha film · cmo · 50% · ")
    assert coo_mcp_server._cli(["portfolio", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["payload"] == json.loads(json.dumps(payload))
    monkeypatch.setenv("CXO_SESSION_ID", "deadbeef")                              # not a coo session: refused
    assert coo_mcp_server._cli(["portfolio"]) == 1
    assert "not a coo session" in json.loads(capsys.readouterr().out)["error"]


# The grants the op needs (deploy/coo-gate/org_coo_role.sql section 4) and the proof of them (section 6).

PORTFOLIO_TABLES_READ = {"projects", "milestones", "session_heartbeats", "project_events", "tasks", "orders"}


def test_sql_grants_select_only_on_the_tables_monitor_payload_reads():
    import inspect
    # The tables the monitor path reads, taken from lib/portfolio.py itself: a table added to (or dropped
    # from) any of these functions fails here, before the gate meets a permission error on the hub.
    src = "".join(inspect.getsource(getattr(pf, name)) for name in
                  ("monitor_payload", "_monitor_all", "_v2_rows", "_monitor_v2", "_order_progress"))
    assert set(re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", src)) == PORTFOLIO_TABLES_READ
    flat = _sql_flat()
    for grant in ("GRANT SELECT ON projects TO org_coo;", "GRANT SELECT ON milestones TO org_coo;",
                  "GRANT SELECT (project_id, at) ON session_heartbeats TO org_coo;",
                  "GRANT SELECT (id, project_id, at, kind, actor, body) ON project_events TO org_coo;"):
        assert flat.count(grant) == 1, grant
    # tasks and orders were granted before this op; neither grant was touched or doubled.
    assert flat.count("GRANT SELECT ON tasks TO org_coo;") == 1 and flat.count("ON orders TO org_coo") == 1
    assert "GRANT INSERT (project_id, at, kind, actor, body) ON project_events TO org_coo;" in flat
    # Not read by monitor_payload, so not granted.
    for table in ("ceo_gos", "resource_locks", "post_ledger"):
        assert f"ON {table} TO org_coo" not in flat
    # No write privilege came with it: every grant the portfolio read added is SELECT alone.
    for table in ("projects", "milestones", "session_heartbeats"):
        (privs,) = re.findall(rf"GRANT ([^;]*?) ON {table} TO org_coo;", flat)
        assert re.fullmatch(r"SELECT( \([a-z_, ]+\))?", privs), privs
    # The INSERT/UPDATE list of section 6 did not move: no new `:INSERT` / `:UPDATE` token for these tables.
    want = re.search(r"want text := (.*?);\s*BEGIN", SQL.read_text(), re.S).group(1)
    assert not re.findall(r"\b(?:projects|milestones|session_heartbeats)\.[a-z_]+:", want)
    assert sorted(re.findall(r"\bproject_events\.([a-z_]+):INSERT", want)) == sorted(EVENT_INSERT_COLS)
    assert not re.findall(r"\bproject_events\.[a-z_]+:UPDATE", want)


def test_sql_portfolio_proof_reads_each_table_and_refuses_every_write():
    sql = SQL.read_text()
    proof = sql.split("DO $portfolio_proof$")[1].split("$portfolio_proof$;")[0]
    assert "SET LOCAL ROLE org_coo" in proof
    assert "WHEN SQLSTATE 'ZX001' THEN accepted := true" in proof
    assert "WHEN insufficient_privilege THEN" in proof and "raise_exception" not in proof   # only a missing privilege refuses
    assert "RAISE EXCEPTION USING ERRCODE = 'ZX001'" in proof and "COMMIT" not in proof     # rolled back, no proof row stays
    for table in ("projects", "milestones", "session_heartbeats", "project_events", "tasks", "orders"):
        assert re.search(rf"\('SELECT {table}[^']*', \$q\$SELECT .*?\$q\$, true\)", proof, re.S), table
    for table in ("projects", "milestones", "session_heartbeats"):
        for verb in ("INSERT", "UPDATE", "DELETE"):
            assert re.search(rf"\('{verb} {table}', \$q\$.*?\$q\$, false\)", proof, re.S), (verb, table)
    for verb in ("UPDATE", "DELETE"):                       # INSERT on project_events is order_close's guarded grant
        assert f"('{verb} project_events'" in proof
    assert "SELECT id FROM public.projects FOR UPDATE" in proof                             # the row lock is closed too
    # The blocks that were here before are as they were: the audit / field-note loop and the orders proof.
    assert "DO $orders_proof$" in sql and sql.index("DO $orders_proof$") < sql.index("DO $portfolio_proof$")
    assert sql.index("$portfolio_proof$;") < sql.index("\\echo org_coo: role, grants and row guards are in place")


# --------------------------------------------------------------------------- C-level letters (#1074)

def _letter(**over) -> dict:
    req = {
        "op": "clevel_letter",
        "session_id": SID,
        "role": "cto",
        "kind": "question",
        "subject": "Build check",
        "message": "Can you review the PR?",
    }
    req.update(over)
    return coo_gate.handle(req, 994)


def _letter_events(kind="coo_letter_request") -> list[dict]:
    with db_mod.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, task_id, actor, kind, payload, ts FROM events WHERE kind=? ORDER BY id ASC",
            (kind,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d["payload"]) if isinstance(d["payload"], str) else d["payload"]
        out.append(d)
    return out


def test_letter_policy_constants_and_checks():
    assert coo_policy.COO_LETTER_ROLES == ("cto", "cmo", "cgo", "cfo", "cawo", "project_manager")
    assert coo_policy.COO_LETTER_KINDS == ("question", "blocker", "report", "fyi")
    assert coo_policy.COO_LETTER_SUBJECT_MAX == 120
    assert coo_policy.COO_LETTER_MESSAGE_MAX == 2000
    assert coo_policy.COO_LETTER_WINDOW_S == 3600
    assert coo_policy.COO_LETTER_MAX_PER_WINDOW == 25
    assert issubclass(coo_policy.CooLetterRefused, coo_policy.CooRoleRefused)
    for role in coo_policy.COO_LETTER_ROLES:
        for kind in coo_policy.COO_LETTER_KINDS:
            coo_policy.check_letter(role, kind)
    for bad_role in ("coo", "ceo", "project_head", "developer", "CTO", ""):
        with pytest.raises(coo_policy.CooLetterRefused):
            coo_policy.check_letter(bad_role, "question")
    for bad_kind in ("order", "ask", "message", "answer", "QUESTION", ""):
        with pytest.raises(coo_policy.CooLetterRefused):
            coo_policy.check_letter("cto", bad_kind)


@pytest.mark.parametrize("stamp", ["2026-10-26T05:00:01Z", "invalid", "", None])
def test_letter_rate_limit_fails_closed_on_unparseable_or_future_timestamps(stamp):
    rows = [
        {"id": i, "kind": "coo_letter_request", "payload": {"by_session": SID}, "ts": "2026-10-26T03:30:00Z"}
        for i in range(1, 25)
    ]
    rows.append({"id": 25, "kind": "coo_letter_request", "payload": {"by_session": SID}, "ts": stamp})
    reason = coo_policy.letter_rate_limit_reason(rows, SID, "2026-10-26T04:00:00Z")
    assert reason is not None and "rate limit" in reason
    # Rows from another COO session and coo_letter_done rows do not count against SID.
    other = [
        {"id": 25, "kind": "coo_letter_request", "payload": {"by_session": "other-coo"}, "ts": stamp},
        {"id": 26, "kind": "coo_letter_done", "payload": {"request_id": 1, "ok": True}, "ts": stamp},
    ]
    assert coo_policy.letter_rate_limit_reason(rows[:24] + other, SID, "2026-10-26T04:00:00Z") is None


def test_letter_gate_queues_valid_requests_and_scopes_status_to_same_coo_session():
    db_mod.register_cxo_session("coo", "cooother", "contabo")
    db_mod.register_cxo_session("cto", "ctosess1", "contabo")
    out = _letter(role="cmo", kind="report", subject="Weekly cut", message="All cuts reviewed.")
    assert out["ok"] is True and out["queued"] is True and out["role"] == "cmo"
    req_id = out["request_id"]
    assert isinstance(req_id, int) and req_id >= 1
    (ev,) = _letter_events("coo_letter_request")
    assert ev["id"] == req_id and ev["task_id"] is None and ev["actor"] == "coo_gate"
    assert ev["payload"] == {
        "by_session": SID,
        "kind": "report",
        "message": "All cuts reviewed.",
        "role": "cmo",
        "subject": "Weekly cut",
    }

    pending = coo_gate.handle({"op": "letter_status", "session_id": SID, "request_id": req_id}, 994)
    assert pending == {"ok": True, "request_id": req_id, "done": False}

    # Another COO session, a non-COO session, missing session_id, or extra keys cannot read it.
    other_coo = coo_gate.handle({"op": "letter_status", "session_id": "cooother", "request_id": req_id}, 994)
    assert other_coo["ok"] is False and "not found" in other_coo["error"]
    non_coo = coo_gate.handle({"op": "letter_status", "session_id": "ctosess1", "request_id": req_id}, 994)
    assert non_coo["ok"] is False and "not a coo session" in non_coo["error"]
    no_sid = coo_gate.handle({"op": "letter_status", "request_id": req_id}, 994)
    assert no_sid["ok"] is False
    extra_st = coo_gate.handle({"op": "letter_status", "session_id": SID, "request_id": req_id, "host": "mac"}, 994)
    assert extra_st["ok"] is False and "host" in extra_st["error"]

    with db_mod.get_conn() as conn:
        db_mod.log_event(
            conn, None, "coo_dispatch", "coo_letter_done",
            {"request_id": req_id, "role": "cmo", "ok": True, "reason": "delivered", "sid": "hidden"},
        )
    done = coo_gate.handle({"op": "letter_status", "session_id": SID, "request_id": req_id}, 994)
    assert done == {"ok": True, "request_id": req_id, "done": True, "letter_ok": True, "reason": "delivered"}
    assert "sid" not in done and "role" not in done and "event" not in done


@pytest.mark.parametrize("over,needle", [
    ({"target_session_id": "abcd1234"}, "target_session_id"),
    ({"to_session": "abcd1234"}, "to_session"),
    ({"sid": "abcd1234"}, "sid"),
    ({"host": "contabo"}, "host"),
    ({"spawn": True}, "spawn"),
    ({"prio": "urgent"}, "prio"),
    ({"priority": "urgent"}, "priority"),
    ({"from": "ceo"}, "from"),
    ({"role": "coo"}, "refused"),
    ({"role": "ceo"}, "refused"),
    ({"role": "developer"}, "refused"),
    ({"role": "project_head"}, "refused"),
    ({"role": "CTO"}, "refused"),
    ({"role": ""}, "role is required"),
    ({"role": None}, "role is required"),
    ({"kind": "order"}, "refused"),
    ({"kind": "ask"}, "refused"),
    ({"kind": "message"}, "refused"),
    ({"kind": "answer"}, "refused"),
    ({"kind": "QUESTION"}, "refused"),
    ({"kind": ""}, "kind is required"),
    ({"kind": None}, "kind is required"),
    ({"subject": "s" * 121}, "longer than 120"),
    ({"message": "m" * 2001}, "longer than 2000"),
    ({"subject": "x" * 109 + " password=a"}, "longer than 120"),
    ({"subject": ""}, "subject is required"),
    ({"subject": "   "}, "subject is required"),
    ({"subject": "\x00"}, "subject is required"),
    ({"message": ""}, "message is required"),
    ({"message": "   "}, "message is required"),
    ({"message": "\x00"}, "message is required"),
    ({"session_id": "nosuchsess"}, "not a coo session"),
    ({"session_id": ""}, "session_id is required"),
])
def test_letter_gate_refuses_bad_requests_and_never_cuts_silently(over, needle):
    db_mod.register_cxo_session("cto", "ctosess1", "contabo")
    out = _letter(**over)
    assert out["ok"] is False and needle in out["error"], (over, out)
    bad_cto = _letter(session_id="ctosess1")
    assert bad_cto["ok"] is False and "not a coo session" in bad_cto["error"]
    assert _letter_events("coo_letter_request") == []


def test_letter_gate_accepts_exact_cap_lengths_without_cutting():
    subj = "s" * 120
    msg = "m" * 2000
    out = _letter(subject=subj, message=msg)
    assert out["ok"] is True
    (ev,) = _letter_events("coo_letter_request")
    assert ev["payload"]["subject"] == subj and len(ev["payload"]["subject"]) == 120
    assert ev["payload"]["message"] == msg and len(ev["payload"]["message"]) == 2000


def test_letter_gate_refuses_11th_letter_in_an_hour():
    db_mod.register_cxo_session("coo", "coo-two", "contabo")
    t0 = "2026-10-26T04:00:00+00:00"
    with db_mod.get_conn() as conn:
        for i in range(25):
            conn.execute(
                "INSERT INTO events (task_id, actor, kind, payload, ts) "
                "VALUES (NULL, 'coo_gate', 'coo_letter_request', ?, ?)",
                (
                    json.dumps({
                        "by_session": SID,
                        "role": "cto",
                        "kind": "fyi",
                        "subject": f"s{i}",
                        "message": "m",
                    }),
                    f"2026-10-26T04:{i:02d}:00+00:00",
                ),
            )
    with pytest.raises(coo_gate.Refused, match="rate limit"):
        coo_gate.op_clevel_letter(
            {
                "op": "clevel_letter",
                "session_id": SID,
                "role": "cto",
                "kind": "fyi",
                "subject": "s25",
                "message": "m",
            },
            994,
            now="2026-10-26T04:30:00+00:00",
        )
    assert len(_letter_events("coo_letter_request")) == 25
    # Another COO session has its own 25/hour budget.
    other = coo_gate.op_clevel_letter(
        {
            "op": "clevel_letter",
            "session_id": "coo-two",
            "role": "cfo",
            "kind": "question",
            "subject": "budget",
            "message": "status?",
        },
        994,
        now="2026-10-26T04:30:00+00:00",
    )
    assert other["queued"] is True
    # After one hour passes, SID can send again.
    later = coo_gate.op_clevel_letter(
        {
            "op": "clevel_letter",
            "session_id": SID,
            "role": "cto",
            "kind": "fyi",
            "subject": "aged-out",
            "message": "ok now",
        },
        994,
        now="2026-10-26T05:15:00+00:00",
    )
    assert later["queued"] is True


def test_letter_gate_redacts_secret_shaped_text_and_omits_body_from_coo_audit():
    tok1 = _fake("ghp_", "Ab1" * 13)
    tok2 = _fake("sk-ant-", "Qq7" * 15)
    pw = "Sup3rS3cretPw"
    out = _letter(
        subject=f"Check token {tok1}",
        message=f"Found {tok2} and postgresql://org:{pw}@db.example:5432/org in logs",
    )
    assert out["ok"] is True
    (ev,) = _letter_events("coo_letter_request")
    stored_blob = json.dumps(ev["payload"])
    for secret in (tok1, tok2, pw):
        assert secret not in stored_blob
    assert "<redacted>" in ev["payload"]["subject"]
    assert "<redacted>" in ev["payload"]["message"] and "***" in ev["payload"]["message"]

    # Audit rows for send_to_clevel never copy the full message text.
    body_marker = "confidential-peer-letter-body-never-copied-to-audit"
    audit_in = json.dumps({
        "role": "cto",
        "kind": "question",
        "subject": f"subj {tok1}",
        "message": body_marker,
    })
    assert _audit(tool="mcp__org__send_to_clevel", input=audit_in)["ok"] is True
    audit_stored = _rows("coo_audit")[-1]["payload"]["input"]
    assert body_marker not in audit_stored and tok1 not in audit_stored
    parsed_audit = json.loads(audit_stored)
    assert parsed_audit["message_chars"] == len(body_marker) and "message" not in parsed_audit


def test_letter_dispatch_single_delivery_fixed_sender_env_restore_and_no_spawn(monkeypatch, caplog):
    from tools import send_to_cxo

    monkeypatch.setattr(send_to_cxo, "spawn", lambda *a, **k: pytest.fail("spawn must never be called"))
    monkeypatch.setenv("CTO_SESSION_ID", "dispatcher-prior-env")
    calls = []

    def fake_send(role, message, sender=None, *, subject=None, kind=None, prio=None):
        # coo_letter_claim must be durable BEFORE send() runs, and coo_letter_done not yet written.
        claims = _letter_events("coo_letter_claim")
        dones = _letter_events("coo_letter_done")
        assert len(claims) == 1 and dones == []
        calls.append({
            "role": role,
            "message": message,
            "sender": sender,
            "subject": subject,
            "kind": kind,
            "prio": prio,
            "env_role": os.environ.get("CXO_ROLE"),
            "env_sid": os.environ.get("CXO_SESSION_ID"),
            "env_cto": os.environ.get("CTO_SESSION_ID"),
        })
        return f"queued to CTO #deadbeef: [COO] : {message}"

    monkeypatch.setattr(send_to_cxo, "send", fake_send)
    body_text = "unique-letter-body-text-1074"
    queued = _letter(role="cto", kind="question", subject="Paseo check", message=body_text)
    req_id = queued["request_id"]

    with caplog.at_level("DEBUG", logger="coo_dispatch"):
        res = coo_dispatch.letter_once()

    assert len(calls) == 1 and len(res) == 1
    call = calls[0]
    assert (call["role"], call["kind"], call["subject"]) == ("cto", "ask", "Paseo check")
    assert (call["env_role"], call["env_sid"], call["env_cto"]) == ("coo", SID, None)
    # Dispatcher's own environment is restored after the call.
    assert os.environ.get("CTO_SESSION_ID") == "dispatcher-prior-env"
    assert "CXO_ROLE" not in os.environ and "CXO_SESSION_ID" not in os.environ
    # Message starts with the fixed COS peer-letter / not-CEO-approval notice.
    first_line = call["message"].splitlines()[0]
    assert "COS" in first_line and "approval" in first_line.lower()
    assert call["message"].endswith(body_text)

    (done_ev,) = _letter_events("coo_letter_done")
    assert done_ev["payload"] == {"request_id": req_id, "role": "cto", "ok": True, "reason": "delivered"}
    assert body_text not in json.dumps(done_ev["payload"])
    assert body_text not in caplog.text and "deadbeef" not in json.dumps(done_ev["payload"])

    # Second pass does not deliver again (at-most-once).
    assert coo_dispatch.letter_once() == []
    assert len(calls) == 1


def test_letter_dispatch_claim_without_done_is_not_resent(monkeypatch):
    from tools import send_to_cxo

    monkeypatch.setattr(send_to_cxo, "send", lambda *a, **k: pytest.fail("claimed request must not re-send"))
    monkeypatch.setattr(send_to_cxo, "spawn", lambda *a, **k: pytest.fail("spawn must never be called"))
    req_id = _letter(role="cmo", kind="blocker", subject="Stuck", message="Crashed mid-send")["request_id"]
    with db_mod.get_conn() as conn:
        db_mod.log_event(conn, None, "coo_dispatch", "coo_letter_claim", {"request_id": req_id})

    res = coo_dispatch.letter_once()
    assert res == [{
        "request_id": req_id,
        "role": "cmo",
        "ok": False,
        "reason": "unknown: crashed while sending",
    }]
    status = coo_gate.handle({"op": "letter_status", "session_id": SID, "request_id": req_id}, 994)
    assert status == {
        "ok": True,
        "request_id": req_id,
        "done": True,
        "letter_ok": False,
        "reason": "unknown: crashed while sending",
    }
    assert coo_dispatch.letter_once() == []


def test_letter_dispatch_one_failing_letter_does_not_stop_the_next(monkeypatch, caplog):
    from tools import send_to_cxo

    monkeypatch.setattr(send_to_cxo, "spawn", lambda *a, **k: pytest.fail("spawn must never be called"))
    monkeypatch.setenv("CTO_SESSION_ID", "keep-after-failure")
    r1 = _letter(role="cto", kind="question", subject="S1", message="secret-body-one")["request_id"]
    r2 = _letter(role="cmo", kind="fyi", subject="S2", message="secret-body-two")["request_id"]
    r3 = _letter(role="cfo", kind="report", subject="S3", message="secret-body-three")["request_id"]
    delivered = []

    def fake_send(role, message, sender=None, *, subject=None, kind=None, prio=None):
        if role == "cto":
            raise ValueError("no active CTO session found. Spawn one first: bash scripts/spawn-cxo.sh --role cto")
        if role == "cmo":
            raise RuntimeError(f"boom {message} password=FAKE_PW")
        delivered.append((role, kind, subject))
        return "queued"

    monkeypatch.setattr(send_to_cxo, "send", fake_send)
    with caplog.at_level("DEBUG", logger="coo_dispatch"):
        out = coo_dispatch.letter_once()

    assert len(out) == 3
    assert out[0] == {"request_id": r1, "role": "cto", "ok": False, "reason": "no active cto session found"}
    assert out[1] == {"request_id": r2, "role": "cmo", "ok": False, "reason": "send_error:RuntimeError"}
    assert out[2] == {"request_id": r3, "role": "cfo", "ok": True, "reason": "delivered"}
    assert delivered == [("cfo", "report", "S3")]
    assert os.environ.get("CTO_SESSION_ID") == "keep-after-failure"
    assert "CXO_ROLE" not in os.environ and "CXO_SESSION_ID" not in os.environ
    blob = json.dumps(out) + caplog.text
    for secret in ("secret-body-one", "secret-body-two", "secret-body-three", "FAKE_PW"):
        assert secret not in blob


def test_sql_clevel_letter_view_guard_and_proof_rows():
    sql = SQL.read_text()
    b = _sql_block("coo_letter_request")
    assert "NEW.task_id IS NOT NULL OR NEW.actor IS DISTINCT FROM 'coo_gate'" in b
    assert "ARRAY['by_session', 'kind', 'message', 'role', 'subject']" in b
    for field in ("by_session", "kind", "message", "role", "subject"):
        assert f"jsonb_typeof(NEW.payload::jsonb -> '{field}') IS DISTINCT FROM 'string'" in b
    assert "->> 'by_session'), 0) NOT BETWEEN 1 AND 64" in b
    assert "CREATE OR REPLACE VIEW coo_letter_events WITH (security_barrier)" in sql
    assert "WHERE kind IN ('coo_letter_request','coo_letter_done')" in sql
    assert "GRANT SELECT ON coo_letter_events TO org_coo;" in sql
    # Section 6 proves accepted shape + unknown role, unknown kind, extra key, too-long message,
    # non-null task_id, and coo_letter_done written by org_coo.
    assert "FOR proof_task_id, proof_kind, proof_actor, proof_payload, proof_accept" in sql
    assert '"role":"cgo"' in sql and '"role":"project_manager"' in sql
    assert '"role":"coo"' in sql and '"role":"ceo"' in sql and '"role":"project_head"' in sql
    assert '"kind":"order"' in sql and '"spawn":true' in sql
    assert "repeat('x', 2001)" in sql and "'task-proof', 'coo_letter_request'" in sql
    assert "'coo_letter_done', 'coo_gate'" in sql
    # Standalone idempotent patch function matches org_coo_role.sql verbatim.
    patch_sql = (ROOT / "deploy" / "coo-gate" / "patch_org_coo_letter_roles.sql").read_text()
    fn_start = sql.index("CREATE OR REPLACE FUNCTION org_coo_events_guard()")
    fn_end = sql.index("\n$fn$;", fn_start) + len("\n$fn$;")
    assert sql[fn_start:fn_end] in patch_sql

    with db_mod.get_conn() as conn:
        db_mod.log_event(conn, None, "test", "private_event", {"private": "secret"})
        assert conn.execute("SELECT * FROM coo_letter_events").fetchall() == []
    assert "FROM events" not in (ROOT / "runners/cos_gate.py").read_text()


def test_letter_dispatch_delivers_cgo_and_project_manager_without_spawning(tmp_path, monkeypatch):
    from lib import mailbox
    from tools import paseo_ph, send_to_cxo

    sent_cxo = []
    sent_mb = []
    woken = []
    monkeypatch.setattr(send_to_cxo, "send", lambda role, body, **kw: sent_cxo.append((role, body, kw)) or "ok")
    monkeypatch.setattr(mailbox, "send", lambda *a, **kw: sent_mb.append((a, kw)) or {})
    monkeypatch.setattr(coo_dispatch, "LOCKS_DIR", tmp_path)

    # 1. cgo letter succeeds through send_to_cxo.send.
    r_cgo = _letter(role="cgo", kind="question", subject="Growth check", message="Status?")
    assert r_cgo["ok"] is True and r_cgo["role"] == "cgo"

    # 2. project_manager letter with no claim fails closed without spawning.
    r_pm1 = _letter(role="project_manager", kind="report", subject="PM ping", message="Check tasks")
    assert r_pm1["ok"] is True and r_pm1["role"] == "project_manager"
    out1 = coo_dispatch.letter_once()
    by_id1 = {r["request_id"]: r for r in out1}
    assert by_id1[r_cgo["request_id"]]["ok"] is True
    assert by_id1[r_pm1["request_id"]]["ok"] is False
    assert "no active project_manager session found" in by_id1[r_pm1["request_id"]]["reason"]
    assert len(sent_cxo) == 1 and sent_cxo[0][0] == "cgo"
    assert sent_mb == [] and woken == []

    # 3. Existing live project_manager-*.paseo claim receives mailbox + wake.
    (tmp_path / "project_manager-abcd1234.paseo").write_text("11111111-1111-1111-1111-111111111111\n")
    monkeypatch.setattr(paseo_ph, "alive", lambda sid, locks_dir=None, role=None: sid == "abcd1234" and role == "project_manager")
    monkeypatch.setattr(paseo_ph, "wake", lambda sid, text, locks_dir=None, role=None: woken.append((sid, role, text)) or True)
    r_pm2 = _letter(role="project_manager", kind="blocker", subject="PM urgent", message="Need status")
    out2 = coo_dispatch.letter_once()
    assert len(out2) == 1 and out2[0]["request_id"] == r_pm2["request_id"]
    assert out2[0]["ok"] is True and out2[0]["reason"] == "delivered"
    assert len(sent_mb) == 1 and sent_mb[0][0][:2] == ("project_manager", "abcd1234")
    assert len(woken) == 1 and woken[0][:2] == ("abcd1234", "project_manager")

    # 4. Wake failure is reported honestly (ok=False).
    monkeypatch.setattr(paseo_ph, "wake", lambda sid, text, locks_dir=None, role=None: False)
    r_pm3 = _letter(role="project_manager", kind="fyi", subject="PM note", message="Note")
    out3 = coo_dispatch.letter_once()
    assert len(out3) == 1 and out3[0]["request_id"] == r_pm3["request_id"]
    assert out3[0]["ok"] is False and out3[0]["reason"] == "project_manager room not woken"


def test_letter_mcp_gate_and_tick_roundtrip(monkeypatch):
    from tools import send_to_cxo

    for step in ("close_once", "reap_once", "fit_once", "respawn_once", "dispatch_once"):
        monkeypatch.setattr(coo_dispatch, step, lambda *a, **k: None)
    monkeypatch.setattr(send_to_cxo, "spawn", lambda *a, **k: pytest.fail("spawn must never be called"))
    delivered = []
    monkeypatch.setattr(
        send_to_cxo,
        "send",
        lambda role, message, sender=None, **kw: delivered.append((role, message, kw)) or "queued",
    )
    monkeypatch.setenv("CXO_SESSION_ID", SID)
    monkeypatch.setattr(
        coo_mcp_server,
        "call",
        lambda op, **fields: coo_gate.handle({"op": op, **fields}, 994),
    )

    queued = coo_mcp_server.send_to_clevel("cfo", "fyi", "Runway note", "Figures checked.")
    assert queued == {"ok": True, "request_id": queued["request_id"], "role": "cfo", "queued": True}
    req_id = queued["request_id"]
    assert coo_mcp_server.send_to_clevel(request_id=req_id) == {
        "ok": True,
        "request_id": req_id,
        "done": False,
    }

    coo_dispatch.tick({})
    assert len(delivered) == 1 and delivered[0][0] == "cfo"
    assert coo_mcp_server.send_to_clevel(request_id=req_id) == {
        "ok": True,
        "request_id": req_id,
        "done": True,
        "letter_ok": True,
        "reason": "delivered",
    }


# --------------------------------------------------------------------------- agy_list / agy_send (COS -> AGY)

@pytest.mark.parametrize("host", ["mac", "contabo", "winbox"])
def test_agy_list_queues_allowed_hosts(host):
    out = coo_gate.handle({"op": "agy_list", "session_id": SID, "host": host}, 994)
    assert out["ok"] is True and out["action"] == "list" and out["host"] == host and out["queued"] is True


@pytest.mark.parametrize("bad_host", ["all", "MAC", "localhost", "", "mac;id"])
def test_agy_list_refuses_bad_hosts(bad_host):
    out = coo_gate.handle({"op": "agy_list", "session_id": SID, "host": bad_host}, 994)
    assert out["ok"] is False


@pytest.mark.parametrize("bad_target", [
    "-flag", "--from", "a;id", "has space", "line\nbreak", "", "x" * 129, "../escape",
])
def test_agy_send_refuses_bad_targets(bad_target):
    out = coo_gate.handle(
        {"op": "agy_send", "session_id": SID, "host": "mac", "target": bad_target, "message": "hi"},
        994,
    )
    assert out["ok"] is False


@pytest.mark.parametrize("extra_key,extra_val", [
    ("from", "cto-12345678"),
    ("from_box", "cto-12345678"),
    ("model", "opus"),
    ("mode", "bypass"),
    ("cwd", "/root"),
])
def test_agy_send_refuses_extra_keys(extra_key, extra_val):
    out = coo_gate.handle(
        {
            "op": "agy_send",
            "session_id": SID,
            "host": "mac",
            "target": "5e00df47-1111-2222-3333-444455556666",
            "message": "hi",
            extra_key: extra_val,
        },
        994,
    )
    assert out["ok"] is False


def test_agy_send_caps_message_and_redacts_and_audits():
    too_long = coo_gate.handle(
        {"op": "agy_send", "session_id": SID, "host": "mac", "target": "5e00df47", "message": "a" * 4001},
        994,
    )
    assert too_long["ok"] is False

    secret = "ya29.a0AfH6SMBxSecretTokenValue123456"
    ok = coo_gate.handle(
        {"op": "agy_send", "session_id": SID, "host": "mac", "target": "project_head-bl", "message": f"check {secret}"},
        994,
    )
    assert ok["ok"] is True
    with db_mod.get_conn() as conn:
        raw = conn.execute("SELECT payload FROM events WHERE id=?", (ok["request_id"],)).fetchone()["payload"]
    stored = json.loads(raw) if isinstance(raw, str) else raw
    assert secret not in stored["message"] and "<redacted>" in stored["message"]
    assert coo_gate._audit_input("mcp__org__agy_send", json.dumps({"message": "top secret"})) == '{"message_chars": 10}'


def test_agy_status_isolates_sessions():
    other = "othercos"
    db_mod.register_cxo_session("coo", other, "contabo")
    queued = coo_gate.handle({"op": "agy_list", "session_id": SID, "host": "mac"}, 994)
    assert coo_gate.handle({"op": "agy_status", "session_id": other, "request_id": queued["request_id"]}, 994)["ok"] is False


def test_agy_once_forces_from_and_double_dash_and_claims_once(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        assert kw.get("shell") is False
        if "list" in cmd:
            return type("R", (), {
                "returncode": 0,
                "stdout": json.dumps([{"box": "mpk", "host": "mac", "conversation_id": "5e00df47", "title": "MPK", "extra": "drop"}]),
                "stderr": "",
            })()
        return type("R", (), {
            "returncode": 0,
            "stdout": json.dumps({"ok": True, "box": "mpk", "host": "mac", "conversation_id": "5e00df47", "woke": True, "method": "agentapi"}),
            "stderr": "",
        })()

    monkeypatch.setattr(coo_dispatch.subprocess, "run", fake_run)
    monkeypatch.setenv("CXO_SESSION_ID", SID)
    monkeypatch.setattr(coo_mcp_server, "call", lambda op, **fields: coo_gate.handle({"op": op, **fields}, 994))

    q_list = coo_mcp_server.agy_list("mac")
    q_send = coo_mcp_server.agy_send("mac", "5e00df47", "- leading dash body")
    assert q_list["ok"] and q_send["ok"]

    coo_dispatch.agy_once()
    assert len(calls) == 2
    list_cmd = calls[0][0]
    send_cmd = calls[1][0]
    assert list_cmd[-4:] == ["list", "--host", "mac", "--json"]
    assert send_cmd[-9:] == ["send", "--host", "mac", "--from", f"coo-{SID}", "--json", "--", "5e00df47", "- leading dash body"]

    st_list = coo_mcp_server.agy_list(request_id=q_list["request_id"])
    assert st_list["done"] is True and st_list["agy_ok"] is True
    assert st_list["result"] == [{"box": "mpk", "host": "mac", "conversation_id": "5e00df47", "title": "MPK"}]
    st_send = coo_mcp_server.agy_send(request_id=q_send["request_id"])
    assert st_send["done"] is True and st_send["agy_ok"] is True and st_send["result"]["woke"] is True

    # Simulate crash after claim: must never re-send.
    q_crash = coo_mcp_server.agy_send("winbox", "box-1", "once only")
    with db_mod.get_conn() as conn:
        conn.execute(
            "INSERT INTO events (task_id, actor, kind, payload, ts) VALUES (NULL, 'coo_dispatch', 'coo_agy_claim', ?, ?)",
            (json.dumps({"request_id": q_crash["request_id"]}), "2027-01-01T00:00:00Z"),
        )
    coo_dispatch.agy_once()
    assert len(calls) == 2
    st_crash = coo_mcp_server.agy_send(request_id=q_crash["request_id"])
    assert st_crash["done"] is True and st_crash["agy_ok"] is False and "crashed" in st_crash["reason"]


def test_agy_sql_guard_and_mcp_allowlist():
    from tools import agy_permit

    sql = (ROOT / "deploy" / "coo-gate" / "org_coo_role.sql").read_text(encoding="utf-8")
    assert "CREATE OR REPLACE VIEW coo_agy_events WITH (security_barrier)" in sql
    assert "WHERE kind IN ('coo_agy_request','coo_agy_done')" in sql
    assert "GRANT SELECT ON coo_agy_events TO org_coo;" in sql
    assert "IF NEW.kind = 'coo_agy_request' THEN" in sql
    assert "NOT BETWEEN 1 AND 4000" in sql
    assert {"agy_list", "agy_send"} <= set(coo_mcp_server.TOOL_NAMES)
    assert {"agy_list", "agy_send"} <= set(agy_permit.MCP_COO["org"])
