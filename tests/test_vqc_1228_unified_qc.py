"""Regression & isolation tests for VQC-1228 unified config-driven QC and Codex Mac routing."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

from tools import node_dispatch
from tools import send_to_agy
from tools import video_qc as vqc


def _copy_config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).resolve().parents[1] / "config" / "video_qc"
    dst = tmp_path / "video_qc_cfg"
    shutil.copytree(src, dst)
    return dst


def test_third_mock_channel_zero_core_touch_and_cross_channel_isolation(tmp_path):
    cfg_dir = _copy_config_dir(tmp_path)
    # Add a 3rd mock channel YAML without modifying tools/video_qc.py at all.
    (cfg_dir / "channels" / "mock_third_channel.yaml").write_text(
        yaml.safe_dump({
            "channel": "mock_third_channel",
            "display_name": "Mock Third Channel",
            "palette": {"primary": "#112233"},
            "fonts": {"allowed_families": ["Inter"], "forbid_fallback": ["Arial"]},
            "audio": {"lufs_range": [-18.0, -12.0], "target_lufs": -14.0, "max_true_peak_dbtp": -1.0},
            "credit_pill_allowed_types": ["news_clip", "real_photo"],
            "forbidden_cross_channel_tokens": ["black_liquidity", "mypasakon", "rich_beanie"],
        }, allow_unicode=True),
        encoding="utf-8",
    )

    # Run all 3 channels back-to-back in one process; assert zero bleed or shared state.
    r_bl = vqc.evaluate_qc(
        channel="black_liquidity",
        fmt="short_9x16",
        platform="tiktok",
        spec={"title": "BL EP87 clean", "assets": [{"id": "s1", "sha256": "a" * 64}]},
        config_dir=cfg_dir,
        run_media_probes=False,
    )
    r_mpk = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        spec={"title": "MPK clean", "assets": [{"id": "s1", "sha256": "b" * 64}]},
        config_dir=cfg_dir,
        run_media_probes=False,
    )
    r_mock_short = vqc.evaluate_qc(
        channel="mock_third_channel",
        fmt="short_9x16",
        platform="youtube_shorts",
        spec={"title": "Mock Short", "assets": [{"id": "s1", "sha256": "c" * 64}]},
        config_dir=cfg_dir,
        run_media_probes=False,
    )
    r_mock_long = vqc.evaluate_qc(
        channel="mock_third_channel",
        fmt="long_16x9",
        platform="youtube_long",
        spec={
            "title": "Mock Long Master",
            "master_duration_s": 120.0,
            "chapters": [{"start_s": 0, "title": "Intro"}, {"start_s": 60, "title": "Main"}],
            "chunks": [
                {"id": "c1", "start_s": 0.0, "end_s": 60.0, "review_status": "PASS"},
                {"id": "c2", "start_s": 60.0, "end_s": 120.0, "review_status": "PASS"},
            ],
            "assets": [{"id": "s1", "sha256": "d" * 64}],
        },
        config_dir=cfg_dir,
        run_media_probes=False,
    )
    assert r_bl["overall_status"] == "PASS" and r_bl["queue_lane"] == "short_fast"
    assert r_mpk["overall_status"] == "PASS" and r_mpk["queue_lane"] == "short_fast"
    assert r_mock_short["overall_status"] == "PASS" and r_mock_short["queue_lane"] == "short_fast"
    assert r_mock_long["overall_status"] == "PASS" and r_mock_long["queue_lane"] == "long_master"

    # Cross-channel bleed: MPK RICH beanie in BL -> BLOCK
    r_bleed_bl = vqc.evaluate_qc(
        channel="black_liquidity",
        fmt="short_9x16",
        platform="tiktok",
        spec={"title": "BL EP85", "presenter_preset": "golf_rich_beanie_v1"},
        config_dir=cfg_dir,
        run_media_probes=False,
    )
    assert r_bleed_bl["overall_status"] == "BLOCK"
    assert any(f["rule_id"].startswith("CROSS_CHANNEL_BLEED") and f["result"] == "BLOCK" for f in r_bleed_bl["findings"])

    # Cross-channel bleed: BL logo in MPK -> BLOCK
    r_bleed_mpk = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        spec={"title": "MPK RISK1PCT", "assets": [{"id": "logo", "path": "bl_logo_transparent.png"}]},
        config_dir=cfg_dir,
        run_media_probes=False,
    )
    assert r_bleed_mpk["overall_status"] == "BLOCK"


def test_aspect_stretch_and_risk1pct_subtitle_gap_and_audio_tail():
    # Non-uniform scaleX/scaleY (RISK1PCT 00:12.300 squashed face) -> BLOCK
    r_stretch = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        spec={
            "layers": [{
                "layer_id": "presenter_split_lower",
                "time_range": [12.0, 14.0],
                "scale_x": 1.0,
                "scale_y": 0.56,
            }],
        },
        run_media_probes=False,
    )
    assert r_stretch["overall_status"] == "BLOCK"
    assert any(f["rule_id"].startswith("ASPECT_NON_UNIFORM_STRETCH") and f["result"] == "BLOCK" for f in r_stretch["findings"])

    # Stretched 9:16 -> 16:9 full-frame without crop -> BLOCK
    r_169_stretch = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="long_16x9",
        platform="youtube_long",
        spec={
            "layers": [{
                "layer_id": "main_canvas",
                "source_w": 1080, "source_h": 1920,
                "dest_w": 1920, "dest_h": 1080,
                "cropped_to_fit": False,
            }],
            "master_duration_s": 60.0,
            "chapters": [{"start_s": 0, "title": "A"}, {"start_s": 30, "title": "B"}],
            "chunks": [{"id": "c1", "start_s": 0, "end_s": 60, "review_status": "PASS"}],
        },
        run_media_probes=False,
    )
    assert r_169_stretch["overall_status"] == "BLOCK"
    assert any("source_vs_dest_aspect" in f["method"] and f["result"] == "BLOCK" for f in r_169_stretch["findings"])

    # RISK1PCT 55s subtitle blackout (00:08..01:03) -> BLOCK
    r_sub = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        spec={
            "spoken_duration_s": 63.07,
            "cues": [{"start_s": 0.0, "end_s": 8.0, "text": "intro"}],
            "audio_tail": {"tail_last_50ms_db": -16.5, "tail_clipped_samples": 0},
        },
        run_media_probes=False,
    )
    assert r_sub["overall_status"] == "BLOCK"
    assert any(f["rule_id"].startswith("SUBTITLE_GAP_BLACKOUT") and f["result"] == "BLOCK" for f in r_sub["findings"])
    assert any(f["rule_id"].startswith("AUDIO_TAIL_CLIP") and f["result"] == "BLOCK" for f in r_sub["findings"])


def test_long_form_16x9_checks_and_separate_queue():
    q = vqc.UnifiedQCQueue()
    prof_short = vqc.load_qc_profile("mypasakon", "short_9x16", "tiktok")
    prof_long = vqc.load_qc_profile("mypasakon", "long_16x9", "youtube_long")
    assert q.enqueue({"id": "long-1"}, prof_long["format"]) == "long_master"
    assert q.enqueue({"id": "short-1"}, prof_short["format"]) == "short_fast"
    assert q.enqueue({"id": "short-2"}, prof_short["format"]) == "short_fast"
    # Long queue never blocks short_fast dequeue order
    assert q.pop_next("short_fast")["id"] == "short-1"
    assert q.pop_next("short_fast")["id"] == "short-2"
    assert q.pop_next("short_fast") is None
    assert q.size("long_master") == 1

    # Non-monotonic chapters + audio gap between chunks + unreviewed chunk -> BLOCK
    bad = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="long_16x9",
        platform="youtube_long",
        spec={
            "chapters": [{"start_s": 30, "title": "Late"}, {"start_s": 10, "title": "Backwards"}],
            "chunks": [
                {"id": "c1", "start_s": 0.0, "end_s": 50.0, "review_status": "PASS"},
                {"id": "c2", "start_s": 52.0, "end_s": 100.0, "review_status": "PENDING"},
            ],
            "master_duration_s": 100.0,
        },
        run_media_probes=False,
    )
    assert bad["overall_status"] == "BLOCK"
    rids = {f["rule_id"].split("@")[0] for f in bad["findings"] if f["result"] == "BLOCK"}
    assert {"LONG_CHAPTERS_MONOTONIC", "LONG_CONTINUOUS_AUDIO", "LONG_CHUNK_MASTER_SYNC"}.issubset(rids)


def test_hud_left_336px_collision_circle_42px_shift_privacy_and_fail_closed():
    # hud_left recorded w=210 (x=108 -> 318), but Sacramento-Regular.ttf @36px ink_w=336 (108 -> 444)
    # An element at x=360 does NOT overlap 210px, MUST collide with actual 336px ink box!
    r_col = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        spec={
            "drawn_boxes": [
                {"id": "hud_left", "x": 108, "y": 248, "w": 210, "h": 71},
                {"id": "badge_right", "x": 360, "y": 255, "w": 120, "h": 50},
            ],
        },
        run_media_probes=False,
    )
    assert r_col["overall_status"] == "BLOCK"
    assert any(f["rule_id"].startswith("INK_BOX_COLLISION") and f["result"] == "BLOCK" for f in r_col["findings"])

    # V4/V5 dynamic cy shift (42px @ 6s = frame 180): 300 frames, only 4 genuinely flagged, no 120-frame false burst
    v5_rows = [
        {"frame": i, "area_pct": 6.55, "bottom_clear_pct": 10.5 if 180 <= i <= 183 else 13.0, "cy_offset_pct": 6.0}
        for i in range(300)
    ]
    r_v5 = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        spec={"face_circle_module": "pip_circle", "face_circle_frames": v5_rows},
        run_media_probes=False,
    )
    circ_findings = [f for f in r_v5["findings"] if f["rule_id"].startswith("FACE_CIRCLE_PIP")]
    assert len(circ_findings) == 1
    assert circ_findings[0]["frame_range"] == [180, 183]

    # Single-frame privacy leak inside 30fps span -> BLOCK
    risk = [{"frame": i, "leaked": (i == 47), "reason": "@Marcus_rj_cu handle"} for i in range(90)]
    r_priv = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        spec={"privacy_risk_frames": risk},
        run_media_probes=False,
    )
    assert r_priv["overall_status"] == "BLOCK"
    priv_f = [f for f in r_priv["findings"] if f["rule_id"].startswith("PRIVACY_30FPS_RISK")][0]
    assert priv_f["frame_range"] == [47, 47]

    # Fail-closed detector crash -> UNKNOWN (NEVER PASS)
    def _boom():
        raise RuntimeError("opencv segfault simulated")

    r_fault = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="short_9x16",
        platform="tiktok",
        extra_detectors=[("SIM_CRASH", "core", "cto", _boom)],
        run_media_probes=False,
    )
    assert r_fault["overall_status"] == "UNKNOWN"
    assert r_fault["gate_blocked"] is True


def test_intentional_freeze_exemption_and_rule_version_rollback():
    spec = {
        "spoken_duration_s": 60.0,
        "cues": [{"start_s": 0.0, "end_s": 8.0}],  # 52s gap
        "presenter_preset": "rich_beanie",  # bleed in BL
        "detected_freezes": [
            {"start_s": 10.0, "end_s": 12.5, "duration_s": 2.5},  # exempted
            {"start_s": 32.0, "end_s": 40.0, "duration_s": 8.0},  # unintended
        ],
        "intentional_freezes": [{"start_s": 10.0, "end_s": 12.5, "reason": "emphasis hold"}],
    }
    # v1.1.0 blocks subtitle gap + cross-channel bleed + unintended freeze
    r_110 = vqc.evaluate_qc(
        channel="black_liquidity", fmt="short_9x16", platform="tiktok",
        spec=spec, rules_version="1.1.0", run_media_probes=False,
    )
    assert any(f["rule_id"] == "CROSS_CHANNEL_BLEED@1.1.0" and f["result"] == "BLOCK" for f in r_110["findings"])
    assert any(f["rule_id"] == "SUBTITLE_GAP_BLACKOUT@1.1.0" and f["result"] == "BLOCK" for f in r_110["findings"])
    assert any(f["rule_id"] == "FREEZE_FULLCLIP@1.1.0" and f["result"] == "N/A" for f in r_110["findings"])
    assert any(f["rule_id"] == "FREEZE_FULLCLIP@1.1.0" and f["result"] == "BLOCK" and f["time_range"] == [32.0, 40.0] for f in r_110["findings"])

    # Rollback to v1.0.0 reproduces baseline without v1.1.0 bleed/subtitle-gap rules
    r_100 = vqc.evaluate_qc(
        channel="black_liquidity", fmt="short_9x16", platform="tiktok",
        spec=spec, rules_version="1.0.0", run_media_probes=False,
    )
    assert not any(f["rule_id"].startswith("CROSS_CHANNEL_BLEED") for f in r_100["findings"])
    assert not any(f["rule_id"].startswith("SUBTITLE_GAP_BLACKOUT") for f in r_100["findings"])

    # VIDEO_QC_ENFORCE=0 switches to report_only while keeping honest overall_status
    r_ro = vqc.evaluate_qc(
        channel="black_liquidity", fmt="short_9x16", platform="tiktok",
        spec=spec, rules_version="1.1.0", run_media_probes=False, env={"VIDEO_QC_ENFORCE": "0"},
    )
    assert r_ro["mode"] == "report_only"
    assert r_ro["overall_status"] == "BLOCK"
    assert r_ro["gate_blocked"] is False


def test_codex_mac_box_routing_never_overwrites_with_active_lock(tmp_path, monkeypatch):
    codex_sid = "codex-01a2bcef-ad20-7300-a991-d53a5f628e51"
    codex_box = f"project_head-{codex_sid}"
    inbox_root = tmp_path / "inbox"
    locks_dir = tmp_path / "locks"
    locks_dir.mkdir(parents=True)
    # Plant a stale/active lock pointing at 42d94121 to simulate the exact bug!
    (locks_dir / "project_head-active").write_text("42d94121", encoding="utf-8")

    monkeypatch.setattr(send_to_agy, "route_for", lambda *a, **kw: "local")
    monkeypatch.setattr(send_to_agy, "_claude_box_live_locally", lambda role, sid, locks_dir=None: sid == "42d94121")
    monkeypatch.setattr(send_to_agy.mail_wake, "wake", lambda *a, **kw: {"woke": False, "reason": "test"})

    res = send_to_agy.reply_to_claude(
        codex_box,
        "VQC-1228 audit ready",
        from_box="cto-c93d9ff5",
        inbox_root=inbox_root,
        locks_dir=locks_dir,
        cto_log_path=tmp_path / "cto.log",
        env={"ORG_HOST": "mac"},
    )
    assert res["ok"] is True
    assert res["to_box"] == codex_box
    assert codex_box in res["letter_path"]
    assert "42d94121" not in res["letter_path"]
    assert Path(res["letter_path"]).is_file()

    # Also test node_dispatch._write_letter accepts <role> + codex-<uuid> without task-id error
    written: list[tuple] = []

    def _fake_send(role, sid, body, from_role, from_sid, kind="message"):
        p = inbox_root / f"{role}-{sid}" / "msg.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        written.append((role, sid, kind))
        return p

    monkeypatch.setattr(node_dispatch.mailbox, "send", _fake_send)
    out = node_dispatch._write_letter({
        "to_role": "project_head",
        "to_session": codex_sid,
        "from_role": "cto",
        "from_session": "c93d9ff5",
        "body": "hello codex",
    })
    assert out == {"to": codex_box, "woke": False}
    assert written == [("project_head", codex_sid, "message")]


def test_layout_lab_fixture_guard_contain_cover_and_audit_codes():
    # sandbox_three fixture MUST be refused unless trial=True
    with pytest.raises(ValueError, match="fixture cannot ship"):
        vqc.resolve_layout_job("sandbox_three", "demo", "short_9x16", "youtube_shorts", "01", "1", trial=False)
    job = vqc.resolve_layout_job("sandbox_three", "demo", "long_16x9", "youtube_long", "01", "1", trial=True)
    assert job["lane"] == "long_master"
    assert job["job"][:6] == ["sandbox_three", "demo", "long_16x9", "youtube_long", "01", "1"]

    # Unsupported series / platform combinations refused
    with pytest.raises(ValueError, match="unsupported series"):
        vqc.resolve_layout_job("black_liquidity", "story", "short_9x16", "tiktok", "01", "1")
    with pytest.raises(ValueError, match="does not support format"):
        vqc.resolve_layout_job("mypasakon", "story", "long_16x9", "tiktok", "01", "1")

    # contain (evidence) vs cover (presenter) + rel_tol=0.005 STRETCH / CHAPTERS / TIMELINE / COVERAGE
    ev_rect = vqc.place_layer((1080, 1920), job["layout"]["regions"]["host"], fit="contain")
    assert vqc.audit_layout_geometry(job, (1080, 1920), ev_rect, [0, 500], 1000, [(0, 500), (500, 1000)]) == []
    # Raw stretched region fails STRETCH at rel_tol=0.005
    assert "STRETCH" in vqc.audit_layout_geometry(job, (1080, 1920), job["layout"]["regions"]["host"], [0], 1000, [(0, 1000)])
    # Presenter cover clipping head/chin flagged
    cov_rect = vqc.place_layer((1080, 1920), [0, 960, 1080, 960], fit="cover")
    assert "HEAD_CLIPPED" in vqc.audit_layout_geometry(job, (1080, 1920), cov_rect, [0, 500], 1000, [(0, 1000)], fit="cover", head_top_pct=-2.0)
    assert "CHIN_CLIPPED" in vqc.audit_layout_geometry(job, (1080, 1920), cov_rect, [0, 500], 1000, [(0, 1000)], fit="cover", chin_bottom_pct=-1.5)
    # CHAPTERS / TIMELINE / COVERAGE
    assert "CHAPTERS" in vqc.audit_layout_geometry(job, (1080, 1920), ev_rect, [0, 100, 90], 1000, [(0, 1000)])
    assert "TIMELINE" in vqc.audit_layout_geometry(job, (1080, 1920), ev_rect, [0], 1000, [(0, 450), (500, 1000)])
    assert "COVERAGE" in vqc.audit_layout_geometry(job, (1080, 1920), ev_rect, [0], 1000, [(0, 900)])
    # Deep-copy isolation check
    job["layout"]["regions"]["host"][0] = 99
    fresh = vqc.resolve_layout_job("sandbox_three", "demo", "long_16x9", "youtube_long", "01", "1", trial=True)
    assert fresh["layout"]["regions"]["host"][0] == 1200

    # Real MPK RISK1PCT 00:12.300 squashed split-screen presenter geometry (non-uniform stretch)
    risk_host_box = [0, 960, 1080, 960]  # 1080x1920 squashed into 1080x960 lower half
    assert "STRETCH" in vqc.audit_layout_geometry(
        vqc.resolve_layout_job("mypasakon", "story", "short_9x16", "tiktok", "RISK1PCT", "1"),
        (1080, 1920),
        risk_host_box,
        [],
        63067,
        [(0, 63067)],
    )


def test_human_voice_120_hollow_timeline_glyphs_pronouns_links_and_rollback(tmp_path):
    # 1. Hollow timeline.json (shots only, zero on-screen strings) -> BLOCK
    hollow = tmp_path / "hollow_timeline.json"
    hollow.write_text(json.dumps({"shots": [{"id": "S01", "clip": "s01.mp4", "start": 0, "end": 3}]}), encoding="utf-8")
    r_hollow = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline_path=hollow, run_media_probes=False,
    )
    assert r_hollow["rules_version"] == "1.3.1"
    assert r_hollow["overall_status"] == "BLOCK"
    assert any(f["rule_id"].startswith("HUMAN_VOICE_TEXT_GATE@") and "hollow timeline" in f["actual"] for f in r_hollow["findings"])

    # 2. Real V3 FixProof strings including JSON-escaped \u00b7, \u2192, \u2013 -> decoded & BLOCKED
    bad_tl = tmp_path / "v3_bad.json"
    bad_tl.write_text(
        '{"on_screen_texts": ["XAU/USD \\u00b7 ปี 2026 ร่วงหนัก!", "$5,598 \\u2192 $3,620", "1\\u20132%"]}',
        encoding="utf-8",
    )
    r_bad = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline_path=bad_tl, run_media_probes=False,
    )
    assert r_bad["overall_status"] == "BLOCK"
    hv_msgs = " ".join(f["actual"] for f in r_bad["findings"] if f["rule_id"].startswith("HUMAN_VOICE_TEXT_GATE@"))
    assert "·" in hv_msgs and "→" in hv_msgs and "–" in hv_msgs

    # Clean replacements pass!
    clean_tl = tmp_path / "v3_clean.json"
    clean_tl.write_text(
        json.dumps({"on_screen_texts": ["XAU/USD - ปี 2026 ร่วงหนัก!", "$5,598 -> $3,620", "1-2%", "ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    r_clean = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline_path=clean_tl, run_media_probes=False,
    )
    assert r_clean["overall_status"] == "PASS"

    # 3. Pronoun isolation + Rule 7 link ban (bio_text allows linktr.ee strictly)
    r_mpk_pron = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline={"on_screen_texts": ["มึงดูกราฟนี้"]}, run_media_probes=False,
    )
    assert r_mpk_pron["overall_status"] == "BLOCK"

    r_bl_sub_ok = vqc.evaluate_qc(
        channel="black_liquidity", fmt="short_9x16", platform="tiktok",
        timeline={"subtitles": [{"text": "มึงไม่ได้โดนแฮ็ก"}]},
        caption_text="ดูหลักฐานก่อนตัดสินใจ", run_media_probes=False,
    )
    assert r_bl_sub_ok["overall_status"] == "PASS"

    r_bl_cap_bad = vqc.evaluate_qc(
        channel="black_liquidity", fmt="short_9x16", platform="tiktok",
        timeline={"subtitles": [{"text": "มึงไม่ได้โดนแฮ็ก"}]},
        caption_text="มึงต้องดูคลิปนี้", run_media_probes=False,
    )
    assert r_bl_cap_bad["overall_status"] == "BLOCK"

    r_link_bad = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline={"on_screen_texts": ["สมัครที่ https://linktr.ee/mypasakon"]}, run_media_probes=False,
    )
    assert r_link_bad["overall_status"] == "BLOCK"

    r_code_bad = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline={"on_screen_texts": ["กราฟทองคำ"]},
        caption_text="ใส่โค้ด MNVIP30", run_media_probes=False,
    )
    assert r_code_bad["overall_status"] == "BLOCK"

    r_bio_ok = vqc.evaluate_qc(
        channel="mypasakon", fmt="9x16", platform="tiktok",
        timeline={"on_screen_texts": ["ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท"]},
        spec={"bio_text": "https://linktr.ee/mypasakon"}, run_media_probes=False,
    )
    assert r_bio_ok["overall_status"] == "PASS"
    assert r_bio_ok["format"] == "short_9x16"

    # Non-Linktree URL or partner code in bio_text still BLOCKs under Rule 7.2
    r_bio_bad = vqc.evaluate_qc(
        channel="mypasakon", fmt="9:16", platform="tiktok",
        timeline={"on_screen_texts": ["ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท"]},
        spec={"bio_text": "https://linktr.ee/mypasakon https://bit.ly/secret"}, run_media_probes=False,
    )
    assert r_bio_bad["overall_status"] == "BLOCK"

    # 4. Rollback to 1.1.0 disables HUMAN_VOICE_TEXT_GATE
    r_110 = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline_path=hollow, rules_version="1.1.0", run_media_probes=False,
    )
    assert not any(f["rule_id"].startswith("HUMAN_VOICE_TEXT_GATE") for f in r_110["findings"])


def test_human_voice_120_1_codex_regressions_and_positive_controls():
    # Exact Codex Regression Test 1: dummy unlinked subtitle MUST NOT cover shots[]
    f1 = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={"shots": [{"id": 1}, {"id": 2}], "subtitles": ["ทดสอบ"]},
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(f1) == "BLOCK"
    assert any("unlinked" in f["actual"] or "uncovered" in f["actual"] for f in f1 if f["result"] == "BLOCK")

    # Exact Codex Regression Test 2: sibling dict key 'label' MUST be scanned (no first-key break!)
    f2 = vqc.check_human_voice_text_gate(
        channel="black_liquidity",
        version="1.2.1",
        timeline={"on_screen_texts": [{"text": "กราฟ", "label": "ก·ข"}]},
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(f2) == "BLOCK"
    assert any("·" in f["actual"] and "label" in f["shot_or_layer"] for f in f2 if f["result"] == "BLOCK")

    # Nested Field Test: arrow inside shots[0].card.pills[0].badge MUST be caught
    f3 = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={
            "shots": [{
                "id": 1,
                "start": 0.0,
                "end": 2.5,
                "layer": "hook",
                "card": {"title": "ทองร่วง", "pills": [{"text": "เป้า", "badge": "5,000 → 3,620"}]},
            }]
        },
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(f3) == "BLOCK"
    assert any("→" in f["actual"] and "badge" in f["shot_or_layer"] for f in f3 if f["result"] == "BLOCK")

    # Partial manifest coverage & silent=True without silent_reason -> BLOCK
    f4 = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={
            "shots": [
                {"id": "S1", "start": 0.0, "end": 2.5, "layer": "hook"},
                {"id": "S2", "start": 2.5, "end": 5.0, "layer": "broll"},
            ],
            "subtitles": [{"start": 0.0, "end": 2.5, "text": "เปิดเรื่อง"}],
        },
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(f4) == "BLOCK"
    assert any(f["shot_or_layer"] == "S2" and f["time_range"] == [2.5, 5.0] for f in f4 if f["result"] == "BLOCK")

    f5 = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={
            "shots": [
                {"id": "S1", "start": 0.0, "end": 2.5, "layer": "hook"},
                {"id": "S2", "start": 2.5, "end": 4.5, "layer": "broll_vault", "silent": True, "silent_reason": ""},
            ],
            "subtitles": [{"start": 0.0, "end": 2.5, "text": "เปิดเรื่อง"}],
        },
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(f5) == "BLOCK"
    assert any("silent_reason" in f["actual"] for f in f5 if f["result"] == "BLOCK")

    # Positive Control 1: 3-shot manifest with full timed coverage + valid silent shot + clean sibling fields -> PASS
    fp = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={
            "shots": [
                {"id": "S1", "start": 0.0, "end": 2.5, "layer": "hook"},
                {"id": "S2", "start": 2.5, "end": 4.5, "layer": "broll_vault", "silent": True, "silent_reason": "SFX vault door slam beat"},
                {"id": "S3", "start": 4.5, "end": 7.0, "layer": "cta"},
            ],
            "on_screen_texts": [
                {"start": 0.0, "end": 2.5, "text": "ทองร่วงแรง", "label": "XAU/USD - 2026"},
                {"start": 4.5, "end": 7.0, "text": "ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท", "label": "สรุป"},
            ],
        },
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(fp) == "PASS"

    # Positive Control 2: all 5 real V3 hollow timelines still BLOCK under 1.2.1
    v3_files = sorted(Path("/opt/MoonieXHQ/Work/vqc-1228/out").glob("*-v3/*_timeline.json"))
    if v3_files:
        assert len(v3_files) == 5
        for tf in v3_files:
            ch = "black_liquidity" if "bl-" in str(tf) else "mypasakon"
            r = vqc.evaluate_qc(
                channel=ch, fmt="short_9x16", platform="tiktok",
                timeline_path=tf, rules_version="1.2.1", run_media_probes=False,
            )
            assert r["overall_status"] == "BLOCK", f"expected BLOCK on real V3 timeline {tf}"

    # Hardening 1: custom arbitrary keys inside text containers (2-part split chip left/right/custom_kicker)
    fcust = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={"pills": [{"left": "Cash 10k", "custom_split_right": "Bonus → 0"}]},
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(fcust) == "BLOCK"
    assert any("→" in f["actual"] and "custom_split_right" in f["shot_or_layer"] for f in fcust if f["result"] == "BLOCK")

    # Hardening 2: cue.id == 2 at [1.0, 2.0] MUST NOT falsely cover Shot 2 [2.5, 5.0]
    fcue = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={
            "shots": [
                {"id": 1, "start": 0.0, "end": 2.5},
                {"id": 2, "start": 2.5, "end": 5.0},
            ],
            "subtitles": [
                {"id": 1, "start": 0.0, "end": 1.0, "text": "สวัสดี"},
                {"id": 2, "start": 1.0, "end": 2.0, "text": "ครับ"},
            ],
        },
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(fcue) == "BLOCK"
    assert any(f["shot_or_layer"] == "2" and f["time_range"] == [2.5, 5.0] for f in fcue if f["result"] == "BLOCK")

    # Hardening 3: punctuation-only dummy placeholder "---" MUST NOT count as shot coverage
    fdummy = vqc.check_human_voice_text_gate(
        channel="mypasakon",
        version="1.2.1",
        timeline={"shots": [{"id": "S1", "start": 0.0, "end": 2.5, "text": "---"}]},
        timeline_provided=True,
    )
    assert vqc.compute_overall_status(fdummy) == "BLOCK"

    # Hardening 4: evaluate_qc wires require_manifest_coverage (1.2.1 enforces, 1.2.0 rolls back)
    tl_uncov = {"shots": [{"id": 1}, {"id": 2}], "subtitles": ["ทดสอบ"]}
    r_121 = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline=tl_uncov, rules_version="1.2.1", run_media_probes=False,
    )
    assert r_121["overall_status"] == "BLOCK"
    r_120 = vqc.evaluate_qc(
        channel="mypasakon", fmt="short_9x16", platform="tiktok",
        timeline=tl_uncov, rules_version="1.2.0", run_media_probes=False,
    )
    assert r_120["overall_status"] == "PASS"


def _v5_timeline() -> dict:
    texts = [("ราคาทอง 3,620", 0.0, 5.0), ("ขาขึ้นจบจริงไหม?", 5.0, 9.0), ("ราคาทอง 3,620", 9.0, 12.0)]
    return {
        "subtitles": [{"text": t, "start": a, "end": b} for t, a, b in texts],
        "on_screen_texts": [{"text": t, "start": a, "end": b} for t, a, b in texts],
        "layers": [{"id": "bg", "role": "bg", "t_start": 0.0, "t_end": 12.0}]
        + [{"id": f"s{i}", "role": "subtitle", "text": t, "t_start": a, "t_end": b} for i, (t, a, b) in enumerate(texts)],
    }


def _text_gate_blocks(timeline: dict) -> list[str]:
    from tools import video_qc

    found = video_qc.check_human_voice_text_gate(
        channel="mypasakon", version="V5", timeline=timeline, timeline_provided=True, require_manifest_coverage=False,
    )
    return [f["method"] for f in found if f["result"] == "BLOCK"]


def test_text_gate_reads_the_layers_the_renderer_draws():
    assert _text_gate_blocks(_v5_timeline()) == []

    # One entry removed: its words are still listed later, but not at that time.
    cut = _v5_timeline()
    cut["on_screen_texts"].pop(0)
    assert _text_gate_blocks(cut) == ["layer_text_parity"]

    empty = _v5_timeline()
    empty["on_screen_texts"] = []
    assert _text_gate_blocks(empty) == ["layer_text_parity"]

    label = _v5_timeline()
    label["layers"][1]["label"] = "test·"
    assert _text_gate_blocks(label) == ["human_voice_glyph_scan"]

    # A timeline that has no on_screen_texts key uses another export format: no parity claim.
    other = _v5_timeline()
    del other["on_screen_texts"]
    assert _text_gate_blocks(other) == []
