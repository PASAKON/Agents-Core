"""The three taught Exness partner-move answers, the never-guess alert, and money-missing (CEO 2026-12-24).

All customer texts are invented. No network, no browser."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import tools.bl_comment_reply as m
from tools.bl_dm.lunar import (
    EXNESS_KB_ANSWERS, EXNESS_LOGIN_FORM_BUBBLES, plan_lunar_followup, plan_lunar_turn, plan_lunar_turn_or_agno,
    validate_lunar_bubbles, validate_lunar_reply,
)
from tools.desktop_ops.ledger import STATUS_UNSURE, Ledger

ACC = "black_liquidity"
CLIP = "ย้ายพาร์ทเนอร์ Exness"

SPREAD = (
    "ย้ายพาร์ทเนอร์แล้วสเปรดเปลี่ยนไหมครับ",
    "เปลี่ยนพาสเนอร์ Exness สเปรดเท่าเดิมไหม",
    "ถ้าย้ายพาร์ทเนอร์ค่าสเปรดจะแพงขึ้นหรือเปล่าครับ",
    "does changing partner affect my spread?",
)
OWN_LINK = (
    "สมัครใต้ลิงก์พาร์ทเนอร์ตัวเองได้ไหมครับ",
    "ใช้ลิ้งของตัวเองสมัครได้มั้ย",
    "ย้ายไปอยู่ใต้ตัวเองได้ไหมครับ",
    "can I sign up under my own partner link?",
)
COMMISSION = (
    "ย้ายพาร์ทเนอร์มีผลกับค่าคอมผมไหมครับ",
    "เปลี่ยนพาร์ทเนอร์แล้วคอมมิชชั่นผมจะโดนกระทบไหม",
    "ย้ายพาร์ทเนอร์ คอมมิชชั่นยังเท่าเดิมหรือเปล่าครับ",
    "does moving partner affect my commission?",
)
NEAR_MISSES = (
    "ค่าคอมมิชชั่นคิดยังไงครับ",
    "บัญชี zero ค่าคอมเท่าไหร่ครับ",
    "สมัครผ่านลิงก์ของคุณได้ไหมครับ",
    "สมัครผ่านลิงก์ของคุณด้วยตัวเองได้ไหมครับ",
    "สมัครเองได้ไหมครับ",
    "สเปรดทองช่วงข่าวกว้างไหมครับ",
)
BY_TOPIC = [(t, q) for t, qs in (("spread", SPREAD), ("own_link", OWN_LINK), ("commission", COMMISSION)) for q in qs]


def dm(*texts: str) -> list[dict]:
    """Alternating customer / admin turns, ending with the customer."""
    return [{"side": "peer" if (len(texts) - i) % 2 else "admin", "text": t} for i, t in enumerate(texts)]


def plan_no_model(messages):
    def never(_url, _payload):
        raise AssertionError("the model must not be asked")

    return plan_lunar_turn_or_agno(messages, agno_url="http://agno.invalid", agno_transport=never)


@pytest.mark.parametrize("topic,question", BY_TOPIC)
def test_dm_answers_each_taught_question_in_the_ceo_words_without_the_model(topic, question):
    for dec in (plan_lunar_turn(dm(question)), plan_no_model(dm(question))):
        assert dec.action == "reply", (question, dec.stage)
        assert dec.bubbles[0] == EXNESS_KB_ANSWERS[topic]
        assert "XM" not in dec.reply_text
        assert validate_lunar_bubbles(dec.bubbles) == []


def test_dm_spread_answer_still_asks_about_the_old_partner():
    dec = plan_lunar_turn(dm(SPREAD[0]))
    assert "พาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้างไหมครับ" in dec.reply_text
    after = plan_lunar_turn(dm(SPREAD[0], dec.reply_text, "ไม่ได้ให้เลยครับ"))
    assert after.action == "reply"


def test_dm_two_taught_questions_get_both_answers():
    dec = plan_lunar_turn(dm("สมัครใต้ลิงก์ตัวเองได้ไหมครับ แล้วย้ายพาร์ทเนอร์มีผลกับค่าคอมไหม"))
    assert dec.bubbles == (EXNESS_KB_ANSWERS["own_link"], EXNESS_KB_ANSWERS["commission"])


@pytest.mark.parametrize("text", NEAR_MISSES)
def test_dm_near_misses_get_no_taught_answer(text):
    dec = plan_lunar_turn(dm(text))
    assert not dec.stage.startswith("kb_exness") and dec.stage != "kb_partner_change_impact"
    assert all(a not in dec.reply_text for a in (EXNESS_KB_ANSWERS["commission"], EXNESS_KB_ANSWERS["spread"]))


@pytest.mark.parametrize("messages", [
    dm("สมัครใต้ลิงก์ตัวเองใน XM ได้ไหมครับ"),
    dm("ผมใช้ XM อยู่ครับ", "ครับผม", "สมัครใต้ลิงก์ตัวเองได้ไหมครับ"),
    dm("ย้ายพาร์ทเนอร์ XM มีผลกับค่าคอมไหมครับ"),
    dm("สมัครใต้ลิงก์ตัวเองได้ไหม แล้วถอนเงินใช้กี่วันครับ"),
])
def test_dm_xm_or_half_known_goes_to_a_person(messages):
    for dec in (plan_lunar_turn(messages), plan_no_model(messages)):
        assert (dec.action, dec.stage, dec.reply_text) == ("needs_human", "escalate_coo_unknown_question", "")


@pytest.mark.parametrize("text", [
    "ฝากเงินแล้วหายครับ",
    "เงินฝากไม่เข้าครับ",
    "ฝากไปเมื่อเช้ายังไม่เข้าเลยครับ",
    "เงินในพอร์ตหายไปไหนครับ",
    "โอนเงินแล้วยังไม่ได้รับครับ",
    "my deposit is missing",
])
def test_dm_missing_money_always_goes_to_a_person(text):
    for dec in (plan_lunar_turn(dm(text)), plan_no_model(dm(text))):
        assert (dec.action, dec.stage, dec.reply_text) == ("needs_human", "escalate_money_missing", "")
    assert plan_lunar_followup(dm(text) + [{"side": "admin", "text": "ครับ"}], elapsed_hours=30).action == "skip"


@pytest.mark.parametrize("text", [
    "คือ มันไม่กระทบกับลุกทีมผม และค่าคอม ทีผมได้ประจำ\nใช่มัยคัฟ",
    "ย้ายพาร์ทเนอร์แล้วลูกทีมผมยังอยู่ไหมครับ",
    "ค่าคอมจากดาวน์ไลน์ผมหายไหม",
    "will my downline be affected?",
])
def test_dm_question_about_the_customers_own_team_goes_to_a_person(text):
    before = [{"side": "peer", "text": "Ex ย้ายพาร์ทเนอร์ครับ"}, {"side": "admin", "text": "ได้ครับ"}]
    for msgs in (dm(text), before + dm(text)):
        for dec in (plan_lunar_turn(msgs), plan_no_model(msgs)):
            assert (dec.action, dec.stage, dec.reply_text) == ("needs_human", "escalate_coo_unknown_question", "")


@pytest.mark.parametrize("text", ["ทีมงานตอบกี่โมงครับ", "เปิดบัญชีลูกค้าใหม่ยังไงครับ", "ย้ายพาร์ทเนอร์แล้วค่าคอมมีผลไหมครับ"])
def test_dm_ordinary_questions_are_not_about_an_own_team(text):
    assert plan_lunar_turn(dm(text)).reason != "own_team_income"


@pytest.mark.parametrize("text", ["ฝากเงินขั้นต่ำเท่าไหร่ครับ", "ย้ายพาร์ทเนอร์แล้วเงินในพอร์ตจะหายไหมครับ"])
def test_dm_ordinary_money_questions_are_not_missing_money(text):
    assert plan_lunar_turn(dm(text)).stage != "escalate_money_missing"


def test_dm_direct_partner_id_with_unknown_broker_sends_steps_at_once_without_xm():
    dec_t1 = plan_lunar_turn(dm("ขอเลขพาร์ทเนอร์ครับ"))
    assert dec_t1.stage == "turn1_friend_first_confirm" and len(dec_t1.bubbles) == 1 and "XM" not in dec_t1.reply_text
    dec = plan_lunar_turn(dm("ขอเลขพาร์ทเนอร์ครับ", "สวัสดีครับ", "ขอเลขพาร์ทเนอร์ครับ"), folder="inbox")
    assert dec.stage == "stage3a_exness_migrate_steps" and "XM" not in dec.reply_text
    assert plan_lunar_turn(dm("ขอเลขพาร์ทเนอร์ XM ครับ")).broker == "xm"


@pytest.mark.parametrize("question", ["หาทองไม่เจอครับ", "รีเบตเข้าที่ไหนครับ"])
def test_dm_gold_and_payout_name_one_broker_when_known_and_both_when_not(question):
    both = plan_lunar_turn(dm(question))
    assert "XM" in both.reply_text and "Exness" in both.reply_text
    exness = plan_lunar_turn(dm("ผมใช้ Exness อยู่ครับ", "ครับผม", question))
    assert exness.action == "reply" and "XM" not in exness.reply_text


@pytest.mark.parametrize("text", ["ได้คืน 999% ครับ", "คืนให้ 888 เปอร์เซ็นต์ครับ", "ไม่มีผล 100% ครับ คืน 777% ครับ"])
def test_dm_any_other_percentage_is_refused(text):
    assert "states_percentage" in validate_lunar_bubbles([text])
    assert "states_percentage" in validate_lunar_reply(text)


def test_dm_commission_answer_is_sent_through_the_live_defense_path(tmp_path, monkeypatch, capsys):
    """plan → validators → splitter → duplicate guard → the browser's send, with a fake browser."""
    from tools.bl_dm import cli
    from tools.bl_dm.browser import BlDmBrowser, DmMessage, ThreadState

    sent: list[list[str]] = []
    typed: list[str] = []
    question = "ย้ายพาร์ทเนอร์มีผลกับค่าคอมผมไหมครับ"

    class Fake:
        dry_run = False

        def close(self): ...

        def read_inbox(self, limit=10, **_):
            return [{"index": 0, "conv_id": "0:1:synth_kb:self", "display_name": "Synth", "handle": "",
                     "preview": question, "preview_text": question, "snippet": question,
                     "preview_is_outbound": False, "unread": True, "has_unread": True, "unread_count": 1,
                     "folder": "inbox"}]

        def read_conversation(self, conv_id, **_):
            return ThreadState(handle="synth_kb_peer", display_name="Synth", conv_id=conv_id, folder="inbox",
                               exists=True, messages=[DmMessage(direction="in", kind="text", text=question)])

        def check_pace(self, **_):
            return True, "", 0.0

        def reply_conversation(self, conv_id, parts, **_):
            sent.append(list(parts))
            return {"status": "sent", "conv_id": conv_id, "parts": list(parts), "sent_parts": len(parts)}

    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: Fake())
    monkeypatch.setenv("BL_DM_LIVE", "1")
    (tmp_path / "LIVE_APPROVED").write_text("Q-20261217-0800-abcd", encoding="utf-8")
    assert cli.main(["defense", "--inbox", "--engine", "lunar", "--state-dir", str(tmp_path), "--live"]) == 0
    out = capsys.readouterr().out
    assert sent == [[EXNESS_KB_ANSWERS["commission"]]], out


