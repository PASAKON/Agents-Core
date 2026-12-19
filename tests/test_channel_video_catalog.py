from __future__ import annotations

from pathlib import Path
from typing import Any

from lib.channel_video_catalog import (
    SAFETY_BUFFER_VIDEO_REPLY,
    ChannelVideoCatalogStore,
    match_shared_dm_video,
    sync_channel_videos,
)
from tools.bl_dm.browser import DmMessage, ThreadState
from tools.bl_dm.cli import _handle_opened_defense_thread, should_inspect_inbox_row
from tools.bl_dm.ledger import DMLedger
from tools.bl_dm.lunar import validate_lunar_bubbles, validate_lunar_reply
from tools.lunar_gateway_api import LunarGatewayService


class _FakeBrowser:
    def __init__(self, *, cover_path: str = "", dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self._cover_path = cover_path
        self.replied_calls: list[dict[str, Any]] = []
        self.cover_capture_calls = 0

    def capture_latest_shared_video_cover(self, out_dir: Path, *, conv_id: str = "", folder: str = "auto") -> str:
        self.cover_capture_calls += 1
        return self._cover_path

    def reply_conversation(
        self,
        conv_id: str,
        parts: list[str],
        *,
        folder: str = "auto",
        allow_after_out: bool = False,
    ) -> dict[str, Any]:
        self.replied_calls.append({"conv_id": conv_id, "parts": list(parts), "folder": folder})
        return {"conv_id": conv_id, "parts": list(parts), "sent_parts": len(parts), "status": "sent"}


def test_catalog_seeds_and_gateway_endpoints(tmp_path: Path) -> None:
    store = ChannelVideoCatalogStore(tmp_path / "videos.sqlite3")
    videos = store.list_videos("black_liquidity")
    assert len(videos) >= 6
    by_id = {v["video_id"]: v for v in videos}
    assert by_id["7720543953698786581"]["broker"] == "exness"
    assert by_id["7720336115638652181"]["broker"] == "xm"
    assert by_id["7719083964400471316"]["cta_keyword"] == "คืนสเปรด"

    stub_token = "x" * 24
    svc = LunarGatewayService(
        api_key=stub_token,
        proposals_db=tmp_path / "props.sqlite3",
        video_catalog_store=store,
        video_sync_fn=lambda s, **kw: sync_channel_videos(
            s,
            channel_slug=kw.get("channel_slug", "black_liquidity"),
            use_studio_browser=False,
            run_vision_ocr=False,
        ),
    )
    hdr = {"X-Lunar-Gateway-Key": stub_token}
    st_get, resp_get = svc.dispatch("GET", "/internal/lunar/channel-videos?channel=black_liquidity", hdr)
    assert st_get == 200
    assert resp_get["ok"] is True
    assert resp_get["count"] >= 6

    st_sync, resp_sync = svc.dispatch(
        "POST",
        "/internal/lunar/channel-videos/sync",
        hdr,
        {"channel": "black_liquidity", "use_studio_browser": False, "run_vision_ocr": False},
    )
    assert st_sync == 200
    assert resp_sync["ok"] is True
    assert resp_sync["total_videos"] >= 6


def test_tier1_zero_token_matching_and_external_rejection(tmp_path: Path) -> None:
    store = ChannelVideoCatalogStore(tmp_path / "videos.sqlite3")

    # 1. Exact video_id match for Exness tutorial -> warm Exness intent confirmation (0 tokens)
    m_ex = match_shared_dm_video(
        store,
        channel_slug="black_liquidity",
        shared_video_id="7720543953698786581",
    )
    assert m_ex.matched_our_video is True
    assert m_ex.tier == "tier1_video_id"
    assert m_ex.broker == "exness"
    assert m_ex.opening_reply == "สวัสดีครับ สนใจขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"
    assert validate_lunar_reply(m_ex.opening_reply) == []

    # 2. Exact video_id match for XM tutorial -> warm XM intent confirmation
    m_xm = match_shared_dm_video(
        store,
        channel_slug="black_liquidity",
        shared_video_id="7720336115638652181",
    )
    assert m_xm.matched_our_video is True
    assert m_xm.broker == "xm"
    assert m_xm.opening_reply == "สวัสดีครับ สนใจขอรับเงินคืนรีเบต XM ตามคลิปนี้ใช่ไหมครับ"
    assert validate_lunar_reply(m_xm.opening_reply) == []

    # 3. General spread-rebate clip (EP72) -> confirms spread rebate + asks XM or Exness, passes validator!
    m_gen = match_shared_dm_video(
        store,
        channel_slug="black_liquidity",
        shared_video_id="7719083964400471316",
    )
    assert m_gen.matched_our_video is True
    assert m_gen.broker == "general"
    assert "ขอรับเงินคืนค่าสเปรดตามคลิปนี้ใช่ไหมครับ" in m_gen.opening_reply
    assert "XM หรือ Exness" in m_gen.opening_reply
    assert validate_lunar_reply(m_gen.opening_reply) == []
    assert validate_lunar_bubbles([m_gen.opening_reply]) == []

    # 4. External channel video -> instant polite safety buffer (`กันชน`), 0 tokens!
    m_ext = match_shared_dm_video(
        store,
        channel_slug="black_liquidity",
        shared_video_id="9999999999999999999",
        shared_video_author="funny_cats_th",
    )
    assert m_ext.matched_our_video is False
    assert m_ext.tier == "tier1_external_author"
    assert m_ext.opening_reply == SAFETY_BUFFER_VIDEO_REPLY
    assert validate_lunar_reply(m_ext.opening_reply) == []


def test_tier2_vision_cover_fallback_match_and_unknown_buffer(tmp_path: Path) -> None:
    store = ChannelVideoCatalogStore(tmp_path / "videos.sqlite3")
    cover_file = tmp_path / "cover.jpg"
    cover_file.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 128)

    def _fake_http_matched(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": '{"action":"reply","confidence":0.94,"bubbles":["matched_our_video|7720543953698786581|exness|วิธีย้ายพาร์ทเนอร์ Exness"],"reason":"matched_our_channel"}'
                            }
                        ]
                    }
                }
            ]
        }

    m_vis = match_shared_dm_video(
        store,
        channel_slug="black_liquidity",
        cover_image_path=cover_file,
        env={"GEMINI_API_KEY": "fake_test_key"},
        http_post_fn=_fake_http_matched,
    )
    assert m_vis.matched_our_video is True
    assert m_vis.tier == "tier2_gemini_vision"
    assert m_vis.broker == "exness"
    assert m_vis.opening_reply == "สวัสดีครับ สนใจขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"

    def _fake_http_external(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": '{"action":"reply","confidence":0.96,"bubbles":["external_or_unknown||general|คลิปเต้นเพลงทั่วไป"],"reason":"not_our_channel"}'
                            }
                        ]
                    }
                }
            ]
        }

    m_ext_vis = match_shared_dm_video(
        store,
        channel_slug="black_liquidity",
        cover_image_path=cover_file,
        env={"GEMINI_API_KEY": "fake_test_key"},
        http_post_fn=_fake_http_external,
    )
    assert m_ext_vis.matched_our_video is False
    assert m_ext_vis.opening_reply == SAFETY_BUFFER_VIDEO_REPLY


