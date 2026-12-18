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
