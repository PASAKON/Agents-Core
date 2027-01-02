"""Offline unit tests for MoonieX LuNar Agent multi-turn reply engine (tools.bl_dm.lunar).

All fixtures use synthetic handles and synthetic conversation payloads — zero real customer PII,
zero network calls, zero browser connections.
"""
from __future__ import annotations

import json

from tools.bl_dm.lunar import (
    clean_bubble_text,
    count_questions,
    plan_lunar_followup,
    plan_lunar_turn,
    validate_lunar_bubbles,
    validate_lunar_reply,
)

SYNTH_PRIVATE_VARS = {
    "xm_rebate_code": "SYNTH_REBATE",
    "xm_vip_new_code": "SYNTH_VIP_NEW",
    "xm_vip_existing_code": "SYNTH_VIP_OLD",
    "xm_link": "https://example.invalid/xm-signup",
    "exness_link": "https://example.invalid/exness-signup",
    "exness_partner_id": "999888777666",
    "vip_link": "https://example.invalid/vip-group",
    "line_oa_link": "https://line.me/R/ti/p/@mooniex",
}


def _assert_clean_lunar_reply(reply: str) -> None:
    violations = validate_lunar_reply(reply)
    assert violations == [], f"LuNar reply failed validation ({violations}): {reply!r}"


def test_stage1_and_stage2_multi_turn_xm_existing_account_reaches_stage3b() -> None:
    """When prior turns already qualified broker=XM and has_account=yes, LuNar sends Stage 3B
    additional-account steps with the rebate code (no re-asking, no new email required)."""
    history = [
        {"side": "peer", "text": "ขอโบรกที่ให้ rebate เยอะหน่อยครับ"},
        {"side": "peer", "text": "ขอรีเบทxm"},
        {"side": "self", "text": "สวัสดีครับ"},
        {"side": "self", "text": "ยินดีครับปกติเคยได้รับรีเบทจาก โบรคไหนมาก่อนไหมครับ"},
        {"side": "peer", "text": "ยังครับไม่เคยขอ"},
        {"side": "self", "text": "ได้ครับ"},
        {"side": "self", "text": "มีบัญชี XM อยู่แล้วไหมครับ"},
        {"side": "peer", "text": "มีอยู่แล้วครับ"},
    ]
    decision = plan_lunar_turn(history, private_vars=SYNTH_PRIVATE_VARS)
    assert decision.action == "reply"
    assert decision.stage == "stage3b_xm_existing_additional_account"
    assert decision.broker == "xm"
    assert "เปิดบัญชีจริงเพิ่ม" in decision.reply_text
    assert decision.reply_text.splitlines()[-1] == "SYNTH_REBATE"
    assert "MT5" in decision.reply_text
    _assert_clean_lunar_reply(decision.reply_text)


def test_exness_already_trading_asks_migrate_vs_new_first_stage3a1() -> None:
    """Customer states they already trade Exness and never got rebate -> Stage 3A.1 asks
    migrate-vs-new preference first (1 short question, no link dump)."""
    history = [
        {"side": "peer", "text": "เทรดexnessไม่เคยได้รับรีเบทครับ"},
    ]
    decision = plan_lunar_turn(history, private_vars=SYNTH_PRIVATE_VARS)
    assert decision.action == "reply"
    assert decision.stage == "stage3a_exness_ask_migrate_vs_new"
    assert decision.broker == "exness"
    assert "ย้ายพาร์ทเนอร์" in decision.reply_text
    assert "อีเมลใหม่" in decision.reply_text
    assert "https://" not in decision.reply_text
    assert count_questions(decision.reply_text) == 1
    _assert_clean_lunar_reply(decision.reply_text)


def test_exness_stage2_then_migrate_then_mt5_verify_full_5_turn_journey() -> None:
    """Full 5-turn Exness journey (CEO 3-5 turn rapport flow):
    Turn 1: asks how to get Exness spread cashback -> Stage 1B asks rebate history ('เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ').
    Turn 2: says 'ยังไม่เคยครับ' -> Stage 2 gives warm reassurance + asks existing-vs-new.
    Turn 3: says 'มีครับ' -> Stage 3A.1 asks migrate vs new email.
    Turn 4: picks 'ย้ายพาร์ทเนอร์ครับ' -> Stage 3A.2a sends Change Partner steps + Partner ID.
    Turn 5: sends MT5 ID '12345678' -> Stage 5 confirms verified when Partner API returns True.
    """
    t1 = [{"side": "peer", "text": "ขอคืนค่าเสปรดจาก exness ยังไงครับ"}]
    d1_q2 = plan_lunar_turn(t1, private_vars=SYNTH_PRIVATE_VARS)
    assert d1_q2.stage == "stage1b_qualify_rebate_history"
    assert "เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ" in d1_q2.reply_text
    assert "https://" not in d1_q2.reply_text
    _assert_clean_lunar_reply(d1_q2.reply_text)

    t1b = t1 + [{"side": "self", "text": d1_q2.reply_text}, {"side": "peer", "text": "ยังไม่เคยครับ"}]
    d1 = plan_lunar_turn(t1b, private_vars=SYNTH_PRIVATE_VARS)
    assert d1.stage == "stage2_qualify_existing_account"
    assert "ได้ครับ เดี๋ยวผมช่วยดูให้ครับ" in d1.reply_text
    assert "มีบัญชี Exness อยู่แล้ว หรือยังไม่มีบัญชีครับ" in d1.reply_text
    assert "https://" not in d1.reply_text
    _assert_clean_lunar_reply(d1.reply_text)

    t2 = t1b + [{"side": "self", "text": d1.reply_text}, {"side": "peer", "text": "มีครับ"}]
    d2 = plan_lunar_turn(t2, private_vars=SYNTH_PRIVATE_VARS)
    assert d2.stage == "stage3a_exness_ask_migrate_vs_new"
    _assert_clean_lunar_reply(d2.reply_text)

    t3 = t2 + [{"side": "self", "text": d2.reply_text}, {"side": "peer", "text": "สะดวกย้ายพาร์ทเนอร์ครับ"}]
    d3 = plan_lunar_turn(t3, private_vars=SYNTH_PRIVATE_VARS)
    assert d3.stage == "stage3a_exness_migrate_steps"
    assert "เปลี่ยน Partner" in d3.reply_text
    assert d3.reply_text.splitlines()[-1] == "999888777666"
    assert "https://" not in d3.reply_text
    assert len(d3.reply_text.splitlines()) == 4
    _assert_clean_lunar_reply(d3.reply_text)

    t4 = t3 + [
        {"side": "self", "text": d3.reply_text},
        {"side": "peer", "text": "เปิดบัญชีใหม่เสร็จแล้วครับ เลข 12345678"},
    ]
    d4_ok = plan_lunar_turn(
        t4,
        private_vars=SYNTH_PRIVATE_VARS,
        mt5_verifier=lambda broker, acct: (broker == "exness" and acct == "12345678"),
    )
    assert d4_ok.stage == "stage5_verified_confirmed"
    assert "12345678" in d4_ok.reply_text
    _assert_clean_lunar_reply(d4_ok.reply_text)

    d4_fail = plan_lunar_turn(
        t4,
        private_vars=SYNTH_PRIVATE_VARS,
        mt5_verifier=lambda broker, acct: False,
    )
    assert d4_fail.stage == "stage4_verify_not_found"
    assert "ยังไม่พบ" in d4_fail.reply_text
    _assert_clean_lunar_reply(d4_fail.reply_text)


def test_shared_clip_plus_text_is_not_blocked_as_media_only() -> None:
    """Sharing a clip or unsupported card followed by 'คืนสเปรดยังไงครับ' + 'Xm' enters Q2 rebate history."""
    history = [
        {
            "side": "peer",
            "text": "",
            "hasVid": True,
            "rawText": "Shared video caption",
        },
        {"side": "peer", "text": "คืนสเปรดยังไงครับ"},
        {"side": "peer", "text": "Xm"},
    ]
    decision = plan_lunar_turn(history, private_vars=SYNTH_PRIVATE_VARS)
    assert decision.action == "reply"
    assert decision.stage == "stage1b_qualify_rebate_history"
    assert decision.broker == "xm"
    assert "เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ" in decision.reply_text
    _assert_clean_lunar_reply(decision.reply_text)


def test_unsupported_placeholder_plus_broker_name_qualifies_stage1b() -> None:
    history = [
        {
            "side": "peer",
            "text": "[This message type isn’t supported. Download TikTok app to view this message.]",
        },
        {"side": "peer", "text": "Exnessครับ"},
    ]
    decision = plan_lunar_turn(history, private_vars=SYNTH_PRIVATE_VARS)
    assert decision.action == "reply"
    assert decision.stage == "stage1b_qualify_rebate_history"
    assert decision.broker == "exness"
    _assert_clean_lunar_reply(decision.reply_text)


def test_unrelated_shared_video_with_no_typed_text_is_needs_human() -> None:
    history = [
        {
            "side": "peer",
            "text": "",
            "rawText": "[This message type isn’t supported. Download TikTok app to view this message.]",
        },
        {
            "side": "peer",
            "text": "",
            "hasVid": True,
            "rawText": "태온 TAEON",
        },
    ]
    decision = plan_lunar_turn(history, private_vars=SYNTH_PRIVATE_VARS)
    assert decision.action == "needs_human"
    assert decision.stage == "media_only"
    assert decision.reply_text == ""


def test_xm_code_routing_distinguishes_rebate_vs_vip_new_vs_vip_existing() -> None:
    # 1. Brand new VIP-only user -> SYNTH_VIP_NEW (MOONIEX)
    vip_new = [
        {"side": "peer", "text": "อยากเข้ากลุ่ม VIP ครับ ยังไม่มีบัญชี XM เลย"},
    ]
    d_vip_new = plan_lunar_turn(vip_new, private_vars=SYNTH_PRIVATE_VARS)
    assert d_vip_new.stage == "stage3c_xm_new_registration"
    assert "SYNTH_VIP_NEW" in d_vip_new.reply_text
    _assert_clean_lunar_reply(d_vip_new.reply_text)

    # 2. Existing XM VIP-only user -> SYNTH_VIP_OLD (MNVIP30)
    vip_old = [
        {"side": "peer", "text": "ขอเข้ากลุ่ม VIP ครับ ใช้ XM อยู่แล้ว"},
    ]
    d_vip_old = plan_lunar_turn(vip_old, private_vars=SYNTH_PRIVATE_VARS)
    assert d_vip_old.stage == "stage3b_xm_existing_additional_account"
    assert "SYNTH_VIP_OLD" in d_vip_old.reply_text
    _assert_clean_lunar_reply(d_vip_old.reply_text)

    # 3. Brand new XM Rebate user -> SYNTH_REBATE (MNFUNDS)
    reb_new = [
        {"side": "peer", "text": "อยากรับรีเบต XM ครับ ยังไม่มีบัญชีเลย"},
    ]
    d_reb_new = plan_lunar_turn(reb_new, private_vars=SYNTH_PRIVATE_VARS)
    assert d_reb_new.stage == "stage3c_xm_new_registration"
    assert "SYNTH_REBATE" in d_reb_new.reply_text
    _assert_clean_lunar_reply(d_reb_new.reply_text)


