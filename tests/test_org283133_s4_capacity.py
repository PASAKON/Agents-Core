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


def _rec(
    role: str,
    sid: str,
    host: str,
    state: str = "live",
    source: str = "paseo_local",
    provider: str = "agy",
    activity: str = "",
) -> presence.PresenceRecord:
    return presence.PresenceRecord(
        role=role, sid=sid, job="", project="Demo", provider=provider, host=host,
        state=state, source=source, verified_at="2026-12-28T22:00:00Z", expires_at="2026-12-28T22:01:00Z",
        activity=activity,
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


def test_mixed_load_fixture_per_host_counts(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")
    # 2 task workers + 3 running PH rooms + 1 idle PH room + 1 asleep room
    # + 1 shadow tab (remote winbox!) + 1 allow-listed timer + 1 other timer
    # + 1 C-level room + 1 PM room (shown, never consume a worker slot!)
    snap = _snap([
        _rec("project_head", "ph000001", "contabo", activity="running"),
        _rec("project_head", "ph000002", "contabo", activity="running"),
        _rec("project_head", "ph000003", "contabo", activity="running"),
        _rec("project_head", "ph000003", "contabo", source="hub_live_sessions", provider="claude"),  # dup -> counted once
        _rec("project_head", "ph000005", "contabo", activity="idle"),
        _rec("project_head", "ph000004", "contabo", state="asleep"),
        _rec("project_head", "sh000001", "winbox", source="paseo_shadow", provider="shadow", activity="running"),
        _rec("cto", "c93d9ff5", "contabo", source="hub_live_sessions", provider="claude"),
        _rec("project_manager", "pm000001", "contabo"),
    ])
    tasks = [
        {"id": "t1", "host": "contabo", "status": "in_progress", "pid": 101},
        {"id": "t2", "host": "contabo", "status": "in_progress", "pid": 102},
        {"id": "t3", "host": "contabo", "status": "in_progress", "pid": 103},  # dead pid -> ignored
    ]
    timers = [
        {"id": "org-cgo-daily.service", "host": "contabo", "kind": "timer"},
        {"id": "org-some-monitor.service", "host": "contabo", "kind": "timer"},
    ]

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
    assert c["ph_idle"] == 1            # idle PH shown, takes NO slot
    assert c["asleep_rooms"] == 1
    assert c["shadow_tabs"] == 0        # shadow tab belongs to winbox, NOT contabo!
    assert c["timer_jobs"] == 1         # only org-cgo-daily
    assert c["timer_other"] == 1        # org-some-monitor shown, takes NO slot
    assert c["clevel_rooms"] == 1
    assert c["pm_rooms"] == 1
    assert c["slots_used"] == 6         # 2 + 3 + 0 + 1

    w = counts["winbox"]
    assert w["shadow_tabs"] == 1
    assert w["ph_rooms"] == 0
    assert w["slots_used"] == 1

    m = counts["mac"]
    assert m["slots_used"] == 0


def test_review1_probes_a_b_c_d(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")

    # Probe A: remote worker pid must NOT be checked on Contabo -> unknown (None)
    ra = capacity.count_running(
        ("winbox",),
        snap=_snap([]),
        tasks_fn=lambda: [{"id": "t1", "host": "winbox", "status": "in_progress", "pid": 3999999}],
        timers_fn=lambda: [],
    )["winbox"]
    assert ra["task_workers"] is None
    assert ra["sources"]["tasks"] == "remote_pid_unmeasured"
    assert ra["complete"] is False and ra["slots_used"] is None

    # Probe A (far side supplies local_capacity): uses far side's figure
    ra2 = capacity.count_running(
        ("winbox",),
        snap=_snap([]),
        tasks_fn=lambda: [{"id": "t1", "host": "winbox", "status": "in_progress", "pid": 3999999}],
        remote_counts={"winbox": {"task_workers": 1, "timer_jobs": 0, "timer_other": 0}},
    )["winbox"]
    assert ra2["task_workers"] == 1
    assert ra2["timer_jobs"] == 0
    assert ra2["complete"] is True and ra2["slots_used"] == 1

    # Probe B: 2 unknown Mac rooms -> NOT a certain 0
    rb = capacity.count_running(
        ("mac",),
        snap=_snap([
            _rec("project_head", "aaaa1111", "mac", state="unknown", source="paseo_shadow"),
            _rec("project_head", "bbbb2222", "mac", state="unknown", source="paseo_shadow"),
        ]),
        tasks_fn=lambda: [],
        timers_fn=lambda: [],
    )["mac"]
    assert rb["slots_used"] is None
    assert rb["complete"] is False
    assert rb["unknown"] is True
    assert rb["slots_min"] == 0
    assert rb["unknown_rooms"] == 2
    assert "at least 0, 2 unknown" in rb["note"]
    assert "at least 0, 2 unknown" in capacity.format_compact(rb)

    # Probe C: remote timers never measured -> unknown (None)
    rc = capacity.count_running(
        ("winbox",),
        snap=_snap([]),
        tasks_fn=lambda: [],
    )["winbox"]
    assert rc["timer_jobs"] is None
    assert rc["sources"]["timers"] == "remote_timers_unmeasured"

    # Probe D: same repo-relative path in two DIFFERENT projects does NOT overlap
    assert capacity.overlap_reason(
        {"project": "webapp", "touches": ["src/index.ts"]},
        [{"id": "t9", "project": "console", "touches": ["src/index.ts"]}],
        host="contabo",
    ) is None
    assert "touches overlap" in str(capacity.overlap_reason(
        {"project": "webapp", "touches": ["src/index.ts"]},
        [{"id": "t9", "project": "webapp", "touches": ["src/index.ts"]}],
        host="contabo",
    ))


def test_unreadable_source_is_unknown_never_zero():
    c1 = capacity.count_running(
        ("contabo",),
        snap=_snap([], paseo_ok=False),
        tasks_fn=lambda: [],
        timers_fn=lambda: [],
    )["contabo"]
    assert c1["unknown"] is True and c1["slots_used"] is None
    assert "paseo_timeout" in c1["errors"]

    c2 = capacity.count_running(
        ("contabo",),
        snap=_snap([]),
        tasks_fn=lambda: (_ for _ in ()).throw(RuntimeError("db down")),
        timers_fn=lambda: [],
    )["contabo"]
    assert c2["unknown"] is True and c2["slots_used"] is None
    assert c2["task_workers"] is None

    c3 = capacity.count_running(
        ("contabo",),
        snap=_snap([]),
        tasks_fn=lambda: [],
        timers_fn=lambda: None,
    )["contabo"]
    assert c3["unknown"] is True and c3["slots_used"] is None
    assert c3["timer_jobs"] is None


def test_overlap_touches_leases_render_and_cgo_pull_window():
    in_window = datetime(2026, 12, 28, 23, 30, tzinfo=timezone.utc)   # 06:30 TH
    out_window = datetime(2026, 12, 28, 23, 45, tzinfo=timezone.utc)  # 06:45 TH

    assert capacity.overlap_reason(
        {"id": "j2", "kind": "code", "project": "demo", "touches": ["tools/b.py"], "leases": ["db_ro"]},
        [{"id": "j1", "kind": "code", "project": "demo", "touches": ["tools/a.py"], "leases": ["browser_1"]}],
        host="contabo",
        now=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc),
    ) is None

    assert "touches overlap" in str(capacity.overlap_reason(
        {"id": "j2", "project": "demo", "touches": ["tools/router.py"]},
        [{"id": "j1", "project": "demo", "touches": ["tools"]}],
        host="contabo",
    ))

    assert "lease overlap" in str(capacity.overlap_reason(
        {"id": "j2", "leases": ["winbox_desktop"]},
        [{"id": "j1", "leases": ["winbox_desktop"]}],
        host="winbox",
    ))

    for h in ("mac", "contabo"):
        assert f"render limit 1 on {h}" in str(capacity.overlap_reason(
            {"id": "r2", "kind": "render"},
            [{"id": "r1", "kind": "edit"}],
            host=h,
            now=out_window,
        ))
    assert capacity.overlap_reason(
        {"id": "r2", "kind": "render"},
        [{"id": "c1", "kind": "code"}],
        host="mac",
    ) is None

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


def test_review1_fix5_live_running_jobs_and_global_path_overlap_through_pick_host(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(router, "role_runners", lambda _t: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        "contabo": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
        "winbox": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *_a: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}, "other": {}})
    live = router.settings
    monkeypatch.setattr(router, "settings", lambda: {**live(), "fit": "percent"})

    # Real db.list_tasks returns in_progress task on contabo touching src/app.py in project demo
    monkeypatch.setattr(router.db, "list_tasks", lambda status="in_progress", limit=500: [
        {"id": "task-live", "host": "contabo", "status": "in_progress", "project": "demo", "touches": '["src/app.py"]', "leases": ["db_rw"]},
    ])
    jobs_map = router._running_jobs_by_host()
    assert jobs_map is not None and jobs_map["contabo"][0]["id"] == "task-live"
    assert jobs_map["contabo"][0]["touches"] == ["src/app.py"]
    assert jobs_map["contabo"][0]["leases"] == ["db_rw"]

    rows = [_row("contabo", 40, running=0), _row("winbox", 40, running=0)]
    counts = {
        "contabo": {"slots_used": 1, "unknown": False, "errors": []},
        "winbox": {"slots_used": 0, "unknown": False, "errors": []},
    }

    # Same project + same path -> must WAIT on EVERY host (never moves to winbox!)
    p_block = router.pick_host(
        {"id": "task-new", "project": "demo", "role": "developer", "touches": ["src/app.py"]},
        hosts_rows=rows, counts_by_host=counts,
    )
    assert p_block.host is None
    assert "touches overlap" in p_block.line

    # Different project + same repo-relative path -> ALLOWED!
    p_diff_proj = router.pick_host(
        {"id": "task-new", "project": "other", "role": "developer", "touches": ["src/app.py"]},
        hosts_rows=rows, counts_by_host=counts,
    )
    assert p_diff_proj.host == "contabo"

    # Global (non-host-scoped) lease blocks on EVERY host!
    p_global_lease = router.pick_host(
        {"id": "task-new", "project": "other", "role": "developer", "leases": ["db_rw"]},
        hosts_rows=rows, counts_by_host=counts,
    )
    assert p_global_lease.host is None
    assert "lease overlap" in p_global_lease.line


def test_review1_fix6_idle_ph_and_other_timers_do_not_block_pick_host(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")
    monkeypatch.setattr(router, "role_runners", lambda _t: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        "contabo": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *_a: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}})
    monkeypatch.setattr(router.db, "list_tasks", lambda **_kw: [])
    live = router.settings
    monkeypatch.setattr(router, "settings", lambda: {**live(), "fit": "percent"})

    # 1 running PH + 4 idle PHs + 1 allow-listed timer + 5 monitor timers -> only 2/3 slots used!
    snap = _snap([
        _rec("project_head", "ph000001", "contabo", activity="running"),
        _rec("project_head", "ph000002", "contabo", activity="idle"),
        _rec("project_head", "ph000003", "contabo", activity="idle"),
        _rec("project_head", "ph000004", "contabo", activity="idle"),
        _rec("project_head", "ph000005", "contabo", activity="idle"),
    ])
    timers = [
        {"id": "org-g2-queue.service", "host": "contabo", "kind": "timer"},
        {"id": "org-watch-a.service", "host": "contabo", "kind": "timer"},
        {"id": "org-watch-b.service", "host": "contabo", "kind": "timer"},
        {"id": "org-watch-c.service", "host": "contabo", "kind": "timer"},
        {"id": "org-watch-d.service", "host": "contabo", "kind": "timer"},
        {"id": "org-watch-e.service", "host": "contabo", "kind": "timer"},
    ]
    counts = capacity.count_running(("contabo",), snap=snap, tasks_fn=lambda: [], timers_fn=lambda: timers)
    assert counts["contabo"]["slots_used"] == 2
    assert counts["contabo"]["ph_idle"] == 4
    assert counts["contabo"]["timer_other"] == 5

    pick = router.pick_host(
        {"id": "task-1", "project": "demo", "role": "developer"},
        hosts_rows=[_row("contabo", 40, running=0, max_workers=3)],
        counts_by_host=counts,
    )
    assert pick.host == "contabo"


