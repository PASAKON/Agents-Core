"""Regression tests for MoonieX Poster Run Card revision handling and AGY ghost-session routing."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tools import agy_card_run, mooniex_poster, send_to_agy


def test_parse_poster_card_outcome_handles_zero_based_choices_and_text_only_comments():
    # Option 1 ("ยืนยัน", choice=0) -> NOT a revision
    is_rev, note = mooniex_poster.parse_poster_card_outcome(
        {"status": "answered", "answer": {"choice": 0, "label": "ยืนยัน", "text": None}},
        True,
    )
    assert is_rev is False
    assert note == ""

    # Option 2 ("แก้ไข / ทำใหม่", choice=1) -> IS a revision
    is_rev2, note2 = mooniex_poster.parse_poster_card_outcome(
        {"status": "answered", "answer": {"choice": 1, "label": "แก้ไข / ทำใหม่", "text": "แก้ปกเป็นรูปบุคคล"}},
        True,
    )
    assert is_rev2 is True
    assert note2 == "แก้ปกเป็นรูปบุคคล"

    # Text-only CEO comment without clicking an option button (`choice: None`, like Q-20261202-0847-d23f & Q-20261202-0850-bec0) -> IS a revision!
    is_rev3, note3 = mooniex_poster.parse_poster_card_outcome(
        {
            "status": "answered",
            "answer": {
                "choice": None,
                "label": None,
                "text": "ฉันคิดว่าปกที่ hook ได้ดี คือ ปกรูปวอเรน บัฟเฟดจริง",
            },
        },
        True,
    )
    assert is_rev3 is True
    assert "วอเรน บัฟเฟด" in note3

    # Cancelled card -> NOT a revision
    is_rev4, _ = mooniex_poster.parse_poster_card_outcome({"status": "cancelled", "answer": None}, True)
    assert is_rev4 is False


def test_agy_card_run_record_to_letter_does_not_mislabel_null_choice_as_option_1(tmp_path: Path):
    rec = {
        "id": "Q-20261202-0847-d23f",
        "status": "answered",
        "question": "ตรวจคลิป EP.35",
        "answer": {"choice": None, "label": None, "text": "เปลี่ยนปกใหม่"},
    }
    letter = agy_card_run.record_to_letter("Q-20261202-0847-d23f", rec, "project_head-bl", inbox_root=tmp_path)
    assert letter is not None
    payload = json.loads(letter.read_text(encoding="utf-8"))
    assert "option 1" not in payload["body"]
    assert "comment only" in payload["body"]
    assert "เปลี่ยนปกใหม่" in payload["body"]


def test_send_to_agy_resolve_target_skips_parked_and_ghost_local_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    sdir = tmp_path / "agy-sessions"
    sdir.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir(parents=True)

    mac_bl_uuid = "1ec08f78-528c-484f-be60-038384d3be35"

    # 1. Parked record must be skipped even when sessions_dir is passed
    (sdir / "cto-fresh.json").write_text(
        json.dumps({"box": "cto-fresh", "host": "contabo", "conversation_id": mac_bl_uuid, "parked": True}),
        encoding="utf-8",
    )
    # 2. Ghost record on contabo (no brain dir under `home`) when `AGY_SESSIONS_DIR` is used in production (`sessions_dir=None`)
    (sdir / "cto-agy-1ec08f78.json").write_text(
        json.dumps({"box": "cto-agy-1ec08f78", "host": "contabo", "conversation_id": mac_bl_uuid, "parked": False}),
        encoding="utf-8",
    )
    monkeypatch.setattr(agy_card_run, "AGY_SESSIONS_DIR", sdir)

    def fake_scan_host(h: str, **kwargs: Any) -> dict[str, Any]:
        if h == "mac":
            return {
                "host": "mac",
                "conversations": [
                    {
                        "box": "project_head-bl-autoqueue",
                        "host": "mac",
                        "conversation_id": mac_bl_uuid,
                        "uuid": mac_bl_uuid,
                        "surface": "App",
                        "app_vs_cli": "App",
                    }
                ],
            }
        return {"host": h, "conversations": []}

    monkeypatch.setattr(send_to_agy, "scan_host", fake_scan_host)

    resolved = send_to_agy.resolve_target(
        mac_bl_uuid,
        home_dir=home,
        brains_dir=tmp_path / "brains",
        env={"ORG_HOST": "contabo"},
    )
    assert resolved["host"] == "mac"
    assert resolved["box"] == "project_head-bl-autoqueue"
    assert resolved["surface"] == "App"
