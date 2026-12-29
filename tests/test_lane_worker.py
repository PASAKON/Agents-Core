"""Tests for tools/lane_worker.py (fakes only: no spawn, no network, no hub)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from lib import db
from lib.router import HostPick
from tools import lane_worker, worker_reap


def test_cli_has_no_caller_role_or_sid_flags():
    parser = lane_worker.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--caller-role", "cto", "list"])
    with pytest.raises(SystemExit):
        parser.parse_args(["--caller-sid", "c93d9ff5", "list"])


def test_refuses_non_clevel_caller(tmp_path: Path):
    brief = tmp_path / "b.md"
    brief.write_text("# Do thing\nDetails\n", encoding="utf-8")

    for bad_role in ("", "developer", "project_head", "ceo", "unknown"):
        with pytest.raises(lane_worker.Refused, match="C-level"):
            lane_worker.cmd_open(
                role="developer", project="CtoTools", kind="code", brief_file=str(brief),
                touches='["tools/x.py"]', caller_role=bad_role,
            )
        with pytest.raises(lane_worker.Refused, match="C-level"):
            lane_worker.cmd_list(caller_role=bad_role)
        with pytest.raises(lane_worker.Refused, match="C-level"):
            lane_worker.cmd_close("task-1", caller_role=bad_role)


def test_open_requires_touches_for_code_and_handles_delegate_failure(tmp_path: Path):
    brief = tmp_path / "b.md"
    brief.write_text("# Fix widget layout\nFull details here.\n", encoding="utf-8")
    seen = {}

    def fake_pick(task):
        seen["pick"] = task
        return HostPick("contabo", "host: contabo")

    def fake_create(**kw):
        seen["create"] = kw
        return "task-abcd1234"

    # Missing touches for kind=code -> refused
    with pytest.raises(lane_worker.Refused, match="--touches"):
        lane_worker.cmd_open(
            role="developer", project="CtoTools", kind="code", brief_file=str(brief),
            caller_role="cto", caller_sid="c93d9ff5",
            pick_fn=fake_pick, create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
        )

    # Delegate returns error -> refused with task id
    with pytest.raises(lane_worker.Refused, match="task-abcd1234.*boom"):
        lane_worker.cmd_open(
            role="developer", project="CtoTools", kind="code", brief_file=str(brief),
            touches=json.dumps(["tools/x.py"]),
            caller_role="cto", caller_sid="c93d9ff5",
            pick_fn=fake_pick, create_fn=fake_create,
            delegate_fn=lambda *a, **k: {"ok": False, "error": "boom"},
        )

    # Delegate raises -> refused with task id
    def boom_delegate(*a, **k):
        raise RuntimeError("spawn crashed")

    with pytest.raises(lane_worker.Refused, match="task-abcd1234.*spawn crashed"):
        lane_worker.cmd_open(
            role="developer", project="CtoTools", kind="code", brief_file=str(brief),
            touches=json.dumps(["tools/x.py"]),
            caller_role="cto", caller_sid="c93d9ff5",
            pick_fn=fake_pick, create_fn=fake_create, delegate_fn=boom_delegate,
        )

    # Happy path passes touches through
    async def ok_delegate(task_id, *, host=None, dry_run=False):
        seen["delegate"] = (task_id, host, dry_run)
        return {"ok": True}

    out = lane_worker.cmd_open(
        role="developer", project="CtoTools", kind="code", brief_file=str(brief),
        touches='["tools/x.py", "tests/test_x.py"]',
        caller_role="cto", caller_sid="c93d9ff5",
        pick_fn=fake_pick, create_fn=fake_create, delegate_fn=ok_delegate,
    )
    assert out["task_id"] == "task-abcd1234"
    assert seen["create"]["touches"] == ["tools/x.py", "tests/test_x.py"]
    assert seen["delegate"] == ("task-abcd1234", "contabo", False)


def test_close_stops_first_and_uses_valid_status():
    events = []

    def stop_ok(task, lane):
        events.append(("stop", task["id"], lane))
        return {"ok": True}

    def update_checked(tid, status, *, actor):
        assert status in db.VALID_STATUS, f"{status!r} not in VALID_STATUS"
        events.append(("update", tid, status, actor))

    # Active/unfinished task -> refused without force_cancel; explicit force_cancel stops first then cancels
    with pytest.raises(lane_worker.Refused, match="unfinished_status"):
        lane_worker.cmd_close(
            "task-3", caller_role="cto", caller_sid="c93d9ff5",
            get_fn=lambda _id: {"id": "task-3", "owner_role": "cto", "owner_cto": "c93d9ff5", "status": "in_progress"},
            unpushed_fn=lambda _t: None,
            stop_fn=stop_ok,
            update_fn=update_checked,
        )
    res = lane_worker.cmd_close(
        "task-3", caller_role="cto", caller_sid="c93d9ff5", force_cancel=True,
        get_fn=lambda _id: {"id": "task-3", "owner_role": "cto", "owner_cto": "c93d9ff5", "status": "in_progress"},
        unpushed_fn=lambda _t: None,
        stop_fn=stop_ok,
        update_fn=update_checked,
    )
    assert res == {"task_id": "task-3", "lane": "cto", "status": "cancelled"}
    assert events == [
        ("stop", "task-3", "cto"),
        ("update", "task-3", "cancelled", "cto-c93d9ff5"),
    ]

    # Already done/merged (and review with explicit force_cancel) -> leaves status untouched
    for st in ("done", "merged", "review"):
        events.clear()
        res2 = lane_worker.cmd_close(
            "task-4", caller_role="cto", caller_sid="c93d9ff5", force_cancel=(st == "review"),
            get_fn=lambda _id, s=st: {"id": "task-4", "owner_role": "cto", "owner_cto": "c93d9ff5", "status": s},
            unpushed_fn=lambda _t: None,
            stop_fn=stop_ok,
            update_fn=update_checked,
        )
        assert res2["status"] == st
        assert events == [("stop", "task-4", "cto")]


def test_close_checks_owner_lane_and_unpushed_work():
    with pytest.raises(lane_worker.Refused, match="CMO.*e785343f"):
        lane_worker.cmd_close(
            "task-1", caller_role="cto", caller_sid="c93d9ff5",
            get_fn=lambda _id: {"id": "task-1", "owner_role": "cmo", "owner_cto": "e785343f"},
        )

    with pytest.raises(lane_worker.Refused, match="unpushed commit"):
        lane_worker.cmd_close(
            "task-2", caller_role="cto", caller_sid="c93d9ff5",
            get_fn=lambda _id: {"id": "task-2", "owner_role": "cto", "owner_cto": "c93d9ff5"},
            unpushed_fn=lambda _t: "2 unpushed commit(s) in worktrees/x",
        )


def test_unpushed_reason_checks_origin_for_remote_or_missing_worktree(monkeypatch):
    def fake_run_missing(cmd, **kw):
        assert cmd[:4] == ["git", "ls-remote", "--exit-code", "--heads"]
        return subprocess.CompletedProcess(cmd, 2, "", "")

    def fake_run_found(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, "abc\trefs/heads/ph/x\n", "")

    remote_task = {"id": "t-r", "host": "mac", "branch": "ph/x", "worktree_path": "/nonexistent/path"}
    monkeypatch.setattr(subprocess, "run", fake_run_missing)
    why = lane_worker._unpushed_reason(remote_task, this_host="contabo")
    assert why and "not found on origin" in why

    no_branch = {"id": "t-nb", "host": "mac", "worktree_path": "/nonexistent/path"}
    assert "no branch recorded" in lane_worker._unpushed_reason(no_branch, this_host="contabo")

    monkeypatch.setattr(subprocess, "run", fake_run_found)
    assert lane_worker._unpushed_reason(remote_task, this_host="contabo") is None


def test_stop_worker_routes_remote_and_local(monkeypatch):
    called = []
    monkeypatch.setattr(
        worker_reap, "close_remote",
        lambda task, *, reason, allow_review=False: called.append(("remote", task["host"], allow_review)) or {"ok": True},
    )
    monkeypatch.setattr(
        worker_reap, "close_dev",
        lambda tid, *, reason: called.append(("local", tid)) or {"ok": True},
    )
    lane_worker._stop_worker({"id": "t1", "host": "winbox"}, "cto", this_host="contabo")
    lane_worker._stop_worker({"id": "t2", "host": "contabo"}, "cto", this_host="contabo")
    assert called == [("remote", "winbox", True), ("local", "t2")]

    # Remote refusal names host
    monkeypatch.setattr(
        worker_reap, "close_remote",
        lambda task, *, reason, allow_review=False: {"refused": "no ssh"},
    )
    with pytest.raises(lane_worker.Refused, match="winbox.*no ssh"):
        lane_worker._stop_worker({"id": "t3", "host": "winbox"}, "cto", this_host="contabo")


def test_list_returns_only_open_workers_for_caller_lane():
    rows = [
        {"id": "task-a", "role": "developer", "project": "CtoTools", "owner_role": "cto", "host": "contabo", "status": "in_progress", "title": "A"},
        {"id": "task-b", "role": "developer", "project": "CtoTools", "owner_role": "cto", "host": "contabo", "status": "done", "title": "B"},
        {"id": "task-c", "role": "script_writer", "project": "BlackLiquidity", "owner_role": "cmo", "host": "mac", "status": "pending", "title": "C"},
    ]
    out = lane_worker.cmd_list(caller_role="cto", list_fn=lambda: rows)
    assert [r["id"] for r in out] == ["task-a"]


def test_check_origin_branch_asks_the_tasks_own_project_repo(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cwd"] = kw.get("cwd")
        return subprocess.CompletedProcess(cmd, 0, "abc\trefs/heads/ph/x\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(lane_worker.config, "self_host", lambda: "contabo")
    monkeypatch.setattr(lane_worker.config, "project_path_for_host", lambda p, h: f"/repos/{h}/{p}")
    assert lane_worker._check_origin_branch({"branch": "ph/x", "project": "console"}, "n") is None
    assert seen["cwd"] == "/repos/contabo/console"

    def no_path(p, h):
        raise ValueError("no path configured")

    monkeypatch.setattr(lane_worker.config, "project_path_for_host", no_path)
    why = lane_worker._check_origin_branch({"branch": "ph/x", "project": "zzz"}, "n")
    assert why and "no path configured" in why


def test_project_head_can_delegate_workers_inside_its_own_scope(tmp_path: Path, monkeypatch):
    brief = tmp_path / "b.md"
    brief.write_text("# Build helper\nDetails.\n", encoding="utf-8")
    monkeypatch.setenv("ORG_PH_LANE", "cto")
    monkeypatch.setenv("ORG_PH_PROJECT", "CtoTools")
    created = []

    def fake_create(**kw):
        created.append(kw)
        return "task-ph000001"

    # Real names: CtoTools resolves to hub project key mooniex-agents!
    out = lane_worker.cmd_open(
        role="developer",
        project="mooniex-agents",
        kind="code",
        brief_file=str(brief),
        touches='["tools/a.py"]',
        caller_role="project_head",
        caller_sid="42d94121",
        list_fn=lambda: [],
        pick_fn=lambda _t: HostPick("contabo", "contabo"),
        create_fn=fake_create,
        delegate_fn=lambda *a, **k: {"ok": True},
    )
    assert out["task_id"] == "task-ph000001"
    assert created[0]["owner_role"] == "project_head"
    assert created[0]["owner_cto"] == "42d94121"
    assert created[0]["project"] == "mooniex-agents"

    # Real name ExpertAdvisor -> mooniex-expertadvisor allowed, mooniex-agents refused!
    monkeypatch.setenv("ORG_PH_PROJECT", "ExpertAdvisor")
    out_ea = lane_worker.cmd_open(
        role="developer", project="mooniex-expertadvisor", kind="code", brief_file=str(brief),
        touches='["ea/x.mq5"]', caller_role="project_head", caller_sid="42d94121",
        list_fn=lambda: [], pick_fn=lambda _t: HostPick("winbox", "winbox"),
        create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
    )
    assert out_ea["project"] == "mooniex-expertadvisor"
    with pytest.raises(lane_worker.Refused, match="outside its scope"):
        lane_worker.cmd_open(
            role="developer", project="mooniex-agents", kind="code", brief_file=str(brief),
            touches='["tools/a.py"]', caller_role="project_head", caller_sid="42d94121",
            list_fn=lambda: [], pick_fn=lambda _t: HostPick("contabo", "contabo"),
            create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
        )

    # Unmapped PH project name -> refused naming it!
    monkeypatch.setenv("ORG_PH_PROJECT", "UnmappedProj")
    with pytest.raises(lane_worker.Refused, match="UnmappedProj"):
        lane_worker.cmd_open(
            role="developer", project="mooniex-agents", kind="code", brief_file=str(brief),
            touches='["tools/a.py"]', caller_role="project_head", caller_sid="42d94121",
            list_fn=lambda: [], pick_fn=lambda _t: HostPick("contabo", "contabo"),
            create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
        )

    # Reset to CtoTools for remaining checks.
    monkeypatch.setenv("ORG_PH_PROJECT", "CtoTools")

    # PM (project_manager) MUST NEVER dispatch!
    with pytest.raises(lane_worker.Refused, match="project_head"):
        lane_worker.cmd_open(
            role="developer", project="mooniex-agents", kind="code", brief_file=str(brief),
            touches='["tools/a.py"]', caller_role="project_manager", caller_sid="aaaaaaaa",
            list_fn=lambda: [], pick_fn=lambda _t: HostPick("contabo", "contabo"),
            create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
        )

    # Passing scope arg must be rejected (cannot widen scope).
    with pytest.raises(TypeError):
        lane_worker.cmd_open(
            role="developer", project="mooniex-expertadvisor", kind="code", brief_file=str(brief),
            touches='["tools/a.py"]', caller_role="project_head", caller_sid="42d94121",
            scope="mooniex-expertadvisor",
        )

    # Delegating a non-worker (e.g. another PH or executive) -> refused!
    with pytest.raises(lane_worker.Refused, match="only worker roles"):
        lane_worker.cmd_open(
            role="project_head", project="mooniex-agents", kind="code", brief_file=str(brief),
            touches='["tools/a.py"]', caller_role="project_head", caller_sid="42d94121",
            list_fn=lambda: [], pick_fn=lambda _t: HostPick("contabo", "contabo"),
            create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
        )

    # Cap pre-check uses delegate's _PH_LIVE_STATUSES and refuses BEFORE create_task (0 new tasks!).
    created.clear()
    live_rows = [
        {"id": f"t-{i}", "owner_role": "project_head", "owner_cto": "42d94121", "status": "in_progress"}
        for i in range(4)
    ]
    with pytest.raises(lane_worker.Refused, match="worker cap: 4/4"):
        lane_worker.cmd_open(
            role="developer", project="mooniex-agents", kind="code", brief_file=str(brief),
            touches='["tools/a.py"]', caller_role="project_head", caller_sid="42d94121",
            list_fn=lambda: live_rows, pick_fn=lambda _t: HostPick("contabo", "contabo"),
            create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
        )
    assert len(created) == 0

    # Default (list_fn=None) still calls db.list_tasks for _PH_LIVE_STATUSES before create_task!
    monkeypatch.setattr(
        lane_worker.db, "list_tasks",
        lambda status=None, owner_cto=None, limit=500: (
            [{"id": f"d-{i}", "owner_role": "project_head", "owner_cto": "42d94121", "status": status} for i in range(4)]
            if status == "in_progress" else []
        ),
    )
    with pytest.raises(lane_worker.Refused, match="worker cap: 4/4"):
        lane_worker.cmd_open(
            role="developer", project="mooniex-agents", kind="code", brief_file=str(brief),
            touches='["tools/a.py"]', caller_role="project_head", caller_sid="42d94121",
            pick_fn=lambda _t: HostPick("contabo", "contabo"),
            create_fn=fake_create, delegate_fn=lambda *a, **k: {"ok": True},
        )
    assert len(created) == 0

    # PH cmd_list sees only its own delegated workers (not another PH's).
    mixed = [
        {"id": "mine", "owner_role": "project_head", "owner_cto": "42d94121", "status": "in_progress"},
        {"id": "other", "owner_role": "project_head", "owner_cto": "99999999", "status": "in_progress"},
    ]
    assert [r["id"] for r in lane_worker.cmd_list(caller_role="project_head", caller_sid="42d94121", list_fn=lambda: mixed)] == ["mine"]
