"""Tests for Issue #1464 Part B (comment bot clip CTA context, flock, and goto timeout retry).

100% synthetic captions, video IDs, topics, CTAs, and comments (zero real customer text or PII).
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import clip_keywords  # noqa: E402
from lib.brand_isolation import brand_leaks  # noqa: E402
from tools import bl_comment_reply as cr  # noqa: E402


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
                "topic": "เช็กต้นทุนสเปรดใน MT5",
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
                "topic": "สิทธิ์คืนค่าสเปรด",
                "cta": "พิมพ์ รีเบต03",
                "expected_inputs": ["keyword"],
                "generic_words": ["สนใจ"],
            },
            {
                "channel": "mypasakon",
                "clip_id": "MPK-C1",
                "video_id": None,
                "keyword": "อินดี้01",
                "intent": "value_magnet",
                "route": "mpk_wave1_stack",
                "topic": "อินดิเคเตอร์อ่านกราฟทอง",
                "cta": "พิมพ์ อินดี้01 เพื่อรับอีบุ๊ก",
                "expected_inputs": ["keyword"],
                "generic_words": ["สนใจ", "อินดี้"],
            },
        ]
    }
    p = tmp_path / "tiktok-keywords.yaml"
    p.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return p


def _worker_write_video_ids(args: tuple[str, str, str, int]) -> list[str]:
    cfg_s, store_s, channel, count = args
    kw = "สเปรด01" if channel == "black_liquidity" else "อินดี้01"
    base = 7100000000000000000 if channel == "black_liquidity" else 7200000000000000000
    statuses: list[str] = []
    for i in range(count):
        res = clip_keywords.record_clip_video_id(
            str(base + i),
            f"พิมพ์ {kw} ครับ",
            channel=channel,
            store_path=Path(store_s),
            config_path=Path(cfg_s),
        )
        statuses.append(res["status"])
    return statuses


def test_clip_video_ids_flock_concurrent_bl_and_mpk_writes(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path)
    store = tmp_path / "clip-video-ids.json"
    with ProcessPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                _worker_write_video_ids,
                [
                    (str(cfg), str(store), "black_liquidity", 20),
                    (str(cfg), str(store), "mypasakon", 20),
                ],
            )
        )
    assert all(s == "matched" for batch in results for s in batch)
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert len(saved["by_video_id"]) == 40
    assert list(tmp_path.glob("clip-video-ids.json.*.tmp")) == []


def test_part_b_rules_1_2_4_and_brand_isolation_both_channels(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path)
    store = tmp_path / "clip-video-ids.json"
    clip_keywords.record_clip_video_id(
        "7000000000000000001", "พิมพ์ สเปรด01", channel="black_liquidity", store_path=store, config_path=cfg
    )
    clip_keywords.record_clip_video_id(
        "7000000000000000002", "พิมพ์ อินดี้01", channel="mypasakon", store_path=store, config_path=cfg
    )

    bl_reg = cr.apply_channel_extra_keywords(cr.Registry(), cr.resolve_comment_channel("black_liquidity"), keywords_yaml=cfg)
    mpk_reg = cr.apply_channel_extra_keywords(cr.Registry(), cr.resolve_comment_channel("mypasakon"), keywords_yaml=cfg)

    # Rule 1: full keyword of another clip gets THAT keyword's answer under any clip.
    d_r1 = cr.classify(
        cr.Comment(comment_id="c1", author="v1", text="รีเบต03", item_id="7000000000000000001"),
        reg=bl_reg,
        clip=None,
        account="black_liquidity",
        clip_video_ids_path=store,
        keywords_yaml=cfg,
    )
    assert (d_r1.category, d_r1.term) == ("keyword", "รีเบต03")

    # Rule 2 (BL): generic / similar / misspelling gets the clip's CTA row.
    for txt in ("สนใจครับ", "สเปรด", "เสปรด"):
        d_bl = cr.classify(
            cr.Comment(comment_id="c2", author="v2", text=txt, item_id="7000000000000000001"),
            reg=bl_reg,
            clip=None,
            account="black_liquidity",
            clip_video_ids_path=store,
            keywords_yaml=cfg,
        )
        assert d_bl.category == "general"
        assert d_bl.term == "สเปรด01"
        assert d_bl.clip_id == "BL-C1"
        assert d_bl.clip_topic == "เช็กต้นทุนสเปรดใน MT5"
        assert d_bl.clip_cta == "พิมพ์ สเปรด01 เพื่อรับวิธีเช็ก"
        assert d_bl.would_dm is True
        assert brand_leaks("black_liquidity", d_bl.clip_topic + " " + d_bl.clip_cta) == []

    # Rule 2 (MPK): generic / misspelling under MPK clip gets MPK-C1 row.
    for txt in ("สนใจ", "อินดี้", "อินดี"):
        d_mpk = cr.classify(
            cr.Comment(comment_id="c3", author="v3", text=txt, item_id="7000000000000000002"),
            reg=mpk_reg,
            clip=None,
            account="mypasakon",
            clip_video_ids_path=store,
            keywords_yaml=cfg,
        )
        assert d_mpk.category == "general"
        assert d_mpk.term == "อินดี้01"
        assert d_mpk.clip_id == "MPK-C1"
        assert d_mpk.clip_topic == "อินดิเคเตอร์อ่านกราฟทอง"
        assert d_mpk.clip_cta == "พิมพ์ อินดี้01 เพื่อรับอีบุ๊ก"
        assert d_mpk.would_dm is True

    # Rule 4: bare number under known clip is still skipped.
    d_r4 = cr.classify(
        cr.Comment(comment_id="c4", author="v4", text="12345678", item_id="7000000000000000001"),
        reg=bl_reg,
        clip=None,
        account="black_liquidity",
        clip_video_ids_path=store,
        keywords_yaml=cfg,
    )
    assert (d_r4.category, d_r4.reason) == ("skipped", "bare_number")

    # Strict brand isolation: BL cannot resolve MPK's video_id row, and vice versa.
    d_cross_bl = cr.classify(
        cr.Comment(comment_id="c5", author="v5", text="สนใจ", item_id="7000000000000000002"),
        reg=bl_reg,
        clip=None,
        account="black_liquidity",
        clip_video_ids_path=store,
        keywords_yaml=cfg,
    )
    assert d_cross_bl.clip_id == "" and d_cross_bl.clip_topic == "" and d_cross_bl.clip_cta == ""

    d_cross_mpk = cr.classify(
        cr.Comment(comment_id="c6", author="v6", text="สนใจ", item_id="7000000000000000001"),
        reg=mpk_reg,
        clip=None,
        account="mypasakon",
        clip_video_ids_path=store,
        keywords_yaml=cfg,
    )
    assert d_cross_mpk.clip_id == "" and d_cross_mpk.clip_topic == "" and d_cross_mpk.clip_cta == ""


def test_part_b_writer_prompts_receive_clip_topic_and_cta() -> None:
    captured_gemini: list[dict] = []
    captured_model: list[dict] = []
    captured_agno: list[dict] = []

    def _gem_transport(_url, _headers, body):
        payload = json.loads(body["contents"][0]["parts"][0]["text"])
        captured_gemini.append(payload)
        return {
            "candidates": [{"content": {"parts": [{"text": json.dumps({
                "analysis": "ok",
                "action": "reply",
                "reply": "ลองเช็กตามคลิปดูก่อนนะครับ",
            }, ensure_ascii=False)}]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 10},
        }

    def _model_transport(_url, _headers, body):
        payload = json.loads(body["messages"][1]["content"])
        captured_model.append(payload)
        return {
            "choices": [{"message": {"content": json.dumps({
                "analysis": "ok",
                "action": "reply",
                "reply": "ลองเช็กตามคลิปดูก่อนนะครับ",
            }, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        }

    def _agno_transport(_url, _headers, body):
        captured_agno.append(body["metadata"])
        return {"action": "reply", "reply": "ลองเช็กตามคลิปดูก่อนนะครับ", "analysis": "ok"}

    cmt = cr.Comment(comment_id="c1", author="v1", text="สนใจครับ", item_id="7000000000000000001")
    d = cr.Decision(
        cmt,
        "general",
        "clip_cta:BL-C1:สนใจ",
        intent="rebate",
        term="สเปรด01",
        clip_id="BL-C1",
        clip_topic="เช็กต้นทุนสเปรดใน MT5",
        clip_cta="พิมพ์ สเปรด01 เพื่อรับวิธีเช็ก",
    )
    gw = cr.GeminiWriter("synth-key", transport=_gem_transport)
    cr.make_reply(d, writer=gw, fallback=cr.TemplateWriter(), ledger=None, account="black_liquidity",
                  blocks=[], clip_title="", live_texts=[])
    assert captured_gemini[0]["clip_topic"] == "เช็กต้นทุนสเปรดใน MT5"
    assert captured_gemini[0]["clip_cta"] == "พิมพ์ สเปรด01 เพื่อรับวิธีเช็ก"

    mw = cr.ModelWriter("synth-key", transport=_model_transport)
    cr.make_reply(d, writer=mw, fallback=cr.TemplateWriter(), ledger=None, account="black_liquidity",
                  blocks=[], clip_title="", live_texts=[])
    assert captured_model[0]["clip_topic"] == "เช็กต้นทุนสเปรดใน MT5"
    assert captured_model[0]["clip_cta"] == "พิมพ์ สเปรด01 เพื่อรับวิธีเช็ก"

    aw = cr.LunarAgnoCommentWriter(agno_url="http://127.0.0.1:9999", transport=_agno_transport)
    aw.write("general", cmt, intent="rebate", clip_topic=d.clip_topic, clip_cta=d.clip_cta)
    assert captured_agno[0]["clip_topic"] == "เช็กต้นทุนสเปรดใน MT5"
    assert captured_agno[0]["clip_cta"] == "พิมพ์ สเปรด01 เพื่อรับวิธีเช็ก"


def test_comment_reader_retries_once_on_goto_timeout() -> None:
    class _FakePlaywrightTimeout(Exception):
        pass

    _FakePlaywrightTimeout.__name__ = "TimeoutError"

    def _make_driver(goto_effect, *, can_retry=True):
        drv = cr.StudioDriver.__new__(cr.StudioDriver)
        calls: list[str] = []
        drv._clip_title = ""
        drv._clip_item_id = ""
        drv._responses = []
        drv._listening = True
        drv._wait = lambda *_a, **_kw: None
        drv._guard_page = lambda: None
        drv._wait_dom_rows = lambda _ms: True
        drv.can_retry = lambda: can_retry

        class _Page:
            url = "https://www.tiktok.com/tiktokstudio/comment"

            def goto(self, url, **_kw):
                calls.append(url)
                res = goto_effect(len(calls))
                if isinstance(res, BaseException):
                    raise res

        drv.page = _Page()
        return drv, calls

    d_oc, calls_oc = _make_driver(lambda n: _FakePlaywrightTimeout("Page.goto: Timeout 30000ms") if n == 1 else None)
    d_oc.open_comments()
    assert len(calls_oc) == 2

    d_no, calls_no = _make_driver(lambda _n: _FakePlaywrightTimeout("Page.goto: Timeout 30000ms"), can_retry=False)
    with pytest.raises(_FakePlaywrightTimeout):
        d_no.open_comments()
    assert len(calls_no) == 1

    cmt = cr.Comment(comment_id="c1", author="viewer", text="hi", item_id="7000000000000000001")
    d_vid, calls_vid = _make_driver(lambda n: _FakePlaywrightTimeout("Page.goto: Timeout 30000ms") if n == 1 else None)
    d_vid._goto_video(cmt)
    assert len(calls_vid) == 2

    d_err, calls_err = _make_driver(lambda _n: RuntimeError("net::ERR_ABORTED"))
    with pytest.raises(cr.StepFailed):
        d_err._goto_video(cmt)
    assert len(calls_err) == 1
