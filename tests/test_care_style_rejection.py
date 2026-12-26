"""A shape-only brand-gate rejection is repaired or gets a safe line; content rejections stay strict."""
import json
import sqlite3

import pytest

from tools import care_outbox, care_runner
from tools.bl_line_oa.engine import validate_bl_line_oa_bubbles

TWO = ["สวัสดีครับ สนใจโบรกไหนครับ", "เคยเปิดพอร์ตแล้วหรือยังครับ"]


def test_extra_question_is_trimmed_and_passes_the_full_gate():
    assert validate_bl_line_oa_bubbles(TWO) == ["too_many_questions:2"]
    out = care_runner._trim_to_one_question(TWO)
    assert out == ["สวัสดีครับ สนใจโบรกไหนครับ"]
    assert validate_bl_line_oa_bubbles(out) == []


@pytest.mark.parametrize("err,style", [
    ("bl_brand_gate:too_many_questions:2", True),
    ("bl_brand_gate:too_many_questions:3,contains_emoji", True),
    ("bl_brand_gate:too_many_questions:2,forbidden_money_amount", False),
    ("bl_brand_gate:forbidden_rebate_pct", False),
    ("reply: something else", False),
    (None, False),
])
def test_only_shape_findings_count_as_style(err, style):
    assert care_runner._is_style_only_rejection(err) is style


def test_the_holding_line_itself_passes_the_gates():
    line = care_runner.STYLE_FALLBACK_HOLDING_LINE
    assert validate_bl_line_oa_bubbles([line]) == []
    assert care_runner._hold_reason("escalate", [line], account_slug="black_liquidity") is None
    assert care_runner.HOLDING_ACK_RE.search(line)


def _batch(tmp_path, monkeypatch, bubbles):
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda **k: None)
    letters = []
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **k: letters.append(k) or True)
    monkeypatch.setattr(care_runner, "_stage_customer_media", lambda *a, **k: (str(tmp_path), []))
    rows = [{"id": 1, "sender_id": "Usynth", "message_type": "text", "payload": {"text": "สวัสดี"},
             "status": "ready", "created_at": "2026-12-03T06:00:00+00:00"}]
    db = tmp_path / "rt.db"
    care_runner.run_hourly_batch(
        db_path=db, account_slug="black_liquidity", live_send=False, force_outside_hours=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": rows},
        turn_fn=lambda **k: {"action": "reply", "bubbles": list(bubbles)},
        mark_done_fn=lambda ids, **k: None, drain_fn=lambda **k: {"ok": True},
    )
    conn = sqlite3.connect(db)
    sent = conn.execute("SELECT payload_json FROM care_outbox WHERE state='queued'").fetchall()
    return [m["text"] for (p,) in sent for m in json.loads(p)], letters


def test_batch_sends_the_trimmed_reply_without_escalating(tmp_path, monkeypatch):
    assert _batch(tmp_path, monkeypatch, TWO) == (["สวัสดีครับ สนใจโบรกไหนครับ"], [])


def test_batch_unrepairable_shape_gets_the_holding_line(tmp_path, monkeypatch):
    crowded = [f"ตัวเลือก {n}" for n in range(9)]
    assert validate_bl_line_oa_bubbles(crowded)[0].startswith("too_many_bubbles")
    texts, letters = _batch(tmp_path, monkeypatch, crowded)
    assert texts == [care_runner.STYLE_FALLBACK_HOLDING_LINE] and len(letters) == 1


def test_batch_content_rejection_still_sends_nothing(tmp_path, monkeypatch):
    texts, letters = _batch(tmp_path, monkeypatch, ["ได้คืน 500 บาทครับ สนใจไหมครับ", "เปิดพอร์ตหรือยังครับ"])
    assert texts == [] and len(letters) == 1


def test_gateway_answers_busy_when_another_process_holds_the_tab(tmp_path, monkeypatch):
    from tools.care_tab_lock import TabBusy
    from tools.lunar_gateway_api import LunarGatewayService

    class _Held:
        def open(self):
            raise TabBusy("held")

        def close(self):
            return None

    row = {"id": 1, "sender_id": "Usynth", "message_type": "text", "payload": {"text": "hi"},
           "status": "ready", "created_at": "2026-12-03T06:00:00+00:00"}
    svc = LunarGatewayService(
        api_key="test-fixture-key", proposals_db=tmp_path / "p.db", care_db_dir=tmp_path / "care",
        fetch_ready_fn=lambda **k: {"ok": True, "rows": [row]}, notify_coo_fn=lambda _b: True,
        oa_session_factory=_Held, dota2_check_fn=lambda: False,
    )
    code, body = svc.dispatch("POST", "/internal/lunar/line-oa/dispatch", {"X-Lunar-Gateway-Key": "test-fixture-key"},
                              {"mode": "gear1_batch", "live_send": True, "channels": ["mooniex"]})
    assert (code, body["code"]) == (503, "oa_tab_busy")
