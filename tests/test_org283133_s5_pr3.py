"""ORG-283133 S5 PR 3 tests: shared worker-end guard, retry/phase limits/hung-turn,
epoch fencing, null!=0, host_fill.probe retry (slow vs no answer), close_paseo_ph
already_absent proof, bl_studio_pull lock yield, lunar_watch dedupe, and live S4 pull check.

Zero network, zero winbox mesh calls, $0.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from lib import capacity, job_guard, mesh
from tools import bl_studio_pull, host_fill, lane_worker, lunar_watch, node_dispatch


def test_job_guard_retry_phase_timeouts_hung_turn_epoch_and_null() -> None:
    # Transient retry <= 3 with growing backoff.
    assert job_guard.should_retry("429_per_min", attempt=0) == (True, 5, "transient_retry:1/3")
    assert job_guard.should_retry("timeout", attempt=1) == (True, 15, "transient_retry:2/3")
    assert job_guard.should_retry("timeout", attempt=2) == (True, 45, "transient_retry:3/3")
    assert job_guard.should_retry("timeout", attempt=3)[0] is False

    # Hard-stop 0 retries + money diff > $0.05 + unknown paid fault.
    for hs in ("cap_reached", "http_402", "third_redo", "login_needed"):
        assert job_guard.should_retry(hs, attempt=0)[0] is False
    assert job_guard.should_retry("timeout", attempt=0, money_diff_usd=0.06)[0] is False
    assert job_guard.should_retry("mystery_err", attempt=0, is_paid=True)[0] is False

    # Distinct per-phase timeouts (not one flat limit).
    assert job_guard.phase_timeout_s("short_render") < job_guard.phase_timeout_s("long_render")
    assert job_guard.phase_timeout_s("preflight") < job_guard.phase_timeout_s("data_pull")

    # Hung-turn recovery probes state first, NEVER blind-repeats paid call.
    woke = []
    assert job_guard.hung_turn_action(
        100, state_probe_fn=lambda: {}, wake_fn=lambda _s: woke.append(1) or True,
    )["action"] == "wait"
    assert job_guard.hung_turn_action(
        700, state_probe_fn=lambda: {"paid_in_flight": True}, wake_fn=lambda _s: woke.append(1) or True,
    )["action"] == "hold_do_not_replay_paid"
    assert woke == []
    assert job_guard.hung_turn_action(
        700, state_probe_fn=lambda: {"paid_in_flight": False}, wake_fn=lambda _s: woke.append(1) or True,
    )["action"] == "probed_and_woke"
    assert woke == [1]

    # Epoch / boot_id fencing.
    assert job_guard.validate_checkpoint_epoch("b1", 2, "b1", 1)[0] is False
    assert job_guard.validate_checkpoint_epoch("b1", 2, "b2", 2)[0] is False
    assert job_guard.validate_checkpoint_epoch("b1", 2, "b1", 2)[0] is True

    # Missing data is None (null), never 0.
    assert job_guard.missing_as_null("") is None
    assert job_guard.missing_as_null(0) == 0


def test_shared_may_end_worker_guard_and_lane_worker_close_refusal() -> None:
    # Review task without acceptance -> NEVER ended (timeout is never approval!).
    assert job_guard.may_end_worker({"status": "review", "release_state": "pending_accept"})[0] is False

    # Review 1 #2: release_state ALWAYS wins over status!
    for st, rs in (
        ("done", "pending_accept"),
        ("done", "returned"),
        ("merged", "returned"),
        ("cancelled", "pending_accept"),
    ):
        ok, why = job_guard.may_end_worker({"status": st, "release_state": rs})
        assert ok is False and f"release_state_not_accepted:{rs}" == why

    # Pre-S5 rows (release_state=None) fall back to status, incl. failed!
    assert job_guard.may_end_worker({"status": "failed", "release_state": None})[0] is True

    # Owner limited / idle / waiting permission / network fault / unreachable / busy -> NEVER closed!
    done = {"status": "done", "release_state": "accepted"}
    assert job_guard.may_end_worker(done, owner_rate_limited=True)[0] is False
    assert job_guard.may_end_worker(done, owner_idle=True)[0] is False
    assert job_guard.may_end_worker(done, waiting_permission=True)[0] is False
    assert job_guard.may_end_worker(done, network_fault=True)[0] is False
    assert job_guard.may_end_worker(done, host_reachable=False)[0] is False
    assert job_guard.may_end_worker(done, open_tasks=1)[0] is False
    assert job_guard.may_end_worker(done, process_busy=True)[0] is False
    assert job_guard.may_end_worker(done, remote_pid_alive=True)[0] is False

    # Accepted + no open tasks + idle -> allowed.
    assert job_guard.may_end_worker(done, open_tasks=0, process_busy=False)[0] is True

    # On-demand PH is carried as a field, never by name!
    ph_not_od = {"role": "project_head", "project": "CtoTools", "status": "done", "release_state": "accepted"}
    assert job_guard.may_end_worker(ph_not_od, open_tasks=0, remote_pid_alive=False)[0] is False
    ph_od = {**ph_not_od, "on_demand": True}
    assert job_guard.may_end_worker(ph_od, open_tasks=0, remote_pid_alive=False) == (True, "on_demand_forgotten")

    # Review 1 #1: CLI supports --cancel "<why>", refuses without it naming --cancel, records event, allows failed!
    parsed = lane_worker.build_parser().parse_args(["close", "t-1", "--cancel", "superseded"])
    assert parsed.task_id == "t-1" and parsed.cancel_reason == "superseded"
    with pytest.raises(lane_worker.Refused, match="--cancel"):
        lane_worker.cmd_close(
            "t-unfin", caller_role="cto", caller_sid="c93d9ff5",
            get_fn=lambda _id: {"id": "t-unfin", "owner_role": "cto", "owner_cto": "c93d9ff5", "status": "in_progress"},
            unpushed_fn=lambda _t: None,
            stop_fn=lambda _t, _l: {"ok": True},
        )
    logged = []
    res_c = lane_worker.cmd_close(
        "t-unfin", caller_role="cto", caller_sid="c93d9ff5", cancel_reason="wrong branch",
        get_fn=lambda _id: {"id": "t-unfin", "owner_role": "cto", "owner_cto": "c93d9ff5", "status": "in_progress"},
        unpushed_fn=lambda _t: None,
        stop_fn=lambda _t, _l: {"ok": True},
        update_fn=lambda *a, **k: None,
        event_fn=lambda tid, actor, kind, payload: logged.append((tid, actor, kind, payload)),
    )
    assert res_c["status"] == "cancelled" and logged == [("t-unfin", "cto-c93d9ff5", "cancel_reason", {"reason": "wrong branch"})]
    res_f = lane_worker.cmd_close(
        "t-fail", caller_role="cto", caller_sid="c93d9ff5",
        get_fn=lambda _id: {"id": "t-fail", "owner_role": "cto", "owner_cto": "c93d9ff5", "status": "failed"},
        unpushed_fn=lambda _t: None,
        stop_fn=lambda _t, _l: {"ok": True},
    )
    assert res_f["status"] == "failed"


def test_host_fill_probe_retry_slow_vs_no_answer(monkeypatch) -> None:
    monkeypatch.setattr(host_fill.config, "self_host", lambda: "contabo")
    monkeypatch.setattr(host_fill.config, "host", lambda _h: {"max_workers": 2})

    # Case 1: timeout on 1st (10s), answers on 2nd (30s) -> online=True, probe_status='slow'!
    seen_timeouts: list[int] = []
    def _slow_then_ok(_host, _verb, timeout=10):
        seen_timeouts.append(timeout)
        if len(seen_timeouts) == 1:
            raise mesh.MeshUnreachable("ssh timed out after 10s")
        return {"ok": True, "result": {"ram_used_pct": 50, "cpu_pct": 30, "disk_used_pct": 40}}

    monkeypatch.setattr(host_fill.mesh, "dispatch", _slow_then_ok)
    r_slow = host_fill.probe("winbox")
    assert seen_timeouts == [10, 30]
    assert r_slow["online"] is True and r_slow["probe_status"] == "slow" and "slow" in r_slow["reason"]

    # Case 2: hard connection refused -> no retry, probe_status='no answer'!
    calls = 0
    def _refused(_host, _verb, timeout=10):
        nonlocal calls
        calls += 1
        raise mesh.MeshUnreachable("connection refused")
    monkeypatch.setattr(host_fill.mesh, "dispatch", _refused)
    r_down = host_fill.probe("winbox")
    assert calls == 1 and r_down["online"] is False and r_down["probe_status"] == "no answer"

    # Case 3: times out on both attempts -> offline, probe_status='slow'!
    calls = 0
    def _always_timeout(_host, _verb, timeout=10):
        nonlocal calls
        calls += 1
        raise TimeoutError("timed out")
    monkeypatch.setattr(host_fill.mesh, "dispatch", _always_timeout)
    r_to = host_fill.probe("winbox")
    assert calls == 2 and r_to["online"] is False and r_to["probe_status"] == "slow"


def test_close_paseo_ph_already_absent_proof_vs_unreadable(tmp_path: Path, monkeypatch) -> None:
    from tools import paseo_names, paseo_ph

    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", tmp_path)
    monkeypatch.setattr(node_dispatch, "_ph_lock_or_tmux_alive", lambda _ld, _sid: None)

    # Unreadable list -> MUST refuse!
    monkeypatch.setattr(paseo_names, "_rows", lambda _k: None)
    with pytest.raises(node_dispatch.Refusal, match="agent list unreadable"):
        node_dispatch.verb_close_paseo_ph("cto", "c93d9ff5", "0c8f4904")

    # Readable list, no matching room, no sidecar, no claim, no process -> already_absent!
    monkeypatch.setattr(paseo_names, "_rows", lambda _k: [{"Id": "other", "Title": "something else"}])
    res = node_dispatch.verb_close_paseo_ph("cto", "c93d9ff5", "0c8f4904")
    assert res["closed"] is True and res["verified"] is True and res["already_absent"] is True

    # Readable list, room STILL present -> MUST refuse!
    monkeypatch.setattr(node_dispatch, "_find_ph_room_by_labels", lambda _rows, _sid, _p: "live-aid-123")
    with pytest.raises(node_dispatch.Refusal, match="room still present"):
        node_dispatch.verb_close_paseo_ph("cto", "c93d9ff5", "0c8f4904")


def test_bl_studio_pull_yields_on_waiter_and_keeps_pulled_videos(tmp_path: Path, monkeypatch) -> None:
    events: list[str] = []

    class _FakePage:
        url = "https://www.tiktok.com/tiktokstudio/content"

    class _FakeBrowser:
        page = _FakePage()
        def attach(self): pass
        def close(self): pass
        def navigate_and_collect(self, url, expect_content_list=False):
            if expect_content_list:
                return [("https://www.tiktok.com/tiktokstudio/api/item_list", {
                    "item_list": [
                        {"id": "111", "desc": "v1", "create_time": int(datetime.now(timezone.utc).timestamp())},
                        {"id": "222", "desc": "v2", "create_time": int(datetime.now(timezone.utc).timestamp())},
                    ],
                    "account": {"follower_num": 10},
                })]
            return []

    monkeypatch.setattr(bl_studio_pull.home_lock, "queue_status", lambda _k: {"waiters": [{"owner": "lunar"}]})
    monkeypatch.setattr(bl_studio_pull.home_lock, "release", lambda _k, owner=None: events.append("release"))
    def _fail_reacquire(_k, owner=None, purpose="", wait_s=0):
        events.append("reacquire_fail")
        raise RuntimeError("lock busy")
    monkeypatch.setattr(bl_studio_pull.home_lock, "acquire", _fail_reacquire)

    payload, _jp, _cp = bl_studio_pull.run_live_pull(
        out_dir=tmp_path / "out",
        raw_schema_dir=tmp_path / "raw",
        browser_factory=_FakeBrowser,
        lock_key="home:contabo:9282",
        lock_owner="cgo-pull",
        yield_sleep_s=0.0,
    )
    assert events == ["release", "reacquire_fail"]
    assert len(payload["videos"]) == 2
    assert payload.get("missing_video_ids") == ["222"]


def test_bl_studio_pull_wait_time_excluded_from_max_loop_s(tmp_path: Path, monkeypatch) -> None:
    """Review 1 #5: a lock wait longer than max_loop_s MUST NOT cut the remaining videos."""
    import time as _t

    class _FakePage:
        url = "https://www.tiktok.com/tiktokstudio/content"

    class _FakeBrowser:
        page = _FakePage()
        def attach(self): pass
        def close(self): pass
        def navigate_and_collect(self, url, expect_content_list=False):
            if expect_content_list:
                return [("https://www.tiktok.com/tiktokstudio/api/item_list", {
                    "item_list": [
                        {"id": "101", "desc": "v1", "create_time": int(datetime.now(timezone.utc).timestamp())},
                        {"id": "102", "desc": "v2", "create_time": int(datetime.now(timezone.utc).timestamp())},
                        {"id": "103", "desc": "v3", "create_time": int(datetime.now(timezone.utc).timestamp())},
                    ],
                    "account": {"follower_num": 10},
                })]
            return []

    monkeypatch.setattr(bl_studio_pull.home_lock, "queue_status", lambda _k: {"waiters": [{"owner": "lunar"}]})
    monkeypatch.setattr(bl_studio_pull.home_lock, "release", lambda _k, owner=None: None)
    def _slow_reacquire(_k, owner=None, purpose="", wait_s=0):
        _t.sleep(0.25)  # longer than max_loop_s=0.15!
    monkeypatch.setattr(bl_studio_pull.home_lock, "acquire", _slow_reacquire)

    payload, _jp, _cp = bl_studio_pull.run_live_pull(
        out_dir=tmp_path / "out",
        raw_schema_dir=tmp_path / "raw",
        browser_factory=_FakeBrowser,
        lock_key="home:contabo:9282",
        lock_owner="cgo-pull",
        max_loop_s=0.15,
        yield_sleep_s=0.0,
    )
    assert not payload.get("missing_video_ids")
    assert len(payload["videos"]) == 3