def test_bare_mt5_id_without_broker_asks_which_broker_first() -> None:
    d = plan_lunar_turn([{"side": "peer", "text": "88776655"}], private_vars=SYNTH_PRIVATE_VARS)
    assert d.stage == "stage4_ask_broker_for_mt5"
    assert "88776655" in d.reply_text
    assert "XM หรือ Exness" in d.reply_text
    _assert_clean_lunar_reply(d.reply_text)


def test_tiktok_image_fallback_redirects_to_line_oa_or_typed_bl_fallback() -> None:
    d = plan_lunar_turn(
        [{"side": "peer", "text": "ส่งรูปแคปหน้าจอให้ดูทางนี้ได้ไหมครับ"}],
        private_vars=SYNTH_PRIVATE_VARS,
    )
    assert d.stage == "tiktok_image_fallback"
    assert "@484hmkqs" in d.reply_text
    assert "https://" not in d.reply_text
    assert "mooniex" not in d.reply_text.lower()
    _assert_clean_lunar_reply(d.reply_text)

    bl_vars = {**SYNTH_PRIVATE_VARS, "line_oa_link": "", "link_delivery_mode": "bio_link"}
    d_bl = plan_lunar_turn(
        [{"side": "peer", "text": "ส่งรูปแคปหน้าจอให้ดูทางนี้ได้ไหมครับ"}],
        private_vars=bl_vars,
    )
    assert "mooniex" not in d_bl.reply_text.lower()
    assert "Black Liquidity" in d_bl.reply_text
    _assert_clean_lunar_reply(d_bl.reply_text)

    d_id = plan_lunar_turn([{"side": "peer", "text": "คุณคือใครครับ"}], private_vars=bl_vars)
    assert "mooniex" not in d_id.reply_text.lower()
    assert "Black Liquidity" in d_id.reply_text
    _assert_clean_lunar_reply(d_id.reply_text)


def test_colliding_intents_disambiguates_in_one_question() -> None:
    d = plan_lunar_turn(
        [{"side": "peer", "text": "อยากเข้ากลุ่ม VIP แล้วก็ขอรีเบตด้วยครับ"}],
        private_vars=SYNTH_PRIVATE_VARS,
    )
    assert d.stage == "stage0_intent_disambig"
    assert count_questions(d.reply_text) == 1
    _assert_clean_lunar_reply(d.reply_text)


def test_last_turn_out_never_double_replies() -> None:
    d = plan_lunar_turn(
        [
            {"side": "peer", "text": "ขอรีเบต Exness ครับ"},
            {"side": "self", "text": "ตอนนี้มีบัญชี Exness อยู่แล้ว หรือยังไม่มีบัญชีครับ"},
        ],
        private_vars=SYNTH_PRIVATE_VARS,
    )
    assert d.action == "skip"
    assert d.stage == "awaiting_peer"


def test_validator_rejects_emojis_banned_glyphs_foreign_script_and_multi_questions() -> None:
    assert "contains_emoji" in validate_lunar_reply("สวัสดีครับ 😊")
    assert any(v.startswith("banned_glyph:") for v in validate_lunar_reply("สวัสดีครับ — ยินดีครับ"))
    assert "foreign_script_leak" in validate_lunar_reply("สวัสดีครับ 쉽게")
    assert "leaked_nickname:เปียว" in validate_lunar_reply("เดี๋ยวเปียวดูให้ครับ")
    assert "broker_platform_confusion" in validate_lunar_reply("โบรกเกอร์คือ MT5 ครับ")
    assert any(
        v.startswith("too_many_questions:")
        for v in validate_lunar_reply("เคยเทรดไหมครับ แล้วตอนนี้ใช้โบรกไหนครับ")
    )
    # Turn-1 single broker-choice question ('โบรกไหน / XM หรือ Exness') must NOT false-positive as 2 questions
    assert count_questions("ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ?") == 1
    assert count_questions("ตอนนี้เทรดใช้โบรกไหนอยู่ครับ ใช้ XM หรือ Exness มั้ยครับ") == 1
    assert validate_lunar_reply("ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ") == []
    assert validate_lunar_reply("สนใจขอรับรีเบตใช่ไหมครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ") == []
    assert clean_bubble_text("[This message type isn’t supported. Download TikTok app]") == ""


def test_cli_defense_test_and_run_defense_with_lunar_engine(tmp_path) -> None:
    """CLI `defense-test --engine lunar` and `run_defense(..., engine='lunar')` run the multi-turn
    LuNar engine and record stage-qualified replies in the ledger."""
    import json
    import yaml
    from tools.bl_dm import cli
    from tools.bl_dm.browser import DmMessage, ThreadState
    from tools.bl_dm.intent import load_config
    from tools.bl_dm.ledger import DMLedger

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "private.yaml").write_text(
        yaml.safe_dump(SYNTH_PRIVATE_VARS, allow_unicode=True),
        encoding="utf-8",
    )

    class _FakeLunarBrowser:
        dry_run = True

        def read_conversation(self, conv_id: str, *, allow_unread: bool = False, folder: str = "auto") -> ThreadState:
            if "xm_multi" in conv_id:
                return ThreadState(
                    handle="synth_xm_peer",
                    exists=True,
                    conv_id=conv_id,
                    folder="inbox",
                    messages=(
                        DmMessage(direction="in", kind="text", text="ขอรีเบทxm"),
                        DmMessage(direction="out", kind="text", text="มีบัญชี XM อยู่แล้วไหมครับ"),
                        DmMessage(direction="in", kind="text", text="มีอยู่แล้วครับ"),
                    ),
                )
            if "exness_new_req" in conv_id:
                return ThreadState(
                    handle="synth_exness_peer",
                    exists=True,
                    conv_id=conv_id,
                    folder="requests",
                    messages=(
                        DmMessage(direction="in", kind="text", text="ขอคืนค่าเสปรดจาก exness ยังไงครับ"),
                    ),
                )
            return ThreadState(
                handle="synth_media_peer",
                exists=True,
                conv_id=conv_id,
                folder="requests",
                messages=(
                    DmMessage(direction="in", kind="video", text=""),
                ),
            )

    cfg = load_config()
    with DMLedger(state_dir) as ledger:
        out = cli.run_defense(
            [],
            ledger=ledger,
            config=cfg,
            browser=_FakeLunarBrowser(),  # type: ignore[arg-type]
            private_vars=SYNTH_PRIVATE_VARS,
            live=False,
            allow_unread=True,
            engine="lunar",
            conv_targets=[
                {"conv_id": "0:1:xm_multi:self", "folder": "inbox", "unread": True},
                {"conv_id": "0:1:exness_new_req:self", "folder": "requests", "unread": True},
                {"conv_id": "0:1:media_only:self", "folder": "requests", "unread": True},
            ],
        )

    assert out["engine"] == "lunar"
    by_cid = {h["conv_id"]: h for h in out["handled"]}
    assert by_cid["0:1:xm_multi:self"]["action"] == "would_reply"
    assert by_cid["0:1:xm_multi:self"]["reply_kind"] == "stage3b_xm_existing_additional_account"
    assert "SYNTH_REBATE" in by_cid["0:1:xm_multi:self"]["first_message_text"]

    assert by_cid["0:1:exness_new_req:self"]["action"] == "would_reply"
    assert by_cid["0:1:exness_new_req:self"]["reply_kind"] == "stage1b_qualify_rebate_history"
    assert "เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ" in by_cid["0:1:exness_new_req:self"]["first_message_text"]

    assert by_cid["0:1:media_only:self"]["action"] == "would_reply"
    assert by_cid["0:1:media_only:self"]["reply_kind"] == "shared_video_safety_buffer"
    assert "ขอบคุณสำหรับวิดีโอนะครับ" in by_cid["0:1:media_only:self"]["first_message_text"]

    # Also exercise `cli.main(["defense-test", "--engine", "lunar", ...])`
    rc = cli.main(["defense-test", "--engine", "--state-dir", str(state_dir)]) if False else cli.main(
        ["defense-test", "--engine", "lunar", "--state-dir", str(state_dir), "เทรดexnessไม่เคยได้รับรีเบทครับ"]
    )
    assert rc == 0
    _ = json  # keep import clean


def test_b2b_broker_sales_pitch_escalates_to_needs_human_without_retail_pitch() -> None:
    for msg in (
        "สวัสดีครับ เป็นเซลจากโบรค อยากนำเสนอค่าสเปรดกับรีเบทของโบรคเราให้พิจารณาครับ",
        "สวัสดีครับอยากติดต่อเรื่องโบรกครับ",
    ):
        d = plan_lunar_turn([{"side": "peer", "text": msg}], private_vars=SYNTH_PRIVATE_VARS)
        assert d.action == "needs_human"
        assert d.stage == "escalate_human"
        assert d.reply_text == ""


def test_exness_partner_link_and_bio_link_zero_url_in_dm_mode() -> None:
    pvars_partner_link = {
        **SYNTH_PRIVATE_VARS,
        "exness_partner_link": "https://example.invalid/a/111155019",
    }
    mig_hist = [
        {"side": "peer", "text": "เทรดexnessไม่เคยได้รับรีเบทครับ"},
        {"side": "self", "text": "สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"},
        {"side": "peer", "text": "ย้ายพาร์ทเนอร์ครับ"},
    ]
    d_direct = plan_lunar_turn(mig_hist, private_vars=pvars_partner_link)
    assert d_direct.stage == "stage3a_exness_migrate_steps"
    assert "https://" not in d_direct.reply_text
    assert "เปลี่ยน Partner" in d_direct.reply_text
    assert d_direct.reply_text.splitlines()[-1] == "999888777666"
    _assert_clean_lunar_reply(d_direct.reply_text)

    # Bio-link mode: ZERO https:// URLs inside TikTok DM!
    pvars_bio = {
        **pvars_partner_link,
        "xm_rebate_code": "898DY",
        "link_delivery_mode": "bio_link",
    }
    d_bio_mig = plan_lunar_turn(mig_hist, private_vars=pvars_bio)
    assert "https://" not in d_bio_mig.reply_text
    assert "เปลี่ยน Partner" in d_bio_mig.reply_text
    assert d_bio_mig.reply_text.splitlines()[-1] == "999888777666"
    _assert_clean_lunar_reply(d_bio_mig.reply_text)

    d_bio_xm_new = plan_lunar_turn(
        [{"side": "peer", "text": "อยากรับรีเบต XM ครับ ยังไม่มีบัญชีเลย"}],
        private_vars=pvars_bio,
    )
    assert "https://" not in d_bio_xm_new.reply_text
    assert d_bio_xm_new.reply_text.splitlines()[-1] == "898DY"
    _assert_clean_lunar_reply(d_bio_xm_new.reply_text)

    d_bio_ex_new = plan_lunar_turn(
        [{"side": "peer", "text": "ขอคืนสเปรด Exness ครับ ยังไม่มีบัญชีครับ"}],
        private_vars=pvars_bio,
    )
    assert "https://" not in d_bio_ex_new.reply_text
    assert "โปรไฟล์ช่อง" in d_bio_ex_new.reply_text
    _assert_clean_lunar_reply(d_bio_ex_new.reply_text)


