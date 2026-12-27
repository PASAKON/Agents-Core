"""Offline unit tests for tools/lunar_replay_ab.py (fake client, zero live API calls)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from lib.spend_gate import SpendGateRefused
from tools import lunar_replay_ab as lr


def _fake_resp(action: str, bubble: str, in_tok: int = 1000, cand_tok: int = 100, think_tok: int = 200) -> dict:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {"action": action, "confidence": 0.95, "bubbles": [bubble], "reason": "ok"},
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


class FakeReservation:
    def __init__(self, log: list, refuse_on_call: int | None = None, **kw):
        self.log = log
        self.refuse_on_call = refuse_on_call
        self.amount = kw["amount"]
        self.idx = len([e for e in log if e[0] == "reserve"]) + 1

    def reserve(self):
        if self.refuse_on_call == self.idx:
            raise SpendGateRefused("day cap full")
        self.log.append(("reserve", self.amount))
        return f"spend-{self.idx}"

    def settle(self, actual: float):
        self.log.append(("settle", actual))

    def release(self):
        self.log.append(("release", self.amount))


def test_dry_run_makes_no_calls_and_reports_worst_case_for_both_arms(capsys, tmp_path):
    prompt_file = tmp_path / "arm_a.txt"
    prompt_file.write_text("You are LuNar lead agent.", encoding="utf-8")
    rc = lr.main(["--dry-run", "--arm-a-prompt-file", str(prompt_file), "--max-usd", "0.10"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "dry_run"
    assert data["cases"] == 10
    assert data["arm_a_worst_usd"] > 0
    assert data["arm_b_worst_usd"] > 0
    assert abs(data["total_worst_usd"] - (data["arm_a_worst_usd"] + data["arm_b_worst_usd"])) < 1e-5


def test_ab_comparison_table_and_spend_ledger_lifecycle():
    calls = []
    res_log = []

    def fake_http(url, headers, payload, timeout):
        assert "generativelanguage.googleapis.com" in url
        assert "openrouter" not in url.lower()
        assert headers.get("x-goog-api-key") == "fake-key"
        calls.append(url)
        if len(calls) in (1, 2):
            return _fake_resp("reply", f"bubble-{len(calls)}")
        return _fake_resp("escalate", "")

    cases = lr.REPLAY_CASES[:2]
    report = lr.run_replay_ab(
        cases=cases,
        arm_a_instructions="LuNar Agno Lead instructions",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=fake_http,
        reservation_factory=lambda **kw: FakeReservation(res_log, **kw),
    )
    assert report["stopped_reason"] is None
    assert report["completed_cases"] == 2
    assert report["matches"] == 2
    assert len(calls) == 4
    assert [e[0] for e in res_log] == ["reserve", "settle"] * 4
    table = lr.render_comparison_table(report)
    assert "| case | action A | action B | match | reply A | reply B | USD A | USD B |" in table
    assert "C01_bl_dm_easy" in table
    assert "C02_bl_dm_partner_change" in table


def test_cap_stops_mid_run_before_next_call():
    calls = []
    res_log = []

    def fake_http(url, headers, payload, timeout):
        calls.append(url)
        # Report non-trivial spend so the next call's worst case exceeds max_usd
        return _fake_resp("reply", "ok", in_tok=10_000, cand_tok=1_000, think_tok=500)

    sp_a, up_a = lr.build_arm_prompts(lr.REPLAY_CASES[0], arm="A", arm_a_instructions="Lead prompt")
    w_a = lr.worst_case_call_usd(sp_a, up_a, thinking_budget=lr.ARM_A_THINKING_BUDGET)
    sp_b, up_b = lr.build_arm_prompts(lr.REPLAY_CASES[0], arm="B", arm_a_instructions="Lead prompt")
    w_b = lr.worst_case_call_usd(sp_b, up_b, thinking_budget=lr.ARM_B_THINKING_BUDGET)
    # Tight cap allows Arm A of case 1, then stops BEFORE Arm B of case 1
    cap = w_a + w_b * 0.5

    report = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:2],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=cap,
        http_post_fn=fake_http,
        reservation_factory=lambda **kw: FakeReservation(res_log, **kw),
    )
    assert len(calls) == 1
    assert report["completed_cases"] == 0
    assert report["stopped_reason"] is not None
    assert report["stopped_reason"].startswith("cap_stop_before_C01_bl_dm_easy_arm_B")
    assert [e[0] for e in res_log] == ["reserve", "settle"]


def test_gemini_error_releases_reservation_and_never_falls_back():
    calls = []
    res_log = []

    def boom(url, headers, payload, timeout):
        calls.append(url)
        raise RuntimeError("http 500")

    report = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:2],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=boom,
        reservation_factory=lambda **kw: FakeReservation(res_log, **kw),
    )
    assert len(calls) == 1
    assert report["stopped_reason"] is not None
    assert "gemini_error_C01_bl_dm_easy_arm_A" in report["stopped_reason"]
    assert [e[0] for e in res_log] == ["reserve", "release"]


def test_spend_gate_refusal_stops_before_http_call():
    calls = []
    res_log = []

    def fake_http(*a, **kw):
        calls.append(a)
        return _fake_resp("reply", "ok")

    report = lr.run_replay_ab(
        cases=lr.REPLAY_CASES[:1],
        arm_a_instructions="Lead prompt",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=fake_http,
        reservation_factory=lambda **kw: FakeReservation(res_log, refuse_on_call=1, **kw),
    )
    assert calls == []
    assert "spend_gate_refused" in (report["stopped_reason"] or "")


def test_refuses_cases_json_inside_repo_and_has_no_openrouter_or_send_imports():
    inside = lr.ROOT / "tmp-real-chats.json"
    with pytest.raises(ValueError, match="outside the git repo"):
        lr._check_cases_outside_repo(inside)

    src = Path(lr.__file__).read_text(encoding="utf-8")
    assert "openrouter.ai" not in src
    assert "call_openrouter" not in src
    for banned in ("browser_sender", "care_outbox", "care_approved_reply", "bl_dm", "line_oa"):
        assert f"import {banned}" not in src
        assert f"from tools.{banned}" not in src
        assert f"from lib.care.{banned}" not in src