def test_lunar_watch_dedupes_browser_busy_with_holder_name(tmp_path: Path, monkeypatch) -> None:
    """Review 1 #6: 3 jobs behind 1 lock holder produce ONE browser_busy:home:contabo:9282 row."""
    cron = tmp_path / "lunar_cron.sqlite3"
    conn = sqlite3.connect(cron)
    conn.execute("CREATE TABLE lunar_cron_runs (id INTEGER PRIMARY KEY, job_id TEXT, ok INTEGER, finished_at TEXT, summary TEXT)")
    now = datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc)
    rid = 1
    for job in ("bl_tiktok_dm_defense", "bl_comments_sweep", "bl_tiktok_dm_offense"):
        for _ in range(4):
            conn.execute(
                "INSERT INTO lunar_cron_runs VALUES (?, ?, 0, ?, 'HomeLockHeld: lock busy')",
                (rid, job, now.isoformat()),
            )
            rid += 1
    conn.commit()
    conn.close()

    from tools import home_lock
    monkeypatch.setattr(home_lock, "queue_status", lambda _k: {"holder": {"owner": "cgo-studio-pull"}})

    log = sqlite3.connect(":memory:")
    log.executescript(lunar_watch.SCHEMA)
    found = lunar_watch.check_jobs(log, cron, now)
    busy = [f for f in found if f[0].startswith("browser_busy:")]
    assert len(busy) == 1
    assert busy[0][0] == "browser_busy:home:contabo:9282"
    for tok in ("cgo-studio-pull", "bl_tiktok_dm_defense", "bl_comments_sweep", "bl_tiktok_dm_offense"):
        assert tok in busy[0][2]


