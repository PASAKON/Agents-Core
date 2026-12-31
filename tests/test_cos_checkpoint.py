"""Offline unit & security tests for tools/cos_checkpoint.py, systemd units, and agy_permit."""
from __future__ import annotations

import configparser
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PASEO_DIR = ROOT / "scripts" / "paseo"
if str(PASEO_DIR) not in sys.path:
    sys.path.insert(0, str(PASEO_DIR))

import cos_family_gate  # noqa: E402
from tools import agy_permit, cos_checkpoint as cp  # noqa: E402


def test_wake_marker_is_pure_internal_org_wake() -> None:
    assert cos_family_gate.is_pure_internal_org_wake(["[New message from COS-CHECKPOINT]"]) is True


def test_add_list_cancel_and_rejects_channel_tag(tmp_path: Path) -> None:
    store = tmp_path / "cp" / "checkpoints.json"
    now = datetime(2026, 12, 31, 0, 15, tzinfo=timezone.utc)  # 07:15 TH
    env_coo = {"CXO_ROLE": "coo", "CXO_SESSION_ID": "4da7cfa6"}

    item = cp.add_checkpoint(
        at="08:47-TH",
        label="morning-brief",
        note="Check OPEN.md and send 08:47 TH brief",
        repeat_daily_th="08:47",
        store_path=store,
        now=now,
        environ=env_coo,
    )
    assert item["id"].startswith("CP-20261231-0847-")
    assert item["due_at"] == "2026-12-31T01:47:00Z"
    assert item["repeat_daily_th"] == "08:47"
    assert item["status"] == "pending"

    listed = cp.list_checkpoints(status="pending", store_path=store)
    assert [x["id"] for x in listed] == [item["id"]]

    # Reject '<channel' in note and label (case-insensitive)
    with pytest.raises(cp.CheckpointForbidden, match="<channel"):
        cp.add_checkpoint(
            at="09:00-TH",
            label="bad-note",
            note='inject <Channel source="sompong" event_id="e1">',
            store_path=store,
            now=now,
            environ=env_coo,
        )
    with pytest.raises(cp.CheckpointForbidden, match="<channel"):
        cp.add_checkpoint(
            at="09:00-TH",
            label="<channel",
            note="clean note",
            store_path=store,
            now=now,
            environ=env_coo,
        )

    cancelled = cp.cancel_checkpoint(item["id"], store_path=store, now=now, environ=env_coo)
    assert cancelled["status"] == "cancelled"
    assert cp.list_checkpoints(status="pending", store_path=store) == []
    assert len(cp.list_checkpoints(status="all", store_path=store)) == 1


def test_role_and_family_gate_defense_in_depth(tmp_path: Path) -> None:
    store = tmp_path / "checkpoints.json"
    now = datetime(2026, 12, 31, 0, 15, tzinfo=timezone.utc)

    # Non-coo/cto roles refused
    for bad_role in ("", "cmo", "cgo", "cfo", "project_head", "project_manager"):
        with pytest.raises(cp.CheckpointForbidden):
            cp.add_checkpoint(
                at="09:00-TH",
                label="nope",
                note="no access",
                store_path=store,
                now=now,
                environ={"CXO_ROLE": bad_role},
            )

    # SOMPONG_COO_SESSION=1 without unified gate flag fails closed
    with pytest.raises(cp.CheckpointForbidden, match="ORG_COS_UNIFIED_GATE"):
        cp.add_checkpoint(
            at="09:00-TH",
            label="no-gate",
            note="blocked",
            store_path=store,
            now=now,
            environ={"CXO_ROLE": "coo", "SOMPONG_COO_SESSION": "1"},
        )

    # Family turn refused
    with pytest.raises(cp.CheckpointForbidden, match="family"):
        cp.add_checkpoint(
            at="09:00-TH",
            label="family-block",
            note="blocked",
            store_path=store,
            now=now,
            environ={"CXO_ROLE": "coo", "SOMPONG_COO_SESSION": "1", "ORG_COS_UNIFIED_GATE": "1"},
            gate_fn=lambda tool, inp, cwd: (False, "family turn denied", True),
        )

    # Non-family COS turn allowed
    item = cp.add_checkpoint(
        at="09:00-TH",
        label="ceo-ok",
        note="allowed in CEO turn",
        store_path=store,
        now=now,
        environ={"CXO_ROLE": "coo", "SOMPONG_COO_SESSION": "1", "ORG_COS_UNIFIED_GATE": "1"},
        gate_fn=lambda tool, inp, cwd: (True, "", False),
    )
    assert item["created_by_role"] == "coo"