def test_xm_3_to_5_turn_rapport_plus_pinned_tutorial_video_and_standalone_code_bubble() -> None:
    pvars = {
        **SYNTH_PRIVATE_VARS,
        "xm_rebate_code": "898DY",
        "link_delivery_mode": "bio_link",
        "xm_existing_video_url": "https://www.tiktok.com/@black_liquidity/video/7720336115638652181",
        "xm_payout_video_url": "https://www.tiktok.com/@black_liquidity/video/7720301193716616468",
    }
    # Turn 1: Q1 Broker
    h1 = [{"side": "peer", "text": "สนใจรับเงินคืนสเปรดครับ"}]
    d1 = plan_lunar_turn(h1, private_vars=pvars)
    assert d1.stage == "stage1_identify_broker"
    _assert_clean_lunar_reply(d1.reply_text)

    # Turn 2: Q2 Rebate History
    h2 = h1 + [{"side": "self", "text": d1.reply_text}, {"side": "peer", "text": "ใช้ XM ครับ"}]
    d2 = plan_lunar_turn(h2, private_vars=pvars)
    assert d2.stage == "stage1b_qualify_rebate_history"
    assert "เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ" in d2.reply_text
    _assert_clean_lunar_reply(d2.reply_text)

    # Turn 3: Q3 Warm Reassurance + Existing Account
    h3 = h2 + [{"side": "self", "text": d2.reply_text}, {"side": "peer", "text": "ยังไม่เคยครับ"}]
    d3 = plan_lunar_turn(h3, private_vars=pvars)
    assert d3.stage == "stage2_qualify_existing_account"
    assert "ได้ครับ เดี๋ยวผมช่วยดูให้ครับ" in d3.reply_text
    _assert_clean_lunar_reply(d3.reply_text)

    # Turn 4 (bio_link mode): ZERO https:// URLs (safe for non-mutual 0-Follow DMs) ->
    # references pinned tutorial clip title + standalone '898DY' bubble!
    h4 = h3 + [{"side": "self", "text": d3.reply_text}, {"side": "peer", "text": "มีบัญชีอยู่แล้วครับ"}]
    d4 = plan_lunar_turn(h4, private_vars=pvars)
    assert d4.stage == "stage3b_xm_existing_additional_account"
    assert "https://" not in d4.reply_text
    bubbles = d4.reply_text.splitlines()
    assert bubbles == [
        "ดูคลิปปักหมุดหน้าช่องเรื่อง เปิดพอร์ตเพิ่ม รับเงินคืนรีเบต ได้เลยครับ ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ",
        "898DY",
    ]
    _assert_clean_lunar_reply(d4.reply_text)

    # Even when link_delivery_mode == 'direct_link', TikTok DM anti-ban forbids ALL URLs/domains!
    pvars_direct = {**pvars, "link_delivery_mode": "direct_link"}
    d4_direct = plan_lunar_turn(h4, private_vars=pvars_direct)
    assert "https://" not in d4_direct.reply_text
    assert "เปิดบัญชีจริงเพิ่ม" in d4_direct.reply_text.splitlines()[0]
    assert d4_direct.reply_text.splitlines()[-1] == "898DY"
    _assert_clean_lunar_reply(d4_direct.reply_text)

    # Follow-up: Payout / MyWallet transfer (bio_link mode -> zero https://, references clip title)
    h5 = h4 + [{"side": "self", "text": d4.reply_text}, {"side": "peer", "text": "จ่ายรีเบตยังไงครับ"}]
    d5 = plan_lunar_turn(h5, private_vars=pvars)
    assert d5.stage == "kb_payout_channel"
    assert "https://" not in d5.reply_text
    assert "วิธีโอนเงินคืน เข้าพอร์ต MT5" in d5.reply_text
    _assert_clean_lunar_reply(d5.reply_text)


def test_lunar_24h_and_47h_auto_followup_max_2_and_peer_reply_suppression(tmp_path) -> None:
    from datetime import datetime, timezone
    from tools.bl_dm.browser import BlDmBrowser, DmMessage, ThreadState
    from tools.bl_dm.cli import run_followup
    from tools.bl_dm.ledger import DMLedger

    history_waiting_on_peer = [
        {"side": "peer", "text": "สนใจรับเงินคืนสเปรดครับ"},
        {"side": "self", "text": "สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"},
    ]

    # Under 24h -> wait
    assert plan_lunar_followup(history_waiting_on_peer, followup_count=0, elapsed_hours=12.0).action == "skip"
    # At +24h -> Follow-up #1
    fu1 = plan_lunar_followup(history_waiting_on_peer, followup_count=0, elapsed_hours=24.5)
    assert fu1.action == "reply"
    assert fu1.stage == "followup_24h"
    assert "https://" not in fu1.reply_text
    _assert_clean_lunar_reply(fu1.reply_text)

    # Between 24h and 47h after Follow-up #1 -> wait
    assert plan_lunar_followup(history_waiting_on_peer, followup_count=1, elapsed_hours=30.0).action == "skip"
    # At +47h (before TikTok's 48h window closes) -> Follow-up #2
    fu2 = plan_lunar_followup(history_waiting_on_peer, followup_count=1, elapsed_hours=47.2)
    assert fu2.action == "reply"
    assert fu2.stage == "followup_48h"
    assert "https://" not in fu2.reply_text
    _assert_clean_lunar_reply(fu2.reply_text)

    # At followup_count >= 2 -> permanent stop!
    fu3 = plan_lunar_followup(history_waiting_on_peer, followup_count=2, elapsed_hours=72.0)
    assert fu3.action == "skip"
    assert fu3.stage == "followup_cap_reached"

    # End-to-end ledger + run_followup DOM re-read suppression test
    state_dir = tmp_path / "bl_dm_state"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261217-0000-test\n", encoding="utf-8")

    class _StubFollowupBrowser(BlDmBrowser):
        def __init__(self, dom_messages):
            super().__init__(state_dir=state_dir, dry_run=False, env={"BL_DM_LIVE": "1"})
            self.dom_messages = dom_messages
            self.sent_Payloads = []

        def check_pace(self, **_kw):
            return True, "", 0.0

        def read_conversation(self, conv_id: str, *, allow_unread: bool = False, folder: str = "auto"):
            return ThreadState(handle="synth_trader", conv_id=conv_id, exists=True, messages=self.dom_messages)

        def reply_conversation(self, conv_id: str, text, *, folder: str = "auto"):
            parts = list(text)
            self.sent_Payloads.append((conv_id, parts))
            return {"conv_id": conv_id, "handle": "synth_trader", "parts": parts, "sent_parts": len(parts), "status": "sent"}

    with DMLedger(state_dir) as ledger:
        conv = ledger.upsert_conversation(
            "synth_trader",
            external_id="0:1:100:200",
            intent="rebate",
            broker="xm",
            stage="intent_matched",
            now_iso="2026-12-15T00:00:00Z",
        )
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="synth_trader",
            direction="out",
            mode="defense",
            text="สวัสดีครับ เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ",
            status="sent",
            ts="2026-12-15T00:00:00Z",
        )

        # 1) At +25h with peer still silent -> sends Follow-up #1 (followup_count becomes 1)
        dom_silent = [
            DmMessage(direction="in", kind="text", text="ใช้ XM ครับ"),
            DmMessage(direction="out", kind="text", text="สวัสดีครับ เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ"),
        ]
        b1 = _StubFollowupBrowser(dom_silent)
        res1 = run_followup(
            ledger=ledger,
            config={},
            browser=b1,
            private_vars={},
            live=True,
            now=datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc),
        )
        assert res1["followed_up_count"] == 1
        assert ledger.get_conversation(user_handle="synth_trader")["followup_count"] == 1

        # 2) At +47.5h after Follow-up #1 -> sends Follow-up #2 (followup_count becomes 2)
        b2 = _StubFollowupBrowser(dom_silent)
        res2 = run_followup(
            ledger=ledger,
            config={},
            browser=b2,
            private_vars={},
            live=True,
            now=datetime(2026, 12, 18, 0, 30, tzinfo=timezone.utc),
        )
        assert res2["followed_up_count"] == 1
        assert ledger.get_conversation(user_handle="synth_trader")["followup_count"] == 2

        # 3) At +96h -> candidate list excludes followup_count >= 2 permanently!
        b3 = _StubFollowupBrowser(dom_silent)
        res3 = run_followup(
            ledger=ledger,
            config={},
            browser=b3,
            private_vars={},
            live=True,
            now=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
        )
        assert res3["candidate_count"] == 0
        assert res3["followed_up_count"] == 0

        # 4) If peer replies in live DOM while followup_count == 1 -> suppresses send AND resets followup_count = 0!
        conv2 = ledger.upsert_conversation(
            "synth_replier",
            external_id="0:1:100:201",
            intent="rebate",
            broker="xm",
            stage="intent_matched",
            now_iso="2026-12-15T00:00:00Z",
        )
        ledger.record_message(
            conversation_id=conv2["id"],
            user_handle="synth_replier",
            direction="out",
            mode="defense",
            text="สวัสดีครับ เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ",
            status="sent",
            ts="2026-12-15T00:00:00Z",
        )
        ledger.record_followup("synth_replier", now_iso="2026-12-16T01:00:00Z")
        assert ledger.get_conversation(user_handle="synth_replier")["followup_count"] == 1

        dom_replied = dom_silent + [DmMessage(direction="in", kind="text", text="ยังไม่เคยครับ")]
        b4 = _StubFollowupBrowser(dom_replied)
        res4 = run_followup(
            ledger=ledger,
            config={},
            browser=b4,
            private_vars={},
            live=True,
            now=datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc),
        )
        assert res4["followed_up_count"] == 0
        assert res4["checked"][0]["action"] == "suppressed_peer_replied"
        assert ledger.get_conversation(user_handle="synth_replier")["followup_count"] == 0


