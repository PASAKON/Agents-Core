"""Offline unit tests for tools/bl_studio_pull.py modeled on state/cgo/bl/raw-schema/."""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import bl_studio_pull as sp  # noqa: E402

LIVE_CONTENT_URL = "https://www.tiktok.com/tiktok/creator/manage/item_list/v1/"

CONTENT_FIXTURE = {
    "status_code": 0,
    "item_list": [
        {
            "item_id": "7721748192206834965",
            "create_time": "1797859607",
            "desc": "ก่อนโอนเงินค่าคอร์ส หยุดเช็ก 3 สัญญาณนี้ก่อน #BL",
            "duration": 135613,
            "play_count": "310",
            "like_count": "5",
            "comment_count": "0",
            "share_count": "2",
            "favorite_count": "0",
            "is_limited": False,
        }
    ],
}

ANALYTICS_FIXTURE = {
    "video_info": {"aweme_id": "7721748192206834965", "video": {"duration": 135613}},
    "video_per_duration_realtime": {"value": {"value": 18.91}},
    "video_finish_rate_realtime": {"value": {"value": 0.0177}},
    "video_retention_rate_realtime": {
        "value": {
            "list": [
                {"timestamp": "0", "value": 1},
                {"timestamp": "1000", "value": 0.84},
                {"timestamp": "2000", "value": 0.74},
                {"timestamp": "3000", "value": 0.58},
                {"timestamp": "4000", "value": 0.44},
                {"timestamp": "5000", "value": 0.34},
                {"timestamp": "10000", "value": 0.24},
            ]
        }
    },
    "video_traffic_source_percent_realtime": {
        "value": {
            "value": [
                {"key": "For You", "value": 0.932},
                {"key": "Personal Profile", "value": 0.056},
                {"key": "Search", "value": 0.006},
            ]
        }
    },
    "follower_num": {"value": 2818},
    "unique_viewer_num": {"value": 67800},
}

PENALTY_CLEAN_FIXTURE = {
    "status_code": 0,
    "top_penalty_details": {
        "is_adult_group": False,
        "penalty_source": 0,
        "penalty_trigger": 0,
        "penalty_type": 0,
    },
}

PENALTY_BLOCKED_FIXTURE = {
    "status_code": 0,
    "top_penalty_details": {
        "is_adult_group": False,
        "penalty_source": 2,
        "penalty_trigger": 1,
        "penalty_type": 3,
    },
}


def test_classify_live_content_list_endpoint():
    assert sp.classify_xhr_payload(LIVE_CONTENT_URL, CONTENT_FIXTURE) == "content_list"
    assert "/tiktok/creator/manage/item_list/v1/" in sp.__doc__
    assert "/tiktok/v1/creator/item_list/" not in sp.__doc__


def test_hold_metrics_and_3s_to_5s_drop():
    parsed = sp.extract_video_analytics_from_raw(ANALYTICS_FIXTURE)
    assert parsed["hold_3s_pct"] == 58.0
    assert parsed["hold_5s_pct"] == 34.0
    assert parsed["hold_10s_pct"] == 24.0
    assert parsed["drop_3s_to_5s_pts"] == -24.0


def test_fyp_ineligibility_flags_clean_vs_penalized():
    clean_pen = sp.extract_penalty_from_raw(PENALTY_CLEAN_FIXTURE)
    assert sp.compute_fyp_flags(clean_pen, {"is_limited": False}) == {
        "fyp_ineligible": False,
        "fyp_ineligible_reason": "",
    }
    bad_pen = sp.extract_penalty_from_raw(PENALTY_BLOCKED_FIXTURE)
    flagged = sp.compute_fyp_flags(bad_pen, {"is_limited": True})
    assert flagged["fyp_ineligible"] is True
    assert "penalty:3/2/1" in flagged["fyp_ineligible_reason"]
    assert "is_limited" in flagged["fyp_ineligible_reason"]

    adult_flag = sp.compute_fyp_flags({"type": 0, "source": 0, "trigger": 0, "is_adult_group": True})
    assert adult_flag["fyp_ineligible"] is True
    assert "is_adult_group" in adult_flag["fyp_ineligible_reason"]


