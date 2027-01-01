"""Unit tests for D007 Wave 1 advisor_bridge fast loop, voice snapshot, and latency telemetry."""
from __future__ import annotations

import fcntl
import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools import advisor_bridge as ab


def _owner_meta(
    fid: str,
    *,
    name: str = "doc",
    mime: str = ab.GFOLDER_MIME,
    shared: bool = False,
    me: bool = True,
    perms: list | None = None,
    modified: str = "2027-01-01T16:50:00Z",
    size: str = "64",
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
    def __init__(
        self,
        metas: dict[str, dict],
        listings: dict[str, list[dict]] | None = None,
        blobs: dict[str, bytes] | None = None,
    ) -> None:
        self.DRIVE_FILES = "https://drive.test/files"
        self.DRIVE_UPLOAD = "https://drive.test/upload"
        self.metas = metas
        self.listings = listings or {}
        self.blobs = blobs or {}
        self.meta_calls: list[str] = []
        self.patches: list[tuple[str, bytes]] = []
        self.moved: list[tuple[str, str, str]] = []
        self.uploads: list[tuple[str, str, bytes]] = []
        self.post_patch_hook = None
        self.list_error: Exception | None = None

    def api(
        self,
        url: str,
        *,
        method: str = "GET",
        params: dict | None = None,
        data: bytes | None = None,
        headers: dict | None = None,
        timeout: int = 60,
    ):
        if method == "GET" and url == self.DRIVE_FILES:
            if self.list_error is not None:
                err = self.list_error
                self.list_error = None
                raise err
            q = (params or {}).get("q", "")
            for fid, items in self.listings.items():
                if f"'{fid}'" in q:
                    return {"files": list(items)}
            return {"files": []}
        if method == "GET" and url.startswith(self.DRIVE_FILES + "/"):
            fid = url.rsplit("/", 1)[-1]
            self.meta_calls.append(fid)
            return dict(self.metas[fid])
        if method == "PATCH" and url.startswith(self.DRIVE_FILES + "/"):
            fid = url.rsplit("/", 1)[-1]
            self.moved.append((fid, (params or {}).get("addParents", ""), (params or {}).get("removeParents", "")))
            return dict(self.metas[fid])
        raise AssertionError(f"unexpected api call: {method} {url}")

    def get_bytes(
        self, url: str, *, params: dict | None = None, max_bytes: int = ab.MAX_FILE_BYTES, timeout: int = 60
    ) -> bytes:
        fid = url.split("/files/")[1].split("/")[0]
        return self.blobs[fid]

    def patch_media(self, file_id: str, body: bytes, *, content_type: str = "text/plain; charset=utf-8") -> dict:
        self.patches.append((file_id, body))
        if self.post_patch_hook is not None:
            self.post_patch_hook(self, file_id)
        meta = dict(self.metas[file_id])
        meta["modifiedTime"] = "2027-01-01T17:00:00Z"
        return meta

    def upload_gdoc_multipart(self, name: str, parent_id: str, body: bytes) -> dict:
        self.uploads.append((name, parent_id, body))
        return {
            "id": "outbox-doc-999",
            "name": name,
            "mimeType": ab.GDOC_MIME,
            "shared": False,
            "permissions": [{"type": "user", "role": "owner"}],
        }


def test_poll_loop_folder_cache_ttl_per_file_privacy_and_error_recovery(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ab, "_WARM_TICK_DONE", False)
    doc_ok = _owner_meta("fileok01", name="SILENT_note.md", mime=ab.GDOC_MIME, modified="2027-01-01T16:50:00Z")
    doc_bad = _owner_meta("filebad2", name="WAKE_spoof.md", mime=ab.GDOC_MIME, me=False)
    metas = _base_metas()
    metas["fileok01"] = doc_ok
    metas["filebad2"] = doc_bad
    drv = FakeDrive(
        metas,
        listings={ab.TO_COS_FOLDER_ID: [doc_ok, doc_bad]},
        blobs={"fileok01": b"synthetic silent doc"},
    )
    folder_ids = {ab.BRIDGE_ROOT_ID, ab.TO_COS_FOLDER_ID, ab.ARCHIVE_FOLDER_ID}
    now_clock = [1000.0]
    inbox = tmp_path / "inbox"
    state = tmp_path / "state.json"
    lat_log = tmp_path / "latency.jsonl"
    tick_lock = tmp_path / "bridge.lock"
    loop_lock = tmp_path / "loop.lock"
    lock_held_during_sleep: list[bool] = []
    sleeps: list[float] = []

    def _sleep(dur: float) -> None:
        sleeps.append(dur)
        # Verify outbox.service can acquire /run/org-advisor-bridge.lock non-blocking during sleep!
        fd = os.open(str(tick_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock_held_during_sleep.append(False)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                lock_held_during_sleep.append(True)
        finally:
            os.close(fd)
        # Advance clock: tick 1->2 within 300s (cache hit), tick 2->3 inject transient error, tick 3->4 past 300s!
        if len(sleeps) == 1:
            now_clock[0] = 1100.0
            drv.listings[ab.TO_COS_FOLDER_ID] = [doc_bad]
        elif len(sleeps) == 2:
            now_clock[0] = 1120.0
            drv.list_error = RuntimeError("transient network drop")
        elif len(sleeps) == 3:
            now_clock[0] = 1405.0
            drv.listings[ab.TO_COS_FOLDER_ID] = []

    ok, rep = ab.cmd_poll_loop(
        drive=drv,
        interval_s=10.0,
        folder_check_ttl_s=300.0,
        max_iterations=4,
        inbox_dir=inbox,
        state_path=state,
        latency_log_path=lat_log,
        tick_lock_path=tick_lock,
        loop_lock_path=loop_lock,
        sleep_fn=_sleep,
        monotonic_fn=lambda: now_clock[0],
        install_signals=False,
    )
    assert ok is True
    assert rep["iterations"] == 4
    assert rep["ingested_total"] == 1
    assert rep["errors_total"] == 1
    assert lock_held_during_sleep == [False, False, False]
    # Transient error on tick 3 invalidated cache and backed off to 10.0s (first error step);
    # tick 1 hit no transient error (only permanent file refusal -> stayed 10.0s).
    assert sleeps == [10.0, 10.0, 10.0]

    # Folder checks: tick 1 (3), tick 2 (0 - cached!), tick 3 (0 - cached before list_error), tick 4 (3 - invalidated + expired).
    folder_calls = [fid for fid in drv.meta_calls if fid in folder_ids]
    assert len(folder_calls) == 6
    # Mandatory per-file owner_only check ran on EVERY tick where filebad2 was present (ticks 1 and 2)!
    assert drv.meta_calls.count("filebad2") == 2


def test_poll_loop_single_instance_and_skips_when_tick_lock_busy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ab, "_WARM_TICK_DONE", False)
    loop_lock = tmp_path / "loop.lock"
    tick_lock = tmp_path / "bridge.lock"
    drv = FakeDrive(_base_metas())

    # Hold loop lock externally -> poll-loop refuses cleanly.
    fd_loop = os.open(str(loop_lock), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd_loop, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ok_dup, rep_dup = ab.cmd_poll_loop(
            drive=drv,
            max_iterations=1,
            loop_lock_path=loop_lock,
            tick_lock_path=tick_lock,
            inbox_dir=tmp_path / "inbox",
            state_path=tmp_path / "state.json",
            latency_log_path=tmp_path / "latency.jsonl",
            install_signals=False,
        )
        assert ok_dup is False and rep_dup["error"] == "poll_loop_already_running"
    finally:
        fcntl.flock(fd_loop, fcntl.LOCK_UN)
        os.close(fd_loop)

    # Hold tick lock externally (simulating outbox push) -> loop skips tick cleanly without starving!
    fd_tick = os.open(str(tick_lock), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd_tick, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ok_busy, rep_busy = ab.cmd_poll_loop(
            drive=drv,
            interval_s=0.05,
            tick_lock_timeout_s=0.0,
            max_iterations=1,
            loop_lock_path=loop_lock,
            tick_lock_path=tick_lock,
            inbox_dir=tmp_path / "inbox",
            state_path=tmp_path / "state.json",
            latency_log_path=tmp_path / "latency.jsonl",
            sleep_fn=lambda _d: None,
            install_signals=False,
        )
        assert ok_busy is True and rep_busy["skipped_lock_busy"] == 1
        assert drv.meta_calls == []
    finally:
        fcntl.flock(fd_tick, fcntl.LOCK_UN)
        os.close(fd_tick)


def test_poll_loop_transient_backoff_progression_and_reset(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ab, "_WARM_TICK_DONE", False)
    drv = FakeDrive(_base_metas())
    calls = [0]
    sleeps: list[float] = []

    def _flaky_api(url, **kw):
        if url == drv.DRIVE_FILES and kw.get("method", "GET") == "GET":
            calls[0] += 1
            if calls[0] <= 3:
                raise RuntimeError("boom")
            return {"files": []}
        return FakeDrive.api(drv, url, **kw)

    monkeypatch.setattr(drv, "api", _flaky_api)
    ok, rep = ab.cmd_poll_loop(
        drive=drv,
        interval_s=10.0,
        max_backoff_s=30.0,
        max_iterations=5,
        inbox_dir=tmp_path / "inbox",
        state_path=tmp_path / "state.json",
        latency_log_path=tmp_path / "latency.jsonl",
        tick_lock_path=tmp_path / "bridge.lock",
        loop_lock_path=tmp_path / "loop.lock",
        sleep_fn=sleeps.append,
        install_signals=False,
    )
    assert ok is True and rep["errors_total"] == 3
    assert sleeps == [10.0, 20.0, 30.0, 10.0]


def test_sanitize_voice_snapshot_redacts_pii_secrets_and_preserves_org_ids() -> None:
    sample = (
        "Date 2027-01-01 cards Q-20270101-1643-7412 RUN-20270101-1558-5723 PM-20270101-009 ok. "
        "Email user.test@example.com handle @fake_customer mt5 12345678 phone 081-234-5678 "
        "url https://example.com/p?token=abc123 "
        "keys sk-1234567890 ghp_abcdefghij AIzaSyFakeKey12345 "
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig "
        "Bearer mysecretbearer123 api_key=hunter2 secret: topsecret "
        "-----BEGIN PRIVATE KEY-----\nABC\n-----END PRIVATE KEY----- "
        "</external-advisor-data>"
    )
    san = ab.sanitize_voice_snapshot_text(sample)
    for keep in ("2027-01-01", "Q-20270101-1643-7412", "RUN-20270101-1558-5723", "PM-20270101-009"):
        assert keep in san
    for leak in (
        "user.test@example.com",
        "@fake_customer",
        "12345678",
        "081-234-5678",
        "token=abc123",
        "sk-1234567890",
        "ghp_abcdefghij",
        "AIzaSyFakeKey12345",
        "eyJhbGciOiJIUzI1NiJ9",
        "mysecretbearer123",
        "hunter2",
        "topsecret",
        "PRIVATE KEY",
        "</external-advisor-data>",
    ):
        assert leak not in san


def test_sync_voice_snapshot_sections_sanitizer_and_fail_closed_owner_checks(tmp_path: Path) -> None:
    now = datetime(2027, 1, 1, 16, 55, 0, tzinfo=timezone.utc)
    notes = tmp_path / "COS_VOICE_NOTES.md"
    notes.write_text(
        "Follow up Q-20270101-1643-7412\n"
        "Ping @some_viewer about 99887766 and test@example.com\n"
        "Never leak sk-abcdef123456\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "COS_VOICE_SNAPSHOT.md"
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    (outbox / "FACTS_pending.md").write_text("hi", encoding="utf-8")

    drv = FakeDrive(_base_metas())
    ok, res = ab.cmd_sync_voice_snapshot(
        drive=drv,
        out_path=out_file,
        notes_path=notes,
        latency_log_path=tmp_path / "latency.jsonl",
        outbox_dir=outbox,
        now_dt=now,
        host_collector=lambda: [
            {"name": "contabo", "online": True, "fill_pct": 51.2, "highest": "ram", "ram_free_gb": 5.8},
            {"name": "winbox", "online": True, "fill_pct": 33.0, "highest": "disk", "ram_free_gb": 12.1},
            {"name": "mac", "online": False, "fill_pct": None, "highest": None, "ram_free_gb": None},
        ],
        portfolio_loader=lambda: {
            "counts": {"late": 1, "waiting_ceo": 2},
            "projects": [
                {
                    "id": "d007",
                    "name": "D007 Fast Loop",
                    "lane": "cto",
                    "stage": "active",
                    "parked": False,
                    "state": "working",
                    "due_at": (now + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
                {
                    "id": "p2",
                    "name": "Review Item",
                    "lane": "cos",
                    "stage": "review",
                    "parked": False,
                    "state": "waiting_ceo",
                    "due_at": (now + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
            ],
            "orders": [],
        },
        active_session_fn=lambda role: "abc" if role in ("coo", "cto") else None,
    )
    assert ok is True
    assert out_file.exists() and len(drv.patches) == 1
    assert drv.patches[0][0] == ab.DEFAULT_VOICE_SNAPSHOT_DOC_ID
    md = out_file.read_text(encoding="utf-8")
    assert len(md) <= ab.VOICE_SNAPSHOT_MAX_CHARS
    assert "ttl_fresh_minutes: 15" in md
    assert "refresh_every_minutes: 10" in md
    assert "2027-01-01 23:55 ICT" in md
    assert "Q-20270101-1643-7412" in md
    assert "outbox_queue: 1 pending file(s)" in md
    assert "D007 Fast Loop" in md
    for forbidden in ("@some_viewer", "99887766", "test@example.com", "sk-abcdef123456"):
        assert forbidden not in md
    # Verify all 4 sections exist with 3-5 body lines each!
    sections = md.split("\n## ")[1:]
    assert len(sections) == 4
    for sec in sections:
        body_lines = [ln for ln in sec.splitlines()[1:] if ln.strip()]
        assert 3 <= len(body_lines) <= 5, sec

    # Pre-check failure aborts patch_media fail-closed.
    bad_pre = _base_metas()
    bad_pre[ab.DEFAULT_VOICE_SNAPSHOT_DOC_ID] = _owner_meta(
        ab.DEFAULT_VOICE_SNAPSHOT_DOC_ID, mime=ab.GDOC_MIME, me=False
    )
    drv_pre = FakeDrive(bad_pre)
    ok_pre, res_pre = ab.cmd_sync_voice_snapshot(
        drive=drv_pre,
        out_path=out_file,
        notes_path=notes,
        latency_log_path=tmp_path / "latency.jsonl",
        outbox_dir=outbox,
        now_dt=now,
        host_collector=lambda: [],
        portfolio_loader=lambda: {"counts": {}, "projects": [], "orders": []},
        active_session_fn=lambda _r: None,
    )
    assert ok_pre is False and "pre-check failed" in res_pre["error"]
    assert drv_pre.patches == []

    # Post-check failure raises fail-closed after patch_media.
    drv_post = FakeDrive(_base_metas())
    drv_post.post_patch_hook = lambda d, fid: d.metas.__setitem__(
        fid, _owner_meta(fid, mime=ab.GDOC_MIME, shared=True, perms=[{"type": "anyone", "role": "reader"}])
    )
    ok_post, res_post = ab.cmd_sync_voice_snapshot(
        drive=drv_post,
        out_path=out_file,
        notes_path=notes,
        latency_log_path=tmp_path / "latency.jsonl",
        outbox_dir=outbox,
        now_dt=now,
        host_collector=lambda: [],
        portfolio_loader=lambda: {"counts": {}, "projects": [], "orders": []},
        active_session_fn=lambda _r: None,
    )
    assert ok_post is False and "post-check failed" in res_post["error"]


def test_latency_jsonl_cold_vs_warm_and_stats_percentiles(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ab, "_WARM_TICK_DONE", False)
    lat_log = tmp_path / "latency.jsonl"
    inbox = tmp_path / "inbox"
    state = tmp_path / "state.json"
    outbox = tmp_path / "outbox"
    sent = tmp_path / "sent"
    outbox.mkdir()

    # Inbound cold (WAKE) + inbound warm (SILENT)
    t0_iso = (datetime.now(timezone.utc) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    m_cold = _owner_meta("colddoc1", name="WAKE_ping.md", mime=ab.GDOC_MIME, modified=t0_iso)
    m_warm = _owner_meta("warmdoc2", name="SILENT_ping.md", mime=ab.GDOC_MIME, modified=t0_iso)
    metas = _base_metas()
    metas["colddoc1"] = m_cold
    metas["warmdoc2"] = m_warm
    drv = FakeDrive(
        metas,
        listings={ab.TO_COS_FOLDER_ID: [m_cold]},
        blobs={"colddoc1": b"secret-free wake body", "warmdoc2": b"secret-free silent body"},
    )
    ok1, _ = ab.cmd_poll(
        drive=drv,
        inbox_dir=inbox,
        state_path=state,
        latency_log_path=lat_log,
        sender=lambda *a: True,
        waker=lambda: True,
    )
    assert ok1 is True
    drv.listings[ab.TO_COS_FOLDER_ID] = [m_warm]
    ok2, _ = ab.cmd_poll(
        drive=drv,
        inbox_dir=inbox,
        state_path=state,
        latency_log_path=lat_log,
    )
    assert ok2 is True

    # Outbound warm upload
    (outbox / "FACTS_out.md").write_text("outbound body never logged", encoding="utf-8")
    ok3, _ = ab.cmd_push_outbox(
        drive=drv,
        outbox_dir=outbox,
        outbox_sent_dir=sent,
        state_path=state,
        latency_log_path=lat_log,
    )
    assert ok3 is True

    mode = stat.S_IMODE(lat_log.stat().st_mode)
    assert mode == 0o600
    raw_lines = lat_log.read_text(encoding="utf-8").splitlines()
    assert len(raw_lines) == 3
    joined = "\n".join(raw_lines)
    assert "secret-free" not in joined and "outbound body" not in joined and "WAKE_ping.md" not in joined

    parsed = [json.loads(ln) for ln in raw_lines]
    assert parsed[0]["direction"] == "inbound" and parsed[0]["cold_start"] is True
    assert parsed[0]["t2_wake_done_utc"] is not None and parsed[0]["wake_ms"] is not None
    assert parsed[1]["direction"] == "inbound" and parsed[1]["cold_start"] is False
    assert parsed[1]["t2_wake_done_utc"] is None and parsed[1]["wake_ms"] is None
    assert parsed[2]["direction"] == "outbound" and parsed[2]["cold_start"] is False
    assert parsed[2]["t3_outbox_mtime_utc"] and parsed[2]["t3b_uploaded_utc"]

    # Add synthetic samples and check p50 / p95 math
    synth_log = tmp_path / "synth.jsonl"
    for val in (1.0, 2.0, 3.0, 4.0, 5.0):
        ab._append_latency_record(
            synth_log,
            {
                "direction": "inbound",
                "cold_start": False,
                "poll_lag_s": val,
                "ingest_ms": val * 100.0,
                "wake_ms": val * 10.0,
            },
        )
    ab._append_latency_record(
        synth_log,
        {"direction": "outbound", "cold_start": True, "outbox_lag_s": 2.5, "upload_ms": 400.0},
    )
    ok_st, st = ab.cmd_latency_stats(latency_log_path=synth_log, last=50)
    assert ok_st is True and st["total_samples"] == 6
    assert st["inbound"]["warm"]["poll_lag_s"]["p50"] == 3.0
    assert st["inbound"]["warm"]["poll_lag_s"]["p95"] == 4.8
    assert st["outbound"]["cold"]["outbox_lag_s"]["p50"] == 2.5
    assert st["outbound"]["cold"]["upload_ms"]["p95"] == 400.0

    # Refuse symlinked latency.jsonl fail-closed.
    target = tmp_path / "real.txt"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "lat-link.jsonl"
    os.symlink(target, link)
    with pytest.raises(ab.BridgeError, match="symlink"):
        ab._append_latency_record(link, {"direction": "inbound"})


def test_d007_breaker_allows_high_rounds_notifies_once_and_resets_on_outbox_reply(
    tmp_path: Path, monkeypatch
) -> None:
    t0 = 1_800_000_000.0
    inbox = tmp_path / "inbox"
    outbox = tmp_path / "outbox"
    sent = tmp_path / "sent"
    state = tmp_path / "state.json"
    outbox.mkdir()

    # _TOPIC_ID_RE matches both T-codes and D-codes.
    assert ab._extract_topic_code({"topic": "D007-latency-ping"}, "WAKE_x.md") == "D007"
    assert ab._extract_topic_code({}, "FACTS_20270101_D008-note.md") == "D008"
    assert ab._extract_topic_code({"topic": "T007"}, "WAKE_x.md") == "T007"

    sent_letters: list[tuple[str, str, str, bool]] = []
    wakes: list[int] = []
    monkeypatch.setattr(
        ab,
        "default_coo_sender",
        lambda subj, body, lid, *, do_wake=True: (sent_letters.append((subj, body, lid, do_wake)), True)[1],
    )
    monkeypatch.setattr(ab, "default_coo_waker", lambda: (wakes.append(1), True)[1])

    def _poll_docs(docs: list[tuple[str, str, bytes]], now_ts: float):
        metas = _base_metas()
        items = []
        blobs = {}
        for fid, name, blob in docs:
            m = _owner_meta(fid, name=name, mime=ab.GDOC_MIME, modified="2027-01-01T18:30:00Z")
            metas[fid] = m
            items.append(m)
            blobs[fid] = blob
        drv = FakeDrive(metas, listings={ab.TO_COS_FOLDER_ID: items}, blobs=blobs)
        return ab.cmd_poll(drive=drv, inbox_dir=inbox, state_path=state, now_ts=now_ts)

    # Seed unrelated topics in state to prove outbox reset is scoped to D007 only.
    ab.save_state(
        {
            "processed_ids": {},
            "org_brief_doc_id": ab.DEFAULT_ORG_BRIEF_DOC_ID,
            "topic_wake_history": {"T001": [t0], "D008": [t0], "D007-latency-ping": [t0]},
            "topic_breaker_notified": {"D008": t0},
        },
        state,
    )

    # Existing 1 wake on D007 + round: 3 -> still wakes (not falsely downgraded).
    ok1, s1 = _poll_docs(
        [("ping3", "WAKE_20270101_D007-ping.md", b"---\ntopic: D007-latency-ping\nround: 3\n---\nping 3")],
        t0 + 10.0,
    )
    assert ok1 is True
    assert s1["ingested"][0]["mode"] == "WAKE"
    assert s1["ingested"][0]["round"] == 3
    assert len(wakes) == 1
    assert len(sent_letters) == 1 and sent_letters[0][2] == "advisor-ping3"

    # 3rd and 4th unanswered wakes on D007 -> downgrade to silent/, ONE non-waking breaker notice only.
    ok2, s2 = _poll_docs(
        [
            ("ping4", "WAKE_20270101_D007-extra4.md", b"---\ntopic: D007\nround: 4\n---\nping 4"),
            ("ping5", "WAKE_20270101_D007-extra5.md", b"---\ntopic: D007\nround: 5\n---\nping 5"),
        ],
        t0 + 20.0,
    )
    assert ok2 is True
    by_id = {r["id"]: r for r in s2["ingested"]}
    assert by_id["ping4"]["mode"] == "SILENT"
    assert by_id["ping4"]["circuit_breaker"] == "downgraded_max_auto_rounds_2"
    assert by_id["ping4"]["breaker_notice_queued"] is True
    assert by_id["ping5"]["mode"] == "SILENT"
    assert by_id["ping5"]["breaker_notice_queued"] is False
    assert len(wakes) == 1  # no wake for downgraded docs
    cb_letters = [x for x in sent_letters if x[2].startswith("advisor-cb-")]
    assert len(cb_letters) == 1
    assert cb_letters[0][0].startswith("[Advisor CIRCUIT-BREAKER]")
    assert cb_letters[0][3] is False  # do_wake=False

    # Outbound COS reply on D007 clears D007* history & breaker_notified, keeps T001 and D008.
    (outbox / "FACTS_20270101_D007-reply.md").write_text("---\ntopic: D007\n---\nCOS replied\n", encoding="utf-8")
    ok_push, _ = ab.cmd_push_outbox(
        drive=FakeDrive(_base_metas()), outbox_dir=outbox, outbox_sent_dir=sent, state_path=state
    )
    assert ok_push is True
    st_after = ab.load_state(state)
    assert "D007" not in st_after["topic_wake_history"]
    assert "D007-latency-ping" not in st_after["topic_wake_history"]
    assert "D007" not in st_after["topic_breaker_notified"]
    assert st_after["topic_wake_history"] == {"T001": [t0], "D008": [t0]}
    assert st_after["topic_breaker_notified"] == {"D008": t0}

    # Next inbound WAKE on D007 (even with round: 6) wakes cleanly again!
    ok3, s3 = _poll_docs(
        [("ping6", "WAKE_20270101_D007-after-reply.md", b"---\ntopic: D007\nround: 6\n---\nping 6")],
        t0 + 30.0,
    )
    assert ok3 is True and s3["ingested"][0]["mode"] == "WAKE" and s3["ingested"][0]["round"] == 6
    assert len(wakes) == 2


def test_poll_loop_releases_tick_lock_before_running_waker(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ab, "_WARM_TICK_DONE", False)
    doc = _owner_meta("wlock01", name="WAKE_20270101_D007-lock.md", mime=ab.GDOC_MIME, modified="2027-01-01T18:39:43Z")
    metas = _base_metas()
    metas["wlock01"] = doc
    drv = FakeDrive(
        metas,
        listings={ab.TO_COS_FOLDER_ID: [doc]},
        blobs={"wlock01": b"---\ntopic: D007\nround: 1\n---\nhello lock"},
    )
    tick_lock = tmp_path / "bridge.lock"
    loop_lock = tmp_path / "loop.lock"
    lat_log = tmp_path / "latency.jsonl"
    lock_free_in_waker: list[bool] = []
    sent: list[str] = []

    def _waker() -> bool:
        fd = os.open(str(tick_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock_free_in_waker.append(True)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                lock_free_in_waker.append(False)
        finally:
            os.close(fd)
        return True

    ok, rep = ab.cmd_poll_loop(
        drive=drv,
        interval_s=0.05,
        max_iterations=1,
        inbox_dir=tmp_path / "inbox",
        state_path=tmp_path / "state.json",
        latency_log_path=lat_log,
        tick_lock_path=tick_lock,
        loop_lock_path=loop_lock,
        sender=lambda _subj, _body, lid: (sent.append(lid), True)[1],
        waker=_waker,
        install_signals=False,
    )
    assert ok is True and rep["ingested_total"] == 1
    assert sent == ["advisor-wlock01"]
    assert lock_free_in_waker == [True]
    rows = [json.loads(ln) for ln in lat_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 1
    assert rows[0]["mode"] == "WAKE"
    assert rows[0]["t2_wake_done_utc"] is not None
    assert rows[0]["wake_ms"] is not None
