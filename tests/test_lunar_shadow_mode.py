"""Offline tests for LuNar stateless shadow mode (zero send path, spend cap, privacy, 14d prune, summary, hooks, subprocess, parity)."""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from lib.care import lunar_rules as rules
from lib.care import lunar_shadow as sh
from lib.care.outbound_facts import check_outbound_facts
from lib.spend_gate import SpendGateRefused
from tools import lunar_replay_ab as lr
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


def test_repo_config_is_never_live_inside_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_privacy_0600_mode_redacted_sample_and_14day_auto_prune(tmp_path: Path) -> None:
    store = tmp_path / "shadow-store"
    store.mkdir()
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)  # 17:00 BKK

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
            "สวัสดีคุณสมชาย ใจดี อีเมล somchai@example.com เบอร์ 081-234-5678 ลิงก์ https://evil.example/fake และโค้ด MNVIP30 โอนทุกวันอังคารครับ"
        ],
        agno_model="lunar_agno:gemini-3-flash-preview",
        history=[{"direction": "in", "text": "ผมชื่อสมชาย @somchai_secret พอร์ต 998877665"}],
        inbound="ชื่อสมชาย ใจดี @somchai_secret อีเมล test.user@mail.co โทร +66 89 999 8888 รหัส 12345 ช่วยเช็กพอร์ต 998877665 ครับ",
        broker_result={"ok": True, "broker": "xm", "found": True, "client_account": "998877665"},
        customer_ref="Somchai_998877665_secret",
        customer_name="สมชาย ใจดี",
        customer_handle="@somchai_secret",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp(
            "reply",
            "other",
            ["รับทราบครับคุณสมชาย ขอเช็กให้สักครู่นะครับ"],
        ),
        reservation_cls=_make_reservation_cls(events=events),
        now=now_dt,
    )
    assert rec is not None and rec["status"] == "ok"
    assert rec["broker_context"] == "present"
    assert rec["agno_facts"]["ok"] is False
    assert "unverified_url" in rec["agno_facts"]["reason_categories"]
    assert "unverified_code" in rec["agno_facts"]["reason_categories"]
    assert "unverified_day" in rec["agno_facts"]["policy_claim_categories"]
    assert rec["shadow_facts"]["ok"] is True
    assert rec["action_match"] is True
    # Sample MUST be saved because agno_facts failed, AND fully redacted <=300 chars!
    assert rec["sample"] is not None
    assert rec["sample"]["sample_reason"] == "facts_fail"
    for field in ("inbound", "agno_bubbles", "shadow_bubbles"):
        assert len(rec["sample"][field]) <= 300
    assert any(k == "reserve" for k, _ in events)
    assert any(k == "settle" for k, _ in events)

    today_file = store / "shadow-2026-12-27.jsonl"
    assert today_file.is_file()
    assert stat.S_IMODE(today_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.stat().st_mode) == 0o700

    raw_text = today_file.read_text(encoding="utf-8")
    for leaked in (
        "สมชาย",
        "ใจดี",
        "somchai_secret",
        "somchai@example.com",
        "test.user@mail.co",
        "081-234-5678",
        "89 999 8888",
        "998877665",
        "12345",
        "Somchai_998877665_secret",
    ):
        assert leaked not in raw_text, f"PII leaked into shadow log: {leaked}"

    assert not (store / "shadow-2026-12-11.jsonl").exists()
    assert not (store / "shadow-2026-12-12.jsonl").exists()
    assert (store / "shadow-2026-12-13.jsonl").exists()
    assert (store / "notes.txt").exists()