def test_draftjs_composer_clears_blocked_bubble_before_standalone_code_bubble(tmp_path) -> None:
    """When TikTok blocks an https:// bubble to a non-mutual follower and leaves it in DraftJS,
    _type_and_send_parts clears DraftJS immediately so the standalone code bubble ('898DY') still sends cleanly."""
    from tools.bl_dm.browser import BlDmBrowser

    class _DraftJsComposer:
        def __init__(self, page):
            self.page = page

        def count(self):
            return 1

        @property
        def last(self):
            return self

        def inner_text(self):
            return self.page.draft_buffer

        def get_attribute(self, _name):
            return None

        def evaluate(self, script: str):
            assert "execCommand" not in script

    class _SendBtn:
        def __init__(self, page):
            self.page = page

        def count(self):
            return 1

        @property
        def last(self):
            return self

        def inner_text(self):
            return "Send"

        def get_attribute(self, _name):
            return "Send"

        def click(self, **_kw):
            # Simulate TikTok Web DM blocking any bubble containing https:// (stays in DraftJS!)
            if "https://" in self.page.draft_buffer:
                return
            self.page.transmitted.append(self.page.draft_buffer)
            self.page.draft_buffer = ""

    class _DraftJsPage:
        url = "https://www.tiktok.com/messages"

        def __init__(self):
            self.draft_buffer = ""
            self.clear_count = 0
            self.selected_all = False
            self.transmitted = []
            self.composer = _DraftJsComposer(self)
            self.send_btn = _SendBtn(self)
            self.keyboard = self

        def insert_text(self, text: str):
            self.draft_buffer += text

        def press(self, key: str):
            if key in ("Control+A", "Meta+A"):
                self.selected_all = True
            elif key == "Backspace" and self.selected_all:
                self.draft_buffer = ""
                self.selected_all = False
                self.clear_count += 1
            else:
                self.selected_all = False

        def wait_for_timeout(self, _ms: int):
            pass

        def locator(self, sel: str):
            if "message-input-area" in sel or "contenteditable" in sel:
                return self.composer
            if "send" in sel and "fail" not in sel:
                return self.send_btn

            class _Empty:
                def count(self):
                    return 0

            return _Empty()

    page = _DraftJsPage()
    driver = BlDmBrowser(page=page, state_dir=tmp_path, dry_run=False, pace=0.0)
    sent = driver._type_and_send_parts(
        page,
        [
            "https://www.tiktok.com/@black_liquidity/video/7720336115638652181\n"
            "ทำตามคลิปนี้ได้เลยครับ\n"
            "898DY"
        ],
    )
    assert sent == 2
    assert driver._last_blocked_bubbles == ["https://www.tiktok.com/@black_liquidity/video/7720336115638652181"]
    assert page.transmitted == ["ทำตามคลิปนี้ได้เลยครับ", "898DY"]
    assert page.draft_buffer == ""


def test_svg_send_dispatch_noop_recovers_via_bbox_click_or_enter(tmp_path) -> None:
    """When `<svg data-e2e='dm-new-send-btn'>` times out on Playwright `.click()` and ignores synthetic
    `dispatchEvent(MouseEvent('click'))`, `_type_and_send_parts` retries via `mouse.click(cx, cy)` on
    `bounding_box()` and then `keyboard.press('Enter')` rather than wiping non-URL text as blocked."""
    from tools.bl_dm.browser import BlDmBrowser

    class _Composer:
        def __init__(self, page):
            self.page = page

        def count(self):
            return 1

        @property
        def last(self):
            return self

        @property
        def first(self):
            return self

        def inner_text(self):
            return self.page.draft_buffer

        def get_attribute(self, _name):
            return ""

        def evaluate(self, script):
            if "delete" in script:
                self.page.draft_buffer = ""

    class _SvgSend:
        def __init__(self, page, *, bbox_works: bool):
            self.page = page
            self.bbox_works = bbox_works

        def count(self):
            return 1

        @property
        def last(self):
            return self

        @property
        def first(self):
            return self

        def inner_text(self):
            return ""

        def get_attribute(self, _name):
            return "dm-new-send-btn"

        def click(self, **_kw):
            raise TimeoutError("SVG hit-test timeout in ?scene=business")

        def evaluate(self, _script):
            # Synthetic MouseEvent('click') on <svg> returns without firing React's send handler
            return True

        def bounding_box(self):
            return {"x": 900.0, "y": 800.0, "width": 28.0, "height": 28.0} if self.bbox_works else None

    class _SceneBusinessPage:
        url = "https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business"

        def __init__(self, *, bbox_works: bool, enter_works: bool):
            self.draft_buffer = ""
            self.transmitted: list[str] = []
            self.mouse_clicks: list[tuple[float, float]] = []
            self.keys_pressed: list[str] = []
            self.bbox_works = bbox_works
            self.enter_works = enter_works
            self.composer = _Composer(self)
            self.send_btn = _SvgSend(self, bbox_works=bbox_works)
            self.keyboard = self
            self.mouse = self

        def insert_text(self, text: str):
            self.draft_buffer += text

        def click(self, x: float, y: float):
            self.mouse_clicks.append((x, y))
            if self.bbox_works and self.draft_buffer:
                self.transmitted.append(self.draft_buffer)
                self.draft_buffer = ""

        def press(self, key: str):
            self.keys_pressed.append(key)
            if key == "Enter" and self.enter_works and self.draft_buffer:
                self.transmitted.append(self.draft_buffer)
                self.draft_buffer = ""

        def wait_for_timeout(self, _ms: int):
            pass

        def locator(self, sel: str):
            if "message-input-area" in sel or "contenteditable" in sel:
                return self.composer
            if "send" in sel and "fail" not in sel:
                return self.send_btn

            class _Empty:
                def count(self):
                    return 0

            return _Empty()

    # Sub-case A: bounding-box physical mouse click transmits the stuck non-URL bubble
    page_a = _SceneBusinessPage(bbox_works=True, enter_works=False)
    drv_a = BlDmBrowser(page=page_a, state_dir=tmp_path, dry_run=False, pace=0.0)
    sent_a = drv_a._type_and_send_parts(page_a, ["898DY"])
    assert sent_a == 1
    assert page_a.mouse_clicks == [(914.0, 814.0)]
    assert page_a.transmitted == ["898DY"]
    assert drv_a._last_blocked_bubbles == []

    # Sub-case B: bounding-box unavailable -> Enter key transmits the stuck non-URL bubble
    page_b = _SceneBusinessPage(bbox_works=False, enter_works=True)
    drv_b = BlDmBrowser(page=page_b, state_dir=tmp_path, dry_run=False, pace=0.0)
    sent_b = drv_b._type_and_send_parts(page_b, ["มีพอร์ตอยู่แล้วหรือยังครับ"])
    assert sent_b == 1
    assert "Enter" in page_b.keys_pressed
    assert page_b.transmitted == ["มีพอร์ตอยู่แล้วหรือยังครับ"]
    assert drv_b._last_blocked_bubbles == []


def test_zero_sent_parts_never_returns_status_sent_in_send_dm_or_reply_conversation(tmp_path) -> None:
    """When 0 bubbles are actually transmitted, `send_dm` and `reply_conversation` MUST raise
    (`StepFailed` for non-URL failure, `DmRefused('blocked')` for URL-only block) instead of
    returning `status='sent'`."""
    import pytest
    from tools.bl_dm.browser import BlDmBrowser, DmMessage, DmRefused, StepFailed, ThreadState

    (tmp_path / "LIVE_APPROVED").write_text("Q-20261217-1742-bc61\n", encoding="utf-8")
    drv = BlDmBrowser(page=object(), state_dir=tmp_path, dry_run=False, pace=0.0, env={"BL_DM_LIVE": "1"})
    drv.read_thread = lambda handle: ThreadState(
        handle=handle,
        exists=True,
        messages=[DmMessage(direction="in", kind="text", text="สนใจครับ")],
    )
    drv._open_conversation_by_id = lambda cid, **kw: ThreadState(
        handle="user_1",
        exists=True,
        conv_id=cid,
        messages=[DmMessage(direction="in", kind="text", text="สนใจครับ")],
    )
    drv._chat_scope = lambda wait=True: (object(), True)

    def fake_stuck_non_url(_root, _parts):
        drv._last_blocked_bubbles = ["898DY"]
        return 0

    drv._type_and_send_parts = fake_stuck_non_url
    with pytest.raises(StepFailed, match="0 parts"):
        drv.send_dm("user_1", ["898DY"], allow_existing=True)
    with pytest.raises(StepFailed, match="0 parts"):
        drv.reply_conversation("0:1:100:200", ["898DY"])

    def fake_blocked_url(_root, _parts):
        drv._last_blocked_bubbles = ["https://example.com/blocked"]
        return 0

    drv._type_and_send_parts = fake_blocked_url
    with pytest.raises(DmRefused) as exc_info:
        drv.reply_conversation("0:1:100:200", ["https://example.com/blocked"])
    assert exc_info.value.kind == "blocked"


def test_zero_domain_antiban_validator_and_copyable_link_fallback_buffer() -> None:
    """TikTok DM anti-ban rule (measured 2026-12-18 14:54 TH): `validate_lunar_reply` rejects ALL
    URLs and bare domains (.com/.net/.ee/.me/etc.) across every stage, and `kb_copyable_link_fallback`
    delivers zero-domain standalone copyable IDs (`898DY`, `1076642734510546315`, `@484hmkqs`)."""
    assert "contains_url_or_domain" in validate_lunar_reply(
        "one.exnessonelink.com/a/111155019/?campaign=45776"
    )
    assert "contains_url_or_domain" in validate_lunar_reply("mooniex.com/c/@blackliquidity")
    assert "contains_url_or_domain" in validate_lunar_reply("https://www.tiktok.com/@black_liquidity")
    assert "contains_url_or_domain" in validate_lunar_reply("แอดไลน์ lin.ee/oROTLsv ได้เลยครับ")

    prod_like_vars = {
        "xm_rebate_code": "898DY",
        "exness_partner_id": "1076642734510546315",
        "line_oa_basic_id": "@484hmkqs",
        "link_delivery_mode": "bio_link",
    }

    # 1. Generic broken bio / link request -> standalone @484hmkqs bubble
    d_gen = plan_lunar_turn(
        [{"side": "peer", "text": "เข้าเว็บไม่ได้ครับ ลิงก์อยู่ไหน"}],
        private_vars=prod_like_vars,
    )
    assert d_gen.action == "reply"
    assert d_gen.stage == "kb_copyable_link_fallback"
    assert ".com" not in d_gen.reply_text.lower()
    assert d_gen.reply_text.splitlines()[-1] == "@484hmkqs"
    _assert_clean_lunar_reply(d_gen.reply_text)

    # 2. Exness new-account link request -> standalone @484hmkqs bubble (0 domains!)
    d_ex_new = plan_lunar_turn(
        [
            {"side": "peer", "text": "สนใจรีเบต Exness ครับ ยังไม่มีบัญชี"},
            {"side": "self", "text": "กดลิงก์หน้าโปรไฟล์ช่อง @black_liquidity เลือกเปิดบัญชี Exness MT5 Standard เสร็จแล้วส่งเลข MT5 มาให้ผมเช็กครับ"},
            {"side": "peer", "text": "กดลิงก์ไม่ได้ ขอลิงก์สมัครหน่อยครับ"},
        ],
        private_vars=prod_like_vars,
    )
    assert d_ex_new.action == "reply"
    assert d_ex_new.stage == "kb_copyable_link_fallback"
    assert ".com" not in d_ex_new.reply_text.lower()
    assert d_ex_new.reply_text.splitlines()[-1] == "@484hmkqs"
    _assert_clean_lunar_reply(d_ex_new.reply_text)

    # 3. Exness migration link/partner request -> standalone numeric Partner ID 1076642734510546315
    d_ex_mig = plan_lunar_turn(
        [
            {"side": "peer", "text": "เทรดexnessไม่เคยได้รับรีเบทครับ"},
            {"side": "self", "text": "ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"},
            {"side": "peer", "text": "ย้ายพาร์ทเนอร์ครับ"},
            {"side": "self", "text": "ได้เลยครับ ยินดีครับ สามารถทำตามขั้นตอนนี้ได้เลยนะครับ"},
            {"side": "peer", "text": "หาลิงก์ไม่เจอครับ ขอลิ้งย้ายพาร์ทเนอร์หน่อย"},
        ],
        private_vars=prod_like_vars,
    )
    assert d_ex_mig.action == "reply"
    assert d_ex_mig.stage == "kb_copyable_link_fallback"
    assert ".com" not in d_ex_mig.reply_text.lower()
    assert d_ex_mig.reply_text.splitlines()[-1] == "1076642734510546315"
    _assert_clean_lunar_reply(d_ex_mig.reply_text)

    # 4. XM link request -> standalone XM partner code 898DY + @484hmkqs note
    d_xm = plan_lunar_turn(
        [{"side": "peer", "text": "เว็บล่มครับ ขอลิงก์ XM หน่อย"}],
        private_vars=prod_like_vars,
    )
    assert d_xm.action == "reply"
    assert d_xm.stage == "kb_copyable_link_fallback"
    assert ".com" not in d_xm.reply_text.lower()
    assert "@484hmkqs" in d_xm.reply_text
    assert d_xm.reply_text.splitlines()[-1] == "898DY"
    _assert_clean_lunar_reply(d_xm.reply_text)