def test_router_uses_honest_capacity_count_and_falls_back_when_unknown(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(router, "role_runners", lambda _t: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        "contabo": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
        "winbox": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *_a: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}})
    monkeypatch.setattr(router.db, "list_tasks", lambda **_kw: [])
    live = router.settings
    monkeypatch.setattr(router, "settings", lambda: {**live(), "fit": "percent"})

    task = {"id": "task-1", "project": "demo", "role": "developer"}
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
        "contabo": {"slots_used": 4, "task_workers": 1, "ph_rooms": 3, "ph_idle": 1, "shadow_tabs": 0, "timer_jobs": 0, "timer_other": 2, "clevel_rooms": 1, "pm_rooms": 0, "asleep_rooms": 1, "unknown": False, "errors": []},
        "winbox": {"slots_used": 1, "task_workers": 0, "ph_rooms": 0, "ph_idle": 0, "shadow_tabs": 1, "timer_jobs": 0, "timer_other": 0, "clevel_rooms": 0, "pm_rooms": 0, "asleep_rooms": 0, "unknown": False, "errors": []},
        "mac": {"slots_used": None, "unknown": True, "errors": ["paseo_timeout"]},
    })

    assert host_fill.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "contabo · online" in lines[0] and "jobs=slots:4" in lines[0] and "idle=1" in lines[0]
    assert "winbox · online" in lines[1] and "sh=1" in lines[1]
    assert "mac · online" in lines[2] and "jobs=unknown(paseo_timeout)" in lines[2]

    assert host_fill.main(["--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    for key in ("name", "online", "fill_pct", "running", "max_workers", "capacity"):
        assert key in rows[0]
    assert rows[0]["capacity"]["slots_used"] == 4
    assert rows[2]["capacity"]["unknown"] is True


def test_review2_self_overlap_skipped_and_relocate_path(monkeypatch: pytest.MonkeyPatch):
    same = {"id": "task-1", "project": "demo", "touches": ["a/b.py"], "leases": ["db_rw"]}
    # Same task id as candidate and active job -> skipped in both global and per-host checks
    assert capacity.global_overlap_reason(same, [same]) is None
    assert capacity.overlap_reason(same, [same], host="contabo") is None
    # Empty ids must NOT skip each other
    no_id = {"project": "demo", "touches": ["a/b.py"]}
    assert "touches overlap" in str(capacity.global_overlap_reason(no_id, [no_id]))
    # Different task id with same touches -> STILL blocked
    other = {"id": "task-2", "project": "demo", "touches": ["a/b.py"]}
    assert "touches overlap" in str(capacity.global_overlap_reason(other, [same]))
    assert "touches overlap" in str(capacity.overlap_reason(other, [same], host="contabo"))

    # Relocate path: in_progress task with touches, contabo full, winbox free -> picks winbox
    monkeypatch.setattr(router, "role_runners", lambda _t: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        "contabo": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
        "winbox": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *_a: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}})
    monkeypatch.setattr(router.db, "list_tasks", lambda **_kw: [
        {"id": "task-reloc", "host": "contabo", "status": "in_progress", "project": "demo", "touches": '["a/b.py"]'},
    ])
    live = router.settings
    monkeypatch.setattr(router, "settings", lambda: {**live(), "fit": "percent"})
    pick = router.pick_host(
        {"id": "task-reloc", "project": "demo", "role": "developer", "touches": ["a/b.py"]},
        hosts_rows=[_row("contabo", 95, running=0), _row("winbox", 30, running=0)],
        counts_by_host={
            "contabo": {"slots_used": 1, "unknown": False, "errors": []},
            "winbox": {"slots_used": 0, "unknown": False, "errors": []},
        },
    )
    assert pick.host == "winbox"


