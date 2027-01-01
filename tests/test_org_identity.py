"""Unit, parity, fallback, and drift tests for config/org-identity.yaml (#197 Wave 1)."""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import config  # noqa: E402
from lib import org_identity  # noqa: E402
from lib import session_names  # noqa: E402

POLICY = yaml.safe_load((ROOT / "policies" / "agents.yaml").read_text(encoding="utf-8"))
IDENTITY = yaml.safe_load((ROOT / "config" / "org-identity.yaml").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _clean_identity_cache():
    org_identity.clear_cache()
    yield
    org_identity.clear_cache()


def test_identity_matches_policies_agents_yaml_exactly() -> None:
    """CTO decision #6: fail if policies/agents.yaml disagrees while both exist."""
    policy_roles = POLICY["roles"]
    id_roles = IDENTITY["roles"]
    for role_name, entry in policy_roles.items():
        pol_persona = str(entry.get("persona") or "")
        pol_emoji = str(entry.get("persona_emoji") or "")
        if pol_persona or pol_emoji or role_name in id_roles:
            assert role_name in id_roles, f"config/org-identity.yaml missing role {role_name!r}"
            assert str(id_roles[role_name].get("persona") or "") == pol_persona, role_name
            assert str(id_roles[role_name].get("emoji") or "") == pol_emoji, role_name
            assert org_identity.raw_persona_for(role_name) == pol_persona, role_name
            assert org_identity.raw_persona_emoji_for(role_name) == pol_emoji, role_name


def test_wave1_runtime_output_unchanged_char_for_char() -> None:
    """Waves 1-4 keep today's values verbatim."""
    assert org_identity.use_personas() is True
    assert org_identity.org_name() == "MoonieX"
    assert org_identity.org_short_name() == "MoonieX"
    assert org_identity.console_name() == "MoonieX Console"
    assert org_identity.email_from_prefix() == "MoonieX"
    assert org_identity.email_from_name("CTO") == "MoonieX CTO"
    assert org_identity.relay_prefix() == "[CEO via SomPong]"
    assert org_identity.accepted_relay_prefixes() == ("[CEO via SomPong]",)
    assert org_identity.wake_label() == "SomPong"

    for role_name, entry in POLICY["roles"].items():
        expected_persona = str(entry.get("persona") or "")
        expected_emoji = str(entry.get("persona_emoji") or "")
        assert config.persona_for(role_name) == expected_persona, role_name
        assert config.persona_emoji_for(role_name) == expected_emoji, role_name

    assert config.persona_for("no_such_role") == ""
    assert config.persona_emoji_for("no_such_role") == ""
    assert session_names.clevel_name("cto", config.persona_for("cto"), "contabo") == "🌐 CTO (👨‍💻: Kavin)"
    assert session_names.clevel_name("coo", config.persona_for("coo"), "contabo") == "🌐 COS (👨🏽‍💼: SomPong)"
    assert session_names.clevel_name("cmo", config.persona_for("cmo"), "mac") == "💻 CMO (👩🏻‍🎨: Ging)"
    assert session_names.clevel_name("cfo", config.persona_for("cfo")) == "CFO (🧮: Luca)"
    assert session_names.clevel_name("cgo", config.persona_for("cgo")) == "CGO (👴: Hoo Lee Sheet)"
    assert session_names.clevel_name("cawo", config.persona_for("cawo")) == "CAWO (CAWO)"


def test_org_identity_is_authoritative_over_agents_yaml(monkeypatch, tmp_path) -> None:
    """Editing config/org-identity.yaml alone controls config.persona_for / persona_emoji_for."""
    cfg = tmp_path / "org-identity.yaml"
    cfg.write_text(
        yaml.safe_dump({
            "schema_version": 1,
            "org": {
                "display_name": "Acme",
                "short_name": "Acme",
                "console_name": "Console",
                "email_from_prefix": "",
                "relay_prefix": "[CEO via COS]",
                "legacy_relay_prefixes": ["[CEO via SomPong]"],
                "wake_label": "COS",
                "use_personas": False,
            },
            "roles": {
                "cto": {"ui_label": "CTO", "persona": "Kavin", "emoji": "X"},
                "coo": {"ui_label": "COS", "persona": "SomPong", "emoji": "Y"},
                "cmo": {"ui_label": "CMO", "persona": "Ging", "emoji": "Z"},
                "cfo": {"ui_label": "CFO", "persona": "Luca", "emoji": "W"},
                "cgo": {"ui_label": "CGO", "persona": "Hoo Lee Sheet", "emoji": "V"},
                "cawo": {"ui_label": "CAWO", "persona": "CAWO", "emoji": ""},
                "care": {"ui_label": "Customer Care", "persona": "น้องมูน", "emoji": "", "customer_facing": True},
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(org_identity, "ORG_IDENTITY_CONFIG", cfg)
    org_identity.clear_cache()

    assert org_identity.org_name() == "Acme"
    assert org_identity.console_name() == "Console"
    assert org_identity.email_from_name("Run") == "Run"
    assert org_identity.relay_prefix() == "[CEO via COS]"
    assert org_identity.accepted_relay_prefixes() == ("[CEO via COS]", "[CEO via SomPong]")
    assert org_identity.wake_label() == "COS"

    for r in ("cto", "coo", "cmo", "cfo", "cgo", "cawo"):
        assert config.persona_for(r) == "", r
        assert config.persona_emoji_for(r) == "", r
        assert org_identity.role_display(r) == org_identity.role_ui_label(r), r

    assert org_identity.role_display("coo") == "COS"
    assert org_identity.raw_persona_for("cto") == "Kavin"
    # Customer-facing persona stays visible even when use_personas is false.
    assert config.persona_for("care") == "น้องมูน"
    assert session_names.clevel_name("cto", config.persona_for("cto"), "contabo") == "🌐 CTO"
    assert session_names.clevel_name("coo", config.persona_for("coo"), "contabo") == "🌐 COS"


def test_role_display_avoids_duplicate_label() -> None:
    assert org_identity.role_display("cawo") == "CAWO"
    assert org_identity.role_display("cto") == "Kavin (CTO)"
    assert org_identity.role_display("coo") == "SomPong (COS)"
    assert org_identity.role_display("project_head") == "PH"


def test_fallback_without_config_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(org_identity, "ORG_IDENTITY_CONFIG", tmp_path / "missing.yaml")
    org_identity.clear_cache()

    assert org_identity.use_personas() is False
    assert org_identity.org_name() == "Org"
    assert org_identity.console_name() == "Console"
    assert org_identity.email_from_name("Run") == "Run"
    assert org_identity.relay_prefix() == "[CEO via COS]"
    assert org_identity.accepted_relay_prefixes() == ("[CEO via COS]",)
    assert org_identity.wake_label() == "COS"
    assert org_identity.role_ui_label("coo") == "COS"
    assert org_identity.role_ui_label("cto") == "CTO"
    assert org_identity.persona_for("cto") == ""
    assert org_identity.persona_emoji_for("cto") == ""
    # config.py falls back to policies/agents.yaml only when org-identity.yaml is absent.
    assert config.persona_for("cto") == POLICY["roles"]["cto"]["persona"]


def test_fallback_without_pyyaml(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "yaml", None)
    org_identity.clear_cache()

    assert org_identity.org_name() == "Org"
    assert org_identity.console_name() == "Console"
    assert org_identity.relay_prefix() == "[CEO via COS]"
    assert org_identity.persona_for("cto") == ""


def test_wave1_python_modules_have_no_hardcoded_org_or_personas() -> None:
    forbidden = tuple(
        v for v in (
            org_identity.org_name(),
            *(org_identity.raw_persona_for(r) for r in ("cto", "cmo", "coo", "cfo", "cgo")),
        )
        if v
    )
    for rel in ("lib/org_identity.py", "lib/config.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
        docstrings: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                    if isinstance(node.body[0].value.value, str):
                        docstrings.add(id(node.body[0].value))
        hits = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                for term in forbidden:
                    if term in node.value:
                        hits.append(f"{rel}:{node.lineno}: {term!r}")
        assert not hits, f"hardcoded identity strings found:\n  " + "\n  ".join(hits)
