from __future__ import annotations

from pathlib import Path
from typing import Any

from tools import care_runner


def test_line_oa_image_turn_runs_vision_ocr_then_routes_to_lunar_agno(tmp_path: Path) -> None:
    """COO Live Audit Bugfix (2026-12-19 21:07 TH — ชิตชัย ชำเรืองฤทธิ์ MT5 213950809):
    When a LINE OA customer sends ONLY `[IMAGE attachment]` (`media_files` non-empty, 0 typed digits),
    `invoke_care_llm_turn` extracts the screenshot via `describe_image_for_lunar` and passes
    `metadata.vision_summary` to `LuNar Agno` (`/v1/chat/turn`) so `PreVerifier` / `PostVerifier`
    verifies `213950809` in 1 single turn instead of bypassing Agno and escalating!
    """
    fake_img = tmp_path / "mt5_shot.jpg"
    fake_img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 128)

    seen_calls: list[tuple[str, dict[str, Any]]] = []

    def _fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        seen_calls.append((url, payload))
        if "generativelanguage.googleapis.com" in url:
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"action":"reply","confidence":0.96,"bubbles":["หน้าจอพอร์ตจริง Exness MT5 Standard เลขบัญชี 213950809"],"reason":"vision_read"}'
                                }
                            ]
                        }
                    }
                ]
            }
        if url.endswith("/v1/chat/turn"):
            assert payload["channel"] == "black_liquidity"
            assert "213950809" in payload["metadata"]["vision_summary"]
            return {
                "ok": True,
                "action": "reply",
                "confidence": 0.98,
                "bubbles": [
                    "ยืนยันบัญชี 213950809 เรียบร้อยครับ บัญชีนี้อยู่ในระบบพาร์ทเนอร์รับเงินคืนรีเบตแล้ว เริ่มเทรดได้เลยครับ"
                ],
                "reason": "verified_exness_213950809",
                "model_used": "gemini-3-flash-preview",
                "tool_calls": [{"agent": "PreVerifier", "tool_name": "verify_exness_account"}],
            }
        raise AssertionError(f"Unexpected URL {url}")

    res = care_runner.invoke_care_llm_turn(
        customer_id="U_CHITCHAI_213950809",
        display_name="ชิตชัย ชำเรืองฤทธิ์",
        history_data={
            "outbound": ["กดสมัครลิงก์ https://one.exnessonelink.com/a/111155019/?campaign=45776 แล้วส่งเลข MT5 มาเช็กได้เลยครับ"]
        },
        events_data=[{"type": "image", "text": "[IMAGE attachment]"}],
        media_dir=tmp_path,
        media_files=[str(fake_img)],
        account_slug="black_liquidity",
        env={"GEMINI_API_KEY": "stub_gem_token", "LUNAR_AGNO_URL": "http://127.0.0.1:18791"},
        http_post_fn=_fake_http,
    )
    assert res["action"] == "reply"
    assert res["_provider"] == "lunar_agno"
    assert "ยืนยันบัญชี 213950809" in res["bubbles"][0]
    assert len(seen_calls) == 2
