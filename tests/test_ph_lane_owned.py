"""Tests for PR B: shared current_lane_clevel helper, parse_spawned_by, and ask_run colon fix."""
from __future__ import annotations

from pathlib import Path

from lib import roles
from tools import ask_run


def test_parse_spawned_by():
    assert roles.parse_spawned_by("cxo:cmo:e785343f") == ("cmo", "e785343f")
    assert roles.parse_spawned_by("clevel:cto:c93d9ff5") == ("cto", "c93d9ff5")
    assert roles.parse_spawned_by("cxo:invalid:12345678") is None
    assert roles.parse_spawned_by("cmo-e785343f") is None
    assert roles.parse_spawned_by("") is None


def test_current_lane_clevel_none_one_two_other_lane(tmp_path: Path):
    # None live
    assert roles.current_lane_clevel("cmo", tmp_path) is None

    # Another lane live only -> never falls back to another lane
    (tmp_path / "cto-11111111.lock").write_text("1")
    assert roles.current_lane_clevel("cmo", tmp_path) is None
    assert roles.current_lane_clevel("cto", tmp_path) == "11111111"

    # Two live without active pointer -> None
    (tmp_path / "cto-22222222.paseo").write_text("uuid")
    assert roles.current_lane_clevel("cto", tmp_path) is None

    # Active pointer breaks the tie cleanly when that session is live
    (tmp_path / "cto-active").write_text("22222222\n")
    assert roles.current_lane_clevel("cto", tmp_path) == "22222222"

    # Invalid lane -> None
    assert roles.current_lane_clevel("not_a_lane", tmp_path) is None


def test_ask_run_reads_colon_spawned_by(tmp_path: Path, monkeypatch):
    locks = tmp_path / "state" / "locks"
    locks.mkdir(parents=True)
    (locks / "project_head-abcd1234.project").write_text("CtoTools")
    (locks / "project_head-abcd1234.spawned_by").write_text("cxo:cto:c93d9ff5")
    monkeypatch.setattr(ask_run, "ROOT", tmp_path)
    meta = ask_run._requester_project("project_head-abcd1234", env={"AGY_AUTO_BIND_IN_TEST": "1"})
    assert meta.get("project") == "CtoTools"
    assert meta.get("lane") == "cto"