def test_raw_schema_replay_writes_new_csv_columns(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "content_list.json").write_text(json.dumps(CONTENT_FIXTURE), encoding="utf-8")
    (raw_dir / "video_analytics.json").write_text(json.dumps(ANALYTICS_FIXTURE), encoding="utf-8")
    (raw_dir / "penalty_details.json").write_text(json.dumps(PENALTY_BLOCKED_FIXTURE), encoding="utf-8")

    payload = sp.pull_from_raw_schema_dir(
        raw_dir,
        reference_utc=datetime(2026, 12, 25, tzinfo=timezone.utc),
        account_handle="@black_liquidity",
    )
    video = payload["videos"][0]
    assert video["hold_5s_pct"] == 34.0
    assert video["hold_10s_pct"] == 24.0
    assert video["drop_3s_to_5s_pts"] == -24.0
    assert video["fyp_ineligible"] is True

    _jp, cp = sp.write_pull_outputs(payload, out_dir=tmp_path / "out", date_str="2026-12-25")
    with cp.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["hold_5s_pct"] == "34.0"
    assert rows[0]["hold_10s_pct"] == "24.0"
    assert rows[0]["drop_3s_to_5s_pts"] == "-24.0"
    assert rows[0]["fyp_ineligible"] == "True"


def test_account_profiles_and_env_override(monkeypatch, tmp_path: Path):
    bl = sp.resolve_account_defaults("black_liquidity")
    assert bl["cdp_url"] == "http://127.0.0.1:9282"
    assert bl["lock_key"] == "home:contabo:9282"
    assert bl["handle"] == "@black_liquidity"

    monkeypatch.setenv("STUDIO_CDP_PORT_MYPASAKON", "9399")
    mpk = sp.resolve_account_defaults("mypasakon")
    assert mpk["cdp_url"] == "http://127.0.0.1:9399"
    assert mpk["lock_key"] == "home:contabo:9399"
    assert mpk["handle"] == "@mypasakon"

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "content_list.json").write_text(json.dumps(CONTENT_FIXTURE), encoding="utf-8")
    out_dir = tmp_path / "mpk-out"
    rc = sp.main([
        "--account", "mypasakon",
        "--from-raw-dir", str(raw_dir),
        "--out-dir", str(out_dir),
        "--date", "2026-12-25",
    ])
    assert rc == sp.EXIT_OK
    saved = json.loads((out_dir / "pull-2026-12-25.json").read_text(encoding="utf-8"))
    assert saved["account"] == "@mypasakon"


def test_wait_lock_queues_and_mypasakon_uses_its_own_browser_home(monkeypatch, capsys):
    from tools import bl_studio_pull as pull

    seen = {}

    def held(key, **kw):
        seen.update(key=key, **kw)
        raise pull.home_lock.HomeLockHeld(key, {"owner": "someone"})

    monkeypatch.setattr(pull.home_lock, "acquire", held)
    monkeypatch.delenv("STUDIO_CDP_URL_MYPASAKON", raising=False)
    monkeypatch.delenv("STUDIO_CDP_PORT_MYPASAKON", raising=False)
    assert pull.main(["--account", "mypasakon", "--owner", "cgo-test", "--wait-lock", "900"]) == pull.EXIT_LOCK_ERROR
    assert seen["key"] == "home:contabo:9292" and seen["wait_s"] == 900
    pull.main(["--account", "black_liquidity", "--owner", "cgo-test"])
    assert seen["key"] == "home:contabo:9282" and seen["wait_s"] == 0


def test_navigate_and_collect_waits_for_late_item_list_and_reloads_once():
    # 1. Late response arrives at 12 s (>4 s old wait): must NOT reload, must capture body
    class _FakePageLate:
        def __init__(self, browser, arrive_at_ms: int):
            self.browser = browser
            self.url = "https://www.tiktok.com/tiktokstudio/content"
            self.elapsed_ms = 0
            self.arrive_at_ms = arrive_at_ms
            self.gotos = 0
            self.reloads = 0

        def goto(self, url, **kw):
            self.gotos += 1
            self.url = url

        def reload(self, **kw):
            self.reloads += 1
            self.elapsed_ms = 0

        def evaluate(self, _js):
            return "Content"

        def locator(self, _sel):
            class _L:
                def count(self):
                    return 0
            return _L()

        def wait_for_timeout(self, ms):
            self.elapsed_ms += ms
            if self.elapsed_ms >= self.arrive_at_ms and not self.browser.captured_blobs:
                self.browser.captured_blobs.append((LIVE_CONTENT_URL, CONTENT_FIXTURE))

    b = sp.StudioCDPBrowser(pacing_s=0.0)
    b._last_nav_ts = 0.0
    b.page = _FakePageLate(b, arrive_at_ms=12_000)
    blobs = b.navigate_and_collect(sp.STUDIO_CONTENT_URL, expect_content_list=True, content_timeout_s=30.0, poll_ms=500, settle_ms=0)
    assert b.page.gotos == 1 and b.page.reloads == 0
    assert any(sp.classify_xhr_payload(u, body) == "content_list" for u, body in blobs)

    # 2. Never arrives on attempt 0 -> triggers exactly 1 reload, arrives after reload
    class _FakePageReload(_FakePageLate):
        def wait_for_timeout(self, ms):
            self.elapsed_ms += ms
            if self.reloads == 1 and self.elapsed_ms >= 2000 and not self.browser.captured_blobs:
                self.browser.captured_blobs.append((LIVE_CONTENT_URL, CONTENT_FIXTURE))

    b2 = sp.StudioCDPBrowser(pacing_s=0.0)
    b2._last_nav_ts = 0.0
    b2.page = _FakePageReload(b2, arrive_at_ms=999_999)
    blobs2 = b2.navigate_and_collect(sp.STUDIO_CONTENT_URL, expect_content_list=True, content_timeout_s=5.0, poll_ms=500, settle_ms=0, max_reloads=1)
    assert b2.page.gotos == 1 and b2.page.reloads == 1
    assert any(sp.classify_xhr_payload(u, body) == "content_list" for u, body in blobs2)


