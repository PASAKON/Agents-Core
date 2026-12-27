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


def test_drain_queue_succeeds_retries_and_moves_failures_to_failed_jsonl_without_pii(monkeypatch, tmp_path):
    sample = tmp_path / "slip.jpg"
    sample.write_bytes(b"slip-bytes")
    qpath = tmp_path / "queue.jsonl"
    failed_path = qpath.with_suffix(".failed.jsonl")
    inflight_path = qpath.with_suffix(".inflight.jsonl")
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
    assert r1 == {
        "ok": False, "busy": False, "dry_run": False, "processed": 1, "succeeded": 0,
        "requeued": 1, "failed": 0, "failed_total": 0,
    }
    assert inflight_path.read_text(encoding="utf-8").strip() == ""
    assert "Synthetic Drain" not in "\n".join(logs)
    assert "U112233445566" not in "\n".join(logs)

    # Second live attempt fails -> written to 0600 .failed.jsonl (never dropped silently)
    r2 = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, max_attempts=2, log_fn=logs.append)
    assert r2 == {
        "ok": False, "busy": False, "dry_run": False, "processed": 1, "succeeded": 0,
        "requeued": 0, "failed": 1, "failed_total": 1,
    }
    assert qpath.read_text(encoding="utf-8").strip() == ""
    assert (os.stat(failed_path).st_mode & 0o777) == 0o600
    failed_rows = [json.loads(ln) for ln in failed_path.read_text(encoding="utf-8").splitlines()]
    assert len(failed_rows) == 1 and failed_rows[0]["attempts"] == 2
    assert failed_rows[0]["failed_reason"] == "RuntimeError"

    # Subsequent empty drain keeps ok=False while failed entries remain
    r3 = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, log_fn=logs.append)
    assert r3["ok"] is False and r3["failed_total"] == 1


def test_enqueue_while_drain_holds_batch_preserves_both_jobs(monkeypatch, tmp_path):
    f1 = tmp_path / "one.jpg"
    f2 = tmp_path / "two.jpg"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")
    qpath = tmp_path / "queue.jsonl"
    inflight_path = qpath.with_suffix(".inflight.jsonl")
    cdf.enqueue_care_media(customer_id="U111111", display_name="One", paths=[f1], caller="ingest", queue_path=qpath)

    filed = []

    def upload_and_enqueue_second(**kw):
        # Simulate another process enqueuing f2 while drain is mid-upload of f1
        if len(filed) == 0:
            cdf.enqueue_care_media(customer_id="U222222", display_name="Two", paths=[f2], caller="care_send", queue_path=qpath)
        filed.append(str(kw["items"][0].local_path))
        return {"ok": True}

    monkeypatch.setattr(cdf, "file_care_media", upload_and_enqueue_second)
    r1 = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, max_jobs=1)
    assert r1["succeeded"] == 1 and r1["ok"] is True
    assert filed == [str(f1)]
    assert inflight_path.read_text(encoding="utf-8").strip() == ""

    r2 = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, max_jobs=10)
    assert r2["succeeded"] == 1 and r2["ok"] is True
    assert filed == [str(f1), str(f2)]


def test_drain_recovers_inflight_after_crash_and_quarantines_malformed_lines(monkeypatch, tmp_path):
    f1 = tmp_path / "recovered.jpg"
    f1.write_bytes(b"rec")
    qpath = tmp_path / "queue.jsonl"
    inflight_path = qpath.with_suffix(".inflight.jsonl")
    failed_path = qpath.with_suffix(".failed.jsonl")
    # Simulate leftover job from a crashed prior drain + a malformed line in queue
    inflight_path.write_text(
        json.dumps({"customer_id": "U333333", "display_name": "Crash", "caller": "ingest", "kind": "media", "paths": [str(f1)], "attempts": 0}) + "\n",
        encoding="utf-8",
    )
    qpath.write_text("{not valid json\n", encoding="utf-8")

    filed = []
    monkeypatch.setattr(cdf, "file_care_media", lambda **kw: (filed.append(str(kw["items"][0].local_path)), {"ok": True})[1])
    res = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False)
    assert filed == [str(f1)]
    assert res["succeeded"] == 1
    assert res["failed"] == 1
    assert res["failed_total"] == 1
    assert res["ok"] is False
    assert inflight_path.read_text(encoding="utf-8").strip() == ""
    assert (os.stat(failed_path).st_mode & 0o777) == 0o600
    assert "malformed_raw" in failed_path.read_text(encoding="utf-8")


def test_second_drain_during_upload_returns_busy_and_touches_nothing(monkeypatch, tmp_path):
    f1 = tmp_path / "slip1.jpg"
    f2 = tmp_path / "slip2.jpg"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")
    qpath = tmp_path / "queue.jsonl"
    inflight_path = qpath.with_suffix(".inflight.jsonl")
    cdf.enqueue_care_media(customer_id="U111111", display_name="One", paths=[f1], caller="ingest", queue_path=qpath)
    cdf.enqueue_care_media(customer_id="U222222", display_name="Two", paths=[f2], caller="ingest", queue_path=qpath)

    filed = []
    second_result = []
    snapshots = {}

    def upload_with_overlapping_drain(**kw):
        filed.append(str(kw["items"][0].local_path))
        if len(filed) == 1:
            q_before = qpath.read_text(encoding="utf-8")
            inf_before = inflight_path.read_text(encoding="utf-8")
            second_result.append(cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, max_jobs=10))
            snapshots["q_same"] = qpath.read_text(encoding="utf-8") == q_before
            snapshots["inf_same"] = inflight_path.read_text(encoding="utf-8") == inf_before
        return {"ok": True}

    monkeypatch.setattr(cdf, "file_care_media", upload_with_overlapping_drain)
    first = cdf.drain_care_drive_queue(queue_path=qpath, dry_run=False, max_jobs=1)
    assert first["busy"] is False and first["succeeded"] == 1
    assert len(second_result) == 1
    assert second_result[0]["busy"] is True
    assert second_result[0]["processed"] == 0
    assert second_result[0]["succeeded"] == 0
    assert snapshots == {"q_same": True, "inf_same": True}
    assert filed == [str(f1)]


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
