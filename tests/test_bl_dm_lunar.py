"""Offline unit tests for MoonieX LuNar Agent multi-turn reply engine (tools.bl_dm.lunar).

All fixtures use synthetic handles and synthetic conversation payloads — zero real customer PII,
zero network calls, zero browser connections.
"""
from __future__ import annotations

from tools.bl_dm.lunar import (
    clean_bubble_text,
    count_questions,
    plan_lunar_followup,
    plan_lunar_turn,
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
    assert "https://example.invalid/exness-signup" in d3.reply_text
    assert "999888777666" in d3.reply_text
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
    assert "https://line.me/R/ti/p/@mooniex" in d.reply_text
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

    assert by_cid["0:1:media_only:self"]["action"] == "needs_human"
    assert by_cid["0:1:media_only:self"]["reason"] == "video"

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
    assert "https://example.invalid/a/111155019" in d_direct.reply_text
    _assert_clean_lunar_reply(d_direct.reply_text)

    # Bio-link mode: ZERO https:// URLs inside TikTok DM!
    pvars_bio = {
        **pvars_partner_link,
        "xm_rebate_code": "898DY",
        "link_delivery_mode": "bio_link",
    }
    d_bio_mig = plan_lunar_turn(mig_hist, private_vars=pvars_bio)
    assert "https://" not in d_bio_mig.reply_text
    assert "โปรไฟล์ช่อง" in d_bio_mig.reply_text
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

    # Direct-link mode (mutual / LINE): keeps video URL when link_delivery_mode == 'direct_link'
    pvars_direct = {**pvars, "link_delivery_mode": "direct_link"}
    d4_direct = plan_lunar_turn(h4, private_vars=pvars_direct)
    assert d4_direct.reply_text.splitlines()[0] == "https://www.tiktok.com/@black_liquidity/video/7720336115638652181"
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
            if "delete" in script:
                self.page.draft_buffer = ""
                self.page.clear_count += 1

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
            self.transmitted = []
            self.composer = _DraftJsComposer(self)
            self.send_btn = _SendBtn(self)
            self.keyboard = self

        def insert_text(self, text: str):
            self.draft_buffer += text

        def press(self, _key: str):
            pass

        def wait_for_timeout(self, _ms: int):
            pass

        def locator(self, sel: str):
            if "message-input-area" in sel or "contenteditable" in sel:
                return self.composer
            if "send" in sel:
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
            if "send" in sel:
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



