"""Tests for Run card templates in tools/ask_run.py, lib/org_tools_registry.py, and config/org-pipes.yaml."""
from __future__ import annotations

from pathlib import Path
import pytest
import yaml

from tools import ask_run

ROOT = Path(__file__).resolve().parent.parent

VALID_FIELDS = {
    "spend": {"title": "Run job", "use": "$0.17", "cap": "$0.20", "left_after": "$8.31"},
    "reply": {"customer_msg": "hi", "reply_text": "hello", "recipient": "User A", "count": 1},
    "post": {"title": "Clip", "channel": "TikTok", "when": "18:00", "hashtags": "5"},
    "review": {"title": "Round 7", "duration": "1:12", "checks": [{"ok": True, "text": "0:11"}]},
    "pick": {"options": ["A", "B", "C"], "recommended": "B"},
    "ask": {"title": "Allow?", "options": ["Yes", "No"]},
    "deploy": {"title": "Console", "before": "5c4d5f4", "after": "7c05600", "checks": [{"ok": True, "text": "tests ok"}]},
    "update": {"title": "Pull Mac", "host": "Mac", "duration": "20 s"},
    "delete": {"title": "EP70-72", "size": "4.2 GB", "checks": [{"ok": True, "text": "backup ok"}]},
    "payout": {"amount": "1,250.00", "unit": "THB", "recipient": "User A", "account": "xxx-1234"},
    "partner": {"title": "Group BL", "before": "manual", "after": "auto"},
    "grant": {"title": "Edit room", "can_do": ["render"], "must_ask": ["delete"]},
    "login": {"title": "LINE OA", "account": "BL", "method": "QR"},
    "readonly": {"title": "Disk read", "duration": "20 s"},
    "copy_post": {
        "title": "EP.14 Fake Broker Bust",
        "channel": "Black Liquidity",
        "episode": "EP.14",
        "timing_post": "ลง 16:00 น.",
        "caption_text": "Headline\n#blackliquidity #forex #scam #news",
    },
    "client_copy": {
        "title": "XM Intro",
        "client_name": "XM",
        "episode": "EP.01",
        "video_drive_url": "https://drive.google.com/file/d/v1/view",
        "cover_drive_url": "https://drive.google.com/file/d/c1/view",
        "copy_text": "EP.01 - XM Intro\nVideo: https://drive.google.com/file/d/v1/view\nCover: https://drive.google.com/file/d/c1/view",
    },
    "custom": {"title": "Other", "pieces": [{"kind": "checks", "items": [{"ok": True, "text": "ok"}]}], "reason": "one-off"},
}


def test_all_15_templates_validate() -> None:
    assert len(ask_run.CARD_TEMPLATES) == 17
    assert "custom" in ask_run.CARD_TEMPLATES
    for name, fields in VALID_FIELDS.items():
        if name == "payout":
            continue  # a transfer goes through `ask_run.py payout` (tests/test_ask_run_payout.py)
        got_name, got_fields = ask_run.validate_card_template(name, fields)
        assert got_name == name
        assert got_fields == fields


def test_omitted_template_returns_none() -> None:
    assert ask_run.validate_card_template(None, None) == (None, None)
    assert ask_run.validate_card_template("", None) == (None, None)
    with pytest.raises(ask_run.Refused, match="template_required"):
        ask_run.validate_card_template(None, {"title": "x"})


def test_missing_and_unknown_fields_named() -> None:
    with pytest.raises(ask_run.Refused, match="missing_template_field: duration"):
        ask_run.validate_card_template("update", {"title": "Pull Mac", "host": "Mac"})
    with pytest.raises(ask_run.Refused, match="unknown_template_field: extra"):
        ask_run.validate_card_template("readonly", {"title": "Read", "duration": "5 s", "extra": "x"})
    with pytest.raises(ask_run.Refused, match="invalid_custom_pieces"):
        ask_run.validate_card_template("custom", {
            "title": "T", "reason": "r",
            "pieces": [{"kind": "chat"}, {"kind": "media"}, {"kind": "table"}],
        })
    with pytest.raises(ask_run.Refused, match="invalid_custom_piece_kind"):
        ask_run.validate_card_template("custom", {
            "title": "T", "reason": "r", "pieces": [{"kind": "bad"}],
        })


def test_org_pipes_has_card_per_pipe() -> None:
    data = yaml.safe_load((ROOT / "config" / "org-pipes.yaml").read_text(encoding="utf-8"))
    pipes = data["pipes"]
    assert len(pipes) >= 1
    for p in pipes:
        assert p.get("card") in ask_run.CARD_TEMPLATES, f"pipe {p.get('id')} missing valid card:"