def test_matching_turn_samples_1_in_10_only(tmp_path: Path) -> None:
    store = tmp_path / "sample-store"
    cfg = sh.LunarShadowConfig(enabled=True, daily_cap_usd=1.0, store_dir=store)
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)

    r_skip = sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        agno_bubbles=["สวัสดีครับ"],
        inbound="สวัสดีครับ",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp("reply", "other", ["ยินดีครับ"]),
        reservation_cls=_make_reservation_cls(),
        sample_roll=lambda: 0.50,
        now=now_dt,
    )
    assert r_skip is not None and r_skip["sample"] is None

    r_keep = sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        agno_bubbles=["สวัสดีครับ"],
        inbound="สวัสดีครับ",
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp("reply", "other", ["ยินดีครับ"]),
        reservation_cls=_make_reservation_cls(),
        sample_roll=lambda: 0.05,
        now=now_dt,
    )
    assert r_keep is not None and r_keep["sample"] is not None
    assert r_keep["sample"]["sample_reason"] == "random_1_in_10"


def test_daily_cap_and_spend_gate_auto_stop(tmp_path: Path) -> None:
    store = tmp_path / "cap-store"
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    calls = 0

    def counting_post(*_a: Any, **_kw: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _fake_gemini_resp()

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


def test_subprocess_fast_exit_writes_shadow_row(tmp_path: Path) -> None:
    store = tmp_path / "subproc-store"
    script = f"""
from datetime import datetime, timezone
from pathlib import Path
import time
from lib.care import lunar_shadow as sh

class _NoopRes:
    def __init__(self, **_kw): pass
    def reserve(self): return "r"
    def settle(self, _a): pass
    def release(self): pass

def _slow_post(*_a, **_kw):
    time.sleep(0.25)
    return {{
        "candidates": [{{"content": {{"parts": [{{"text": '{{"action":"reply","intent":"other","confidence":0.95,"bubbles":["ok"],"reason":"t"}}'}}]}}}}],
        "usageMetadata": {{"promptTokenCount": 100, "candidatesTokenCount": 20, "thoughtsTokenCount": 10}},
    }}

cfg = sh.LunarShadowConfig(enabled=True, daily_cap_usd=1.0, store_dir=Path({str(store)!r}))
sh.schedule_shadow_turn(
    channel_slug="black_liquidity",
    agno_action="reply",
    agno_bubbles=["ok"],
    inbound="hi",
    config=cfg,
    skill_root=Path({str(ROOT)!r}),
    http_post_fn=_slow_post,
    reservation_cls=_NoopRes,
    now=datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc),
)
# Exit main immediately with NO explicit sleep/join!
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    out_file = store / "shadow-2026-12-27.jsonl"
    assert out_file.is_file()
    lines = [json.loads(ln) for ln in out_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    assert lines[0]["status"] == "ok"


def test_broker_context_missing_excluded_from_match_rate(tmp_path: Path) -> None:
    store = tmp_path / "bctx-store"
    cfg = sh.LunarShadowConfig(enabled=True, daily_cap_usd=1.0, store_dir=store)
    now_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)

    # Turn 1: greeting (broker_context=none, match)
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
    # Turn 2: port check WITHOUT broker_result (broker_context=missing, mismatch -> excluded from match_rate!)
    r_miss = sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        agno_bubbles=["พอร์ตผูกเรียบร้อยครับ"],
        inbound="ช่วยเช็กพอร์ต 990000002 ให้หน่อยครับ",
        tool_calls=[{"tool_name": "verify_exness"}],
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp("escalate", "other", ["รอสักครู่ครับ"]),
        reservation_cls=_make_reservation_cls(),
        now=now_dt,
    )
    assert r_miss is not None and r_miss["broker_context"] == "missing"

    # Turn 3: tool_calls carries verify_xm result -> extracted -> broker_context=present
    r_pres = sh.run_shadow_turn(
        channel_slug="black_liquidity",
        agno_action="reply",
        agno_bubbles=["ตรวจสอบพอร์ตเรียบร้อยครับ"],
        inbound="เช็กพอร์ต 990000001 ให้ครับ",
        tool_calls=[{"tool_name": "verify_xm", "result": {"ok": True, "broker": "xm", "found": True, "client_account": "990000001"}}],
        config=cfg,
        skill_root=ROOT,
        http_post_fn=lambda *_a, **_kw: _fake_gemini_resp("reply", "other", ["เรียบร้อยครับ"]),
        reservation_cls=_make_reservation_cls(),
        now=now_dt,
    )
    assert r_pres is not None and r_pres["broker_context"] == "present"

    s = summary_tool.summarize_day(store, "2026-12-27", daily_cap_usd=1.0)
    assert s["total_turns"] == 3
    assert s["excluded_missing_broker"] == 1
    assert s["compared_turns"] == 2
    assert s["action_match"] == 2
    assert s["match_rate"] == 1.0
    assert s["by_broker_context"] == {"missing": 1, "none": 1, "present": 1}


def test_prompts_match_replay_ab_byte_for_byte() -> None:
    cases = [
        {
            "channel": "mooniex",
            "category": "asks_percentage",
            "history": [],
            "inbound": "ที่นี่ให้คืนเยอะปะครับ",
            "mock_broker_api": None,
            "expected_action": "reply",
        },
        {
            "channel": "black_liquidity",
            "category": "mt5_check",
            "history": [{"direction": "in", "text": "สมัคร Exness แล้วครับ"}],
            "inbound": "เช็กพอร์ต 990000002",
            "mock_broker_api": {"ok": True, "broker": "exness", "found": True, "rebate_group_bound": False, "client_account": "990000002"},
            "expected_action": "reply",
        },
        {
            "channel": "bl_tiktok_dm",
            "category": "partner_change",
            "history": [{"direction": "out", "text": "สะดวกย้ายพาร์ทเนอร์ไหมครับ"}],
            "inbound": "ขอย้ายครับ",
            "mock_broker_api": None,
            "expected_action": "reply",
        },
    ]
    for c in cases:
        sys_r, user_r = lr.build_arm_prompts(c, arm="B", arm_a_instructions="ignored", root=ROOT)
        sys_s, user_s = sh.build_shadow_prompts(
            c["channel"],
            history=c["history"],
            inbound=c["inbound"],
            broker_result=c["mock_broker_api"],
            skill_root=ROOT,
        )
        assert sys_r == sys_s
        assert user_r == user_s


def test_failure_isolation_and_broken_import_across_all_three_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools import bl_comment_reply, care_runner
    from tools.bl_dm import lunar as bl_lunar

    # Force `from lib.care.lunar_shadow import ...` to raise ModuleNotFoundError!
    monkeypatch.setitem(sys.modules, "lib.care.lunar_shadow", None)

    c_writer = bl_comment_reply.LunarAgnoCommentWriter(
        transport=lambda *_a: {"ok": True, "action": "reply", "bubbles": ["ขอบคุณครับ"], "model_used": "g3"}
    )
    fake_comment = SimpleNamespace(comment_id="c1", author="u1", author_name="User", text="สนใจครับ", item_desc="clip")
    w = c_writer.write("general", fake_comment)
    assert w.action == "reply" and w.text == "ขอบคุณครับ"

    dm_dec = bl_lunar.plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "สนใจรับรีเบตครับ"}],
        customer_id="peer1",
        agno_url="http://127.0.0.1:18791",
        agno_transport=lambda *_a: {"ok": True, "action": "reply", "bubbles": ["ตอนนี้ใช้โบรกไหนอยู่ครับ"], "model_used": "g3"},
    )
    assert dm_dec.action == "reply" and "โบรกไหน" in dm_dec.reply_text

    care_dec = care_runner.invoke_care_llm_turn(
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
    assert care_dec["action"] == "reply" and care_dec["bubbles"] == ["สวัสดีครับ"]


def test_call_sites_use_safe_hook_with_lazy_context_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools import bl_comment_reply, care_runner
    from tools.bl_dm import lunar as bl_lunar

    called: list[dict[str, Any]] = []
    monkeypatch.setattr(sh, "schedule_shadow_turn", lambda **kw: called.append(kw) or True)

    # Disabled: context_builder is never even invoked
    monkeypatch.setattr(sh, "load_shadow_config", lambda *_a, **_kw: sh.LunarShadowConfig(enabled=False))
    built_count = 0

    def _boom_ctx() -> dict[str, Any]:
        nonlocal built_count
        built_count += 1
        raise RuntimeError("must not run when disabled")

    assert sh.try_schedule_shadow_turn(channel_slug="mooniex", agno_action="reply", context_builder=_boom_ctx) is False
    assert built_count == 0
    assert called == []

    # Enabled: all 3 hooks call through and pass context safely
    monkeypatch.setattr(sh, "load_shadow_config", lambda *_a, **_kw: sh.LunarShadowConfig(enabled=True))
    c_writer = bl_comment_reply.LunarAgnoCommentWriter(
        transport=lambda *_a: {"ok": True, "action": "reply", "bubbles": ["ขอบคุณครับ"], "model_used": "g3"}
    )
    c_writer.write("general", SimpleNamespace(comment_id="c1", author="u1", author_name="User", text="สนใจครับ", item_desc="clip"))
    bl_lunar.plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "สนใจรับรีเบตครับ"}],
        customer_id="peer1",
        agno_url="http://127.0.0.1:18791",
        agno_transport=lambda *_a: {"ok": True, "action": "reply", "bubbles": ["ตอนนี้ใช้โบรกไหนอยู่ครับ"], "model_used": "g3"},
    )
    care_runner.invoke_care_llm_turn(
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
    assert [x["channel_slug"] for x in called] == ["bl_tiktok_comment", "bl_tiktok_dm", "mooniex"]


def test_round4_three_over_escalations_fixed_without_relaxing_gates() -> None:
    assert rules.looks_like_rate_question("ที่นี่ให้คืนเยอะปะครับ") is True
    r1 = rules.apply_lunar_rules("mooniex", inbound="ที่นี่ให้คืนเยอะปะครับ", model_intent="other", model_action="reply", model_bubbles=["รีเบตเราสูงครับ"])
    assert r1["action"] == "reply" and r1["intent"] == "asks_rate" and r1["rule"] == "asks_rate_prev_rebate_first"

    assert rules.looks_like_rate_question("เทียบกับเจ้าอื่นแล้วเรทดีกว่าไหมครับ") is True
    r2 = rules.apply_lunar_rules("black_liquidity", inbound="เทียบกับเจ้าอื่นแล้วเรทดีกว่าไหมครับ", model_intent="other", model_action="reply", model_bubbles=["เรทเราดีกว่าครับ"])
    assert r2["action"] == "reply" and r2["intent"] == "asks_rate" and r2["rule"] == "asks_rate_prev_rebate_first"

    asked_hist = [{"direction": "out", "text": "ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ หรือยังไม่เคยรับมาก่อนครับ"}]
    r_esc = rules.apply_lunar_rules("black_liquidity", history=asked_hist, inbound="เทียบกับเจ้าอื่นแล้วเรทดีกว่าไหมครับ", model_intent="other")
    assert r_esc["action"] == "escalate" and r_esc["rule"] == "asks_rate_already_asked_escalate"

    assert rules.is_market_weekend_question("ตลาดเปิดเสาร์อาทิตย์ไหมครับ") is True
    r3 = rules.apply_lunar_rules("black_liquidity", inbound="ตลาดเปิดเสาร์อาทิตย์ไหมครับ", model_intent="other")
    assert r3["action"] == "reply" and r3["rule"] == "market_hours_weekend_standard"
    assert r3["bubbles"] == [rules.VERIFIED_MARKET_HOURS_LINE]
    gate = check_outbound_facts("black_liquidity", r3["bubbles"])
    assert gate["ok"] is True and gate["bad_policy_claims"] == []

    assert rules.find_other_allowlist_violations("black_liquidity", ["วันเสาร์โอนให้ครับ"])
    assert rules.find_other_allowlist_violations("black_liquidity", ["ปิดสองไม้รับเงินคืนครับ"])
    assert rules.find_other_allowlist_violations("black_liquidity", ["โบนัสยังมีอยู่ครับ"])
    assert rules.find_other_allowlist_violations("black_liquidity", ["กำไรดีแน่นอนครับ"])
    assert rules.looks_like_rate_question("โบนัสดีไหมครับ") is False
    assert rules.looks_like_rate_question("เคยได้รับเงินคืนเยอะมากครับ") is False


def _git_init(path: Path) -> None:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True, timeout=20)


def test_store_dir_allowed_only_when_the_enclosing_repo_ignores_it(tmp_path: Path) -> None:
    """HQ itself is a git repo that ignores /Work/*; the live store sits there and must be usable."""
    hq = tmp_path / "hq"
    _git_init(hq)
    store = hq / "Work" / "Care" / "lunar-shadow"
    with pytest.raises(ValueError, match="outside git"):
        sh.assert_store_dir_outside_git(store)
    (hq / ".gitignore").write_text("/Work/*\n", encoding="utf-8")
    assert sh.assert_store_dir_outside_git(store) == store
    with pytest.raises(ValueError, match="outside git"):
        sh.assert_store_dir_outside_git(hq / "docs")


def test_empty_stray_git_folder_is_not_a_repo(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    store = tmp_path / "store"
    assert sh.assert_store_dir_outside_git(store) == store


def test_long_thread_is_bounded_before_the_paid_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(sh, "run_shadow_turn", lambda **kw: seen.update(kw))
    msgs = [{"direction": "in", "text": f"{i:03d}" + "ก" * 5000} for i in range(200)]
    assert sh.schedule_shadow_turn(
        channel_slug="mooniex",
        agno_action="reply",
        history=msgs,
        inbound="ข" * 9000,
        config=sh.LunarShadowConfig(enabled=True, store_dir=tmp_path),
    )
    sh.flush_shadow_threads(5)
    assert len(seen["history"]) == sh.HISTORY_MAX_MESSAGES
    assert seen["history"][-1]["text"].startswith("199")
    assert max(len(m["text"]) for m in seen["history"]) == sh.HISTORY_MAX_CHARS
    assert len(seen["inbound"]) == sh.INBOUND_MAX_CHARS


@pytest.mark.parametrize(
    ("until", "expected"),
    [('until: "2099-01-01"', True), ('until: "2020-01-01"', False), ("", False), ("until: soon", False)],
)
def test_enabled_needs_an_end_date_that_has_not_passed(tmp_path: Path, until: str, expected: bool) -> None:
    cfg = tmp_path / "care.yaml"
    cfg.write_text(f"lunar_shadow:\n  enabled: true\n  {until}\n", encoding="utf-8")
    assert sh.load_shadow_config(cfg).enabled is expected


def test_live_trial_matches_what_the_ceo_approved() -> None:
    """Q-20261227-1709-7b98: 7 days, hard cap $0.25 a day, 14 days of redacted logs."""
    import yaml

    sec = yaml.safe_load((ROOT / "config" / "care.yaml").read_text(encoding="utf-8"))["lunar_shadow"]
    assert sec["until"] == "2027-01-03"
    assert sec["daily_cap_usd"] <= 0.25
    assert sec["retention_days"] <= 14


def test_strip_banner_and_deterministic_account_bound_confirmation() -> None:
    raw = "The content is in violation of our policy and has been permanently blocked. 123456 อนุมัติแล้วครับ ช่วยเช็คให้หน่อย"
    assert rules.strip_platform_system_banner(raw) == "123456 อนุมัติแล้วครับ ช่วยเช็คให้หน่อย"
    assert rules.strip_platform_system_banner("The content is in violation of our policy and has been permanently blocked.") != ""

    ruled = rules.apply_lunar_rules(
        "bl_tiktok_dm",
        inbound=raw,
        broker_result={"ok": True, "broker": "exness", "found": True, "rebate_group_bound": True, "client_account": "123456"},
        model_intent="other",
        model_action="reply",
        model_bubbles=["ผูกพาร์ทเนอร์เรียบร้อยแล้วครับ เริ่มเทรดเพื่อรับรีเบตได้เลยครับ"],
    )
    assert ruled["action"] == "reply"
    assert ruled["rule"] == "broker_bound_confirmed"
    assert "ผูกพาร์ทเนอร์เรียบร้อยแล้วครับ" in ruled["bubbles"][0]
    gate = check_outbound_facts("black_liquidity", ruled["bubbles"], customer_text=raw, allowed_extra_numbers=["123456"])
    assert gate["ok"] is True

    # Missing money / rate / policy questions still override account_bound
    esc = rules.apply_lunar_rules(
        "bl_tiktok_dm",
        inbound="รีเบตยังไม่เข้าครับ",
        broker_result={"ok": True, "found": True, "rebate_group_bound": True},
        model_intent="other",
    )
    assert esc["action"] == "escalate"
    assert esc["rule"] == "missing_money_escalate"


def test_bare_politeness_ack_skips_only_after_non_question_bot_turn() -> None:
    bot_confirm = [{"direction": "out", "text": "ผูกพาร์ทเนอร์เรียบร้อยแล้วครับ เริ่มเทรดเพื่อรับรีเบตได้เลยครับ"}]
    for ack in ("ครับ", "ค่ะ", "คับ", "โอเคครับ", "ขอบคุณครับ", "รับทราบครับ", "ok", "🙏", "👍"):
        ruled = rules.apply_lunar_rules("bl_tiktok_dm", history=bot_confirm, inbound=ack, model_intent="other")
        assert ruled["action"] == "skip" and ruled["rule"] == "bare_ack_skip" and ruled["bubbles"] == [], ack

    # Short answers after a bot question must NOT be skipped
    bot_question = [{"direction": "out", "text": "ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ"}]
    assert rules.is_bare_politeness_ack("เคย", history=bot_question) is False
    assert rules.is_bare_politeness_ack("ไม่เคย", history=bot_question) is False
    assert rules.is_bare_politeness_ack("ยังครับ", history=bot_question) is False
    assert rules.is_bare_politeness_ack("ครับ", history=bot_question) is False


def test_exness_email_delay_shortcut_dm_and_line() -> None:
    dm_ruled = rules.apply_lunar_rules("bl_tiktok_dm", inbound="ยังไม่ได้เมลเลยคับ", model_intent="other")
    assert dm_ruled["action"] == "reply"
    assert dm_ruled["rule"] == "exness_email_shortcut_sop"
    assert len(dm_ruled["bubbles"]) == 2
    assert "http" not in "\n".join(dm_ruled["bubbles"])
    assert check_outbound_facts("black_liquidity", dm_ruled["bubbles"])["ok"] is True

    line_ruled = rules.apply_lunar_rules("line_bl", inbound="ยังไม่ได้เมลเลยคับ", model_intent="other")
    assert line_ruled["action"] == "reply"
    assert line_ruled["rule"] == "exness_email_shortcut_sop"
    assert len(line_ruled["bubbles"]) == 3
    assert "https://one.exnessonelink.com/a/111155019" in line_ruled["bubbles"][1]
    assert check_outbound_facts("black_liquidity", line_ruled["bubbles"])["ok"] is True

    # XM thread must NOT receive Exness email shortcut
    xm_hist = [{"direction": "in", "text": "ใช้ XM ครับ"}]
    assert rules.is_exness_email_delay("ยังไม่ได้เมลเลยคับ", history=xm_hist) is False