def test_review2_slots_min_at_limit_rejects_even_when_unknown(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(router, "role_runners", lambda _t: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        "winbox": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *_a: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}})
    monkeypatch.setattr(router.db, "list_tasks", lambda **_kw: [])
    live = router.settings
    monkeypatch.setattr(router, "settings", lambda: {**live(), "fit": "percent"})

    task = {"id": "task-1", "project": "demo", "role": "developer"}
    # slots_min == 3 == max_workers with unknown=True -> MUST reject!
    p_full = router.pick_host(
        task,
        hosts_rows=[_row("winbox", 40, running=0, max_workers=3)],
        counts_by_host={"winbox": {"slots_used": None, "slots_min": 3, "unknown": True, "errors": ["paseo_timeout"]}},
    )
    assert p_full.host is None
    assert p_full.rejected["winbox"] == "full, at least 3/3 (capacity)"

    # slots_min == 2 < max_workers with unknown=True -> keeps fallback and its note
    p_ok = router.pick_host(
        task,
        hosts_rows=[_row("winbox", 40, running=0, max_workers=3)],
        counts_by_host={"winbox": {"slots_used": None, "slots_min": 2, "unknown": True, "errors": ["paseo_timeout"]}},
    )
    assert p_ok.host == "winbox"
    assert "capacity unreadable" in p_ok.line


