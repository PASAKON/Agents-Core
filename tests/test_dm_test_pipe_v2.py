"""Tests for dm_test_pipe V2: 10-pattern suite, viewer-only case separator, and org-pipes entry.

100% synthetic viewer handles, keywords, and mock browsers (zero real handles or live sends).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import dm_test_pipe as pipe  # noqa: E402
from tools.bl_dm import browser as dm_browser  # noqa: E402
from tools.bl_dm import cli as dm_cli  # noqa: E402
from tools.bl_dm.ledger import DMLedger  # noqa: E402

_SYNTH_VIEWER = "SynthViewer_V2"
_SYNTH_OTHER = "synth_real_user_42"


def _write_viewer(path: Path, handle: str = _SYNTH_VIEWER, *, mode: int = 0o600) -> Path:
    path.write_text(json.dumps({"viewer_handle": handle}), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _write_keywords_yaml(path: Path) -> Path:
    cfg = {
        "unique_clip_keywords": [
            {
                "channel": "black_liquidity",
                "clip_id": "ep_v2_1",
                "keyword": "ตรุษจีน88",
                "enabled": True,
                "dm_reply": ["บับเบิลหนึ่ง", "บับเบิลสอง"],
            },
            {
                "channel": "black_liquidity",
                "clip_id": "ep_v2_2",
                "keyword": "ทอง99",
                "enabled": True,
                "dm_reply": ["รายละเอียดทอง"],
            },
            {
                "channel": "mypasakon",
                "clip_id": "mpk_v2_1",
                "keyword": "ทองตรุษจีน",
                "enabled": True,
                "dm_reply": ["ตอบของกอล์ฟ"],
            },
        ]
    }
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return path


def _approve_state(tmp_path: Path) -> Path:
    st = tmp_path / "state"
    st.mkdir(parents=True, exist_ok=True)
    (st / "LIVE_APPROVED").write_text("Q-20270101-TEST-0001", encoding="utf-8")
    return st


def test_v2_suite_dry_run_emits_all_10_patterns_and_no_handle_leak(tmp_path: Path) -> None:
    viewer_file = _write_viewer(tmp_path / "viewer.json")
    kw_yaml = _write_keywords_yaml(tmp_path / "kw.yaml")
    rc, out = pipe.run_suite(
        channel="black_liquidity",
        live=False,
        viewer_config=viewer_file,
        state_dir=tmp_path / "state",
        keywords_yaml=kw_yaml,
        case_prefix="run1",
    )
    assert rc == pipe.EXIT_OK
    assert out["mode"] == "dry_run"
    assert out["source_port"] == 9273
    assert out["case_isolation"] == "separator_after_marker"
    assert out["pattern_count"] == 10
    assert [c["case_id"] for c in out["cases"]] == list(pipe.SUITE_PATTERNS)
    assert out["total_live_messages"] == 23  # 10 separators + 13 turns
    assert out["requires_multi_hour_window"] is True
    by_id = {c["case_id"]: c for c in out["cases"]}
    assert by_id["exact"]["turns"] == ["ตรุษจีน88"]
    assert "88" in by_id["spaces"]["turns"][0] and " " in by_id["spaces"]["turns"][0].strip()
    assert "ครับ" in by_id["polite_suffix"]["turns"][0]
    assert by_id["typo"]["turns"][0] != "ตรุษจีน88"
    assert "๘๘" in by_id["thai_digits"]["turns"][0]
    assert "ตรุษจีน88" in by_id["mixed_sentence"]["turns"][0]
    assert len(by_id["greet_then_keyword"]["turns"]) == 2
    assert by_id["repeat"]["turns"] == ["ตรุษจีน88", "ตรุษจีน88"]
    assert "ทอง99" in by_id["two_keywords"]["turns"][0]
    assert len(by_id["follow_up"]["turns"]) == 2
    assert _SYNTH_VIEWER.casefold() not in json.dumps(out, ensure_ascii=False).casefold()


def test_case_separator_honored_only_for_test_viewer_and_plain_text_for_others(tmp_path: Path) -> None:
    viewer_file = _write_viewer(tmp_path / "viewer.json")
    sep = pipe.format_case_separator("run1_exact")
    msgs = [
        dm_browser.DmMessage(direction="in", kind="text", text="old msg"),
        dm_browser.DmMessage(direction="out", kind="text", text="old bot reply"),
        dm_browser.DmMessage(direction="in", kind="text", text=sep),
        dm_browser.DmMessage(direction="in", kind="text", text="ตรุษจีน88"),
    ]

    # 1. Test viewer handle (case-insensitive, with @) slices strictly after separator.
    sliced, active = pipe.slice_after_case_separator(
        msgs, sender_handle=f"@{_SYNTH_VIEWER.lower()}", viewer_config=viewer_file
    )
    assert active is True
    assert [m.text for m in sliced] == ["ตรุษจีน88"]

    # 2. Any other sender sending the exact same separator string is treated as plain text!
    other_sliced, other_active = pipe.slice_after_case_separator(
        msgs, sender_handle=_SYNTH_OTHER, viewer_config=viewer_file
    )
    assert other_active is False
    assert [m.text for m in other_sliced] == [m.text for m in msgs]

    # 3. Missing or loose-mode viewer config fails safe to plain text (never crashes).
    miss_sliced, miss_active = pipe.slice_after_case_separator(
        msgs, sender_handle=_SYNTH_VIEWER, viewer_config=tmp_path / "missing.json"
    )
    assert miss_active is False and len(miss_sliced) == 4
    loose_file = _write_viewer(tmp_path / "loose.json", mode=0o644)
    loose_sliced, loose_active = pipe.slice_after_case_separator(
        msgs, sender_handle=_SYNTH_VIEWER, viewer_config=loose_file
    )
    assert loose_active is False and len(loose_sliced) == 4

    # 4. Inside _handle_opened_defense_thread:
    #    - Test viewer ending on separator stays silent (action=none, reason=test_case_separator).
    #    - Test viewer with separator + message ignores prior needs_human/out history.
    #    - Real customer sending separator + prior out message is treated as plain text (does NOT reset).
    class _StubBrowser:
        channel = dm_cli.DEFAULT_CHANNEL
        dry_run = True

    with DMLedger(tmp_path / "ledger") as ledger:
        ledger.upsert_conversation(_SYNTH_VIEWER, external_id="cid_tv", stage="replied")
        ledger.mark_needs_human(_SYNTH_VIEWER, "old_lock")

        sep_only_state = dm_browser.ThreadState(
            handle=_SYNTH_VIEWER,
            exists=True,
            messages=[
                dm_browser.DmMessage(direction="out", kind="text", text="old reply"),
                dm_browser.DmMessage(direction="in", kind="text", text=sep),
            ],
        )
        res_sep = dm_cli._handle_opened_defense_thread(
            sep_only_state,
            fallback_handle=_SYNTH_VIEWER,
            conv_id="cid_tv",
            folder="inbox",
            ledger=ledger,
            config={},
            browser=_StubBrowser(),
            private_vars={},
            live=False,
            test_viewer_config=viewer_file,
        )
        assert res_sep["action"] == "none" and res_sep["reason"] == "test_case_separator"

        real_cust_state = dm_browser.ThreadState(
            handle=_SYNTH_OTHER,
            exists=True,
            messages=[
                dm_browser.DmMessage(direction="in", kind="text", text=sep),
                dm_browser.DmMessage(direction="out", kind="text", text="already answered"),
            ],
        )
        res_other = dm_cli._handle_opened_defense_thread(
            real_cust_state,
            fallback_handle=_SYNTH_OTHER,
            conv_id="cid_other",
            folder="inbox",
            ledger=ledger,
            config={},
            browser=_StubBrowser(),
            private_vars={},
            live=False,
            test_viewer_config=viewer_file,
        )
        assert res_other["action"] == "none" and res_other["reason"] == "already_replied"

        tv_fresh_state = dm_browser.ThreadState(
            handle=_SYNTH_VIEWER,
            exists=True,
            messages=[
                dm_browser.DmMessage(direction="out", kind="text", text="old reply"),
                dm_browser.DmMessage(direction="in", kind="text", text=sep),
                dm_browser.DmMessage(direction="in", kind="text", text="ตรุษจีน88"),
            ],
        )
        with patch.object(dm_cli, "match_intent", return_value=("rebate", "high")):
            res_fresh = dm_cli._handle_opened_defense_thread(
                tv_fresh_state,
                fallback_handle=_SYNTH_VIEWER,
                conv_id="cid_tv",
                folder="inbox",
                ledger=ledger,
                config={},
                browser=_StubBrowser(),
                private_vars={},
                live=False,
                sidebar_preview="You: old reply",
                test_viewer_config=viewer_file,
            )
        # Prior "You: old reply" preview and "old_lock" needs_human did NOT block the fresh test case.
        assert res_fresh["reason"] != "already_replied"
        assert res_fresh["reason"] != "test_case_separator"
        assert res_fresh["action"] != "needs_human" or res_fresh["reason"] != "needs_human_open"


def test_v2_live_suite_paces_and_stops_at_hour_cap_or_captcha(tmp_path: Path) -> None:
    viewer_file = _write_viewer(tmp_path / "viewer.json")
    kw_yaml = _write_keywords_yaml(tmp_path / "kw.yaml")
    st = _approve_state(tmp_path)

    clock = {"t": 1_800_000_000.0}
    sent_texts: list[str] = []

    class _FakeBrowser:
        def __init__(self, **_kw) -> None:
            self._msgs: list[dm_browser.DmMessage] = []

        def _guard_page(self) -> None:
            return None

        def limit_notice(self) -> str:
            return ""

        def read_thread(self, _handle: str) -> dm_browser.ThreadState:
            return dm_browser.ThreadState(handle="black_liquidity", exists=True, messages=list(self._msgs))

        def send_dm(self, _handle: str, text: str, **_kw) -> dict:
            sent_texts.append(text)
            if not pipe.is_case_separator(text):
                self._msgs = [
                    dm_browser.DmMessage(direction="in", kind="text", text="บับเบิลหนึ่ง"),
                    dm_browser.DmMessage(direction="in", kind="text", text="บับเบิลสอง"),
                ]
            return {"status": "sent"}

        def close(self) -> None:
            return None

    def _sleep(sec: float) -> None:
        clock["t"] += sec

    # Run all 10 patterns -> hits MAX_PER_HOUR (20) cleanly on msg #21 without bypassing.
    rc, out = pipe.run_suite(
        channel="black_liquidity",
        live=True,
        viewer_config=viewer_file,
        state_dir=st,
        keywords_yaml=kw_yaml,
        env={"BL_DM_LIVE": "1"},
        browser_factory=_FakeBrowser,
        viewer_handle_reader=lambda _b: _SYNTH_VIEWER,
        sleep_fn=_sleep,
        monotonic_fn=lambda: clock["t"],
        now_fn=lambda: clock["t"],
    )
    assert rc == pipe.EXIT_REFUSED
    assert out["stopped_reason"] == "paused_pacing_limit:max_20_per_hour"
    assert len(sent_texts) == pipe.MAX_PER_HOUR

    # CAPTCHA / verification wall stops the suite immediately and writes sticky STOPPED.
    st2 = _approve_state(tmp_path / "cap")

    class _CaptchaBrowser(_FakeBrowser):
        def _guard_page(self) -> None:
            raise dm_browser.VerificationWall("captcha")

    rc2, out2 = pipe.run_suite(
        channel="black_liquidity",
        patterns=["exact", "spaces"],
        live=True,
        viewer_config=viewer_file,
        state_dir=st2,
        keywords_yaml=kw_yaml,
        env={"BL_DM_LIVE": "1"},
        browser_factory=_CaptchaBrowser,
        viewer_handle_reader=lambda _b: _SYNTH_VIEWER,
        sleep_fn=_sleep,
        monotonic_fn=lambda: clock["t"],
        now_fn=lambda: clock["t"],
    )
    assert rc2 == pipe.EXIT_STOPPED_WARNING
    assert out2["cases_executed"] == 1
    assert (st2 / pipe.STOPPED_FILENAME).is_file()


def test_org_pipes_registers_dm_test_pipe_under_cmo_lane() -> None:
    data = yaml.safe_load((ROOT / "config" / "org-pipes.yaml").read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in data["pipes"]}
    assert "cmo-dm-test-pipe" in by_id
    entry = by_id["cmo-dm-test-pipe"]
    assert entry["owner_lane"] == "cmo"
    assert entry["tool"] == "tools/dm_test_pipe.py"
    assert entry["status"] == "working"
    assert entry["probe"] == ["python3", "tools/dm_test_pipe.py", "--help"]