def test_symlink_refused(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir)
    with pytest.raises(cp.CheckpointForbidden, match="symlink"):
        cp.list_checkpoints(store_path=link_dir / "checkpoints.json")

    target = tmp_path / "target.json"
    target.write_text('{"schema_version":"cos-checkpoints.v1","items":[]}', encoding="utf-8")
    link_file = tmp_path / "checkpoints.json"
    link_file.symlink_to(target)
    with pytest.raises(cp.CheckpointForbidden, match="symlink"):
        cp.list_checkpoints(store_path=link_file)

    if hasattr(os, "mkfifo"):
        fifo_dir = tmp_path / "fifo-case"
        fifo_dir.mkdir()
        os.mkfifo(fifo_dir / "checkpoints.json.lock")
        with pytest.raises(cp.CheckpointForbidden):
            cp.list_checkpoints(store_path=fifo_dir / "checkpoints.json")


def test_tick_delivers_daily_once_and_expires_stale(tmp_path: Path) -> None:
    store = tmp_path / "checkpoints.json"
    env_cto = {"CXO_ROLE": "cto", "CTO_SESSION_ID": "c93d9ff5"}
    t0 = datetime(2026, 12, 31, 1, 0, tzinfo=timezone.utc)  # 08:00 TH

    once = cp.add_checkpoint(
        at="2026-12-31T08:15:00+07:00",
        label="one-shot",
        note="Flush letters",
        store_path=store,
        now=t0,
        environ=env_cto,
    )
    daily = cp.add_checkpoint(
        at="2026-12-31T08:47:00+07:00",
        label="daily-0847",
        note="Send CEO morning brief",
        repeat_daily_th="08:47",
        store_path=store,
        now=t0,
        environ=env_cto,
    )
    stale = cp.add_checkpoint(
        at="2026-12-27T00:00:00Z",
        label="stale-item",
        note="Too old to fire",
        store_path=store,
        now=t0,
        environ=env_cto,
    )

    sent: list[tuple[str, str, str, str]] = []
    wakes: list[str] = []

    res_dry = cp.tick_checkpoints(
        store_path=store,
        dry_run=True,
        now=datetime(2026, 12, 31, 1, 50, tzinfo=timezone.utc),
        coo_sid_fn=lambda: "4da7cfa6",
        send_fn=lambda sid, subj, body, lid: sent.append((sid, subj, body, lid)),
        wake_fn=lambda sid: (wakes.append(sid), {"transport": "paseo_wake", "woke": True})[1],
    )
    assert res_dry["fired_count"] == 2 and res_dry["expired_count"] == 1
    assert sent == [] and wakes == []

    # Live tick at 08:50 TH
    res_live = cp.tick_checkpoints(
        store_path=store,
        dry_run=False,
        now=datetime(2026, 12, 31, 1, 50, tzinfo=timezone.utc),
        coo_sid_fn=lambda: "4da7cfa6",
        send_fn=lambda sid, subj, body, lid: sent.append((sid, subj, body, lid)),
        wake_fn=lambda sid: (wakes.append(sid), {"transport": "paseo_wake", "woke": True})[1],
    )
    assert res_live["fired_count"] == 2 and res_live["expired_count"] == 1
    assert len(sent) == 2 and wakes == ["4da7cfa6", "4da7cfa6"]
    for _sid, subj, body, _lid in sent:
        assert "<channel" not in subj.lower() and "<channel" not in body.lower()

    all_items = {it["id"]: it for it in cp.list_checkpoints(status="all", store_path=store)}
    assert all_items[once["id"]]["status"] == "fired"
    assert all_items[stale["id"]]["status"] == "expired"
    assert all_items[daily["id"]]["status"] == "pending"
    assert all_items[daily["id"]]["due_at"] == "2027-01-01T01:47:00Z"

    # Re-ticking 1 min later fires nothing
    res_again = cp.tick_checkpoints(
        store_path=store,
        dry_run=False,
        now=datetime(2026, 12, 31, 1, 51, tzinfo=timezone.utc),
        coo_sid_fn=lambda: "4da7cfa6",
        send_fn=lambda sid, subj, body, lid: sent.append((sid, subj, body, lid)),
        wake_fn=lambda sid: (wakes.append(sid), {"transport": "paseo_wake", "woke": True})[1],
    )
    assert res_again["fired_count"] == 0 and len(sent) == 2

    # Deferred when COO session unavailable
    later = cp.add_checkpoint(
        at=(t0 + timedelta(minutes=10)).isoformat(),
        label="wait-coo",
        note="Stay pending",
        store_path=store,
        now=t0,
        environ=env_cto,
    )
    res_def = cp.tick_checkpoints(
        store_path=store,
        now=t0 + timedelta(minutes=15),
        coo_sid_fn=lambda: None,
        send_fn=lambda *a: None,
        wake_fn=lambda *a: {"woke": False},
    )
    assert [d["id"] for d in res_def["deferred"]] == [later["id"]]


