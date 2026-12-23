"""Org Mesh W2.4 (docs/design/org-mesh.md, W2/C4): cross-host letters.

`tools.send_to_cxo.send` turns a message for a C-level session on ANOTHER host
into a `letters` row plus a `deliver_letter` verb; `runners.watchdog._retry_letters`
retries the rows whose host gave no answer. All behind ORG_MESH_DISPATCH (default
off): with the flag off every path is today's, and these tests assert it by making
lib.mesh's dispatch/ssh entry points explode.

Fakes only. mesh.dispatch is a recorder (no ssh ever leaves this process),
subprocess.run explodes, lib.db points at a tmp_path SQLite ledger (ADR 0021), the
mailbox and the lock dir are tmp_path too. self is pinned to "mac"; the remote is
"contabo" (config/hosts.yaml is read as-is).

Run:  .venv/bin/python -m pytest tests/test_w24_letters.py
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import config, mailbox, mesh  # noqa: E402
from lib import db as db_mod  # noqa: E402
from lib import notify as notify_mod  # noqa: E402
import runners.watchdog as watchdog  # noqa: E402
from tools import send_to_cxo as sc  # noqa: E402
from tools import send_to_worker as sw  # noqa: E402

SID = "aaaa1111"


# A bare env is refused (tools/agent_transport.py); these senders are the CEO.
pytestmark = pytest.mark.usefixtures("ceo_command")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "tasks.db")
    db_mod.init()
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(sc, "LOCKS_DIR", locks)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.setenv("ORG_HOST", "mac")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(mesh.ENV_FLAG, raising=False)
    for var in ("CXO_ROLE", "CXO_SESSION_ID", "CTO_SESSION_ID",
                "WORKER_TASK_ID", "WORKER_ROLE"):
        monkeypatch.delenv(var, raising=False)
    # info()/warn() would run osascript on the Mac: silence the notifier.
    monkeypatch.setattr(notify_mod, "notify", lambda *a, **kw: None)
    config.self_host.cache_clear()
    yield
    config.self_host.cache_clear()


@pytest.fixture()
def flag_on(monkeypatch):
    monkeypatch.setenv(mesh.ENV_FLAG, "1")


# ---------------------------------------------------------------------------
# fakes
# ---------------------------------------------------------------------------

class FakeMesh:
    """Stands in for mesh.dispatch. `script(host, verb, args)` returns a reply
    dict or raises; every call is recorded first."""

    def __init__(self, script) -> None:
        self.script, self.calls = script, []

    def __call__(self, host, verb, *args, timeout=None):
        self.calls.append((host, verb, args))
        return self.script(host, verb, args)


def _down(host, verb, args):
    raise mesh.MeshUnreachable(f"{verb} on {host}: no route")


def _ok(host, verb, args):
    return {"ok": True, "verb": verb, "result": {"delivered": True}}


def _refused(host, verb, args):
    return {"ok": False, "verb": verb, "error": "letter 1 not delivered: no live session cmo-aaaa1111 on this host"}


def _install(monkeypatch, script) -> FakeMesh:
    fake = FakeMesh(script)
    monkeypatch.setattr(mesh, "dispatch", fake)
    return fake


def _no_mesh(monkeypatch) -> None:
    """Every way out of this process explodes: the flag-off proof."""
    def boom(*a, **kw):
        raise AssertionError(f"lib.mesh must not be used: {a}")
    monkeypatch.setattr(mesh, "dispatch", boom)
    monkeypatch.setattr(mesh, "build_argv", boom)

    def no_ssh(argv, **kw):
        raise AssertionError(f"subprocess must not run: {argv}")
    monkeypatch.setattr(subprocess, "run", no_ssh)


def _remote_session(role: str = "cmo", sid: str = SID, host: str = "contabo") -> None:
    db_mod.register_cxo_session(role, sid, host=host)


def _local_session(role: str = "cmo", sid: str = "bbbb2222") -> None:
    (sc.LOCKS_DIR / f"{role}-active").write_text(sid)


def _letter(host: str = "contabo", body: str = "hello", **kw) -> int:
    """A pending letter sent by this test's self host ("mac") unless from_host says otherwise."""
    kw.setdefault("to_session", SID)
    kw.setdefault("from_host", "mac")
    return db_mod.create_letter(host, "cmo", body, **kw)


def _as_host(monkeypatch, host: str) -> None:
    """Make this process host `host`: the watchdog of another box on the same ledger."""
    monkeypatch.setenv("ORG_HOST", host)
    config.self_host.cache_clear()


