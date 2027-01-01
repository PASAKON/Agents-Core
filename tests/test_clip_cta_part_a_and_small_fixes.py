"""Tests for Issue #1464 Part A (clip -> video_id map + YAML schema fields) and 3 small fixes.

100% synthetic captions, video IDs, and messages (zero real customer text or PII).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import clip_keywords  # noqa: E402
from tools.bl_dm import browser as dm_browser  # noqa: E402
from tools.bl_dm import cli as dm_cli  # noqa: E402

REPO_CONFIG = yaml.safe_load(clip_keywords.DEFAULT_KEYWORDS_YAML.read_text(encoding="utf-8"))


def _write_cfg(tmp_path: Path) -> Path:
    data = {
        "unique_clip_keywords": [
            {
                "channel": "black_liquidity",
                "clip_id": "BL-C1",
                "video_id": None,
                "keyword": "สเปรด01",
                "intent": "rebate",
                "route": "rebate",
                "topic": "เช็กต้นทุนสเปรดต่อไม้",
                "cta": "พิมพ์ สเปรด01 เพื่อรับวิธีเช็ก",
                "expected_inputs": ["keyword", "question"],
                "generic_words": ["สนใจ", "สเปรด"],
            },
            {
                "channel": "black_liquidity",
                "clip_id": "BL-C2",
                "video_id": None,
                "keyword": "รีเบต03",
                "intent": "rebate",
                "route": "rebate",
            },
            {
                "channel": "mypasakon",
                "clip_id": "MPK-C1",
                "video_id": None,
                "keyword": "อินดี้01",
                "intent": "value_magnet",
                "route": "mpk_wave1_stack",
                "topic": "แนะนำอินดิเคเตอร์อ่านกราฟทอง",
                "cta": "พิมพ์ อินดี้01 เพื่อรับอีบุ๊ก",
                "expected_inputs": ["keyword"],
                "generic_words": ["สนใจ", "อินดี้"],
            },
        ]
    }
    path = tmp_path / "tiktok-keywords.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def test_config_schema_fields_accepted_and_bad_values_reported(tmp_path: Path) -> None:
    assert clip_keywords.config_problems(REPO_CONFIG) == []

    good = copy.deepcopy(REPO_CONFIG)
    row = good["unique_clip_keywords"][0]
    row.update({
        "topic": "สรุปหัวข้อคลิปบรรทัดเดียว",
        "cta": "พิมพ์คีย์เวิร์ดในคอมเมนต์",
        "expected_inputs": ["keyword", "question", "account_number"],
        "generic_words": ["สนใจ", "สเปรด"],
    })
    assert clip_keywords.config_problems(good) == []

    bad_cases = [
        ({"topic": "line1\nline2"}, "topic must be single-line text"),
        ({"cta": "line1\nline2"}, "cta must be single-line text"),
        ({"topic": "x" * (clip_keywords.MAX_TOPIC_CHARS + 1)}, "topic is"),
        ({"cta": "x" * (clip_keywords.MAX_CTA_CHARS + 1)}, "cta is"),
        ({"expected_inputs": "keyword"}, "expected_inputs must be a list"),
        ({"expected_inputs": ["phone_number"]}, "unknown expected_inputs value"),
        ({"generic_words": "สนใจ"}, "generic_words must be a list"),
        ({"generic_words": [""]}, "generic_words entries must be non-empty"),
        ({"generic_words": ["a\nb"]}, "generic_words entries must be non-empty"),
    ]
    for change, needle in bad_cases:
        data = copy.deepcopy(REPO_CONFIG)
        data["unique_clip_keywords"][0].update(change)
        probs = clip_keywords.config_problems(data)
        assert any(needle in p for p in probs), f"expected {needle!r} in {probs!r}"


def test_part_a_single_match_stores_runtime_json_and_never_touches_yaml(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path)
    yaml_before = cfg.read_bytes()
    store = tmp_path / "clip-video-ids.json"

    res = clip_keywords.record_clip_video_id(
        "7000000000000000001",
        "วิธีเช็กต้นทุน พิมพ์ สเปรด01 ในคอมเมนต์เลยครับ",
        channel="black_liquidity",
        store_path=store,
        config_path=cfg,
        now_iso="2027-01-01T08:00:00Z",
    )
    assert res["status"] == "matched"
    assert res["clip_id"] == "BL-C1"
    assert cfg.read_bytes() == yaml_before

    raw = json.loads(store.read_text(encoding="utf-8"))
    rec = raw["by_video_id"]["7000000000000000001"]
    assert rec["channel"] == "black_liquidity"
    assert rec["clip_id"] == "BL-C1"
    assert rec["keyword"] == "สเปรด01"
    # Raw caption text is never stored.
    assert "ในคอมเมนต์เลยครับ" not in store.read_text(encoding="utf-8")

    # Idempotent re-record.
    res2 = clip_keywords.record_clip_video_id(
        "7000000000000000001",
        "พิมพ์สเปรด01",
        channel="black_liquidity",
        store_path=store,
        config_path=cfg,
    )
    assert res2["status"] == "unchanged"

    # Lookup resolves full YAML row including topic/cta/expected_inputs/generic_words.
    found = clip_keywords.lookup_clip_row_by_video_id(
        "7000000000000000001", channel="black_liquidity", store_path=store, config_path=cfg
    )
    assert found is not None and found["clip_id"] == "BL-C1"
    assert found["topic"] == "เช็กต้นทุนสเปรดต่อไม้"
    assert found["expected_inputs"] == ("keyword", "question")
    assert found["generic_words"] == ("สนใจ", "สเปรด")

    # Strict brand isolation: another channel cannot read or overwrite this video_id.
    assert (
        clip_keywords.lookup_clip_row_by_video_id(
            "7000000000000000001", channel="mypasakon", store_path=store, config_path=cfg
        )
        is None
    )
    cross = clip_keywords.record_clip_video_id(
        "7000000000000000001",
        "พิมพ์ อินดี้01",
        channel="mypasakon",
        store_path=store,
        config_path=cfg,
    )
    assert cross["status"] == "channel_conflict"


def test_part_a_two_matches_stores_nothing_and_digit_suffix_is_strict(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path)
    store = tmp_path / "clip-video-ids.json"

    # "สเปรด012" must NOT match "สเปรด01".
    no_hit = clip_keywords.record_clip_video_id(
        "7000000000000000002",
        "พิมพ์ สเปรด012",
        channel="black_liquidity",
        store_path=store,
        config_path=cfg,
    )
    assert no_hit["status"] == "no_match"
    assert not store.exists()

    # Two matching keywords in one caption -> store NOTHING in by_video_id and report conflict.
    amb = clip_keywords.record_clip_video_id(
        "7000000000000000003",
        "เลือกพิมพ์ สเปรด01 หรือ รีเบต03",
        channel="black_liquidity",
        store_path=store,
        config_path=cfg,
    )
    assert amb["status"] == "conflict"
    assert set(amb["keywords"]) == {"สเปรด01", "รีเบต03"}
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert "7000000000000000003" not in saved["by_video_id"]
    assert saved["conflicts"] and saved["conflicts"][0]["video_id"] == "7000000000000000003"


def test_small_fix_mpk_dm_service_limit_is_25() -> None:
    unit = (ROOT / "deploy/systemd/org-mpk-dm.service").read_text(encoding="utf-8")
    assert "--engine lunar --limit 25" in unit
    assert "--engine lunar --limit 5" not in unit


def test_small_fix_open_inbox_retries_once_on_timeout_inside_budget() -> None:
    class _FakePlaywrightTimeout(Exception):
        pass

    _FakePlaywrightTimeout.__name__ = "TimeoutError"

    def _make_browser(goto_side_effect):
        b = dm_browser.BlDmBrowser.__new__(dm_browser.BlDmBrowser)
        calls = []
        waits = []
        b._ensure_page = lambda: None
        b._attach_network = lambda: None
        b._wait = lambda lo=0.0, hi=0.0: waits.append((lo, hi))
        b._pump = lambda **_kw: 0.5
        b._dismiss_overlays = lambda: None
        b._active_folder = ""

        def _goto(url, *, timeout_ms=25_000):
            calls.append((url, timeout_ms))
            res = goto_side_effect(len(calls))
            if isinstance(res, BaseException):
                raise res

        b._goto = _goto
        return b, calls, waits

    # Retries once after ~10s on Playwright-style TimeoutError and succeeds.
    b_ok, calls_ok, waits_ok = _make_browser(
        lambda n: _FakePlaywrightTimeout("Page.goto: Timeout") if n == 1 else None
    )
    assert b_ok.open_inbox(time_left=lambda: 25.0) == 0.5
    assert len(calls_ok) == 2
    assert waits_ok == [(9_500.0, 10_500.0)]
    assert calls_ok[1][1] == 15_000

    # Does NOT retry when run budget < 12s.
    b_low, calls_low, waits_low = _make_browser(lambda _n: TimeoutError("timed out"))
    with pytest.raises(TimeoutError):
        b_low.open_inbox(time_left=lambda: 10.0)
    assert len(calls_low) == 1 and waits_low == []

    # Does NOT retry non-timeout errors (e.g. SignedOut).
    b_so, calls_so, waits_so = _make_browser(lambda _n: dm_browser.SignedOut("login"))
    with pytest.raises(dm_browser.SignedOut):
        b_so.open_inbox(time_left=lambda: 30.0)
    assert len(calls_so) == 1 and waits_so == []


def test_small_fix_empty_inbox_message_vs_missing_target(tmp_path: Path, capsys) -> None:
    class _EmptyBrowser:
        def read_inbox(self, *_a, **_kw):
            return []

        def close(self):
            return None

    with patch.object(dm_cli, "_build_browser", return_value=_EmptyBrowser()):
        rc_inbox = dm_cli.main([
            "defense", "--inbox", "--state-dir", str(tmp_path / "s1"),
        ])
    out_inbox = json.loads(capsys.readouterr().out)
    assert rc_inbox == 0
    assert out_inbox["note"] == "inbox empty: nothing new"

    with patch.object(dm_cli, "_build_browser", return_value=_EmptyBrowser()):
        rc_notgt = dm_cli.main([
            "defense", "--state-dir", str(tmp_path / "s2"),
        ])
    out_notgt = json.loads(capsys.readouterr().out)
    assert rc_notgt == 0
    assert "no target: pass --handle" in out_notgt["note"]