def test_probe_includes_local_capacity_and_never_fails_or_pollutes_probe_errors(monkeypatch: pytest.MonkeyPatch):
    from tools import node_dispatch as nd

    monkeypatch.setattr(nd, "_self_host", lambda: "contabo")
    monkeypatch.setattr(nd, "_os_name", lambda: "linux")
    monkeypatch.setattr(nd, "_is_windows", lambda: False)
    monkeypatch.setattr(nd, "_cpu_facts", lambda: (4, 0.5))
    monkeypatch.setattr(nd, "_measure_provides", lambda: (["linux"], []))
    monkeypatch.setattr(nd, "_running_workers", lambda _h: 0)
    monkeypatch.setattr(nd, "_git_version", lambda: "abc123")
    monkeypatch.setattr(nd, "_installed_runners", lambda: ["claude"])
    monkeypatch.setattr(nd, "_fill_facts", lambda: {"ram_total_gb": 8.0, "ram_free_gb": 4.0, "cpu_pct": 50.0, "disk_total_gb": 100.0, "free_gb": 50.0})
    monkeypatch.setattr(nd.db, "host_table_columns", lambda: {"host", "free_gb", "ram_free_gb"})
    monkeypatch.setattr(nd.db, "upsert_host", lambda *_a, **_kw: None)

    sample_cap = {
        "host": "contabo", "task_workers": 1, "ph_rooms": 2, "ph_idle": 1,
        "shadow_tabs": 0, "shadow_idle": 0, "clevel_rooms": 1, "pm_rooms": 0,
        "asleep_rooms": 0, "unknown_rooms": 0, "timer_jobs": 0, "timer_other": 1,
        "rooms": [{"role": "project_head", "sid": "aa11", "state": "live", "activity": "running", "source": "paseo_local"}],
        "slots_min": 3, "slots_used": 3, "complete": True, "unknown": False,
        "sources": {"tasks": "ok", "hub_presence": "ok", "paseo_presence": "ok", "timers": "ok"},
        "errors": [],
    }
    monkeypatch.setattr(capacity, "local_capacity", lambda _h: sample_cap)
    facts = nd.verb_probe()
    assert facts["local_capacity"] == sample_cap
    assert facts["probe_errors"] == []

    # When capacity raises, verb_probe still succeeds with explicit unknown local_capacity and clean probe_errors.
    monkeypatch.setattr(capacity, "local_capacity", lambda _h: (_ for _ in ()).throw(RuntimeError("boom")))
    facts_err = nd.verb_probe()
    assert facts_err["probe_errors"] == []
    assert facts_err["local_capacity"]["unknown"] is True
    assert facts_err["local_capacity"]["complete"] is False
    assert facts_err["local_capacity"]["slots_used"] is None
    assert "local_capacity_error:RuntimeError" in facts_err["local_capacity"]["errors"]


