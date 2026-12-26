"""tools/clevel_load.py: what waits for a C-level, and when it is too much."""
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import db, mailbox  # noqa: E402
from tools import clevel_load  # noqa: E402

SID = "aaaabbbb"
NOW = datetime(2026, 12, 24, 5, 0, tzinfo=timezone.utc)


@pytest.fixture
def world(monkeypatch):
    for name in ("ORG_LOAD_MAX_WAITING", "ORG_LOAD_MAX_WAIT_MIN"):
        monkeypatch.delenv(name, raising=False)
    box, ledger = [], sqlite3.connect(":memory:")
    ledger.row_factory = sqlite3.Row
    ledger.execute("CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, owner_cto TEXT, updated_at TEXT)")

    @contextmanager
    def conn(**_):
        yield ledger

    monkeypatch.setattr(db, "get_conn", conn)
    monkeypatch.setattr(mailbox, "list_letters", lambda *a, **k: box)

    def ago(minutes):
        return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    class World:
        def letter(self, minutes, kind="message", subject="please look"):
            box.append({"id": f"L-{len(box)}", "kind": kind, "subject": subject, "sent_at": ago(minutes)})

        def task(self, minutes, status="review", owner=SID):
            ledger.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?)", ("task-1", "a title", status, owner, ago(minutes)))
    return World()


def count():
    return clevel_load.count("cto", SID, now=NOW)


def test_nothing_waits(world):
    assert (count()["waiting"], count()["over"]) == (0, False)


def test_letters_that_need_no_action_do_not_count(world):
    world.letter(90, kind="report")
    world.letter(90, kind="fyi")
    world.letter(90, subject="report · normal · PR 7 is merged")  # the kind as plain text
    world.task(90, status="done")
    world.task(90, owner="ccccdddd")
    assert count()["waiting"] == 0


def test_two_new_items_are_within_the_limits(world):
    world.letter(1)
    world.task(2)
    assert (count()["waiting"], count()["oldest_min"], count()["over"]) == (2, 2, False)


def test_three_items_are_over(world):
    for _ in range(3):
        world.letter(1, kind="ask")
    assert count()["over"]


def test_one_old_item_is_over_and_is_named_first(world):
    world.letter(1)
    world.task(32)
    load = count()
    assert load["over"] and load["oldest_min"] == 32
    text = clevel_load.line(load)
    assert text.startswith("LOAD CTO: 2 waiting, oldest 32 min (review task-1: a title)")


def test_old_leftovers_are_counted_apart(world):
    for _ in range(4):
        world.letter(5 * 1440)
    load = count()
    assert (load["waiting"], load["stale"], load["over"]) == (0, 4, False)
    world.letter(20)
    load = count()
    assert load["over"] and load["waiting"] == 1 and "4 old leftovers" in clevel_load.line(load)


def test_the_limits_can_be_set(world, monkeypatch):
    world.letter(32)
    monkeypatch.setenv("ORG_LOAD_MAX_WAIT_MIN", "60")
    assert not count()["over"]
    monkeypatch.setenv("ORG_LOAD_MAX_WAITING", "1")
    assert count()["over"]


def test_an_unreadable_source_is_an_error_and_not_an_empty_queue(world, monkeypatch, capsys):
    def broken(**_):
        raise RuntimeError("postgresql://user:secret@host is down")
    monkeypatch.setattr(db, "get_conn", broken)
    assert clevel_load.main(["--role", "cto", "--session", SID]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "could not count" in out.err and "secret" not in out.err


def test_command_line(world, monkeypatch, capsys):
    real_count = clevel_load.count
    monkeypatch.setattr(
        clevel_load,
        "count",
        lambda role, sid, now=None: real_count(role, sid, now=NOW if now is None else now),
    )
    assert clevel_load.main(["--role", "cto", "--session", SID]) == 0 and capsys.readouterr().out == ""
    for _ in range(3):
        world.letter(1)
    assert clevel_load.main(["--role", "cto", "--session", SID]) == 1
    assert "Project Head" in capsys.readouterr().out
    assert clevel_load.main(["--role", "../x", "--session", SID]) == 2