def test_partner_change_impact_kb_and_three_bubble_exness_steps_and_untaught_escalation() -> None:
    """CEO Q-20261218-0739-b42a & Q-20261218-0739-9f95:
    - 'ย้ายพาร์ทเนอมีผลไรมั้ยครับ' and 'ย้ายพาร์ทเนอร์มีผลไหมครับ' match taught `kb_partner_change_impact`,
      keep `exness_route_preference` as None on the question turn, and transition smoothly to 3-bubble
      `stage3a_exness_migrate_steps` when the customer replies 'ไม่ได้ให้เลยครับ'.
    - Plain affirmatives 'ย้ายพาร์ทเนอครับ' / 'เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ' set `exness_route_preference`
      and return 3-bubble step replies passing `validate_lunar_reply`.
    - Truly untaught questions NEVER guess and NEVER loop-repeat Stage 3A: they return
      `action='needs_human', stage='escalate_coo_unknown_question', reason='untaught_question'`."""
    pvars = {
        "xm_rebate_code": "898DY",
        "exness_partner_id": "1076642734510546315",
        "line_oa_basic_id": "@484hmkqs",
        "link_delivery_mode": "bio_link",
    }
    stage3a_history = [
        {"side": "peer", "text": "เทรดexnessไม่เคยได้รับรีเบทครับ"},
        {
            "side": "self",
            "text": "ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ",
        },
    ]

    # 1. Both spellings of partner-change impact question -> kb_partner_change_impact, pref stays None
    for q_text in ("ย้ายพาร์ทเนอมีผลไรมั้ยครับ", "ย้ายพาร์ทเนอร์มีผลไหมครับ"):
        dec_q = plan_lunar_turn(stage3a_history + [{"side": "peer", "text": q_text}], private_vars=pvars)
        assert dec_q.action == "reply", q_text
        assert dec_q.stage == "kb_partner_change_impact", q_text
        assert dec_q.facts["exness_route_preference"] is None, q_text
        assert len(dec_q.reply_text.splitlines()) == 3
        assert dec_q.reply_text.startswith("ไม่มีผล สเปรดเท่าเดิมเลยครับ")     # CEO 2026-12-24
        assert "เงินและออเดอร์ในพอร์ตไม่กระทบครับ" in dec_q.reply_text
        assert "พาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้างไหมครับ" in dec_q.reply_text
        assert "ตลอด 24 ชั่วโมง" in dec_q.reply_text
        assert validate_lunar_bubbles(dec_q.bubbles) == []                   # the send path checks per bubble

    # 2. Smooth follow-up 'ไม่ได้ให้เลยครับ' after kb_partner_change_impact -> 3-bubble migrate steps
    kb_reply = plan_lunar_turn(
        stage3a_history + [{"side": "peer", "text": "ย้ายพาร์ทเนอมีผลไรมั้ยครับ"}],
        private_vars=pvars,
    ).reply_text
    followup_hist = stage3a_history + [
        {"side": "peer", "text": "ย้ายพาร์ทเนอมีผลไรมั้ยครับ"},
        {"side": "self", "text": kb_reply},
        {"side": "peer", "text": "ไม่ได้ให้เลยครับ"},
    ]
    dec_mig = plan_lunar_turn(followup_hist, private_vars=pvars)
    assert dec_mig.action == "reply"
    assert dec_mig.stage == "stage3a_exness_migrate_steps"
    assert dec_mig.facts["exness_route_preference"] == "migrate"
    mig_bubbles = dec_mig.reply_text.splitlines()
    assert len(mig_bubbles) == 4
    assert mig_bubbles[0] == "ย้ายพาร์ทเนอร์ Exness ครับ"
    assert mig_bubbles[1].startswith("1. ")
    assert mig_bubbles[2].startswith("2. ")
    assert mig_bubbles[3] == "1076642734510546315"
    _assert_clean_lunar_reply(dec_mig.reply_text)

    # 3. Plain affirmative 'ย้ายพาร์ทเนอครับ' (without ร์, no question clause) -> migrate steps
    dec_plain_mig = plan_lunar_turn(
        stage3a_history + [{"side": "peer", "text": "ย้ายพาร์ทเนอครับ"}],
        private_vars=pvars,
    )
    assert dec_plain_mig.stage == "stage3a_exness_migrate_steps"
    assert dec_plain_mig.facts["exness_route_preference"] == "migrate"
    _assert_clean_lunar_reply(dec_plain_mig.reply_text)

    # 4. Plain affirmative 'เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ' -> 3-bubble new_email steps
    dec_plain_new = plan_lunar_turn(
        stage3a_history + [{"side": "peer", "text": "เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"}],
        private_vars=pvars,
    )
    assert dec_plain_new.stage == "stage3a_exness_new_email_steps"
    assert dec_plain_new.facts["exness_route_preference"] == "new_account"
    new_bubbles = dec_plain_new.reply_text.splitlines()
    assert len(new_bubbles) == 3
    assert new_bubbles[0] == "เปิด Exness บัญชีใหม่ครับ"
    assert new_bubbles[1].startswith("1. ลิงก์หน้าโปรไฟล์ช่อง > Exness")
    assert new_bubbles[2].startswith("2. เปิดพอร์ตจริง MT5 Standard")
    _assert_clean_lunar_reply(dec_plain_new.reply_text)

    # 5. Truly untaught questions (mid-funnel OR Turn-1 specific questions) -> escalate_coo_unknown_question
    for untaught_q in (
        "ถ้าถอนเงินผ่านเหรียญ USDT ใช้เชนไหนเสียค่าธรรมเนียมน้อยสุดครับ",
        "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
        "ถ้าเปลี่ยนอีเมลแต่ใช้เบอร์ต่างประเทศสมัคร Exness ได้ไหมครับ",
    ):
        dec_mid = plan_lunar_turn(
            stage3a_history + [{"side": "peer", "text": untaught_q}],
            private_vars=pvars,
        )
        assert dec_mid.action == "needs_human", untaught_q
        assert dec_mid.stage == "escalate_coo_unknown_question", untaught_q
        assert dec_mid.reason == "untaught_question", untaught_q
        assert dec_mid.reply_text == "", untaught_q
        assert dec_mid.facts["exness_route_preference"] is None, untaught_q

    for turn1_untaught in (
        "ถ้าถอนเงินผ่านเหรียญ USDT ใช้เชนไหนเสียค่าธรรมเนียมน้อยสุดครับ",
        "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
    ):
        dec_t1 = plan_lunar_turn([{"side": "peer", "text": turn1_untaught}], private_vars=pvars)
        assert dec_t1.action == "needs_human", turn1_untaught
        assert dec_t1.stage == "escalate_coo_unknown_question", turn1_untaught
        assert dec_t1.reason == "untaught_question", turn1_untaught