def test_empty_videos_with_followers_exits_nonzero_and_never_overwrites(monkeypatch, tmp_path: Path):
    good_file = tmp_path / "pull-2026-12-27.json"
    good_content = json.dumps({"schema_version": 2, "account": "@black_liquidity", "videos": [{"video_id": "keep_me"}]}, indent=2) + "\n"
    good_file.write_text(good_content, encoding="utf-8")

    class _FakeBrowser:
        def attach(self):
            pass

        def close(self):
            pass

        def navigate_and_collect(self, url, **kw):
            return [("https://www.tiktok.com/aweme/v2/data/insight/", {"follower_num": {"value": 2962}, "unique_viewer_num": {"value": 70839}})]

    try:
        sp.run_live_pull(
            out_dir=tmp_path,
            raw_schema_dir=tmp_path / "raw",
            account_handle="@black_liquidity",
            browser_factory=lambda: _FakeBrowser(),
            reference_utc=datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc),
        )
        raise AssertionError("expected EmptyContentList")
    except sp.EmptyContentList as exc:
        assert "followers=2962" in str(exc)
    assert good_file.read_text(encoding="utf-8") == good_content

    monkeypatch.setattr(sp.home_lock, "acquire", lambda *a, **kw: None)
    monkeypatch.setattr(sp.home_lock, "release", lambda *a, **kw: None)
    monkeypatch.setattr(sp, "run_live_pull", lambda **kw: (_ for _ in ()).throw(sp.EmptyContentList("empty")))
    rc = sp.main(["--account", "black_liquidity", "--out-dir", str(tmp_path), "--owner", "t"])
    assert rc == sp.EXIT_ERROR
    assert good_file.read_text(encoding="utf-8") == good_content


def test_empty_videos_with_missing_overview_also_refuses_overwrite(tmp_path: Path):
    good_file = tmp_path / "pull-2026-12-28.json"
    good_content = json.dumps({"schema_version": 2, "account": "@mypasakon", "videos": [{"video_id": "keep_mpk"}]}, indent=2) + "\n"
    good_file.write_text(good_content, encoding="utf-8")

    class _FakeEmptyBrowser:
        def attach(self):
            pass

        def close(self):
            pass

        def navigate_and_collect(self, url, **kw):
            return []

    try:
        sp.run_live_pull(
            out_dir=tmp_path,
            raw_schema_dir=tmp_path / "raw",
            account_handle="@mypasakon",
            browser_factory=lambda: _FakeEmptyBrowser(),
            reference_utc=datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc),
        )
        raise AssertionError("expected EmptyContentList when account_overview is missing")
    except sp.EmptyContentList as exc:
        assert "unknown" in str(exc)
    assert good_file.read_text(encoding="utf-8") == good_content