def test_remote_local_capacity_dedupes_shadow_tabs_symmetrically(monkeypatch: pytest.MonkeyPatch):
    # Case 1: Measure on winbox first (self_host == winbox), then view from Contabo (self_host == contabo).
    monkeypatch.setattr(presence, "_self_host", lambda: "winbox")
    winbox_local = capacity.local_capacity(
        "winbox",
        snap=_snap([
            _rec("project_head", "ph111111", "winbox", source="paseo_local", activity="running"),
            _rec("project_head", "ph333333", "winbox", source="paseo_local", activity="idle"),
        ]),
        tasks_fn=lambda: [{"id": "tw1", "host": "winbox", "status": "in_progress", "pid": 42}],
        timers_fn=lambda: [],
        pid_alive_fn=lambda pid: pid == 42,
    )
    assert winbox_local["task_workers"] == 1
    assert len(winbox_local["rooms"]) == 2

    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")
    contabo_view = capacity.count_running(
        ("winbox",),
        snap=_snap([
            _rec("project_head", "ph111111", "winbox", source="paseo_shadow", provider="shadow", activity="running"),
            _rec("project_head", "ph222222", "winbox", source="paseo_shadow", provider="shadow", activity="running"),
        ]),
        tasks_fn=lambda: [{"id": "tw1", "host": "winbox", "status": "in_progress", "pid": 42}],
        remote_counts={"winbox": winbox_local},
    )["winbox"]
    # ph111111 deduplicated (paseo_local beats paseo_shadow -> counted once in ph_rooms, NOT shadow_tabs!)
    # ph222222 is shadow-tab-only -> counted in shadow_tabs!
    # ph333333 is idle -> ph_idle=1, NO slot!
    assert contabo_view["task_workers"] == 1
    assert contabo_view["ph_rooms"] == 1
    assert contabo_view["ph_idle"] == 1
    assert contabo_view["shadow_tabs"] == 1
    assert contabo_view["timer_jobs"] == 0
    assert contabo_view["slots_used"] == 3  # 1 worker + 1 running PH + 1 shadow-tab-only PH
    assert contabo_view["complete"] is True and contabo_view["unknown"] is False

    # Case 2: Measure on contabo first, then view from winbox (exact same symmetry).
    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")
    contabo_local = capacity.local_capacity(
        "contabo",
        snap=_snap([
            _rec("project_head", "cph00001", "contabo", source="paseo_local", activity="running"),
        ]),
        tasks_fn=lambda: [],
        timers_fn=lambda: [{"id": "org-g2-queue.service", "host": "contabo", "kind": "timer"}],
    )
    monkeypatch.setattr(presence, "_self_host", lambda: "winbox")
    winbox_view = capacity.count_running(
        ("contabo",),
        snap=_snap([
            _rec("project_head", "cph00001", "contabo", source="paseo_shadow", provider="shadow", activity="running"),
            _rec("project_head", "cph00002", "contabo", source="paseo_shadow", provider="shadow", activity="running"),
        ]),
        tasks_fn=lambda: [],
        remote_counts={"contabo": contabo_local},
    )["contabo"]
    assert winbox_view["ph_rooms"] == 1
    assert winbox_view["shadow_tabs"] == 1
    assert winbox_view["timer_jobs"] == 1
    assert winbox_view["slots_used"] == 3
    assert winbox_view["complete"] is True

    # Case 3: Older far side sends NO local_capacity -> unknown (never fake 0).
    old_far = capacity.count_running(
        ("contabo",),
        snap=_snap([]),
        tasks_fn=lambda: [{"id": "tw9", "host": "contabo", "status": "in_progress", "pid": 99999}],
        remote_counts=None,
    )["contabo"]
    assert old_far["task_workers"] is None
    assert old_far["timer_jobs"] is None
    assert old_far["slots_used"] is None
    assert old_far["unknown"] is True

    # Case 4: Far side sends local_capacity with paseo_presence error -> caller stays unknown.
    bad_paseo = dict(contabo_local, sources={"tasks": "ok", "hub_presence": "ok", "paseo_presence": "paseo_timeout", "timers": "ok"})
    bad_view = capacity.count_running(
        ("contabo",),
        snap=_snap([]),
        tasks_fn=lambda: [],
        remote_counts={"contabo": bad_paseo},
    )["contabo"]
    assert bad_view["unknown"] is True
    assert bad_view["complete"] is False
    assert "paseo_timeout" in bad_view["errors"]


