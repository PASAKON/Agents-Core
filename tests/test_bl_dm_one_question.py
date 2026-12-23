"""A DM draft that only asks too much is trimmed to one question; any other finding still holds it."""
import pytest

from tools.bl_dm.lunar import plan_lunar_turn_or_agno, validate_lunar_bubbles

TWO = ["สนใจรับรีเบตใช่ไหมครับ", "เคยเปิดพอร์ตแล้วหรือยังครับ"]


def _turn(bubbles):
    return plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "รีเบทคับ"}], customer_id="conv-synth", display_name="Synth",
        agno_url="http://127.0.0.1:18791",
        agno_transport=lambda url, body: {"ok": True, "action": "reply", "bubbles": list(bubbles), "reason": "r"},
    )


@pytest.mark.parametrize("bubbles, sent", [
    (TWO, (TWO[0],)),
    ([" ".join(TWO)], (TWO[0],)),
    ([TWO[0]], (TWO[0],)),
])
def test_a_first_message_gets_one_question(bubbles, sent):
    dec = _turn(bubbles)
    assert (dec.action, dec.bubbles, dec.reply_text) == ("reply", sent, "\n".join(sent))
    assert validate_lunar_bubbles(dec.bubbles) == []


def test_a_content_finding_next_to_two_questions_still_holds_the_reply():
    dec = _turn([TWO[0] + " ดูที่ example.com", TWO[1]])
    assert dec.action == "needs_human" and dec.bubbles == ()
    assert "contains_url_or_domain" in dec.reason and "too_many_questions" in dec.reason