def test_callbacks_never_call_cdp_send_and_keep_req_id_until_success(monkeypatch):
    cdp_calls = []

    class _FakeCDP:
        def __init__(self):
            self.fail_first = True

        def send(self, method, params=None):
            cdp_calls.append((method, params))
            if self.fail_first:
                self.fail_first = False
                raise RuntimeError("transient error")
            return {"body": json.dumps(CONTENT_FIXTURE), "base64Encoded": False}

    b = sp.StudioCDPBrowser(pacing_s=0.0)
    b.cdp = _FakeCDP()
    b._on_response_received({
        "requestId": "r1",
        "type": "XHR",
        "response": {"url": LIVE_CONTENT_URL + "?msToken=SECRET", "mimeType": "application/json"},
    })
    b._on_loading_finished({"requestId": "r1"})
    # ZERO cdp.send calls inside callbacks, and req_id is still queued
    assert cdp_calls == []
    assert "r1" in b._pending_requests and "r1" in b._finished_requests

    # First main-fiber drain hits transient error -> req_id MUST NOT be dropped
    b._drain_pending_bodies(only_finished=True)
    assert "r1" in b._pending_requests and "r1" in b._finished_requests
    assert b.captured_blobs == []

    # Second main-fiber drain succeeds -> body captured & req_id popped
    b._drain_pending_bodies(only_finished=True)
    assert "r1" not in b._pending_requests and "r1" not in b._finished_requests
    assert len(b.captured_blobs) == 1
    assert "SECRET" not in b.captured_blobs[0][0]


def test_no_pw_response_hook_and_skips_streaming_hosts_and_drops_evicted():
    class _FakePermCDP:
        def send(self, method, params=None):
            raise RuntimeError("No resource with given identifier found")

    b = sp.StudioCDPBrowser(pacing_s=0.0)
    b.cdp = _FakePermCDP()
    assert not hasattr(b, "_pw_responses")
    assert not hasattr(b, "_on_pw_response")
    assert not hasattr(b, "_drain_pw_responses")

    # Streaming / comet / telemetry / SSE responses must be ignored completely
    for bad_id, bad_url, bad_mime in (
        ("s1", "https://webcast.tiktok.com/webcast/im/fetch/", "application/json"),
        ("s2", "https://frontier.tiktok.com/ws/v2/", "application/json"),
        ("s3", "https://www.tiktok.com/comet/stream/", "application/json"),
        ("s4", "https://mon-va.tiktok.com/monitor_browser/collect/batch/", "application/json"),
        ("s5", "https://www.tiktok.com/api/live/events/", "text/event-stream"),
    ):
        b._on_response_received({
            "requestId": bad_id,
            "type": "Fetch",
            "response": {"url": bad_url, "mimeType": bad_mime},
        })
    assert b._pending_requests == {}

    # Normal target JSON API is queued, and evicted CDP error drops it cleanly
    b._on_response_received({
        "requestId": "evicted",
        "type": "XHR",
        "response": {"url": LIVE_CONTENT_URL + "?verifyFp=TOK", "mimeType": "application/json"},
    })
    b._on_loading_finished({"requestId": "evicted"})
    b._drain_pending_bodies(only_finished=True)
    assert "evicted" not in b._pending_requests
    assert "evicted" not in b._finished_requests


def test_attach_does_not_hook_pw_response_event(monkeypatch):
    events_hooked = []

    class _FakePage:
        def set_default_timeout(self, ms):
            events_hooked.append(("timeout", ms))

        def on(self, evt, _cb):
            events_hooked.append(("page.on", evt))

        def close(self):
            pass

    class _FakeCDP:
        def send(self, method, params=None):
            return {}

        def on(self, evt, _cb):
            events_hooked.append(("cdp.on", evt))

        def detach(self):
            pass

    class _FakeCtx:
        def new_page(self):
            return _FakePage()

        def new_cdp_session(self, _page):
            return _FakeCDP()

    class _FakeBrowser:
        contexts = [_FakeCtx()]

    class _FakePW:
        class chromium:
            @staticmethod
            def connect_over_cdp(_url, timeout=0):
                return _FakeBrowser()

        def stop(self):
            pass

    class _FakeCM:
        def start(self):
            return _FakePW()

    import sys
    import types

    fake_pw = types.ModuleType("playwright")
    fake_sync = types.ModuleType("playwright.sync_api")
    fake_sync.sync_playwright = lambda: _FakeCM()
    fake_pw.sync_api = fake_sync
    monkeypatch.setitem(sys.modules, "playwright", fake_pw)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync)

    b = sp.StudioCDPBrowser(pacing_s=0.0)
    b.attach()
    try:
        assert ("page.on", "response") not in events_hooked
        assert ("cdp.on", "Network.responseReceived") in events_hooked
        assert ("cdp.on", "Network.loadingFinished") in events_hooked
        assert ("timeout", 30_000) in events_hooked
    finally:
        b.close()


