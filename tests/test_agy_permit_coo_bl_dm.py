"""Tests for #215 CAPA Item 1: scoped coo bl_dm card-reply permission in tools/agy_permit.py."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools import agy_permit  # noqa: E402

ROOT = str(agy_permit.ROOT)


@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --help",
        "bash scripts/hub/org-python.sh -m tools.bl_dm --help",
        'bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --channel black_liquidity --conv-id 77001 --case-id 215 --bubble "รับทราบครับ" --raise-card --why "ตอบเคสที่อนุมัติแล้ว"',
    ],
)
def test_coo_allowed_bl_dm_card_reply(cmd: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agy_permit, "_cos_unified_on", lambda *_a, **_k: False)
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, ROOT, role="coo") is None


@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh -m tools.bl_dm send-reply --channel black_liquidity --conv-id 77001 --bubble hi",
        "bash scripts/hub/org-python.sh -m tools.bl_dm send-reply --live --from-run-card --channel black_liquidity --conv-id 77001 --bubble hi",
        "bash scripts/hub/org-python.sh -m tools.bl_dm probe",
        "bash scripts/hub/org-python.sh -m tools.bl_dm defense --inbox",
        'bash scripts/hub/org-python.sh -m tools.bl_dm defense-test "hi"',
        "bash scripts/hub/org-python.sh -m tools.bl_dm offense",
        "bash scripts/hub/org-python.sh -m tools.bl_dm followup",
        "bash scripts/hub/org-python.sh -m tools.bl_dm video-backfill",
        "bash scripts/hub/org-python.sh -m tools.bl_dm report",
        "bash scripts/hub/org-python.sh -m tools.bl_dm backfill-broker",
        "bash scripts/hub/org-python.sh -m tools.bl_dm export-cases",
        "bash scripts/hub/org-python.sh tools/bl_dm/cli.py card-reply --help",
        "bash scripts/hub/org-python.sh tools/bl_dm/__main__.py card-reply --help",
    ],
)
def test_coo_refused_non_card_reply_subcommands_and_script_paths(
    cmd: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agy_permit, "_cos_unified_on", lambda *_a, **_k: False)
    why = agy_permit.refusal("run_command", {"CommandLine": cmd}, ROOT, role="coo")
    assert isinstance(why, str) and why != ""


@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --state-dir /tmp/x --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --state=/tmp/x --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --config /tmp/c.yaml --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --cdp-url http://127.0.0.1:9282 --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --lock-owner x --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --owner x --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --ow x --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --own x --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --lock-wait 10 --conv-id 1 --bubble ok",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --conv-id 1 --bubble /opt/MoonieXHQ/Projects/MoonieX/SomPong/state",
        "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --conv-id 1 --after=/opt/MoonieXHQ/Projects/MoonieX/SomPong/state --bubble ok",
    ],
)
def test_coo_refused_override_flags_and_paths(cmd: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agy_permit, "_cos_unified_on", lambda *_a, **_k: False)
    why = agy_permit.refusal("run_command", {"CommandLine": cmd}, ROOT, role="coo")
    assert isinstance(why, str) and why != ""


@pytest.mark.parametrize(
    "role",
    ["cto", "cawo", "cmo", "cfo", "cgo", "project_head", "project_manager"],
)
def test_non_coo_roles_refused_bl_dm_card_reply(role: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agy_permit, "_cos_unified_on", lambda *_a, **_k: False)
    cmd = "bash scripts/hub/org-python.sh -m tools.bl_dm card-reply --help"
    why = agy_permit.refusal("run_command", {"CommandLine": cmd}, ROOT, role=role)
    assert isinstance(why, str) and why != ""
