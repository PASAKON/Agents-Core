"""Offline unit tests for tools/dm_test_pipe.py (V1, CEO Q-20270101-0928-9976).

100% synthetic handles, messages, and configs (zero real account names or PII).
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import dm_test_pipe as pipe  # noqa: E402
from tools.bl_dm import browser as dm_browser  # noqa: E402


@dataclass
class _Msg:
    side: str
    text: str


@dataclass
class _ThreadState:
    exists: bool
    messages: list[_Msg]


def _make_viewer_cfg(tmp_path: Path, mode: int = 0o600) -> Path:
    p = tmp_path / "viewer.json"
    p.write_text(json.dumps({"viewer_handle": "synth_test_viewer"}), encoding="utf-8")
    os.chmod(p, mode)
    return p


def _make_state_dir(tmp_path: Path, approval: str = "Q-20270101-0928-9976") -> Path:
    sd = tmp_path / "state"
    sd.mkdir(parents=True, exist_ok=True)
    if approval:
        (sd / "LIVE_APPROVED").write_text(approval, encoding="utf-8")
    return sd


def _make_keywords_yaml(tmp_path: Path) -> Path:
    p = tmp_path / "tiktok-keywords.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "unique_clip_keywords": [
                    {
                        "channel": "black_liquidity",
                        "clip_id": "BL-1",
                        "keyword": "สเปรด01",
                        "intent": "rebate",
                        "route": "rebate",
                        "dm_reply": ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"],
                    },
                    {
                        "channel": "mypasakon",
                        "clip_id": "MPK-1",
                        "keyword": "อินดี้01",
                        "intent": "value_magnet",
                        "route": "mpk_wave1_stack",
                        "dm_reply": ["คำตอบเอ็มพีเคหนึ่ง", "คำตอบเอ็มพีเคสอง"],
                    },
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return p


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def sleep(self, secs: float) -> None:
        self.t += max(0.0, secs)


class _FakeBrowser:
    def __init__(self, *, polls: list[Any], send_status: str = "sent", sent_parts: int = 1, notice: str | None = None,
                 guard_exc: Exception | None = None, capture: dict[str, Any] | None = None, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self._polls = list(polls)
        self._poll_i = 0
        self._send_status = send_status
        self._sent_parts = sent_parts
        self._notice = notice
        self._guard_exc = guard_exc
        self.capture = capture if capture is not None else {}
        self.capture["init_kwargs"] = kwargs
        self.capture["closed"] = False
        self.capture["send_calls"] = 0

    def _guard_page(self) -> None:
        if self._guard_exc is not None:
            raise self._guard_exc

    def limit_notice(self) -> str | None:
        return self._notice

    def read_thread(self, handle: str) -> _ThreadState:
        self.capture.setdefault("read_handles", []).append(handle)
        idx = min(self._poll_i, len(self._polls) - 1)
        item = self._polls[idx]
        self._poll_i += 1
        if isinstance(item, Exception):
            raise item
        return item

    def send_dm(self, handle: str, text: str, **kwargs: Any) -> dict[str, Any]:
        self.capture["send_calls"] += 1
        self.capture["sent_to"] = handle
        self.capture["sent_text"] = text
        self.capture["send_kwargs"] = kwargs
        return {"status": self._send_status, "sent_parts": self._sent_parts}

    def close(self) -> None:
        self.capture["closed"] = True


def test_refuses_bad_target_and_bad_port_before_browser(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    sd = _make_state_dir(tmp_path)
    opened = {"called": False}

    def _boom(**_kw: Any):
        opened["called"] = True
        raise AssertionError("browser must never open")

    for bad_target in ("random_user", "@other", "tiktok_testviewer", ""):
        with pytest.raises(pipe.TargetRefused):
            pipe.run_send(channel=bad_target, text="สเปรด01", live=True, viewer_config=cfg, state_dir=sd,
                          env={"BL_DM_LIVE": "1"}, browser_factory=_boom)

    for bad_kw in (
        {"cdp_url": "http://127.0.0.1:9282"},
        {"cdp_url": "http://127.0.0.1:9292"},
        {"cdp_url": "http://example.com:9273"},
        {"cdp_port": 9282},
        {"home_lock_key": "home:contabo:9282"},
    ):
        with pytest.raises(pipe.SourcePortRefused):
            pipe.run_send(channel="black_liquidity", text="สเปรด01", live=True, viewer_config=cfg, state_dir=sd,
                          env={"BL_DM_LIVE": "1"}, browser_factory=_boom, **bad_kw)

    assert opened["called"] is False


def test_viewer_config_enforces_0600_and_never_leaks_handle(tmp_path: Path) -> None:
    cfg_bad = _make_viewer_cfg(tmp_path, mode=0o644)
    with pytest.raises(pipe.ViewerConfigError, match="0600"):
        pipe.load_viewer_handle(cfg_bad)

    link = tmp_path / "link.json"
    link.symlink_to(_make_viewer_cfg(tmp_path / "sub" if False else tmp_path, mode=0o600))
    with pytest.raises(pipe.ViewerConfigError, match="non-symlink"):
        pipe.load_viewer_handle(link)

    cfg_ok = tmp_path / "ok_viewer.json"
    cfg_ok.write_text(json.dumps({"viewer_handle": "synth_secret_acct"}), encoding="utf-8")
    os.chmod(cfg_ok, 0o600)
    kw = _make_keywords_yaml(tmp_path)
    rc, out = pipe.run_send(
        channel="black_liquidity", text="สเปรด01", live=False, viewer_config=cfg_ok, keywords_yaml=kw
    )
    assert rc == 0 and out["mode"] == "dry_run"
    assert "synth_secret_acct" not in json.dumps(out, ensure_ascii=False)
    assert out["expected_dm_reply"] == ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"]


def test_pacing_45s_gap_and_20_per_hour_cap(tmp_path: Path) -> None:
    sd = _make_state_dir(tmp_path)
    t0 = 1_700_000_000.0
    ok, _, _ = pipe.check_pacing(sd, now_ts=t0)
    assert ok is True

    pipe.record_send(sd, target_channel="black_liquidity", text="m0", status="sent", now_ts=t0)
    ok_gap, reason_gap, wait_s = pipe.check_pacing(sd, now_ts=t0 + 44.0)
    assert ok_gap is False and "45s" in reason_gap and wait_s == 1.0

    ok_after, _, _ = pipe.check_pacing(sd, now_ts=t0 + 45.0)
    assert ok_after is True

    # Fill 20 sends inside one hour, 60s apart (19 more after t0).
    for i in range(1, 20):
        pipe.record_send(sd, target_channel="black_liquidity", text=f"m{i}", status="sent", now_ts=t0 + i * 60.0)
    ok_hr, reason_hr, _ = pipe.check_pacing(sd, now_ts=t0 + 25 * 60.0)
    assert ok_hr is False and "20_per_hour" in reason_hr


def test_live_send_waits_for_all_bubbles_until_settled_and_compares(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    sd = _make_state_dir(tmp_path)
    kw = _make_keywords_yaml(tmp_path)
    clk = _FakeClock()
    cap: dict[str, Any] = {}
    polls = [
        _ThreadState(True, []),  # pre-send snapshot
        _ThreadState(True, [_Msg("self", "สเปรด01")]),
        _ThreadState(True, [_Msg("self", "สเปรด01"), _Msg("peer", "บับเบิลหนึ่งครับ")]),
        _ThreadState(True, [_Msg("self", "สเปรด01"), _Msg("peer", "บับเบิลหนึ่งครับ"), _Msg("peer", "บับเบิลสองครับ")]),
        _ThreadState(True, [_Msg("self", "สเปรด01"), _Msg("peer", "บับเบิลหนึ่งครับ"), _Msg("peer", "บับเบิลสองครับ")]),
        _ThreadState(True, [_Msg("self", "สเปรด01"), _Msg("peer", "บับเบิลหนึ่งครับ"), _Msg("peer", "บับเบิลสองครับ")]),
        _ThreadState(True, [_Msg("self", "สเปรด01"), _Msg("peer", "บับเบิลหนึ่งครับ"), _Msg("peer", "บับเบิลสองครับ")]),
        _ThreadState(True, [_Msg("self", "สเปรด01"), _Msg("peer", "บับเบิลหนึ่งครับ"), _Msg("peer", "บับเบิลสองครับ")]),
    ]

    rc, out = pipe.run_send(
        channel="black_liquidity",
        text="สเปรด01",
        live=True,
        viewer_config=cfg,
        state_dir=sd,
        keywords_yaml=kw,
        env={"BL_DM_LIVE": "1"},
        wait_timeout_s=120.0,
        settle_s=12.0,
        poll_s=4.0,
        sleep_fn=clk.sleep,
        monotonic_fn=clk.now,
        now_fn=clk.now,
        browser_factory=lambda **kw_args: _FakeBrowser(polls=polls, capture=cap, **kw_args),
    )
    assert rc == pipe.EXIT_OK
    assert cap["init_kwargs"]["home_lock_key"] == "home:contabo:9273"
    assert cap["init_kwargs"]["cdp_url"] == "http://127.0.0.1:9273"
    assert cap["closed"] is True
    assert out["reply_bubbles"] == ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"]
    assert out["comparison"]["passed"] is True
    assert out["elapsed_s"] >= 12.0

    # Immediate second send is blocked by 45s pacing before browser opens.
    with pytest.raises(pipe.PacingRefused):
        pipe.run_send(
            channel="black_liquidity", text="สเปรด01", live=True, viewer_config=cfg, state_dir=sd,
            keywords_yaml=kw, env={"BL_DM_LIVE": "1"}, now_fn=lambda: clk.now(),
            browser_factory=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not open")),
        )


def test_captcha_and_rate_limit_stop_immediately_exit_4(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    sd = _make_state_dir(tmp_path)
    kw = _make_keywords_yaml(tmp_path)
    cap: dict[str, Any] = {}

    rc_cap, out_cap = pipe.run_send(
        channel="mypasakon",
        text="อินดี้01",
        live=True,
        viewer_config=cfg,
        state_dir=sd,
        keywords_yaml=kw,
        env={"BL_DM_LIVE": "1"},
        browser_factory=lambda **kw_args: _FakeBrowser(
            polls=[dm_browser.VerificationWall("captcha")], capture=cap, **kw_args
        ),
    )
    assert rc_cap == pipe.EXIT_STOPPED_WARNING
    assert cap["send_calls"] == 0 and cap["closed"] is True
    assert "captcha_or_warning" in out_cap["stopped_reason"]

    rc_lim, out_lim = pipe.run_send(
        channel="mypasakon",
        text="อินดี้01",
        live=True,
        viewer_config=cfg,
        state_dir=sd,
        keywords_yaml=kw,
        env={"BL_DM_LIVE": "1"},
        browser_factory=lambda **kw_args: _FakeBrowser(
            polls=[_ThreadState(True, [])], notice="slow down", **kw_args
        ),
    )
    assert rc_lim == pipe.EXIT_STOPPED_WARNING
    assert "captcha_or_warning" in out_lim["stopped_reason"]


def test_compare_flags_missing_bubble_and_brand_leak() -> None:
    miss = pipe.compare_replies(["บับเบิลหนึ่งครับ"], ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"], target_channel="black_liquidity")
    assert miss["passed"] is False and miss["missing_bubbles"] == ["บับเบิลสองครับ"]

    leak = pipe.compare_replies(["ไปถาม @mypasakon ได้เลย"], ["ไปถาม @mypasakon ได้เลย"], target_channel="black_liquidity")
    assert leak["passed"] is False and leak["reason"].startswith("brand_leak:")