def test_capacity_systemctl_show_activating_and_unreadable(monkeypatch) -> None:
    """Review 1 #3: Type=oneshot `activating` counts as live; non-zero/empty/unknown -> None."""
    import subprocess as _sp
    midday = datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)  # 12:00 TH

    def _fake_show(out: str, rc: int = 0):
        return lambda cmd, **kw: _sp.CompletedProcess(cmd, rc, out, "")

    # activating -> True (even when lock is free!)
    monkeypatch.setattr(capacity.subprocess, "run", _fake_show("activating\n", 0))
    assert capacity.is_cgo_pull_window(midday, lock_status_fn=lambda _k: {"holder": None}) is True
    # reloading -> True
    monkeypatch.setattr(capacity.subprocess, "run", _fake_show("reloading\n", 0))
    assert capacity.is_cgo_pull_window(midday, lock_status_fn=lambda _k: {"holder": None}) is True
    # inactive -> False
    monkeypatch.setattr(capacity.subprocess, "run", _fake_show("inactive\n", 0))
    assert capacity.is_cgo_pull_window(midday, lock_status_fn=lambda _k: {"holder": None}) is False
    # non-zero exit with lock unreadable -> None -> falls back to fixed 06:25-06:45 window
    def _boom(_k): raise RuntimeError("no lock")
    monkeypatch.setattr(capacity.subprocess, "run", _fake_show("", 1))
    assert capacity.is_cgo_pull_window(midday, lock_status_fn=_boom) is False
    in_win = datetime(2026, 12, 28, 23, 30, tzinfo=timezone.utc)  # 06:30 TH
    assert capacity.is_cgo_pull_window(in_win, lock_status_fn=_boom) is True


