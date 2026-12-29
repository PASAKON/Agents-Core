"""Tests for O-20261225-1457-c13f: Helium-first model ordering."""
from __future__ import annotations

from pathlib import Path

import yaml

from runners import agy_local
from tools import ph_brain

ROOT = Path(__file__).resolve().parent.parent


def test_plans_yaml_helium_first_order():
    data = yaml.safe_load((ROOT / "config" / "plans.yaml").read_text(encoding="utf-8"))
    roles = data["roles"]
    for cls in ("dev_general", "dev_shell", "doc_text", "tests_edit", "analysis", "content_text", "prompt_shell"):
        assert roles[cls][0] == "agy:gemini-helium-medium", cls
        assert data["large_first"][cls] == "agy:gemini-helium-high", cls
    # CEO 2026-12-29 (Q-20261229-1045-8637): Carbon High leads hard work and research.
    assert roles["complex"][:2] == ["agy:gemini-4-carbon-high", "agy:gemini-helium-xhigh"]
    assert data["small_first"]["dev_general"] == "agy:gemini-helium-medium"
    assert roles["research"][:2] == ["agy:gemini-4-carbon-high", "agy:claude-sonnet-5-5-high"]
    # Unchanged classes
    assert roles["browser_agy"][0] == "agy:gemini-4-hydrogen-medium"
    assert roles["c_level"] == ["claude:opus:xhigh"]


def test_ph_brain_and_agy_local_defaults():
    assert ph_brain.MODEL_CHAIN == (
        ("gemini-helium-medium", "agy-gemini"),
        ("claude-sonnet-5-5-high", "agy-claude"),
    )
    assert ph_brain.WORKER_AGY_MODEL == "gemini-helium-medium"
    assert agy_local.FALLBACK_AGY_MODEL == "gemini-helium-high"