def _letters() -> list[dict]:
    with db_mod.get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM letters ORDER BY id").fetchall()]


# ---------------------------------------------------------------------------
# send_to_cxo, flag on, target on another host
# ---------------------------------------------------------------------------

def test_cross_host_writes_a_row_and_dispatches(monkeypatch, flag_on):
    _remote_session()
    fake = _install(monkeypatch, _ok)
    sc.send("cmo", "budget question")
    [row] = _letters()
    assert (row["to_host"], row["to_role"], row["to_session"]) == ("contabo", "cmo", SID)
    assert row["body"] == "budget question"
    assert (row["from_role"], row["from_session"]) == ("ceo", "ceo")
    assert row["from_host"] == "mac"  # the sender's host: only its watchdog retries the row
    assert fake.calls == [("contabo", "deliver_letter", (str(row["id"]),))]


def test_cross_host_kind_and_prio_travel_or_the_sender_is_told(monkeypatch, flag_on):
    _remote_session()
    _install(monkeypatch, _ok)
    assert "kind and prio" not in sc.send("cmo", "budget question", kind="ask"), \
        "envelope mail off: nothing is stored anywhere, so nothing to warn about"
    monkeypatch.setenv("ORG_MAIL_ENVELOPE", "1")
    assert "kind and prio" not in sc.send("cmo", "budget question", subject="budget")
    assert "kind and prio" not in sc.send("cmo", "budget question", subject="budget", kind="ask")
    assert _letters()[-1]["kind"] == "ask"
    monkeypatch.setattr(db_mod, "_letters_have_kind", lambda conn: False)   # a hub not migrated yet
    out = sc.send("cmo", "budget question", subject="budget", kind="ask")
    assert _letters()[-1]["kind"] is None
    assert out.endswith("warning: kind and prio do not reach another host; "
                        "it is filed as message/normal")


def test_cross_host_writes_nothing_into_this_hosts_mailbox(monkeypatch, flag_on, tmp_path):
    _remote_session()
    _install(monkeypatch, _ok)
    sc.send("cmo", "budget question")
    assert not (tmp_path / "inbox").exists()


def test_delivered_marks_the_letter_and_says_so(monkeypatch, flag_on):
    _remote_session()
    _install(monkeypatch, _ok)
    out = sc.send("cmo", "budget question")
    [row] = _letters()
    assert row["status"] == "delivered" and row["delivered_at"]
    assert row["attempts"] == 0
    assert out.startswith(f"delivered to CMO #{SID} on contabo")
    assert "budget question" in out


def test_unreachable_counts_an_attempt_and_returns_queued_not_an_error(monkeypatch, flag_on):
    _remote_session()
    _install(monkeypatch, _down)
    out = sc.send("cmo", "budget question")
    [row] = _letters()
    assert row["status"] == "pending"
    assert row["attempts"] == 1 and "no route" in row["last_error"]
    assert out.startswith("queued for contabo")
    assert "budget question" in out


def test_a_refusal_counts_an_attempt_and_returns_queued(monkeypatch, flag_on):
    _remote_session()
    _install(monkeypatch, _refused)
    out = sc.send("cmo", "budget question")
    [row] = _letters()
    assert row["status"] == "pending"
    assert row["attempts"] == 1 and "no live session" in row["last_error"]
    assert out.startswith("queued for contabo")


def test_a_failure_the_far_side_already_counted_is_not_counted_twice(monkeypatch, flag_on):
    """Shared ledger: verb_deliver_letter records its own failed attempt before
    it answers ok=False. The sender must not add a second one."""
    _remote_session()

    def far_side_counts(host, verb, args):
        db_mod.record_letter_attempt(int(args[0]), "OSError: disk full")
        return _refused(host, verb, args)

    _install(monkeypatch, far_side_counts)
    sc.send("cmo", "budget question")
    [row] = _letters()
    assert row["attempts"] == 1 and row["last_error"] == "OSError: disk full"


def test_an_unknown_host_in_the_row_is_a_counted_refusal_not_a_crash(monkeypatch, flag_on):
    lid = _letter(host="nowhere")
    assert sc.dispatch_letter(lid) == "refused"
    row = db_mod.get_letter(lid)
    assert row["attempts"] == 1 and "nowhere" in row["last_error"]


