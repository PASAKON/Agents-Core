"""Tests for CEO 2-tier KPI & Routine Lock (origin: cxo vs origin: ceo)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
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
from lib import routine_registry as rr  # noqa: E402
from tools import agy_permit, cos_checkpoint as cp, routine_registry as rr_cli  # noqa: E402

CARD_ID = "RUN-20261231-1131-a1b2"
Q_CARD_ID = "Q-20261231-1131-beef"


def test_seed_loads_standing_ceo_locked_routines(tmp_path: Path) -> None:
    items = rr.list_entries(store_path=tmp_path / "ov.json")
    by_id = {it["id"]: it for it in items}
    for req_id in (
        "coo-lunar-daily-audit",
        "cto-friction-audit",
        "cgo-daily-pull",
        "cgo-daily-wake",
        "cto-systemd-health",
    ):
        assert req_id in by_id
        assert by_id[req_id]["origin"] == "ceo"
        assert by_id[req_id]["locked"] is True


def test_cxo_autonomous_and_ceo_hard_lock_in_routine_registry(tmp_path: Path) -> None:
    store = tmp_path / "overrides.json"
    env_coo = {"CXO_ROLE": "coo"}
    env_cto = {"CXO_ROLE": "cto"}

    # 1. origin: cxo autonomous create/update/pause/delete in own lane succeeds.
    created = rr.upsert_entry(
        "coo-weekly-voice-kpi",
        lane="coo",
        kind="kpi",
        origin="cxo",
        title="Weekly voice score",
        target="4.2",
        store_path=store,
        environ=env_coo,
    )
    assert created["origin"] == "cxo" and created["locked"] is False

    updated = rr.upsert_entry(
        "coo-weekly-voice-kpi",
        lane="coo",
        kind="kpi",
        origin="cxo",
        title="Weekly voice score",
        target="4.5",
        enabled=False,
        store_path=store,
        environ=env_coo,
    )
    assert updated["target"] == "4.5" and updated["enabled"] is False

    # Cross-lane mutation refused.
    with pytest.raises(rr.RoutineRegistryForbidden, match="cross-lane"):
        rr.upsert_entry(
            "coo-weekly-voice-kpi",
            lane="coo",
            kind="kpi",
            title="Hijack",
            store_path=store,
            environ=env_cto,
        )

    deleted = rr.delete_entry("coo-weekly-voice-kpi", store_path=store, environ=env_coo)
    assert deleted["ok"] is True

    # 2. origin: ceo HARD LOCK refuses modify/pause/delete without BOTH card + unlock env.
    for bad_card, bad_env in (
        (None, env_coo),
        (CARD_ID, env_coo),
        (None, {**env_coo, "ORG_CEO_ROUTINE_UNLOCK": "1"}),
        ("invalid-card", {**env_coo, "ORG_CEO_ROUTINE_UNLOCK": "1"}),
    ):
        with pytest.raises(rr.RoutineRegistryForbidden, match="CEO-locked"):
            rr.upsert_entry(
                "coo-lunar-daily-audit",
                lane="coo",
                kind="routine",
                origin="cxo",
                title="Try downgrade",
                enabled=False,
                approved_card=bad_card,
                store_path=store,
                environ=bad_env,
            )
        with pytest.raises(rr.RoutineRegistryForbidden, match="CEO-locked"):
            rr.delete_entry(
                "coo-lunar-daily-audit",
                approved_card=bad_card,
                store_path=store,
                environ=bad_env,
            )

    # 3. With BOTH valid --approved-card AND ORG_CEO_ROUTINE_UNLOCK=1 -> succeeds.
    env_unlock = {**env_coo, "ORG_CEO_ROUTINE_UNLOCK": "1"}
    mod = rr.upsert_entry(
        "coo-lunar-daily-audit",
        lane="coo",
        kind="routine",
        origin="ceo",
        order_ref="O-20261230-162",
        title="LuNar daily audit (rescheduled by CEO)",
        schedule="09:00 TH",
        approved_card=CARD_ID,
        store_path=store,
        environ=env_unlock,
    )
    assert mod["schedule"] == "09:00 TH" and mod["last_approved_card"] == CARD_ID

    del_seed = rr.delete_entry(
        "coo-lunar-daily-audit",
        approved_card=Q_CARD_ID,
        store_path=store,
        environ=env_unlock,
    )
    assert del_seed["ok"] is True and del_seed["approved_card"] == Q_CARD_ID
    remaining_ids = {it["id"] for it in rr.list_entries(store_path=store)}
    assert "coo-lunar-daily-audit" not in remaining_ids

    # CLI exit 2 when CEO-locked op attempted without unlock.
    assert rr_cli.main(["delete", "--id", "cto-friction-audit", "--store", str(store)]) == 2


def test_cos_checkpoint_2tier_origin_lock(tmp_path: Path) -> None:
    store = tmp_path / "cp.json"
    now = datetime(2026, 12, 31, 4, 30, tzinfo=timezone.utc)
    env_coo = {"CXO_ROLE": "coo", "CXO_SESSION_ID": "4da7cfa6"}

    # origin: cxo autonomous add/update/cancel works.
    cxo_cp = cp.add_checkpoint(
        at="10:00-TH",
        label="cxo-check",
        note="initial",
        origin="cxo",
        store_path=store,
        now=now,
        environ=env_coo,
    )
    assert cxo_cp["origin"] == "cxo"
    upd_cxo = cp.update_checkpoint(cxo_cp["id"], note="updated", store_path=store, now=now, environ=env_coo)
    assert upd_cxo["note"] == "updated"
    can_cxo = cp.cancel_checkpoint(cxo_cp["id"], store_path=store, now=now, environ=env_coo)
    assert can_cxo["status"] == "cancelled"

    # origin: ceo requires valid --order-ref.
    with pytest.raises(cp.CheckpointError, match="--order-ref"):
        cp.add_checkpoint(
            at="10:30-TH",
            label="ceo-no-ref",
            note="must fail",
            origin="ceo",
            store_path=store,
            now=now,
            environ=env_coo,
        )

    ceo_cp = cp.add_checkpoint(
        at="10:30-TH",
        label="ceo-order",
        note="CEO standing order",
        origin="ceo",
        order_ref="Q-20261231-0430-abcd",
        store_path=store,
        now=now,
        environ=env_coo,
    )
    assert ceo_cp["origin"] == "ceo" and ceo_cp["order_ref"] == "Q-20261231-0430-abcd"

    # Blocked without BOTH card AND ORG_CEO_ROUTINE_UNLOCK=1.
    for bad_card, bad_env in (
        (None, env_coo),
        (CARD_ID, env_coo),
        (None, {**env_coo, "ORG_CEO_ROUTINE_UNLOCK": "1"}),
    ):
        with pytest.raises(cp.CheckpointForbidden, match="CEO-locked"):
            cp.update_checkpoint(
                ceo_cp["id"], note="tamper", approved_card=bad_card, store_path=store, now=now, environ=bad_env,
            )
        with pytest.raises(cp.CheckpointForbidden, match="CEO-locked"):
            cp.cancel_checkpoint(
                ceo_cp["id"], approved_card=bad_card, store_path=store, now=now, environ=bad_env,
            )

    # Allowed when BOTH valid card AND ORG_CEO_ROUTINE_UNLOCK=1 are set.
    env_unlock = {**env_coo, "ORG_CEO_ROUTINE_UNLOCK": "1"}
    upd_ceo = cp.update_checkpoint(
        ceo_cp["id"], note="approved tweak", approved_card=CARD_ID, store_path=store, now=now, environ=env_unlock,
    )
    assert upd_ceo["note"] == "approved tweak" and upd_ceo["last_approved_card"] == CARD_ID
    can_ceo = cp.cancel_checkpoint(
        ceo_cp["id"], approved_card=Q_CARD_ID, store_path=store, now=now, environ=env_unlock,
    )
    assert can_ceo["status"] == "cancelled" and can_ceo["approved_card"] == Q_CARD_ID


def test_agy_permit_and_family_gate_for_routine_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live_root = str(agy_permit.ROOT)
    for role in ("cto", "cmo", "coo", "cfo", "cgo"):
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.routine_registry list --json"},
            live_root,
            role,
        ) is None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.routine_registry upsert --id kpi-1 --lane " + role + " --kind kpi --title test"},
            live_root,
            role,
        ) is None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.routine_registry delete --id kpi-1 --approved-card " + CARD_ID},
            live_root,
            role,
        ) is not None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.routine_registry list --store /tmp/x.json"},
            live_root,
            role,
        ) is not None
        assert agy_permit.refusal(
            "run_command",
            {"CommandLine": "bash scripts/hub/org-python.sh -m tools.routine_registry list --seed /tmp/x.yaml"},
            live_root,
            role,
        ) is not None
    assert agy_permit.refusal(
        "run_command",
        {"CommandLine": "bash scripts/hub/org-python.sh -m tools.routine_registry list"},
        live_root,
        "project_head",
    ) is not None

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
        {"CommandLine": "bash scripts/hub/org-python.sh -m tools.routine_registry upsert --id a --lane coo --kind kpi --title t"},
        live_root,
        "coo",
    )
    assert why is not None and "family turn" in why.lower()
    assert json.loads(cache.read_text(encoding="utf-8"))["session_id"] == "coo-sid"
