"""ORG-283133 S5 PR 1 tests: role types in policies/agents.yaml, loader refusal,
CtoDesk/CtoTools not roles, and single 'may this room close?' helper reusing S3 safe close.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import config, roles  # noqa: E402

POLICY_PATH = ROOT / "policies" / "agents.yaml"


def test_every_role_in_policy_has_valid_type_and_preserved_keys() -> None:
    raw_text = POLICY_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text)
    roles_map = data["roles"]
    assert len(roles_map) >= 22

    # Loader passes cleanly on real policy.
    roles.validate_role_types(roles_map)

    for name, entry in roles_map.items():
        assert "level" in entry, f"{name} missing level"
        rtype = entry.get("type")
        if name == "ceo":
            assert rtype == "human"
        else:
            assert rtype in roles.ROLE_TYPES, f"{name} has invalid type {rtype!r}"

    # Brief specifics: executives, managers, coo key kept.
    for exec_role in ("cto", "cfo", "cgo", "cmo", "coo"):
        assert roles_map[exec_role]["type"] == "executive"
    assert "coo" in roles_map and roles_map["coo"]["level"] == "c"
    for mgr_role in ("project_head", "project_manager"):
        assert roles_map[mgr_role]["type"] == "manager"
    assert roles_map["project_manager"]["level"] == "w"

    # care and probe carry written reasons beside their type choice.
    lines = raw_text.splitlines()
    for rname in ("care", "probe"):
        idx = next(i for i, ln in enumerate(lines) if ln == f"  {rname}:")
        block = "\n".join(lines[idx:idx + 8])
        type_line = next(ln for ln in block.splitlines() if ln.strip().startswith("type:"))
        assert "# reason:" in type_line, f"{rname} needs written reason beside type: {type_line!r}"


def test_loader_refuses_role_without_type(monkeypatch, tmp_path: Path) -> None:
    data = copy.deepcopy(yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8")))
    data["roles"]["mystery_agent"] = {"display": "Mystery", "level": "w", "model": "sonnet"}
    bad = tmp_path / "agents.yaml"
    bad.write_text(yaml.safe_dump(data), encoding="utf-8")

    monkeypatch.setattr(config, "AGENTS_CONFIG", bad)
    config.agents.cache_clear()
    try:
        with pytest.raises(ValueError, match="mystery_agent"):
            config.agents()
    finally:
        config.agents.cache_clear()


def test_loader_refuses_unknown_type_and_non_ceo_human(monkeypatch, tmp_path: Path) -> None:
    base = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))

    # Unknown type
    d1 = copy.deepcopy(base)
    d1["roles"]["robot_helper"] = {"display": "Robot", "level": "w", "type": "robot"}
    p1 = tmp_path / "agents_unknown.yaml"
    p1.write_text(yaml.safe_dump(d1), encoding="utf-8")
    monkeypatch.setattr(config, "AGENTS_CONFIG", p1)
    config.agents.cache_clear()
    try:
        with pytest.raises(ValueError, match="robot_helper"):
            config.agents()
    finally:
        config.agents.cache_clear()

    # Non-ceo claiming human
    d2 = copy.deepcopy(base)
    d2["roles"]["fake_human"] = {"display": "Fake", "level": "w", "type": "human"}
    p2 = tmp_path / "agents_human.yaml"
    p2.write_text(yaml.safe_dump(d2), encoding="utf-8")
    monkeypatch.setattr(config, "AGENTS_CONFIG", p2)
    config.agents.cache_clear()
    try:
        with pytest.raises(ValueError, match="fake_human"):
            config.agents()
    finally:
        config.agents.cache_clear()


def test_project_names_are_not_roles() -> None:
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    for proj_name in ("CtoDesk", "CtoTools", "ctodesk", "ctotools"):
        assert proj_name not in data["roles"]
        with pytest.raises(ValueError, match="unknown role"):
            roles.role_type(proj_name)


def test_may_close_room_by_type(monkeypatch) -> None:
    # Executive & manager rest even if accepted=True.
    for r in ("cto", "cfo", "cgo", "cmo", "coo", "project_head", "project_manager"):
        ok, reason = roles.may_close_room(r, accepted=True)
        assert ok is False and "rests" in reason

    # Human (ceo) is not a room.
    ok, reason = roles.may_close_room("ceo", accepted=True)
    assert ok is False and reason == "human_not_a_room"

    # Worker closes ONLY after acceptance.
    for r in ("developer", "video_editor", "capture_operator", "care", "probe"):
        ok_no, r_no = roles.may_close_room(r, accepted=False)
        assert ok_no is False and r_no == "worker_not_accepted"
        ok_yes, r_yes = roles.may_close_room(r, accepted=True)
        assert ok_yes is True and r_yes == "worker_accepted"

    # Service has no AI room.
    monkeypatch.setattr(roles, "role_type", lambda name: "service" if name == "watchdog" else name)
    ok_svc, r_svc = roles.may_close_room("watchdog", accepted=True)
    assert ok_svc is False and r_svc == "service_has_no_ai_room"


def test_safe_close_by_role_reuses_paseo_ph_close(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []

    from tools import paseo_ph

    def _fake_close(ph_sid: str, **kwargs):
        calls.append((ph_sid, kwargs))
        return {"closed": True, "verified": True, "ph_sid": ph_sid}

    monkeypatch.setattr(paseo_ph, "close_shadow_ph", _fake_close)

    # Executive / manager / unaccepted worker -> refused, close_shadow_ph NOT called.
    r1 = roles.safe_close_by_role("cto", "11111111", accepted=True)
    r2 = roles.safe_close_by_role("project_head", "22222222", accepted=True)
    r3 = roles.safe_close_by_role("developer", "33333333", accepted=False)
    assert all(r["closed"] is False and r["refused_by_role_type"] is True for r in (r1, r2, r3))
    assert calls == []

    # Accepted worker -> delegates straight to S3 close_shadow_ph.
    r4 = roles.safe_close_by_role("developer", "44444444", accepted=True)
    assert r4 == {"closed": True, "verified": True, "ph_sid": "44444444"}
    assert len(calls) == 1 and calls[0][0] == "44444444"


def test_count_sessions_by_type_separates_workers_and_project_heads() -> None:
    rows = [
        {"role": "developer"},
        {"role": "video_editor"},
        {"role": "project_head"},
        {"role": "project_manager"},
        {"role": "cto"},
        {"role": "unknown_xyz"},
    ]
    counts = roles.count_sessions_by_type(rows)
    assert counts["workers"] == 2
    assert counts["project_heads"] == 1
    assert counts["managers"] == 2
    assert counts["executives"] == 1
    assert counts["unknown"] == 1


def test_spawn_ph_parse_explicit_owner_refuses_to_guess(monkeypatch) -> None:
    from tools import spawn_ph

    monkeypatch.setenv("CXO_ROLE", "cto")
    monkeypatch.setenv("CXO_SESSION_ID", "c93d9ff5")

    # Missing explicit owner MUST refuse even though CXO_ROLE/CXO_SESSION_ID are in env!
    with pytest.raises(spawn_ph.Refused, match="refusing to guess"):
        spawn_ph.parse_explicit_owner(owner_role=None, owner_sid=None, sponsor_lane="cto", scope="AlphaProj")

    # Explicit record stores all five provenance fields separately and intermediary grants no authority.
    rec = spawn_ph.parse_explicit_owner(
        owner_role="cto",
        owner_sid="c93d9ff5",
        sponsor_lane="cto",
        scope="AlphaProj",
        ph="42d94121",
        ceo_order="O-20261229-0800",
        intermediary="coo-4da7cfa6",
    )
    assert rec == {
        "ceo_order": "O-20261229-0800",
        "intermediary": "coo-4da7cfa6",
        "sponsor_lane": "cto",
        "ph": "42d94121",
        "scope": "AlphaProj",
        "owner_role": "cto",
        "owner_sid": "c93d9ff5",
        "intermediary_grants_authority": False,
    }
