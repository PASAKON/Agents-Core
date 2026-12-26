"""Regression tests for tools/video_preflight.py covering real traps from 18 episodes."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.video_preflight import validate_spec


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _base_spec(ep_dir: Path, **overrides) -> dict:
    clip = ep_dir / "media" / "hook.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(b"stub-mp4-data")
    cues = ep_dir / "audio" / "cues.json"
    cues.parent.mkdir(parents=True, exist_ok=True)
    cues.write_text(json.dumps([{"start": 0.0, "end": 5.0, "text": "ทดสอบ"}]), encoding="utf-8")
    aud = ep_dir / "audio" / "master.mp3"
    aud.write_bytes(b"stub-mp3-data")
    spec = {
        "schema_version": "1.0",
        "channel": "mypasakon",
        "episode_id": "TEST-1",
        "is_sponsored": True,
        "header_date": "25 DEC 26",
        "partner_logo": None,
        "presenter_preset_id": "MPK_01_4K",
        "client_banned_words": ["Coinbase", "FCA"],
        "master_audio": "audio/master.mp3",
        "cues_file": "audio/cues.json",
        "sfx_events": [{"t_s": 0.4, "sfx_id": "whoosh_arrow_02", "anchor": "hook"}],
        "beats": [
            {
                "id": "b01_hook",
                "archetype": "torn_paper_hook",
                "start_s": 0.0,
                "end_s": 5.0,
                "source": "media/hook.mp4",
                "source_sha256": _sha(clip),
                "source_range_s": [0.0, 5.0],
                "source_type": "presenter_aroll",
                "preset_id": "MPK_01_4K",
                "headline": "หัวข้อสั้น",
                "caption_emphasis": "เน้นคำ",
            }
        ],
    }
    spec.update(overrides)
    return spec


def _write(ep_dir: Path, spec: dict) -> Path:
    p = ep_dir / "episode_spec.json"
    p.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return p


def _codes(res: dict) -> set[str]:
    return {e["code"] for e in res["errors"]}


def test_clean_spec_passes(tmp_path: Path):
    sp = _write(tmp_path, _base_spec(tmp_path))
    res = validate_spec(sp, root=ROOT, probe_media=False)
    assert res["ok"] is True, res["errors"]


def test_rejects_abs_os_path(tmp_path: Path):
    spec = _base_spec(tmp_path, master_audio="/Users/gob/MoonieXHQ/a.mp3")
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False, verify_hashes=False)
    assert "no_abs_os_paths" in _codes(res)


def test_rejects_duplicate_overlapping_source(tmp_path: Path):
    spec = _base_spec(tmp_path)
    b2 = dict(spec["beats"][0], id="b02_dup", start_s=5.0, end_s=8.0, source_range_s=[2.0, 5.0])
    spec["beats"].append(b2)
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False)
    assert "unique_sources" in _codes(res)


def test_rejects_preset_mismatch_fxtm_v12(tmp_path: Path):
    spec = _base_spec(tmp_path)
    spec["beats"][0]["preset_id"] = "MPK_03_WRONG"
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False)
    assert "single_preset_id" in _codes(res)


def test_rejects_unverified_screen_record_privacy(tmp_path: Path):
    spec = _base_spec(tmp_path)
    spec["beats"][0]["source_type"] = "screen_record"
    spec["beats"][0]["privacy_verified_1fps"] = False
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False)
    assert "privacy_verified" in _codes(res)


def test_rejects_banned_word_coinbase_and_partner_url(tmp_path: Path):
    spec = _base_spec(tmp_path)
    spec["beats"][0]["headline"] = "หุ้น Coinbase https://bit.ly/x"
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False)
    codes = _codes(res)
    assert "client_banned_word" in codes
    assert "banned_link_pattern" in codes


def test_rejects_glued_and_excess_hashtags(tmp_path: Path):
    spec = _base_spec(tmp_path)
    desc = tmp_path / "desc.txt"
    desc.write_text("เนื้อหา\n#WRONG#MYPASAKON #a #b #c #d", encoding="utf-8")
    spec["description_file"] = "desc.txt"
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False)
    codes = _codes(res)
    assert "glued_hashtags" in codes
    assert "hashtag_cap" in codes
    assert "hashtag_slot1" in codes


def test_rejects_empty_sfx_events(tmp_path: Path):
    spec = _base_spec(tmp_path, sfx_events=[])
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False)
    assert "sfx_non_empty" in _codes(res)


def test_rejects_banned_social_glyphs_in_captions_and_titles(tmp_path: Path):
    glyphs = [
        "\u2014", "\u2013", "\u2026", "\u2192", "\u2190",
        "\u00b7", "\u00ab", "\u00bb", "\u201c", "\u201d",
        "\u2018", "\u2019", "\u00d7",
    ]
    for i, g in enumerate(glyphs):
        d = tmp_path / f"g{i}"
        spec = _base_spec(d)
        spec["beats"][0]["headline"] = f"หัวข้อ{g}ทดสอบ"
        res = validate_spec(_write(d, spec), root=ROOT, probe_media=False)
        assert "banned_social_glyph" in _codes(res), f"missed glyph U+{ord(g):04X}"

    d2 = tmp_path / "desc_glyph"
    spec2 = _base_spec(d2)
    desc = d2 / "desc.txt"
    desc.write_text("เนื้อหา — ทดสอบ #MYPASAKON", encoding="utf-8")
    spec2["description_file"] = "desc.txt"
    res2 = validate_spec(_write(d2, spec2), root=ROOT, probe_media=False)
    assert "banned_social_glyph" in _codes(res2)


def test_rejects_yt_draft_suffix_in_titles(tmp_path: Path):
    bad_titles = ["หัวข้อ (V2)", "หัวข้อ [V3]", "หัวข้อ (V4", "หัวข้อ V5", "หัวข้อ DRAFT", "หัวข้อ WIP"]
    for i, title in enumerate(bad_titles):
        d = tmp_path / f"t{i}"
        spec = _base_spec(d)
        spec["beats"][0]["headline"] = title
        res = validate_spec(_write(d, spec), root=ROOT, probe_media=False)
        assert "draft_title_suffix" in _codes(res), f"missed draft suffix in {title!r}"


def test_rejects_expanded_global_banned_patterns(tmp_path: Path):
    bad_tokens = ["exnessaffiliates", "exnessonelink", "mooniex.com", "linktr.ee", "898DY", "QPHQ7"]
    for ch in ("mypasakon", "black_liquidity"):
        for i, tok in enumerate(bad_tokens):
            d = tmp_path / f"{ch}_{i}"
            spec = _base_spec(d, channel=ch)
            cues = d / "audio" / "cues.json"
            cues.write_text(json.dumps([{"start": 0.0, "end": 5.0, "text": f"สมัครที่ {tok}"}]), encoding="utf-8")
            res = validate_spec(_write(d, spec), root=ROOT, probe_media=False)
            assert "banned_link_pattern" in _codes(res), f"{ch} missed banned token {tok!r}"


def test_warns_slow_opening_over_10s_non_blocking(tmp_path: Path):
    spec = _base_spec(tmp_path)
    spec["beats"][0]["start_s"] = 0.0
    spec["beats"][0]["end_s"] = 10.5
    spec["beats"][0]["source_range_s"] = [0.0, 10.5]
    res = validate_spec(_write(tmp_path, spec), root=ROOT, probe_media=False)
    assert res["ok"] is True, res["errors"]
    assert any(w["code"] == "slow_opening" for w in res["warnings"])
