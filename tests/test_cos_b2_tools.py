"""Compatibility tests for COS rename Set 2 (tools, O-20261227-0235-6bba)."""
from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def test_tool_shims_identity_and_mock_patch():
    import tools.coo_field_notes as old_fn
    import tools.cos_field_notes as new_fn
    import tools.paseo_coo as old_pc
    import tools.paseo_cos as new_pc

    assert old_pc is new_pc
    assert old_fn is new_fn
    assert old_pc.old_coo is new_pc.old_cos
    assert old_pc.COO_DIR == new_pc.COS_DIR

    sentinel = object()
    with mock.patch("tools.paseo_coo.load", sentinel):
        assert new_pc.load is sentinel


def test_tool_shims_execute_as_main():
    r_pc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "paseo_coo.py"), "--help"],
        capture_output=True, text=True, timeout=15,
    )
    assert r_pc.returncode == 0
    assert "paseo_cos" in r_pc.stdout

    r_fn = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "coo_field_notes.py"), "--help"],
        capture_output=True, text=True, timeout=15,
    )
    assert r_fn.returncode == 0
    assert "list" in r_fn.stdout


def test_tool_function_and_constant_aliases():
    from tools import (
        bl_comment_reply,
        care_outbox,
        escalation_watch,
        lunar_gateway_api,
        lunar_goal_watchdog,
        lunar_watch,
        pm_watch,
        sompong_agy_fallback,
        tool_value,
    )
    from tools.bl_dm import cli as bl_dm_cli
    from tools.bl_line_oa import cli as bl_line_oa_cli

    assert care_outbox.DEFAULT_COO_BOX == care_outbox.DEFAULT_COS_BOX
    assert care_outbox.notify_coo_escalation is care_outbox.notify_cos_escalation
    assert care_outbox._letter_to_coo is care_outbox._letter_to_cos
    assert care_outbox.notify_coo_alert is care_outbox.notify_cos_alert
    assert lunar_watch.tell_coo is lunar_watch.tell_cos
    assert tool_value.COO_SENDER == tool_value.COS_SENDER
    assert tool_value.send_to_coo is tool_value.send_to_cos
    assert escalation_watch.coo_box is escalation_watch.cos_box
    assert pm_watch._default_coo_state is pm_watch._default_cos_state
    assert pm_watch._find_coo_workspace is pm_watch._find_cos_workspace
    assert bl_comment_reply._deliver_coo_alert is bl_comment_reply._deliver_cos_alert
    assert bl_line_oa_cli.DEFAULT_COO_RECIPIENT == bl_line_oa_cli.DEFAULT_COS_RECIPIENT
    assert bl_line_oa_cli.format_line_oa_coo_alert is bl_line_oa_cli.format_line_oa_cos_alert
    assert lunar_gateway_api.DEFAULT_COO_AGY_BOX == lunar_gateway_api.DEFAULT_COS_AGY_BOX
    assert lunar_gateway_api._default_notify_coo is lunar_gateway_api._default_notify_cos
    assert lunar_goal_watchdog.DEFAULT_COO_AGY_BOX == lunar_goal_watchdog.DEFAULT_COS_AGY_BOX
    assert sompong_agy_fallback.DEFAULT_MAC_COO_UUID == sompong_agy_fallback.DEFAULT_MAC_COS_UUID
    assert sompong_agy_fallback.DEFAULT_MAC_COO_BOX == sompong_agy_fallback.DEFAULT_MAC_COS_BOX
    assert sompong_agy_fallback.check_primary_claude_coo is sompong_agy_fallback.check_primary_claude_cos
    assert sompong_agy_fallback.deliver_to_mac_coo is sompong_agy_fallback.deliver_to_mac_cos
    assert bl_dm_cli._COO_TITLE_RE is bl_dm_cli._COS_TITLE_RE
    assert bl_dm_cli._COO_SENDER_BOX == bl_dm_cli._COS_SENDER_BOX
    assert bl_dm_cli.resolve_coo_recipient is bl_dm_cli.resolve_cos_recipient
    assert bl_dm_cli.format_coo_escalation_alert is bl_dm_cli.format_cos_escalation_alert
    assert bl_dm_cli.deliver_coo_escalation_alert is bl_dm_cli.deliver_cos_escalation_alert
    assert bl_dm_cli._COS_TITLE_RE.search("COS (SomPong)")
    assert bl_dm_cli._COS_TITLE_RE.search("COO (SomPong)")


def test_dual_cli_flags_and_env_precedence(monkeypatch):
    from tools import care_outbox
    from tools.bl_dm import cli as bl_dm_cli
    from tools.bl_line_oa import cli as bl_line_oa_cli

    p_co = care_outbox.build_parser()
    assert p_co.parse_args(["--cos-box", "cos1", "media", "--round-id", "r", "--customer-id", "c", "--event-id", "e"]).cos_box == "cos1"
    assert p_co.parse_args(["--coo-box", "coo1", "media", "--round-id", "r", "--customer-id", "c", "--event-id", "e"]).cos_box == "coo1"

    p_oa = bl_line_oa_cli.build_parser()
    assert p_oa.parse_args(["run", "--cos-recipient", "cos_box"]).cos_recipient == "cos_box"
    assert p_oa.parse_args(["run", "--coo-recipient", "coo_box"]).cos_recipient == "coo_box"

    p_dm = bl_dm_cli.build_parser()
    assert p_dm.parse_args(["defense", "--cos-recipient", "cos_dm"]).coo_recipient == "cos_dm"
    assert p_dm.parse_args(["defense", "--coo-recipient", "coo_dm"]).coo_recipient == "coo_dm"

    # Env precedence: *_COS_* wins over *_COO_*.
    assert bl_dm_cli.resolve_cos_recipient(env={"BL_DM_COS_RECIPIENT": "cos_r", "BL_DM_COO_RECIPIENT": "coo_r"})[0] == "cos_r"
    assert bl_dm_cli.resolve_cos_recipient(env={"BL_DM_COO_RECIPIENT": "coo_r"})[0] == "coo_r"
    assert bl_dm_cli.resolve_cos_recipient(env={"LUNAR_COS_BOX": "lcos", "LUNAR_COO_BOX": "lcoo"})[0] == "lcos"
    assert bl_dm_cli.resolve_cos_recipient(env={"LUNAR_COO_BOX": "lcoo"})[0] == "lcoo"

    # Module reload checks ORG_PASEO_COS_DIR > ORG_PASEO_COO_DIR.
    import tools.paseo_cos as pc
    try:
        monkeypatch.setenv("ORG_PASEO_COS_DIR", "/tmp/cos-dir")
        monkeypatch.setenv("ORG_PASEO_COO_DIR", "/tmp/coo-dir")
        importlib.reload(pc)
        assert str(pc.COS_DIR) == "/tmp/cos-dir"
        monkeypatch.delenv("ORG_PASEO_COS_DIR", raising=False)
        importlib.reload(pc)
        assert str(pc.COS_DIR) == "/tmp/coo-dir"
    finally:
        monkeypatch.delenv("ORG_PASEO_COS_DIR", raising=False)
        monkeypatch.delenv("ORG_PASEO_COO_DIR", raising=False)
        importlib.reload(pc)
