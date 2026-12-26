"""Offline tests for BL TikTok DM escalation case export (`lib.care.case_file`).

Fake data only. Zero network calls, zero live browser connections.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from lib.care import case_file
from tools.bl_dm.browser import DmMessage
from tools.bl_dm.cli import export_dm_case_file, format_coo_escalation_alert


def test_export_dm_case_file_writes_folder_media_and_alert_path(tmp_path: Path) -> None:
    shot = tmp_path / "fake_shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\nfake-image-bytes")
    case_root = tmp_path / "cases"
    messages = [
        DmMessage(direction="in", text="fake inbound question", kind="text"),
        DmMessage(direction="out", text="fake admin reply", kind="text"),
        DmMessage(direction="in", text="", kind="image"),
    ]
    out_path = export_dm_case_file(
        user_handle="fake_user_handle",
        display_name="Fake Display",
        round_id="20261225T040000Z",
        reason="untaught_question",
        messages=messages,
        screenshot_path=str(shot),
        case_root=case_root,
    )
    assert out_path
    case_json = Path(out_path)
    assert case_json.is_file()
    data = json.loads(case_json.read_text(encoding="utf-8"))
    assert data["account"] == "bl-dm"
    assert data["customer_id"] == "tiktok:fake_user_handle"
    assert len(data["media"]) == 1
    assert (case_json.parent / data["media"][0]).is_file()
    assert len(data["messages"]) == 3

    alert = format_coo_escalation_alert(
        user_handle="fake_user_handle",
        display_name="Fake Display",
        conv_id="conv-fake",
        folder="inbox",
        latest_message="fake inbound question",
        stage="escalate_coo_unknown_question",
        reason="untaught_question",
        facts={},
        messages=messages,
        screenshot_path=str(shot),
        case_file_path=out_path,
    )
    assert f"- Case File: {out_path}" in alert


def test_export_dm_case_file_failure_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _boom(*_a, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr(case_file, "write", _boom)
    res = export_dm_case_file(
        user_handle="fake_user_handle",
        display_name="Fake Display",
        round_id="20261225T040000Z",
        reason="untaught_question",
        messages=[DmMessage(direction="in", text="fake", kind="text")],
        screenshot_path="",
        case_root=tmp_path / "cases",
    )
    assert res == ""
    assert "case file not written: OSError" in capsys.readouterr().err
