"""ORG-283133 S1 tests: unified presence, unknown-preserving watch_box, redirected deliver, steward letters.

Every external edge (hub, Paseo, mailbox) is faked in tmp_path. No real DB, no Paseo CLI, no ssh.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from lib import mailbox, presence, roles
from tools import disk_steward as ds
from tools import portfolio_delivery as pd
from tools import portfolio_watch as pw

NOW = datetime(2026, 12, 29, 3, 40, tzinfo=timezone.utc)


def _agent(aid: str, role: str, sid: str, status: str = "idle", provider: str = "agy",
           *, job: str = "", project: str = "", archived_at: str | None = None,
           shadow_room: str | None = None) -> dict:
    labels = {"org.role": role, "org.sid": sid}
    if job:
        labels["org.job"] = job
    if project:
        labels["org.project"] = project
    if shadow_room:
        labels["org.shadow_room"] = shadow_room
    return {
        "id": aid,
        "status": status,
        "provider": provider,
        "labels": labels,
        "archivedAt": archived_at,
    }


def _claim(locks: Path, role: str, sid: str, aid: str) -> None:
    locks.mkdir(parents=True, exist_ok=True)
    (locks / f"{role}-{sid}.paseo").write_text(aid, encoding="utf-8")


@pytest.fixture(autouse=True)
def _clean_cache():
    presence.clear_cache()
    yield
    presence.clear_cache()


def test_all_five_lanes_ph_pm_and_shadow_across_claude_agy_codex(tmp_path):
    locks = tmp_path / "locks"
    all_lanes = list(roles.c_level_roles())
    assert len(all_lanes) == 6

    # Seed 5 lanes + PH (Developer job descriptive only) + PM + shadow tab
    hub_rows = [
        {"role": "cto", "sid": "c93d9ff5", "status": "running", "stale": False, "provider": "claude", "host": "contabo"},
    ]
    agents = []
    # Remaining 4 lanes on AGY / Codex via Paseo claims + labels
    for i, lane in enumerate(all_lanes[1:], start=1):
        sid = f"lane{i:04d}"
        aid = f"00000000-0000-0000-0000-00000000000{i}"
        prov = "agy" if i % 2 else "codex"
        _claim(locks, lane, sid, aid)
        agents.append(_agent(aid, lane, sid, status="idle", provider=prov, project=lane.upper()))

    # Project Head (CtoTools -> Developer job descriptive only) on AGY
    ph_aid = "11111111-1111-1111-1111-111111111111"
    _claim(locks, roles.PH_ROLE, "42d94121", ph_aid)
    agents.append(_agent(ph_aid, roles.PH_ROLE, "42d94121", status="running", provider="agy", job="Developer", project="CtoTools"))

    # Project Manager on Codex
    pm_aid = "22222222-2222-2222-2222-222222222222"
    _claim(locks, roles.PM_ROLE, "pm000001", pm_aid)
    agents.append(_agent(pm_aid, roles.PM_ROLE, "pm000001", status="idle", provider="codex", project="OrgPM"))

    # Remote shadow tab
    sh_aid = "33333333-3333-3333-3333-333333333333"
    agents.append(_agent(sh_aid, roles.PH_ROLE, "deadbeef", status="running", provider="shadow", shadow_room="aa11bb22"))
    shadows = {"deadbeef": {"id": "aa11bb22", "ph_sid": "deadbeef", "host": "mac", "label": "MacPH"}}

    calls = []

    def fake_paseo():
        calls.append(1)
        return agents

    snap = presence.snapshot(
        now=NOW, locks_dir=locks, host="contabo",
        hub_rows_fn=lambda: hub_rows,
        paseo_runner=fake_paseo,
        shadow_rooms_fn=lambda: shadows,
    )
    assert len(calls) == 1
    # Cached second resolve makes ZERO extra agent ls calls
    for lane_idx, lane in enumerate(all_lanes[1:], start=1):
        rec = presence.resolve(f"{lane}-lane{lane_idx:04d}", snap=snap)
        assert rec.state == "live" and rec.source == "paseo_local"
    assert presence.resolve("cto-c93d9ff5", snap=snap).state == "live"
    ph_rec = presence.resolve("project_head-42d94121", snap=snap)
    assert ph_rec.state == "live" and ph_rec.provider == "agy" and ph_rec.job == "Developer" and ph_rec.role == "project_head"
    pm_rec = presence.resolve("project_manager-pm000001", snap=snap)
    assert pm_rec.state == "live" and pm_rec.provider == "codex"
    sh_rec = presence.resolve("project_head-deadbeef", snap=snap)
    assert sh_rec.state == "live" and sh_rec.provider == "shadow" and sh_rec.host == "mac"

    # Second snapshot within TTL reuses cache (still 1 agent ls total!)
    presence.snapshot(
        now=NOW + timedelta(seconds=2), locks_dir=locks, host="contabo",
        hub_rows_fn=lambda: hub_rows, paseo_runner=fake_paseo, shadow_rooms_fn=lambda: shadows,
    )
    assert len(calls) == 1


def test_closed_mismatch_label_only_duplicate_host_and_expired(tmp_path):
    locks = tmp_path / "locks"
    # Closed (archived) room
    _claim(locks, "cmo", "closed01", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    # Claim/label mismatch (MUST be unknown, never live)
    _claim(locks, "cmo", "mismat01", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    # Label alone (no claim file!) MUST NOT become live
    agents = [
        _agent("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "cmo", "closed01", status="running", archived_at="2026-12-28T10:00:00Z"),
        _agent("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "cto", "other999", status="running"),
        _agent("cccccccc-cccc-cccc-cccc-cccccccccccc", "cmo", "label001", status="running"),
    ]
    hub_rows = [
        # Duplicate sid across two hosts
        {"role": "project_head", "sid": "dupsid01", "status": "idle", "stale": False, "host": "contabo"},
        {"role": "project_head", "sid": "dupsid01", "status": "idle", "stale": False, "host": "mac"},
        # Expired hub record -> unknown
        {"role": "cgo", "sid": "expired1", "status": "idle", "stale": True, "host": "contabo"},
    ]
    snap = presence.snapshot(
        now=NOW, locks_dir=locks, host="contabo",
        hub_rows_fn=lambda: hub_rows,
        paseo_runner=lambda: agents,
        shadow_rooms_fn=lambda: {},
        session_status_fn=lambda: {},
    )
    assert presence.resolve("cmo-closed01", snap=snap).state == "closed"
    mm = presence.resolve("cmo-mismat01", snap=snap)
    assert mm.state == "unknown" and mm.reason == "claim_label_mismatch"
    # Label alone (no claim file!) MUST NOT become live (absent/unclaimed -> unknown/not_observed under Review #2)
    assert presence.resolve("cmo-label001", snap=snap).state == "unknown"
    assert presence.resolve("cmo-label001", snap=snap).reason == "not_observed"
    dup = presence.resolve("project_head-dupsid01", snap=snap)
    assert dup.state == "unknown" and dup.reason == "duplicate_sid_multi_host"
    assert presence.resolve("project_head-dupsid01", host="mac", snap=snap).state == "live"
    exp = presence.resolve("cgo-expired1", snap=snap)
    assert exp.state == "unknown" and exp.reason == "expired"


def test_paseo_timeout_and_hub_outage_keep_unknown_owner_box(tmp_path, monkeypatch):
    locks = tmp_path / "locks"
    _claim(locks, "cmo", "e785343f", "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")
    # Paseo timeout -> unknown (never closed!)
    snap_to = presence.snapshot(
        now=NOW, locks_dir=locks, host="contabo",
        hub_rows_fn=lambda: [],
        paseo_runner=lambda: None,
        shadow_rooms_fn=lambda: {},
    )
    assert presence.resolve("cmo-e785343f", snap=snap_to).state == "unknown"

    # Hub outage -> unknown (never closed!)
    def hub_down():
        raise RuntimeError("pg down")

    snap_hd = presence.snapshot(
        now=NOW, locks_dir=locks, host="contabo",
        hub_rows_fn=hub_down,
        paseo_runner=lambda: [],
        shadow_rooms_fn=lambda: {},
    )
    assert presence.resolve("cfo-dead0001", snap=snap_hd).state == "unknown"

    # watch_box keeps unknown owner instead of redirecting!
    monkeypatch.setattr(pd, "live_boxes", lambda: {"cto-c93d9ff5"})
    monkeypatch.setattr(presence, "resolve", lambda box, **kw: presence.PresenceRecord(
        role="project_head", sid="19240a71", job="", project="", provider="agy", host="contabo",
        state="unknown", source="claim_only", verified_at="2026-12-29T03:40:00Z", expires_at=None, reason="paseo_timeout",
    ))
    assert pd.watch_box("project_head-19240a71", "cto") == "project_head-19240a71"


def test_redirect_is_labelled_recorded_and_not_counted_as_ph_told(tmp_path, monkeypatch):
    monkeypatch.setattr(pw, "STATE_PATH", tmp_path / "pw.json")
    monkeypatch.setattr(pw.mail_wake, "wake", lambda *a, **kw: {"woke": True})
    monkeypatch.setattr(pd, "watch_box", lambda box, lane=None: "cto-c93d9ff5")
    sent = []
    state = {"episodes": {"proj:late": {"start": "2026-12-29T03:00:00Z", "sent": [], "red": False}}}
    out, errs = pw.deliver(
        [{"box": "project_head-19240a71", "lane": "cto", "body": "original body", "subject": "late", "key": "proj:late", "step": "first"}],
        state,
        send=lambda *a, **kw: sent.append((a, kw)),
    )
    assert errs == [] and len(sent) == 1
    assert sent[0][0][:2] == ("cto", "c93d9ff5")
    assert sent[0][0][2].splitlines()[0] == "redirected: meant for project_head-19240a71"
    ep = state["episodes"]["proj:late"]
    assert ep["redirected_to"] == "cto-c93d9ff5"
    assert "first" not in ep["sent"]  # must NOT count as "the PH was told"!


def test_disk_steward_sends_all_three_letters_even_when_first_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "STATE", tmp_path)
    monkeypatch.setattr(ds, "cto_main_box", lambda: "cto-primary")
    monkeypatch.setattr(ds, "lane_usage", lambda _: {"cmo-owner": 123})
    monkeypatch.setattr(pw.portfolio_delivery, "watch_box", lambda box, lane=None: box)
    monkeypatch.setattr(pw.mail_wake, "wake", lambda *a, **kw: {"woke": True})

    attempts = []

    def flaky_send(role, sid, body, *args, **kwargs):
        attempts.append(f"{role}-{sid}")
        if len(attempts) == 1:
            raise OSError("first inbox full")
        return tmp_path / "ok.json"

    monkeypatch.setattr(mailbox, "send", flaky_send)
    with pytest.raises(RuntimeError, match="first|OSError"):
        ds.letters("contabo", "red", "2026-12-29", {}, False)
    # All 3 queued letters were attempted (first failed, other two still went out!)
    assert len(attempts) == 3


def test_review1_all_six_behaviors(tmp_path, monkeypatch):
    from tools import paseo_ph

    locks = tmp_path / "state" / "locks"
    locks.mkdir(parents=True)
    monkeypatch.setattr(presence, "LOCKS_DIR", locks)
    monkeypatch.setattr(pd, "ROOT", tmp_path)
    monkeypatch.setattr(paseo_ph, "_shadow_rooms_by_ph", lambda: {})
    monkeypatch.setattr(pd, "_inbox_dir", lambda b: True)

    # Row 1: stale hub row stays unknown -> watch_box keeps owner (never redirected!)
    monkeypatch.setattr(pd, "_raw_hub_rows", lambda: [
        {"role": "cto", "sid": "main1", "status": "running", "stale": False},
        {"role": "project_head", "sid": "aaaa1111", "status": "idle", "stale": True},
    ])
    monkeypatch.setattr(pd, "live_boxes", lambda: {"cto-main1"})
    monkeypatch.setattr(presence, "_paseo_agent_ls", lambda **k: (True, []))
    assert pd.watch_box("project_head-aaaa1111", "cto") == "project_head-aaaa1111"

    # Row 2: unobserved remote room = unknown (not_observed); positive closed evidence via session_status
    s_unobs = presence.snapshot(now=NOW, locks_dir=locks, host="contabo", hub_rows_fn=lambda: [], paseo_runner=lambda: [], shadow_rooms_fn=lambda: {}, session_status_fn=lambda: {})
    r_unobs = presence.resolve("project_head-remote99", snap=s_unobs)
    assert r_unobs.state == "unknown" and r_unobs.reason == "not_observed"
    s_ss = presence.snapshot(
        now=NOW, locks_dir=locks, host="contabo",
        hub_rows_fn=lambda: [], paseo_runner=lambda: [], shadow_rooms_fn=lambda: {},
        session_status_fn=lambda: {"project_head-saved001": "saved"},
    )
    r_ss = presence.resolve("project_head-saved001", snap=s_ss)
    assert r_ss.state == "closed" and r_ss.reason == "session_status:saved"

    # Row 3: redirected first letter sends ONCE over 5 runs; when PH returns live, PH STILL gets its own first once!
    orig_watch_box = pd.watch_box
    monkeypatch.setattr(pw, "STATE_PATH", tmp_path / "pw_r3.json")
    monkeypatch.setattr(pw.mail_wake, "wake", lambda *a, **k: {})
    monkeypatch.setattr(pd, "watch_box", lambda b, lane=None: "cto-main1")
    lead_sent = []
    st = {"episodes": {}}
    f = {"key": "proj:late", "kind": "late", "ph": "project_head-aaaa1111", "owner": "cto-main1", "lane": "cto", "since": NOW}
    monkeypatch.setattr(pw, "_letter", lambda *a: {"box": "project_head-aaaa1111", "subject": "s", "body": "b"})
    for i in range(5):
        pw.deliver(pw.plan([f], st, NOW + timedelta(minutes=i)), st, send=lambda *a, **k: lead_sent.append(a[:2]))
    assert len(lead_sent) == 1
    assert st["episodes"]["proj:late"]["redirected"] == {"first": "cto-main1"}
    assert st["episodes"]["proj:late"]["sent"] == []
    # PH comes back live -> gets its own first once
    ph_sent = []
    monkeypatch.setattr(pd, "watch_box", lambda b, lane=None: b)
    pw.deliver(pw.plan([f], st, NOW + timedelta(minutes=10)), st, send=lambda *a, **k: ph_sent.append(a[:2]))
    pw.deliver(pw.plan([f], st, NOW + timedelta(minutes=15)), st, send=lambda *a, **k: ph_sent.append(a[:2]))
    assert ph_sent == [("project_head", "aaaa1111")]

    # Row 4: steward retries ONLY failed letter same day even if byte size changed; never re-sends delivered one!
    monkeypatch.setattr(ds, "STATE", tmp_path / "steward")
    monkeypatch.setattr(ds, "record", lambda *a, **k: None)
    monkeypatch.setattr(pd, "watch_box", lambda b, lane=None: b)
    sizes = [{"cmo-1": 5 * 10**9, "cfo-1": 6 * 10**9}, {"cmo-1": 5 * 10**9 + 123, "cfo-1": 6 * 10**9 + 456}]
    monkeypatch.setattr(ds, "lane_usage", lambda h: sizes.pop(0))
    tries = []

    def flaky(role, sid, *a, **k):
        tries.append(role)
        if role == "cmo" and tries.count("cmo") == 1:
            raise OSError("x")
        return tmp_path / "ok.json"

    monkeypatch.setattr(mailbox, "send", flaky)
    stamps = {}
    with pytest.raises(RuntimeError):
        ds.letters("contabo", "green", "2026-12-29", stamps, False)
    assert tries == ["cmo", "cfo"] and stamps.get("lane_day") is None
    ds.letters("contabo", "green", "2026-12-29", stamps, False)
    assert tries == ["cmo", "cfo", "cmo"] and stamps.get("lane_day") == "2026-12-29"

    # Row 5: lane_box() & target() see live AGY CMO for closed CMO-lane PH
    monkeypatch.setattr(pd, "_raw_hub_rows", lambda: [{"role": "cto", "sid": "c93d9ff5", "status": "idle", "stale": False}])
    monkeypatch.setattr(pd, "live_boxes", lambda: {"cto-c93d9ff5"})
    (locks / "cmo-active").write_text("e785343f")
    (locks / "cmo-e785343f.paseo").write_text("ag1")
    (locks / "project_head-bbbb2222.paseo").write_text("ag2")
    monkeypatch.setattr(presence, "_paseo_agent_ls", lambda **k: (True, [
        {"id": "ag1", "status": "idle", "provider": "agy", "labels": {"org.role": "cmo", "org.sid": "e785343f"}},
        {"id": "ag2", "status": "closed", "provider": "agy", "archivedAt": "2026-12-28T10:00:00Z", "labels": {"org.role": "project_head", "org.sid": "bbbb2222"}},
    ]))
    monkeypatch.setattr(pd, "watch_box", orig_watch_box)
    assert pd.watch_box("project_head-bbbb2222", "cmo") == "cmo-e785343f"
    assert pd.watch_box("cmo-e785343f", "cmo") == "cmo-e785343f"
    assert pd.target({"lane": "cmo", "ph_session": ""}, {"cto-c93d9ff5"}) == ("cmo-e785343f", "lead")

    # Row 6: real PM labels (org.session_id, no org.sid) & real shadow labels (org.shadow_room / org.ph_sid)
    (locks / "project_manager-955699f1.paseo").write_text("c4ce0907")
    monkeypatch.setattr(presence, "_paseo_agent_ls", lambda **k: (True, [
        {
            "id": "c4ce0907",
            "status": "idle",
            "provider": "antigravity/gemini-helium",
            "labels": {"org.role": "project_manager", "org.owner_role": "coo", "org.shadow_worker": "1", "org.session_id": "955699f1"},
        },
        {
            "id": "sh999999",
            "status": "running",
            "provider": "shadow",
            "labels": {"org.shadow_room": "aa22bb33", "org.ph_sid": "778899aa"},
        },
    ]))
    pm_r = presence.resolve("project_manager-955699f1", hub_rows_fn=lambda: [], locks_dir=locks, shadow_rooms_fn=lambda: {})
    assert pm_r.state == "live" and pm_r.reason == ""
    sh_r = presence.resolve(
        "project_head-778899aa", hub_rows_fn=lambda: [], locks_dir=locks,
        shadow_rooms_fn=lambda: {"778899aa": {"id": "aa22bb33", "ph_sid": "778899aa", "host": "mac"}},
    )
    assert sh_r.state == "live" and sh_r.source == "paseo_shadow"


def test_review2_default_session_status_reads_c_level_sessions_via_record_close(tmp_path, monkeypatch):
    import contextlib
    import sqlite3
    from lib import db
    from tools import session_status

    db_path = tmp_path / "sessions.sqlite3"
    init_conn = sqlite3.connect(db_path)
    init_conn.execute(
        """CREATE TABLE c_level_sessions (
            role TEXT NOT NULL,
            session_id TEXT NOT NULL,
            spawned_at TEXT,
            status TEXT,
            closed_at TEXT,
            note TEXT,
            resume_uuid TEXT,
            PRIMARY KEY (role, session_id)
        )"""
    )
    init_conn.commit()
    init_conn.close()

    @contextlib.contextmanager
    def fake_get_conn():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(session_status, "get_conn", fake_get_conn)
    monkeypatch.setattr(db, "get_conn", fake_get_conn)
    session_status.record_close("project_head", "deadcafe", "closed", note="done", locks_dir=tmp_path)

    snap = presence.snapshot(
        now=NOW, locks_dir=tmp_path / "locks", host="contabo",
        hub_rows_fn=lambda: [], paseo_runner=lambda: [], shadow_rooms_fn=lambda: {},
    )
    assert snap["session_status_ok"] is True
    assert snap["session_status_error"] == ""
    rec = presence.resolve("project_head-deadcafe", snap=snap)
    assert rec.state == "closed"
    assert rec.reason == "session_status:closed"


def test_review2_session_status_failure_stays_unknown_and_visible(tmp_path, monkeypatch):
    from tools import session_status

    def boom():
        raise RuntimeError("hub_timeout")

    monkeypatch.setattr(session_status, "list_sessions", boom)
    snap = presence.snapshot(
        now=NOW, locks_dir=tmp_path / "locks", host="contabo",
        hub_rows_fn=lambda: [], paseo_runner=lambda: [], shadow_rooms_fn=lambda: {},
    )
    assert snap["session_status_ok"] is False
    assert snap["session_status_error"] == "session_status_error:RuntimeError"
    rec = presence.resolve("project_head-deadcafe", snap=snap)
    assert rec.state == "unknown"
    assert "session_status_error:RuntimeError" in rec.reason


def test_review3_cgo_asleep_active_pointer_and_preference(tmp_path, monkeypatch):
    from tools import paseo_ph

    locks = tmp_path / "state" / "locks"
    locks.mkdir(parents=True)
    monkeypatch.setattr(presence, "LOCKS_DIR", locks)
    monkeypatch.setattr(pd, "ROOT", tmp_path)
    monkeypatch.setattr(paseo_ph, "_shadow_rooms_by_ph", lambda: {})
    monkeypatch.setattr(pd, "_inbox_dir", lambda b: True)
    monkeypatch.setattr(pd, "_raw_hub_rows", lambda: [])
    monkeypatch.setattr(pd, "live_boxes", lambda: set())
    monkeypatch.setattr(presence, "_read_session_statuses", lambda fn=None: (True, {}, ""))

    # CGO active pointer points to idle-unloaded room (status="closed", archivedAt=None) -> asleep
    (locks / "cgo-active").write_text("cc65047e", encoding="utf-8")
    (locks / "cgo-cc65047e.paseo").write_text("cgo-ag-1", encoding="utf-8")
    (locks / "project_head-arch0001.paseo").write_text("ph-arch-1", encoding="utf-8")
    (locks / "project_head-phsleep1.paseo").write_text("ph-sleep-1", encoding="utf-8")

    agents = [
        _agent("cgo-ag-1", "cgo", "cc65047e", status="closed", provider="agy", archived_at=None),
        _agent("ph-arch-1", "project_head", "arch0001", status="closed", provider="agy", archived_at="2026-12-28T10:00:00Z"),
        _agent("ph-sleep-1", "project_head", "phsleep1", status="closed", provider="agy", archived_at=None),
    ]
    monkeypatch.setattr(presence, "_paseo_agent_ls", lambda **k: (True, agents))

    cgo_rec = presence.resolve("cgo-cc65047e", locks_dir=locks, hub_rows_fn=lambda: [], shadow_rooms_fn=lambda: {})
    assert cgo_rec.state == "asleep" and cgo_rec.reason == "idle_unloaded"

    # watch_box, lane_box, target all return asleep CGO box; archived PH in cgo redirects to it
    assert pd.watch_box("cgo-cc65047e", "cgo") == "cgo-cc65047e"
    assert pd.lane_box("cgo", set()) == "cgo-cc65047e"
    assert pd.target({"lane": "cgo", "ph_session": ""}, set()) == ("cgo-cc65047e", "lead")
    assert pd.watch_box("project_head-arch0001", "cgo") == "cgo-cc65047e"

    # Asleep PH counts as reachable for watch_box and target
    assert pd.watch_box("project_head-phsleep1", "cgo") == "project_head-phsleep1"
    assert pd.target({"lane": "cgo", "ph_session": "phsleep1"}, set()) == ("project_head-phsleep1", "ph")

    # Active pointer wins when it is asleep, even if another box in the lane is live
    (locks / "cgo-live9999.paseo").write_text("cgo-ag-2", encoding="utf-8")
    agents_with_live = [
        *agents,
        _agent("cgo-ag-2", "cgo", "live9999", status="idle", provider="agy"),
    ]
    presence.clear_cache()
    monkeypatch.setattr(presence, "_paseo_agent_ls", lambda **k: (True, agents_with_live))
    assert pd.lane_box("cgo", set()) == "cgo-cc65047e"

    # Without active pointer, live is preferred over asleep
    (locks / "cgo-active").unlink()
    presence.clear_cache()
    assert pd.lane_box("cgo", set()) == "cgo-live9999"


def test_review3_asleep_vs_session_row_archived_and_shadow(tmp_path):
    locks = tmp_path / "locks"
    _claim(locks, "cfo", "aslpcls1", "id-aslp-cls")
    _claim(locks, "cfo", "aslpsav1", "id-aslp-sav")
    _claim(locks, "cfo", "runoldc1", "id-run-oldc")
    _claim(locks, "cfo", "idlesav1", "id-idle-sav")
    _claim(locks, "cfo", "arch0001", "id-arch-001")
    _claim(locks, "cfo", "archrun1", "id-arch-run")

    agents = [
        _agent("id-aslp-cls", "cfo", "aslpcls1", status="closed", provider="agy", archived_at=None),
        _agent("id-aslp-sav", "cfo", "aslpsav1", status="closed", provider="agy", archived_at=None),
        _agent("id-run-oldc", "cfo", "runoldc1", status="running", provider="agy", archived_at=None),
        _agent("id-idle-sav", "cfo", "idlesav1", status="idle", provider="agy", archived_at=None),
        _agent("id-arch-001", "cfo", "arch0001", status="closed", provider="agy", archived_at="2026-12-28T09:00:00Z"),
        _agent("id-arch-run", "cfo", "archrun1", status="running", provider="agy", archived_at="2026-12-28T09:00:00Z"),
        _agent("id-sh-aslp", roles.PH_ROLE, "shsleep1", status="closed", provider="shadow", archived_at=None, shadow_room="rmsleep1"),
        _agent("id-sh-arch", roles.PH_ROLE, "sharch01", status="closed", provider="shadow", archived_at="2026-12-28T09:00:00Z", shadow_room="rmarch01"),
    ]
    shadows = {
        "shsleep1": {"id": "rmsleep1", "ph_sid": "shsleep1", "host": "mac", "label": "MacAsleep"},
        "sharch01": {"id": "rmarch01", "ph_sid": "sharch01", "host": "mac", "label": "MacArchived"},
    }
    session_rows = {
        "cfo-aslpcls1": "closed",
        "cfo-aslpsav1": "saved",
        "cfo-runoldc1": "closed",
        "cfo-idlesav1": "saved",
    }
    snap = presence.snapshot(
        now=NOW, locks_dir=locks, host="contabo",
        hub_rows_fn=lambda: [],
        paseo_runner=lambda: agents,
        shadow_rooms_fn=lambda: shadows,
        session_status_fn=lambda: session_rows,
    )

    # Closing row beats asleep
    r_cls = presence.resolve("cfo-aslpcls1", snap=snap)
    assert r_cls.state == "closed" and r_cls.reason == "session_status:closed"
    r_sav = presence.resolve("cfo-aslpsav1", snap=snap)
    assert r_sav.state == "closed" and r_sav.reason == "session_status:saved"

    # Running / idle room beats old closing row (reopened)
    assert presence.resolve("cfo-runoldc1", snap=snap).state == "live"
    assert presence.resolve("cfo-idlesav1", snap=snap).state == "live"

    # Archived room stays closed
    r_arch1 = presence.resolve("cfo-arch0001", snap=snap)
    assert r_arch1.state == "closed" and r_arch1.reason == "archived"
    r_arch2 = presence.resolve("cfo-archrun1", snap=snap)
    assert r_arch2.state == "closed" and r_arch2.reason == "archived"

    # Shadow tab asleep vs archived
    sh_a = presence.resolve("project_head-shsleep1", snap=snap)
    assert sh_a.state == "asleep" and sh_a.reason == "shadow_idle_unloaded"
    sh_c = presence.resolve("project_head-sharch01", snap=snap)
    assert sh_c.state == "closed" and sh_c.reason == "shadow_archived"


def test_review3_all_five_lanes_asleep_disk_steward_reaches_all_five(tmp_path, monkeypatch):
    from tools import paseo_ph

    all_lanes = list(roles.c_level_roles())
    assert len(all_lanes) == 6

    locks = tmp_path / "state" / "locks"
    locks.mkdir(parents=True)
    monkeypatch.setattr(presence, "LOCKS_DIR", locks)
    monkeypatch.setattr(pd, "ROOT", tmp_path)
    monkeypatch.setattr(paseo_ph, "_shadow_rooms_by_ph", lambda: {})
    monkeypatch.setattr(pd, "_inbox_dir", lambda b: True)
    monkeypatch.setattr(pd, "_raw_hub_rows", lambda: [])
    monkeypatch.setattr(pd, "live_boxes", lambda: set())
    monkeypatch.setattr(presence, "_read_session_statuses", lambda fn=None: (True, {}, ""))
    monkeypatch.setattr(ds, "STATE", tmp_path / "steward")
    monkeypatch.setattr(ds, "record", lambda *a, **k: None)
    monkeypatch.setattr(pw.mail_wake, "wake", lambda *a, **k: {"woke": True})

    agents = []
    usage = {}
    expected = set()
    for i, lane in enumerate(all_lanes, start=1):
        sid = f"aslp{i:04d}"
        aid = f"asleep-agent-{i}"
        (locks / f"{lane}-active").write_text(sid, encoding="utf-8")
        (locks / f"{lane}-{sid}.paseo").write_text(aid, encoding="utf-8")
        agents.append(_agent(aid, lane, sid, status="closed", provider="agy", archived_at=None))
        box = f"{lane}-{sid}"
        usage[box] = i * 10**9
        expected.add((lane, sid))

    monkeypatch.setattr(presence, "_paseo_agent_ls", lambda **k: (True, agents))
    monkeypatch.setattr(ds, "lane_usage", lambda h: usage)

    delivered = []

    def fake_send(role, sid, body, *args, **kwargs):
        delivered.append((role, sid, body))
        return tmp_path / f"{role}-{sid}.json"

    monkeypatch.setattr(mailbox, "send", fake_send)
    stamps = {}
    ds.letters("contabo", "green", "2026-12-29", stamps, False)

    assert {(r, s) for r, s, _ in delivered} == expected
    assert all(not b.startswith("redirected:") for _, _, b in delivered)
    assert stamps.get("lane_day") == "2026-12-29"
