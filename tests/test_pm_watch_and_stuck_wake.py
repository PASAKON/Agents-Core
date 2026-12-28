"""Offline tests for pm_watch change-based waking counters and stuck Paseo room detection."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lib import mailbox, notify
from lib.pm_registry import PMRegistry
from tools import agent_transport, mail_wake, paseo_ph, pm_watch


def test_pm_watch_skips_unchanged_p0_and_tracks_counters(tmp_path: Path) -> None:
    db = tmp_path / "pm.sqlite3"
    mpath = tmp_path / "pm.watch.json"
    t0 = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    wakes: list[str] = []

    def fake_waker(_tab: Any, msg: str) -> dict[str, Any]:
        wakes.append(msg)
        return {"woke": True}

    with PMRegistry(db) as reg:
        task = reg.add_task(
            lane="cto",
            owner_session="cto-c93d9ff5",
            title="Urgent P0 task",
            tags=["urgent", "p0"],
            due_at=(t0 + timedelta(days=2)).isoformat(),
            order_example="fix now",
            actor="coo-11111111",
            now=t0,
        )
        reg.update_task(task["pm_id"], state="in_progress", pct=10, actor="cto-c93d9ff5", now=t0)
        # Ensure it's ranked P0
        reg._conn.execute("UPDATE pm_tasks SET priority_rank = 'P0' WHERE pm_id = ?", (task["pm_id"],))
        reg._conn.commit()

        # Tick 1: initial wake
        r1 = pm_watch.run_tick(reg, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0)
        assert r1["action"] == "woke_pm" and r1["llm_woken"] is True
        assert len(wakes) == 1

        # Tick 2 (+30m) and Tick 3 (+7h): UNCHANGED P0 must NOT wake!
        r2 = pm_watch.run_tick(reg, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0 + timedelta(minutes=30))
        r3 = pm_watch.run_tick(reg, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0 + timedelta(hours=7))
        assert r2["action"] == "skip_not_due" and r2["llm_woken"] is False
        assert r3["action"] == "skip_not_due" and r3["llm_woken"] is False
        assert len(wakes) == 1

        # PM's own edit moves the digest but must not wake PM again.
        reg.update_task(task["pm_id"], pct=20, actor="project_manager-955699f1", now=t0 + timedelta(hours=7, minutes=1))
        own = pm_watch.run_tick(reg, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0 + timedelta(hours=7, minutes=2))
        assert own["action"] == "skip_not_due" and len(wakes) == 1

        # Tick 4 (+7h10m): the owner changes pct -> digest changed -> wakes!
        reg.update_task(task["pm_id"], pct=40, actor="cto-c93d9ff5", now=t0 + timedelta(hours=7, minutes=5))
        r4 = pm_watch.run_tick(reg, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0 + timedelta(hours=7, minutes=10))
        assert r4["action"] == "woke_pm" and r4["reason"] == "digest_changed"
        assert len(wakes) == 2

        # Tick 5 (+15h20m): unchanged for >8h -> wakes for full review!
        r5 = pm_watch.run_tick(reg, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0 + timedelta(hours=15, minutes=20))
        assert r5["action"] == "woke_pm" and r5["reason"] == "review_8h"
        assert len(wakes) == 3

        # Tick 6: new mailbox event -> wakes immediately!
        r6 = pm_watch.run_tick(
            reg, ensure_tab=False, has_mailbox_letter=True, waker=fake_waker, metrics_path=mpath,
            now=t0 + timedelta(hours=15, minutes=25),
        )
        assert r6["action"] == "woke_pm" and r6["reason"] == "new_event"
        assert len(wakes) == 4

        # Tick 7: nudge due (due within 6h, nudge_count < 2) -> wakes!
        reg.update_task(task["pm_id"], due_at=(t0 + timedelta(hours=18)).isoformat(), actor="cto-c93d9ff5", now=t0 + timedelta(hours=15, minutes=30))
        r7 = pm_watch.run_tick(reg, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0 + timedelta(hours=15, minutes=35))
        assert r7["action"] == "woke_pm" and r7["reason"] == "nudges_due"
        assert len(wakes) == 5

        state = pm_watch.read_watch_state(reg, metrics_path=mpath)
        assert state["ticks_total"] == 8
        assert state["skipped_0llm"] == 3
        assert state["wakes_llm"] == {
            "p0_open": 1,
            "digest_changed": 1,
            "review_8h": 1,
            "new_event": 1,
            "nudges_due": 1,
        }


def test_pm_watch_imported_order_wakes_with_new_event(tmp_path: Path) -> None:
    db = tmp_path / "pm.sqlite3"
    mpath = tmp_path / "pm.watch.json"
    hub = sqlite3.connect(":memory:")
    hub.row_factory = sqlite3.Row
    hub.execute("CREATE TABLE orders (id TEXT PRIMARY KEY, words TEXT, taken_by TEXT, project_id TEXT, due_at TEXT, closed_at TEXT)")
    hub.execute("INSERT INTO orders VALUES ('O-1', 'Check queue', 'cto-c93d9ff5', NULL, NULL, NULL)")
    t0 = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    wakes: list[str] = []

    def fake_waker(_tab: Any, msg: str) -> dict[str, Any]:
        wakes.append(msg)
        return {"woke": True}

    with PMRegistry(db) as reg:
        r1 = pm_watch.run_tick(reg, hub_conn=hub, ensure_tab=False, waker=fake_waker, metrics_path=mpath, now=t0)
        assert r1["action"] == "woke_pm" and r1["reason"] == "new_event" and r1["imported"] == 1
        # Next 3 ticks (imported 1 -> 0): must NOT wake again
        for i in range(1, 4):
            ri = pm_watch.run_tick(
                reg, hub_conn=hub, ensure_tab=False, waker=fake_waker, metrics_path=mpath,
                now=t0 + timedelta(minutes=15 * i),
            )
            assert ri["action"] == "skip_not_due" and ri["llm_woken"] is False and ri["imported"] == 0
        assert len(wakes) == 1
        state = pm_watch.read_watch_state(reg, metrics_path=mpath)
        assert state["ticks_total"] == 4
        assert state["skipped_0llm"] == 3
        assert state["wakes_llm"] == {"new_event": 1}


def test_pm_watch_overdue_untouched_32_ticks_8h(tmp_path: Path) -> None:
    db = tmp_path / "pm.sqlite3"
    mpath = tmp_path / "pm.watch.json"
    t0 = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    wakes: list[datetime] = []

    with PMRegistry(db) as reg:
        task = reg.add_task(
            lane="cto",
            owner_session="cto-c93d9ff5",
            title="Overdue untouched task",
            tags=["urgent"],
            due_at=(t0 - timedelta(hours=1)).isoformat(),
            order_example="fix overdue",
            actor="coo-11111111",
            now=t0 - timedelta(hours=2),
        )

        def make_waker(ts: datetime):
            def _waker(_tab: Any, _msg: str) -> dict[str, Any]:
                wakes.append(ts)
                return {"woke": True}
            return _waker

        # 32 ticks x 15 min = 8h span (t=0m .. t=7h45m); NUDGE_INTERVAL_MIN = 240 (4h)
        for i in range(32):
            now_i = t0 + timedelta(minutes=15 * i)
            pm_watch.run_tick(reg, ensure_tab=False, waker=make_waker(now_i), metrics_path=mpath, now=now_i)

        # Wakes only at tick 0 (t=0h) and tick 16 (t=4h) -> 2 wakes out of 32 ticks
        assert len(wakes) == 2
        assert wakes == [t0, t0 + timedelta(hours=4)]
        state = pm_watch.read_watch_state(reg, metrics_path=mpath)
        assert state["ticks_total"] == 32
        assert state["skipped_0llm"] == 30
        assert state["wakes_llm"] == {"nudges_due": 2}

        # last_nudge_at within 4h also suppresses even with empty nudge_wakes
        reg.record_nudge(task["pm_id"], message="nudge 1", now=t0 + timedelta(hours=4, minutes=5))
        assert pm_watch.due_nudge_task_ids(
            reg.list_tasks(), now=t0 + timedelta(hours=7, minutes=59), nudge_wakes={}
        ) == []
        assert pm_watch.due_nudge_task_ids(
            reg.list_tasks(), now=t0 + timedelta(hours=8, minutes=6), nudge_wakes={}
        ) == [task["pm_id"]]


def test_compute_watch_digest_uses_due_ids_set() -> None:
    tasks = [{"pm_id": "PM-1", "state": "in_progress", "pct": 0, "priority_rank": "P0", "due_at": "2026-12-27T10:00:00Z"}]
    d1 = pm_watch.compute_watch_digest(tasks, nudges_due_ids=["PM-2", "PM-1"])
    d2 = pm_watch.compute_watch_digest(tasks, nudges_due_ids=["PM-1", "PM-2", "PM-1"])
    d3 = pm_watch.compute_watch_digest(tasks, nudges_due_ids=["PM-1"])
    assert d1 == d2
    assert d1 != d3


def test_check_room_stall_thresholds() -> None:
    now_dt = datetime(2026, 12, 27, 15, 0, 0, tzinfo=timezone.utc)
    now_ts = now_dt.timestamp()
    stale_iso = "2026-12-27T14:37:00Z"  # 23 min ago
    fresh_iso = "2026-12-27T14:55:00Z"  # 5 min ago

    assert paseo_ph.check_room_stall({"status": "running", "updatedAt": stale_iso}, now=now_ts) == stale_iso
    assert paseo_ph.check_room_stall({"Status": "running", "UpdatedAt": fresh_iso}, now=now_ts) is None
    assert paseo_ph.check_room_stall({"status": "idle", "updatedAt": stale_iso}, now=now_ts) is None
    assert paseo_ph.check_room_stall({"status": "running"}, now=now_ts) is None


def test_paseo_wake_logs_stuck_and_alerts_cto_once_per_stall_without_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    inbox = tmp_path / "inbox"
    cgo_aid = "aaaaaaaa-1111-4000-8000-000000000001"
    (locks / "cgo-cgo11111.paseo").write_text(cgo_aid + "\n", encoding="utf-8")
    (locks / "cto-active").write_text("c93d9ff5\n", encoding="utf-8")

    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox)
    monkeypatch.setattr(mail_wake, "wake", lambda *a, **kw: {"woke": True})

    logs: list[str] = []
    monkeypatch.setattr(notify, "info", lambda msg: logs.append(str(msg)))

    stale_iso = "2026-12-27T14:37:00Z"
    new_stale_iso = "2026-12-27T15:10:00Z"
    now_holder = {"ts": datetime(2026, 12, 27, 15, 0, 0, tzinfo=timezone.utc).timestamp()}
    inspect_state = {"status": "running", "updatedAt": stale_iso}
    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str, **kw: Any) -> Any:
        calls.append(args)
        if args[:2] == ("agent", "inspect"):
            return SimpleNamespace(returncode=0, stdout=json.dumps(inspect_state), stderr="")
        if args[:2] == ("agent", "send"):
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        raise AssertionError(f"Unexpected paseo command (must never reload!): {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    orig_wake_detail = paseo_ph.wake_detail
    monkeypatch.setattr(
        paseo_ph,
        "wake_detail",
        lambda sid, text, locks_dir=None, role="project_head": orig_wake_detail(
            sid, text, locks_dir=locks_dir, role=role, now=now_holder["ts"]
        ),
    )

    # Wake 1: stuck -> logs stuck, sends ONE blocker letter to CTO
    assert agent_transport.paseo_wake("cgo", "cgo11111", "CTO#c93d9ff5", "send_to_cxo") is True
    assert any(f"queued, room looks stuck since {stale_iso}" in ln for ln in logs)
    assert not any("wake succeeded" in ln for ln in logs)
    assert len(mailbox.peek("cto", "c93d9ff5", root=inbox)) == 1

    # Wake 2: SAME stall -> logs stuck again, does NOT send duplicate letter
    logs.clear()
    assert agent_transport.paseo_wake("cgo", "cgo11111", "CTO#c93d9ff5", "send_to_cxo") is True
    assert any(f"queued, room looks stuck since {stale_iso}" in ln for ln in logs)
    assert len(mailbox.peek("cto", "c93d9ff5", root=inbox)) == 1

    # Wake 3: room recovered (idle) -> logs wake succeeded, clears dedupe marker
    logs.clear()
    inspect_state["status"] = "idle"
    assert agent_transport.paseo_wake("cgo", "cgo11111", "CTO#c93d9ff5", "send_to_cxo") is True
    assert any("wake succeeded (paseo): cgo-cgo11111" in ln for ln in logs)

    # Wake 4: new stall later -> alerts CTO once more
    logs.clear()
    inspect_state["status"] = "running"
    inspect_state["updatedAt"] = new_stale_iso
    now_holder["ts"] = datetime(2026, 12, 27, 15, 40, 0, tzinfo=timezone.utc).timestamp()
    assert agent_transport.paseo_wake("cgo", "cgo11111", "CTO#c93d9ff5", "send_to_cxo") is True
    assert any(f"queued, room looks stuck since {new_stale_iso}" in ln for ln in logs)
    assert len(mailbox.peek("cto", "c93d9ff5", root=inbox)) == 2
    assert not any("reload" in c or "restart" in c for c in calls)


def test_stuck_cto_room_emits_at_most_one_quiet_fyi_and_never_wakes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for 28 Dec 01:10-01:20Z self-amplification loop when stuck room == cto."""
    locks = tmp_path / "locks"
    locks.mkdir()
    inbox = tmp_path / "inbox"
    cto_aid = "aaaaaaaa-9999-4000-8000-000000000001"
    (locks / "cto-c93d9ff5.paseo").write_text(cto_aid + "\n", encoding="utf-8")
    (locks / "cto-active").write_text("c93d9ff5\n", encoding="utf-8")

    monkeypatch.setenv("ORG_MAIL_ENVELOPE", "1")
    monkeypatch.setattr(agent_transport, "LOCKS_DIR", locks)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox)
    monkeypatch.setattr(notify, "info", lambda *_: None)

    mail_wake_calls: list[tuple[str, str]] = []

    def recursive_wake(box: str, label: str) -> dict:
        mail_wake_calls.append((box, label))
        role, sid = box.split("-", 1)
        agent_transport.paseo_wake(role, sid, label, "mail_wake")
        return {"woke": True}

    monkeypatch.setattr(mail_wake, "wake", recursive_wake)

    stale_iso = "2026-12-28T00:49:18Z"
    now_ts = datetime(2026, 12, 28, 1, 15, 0, tzinfo=timezone.utc).timestamp()

    def fake_run(*args: str, **kw: Any) -> Any:
        if args[:2] == ("agent", "inspect"):
            return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "running", "updatedAt": stale_iso}), stderr="")
        if args[:2] == ("agent", "send"):
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        raise AssertionError(f"Unexpected paseo command: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    orig_wake_detail = paseo_ph.wake_detail
    monkeypatch.setattr(
        paseo_ph,
        "wake_detail",
        lambda sid, text, locks_dir=None, role="project_head": orig_wake_detail(
            sid, text, locks_dir=locks_dir, role=role, now=now_ts
        ),
    )

    for _ in range(5):
        assert agent_transport.paseo_wake("cto", "c93d9ff5", "SYSTEM", "paseo_wake") is True

    assert mail_wake_calls == [], "stuck-room notifier must NEVER call mail_wake.wake()"
    letters = mailbox.peek("cto", "c93d9ff5", root=inbox)
    assert len(letters) == 1
    letter = letters[0]
    assert letter.get("quiet") is True
    assert letter.get("kind") == "fyi"
    assert stale_iso in letter.get("body", "")
    assert "cto-c93d9ff5" in letter.get("body", "")

    marker = json.loads((locks / ".stuck-alert-cto-c93d9ff5.json").read_text(encoding="utf-8"))
    assert marker["room"] == "cto-c93d9ff5"
    assert marker["since"] == stale_iso
