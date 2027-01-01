"""Targeted verification tests for #197 Wave 2 (bot, room, and launcher identity wiring)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import discord_voice_guard  # noqa: E402
from lib import org_identity  # noqa: E402
from lib import roles  # noqa: E402
from tools import live_sessions  # noqa: E402
from tools import paseo_cos  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_identity_cache():
    org_identity.clear_cache()
    yield
    org_identity.clear_cache()


def _write_flipped(tmp_path: Path) -> Path:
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
            },
        }),
        encoding="utf-8",
    )
    return cfg


def _load_script(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_discord_bot_display_names_match_app_names() -> None:
    """CTO decision #7: Discord apps are named COS and CTO."""
    assert discord_voice_guard.BOT_PROFILES["cos"].display_name == "COS"
    assert discord_voice_guard.BOT_PROFILES["cto"].display_name == "CTO"
    js = (ROOT / "tools" / "discord_voice" / "floor_lock.mjs").read_text(encoding="utf-8")
    assert "displayName: 'COS'" in js
    assert "displayName: 'CTO'" in js
    assert "SomPong (COS)" not in js
    assert "Kavin (CTO)" not in js
    assert org_identity.org_name() in discord_voice_guard.VOICE_SYSTEM_PROMPT


def test_wave2_outputs_match_today_then_flip(monkeypatch, tmp_path) -> None:
    assert "SomPong (COS)" in (roles.singleton_refusal("coo") or "")
    assert live_sessions.address_for("coo", "CONTABO COO #a7eb4963") == "SomPong"
    assert paseo_cos._cos_who() == "SomPong, the COS"
    assert "work of SomPong, the COS (#12345678)" in paseo_cos.LEARN.format(
        cos_who=paseo_cos._cos_who(), sid="12345678", root=ROOT, dir=tmp_path
    )
    assert "You are now SomPong, the COS #12345678" in paseo_cos.LIVE.format(
        cos_who=paseo_cos._cos_who(), sid="12345678", root=ROOT
    )

    cfg = _write_flipped(tmp_path)
    monkeypatch.setattr(org_identity, "ORG_IDENTITY_CONFIG", cfg)
    org_identity.clear_cache()

    assert (roles.singleton_refusal("coo") or "").startswith("COS is ONE always-on session")
    assert live_sessions.address_for("coo", "CONTABO COO #a7eb4963") == "COS"
    assert paseo_cos._cos_who() == "the COS"
    assert "COS, the COS" not in paseo_cos.LEARN.format(
        cos_who=paseo_cos._cos_who(), sid="12345678", root=ROOT, dir=tmp_path
    )


def test_cos_paseo_wrappers_use_identity_helper() -> None:
    codex = _load_script("cos_codex_w2", "scripts/paseo/cos-codex.py")
    agy = _load_script("cos_agy_w2", "scripts/paseo/cos-agy.py")
    assert codex._cos_name() == "SomPong"
    assert agy._cos_name() == "SomPong"
    assert "{cos_name}" in codex.MORE_CODEX_UNIFIED
    assert "{cos_name}" in agy.MORE_UNIFIED
    assert "SomPong Family Gate" in codex.MORE_CODEX_UNIFIED.format(tools="t", cos_name=codex._cos_name())
    assert "SomPong Family Gate" in agy.MORE_UNIFIED.format(tools="t", cos_name=agy._cos_name())
