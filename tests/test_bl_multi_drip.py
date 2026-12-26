"""Offline unit tests for `tools/bl_multi_drip.py` and `config/fb_pages.yaml`."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import subprocess

import pytest

from tools import bl_multi_drip as drip
from tools import fb_page_post as fpp

ROOT = Path(__file__).resolve().parent.parent


def _sample_episode(
    ep_id: str,
    *,
    title: str = "แฉกลโกงโบรกเถื่อน EP.01 ถอนเงินไม่ได้",
    description: str = "จุดสังเกตก่อนโอนเงิน ส่วนลิงก์ เดี๋ยวแอดมินส่งให้\nภาพและเสียงสร้างด้วย AI",
    tags: list[str] | None = None,
    thumbnail_path: str = "/tmp/cover.png",
    platforms: list[str] | None = None,
) -> dict:
    return {
        "episode_id": ep_id,
        "video_path": f"/tmp/{ep_id}.mp4",
        "title": title,
        "description": description,
        "tags": tags if tags is not None else ["#BLACKLIQUIDITY", "#เตือนภัยลงทุน", "#เทรดทอง", "#XAUUSD"],
        "thumbnail_path": thumbnail_path,
        "platforms": platforms if platforms is not None else ["youtube", "facebook"],
    }


def test_fb_pages_yaml_includes_blackliquidity_and_preserves_fb_page_post_registry():
    cfg_path = ROOT / "config" / "fb_pages.yaml"
    reg = fpp.load_page_registry(str(cfg_path))
    assert "ilag" in reg and "mimi" in reg and "blackliquidity" in reg
    assert reg["blackliquidity"]["name"] == "BLACK LIQUIDITY"

    bl_cfg = drip.load_fb_page_config("blackliquidity", cfg_path)
    assert bl_cfg["name"] == "BLACK LIQUIDITY"
    assert bl_cfg["website"] == "https://mooniex.com/c/@blackliquidity"
    assert bl_cfg["hide_creator_attribution"] is True

    # Pure-stdlib YAML parser parses fb_pages.yaml identically without PyYAML
    stdlib_parsed = drip.parse_simple_yaml(cfg_path.read_text(encoding="utf-8"))
    assert stdlib_parsed["pages"]["blackliquidity"]["website"] == "https://mooniex.com/c/@blackliquidity"
    assert stdlib_parsed["pages"]["blackliquidity"]["hide_creator_attribution"] is True


def test_stdlib_yaml_manifest_loading(tmp_path: Path):
    yml = tmp_path / "manifest.yaml"
    yml.write_text(
        'episodes:\n'
        '  - episode_id: "BL_EP10"\n'
        '    video_path: "/tmp/ep10.mp4"\n'
        '    title: "ทำไมกราฟค้างตอนข่าวออก"\n'
        '    description: "ความจริงเรื่องสภาพคล่อง ภาพและเสียงสร้างด้วย AI"\n'
        '    tags: ["#BLACKLIQUIDITY", "#XAUUSD", "#เทรดทอง"]\n'
        '    thumbnail_path: "/tmp/ep10.png"\n'
        '    platforms: ["youtube", "facebook"]\n',
        encoding="utf-8",
    )
    parsed_direct = drip.parse_simple_yaml(yml.read_text(encoding="utf-8"))
    assert parsed_direct["episodes"][0]["episode_id"] == "BL_EP10"

    items = drip.load_manifest(yml)
    assert len(items) == 1
    assert items[0].episode_id == "BL_EP10"
    assert items[0].platforms == ("youtube", "facebook")


@pytest.mark.parametrize(
    "bad_override, expected_match",
    [
        ({"title": "แฉโบรก — ถอนไม่ได้"}, "HumanVoice|check-post-text"),
        ({"description": "ขั้นตอนที่ 1 → โอนเงิน"}, "HumanVoice|check-post-text"),
        ({"description": "กดลิงก์ https://mooniex.com/c/@blackliquidity"}, "Rule 7"),
        ({"description": "สมัครที่ clicks.pipaffiliates.com/c?c=1371560"}, "Rule 7"),
        ({"description": "ย้ายพาร์ทเนอร์ one.exnessonelink.com/a/111155019"}, "Rule 7"),
        ({"description": "กรอกรหัส 898DY ตอนสมัคร"}, "Rule 7"),
        ({"tags": ["#BLACKLIQUIDITY", "#898DY"]}, "Rule 7"),
        ({"tags": ["#BLACKLIQUIDITY", "#QPHQ7"]}, "Rule 7"),
        (
            {"tags": ["#BLACKLIQUIDITY", "#t2", "#t3", "#t4", "#t5", "#t6", "#t7", "#t8", "#t9"]},
            "max 8",
        ),
    ],
)
def test_preflight_rejects_banned_social_chars_links_codes_and_6_tags(bad_override: dict, expected_match: str):
    raw = _sample_episode("BL_BAD")
    raw.update(bad_override)
    with pytest.raises(drip.ManifestValidationError, match=expected_match):
        drip.validate_manifest_item(raw)


def test_dry_run_default_and_3_slot_bangkok_schedule_with_quota_tracking(tmp_path: Path):
    manifest_file = tmp_path / "manifest.json"
    episodes = [_sample_episode(f"BL_EP0{i}") for i in range(1, 5)]
    manifest_file.write_text(json.dumps({"episodes": episodes}, ensure_ascii=False), encoding="utf-8")
    state_dir = tmp_path / "state"

    # 1. Dry-run at 09:35 Asia/Bangkok: schedules 3 clips today (09:30, 14:30, 19:30) + 1 tomorrow (09:30)
    #    Only EP01 (09:30 <= 09:35) is due right now; mutates zero SQLite delivery rows.
    dry_summary = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        slots_csv="09:30,14:30,19:30",
        max_per_day=3,
        yt_quota_cap=8250,
        live=False,
        now_dt=drip.parse_now("2026-12-18T09:35:00+07:00"),
    )
    assert dry_summary["ok"] is True
    assert dry_summary["mode"] == "dry_run"
    assert [r["scheduled_at"] for r in dry_summary["schedule"]] == [
        "2026-12-18T09:30:00+07:00",
        "2026-12-18T14:30:00+07:00",
        "2026-12-18T19:30:00+07:00",
        "2026-12-19T09:30:00+07:00",
    ]
    assert [d["event"] for d in dry_summary["dispatches"]] == ["dry_run_youtube", "dry_run_facebook"]
    assert dry_summary["yt_quota"]["used_units_ledger"] == 0
    assert dry_summary["yt_quota"]["estimated_dry_run_units"] == 1650

    # 2. Live run across all 3 slots on 2026-12-18 -> 3 * 1,650 = 4,950 YouTube units
    executed_cmds: list[list[str]] = []

    def fake_ok_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        executed_cmds.append(cmd)
        joined = " ".join(cmd)
        if "yt_jadetally.py" in joined:
            assert "--channel" in cmd and "blackliquidity" in cmd
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"ok": True, "video_id": f"yt_{len(executed_cmds)}", "shorts_url": "https://www.youtube.com/shorts/yt_1"}),
                stderr="",
            )
        if "fb_reel_post.py" in joined:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="PUBLISHED\nVERIFIED https://www.facebook.com/999888777/videos/111222/\n",
                stderr="",
            )
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    for slot_now, expected_units in (
        ("2026-12-18T09:35:00+07:00", 1650),
        ("2026-12-18T14:35:00+07:00", 3300),
        ("2026-12-18T19:35:00+07:00", 4950),
    ):
        res = drip.plan_and_run_drip(
            manifest_path=manifest_file,
            state_dir=state_dir,
            slots_csv="09:30,14:30,19:30",
            max_per_day=3,
            yt_quota_cap=8250,
            live=True,
            use_infisical=False,
            fb_page_id_override="999888777",
            fb_asset_id_override="555444333",
            now_dt=drip.parse_now(slot_now),
            runner=fake_ok_runner,
        )
        assert res["ok"] is True
        assert res["yt_quota"]["used_units_ledger"] == expected_units

    # EP04 is scheduled for tomorrow 2026-12-19 09:30, so re-running at 2026-12-18 20:00 does zero live calls!
    count_before = len(executed_cmds)
    res_evening = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        slots_csv="09:30,14:30,19:30",
        max_per_day=3,
        yt_quota_cap=8250,
        live=True,
        use_infisical=False,
        fb_page_id_override="999888777",
        fb_asset_id_override="555444333",
        now_dt=drip.parse_now("2026-12-18T20:00:00+07:00"),
        runner=fake_ok_runner,
    )
    assert res_evening["ok"] is True
    assert len(executed_cmds) == count_before  # 100% idempotent!


def test_crash_safe_idempotent_retry_and_published_unverified_guard(tmp_path: Path):
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        json.dumps({"episodes": [_sample_episode("BL_RETRY_01")]}, ensure_ascii=False),
        encoding="utf-8",
    )
    state_dir = tmp_path / "state"
    yt_calls = {"n": 0}
    fb_calls = {"n": 0}

    # Attempt 1: YouTube succeeds (published), Facebook fails (rc=12 Chrome down)
    def attempt1_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        joined = " ".join(cmd)
        if "yt_jadetally.py" in joined:
            yt_calls["n"] += 1
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"ok": True, "video_id": "yt_r1", "shorts_url": "https://www.youtube.com/shorts/yt_r1"}), stderr=""
            )
        fb_calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 12, stdout="", stderr="REFUSED: could not connect to Chrome")

    r1 = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        live=True,
        use_infisical=False,
        fb_page_id_override="999888777",
        fb_asset_id_override="555444333",
        now_dt=drip.parse_now("2026-12-18T12:05:00+07:00"),
        runner=attempt1_runner,
    )
    assert r1["exit_code"] == 1
    assert yt_calls["n"] == 1 and fb_calls["n"] == 1
    assert r1["yt_quota"]["used_units_ledger"] == 1650

    # Attempt 2: Retry -> YouTube MUST be skipped (0 new YT calls, quota stays 1650);
    # Facebook returns exit 6 (PUBLISHED-UNVERIFIED) -> recorded as published_unverified
    def attempt2_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        joined = " ".join(cmd)
        if "yt_jadetally.py" in joined:
            raise AssertionError("YouTube must NEVER be double-posted once status == published")
        fb_calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 6, stdout="PUBLISHED-UNVERIFIED\n", stderr="")

    r2 = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        live=True,
        use_infisical=False,
        fb_page_id_override="999888777",
        fb_asset_id_override="555444333",
        now_dt=drip.parse_now("2026-12-18T12:20:00+07:00"),
        runner=attempt2_runner,
    )
    assert r2["ok"] is True
    assert yt_calls["n"] == 1 and fb_calls["n"] == 2
    assert r2["yt_quota"]["used_units_ledger"] == 1650

    # Attempt 3: Both YouTube (published) and Facebook (published_unverified) are skipped!
    def attempt3_boom(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"Neither platform may re-post: {cmd}")

    r3 = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        live=True,
        use_infisical=False,
        fb_page_id_override="999888777",
        fb_asset_id_override="555444333",
        now_dt=drip.parse_now("2026-12-18T12:35:00+07:00"),
        runner=attempt3_boom,
    )
    assert r3["ok"] is True
    assert [d["event"] for d in r3["dispatches"]] == ["skipped_already_published", "skipped_already_published"]


def test_yt_quota_cap_refuses_exceeding_8250(tmp_path: Path):
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        json.dumps({"episodes": [_sample_episode("BL_QUOTA_01", platforms=["youtube"])]}, ensure_ascii=False),
        encoding="utf-8",
    )
    state_dir = tmp_path / "state"
    ledger = drip.DripStateLedger(state_dir)
    # Schedule BL_QUOTA_01 for today 09:30, then simulate 7,000 units already consumed today (7000 + 1650 = 8650 > 8250)
    ep = drip.load_manifest(manifest_file)[0]
    ledger.save_episode_schedule(
        ep,
        scheduled_date="2026-12-18",
        slot_time="09:30",
        scheduled_at="2026-12-18T09:30:00+07:00",
        now_iso="2026-12-18T09:00:00+07:00",
    )
    ledger.record_yt_quota("2026-12-18", "PRIOR_UPLOADS", 7000, "2026-12-18T09:00:00+07:00")

    def must_not_call_yt(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        raise AssertionError("yt_jadetally.py must not be invoked when --yt-quota-cap would be exceeded")

    res = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        yt_quota_cap=8250,
        live=True,
        use_infisical=False,
        now_dt=drip.parse_now("2026-12-18T09:35:00+07:00"),
        runner=must_not_call_yt,
    )
    assert res["exit_code"] == 3
    assert res["dispatches"][0]["event"] == "youtube_quota_cap_refused"
    assert res["yt_quota"]["used_units_ledger"] == 7000


def test_launchkit_queue_schema_and_drive_md5_staging(tmp_path: Path):
    import hashlib

    raw_mp4_bytes = b"FAKE_MP4_STREAM_EP75_V4" * 64
    good_md5 = hashlib.md5(raw_mp4_bytes).hexdigest()

    manifest_data = {
        "schema_version": "1.0",
        "order_ref": "Q-20261217-1831-3de6",
        "target_channels": [
            "YouTube Shorts (@black-liquidity)",
            "Facebook Reels (BLACK LIQUIDITY)",
        ],
        "queue": [
            {
                "queue_order": 1,
                "folder_name": "BLACK LIQUIDITY [75] | BL ผ่าแก๊งโบรกเถื่อน",
                "final_mp4_name": "EP75-Review-V4.mp4",
                "final_mp4_id": "1NBRGJGvjt3_-UyKjJYAfEhsF6JNynZrM",
                "final_mp4_bytes": len(raw_mp4_bytes),
                "final_mp4_md5": good_md5,
                "title": "กราฟบวกในแอปทุกวันแต่ถอนไม่ได้! ผ่าแก๊งโบรกเถื่อน 17,000 ล้าน",
                "description": (
                    "ตัวเลขกำไรวิ่งบวกในแอปทุกวัน แต่พอกดถอนเงินจริงกลับถอนไม่ได้\n\n"
                    "เนื้อหาเพื่อการศึกษา ไม่ใช่คำแนะนำหรือการชักชวนลงทุน การเทรดมีความเสี่ยงสูง\n\n"
                    "#BLACKLIQUIDITY #เตือนภัยลงทุน #โบรกเถื่อน #แชร์ลูกโซ่ #ความรู้การเงิน"
                ),
                "hashtags": [
                    "#BLACKLIQUIDITY",
                    "#เตือนภัยลงทุน",
                    "#โบรกเถื่อน",
                    "#แชร์ลูกโซ่",
                    "#ความรู้การเงิน",
                ],
                "thumbnail_path": str(tmp_path / "ep75_cover.png"),
            }
        ],
    }
    (tmp_path / "ep75_cover.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    m_path = tmp_path / "drip_manifest.json"
    m_path.write_text(json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8")

    # 1. Dry-run resolves Q01_<final_mp4_id>, platforms=('youtube','facebook'), and drive_source without downloading
    dry = drip.plan_and_run_drip(
        manifest_path=m_path,
        state_dir=tmp_path / "state_dry",
        live=False,
        now_dt=drip.parse_now("2026-12-18T12:05:00+07:00"),
    )
    assert dry["ok"] is True
    assert dry["manifest_items"] == 1
    assert dry["schedule"][0]["episode_id"] == "Q01_1NBRGJGvjt3_-UyKjJYAfEhsF6JNynZrM"
    assert dry["dispatches"][0]["drive_source"]["md5"] == good_md5

    # 2. Live run with corrupted Drive download (MD5 mismatch) refuses upload per CXO_Rules_GDrive_Filing Rule 12
    def bad_drive_downloader(file_id: str, dest: Path) -> int:
        bad_bytes = b"CORRUPTED" + raw_mp4_bytes[9:]
        dest.write_bytes(bad_bytes)
        return len(bad_bytes)

    bad_live = drip.plan_and_run_drip(
        manifest_path=m_path,
        state_dir=tmp_path / "state_bad_md5",
        live=True,
        use_infisical=False,
        fb_page_id_override="999888777",
        fb_asset_id_override="555444333",
        now_dt=drip.parse_now("2026-12-18T12:05:00+07:00"),
        drive_downloader=bad_drive_downloader,
        runner=lambda cmd: (_ for _ in ()).throw(AssertionError("Must not upload when Drive MD5 fails")),
    )
    assert bad_live["exit_code"] == 1
    assert bad_live["dispatches"][0]["event"] == "failed_drive_staging"
    assert "MD5 mismatch" in bad_live["dispatches"][0]["error"]

    # 3. Live run with valid MD5 stages into media_cache and uploads cleanly to both platforms
    def good_drive_downloader(file_id: str, dest: Path) -> int:
        assert file_id == "1NBRGJGvjt3_-UyKjJYAfEhsF6JNynZrM"
        dest.write_bytes(raw_mp4_bytes)
        return len(raw_mp4_bytes)

    def ok_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        joined = " ".join(cmd)
        if "yt_jadetally.py" in joined:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"ok": True, "video_id": "yt_ep75", "shorts_url": "https://www.youtube.com/shorts/yt_ep75"}), stderr=""
            )
        return subprocess.CompletedProcess(
            cmd, 0, stdout="VERIFIED https://www.facebook.com/999888777/videos/7575/\n", stderr=""
        )

    good_live = drip.plan_and_run_drip(
        manifest_path=m_path,
        state_dir=tmp_path / "state_good_md5",
        live=True,
        use_infisical=False,
        fb_page_id_override="999888777",
        fb_asset_id_override="555444333",
        now_dt=drip.parse_now("2026-12-18T12:05:00+07:00"),
        drive_downloader=good_drive_downloader,
        runner=ok_runner,
    )
    assert good_live["ok"] is True
    assert [d["event"] for d in good_live["dispatches"]] == ["published_youtube", "published_facebook"]


@pytest.mark.parametrize(
    "bad_title",
    [
        "XM vs Exness คืนรีเบตต่างกัน! (V7 Real XM App/MT5 + Minimal Blur)",
        "โค้ชเถื่อนโชว์กำไรปลอม! 3 สัญญาณเช็กก่อนจ่ายเงินให้ใคร (V2 ภาพข่าวจริง DSI)",
        "ข่าวด่วน EXNESS ส่งอีเมลเส้นตาย! สั่งเก็บกระเป๋าถาวร 18 ม.ค. 2570 (V2 กราฟแล",
        "แฉโบรกเถื่อน [v3.1] ถอนเงินไม่ได้",
        "แฉโบรกเถื่อน DRAFT ก่อนลงจริง",
    ],
)
def test_rejects_leaked_draft_tags_in_title(bad_title: str):
    ep = _sample_episode("BL_DRAFT_LEAK", title=bad_title)
    with pytest.raises(drip.ManifestValidationError, match="Leaked internal draft tag"):
        drip.validate_manifest_item(ep)


def test_allows_normal_v_words_and_skips_paused_manifest_items(tmp_path: Path):
    ok_ep = _sample_episode("BL_OK_VIP", title="ห้อง VIP ปลอมหลอกโอนเงินและปั่น Volume เทียม")
    parsed = drip.validate_manifest_item(ok_ep)
    assert parsed.episode_id == "BL_OK_VIP"

    paused_ep = dict(_sample_episode("BL_LOW_EV", title="กลไกสมอง Amygdala (V2 draft)"), paused=True)
    m_path = tmp_path / "paused_manifest.json"
    m_path.write_text(json.dumps({"episodes": [paused_ep, ok_ep]}, ensure_ascii=False), encoding="utf-8")
    loaded = drip.load_manifest(m_path)
    assert [x.episode_id for x in loaded] == ["BL_OK_VIP"]