def test_the_routing_guard_still_applies_to_a_remote_target(monkeypatch, flag_on):
    """authorize() runs on the resolved remote session, before any row exists."""
    _remote_session(sid=SID)
    fake = _install(monkeypatch, _ok)
    level2 = sc.Identity("cxo", "cfo", "cccc3333")
    monkeypatch.setattr(sc, "current_identity", lambda: level2)
    (sc.LOCKS_DIR / "cfo-cccc3333.spawned_by").write_text("cxo:cto:dddd4444")
    with pytest.raises(PermissionError):
        sc.send("cmo", "not my owner")
    assert _letters() == [] and fake.calls == []


# ---------------------------------------------------------------------------
# send_to_cxo, everything that stays today's path
# ---------------------------------------------------------------------------

def test_same_host_session_uses_todays_mailbox_path(monkeypatch, flag_on, tmp_path):
    _local_session("cmo", "bbbb2222")
    _remote_session()  # a cmo on another host too: the local one wins
    fake = _install(monkeypatch, _ok)
    out = sc.send("cmo", "hello")
    assert out.startswith("queued to CMO #bbbb2222")
    assert [l["body"] for l in mailbox.peek("cmo", "bbbb2222")] == ["hello"]
    assert fake.calls == [] and _letters() == []


def test_flag_off_uses_todays_path_and_never_touches_mesh(monkeypatch):
    _no_mesh(monkeypatch)
    _local_session("cmo", "bbbb2222")
    out = sc.send("cmo", "hello")
    assert out.startswith("queued to CMO #bbbb2222")
    assert [l["body"] for l in mailbox.peek("cmo", "bbbb2222")] == ["hello"]
    assert _letters() == []


def test_flag_off_a_session_only_on_another_host_is_todays_no_session_error(monkeypatch):
    _no_mesh(monkeypatch)
    _remote_session()
    with pytest.raises(ValueError, match="no active CMO session"):
        sc.send("cmo", "hello")
    assert _letters() == []


@pytest.mark.parametrize("setup", ["none", "two_hosts", "closed", "no_host", "self_host"])
def test_flag_on_a_target_the_ledger_cannot_place_is_todays_no_session_error(monkeypatch, flag_on, setup):
    fake = _install(monkeypatch, _ok)
    if setup == "two_hosts":
        _remote_session(sid=SID, host="contabo")
        _remote_session(sid="eeee5555", host="winbox")
    elif setup == "closed":
        _remote_session()
        with db_mod.get_conn() as conn:
            conn.execute("UPDATE c_level_sessions SET status='closed'")
    elif setup == "no_host":
        db_mod.register_cxo_session("cmo", SID)
    elif setup == "self_host":
        _remote_session(host="mac")
    with pytest.raises(ValueError, match="no active CMO session"):
        sc.send("cmo", "hello")
    assert _letters() == [] and fake.calls == []


def test_two_open_sessions_on_the_one_other_host_pick_the_newest(monkeypatch, flag_on):
    _remote_session(sid="old00000")
    with db_mod.get_conn() as conn:
        conn.execute("UPDATE c_level_sessions SET spawned_at='2026-01-01T00:00:00+00:00'")
    _remote_session(sid="new11111")
    _install(monkeypatch, _ok)
    sc.send("cmo", "hello")
    assert _letters()[0]["to_session"] == "new11111"


def test_send_to_worker_flag_on_is_a_letter_since_w33(monkeypatch, flag_on):
    """W3.3 reversed this test. It used to say: a DEV on another host still goes
    through _send_remote, because deliver_letter only wrote C-level boxes (and the
    flag-on send raised NotImplementedError for a Linux host). deliver_letter now
    writes a worker's box, so the message goes out as one letter and one verb. The
    full cases are in tests/test_w33_node_dispatch_windows.py."""
    fake = _install(monkeypatch, _ok)
    tid = "task-" + uuid.uuid4().hex[:8]
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db_mod.get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, project, role, status, title, description, depends_on, "
            "touches, host, worktree, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, "p", "developer", "in_progress", "t", "d", "[]", "[]", "contabo",
             "/opt/MoonieXHQ/Agents/Core/worktrees/x", ts, ts),
        )
    out = sw.send(tid, "hello")
    assert out.startswith(f"delivered to Developer ({tid}) on contabo")
    (letter,) = _letters()
    assert (letter["to_host"], letter["to_role"], letter["to_session"]) == (
        "contabo", "developer", tid)
    assert fake.calls == [("contabo", "deliver_letter", (str(letter["id"]),))]


# ---------------------------------------------------------------------------
# dispatch_letter
# ---------------------------------------------------------------------------

