"""Tests for tools/lane_worker.py (fakes only: no spawn, no network, no hub)."""
from __future__ import annotations

from pathlib import Path

import pytest

from lib.router import HostPick
from tools import lane_worker


def test_refuses_non_clevel_caller(tmp_path: Path):
    brief = tmp_path / "b.md"
    brief.write_text("# Do thing\nDetails\n", encoding="utf-8")

    for bad_role in ("", "developer", "project_head", "ceo", "unknown"):
        with pytest.raises(lane_worker.Refused, match="C-level"):
            lane_worker.cmd_open(
                role="developer", project="CtoTools", kind="code", brief_file=str(brief),
                caller_role=bad_role,
            )
        with pytest.raises(lane_worker.Refused, match="C-level"):
            lane_worker.cmd_list(caller_role=bad_role)
        with pytest.raises(lane_worker.Refused, match="C-level"):
            lane_worker.cmd_close("task-1", caller_role=bad_role)


def test_open_uses_router_create_and_delegate(tmp_path: Path):
    brief = tmp_path / "b.md"
    brief.write_text("# Fix widget layout\nFull details here.\n", encoding="utf-8")
    seen = {}

    def fake_pick(task):
        seen["pick"] = task
        return HostPick("contabo", "host: contabo")

    def fake_create(**kw):
        seen["create"] = kw
        return "task-abcd1234"

    async def fake_delegate(task_id, *, host=None, dry_run=False):
        seen["delegate"] = (task_id, host, dry_run)
        return {"ok": True}

    out = lane_worker.cmd_open(
        role="developer", project="CtoTools", kind="code", brief_file=str(brief),
        caller_role="cto", caller_sid="c93d9ff5",
        pick_fn=fake_pick, create_fn=fake_create, delegate_fn=fake_delegate,
    )
    assert out["task_id"] == "task-abcd1234"
    assert out["host"] == "contabo"
    assert seen["pick"]["kind"] == "code"
    assert seen["create"]["owner_role"] == "cto"
    assert seen["create"]["owner_cto"] == "c93d9ff5"
    assert seen["create"]["host"] == "contabo"
    assert seen["create"]["title"] == "Fix widget layout"
    assert seen["delegate"] == ("task-abcd1234", "contabo", False)


def test_open_refuses_unknown_kind_and_no_host(tmp_path: Path):
    brief = tmp_path / "b.md"
    brief.write_text("# Work\n", encoding="utf-8")

    with pytest.raises(lane_worker.Refused, match="unknown kind"):
        lane_worker.cmd_open(
            role="developer", project="CtoTools", kind="teleport", brief_file=str(brief),
            caller_role="cto",
        )

    with pytest.raises(lane_worker.Refused, match="no_host"):
        lane_worker.cmd_open(
            role="developer", project="CtoTools", kind="code", brief_file=str(brief),
            caller_role="cto",
            pick_fn=lambda _t: HostPick(None, "no_host: contabo(full 3/3)"),
        )


def test_close_checks_owner_lane_and_unpushed_work():
    updated = []
    # Other lane -> refused, names owner
    with pytest.raises(lane_worker.Refused, match="CMO.*e785343f"):
        lane_worker.cmd_close(
            "task-1", caller_role="cto", caller_sid="c93d9ff5",
            get_fn=lambda _id: {"id": "task-1", "owner_role": "cmo", "owner_cto": "e785343f"},
        )

    # Same lane, unpushed work -> refused
    with pytest.raises(lane_worker.Refused, match="unpushed commit"):
        lane_worker.cmd_close(
            "task-2", caller_role="cto", caller_sid="c93d9ff5",
            get_fn=lambda _id: {"id": "task-2", "owner_role": "cto", "owner_cto": "c93d9ff5"},
            unpushed_fn=lambda _t: "2 unpushed commit(s) in worktrees/x",
        )

    # Same lane, clean & pushed -> closed
    res = lane_worker.cmd_close(
        "task-3", caller_role="cto", caller_sid="c93d9ff5",
        get_fn=lambda _id: {"id": "task-3", "owner_role": "cto", "owner_cto": "c93d9ff5"},
        unpushed_fn=lambda _t: None,
        update_fn=lambda tid, status, *, actor: updated.append((tid, status, actor)),
    )
    assert res == {"task_id": "task-3", "lane": "cto", "status": "closed"}
    assert updated == [("task-3", "closed", "cto-c93d9ff5")]


def test_list_returns_only_open_workers_for_caller_lane(capsys):
    rows = [
        {"id": "task-a", "role": "developer", "project": "CtoTools", "owner_role": "cto", "host": "contabo", "status": "in_progress", "title": "A"},
        {"id": "task-b", "role": "developer", "project": "CtoTools", "owner_role": "cto", "host": "contabo", "status": "done", "title": "B"},
        {"id": "task-c", "role": "script_writer", "project": "BlackLiquidity", "owner_role": "cmo", "host": "mac", "status": "pending", "title": "C"},
    ]
    out = lane_worker.cmd_list(caller_role="cto", list_fn=lambda: rows)
    assert [r["id"] for r in out] == ["task-a"]
    line = lane_worker._format_row(out[0])
    assert "task-a" in line and "in_progress" in line and "contabo" in line