def test_review3_probe_local_capacity_4s_budget_does_not_block(monkeypatch: pytest.MonkeyPatch):
    import threading
    import time
    from tools import node_dispatch as nd

    monkeypatch.setattr(nd, "_self_host", lambda: "contabo")
    monkeypatch.setattr(nd, "_os_name", lambda: "linux")
    monkeypatch.setattr(nd, "_is_windows", lambda: False)
    monkeypatch.setattr(nd, "_cpu_facts", lambda: (4, 0.5))
    monkeypatch.setattr(nd, "_measure_provides", lambda: (["linux"], []))
    monkeypatch.setattr(nd, "_running_workers", lambda _h: 1)
    monkeypatch.setattr(nd, "_git_version", lambda: "abc123")
    monkeypatch.setattr(nd, "_installed_runners", lambda: ["claude"])
    monkeypatch.setattr(nd, "_fill_facts", lambda: {
        "ram_total_gb": 8.0, "ram_free_gb": 4.0, "cpu_pct": 50.0, "disk_total_gb": 100.0, "free_gb": 50.0,
    })
    monkeypatch.setattr(nd.db, "host_table_columns", lambda: {"host", "free_gb", "ram_free_gb"})
    monkeypatch.setattr(nd.db, "upsert_host", lambda *_a, **_kw: None)

    release = threading.Event()

    def slow_local_capacity(_host: str) -> dict[str, Any]:
        # Simulate a paseo call that sleeps 30 s unless released at test cleanup.
        release.wait(30.0)
        return {"host": "contabo", "unknown": False, "complete": True, "slots_used": 0}

    monkeypatch.setattr(capacity, "local_capacity", slow_local_capacity)
    t0 = time.monotonic()
    try:
        facts = nd.verb_probe()
    finally:
        release.set()
    elapsed = time.monotonic() - t0

    assert elapsed < 6.0, f"verb_probe took {elapsed:.2f}s (expected < 6s)"
    assert facts["host"] == "contabo"
    assert facts["os"] == "linux"
    assert facts["running"] == 1
    assert facts["ram_free_gb"] == 4.0
    assert facts["cpus"] == 4
    assert facts["runners"] == ["claude"]
    assert facts["probe_errors"] == []
    assert facts["local_capacity"]["unknown"] is True
    assert facts["local_capacity"]["complete"] is False
    assert facts["local_capacity"]["slots_used"] is None
    assert "local_capacity_timeout" in facts["local_capacity"]["errors"]