def test_a_delivered_letter_is_never_sent_again(monkeypatch, flag_on):
    fake = _install(monkeypatch, _ok)
    lid = _letter()
    assert sc.dispatch_letter(lid) == "delivered"
    assert sc.dispatch_letter(lid) == "skipped"
    assert len(fake.calls) == 1
    assert db_mod.get_letter(lid)["attempts"] == 0


def test_a_failed_or_missing_letter_is_skipped_and_not_counted(monkeypatch, flag_on):
    fake = _install(monkeypatch, _down)
    lid = _letter()
    with db_mod.get_conn() as conn:
        conn.execute("UPDATE letters SET status='failed', attempts=5 WHERE id=?", (lid,))
    assert sc.dispatch_letter(lid) == "skipped"
    assert sc.dispatch_letter(99999) == "skipped"
    assert fake.calls == [] and db_mod.get_letter(lid)["attempts"] == 5


# ---------------------------------------------------------------------------
# watchdog
# ---------------------------------------------------------------------------

def test_watchdog_retries_once_per_pass_two_passes_two_attempts(monkeypatch, flag_on):
    fake = _install(monkeypatch, _down)
    lid = _letter()
    first = watchdog._retry_letters()
    assert first == [{"letter": lid, "host": "contabo", "outcome": "unreachable"}]
    assert db_mod.get_letter(lid)["attempts"] == 1
    watchdog._retry_letters()
    assert db_mod.get_letter(lid)["attempts"] == 2
    assert fake.calls == [("contabo", "deliver_letter", (str(lid),))] * 2


def test_watchdog_delivers_and_then_leaves_the_letter_alone(monkeypatch, flag_on):
    fake = _install(monkeypatch, _ok)
    lid = _letter()
    assert watchdog._retry_letters() == [{"letter": lid, "host": "contabo", "outcome": "delivered"}]
    assert db_mod.get_letter(lid)["status"] == "delivered"
    assert watchdog._retry_letters() == []
    assert len(fake.calls) == 1


def test_watchdog_stops_at_the_attempts_limit(monkeypatch, flag_on):
    fake = _install(monkeypatch, _down)
    lid = _letter()
    for _ in range(4):
        db_mod.record_letter_attempt(lid, "earlier")
    assert db_mod.get_letter(lid)["status"] == "pending"
    watchdog._retry_letters()  # the fifth attempt
    row = db_mod.get_letter(lid)
    assert row["attempts"] == 5 and row["status"] == "failed"
    assert watchdog._retry_letters() == []
    assert len(fake.calls) == 1


def test_a_host_that_does_not_answer_ends_its_turn_and_spares_the_rest(monkeypatch, flag_on):
    """One outage must not spend an attempt of every queued letter in the same pass."""
    fake = _install(monkeypatch, _down)
    first, second = _letter(body="one"), _letter(body="two")
    watchdog._retry_letters()
    assert db_mod.get_letter(first)["attempts"] == 1
    assert db_mod.get_letter(second)["attempts"] == 0
    assert fake.calls == [("contabo", "deliver_letter", (str(first),))]


def test_a_refusal_does_not_end_the_hosts_turn(monkeypatch, flag_on):
    fake = _install(monkeypatch, _refused)
    first, second = _letter(body="one"), _letter(body="two")
    watchdog._retry_letters()
    assert db_mod.get_letter(first)["attempts"] == 1
    assert db_mod.get_letter(second)["attempts"] == 1
    assert len(fake.calls) == 2


def test_watchdog_never_dials_this_host_or_reads_letters_for_it(monkeypatch, flag_on):
    fake = _install(monkeypatch, _ok)
    own = _letter(host="mac")
    assert watchdog._retry_letters() == []
    assert fake.calls == [] and db_mod.get_letter(own)["status"] == "pending"


def test_each_host_gets_its_own_letters(monkeypatch, flag_on):
    fake = _install(monkeypatch, _ok)
    a, b = _letter(host="contabo"), _letter(host="winbox")
    watchdog._retry_letters()
    assert sorted(fake.calls) == sorted([("contabo", "deliver_letter", (str(a),)),
                                         ("winbox", "deliver_letter", (str(b),))])


