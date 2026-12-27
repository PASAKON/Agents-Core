"""Offline tests for CEO 2026-12-25 phone-readable short-bubble rule & old-account template."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from lib.care.channels import get_channel_profile
from tools import care_runner

ROOT = Path(__file__).resolve().parent.parent


def test_prompts_and_skills_include_phone_short_rule_and_old_account_template() -> None:
    for slug in ("black_liquidity", "mooniex"):
        sys_prompt, _ = care_runner._build_channel_prompts(
            get_channel_profile(slug),
            customer_id="U_TEST",
            display_name="Test",
            history_data={},
            events_data=[],
            media_files=[],
            gate_error_feedback=None,
        )
        assert "55-65" in sys_prompt
        assert "without links" in sys_prompt

    b1 = "บัญชีเก่าก่อนย้าย partner เช็กย้อนหลังไม่ได้ครับ ต้องติดต่อ partner เดิม"
    b2 = "หากอยากรับรีเบตต่อ โอนมาเทรดพอร์ตใหม่ที่ผูกแล้วได้เลยครับ"
    for skill in (
        ".claude/skills/COS_Standard_LunarChatClosing/SKILL.md",
        ".claude/skills/COO_Standard_LunarChatClosing/SKILL.md",
        ".claude/skills/CARE_Rules_MoonieX/SKILL.md",
    ):
        text = (ROOT / skill).read_text(encoding="utf-8")
        assert b1 in text
        assert b2 in text
        assert "55" in text and "65" in text


def test_lunar_chat_closing_symlink_serves_real_skill_not_stub() -> None:
    new_dir = ROOT / ".claude" / "skills" / "COS_Standard_LunarChatClosing"
    old_dir = ROOT / ".claude" / "skills" / "COO_Standard_LunarChatClosing"
    new_skill = new_dir / "SKILL.md"
    old_skill = old_dir / "SKILL.md"
    assert old_dir.is_symlink()
    new_text = new_skill.read_text(encoding="utf-8")
    old_text = old_skill.read_text(encoding="utf-8")
    assert old_text == new_text
    assert "name: COS_Standard_LunarChatClosing" in new_text
    assert "MOVED" not in old_text.splitlines()[:10]
    assert len(old_text) > 1000


def test_find_long_bubbles_ignores_urls() -> None:
    short_with_url = "กดสมัครที่ลิงก์นี้ได้เลยครับ https://one.exnessonelink.com/a/111155019/?campaign=45776"
    assert care_runner.find_long_bubbles([short_with_url]) == []
    long_text = "ก" * 66
    assert care_runner.find_long_bubbles([short_with_url, long_text]) == [2]


def test_run_care_round_shortens_once_and_never_drops_reply(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda **k: None)
    monkeypatch.setattr(care_runner.care_outbox, "notify_coo_escalation", lambda **k: True)
    monkeypatch.setattr(care_runner, "_stage_customer_media", lambda *a, **k: (str(tmp_path), []))
    long_reply = "ก" * 80
    short_reply = "สวัสดีครับ แจ้งเลขพอร์ตได้เลยครับ"
    t0 = datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc)

    def _run_with_turn(turn_fn, name: str):
        db = tmp_path / f"{name}.db"
        return care_runner.run_hourly_batch(
            db_path=db,
            account_slug="black_liquidity",
            live_send=False,
            force_outside_hours=True,
            typing_settle_seconds=0.0,
            fetch_ready_fn=lambda **_kw: {
                "ok": True,
                "source": "auto:care_queue",
                "rows": [
                    {
                        "id": 1,
                        "sender_id": "U_SHORT_1",
                        "message_type": "text",
                        "payload": {"text": "สวัสดีครับ"},
                        "status": "ready",
                        "created_at": t0.isoformat(),
                    }
                ],
            },
            read_oa_fn=lambda *a, **kw: {"ok": True, "messages": [{"direction": "in", "text": "สวัสดีครับ"}]},
            turn_fn=turn_fn,
            mark_done_fn=lambda ids, **k: None,
            drain_fn=lambda **_kw: {"ok": True, "outcomes": {}},
            clock_fn=lambda: t0,
        )

    # Case 1: attempt 1 too long -> retries once with bubble_too_long -> sends shortened reply.
    seen_fb: list[str | None] = []

    def _turn_shorten(**kw):
        seen_fb.append(kw.get("gate_error_feedback"))
        if len(seen_fb) == 1:
            return {"action": "reply", "confidence": 0.95, "bubbles": [long_reply], "reason": "ok"}
        return {"action": "reply", "confidence": 0.95, "bubbles": [short_reply], "reason": "short"}

    res1 = _run_with_turn(_turn_shorten, "shorten")
    assert len(seen_fb) == 2
    assert seen_fb[0] is None
    assert "bubble_too_long" in str(seen_fb[1])
    assert res1["threads"][0]["action"] == "reply"

    # Case 2: attempt 2 still too long -> NEVER drops the reply (still sends reply).
    seen_still: list[str | None] = []

    def _turn_still_long(**kw):
        seen_still.append(kw.get("gate_error_feedback"))
        return {"action": "reply", "confidence": 0.95, "bubbles": [long_reply], "reason": "ok"}

    res2 = _run_with_turn(_turn_still_long, "still_long")
    assert len(seen_still) == 2
    assert res2["threads"][0]["action"] == "reply"

    # Case 3: a taught (deterministic) reply is approved wording and is never sent back to a model.
    seen_taught: list[str | None] = []

    def _turn_taught(**kw):
        seen_taught.append(kw.get("gate_error_feedback"))
        return {"action": "reply", "confidence": 1.0, "bubbles": [long_reply], "reason": "kb", "_model_used": "deterministic:bl_lunar:kb"}

    res3 = _run_with_turn(_turn_taught, "taught")
    assert seen_taught == [None]
    assert res3["threads"][0]["action"] == "reply"