def test_review3_pick_host_uses_probed_remote_local_capacity(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")
    monkeypatch.setattr(router, "role_runners", lambda _t: ["claude"])
    monkeypatch.setattr(router.config, "hosts", lambda: {
        "winbox": {"max_workers": 3, "runners": ["claude"], "provides": ["api"]},
    })
    monkeypatch.setattr(router.config, "project_path_for_host", lambda *_a: "/fake")
    monkeypatch.setattr(router.config, "projects", lambda: {"demo": {}})
    monkeypatch.setattr(router.db, "list_tasks", lambda **_kw: [])
    monkeypatch.setattr(router.db, "list_hosts", lambda: [{"host": "winbox", "max_workers": 3, "status": "online", "provides": '["api"]'}])
    live_settings = router.settings
    monkeypatch.setattr(router, "settings", lambda: {**live_settings(), "fit": "percent", "first_host": "contabo"})

    # Keep caller's local presence snapshot clean so winbox's probed local_capacity decides!
    monkeypatch.setattr(presence, "snapshot", lambda **_kw: {
        "host": "contabo", "hub_ok": True, "hub_error": "", "paseo_ok": True, "paseo_error": "",
        "unclaimed_running_count": 0, "records": [],
    })

    def _winbox_probe(local_cap: dict[str, Any] | None) -> dict[str, Any]:
        facts: dict[str, Any] = {
            "ram_free_gb": 8.0, "ram_total_gb": 10.0, "free_gb": 70.0, "disk_total_gb": 100.0,
            "cpu_pct": 25.0, "running": 0, "runners": ["claude"],
        }
        if local_cap is not None:
            facts["local_capacity"] = local_cap
        return {
            "name": "winbox", "online": True, "running": 0, "max_workers": 3,
            "facts": facts,
        }

    # 1. winbox reports 3/3 -> NOT picked!
    probe_calls: list[list[str]] = []

    def live_full(names: list[str], _timeout: Any) -> dict[str, dict[str, Any]]:
        probe_calls.append(list(names))
        return {
            "winbox": _winbox_probe({
                "host": "winbox", "task_workers": 3, "timer_jobs": 0, "timer_other": 0,
                "rooms": [], "unclaimed_running_count": 0,
                "sources": {"tasks": "ok", "hub_presence": "ok", "paseo_presence": "ok", "timers": "ok"},
                "errors": [],
            }),
        }

    monkeypatch.setattr(router, "_live_rows", live_full)
    p_full = router.pick_host({"id": "t1", "project": "demo", "role": "developer", "host": "winbox"})
    assert p_full.host is None
    assert "full 3/3 (capacity)" in p_full.rejected["winbox"]
    assert probe_calls == [["winbox"]]  # probed once, never twice

    # 2. winbox reports 1/3 -> PICKED, and line does NOT say "capacity unreadable"!
    monkeypatch.setattr(router, "_live_rows", lambda _names, _t: {
        "winbox": _winbox_probe({
            "host": "winbox", "task_workers": 1, "timer_jobs": 0, "timer_other": 0,
            "rooms": [], "unclaimed_running_count": 0,
            "sources": {"tasks": "ok", "hub_presence": "ok", "paseo_presence": "ok", "timers": "ok"},
            "errors": [],
        }),
    })
    p_ok = router.pick_host({"id": "t1", "project": "demo", "role": "developer", "host": "winbox"})
    assert p_ok.host == "winbox"
    assert "capacity unreadable" not in p_ok.line

    # 3. Older far side WITHOUT local_capacity -> today's fallback ("capacity unreadable").
    monkeypatch.setattr(router, "_live_rows", lambda _names, _t: {"winbox": _winbox_probe(None)})
    p_old = router.pick_host({"id": "t1", "project": "demo", "role": "developer", "host": "winbox"})
    assert p_old.host == "winbox"
    assert "capacity unreadable" in p_old.line


def test_review3_unclaimed_running_rooms_make_capacity_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")
    presence.clear_cache()
    empty_locks = tmp_path / "locks"
    empty_locks.mkdir()

    # Empty locks folder, 2 running non-shadow non-archived rooms -> unknown_rooms == 2, complete=False!
    snap_two = presence.snapshot(
        locks_dir=empty_locks,
        host="contabo",
        hub_rows_fn=lambda: [],
        paseo_runner=lambda: [
            {"id": "ag-run-1", "status": "running", "provider": "agy", "labels": {}},
            {"id": "ag-run-2", "status": "running", "provider": "agy", "labels": {"org.role": "project_head", "org.sid": "unclaim2"}},
            {"id": "ag-arch-1", "status": "running", "provider": "agy", "archivedAt": "2026-12-28T10:00:00Z", "labels": {}},
            {"id": "ag-sh-1", "status": "running", "provider": "shadow", "labels": {"org.shadow_room": "rm1"}},
        ],
        shadow_rooms_fn=lambda: {},
        session_status_fn=lambda: {},
    )
    assert snap_two["unclaimed_running_count"] == 2
    # Labels alone still must NOT forge a resolve() record.
    assert presence.resolve("project_head-unclaim2", snap=snap_two).state == "unknown"
    assert presence.resolve("project_head-unclaim2", snap=snap_two).reason == "not_observed"

    c_two = capacity.count_running(("contabo",), snap=snap_two, tasks_fn=lambda: [], timers_fn=lambda: [])["contabo"]
    assert c_two["unknown_rooms"] == 2
    assert c_two["slots_used"] is None
    assert c_two["complete"] is False
    assert c_two["unknown"] is True
    assert "at least 0, 2 unknown" in c_two["note"]

    # Remote propagation keeps unclaimed_running_count without double-counting.
    local_two = capacity.local_capacity("contabo", snap=snap_two, tasks_fn=lambda: [], timers_fn=lambda: [])
    monkeypatch.setattr(presence, "_self_host", lambda: "winbox")
    remote_two = capacity.count_running(
        ("contabo",),
        snap=_snap([]),
        tasks_fn=lambda: [],
        remote_counts={"contabo": local_two},
    )["contabo"]
    assert remote_two["unknown_rooms"] == 2
    assert remote_two["slots_used"] is None
    assert remote_two["complete"] is False

    # Idle unclaimed room needs no slot and may be left out (complete=True, slots_used=0).
    presence.clear_cache()
    monkeypatch.setattr(presence, "_self_host", lambda: "contabo")
    snap_idle = presence.snapshot(
        locks_dir=empty_locks,
        host="contabo",
        hub_rows_fn=lambda: [],
        paseo_runner=lambda: [{"id": "ag-idle-1", "status": "idle", "provider": "agy", "labels": {}}],
        shadow_rooms_fn=lambda: {},
        session_status_fn=lambda: {},
    )
    assert snap_idle["unclaimed_running_count"] == 0
    c_idle = capacity.count_running(("contabo",), snap=snap_idle, tasks_fn=lambda: [], timers_fn=lambda: [])["contabo"]
    assert c_idle["unknown_rooms"] == 0
    assert c_idle["complete"] is True
    assert c_idle["slots_used"] == 0
