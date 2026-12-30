"""Tests for Project Manager Worker Phase 2 + Phase 3 Backend (CEO Q-20261226-1700-e065).

Covers:
1. All 4 dynamic cadence tiers (30, 90, 240, 480 min).
2. Idempotent hub `orders` auto-import (`sync_hub_orders`) never overwriting PM tags/state.
3. Restart simulation: wipe local claim files while DB `pm_watch_state` + `pm_tasks` persist ->
   `ensure_pm_shadow_tab` re-spawns strictly inside COS's `workspaceId` (never standalone) and
   `run_tick` resumes `next_wake_at` + `nudge_count` without duplicate nudges.
4. 8h idle heartbeat records `last_heartbeat_at` + note, wakes 0 LLMs, sends 0 C-level nudges.
5. `deploy/systemd/org-pm-watch.{service,timer}` contract and all 6 role docs carry single-writer rule.
6. `lib.portfolio.monitor_payload(..., include_pm=True)` includes `"pm"` block both with `pm_tasks`
   populated and when `pm_tasks` table does not exist yet (graceful disabled block).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from lib import portfolio as pf
from lib.pm_registry import PMRegistry
from tools import pm_watch

ROOT = Path(__file__).resolve().parents[1]


def test_dynamic_cadence_all_four_tiers() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    last_wake = now - timedelta(hours=2)

    # 480 min: zero open tasks (done/parked ignored)
    assert pm_watch.compute_cadence_min([], last_wake_at=last_wake, now=now) == (480, "no_open_tasks")
    assert pm_watch.compute_cadence_min(
        [{"state": "done", "priority_rank": "P3"}, {"state": "parked", "priority_rank": "P3"}],
        last_wake_at=last_wake,
        now=now,
    ) == (480, "no_open_tasks")

    # 240 min: waiting_ceo only
    assert pm_watch.compute_cadence_min(
        [{"state": "waiting_ceo", "priority_rank": "P2", "updated_at": last_wake.isoformat()}],
        last_wake_at=last_wake,
        now=now,
    ) == (240, "waiting_only")

    # 90 min: steady active (in_progress / not_started)
    assert pm_watch.compute_cadence_min(
        [{"state": "in_progress", "priority_rank": "P2", "updated_at": last_wake.isoformat()}],
        last_wake_at=last_wake,
        now=now,
    ) == (90, "steady_active")

    # 30 min: P0, due <= 6h, state changed since last_wake_at, or new event
    assert pm_watch.compute_cadence_min(
        [{"state": "in_progress", "priority_rank": "P0", "updated_at": last_wake.isoformat()}],
        last_wake_at=last_wake,
        now=now,
    ) == (30, "p0_open")
    assert pm_watch.compute_cadence_min(
        [{"state": "in_progress", "priority_rank": "P1", "due_at": (now + timedelta(hours=4)).isoformat(), "updated_at": last_wake.isoformat()}],
        last_wake_at=last_wake,
        now=now,
    ) == (30, "due_within_6h")
    assert pm_watch.compute_cadence_min(
        [{"state": "in_progress", "priority_rank": "P2", "updated_at": (now - timedelta(minutes=10)).isoformat()}],
        last_wake_at=last_wake,
        now=now,
    ) == (30, "state_changed")
    assert pm_watch.compute_cadence_min([], last_wake_at=last_wake, has_new_event=True, now=now) == (30, "new_event")


def test_sync_hub_orders_idempotent_and_preserves_pm_tags(tmp_path: Path) -> None:
    db = tmp_path / "pm.sqlite3"
    hub = sqlite3.connect(":memory:")
    hub.row_factory = sqlite3.Row
    hub.execute(
        "CREATE TABLE orders (id TEXT PRIMARY KEY, words TEXT, taken_by TEXT, project_id TEXT, due_at TEXT, closed_at TEXT)"
    )
    hub.execute(
        "INSERT INTO orders VALUES ('O-20261226-1000-aa11', 'Check disk on Contabo', 'cto-c93d9ff5', NULL, NULL, NULL)"
    )
    hub.execute(
        "INSERT INTO orders VALUES ('O-20261226-1001-bb22', 'Closed old order', 'coo-4da7cfa6', NULL, NULL, '2026-12-26T01:00:00Z')"
    )

    with PMRegistry(db) as reg:
        r1 = pm_watch.sync_hub_orders(reg, conn=hub)
        assert r1["imported"] == 1 and len(r1["pm_ids"]) == 1
        pm_id = r1["pm_ids"][0]
        reg.update_task(pm_id, tags=["disk", "infra"], state="in_progress", pct=50)

        # Second sync must NOT duplicate or overwrite PM-classified tags/state
        r2 = pm_watch.sync_hub_orders(reg, conn=hub)
        assert r2["imported"] == 0 and r2["skipped"] == 1
        task = reg.get_task(pm_id)
        assert task is not None
        assert task["tags"] == ["disk", "infra"]
        assert task["state"] == "in_progress"
        assert task["pct"] == 50
    hub.close()


def test_idle_8h_heartbeat_and_restart_simulation(tmp_path: Path) -> None:
    db = tmp_path / "pm.sqlite3"
    locks_dir = tmp_path / "locks"
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    wakes: list[tuple[dict, str]] = []
    paseo_calls: list[tuple[str, ...]] = []

    agents_state: list[dict] = [
        {"id": "coo-agent-1", "workspaceId": "ws-cos-main", "labels": {"org.role": "coo"}, "archivedAt": None}
    ]

    def _fake_paseo(*args: str, timeout: float = 30):
        paseo_calls.append(args)
        if args[:2] == ("agent", "ls"):
            return SimpleNamespace(returncode=0, stdout=json.dumps(agents_state), stderr="")
        if args[0] == "run":
            assert "--workspace" in args
            assert args[args.index("--workspace") + 1] == "ws-cos-main"
            assert args[args.index("--provider") + 1] == "antigravity"
            assert args[args.index("--model") + 1] == "gemini-helium"
            assert args[args.index("--mode") + 1] == "default"
            assert args[args.index("--thinking") + 1] == "medium"
            env_pairs = {args[i + 1] for i, a in enumerate(args) if a == "--env"}
            assert "CXO_ROLE=project_manager" in env_pairs
            assert "CXO_SESSION=1" in env_pairs
            assert "ORG_PH_ROLES=1" in env_pairs
            assert "ORG_PH_LANE=coo" in env_pairs
            assert any(e.startswith("ORG_PASEO_PH=") for e in env_pairs)
            assert any(e.startswith("CXO_SESSION_ID=") for e in env_pairs)
            new_agent = {
                "id": "pm-agent-respawned-1",
                "workspaceId": "ws-cos-main",
                "title": pm_watch.PM_TITLE,
                "labels": {"org.role": "project_manager"},
                "archivedAt": None,
            }
            agents_state.append(new_agent)
            return SimpleNamespace(returncode=0, stdout=json.dumps({"agentId": "pm-agent-respawned-1"}), stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    def _coo_loader() -> dict:
        return {"agent": "coo-agent-1"}

    def _fake_waker(tab_info, message: str):
        wakes.append((dict(tab_info), message))
        return {"woke": True}

    with PMRegistry(db) as reg:
        # 1. Idle 8h heartbeat: zero LLM wake, zero nudges, writes heartbeat state
        hb = pm_watch.run_tick(
            reg,
            ensure_tab=True,
            paseo_run=_fake_paseo,
            coo_state_loader=_coo_loader,
            locks_dir=locks_dir,
            waker=_fake_waker,
            now=now,
        )
        assert hb["action"] == "idle_heartbeat"
        assert hb["cadence_min"] == 480
        assert hb["llm_woken"] is False
        assert hb["nudges_sent"] == 0
        assert wakes == []
        ws = pm_watch.read_watch_state(reg)
        assert ws["last_heartbeat_note"] == pm_watch.IDLE_HEARTBEAT_NOTE
        assert ws["next_wake_at"] is not None

        # 2. Active task + simulate full restart (wipe local locks_dir & remove PM agent from Paseo list)
        task = reg.add_task(
            lane="cto",
            owner_session="cto-c93d9ff5",
            title="Test restart survival",
            order_example="CEO order",
            now=now + timedelta(minutes=5),
        )
        reg.record_nudge(task["pm_id"], message="nudge 1", now=now + timedelta(minutes=6))

        # Wipe local locks dir to simulate crash/reboot
        if locks_dir.exists():
            for f in locks_dir.iterdir():
                f.unlink()

        tick_res = pm_watch.run_tick(
            reg,
            ensure_tab=True,
            paseo_run=_fake_paseo,
            coo_state_loader=_coo_loader,
            locks_dir=locks_dir,
            waker=_fake_waker,
            now=now + timedelta(minutes=15),
        )
        assert tick_res["action"] == "woke_pm"
        assert tick_res["cadence_min"] == 30
        assert tick_res["tab"]["action"] == "respawned"
        assert tick_res["tab"]["workspace_id"] == "ws-cos-main"
        assert len(wakes) == 1
        paseo_claims = list(locks_dir.glob("project_manager-*.paseo"))
        assert len(paseo_claims) == 1
        assert paseo_claims[0].read_text(encoding="utf-8") == "pm-agent-respawned-1\n"
        meta_claims = list(locks_dir.glob("project_manager-*.meta.json"))
        assert len(meta_claims) == 1
        meta_obj = json.loads(meta_claims[0].read_text(encoding="utf-8"))
        assert meta_obj["provider"] == "antigravity"
        assert meta_obj["workspace_id"] == "ws-cos-main"
        assert (locks_dir.parent / "inbox" / f"project_manager-{tick_res['tab']['session_id']}").is_dir()

        # Subsequent tick before next_wake_at skips waking (no duplicate wake/nudge) and preserves nudge_count
        skip_res = pm_watch.run_tick(
            reg,
            ensure_tab=True,
            paseo_run=_fake_paseo,
            coo_state_loader=_coo_loader,
            locks_dir=locks_dir,
            waker=_fake_waker,
            now=now + timedelta(minutes=20),
        )
        assert skip_res["action"] == "skip_not_due"
        assert len(wakes) == 1
        assert reg.get_task(task["pm_id"])["nudge_count"] == 1


def test_systemd_units_and_role_docs() -> None:
    svc = (ROOT / "deploy" / "systemd" / "org-pm-watch.service").read_text(encoding="utf-8")
    tmr = (ROOT / "deploy" / "systemd" / "org-pm-watch.timer").read_text(encoding="utf-8")
    assert "Type=oneshot" in svc
    assert "-m tools.pm_watch tick --json" in svc
    assert "OnCalendar=*-*-* *:3/15:28" in tmr
    assert "RandomizedDelaySec=45s" in tmr
    assert "Persistent=true" in tmr

    for role_file in ("cto.md", "cmo.md", "coo.md", "cfo.md", "cgo.md", "project_head.md"):
        text = (ROOT / "roles" / role_file).read_text(encoding="utf-8")
        assert "Q-20261226-1651-49ca" in text, f"missing ruling in {role_file}"
        assert "coo-pm-pipe" in text, f"missing pipe ref in {role_file}"

    sql_text = (ROOT / "deploy" / "hub" / "pm_tasks.sql").read_text(encoding="utf-8")
    assert "org_coo" in sql_text
    assert "pm_events_event_id_seq" in sql_text

    org_other = (ROOT / "scripts" / "paseo" / "org-other.sh").read_text(encoding="utf-8")
    assert '[ "$ROLE" = project_manager ]' in org_other


def test_monitor_payload_pm_block_present_and_absent(monkeypatch) -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pf, "_monitor_all", lambda *a: [])
    monkeypatch.setattr(pf, "_v2_rows", lambda *a: ([], {}, [], {}))
    monkeypatch.setattr(pf, "_live_by_sid", lambda c: {})
    monkeypatch.setattr(pf, "_in_flight_owners", lambda c: set())

    # 1. Table absent -> graceful enabled=False
    empty_db = sqlite3.connect(":memory:")
    empty_db.row_factory = sqlite3.Row
    empty_db.execute(
        "CREATE TABLE orders (id TEXT, words TEXT, project_id TEXT, taken_by TEXT, due_at TEXT, taken_at TEXT, closed_at TEXT)"
    )
    empty_db.execute(
        "CREATE TABLE project_events (id INTEGER, project_id TEXT, actor TEXT, kind TEXT, body TEXT, at TEXT)"
    )
    res_absent = pf.monitor_payload(now, conn=empty_db, version=2, include_pm=True)
    assert res_absent["pm"]["enabled"] is False
    assert res_absent["pm"]["tasks"] == []
    assert res_absent["pm"]["summary"]["active"] == 0
    empty_db.close()

    # 2. Table present with rows -> enabled=True + accurate summary
    with_pm = sqlite3.connect(":memory:")
    with_pm.row_factory = sqlite3.Row
    with_pm.execute(
        "CREATE TABLE orders (id TEXT, words TEXT, project_id TEXT, taken_by TEXT, due_at TEXT, taken_at TEXT, closed_at TEXT)"
    )
    with_pm.execute(
        "CREATE TABLE project_events (id INTEGER, project_id TEXT, actor TEXT, kind TEXT, body TEXT, at TEXT)"
    )
    with_pm.execute(
        "CREATE TABLE pm_tasks ("
        "pm_id TEXT PRIMARY KEY, lane TEXT, owner_session TEXT, title TEXT, state TEXT, tags TEXT, "
        "priority_rank TEXT, priority_score INTEGER, due_at TEXT, order_example TEXT, done_example TEXT, "
        "source_ref TEXT, pct INTEGER, nudge_count INTEGER, last_progress_at TEXT, created_at TEXT, updated_at TEXT)"
    )
    ts = now.isoformat()
    with_pm.execute(
        "INSERT INTO pm_tasks VALUES ('PM-20261226-001','cto','cto','Build watch','in_progress','[\"infra\"]','P1',70,NULL,'CEO order','','Q-1',40,0,?,?,?)",
        (ts, ts, ts),
    )
    with_pm.execute(
        "INSERT INTO pm_tasks VALUES ('PM-20261226-002','coo','coo','Close ticket','done','[\"care\"]','P3',0,NULL,'CEO order','Done | proof: PR #1','Q-2',100,0,?,?,?)",
        (ts, ts, ts),
    )
    with_pm.execute(
        "INSERT INTO pm_tasks VALUES ('PM-20261226-003','cmo','cmo','Wait approval','waiting_ceo','[]','P2',40,NULL,'CEO order','','Q-3',20,0,?,?,?)",
        (ts, ts, ts),
    )
    res_present = pf.monitor_payload(now, conn=with_pm, version=2, include_pm=True)
    assert res_present["pm"]["enabled"] is True
    assert res_present["pm"]["summary"] == {
        "active": 1,
        "not_started": 0,
        "waiting_ceo": 1,
        "blocked": 0,
        "done_7d": 1,
    }
    assert len(res_present["pm"]["tasks"]) == 3
    assert res_present["pm"]["tasks"][0]["pm_id"] == "PM-20261226-001"
    with_pm.close()


def test_pm_own_updates_do_not_trigger_30m_loop_and_failed_wake_keeps_last_wake_at(tmp_path: Path) -> None:
    db = tmp_path / "pm.sqlite3"
    t0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)

    with PMRegistry(db) as reg:
        task = reg.add_task(
            lane="cto",
            owner_session="cto-c93d9ff5",
            title="Steady task",
            order_example="CEO order",
            actor="cto-c93d9ff5",
            now=t0,
        )
        pm_watch.write_watch_state(
            reg,
            cadence_min=90,
            last_wake_at=t0 + timedelta(minutes=5),
            next_wake_at=t0 + timedelta(minutes=95),
            now=t0 + timedelta(minutes=5),
        )
        # PM's own update & nudge must NOT pull cadence down to 30m (no self-wake loop)
        reg.update_task(task["pm_id"], tags=["infra"], actor="project_manager-abcd1234", now=t0 + timedelta(minutes=10))
        reg.record_nudge(task["pm_id"], message="check", actor="project_manager", now=t0 + timedelta(minutes=11))
        res_self = pm_watch.run_tick(
            reg,
            ensure_tab=False,
            waker=lambda *_: {"woke": True},
            now=t0 + timedelta(minutes=15),
        )
        assert res_self["action"] == "skip_not_due"
        assert res_self["cadence_min"] == 90
        assert res_self["reason"] == "steady_active"

        # A non-PM owner update DOES count as state_changed -> 30m cadence
        reg.update_task(task["pm_id"], state="in_progress", pct=50, actor="cto-c93d9ff5", now=t0 + timedelta(minutes=20))
        cad, rsn = pm_watch.compute_cadence_min(
            reg.list_tasks(),
            last_wake_at=t0 + timedelta(minutes=5),
            changed_task_ids=pm_watch._non_pm_changed_task_ids(reg, t0 + timedelta(minutes=5)),
            now=t0 + timedelta(minutes=25),
        )
        assert (cad, rsn) == (30, "state_changed")

        # Direct compute_cadence_min skips PM-authored last_actor
        assert pm_watch.compute_cadence_min(
            [{"pm_id": "PM-1", "state": "in_progress", "priority_rank": "P2", "updated_at": (t0 + timedelta(minutes=10)).isoformat(), "last_actor": "project_manager"}],
            last_wake_at=t0 + timedelta(minutes=5),
            now=t0 + timedelta(minutes=25),
        ) == (90, "steady_active")

        # When ensure_tab fails, last_wake_at MUST NOT advance and action MUST NOT be woke_pm
        prev_wake = pm_watch.read_watch_state(reg)["last_wake_at"]
        res_tab_fail = pm_watch.run_tick(
            reg,
            ensure_tab=True,
            paseo_run=lambda *a, timeout=30: SimpleNamespace(returncode=1, stdout="", stderr="down"),
            coo_state_loader=lambda: {},
            locks_dir=tmp_path / "locks",
            waker=lambda *_: (_ for _ in ()).throw(AssertionError("waker must not run when ensure_tab fails")),
            now=t0 + timedelta(minutes=100),
        )
        assert res_tab_fail["action"] == "wake_failed"
        assert res_tab_fail["llm_woken"] is False
        assert pm_watch.read_watch_state(reg)["last_wake_at"] == prev_wake

        # When waker fails, last_wake_at MUST NOT advance and action MUST NOT be woke_pm
        res_wake_fail = pm_watch.run_tick(
            reg,
            ensure_tab=False,
            waker=lambda *_: {"woke": False, "error": "send_failed"},
            now=t0 + timedelta(minutes=105),
        )
        assert res_wake_fail["action"] == "wake_failed"
        assert res_wake_fail["llm_woken"] is False
        assert pm_watch.read_watch_state(reg)["last_wake_at"] == prev_wake


def test_pm_title_matches_ruling_and_finds_legacy_tab() -> None:
    sid = "95501234"
    assert pm_watch.pm_title(sid) == "🌐 Project Manager #955 (COS) - Project Monitor"
    assert pm_watch.PM_TITLE == pm_watch.pm_title(pm_watch._pm_sid())
    legacy = {"id": "old-pm", "workspaceId": "ws-cos", "title": pm_watch.LEGACY_PM_TITLE}
    assert pm_watch._find_live_pm_agent([legacy], "ws-cos") is legacy