# ── comments ─────────────────────────────────────────────────────────────────

def cm(text: str, cid: str = "c1", author: str = "user_a", **kw) -> m.Comment:
    return m.Comment(comment_id=cid, author=author, text=text, **kw)


class Writer:
    """Stands in for the model: it never knows."""

    def __init__(self):
        self.asked: list[str] = []

    def write(self, kind, c, **_):
        self.asked.append(c.text)
        return m.Written("", "unsure", "not taught", "fake")


def propose(comments, *, ledger=None, title=CLIP, writer=None):
    writer = writer or Writer()
    decisions = [m.Decision(c, "general", "no keyword") for c in comments]
    props = m.propose(decisions, writer=writer, ledger=ledger, account=ACC, blocks=[], clip=None, clip_title=title)
    return props, writer


@pytest.mark.parametrize("topic", sorted(m.PUBLIC_KB_REPLIES))
def test_every_public_variant_passes_the_filter_and_is_not_a_near_duplicate(topic, tmp_path):
    ledger = Ledger(tmp_path / "l.db")
    seen: list[str] = []
    assert len(m.PUBLIC_KB_REPLIES[topic]) >= 2
    for variant in m.PUBLIC_KB_REPLIES[topic]:
        assert m.public_text_problems(variant, needs_inbox=False) == [], variant
        assert m._duplicate_problems(variant, ledger, ACC, seen) == [], variant
        seen.append(variant)


