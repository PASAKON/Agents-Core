"""Offline unit tests for CTO Bounded LuNar Tool Gateway API (`tools/lunar_gateway_api.py`).

Verifies:
1. Loopback-only & constant-time `X-Lunar-Gateway-Key` authentication (401 on missing/bad key).
2. Allowlisted `SKILL.md` API serving & path-traversal / non-allowlisted skill blocking (403).
3. Hard redaction at the broker API seam (`verify-exness` & `verify-xm` strip 100% of IB Reward,
   Partner Commission, `%`, and other clients' rows).
4. Bounded Winbox chat-action enforcement (`CareGate` money/`%` block, BL brand-isolation gate,
   3h holding-silence block, near-duplicate outbound block, and `Dota2.exe` defer).
5. Controlled Skill Update governance (`propose-skill` -> `pending_coo_review` + COO notification -> `review-skill-proposal`).
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tools.lunar_gateway_api import LunarGatewayService, sanitize_exness_verification

TEST_KEY = "lgw_unit_test_secret_key_0123456789"


def _make_service(tmp_path: Path, **overrides: Any) -> tuple[LunarGatewayService, list[str]]:
    skills_dir = tmp_path / "skills"
    (skills_dir / "COS_Standard_LunarChatClosing").mkdir(parents=True)
    (skills_dir / "COS_Standard_LunarChatClosing" / "SKILL.md").write_text(
        "# LuNar Standard\nAsk 1 question per turn.\n",
        encoding="utf-8",
    )
    (skills_dir / "COO_Standard_LunarChatClosing").symlink_to("COS_Standard_LunarChatClosing")
    (skills_dir / "ALL_Rules_Secrets").mkdir(parents=True)
    (skills_dir / "ALL_Rules_Secrets" / "SKILL.md").write_text("SECRET RULES", encoding="utf-8")

    coo_alerts: list[str] = []
    kwargs: dict[str, Any] = {
        "api_key": TEST_KEY,
        "skills_root": skills_dir,
        "proposals_db": tmp_path / "proposals.sqlite3",
        "care_db_dir": tmp_path / "care_dbs",
        "coo_box": "mac:project_head-164a50c1",
        "notify_coo_fn": lambda body: coo_alerts.append(body) or True,
        "dota2_check_fn": lambda: False,
        "drain_fn": lambda **kw: {"ok": True, "outcomes": {1: "sent_browser"}},
    }
    kwargs.update(overrides)
    return LunarGatewayService(**kwargs), coo_alerts


def test_gateway_auth_and_allowlisted_skills(tmp_path: Path) -> None:
    svc, _ = _make_service(tmp_path)

    # Health is public (zero secrets exposed)
    code, health = svc.dispatch("GET", "/internal/lunar/health", {})
    assert code == 200 and health["ok"] is True

    # Missing or wrong key -> 401
    code_no, _ = svc.dispatch("GET", "/internal/lunar/skills", {})
    assert code_no == 401
    code_bad, _ = svc.dispatch("GET", "/internal/lunar/skills", {"X-Lunar-Gateway-Key": "wrong"})
    assert code_bad == 401

    hdr = {"X-Lunar-Gateway-Key": TEST_KEY}
    code_list, skills_list = svc.dispatch("GET", "/internal/lunar/skills", hdr)
    assert code_list == 200
    assert [s["name"] for s in skills_list["data"]] == [
        "COS_Standard_LunarChatClosing",  # the old name is still served below, but not listed twice
    ]

    code_new, skill_new = svc.dispatch("GET", "/internal/lunar/skills/COS_Standard_LunarChatClosing", hdr)
    code_old, skill_old = svc.dispatch("GET", "/internal/lunar/skills/COO_Standard_LunarChatClosing", hdr)
    assert code_new == 200 and code_old == 200
    assert "Ask 1 question per turn." in skill_new["data"]["content"]
    assert skill_old["data"]["content"] == skill_new["data"]["content"]
    assert skill_old["data"]["sha256"] == skill_new["data"]["sha256"]

    # Non-allowlisted skill or path traversal -> 403
    code_forbid, _ = svc.dispatch("GET", "/internal/lunar/skills/ALL_Rules_Secrets", hdr)
    assert code_forbid == 403
    code_trav, _ = svc.dispatch("GET", "/internal/lunar/skills/../../etc/passwd", hdr)
    assert code_trav == 403


def test_exness_sanitization_strips_ib_reward_commission_pct_and_other_clients(tmp_path: Path) -> None:
    raw_accounts = [
        {
            "client_account": "990011223",
            "client_account_type": "Standard",
            "platform": "mt5",
            "client_account_created": "2026-12-01T10:00:00Z",
            "reward": "45.80",
            "partner_commission_usd": 45.80,
            "rebate_percent": 80,
        },
        {
            "client_account": "888888888",
            "client_account_type": "Pro",
            "reward": "999.99",
        },
    ]
    raw_ar = [
        {
            "client_account": "990011223",
            "destination_client_account": "990011000",
            "group_id": 12,
            "partner_reward_share_pct": 80,
        }
    ]
    raw_hist = [
        {
            "client_account": "990011223",
            "processed_at": "2026-12-16T05:00:00Z",
            "volume_lots": "0.32",
            "destination_client_account": "990011000",
            "status": "Paid",
            "commission": "4.80",
            "rebate_amount": "0.96",
            "share_pct": "30%",
        },
        {
            "client_account": "888888888",
            "processed_at": "2026-12-17T05:00:00Z",
            "volume_lots": "7.22",
            "status": "Rejected",
            "commission": "99.00",
        },
    ]
    clean = sanitize_exness_verification("990011223", raw_accounts, raw_ar, raw_hist)
    dumped = json.dumps(clean)
    assert clean["found"] is True
    assert clean["account_id"] == "990011223"
    assert clean["destination_account"] == "990011000"
    assert len(clean["recent_rebate_statuses"]) == 1
    assert clean["recent_rebate_statuses"][0]["lots"] == "0.32"
    # Zero IB reward, commission, %, or other client's account leaked!
    assert "45.8" not in dumped
    assert "4.80" not in dumped
    assert "0.96" not in dumped
    assert "80" not in dumped
    assert "30%" not in dumped
    assert "888888888" not in dumped

    svc, _ = _make_service(tmp_path, exness_lookup_fn=lambda acct: clean)
    hdr = {"X-Lunar-Gateway-Key": TEST_KEY}
    code_bad, _ = svc.dispatch("POST", "/internal/lunar/broker/verify-exness", hdr, {"client_account": "abc; rm -rf"})
    assert code_bad == 422
    code_ok, res_ok = svc.dispatch("POST", "/internal/lunar/broker/verify-exness", hdr, {"client_account": "990011223"})
    assert code_ok == 200 and res_ok["found"] is True


def test_winbox_chat_action_gates_brand_money_duplicates_and_dota2(tmp_path: Path) -> None:
    dota_running = [False]
    svc, _ = _make_service(tmp_path, dota2_check_fn=lambda: dota_running[0])
    hdr = {"X-Lunar-Gateway-Key": TEST_KEY}

    # 1. Cross-brand leak on BLACK LIQUIDITY is blocked (422)
    c_leak, r_leak = svc.dispatch(
        "POST",
        "/internal/lunar/winbox/chat-action",
        hdr,
        {
            "channel": "black_liquidity",
            "customer_id": "U_BL_1",
            "display_name": "Trader1",
            "bubbles": ["ทักหา น้องมูน @mooniex ได้เลยครับ"],
        },
    )
    assert c_leak == 422 and r_leak["code"] == "brand_gate_blocked"

    # 2. Concrete money / % promise on @mooniex is blocked (422)
    c_pct, r_pct = svc.dispatch(
        "POST",
        "/internal/lunar/winbox/chat-action",
        hdr,
        {
            "channel": "mooniex",
            "customer_id": "U_MN_1",
            "display_name": "Trader2",
            "bubbles": ["เราคืนรีเบตให้ 80% ทุกออเดอร์ครับ"],
        },
    )
    assert c_pct == 422 and r_pct["code"] == "money_or_pct_blocked"

    # 3. Clean reply while Dota2.exe is running with respect_dota2=True queues and defers without disturbing screen
    dota_running[0] = True
    c_ok, r_ok = svc.dispatch(
        "POST",
        "/internal/lunar/winbox/chat-action",
        hdr,
        {
            "channel": "black_liquidity",
            "customer_id": "U_BL_2",
            "display_name": "Trader3",
            "bubbles": ["สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"],
            "drain_live": True,
            "respect_dota2": True,
        },
    )
    assert c_ok == 202 and r_ok["delivery"] == "deferred_dota2_running"

    # 4. Near-duplicate second send to the same customer is blocked (409)
    c_dup, r_dup = svc.dispatch(
        "POST",
        "/internal/lunar/winbox/chat-action",
        hdr,
        {
            "channel": "black_liquidity",
            "customer_id": "U_BL_2",
            "display_name": "Trader3",
            "bubbles": ["สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"],
        },
    )
    assert c_dup == 409 and r_dup["code"] == "duplicate_outbound"


def test_controlled_skill_proposal_requires_coo_review(tmp_path: Path) -> None:
    svc, coo_alerts = _make_service(tmp_path)
    hdr = {"X-Lunar-Gateway-Key": TEST_KEY}

    c_prop, r_prop = svc.dispatch(
        "POST",
        "/internal/lunar/coo/propose-skill",
        hdr,
        {
            "skill_name": "COS_Standard_LunarChatClosing",
            "channel": "black_liquidity",
            "customer_question": "บัญชี Standard Cent ได้รีเบตเท่า Standard ปกติไหม",
            "proposed_rule": "แจ้งลูกค้าว่าบัญชี Standard Cent คำนวณตามปริมาณ USC Lot จริงของโบรกเกอร์โดยไม่เดาตัวเลข %",
            "rationale": "พบลูกค้าถามซ้ำ 2 ราย",
        },
    )
    assert c_prop == 201
    assert r_prop["status"] == "pending_coo_review"
    assert len(coo_alerts) == 1 and "COO Review Required" in coo_alerts[0]

    # Live SKILL.md was NOT overwritten by LuNar
    _, skill_doc = svc.dispatch("GET", "/internal/lunar/skills/COS_Standard_LunarChatClosing", hdr)
    assert "Standard Cent" not in skill_doc["data"]["content"]

    # COO lists & approves the proposal
    _, listed = svc.dispatch("GET", "/internal/lunar/coo/skill-proposals?status=pending_coo_review", hdr)
    assert len(listed["data"]) == 1
    pid = listed["data"][0]["id"]

    c_rev, r_rev = svc.dispatch(
        "POST",
        "/internal/lunar/coo/review-skill-proposal",
        hdr,
        {"proposal_id": pid, "decision": "approve", "reviewer": "coo-agy", "note": "Approved after CEO ruling"},
    )
    assert c_rev == 200 and r_rev["status"] == "approved"


def test_a_comment_sweep_kept_out_by_the_browser_lock_is_not_ok(monkeypatch) -> None:
    from tools import lunar_gateway_api

    monkeypatch.setattr(lunar_gateway_api, "_release_contabo_9282_owner", lambda *_a: None)
    monkeypatch.setattr(lunar_gateway_api.subprocess, "run", lambda cmd, **_k: subprocess.CompletedProcess(
        cmd, 2, "", "LOCK: home:contabo:9282 is held by synthetic until later"))
    res = lunar_gateway_api._default_run_sweep("bl_comments", live_send=False)
    assert res["lock_held"] is True and res["ok"] is False


@pytest.mark.parametrize("target, code, ok", [
    ("bl_comments", 0, True), ("bl_comments", 2, True), ("bl_comments", 4, False), ("bl_comments", 6, False),
    ("bl_tiktok_dm_followup", 6, True),
])
def test_a_sweep_that_read_nothing_is_not_reported_as_ok(monkeypatch, target, code, ok) -> None:
    from tools import lunar_gateway_api

    monkeypatch.setattr(lunar_gateway_api, "_release_contabo_9282_owner", lambda *_a: None)
    monkeypatch.setattr(lunar_gateway_api.subprocess, "run",
                        lambda cmd, **_k: subprocess.CompletedProcess(cmd, code, "", "synthetic"))
    assert lunar_gateway_api._default_run_sweep(target, live_send=False)["ok"] is ok


def test_default_run_sweep_passes_org_session_id_and_bl_comments_flags(monkeypatch) -> None:
    from tools import lunar_gateway_api

    captured: list[dict[str, Any]] = []

    class _FakeProc:
        def __init__(self, rc: int, out: str = '{"ok": true}', err: str = "") -> None:
            self.returncode = rc
            self.stdout = out
            self.stderr = err

    def fake_run(cmd, *, cwd, env, capture_output, text, timeout, check):
        captured.append({"cmd": list(cmd), "env": dict(env), "timeout": timeout})
        return _FakeProc(2, out='{"stopped": "max_actions"}', err="info: stopped at cap")

    monkeypatch.setattr(lunar_gateway_api.subprocess, "run", fake_run)

    res_comments = lunar_gateway_api._default_run_sweep("bl_comments", live_send=True)
    assert res_comments["ok"] is True
    assert res_comments["exit_code"] == 2
    assert captured[-1]["env"]["ORG_SESSION_ID"] == "lunar-agno-bl_comments"
    assert captured[-1]["env"]["BL_COMMENT_REPLY_LIVE"] == "1"
    assert captured[-1]["env"]["BL_DM_LIVE"] == "1"
    assert captured[-1]["env"]["LUNAR_AGNO_URL"] == "http://127.0.0.1:18791"
    assert "--max-clips" in captured[-1]["cmd"]
    assert "--limit-clips" not in captured[-1]["cmd"]
    assert "--delta" in captured[-1]["cmd"]
    assert "--offense-dm-first" in captured[-1]["cmd"]
    assert "--live" in captured[-1]["cmd"]

    res_dm = lunar_gateway_api._default_run_sweep("bl_tiktok_dm_defense", live_send=True)
    assert res_dm["ok"] is True
    assert captured[-1]["env"]["ORG_SESSION_ID"] == "lunar-agno-bl_tiktok_dm_defense"
    assert "--lock-wait" in captured[-1]["cmd"]
    assert "--gear2-seconds" in captured[-1]["cmd"]
    g2_idx = captured[-1]["cmd"].index("--gear2-seconds")
    assert captured[-1]["cmd"][g2_idx + 1] == "900"

    res_fu = lunar_gateway_api._default_run_sweep("bl_tiktok_dm_followup", live_send=True)
    assert res_fu["ok"] is True
    assert captured[-1]["timeout"] == 240
    lim_idx = captured[-1]["cmd"].index("--limit")
    assert captured[-1]["cmd"][lim_idx + 1] == "3"

    care_kwargs: list[dict[str, Any]] = []
    monkeypatch.setattr(
        lunar_gateway_api.care_runner,
        "run_hourly_batch",
        lambda **kw: care_kwargs.append(kw) or {"ok": True, "status": "idle_zero_tokens"},
    )
    assert lunar_gateway_api._default_run_sweep("care_mooniex", live_send=True)["ok"] is True
    assert care_kwargs[-1]["standby_seconds"] == 900
    assert care_kwargs[-1]["hold_mooniex_rebate_cases"] is True
    assert lunar_gateway_api._default_run_sweep("care_black_liquidity", live_send=True)["ok"] is True
    assert care_kwargs[-1]["standby_seconds"] == 900


def test_lunar_agno_tiktok_comment_and_dm_primary_wiring_and_kb_fixes() -> None:
    from tools import bl_comment_reply
    from tools.bl_dm.lunar import plan_lunar_turn, plan_lunar_turn_or_agno

    # 1. LunarAgnoCommentWriter routes through /v1/chat/turn (bl_tiktok_comment) and records tool_calls
    seen_comment_payloads: list[dict[str, Any]] = []

    def fake_comment_transport(url: str, headers: dict, body: dict) -> dict:
        assert url == "http://127.0.0.1:18791/v1/chat/turn"
        seen_comment_payloads.append(body)
        return {
            "ok": True,
            "action": "reply",
            "confidence": 0.93,
            "bubbles": ["จังหวะลากโซนสภาพคล่องแบบนี้ ทับมือรอก่อนปลอดภัยกว่าครับ."],
            "reason": "insider_voice_ok",
            "model_used": "gemini-3-flash-preview",
            "tool_calls": [{"agent": "PolicyGuard", "tool_name": "check_reply_policy_compliance"}],
        }

    writer = bl_comment_reply.LunarAgnoCommentWriter(
        "http://127.0.0.1:18791",
        transport=fake_comment_transport,
    )
    c_obj = bl_comment_reply.Comment(comment_id="cid-1", author="trader_x", text="เมื่อคืนทองลากกิน SL โหดมาก")
    w_res = writer.write("general", c_obj, clip_title="ทองกวาดสภาพคล่อง")
    assert w_res.action == "reply"
    assert w_res.text == "จังหวะลากโซนสภาพคล่องแบบนี้ ทับมือรอก่อนปลอดภัยกว่าครับ"
    assert "check_reply_policy_compliance" in w_res.analysis
    assert seen_comment_payloads[0]["channel"] == "bl_tiktok_comment"

    # 2. plan_lunar_turn_or_agno routes TikTok DM through /v1/chat/turn (bl_tiktok_dm) with multi-bubble code + tool_calls
    def fake_dm_transport(url: str, body: dict[str, Any]) -> dict[str, Any]:
        assert url == "http://127.0.0.1:18791/v1/chat/turn"
        assert body["channel"] == "bl_tiktok_dm"
        return {
            "ok": True,
            "action": "reply",
            "confidence": 0.95,
            "bubbles": [
                "ได้เลยครับ เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ต พิมพ์คำว่า เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ",
                "ช่องพาร์ทเนอร์ใหม่คัดลอกเลขด้านล่างไปวาง พออนุมัติแล้วเปิดพอร์ต MT5 เพิ่มใหม่แล้วส่งเลขมาเช็กครับ",
                "1076642734510546315",
            ],
            "reason": "exness_migrate_steps",
            "model_used": "gemini-3-flash-preview",
            "tool_calls": [{"agent": "PolicyGuard", "tool_name": "check_reply_policy_compliance"}],
        }

    # `#160`: Turn-1 single-message reply returning 3 bubbles from Agno is clamped to 1 Friend-First bubble
    dm_dec_t1 = plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "ย้ายพาสเนอร์ ครับ"}],
        customer_id="conv-901",
        display_name="SynthTraderA",
        agno_url="http://127.0.0.1:18791",
        agno_transport=fake_dm_transport,
    )
    assert dm_dec_t1.action == "reply"
    assert dm_dec_t1.stage == "turn1_friend_first_confirm"
    assert len(dm_dec_t1.bubbles) == 1
    assert "1076642734510546315" not in dm_dec_t1.reply_text

    # Turn-2+ in Inbox (prior admin turn present) passes full 3-bubble closing + standalone 1076642734510546315
    dm_dec = plan_lunar_turn_or_agno(
        [
            {"direction": "in", "text": "สนใจรีเบต Exness ครับ"},
            {"direction": "out", "text": "สวัสดีครับ สนใจย้ายพาร์ทเนอร์เพื่อขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"},
            {"direction": "in", "text": "ย้ายพาสเนอร์ ครับ"},
        ],
        customer_id="conv-901",
        display_name="SynthTraderA",
        agno_url="http://127.0.0.1:18791",
        agno_transport=fake_dm_transport,
        folder="inbox",
    )
    assert dm_dec.action == "reply"
    assert len(dm_dec.bubbles) == 3
    assert dm_dec.bubbles[-1] == "1076642734510546315"
    assert dm_dec.tool_calls[0]["tool_name"] == "check_reply_policy_compliance"

    # 3. Deterministic KB fallback fixes: (a) 'ย้ายพาสเนอร์', (b) 'ครับ' on Exness wallet confirm, (c) old port trading question
    fb_typo = plan_lunar_turn(
        [
            {"direction": "in", "text": "มีพอร์ต Exness อยู่แล้วครับ"},
            {"direction": "out", "text": "สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"},
            {"direction": "in", "text": "ย้ายพาสเนอร์ ครับ"},
        ]
    )
    assert fb_typo.action == "reply" and "1076642734510546315" in fb_typo.reply_text

    fb_wallet = plan_lunar_turn(
        [
            {"direction": "in", "text": "เลขกระเป๋าเอาจากที่ไหนครับ"},
            {"direction": "out", "text": "สวัสดีครับ หมายถึงโบรกเกอร์ Exness ใช่ไหมครับ จะเอาเลขกระเป๋าไปกรอกสมัครพาร์ทเนอร์เพื่อขอรับรีเบตคืนใช่ไหมครับ"},
            {"direction": "in", "text": "ครับ"},
        ]
    )
    assert fb_wallet.action == "reply" and "1076642734510546315" in fb_wallet.reply_text

    fb_old_port = plan_lunar_turn(
        [
            {"direction": "in", "text": "Exness ครับ"},
            {"direction": "in", "text": "เปิดแล้วแต่เทรดอยู่พอทเดิม จะได้รีเบทไหมครับ"},
        ]
    )
    assert fb_old_port.action == "reply"
    assert "พอร์ตเก่า" in fb_old_port.reply_text and "MT5" in fb_old_port.reply_text


def test_full_thread_transcript_and_avatarless_outbound_double_reply_guard(tmp_path: Path) -> None:
    from tools.bl_dm.browser import DmMessage, ThreadState
    from tools.bl_dm.cli import _reconcile_dm_messages_with_ledger, run_defense
    from tools.bl_dm.intent import load_config
    from tools.bl_dm.ledger import DMLedger
    from tools.bl_dm.lunar import plan_lunar_turn_or_agno

    # 1. Full Thread Transcript ([USER]: / [ADMIN]:) + extracted_facts sent in payload["message"]
    captured_payloads: list[dict[str, Any]] = []

    def capture_transport(url: str, body: dict[str, Any]) -> dict[str, Any]:
        captured_payloads.append(body)
        return {
            "ok": True,
            "action": "reply",
            "confidence": 0.96,
            "bubbles": [
                "เทรดในพอร์ตเก่าที่เปิดก่อนผูกพาร์ทเนอร์รีเบตจะยังไม่เข้าครับ ต้องโอนเงินภายในมาเทรดพอร์ต MT5 ที่เปิดเพิ่มใหม่หลังผูกพาร์ทเนอร์ครับ"
            ],
            "reason": "answered_pending_old_port_q",
            "model_used": "gemini-3-flash-preview",
            "tool_calls": [{"agent": "LuNar", "tool_name": "check_reply_policy_compliance"}],
        }

    dec = plan_lunar_turn_or_agno(
        [
            {"direction": "in", "text": "เปิดแล้วแต่เทรดอยู่พอทเดิม จะได้รีเบทไหมครับ"},
            {"direction": "out", "text": "สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"},
            {"direction": "in", "text": "Exness ครับ"},
            {"direction": "out", "text": "เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ"},
            {"direction": "in", "text": "ไม่เคยครับ"},
        ],
        customer_id="conv-full-1",
        display_name="SynthFull",
        agno_url="http://127.0.0.1:18791",
        agno_transport=capture_transport,
    )
    assert dec.action == "reply"
    sent_msg = captured_payloads[0]["message"]
    assert "[FULL_THREAD_TRANSCRIPT]" in sent_msg
    assert "[USER]: เปิดแล้วแต่เทรดอยู่พอทเดิม จะได้รีเบทไหมครับ" in sent_msg
    assert "[ADMIN]: เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ" in sent_msg
    assert "[USER]: ไม่เคยครับ" in sent_msg
    ef = captured_payloads[0]["metadata"]["extracted_facts"]
    assert ef["broker"] == "exness"
    assert ef["has_existing_account"] is True
    assert "เปิดแล้วแต่เทรดอยู่พอทเดิม จะได้รีเบทไหมครับ" in ef["earlier_user_questions"]

    # 2. Hard P0 Guard: even if TikTok DOM omitted our avatar on our trailing bubble (so DOM reads direction='in'),
    # ledger reconciliation detects it was our own outbound bubble and skips (`already_replied`, 0 duplicate sends)!
    reconciled = _reconcile_dm_messages_with_ledger(
        [
            DmMessage(direction="in", text="Exness ครับ", kind="text"),
            DmMessage(direction="in", text="เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ", kind="text"),  # avatarless out bubble
        ],
        [
            {"direction": "out", "text": "เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ"},
            {"direction": "in", "text": "Exness ครับ"},
            {"direction": "in", "text": "เปิดแล้วแต่เทรดอยู่พอทเดิม จะได้รีเบทไหมครับ"},
        ],
    )
    assert reconciled[-1]["direction"] == "out"
    assert reconciled[0]["text"] == "เปิดแล้วแต่เทรดอยู่พอทเดิม จะได้รีเบทไหมครับ"

    sent_live: list[list[str]] = []

    class _StubBrowser:
        dry_run = False

        def read_conversation(self, cid: str, *, allow_unread: bool = False, folder: str = "auto") -> ThreadState:
            return ThreadState(
                handle="synth_wait_user",
                conv_id=cid,
                folder=folder,
                exists=True,
                messages=[
                    DmMessage(direction="in", text="Exness ครับ", kind="text"),
                    DmMessage(direction="in", text="เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ", kind="text"),
                ],
            )

        def reply_conversation(self, cid: str, parts: list[str], *, folder: str = "auto") -> dict[str, Any]:
            sent_live.append(list(parts))
            return {"conv_id": cid, "handle": "synth_wait_user", "parts": parts, "sent_parts": len(parts), "status": "sent"}

    with DMLedger(tmp_path / "dm_guard_state") as ledger:
        conv = ledger.upsert_conversation("synth_wait_user", external_id="c-guard-1", stage="replied")
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="synth_wait_user",
            direction="out",
            mode="defense",
            intent="rebate",
            text="เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ",
            status="sent",
        )
        out = run_defense(
            [],
            ledger=ledger,
            config=load_config(),
            browser=_StubBrowser(),  # type: ignore[arg-type]
            private_vars={},
            live=True,
            conv_targets=[{"conv_id": "c-guard-1", "folder": "inbox"}],
            engine="lunar",
        )
        assert out["handled"][0]["action"] == "none"
        assert out["handled"][0]["reason"] == "already_replied"
        assert sent_live == []


def test_pinned_multi_tab_session_bring_to_front_and_presend_bot_url_assert() -> None:
    import pytest
    from lib.care.browser_sender import PinnedMultiTabLineOaSession, WinboxPlaywrightDriver
    from lib.care.channels import BLACK_LIQUIDITY_PROFILE, MOONIEX_PROFILE

    class _FakePage:
        def __init__(self, url: str) -> None:
            self.url = url
            self.front_calls = 0
            self.closed = False
            self.gotos: list[str] = []

        def bring_to_front(self) -> None:
            self.front_calls += 1

        def set_viewport_size(self, _sz: dict) -> None:
            pass

        def goto(self, u: str, timeout: int = 45000) -> None:
            self.url = u
            self.gotos.append(u)

        def wait_for_timeout(self, _ms: int) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    tab_bl = _FakePage(BLACK_LIQUIDITY_PROFILE.oa_chat_url)
    tab_mx = _FakePage(MOONIEX_PROFILE.oa_chat_url)

    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = [tab_bl, tab_mx]

        def new_page(self) -> _FakePage:
            p = _FakePage("")
            self.pages.append(p)
            return p

    ctx = _FakeCtx()
    fake_pw = type(
        "PW",
        (),
        {
            "chromium": type(
                "Ch",
                (),
                {"connect_over_cdp": staticmethod(lambda _u, **kw: type("B", (), {"contexts": [ctx]})())},
            )(),
            "stop": staticmethod(lambda: None),
        },
    )()

    with PinnedMultiTabLineOaSession(pw_factory=lambda: fake_pw) as sess:
        assert sess.detect_foreground_channel_slug([MOONIEX_PROFILE, BLACK_LIQUIDITY_PROFILE]) == "mooniex"
        drv_bl, ms_bl = sess.switch_channel(BLACK_LIQUIDITY_PROFILE)
        assert ms_bl < 200.0
        assert tab_bl.front_calls == 1
        assert tab_bl.gotos == []

        drv_mx, ms_mx = sess.switch_channel(MOONIEX_PROFILE)
        assert ms_mx < 200.0
        assert tab_mx.front_calls == 1
        assert len(sess.switch_events) == 2
        assert sess.switch_events[1]["from_channel"] == "black_liquidity"
        assert sess.switch_events[1]["to_channel"] == "mooniex"

        # Mutating tab URL to another channel MUST trip Pre-Send Channel Assert before typing/clicking Send!
        tab_mx.url = BLACK_LIQUIDITY_PROFILE.oa_chat_url
        with pytest.raises(RuntimeError, match="channel_url_mismatch"):
            drv_mx.stage_text("สวัสดีครับ")

    # Pinned tabs are NEVER closed on session exit!
    assert tab_bl.closed is False
    assert tab_mx.closed is False


def test_unified_line_oa_dispatch_standby_15m_60m_cap_adaptive_settle_and_mooniex_rebate_hold(tmp_path: Path, monkeypatch) -> None:
    # care_runner escalates through care_outbox, not notify_coo_fn: fake it or a real room is messaged.
    monkeypatch.setattr("tools.care_outbox.notify_coo_escalation", lambda **_k: True)
    from datetime import datetime, timedelta, timezone
    from tools import care_outbox, care_runner
    from tools.lunar_gateway_api import LunarGatewayService

    t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)

    # 1. Adaptive Typing-Settle: short text (<=24 chars) settles at 35s; long/media settles at 75s
    short_row = {
        "id": 1,
        "sender_id": "Ushort",
        "message_type": "text",
        "payload": {"text": "Exness ครับ"},
        "status": "ready",
        "created_at": (t0 - timedelta(seconds=40)).isoformat(),
    }
    long_row = {
        "id": 2,
        "sender_id": "Ulong",
        "message_type": "text",
        "payload": {"text": "สวัสดีครับ อยากสอบถามขั้นตอนย้ายพาร์ทเนอร์ไปรับรีเบตของช่องหน่อยครับ"},
        "status": "ready",
        "created_at": (t0 - timedelta(seconds=40)).isoformat(),
    }
    settled, debounced = care_runner._filter_typing_settled_queue_rows([short_row, long_row], now_utc=t0, settle_seconds=75.0)
    assert [r["id"] for r in settled] == [1]
    assert debounced == 1

    # 2. 15m sliding standby + 60m hard cap + immediate clear on closing/escalation
    conn, _, _ = care_outbox.open_runtime(tmp_path / "sb.db", account_slug="black_liquidity")
    try:
        u1 = care_runner.mark_care_standby(conn, customer_id="U1", display_name="Trader1", now_utc=t0, duration_s=900, hard_cap_s=3600)
        assert care_runner._parse_iso_utc(u1) == t0 + timedelta(minutes=15)
        # Continuous active replies every 10m slide +15m until hitting the 60m hard cap at +50m (t0 + 60m, NOT +65m!)
        for mins in (10, 20, 30, 40):
            care_runner.mark_care_standby(
                conn,
                customer_id="U1",
                display_name="Trader1",
                now_utc=t0 + timedelta(minutes=mins),
                duration_s=900,
                hard_cap_s=3600,
            )
        u2 = care_runner.mark_care_standby(
            conn,
            customer_id="U1",
            display_name="Trader1",
            now_utc=t0 + timedelta(minutes=50),
            duration_s=900,
            hard_cap_s=3600,
        )
        assert care_runner._parse_iso_utc(u2) == t0 + timedelta(minutes=60)
        care_runner.clear_care_standby(conn, customer_id="U1")
        assert care_runner.list_active_care_standby(conn, now_utc=t0 + timedelta(minutes=51)) == []
    finally:
        conn.close()

    # 3. Unified Single-Writer LINE OA Dispatch:
    #    - Gear-2 idle returns 0 tokens & 0 browser opens
    #    - @mooniex Rebate inquiry is HELD untouched (0 outbox bubbles) while @mooniex general question
    #      AND @BL 4-bubble Exness migration are answered via LuNar Agno!
    care_dir = tmp_path / "care_dbs"
    ready_by_slug: dict[str, list[dict[str, Any]]] = {"mooniex": [], "black_liquidity": []}

    svc = LunarGatewayService(
        api_key="test-fixture-gateway-placeholder",
        proposals_db=tmp_path / "props.db",
        care_db_dir=care_dir,
        fetch_ready_fn=lambda **kw: {
            "ok": True,
            "source": "auto:care_queue",
            "rows": list(ready_by_slug.get(kw.get("account_slug", "mooniex"), [])),
        },
        notify_coo_fn=lambda _b: True,
        drain_fn=lambda **kw: {"ok": True, "outcomes": {}},
    )
    hdr = {"X-Lunar-Gateway-Key": "test-fixture-gateway-placeholder"}

    c_idle, r_idle = svc.dispatch("POST", "/internal/lunar/line-oa/dispatch", hdr, {"mode": "gear2_standby", "live_send": False})
    assert c_idle == 200
    assert r_idle["status"] == "idle_zero_tokens_zero_browser"
    assert r_idle["tab_switches"] == 0

    ready_by_slug["mooniex"] = [
        {
            "id": 101,
            "sender_id": "UmxRebate",
            "display_name": "SynthRebateClient",
            "message_type": "text",
            "payload": {"text": "ทำไมรีเบตเมื่อวานยังไม่เข้าครับ"},
            "status": "ready",
            "created_at": (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(),
        },
        {
            "id": 102,
            "sender_id": "UmxGeneral",
            "display_name": "SynthGeneralClient",
            "message_type": "text",
            "payload": {"text": "สวัสดีครับ ขอสอบถามวิธีใช้งาน MT5 บนมือถือหน่อยครับ"},
            "status": "ready",
            "created_at": (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(),
        },
    ]
    ready_by_slug["black_liquidity"] = [
        {
            "id": 201,
            "sender_id": "UblMigrate",
            "display_name": "SynthBlTrader",
            "message_type": "text",
            "payload": {"text": "มีพอร์ต Exness อยู่แล้ว ขอขั้นตอนย้ายพาร์ทเนอร์รับรีเบตครับ"},
            "status": "ready",
            "created_at": (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(),
        }
    ]

    def fake_agno_http(url: str, _headers: Any, payload: dict[str, Any], _timeout: float) -> dict[str, Any]:
        assert url.endswith("/v1/chat/turn")
        if payload["channel"] == "black_liquidity":
            return {
                "ok": True,
                "action": "reply",
                "confidence": 0.96,
                "bubbles": [
                    "ได้เลยครับ เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ต พิมพ์คำว่า เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ",
                    "https://one.exnessonelink.com/a/111155019",
                    "วางลิงก์หรือเลขด้านล่างในช่องพาร์ทเนอร์ใหม่ พออนุมัติเปิดพอร์ต MT5 เพิ่มแล้วส่งเลขมาให้ผมเช็กครับ",
                    "1076642734510546315",
                ],
                "reason": "stage3a_exness_migrate_steps",
                "model_used": "gemini-3-flash-preview",
                "tool_calls": [{"agent": "PolicyGuard", "tool_name": "check_reply_policy_compliance"}],
            }
        return {
            "ok": True,
            "action": "reply",
            "confidence": 0.95,
            "bubbles": ["ดาวน์โหลดแอป MetaTrader 5 บนมือถือแล้วค้นหาชื่อเซิร์ฟเวอร์เพื่อล็อกอินได้เลยครับ ติดตรงไหนแจ้งแอดมินได้ครับ"],
            "reason": "general_mt5_help",
            "model_used": "gemini-3-flash-preview",
            "tool_calls": [{"agent": "PolicyGuard", "tool_name": "check_reply_policy_compliance"}],
        }

    svc.care_batch_fn = lambda **kw: care_runner.run_hourly_batch(
        **kw,
        mark_done_fn=lambda _ids: None,
        turn_fn=lambda **tkw: care_runner.invoke_care_llm_turn(
            **tkw,
            env={"LUNAR_AGNO_URL": "http://127.0.0.1:18791"},
            http_post_fn=fake_agno_http,
        ),
    )

    c_disp, r_disp = svc.dispatch(
        "POST",
        "/internal/lunar/line-oa/dispatch",
        hdr,
        {"mode": "gear1_batch", "live_send": False, "hold_mooniex_rebate_cases": True},
    )
    assert c_disp == 200 and r_disp["ok"] is True
    mx_threads = {t["customer_id"]: t for t in r_disp["channels"]["mooniex"]["threads"]}
    assert mx_threads["UmxRebate"]["action"] == "held_mooniex_rebate_case"
    assert mx_threads["UmxRebate"]["outbox_id"] is None
    assert mx_threads["UmxGeneral"]["action"] == "reply"
    assert mx_threads["UmxGeneral"]["outbox_id"] is not None
    assert mx_threads["UmxGeneral"]["model"] == "lunar_agno:gemini-3-flash-preview"

    bl_threads = {t["customer_id"]: t for t in r_disp["channels"]["black_liquidity"]["threads"]}
    assert bl_threads["UblMigrate"]["action"] == "reply"
    assert bl_threads["UblMigrate"]["outbox_id"] is not None
    assert bl_threads["UblMigrate"]["model"] == "lunar_agno:gemini-3-flash-preview"
    # Stage 3 onboarding keeps 15m Standby armed so Gear-2 catches the trader's new MT5 ID immediately!
    assert bl_threads["UblMigrate"]["standby_until"] is not None


def test_bl_tiktok_dm_followup_skips_under_24h_in_sqlite_with_zero_browser_opens(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone
    from tools.bl_dm.cli import run_followup
    from tools.bl_dm.intent import load_config
    from tools.bl_dm.ledger import DMLedger

    now_utc = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
    recent_iso = (now_utc - timedelta(hours=3)).isoformat(timespec="seconds").replace("+00:00", "Z")

    class _ExplodingBrowser:
        dry_run = False

        def read_conversation(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("Browser should NOT be opened when all follow-up candidates are < 24h!")

    with DMLedger(tmp_path / "fu_fast") as ledger:
        conv = ledger.upsert_conversation("synth_recent_dm", external_id="conv-recent-1", stage="replied", now_iso=recent_iso)
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="synth_recent_dm",
            direction="out",
            mode="defense",
            intent="rebate",
            text="สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ",
            ts=recent_iso,
            status="sent",
        )
        out = run_followup(
            ledger=ledger,
            config=load_config(),
            browser=_ExplodingBrowser(),  # type: ignore[arg-type]
            private_vars={},
            live=False,
            now=now_utc,
            limit=10,
        )
        assert out["followed_up_count"] == 0
        assert len(out["checked"]) == 1
        assert out["checked"][0]["reason"].startswith("not_due_yet:")


def test_default_run_sweep_releases_home_lock_on_timeout_and_flags_lock_held_for_fast_retry(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    import subprocess
    from tools import lunar_gateway_api

    released_owners: list[str] = []
    monkeypatch.setattr(
        lunar_gateway_api,
        "_release_contabo_9282_owner",
        lambda owner: released_owners.append(owner),
    )

    def timeout_run(cmd: Any, **kw: Any) -> Any:
        budget = float(cmd[cmd.index("--time-budget-sec") + 1])
        assert budget + 20 < kw["timeout"] <= 360                # it stops itself before the kill
        assert cmd[cmd.index("--max-clips") + 1] == "8"
        assert cmd[cmd.index("--max-replies-per-run") + 1] == "3"
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=210, output="partial_out")

    monkeypatch.setattr(lunar_gateway_api.subprocess, "run", timeout_run)
    res_to = lunar_gateway_api._default_run_sweep("bl_comments", live_send=True)
    assert res_to["ok"] is False
    assert res_to["exit_code"] == 124
    assert released_owners == ["lunar-agno-bl_comments"]
    assert lunar_gateway_api.BL_COMMENTS_BUDGET_S == 165

    class _LockHeldProc:
        returncode = 2
        stdout = '{"error": "HomeLockHeld: home:contabo:9282 held by lunar-agno-bl_comments"}'
        stderr = ""

    monkeypatch.setattr(lunar_gateway_api.subprocess, "run", lambda cmd, **kw: _LockHeldProc())
    res_lh = lunar_gateway_api._default_run_sweep("bl_tiktok_dm_defense", live_send=True)
    assert res_lh["ok"] is False
    assert res_lh["lock_held"] is True
    assert res_lh["error"] == "home_lock_held_retry_needed"
    assert released_owners[-1] == "lunar-agno-bl_tiktok_dm_defense"

    svc, _ = _make_service(tmp_path, sweep_fn=lambda target, *, live_send: res_lh)
    hdr = {"X-Lunar-Gateway-Key": TEST_KEY}
    code_disp, body_disp = svc.dispatch(
        "POST",
        "/internal/lunar/tiktok/dispatch",
        hdr,
        {"mode": "gear1_dm", "live_send": True},
    )
    assert code_disp == 200
    assert body_disp["ok"] is False
    assert body_disp["lock_held"] is True


def test_followup_error_summary_preserves_page_error_and_scrubs_text(
    monkeypatch: Any,
) -> None:
    import json as _json
    from tools import lunar_gateway_api

    monkeypatch.setattr(lunar_gateway_api, "_release_contabo_9282_owner", lambda _owner: None)
    payload = {
        "mode": "live",
        "stopped_reason": "page_error",
        "checked": [
            {"user_handle": "@secret_user", "action": "skipped", "reason": "page_error:TimeoutError"},
            *[
                {
                    "user_handle": f"@wait_{i}",
                    "action": "skipped",
                    "reason": f"not_due_yet:27.{i:02d}h<47h",
                    "stage": "wait_followup_window",
                    "text": "ข้อความลูกค้าที่ไม่ควรหลุด",
                }
                for i in range(12)
            ],
        ],
    }

    class _PageErrProc:
        returncode = 1
        stdout = _json.dumps(payload, ensure_ascii=False)
        stderr = ""

    monkeypatch.setattr(lunar_gateway_api.subprocess, "run", lambda cmd, **kw: _PageErrProc())
    res = lunar_gateway_api._default_run_sweep("bl_tiktok_dm_followup", live_send=False)
    assert res["ok"] is False
    assert res["lock_held"] is False
    assert "stopped_reason=page_error" in res["error"]
    assert "page_error:TimeoutError" in res["error"]
    assert "exit_code=1" in res["error"]
    assert "not_due_yet" not in res["error"]
    assert "@secret_user" not in res["error"]
    assert "@wait_" not in res["error"]
    assert "ข้อความลูกค้า" not in res["error"]



def test_main_starts_and_logs_box_name(tmp_path, monkeypatch, capsys):
    """main() must reach serve_forever: a renamed argparse dest once crashed it on the log line."""
    from tools import lunar_gateway_api as gw

    served = []

    class FakeServer:
        def __init__(self, addr, handler):
            self.addr = addr

        def serve_forever(self):
            served.append(self.addr)

        def server_close(self):
            pass

    monkeypatch.setattr(gw, "ThreadingHTTPServer", FakeServer)
    rc = gw.main([
        "--port", "1", "--key-file", str(tmp_path / "key"),
        "--proposals-db", str(tmp_path / "p.db"), "--coo-box", "box-x",
    ])
    assert rc == 0
    assert served == [("127.0.0.1", 1)]
    assert "cos=box-x" in capsys.readouterr().err


class _FakeHttpResp:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHttpResp":
        return self

    def __exit__(self, *_a: Any) -> bool:
        return False


def test_xm_tier1_step_a1_fast_31d_hit_returns_immediately_and_sanitizes(monkeypatch: Any) -> None:
    from tools import lunar_gateway_api as gw

    calls: list[tuple[str, float | None]] = []

    def _fake_urlopen(req: Any, timeout: float | None = None):
        calls.append((req.full_url, timeout))
        return _FakeHttpResp(
            200,
            {
                "accounts": [
                    {
                        "traderId": "42475504",
                        "accountType": "Standard",
                        "campaign": "MoonieX (BL)",
                        "valid": "Yes",
                        "commission": "18.50",
                        "ib_reward": "99.99",
                        "rebate_percent": "80%",
                    },
                    {
                        "traderId": "99999999",
                        "accountType": "Ultra Low",
                        "campaign": "Other",
                        "email": "other@example.com",
                    },
                ]
            },
        )

    monkeypatch.setattr(gw.urllib.request, "urlopen", _fake_urlopen)
    res = gw._xm_lookup_tier1_api(
        "42475504",
        env={"SOMPONG_INTERNAL_KEY": "fake_" + "internal_key", "LUNAR_PARTNER_API_URL": "http://127.0.0.1:3011"},
    )
    assert res is not None and res["found"] is True
    assert res["account_id"] == "42475504"
    assert res["account_type"] == "Standard"
    assert res["campaign"] == "MoonieX (BL)"
    assert res["valid_status"] == "Yes"
    assert len(calls) == 1
    assert "/internal/sompong/partner/accounts?broker=xm&from=" in calls[0][0]
    assert "2019-01-01" not in calls[0][0]
    assert calls[0][1] == 10.0
    dumped = json.dumps(res)
    for forbidden in ("18.50", "99.99", "80%", "99999999", "other@example.com"):
        assert forbidden not in dumped


def test_xm_tier1_step_a1_enriches_or_preserves_found_on_lookup_timeout(monkeypatch: Any) -> None:
    from tools import lunar_gateway_api as gw

    calls: list[tuple[str, float | None]] = []

    def _fake_enrich_timeout(req: Any, timeout: float | None = None):
        calls.append((req.full_url, timeout))
        if "/partner/accounts?" in req.full_url:
            return _FakeHttpResp(
                200,
                {"accounts": [{"traderId": "42475504", "campaign": "MoonieX (BL)", "valid": "Yes"}]},
            )
        raise TimeoutError("partner/lookup timed out")

    monkeypatch.setattr(gw.urllib.request, "urlopen", _fake_enrich_timeout)
    res_fb = gw._xm_lookup_tier1_api(
        "42475504",
        env={"SOMPONG_INTERNAL_KEY": "fake_" + "internal_key"},
    )
    assert res_fb is not None and res_fb["found"] is True
    assert res_fb["account_id"] == "42475504"
    assert res_fb["campaign"] == "MoonieX (BL)"
    assert len(calls) == 2
    assert "/partner/accounts?" in calls[0][0] and calls[0][1] == 10.0
    assert "/partner/lookup?" in calls[1][0] and calls[1][1] == 25.0

    # When partner/lookup succeeds with accountType, return the enriched result.
    calls.clear()

    def _fake_enrich_ok(req: Any, timeout: float | None = None):
        calls.append((req.full_url, timeout))
        if "/partner/accounts?" in req.full_url:
            return _FakeHttpResp(
                200,
                {"accounts": [{"traderId": "42475504", "campaign": "MoonieX (BL)", "valid": "Yes"}]},
            )
        return _FakeHttpResp(
            200,
            {
                "accounts": [
                    {
                        "traderId": "42475504",
                        "accountType": "Ultra Low Standard",
                        "campaign": "MoonieX (BL)",
                        "valid": "Yes",
                        "commission": "5.55",
                    }
                ]
            },
        )

    monkeypatch.setattr(gw.urllib.request, "urlopen", _fake_enrich_ok)
    res_enr = gw._xm_lookup_tier1_api(
        "42475504",
        env={"SOMPONG_INTERNAL_KEY": "fake_" + "internal_key"},
    )
    assert res_enr is not None and res_enr["found"] is True
    assert res_enr["account_type"] == "Ultra Low Standard"
    assert "5.55" not in json.dumps(res_enr)


def test_xm_tier1_step_a1_miss_falls_through_to_step_a2_lookup(monkeypatch: Any) -> None:
    from tools import lunar_gateway_api as gw

    calls: list[tuple[str, float | None]] = []
    lookup_rows: list[dict[str, Any]] = [
        {"traderId": "11223344", "accountType": "Standard", "campaign": "MoonieX (MYP)", "valid": "Yes"}
    ]

    def _fake_urlopen(req: Any, timeout: float | None = None):
        calls.append((req.full_url, timeout))
        if "/partner/accounts?" in req.full_url:
            return _FakeHttpResp(200, {"accounts": []})
        return _FakeHttpResp(200, {"accounts": lookup_rows})

    monkeypatch.setattr(gw.urllib.request, "urlopen", _fake_urlopen)
    res_hit = gw._xm_lookup_tier1_api(
        "11223344",
        env={"SOMPONG_INTERNAL_KEY": "fake_" + "internal_key"},
    )
    assert res_hit is not None and res_hit["found"] is True and res_hit["account_type"] == "Standard"
    assert len(calls) == 2 and calls[1][1] == 25.0

    # Also returns found=False when both A1 and A2 miss.
    calls.clear()
    lookup_rows.clear()
    res_miss = gw._xm_lookup_tier1_api(
        "11223344",
        env={"SOMPONG_INTERNAL_KEY": "fake_" + "internal_key"},
        timeout_s=18.0,
    )
    assert res_miss is not None and res_miss["found"] is False
    assert len(calls) == 2 and calls[0][1] == 10.0 and calls[1][1] == 18.0


def test_xm_tier1_direct_token_queries_31d_before_2019(monkeypatch: Any) -> None:
    from tools import lunar_gateway_api as gw

    calls: list[tuple[str, float | None]] = []
    mode = {"hit_31d": True}

    def _fake_urlopen(req: Any, timeout: float | None = None):
        calls.append((req.full_url, timeout))
        if "trader-list/auto-rebate" in req.full_url:
            if "startTime=2019-01-01" in req.full_url:
                return _FakeHttpResp(
                    200,
                    {"data": [{"traderId": "55667788", "accountType": "Standard", "campaign": "XM-OLD"}]},
                )
            if mode["hit_31d"]:
                return _FakeHttpResp(200, {"data": [{"traderId": "55667788", "valid": "Yes", "commission": "7.77"}]})
            return _FakeHttpResp(200, {"data": []})
        # trader-list enrichment call for 31d hit
        return _FakeHttpResp(
            200,
            {"data": [{"traderId": "55667788", "accountType": "Micro", "campaign": "MoonieX (BL)"}]},
        )

    monkeypatch.setattr(gw.urllib.request, "urlopen", _fake_urlopen)
    tok = "fake_" + "xm_tok_val"
    res_fast = gw._xm_lookup_tier1_api("55667788", env={"XM_API_TOKEN": tok})
    assert res_fast is not None and res_fast["found"] is True
    assert res_fast["account_type"] == "Micro" and res_fast["campaign"] == "MoonieX (BL)"
    assert "7.77" not in json.dumps(res_fast)
    assert all("2019-01-01" not in u for u, _t in calls)
    assert "trader-list/auto-rebate" in calls[0][0] and calls[0][1] == 15.0
    assert "trader-list?" in calls[1][0] and calls[1][1] == 10.0

    # On 31d miss, falls back to 2019-01-01 with timeout >= 25.0.
    calls.clear()
    mode["hit_31d"] = False
    res_old = gw._xm_lookup_tier1_api("55667788", env={"XM_API_TOKEN": tok})
    assert res_old is not None and res_old["found"] is True and res_old["campaign"] == "XM-OLD"
    assert len(calls) == 2
    assert "2019-01-01" not in calls[0][0]
    assert "startTime=2019-01-01T00%3A00%3A00" in calls[1][0] and calls[1][1] == 25.0