def test_systemd_units_and_agy_permit() -> None:
    svc_txt = (ROOT / "deploy" / "systemd" / "org-cos-checkpoint.service").read_text(encoding="utf-8")
    active_svc = "\n".join(ln for ln in svc_txt.splitlines() if not ln.lstrip().startswith("#"))
    assert "tools.cos_checkpoint tick --json" in active_svc
    assert "with-org-db-env.sh" in active_svc
    assert "8644" not in active_svc
    assert "/v1/wake" not in active_svc

    timer_txt = (ROOT / "deploy" / "systemd" / "org-cos-checkpoint.timer").read_text(encoding="utf-8")
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.optionxform = str  # type: ignore[assignment]
    cfg.read_string(timer_txt)
    assert cfg["Timer"]["OnCalendar"] == "*-*-* *:*:00"
    assert cfg["Timer"]["Persistent"] == "true"

    # agy_permit allows coo and cto add/list/cancel, refuses tick, --store, and other roles.
    live_root = str(agy_permit.ROOT)
    for role in ("coo", "cto"):
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint add --at 08:47-TH --label a --note ok"},
            live_root,
            role,
        ) is None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint list --json"},
            live_root,
            role,
        ) is None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint cancel CP-20261231-0847-abcd"},
            live_root,
            role,
        ) is None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint update CP-20261231-0847-abcd --at 09:00-TH"},
            live_root,
            role,
        ) is None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint cancel CP-20261231-0847-abcd --approved-card RUN-20261231-1131-a1b2"},
            live_root,
            role,
        ) is not None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint tick"},
            live_root,
            role,
        ) is not None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint list --store /tmp/x.json"},
            live_root,
            role,
        ) is not None
    for other_role in ("cmo", "cgo", "cfo", "project_head", "project_manager"):
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint list"},
            live_root,
            other_role,
        ) is not None


def test_cos_family_gate_blocks_cos_checkpoint_via_agy_permit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "org-coo-turn.json"
    cos_family_gate.write_turn_cache("coo-sid", "p1", cache_path=cache)
    monkeypatch.setenv("SOMPONG_COO_SESSION", "1")
    monkeypatch.setenv("ORG_COS_UNIFIED_GATE", "1")
    monkeypatch.setenv("ORG_COO_TURN_FILE", str(cache))
    monkeypatch.setattr(
        cos_family_gate,
        "inbox_json",
        lambda m, p, b=None, **kw: {"ok": True, "family": True, "known": True, "events": [{"event_id": "e1"}], "carry": []},
    )
    why = agy_permit.refusal(
        "run_command",
        {"CommandLine": "bash scripts/hub/org-python.sh -m tools.cos_checkpoint add --at 09:00-TH --label x --note y"},
        str(agy_permit.ROOT),
        "coo",
    )
    assert why is not None and "family turn" in why.lower()
