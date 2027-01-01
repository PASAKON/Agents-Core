"""Code-gate tests for public caption internal-tag leak protection (Q-20261226-0206-ca69)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import ask_run, bl_flow_manager, script_preflight  # noqa: E402

CONFIG_PATH = ROOT / "config" / "creative" / "script-preflight.yaml"
CHECK_POST_TEXT = ROOT / "scripts" / "check-post-text.sh"

LEAKED_SAMPLES = [
    "ทำไมโบรกนี้ถอนยาก (Arm A + BL Grid Cover)",
    "เช็กใบอนุญาตให้ขาด (V2 แก้ Hook 4 จังหวะก่อนเทรด)",
    "จุดตายที่สายเทรดมองข้าม (V4 คัตสลับกราฟจริง)",
    "จุดตายที่สายเทรดมองข้าม (V4คัตสลับ)",
    "สรุปเคสจริง [V2 เทสฮุก]",
    "บทวิเคราะห์ (Rev 2 เปิดตัว)",
    "บทวิเคราะห์ (Rev.2)",
    "ร่างโพสต์ (Draft)",
    "ไฟล์สุดท้าย (Final เช็กแล้ว)",
    "รอตรวจ (Review)",
    "[INTERNAL] ทดสอบโพสต์",
    "อ้างอิง EXP-104",
    "ทดสอบ K-20261229-004",
]

CLEAN_SAMPLES = [
    "เทรดทองคำบน MT4 และ MT5 ต่างกันยังไง",
    "ดัชนี VIX พุ่ง 50% สัญญาณความเสี่ยงตลาด RR 1:2",
    "เช็กใบอนุญาตโบรก 3 ขั้นตอนก่อนโอนเงิน",
    "armageddon หรือ farm apple ไม่ใช่ป้ายทดลอง",
    "บันทึกความรู้การเทรด #BlackLiquidity #เทรดทอง #Forex #รีเบต",
]


def test_stdlib_parser_exact_parity_with_pyyaml() -> None:
    yaml_text = CONFIG_PATH.read_text(encoding="utf-8")
    loaded = yaml.safe_load(yaml_text)
    expected = [str(p) for p in loaded["caption_banned_internal_patterns"]]
    got = ask_run.load_caption_banned_internal_patterns(CONFIG_PATH)
    assert got == expected
    assert len(got) == 6

    # Also test YAML single-quote escaping, double-quote escapes, and inline comments.
    sample = (
        "top: 1\n"
        "test_list:\n"
        "  # comment line\n"
        "  - 'it''s\\s+\\d+'\n"
        '  - "foo\\\\bar" # trailing comment\n'
        "  - 'hash # inside quotes'\n"
        "next_key: 2\n"
        "  - 'must_not_read'\n"
    )
    assert ask_run.parse_yaml_string_list_section(sample, "test_list") == [
        r"it's\s+\d+",
        r"foo\bar",
        "hash # inside quotes",
    ]


@pytest.mark.parametrize("text", LEAKED_SAMPLES)
def test_leaked_internal_tags_caught_by_both_engines(text: str) -> None:
    ask_hits = ask_run.find_caption_internal_tag_leaks(text, config_path=CONFIG_PATH)
    sp_hits = script_preflight.validate_caption_internal_tags(text, config_path=CONFIG_PATH)
    assert ask_hits, f"ask_run missed leak: {text!r}"
    assert sp_hits, f"script_preflight missed leak: {text!r}"


@pytest.mark.parametrize("text", CLEAN_SAMPLES)
def test_clean_trading_captions_pass_both_engines(text: str) -> None:
    assert ask_run.find_caption_internal_tag_leaks(text, config_path=CONFIG_PATH) == []
    assert script_preflight.validate_caption_internal_tags(text, config_path=CONFIG_PATH) == []


def test_check_post_text_blocks_social_and_allows_formal() -> None:
    leaked = "สรุปเคสจริง (V4คัตสลับ)\n"
    r_social = subprocess.run(
        ["bash", str(CHECK_POST_TEXT), "--mode", "social", "-"],
        input=leaked,
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert r_social.returncode == 1
    assert "internal_tag_leak" in r_social.stdout

    r_formal = subprocess.run(
        ["bash", str(CHECK_POST_TEXT), "--mode", "formal", "-"],
        input="สัญญาฉบับแก้ไข (V2) มีผลปี 2026–2027\n",
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert r_formal.returncode == 0, r_formal.stdout + r_formal.stderr

    r_clean = subprocess.run(
        ["bash", str(CHECK_POST_TEXT), "--mode", "social", "-"],
        input="เทรด MT5 ดู VIX สัดส่วน 1:2 กำไร 50%\n",
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert r_clean.returncode == 0, r_clean.stdout + r_clean.stderr


def test_ask_run_copy_post_and_post_templates_block_internal_tags() -> None:
    base_copy = {
        "title": "EP90",
        "channel": "BLACK LIQUIDITY",
        "episode": "EP90",
        "timing_post": "ลง 17:00 น.",
        "caption_text": "เทรด MT5 ดู VIX 1:2 #BlackLiquidity",
    }
    assert ask_run.validate_card_template("copy_post", base_copy)[0] == "copy_post"

    with pytest.raises(ask_run.Refused, match="internal_tag_leak: caption_text"):
        ask_run.validate_card_template(
            "copy_post",
            {**base_copy, "caption_text": "ทำไมถอนยาก (Arm A + BL Grid Cover)"},
        )

    with pytest.raises(ask_run.Refused, match="internal_tag_leak: pinned_comment_text"):
        ask_run.validate_card_template(
            "copy_post",
            {**base_copy, "pinned_comment_text": "คอมเมนต์ปักหมุด (V4คัตสลับ)"},
        )

    base_post = {
        "title": "เทรด MT5 50%",
        "channel": "BLACK LIQUIDITY",
        "when": "17:00",
        "hashtags": "#BlackLiquidity #Forex #ทองคำ #เทรด",
    }
    assert ask_run.validate_card_template("post", base_post)[0] == "post"

    with pytest.raises(ask_run.Refused, match="internal_tag_leak: title"):
        ask_run.validate_card_template(
            "post",
            {**base_post, "title": "จุดตาย (V2 แก้ Hook 4 จังหวะ)"},
        )


def test_bl_flow_manager_enqueue_http_refuses_internal_tags_400(monkeypatch: pytest.MonkeyPatch) -> None:
    called_db = []
    monkeypatch.setattr(bl_flow_manager, "get_db", lambda: (called_db.append(1), None)[1])

    base_spec = {
        "account": "black_liquidity",
        "ep": "99",
        "date_label": "01 JAN 2027",
        "short_date": "1 ม.ค.",
        "title": "เทรด MT5 ปลอดภัย",
        "video_file": "/tmp/v.mp4",
        "cover_file": "/tmp/c.jpg",
        "description": "เทรด MT5 ดู VIX สัดส่วน 1:2\n#BlackLiquidity #Forex #ทองคำ #เทรด",
        "tiktok_caption": "เทรด MT5 ดู VIX สัดส่วน 1:2",
    }

    for field, bad_val in (
        ("title", "เทรดทอง (Arm A + BL Grid Cover)"),
        ("description", "จุดตาย (V4คัตสลับ)\n#BlackLiquidity #Forex #ทองคำ #เทรด"),
        ("tiktok_caption", "อ้างอิง K-20261229-004"),
    ):
        payload = json.dumps({**base_spec, field: bad_val}, ensure_ascii=False).encode("utf-8")
        handler = object.__new__(bl_flow_manager.PosterAPIHandler)
        handler.path = "/api/v1/poster/enqueue"
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile = io.BytesIO(payload)
        sent: list[tuple[int, dict]] = []
        handler._send = lambda code, obj: sent.append((code, obj))  # type: ignore[method-assign]
        handler.do_POST()
        assert len(sent) == 1
        code, body = sent[0]
        assert code == 400
        assert body["ok"] is False
        assert f"internal_tag_leak: {field}" in body["error"]
    assert called_db == []
