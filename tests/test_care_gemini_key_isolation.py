"""Offline tests for dedicated CARE_GEMINI_API_KEY isolation with GEMINI_API_KEY fallback."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from lib.care import llm_client


def _ok_resp() -> dict[str, Any]:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "action": "reply",
                                    "confidence": 0.96,
                                    "bubbles": ["ok"],
                                    "reason": "ok",
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }


def test_prefers_care_gemini_api_key_over_shared_gemini_key(tmp_path: Path) -> None:
    seen_keys: list[str] = []

    def fake_post(_url: str, headers: dict[str, str], _payload: Any, _timeout: float) -> dict[str, Any]:
        seen_keys.append(headers.get("x-goog-api-key", ""))
        return _ok_resp()

    dec = llm_client.generate_care_decision(
        system_prompt="sys",
        user_prompt="hi",
        env={
            "CARE_GEMINI_API_KEY": "fake-care-isolated-key",
            "GEMINI_API_KEY": "fake-shared-org-key",
        },
        halt_file=tmp_path / "none.json",
        http_post_fn=fake_post,
    )
    assert dec["_provider"] == "gemini"
    assert seen_keys == ["fake-care-isolated-key"]


def test_falls_back_to_gemini_api_key_when_care_key_absent_or_blank(tmp_path: Path) -> None:
    seen_keys: list[str] = []

    def fake_post(_url: str, headers: dict[str, str], _payload: Any, _timeout: float) -> dict[str, Any]:
        seen_keys.append(headers.get("x-goog-api-key", ""))
        return _ok_resp()

    dec = llm_client.generate_care_decision(
        system_prompt="sys",
        user_prompt="hi",
        env={
            "CARE_GEMINI_API_KEY": "   ",
            "GEMINI_API_KEY": "fake-shared-org-key",
        },
        halt_file=tmp_path / "none.json",
        http_post_fn=fake_post,
    )
    assert dec["_provider"] == "gemini"
    assert seen_keys == ["fake-shared-org-key"]


def test_scrubs_care_gemini_api_key_from_errors(tmp_path: Path) -> None:
    secret = "fake-care-secret-value-12345"

    def boom(_url: str, _headers: dict[str, str], _payload: Any, _timeout: float) -> dict[str, Any]:
        raise RuntimeError(f"upstream failed with {secret}")

    try:
        llm_client.generate_care_decision(
            system_prompt="sys",
            user_prompt="hi",
            env={"CARE_GEMINI_API_KEY": secret},
            halt_file=tmp_path / "none.json",
            http_post_fn=boom,
        )
    except RuntimeError as exc:
        assert secret not in str(exc)
        assert "<REDACTED>" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")
