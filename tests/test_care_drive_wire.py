"""Unit tests for detached care Drive filing queue & hooks (PM-20261227-039)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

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
    qpath = tmp_path / "queue.jsonl"
    logs = []
    res = cdf.maybe_file_care_media(
        customer_id="U1234567890abcdef",
        display_name="Synthetic Customer",
        paths=[sample],
        caller="ingest",
        queue_path=qpath,
        log_fn=logs.append,
    )
    assert res is None
    assert not qpath.exists()
    assert logs == []


def test_maybe_file_enqueues_privately_without_calling_drive_inline(monkeypatch, tmp_path):
    _fake_flags(monkeypatch, tmp_path, enabled=True)
    real_file = tmp_path / "photo.png"
    real_file.write_bytes(b"png-data")
    link = tmp_path / "link.png"
    link.symlink_to(real_file)
    missing = tmp_path / "nope.png"
    qpath = tmp_path / "spool" / "queue.jsonl"

    def boom(**kw):
        raise AssertionError("Drive upload must never run inline in send/read path")

    monkeypatch.setattr(cdf, "file_care_media", boom)
    res = cdf.maybe_file_care_media(
        customer_id="Uabcdef123456",
        display_name="Synthetic One",
        paths=[real_file, link, missing],
        caller="ingest",
        queue_path=qpath,
    )
    assert res == {"ok": True, "queued": True, "count": 1, "caller": "ingest"}
    assert qpath.is_file()
    assert (os.stat(qpath).st_mode & 0o777) == 0o600
    rows = [json.loads(ln) for ln in qpath.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["paths"] == [str(real_file)]
    assert rows[0]["caller"] == "ingest"


def test_enqueue_failure_is_swallowed_with_zero_customer_pii(monkeypatch, tmp_path):
    _fake_flags(monkeypatch, tmp_path, enabled=True)
    sample = tmp_path / "Synthetic_Customer_slip.jpg"
    sample.write_bytes(b"secret-bytes")
    logs = []

    def boom(**kw):
        raise OSError("disk full for Synthetic Customer U998877665544")

    monkeypatch.setattr(cdf, "enqueue_care_media", boom)
    res = cdf.maybe_file_care_media(
        customer_id="U998877665544",
        display_name="Synthetic Customer",
        paths=[sample],
        caller="care_send",
        log_fn=logs.append,
    )
    assert res is None
    assert logs == ["care_drive_queue failed caller=care_send count=1 err=OSError"]
    joined = "\n".join(logs)
    assert "Synthetic Customer" not in joined
    assert "U998877665544" not in joined
    assert str(sample) not in joined


def test_drain_queue_succeeds_retries_and_drops_without_pii(monkeypatch, tmp_path):
    sample = tmp_path / "slip.jpg"
    sample.write_bytes(b"slip-bytes")
    qpath = tmp_path / "queue.jsonl"
    cdf.enqueue_care_media(
        customer_id="U112233445566",
        display_name="Synthetic Drain",
        paths=[sample],
        caller="ingest",
        queue_path=qpath,
    )
    logs = []
    # Dry-run leaves queue untouched
    dry = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=True, log_fn=logs.append)
    assert dry["processed"] == 1 and dry["succeeded"] == 1 and dry["dry_run"] is True
    assert qpath.read_text(encoding="utf-8").strip() != ""

    # First live attempt fails transiently -> requeued with attempt=1, zero PII logged
    def fail_once(**kw):
        raise RuntimeError("drive timeout Synthetic Drain U112233445566")

    monkeypatch.setattr(cdf, "file_care_media", fail_once)
    r1 = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, max_attempts=2, log_fn=logs.append)
    assert r1 == {"ok": False, "dry_run": False, "processed": 1, "succeeded": 0, "requeued": 1, "dropped": 0}
    assert "Synthetic Drain" not in "\n".join(logs)
    assert "U112233445566" not in "\n".join(logs)

    # Second live attempt fails -> dropped at max_attempts=2
    r2 = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, max_attempts=2, log_fn=logs.append)
    assert r2 == {"ok": False, "dry_run": False, "processed": 1, "succeeded": 0, "requeued": 0, "dropped": 1}
    assert qpath.read_text(encoding="utf-8").strip() == ""


def test_care_inbox_calls_ingest_hook_with_saved_files_only(monkeypatch, tmp_path):
    saved = tmp_path / "saved.jpg"
    saved.write_bytes(b"saved")
    calls = []
    cid = "U" + "a" * 32

    monkeypatch.setattr(care_inbox, "_resolve_sender_display_names", lambda *a, **kw: {cid: "Synthetic Ingest"})
    monkeypatch.setattr(care_inbox, "_load_claudeflow_supabase_creds", lambda *a, **kw: ("https://sb.invalid", "k"))
    monkeypatch.setattr(care_inbox, "_load_line_access_token", lambda *a, **kw: "tok")
    monkeypatch.setattr(care_inbox, "_scan_webhook_logs_for_sender", lambda *a, **kw: [])
    monkeypatch.setattr(care_inbox, "download_care_media_local", lambda **kw: ([str(saved)], ["failed_mid_999"]))
    monkeypatch.setattr(cdf, "maybe_file_care_media", lambda **kw: calls.append(kw))

    res = care_inbox.read_db_chat_local(
        cid,
        download_media=True,
        out_dir=str(tmp_path),
        http_json=lambda *a, **kw: [],
        webhook_log_lines=[],
    )
    assert res["ok"] is True
    assert len(calls) == 1
    assert calls[0]["caller"] == "ingest"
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
    assert calls[0]["paths"] == [str(slip)]
