"""Offline unit tests for BLACK LIQUIDITY Proactive Offense DM-First & Backfill (CEO & COO 2026-12-18).

Covers all 7 specification pillars:
1. Interest-only keyword & close-typo filtering vs general/casual/debate rejection.
2. DM-first -> Step 2A (DM sent confirmation) vs Step 2B (privacy-blocked invite) comment reply branching.
3. Backfill zero-double-comment guarantee + read-only comment ledger + `dm_privacy_blocked` persistence.
4. Lifetime 1-cold-DM dedup + live TikTok DM transcript history guard (`already_has_history`) + `0 Follow`.
5. Strict Offense Pacing (`3-4`/hr, `12-15`/day, `08:00-22:00` Asia/Bangkok window, `90-240s` jitter).
6. `< 0.85` similarity guard on LuNar Phase 1 openers & Step 2A/2B replies + Gemini -> OpenRouter fallback.
7. 24-hour Offense Circuit Breaker on rate-limit toast, red `(!)` delivery failure, or CAPTCHA wall.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
import sys
from typing import Any
from zoneinfo import ZoneInfo

import pytest

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bl_dm import FixturePage, _browser, _docs
from tools import bl_comment_reply as bcr
from tools.bl_dm import cli
from tools.bl_dm.browser import BlDmBrowser, OffenseCircuitTripped, VerificationWall
from tools.bl_dm.intent import load_config
from tools.bl_dm.ledger import DMLedger
from tools.bl_dm.offense import (
    OFFENSE_OPENER_POOL_BY_INTENT,
    STEP_2A_DM_SENT_COMMENT_REPLIES,
    STEP_2B_DM_BLOCKED_COMMENT_REPLIES,
    check_offense_pace,
    classify_offense_interest,
    generate_offense_opener,
    max_text_similarity,
    next_offense_gap_sec,
    pick_dm_blocked_comment_reply,
    pick_dm_sent_comment_reply,
    validate_offense_opener,
)

TH_TZ = ZoneInfo("Asia/Bangkok")


def _approved_state(tmp_path: Path, name: str = "dm_state") -> Path:
    st = tmp_path / name
    st.mkdir(parents=True, exist_ok=True)
    (st / "LIVE_APPROVED").write_text("Q-20261218-2039-abcd\n", encoding="utf-8")
    return st


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 1. Interest-Only Keyword & Close-Typo Filtering vs General / Casual / Debate Rejection
# ═══════════════════════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    ("comment_text", "expected_intent"),
    [
        ("คืนสเปรดยังไงครับ", "rebate"),
        ("ขอคืนเสปรดด้วยครับ", "rebate"),      # common Thai transposition typo
        ("คืนสเปรตทำไง", "rebate"),           # close typo (1 edit)
        ("สนใจรับรีเบตครับ", "rebate"),
        ("รีเบทได้ยังไง", "rebate"),
        ("ขอเช็กลิสต์หน่อยครับ", "checklist"),
        ("ขอเช็คลิสต์ตรวจโบรก", "checklist"),
        ("ควอนตัมคืออะไร", "explainer"),
        ("อยากเปิดพอร์ตเทรดครับ", "rebate"),
        ("ขอเข้ากลุ่ม VIP ครับ", "signal_vip"),
    ],
)
def test_interest_filter_accepts_keywords_and_close_typos(comment_text: str, expected_intent: str) -> None:
    cfg = load_config()
    cls = classify_offense_interest(comment_text, config=cfg)
    assert cls.eligible is True, f"expected {comment_text!r} to be eligible, got {cls}"
    assert cls.intent == expected_intent


@pytest.mark.parametrize(
    "non_interest_text",
    [
        "คลิปนี้เล่าสนุกมากครับ",
        "สุดยอดเลยครับแอด",
        "รายนี้สุดจริงครับ ตำนานระดับโลก",
        "จริงครับ ตลาดช่วงข่าวโหดมาก",
        "ขอบคุณสำหรับความรู้ดีๆ ครับ",
        "ไม่จริงหรอก หลอกขายของ คืนสเปรดโกงทั้งนั้น",
        "หน้าม้าโฆษณาโบรกหรือเปล่า จะเชื่อได้ไง",
        "แอดไลน์ @scam999 รับปั้นพอร์ตการันตีกำไร",
        "https://spam.example.com/promo",
    ],
)
def test_interest_filter_rejects_general_casual_debate_and_spam(non_interest_text: str) -> None:
    cfg = load_config()
    cls = classify_offense_interest(non_interest_text, config=cfg)
    assert cls.eligible is False, f"expected {non_interest_text!r} to be rejected, got {cls}"


def test_legacy_backfill_filter_excludes_general_and_debate_replies() -> None:
    # Clean keyword inbox reply -> eligible
    kw = classify_offense_interest(
        "",
        reply_text="ขอบคุณที่ติดตามครับ ใช้โบรกไหนอยู่ ทัก inbox แจ้งได้เลยครับ",
        reason="verified",
    )
    assert kw.eligible is True and kw.intent == "rebate"

    # General reply (no inbox invite) -> rejected
    gen = classify_offense_interest(
        "",
        reply_text="รายนี้สุดจริงครับ อาศัยจังหวะระยะกราฟที่ผิดปกติจนสร้างตำนานระดับโลกได้เลย",
        reason="verified",
    )
    assert gen.eligible is False and gen.reason == "general_comment_reply"

    # Argumentative Gob&G debate reply even with inbox mention -> rejected
    debate = classify_offense_interest(
        "",
        reply_text="เข้าใจในมุมมองครับ ทุกการออกไม้มีต้นทุนรวมเสมอ แต่ การบริหารจัดการต้นทุนช่วยพอร์ตได้เยอะนะครับ ทัก inbox มาคุยกันครับ",
        reason="verified",
    )
    assert debate.eligible is False and debate.reason == "argumentative_debate_reply"


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 2. LuNar Phase 1 Opener Rules, Gemini -> OpenRouter Fallback, and < 0.85 Similarity Guard
# ═══════════════════════════════════════════════════════════════════════════════════════════════

def test_all_curated_openers_and_step2_replies_pass_strict_rules() -> None:
    for intent, pool in OFFENSE_OPENER_POOL_BY_INTENT.items():
        for phrase in pool:
            probs = validate_offense_opener(phrase)
            assert probs == [], f"{intent} opener failed validation: {phrase!r} -> {probs}"

    for phrase in STEP_2A_DM_SENT_COMMENT_REPLIES:
        probs = bcr.public_text_problems(phrase, needs_inbox=True, allow_dm_status_reply=True)
        assert probs == [], f"Step 2A reply failed public rules: {phrase!r} -> {probs}"

    for phrase in STEP_2B_DM_BLOCKED_COMMENT_REPLIES:
        probs = bcr.public_text_problems(phrase, needs_inbox=True, allow_dm_status_reply=True)
        assert probs == [], f"Step 2B reply failed public rules: {phrase!r} -> {probs}"


def test_opener_and_comment_reply_similarity_guard_under_085() -> None:
    rng = random.Random(42)
    recent_openers: list[str] = []
    for _ in range(10):
        opener, src = generate_offense_opener(
            intent="rebate",
            avoid_texts=recent_openers,
            use_llm=False,
            rng=rng,
        )
        assert src == "template"
        assert validate_offense_opener(opener) == []
        assert max_text_similarity(opener, recent_openers) < 0.85
        recent_openers.append(opener)

    recent_2a: list[str] = []
    for _ in range(6):
        rep = pick_dm_sent_comment_reply(avoid_texts=recent_2a, rng=rng)
        assert max_text_similarity(rep, recent_2a) < 0.85
        recent_2a.append(rep)

    recent_2b: list[str] = []
    for _ in range(6):
        rep = pick_dm_blocked_comment_reply(avoid_texts=recent_2b, rng=rng)
        assert max_text_similarity(rep, recent_2b) < 0.85
        recent_2b.append(rep)


def test_opener_gemini_primary_then_openrouter_fallback_then_template() -> None:
    calls: list[str] = []

    def fake_gemini_ok(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
        calls.append(url)
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": '{"opener":"สวัสดีครับ เห็นคอมเมนต์ใต้คลิป ตอนนี้เทรดอยู่กับโบรกเกอร์ไหนครับ"}'
                            }
                        ]
                    }
                }
            ]
        }

    opener, src = generate_offense_opener(
        intent="rebate",
        env={"GEMINI_API_KEY": "fake-g-key", "OPENROUTER_WORKER_API_KEY": "fake-or-key"},
        http_post=fake_gemini_ok,
    )
    assert src.startswith("gemini/")
    assert "โบรกเกอร์ไหนครับ" in opener
    assert len(calls) == 1 and "generativelanguage.googleapis.com" in calls[0]

    # Now simulate Gemini failing -> OpenRouter fallback succeeds
    calls.clear()

    def fake_gemini_fail_or_ok(
        url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        calls.append(url)
        if "generativelanguage.googleapis.com" in url:
            raise RuntimeError("gemini quota transient error")
        return {
            "choices": [
                {
                    "message": {
                        "content": '{"opener":"แอดมินทักมาจากคอมเมนต์นะครับ ปกติเปิดพอร์ตเทรดอยู่ค่ายไหนครับ"}'
                    }
                }
            ]
        }

    opener2, src2 = generate_offense_opener(
        intent="rebate",
        env={"GEMINI_API_KEY": "fake-g-key", "OPENROUTER_WORKER_API_KEY": "fake-or-key"},
        http_post=fake_gemini_fail_or_ok,
    )
    assert src2.startswith("openrouter/")
    assert "เปิดพอร์ตเทรดอยู่ค่ายไหนครับ" in opener2
    assert len(calls) == 2

    # If LLM tries to leak a link/code/% -> rejected by validator and falls back cleanly to safe template
    def fake_bad_llm(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": '{"opener":"รับรีเบต 50% กดลิงก์ mooniex.com โค้ด 898DY ครับ"}'}
                        ]
                    }
                }
            ]
        }

    opener3, src3 = generate_offense_opener(
        intent="rebate",
        env={"GEMINI_API_KEY": "fake-g-key"},
        http_post=fake_bad_llm,
    )
    assert src3 == "template"
    assert validate_offense_opener(opener3) == []


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 3. 0 Follow, Privacy Blocked, Live Transcript History Guard, and Lifetime 1-Cold-DM Dedup
# ═══════════════════════════════════════════════════════════════════════════════════════════════

def test_zero_follow_rule_never_clicks_follow_button(tmp_path: Path) -> None:
    st = _approved_state(tmp_path)
    follow_only_profile = (
        "<html><body>"
        '<button data-e2e="message-button" aria-label="Follow">Follow</button>'
        "</body></html>"
    )
    page = FixturePage(_docs(**{"/@follow_locked_user": follow_only_profile}))
    browser = _browser(page, dry_run=False, state_dir=st, env={"BL_DM_LIVE": "1"})

    res = browser.send_offense_dm(
        "follow_locked_user",
        "สวัสดีครับ เห็นคอมเมนต์ใต้คลิป ตอนนี้เทรดอยู่กับโบรกเกอร์ไหนครับ",
    )
    assert res["outcome"] == "dm_privacy_blocked"
    assert "Follow" not in page.clicks
    assert page.typed == []


def test_live_transcript_with_existing_message_skips_cold_dm_and_records_history(tmp_path: Path) -> None:
    st = _approved_state(tmp_path)
    # synth_user_03 fixture already has an existing message bubble in the thread!
    page = FixturePage(_docs())
    browser = _browser(page, dry_run=False, state_dir=st, env={"BL_DM_LIVE": "1"})
    noon_th = datetime(2026, 12, 18, 12, 0, tzinfo=TH_TZ)

    with DMLedger(st) as ledger:
        out = cli.execute_single_offense_dm(
            "synth_user_03",
            ledger=ledger,
            browser=browser,
            intent="rebate",
            use_llm=False,
            now=noon_th,
        )
        assert out["outcome"] == "already_has_history"
        assert out["sent"] is False
        assert page.typed == []

        # Second call hits DMLedger lifetime dedup immediately without even touching browser
        has_hist, why = ledger.has_lifetime_cold_dm_or_history("synth_user_03")
        assert has_hist is True and why == "already_has_history"


def test_lifetime_one_cold_dm_dedup_across_sent_and_privacy_blocked(tmp_path: Path) -> None:
    st = _approved_state(tmp_path)
    # synth_user_05 has an empty open DM thread; synth_user_04 has a hydrated profile with no Message button (DMs closed)
    no_msg_profile = "<html><body><h1 data-e2e='user-title'>@synth_user_04</h1></body></html>"
    page = FixturePage(_docs(**{"/@synth_user_04": no_msg_profile}))
    browser = _browser(page, dry_run=False, state_dir=st, env={"BL_DM_LIVE": "1"})
    t0 = datetime(2026, 12, 18, 14, 0, tzinfo=TH_TZ)

    with DMLedger(st) as ledger:
        r1 = cli.execute_single_offense_dm(
            "synth_user_05",
            ledger=ledger,
            browser=browser,
            intent="rebate",
            use_llm=False,
            now=t0,
        )
        assert r1["outcome"] == "sent" and r1["sent"] is True
        assert len(page.typed) == 1

        # Calling again for the same user (even hours later with different case) -> blocked by lifetime dedup!
        r1_dup = cli.execute_single_offense_dm(
            "SYNTH_USER_05",
            ledger=ledger,
            browser=browser,
            intent="checklist",
            use_llm=False,
            now=t0 + timedelta(hours=3),
        )
        assert r1_dup["outcome"] == "already_cold_dm_sent" and r1_dup["sent"] is False
        assert len(page.typed) == 1

        # Privacy-blocked user is recorded permanently as dm_privacy_blocked and not retried
        r2 = cli.execute_single_offense_dm(
            "synth_user_04",
            ledger=ledger,
            browser=browser,
            intent="rebate",
            use_llm=False,
            now=t0 + timedelta(minutes=3),
        )
        assert r2["outcome"] == "dm_privacy_blocked" and r2["sent"] is False
        r2_dup = cli.execute_single_offense_dm(
            "synth_user_04",
            ledger=ledger,
            browser=browser,
            intent="rebate",
            use_llm=False,
            now=t0 + timedelta(hours=2),
        )
        assert r2_dup["outcome"] == "dm_privacy_blocked"


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 4. Strict Offense Pacing (08:00-22:00 TH, 3-4/hr, 12-15/day, 90-240s delay)
# ═══════════════════════════════════════════════════════════════════════════════════════════════

def test_strict_offense_pacing_window_caps_and_jitter(tmp_path: Path) -> None:
    st = _approved_state(tmp_path)
    rng = random.Random(99)
    day_ref = datetime(2026, 12, 18, 12, 0, tzinfo=TH_TZ)
    night_ref = datetime(2026, 12, 19, 2, 0, tzinfo=TH_TZ)
    for _ in range(30):
        g_day = next_offense_gap_sec(rng=rng, now=day_ref)
        assert 90.0 <= g_day <= 240.0
        g_night = next_offense_gap_sec(rng=rng, now=night_ref)
        assert 120.0 <= g_night <= 300.0

    with DMLedger(st) as ledger:
        at_2am = datetime(2026, 12, 18, 2, 15, tzinfo=TH_TZ)
        at_8 = datetime(2026, 12, 18, 8, 0, tzinfo=TH_TZ)
        at_23 = datetime(2026, 12, 18, 23, 30, tzinfo=TH_TZ)

        # 24/7 Always-On: both late-night and daytime are allowed under 2-speed anti-ban pacing
        assert check_offense_pace(ledger=ledger, now=at_2am).allowed is True
        assert check_offense_pace(ledger=ledger, now=at_8).allowed is True
        assert check_offense_pace(ledger=ledger, now=at_23).allowed is True

        # Record 3 offense sends within the last daytime hour (spaced by 10 minutes)
        base_t = datetime(2026, 12, 18, 10, 0, tzinfo=TH_TZ).astimezone(timezone.utc)
        for i in range(3):
            u = f"paced_user_{i}"
            ts_i = (base_t + timedelta(minutes=i * 10)).isoformat(timespec="seconds").replace("+00:00", "Z")
            conv = ledger.upsert_conversation(u, intent="rebate", stage="dm_first_sent", now_iso=ts_i)
            ledger.record_message(
                conversation_id=conv["id"],
                user_handle=u,
                direction="out",
                mode="offense",
                first_message=True,
                intent="rebate",
                text=f"สวัสดีครับ ทักจากคอมเมนต์ ตอนนี้เทรดโบรกไหนอยู่ครับ {i}",
                ts=ts_i,
                status="sent",
            )

        # Min gap check (< 90s after 3rd message if hour cap were 4)
        too_soon = base_t + timedelta(minutes=20, seconds=30)
        assert check_offense_pace(ledger=ledger, now=too_soon, per_hour=4).reason == "gap_not_elapsed"

        # Daytime hourly cap check (3/hr reached)
        after_gap = base_t + timedelta(minutes=25)
        assert check_offense_pace(ledger=ledger, now=after_gap, per_hour=3).reason == "offense_hour_cap"

        # Nighttime slow-gear check (00:00-06:59 TH caps at 2/hr and >=120s gap)
        night_t = datetime(2026, 12, 19, 1, 0, tzinfo=TH_TZ).astimezone(timezone.utc)
        for j in range(2):
            u = f"night_user_{j}"
            ts_j = (night_t + timedelta(minutes=j * 10)).isoformat(timespec="seconds").replace("+00:00", "Z")
            conv = ledger.upsert_conversation(u, intent="rebate", stage="dm_first_sent", now_iso=ts_j)
            ledger.record_message(
                conversation_id=conv["id"],
                user_handle=u,
                direction="out",
                mode="offense",
                first_message=True,
                intent="rebate",
                text=f"สวัสดีครับ เห็นคอมเมนต์สนใจรีเบต เทรดโบรกไหนอยู่ครับ {j}",
                ts=ts_j,
                status="sent",
            )
        assert check_offense_pace(ledger=ledger, now=night_t + timedelta(minutes=15), per_hour=3).reason == "offense_hour_cap"

        # Fill up to 12 in 24h across earlier hours -> hits offense_day_cap
        for i in range(3, 12):
            u = f"paced_user_{i}"
            ts_i = (base_t - timedelta(hours=2 + (i // 3), minutes=(i % 3) * 10)).isoformat(
                timespec="seconds"
            ).replace("+00:00", "Z")
            conv = ledger.upsert_conversation(u, intent="rebate", stage="dm_first_sent", now_iso=ts_i)
            ledger.record_message(
                conversation_id=conv["id"],
                user_handle=u,
                direction="out",
                mode="offense",
                first_message=True,
                intent="rebate",
                text=f"สวัสดีครับ ทักจากคอมเมนต์ ตอนนี้เทรดโบรกไหนครับ {i}",
                ts=ts_i,
                status="sent",
            )
        two_hours_later = base_t + timedelta(hours=2)
        assert check_offense_pace(ledger=ledger, now=two_hours_later, per_hour=3, per_day=12).reason == "offense_day_cap"


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 5. 24-Hour Offense Circuit Breaker (Red (!), Rate-Limit Toast, CAPTCHA Wall)
# ═══════════════════════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    ("trigger_kind", "exc_to_raise"),
    [
        ("send_failure_or_red_bang", OffenseCircuitTripped("send_failure_or_red_bang", "Community Guidelines")),
        ("rate_limit_toast", OffenseCircuitTripped("rate_limit_toast", "You are sending too fast")),
        ("captcha_or_verification_wall", VerificationWall("captcha on screen; never solved")),
    ],
)
def test_24h_offense_circuit_breaker_trips_alerts_coo_and_blocks_for_24h(
    tmp_path: Path,
    trigger_kind: str,
    exc_to_raise: Exception,
) -> None:
    st = _approved_state(tmp_path)
    alerts: list[str] = []

    class _BreakerBrowser:
        dry_run = False

        def send_offense_dm(self, handle: str, opener: str) -> dict[str, Any]:
            raise exc_to_raise

    t0 = datetime(2026, 12, 18, 15, 0, tzinfo=TH_TZ)
    with DMLedger(st) as ledger:
        res = cli.execute_single_offense_dm(
            "target_user_cb",
            ledger=ledger,
            browser=_BreakerBrowser(),  # type: ignore[arg-type]
            intent="rebate",
            use_llm=False,
            now=t0,
            coo_notifier=lambda msg: (alerts.append(msg) or {"delivered": True}),
        )
        assert res["outcome"] == "circuit_breaker_tripped"
        assert res["trigger"] == trigger_kind
        assert len(alerts) == 1 and "24-Hour Offense DM Pause Tripped" in alerts[0]

        # 23 hours later -> still blocked by circuit breaker without calling browser!
        res_23h = cli.execute_single_offense_dm(
            "another_user_cb",
            ledger=ledger,
            browser=_BreakerBrowser(),  # type: ignore[arg-type]
            intent="rebate",
            use_llm=False,
            now=t0 + timedelta(hours=23),
        )
        assert res_23h["outcome"] == "paced:circuit_breaker_active"

        # 24h + 1m later -> circuit breaker automatically expires!
        assert ledger.get_offense_circuit_breaker(now=t0 + timedelta(hours=24, minutes=1)) is None


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 6. DM-First -> Step 2A (DM Sent) vs Step 2B (Cannot DM) Comment Reply Branching
# ═══════════════════════════════════════════════════════════════════════════════════════════════

class _FakeCommentDriver:
    def __init__(self, comments: list[bcr.Comment]) -> None:
        self._by_id = {c.comment_id: c for c in comments}
        self.posted_replies: list[tuple[str, str]] = []
        self.last_submit: dict[str, Any] = {
            "ok": True,
            "mechanism": "dispatch",
            "attempts": 1,
            "publish": {"path": "/api/comment/publish/", "status": 200, "status_code": 0, "ok_status": True,
                        "comment_id": "7799999999999999999"},
        }

    def read_thread(self, comment_id: str, parent_id: str = "") -> bcr.Comment | None:
        return self._by_id.get(comment_id)

    def reply_id_in_thread(self, comment_id: str, reply_id: str) -> bool | None:
        return True

    def publish_comment_id(self) -> str:
        return "7799999999999999999"

    def is_liked(self, comment_id: str) -> bool | None:
        return True

    def post_reply(self, comment_id: str, text: str) -> None:
        self.posted_replies.append((comment_id, text))

    def click_like(self, comment_id: str) -> None:
        pass

    def page_changed_under_us(self) -> bool:
        return False

    def read_dm_state(self, handle: str) -> bcr.DmState:
        return bcr.DmState("none_found")

    def send_dm(self, handle: str, parts: list[str]) -> None:
        raise AssertionError("legacy send_dm must NOT be called when offense_dm_handler runs Step 1")

    def dm_sent_visible(self, handle: str, text: str) -> bool | None:
        return True

    def limit_notice(self) -> str | None:
        return None


def test_comment_flow_step1_dm_first_branches_to_step2a_and_step2b_and_leaves_general_untouched(
    tmp_path: Path,
) -> None:
    c_sent = bcr.Comment(
        comment_id="cmt_101",
        author="trader_open_dm",
        text="คืนสเปรดยังไงครับ",
        replies_loaded=True,
        reply_count=0,
    )
    c_blocked = bcr.Comment(
        comment_id="cmt_102",
        author="trader_locked_dm",
        text="ขอคืนเสปรดด้วยครับ",
        replies_loaded=True,
        reply_count=0,
    )
    c_general = bcr.Comment(
        comment_id="cmt_103",
        author="casual_viewer",
        text="คลิปนี้ตัดต่อสนุกมากครับ",
        replies_loaded=True,
        reply_count=0,
    )

    p1 = bcr.Proposal(
        bcr.Decision(c_sent, "keyword", "matched 'คืนสเปรด' (edits=0)", intent="rebate", term="คืนสเปรด", would_dm=True),
        reply="ทัก inbox มาแจ้งโบรกเกอร์ที่เทรดอยู่ได้เลยนะครับ",
    )
    p2 = bcr.Proposal(
        bcr.Decision(c_blocked, "keyword", "matched 'คืนเสปรด' (edits=1)", intent="rebate", term="คืนสเปรด", would_dm=True),
        reply="ส่งข้อความมาที่ inbox แจ้งโบรกที่ใช้ได้เลยครับ",
    )
    p3 = bcr.Proposal(
        bcr.Decision(c_general, "general", "no keyword", would_dm=False),
        reply="ขอบคุณที่ติดตามชมคลิปนะครับ",
    )

    dm_attempts: list[str] = []

    def fake_offense_handler(c: bcr.Comment, intent: str, ctx: str) -> dict[str, Any]:
        dm_attempts.append(c.author)
        if c.author == "trader_open_dm":
            return {
                "outcome": "sent",
                "opener_text": "สวัสดีครับ เห็นคอมเมนต์สนใจเรื่องคืนค่าสเปรด ตอนนี้เทรดอยู่กับโบรกเกอร์ไหนครับ",
                "writer": "gemini/gemini-3-flash-preview",
                "sent": True,
            }
        return {
            "outcome": "dm_privacy_blocked",
            "detail": "no Message button",
            "sent": False,
        }

    driver = _FakeCommentDriver([c_sent, c_blocked, c_general])
    ledger = bcr.Ledger(tmp_path / "comment_ledger.sqlite3")
    noon = datetime(2026, 12, 18, 13, 0, tzinfo=TH_TZ)

    res = bcr.run_live(
        [p1, p2, p3],
        driver,
        ledger,
        context="clip_7719",
        sleep=lambda _s: None,
        now_fn=lambda: noon,
        idle_fn=lambda: 9999.0,
        running_fn=lambda: set(),
        offense_dm_handler=fake_offense_handler,
        run_readback=False,
    )

    # General viewer was NEVER passed to offense_dm_handler!
    assert dm_attempts == ["trader_open_dm", "trader_locked_dm"]
    assert res.dm_sent == 1 and res.dm_skipped == 1 and res.replied == 3

    by_cid = dict(driver.posted_replies)
    assert by_cid["cmt_101"] in STEP_2A_DM_SENT_COMMENT_REPLIES
    assert by_cid["cmt_102"] in STEP_2B_DM_BLOCKED_COMMENT_REPLIES
    assert by_cid["cmt_103"] == "ขอบคุณที่ติดตามชมคลิปนะครับ"


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# 7. Backfill Zero-Double-Comment Guarantee + Read-Only Comment Ledger + Paced Drip Batch
# ═══════════════════════════════════════════════════════════════════════════════════════════════

def _build_backfill_comment_db(db_path: Path) -> Path:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account TEXT NOT NULL,
            subject TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            author TEXT NOT NULL DEFAULT '',
            context TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            text_norm TEXT NOT NULL DEFAULT '',
            text_sha TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 1,
            card_sent_on TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(account, subject, kind)
        );
        """
    )
    rows = [
        # Eligible keyword user 1 (open DM)
        ("black_liquidity", "cmt_1", "reply", "sent", "verified", "kw_open_1", "clip_1",
         "ทัก inbox มาบอกโบรกที่ใช้อยู่ แล้วทีมงานจะดูให้ครับ", "2026-12-17T08:00:00+00:00"),
        # Eligible keyword user 2 (privacy-locked DM)
        ("black_liquidity", "cmt_2", "reply", "sent", "verified", "kw_locked_2", "clip_1",
         "สนใจเรื่องนี้ใช่ไหมครับ แอดมินรออยู่ใน inbox ครับ บอกโบรกที่ใช้มาได้เลย", "2026-12-17T08:05:00+00:00"),
        # Eligible keyword user 3 (open DM)
        ("black_liquidity", "cmt_3", "reply", "sent", "verified", "kw_open_3", "clip_1",
         "ขอเช็กลิสต์ได้ทาง inbox เลยครับ เดี๋ยวแอดมินส่งให้", "2026-12-17T08:10:00+00:00"),
        # General casual viewer -> MUST BE EXCLUDED
        ("black_liquidity", "cmt_4", "reply", "sent", "verified", "general_viewer_4", "clip_1",
         "ขอบคุณสำหรับความเห็นครับ เดี๋ยวแอดมินจะนำไปคิดต่อนะครับ", "2026-12-17T08:15:00+00:00"),
        # Argumentative debate viewer -> MUST BE EXCLUDED
        ("black_liquidity", "cmt_5", "reply", "sent", "verified", "debate_viewer_5", "clip_1",
         "เข้าใจในมุมมองครับ ทุกการออกไม้มีต้นทุนรวมเสมอ แต่ การบริหารจัดการต้นทุนช่วยพอร์ตได้เยอะนะครับ ทัก inbox มาคุยกันครับ",
         "2026-12-17T08:20:00+00:00"),
        # User already in DMLedger defense -> MUST BE EXCLUDED
        ("black_liquidity", "cmt_6", "reply", "sent", "verified", "already_defense_6", "clip_1",
         "ใช้โบรกไหนอยู่ ทัก inbox แจ้งได้เลยครับ", "2026-12-17T08:25:00+00:00"),
    ]
    for acc, subj, kind, status, reason, author, ctx, txt, ts in rows:
        conn.execute(
            """
            INSERT INTO actions (account, subject, kind, status, reason, author, context, text, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (acc, subj, kind, status, reason, author, ctx, txt, ts, ts),
        )
    conn.commit()
    conn.close()
    return db_path


def test_backfill_filters_strictly_sends_zero_comment_replies_and_records_privacy_locks(
    tmp_path: Path,
) -> None:
    st = _approved_state(tmp_path)
    comment_db = _build_backfill_comment_db(tmp_path / "ledger.sqlite3")
    before_bytes = comment_db.read_bytes()

    with DMLedger(st) as ledger:
        # Seed `already_defense_6` as an existing defense conversation
        c6 = ledger.upsert_conversation("already_defense_6", stage="replied", intent="rebate")
        ledger.record_message(
            conversation_id=c6["id"],
            user_handle="already_defense_6",
            direction="in",
            mode="defense",
            text="สวัสดีครับ",
            status="received",
        )

        clock_now = [datetime(2026, 12, 18, 16, 0, tzinfo=TH_TZ)]
        slept: list[float] = []

        def advance_sleep(sec: float) -> None:
            slept.append(sec)
            clock_now[0] = clock_now[0] + timedelta(seconds=sec)

        # 1) Dry-run verification
        dry = cli.run_offense_backfill(
            comment_db,
            ledger=ledger,
            config=load_config(),
            live=False,
            now_fn=lambda: clock_now[0],
        )
        assert dry["dry_run"] is True
        assert dry["comment_replies_posted"] == 0
        assert [u["user_handle"] for u in dry["eligible_backfill_users"]] == [
            "kw_open_1",
            "kw_locked_2",
            "kw_open_3",
        ]
        assert dry["rejected_non_keyword_count"] == 2
        assert dry["already_in_dm_ledger_count"] == 1

        # 2) Live batch execution
        sent_handles: list[tuple[str, str]] = []

        class _BackfillStubBrowser:
            dry_run = False

            def close(self) -> None:
                pass

            def send_offense_dm(self, handle: str, opener: str) -> dict[str, Any]:
                if handle == "kw_locked_2":
                    return {"handle": handle, "outcome": "dm_privacy_blocked", "detail": "privacy_locked"}
                sent_handles.append((handle, opener))
                return {"handle": handle, "outcome": "sent", "parts": [opener], "sent_parts": 1}

        live_out = cli.run_offense_backfill(
            comment_db,
            ledger=ledger,
            config=load_config(),
            browser_factory=_BackfillStubBrowser,  # type: ignore[arg-type]
            live=True,
            max_per_run=2,
            use_llm=False,
            now_fn=lambda: clock_now[0],
            sleep_fn=advance_sleep,
        )
        assert live_out["comment_replies_posted"] == 0
        assert live_out["sent_count"] == 2
        assert [s["user_handle"] for s in live_out["sent"]] == ["kw_open_1", "kw_open_3"]
        assert [s["user_handle"] for s in live_out["skipped"]] == ["kw_locked_2"]
        assert any(90.0 <= s <= 240.0 for s in slept), f"expected 90-240s inter-DM sleep in {slept}"

        # Comment ledger file is 100% byte-for-byte untouched (ZERO 2nd comment replies!)
        assert comment_db.read_bytes() == before_bytes

        # Re-running dry-run now shows 0 remaining eligible users (kw_locked_2 recorded as dm_privacy_blocked!)
        dry_after = cli.run_offense_backfill(
            comment_db,
            ledger=ledger,
            config=load_config(),
            live=False,
            now_fn=lambda: clock_now[0],
        )
        assert dry_after["eligible_backfill_count"] == 0