def test_run_live_pull_logs_progress_to_stderr_and_respects_loop_cap(tmp_path: Path, capsys):
    content_two = {
        "status_code": 0,
        "item_list": [
            {"item_id": "111", "create_time": "1797859607", "desc": "a", "duration": 10000, "play_count": "1"},
            {"item_id": "222", "create_time": "1797859607", "desc": "b", "duration": 10000, "play_count": "2"},
        ],
    }

    class _FakeBrowser:
        def __init__(self):
            self.navs = []

        def attach(self):
            pass

        def close(self):
            pass

        def navigate_and_collect(self, url, **kw):
            self.navs.append(url)
            if url == sp.STUDIO_CONTENT_URL:
                return [(LIVE_CONTENT_URL, content_two)]
            return []

    fb = _FakeBrowser()
    sp.run_live_pull(
        out_dir=tmp_path,
        raw_schema_dir=tmp_path / "raw",
        account_handle="@black_liquidity",
        browser_factory=lambda: fb,
        reference_utc=datetime(2026, 12, 25, tzinfo=timezone.utc),
    )
    err = capsys.readouterr().err
    assert "[studio] account=@black_liquidity content_rows=2 within_30d=2" in err
    assert "[studio] video 1/2 id=111" in err
    assert "[studio] video 2/2 id=222" in err

    # Verify loop cap stops per-video queries cleanly
    fb2 = _FakeBrowser()
    orig_monotonic = sp.time.monotonic
    ticks = iter([100.0, 100.0, 120.0])
    sp.time.monotonic = lambda: next(ticks)
    try:
        sp.run_live_pull(
            out_dir=tmp_path,
            raw_schema_dir=tmp_path / "raw2",
            account_handle="@black_liquidity",
            max_loop_s=10.0,
            browser_factory=lambda: fb2,
            reference_utc=datetime(2026, 12, 25, tzinfo=timezone.utc),
        )
    finally:
        sp.time.monotonic = orig_monotonic
    err2 = capsys.readouterr().err
    assert "[studio] video 1/2 id=111" in err2
    assert "[studio] video 2/2" not in err2
    assert "loop cap reached after 1/2" in err2


def test_connect_over_cdp_retries_once_on_timeout_with_45s(monkeypatch):
    calls = []
    monkeypatch.setattr(sp.time, "sleep", lambda _s: None)

    class _FakeChromium:
        def connect_over_cdp(self, url, timeout=0):
            calls.append((url, timeout))
            if len(calls) == 1:
                raise TimeoutError("Timeout 45000ms exceeded")
            return object()

    b = sp.StudioCDPBrowser(cdp_url="http://127.0.0.1:9292", pacing_s=0.0)
    b._pw = type("_PW", (), {"chromium": _FakeChromium()})()
    res = b._connect_cdp_with_retry()
    assert res is not None
    assert calls == [("http://127.0.0.1:9292", 45_000), ("http://127.0.0.1:9292", 45_000)]


def test_ssr_embedded_fallback_and_sanitized_empty_diagnostics(tmp_path: Path):
    # 1. Embedded SSR JSON fallback finds content_list when XHR is empty
    class _FakeSSRPage:
        url = "https://www.tiktok.com/tiktokstudio/content?msToken=NOPE"

        def evaluate(self, _js):
            return [{"tag": "universal", "text": json.dumps({"__DEFAULT_SCOPE__": {"creator": CONTENT_FIXTURE}})}]

    b = sp.StudioCDPBrowser(pacing_s=0.0)
    b.page = _FakeSSRPage()
    found = b._extract_embedded_content_blobs()
    assert len(found) == 1
    assert "NOPE" not in found[0][0]
    assert sp.classify_xhr_payload(found[0][0], found[0][1]) == "content_list"

    # 2. EmptyContentList message includes sanitized final_url and content_xhrs (no tokens)
    class _FakeDiagBrowser:
        last_content_url = "https://www.tiktok.com/tiktokstudio/content"
        last_content_blobs = [("https://www.tiktok.com/api/foo/?msToken=SECRET123", {"status_code": 0, "data": {}})]

        def attach(self):
            pass

        def close(self):
            pass

        def navigate_and_collect(self, url, **kw):
            return list(self.last_content_blobs)

    try:
        sp.run_live_pull(
            out_dir=tmp_path,
            raw_schema_dir=tmp_path / "raw",
            account_handle="@black_liquidity",
            browser_factory=lambda: _FakeDiagBrowser(),
            reference_utc=datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc),
        )
        raise AssertionError("expected EmptyContentList")
    except sp.EmptyContentList as exc:
        msg = str(exc)
        assert "final_url=https://www.tiktok.com/tiktokstudio/content" in msg
        assert "content_xhrs=" in msg
        assert "data" in msg and "status_code" in msg
        assert "SECRET123" not in msg