def test_coo_auto_escalation_cropped_cdp_screenshot_dedupe_and_unread_race_fix(
    tmp_path, monkeypatch, capsys
) -> None:
    """End-to-end offline verification of:
    1) Cropped CDP chat-pane PNG screenshot (`0600`), COO AGY auto-discovery (`lane='coo'`),
       structured alert payload, and SQLite deduplication on repeated `defense` ticks.
    2) Unread-badge race fix (`unread == 0` when thread stayed active during split-second customer
       reply `'เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ'` -> detected via sidebar preview != DB last message
       and answered immediately; meanwhile an already-recorded & escalated `needs_human` thread
       whose sidebar preview matches DB's latest message is NOT re-opened on future ticks!)."""
    import base64
    import json
    import os
    import stat
    import yaml
    from tools.bl_dm import cli
    from tools.bl_dm.browser import BlDmBrowser, DmMessage, ThreadState
    from tools.bl_dm.intent import load_config
    from tools.bl_dm.ledger import DMLedger

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261218-0739-test\n", encoding="utf-8")
    pvars = {
        "xm_rebate_code": "898DY",
        "exness_partner_id": "1076642734510546315",
        "line_oa_basic_id": "@484hmkqs",
        "link_delivery_mode": "bio_link",
    }
    (state_dir / "private.yaml").write_text(yaml.safe_dump(pvars, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("BL_DM_LIVE", "1")
    monkeypatch.delenv("BL_DM_COO_RECIPIENT", raising=False)

    # Set up synthetic active COO AGY session record (`lane == 'coo'`) for auto-discovery
    agy_dir = tmp_path / "agy-sessions"
    agy_dir.mkdir()
    (agy_dir / "project_head-synthcoo1.json").write_text(
        json.dumps(
            {
                "box": "project_head-synthcoo1",
                "role": "project_head",
                "lane": "coo",
                "host": "mac",
                "updated_at": "2026-12-18T07:50:00Z",
            }
        ),
        encoding="utf-8",
    )
    box, host = cli.resolve_coo_recipient(None, env={}, allow_remote_scan=False, agy_sessions_dir=agy_dir)
    assert (box, host) == ("project_head-synthcoo1", "mac")

    # 1x1 valid PNG payload for CDP Page.captureScreenshot mock
    fake_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    cdp_calls: list[tuple[str, dict]] = []

    class _FakeCdpSession:
        def __init__(self):
            self.detached = False

        def send(self, method: str, params: dict):
            cdp_calls.append((method, params))
            return {"data": base64.b64encode(fake_png).decode("ascii")}

        def detach(self):
            self.detached = True

    class _FakeContext:
        def new_cdp_session(self, _page):
            return _FakeCdpSession()

    class _FakeBoxLoc:
        def __init__(self, bbox):
            self._bbox = bbox

        def count(self):
            return 1 if self._bbox is not None else 0

        @property
        def first(self):
            return self

        def bounding_box(self):
            return self._bbox

    class _FakeScreenshotPage:
        url = "https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business"
        viewport_size = {"width": 1440, "height": 900}
        context = _FakeContext()

        def __init__(self, *, chatbox_bbox):
            self.chatbox_bbox = chatbox_bbox

        def locator(self, sel: str):
            if "dm-new-chatbox" in sel and "header" not in sel and "back" not in sel:
                return _FakeBoxLoc(self.chatbox_bbox)
            if "dm-new-conversation-list" in sel:
                return _FakeBoxLoc({"x": 0.0, "y": 60.0, "width": 380.0, "height": 840.0})
            return _FakeBoxLoc(None)

        def wait_for_timeout(self, _ms: int):
            pass

    # Verify both primary dm_chatbox clip AND fallback viewport-minus-sidebar clip
    drv_clip = BlDmBrowser(
        page=_FakeScreenshotPage(chatbox_bbox={"x": 380.0, "y": 60.0, "width": 1060.0, "height": 840.0}),
        state_dir=state_dir,
        dry_run=False,
        pace=0.0,
        env={"BL_DM_LIVE": "1"},
    )
    drv_clip._chat_rendered_for = lambda cid, display_name="": True
    shot1 = drv_clip.capture_chat_pane_screenshot(state_dir / "escalations" / "test_primary.png")
    assert shot1 and os.path.isfile(shot1)
    assert stat.S_IMODE(os.stat(shot1).st_mode) == 0o640
    assert cdp_calls[-1][0] == "Page.captureScreenshot"
    assert cdp_calls[-1][1]["clip"] == {"x": 380.0, "y": 60.0, "width": 1060.0, "height": 840.0, "scale": 1.0}

    drv_fallback = BlDmBrowser(
        page=_FakeScreenshotPage(chatbox_bbox=None),
        state_dir=state_dir,
        dry_run=False,
        pace=0.0,
        env={"BL_DM_LIVE": "1"},
    )
    drv_fallback._chat_rendered_for = lambda cid, display_name="": True
    shot2 = drv_fallback.capture_chat_pane_screenshot(state_dir / "escalations" / "test_fallback.png")
    assert shot2 and os.path.isfile(shot2)
    assert cdp_calls[-1][1]["clip"]["x"] == 380.0
    assert cdp_calls[-1][1]["clip"]["width"] == 1060.0

    # Now verify full CLI `defense --inbox --engine lunar --live` for:
    #   Conv A (`0:1:synth_split_race:self`): unread=False, DB last msg = outbound Stage 3A,
    #          sidebar preview = 'เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ' -> picked up & replied with 3 bubbles!
    #   Conv B (`0:1:synth_untaught_q:self`): unread=False, DB last msg = outbound Stage 3A,
    #          sidebar preview = 'บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ' -> escalated ONCE on
    #          Tick 1 with cropped screenshot + COO alert, then NOT re-opened and NOT re-alerted on Tick 2!
    stage3a_prompt = "ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"
    with DMLedger(state_dir) as seed_ledger:
        for h, cid in (
            ("synth_split_peer", "0:1:synth_split_race:self"),
            ("synth_concern_peer", "0:1:synth_untaught_q:self"),
        ):
            c = seed_ledger.upsert_conversation(
                h,
                external_id=cid,
                intent="rebate",
                broker="exness",
                stage="intent_matched",
                now_iso="2026-12-18T07:00:00Z",
            )
            seed_ledger.record_message(
                conversation_id=c["id"],
                user_handle=h,
                direction="out",
                mode="defense",
                text=stage3a_prompt,
                status="sent",
                ts="2026-12-18T07:02:15Z",
            )

    opened_convs: list[str] = []
    sent_replies: list[tuple[str, list[str]]] = []
    sent_agy_alerts: list[tuple[str, str, str | None]] = []

    def _fake_send_to_agy(target_box: str, message: str, *, from_box=None, host=None):
        sent_agy_alerts.append((target_box, message, host))
        return {"ok": True, "to": target_box, "host": host or "mac", "wake": "agentapi:ok"}

    import tools.send_to_agy as send_to_agy_mod
    monkeypatch.setattr(send_to_agy_mod, "send", _fake_send_to_agy)
    monkeypatch.setattr(
        send_to_agy_mod,
        "list_conversations",
        lambda **_kw: [
            {
                "box": "project_head-synthcoo1",
                "host": "mac",
                "title": "/takeover COO SomPong",
                "surface": "App",
            }
        ],
    )

    class _RaceAndEscalateBrowser:
        dry_run = False

        def __init__(self, split_answered: bool = False):
            self.split_answered = split_answered

        def close(self):
            pass

        def read_inbox(self, limit: int = 10, *, include_requests: bool = True):
            split_preview = (
                "2. เปิดพอร์ตจริง MT5 Standard แล้วส่งเลข MT5 มาให้เช็กครับ"
                if self.split_answered
                else "เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"
            )
            return [
                {
                    "index": 0,
                    "conv_id": "0:1:synth_split_race:self",
                    "display_name": "Synth Split Second Trader",
                    "handle": "",
                    "preview": split_preview,
                    "preview_text": split_preview,
                    "snippet": split_preview,
                    "preview_is_outbound": False,
                    "unread": False,
                    "has_unread": False,
                    "unread_count": 0,
                    "folder": "inbox",
                },
                {
                    "index": 1,
                    "conv_id": "0:1:synth_untaught_q:self",
                    "display_name": "Synth Untaught Concern",
                    "handle": "",
                    "preview": "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
                    "preview_text": "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
                    "snippet": "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
                    "preview_is_outbound": False,
                    "unread": False,
                    "has_unread": False,
                    "unread_count": 0,
                    "folder": "inbox",
                },
            ]

        def read_conversation(self, conv_id: str, *, allow_unread: bool = False, folder: str = "auto"):
            opened_convs.append(conv_id)
            if conv_id == "0:1:synth_split_race:self":
                return ThreadState(
                    handle="synth_split_peer",
                    display_name="Synth Split Second Trader",
                    conv_id=conv_id,
                    folder="inbox",
                    exists=True,
                    messages=[
                        DmMessage(direction="in", kind="text", text="เทรดexnessไม่เคยได้รับรีเบทครับ"),
                        DmMessage(direction="out", kind="text", text=stage3a_prompt),
                        DmMessage(direction="in", kind="text", text="เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"),
                    ],
                )
            return ThreadState(
                handle="synth_concern_peer",
                display_name="Synth Untaught Concern",
                conv_id=conv_id,
                folder="inbox",
                exists=True,
                messages=[
                    DmMessage(direction="in", kind="text", text="เทรดexnessไม่เคยได้รับรีเบทครับ"),
                    DmMessage(direction="out", kind="text", text=stage3a_prompt),
                    DmMessage(direction="in", kind="text", text="บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ"),
                ],
            )

        def reply_conversation(self, conv_id: str, parts, *, folder: str = "auto"):
            part_list = list(parts)
            sent_replies.append((conv_id, part_list))
            return {
                "conv_id": conv_id,
                "handle": "synth_split_peer",
                "parts": part_list,
                "sent_parts": len(part_list),
                "status": "sent",
            }

        def capture_chat_pane_screenshot(self, out_path, *, conv_id: str = "", folder: str = "auto"):
            return drv_clip.capture_chat_pane_screenshot(out_path, conv_id="", folder=folder)

    # Tick 1: BOTH unread=0 rows have previews differing from DB's Stage 3A outbound message ->
    # Conv A gets answered with 3-bubble new_email steps; Conv B gets escalated to COO with screenshot!
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _RaceAndEscalateBrowser(split_answered=False))
    rc1 = cli.main(["defense", "--inbox", "--engine", "lunar", "--state-dir", str(state_dir), "--live"])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    by_cid1 = {h["conv_id"]: h for h in out1["handled"]}

    assert by_cid1["0:1:synth_split_race:self"]["action"] == "replied"
    assert by_cid1["0:1:synth_split_race:self"]["reply_kind"] == "stage3a_exness_new_email_steps"
    assert len(sent_replies) == 1

    esc_res = by_cid1["0:1:synth_untaught_q:self"]
    assert esc_res["action"] == "needs_human"
    assert esc_res["lunar_stage"] == "escalate_coo_unknown_question"
    assert esc_res["reason"] == "untaught_question"
    assert esc_res["coo_escalated"] is True
    assert esc_res["coo_escalation_deduped"] is False
    assert esc_res["coo_recipient"] == "mac:project_head-synthcoo1"
    assert os.path.isfile(esc_res["screenshot_path"])
    assert len(sent_agy_alerts) == 1
    alert_box, alert_body, alert_host = sent_agy_alerts[0]
    assert (alert_box, alert_host) == ("project_head-synthcoo1", "mac")
    assert "@synth_concern_peer" in alert_body
    assert "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ" in alert_body
    assert esc_res["screenshot_path"] in alert_body

    # Tick 2 (5 minutes later, no new customer messages):
    # Sidebar previews now match DB's latest messages -> ZERO conversations re-opened, ZERO spam!
    opened_convs.clear()
    monkeypatch.setattr(cli, "_build_browser", lambda *a, **k: _RaceAndalateTick2()) if False else monkeypatch.setattr(
        cli, "_build_browser", lambda *a, **k: _RaceAndEscalateBrowser(split_answered=True)
    )
    rc2 = cli.main(["defense", "--inbox", "--engine", "lunar", "--state-dir", str(state_dir), "--live"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["handled_count"] == 0
    assert opened_convs == []
    assert len(sent_agy_alerts) == 1

    # Even if forced open via explicit `--conv-id 0:1:synth_untaught_q:self`, SQLite escalation dedupe
    # blocks sending a duplicate COO alert for the same unanswered message!
    rc3 = cli.main([
        "defense",
        "--conv-id",
        "0:1:synth_untaught_q:self",
        "--engine",
        "lunar",
        "--state-dir",
        str(state_dir),
        "--live",
    ])
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["handled"][0]["coo_escalated"] is False
    assert out3["handled"][0]["coo_escalation_deduped"] is True
    assert len(sent_agy_alerts) == 1


def test_inbox_row_preview_metadata_mailbox_fallback_and_new_message_after_escalation(
    tmp_path, monkeypatch
) -> None:
    """Verify:
    1) `read_inbox_rows` populates `preview_text`, `snippet`, `preview_is_outbound`, `has_unread`, and `unread_count`.
    2) `deliver_coo_escalation_alert` falls back cleanly to local `mailbox.send('coo', ...)` when cross-host
       `send_to_agy.send` raises (never crashing `defense`).
    3) An already-escalated `needs_human` conversation IS re-opened immediately when its sidebar preview
       changes to a brand-new peer message (even with `unread == 0`)."""
    from tools.bl_dm import cli
    from tools.bl_dm.browser import BlDmBrowser
    from tools.bl_dm.ledger import DMLedger
    import lib.mailbox as mailbox_mod
    import tools.mail_wake as mail_wake_mod
    import tools.send_to_agy as send_to_agy_mod

    # 1. `should_inspect_inbox_row` skips outbound-prefixed ("You: ..." / "คุณ: ...") unread=0 rows
    #    and inspects when an escalated thread's sidebar preview changes to a new peer reply.
    with DMLedger(tmp_path / "state") as ledger:
        assert (
            cli.should_inspect_inbox_row(
                {
                    "conv_id": "0:1:synth_out_pref:self",
                    "preview_text": "You: สวัสดีครับ",
                    "preview_is_outbound": True,
                    "unread": False,
                    "unread_count": 0,
                    "folder": "inbox",
                },
                ledger,
            )
            is False
        )
        assert (
            cli.should_inspect_inbox_row(
                {
                    "conv_id": "0:1:synth_out_th:self",
                    "preview_text": "คุณ: ส่งเลข MT5 มาเช็กได้เลยครับ",
                    "unread": False,
                    "unread_count": 0,
                    "folder": "inbox",
                },
                ledger,
            )
            is False
        )

        conv = ledger.upsert_conversation(
            "synth_later_replier",
            external_id="0:1:synth_later:self",
            intent="rebate",
            broker="exness",
            stage="replied",
        )
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="synth_later_replier",
            direction="in",
            mode="defense",
            text="บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
            status="received",
        )
        ledger.mark_needs_human("synth_later_replier", "untaught_question")
        ledger.update_last_handled_preview(
            "synth_later_replier",
            "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
            external_id="0:1:synth_later:self",
        )

        # Same preview -> NOT re-opened
        assert (
            cli.should_inspect_inbox_row(
                {
                    "conv_id": "0:1:synth_later:self",
                    "preview_text": "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ",
                    "unread": False,
                    "unread_count": 0,
                    "folder": "inbox",
                },
                ledger,
            )
            is False
        )
        # New message arrives while thread open (`unread == 0`) -> MUST inspect!
        assert (
            cli.should_inspect_inbox_row(
                {
                    "conv_id": "0:1:synth_later:self",
                    "preview_text": "งั้นขอลิงก์สมัครเลยครับ",
                    "unread": False,
                    "unread_count": 0,
                    "folder": "inbox",
                },
                ledger,
            )
            is True
        )

    # 2. `deliver_coo_escalation_alert` falls back to `lib.mailbox.send` when `send_to_agy` fails
    def _boom_agy(*_a, **_kw):
        raise RuntimeError("mac tailscale offline")

    mailbox_sent: list[tuple[str, str, str, str, str]] = []

    def _fake_mailbox_send(to_role: str, to_sid: str, body: str, from_role: str, from_sid: str, **_kw):
        mailbox_sent.append((to_role, to_sid, body, from_role, from_sid))
        p = tmp_path / "fake_mail.json"
        p.write_text(json.dumps({"body": body}), encoding="utf-8")
        return p

    monkeypatch.setattr(send_to_agy_mod, "send", _boom_agy)
    monkeypatch.setattr(send_to_agy_mod, "current_host", lambda env=None: "contabo")
    monkeypatch.setattr(mailbox_mod, "send", _fake_mailbox_send)
    monkeypatch.setattr(mail_wake_mod, "wake", lambda box, label="": {"box": box, "woke": True, "reason": "tmux"})

    fallback_res = cli.deliver_coo_escalation_alert(
        "Escalation body",
        explicit_recipient="contabo:project_head-synthcoo1",
        snippet="untaught",
    )
    assert fallback_res["delivered"] is True
    assert fallback_res["channel"] == "mailbox"
    assert fallback_res["recipient"] == "project_head-synthcoo1"
    assert len(mailbox_sent) == 1
    assert mailbox_sent[0][:2] == ("project_head", "synthcoo1")
    assert mailbox_sent[0][3:] == ("project_head", "bl_dm")
    _ = BlDmBrowser


def test_kb_past_trades_before_partner_and_non_collision() -> None:
    """CEO Q-20261218-0811-b562: pre-partner past trades ('ไม้เก่าได้ไหม', 'แล้วไม้เก่าได้มั้ยครับ / ก่อนหน้านี้',
    'ออเดอร์เก่าได้ไหม', 'ก่อนย้ายได้ไหม', 'ย้อนหลังก่อนผูก', 'เทรดไปแล้วได้ย้อนหลังไหม') return
    `stage='kb_past_trades_before_partner'` without colliding with general rebate or post-partner back-pay queries."""
    pvars = {
        "xm_rebate_code": "898DY",
        "exness_partner_id": "1076642734510546315",
        "line_oa_basic_id": "@484hmkqs",
        "link_delivery_mode": "bio_link",
    }
    expected_reply = (
        "ออเดอร์ก่อนผูกพาร์ทเนอร์ โบรกยังนับย้อนหลังไม่ได้ครับ "
        "พอผูกและเปิดพอร์ตใหม่แล้ว ออเดอร์ใหม่ทุกไม้เริ่มสะสมเงินคืนครับ"
    )
    _assert_clean_lunar_reply(expected_reply)

    base_hist = [
        {"side": "peer", "text": "เทรดexnessไม่เคยได้รับรีเบทครับ"},
        {
            "side": "self",
            "text": "ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ",
        },
    ]

    for sample in (
        "ไม้เก่าได้ไหม",
        "ไม้เก่าได้มั้ยครับ",
        "ออเดอร์เก่าได้ไหมครับ",
        "ก่อนหน้านี้ได้ไหม",
        "ก่อนย้ายได้ไหมครับ",
        "ย้อนหลังก่อนผูก",
        "ได้ย้อนหลังก่อนผูกไหมครับ",
        "เทรดไปแล้วได้ย้อนหลังไหมครับ",
    ):
        dec = plan_lunar_turn(base_hist + [{"side": "peer", "text": sample}], private_vars=pvars)
        assert dec.action == "reply", sample
        assert dec.stage == "kb_past_trades_before_partner", sample
        assert dec.reply_text == expected_reply, sample
        assert dec.facts["exness_route_preference"] is None, sample
        _assert_clean_lunar_reply(dec.reply_text)

    from tools.bl_dm.lunar import PAST_TRADES_BEFORE_PARTNER_RE
    for sample in (
        "ไม้เก่าได้ไหม",
        "ไม้เก่าได้มั้ย",
        "ออเดอร์เก่าได้ไหม",
        "ก่อนหน้านี้ได้ไหม",
        "ก่อนย้ายได้ไหม",
        "ย้อนหลังก่อนผูก",
        "เทรดไปแล้วได้ย้อนหลังไหม",
    ):
        assert PAST_TRADES_BEFORE_PARTNER_RE.search(sample), sample

    # Multi-bubble turn ('แล้วไม้เก่าได้มั้ยครับ' + 'ก่อนหน้านี้') after migration steps were already sent
    multi_bubble_hist = base_hist + [
        {"side": "peer", "text": "ย้ายพาร์ทเนอร์ครับ"},
        {
            "side": "self",
            "text": "ได้เลยครับ ยินดีครับ สามารถทำตามขั้นตอนนี้ได้เลยนะครับ\n1. เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ตพิมพ์ เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท",
        },
        {"side": "peer", "text": "แล้วไม้เก่าได้มั้ยครับ"},
        {"side": "peer", "text": "ก่อนหน้านี้"},
    ]
    dec_multi = plan_lunar_turn(multi_bubble_hist, private_vars=pvars)
    assert dec_multi.action == "reply"
    assert dec_multi.stage == "kb_past_trades_before_partner"
    assert dec_multi.reply_text == expected_reply
    _assert_clean_lunar_reply(dec_multi.reply_text)

    # Non-collision checks: general rebate, post-partner missing-payout back-pay, open-orders reassurance, partner impact
    for non_matching in (
        "ขอคืนค่าเสปรดจาก exness ยังไงครับ",
        "เดือนที่แล้วรีเบตไม่เข้า เช็คย้อนหลังให้หน่อยครับ",
        "ขอรีเบตย้อนหลังได้ไหมครับ",
        "ติดออเดอร์อยู่ ต้องปิดบัญชีเก่าไหมครับ",
        "ย้ายพาร์ทเนอมีผลไรมั้ยครับ",
    ):
        assert not PAST_TRADES_BEFORE_PARTNER_RE.search(non_matching), non_matching

    dec_backpay = plan_lunar_turn(
        base_hist + [{"side": "peer", "text": "เดือนที่แล้วรีเบตไม่เข้า เช็คย้อนหลังให้หน่อยครับ"}],
        private_vars=pvars,
    )
    assert dec_backpay.action == "needs_human"
    assert dec_backpay.stage == "escalate_money_missing"                     # CEO 2026-12-24

    dec_open_orders = plan_lunar_turn(
        base_hist + [{"side": "peer", "text": "ติดออเดอร์อยู่ ต้องปิดบัญชีเก่าไหมครับ"}],
        private_vars=pvars,
    )
    assert dec_open_orders.stage == "kb_open_orders_reassurance"


def test_exness_howto_change_partner_question_switches_route_from_new_account_to_4_bubble_migrate() -> None:
    """COO @namjatakolo case (2026-12-18 23:12 TH):
    When an Exness trader (even after picking `new_account` earlier!) asks HOW / what steps to change
    or migrate Partner (e.g. 'ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้างครับ', 'ย้ายพาร์ทเนอร์ทำไงครับ'),
    LuNar switches `exness_route_preference` to `'migrate'` (`change_partner`) and sends the 4-bubble
    Exness Partner Migration steps + standalone `1076642734510546315` automatically without escalating.
    Impact questions ('มีผลอะไรไหม') and comparison questions ('ต่างกันยังไง') must NOT trigger step dumps."""
    pvars = {
        "xm_rebate_code": "898DY",
        "exness_partner_id": "1076642734510546315",
        "line_oa_basic_id": "@484hmkqs",
        "link_delivery_mode": "bio_link",
    }
    previously_new_account_hist = [
        {"side": "peer", "text": "เทรดexnessไม่เคยได้รับรีเบทครับ"},
        {
            "side": "self",
            "text": "ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ",
        },
        {"side": "peer", "text": "เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"},
        {
            "side": "self",
            "text": (
                "ได้เลยครับ ยินดีครับ สามารถทำตามขั้นตอนนี้ได้เลยนะครับ\n"
                "1. กดลิงก์หน้าโปรไฟล์ช่อง เลือก Exness แล้วใช้อีเมลใหม่สมัครได้เลย (ใช้ชื่อ เบอร์ และบัตรเดิมได้ พอร์ตเก่าไม่ต้องปิด)\n"
                "2. เปิดพอร์ตจริง MT5 Standard แล้วส่งเลข MT5 มาให้เช็กครับ"
            ),
        },
    ]

    for howto_q in (
        "ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้างครับ",
        "ย้ายพาร์ทเนอร์ทำไงครับ",
        "เปลี่ยนพาร์ทเนอร์ทำยังไงครับ",
        "ขอวิธีย้าย partner หน่อยครับ",
        "ย้ายพาร์ทเนอมีขั้นตอนยังไงครับ",
        "เปลี่ยน IB ต้องทำยังไงบ้างครับ",
    ):
        dec = plan_lunar_turn(previously_new_account_hist + [{"side": "peer", "text": howto_q}], private_vars=pvars)
        assert dec.action == "reply", howto_q
        assert dec.stage == "stage3a_exness_migrate_steps", howto_q
        assert dec.broker == "exness", howto_q
        assert dec.facts["exness_route_preference"] == "migrate", howto_q
        bubbles = dec.reply_text.splitlines()
        assert bubbles == [
            "ย้ายพาร์ทเนอร์ Exness ครับ",
            '1. หน้าสมาชิก > แชทซัพพอร์ต > พิมพ์ "เปลี่ยน Partner" เหตุผล รีเบท',
            "2. วางเลขด้านล่างในช่องพาร์ทเนอร์ใหม่ อนุมัติ 1-3 วัน แล้วเปิดพอร์ต MT5 ใหม่ ส่งเลขมาให้เช็กครับ",
            "1076642734510546315",
        ], howto_q
        _assert_clean_lunar_reply(dec.reply_text)

    # Non-collision 1: impact question even after `new_account` -> kb_partner_change_impact (NOT step dump!)
    dec_impact = plan_lunar_turn(
        previously_new_account_hist + [{"side": "peer", "text": "ถ้าเปลี่ยนพาร์ทเนอร์จะมีผลอะไรไหมครับ"}],
        private_vars=pvars,
    )
    assert dec_impact.stage == "kb_partner_change_impact"

    # Non-collision 2: 'ต่างกันยังไง' routes to taught `kb_partner_change_impact` (never dumps 4-bubble steps)
    dec_cmp = plan_lunar_turn(
        previously_new_account_hist + [{"side": "peer", "text": "ย้ายพาร์ทเนอร์กับเปิดใหม่ต่างกันยังไงครับ"}],
        private_vars=pvars,
    )
    assert dec_cmp.stage == "kb_partner_change_impact"

    # Non-collision 3: untaught question mentioning partner change -> escalates cleanly instead of dumping steps
    dec_untaught = plan_lunar_turn(
        previously_new_account_hist + [{"side": "peer", "text": "ถ้าเปลี่ยนพาร์ทเนอร์ใช้เวลาอนุมัติวันเสาร์อาทิตย์ไหมครับ"}],
        private_vars=pvars,
    )
    assert dec_untaught.action == "needs_human"
    assert dec_untaught.stage == "escalate_coo_unknown_question"


def test_exness_partner_wallet_1round_direct_delivery_and_3day_gate_qbe1e() -> None:
    """CEO Q-20261219-1012-be1e + Q-20261219-0952-c021 + Exness 3-Day Partner-Migration Gate:
    1) Direct ask for 'เลขกระเป๋า', 'เลขพาร์ทเนอร์', 'ขอลิ้งพาร์ทเมอร์', 'รหัสพาส' without broker named ->
       1-round immediate Exness migration steps + standalone `1076642734510546315`, no XM line (CEO 2026-12-24).
    2) Asking 'เคยมีพาร์ทเนอร์ไหม ดูยังไง' -> clear self-check instructions + Partner ID.
    3) Exness bot friction ('ไม่ขึ้นเหตุผลรีเบท') -> 2-bubble human agent escape + 5-min new-email option.
    4) Exness 3-day gate: if trader submits MT5 right after requesting Exness partner change without confirming
       approval email, LuNar asks softly whether Exness approval email arrived yet."""
    pvars = {
        "xm_rebate_code": "898DY",
        "exness_partner_id": "1076642734510546315",
        "line_oa_basic_id": "@484hmkqs",
        "link_delivery_mode": "bio_link",
    }

    for q_direct in (
        "เลขกระเป๋าเอาจากที่ไหนครับ",
        "ขอเลขกระเป๋าพาร์ทเนอร์หน่อยครับ",
        "ขอลิ้งพาร์ทเมอร์หน่อยครับ",
        "ขอเลขพาสหน่อยครับ",
        "ขอเลข ทีครับ",
    ):
        # `#160` Turn-1 Friend-First Gate: first reply is 1 confirmation bubble (no partner ID yet).
        d0 = plan_lunar_turn([{"side": "peer", "text": q_direct}], private_vars=pvars)
        assert d0.action == "reply", q_direct
        assert d0.stage == "turn1_friend_first_confirm", q_direct
        assert len(d0.bubbles) == 1, q_direct
        assert "1076642734510546315" not in d0.reply_text, q_direct
        assert "XM" not in d0.reply_text, q_direct
        _assert_clean_lunar_reply(d0.reply_text)

        # Turn-2+ in Inbox (after prior admin turn): immediate Exness migration steps + standalone partner ID.
        d1 = plan_lunar_turn(
            [{"side": "self", "text": d0.reply_text}, {"side": "peer", "text": q_direct}],
            private_vars=pvars,
            folder="inbox",
        )
        assert d1.action == "reply", q_direct
        assert d1.stage == "stage3a_exness_migrate_steps", q_direct
        assert d1.broker == "exness", q_direct
        lines = d1.reply_text.splitlines()
        assert lines[-1] == "1076642734510546315", q_direct
        assert "XM" not in d1.reply_text, q_direct
        _assert_clean_lunar_reply(d1.reply_text)

    # 'เคยมีพาร์ทเนอร์ไหม ดูยังไง' (Q-20261219-0952-c021)
    d_chk = plan_lunar_turn(
        [{"side": "peer", "text": "เราจะรู้ได้ไงว่าเคยมีพาร์ทเนอร์ Exness ไหม ดูยังไงครับ"}],
        private_vars=pvars,
    )
    assert d_chk.action == "reply"
    assert d_chk.stage == "kb_check_existing_partner_known_broker"
    assert "ตรวจสอบพาร์ทเนอร์ปัจจุบันของบัญชี" in d_chk.reply_text
    _assert_clean_lunar_reply(d_chk.reply_text)

    # Exness bot friction ('ไม่ขึ้นเหตุผลรีเบท') -> 2-bubble escape
    d_bot = plan_lunar_turn(
        [
            {"side": "peer", "text": "ย้ายพาทเนอร์ Exness ครับ"},
            {"side": "self", "text": d1.reply_text},
            {"side": "peer", "text": "พิมพ์เปลี่ยน Partner แล้วบอทไม่ขึ้นเหตุผลรีเบทให้เลือกครับ"},
        ],
        private_vars=pvars,
    )
    assert d_bot.action == "reply"
    assert d_bot.stage == "kb_migration_failed_fallback"
    assert "ขอคุยกับเจ้าหน้าที่" in d_bot.reply_text
    assert len(d_bot.reply_text.splitlines()) == 2
    _assert_clean_lunar_reply(d_bot.reply_text)

    # Exness 3-Day Partner-Migration Gate: submits MT5 before confirming approval email
    d_gate = plan_lunar_turn(
        [
            {"side": "peer", "text": "ย้ายพาร์ทเนอร์ Exness ครับ"},
            {"side": "self", "text": d1.reply_text},
            {"side": "peer", "text": "ส่งคำขอย้ายไปแล้วครับ เลขพอร์ต 295511223"},
        ],
        private_vars=pvars,
    )
    assert d_gate.action == "reply"
    assert d_gate.stage in ("stage4_exness_ask_approval_email_first", "kb_exness_wait_3d_approval_email")
    assert "อีเมล" in d_gate.reply_text
    _assert_clean_lunar_reply(d_gate.reply_text)

    # Direct Exness wallet ask: Turn 1 confirms (1 bubble), Turn 2 in Inbox sends 4-bubble migration + 1076642734510546315
    d_direct_t1 = plan_lunar_turn([{"side": "peer", "text": "เลขกระเป๋าพาร์ทเนอร์ Exness เอาจากที่ไหนครับ"}], private_vars=pvars)
    assert d_direct_t1.action == "reply"
    assert d_direct_t1.stage == "turn1_friend_first_confirm"
    assert len(d_direct_t1.bubbles) == 1
    d_direct = plan_lunar_turn(
        [{"side": "self", "text": d_direct_t1.reply_text}, {"side": "peer", "text": "เลขกระเป๋าพาร์ทเนอร์ Exness เอาจากที่ไหนครับ"}],
        private_vars=pvars,
        folder="inbox",
    )
    assert d_direct.action == "reply"
    assert d_direct.stage == "stage3a_exness_migrate_steps"
    assert d_direct.reply_text.splitlines()[-1] == "1076642734510546315"
    _assert_clean_lunar_reply(d_direct.reply_text)


def test_detect_broker_returns_none_when_both_brokers_named() -> None:
    """A message naming both Exness and XM must never guess the last-mentioned broker."""
    from tools.bl_dm.lunar import _detect_broker_in_text

    assert _detect_broker_in_text("เป็นบัญชีของโบรกไหนครับ Exness หรือ XM ครับ") is None
    assert _detect_broker_in_text("เป็นบัญชีของโบรกไหนครับ XM หรือ Exness ครับ") is None
    assert _detect_broker_in_text("ผมเทรดทั้ง Exness และ XM อยู่ครับ") is None
    assert _detect_broker_in_text("บัญชี Exness ครับ") == "exness"
    assert _detect_broker_in_text("บัญชี XM ครับ") == "xm"


def test_admin_turn_sets_broker_only_when_naming_one_customer_owned_broker() -> None:
    """Regression: admin disambiguation/generic mentions must not lock facts.broker."""
    from tools.bl_dm.lunar import Turn, extract_conversation_facts

    def _turn(direction: str, text: str) -> Turn:
        return Turn(direction=direction, messages=(), text=text)

    # Disambiguation question naming both brokers -> broker stays None
    facts_both = extract_conversation_facts([
        _turn("in", "เช็กพอร์ต 99001122 ให้หน่อยครับ"),
        _turn("out", "เป็นบัญชีของโบรกไหนครับ Exness หรือ XM ครับ"),
    ])
    assert facts_both.broker is None

    # Generic admin mention (not framed as customer's own account) -> broker stays None
    facts_generic = extract_conversation_facts([
        _turn("in", "สนใจรับรีเบตครับ"),
        _turn("out", "เรารองรับ Exness ให้บริการลูกค้าทุกคนครับ"),
    ])
    assert facts_generic.broker is None

    # Peer turn naming both brokers in a statement -> broker stays None
    facts_peer_both = extract_conversation_facts([
        _turn("in", "ตอนนี้ใช้ Exness กับ XM อยู่ครับ"),
    ])
    assert facts_peer_both.broker is None

    # Admin explicitly names one broker as the customer's own -> sets that broker
    facts_admin_own = extract_conversation_facts([
        _turn("in", "ขอรายละเอียดรีเบตครับ"),
        _turn("out", "มีบัญชี Exness อยู่แล้วไหมครับ"),
    ])
    assert facts_admin_own.broker == "exness"

    facts_admin_own_xm = extract_conversation_facts([
        _turn("in", "เช็กบัญชีให้หน่อยครับ"),
        _turn("out", "พอร์ต XM ของคุณอยู่ระหว่างตรวจสอบนะครับ"),
    ])
    assert facts_admin_own_xm.broker == "xm"

    # Admin phrasing that looks customer-owned but names both brokers -> broker stays None
    facts_admin_own_both = extract_conversation_facts([
        _turn("in", "ขอรายละเอียดรีเบตครับ"),
        _turn("out", "มีบัญชี Exness หรือ XM อยู่แล้วไหมครับ"),
    ])
    assert facts_admin_own_both.broker is None









