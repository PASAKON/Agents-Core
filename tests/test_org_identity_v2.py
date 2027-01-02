"""Tests for D009 Phase 2 Role Identity Card v2 (Q-20270102-0145-6bc3)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import org_identity  # noqa: E402

POLICY = yaml.safe_load((ROOT / "policies" / "agents.yaml").read_text(encoding="utf-8"))
IDENTITY = yaml.safe_load((ROOT / "config" / "org-identity.yaml").read_text(encoding="utf-8"))


def _load_script(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def _clean_identity_cache():
    org_identity.clear_cache()
    yield
    org_identity.clear_cache()


def test_schema_v2_and_all_six_c_levels_populated() -> None:
    assert IDENTITY["schema_version"] == 2
    assert org_identity.inject_identity_card_enabled() is True

    c_levels = [r for r in POLICY["c_level"] if r != "ceo"]
    assert set(c_levels) == {"cto", "cmo", "coo", "cfo", "cgo", "cawo"}

    for role in c_levels:
        assert org_identity.role_title_en(role), role
        assert org_identity.role_title_th(role), role
        assert org_identity.role_reports_to(role) == "ceo", role
        duties = org_identity.role_top_duties(role)
        assert len(duties) == 3 and all(duties), role
        assert org_identity.role_authority_boundaries(role), role

    assert org_identity.role_title_en("ceo") == "Chief Executive Officer"
    assert org_identity.role_title_th("ceo") == "ประธานเจ้าหน้าที่บริหาร"


def test_role_alias_canonicalizes_cos_sompong_to_single_coo_holder() -> None:
    for alias in ("coo", "COS", "cos", "sompong", "chief_of_staff"):
        assert org_identity.resolve_role_alias(alias) == "coo", alias
        assert org_identity.role_ui_label(alias) == "COS", alias

    directory = org_identity.c_level_peer_directory()
    assert len(directory) == 6
    cos_entries = [line for line in directory if "(coo)" in line or line.startswith("COS ")]
    assert len(cos_entries) == 1
    assert "Chief of Staff (formerly COO)" in cos_entries[0]


def test_format_identity_card_budget_and_peer_roster() -> None:
    c_levels = ("coo", "cto", "cmo", "cgo", "cfo", "cawo")
    peer_labels = ("COS", "CTO", "CMO", "CGO", "CFO", "CAWO")
    expected_personas = {
        "coo": "persona=SomPong",
        "cto": "persona=Kavin",
        "cmo": "persona=Ging",
        "cgo": "persona=Hoo Lee Sheet",
        "cfo": "persona=Luca",
    }

    for role in c_levels:
        card = org_identity.format_identity_card(role, "abc12345")
        assert card.startswith(f"[Role Identity v2] key={role} |"), role
        if role in expected_personas:
            assert expected_personas[role] in card, f"{role} card missing {expected_personas[role]}"
        else:
            assert "persona=" not in card, f"{role} should omit redundant persona="
        assert org_identity.role_title_en(role) in card, role
        assert org_identity.role_title_th(role) in card, role
        assert "reports_to=CEO" in card, role
        assert "Duties:" in card, role
        assert "Limits:" in card, role
        assert "coo/COS=1 holder" in card, role
        for lbl in peer_labels:
            assert lbl in card, f"{role} card missing peer {lbl}"
        assert len(card) <= 680, f"{role} card too long: {len(card)} chars\n{card}"


def test_format_identity_card_hides_persona_when_use_personas_false(monkeypatch, tmp_path: Path) -> None:
    flipped = dict(IDENTITY)
    flipped_org = dict(IDENTITY["org"])
    flipped_org["use_personas"] = False
    flipped["org"] = flipped_org
    cfg_path = tmp_path / "org-identity.yaml"
    cfg_path.write_text(yaml.safe_dump(flipped, allow_unicode=True), encoding="utf-8")

    monkeypatch.setattr(org_identity, "ORG_IDENTITY_CONFIG", cfg_path)
    org_identity.clear_cache()

    for role in ("coo", "cto", "cmo", "cgo", "cfo", "cawo"):
        card = org_identity.format_identity_card(role, "abc12345")
        assert "persona=" not in card, f"{role} leaked persona= when use_personas is False"


def test_rollback_switch_disables_injection_and_paseo_pointer(monkeypatch, tmp_path: Path) -> None:
    ph_pointer = _load_script("ph_pointer_v2", "scripts/paseo/ph_pointer.py")
    enabled_text = ph_pointer.text({"ORG_PASEO_CLEVEL": "abc12345", "CXO_SESSION_ID": "abc12345", "CXO_ROLE": "cto"})
    assert "[Role Identity v2] key=cto" in enabled_text

    # Project Heads must NOT get the C-level Role Identity v2 card.
    ph_text = ph_pointer.text({"ORG_PASEO_PH": "deadbeef", "CXO_SESSION_ID": "deadbeef", "ORG_PH_LANE": "cto", "ORG_PH_PROJECT": "CtoTools", "ORG_PH_OWNER": "c93d9ff5"})
    assert "[Role Identity v2]" not in ph_text

    flipped = dict(IDENTITY)
    flipped_org = dict(IDENTITY["org"])
    flipped_org["inject_identity_card"] = False
    flipped["org"] = flipped_org
    cfg_path = tmp_path / "org-identity.yaml"
    cfg_path.write_text(yaml.safe_dump(flipped, allow_unicode=True), encoding="utf-8")

    monkeypatch.setattr(org_identity, "ORG_IDENTITY_CONFIG", cfg_path)
    org_identity.clear_cache()

    assert org_identity.inject_identity_card_enabled() is False
    assert org_identity.format_identity_card("cto") == ""
    disabled_text = ph_pointer.text({"ORG_PASEO_CLEVEL": "abc12345", "CXO_SESSION_ID": "abc12345", "CXO_ROLE": "cto"})
    assert "[Role Identity v2]" not in disabled_text


def test_deadline_check_prints_only_for_standalone_tmux_cxo(monkeypatch, capsys) -> None:
    mod = _load_script("session_deadline_v2", "scripts/session-deadline-check.py")
    monkeypatch.setattr(mod, "print_deadlines", lambda: None)
    monkeypatch.setattr(mod, "kit_line", lambda _b: None)

    monkeypatch.setenv("CXO_ROLE", "cto")
    monkeypatch.setenv("CXO_SESSION_ID", "11223344")
    monkeypatch.delenv("ORG_PASEO", raising=False)
    monkeypatch.delenv("ORG_PASEO_CLEVEL", raising=False)
    mod.main()
    out_tmux = capsys.readouterr().out
    assert "[Role Identity v2] key=cto" in out_tmux

    # Suppressed inside Paseo so SessionStart never double-prints.
    monkeypatch.setenv("ORG_PASEO_CLEVEL", "11223344")
    mod.main()
    assert capsys.readouterr().out == ""

    monkeypatch.delenv("ORG_PASEO_CLEVEL", raising=False)
    monkeypatch.setenv("ORG_PASEO", "1")
    mod.main()
    assert capsys.readouterr().out == ""