def test_account_window_total_views_not_poisoned_by_top_clip_views(tmp_path: Path):
    # Regression for AUDIT-283133-IMPL:
    # Real pulls on 2026-12-29 stored the first/top clip's `realtime_total_video_views`
    # (BL: 122, MPK: 278) in `account_window.total_views` instead of the 30d sums
    # (BL: 156428, MPK: 90321).
    cases = [
        ("@black_liquidity", 122, 156_428),
        ("@mypasakon", 278, 90_321),
    ]
    ref = datetime(2026, 12, 29, 2, 0, tzinfo=timezone.utc)
    ts_recent = str(int(datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc).timestamp()))

    for idx, (handle, top_clip_views, total_30d) in enumerate(cases):
        case_raw = tmp_path / f"raw_{idx}"
        case_raw.mkdir()
        content = {
            "status_code": 0,
            "item_list": [
                {
                    "item_id": "1001",
                    "create_time": ts_recent,
                    "desc": "top clip",
                    "duration": 60000,
                    "play_count": str(top_clip_views),
                },
                {
                    "item_id": "1002",
                    "create_time": ts_recent,
                    "desc": "other 30d clips",
                    "duration": 60000,
                    "play_count": str(total_30d - top_clip_views),
                },
            ],
        }
        va = dict(
            ANALYTICS_FIXTURE,
            video_info={"aweme_id": "1001", "video": {"duration": 60000}},
            realtime_total_video_views={"value": top_clip_views},
        )
        (case_raw / "content_list.json").write_text(json.dumps(content), encoding="utf-8")
        (case_raw / "video_analytics.json").write_text(json.dumps(va), encoding="utf-8")

        # Direct call on a per-video blob must ignore per-video view keys.
        parsed_ov = sp.extract_account_overview_from_raw(va)
        assert parsed_ov["total_views"] is None
        assert parsed_ov["follower_num"] == 2818
        assert parsed_ov["unique_viewer_num"] == 67800

        # Replay path must compute account_window.total_views == 30d sum, not top clip.
        payload = sp.pull_from_raw_schema_dir(case_raw, reference_utc=ref, account_handle=handle)
        assert payload["account_window"]["total_views"] == total_30d
        assert payload["account_window"]["total_views_from_30d_videos"] == total_30d
        assert payload["account_window"]["follower_num"] == 2818
        assert payload["account_window"]["unique_viewer_num"] == 67800

        # Genuine account-only overview (no per-video keys) still keeps total_views.
        real_ov = sp.extract_account_overview_from_raw(
            {"follower_num": {"value": 2977}, "total_views": {"value": total_30d}}
        )
        assert real_ov["total_views"] == total_30d

        # Live pull path with per-video insight blob must also keep total_views == 30d sum.
        class _FakeLiveBrowser:
            last_content_url = LIVE_CONTENT_URL

            def attach(self):
                pass

            def close(self):
                pass

            def navigate_and_collect(self, url, **kw):
                if "content" in url:
                    return [(LIVE_CONTENT_URL, content)]
                if "/1001" in url:
                    return [("https://www.tiktok.com/aweme/v2/data/insight/", va)]
                return []

        live_payload, _jp, _cp = sp.run_live_pull(
            out_dir=tmp_path / f"out_{idx}",
            raw_schema_dir=tmp_path / f"live_raw_{idx}",
            account_handle=handle,
            browser_factory=lambda: _FakeLiveBrowser(),
            reference_utc=ref,
        )
        assert live_payload["account_window"]["total_views"] == total_30d
        assert live_payload["account_window"]["total_views_from_30d_videos"] == total_30d



def test_verification_marker_ignores_a_clip_caption_but_keeps_real_walls() -> None:
    from tools.bl_studio_pull import has_verification_marker

    assert not has_verification_marker("สำหรับคนที่มีบัญชี XM อยู่แล้ว ไม่ต้องสมัครหรือยืนยันตัวตนใหม่")
    for wall in ("ยืนยันตัวตนเพื่อดำเนินการต่อ", "ลากตัวเลื่อนเพื่อต่อภาพ", "Verify to continue", "Drag the slider"):
        assert has_verification_marker(wall)
