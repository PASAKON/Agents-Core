"""Offline tests for Meta Graph API Page client, YT/FB drip scheduler, and MoonieX Poster 4-tag/tiktok-only rules."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import subprocess
from typing import Any
import urllib.request

import pytest

from tools import bl_multi_drip, mooniex_poster, yt_jadetally


def test_yt_blackliquidity_handle_updated_to_blackliquidityth() -> None:
    assert yt_jadetally.BLACKLIQUIDITY_HANDLE == "@blackliquidityth"
    prof = yt_jadetally.get_channel_profile("blackliquidity")
    assert prof["handle"] == "@blackliquidityth"
    assert prof["channel_id"] == "UCOAepnUB9kmEj75ofIrbgjg"


def test_mooniex_poster_4_hashtag_cap_and_tiktok_only_flag() -> None:
    # 4 tags with #blackliquidity first -> valid (Slot #5 reserved for CEO manual tag)
    mooniex_poster._validate_description_hashtags(
        "black_liquidity",
        "ผ่ากลโกงโบรกเถื่อน\n#BLACKLIQUIDITY #เตือนภัยลงทุน #ตลาดการเงิน #เทรดทอง",
    )
    # 5 tags on TikTok -> must raise ValueError per CEO ruling 2026-12-18
    with pytest.raises(ValueError, match="4"):
        mooniex_poster._validate_description_hashtags(
            "black_liquidity",
            "ผ่ากลโกงโบรกเถื่อน\n#BLACKLIQUIDITY #แท็ก2 #แท็ก3 #แท็ก4 #แท็ก5",
        )


def test_fb_page_api_reel_and_resumable_video_and_page_lock(tmp_path: Path) -> None:
    from tools.fb_page_api import (
        FacebookComplianceError,
        FacebookPageClient,
        PageLockMismatchError,
    )

    vid = tmp_path / "ep75.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 1024)
    cov = tmp_path / "ep75_cover.jpg"
    cov.write_bytes(b"\xff\xd8\xff\xe0" + b"c" * 256)

    # 1) Page lock mismatch refused
    def bad_page_transport(req: urllib.request.Request, _timeout: float) -> bytes:
        return json.dumps({"id": "999", "name": "Wrong Page", "username": "wrongpage"}).encode("utf-8")

    bad_client = FacebookPageClient(
        page_key="blackliquidity",
        env={"FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW": "EAATESTTOKEN1234567890"},
        transport=bad_page_transport,
    )
    with pytest.raises(PageLockMismatchError):
        bad_client.verify_page_lock()

    # 2) Rule 7 blocks links and partner codes on Facebook captions & comments
    calls: list[tuple[str, str, bytes]] = []

    def fake_graph_transport(req: urllib.request.Request, _timeout: float) -> bytes:
        body = req.data or b""
        calls.append((req.get_method(), req.full_url, body))
        url = req.full_url
        if "/me?" in url:
            return json.dumps(
                {
                    "id": "122099887766",
                    "name": "Black Liquidity",
                    "username": "blackliquidity",
                    "link": "https://www.facebook.com/blackliquidity/",
                }
            ).encode("utf-8")
        if "/video_reels" in url:
            txt = body.decode("utf-8", "replace")
            if '"upload_phase": "start"' in txt or "upload_phase=start" in txt:
                return json.dumps(
                    {
                        "video_id": "555111222",
                        "upload_url": "https://rupload.facebook.com/video-upload/v21.0/555111222",
                    }
                ).encode("utf-8")
            return json.dumps({"success": True, "post_id": "122099887766_555111222"}).encode("utf-8")
        if "rupload.facebook.com" in url:
            return json.dumps({"success": True}).encode("utf-8")
        if "graph-video.facebook.com" in url and "/videos" in url:
            txt = body.decode("utf-8", "replace")
            if "upload_phase=start" in txt:
                return json.dumps(
                    {
                        "upload_session_id": "sess_99",
                        "video_id": "777888999",
                        "start_offset": "0",
                        "end_offset": str(vid.stat().st_size),
                    }
                ).encode("utf-8")
            if 'name="upload_phase"\r\n\r\ntransfer' in txt:
                return json.dumps(
                    {
                        "start_offset": str(vid.stat().st_size),
                        "end_offset": str(vid.stat().st_size),
                    }
                ).encode("utf-8")
            return json.dumps({"success": True, "post_id": "122099887766_777888999"}).encode("utf-8")
        if "/777888999?" in url:
            return json.dumps(
                {"id": "777888999", "permalink_url": "/blackliquidity/videos/777888999/"}
            ).encode("utf-8")
        raise AssertionError(f"Unexpected Graph URL: {url}")

    client = FacebookPageClient(
        page_key="blackliquidity",
        env={"FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW": "EAATESTTOKEN1234567890"},
        transport=fake_graph_transport,
    )

    with pytest.raises(FacebookComplianceError):
        client.publish_video_auto(video_path=vid, caption="สมัครเลย 898DY", duration_sec=45.0)
    with pytest.raises(FacebookComplianceError):
        client.publish_video_auto(video_path=vid, caption="ดูที่ https://mooniex.com/c/@blackliquidity", duration_sec=45.0)

    # 3) <=90s clip uses Reels API
    reel_res = client.publish_video_auto(
        video_path=vid,
        caption="เจาะลึกโครงสร้างโบรกเถื่อน\n#BLACKLIQUIDITY #เตือนภัยลงทุน #ตลาดการเงิน #ความรู้เทรดเดอร์ #เทรดทอง #ข่าวเศรษฐกิจ",
        duration_sec=58.0,
    )
    assert reel_res["ok"] is True
    assert reel_res["mode"] == "reel"
    assert reel_res["video_id"] == "555111222"
    assert reel_res["permalink_url"] == "https://www.facebook.com/reel/555111222"

    # 4) >90s clip (122.6s) uses resumable Page Videos API + custom cover thumb
    long_res = client.publish_video_auto(
        video_path=vid,
        caption="ผ่าแก๊งโบรกเถื่อน 17,000 ล้าน\n#BLACKLIQUIDITY #เตือนภัยลงทุน #ตลาดการเงิน #เทรดทอง",
        title="ผ่าแก๊งโบรกเถื่อน 17,000 ล้าน",
        cover_path=cov,
        duration_sec=122.6,
    )
    assert long_res["ok"] is True
    assert long_res["mode"] == "video"
    assert long_res["video_id"] == "777888999"
    assert long_res["permalink_url"] == "https://www.facebook.com/blackliquidity/videos/777888999/"


def test_fb_page_api_comments_unanswered_and_idempotent_reply(tmp_path: Path) -> None:
    from tools.fb_page_api import FacebookComplianceError, FacebookPageClient

    posted_replies: list[str] = []

    def fake_transport(req: urllib.request.Request, _timeout: float) -> bytes:
        url = req.full_url
        if "/me?" in url:
            return json.dumps({"id": "122099", "name": "Black Liquidity", "username": "blackliquidity"}).encode("utf-8")
        if "/post_1/comments" in url and req.get_method() == "GET":
            return json.dumps(
                {
                    "data": [
                        {
                            "id": "c_answered",
                            "message": "น่ากลัวมากครับ",
                            "from": {"id": "u1", "name": "User 1"},
                            "comments": {"data": [{"id": "r1", "message": "ใช่เลยครับ", "from": {"id": "122099"}}]},
                        },
                        {
                            "id": "c_open",
                            "message": "ขอบคุณสำหรับข้อมูลครับ",
                            "from": {"id": "u2", "name": "User 2"},
                            "comments": {"data": []},
                        },
                    ]
                }
            ).encode("utf-8")
        if "/c_open/comments" in url and req.get_method() == "POST":
            posted_replies.append((req.data or b"").decode("utf-8"))
            return json.dumps({"id": "c_open_reply_1"}).encode("utf-8")
        raise AssertionError(f"Unexpected request: {req.get_method()} {url}")

    client = FacebookPageClient(
        page_key="blackliquidity",
        env={"FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW": "EAATESTTOKEN1234567890"},
        transport=fake_transport,
    )
    unanswered = client.list_comments(object_id="post_1", unanswered_only=True)
    assert [c["id"] for c in unanswered] == ["c_open"]

    with pytest.raises(FacebookComplianceError):
        client.reply_comment(comment_id="c_open", message="ใส่โค้ด QPHQ7 เลยครับ")

    ledger_file = tmp_path / "fb_replies.json"
    r1 = client.reply_comment(comment_id="c_open", message="ยินดีมากครับ ระวังมิจฉาชีพด้วยนะครับ", ledger_path=ledger_file)
    assert r1["mode"] == "live"
    assert r1["reply_id"] == "c_open_reply_1"
    assert len(posted_replies) == 1

    # Second call is idempotently skipped via ledger
    r2 = client.reply_comment(comment_id="c_open", message="ยินดีมากครับ ระวังมิจฉาชีพด้วยนะครับ", ledger_path=ledger_file)
    assert r2["skipped"] == "already_replied_in_ledger"
    assert len(posted_replies) == 1


def test_bl_multi_drip_graph_api_facebook_moderate_tags_and_dynamic_manifest_append(tmp_path: Path) -> None:
    assert bl_multi_drip.MAX_TAGS == 8

    vid1 = tmp_path / "ep1.mp4"
    vid1.write_bytes(b"mp4_1")
    vid2 = tmp_path / "ep2.mp4"
    vid2.write_bytes(b"mp4_2")

    manifest_path = tmp_path / "drip_manifest.json"
    ep1_obj = {
        "episode_id": "EP01_TEST",
        "video_path": str(vid1),
        "title": "ผ่ากลโกงโบรกเถื่อน 17,000 ล้าน",
        "description": "เนื้อหาเพื่อการศึกษา ไม่ใช่คำแนะนำหรือการชักชวนลงทุน การเทรดมีความเสี่ยงสูง",
        "hashtags": [
            "#BLACKLIQUIDITY",
            "#เตือนภัยลงทุน",
            "#ตลาดการเงิน",
            "#ความรู้เทรดเดอร์",
            "#เทรดทอง",
            "#ข่าวเศรษฐกิจ",
        ],
        "platforms": ["youtube", "facebook"],
    }
    manifest_path.write_text(json.dumps({"queue": [ep1_obj]}, ensure_ascii=False), encoding="utf-8")

    ran_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        ran_cmds.append(cmd)
        joined = " ".join(cmd)
        if "yt_jadetally.py" in joined:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"video_id": "yt_123", "shorts_url": "https://www.youtube.com/shorts/yt_123"}),
                stderr="",
            )
        if "fb_page_api.py" in joined:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {
                        "ok": True,
                        "mode": "video",
                        "video_id": "fb_456",
                        "permalink_url": "https://www.facebook.com/blackliquidity/videos/fb_456/",
                    }
                ),
                stderr="",
            )
        raise AssertionError(f"Unexpected subprocess cmd: {cmd}")

    state_dir = tmp_path / "state"
    t1 = datetime.fromisoformat("2026-12-18T12:05:00+07:00")
    res1 = bl_multi_drip.plan_and_run_drip(
        manifest_path=manifest_path,
        state_dir=state_dir,
        live=True,
        now_dt=t1,
        use_infisical=True,
        check_script_path=tmp_path / "no_check.sh",
        runner=fake_runner,
    )
    assert res1["ok"] is True
    events1 = {d["event"] for d in res1["dispatches"]}
    assert events1 == {"published_youtube", "published_facebook"}
    assert any("fb_page_api.py" in " ".join(c) for c in ran_cmds)

    # Now PH BL dynamically appends a 2nd episode to drip_manifest.json before the 14:30 slot!
    ep2_obj = {
        "episode_id": "EP02_APPENDED",
        "video_path": str(vid2),
        "title": "ชำแหละแชร์ลูกโซ่ทองคำ",
        "description": "เนื้อหาเพื่อการศึกษา ไม่ใช่คำแนะนำหรือการชักชวนลงทุน การเทรดมีความเสี่ยงสูง",
        "hashtags": ["#BLACKLIQUIDITY", "#เตือนภัยลงทุน", "#ตลาดการเงิน", "#เทรดทอง"],
        "platforms": ["youtube", "facebook"],
    }
    manifest_path.write_text(json.dumps({"queue": [ep1_obj, ep2_obj]}, ensure_ascii=False), encoding="utf-8")
    ran_cmds.clear()

    t2 = datetime.fromisoformat("2026-12-18T16:05:00+07:00")
    res2 = bl_multi_drip.plan_and_run_drip(
        manifest_path=manifest_path,
        state_dir=state_dir,
        live=True,
        now_dt=t2,
        use_infisical=True,
        check_script_path=tmp_path / "no_check.sh",
        runner=fake_runner,
    )
    assert res2["ok"] is True
    # EP01 is skipped_already_published (0 duplicate uploads); EP02 publishes cleanly in the 14:30 slot!
    assert len(ran_cmds) == 2
    ep1_evts = [d["event"] for d in res2["dispatches"] if d.get("episode_id") == "EP01_TEST"]
    ep2_evts = [d["event"] for d in res2["dispatches"] if d.get("episode_id") == "EP02_APPENDED"]
    assert ep1_evts == ["skipped_already_published", "skipped_already_published"]
    assert set(ep2_evts) == {"published_youtube", "published_facebook"}


def test_fb_page_profiles_include_mypasakon_and_mooniex() -> None:
    from tools.fb_page_api import FacebookPageClient, get_page_profile

    mp_prof = get_page_profile("mypasakon")
    assert mp_prof["token_env"] == "FB_MYPASAKON_PAGE_ACCESS_TOKEN_RW"
    assert mp_prof["page_id_env"] == "FB_MYPASAKON_PAGE_ID"

    mx_prof = get_page_profile("mooniex")
    assert mx_prof["token_env"] == "FB_MOONIEX_PAGE_ACCESS_TOKEN_RW"
    assert mx_prof["page_id_env"] == "FB_MOONIEX_PAGE_ID"

    def mp_transport(req: urllib.request.Request, _timeout: float) -> bytes:
        assert "/me?" in req.full_url
        return json.dumps(
            {
                "id": "108371167413108",
                "name": "กอล์ฟ พัสกร : จิตวิทยาการเทรด",
                "username": "myPasakon",
                "link": "https://www.facebook.com/myPasakon/",
            }
        ).encode("utf-8")

    mp_client = FacebookPageClient(
        page_key="mypasakon",
        env={"FB_MYPASAKON_PAGE_ACCESS_TOKEN_RW": "EAATESTTOKEN_MP_123456"},
        transport=mp_transport,
    )
    info = mp_client.verify_page_lock()
    assert info["id"] == "108371167413108"
    assert info["username"] == "mypasakon"


def test_fit_video_title_counts_bytes_not_letters() -> None:
    import unicodedata

    from tools.fb_page_api import VIDEO_TITLE_MAX_BYTES, fit_video_title

    short = "ผ่าแก๊งโบรกเถื่อน 17,000 ล้าน"
    assert fit_video_title(short) == short

    long_title = "ป้ายเขียวกำกับดูแลแต่มีร้องเรียนถอนเงิน " * 3
    fitted = fit_video_title(long_title)
    assert len(fitted.encode("utf-8")) <= VIDEO_TITLE_MAX_BYTES
    assert long_title.startswith(fitted + " ")

    # No space to cut at: no vowel or tone mark is split from its consonant, whatever the limit.
    word = "ที่น้ำกี่" * 20
    for limit in range(30, 90):
        out = fit_video_title(word, limit)
        assert 0 < len(out.encode("utf-8")) <= limit
        assert word.startswith(out)
        assert unicodedata.category(word[len(out)]) != "Mn"