def test_on_one_shared_ledger_only_the_sending_host_retries_a_letter(monkeypatch, flag_on):
    """Host A ("mac") sent a letter to C ("contabo"). Host B ("winbox") reads the same
    ledger: its watchdog must not dial; A's does. Otherwise the receiver gets it twice."""
    fake = _install(monkeypatch, _down)
    lid = _letter(host="contabo", from_host="mac")

    _as_host(monkeypatch, "winbox")
    assert watchdog._retry_letters() == []
    assert fake.calls == [] and db_mod.get_letter(lid)["attempts"] == 0

    _as_host(monkeypatch, "mac")
    assert watchdog._retry_letters() == [{"letter": lid, "host": "contabo", "outcome": "unreachable"}]
    assert fake.calls == [("contabo", "deliver_letter", (str(lid),))]
    assert db_mod.get_letter(lid)["attempts"] == 1


def test_a_letter_with_no_from_host_is_retried_by_nobody(monkeypatch, flag_on):
    fake = _install(monkeypatch, _ok)
    lid = _letter(host="contabo", from_host=None)
    for host in ("mac", "winbox", "contabo"):
        _as_host(monkeypatch, host)
        assert watchdog._retry_letters() == []
    assert fake.calls == []
    row = db_mod.get_letter(lid)
    assert row["status"] == "pending" and row["attempts"] == 0


def test_pending_letters_filters_on_from_host_and_only_when_asked():
    a = _letter(from_host="mac")
    b = _letter(from_host="winbox")
    c = _letter(from_host=None)
    assert [l["id"] for l in db_mod.pending_letters("contabo")] == [a, b, c]
    assert [l["id"] for l in db_mod.pending_letters("contabo", from_host="mac")] == [a]
    assert [l["id"] for l in db_mod.pending_letters("contabo", from_host="winbox")] == [b]
    assert db_mod.pending_letters("contabo", from_host="contabo") == []


def test_an_old_letters_table_gains_from_host_and_its_old_row_belongs_to_nobody(monkeypatch, tmp_path, flag_on):
    old = tmp_path / "old.db"
    conn = sqlite3.connect(old)
    conn.executescript(
        "CREATE TABLE letters (id INTEGER PRIMARY KEY AUTOINCREMENT, to_host TEXT, to_role TEXT,"
        " to_session TEXT, from_role TEXT, from_session TEXT, body TEXT NOT NULL,"
        " status TEXT NOT NULL DEFAULT 'pending', created_at TEXT, delivered_at TEXT,"
        " attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT);"
        "INSERT INTO letters (to_host, to_role, body) VALUES ('contabo', 'cmo', 'written before');"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_mod, "DB_PATH", old)
    db_mod.init()
    db_mod.init()  # idempotent
    [row] = _letters()
    assert row["body"] == "written before" and row["from_host"] is None
    fake = _install(monkeypatch, _ok)
    assert watchdog._retry_letters() == [] and fake.calls == []
    assert db_mod.create_letter("contabo", "cmo", "new", from_host="mac") > row["id"]


def test_postgres_side_uses_the_same_from_host_migration_loop():
    """No PG_SCHEMA change: init_schema() runs the ADD COLUMN loop on top of it for
    both backends (PRAGMA table_info is translated, the ALTER needs no translation)."""
    assert [c for c, _ in db_mod._LETTERS_MIGRATION] == ["from_host", "kind", "prio"]
    sql = db_mod.db_pg._translate("PRAGMA table_info(letters)")
    assert sql and "information_schema.columns" in sql and "'letters'" in sql
    for col, coltype in db_mod._LETTERS_MIGRATION:
        ddl = f"ALTER TABLE letters ADD COLUMN {col} {coltype}"
        assert db_mod.db_pg._translate(ddl) == ddl


def test_flag_off_the_retry_pass_does_nothing(monkeypatch):
    _no_mesh(monkeypatch)

    def boom(*a, **kw):
        raise AssertionError("the ledger must not be read with the flag off")
    monkeypatch.setattr(db_mod, "pending_letters", boom)
    lid = _letter()
    assert watchdog._retry_letters() == []
    assert db_mod.get_letter(lid)["attempts"] == 0


def test_scan_once_runs_the_letter_pass_once(monkeypatch, flag_on):
    monkeypatch.setattr(watchdog, "gc_stale_tasks", lambda: [])
    monkeypatch.setattr(watchdog, "sweep_terminal_surfaces", lambda: [])
    monkeypatch.setattr(watchdog, "_drain_disk_queue", lambda: None)
    monkeypatch.setattr(watchdog.work_watch, "watch",
                        lambda: {"alerted": [], "lungnote_filed": [], "green": []})
    fake = _install(monkeypatch, _down)
    lid = _letter()
    watchdog.scan_once()
    watchdog.scan_once()
    assert fake.calls == [("contabo", "deliver_letter", (str(lid),))] * 2
    assert db_mod.get_letter(lid)["attempts"] == 2