def test_defense_heals_legacy_video_needs_human_and_replies_live(tmp_path: Path) -> None:
    with DMLedger(tmp_path) as ledger:
        # Simulate a thread previously stuck on `needs_human_reason='video'` (like flapaxe / มาโนช)
        ledger.upsert_conversation("manoch_trader", external_id="0:1:111:222", stage="commented")
        ledger.mark_needs_human("manoch_trader", "video")
        ledger.update_last_handled_preview("manoch_trader", "Shared a video", external_id="0:1:111:222")

        assert should_inspect_inbox_row(
            {
                "conv_id": "0:1:111:222",
                "handle": "manoch_trader",
                "folder": "requests",
                "unread": False,
                "preview": "Shared a video",
            },
            ledger,
        ) is True

        state = ThreadState(
            handle="manoch_trader",
            conv_id="0:1:111:222",
            display_name="มาโนช",
            folder="requests",
            exists=True,
            messages=[
                DmMessage(
                    direction="in",
                    kind="video",
                    text="",
                    shared_video_id="7720543953698786581",
                    shared_video_author="black_liquidity",
                )
            ],
        )
        browser = _FakeBrowser(dry_run=False)
        res = _handle_opened_defense_thread(
            state,
            fallback_handle="manoch_trader",
            conv_id="0:1:111:222",
            folder="requests",
            ledger=ledger,
            config={},
            browser=browser,  # type: ignore[arg-type]
            private_vars={},
            live=True,
            engine="lunar",
            sidebar_preview="แชร์วิดีโอแล้ว",
        )
        assert res["action"] == "replied"
        assert res["parts"] == ["สวัสดีครับ สนใจขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"]
        assert browser.cover_capture_calls == 0  # Tier-1 matched in 0 tokens, no cover capture needed!
        conv_after = ledger.get_conversation(user_handle="manoch_trader")
        assert conv_after is not None
        assert int(conv_after["needs_human"]) == 0