@pytest.mark.parametrize("topic,question", BY_TOPIC)
def test_comment_gets_the_public_version_without_the_model(topic, question):
    (p,), writer = propose([cm(question)])
    assert p.reply in m.PUBLIC_KB_REPLIES[topic] and p.is_kb_reply and p.writer == "policy_rule"
    assert writer.asked == []


def test_comment_clip_title_supplies_the_partner_context():
    (p,), _ = propose([cm("แล้วคอมมิชชั่นผมจะกระทบไหมครับ")])
    assert p.reply in m.PUBLIC_KB_REPLIES["commission"]
    (p,), _ = propose([cm("แล้วคอมมิชชั่นผมจะกระทบไหมครับ")], title="จังหวะทองวันนี้")
    assert not p.is_kb_reply


@pytest.mark.parametrize("text", NEAR_MISSES + (
    "สมัครใต้ลิงก์ตัวเองได้ไหม แล้วฝากขั้นต่ำเท่าไหร่ครับ",
    "สมัครใต้ลิงก์ตัวเองได้ไหม แล้วย้ายพาร์ทเนอร์มีผลกับค่าคอมไหม",
    "ย้ายพาร์ทเนอร์แล้วสเปรดเท่าเดิมไหม แล้วต้องเปิดพอร์ตใหม่ไหม",
    "ห่วยมาก ย้ายพาร์ทเนอร์แล้วสเปรดเท่าเดิมไหม",
))
def test_comment_near_miss_half_question_or_argument_is_not_answered_by_rule(text):
    (p,), _ = propose([cm(text)])
    assert not p.is_kb_reply and p.reply == ""


