"""Offline unit tests for GeminiWriter & HybridGobGWriter (Google AI Credit, Gob & G Voice)."""
from __future__ import annotations

import json
import random
import pytest

from tools import bl_comment_reply as m


def _cm(cid: str = "c1", author: str = "synth_viewer", text: str = "เปิด 1 ไม้ 0.10 lot ต่างกับ 5 ไม้ไหมครับ") -> m.Comment:
    return m.Comment(comment_id=cid, author=author, text=text, item_id="item_synth_1", item_desc="คลิปทดสอบ")


def _fake_gemini_transport(payload_dict: dict, *, calls: list | None = None):
    def _send(url: str, headers: dict, body: dict) -> dict:
        if calls is not None:
            calls.append((url, headers, body))
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "internal reasoning"},
                            {"text": json.dumps(payload_dict, ensure_ascii=False)},
                        ]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 40, "thoughtsTokenCount": 60},
        }
    return _send


def test_gemini_writer_uses_header_key_skips_thought_parts_and_sanitizes_gob_g_text() -> None:
    calls: list = []
    secret = "AIzaSy-SYNTH-NEVER-LEAK-IN-URL"
    raw_reply = "ต้นทุนรวมเท่ากันเลยครับ — แต่ แบ่งไม้ช่วยถัวจังหวะย่อได้ดีกว่า."
    w = m.GeminiWriter(secret, max_usd=0.10, transport=_fake_gemini_transport(
        {"analysis": "ถามเรื่องแบ่งไม้ Lot", "action": "reply", "reply": raw_reply},
        calls=calls,
    ))
    out = w.write("general", _cm(), clip_title="ความลับตลาด")
    assert out.action == "reply"
    assert out.writer == "gemini:gemini-3-flash-preview"
    assert "—" not in out.text and not out.text.endswith(".")
    assert "แต่ แบ่งไม้" in out.text
    assert m.public_text_problems(out.text, needs_inbox=False) == []
    # Secret must travel in header only, NEVER in the URL or repr
    url, headers, body = calls[0]
    assert secret not in url
    assert headers["x-goog-api-key"] == secret
    assert secret not in repr(out)
    assert body["generationConfig"]["responseMimeType"] == "application/json"


def test_hybrid_gob_g_writer_routes_clean_keywords_to_template_and_general_to_gemini() -> None:
    calls: list = []
    gw = m.GeminiWriter("AIza-SYNTH", transport=_fake_gemini_transport(
        {"analysis": "แซวขำๆ เรื่องกราฟลาก", "action": "reply", "reply": "กราฟทองช่วงข่าวลากโหดจริงครับ 555 ทับมือรอก่อนปลอดภัยกว่า"},
        calls=calls,
    ))
    hw = m.HybridGobGWriter(m.TemplateWriter(random.Random(7)), gw)

    kw_out = hw.write("keyword", _cm(text="คืนสเปรด"), intent="rebate")
    assert kw_out.writer == "template"
    assert "inbox" in kw_out.text.lower()
    assert len(calls) == 0  # zero Gemini calls spent on clean keyword

    gen_out = hw.write("general", _cm(text="กราฟทองเมื่อคืนลากไส้แตกเลย 555"))
    assert gen_out.writer == "gemini:gemini-3-flash-preview"
    assert "555" in gen_out.text
    assert m.public_text_problems(gen_out.text, needs_inbox=False) == []
    assert len(calls) == 1


def test_hybrid_writer_never_falls_back_to_canned_general_template_when_compliance_fails() -> None:
    # Always returns a banned money/promise word -> make_reply must mark 'unsure', NOT canned 'ขอบคุณที่ตามดู...'
    bad_gw = m.GeminiWriter("AIza-SYNTH", max_usd=1.0, transport=_fake_gemini_transport(
        {"analysis": "ผิดกฎ", "action": "reply", "reply": "ได้กำไรแน่นอน 100% ครับ"},
    ))
    hw = m.HybridGobGWriter(m.TemplateWriter(random.Random(3)), bad_gw)
    d = m.Decision(_cm(text="ถามทั่วไปครับ"), "general", "no keyword")
    res = m.make_reply(
        d, writer=hw, fallback=m.TemplateWriter(random.Random(3)),
        ledger=None, account="black_liquidity", blocks=[], clip_title="คลิปทดสอบ", live_texts=[],
    )
    assert res.action == "unsure"
    assert res.text == ""


def test_load_gemini_api_key_reads_env_only() -> None:
    assert m.load_gemini_api_key({"GEMINI_API_KEY": "  k123  "}) == "k123"
    assert m.load_gemini_api_key({}) == ""
