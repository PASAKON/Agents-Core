"""Tests for ORG-283133 S4: honest per-host running count, overlap rules, router & host_fill."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import capacity, presence, router  # noqa: E402
from tools import host_fill  # noqa: E402


def _rec(role: str, sid: str, host: str, state: str = "live", source: str = "paseo_local", provider: str = "agy") -> presence.PresenceRecord:
    return presence.PresenceRecord(
        role=role, sid=sid, job="", project="Demo", provider=provider, host=host,
        state=state, source=source, verified_at="2026-12-28T22:00:00Z", expires_at="2026-12-28T22:01:00Z",
    )


def _snap(records: list[presence.PresenceRecord], *, hub_ok: bool = True, paseo_ok: bool = True) -> dict[str, Any]:
    return {
        "hub_ok": hub_ok, "hub_error": "" if hub_ok else "hub_error:down",
        "paseo_ok": paseo_ok, "paseo_error": "" if paseo_ok else "paseo_timeout",
        "records": records,
    }


def _row(name: str, fill: float = 40.0, running: int = 0, max_workers: int = 3, **extra: Any) -> dict[str, Any]:
    return {
        "name": name, "online": True, "running": running, "max_workers": max_workers,
        "facts": {"ram_free_gb": 8.0, "ram_total_gb": 10.0, "free_gb": 70.0, "disk_total_gb": 100.0, "cpu_pct": fill},
        **extra,
    }


def test_mixed_load_fixture_per_host_counts():
    # 2 task workers + 3 PH rooms + 1 asleep room + 1 shadow tab (remote winbox!) + 1 timer job
    # plus 1 C-level room + 1 PM room (shown, never consume a worker slot!)
    snap = _snap([
        _rec("project_head", "ph000001", "contabo"),
        _rec("project_head", "ph000002", "contabo"),
        _rec("project_head", "ph000003", "contabo"),
        _rec("project_head", "ph000003", "contabo", source="hub_live_sessions", provider="claude"),  # dup -> counted once
        _rec("project_head", "ph000004", "contabo", state="asleep"),
        _rec("project_head", "sh000001", "winbox", source="paseo_shadow", provider="shadow"),
        _rec("cto", "c93d9ff5", "contabo", source="hub_live_sessions", provider="claude"),
        _rec("project_manager", "pm000001", "contabo"),
    ])
    tasks = [
        {"id": "t1", "host": "contabo", "status": "in_progress", "pid": 101},
        {"id": "t2", "host": "contabo", "status": "in_progress", "pid": 102},
        {"id": "t3", "host": "contabo", "status": "in_progress", "pid": 103},  # dead pid -> ignored
    ]
    timers = [{"id": "org-cgo-daily.service", "host": "contabo", "kind": "timer"}]

    counts = capacity.count_running(
        ("contabo", "winbox", "mac"),
        snap=snap,
        tasks_fn=lambda: tasks,
        timers_fn=lambda: timers,
        pid_alive_fn=lambda pid: pid in (101, 102),
    )

    c = counts["contabo"]
    assert c["unknown"] is False and c["complete"] is True
    assert c["task_workers"] == 2
    assert c["ph_rooms"] == 3
    assert c["asleep_rooms"] == 1
    assert c["shadow_tabs"] == 0        # shadow tab belongs to winbox, NOT contabo!
    assert c["timer_jobs"] == 1
    assert c["clevel_rooms"] == 1
    assert c["pm_rooms"] == 1
    assert c["slots_used"] == 6         # 2 + 3 + 0 + 1 (C-level, PM, asleep excluded)

    w = counts["winbox"]
    assert w["shadow_tabs"] == 1
    assert w["ph_rooms"] == 0
    assert w["slots_used"] == 1

    m = counts["mac"]
    assert m["slots_used"] == 0


def test_unreadable_source_is_unknown_never_zero():
    # Unreadable Paseo list -> unknown=True, slots_used=None (never 0!)
    c1 = capacity.count_running(
        ("contabo",),
        snap=_snap([], paseo_ok=False),
        tasks_fn=lambda: [],
        timers_fn=lambda: [],
    )["contabo"]
    assert c1["unknown"] is True and c1["slots_used"] is None
    assert "paseo_timeout" in c1["errors"]

    # Unreadable tasks -> unknown=True, slots_used=None
    c2 = capacity.count_running(
        ("contabo",),
        snap=_snap([]),
        tasks_fn=lambda: (_ for _ in ()).throw(RuntimeError("db down")),
        timers_fn=lambda: [],
    )["contabo"]
    assert c2["unknown"] is True and c2["slots_used"] is None
    assert c2["task_workers"] is None

    # Unreadable timers -> unknown=True, slots_used=None
    c3 = capacity.count_running(
        ("contabo",),
        snap=_snap([]),
        tasks_fn=lambda: [],
        timers_fn=lambda: None,
    )["contabo"]
    assert c3["unknown"] is True and c3["slots_used"] is None
    assert c3["timer_jobs"] is None


def test_overlap_touches_leases_render_and_cgo_pull_window():
    # Disjoint jobs may overlap
    assert capacity.overlap_reason(
        {"id": "j2", "kind": "code", "touches": ["tools/b.py"], "leases": ["db_ro"]},
        [{"id": "j1", "kind": "code", "touches": ["tools/a.py"], "leases": ["browser_1"]}],
        host="contabo",
        now=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc),  # 19:00 TH
    ) is None

    # Shared path (exact or directory prefix) blocks
    assert "touches overlap" in str(capacity.overlap_reason(
        {"id": "j2", "touches": ["tools/router.py"]},
        [{"id": "j1", "touches": ["tools"]}],
        host="contabo",
    ))

    # Shared lease blocks
    assert "lease overlap" in str(capacity.overlap_reason(
        {"id": "j2", "leases": ["winbox_desktop"]},
        [{"id": "j1", "leases": ["winbox_desktop"]}],
        host="winbox",
    ))

    # 1 render at a time on mac and on contabo
    for h in ("mac", "contabo"):
        assert f"render limit 1 on {h}" in str(capacity.overlap_reason(
            {"id": "r2", "kind": "render"},
            [{"id": "r1", "kind": "edit"}],
            host=h,
        ))
    # Render allowed on mac if active job is non-render
    assert capacity.overlap_reason(
        {"id": "r2", "kind": "render"},
        [{"id": "c1", "kind": "code"}],
        host="mac",
    ) is None

    # No heavy CPU on contabo 06:25-06:45 TH (23:25-23:45 UTC)
    in_window = datetime(2026, 12, 28, 23, 30, tzinfo=timezone.utc)   # 06:30 TH
    out_window = datetime(2026, 12, 28, 23, 45, tzinfo=timezone.utc)  # 06:45 TH
    assert capacity.is_cgo_pull_window(in_window) is True
    assert capacity.is_cgo_pull_window(out_window) is False
    assert "06:25-06:45" in str(capacity.overlap_reason(
        {"id": "h1", "kind": "heavy_cpu"}, [], host="contabo", now=in_window,
    ))
    assert capacity.overlap_reason(
        {"id": "h1", "kind": "heavy_cpu"}, [], host="contabo", now=out_window,
    ) is None
    assert capacity.overlap_reason(
        {"id": "h1", "kind": "heavy_cpu"}, [], host="mac", now=in_window,
    ) is None


def test_router_uses_honest_capacity_count_and_falls_back_when_unknown(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(router, "role_runners", lambda _t: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        "contabo": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
        "winbox": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *_a: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}})
    live = router.settings
    monkeypatch.setattr(router, "settings", lambda: {**live(), "fit": "percent"})

    task = {"id": "task-1", "project": "demo", "role": "developer"}
    # Contabo reports running=0 in legacy tasks table, BUT capacity sees 3 PH rooms (full 3/3) -> routes to winbox!
    counts = {
        "contabo": {"slots_used": 3, "unknown": False, "errors": []},
        "winbox": {"slots_used": 1, "unknown": False, "errors": []},
    }
    pick = router.pick_host(
        task,
        hosts_rows=[_row("contabo", 40, running=0), _row("winbox", 40, running=0)],
        counts_by_host=counts,
    )
    assert pick.host == "winbox"
    assert "full 3/3" in pick.rejected["contabo"]

    # When capacity is unreadable, router falls back to today's running count AND says so in reason
    counts_unk = {
        "contabo": {"slots_used": None, "unknown": True, "errors": ["paseo_timeout"]},
    }
    pick_fb = router.pick_host(
        task,
        hosts_rows=[_row("contabo", 40, running=0)],
        counts_by_host=counts_unk,
    )
    assert pick_fb.host == "contabo"
    assert "capacity unreadable" in pick_fb.line


def test_host_fill_output_keeps_old_keys_and_shows_capacity(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(host_fill.config, "self_host", lambda: "contabo")
    monkeypatch.setattr(host_fill.node_dispatch, "_fill_facts", lambda: {"cpu_pct": 25})
    monkeypatch.setattr(host_fill.node_dispatch, "_running_workers", lambda _h: 0)
    monkeypatch.setattr(host_fill.mesh, "dispatch", lambda host, verb, timeout: {"ok": True, "result": {"cpu_pct": 10, "running": 0}})
    monkeypatch.setattr(host_fill.capacity, "count_running", lambda *_a, **_kw: {
        "contabo": {"slots_used": 4, "task_workers": 1, "ph_rooms": 3, "shadow_tabs": 0, "timer_jobs": 0, "clevel_rooms": 1, "pm_rooms": 0, "asleep_rooms": 1, "unknown": False, "errors": []},
        "winbox": {"slots_used": 1, "task_workers": 0, "ph_rooms": 0, "shadow_tabs": 1, "timer_jobs": 0, "clevel_rooms": 0, "pm_rooms": 0, "asleep_rooms": 0, "unknown": False, "errors": []},
        "mac": {"slots_used": None, "unknown": True, "errors": ["paseo_timeout"]},
    })

    assert host_fill.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "contabo · online" in lines[0] and "jobs=slots:4" in lines[0]
    assert "winbox · online" in lines[1] and "sh=1" in lines[1]
    assert "mac · online" in lines[2] and "jobs=unknown(paseo_timeout)" in lines[2]

    assert host_fill.main(["--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    for key in ("name", "online", "fill_pct", "running", "max_workers", "capacity"):
        assert key in rows[0]
    assert rows[0]["capacity"]["slots_used"] == 4
    assert rows[2]["capacity"]["unknown"] is True