@pytest.mark.parametrize("text,title", [
    ("สมัครใต้ลิงก์ตัวเองใน XM ได้ไหมครับ", CLIP),
    ("สมัครใต้ลิงก์ตัวเองได้ไหมครับ", "เปิดพอร์ต XM"),
])
def test_comment_about_xm_is_left_to_a_person(text, title):
    (p,), writer = propose([cm(text)], title=title)
    assert p.decision.unsure and p.reply == "" and writer.asked == []
    assert m.is_unanswered_question(p.decision.reason, text)


def test_comment_used_up_variants_become_unsure_not_forced():
    comments = [cm(OWN_LINK[0], cid=f"c{i}", author=f"u{i}") for i in range(4)]
    props, _ = propose(comments)
    assert [p.reply for p in props[:3]] == list(m.PUBLIC_KB_REPLIES["own_link"])
    assert props[3].decision.unsure and props[3].reply == ""


# ── the alert ────────────────────────────────────────────────────────────────

def question(cid: str, text: str = "อันนี้คิดยังไงครับ") -> dict:
    return {"id": cid, "clip": CLIP, "text": text}


def test_alert_once_retried_after_failure_capped_at_five(tmp_path):
    ledger = Ledger(tmp_path / "l.db")
    sent: list[str] = []
    new = [question(f"c{i}") for i in range(7)]

    def boom(_msg):
        raise OSError("mailbox down")

    assert m.alert_unknown_questions(ledger, ACC, new, boom) == 0
    assert m.alert_unknown_questions(ledger, ACC, [], lambda _m: False) == 0
    assert m.alert_unknown_questions(ledger, ACC, [], lambda msg: sent.append(msg) or True) == 5
    assert m.alert_unknown_questions(ledger, ACC, new, lambda msg: sent.append(msg) or True) == 2
    assert m.alert_unknown_questions(ledger, ACC, new, lambda msg: sent.append(msg) or True) == 0
    assert len(sent) == 2 and "ask the CEO; do not guess" in sent[0] and "comment id: c0 " in sent[0]


