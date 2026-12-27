"""Offline tests for Spend Control §11 Item E: off-by-default spend halt & human handoff."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from typing import Any
import urllib.error

import pytest

from lib.care import llm_client
from lib.care.spend_handoff import (
    SpendHaltedError,
    get_halted_providers,
    is_provider_halted,
    notify_spend_handoff_once,
)
from tools import care_runner


def _gemini_ok_response() -> dict[str, Any]:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "action": "reply",
                                    "confidence": 0.95,
                                    "bubbles": ["สวัสดีครับ"],
                                    "reason": "ok",
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }


def _openrouter_ok_response() -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "action": "reply",
                            "confidence": 0.92,
                            "bubbles": ["fallback ok"],
                            "reason": "fallback",
                        }
                    )
                }
            }
        ]
    }


def _http_402(url: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url=url,
        code=402,
        msg="Payment Required",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(b'{"error":"budget_exhausted"}'),
    )


def test_default_behavior_unchanged_when_no_halt(tmp_path: Path) -> None:
    missing_halt = tmp_path / "provider_halt.json"
    halted, reason = get_halted_providers(env={}, halt_file=missing_halt)
    assert halted == frozenset()
    assert reason == ""
    assert is_provider_halted("gemini", env={}, halt_file=missing_halt) == (False, "")

    calls: list[str] = []

    def fake_post(url: str, _headers: Any, _payload: Any, _timeout: float) -> dict[str, Any]:
        calls.append(url)
        return _gemini_ok_response()

    dec = llm_client.generate_care_decision(
        system_prompt="sys",
        user_prompt="hi",
        env={"GEMINI_API_KEY": "fake-g-key", "OPENROUTER_API_KEY": "fake-or-key"},
        halt_file=missing_halt,
        http_post_fn=fake_post,
    )
    assert dec["action"] == "reply"
    assert dec["_provider"] == "gemini"
    assert len(calls) == 1
    assert "generativelanguage.googleapis.com" in calls[0]


def test_both_providers_halted_via_env_makes_zero_http_calls(tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_post(url: str, _headers: Any, _payload: Any, _timeout: float) -> dict[str, Any]:
        calls.append(url)
        return _gemini_ok_response()

    with pytest.raises(SpendHaltedError) as exc_info:
        llm_client.generate_care_decision(
            system_prompt="sys",
            user_prompt="hi",
            env={
                "GEMINI_API_KEY": "fake-g-key",
                "OPENROUTER_API_KEY": "fake-or-key",
                "ORG_SPEND_STOP_PROVIDERS": "gemini,openrouter",
            },
            halt_file=tmp_path / "none.json",
            http_post_fn=fake_post,
        )
    assert calls == []
    assert set(exc_info.value.providers) == {"gemini", "openrouter"}


def test_halt_file_gemini_only_skips_gemini_and_uses_openrouter(tmp_path: Path) -> None:
    halt_file = tmp_path / "provider_halt.json"
    halt_file.write_text(
        json.dumps({"halted_providers": ["gemini"], "reason": "unexplained_drop"}),
        encoding="utf-8",
    )
    calls: list[str] = []

    def fake_post(url: str, _headers: Any, _payload: Any, _timeout: float) -> dict[str, Any]:
        calls.append(url)
        return _openrouter_ok_response()

    dec = llm_client.generate_care_decision(
        system_prompt="sys",
        user_prompt="hi",
        env={"GEMINI_API_KEY": "fake-g-key", "OPENROUTER_API_KEY": "fake-or-key"},
        halt_file=halt_file,
        http_post_fn=fake_post,
    )
    assert len(calls) == 1
    assert "openrouter.ai" in calls[0]
    assert dec["_provider"] == "openrouter"
    assert "gemini_spend_halted" in dec["_fallback_from"]


def test_halt_file_all_or_corrupt_fails_closed_with_zero_calls(tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_post(url: str, _headers: Any, _payload: Any, _timeout: float) -> dict[str, Any]:
        calls.append(url)
        return _gemini_ok_response()

    halt_all = tmp_path / "all.json"
    halt_all.write_text(json.dumps({"halted": True, "reason": "kill_switch"}), encoding="utf-8")
    with pytest.raises(SpendHaltedError) as exc1:
        llm_client.generate_care_decision(
            system_prompt="sys",
            user_prompt="hi",
            env={"GEMINI_API_KEY": "fake-g-key"},
            halt_file=halt_all,
            http_post_fn=fake_post,
        )
    assert exc1.value.reason == "kill_switch"

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{bad json", encoding="utf-8")
    with pytest.raises(SpendHaltedError) as exc2:
        llm_client.generate_care_decision(
            system_prompt="sys",
            user_prompt="hi",
            env={"GEMINI_API_KEY": "fake-g-key"},
            halt_file=corrupt,
            http_post_fn=fake_post,
        )
    assert exc2.value.reason == "halt_file_unreadable"
    assert calls == []


def test_http_402_raises_spend_halted_error(tmp_path: Path) -> None:
    def fake_402(url: str, _headers: Any, _payload: Any, _timeout: float) -> dict[str, Any]:
        raise _http_402(url)

    with pytest.raises(SpendHaltedError) as exc_info:
        llm_client.generate_care_decision(
            system_prompt="sys",
            user_prompt="hi",
            env={"GEMINI_API_KEY": "fake-g-key", "OPENROUTER_API_KEY": "fake-or-key"},
            halt_file=tmp_path / "none.json",
            http_post_fn=fake_402,
        )
    assert set(exc_info.value.providers) == {"gemini", "openrouter"}
    assert "402" in exc_info.value.reason


def test_describe_image_reraises_spend_halted(tmp_path: Path) -> None:
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    with pytest.raises(SpendHaltedError):
        llm_client.describe_image_for_lunar(
            [img],
            env={"GEMINI_API_KEY": "fake-g-key", "ORG_SPEND_STOP_PROVIDERS": "all"},
            halt_file=tmp_path / "none.json",
        )


def test_notify_spend_handoff_once_dedupes_within_cooldown(tmp_path: Path) -> None:
    sf = tmp_path / "spend_handoff_alerts.json"
    sent_msgs: list[str] = []

    def sender(msg: str) -> dict[str, Any]:
        sent_msgs.append(msg)
        return {"ok": True}

    r1 = notify_spend_handoff_once(
        state_file=sf,
        channel="line_oa:mooniex",
        providers=("gemini", "openrouter"),
        reason="http_402_budget_exhausted",
        cooldown_s=3600,
        now_ts=1000.0,
        sender=sender,
    )
    r2 = notify_spend_handoff_once(
        state_file=sf,
        channel="line_oa:mooniex",
        providers=("openrouter", "gemini"),
        reason="http_402_budget_exhausted",
        cooldown_s=3600,
        now_ts=2800.0,  # 30 min later (next timer tick)
        sender=sender,
    )
    r3 = notify_spend_handoff_once(
        state_file=sf,
        channel="line_oa:mooniex",
        providers=("gemini", "openrouter"),
        reason="http_402_budget_exhausted",
        cooldown_s=3600,
        now_ts=4700.0,  # >60 min later
        sender=sender,
    )
    assert r1["sent"] is True and r1["deduped"] is False
    assert r2["sent"] is False and r2["deduped"] is True
    assert r3["sent"] is True and r3["deduped"] is False
    assert len(sent_msgs) == 2
    assert "blocker · urgent" in sent_msgs[0]


def test_notify_spend_handoff_once_does_not_cooldown_on_failed_delivery(tmp_path: Path) -> None:
    sf = tmp_path / "spend_handoff_fail.json"
    calls: list[str] = []

    def fail_then_ok(msg: str) -> dict[str, Any]:
        calls.append(msg)
        return {"ok": len(calls) > 1, "rc": 1 if len(calls) == 1 else 0}

    r1 = notify_spend_handoff_once(
        state_file=sf,
        channel="line_oa:mooniex",
        providers=("gemini",),
        reason="http_402_budget_exhausted",
        cooldown_s=3600,
        now_ts=1000.0,
        sender=fail_then_ok,
    )
    # Delivery failed -> MUST NOT write cooldown state, next call retries immediately
    assert r1["sent"] is False and r1["deduped"] is False
    assert not sf.exists()

    r2 = notify_spend_handoff_once(
        state_file=sf,
        channel="line_oa:mooniex",
        providers=("gemini",),
        reason="http_402_budget_exhausted",
        cooldown_s=3600,
        now_ts=1060.0,
        sender=fail_then_ok,
    )
    assert r2["sent"] is True and r2["deduped"] is False
    assert len(calls) == 2


def test_care_runner_leaves_row_pending_and_dedupes_handoff_alert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda *_a, **_kw: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda *_a, **_kw: "")
    db_path = tmp_path / "care.sqlite3"
    marked_done: list[list[int]] = []
    coo_alerts: list[str] = []
    base_time = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)

    row = {
        "id": 77,
        "sender_id": "Ucust1",
        "customer_id": "Ucust1",
        "display_name": "Cust 1",
        "text": "สวัสดีครับ สอบถามครับ",
        "message_type": "text",
        "status": "ready",
        "received_at": base_time.isoformat(),
    }

    def fake_fetch(**_kw: Any) -> dict[str, Any]:
        return {"rows": [row]}

    def fake_turn(**_kw: Any) -> dict[str, Any]:
        raise SpendHaltedError(("gemini", "openrouter"), reason="unexplained_drop")

    def fake_mark_done(ids: list[int]) -> None:
        marked_done.append(ids)

    def fake_drain(**_kw: Any) -> dict[str, Any]:
        return {"sent": 0, "outcomes": {}}

    def fake_oa_list(**_kw: Any) -> dict[str, Any]:
        return {"rows": []}

    def fake_oa_read(**_kw: Any) -> dict[str, Any]:
        return {"messages": []}

    def fake_sender(msg: str) -> dict[str, Any]:
        coo_alerts.append(msg)
        return {"ok": True}

    res1 = care_runner.run_hourly_batch(
        db_path=db_path,
        account_slug="mooniex",
        live_send=True,
        force_outside_hours=True,
        typing_settle_seconds=0.0,
        fetch_ready_fn=fake_fetch,
        turn_fn=fake_turn,
        mark_done_fn=fake_mark_done,
        drain_fn=fake_drain,
        fetch_oa_fn=fake_oa_list,
        read_oa_fn=fake_oa_read,
        spend_handoff_sender=fake_sender,
        clock_fn=lambda: base_time,
    )
    res2 = care_runner.run_hourly_batch(
        db_path=db_path,
        account_slug="mooniex",
        live_send=True,
        force_outside_hours=True,
        typing_settle_seconds=0.0,
        fetch_ready_fn=fake_fetch,
        turn_fn=fake_turn,
        mark_done_fn=fake_mark_done,
        drain_fn=fake_drain,
        fetch_oa_fn=fake_oa_list,
        read_oa_fn=fake_oa_read,
        spend_handoff_sender=fake_sender,
        clock_fn=lambda: base_time + timedelta(minutes=30),
    )

    assert marked_done == []
    assert res1["threads"][0]["action"] == "spend_halted_handoff"
    assert res1["threads"][0]["handoff_alert"]["sent"] is True
    assert res2["threads"][0]["action"] == "spend_halted_handoff"
    assert res2["threads"][0]["handoff_alert"]["deduped"] is True
    assert len(coo_alerts) == 1


@pytest.mark.parametrize("message,handoff", [
    ("Your project has exceeded its monthly spending cap. RESOURCE_EXHAUSTED", True),
    ("Quota exceeded: GenerateRequestsPerDayPerProjectPerModel. Check your plan and billing details.", True),
    ("Quota exceeded: GenerateRequestsPerMinutePerProjectPerModel. Check your plan and billing details. RESOURCE_EXHAUSTED",
     False),
    ("Resource has been exhausted (e.g. check quota). RESOURCE_EXHAUSTED", False),
    ("The model is overloaded", False),
])
def test_gemini_cap_answers_429_and_openrouter_402_hands_over(tmp_path: Path, message: str, handoff: bool) -> None:
    """CEO Q-20261227-0248-f4f8: no OpenRouter top-up; a person takes over when Gemini is used up."""
    def fake(url: str, _headers: Any, _payload: Any, _timeout: float) -> dict[str, Any]:
        if "googleapis" in url:
            raise urllib.error.HTTPError(url, 429, "x", {}, io.BytesIO(message.encode()))
        raise _http_402(url)

    with pytest.raises(SpendHaltedError if handoff else RuntimeError) as got:
        llm_client.generate_care_decision(
            system_prompt="s", user_prompt="u",
            env={"CARE_GEMINI_API_KEY": "g", "OPENROUTER_WORKER_API_KEY": "o"},
            halt_file=tmp_path / "none.json", http_post_fn=fake,
        )
    assert isinstance(got.value, SpendHaltedError) is handoff