# ---------------------------------------------------------------------------
# A Project Head started from another host answers its owner, not a local namesake
# (2026-12-23: PaseoTest's reply on the Mac went to an old CTO session there)
# ---------------------------------------------------------------------------

PH = "cccc3333"


@pytest.fixture(params=["tmux", "paseo"])
def ph(monkeypatch, request):
    """This process is Project Head #cccc3333, started by cmo-aaaa1111, in either runner."""
    if request.param == "paseo":
        (sc.LOCKS_DIR / f"project_head-{PH}.paseo").write_text(str(uuid.uuid4()))
    monkeypatch.setenv("CXO_ROLE", "project_head")
    monkeypatch.setenv("CXO_SESSION_ID", PH)
    monkeypatch.setenv("ORG_PH_LANE", "cmo")
    record = sc.LOCKS_DIR / f"project_head-{PH}.spawned_by"
    record.write_text(f"cxo:cmo:{SID}")
    record.chmod(0o600)
    monkeypatch.setattr(sc, "wake_for_letter", lambda *a, **kw: None)


def test_a_ph_reply_waits_on_the_hub_for_an_owner_on_another_host(monkeypatch, ph):
    _no_mesh(monkeypatch)
    _remote_session()
    _local_session()
    assert sc.send("cmo", "answer").startswith("queued for contabo, whose watchdog collects it")
    [row] = _letters()
    assert (row["to_host"], row["to_session"], row["from_host"], row["status"]) == ("contabo", SID, "mac", "pending")
    assert (row["from_role"], row["from_session"]) == ("project_head", PH)
    assert not list(mailbox.INBOX_ROOT.rglob("*.md"))


def test_a_ph_reply_is_dialled_when_the_mesh_is_on(monkeypatch, ph, flag_on):
    fake = _install(monkeypatch, _ok)
    _remote_session()
    _local_session()
    assert sc.send("cmo", "answer").startswith("delivered to")
    [row] = _letters()
    assert fake.calls == [("contabo", "deliver_letter", (str(row["id"]),))]


def test_a_ph_whose_owner_has_ended_writes_to_the_lane_as_before(monkeypatch, ph):
    _no_mesh(monkeypatch)
    _remote_session()
    with db_mod.get_conn() as conn:
        conn.execute("UPDATE c_level_sessions SET status='abandoned'")
    _local_session()
    said = sc.send("cmo", "answer")
    assert "#bbbb2222" in said and _letters() == []
    assert f"your owner cmo-{SID} is not open on any host, so this went to cmo-bbbb2222" in said


def test_an_owners_host_that_does_not_answer_keeps_the_letter_for_the_owner(monkeypatch, ph, flag_on):
    _install(monkeypatch, _down)
    _remote_session()
    _local_session()
    assert sc.send("cmo", "answer").startswith("queued for contabo")
    [row] = _letters()
    assert (row["to_session"], row["status"]) == (SID, "pending")
    assert not list(mailbox.INBOX_ROOT.rglob("*.md"))


def test_a_ph_reply_is_refused_when_the_ledger_cannot_say_where_the_owner_is(monkeypatch, ph):
    _local_session()

    def boom():
        raise sqlite3.OperationalError("down")
    monkeypatch.setattr(sc.db, "get_conn", boom)
    with pytest.raises(ValueError, match="nothing was sent"):
        sc.send("cmo", "answer")


def test_the_watchdog_collects_letters_left_for_this_host(monkeypatch):
    """With the mesh flag off, so nothing old is retried."""
    monkeypatch.setenv("ORG_LETTER_COLLECT", "1")
    fake = _install(monkeypatch, _ok)
    _as_host(monkeypatch, "contabo")
    left = _letter()
    _letter(from_host=None)
    _letter(from_host="contabo")
    _letter(host="winbox")
    assert watchdog._collect_letters() == [{"letter": left, "from": "mac", "outcome": "delivered"}]
    assert fake.calls == [("contabo", "deliver_letter", (str(left),))]
    assert watchdog._collect_letters() == []


def test_the_mesh_flag_alone_collects_nothing(monkeypatch, flag_on):
    _no_mesh(monkeypatch)
    _as_host(monkeypatch, "contabo")
    _letter()
    assert watchdog._collect_letters() == []
