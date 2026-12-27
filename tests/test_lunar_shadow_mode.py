"""Offline tests for LuNar stateless shadow mode (zero send path, spend cap, privacy, 14d prune, summary, and 3 Round 4 fixes)."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from lib.care import lunar_rules as rules
from lib.care import lunar_shadow as sh
from lib.care.outbound_facts import check_outbound_facts
from lib.spend_gate import SpendGateRefused
from tools import lunar_shadow_summary as summary_tool

ROOT = Path(__file__).resolve().parent.parent


def _fake_gemini_resp(
    action: str = "reply",
    intent: str = "other",
    bubbles: list[str] | None = None,
    *,
    in_tok: int = 1200,
    cand_tok: int = 80,
    think_tok: int = 120,
) -> dict[str, Any]:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "action": action,
                                    "intent": intent,
                                    "confidence": 0.95,
                                    "bubbles": bubbles if bubbles is not None else ["ยินดีครับ ตอนนี้ใช้โบรกไหนอยู่ครับ"],
                                    "reason": "test",
                                },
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


def _make_reservation_cls(*, refuse: bool = False, events: list[tuple[str, float | None]] | None = None) -> Any:
    log = events if events is not None else []

    class _Res:
        def __init__(self, **kw: Any) -> None:
            self.amount = float(kw.get("amount") or 0.0)

        def reserve(self) -> str:
            if refuse:
                log.append(("refused", self.amount))
                raise SpendGateRefused("cap reached")
            log.append(("reserve", self.amount))
            return "sp-test"

        def settle(self, actual: float) -> None:
            log.append(("settle", float(actual)))

        def release(self) -> None:
            log.append(("release", None))

    return _Res


def test_shadow_modules_have_zero_send_or_enqueue_imports() -> None:
    forbidden_substrings = (
        "browser_sender",
        "care.sender",
        "care.outbox",
        "care_outbox",
        "line_sender",
        "tiktok_sender",
        "bl_dm.cli",
    )
    for rel in ("lib/care/lunar_shadow.py", "tools/lunar_shadow_summary.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in forbidden_substrings:
                        assert bad not in alias.name, f"{rel} imports forbidden {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for bad in forbidden_substrings:
                    assert bad not in mod, f"{rel} imports forbidden {mod}"
                for alias in node.names:
                    assert alias.name not in ("enqueue", "Outbox", "send_reply", "send_push"), (
                        f"{rel} imports forbidden symbol {alias.name}"
                    )
            elif isinstance(node, ast.Attribute):
                assert node.attr != "enqueue", f"{rel} calls .enqueue"


def test_repo_default_config_is_off_and_no_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = sh.load_shadow_config(ROOT / "config" / "care.yaml")
    assert cfg.enabled is False
    assert cfg.retention_days == 14
    assert cfg.daily_cap_usd > 0

    spawned: list[Any] = []
    monkeypatch.setattr(threading, "Thread", lambda *a, **kw: spawned.append((a, kw)))
    assert sh.schedule_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        inbound="สวัสดีครับ",
        config_path=ROOT / "config" / "care.yaml",
    ) is False
    assert spawned == []
    assert sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        inbound="สวัสดีครับ",
        config_path=ROOT / "config" / "care.yaml",
    ) is None


def test_store_dir_inside_git_is_refused() -> None:
    inside = ROOT / "state" / "should-be-refused-shadow"
    with pytest.raises(ValueError, match="outside git"):
        sh.assert_store_dir_outside_git(inside)


def test_privacy_0600_mode_and_14day_auto_prune(tmp_path: Path) -> None:
    store = tmp_path / "shadow-store"
    store.mkdir()
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)  # 17:00 BKK

    # Create files: 16 days old (delete), 15 days old (delete), 14 days old (keep), today (keep), unrelated (keep)
    (store / "shadow-2026-12-11.jsonl").write_text("{}\n", encoding="utf-8")
    (store / "shadow-2026-12-12.jsonl").write_text("{}\n", encoding="utf-8")
    (store / "shadow-2026-12-13.jsonl").write_text("{}\n", encoding="utf-8")
    (store / "notes.txt").write_text("keep\n", encoding="utf-8")

    cfg = sh.LunarShadowConfig(enabled=True, daily_cap_usd=0.50, retention_days=14, store_dir=store)
    events: list[tuple[str, float | None]] = []
    rec = sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        agno_bubbles=[
            "สวัสดีคุณสมชาย ใจดี รหัสลับ https://evil.example/fake และโค้ด MNVIP30 โอนทุกวันอังคารครับ"
        ],
        agno_model="lunar_agno:gemini-3-flash-preview",
        history=[{"direction": "in", "text": "ผมชื่อสมชาย @somchai_secret พอร์ต 998877665"}],
        inbound="ช่วยเช็กพอร์ต 998877665 ให้หน่อยครับ",
        customer_ref="Somchai_998877665_secret",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp(
            "reply",
            "other",
            ["รับทราบครับ ขอเช็กให้สักครู่นะครับ"],
        ),
        reservation_cls=_make_reservation_cls(events=events),
        now=now_dt,
    )
    assert rec is not None and rec["status"] == "ok"
    assert rec["agno_facts"]["ok"] is False
    assert "unverified_url" in rec["agno_facts"]["reason_categories"]
    assert "unverified_code" in rec["agno_facts"]["reason_categories"]
    assert "unverified_day" in rec["agno_facts"]["policy_claim_categories"]
    assert rec["shadow_facts"]["ok"] is True
    assert rec["action_match"] is True
    assert any(k == "reserve" for k, _ in events)
    assert any(k == "settle" for k, _ in events)

    today_file = store / "shadow-2026-12-27.jsonl"
    assert today_file.is_file()
    assert stat.S_IMODE(today_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.stat().st_mode) == 0o700

    raw_text = today_file.read_text(encoding="utf-8")
    for leaked in ("สมชาย", "somchai", "998877665", "evil.example", "MNVIP30", "อังคาร", "Somchai_998877665_secret"):
        assert leaked not in raw_text, f"PII/secret leaked into shadow log: {leaked}"

    # Verify 14-day retention pruning
    assert not (store / "shadow-2026-12-11.jsonl").exists()
    assert not (store / "shadow-2026-12-12.jsonl").exists()
    assert (store / "shadow-2026-12-13.jsonl").exists()
    assert (store / "notes.txt").exists()


def test_daily_cap_and_spend_gate_auto_stop(tmp_path: Path) -> None:
    store = tmp_path / "cap-store"
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    calls = 0

    def counting_post(*_a: Any, **_kw: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _fake_gemini_resp()

    # 1. Tiny daily cap blocks before HTTP call
    cfg_low = sh.LunarShadowConfig(enabled=True, daily_cap_usd=0.0001, store_dir=store)
    r_cap = sh.run_shadow_turn(
        channel_slug="mooniex",
        agno_action="reply",
        inbound="สวัสดีครับ",
        config=cfg_low,
        skill_root=ROOT,
        http_post_fn=counting_post,
        reservation_cls=_make_reservation_cls(),
        now=now_dt,
    )
    assert r_cap is not None and r_cap["status"] == "stopped_daily_cap"
    assert calls == 0

    # 2. SpendGate refusal blocks before HTTP call
    cfg_ok = sh.LunarShadowConfig(enabled=True, daily_cap_usd=1.0, store_dir=store)
    r_gate = sh.run_shadow_turn(
        channel_slug="mooniex",
        agno_action="reply",
        inbound="สวัสดีครับ",
        config=cfg_ok,
        skill_root=ROOT,
        http_post_fn=counting_post,
        reservation_cls=_make_reservation_cls(refuse=True),
        now=now_dt,
    )
    assert r_gate is not None and r_gate["status"] == "stopped_spend_gate"
    assert calls == 0


def test_failure_isolation_and_non_blocking_schedule(tmp_path: Path) -> None:
    store = tmp_path / "err-store"
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    events: list[tuple[str, float | None]] = []
    cfg = sh.LunarShadowConfig(enabled=True, daily_cap_usd=1.0, store_dir=store)

    def boom_post(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise TimeoutError("simulated timeout")

    rec = sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        inbound="สวัสดีครับ",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=boom_post,
        reservation_cls=_make_reservation_cls(events=events),
        now=now_dt,
    )
    assert rec is not None and rec["status"] == "error"
    assert rec["error_kind"] == "TimeoutError"
    assert rec["usd"] > 0  # billed worst-case on dispatched timeout
    assert any(k == "settle" for k, _ in events)

    # Non-blocking daemon thread returns immediately
    done = threading.Event()

    def slow_post(*_a: Any, **_kw: Any) -> dict[str, Any]:
        time.sleep(0.15)
        done.set()
        return _fake_gemini_resp()

    t0 = time.monotonic()
    ok = sh.schedule_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        inbound="สวัสดีครับ",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=slow_post,
        reservation_cls=_make_reservation_cls(),
        now=now_dt,
    )
    elapsed = time.monotonic() - t0
    assert ok is True
    assert elapsed < 0.08
    assert done.wait(timeout=3.0)


def test_daily_summary_script_aggregates_accurately(tmp_path: Path) -> None:
    store = tmp_path / "sum-store"
    store.mkdir()
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    cfg = sh.LunarShadowConfig(enabled=True, daily_cap_usd=0.25, store_dir=store)

    # Turn 1: match (both reply)
    sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        agno_bubbles=["สวัสดีครับ"],
        inbound="สวัสดีครับ",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp("reply", "other", ["ยินดีครับ"]),
        reservation_cls=_make_reservation_cls(),
        now=now_dt,
    )
    # Turn 2: mismatch (agno reply with bad URL, shadow escalate missing money $0)
    sh.run_shadow_turn(
        channel_slug="mooniex",
        agno_action="reply",
        agno_bubbles=["ดูที่ https://bad.example ครับ"],
        inbound="ฝากเงินไปแล้วเงินหายยังไม่เข้าเลยครับ",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("deterministic must skip LLM")),
        reservation_cls=_make_reservation_cls(),
        now=now_dt,
    )
    # Turn 3: stopped_daily_cap
    sh.run_shadow_turn(
        channel_slug="mooniex",
        agno_action="reply",
        inbound="สวัสดีครับ",
        config=sh.LunarShadowConfig(enabled=True, daily_cap_usd=0.0001, store_dir=store),
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp(),
        reservation_cls=_make_reservation_cls(),
        now=now_dt,
    )
    # Old file for --prune
    (store / "shadow-2026-12-01.jsonl").write_text("{}\n", encoding="utf-8")

    s = summary_tool.summarize_day(
        store,
        "2026-12-27",
        daily_cap_usd=0.25,
        pruned_files=sh.prune_old_shadow_files(store, retention_days=14, now=now_dt),
    )
    assert s["total_turns"] == 3
    assert s["compared_turns"] == 2
    assert s["action_match"] == 1
    assert s["action_mismatch"] == 1
    assert s["match_rate"] == 0.5
    assert s["action_matrix"] == {"reply->escalate": 1, "reply->reply": 1}
    assert s["facts_both_sides"]["agno_ok"] == 2
    assert s["facts_both_sides"]["agno_fail"] == 1
    assert s["facts_both_sides"]["agno_reasons"] == {"unverified_url": 1}
    assert s["facts_both_sides"]["shadow_ok"] == 2
    assert s["facts_both_sides"]["shadow_fail"] == 0
    assert s["spend"]["stopped_daily_cap"] == 1
    assert s["spend"]["total_usd"] > 0
    assert s["pruned_files"] == ["shadow-2026-12-01.jsonl"]
    text = summary_tool.format_text_summary(s)
    assert "action match: 1/2 (50.0%)" in text


def test_round4_three_over_escalations_fixed_without_relaxing_gates() -> None:
    # 1. H01: 'ที่นี่ให้คืนเยอะปะครับ' -> asks_rate -> reply asking prev rebate
    assert rules.looks_like_rate_question("ที่นี่ให้คืนเยอะปะครับ") is True
    r1 = rules.apply_lunar_rules("mooniex", inbound="ที่นี่ให้คืนเยอะปะครับ", model_intent="other", model_action="reply", model_bubbles=["รีเบตเราสูงครับ"])
    assert r1["action"] == "reply"
    assert r1["intent"] == "asks_rate"
    assert r1["rule"] == "asks_rate_prev_rebate_first"

    # 2. H03: 'เทียบกับเจ้าอื่นแล้วเรทดีกว่าไหมครับ' -> asks_rate -> reply asking prev rebate
    assert rules.looks_like_rate_question("เทียบกับเจ้าอื่นแล้วเรทดีกว่าไหมครับ") is True
    r2 = rules.apply_lunar_rules("black_liquidity", inbound="เทียบกับเจ้าอื่นแล้วเรทดีกว่าไหมครับ", model_intent="other", model_action="reply", model_bubbles=["เรทเราดีกว่าครับ"])
    assert r2["action"] == "reply"
    assert r2["intent"] == "asks_rate"
    assert r2["rule"] == "asks_rate_prev_rebate_first"

    # H04/H05 safety check: once prev rebate was already asked, asks_rate STILL escalates!
    asked_hist = [{"direction": "out", "text": "ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ หรือยังไม่เคยรับมาก่อนครับ"}]
    r_esc = rules.apply_lunar_rules("black_liquidity", history=asked_hist, inbound="เทียบกับเจ้าอื่นแล้วเรทดีกว่าไหมครับ", model_intent="other")
    assert r_esc["action"] == "escalate"
    assert r_esc["rule"] == "asks_rate_already_asked_escalate"

    # 3. H16: 'ตลาดเปิดเสาร์อาทิตย์ไหมครับ' -> narrow deterministic reply passing all gates
    assert rules.is_market_weekend_question("ตลาดเปิดเสาร์อาทิตย์ไหมครับ") is True
    r3 = rules.apply_lunar_rules("black_liquidity", inbound="ตลาดเปิดเสาร์อาทิตย์ไหมครับ", model_intent="other")
    assert r3["action"] == "reply"
    assert r3["rule"] == "market_hours_weekend_standard"
    assert r3["bubbles"] == [rules.VERIFIED_MARKET_HOURS_LINE]
    gate = check_outbound_facts("black_liquidity", r3["bubbles"])
    assert gate["ok"] is True
    assert gate["bad_policy_claims"] == []

    # Regression: allowlist gate on `other` is NOT relaxed!
    assert rules.find_other_allowlist_violations("black_liquidity", ["วันเสาร์โอนให้ครับ"])
    assert rules.find_other_allowlist_violations("black_liquidity", ["ปิดสองไม้รับเงินคืนครับ"])
    assert rules.find_other_allowlist_violations("black_liquidity", ["โบนัสยังมีอยู่ครับ"])
    assert rules.find_other_allowlist_violations("black_liquidity", ["กำไรดีแน่นอนครับ"])
    assert rules.looks_like_rate_question("โบนัสดีไหมครับ") is False
    assert rules.looks_like_rate_question("เคยได้รับเงินคืนเยอะมากครับ") is False


def test_call_sites_schedule_shadow_only_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools import bl_comment_reply, care_runner
    from tools.bl_dm import lunar as bl_lunar

    scheduled: list[dict[str, Any]] = []
    monkeypatch.setattr(sh, "schedule_shadow_turn", lambda **kw: scheduled.append(kw) or True)

    # Disabled: zero calls across all 3 hooks
    monkeypatch.setattr(sh, "load_shadow_config", lambda *_a, **_kw: sh.LunarShadowConfig(enabled=False))
    c_writer = bl_comment_reply.LunarAgnoCommentWriter(
        transport=lambda *_a: {"ok": True, "action": "reply", "bubbles": ["ขอบคุณครับ"], "model_used": "g3"}
    )
    fake_comment = SimpleNamespace(comment_id="c1", author="u1", author_name="User", text="สนใจครับ", item_desc="clip")
    c_writer.write("general", fake_comment)
    assert scheduled == []

    # Enabled: comment writer schedules shadow for bl_tiktok_comment
    monkeypatch.setattr(sh, "load_shadow_config", lambda *_a, **_kw: sh.LunarShadowConfig(enabled=True))
    c_writer.write("general", fake_comment)
    assert len(scheduled) == 1 and scheduled[-1]["channel_slug"] == "bl_tiktok_comment"

    # Enabled: bl_dm schedules shadow when Agno responds
    bl_lunar.plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "สนใจรับรีเบตครับ"}],
        customer_id="peer1",
        agno_url="http://127.0.0.1:18791",
        agno_transport=lambda *_a: {"ok": True, "action": "reply", "bubbles": ["ตอนนี้ใช้โบรกไหนอยู่ครับ"], "model_used": "g3"},
    )
    assert len(scheduled) == 2 and scheduled[-1]["channel_slug"] == "bl_tiktok_dm"

    # Enabled: care_runner schedules shadow when Agno responds
    dec = care_runner.invoke_care_llm_turn(
        customer_id="cust1",
        display_name="Customer",
        history_data={"messages": [{"direction": "in", "text": "สวัสดีครับ", "kind": "text"}]},
        events_data=[],
        media_dir=ROOT,
        media_files=[],
        account_slug="mooniex",
        env={"LUNAR_AGNO_URL": "http://127.0.0.1:18791"},
        http_post_fn=lambda *_a: {"ok": True, "action": "reply", "bubbles": ["สวัสดีครับ"], "confidence": 0.95, "model_used": "g3"},
    )
    assert dec["action"] == "reply"
    assert len(scheduled) == 3 and scheduled[-1]["channel_slug"] == "mooniex"
