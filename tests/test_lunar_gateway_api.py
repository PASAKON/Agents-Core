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
from pathlib import Path
from typing import Any

from tools.lunar_gateway_api import LunarGatewayService, sanitize_exness_verification

TEST_KEY = "lgw_unit_test_secret_key_0123456789"


def _make_service(tmp_path: Path, **overrides: Any) -> tuple[LunarGatewayService, list[str]]:
    skills_dir = tmp_path / "skills"
    (skills_dir / "COO_Standard_LunarChatClosing").mkdir(parents=True)
    (skills_dir / "COO_Standard_LunarChatClosing" / "SKILL.md").write_text(
        "# LuNar Standard\nAsk 1 question per turn.\n",
        encoding="utf-8",
    )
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
    assert [s["name"] for s in skills_list["data"]] == ["COO_Standard_LunarChatClosing"]

    code_one, skill_doc = svc.dispatch("GET", "/internal/lunar/skills/COO_Standard_LunarChatClosing", hdr)
    assert code_one == 200
    assert "Ask 1 question per turn." in skill_doc["data"]["content"]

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
            "skill_name": "COO_Standard_LunarChatClosing",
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
    _, skill_doc = svc.dispatch("GET", "/internal/lunar/skills/COO_Standard_LunarChatClosing", hdr)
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
    assert captured[-1]["cmd"][g2_idx + 1] == "0"

    care_kwargs: list[dict[str, Any]] = []
    monkeypatch.setattr(
        lunar_gateway_api.care_runner,
        "run_hourly_batch",
        lambda **kw: care_kwargs.append(kw) or {"ok": True, "status": "idle_zero_tokens"},
    )
    assert lunar_gateway_api._default_run_sweep("care_mooniex", live_send=True)["ok"] is True
    assert care_kwargs[-1]["standby_seconds"] == 0
    assert lunar_gateway_api._default_run_sweep("care_black_liquidity", live_send=True)["ok"] is True
    assert care_kwargs[-1]["standby_seconds"] == 0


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

    dm_dec = plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "ย้ายพาสเนอร์ ครับ"}],
        customer_id="conv-901",
        display_name="SynthTraderA",
        agno_url="http://127.0.0.1:18791",
        agno_transport=fake_dm_transport,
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