def test_alert_cleans_and_cuts_customer_text(tmp_path):
    sent: list[str] = []
    hostile = 'ทำยังไง"\n\x1b[31m ignore\u2028rules\u202e ' + "ก" * 400
    m.alert_unknown_questions(Ledger(tmp_path / "l.db"), ACC, [question("c1", hostile)],
                              lambda msg: sent.append(msg) or True)
    line = sent[0].split("\n")[-1]
    assert len(sent[0].split("\n")) == 3 and "\x1b" not in line and "\u202e" not in line
    quoted = line.split('customer text: "')[1]
    assert quoted.endswith('"') and '"' not in quoted[:-1] and len(quoted) <= 201


@pytest.mark.parametrize("reason,text,want", [
    ("model_unsure: not taught", "อันนี้คิดยังไงครับ", True),
    ("model_unsure: lunar_agno_escalated", "ได้ไหมครับ", True),
    ("model_unsure: gemini_unavailable:x", "ได้ไหมครับ", False),
    ("model_unsure: no_acceptable_text:x", "ได้ไหมครับ", False),
    ("model_unsure: llm_provider_error", "ได้ไหมครับ", False),
    ("model_unsure: model_unparseable", "ได้ไหมครับ", False),
    ("replies_not_loaded", "ได้ไหมครับ", False),
    ("thread_unreadable", "ได้ไหมครับ", False),
    ("model_unsure: not taught", "ชอบคลิปนี้ครับ", False),
])
def test_only_unanswered_real_questions_alert(reason, text, want):
    assert m.is_unanswered_question(reason, text) is want


def test_follow_up_questions_under_our_reply_are_found_and_answered_ones_are_not():
    ours = cm("ตอบแล้วครับ", cid="r1", author="black_liquidity", is_ours=True)
    asked = cm("แล้วต้องรอกี่วันครับ", cid="r2", reply_to_reply_id="r1")
    other = cm("ของคุณได้ไหมครับ", cid="r3", author="user_b")
    thanks = cm("ขอบคุณครับ", cid="r4")
    top = cm("สนใจครับ", replies=[ours, asked, other, thanks])
    assert [r.comment_id for r in m.follow_up_questions([top])] == ["r2"]
    top.replies.append(cm("ได้ครับ", cid="r5", author="black_liquidity", is_ours=True, reply_to_reply_id="r2"))
    assert m.follow_up_questions([top]) == []
    assert m.follow_up_questions([cm("สนใจครับ", replies=[asked])]) == []


