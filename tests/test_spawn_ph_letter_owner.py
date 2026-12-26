"""A Paseo Project Head whose owner runs on another AI (no live_sessions row): letters only."""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from lib import db
from tools import spawn_ph, whois
from test_node_dispatch_spawn_ph import OWNER, PH, _hub_row, _no_hub_registry, box, mac  # noqa: F401
from test_paseo_mesh import paseo, start, started  # noqa: F401

real_check = spawn_ph.letter_only_owner


def _hub(monkeypatch, live, status):
    class Conn:
        def execute(self, sql, args):
            assert args == ("cto", OWNER)
            return self

        def fetchone(self):
            return (status,) if status else None

    @contextmanager
    def conn(readonly=False):
        assert readonly
        yield Conn()

    monkeypatch.setattr(whois, "_snapshot", lambda: live)
    monkeypatch.setattr(db, "get_conn", conn)


@pytest.mark.parametrize("live,status,want", [
    ([], "open", True),
    ([], "closed", False),
    ([], "saved", False),
    ([], None, False),                                   # not in the register
    ([_hub_row()], "open", False),                       # on Claude: owner_uuid answers
    ([_hub_row(verified=False)], "open", False),         # a row nobody claims keeps its refusal
    ([_hub_row(stale=True)], "open", False),
    ([_hub_row(role="cmo")], "open", False),             # the id shows under another role
])
def test_only_an_open_session_with_no_live_row_is_letter_only(monkeypatch, live, status, want):
    _hub(monkeypatch, live, status)
    assert real_check("cto", OWNER) is want


def test_a_dead_hub_refuses_and_names_no_dsn(monkeypatch):
    def boom():
        raise RuntimeError("postgresql://user:NOT-A-PASSWORD@hub.invalid/db")
    monkeypatch.setattr(whois, "_snapshot", boom)
    with pytest.raises(spawn_ph.Refused) as e:
        real_check("cto", OWNER)
    assert "hub unreachable (RuntimeError)" in str(e.value) and "hub.invalid" not in str(e.value)


def test_a_paseo_start_for_a_letter_only_owner_says_letters_only(paseo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spawn_ph, "letter_only_owner", lambda lane, sid: True)
    sid = started("paseo")["session_id"]
    text = (paseo.briefs / f"{PH}-{sid}.md").read_text()
    assert text.startswith(spawn_ph.MESH_LETTER_ONLY_BRIEF.format(owner=f"cto-{OWNER}"))
    assert "tools.whois" not in text and "from= attribute" not in text
    assert (paseo.locks / f"{PH}-{sid}.spawned_by").read_text() == f"cxo:cto:{OWNER}"
    paseo.owner_uuid.assert_not_called()


def test_tmux_never_takes_the_letter_only_path(paseo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spawn_ph, "letter_only_owner", lambda lane, sid: True)
    paseo.owner_uuid.side_effect = spawn_ph.Refused("cannot resolve owner")
    out, code = start()
    assert code == 2 and "cannot resolve owner" in out["error"]
    paseo.tmux_create.assert_not_called()
