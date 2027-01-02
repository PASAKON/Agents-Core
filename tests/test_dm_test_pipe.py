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
from unittest.mock import patch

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


def _make_viewer_cfg(tmp_path: Path, handle: str = "synth_test_viewer", mode: int = 0o600) -> Path:
    p = tmp_path / "viewer.json"
    p.write_text(json.dumps({"viewer_handle": handle}), encoding="utf-8")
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
    def __init__(
        self,
        *,
        polls: list[Any],
        send_status: str = "sent",
        sent_parts: int = 1,
        send_exc: Exception | None = None,
        notice: str | None = None,
        guard_exc: Exception | None = None,
        capture: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self.kwargs = kwargs
        self._polls = list(polls)
        self._poll_i = 0
        self._send_status = send_status
        self._sent_parts = sent_parts
        self._send_exc = send_exc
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
        if self._send_exc is not None:
            raise self._send_exc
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


def test_viewer_config_enforces_0600_no_symlink_and_not_org_channel(tmp_path: Path) -> None:
    cfg_bad = _make_viewer_cfg(tmp_path, mode=0o644)
    with pytest.raises(pipe.ViewerConfigError, match="0600"):
        pipe.load_viewer_handle(cfg_bad)

    real_ok = tmp_path / "ok.json"
    real_ok.write_text(json.dumps({"viewer_handle": "synth_secret_acct"}), encoding="utf-8")
    os.chmod(real_ok, 0o600)
    link = tmp_path / "link.json"
    link.symlink_to(real_ok)
    with pytest.raises(pipe.ViewerConfigError, match="non-symlink"):
        pipe.load_viewer_handle(link)

    cfg_org = tmp_path / "org.json"
    cfg_org.write_text(json.dumps({"viewer_handle": "black_liquidity"}), encoding="utf-8")
    os.chmod(cfg_org, 0o600)
    with pytest.raises(pipe.ViewerConfigError, match="org channel"):
        pipe.load_viewer_handle(cfg_org)

    kw = _make_keywords_yaml(tmp_path)
    rc, out = pipe.run_send(
        channel="black_liquidity", text="สเปรด01", live=False, viewer_config=real_ok, keywords_yaml=kw
    )
    assert rc == 0 and out["mode"] == "dry_run"
    assert "synth_secret_acct" not in json.dumps(out, ensure_ascii=False)
    assert out["expected_dm_reply"] == ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"]


def test_item1_attempt_recorded_before_send_dm_and_corrupt_log_fails_closed(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    sd = _make_state_dir(tmp_path)
    kw = _make_keywords_yaml(tmp_path)
    clk = _FakeClock()

    # Even when send_dm raises (click happened, confirm failed), attempt is already logged so retry inside 45s refuses.
    with pytest.raises(dm_browser.StepFailed):
        pipe.run_send(
            channel="black_liquidity",
            text="สเปรด01",
            live=True,
            viewer_config=cfg,
            state_dir=sd,
            keywords_yaml=kw,
            env={"BL_DM_LIVE": "1"},
            viewer_handle_reader=lambda _b: "synth_test_viewer",
            now_fn=clk.now,
            monotonic_fn=clk.now,
            browser_factory=lambda **kw_args: _FakeBrowser(
                polls=[_ThreadState(True, [])],
                send_exc=dm_browser.StepFailed("confirm_failed"),
                **kw_args,
            ),
        )
    rows = [json.loads(ln) for ln in (sd / "send_log.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [r["event"] for r in rows] == ["attempt", "result"]
    assert rows[0]["status"] == "attempt"
    assert rows[1]["status"] == "error:StepFailed"
    # Result row does NOT count as a second send (only 1 attempt counted toward 20/hr).
    assert len(pipe._read_attempt_timestamps_strict(sd / "send_log.jsonl")) == 1

    # Immediate retry inside 45s is blocked.
    ok_gap, reason_gap, _ = pipe.check_pacing(sd, now_ts=clk.now() + 10.0)
    assert ok_gap is False and reason_gap == "min_gap_45s"
    with pytest.raises(pipe.PacingRefused, match="min_gap_45s"):
        pipe.run_send(
            channel="black_liquidity", text="สเปรด01", live=True, viewer_config=cfg, state_dir=sd,
            keywords_yaml=kw, env={"BL_DM_LIVE": "1"}, now_fn=lambda: clk.now() + 10.0,
            browser_factory=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not open")),
        )

    # Corrupt line in send_log.jsonl MUST fail closed, never be skipped.
    (sd / "send_log.jsonl").write_text("{not valid json\n", encoding="utf-8")
    with pytest.raises(pipe.PacingRefused, match="corrupt"):
        pipe.check_pacing(sd, now_ts=clk.now() + 3600.0)


def test_item2_captcha_signed_out_and_limit_write_sticky_stopped_latch(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    kw = _make_keywords_yaml(tmp_path)

    for idx, (label, exc_or_notice) in enumerate((
        ("captcha", {"polls": [dm_browser.VerificationWall("captcha")]}),
        ("signed_out", {"polls": [dm_browser.SignedOut("login")]}),
        ("limit", {"polls": [_ThreadState(True, [])], "notice": "slow down"}),
    )):
        sd = _make_state_dir(tmp_path / label)
        cap: dict[str, Any] = {}
        rc, out = pipe.run_send(
            channel="mypasakon",
            text="อินดี้01",
            live=True,
            viewer_config=cfg,
            state_dir=sd,
            keywords_yaml=kw,
            env={"BL_DM_LIVE": "1"},
            viewer_handle_reader=lambda _b: "synth_test_viewer",
            browser_factory=lambda kw_args_map=exc_or_notice, cap_ref=cap, **kw_args: _FakeBrowser(
                capture=cap_ref, **kw_args_map, **kw_args
            ),
        )
        assert rc == pipe.EXIT_STOPPED_WARNING, f"case {idx} ({label}) failed"
        assert cap["send_calls"] == 0 and cap["closed"] is True
        stopped = sd / "STOPPED"
        assert stopped.is_file()
        assert "synth_test_viewer" not in stopped.read_text(encoding="utf-8")

        # Every later --live run refuses with StoppedLatchRefused (exit 2) until human deletes STOPPED.
        with pytest.raises(pipe.StoppedLatchRefused):
            pipe.run_send(
                channel="mypasakon",
                text="อินดี้01",
                live=True,
                viewer_config=cfg,
                state_dir=sd,
                keywords_yaml=kw,
                env={"BL_DM_LIVE": "1"},
                viewer_handle_reader=lambda _b: "synth_test_viewer",
                browser_factory=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not open")),
            )


def test_item3_verify_signed_in_account_matches_viewer_and_never_prints_handle(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path, handle="synth_secret_viewer")
    sd = _make_state_dir(tmp_path)
    kw = _make_keywords_yaml(tmp_path)

    for bad_handle in ("", "black_liquidity", "mypasakon", "someone_else"):
        cap: dict[str, Any] = {}
        with pytest.raises(pipe.SignedInAccountRefused) as exc_info:
            pipe.run_send(
                channel="black_liquidity",
                text="สเปรด01",
                live=True,
                viewer_config=cfg,
                state_dir=sd,
                keywords_yaml=kw,
                env={"BL_DM_LIVE": "1"},
                viewer_handle_reader=lambda _b, h=bad_handle: h,
                browser_factory=lambda cap_ref=cap, **kw_args: _FakeBrowser(
                    polls=[_ThreadState(True, [])], capture=cap_ref, **kw_args
                ),
            )
        msg = str(exc_info.value)
        assert "synth_secret_viewer" not in msg
        assert bad_handle not in msg or bad_handle == ""
        assert cap["send_calls"] == 0 and cap["closed"] is True


def test_item4_cli_forbids_override_flags_and_hides_tracebacks_or_urls(capsys) -> None:
    parser = pipe.build_parser()
    for flag in ("--cdp-url", "--cdp-port", "--home-lock-key", "--viewer-config", "--state-dir", "--keywords-yaml"):
        with pytest.raises(SystemExit):
            parser.parse_args(["send", "--channel", "black_liquidity", "--text", "hi", flag, "x"])

    # StepFailed / DmRefused / LiveGateBlocked return JSON with type name ONLY (no URL or handle).
    for exc, want_rc in (
        (dm_browser.StepFailed("https://www.tiktok.com/@secret_handle failed"), pipe.EXIT_FAILED),
        (dm_browser.DmRefused("refused", "@secret_handle"), pipe.EXIT_REFUSED),
        (dm_browser.LiveGateBlocked("secret_handle"), pipe.EXIT_REFUSED),
    ):
        with patch.object(pipe, "run_send", side_effect=exc):
            rc = pipe.main(["send", "--channel", "black_liquidity", "--text", "hi"])
        body = json.loads(capsys.readouterr().out)
        assert rc == want_rc
        want_body = {"error": "DmRefused", "kind": exc.kind} if isinstance(exc, dm_browser.DmRefused) else {"error": type(exc).__name__}
        assert body == want_body
        assert "secret_handle" not in json.dumps(body)


def test_item5_compare_detects_missing_extra_wrong_order_and_brand_leak() -> None:
    ok = pipe.compare_replies(["A", "B"], ["A", "B"], target_channel="black_liquidity")
    assert (ok["passed"], ok["missing_bubbles"], ok["extra_bubbles"], ok["wrong_order"]) == (True, [], [], False)

    miss = pipe.compare_replies(["A"], ["A", "B"], target_channel="black_liquidity")
    assert miss["passed"] is False and miss["missing_bubbles"] == ["B"]

    extra = pipe.compare_replies(["A", "B", "A"], ["A", "B"], target_channel="black_liquidity")
    assert extra["passed"] is False and extra["extra_bubbles"] == ["A"] and "extra_bubbles" in extra["reason"]

    swap = pipe.compare_replies(["B", "A"], ["A", "B"], target_channel="black_liquidity")
    assert swap["passed"] is False and swap["wrong_order"] is True and "wrong_order" in swap["reason"]

    leak = pipe.compare_replies(["ไปถาม @mypasakon ได้เลย"], ["ไปถาม @mypasakon ได้เลย"], target_channel="black_liquidity")
    assert leak["passed"] is False and leak["reason"].startswith("brand_leak:")


def test_live_send_waits_for_all_bubbles_and_enforces_20_per_hour(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    sd = _make_state_dir(tmp_path)
    kw = _make_keywords_yaml(tmp_path)
    clk = _FakeClock()
    cap: dict[str, Any] = {}
    polls = [
        _ThreadState(True, []),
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
        viewer_handle_reader=lambda _b: "synth_test_viewer",
        wait_timeout_s=120.0,
        settle_s=12.0,
        poll_s=4.0,
        sleep_fn=clk.sleep,
        monotonic_fn=clk.now,
        now_fn=clk.now,
        browser_factory=lambda **kw_args: _FakeBrowser(polls=polls, capture=cap, **kw_args),
    )
    assert rc == pipe.EXIT_OK and out["comparison"]["passed"] is True and cap["closed"] is True
    assert out["reply_bubbles"] == ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"]
    assert out["first_bubble_s"] == 4.0

    # Per-channel default wait timeouts and 20s poll interval (CTO 2027-01-01).
    _, bl_dry = pipe.run_send(channel="black_liquidity", text="สเปรด01", live=False, viewer_config=cfg, keywords_yaml=kw)
    _, mpk_dry = pipe.run_send(channel="mypasakon", text="อินดี้01", live=False, viewer_config=cfg, keywords_yaml=kw)
    assert bl_dry["wait_timeout_s"] == 1200.0 and bl_dry["poll_s"] == 20.0
    assert mpk_dry["wait_timeout_s"] == 2700.0 and mpk_dry["poll_s"] == 20.0

    # Fill 19 more attempts (total 20 in rolling hour) -> 21st refuses.
    for i in range(1, 20):
        pipe.record_attempt(sd, target_channel="black_liquidity", text=f"m{i}", now_ts=clk.now() + i * 60.0)
    ok_hr, reason_hr, _ = pipe.check_pacing(sd, now_ts=clk.now() + 25 * 60.0)
    assert ok_hr is False and "20_per_hour" in reason_hr


def test_run_send_fast_fails_before_recording_attempt_and_sanitizes_stage(tmp_path: Path, capsys) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    kw = _make_keywords_yaml(tmp_path)

    for label, before_st, want_kind, want_stage in (
        (
            "unreadable_msg_btn",
            dm_browser.ThreadState(handle="black_liquidity", exists=None, detail="StepFailed:page_slow_msg_btn"),
            "unreadable",
            "page_slow_msg_btn",
        ),
        (
            "refused_blocked",
            dm_browser.ThreadState(
                handle="black_liquidity",
                exists=False,
                detail="no Message button on the profile: DMs closed, or not allowed",
                refused_kind="blocked",
            ),
            "blocked",
            "no_msg_btn",
        ),
    ):
        sd = _make_state_dir(tmp_path / label)
        cap: dict[str, Any] = {}
        with pytest.raises(dm_browser.DmRefused) as exc_info:
            pipe.run_send(
                channel="black_liquidity",
                text="สเปรด01",
                live=True,
                viewer_config=cfg,
                state_dir=sd,
                keywords_yaml=kw,
                env={"BL_DM_LIVE": "1"},
                viewer_handle_reader=lambda _b: "synth_test_viewer",
                browser_factory=lambda st_ref=before_st, cap_ref=cap, **kw_args: _FakeBrowser(
                    polls=[st_ref], capture=cap_ref, **kw_args
                ),
            )
        assert exc_info.value.kind == want_kind
        assert cap["send_calls"] == 0 and cap["closed"] is True
        assert not (sd / pipe.SEND_LOG_FILENAME).exists()

        with patch.object(pipe, "run_send", side_effect=exc_info.value):
            rc = pipe.main(["send", "--channel", "black_liquidity", "--text", "hi"])
        body = json.loads(capsys.readouterr().out)
        assert rc == pipe.EXIT_REFUSED
        assert body == {"error": "DmRefused", "kind": want_kind, "stage": want_stage}

    # Unrecognized DOM text / URL / handle NEVER leaks into stage.
    with patch.object(
        pipe,
        "run_send",
        side_effect=dm_browser.DmRefused("blocked", "https://www.tiktok.com/@secret_handle random DOM"),
    ):
        rc = pipe.main(["send", "--channel", "black_liquidity", "--text", "hi"])
    body_clean = json.loads(capsys.readouterr().out)
    assert rc == pipe.EXIT_REFUSED
    assert body_clean == {"error": "DmRefused", "kind": "blocked"}
    assert "secret_handle" not in json.dumps(body_clean)


def test_step_failed_and_dm_refused_stage_allowlist_and_send_log_status(tmp_path: Path, capsys) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    sd = _make_state_dir(tmp_path)
    kw = _make_keywords_yaml(tmp_path)
    clk = _FakeClock()

    # StepFailed inside send_dm logs allowlisted stage into send_log.jsonl!
    with pytest.raises(dm_browser.StepFailed):
        pipe.run_send(
            channel="mypasakon",
            text="อินดี้01",
            live=True,
            viewer_config=cfg,
            state_dir=sd,
            keywords_yaml=kw,
            env={"BL_DM_LIVE": "1"},
            viewer_handle_reader=lambda _b: "synth_test_viewer",
            now_fn=clk.now,
            monotonic_fn=clk.now,
            browser_factory=lambda **kw_args: _FakeBrowser(
                polls=[_ThreadState(True, [])],
                send_exc=dm_browser.StepFailed("page_slow_chat_ui: @secret_handle https://example.com"),
                **kw_args,
            ),
        )
    rows = [json.loads(ln) for ln in (sd / "send_log.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert rows[-1]["status"] == "error:StepFailed:page_slow_chat_ui"
    assert "secret_handle" not in rows[-1]["status"]

    for raw_exc, want_body, want_rc in (
        (
            dm_browser.StepFailed("page_slow_chat_ui: chat composer did not render @secret"),
            {"error": "StepFailed", "stage": "page_slow_chat_ui"},
            pipe.EXIT_FAILED,
        ),
        (
            dm_browser.StepFailed("dm_send transmitted 0 parts"),
            {"error": "StepFailed", "stage": "zero_parts_transmitted"},
            pipe.EXIT_FAILED,
        ),
        (
            dm_browser.StepFailed("click dm_open timed out"),
            {"error": "StepFailed", "stage": "click_dm_open"},
            pipe.EXIT_FAILED,
        ),
        (
            dm_browser.StepFailed("click dm_composer failed"),
            {"error": "StepFailed", "stage": "click_dm_composer"},
            pipe.EXIT_FAILED,
        ),
        (
            dm_browser.StepFailed("click dm_send failed"),
            {"error": "StepFailed", "stage": "click_dm_send"},
            pipe.EXIT_FAILED,
        ),
        (
            dm_browser.StepFailed("frame_loading"),
            {"error": "StepFailed", "stage": "frame_loading"},
            pipe.EXIT_FAILED,
        ),
        (
            dm_browser.DmRefused("dm_privacy_blocked", "dm_privacy_blocked"),
            {"error": "DmRefused", "kind": "dm_privacy_blocked", "stage": "dm_privacy_blocked"},
            pipe.EXIT_REFUSED,
        ),
        (
            dm_browser.DmRefused("dm_privacy_blocked", "privacy_settings_block_dm"),
            {"error": "DmRefused", "kind": "dm_privacy_blocked", "stage": "privacy_settings_block_dm"},
            pipe.EXIT_REFUSED,
        ),
        (
            dm_browser.DmRefused("send_blocked_by_tiktok", "send_failure_detected"),
            {"error": "DmRefused", "kind": "send_blocked_by_tiktok", "stage": "send_failure_detected"},
            pipe.EXIT_REFUSED,
        ),
        (
            dm_browser.DmRefused("dm_privacy_blocked", "chat_bottom_locked"),
            {"error": "DmRefused", "kind": "dm_privacy_blocked", "stage": "chat_bottom_locked"},
            pipe.EXIT_REFUSED,
        ),
    ):
        with patch.object(pipe, "run_send", side_effect=raw_exc):
            rc = pipe.main(["send", "--channel", "mypasakon", "--text", "hi"])
        body = json.loads(capsys.readouterr().out)
        assert rc == want_rc
        assert body == want_body
        assert "@secret" not in json.dumps(body)


def test_run_send_passes_own_tab_true_and_supports_legacy_factory(tmp_path: Path) -> None:
    cfg = _make_viewer_cfg(tmp_path)
    sd = _make_state_dir(tmp_path / "own_tab")
    kw = _make_keywords_yaml(tmp_path)
    clk = _FakeClock()
    seen_kwargs: dict[str, Any] = {}

    def _modern_factory(**kw_args: Any) -> _FakeBrowser:
        seen_kwargs.update(kw_args)
        return _FakeBrowser(
            polls=[
                _ThreadState(True, []),
                _ThreadState(True, [_Msg("peer", "บับเบิลหนึ่งครับ"), _Msg("peer", "บับเบิลสองครับ")]),
            ],
            **kw_args,
        )

    rc, res = pipe.run_send(
        channel="black_liquidity",
        text="สเปรด01",
        live=True,
        viewer_config=cfg,
        state_dir=sd,
        keywords_yaml=kw,
        env={"BL_DM_LIVE": "1"},
        viewer_handle_reader=lambda _b: "synth_test_viewer",
        wait_timeout_s=120.0,
        settle_s=12.0,
        poll_s=4.0,
        sleep_fn=clk.sleep,
        now_fn=clk.now,
        monotonic_fn=clk.now,
        browser_factory=_modern_factory,
    )
    assert rc == pipe.EXIT_OK and res["reply_bubbles"] == ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"]
    assert seen_kwargs.get("own_tab") is True

    # Legacy custom factory without own_tab parameter still works via TypeError fallback.
    sd2 = _make_state_dir(tmp_path / "legacy")
    clk2 = _FakeClock()
    legacy_called = {"ok": False}

    def _legacy_factory(
        *,
        channel: Any,
        cdp_url: str,
        home_lock_key: str,
        state_dir: Path,
        dry_run: bool,
        env: dict[str, str],
        lock_owner: str,
        lock_purpose: str,
        lock_wait_s: float,
    ) -> _FakeBrowser:
        legacy_called["ok"] = True
        return _FakeBrowser(
            polls=[
                _ThreadState(True, []),
                _ThreadState(True, [_Msg("peer", "บับเบิลหนึ่งครับ"), _Msg("peer", "บับเบิลสองครับ")]),
            ],
            channel=channel,
            cdp_url=cdp_url,
            home_lock_key=home_lock_key,
            state_dir=state_dir,
            dry_run=dry_run,
            env=env,
            lock_owner=lock_owner,
            lock_purpose=lock_purpose,
            lock_wait_s=lock_wait_s,
        )

    rc2, res2 = pipe.run_send(
        channel="black_liquidity",
        text="สเปรด01",
        live=True,
        viewer_config=cfg,
        state_dir=sd2,
        keywords_yaml=kw,
        env={"BL_DM_LIVE": "1"},
        viewer_handle_reader=lambda _b: "synth_test_viewer",
        wait_timeout_s=120.0,
        settle_s=12.0,
        poll_s=4.0,
        sleep_fn=clk2.sleep,
        now_fn=clk2.now,
        monotonic_fn=clk2.now,
        browser_factory=_legacy_factory,
    )
    assert rc2 == pipe.EXIT_OK and res2["reply_bubbles"] == ["บับเบิลหนึ่งครับ", "บับเบิลสองครับ"]
    assert legacy_called["ok"] is True