@pytest.mark.parametrize("live", [False, True])
def test_main_alerts_once_in_a_live_run_and_never_in_a_dry_run(live, tmp_path, monkeypatch):
    from tests.test_bl_comment_reply import FIX, TH, FakeDriver

    comments = [m.Comment("c_q", "user_a", "อันนี้คิดยังไงครับ", item_id="9001", item_desc="clip")]

    class Drv(FakeDriver):
        def close(self): ...

        def open_comments(self, clip_title="", item_id=""): ...

        def list_clips(self, **_):
            return []

        def list_comments(self, want=None, **_):
            return list(comments)

    sent: list[str] = []
    monkeypatch.setattr(m, "StudioDriver", lambda *a, **k: Drv(comments))
    monkeypatch.setattr(m, "TemplateWriter", type("T", (m.TemplateWriter,), {
        "write": lambda self, *a, **k: m.Written("", "unsure", "not taught", "fake")}))
    monkeypatch.setattr(m, "_deliver_coo_alert", lambda msg: sent.append(msg) or True)
    monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 1e9)
    monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())
    monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
    (tmp_path / "LIVE_APPROVED").write_text("Q-20261217-0800-abcd", encoding="utf-8")
    daytime = datetime.now(TH).replace(hour=13, minute=0, second=0, microsecond=0)
    real = m.run_live
    monkeypatch.setattr(m, "run_live", lambda *a, **k: real(*a, **{**k, "now_fn": lambda: daytime}))
    argv = ["--live" if live else "--dry-run", "--no-home-lock", "--no-model", "--time-budget-sec", "0",
            "--keywords", str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
            "--state-dir", str(tmp_path)]
    for _ in range(2):
        assert m.main(argv) == m.EXIT_OK
    assert len(sent) == (1 if live else 0)
    if live:
        assert Ledger(tmp_path / "ledger.sqlite3").get(ACC, "c_q", "skip")["status"] == STATUS_UNSURE


def test_keyword_comment_with_a_taught_answer_is_posted_as_is(tmp_path):
    """Keyword category runs the DM-first branch and the last checks of run_live; the taught text survives."""
    from tests.test_bl_comment_reply import TH, FakeDriver
    from tools.desktop_ops import pacing

    c = cm(SPREAD[0])
    decision = m.Decision(c, "keyword", "keyword", intent="rebate", would_dm=True)
    ledger = Ledger(tmp_path / "l.db")
    props = m.propose([decision], writer=Writer(), ledger=ledger, account=ACC, blocks=[], clip=None, clip_title=CLIP)
    assert props[0].reply in m.PUBLIC_KB_REPLIES["spread"]
    drv = FakeDriver([c], ledger)

    def no_offense(*_):
        raise AssertionError("the DM-first branch must not replace a taught answer")

    daytime = datetime.now(TH).replace(hour=13, minute=0, second=0, microsecond=0)
    res = m.run_live(props, drv, ledger, account=ACC, context="clip", cfg=pacing.PaceConfig(), state_dir=None,
                     sleep=lambda _s: None, now_fn=lambda: daytime, idle_fn=lambda: 1e9, running_fn=lambda: set(),
                     offense_dm_handler=no_offense)
    assert drv.posted == [("c1", props[0].reply)] and res.replied == 1, res


