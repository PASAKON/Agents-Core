"""Tests for #186 Part A: config/room-lifecycle.yaml and plan-only tools/room_hibernate.py."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import room_hibernate as rh  # noqa: E402

AID = "11111111-2222-3333-4444-555555555555"
NOW = datetime(2026, 12, 31, 13, 0, tzinfo=timezone.utc).timestamp()
OLD_ISO = "2026-12-31T12:00:00Z"     # 60 min ago
RECENT_ISO = "2026-12-31T12:55:00Z"  # 5 min ago


def _clean_deps(
    *,
    role: str = "project_head",
    sid: str = "19240a71",
    project: str = "CtoDesk",
    aid: str = AID,
    status: str = "idle",
    updated_at: str = OLD_ISO,
    **overrides,
) -> dict:
    entry = {"role": role, "sid": sid, "box": f"{role}-{sid}", "claim": aid, "project": project}
    deps = {
        "list_claims": lambda _ld: [entry],
        "paseo_agents": lambda: {aid: {"id": aid, "status": status, "updatedAt": updated_at}},
        "paseo_inspect": lambda _a: {"Status": status, "UpdatedAt": updated_at, "Archived": False, "pendingPermissions": []},
        "permit_ls": lambda: [],
        "unread_letters": lambda _r, _s, _i: 0,
        "child_check": lambda _r, _s: (False, None),
        "owner_relay_state": lambda _p: {"pending": {}, "rewake": {}},
        "pending_run_cards": lambda: [],
        "pending_relay_text": lambda: "",
        "lock_held": lambda _ld, _a, _b: (False, None),
    }
    deps.update(overrides)
    return deps


def test_config_matches_matrix_and_cos_always_on() -> None:
    cfg = rh.load_lifecycle_config()
    assert cfg["roles"]["coo"]["always_on"] is True
    assert cfg["roles"]["coo"]["idle_minutes"] is None
    for role in ("cto", "cmo", "cgo", "cfo", "cawo"):
        assert cfg["roles"][role]["tier"] == 2
        assert cfg["roles"][role]["idle_minutes"] == 20
    assert cfg["roles"]["cawo"]["can_spend"] is False
    assert cfg["rooms"]["CtoDesk"]["idle_minutes"] == 10
    assert cfg["rooms"]["CtoTools"]["idle_minutes"] == 10
    assert cfg["rooms"]["BlackLiquidity"]["idle_minutes"] == 15
    assert cfg["rooms"]["ExpertAdvisor"]["tier"] == 2
    assert cfg["system_notices"]["zero_token_only"] is True


def test_eligible_idle_room_plans_sleep(tmp_path: Path) -> None:
    plan = rh.build_plan(locks_dir=tmp_path / "locks", inbox_root=tmp_path / "inbox", now=NOW, deps=_clean_deps())
    assert plan["mode"] == "plan_only"
    assert plan["counts"] == {"total": 1, "sleep": 1, "keep": 0}
    assert plan["rooms"][0]["decision"] == "sleep"
    assert plan["rooms"][0]["reasons"] == ["eligible_idle"]


@pytest.mark.parametrize("case,overrides,expected_reason", [
    ("cos_always_on", {"role": "coo", "sid": "4da7cfa6", "project": ""}, "cos_always_on"),
    ("not_paseo_room", {"aid": "label:19240a71"}, "not_a_paseo_room"),
    ("running", {"status": "running"}, "running"),
    ("already_closed", {"status": "closed"}, "already_closed"),
    ("idle_below_threshold", {"updated_at": RECENT_ISO}, "idle_below_threshold"),
    ("pending_permission_info", {"paseo_inspect": lambda _a: {"Status": "idle", "UpdatedAt": OLD_ISO, "pendingPermissions": [{}]}}, "pending_permission"),
    ("pending_permission_cli", {"permit_ls": lambda: [{"agentId": AID, "id": "p1"}]}, "pending_permission"),
    ("permission_unreadable", {"permit_ls": lambda: None}, "permission_check_unreadable"),
    ("unread_letters", {"unread_letters": lambda _r, _s, _i: 2}, "unread_or_queued_letters"),
    ("inbox_unreadable", {"unread_letters": lambda _r, _s, _i: None}, "inbox_unreadable"),
    ("live_child", {"child_check": lambda _r, _s: (True, None)}, "live_child_process"),
    ("child_unreadable", {"child_check": lambda _r, _s: (False, "child_check_unreadable")}, "child_check_unreadable"),
    ("relay_pending_wakeup", {"owner_relay_state": lambda _p: {"pending": {"project_head-19240a71": ["x"]}, "rewake": {}}}, "pending_wakeup"),
    ("relay_unreadable", {"owner_relay_state": lambda _p: None}, "owner_relay_unreadable"),
    ("pending_run_card", {"pending_run_cards": lambda: ["project_head-19240a71"]}, "pending_run_card"),
    ("run_card_unreadable", {"pending_run_cards": lambda: None}, "run_card_check_unreadable"),
    ("pending_relay_req", {"pending_relay_text": lambda: "rq-123 open project_head-19240a71"}, "pending_relay_request"),
    ("relay_cli_unreadable", {"pending_relay_text": lambda: None}, "relay_check_unreadable"),
    ("open_lock", {"lock_held": lambda _ld, _a, _b: (True, None)}, "open_reload_or_send_lock"),
    ("lock_unreadable", {"lock_held": lambda _ld, _a, _b: (False, "lock_check_unreadable")}, "lock_check_unreadable"),
    ("unknown_role", {"role": "mystery", "project": ""}, "lifecycle_unknown"),
    ("agent_ls_unreadable", {"paseo_agents": lambda: None}, "paseo_agent_ls_unreadable"),
    ("inspect_unreadable", {"paseo_inspect": lambda _a: None}, "paseo_inspect_unreadable"),
    ("last_activity_unreadable", {"updated_at": ""}, "last_activity_unreadable"),
])
def test_keep_rules_and_fail_closed(tmp_path: Path, case: str, overrides: dict, expected_reason: str) -> None:
    clean_kw = {}
    for k in ("role", "sid", "project", "aid", "status", "updated_at"):
        if k in overrides:
            clean_kw[k] = overrides.pop(k)
    deps = _clean_deps(**clean_kw, **overrides)
    plan = rh.build_plan(locks_dir=tmp_path / "locks", inbox_root=tmp_path / "inbox", now=NOW, deps=deps)
    room = plan["rooms"][0]
    assert room["decision"] == "keep", f"{case}: expected keep, got {room}"
    assert any(r.startswith(expected_reason) for r in room["reasons"]), f"{case}: {room['reasons']}"


def test_wake_marker_file_keeps_room(tmp_path: Path) -> None:
    ld = tmp_path / "locks"
    ld.mkdir()
    (ld / f".paseo-wake-queued-{AID}.json").write_text('{"queued_at": 1}', encoding="utf-8")
    plan = rh.build_plan(locks_dir=ld, inbox_root=tmp_path / "inbox", now=NOW, deps=_clean_deps())
    assert plan["rooms"][0]["decision"] == "keep"
    assert "pending_wakeup" in plan["rooms"][0]["reasons"]


def test_log_file_must_be_outside_repo_and_bounded_watch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="outside the repository"):
        rh.main(["plan", "--log-file", str(ROOT / "inside.jsonl")])

    out_log = tmp_path / "plan-24h.jsonl"
    monkeypatch.setattr(rh, "build_plan", lambda **_k: {
        "schema_version": "room-hibernate-plan.v1",
        "mode": "plan_only",
        "ts_utc": "2026-12-31T13:00:00Z",
        "ts_th": "2026-12-31T20:00:00+07:00",
        "counts": {"total": 1, "sleep": 0, "keep": 1},
        "rooms": [{"box": "coo-4da7cfa6", "role": "coo", "tier": 1, "status": "idle", "idle_minutes": 90.0, "decision": "keep", "reasons": ["cos_always_on"]}],
    })
    assert rh.main(["plan", "--watch", "--interval-s", "0.01", "--duration-h", "0.1", "--max-runs", "2", "--log-file", str(out_log)]) == 0
    lines = [json.loads(ln) for ln in out_log.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert lines[0]["rooms"][0]["reasons"] == ["cos_always_on"]


def test_missing_locks_dir_fails_loudly_and_state_dir_routes_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(FileNotFoundError, match="locks_dir not found"):
        rh._default_list_claims(tmp_path / "missing-locks")

    wt_root = tmp_path / "repo" / "worktrees" / "wt-a"
    main_state = tmp_path / "repo" / "state"
    wt_root.mkdir(parents=True)
    main_state.mkdir(parents=True)
    assert rh._default_state_dir(wt_root) == main_state
    with pytest.raises(ValueError, match="outside the repository"):
        rh._validate_external_log_path(tmp_path / "repo" / "inside-main.jsonl", repo_root=wt_root)

    seen: dict[str, Path] = {}

    def _capture(**kwargs) -> dict:
        seen["locks_dir"] = kwargs["locks_dir"]
        seen["inbox_root"] = kwargs["inbox_root"]
        seen["relay_state_path"] = kwargs["relay_state_path"]
        return {
            "schema_version": "room-hibernate-plan.v1",
            "mode": "plan_only",
            "ts_utc": "2026-12-31T13:00:00Z",
            "ts_th": "2026-12-31T20:00:00+07:00",
            "counts": {"total": 0, "sleep": 0, "keep": 0},
            "rooms": [],
        }

    monkeypatch.setattr(rh, "build_plan", _capture)
    custom_state = tmp_path / "custom-state"
    assert rh.main(["plan", "--state-dir", str(custom_state)]) == 0
    assert seen == {
        "locks_dir": custom_state.resolve() / "locks",
        "inbox_root": custom_state.resolve() / "inbox",
        "relay_state_path": custom_state.resolve() / "owner_relay.json",
    }