def test_capacity_is_cgo_pull_window_prefers_live_lock_and_falls_back() -> None:
    midday = datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)   # 12:00 TH (outside fixed 06:25-06:45)
    assert capacity.is_cgo_pull_window(
        midday,
        lock_status_fn=lambda _k: {"holder": {"owner": "cgo-studio-pull", "purpose": "pull"}},
        unit_active_fn=lambda _u: False,
    ) is True
    assert capacity.is_cgo_pull_window(
        midday,
        lock_status_fn=lambda _k: {"holder": None},
        unit_active_fn=lambda _u: True,
    ) is True
    assert capacity.is_cgo_pull_window(
        midday,
        lock_status_fn=lambda _k: {"holder": None},
        unit_active_fn=lambda _u: False,
    ) is False
    # Both unreadable -> falls back to fixed 06:25-06:45 TH window!
    in_win = datetime(2026, 12, 28, 23, 30, tzinfo=timezone.utc)  # 06:30 TH
    def _boom(_x): raise RuntimeError("unreadable")
    assert capacity.is_cgo_pull_window(in_win, lock_status_fn=_boom, unit_active_fn=_boom) is True
    assert capacity.is_cgo_pull_window(midday, lock_status_fn=_boom, unit_active_fn=_boom) is False


def test_watchdog_review_nudge_persisted_and_ph_owner_fallback(tmp_path: Path, monkeypatch) -> None:
    """Review 2 #7: no in-memory _review_nudged; ledger event persisted before send;
    write failure sends 0 letters; PH owner addressed by sid with lane C-level fallback."""
    from runners import watchdog

    assert not hasattr(watchdog, "_review_nudged")

    # Real SQLite ledger test: restart (no in-memory state) -> second tick sends 0 letters.
    db_path = tmp_path / "tasks.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE events ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, actor TEXT, "
        "kind TEXT, payload TEXT, ts TEXT)"
    )
    conn.commit()
    conn.close()

    from contextlib import contextmanager

    @contextmanager
    def _fake_conn():
        c = sqlite3.connect(db_path)
        try:
            yield c
            c.commit()
        finally:
            c.close()

    monkeypatch.setattr(watchdog.db, "get_conn", _fake_conn)

    sent: list[tuple[str, str, str | None, str | None]] = []

    def _send_ok(target, message, *, kind=None, subject=None):
        sent.append((target, message, kind, subject))
        return "queued"

    ph_task = {
        "id": "task-rev1",
        "title": "stuck review",
        "owner_role": "project_head",
        "owner_cto": "42d94121",
        "sponsor_lane": "cto",
    }
    # Tick 1: writes review_nudged and sends to exact PH session.
    assert watchdog._nudge_review_owner_once(ph_task, send_fn=_send_ok) is True
    assert [s[0] for s in sent] == ["project_head-42d94121"]
    assert sent[0][2] == "report" and sent[0][3] == "review waiting: task-rev1"

    # Tick 2 (fresh call, zero in-memory cache): sees ledger event -> 0 letters!
    sent.clear()
    assert watchdog._nudge_review_owner_once(ph_task, send_fn=_send_ok) is False
    assert sent == []

    # Event write failure -> 0 letters!
    def _write_boom(*_args):
        raise RuntimeError("db read-only")

    sent.clear()
    assert watchdog._nudge_review_owner_once(
        {**ph_task, "id": "task-rev-boom"},
        events_fn=lambda _tid: [],
        log_event_fn=_write_boom,
        send_fn=_send_ok,
    ) is False
    assert sent == []

    # Event read failure -> fail closed, 0 letters!
    def _read_boom(_tid):
        raise RuntimeError("db offline")

    logged: list[tuple] = []
    assert watchdog._nudge_review_owner_once(
        {**ph_task, "id": "task-rev-rboom"},
        events_fn=_read_boom,
        log_event_fn=lambda *a: logged.append(a),
        send_fn=_send_ok,
    ) is False
    assert sent == [] and logged == []

    # PH owner with empty sid -> falls back directly to lane C-level (sponsor_lane='cmo').
    sent.clear()
    assert watchdog._nudge_review_owner_once(
        {"id": "task-rev2", "title": "no sid", "owner_role": "project_head", "owner_cto": "", "sponsor_lane": "cmo"},
        send_fn=_send_ok,
    ) is True
    assert [s[0] for s in sent] == ["cmo"]

    # PH owner whose send fails (gone) -> falls back to lane C-level from .spawned_by!
    (tmp_path / "project_head-deadbeef.spawned_by").write_text("cxo:cmo:12345678\n", encoding="utf-8")
    attempts: list[str] = []

    def _ph_gone(target, message, *, kind=None, subject=None):
        attempts.append(target)
        if target.startswith("project_head-"):
            raise ValueError("no live Project Head #deadbeef")
        return "queued"

    assert watchdog._nudge_review_owner_once(
        {"id": "task-rev3", "title": "gone ph", "owner_role": "project_head", "owner_cto": "deadbeef"},
        send_fn=_ph_gone,
        locks_dir=tmp_path,
    ) is True
    assert attempts == ["project_head-deadbeef", "cmo"]
