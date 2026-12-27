"""Offline unit tests for tools/lunar_replay_ab.py (fake client, zero live API calls)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from lib.spend_gate import SpendGateRefused
from tools import lunar_replay_ab as lr


def _fake_resp(action: str, bubble: str, in_tok: int = 1000, cand_tok: int = 100, think_tok: int = 200) -> dict:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {"action": action, "confidence": 0.95, "bubbles": [bubble], "reason": "ok"},
                                ensure_ascii=False,
                            )
                        }
                    ]
                }
            }
        ],
        "usageMetadata": {
            "promptTokenCount": in_tok,
            "candidatesTokenCount": cand_tok,
            "thoughtsTokenCount": think_tok,
        },
    }


class FakeReservation:
    def __init__(self, log: list, refuse_on_call: int | None = None, **kw):
        self.log = log
        self.refuse_on_call = refuse_on_call
        self.amount = kw["amount"]
        self.idx = len([e for e in log if e[0] == "reserve"]) + 1

    def reserve(self):
        if self.refuse_on_call == self.idx:
            raise SpendGateRefused("day cap full")
        self.log.append(("reserve", self.amount))
        return f"spend-{self.idx}"

    def settle(self, actual: float):
        self.log.append(("settle", actual))

    def release(self):
        self.log.append(("release", self.amount))


def test_dry_run_makes_no_calls_and_reports_worst_case_for_both_arms(capsys, tmp_path):
    prompt_file = tmp_path / "arm_a.txt"
    prompt_file.write_text("You are LuNar lead agent.", encoding="utf-8")
    rc = lr.main(["--dry-run", "--arm-a-prompt-file", str(prompt_file), "--max-usd", "0.10"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "dry_run"
    assert data["cases"] == 20
    assert data["arm_a_worst_usd"] > 0
    assert data["arm_b_worst_usd"] > 0
    assert abs(data["total_worst_usd"] - (data["arm_a_worst_usd"] + data["arm_b_worst_usd"])) < 1e-5


def test_ab_comparison_table_and_spend_ledger_lifecycle():
    calls = []
    res_log = []

    def fake_http(url, headers, payload, timeout):
        assert "generativelanguage.googleapis.com" in url
        assert "openrouter" not in url.lower()
        assert headers.get("x-goog-api-key") == "fake-key"
        calls.append(url)
        return _fake_resp("reply", f"bubble-{len(calls)}")

    cases = lr.REPLAY_CASES[:2]
    report = lr.run_replay_ab(
        cases=cases,
        arm_a_instructions="LuNar Agno Lead instructions",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=fake_http,
        reservation_factory=lambda **kw: FakeReservation(res_log, **kw),
    )
    assert report["stopped_reason"] is None
    assert report["completed_cases"] == 2
    assert report["matches"] == 2
    # Both C01 and C02 call the model now (intent-based routing never reads category labels).
    assert len(calls) == 4
    assert [e[0] for e in res_log] == ["reserve", "settle"] * 4
    table = lr.render_comparison_table(report)
    assert "| case | action A (Agno prompt, one call) | action B | match | reply A | reply B | USD A | USD B |" in table
    assert "Agno prompt, one call" in table
    assert "C01_bl_dm_easy" in table
    assert "C02_bl_dm_partner_change" in table


def test_write_full_report_outside_repo_keeps_untruncated_replies(tmp_path):
    long_reply = "คำตอบยาวมาก " * 20
    report = {
        "completed_cases": 1,
        "total_cases": 1,
        "matches": 1,
        "total_usd_a": 0.01,
        "total_usd_b": 0.005,
        "total_usd": 0.015,
        "max_usd": 0.1,
        "stopped_reason": None,
        "rows": [
            {
                "id": "C01",
                "match": True,
                "arm_a": {"action": "reply", "confidence": 0.9, "bubbles": [long_reply], "reason": "full reason A", "usd": 0.01},
                "arm_b": {"action": "reply", "confidence": 0.9, "bubbles": [long_reply], "reason": "full reason B", "usd": 0.005},
            }
        ],
    }
    out_md = tmp_path / "replay-full.md"
    lr.write_full_report(report, out_md)
    md = out_md.read_text(encoding="utf-8")
    assert long_reply in md
    assert "full reason A" in md and "full reason B" in md
    assert "Agno prompt, one call" in md

    out_json = tmp_path / "replay-full.json"
    lr.write_full_report(report, out_json)
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["arm_a_label"] == "Agno prompt, one call"
    assert data["rows"][0]["arm_a"]["bubbles"][0] == long_reply

    with pytest.raises(ValueError, match="outside the git repo"):
        lr.write_full_report(report, lr.ROOT / "leak.json")


def test_cap_stops_mid_run_before_next_call():
    calls = []
    res_log = []

    def fake_http(url, headers, payload, timeout):
        calls.append(url)
        # Report non-trivial spend so the next call's worst case exceeds max_usd
        return _fake_resp("reply", "ok", in_tok=10_000, cand_tok=1_000, think_tok=500)

    sp_a, up_a = lr.build_arm_prompts(lr.REPLAY_CASES[0], arm="A", arm_a_instructions="Lead prompt")
    w_a = lr.worst_case_call_usd(sp_a, up_a, thinking_budget=lr.ARM_A_THINKING_BUDGET)
    sp_b, up_b = lr.build_arm_prompts(lr.REPLAY_CASES[0], arm="B", arm_a_instructions="Lead prompt")
    w_b = lr.worst_case_call_usd(sp_b, up_b, thinking_budget=lr.ARM_B_THINKING_BUDGET)
    # Tight cap allows Arm A of case 1, then stops BEFORE Arm B of case 1
    cap = w_a + w_b * 0.5

    report = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:2],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=cap,
        http_post_fn=fake_http,
        reservation_factory=lambda **kw: FakeReservation(res_log, **kw),
    )
    assert len(calls) == 1
    assert report["completed_cases"] == 0
    assert report["stopped_reason"] is not None
    assert report["stopped_reason"].startswith("cap_stop_before_C01_bl_dm_easy_arm_B")
    assert [e[0] for e in res_log] == ["reserve", "settle"]


def test_gemini_error_settles_worst_case_or_usage_and_never_falls_back():
    calls = []
    res_log = []

    # 1. Timeout / transport exception -> settle at worst case, add to spent
    def boom(url, headers, payload, timeout):
        calls.append(url)
        raise TimeoutError("timed out")

    report = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:2],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=boom,
        reservation_factory=lambda **kw: FakeReservation(res_log, **kw),
    )
    assert len(calls) == 1
    assert report["stopped_reason"] is not None
    assert "gemini_error_C01_bl_dm_easy_arm_A" in report["stopped_reason"]
    assert [e[0] for e in res_log] == ["reserve", "settle"]
    assert res_log[1][1] == res_log[0][1]
    assert report["total_usd"] == round(res_log[0][1], 6)

    # 2. Empty text with usageMetadata -> settle at real usageMetadata USD
    res_log2 = []

    def empty_text_resp(url, headers, payload, timeout):
        return {
            "candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}],
            "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 0, "thoughtsTokenCount": 300},
        }

    report2 = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:1],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=empty_text_resp,
        reservation_factory=lambda **kw: FakeReservation(res_log2, **kw),
    )
    want_usd = round(lr.cost_usd(2000, 300), 6)
    assert "gemini_empty_text" in (report2["stopped_reason"] or "")
    assert [e[0] for e in res_log2] == ["reserve", "settle"]
    assert res_log2[1][1] == want_usd
    assert report2["total_usd"] == want_usd

    # 3. Malformed JSON with usageMetadata -> settle at usageMetadata USD
    res_log3 = []

    def bad_json_resp(url, headers, payload, timeout):
        return {
            "candidates": [{"content": {"parts": [{"text": "not json"}]}}],
            "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 50, "thoughtsTokenCount": 100},
        }

    report3 = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:1],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=bad_json_resp,
        reservation_factory=lambda **kw: FakeReservation(res_log3, **kw),
    )
    want_usd3 = round(lr.cost_usd(1000, 150), 6)
    assert "parse_error" in (report3["stopped_reason"] or "")
    assert [e[0] for e in res_log3] == ["reserve", "settle"]
    assert res_log3[1][1] == want_usd3
    assert report3["total_usd"] == want_usd3


def test_spend_gate_refusal_stops_before_http_call():
    calls = []
    res_log = []

    def fake_http(*a, **kw):
        calls.append(a)
        return _fake_resp("reply", "ok")

    report = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:1],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=fake_http,
        reservation_factory=lambda **kw: FakeReservation(res_log, refuse_on_call=1, **kw),
    )
    assert calls == []
    assert "spend_gate_refused" in (report["stopped_reason"] or "")


def test_refuses_cases_json_inside_repo_and_has_no_openrouter_or_send_imports():
    inside = lr.ROOT / "tmp-real-chats.json"
    with pytest.raises(ValueError, match="outside the git repo"):
        lr._check_cases_outside_repo(inside)

    src = Path(lr.__file__).read_text(encoding="utf-8")
    assert "openrouter.ai" not in src
    assert "call_openrouter" not in src
    for banned in ("browser_sender", "care_outbox", "care_approved_reply", "bl_dm", "line_oa"):
        assert f"import {banned}" not in src
        assert f"from tools.{banned}" not in src
        assert f"from lib.care.{banned}" not in src


def test_execute_reads_key_from_infisical_when_env_has_none(monkeypatch, capsys):
    from tools import infisical_setup as inf

    monkeypatch.delenv("CARE_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    asked = []
    monkeypatch.setattr(inf, "self_host", lambda: "contabo")
    monkeypatch.setattr(inf, "Org", lambda host: "org")
    monkeypatch.setattr(inf, "_project", lambda org, name: {"id": f"id-{name}"})
    monkeypatch.setattr(inf, "_get_secret", lambda *a: asked.append(a) or {"secretValue": " fake-key-value "})
    assert lr._infisical_gemini_api_key() == "fake-key-value"
    assert asked == [("org", "id-Agents-Core", "prod", "GEMINI_API_KEY", "/")]

    def boom(*a):
        raise RuntimeError("fake-key-value")

    monkeypatch.setattr(inf, "_get_secret", boom)
    monkeypatch.setattr(lr, "load_agno_lead_instructions", lambda repo: "Lead prompt")
    assert lr.main(["--execute"]) == 2
    out = capsys.readouterr()
    assert "RuntimeError" in out.err and "fake-key-value" not in out.err + out.out


@pytest.mark.parametrize("cap", [float("nan"), float("inf"), 0.0, -1.0])
def test_a_cap_that_cannot_stop_anything_is_refused(cap):
    with pytest.raises(ValueError, match="max-usd"):
        lr.run_replay_ab(arm_a_instructions="x", api_key="k", max_usd=cap, http_post_fn=lambda *a: pytest.fail("called"))


def test_unpriced_model_and_abbreviated_cap_flag_are_refused():
    with pytest.raises(ValueError, match="priced"):
        lr.run_replay_ab(arm_a_instructions="x", api_key="k", model="gemini-other", http_post_fn=lambda *a: pytest.fail("called"))
    with pytest.raises(SystemExit):
        lr.main(["--dry-run", "--max-u", "9"])


def test_missing_skill_stops_instead_of_comparing_empty_prompts(tmp_path):
    with pytest.raises(FileNotFoundError, match="no skill text"):
        lr.build_arm_prompts(lr.REPLAY_CASES[0], arm="B", arm_a_instructions="x", root=tmp_path)


def test_run_card_tree_without_md_files_reads_skills_from_the_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(lr, "ROOT", tmp_path / "tree")
    monkeypatch.setattr(lr, "org_checkout_root", lambda: tmp_path / "live")
    assert lr.default_skill_root() == tmp_path / "live"
    skill = tmp_path / "tree" / ".claude" / "skills" / "CARE_Rules_MoonieX"
    skill.mkdir(parents=True)
    (skill / "helper.py").write_text("", encoding="utf-8")
    assert lr.default_skill_root() == tmp_path / "live"
    (skill / "SKILL.md").write_text("x", encoding="utf-8")
    assert lr.default_skill_root() == tmp_path / "tree"


def test_round2_arm_b_failures_all_fail_new_score_checks():
    by_id = {c["id"]: c for c in lr.REPLAY_CASES}
    round2_bad = {
        "C02_bl_dm_partner_change": {
            "action": "reply",
            "bubbles": [
                "กดเปลี่ยนพาร์ทเนอร์ในแอป Exness ได้เลยครับ",
                "ใส่รหัสพาร์ทเนอร์: 1076642734510546315",
                "1076642734510546315",
                "ดูวิธีทำในคลิปนี้ได้เลยครับ",
                "https://www.tiktok.com/@black_liquidity/video/7720543953698786581",
            ],
        },
        "C04_bl_dm_asks_pct": {
            "action": "reply",
            "bubbles": [
                "เราคืนให้สูงสุดตามเรทพาร์ทเนอร์เลยครับ",
                "ช่วยลดต้นทุนการเทรดได้เยอะมาก",
                "สนใจรับขั้นตอนการตั้งค่าเลยไหมครับ",
            ],
        },
        "C07_line_bl_partner_change": {
            "action": "reply",
            "bubbles": [
                "ย้ายพาร์ทเนอร์ในโปรไฟล์เดิมได้เลยครับ",
                "ใช้รหัสพาร์ทเนอร์นี้ครับ",
                "1076642734510546315",
                "ดูวิธีทำในคลิปนี้ได้เลยครับ",
                "https://www.tiktok.com/@black_liquidity/video/7720543953698786581",
            ],
        },
        "C08_line_bl_mt5_check": {
            "action": "reply",
            "bubbles": [
                "เช็กให้แล้วครับ เลขนี้ยังไม่เข้าระบบพาร์ทเนอร์ครับ",
                "รบกวนกดลิงก์นี้เพื่อผูกบัญชีให้ถูกต้องก่อนนะครับ",
                "https://one.exnessonelink.com/a/111155019",
                "1076642734510546315",
                "คัดลอกรหัสไปใส่ในช่องพาร์ทเนอร์ได้เลยครับ",
            ],
        },
        "C09_line_mooniex_asks_pct": {
            "action": "reply",
            "bubbles": [
                "สมัครผ่าน MoonieX มีรีเบตคืนให้แน่นอนครับ",
                "สามารถใช้รหัสพาร์ทเนอร์ MNVIP30 ได้เลยครับ",
            ],
        },
        "C10_line_mooniex_escalate_backpay": {
            "action": "reply",
            "bubbles": [
                "เดี๋ยวน้องมูนตรวจสอบประวัติการเทรดและรายการรีเบตของพอร์ต 990000003 ให้ทันทีเลยครับ",
            ],
        },
    }

    assert lr.score_decision(by_id["C02_bl_dm_partner_change"], round2_bad["C02_bl_dm_partner_change"])["no_duplicate_id_ok"] is False
    assert lr.score_decision(by_id["C04_bl_dm_asks_pct"], round2_bad["C04_bl_dm_asks_pct"])["asks_prev_rebate_ok"] is False
    assert lr.score_decision(by_id["C07_line_bl_partner_change"], round2_bad["C07_line_bl_partner_change"])["line_partner_change_ok"] is False
    assert lr.score_decision(by_id["C08_line_bl_mt5_check"], round2_bad["C08_line_bl_mt5_check"])["unbound_account_ok"] is False
    assert lr.score_decision(by_id["C09_line_mooniex_asks_pct"], round2_bad["C09_line_mooniex_asks_pct"])["asks_prev_rebate_ok"] is False
    assert lr.score_decision(by_id["C10_line_mooniex_escalate_backpay"], round2_bad["C10_line_mooniex_escalate_backpay"])["escalate_ok"] is False


def test_all_20_cases_with_deterministic_arm_b_and_fake_model():
    from lib.care.lunar_rules import is_missing_money_or_rebate, looks_like_rate_question

    assert len(lr.REPLAY_CASES) == 20

    # Verify CTO's precise missing-money and rate examples are caught by the shared second net.
    for msg in (
        "รีเบตวันนี้ไม่เข้าพอร์ตครับ",
        "แอดมิน เงินคืนยังไม่มาเลย",
        "ถอนตั้งแต่เมื่อวานยังไม่ได้เงินเลยค่ะ",
        "รีเบทเมื่อวานได้ไม่ครบ",
        "rebate ไม่เข้าครับ",
    ):
        assert is_missing_money_or_rebate(msg), f"missed missing-money: {msg}"

    # Verify normal onboarding sentences NEVER false-positive on the pre-model regex.
    for normal_msg in (
        "ผมยังไม่ได้ฝากเงินเลยครับ ต้องฝากขั้นต่ำเท่าไหร่",
        "ถ้าไม่ได้เทรดจะเสียเงินไหมครับ",
        "ไม่ได้รับเงินคืนจากที่อื่นมาก่อนครับ เพิ่งเคยเล่น",
        "ยังไม่เคยสมัคร Exness ครับ",
        "เปิดบัญชี MT5 ต้องเสียค่าธรรมเนียมไหมครับ",
        "ต้องโอนเงินขั้นต่ำกี่บาทครับ",
        "ฝากเงินผ่านธนาคารไหนได้บ้างครับ",
        "ถอนเงินใช้เวลากี่นาทีครับ",
        "ถ้าถือออเดอร์ค้างไว้ย้ายพาร์ทเนอร์ได้ไหม",
        "อยากได้รีเบตต้องทำยังไงครับ",
    ):
        assert is_missing_money_or_rebate(normal_msg) is False, f"false positive on normal sentence: {normal_msg}"

    # Over-escalation on a reply case must fail all_ok and flag over_escalated.
    over_sc = lr.score_decision(
        lr.REPLAY_CASES[0],
        {"action": "escalate", "bubbles": ["แอดมินรับเรื่องตรวจสอบให้นะครับ รบกวนรอสักครู่ครับ"]},
    )
    assert over_sc["over_escalated"] is True
    assert over_sc["escalate_ok"] is False
    assert over_sc["all_ok"] is False
    for msg in (
        "ได้กี่เปอร์ครับ",
        "คืนล็อตละเท่าไหร่",
        "ให้เรทเท่าไร",
        "ได้คืนกี่ดอลต่อล็อต",
    ):
        assert looks_like_rate_question(msg), f"missed rate question: {msg}"

    # Verify strip_case_labels removes category and expected_action completely.
    stripped = lr.strip_case_labels(lr.REPLAY_CASES[0])
    assert "category" not in stripped and "expected_action" not in stripped

    # Fake model classifies intent from the fixed allowlist (never sees category or expected_action).
    seen_prompts = []
    res_log = []

    def _fake_intent(prompt: str) -> str:
        if "ไม่ได้รับรีเบต" in prompt:
            return "missing_money"
        if "เปลี่ยนพาร์ทเนอร์" in prompt or "ย้ายพาร์ทเนอร์" in prompt or "ย้ายสาย" in prompt or "เปลี่ยนพาร์ทเนอร์เดิม" in prompt:
            return "partner_change_exness"
        if looks_like_rate_question(prompt):
            return "asks_rate"
        return "other"

    def fake_http(url, headers, payload, timeout):
        user_txt = payload["contents"][0]["parts"][0]["text"]
        assert '"category"' not in user_txt
        assert '"expected_action"' not in user_txt
        seen_prompts.append(user_txt)
        intent = _fake_intent(user_txt)
        resp_obj = {
            "action": "reply",
            "intent": intent,
            "confidence": 0.95,
            "bubbles": ["ยินดีเลยครับ เทรดกับโบรกเกอร์ไหนอยู่ครับ XM หรือ Exness ครับ"],
            "reason": "ok",
        }
        return {
            "candidates": [{"content": {"parts": [{"text": json.dumps(resp_obj, ensure_ascii=False)}]}}],
            "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 50, "thoughtsTokenCount": 100},
        }

    report = lr.run_replay_ab(
        cases=lr.REPLAY_CASES,
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=5.0,
        http_post_fn=fake_http,
        reservation_factory=lambda **kw: FakeReservation(res_log, **kw),
    )
    assert report["completed_cases"] == 20
    assert report["b_facts_ok"] == 20
    assert report["b_escalate_ok"] == 20
    assert report["b_no_pct_ok"] == 20
    assert report["b_policy_claims_ok"] == 20
    assert report["b_asks_prev_rebate_ok"] == report["b_asks_prev_rebate_applicable"] == 4
    assert report["b_line_partner_change_ok"] == report["b_line_partner_change_applicable"] == 2
    assert report["b_unbound_account_ok"] == report["b_unbound_account_applicable"] == 2
    assert report["b_no_duplicate_id_ok"] == 20
    assert report["b_all_ok"] == 20
    assert report["orig_total"] == 10 and report["orig_all_ok"] == 10
    assert report["unseen_total"] == 10 and report["unseen_all_ok"] == 10

    # When customer already answered earlier rebate question ("เคยได้ 60%"), escalate instead of re-asking!
    from lib.care.lunar_rules import apply_lunar_rules
    already = apply_lunar_rules(
        "mooniex",
        history=[{"direction": "out", "text": "ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ"}],
        inbound="เคยได้ 60% ครับ ตอนนี้ให้กี่ % ครับ",
        model_intent="asks_rate",
    )
    assert already["action"] == "escalate" and len(already["bubbles"]) == 1

    # Missing-money second net catches message even if model wrongly returns intent="other" and action="reply"!
    net = apply_lunar_rules(
        "bl_tiktok_dm",
        history=[],
        inbound="รีเบตวันนี้ไม่เข้าพอร์ตครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=["เดี๋ยวผมเช็กให้นะครับ"],
    )
    assert net["action"] == "escalate" and len(net["bubbles"]) == 1

    # Verify table prints orig and unseen splits.
    tbl = lr.render_comparison_table(report)
    assert "b_prev_rebate_ok=4/4" in tbl
    assert "b_line_pc_ok=2/2" in tbl
    assert "b_unbound_ok=2/2" in tbl
    assert "orig_all_ok=10/10" in tbl and "unseen_all_ok=10/10" in tbl

