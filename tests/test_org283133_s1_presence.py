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
    assert len(all_lanes) == 5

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
    )
    assert presence.resolve("cmo-closed01", snap=snap).state == "closed"
    mm = presence.resolve("cmo-mismat01", snap=snap)
    assert mm.state == "unknown" and mm.reason == "claim_label_mismatch"
    assert presence.resolve("cmo-label001", snap=snap).state == "closed"  # label alone proves nothing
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
