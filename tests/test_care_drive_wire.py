"""Unit tests for best-effort care Drive filing hooks (PM-20261227-039)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import org_flags
from lib.care import browser_sender as bs
from tools import care_drive_file as cdf
from tools import care_inbox


def _fake_flags(monkeypatch, tmp_path, enabled: bool):
    monkeypatch.setattr(org_flags, "FLAGS_DIR", tmp_path / "flags")
    if enabled:
        monkeypatch.setenv(cdf.FILING_FLAG, "1")
    else:
        monkeypatch.delenv(cdf.FILING_FLAG, raising=False)


def test_flag_off_is_noop(monkeypatch, tmp_path):
    _fake_flags(monkeypatch, tmp_path, enabled=False)
    sample = tmp_path / "slip.jpg"
    sample.write_bytes(b"img-bytes")
    called = []
    logs = []
    monkeypatch.setattr(cdf, "file_care_media", lambda **kw: called.append(kw))

    res = cdf.maybe_file_care_media(
        customer_id="U1234567890abcdef",
        display_name="Synthetic Customer",
        paths=[sample],
        caller="ingest",
        log_fn=logs.append,
    )
    assert res is None
    assert called == []
    assert logs == []


def test_flag_on_dry_run_and_skips_missing_or_symlink(monkeypatch, tmp_path):
    _fake_flags(monkeypatch, tmp_path, enabled=True)
    real_file = tmp_path / "photo.png"
    real_file.write_bytes(b"png-data")
    link = tmp_path / "link.png"
    link.symlink_to(real_file)
    missing = tmp_path / "nope.png"

    res = cdf.maybe_file_care_media(
        customer_id="Uabcdef123456",
        display_name="Synthetic One",
        paths=[real_file, link, missing],
        caller="ingest",
        dry_run=True,
    )
    assert res is not None
    assert res["ok"] is True
    assert res["dry_run"] is True
    assert res["caller"] == "ingest"
    assert len(res["results"]) == 1
    assert res["results"][0]["target_name"] == "photo.png"


def test_failure_is_swallowed_and_logs_zero_customer_pii(monkeypatch, tmp_path):
    _fake_flags(monkeypatch, tmp_path, enabled=True)
    sample = tmp_path / "Synthetic_Customer_slip.jpg"
    sample.write_bytes(b"secret-bytes")
    logs = []

    def boom(**kw):
        raise RuntimeError("boom for Synthetic Customer U998877665544")

    monkeypatch.setattr(cdf, "file_care_media", boom)
    res = cdf.maybe_file_care_media(
        customer_id="U998877665544",
        display_name="Synthetic Customer",
        paths=[sample],
        caller="care_send",
        log_fn=logs.append,
    )
    assert res is None
    assert logs == ["care_drive_file failed caller=care_send count=1 err=RuntimeError"]
    joined = "\n".join(logs)
    assert "Synthetic Customer" not in joined
    assert "U998877665544" not in joined
    assert str(sample) not in joined


def test_care_inbox_calls_ingest_hook_with_saved_files_only(monkeypatch, tmp_path):
    saved = tmp_path / "saved.jpg"
    saved.write_bytes(b"saved")
    calls = []
    cid = "U" + "a" * 32

    monkeypatch.setattr(care_inbox, "_resolve_sender_display_names", lambda *a, **kw: {cid: "Synthetic Ingest"})
    monkeypatch.setattr(care_inbox, "_load_claudeflow_supabase_creds", lambda *a, **kw: ("https://sb.invalid", "k"))
    monkeypatch.setattr(care_inbox, "_load_line_access_token", lambda *a, **kw: "tok")
    monkeypatch.setattr(care_inbox, "_scan_webhook_logs_for_sender", lambda *a, **kw: [])
    monkeypatch.setattr(
        care_inbox,
        "download_care_media_local",
        lambda **kw: ([str(saved)], ["failed_mid_999"]),
    )
    monkeypatch.setattr(cdf, "maybe_file_care_media", lambda **kw: calls.append(kw))

    res = care_inbox.read_db_chat_local(
        cid,
        download_media=True,
        out_dir=str(tmp_path),
        http_json=lambda *a, **kw: [],
        webhook_log_lines=[],
    )
    assert res["ok"] is True
    assert res["media_files"] == [str(saved)]
    assert res["media_errors"] == ["failed_mid_999"]
    assert len(calls) == 1
    assert calls[0]["caller"] == "ingest"
    assert calls[0]["customer_id"] == cid
    assert calls[0]["display_name"] == "Synthetic Ingest"
    assert calls[0]["paths"] == [str(saved)]


def test_browser_sender_calls_care_send_hook_after_mark_sent(monkeypatch, tmp_path):
    slip = tmp_path / "slip.jpg"
    slip.write_bytes(b"slip-bytes")
    events = []
    calls = []

    class FakeOutbox:
        def get_flag(self, key):
            return None

        def clear_flag(self, key):
            pass

        def get(self, row_id):
            return {
                "id": row_id,
                "state": "queued",
                "recipient_id": "U776655443322",
                "recipient_display_name": "Synthetic Send",
                "payload_json": json.dumps([{"type": "text", "text": "hello"}, {"type": "image", "file_path": str(slip)}]),
                "channel_basic_id": "@587kfqpt",
                "message_kind": "care_reply",
            }

        def foreign_account_numbers(self, row):
            return []

        def count_browser_sends_since(self, cutoff):
            return 0

        def claim_sending(self, row_id, via):
            events.append("claim")
            return True

        def mark_sent(self, row_id):
            events.append("mark_sent")

        def mark_failed(self, row_id, reason):
            events.append(f"fail:{reason}")

    class FakeDriver:
        def get_page(self):
            return SimpleNamespace(url="https://chat.line.biz/U000/chat/1", html="")

        def select_thread(self, recipient_id):
            return SimpleNamespace(url="https://chat.line.biz/U000/chat/1", html="")

        def send_items(self, items, pacer):
            events.append("send_items")
            return True, SimpleNamespace(url="https://chat.line.biz/U000/chat/1", html=""), "ok"

    class FakePacer:
        def pause_pre_open(self):
            pass

        def pause_stage_typing(self, n):
            pass

        def pause_cooldown(self):
            pass

    monkeypatch.setattr(bs, "inspect_oa_dom", lambda html, url: SimpleNamespace(page_state="chat", url=url, outbound_bubbles=[]))
    monkeypatch.setattr(bs, "verify_channel", lambda *a, **kw: (True, "ok"))
    monkeypatch.setattr(bs, "verify_recipient", lambda *a, **kw: (True, "ok"))

    def hook(**kw):
        events.append("drive_hook")
        calls.append(kw)
        return None

    monkeypatch.setattr(cdf, "maybe_file_care_media", hook)
    sender = bs.BrowserSender(
        outbox=FakeOutbox(),
        driver=FakeDriver(),
        pacer=FakePacer(),
        alert_cos=lambda msg: None,
        dry_run=False,
    )
    out = sender.process(1)
    assert out == "sent_browser"
    assert events.index("mark_sent") < events.index("drive_hook")
    assert calls[0]["caller"] == "care_send"
    assert calls[0]["customer_id"] == "U776655443322"
    assert calls[0]["display_name"] == "Synthetic Send"
    assert calls[0]["paths"] == [str(slip)]
