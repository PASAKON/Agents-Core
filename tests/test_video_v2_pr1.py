"""VIDEO-283133 V2 PR 1 synthetic tests: on-screen text fields, recursive SIFT+RANSAC
picture matching, normalized FFT waveform audio correlation, and rebuild pack gates.

All media fixtures are generated inside `tmp_path` (zero media in git, ffmpeg -threads 1, 0 USD).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from tools import video_breakdown_g2 as g2
from tools import video_source_match as vsm


def _make_textured_card(path: Path, *, w: int = 320, h: int = 240, seed: int = 7) -> np.ndarray:
    """Create a rich synthetic textured 'chart' image with distinct SIFT keypoints."""
    cv2 = pytest.importorskip("cv2")
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), (24, 28, 36), dtype=np.uint8)
    for _ in range(45):
        x0, y0 = int(rng.integers(10, w - 40)), int(rng.integers(10, h - 40))
        x1, y1 = x0 + int(rng.integers(15, 38)), y0 + int(rng.integers(15, 38))
        col = tuple(int(c) for c in rng.integers(80, 255, size=3))
        cv2.rectangle(img, (x0, y0), (x1, y1), col, thickness=int(rng.integers(1, 3)))
    for i in range(18):
        pt = (int(rng.integers(20, w - 20)), int(rng.integers(20, h - 20)))
        cv2.circle(img, pt, int(rng.integers(4, 14)), (240, 200, 60), thickness=2)
    cv2.putText(img, f"CHART {seed}", (24, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img)
    return img


def _write_wav(path: Path, sig: np.ndarray, sr: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(sig * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_discover_sources_recursive_and_skips_hidden(tmp_path: Path):
    raw = tmp_path / "raw"
    (raw / "charts" / "nested").mkdir(parents=True)
    (raw / "broll").mkdir(parents=True)
    (raw / "voice").mkdir(parents=True)
    (raw / ".hidden").mkdir(parents=True)

    (raw / "charts" / "nested" / "c1.png").write_bytes(b"img")
    (raw / "broll" / "v1.mkv").write_bytes(b"vid")
    (raw / "voice" / "rev3.wav").write_bytes(b"aud")
    (raw / ".hidden" / "skip.png").write_bytes(b"no")

    found = vsm.discover_sources(raw)
    assert [p.name for p in found["image"]] == ["c1.png"]
    assert [p.name for p in found["video"]] == ["v1.mkv"]
    assert [p.name for p in found["audio"]] == ["rev3.wav"]


def test_sift_ransac_image_match_and_missing_shot(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    card_path = tmp_path / "raw" / "charts" / "ep1" / "card.png"
    card = _make_textured_card(card_path, w=320, h=240, seed=11)

    # Composite scaled card into a larger dark frame (simulating chart overlay on a shot).
    frame = np.full((640, 480, 3), (12, 14, 18), dtype=np.uint8)
    scaled = cv2.resize(card, (384, 288), interpolation=cv2.INTER_LINEAR)
    frame[120:408, 48:432] = scaled

    res = vsm.match_image_to_frame(card, frame)
    assert res["matched"] is True
    assert res["method"] in ("sift_ransac", "orb_ransac")
    assert res["score"] >= 0.5
    assert res["scale_est"] is not None and 1.05 <= res["scale_est"] <= 1.35

    # Unrelated flat/noise frame must not match.
    blank = np.full((640, 480, 3), (30, 30, 30), dtype=np.uint8)
    res_miss = vsm.match_image_to_frame(card, blank)
    assert res_miss["matched"] is False


def test_waveform_correlation_picks_right_voice_take():
    sr = 16000
    rng = np.random.default_rng(42)
    # Two distinct broadband voice-like waveforms (uncorrelated).
    rev3 = rng.normal(0.0, 0.3, size=sr * 2).astype(np.float32)
    rev2 = rng.normal(0.0, 0.3, size=sr * 2).astype(np.float32)
    # Clip embeds rev3 at 0.5x volume (different loudness!) with 0.25s leading silence.
    pad = np.zeros(int(0.25 * sr), dtype=np.float32)
    clip_sig = np.concatenate([pad, 0.5 * rev3, np.zeros(int(0.25 * sr), dtype=np.float32)])

    score_rev3, offset_rev3 = vsm.waveform_correlation(clip_sig, rev3, sample_rate=sr)
    score_rev2, _ = vsm.waveform_correlation(clip_sig, rev2, sample_rate=sr)
    assert score_rev3 >= 0.95
    assert abs(offset_rev3 - 0.25) <= 0.02
    assert score_rev2 <= 0.15


def test_extract_onscreen_text_items_measures_fields_and_color(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    # Build a 2s clip with a bright yellow text bar on a dark background.
    img_path = tmp_path / "frame.png"
    img = np.full((240, 320, 3), (10, 10, 12), dtype=np.uint8)
    cv2.putText(img, "HELLO", (40, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 230, 255), 5)  # BGR yellow #ffe600
    cv2.imwrite(str(img_path), img)
    clip = tmp_path / "text_clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-loop", "1", "-i", str(img_path), "-t", "2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-threads", "1", str(clip),
        ],
        check=True,
    )
    boxes = [
        {"t": 0.0, "box": [0.1, 0.35, 0.7, 0.60], "text": "HELLO", "conf": 0.95},
        {"t": 1.0, "box": [0.1, 0.35, 0.7, 0.60], "text": "HELLO", "conf": 0.92},
    ]
    items = g2.extract_onscreen_text_items(boxes, clip_path=clip)
    assert len(items) == 1
    it = items[0]
    assert it["words"] == "HELLO"
    assert it["box"] == [0.1, 0.35, 0.7, 0.6]
    assert it["first_s"] == 0.0 and it["last_s"] == 1.0
    assert it["size_pct_height"] == 25.0
    assert it["color"].startswith("#") and len(it["color"]) == 7
    # Yellow text => high R and G, low B.
    r, g, b = int(it["color"][1:3], 16), int(it["color"][3:5], 16), int(it["color"][5:7], 16)
    assert r > 180 and g > 160 and b < 80


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_skip_ocr_blocks_pack_and_valid_pack_copies_matched_sources(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    raw = tmp_path / "raw"
    card_path = raw / "charts" / "sub" / "hero.png"
    card = _make_textured_card(card_path, w=320, h=240, seed=77)
    rev3_path = raw / "voice" / "sub" / "REV3.wav"
    rev2_path = raw / "voice" / "sub" / "REV2.wav"

    sr = 16000
    rng = np.random.default_rng(123)
    rev3 = rng.normal(0.0, 0.25, size=sr * 2).astype(np.float32)
    rev2 = rng.normal(0.0, 0.25, size=sr * 2).astype(np.float32)
    _write_wav(rev3_path, rev3, sr)
    _write_wav(rev2_path, rev2, sr)

    # Create a 2s synthetic video showing the card on dark canvas + REV3 audio.
    f0 = tmp_path / "f0.png"
    frame = np.full((360, 480, 3), (15, 18, 24), dtype=np.uint8)
    frame[60:300, 80:400] = card
    cv2.imwrite(str(f0), frame)
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-loop", "1", "-i", str(f0), "-i", str(rev3_path), "-t", "2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-threads", "1", str(clip),
        ],
        check=True,
    )
    cuts_j = tmp_path / "cuts.json"
    speech_j = tmp_path / "speech.json"
    ocr_j = tmp_path / "ocr.json"
    cuts_j.write_text(json.dumps({"duration_s": 2.0, "cuts": []}), encoding="utf-8")
    speech_j.write_text(json.dumps({"duration_s": 2.0, "segs": [{"start_s": 0.0, "end_s": 1.8, "text": "test"}]}), encoding="utf-8")
    ocr_j.write_text(json.dumps({"boxes": [{"t": 0.5, "box": [0.2, 0.3, 0.8, 0.5], "text": "CHART 77", "conf": 0.9}]}), encoding="utf-8")

    # 1. --skip-ocr marks brief "not ready for rebuild" and pack refuses loudly.
    out_skip = tmp_path / "out_skip"
    rc_skip = g2._cli([
        str(clip), "--out", str(out_skip),
        "--cuts-json", str(cuts_j), "--whisper-json", str(speech_j), "--skip-ocr",
        "--skip-sheets", "--raw-assets-dir", str(raw),
    ])
    assert rc_skip == 0
    assert "not ready for rebuild" in (out_skip / "EDIT-BRIEF.md").read_text(encoding="utf-8").lower()
    ot_skip = json.loads((out_skip / "onscreen_text.json").read_text(encoding="utf-8"))
    assert ot_skip["ready_for_rebuild"] is False
    with pytest.raises(ValueError, match="not ready for rebuild"):
        vsm.build_rebuild_pack(out_skip, tmp_path / "pack_skip")

    # 2. OCR measured but NO source_matches.json -> pack refuses loudly.
    out_no_sm = tmp_path / "out_no_sm"
    rc_no_sm = g2._cli([
        str(clip), "--out", str(out_no_sm),
        "--cuts-json", str(cuts_j), "--whisper-json", str(speech_j), "--ocr-json", str(ocr_j),
        "--skip-sheets",
    ])
    assert rc_no_sm == 0
    with pytest.raises(ValueError, match="source_matches.json"):
        vsm.build_rebuild_pack(out_no_sm, tmp_path / "pack_no_sm")

    # 3. OCR measured + --raw-assets-dir + --pack-out -> succeeds and copies matched files with verified sha256!
    out_ok = tmp_path / "out_ok"
    pack_ok = tmp_path / "pack_ok"
    rc_ok = g2._cli([
        str(clip), "--out", str(out_ok),
        "--cuts-json", str(cuts_j), "--whisper-json", str(speech_j), "--ocr-json", str(ocr_j),
        "--skip-sheets", "--raw-assets-dir", str(raw), "--pack-out", str(pack_ok),
    ])
    assert rc_ok == 0
    sm = json.loads((out_ok / "source_matches.json").read_text(encoding="utf-8"))
    assert sm["audio_match"]["status"] == "matched"
    assert Path(sm["audio_match"]["file"]).name == "REV3.wav"
    assert sm["audio_match"]["score"] >= 0.85
    # Verify wrong voice take (REV2) scored low.
    rev2_cand = next(c for c in sm["audio_match"]["candidates"] if Path(c["file"]).name == "REV2.wav")
    assert rev2_cand["score"] <= 0.2
    shot_layers = sm["shots"][0]["layers"]
    img_layer = next(ly for ly in shot_layers if ly["layer"] == "image")
    assert img_layer["status"] == "matched" and Path(img_layer["file"]).name == "hero.png"
    assert img_layer["sha256"] == vsm.sha256_file(card_path)

    manifest = json.loads((pack_ok / "pack_manifest.json").read_text(encoding="utf-8"))
    assert "charts/sub/hero.png" in manifest["copied_files"]
    assert "voice/sub/REV3.wav" in manifest["copied_files"]
    assert (pack_ok / "sources" / "charts" / "sub" / "hero.png").is_file()
    assert (pack_ok / "sources" / "voice" / "sub" / "REV3.wav").is_file()
    assert (pack_ok / "source_matches.json").is_file()
    assert (pack_ok / "EDIT-BRIEF.md").is_file()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_review1_p1_keeps_all_matching_pictures_and_late_entry(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    raw = tmp_path / "raw"
    a = _make_textured_card(raw / "a" / "map.png", w=240, h=200, seed=3)
    b = _make_textured_card(raw / "b" / "person.png", w=240, h=200, seed=4)
    c = _make_textured_card(raw / "c" / "late.png", w=220, h=140, seed=5)

    # 3s shot: map & person present all shot; late.png enters at 2.1s (misses 50% mid-frame, caught by 80%!).
    fdir = tmp_path / "f"
    fdir.mkdir()
    for i in range(30):
        t = i / 10.0
        fr = np.full((640, 360, 3), 24, dtype=np.uint8)
        fr[40:240, 60:300] = a
        fr[380:580, 60:300] = b
        if t >= 2.0:
            fr[240:380, 70:290] = c
        cv2.imwrite(str(fdir / f"f_{i:04d}.png"), fr)
    clip = tmp_path / "collage.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-framerate", "10", "-i", str(fdir / "f_%04d.png"),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-threads", "1", str(clip),
        ],
        check=True,
    )
    res = vsm.match_sources_for_clip(clip, [], 3.0, raw, include_audio=False)
    matched_imgs = [
        ly for ly in res["shots"][0]["layers"]
        if ly["layer"] == "image" and ly["status"] == "matched"
    ]
    rels = {ly["rel_path"] for ly in matched_imgs}
    assert rels == {"a/map.png", "b/person.png", "c/late.png"}
    for ly in matched_imgs:
        assert ly["bbox_norm"] is not None and len(ly["bbox_norm"]) == 4


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_review1_p2_unrelated_dark_clip_never_matched(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    # Dark text card vs unrelated dark circle clip (must NEVER be status='matched'!).
    f1 = np.full((640, 360, 3), 22, dtype=np.uint8)
    cv2.putText(f1, "TOO HEAVY", (30, 300), 0, 1.6, (60, 60, 220), 4)
    p1 = tmp_path / "dark1.png"
    cv2.imwrite(str(p1), f1)
    c1 = tmp_path / "dark1.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-loop", "1", "-i", str(p1), "-t", "2",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-threads", "1", str(c1)],
        check=True,
    )

    f2 = np.full((640, 360, 3), 26, dtype=np.uint8)
    cv2.circle(f2, (180, 150), 60, (200, 160, 40), -1)
    raw = tmp_path / "rawv"
    raw.mkdir()
    p2 = tmp_path / "dark2.png"
    cv2.imwrite(str(p2), f2)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-loop", "1", "-i", str(p2), "-t", "2",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-threads", "1", str(raw / "other.mp4")],
        check=True,
    )

    res = vsm.match_sources_for_clip(c1, [], 2.0, raw, include_audio=False)
    layers = res["shots"][0]["layers"]
    assert not any(ly["status"] == "matched" for ly in layers)
    assert vsm.missing_shot_ids(res) == ["S01"]
    for ly in layers:
        if ly.get("method") == "gray_l1":
            assert ly["status"] == "candidate" and ly["score"] is None


def test_review1_ten_unrelated_picture_pairs_zero_matches(tmp_path: Path):
    hits = 0
    for i in range(10):
        a = _make_textured_card(tmp_path / f"u{i}_a.png", w=260, h=200, seed=100 + i * 2)
        b = _make_textured_card(tmp_path / f"u{i}_b.png", w=260, h=200, seed=101 + i * 2)
        if vsm.match_image_to_frame(a, b)["matched"]:
            hits += 1
    assert hits == 0


def test_review1_sane_homography_rejects_degenerate_quads():
    pytest.importorskip("cv2")
    # Non-convex bow-tie quad -> rejected
    bad_bowtie = np.array([[10, 10], [200, 200], [200, 10], [10, 200]], dtype=np.float32)
    assert vsm._is_sane_homography_box(bad_bowtie, 200, 200, 360, 640)[0] is False
    # Off-frame quad -> rejected
    off = np.array([[500, 500], [700, 500], [700, 700], [500, 700]], dtype=np.float32)
    assert vsm._is_sane_homography_box(off, 200, 200, 360, 640)[0] is False
    # Valid centered quad -> accepted
    good = np.array([[60, 100], [300, 100], [300, 300], [60, 300]], dtype=np.float32)
    ok, bbox = vsm._is_sane_homography_box(good, 240, 200, 360, 640)
    assert ok is True and bbox is not None


def test_review1_pack_refuses_when_all_shots_missing(tmp_path: Path):
    bd_dir = tmp_path / "bd"
    bd_dir.mkdir()
    (bd_dir / "breakdown.json").write_text(json.dumps({
        "clip_id": "X",
        "source_sha256": "0" * 64,
        "measured_parts": ["cuts", "text"],
    }), encoding="utf-8")
    (bd_dir / "onscreen_text.json").write_text(json.dumps({
        "ready_for_rebuild": True,
        "rebuild_blockers": [],
        "items": [],
    }), encoding="utf-8")
    (bd_dir / "EDIT-BRIEF.md").write_text("# EDIT-BRIEF\n", encoding="utf-8")
    (bd_dir / "source_matches.json").write_text(json.dumps({
        "shots": [{"shot_id": "S01", "layers": [{"layer": "visual", "status": "missing", "file": None, "score": 0.0}]}],
        "audio_match": {"status": "missing"},
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="no picture or video source matched"):
        vsm.build_rebuild_pack(bd_dir, tmp_path / "pack")


def test_review1_missing_shots_listed_at_top_of_edit_brief():
    brief = g2.render_edit_brief_md(
        breakdown={"clip_id": "M1", "duration_s": 4.0, "cuts": [2.0], "source_sha256": "a" * 64, "measured_parts": ["cuts", "text"]},
        shot_summary_tsv="shot\tstart\n",
        retention_summary={"retention_source": "none_external", "views": "not measured", "hold_3s": "not measured", "hold_5s": "not measured", "hold_10s": "not measured"},
        text_status="unverified (EasyOCR)",
        tuning_note="test",
        part_minutes={},
        missing_shots=["S02", "S05"],
    )
    top = "\n".join(brief.splitlines()[:10])
    assert "MISSING SOURCES" in top and "S02, S05" in top


@pytest.mark.skipif(
    not Path("/opt/MoonieXHQ/Assets/MoonieX/video-114-sources").is_dir() or not shutil.which("ffmpeg"),
    reason="real #114 licensed sources or ffmpeg missing",
)
def test_review1_real_114_three_picture_collage(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    src_dir = Path("/opt/MoonieXHQ/Assets/MoonieX/video-114-sources")
    names = ["elon_musk_2015.jpg", "apollo17_as17-140-21497.jpg", "starship_launch_ift5.jpg"]
    if not all((src_dir / n).is_file() for n in names):
        pytest.skip("expected #114 pictures missing")

    raw = tmp_path / "raw_114"
    raw.mkdir()
    canvas = np.full((960, 540, 3), 18, dtype=np.uint8)
    placements = [(20, 20, 240, 240), (280, 20, 240, 240), (90, 320, 360, 520)]
    for n, (x, y, w, h) in zip(names, placements):
        p = src_dir / n
        shutil.copy2(p, raw / n)
        im = cv2.imread(str(p))
        canvas[y:y + h, x:x + w] = cv2.resize(im, (w, h), interpolation=cv2.INTER_AREA)

    col_png = tmp_path / "collage114.png"
    cv2.imwrite(str(col_png), canvas)
    clip = tmp_path / "collage114.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-loop", "1", "-i", str(col_png), "-t", "2",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-threads", "1", str(clip)],
        check=True,
    )
    res = vsm.match_sources_for_clip(clip, [], 2.0, raw, include_audio=False)
    matched = {ly["rel_path"] for ly in res["shots"][0]["layers"] if ly["status"] == "matched" and ly["layer"] == "image"}
    assert matched == set(names)