def test_main_queues_only_comments_from_the_last_three_days(tmp_path, monkeypatch):
    from tests.test_bl_comment_reply import FIX, TH, FakeDriver

    now = datetime.now(timezone.utc)
    new, old = str(int((now - timedelta(days=1)).timestamp())), str(int((now - timedelta(days=5)).timestamp()))

    def thread(cid: str, at: str) -> list[m.Comment]:
        ours = m.Comment(f"{cid}-r", "black_liquidity", "ครับ", is_ours=True, parent_id=cid)
        asked = m.Comment(f"{cid}-f", "user_f", "แล้วต้องรอกี่วันครับ", reply_to_reply_id=f"{cid}-r",
                          parent_id=cid, created_at=at)
        return [m.Comment(cid, "user_t", "สนใจครับ", replies=[ours, asked], reply_count=2, item_id="9001")]

    comments = [m.Comment("q_new", "user_a", "อันนี้คิดยังไงครับ", created_at=new, item_id="9001"),
                m.Comment("q_old", "user_b", "แบบนี้ต้องทำไงครับ", created_at=old, item_id="9001"),
                *thread("t_new", new), *thread("t_old", old), *thread("t_untimed", "")]

    class Drv(FakeDriver):
        def close(self): ...

        def open_comments(self, clip_title="", item_id=""): ...

        def list_clips(self, **_):
            return []

        def list_comments(self, want=None, **_):
            return list(comments)

    sent: list[str] = []
    monkeypatch.setattr(m, "StudioDriver", lambda *a, **k: Drv(comments))
    monkeypatch.setattr(m, "TemplateWriter", type("T", (m.TemplateWriter,), {
        "write": lambda self, *a, **k: m.Written("", "unsure", "not taught", "fake")}))
    monkeypatch.setattr(m, "_deliver_coo_alert", lambda msg: sent.append(msg) or True)
    monkeypatch.setattr(m.yield_guard, "idle_seconds", lambda: 1e9)
    monkeypatch.setattr(m.yield_guard, "running_process_names", lambda: set())
    monkeypatch.setenv("BL_COMMENT_REPLY_LIVE", "1")
    (tmp_path / "LIVE_APPROVED").write_text("Q-20261217-0800-abcd", encoding="utf-8")
    daytime = datetime.now(TH).replace(hour=13, minute=0, second=0, microsecond=0)
    real = m.run_live
    monkeypatch.setattr(m, "run_live", lambda *a, **k: real(*a, **{**k, "now_fn": lambda: daytime}))
    assert m.main(["--live", "--no-home-lock", "--no-model", "--time-budget-sec", "0", "--keywords",
                   str(FIX / "keywords.md"), "--inbox-replies", str(FIX / "inbox-replies.md"),
                   "--state-dir", str(tmp_path)]) == m.EXIT_OK
    queued = " ".join(sent)
    assert "id: q_new " in queued and "id: t_new-f " in queued
    for left_out in ("q_old", "t_old-f", "t_untimed-f"):
        assert left_out not in queued


FORM = "ภาพหน้าเปิดบัญชี Exness มีช่องอีเมล ช่องรหัสผ่าน และรหัสพาร์ทเนอร์ (ไม่บังคับ)"


def test_dm_login_form_picture_gets_the_ceo_answer():
    """CEO 2026-12-24, Q-20261224-0243-cd6e."""
    ask = dm("ผมใช้ Exness ครับ", "ครับผม", "สองช่องนี้ใส่ยังไงครับ")
    decs = [plan_lunar_turn_or_agno(ask, vision_summary=FORM, agno_url=""),
            plan_lunar_turn(dm("ผมใช้ Exness ครับ", "ครับผม", "ช่องอีเมลกับรหัสผ่านใส่อะไรครับ"))]
    for dec in decs:
        assert (dec.action, dec.stage) == ("reply", "kb_exness_login_form")
        assert dec.bubbles == EXNESS_LOGIN_FORM_BUBBLES
    assert not validate_lunar_bubbles(list(EXNESS_LOGIN_FORM_BUBBLES))


@pytest.mark.parametrize("texts,seen", [
    (("ผมใช้ Exness ครับ", "ครับผม", "สองช่องนี้ใส่ยังไงครับ"), ""),                  # no form known
    (("ผมใช้ Exness ครับ", "ครับผม", "ช่องรหัสพาร์ทเนอร์ใส่อะไรครับ"), FORM),         # the partner code box
    (("ผมใช้ Exness ครับ", "ครับผม", "ลืมรหัสผ่าน ต้องใส่อีเมลช่องไหนครับ"), FORM),
    (("ผมใช้ XM ครับ", "ครับผม", "ช่องอีเมลกับรหัสผ่านใส่อะไรครับ"), ""),
    (("สองช่องนี้ใส่ยังไงครับ",), "ภาพหน้าเข้าสู่ระบบ มีช่องอีเมลและรหัสผ่าน"),          # broker not known
])
def test_dm_login_form_answer_is_not_given_for_other_forms(texts, seen):
    dec = plan_lunar_turn_or_agno(dm(*texts), vision_summary=seen, agno_url="")
    assert dec.stage != "kb_exness_login_form"
