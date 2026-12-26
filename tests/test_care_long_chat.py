"""24 Dec 2026: a LINE chat over 6,000 characters was refused by LuNar's brain, and a customer whose port had
already passed got the whole partner-change steps again."""
import pytest

from tools import care_runner as cr
from tools.lunar_transcript import LEFT_OUT, MAX_CHARS, fit_transcript

CONFIRMED = "ผ่านแล้วครับ เลข 200000001 ผูกพาร์ทเนอร์เรียบร้อย เริ่มเทรดเพื่อรับรีเบตได้เลยครับ"


def _in(t):
    return {"direction": "in", "text": t}


def _out(t):
    return {"direction": "out", "text": t}


def _turn(monkeypatch, tmp_path, msgs, brain):
    monkeypatch.setattr(cr, "_resolve_lunar_agno_url", lambda env: "http://127.0.0.1:1")
    return cr.invoke_care_llm_turn(
        customer_id="U1",
        display_name="N",
        history_data={},
        events_data=[{"type": "text", "text": msgs[-1]["text"], "oa_messages": msgs}],
        media_dir=tmp_path,
        media_files=[],
        account_slug="black_liquidity",
        env={},
        http_post_fn=brain,
    )


def test_a_long_chat_reaches_the_brain_with_the_newest_message(monkeypatch, tmp_path):
    sent = {}

    def brain(url, headers, payload, timeout):
        sent.update(payload)
        return {"ok": True, "action": "reply", "confidence": 0.95, "bubbles": ["ได้ครับ"]}

    msgs = [m for i in range(120) for m in (_in(f"คำถามที่ {i} " + "ก" * 40), _out(f"คำตอบที่ {i} " + "ข" * 40))]
    _turn(monkeypatch, tmp_path, msgs + [_in("ค่ารีเบตเข้าตอนไหนครับ")], brain)
    assert len(sent["message"]) <= MAX_CHARS
    assert sent["message"].endswith("[LATEST_USER_TURN]\nค่ารีเบตเข้าตอนไหนครับ")
    assert LEFT_OUT in sent["message"] and "คำตอบที่ 119" in sent["message"] and "คำถามที่ 0 " not in sent["message"]


def test_a_short_chat_is_sent_whole():
    assert fit_transcript("H", ["a", "b"], "L\nx") == "H\na\nb\n\nL\nx"


def test_a_huge_last_message_still_fits():
    out = fit_transcript("H", ["a" * 50] * 50, "L\n" + "x" * 9000)
    assert len(out) <= MAX_CHARS and out.endswith("x")


@pytest.mark.parametrize("last", ["แล้วค่ารีเบตจะมาจากไหนครับ", "ผิดแชทรึป่าวครับ", "ขอลิ้งค์อีกรอบครับ"])
def test_no_onboarding_steps_after_the_port_passed(monkeypatch, tmp_path, last):
    def down(*a):
        raise OSError("422")

    msgs = [_in("ขอลิ้งค์เปลี่ยนพาสเนอร์หน่อยครับ Exness"), _out("ได้เลยครับ"), _in("เปิดแล้ว"), _out(CONFIRMED), _in(last)]
    dec = _turn(monkeypatch, tmp_path, msgs, down)
    assert dec["action"] == "escalate" and not dec["bubbles"]


@pytest.mark.parametrize(
    "text,passed",
    [
        (CONFIRMED, True),
        ("เลขบัญชี 200000001 ตรวจสอบแล้วผูกพาร์ทเนอร์รับรีเบตถูกต้องแล้วครับ", True),
        ("เลข 200000001 เช็กแล้วยังไม่ผูกกับพาร์ทเนอร์เราครับ", False),
        ("เลขบัญชี 200000001 ยังไม่ผูกพาร์ทเนอร์รับรีเบตครับ ย้ายให้เรียบร้อยก่อนนะครับ", False),
        ("ได้รับเลข 200000001 แล้วครับ เดี๋ยวตรวจสอบการผูกพาร์ทเนอร์แล้วแจ้งผลครับ", False),
    ],
)
def test_what_counts_as_a_passed_port(text, passed):
    assert cr._port_already_confirmed([_out(text)]) is passed
