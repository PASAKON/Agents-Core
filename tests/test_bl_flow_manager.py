"""Offline unit tests for decoupled immediate TikTok Draft delivery & scheduled YT/FB publishing in `bl_flow_manager.py`."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from tools import bl_flow_manager as bfm
from tools.poster_smart_queue import BANGKOK_TZ


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir(parents=True)
    console_dir = tmp_path / "console"
    console_dir.mkdir(parents=True)
    console_db = console_dir / "console.db"

    con = sqlite3.connect(str(console_db))
    con.execute(
        """
        CREATE TABLE run_questions (
            id TEXT PRIMARY KEY,
            status TEXT,
            answer_choice INTEGER,
            answer_label TEXT,
            answer_text TEXT,
            answered_at TEXT
        )
        """
    )
    con.commit()
    con.close()

    mail_outbox = console_dir / "run-mail-outbox.jsonl"
    mail_cursor = console_dir / "run-mail-cursor.json"

    monkeypatch.setattr(bfm, "QUEUE_DIR", queue_dir)
    monkeypatch.setattr(bfm, "QUEUE_DB", queue_dir / "bl_queue.db")
    monkeypatch.setattr(bfm, "CONSOLE_DATA_DIR", console_dir)
    monkeypatch.setattr(bfm, "CONSOLE_DB_URI", f"file:{console_db}?mode=ro")
    monkeypatch.setattr(bfm, "MAIL_OUTBOX", mail_outbox)
    monkeypatch.setattr(bfm, "MAIL_CURSOR", mail_cursor)

    stage3_calls: list[dict[str, Any]] = []
    cmo_wake_calls: list[dict[str, Any]] = []
    tg_text_calls: list[str] = []
    tiktok_calls: list[tuple[str, Path, str]] = []
    ytfb_calls: list[tuple[str, str]] = []
    wake_rerender_calls: list[tuple[str, str]] = []

    def fake_send_text(msg: str) -> dict[str, Any]:
        tg_text_calls.append(msg)
        return {"ok": True}

    def fake_stage3(row: dict[str, Any], pub_id: str, timing_post: str) -> str:
        cpath = queue_dir / row["cover_file"]
        assert cpath.is_file(), f"Cover file must still exist when Stage 3 copy_post card is created: {cpath}"
        cid = f"Q-20261226-1936-{len(stage3_calls) + 1:04x}"
        stage3_calls.append({"ep": row["ep"], "account": row["account"], "publish_id": pub_id, "timing_post": timing_post, "card_id": cid})
        return cid

    def fake_wake_cmo(row: dict[str, Any], **kw: Any) -> None:
        cmo_wake_calls.append({"ep": row["ep"], "account": row["account"], **kw})

    assert not hasattr(bfm, "send_media_to_ceo"), "Telegram send_media_to_ceo must be retired from bl_flow_manager"
    monkeypatch.setattr(bfm, "send_to_ceo", fake_send_text)
    monkeypatch.setattr(bfm, "raise_stage3_copy_post_card", fake_stage3)
    monkeypatch.setattr(bfm, "wake_cmo_stage2_outcome", fake_wake_cmo)
    monkeypatch.setattr(bfm, "drain_ep_inbox", lambda *_a, **_kw: None)
    monkeypatch.setattr(bfm, "refresh_active_slot_statuses", lambda *_a, **_kw: None)

    orig_sub_run = bfm.subprocess.run

    def safe_sub_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if cmd and cmd[0] == "systemctl":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if len(cmd) >= 2 and cmd[0] in ("/bin/zsh", "/bin/bash") and cmd[1] == "-lc":
            return orig_sub_run(cmd, *args, **kwargs)
        raise AssertionError(f"Unexpected external subprocess call in offline test: {cmd}")

    monkeypatch.setattr(bfm.subprocess, "run", safe_sub_run)

    def fake_upload_tiktok(account: str, vpath: Path, caption: str) -> tuple[bool, str, str]:
        assert vpath.is_file(), f"Expected staged MP4 to exist at upload time: {vpath}"
        tiktok_calls.append((account, vpath, caption))
        return True, "v_inbox_file~v2.7720600000000000001", "publish_id: v_inbox_file~v2.7720600000000000001"

    def fake_ytfb(qcon: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
        account = (row.get("account") or "black_liquidity").strip().lower()
        ep = row["ep"]
        if not bfm.should_cross_publish_ytfb(row):
            qcon.execute(
                "UPDATE bl_episodes SET yt_status='skipped', fb_status='skipped' WHERE account=? AND ep=?",
                (account, ep),
            )
            qcon.commit()
            row["yt_status"] = "skipped"
            row["fb_status"] = "skipped"
            return {"yt_done": True, "fb_done": True, "newly_published": []}
        assert (queue_dir / row["video_file"]).is_file(), "Staged MP4 missing when YT/FB publish ran!"
        assert (queue_dir / row["cover_file"]).is_file(), "Staged cover missing when YT/FB publish ran!"
        ytfb_calls.append((account, ep))
        qcon.execute(
            """
            UPDATE bl_episodes
            SET yt_status='published', yt_video_id='yt123', yt_url='https://youtube.com/shorts/yt123',
                fb_status='published', fb_video_id='fb456', fb_url='https://facebook.com/reel/fb456'
            WHERE account=? AND ep=?
            """,
            (account, ep),
        )
        qcon.commit()
        row["yt_status"] = "published"
        row["yt_url"] = "https://youtube.com/shorts/yt123"
        row["fb_status"] = "published"
        row["fb_url"] = "https://facebook.com/reel/fb456"
        return {
            "yt_done": True,
            "fb_done": True,
            "newly_published": ["YouTube: https://youtube.com/shorts/yt123", "Facebook: https://facebook.com/reel/fb456"],
        }

    def fake_wake_rerender(row: dict[str, Any], req_date: Any) -> None:
        wake_rerender_calls.append((row["ep"], req_date.isoformat()))

    monkeypatch.setattr(bfm, "upload_to_tiktok_draft", fake_upload_tiktok)
    monkeypatch.setattr(bfm, "ensure_ytfb_cross_publish", fake_ytfb)
    monkeypatch.setattr(bfm, "wake_ai_for_date_rerender", fake_wake_rerender)

    return {
        "queue_dir": queue_dir,
        "console_db": console_db,
        "mail_outbox": mail_outbox,
        "stage3_calls": stage3_calls,
        "cmo_wake_calls": cmo_wake_calls,
        "tg_text_calls": tg_text_calls,
        "tiktok_calls": tiktok_calls,
        "ytfb_calls": ytfb_calls,
        "wake_rerender_calls": wake_rerender_calls,
    }


def _seed_episode(
    queue_dir: Path,
    *,
    account: str = "black_liquidity",
    ep: str = "EP78",
    state: str = "SCHEDULED_SLOT",
    slot_dt_bkk: datetime | None = None,
    stamped_date: str = "2026-12-19",
    date_label: str = "19 DEC 26",
    short_date: str = "19 DEC",
    publish_id: str = "",
    tiktok_only: int = 0,
    rerender_cmd: str = "",
) -> tuple[Path, Path]:
    vname = f"{account}_{ep}.mp4"
    cname = f"{account}_{ep}_cover.jpg"
    vpath = queue_dir / vname
    cpath = queue_dir / cname
    vpath.write_bytes(b"fake-mp4-bytes-" + ep.encode("utf-8"))
    cpath.write_bytes(b"fake-jpg-bytes-" + ep.encode("utf-8"))

    slot_ts = slot_dt_bkk.timestamp() if slot_dt_bkk else 0.0
    slot_date_str = slot_dt_bkk.date().isoformat() if slot_dt_bkk else ""
    slot_time_str = slot_dt_bkk.strftime("%H:%M") if slot_dt_bkk else ""
    desc = "เสกกราฟเขียวหลอกโอน ตำรวจยุโรปบุกทลายโบรกผี\n\n#blackliquidity #เตือนภัยลงทุน #ฟอเร็กซ์ #ข่าวการเงิน"

    qcon = bfm.get_db()
    qcon.execute(
        """
        INSERT INTO bl_episodes (
            account, ep, project, channel_label, date_label, short_date, title,
            video_file, cover_file, tiktok_caption, description, state,
            stage1_card_id, publish_id, scheduled_slot_ts, slot_date_bkk, slot_time_bkk,
            slot_index_in_day, slot_total_in_day, stamped_date, tiktok_only, rerender_cmd,
            updated_at, next_retry_ts
        ) VALUES (?, ?, 'BlackLiquidity', 'Black Liquidity', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, ?, ?, 0)
        """,
        (
            account,
            ep,
            date_label,
            short_date,
            "เสกกราฟเขียวหลอกโอน ตำรวจยุโรปบุกทลายโรงงานโบรกผี 5 ประเทศ",
            vname,
            cname,
            "เสกกราฟเขียวหลอกโอน ตำรวจยุโรปบุกทลายโบรกผี",
            desc,
            state,
            "Q-20261218-0410-530a",
            publish_id,
            slot_ts,
            slot_date_str,
            slot_time_str,
            stamped_date,
            tiktok_only,
            rerender_cmd,
            bfm.now_iso(),
        ),
    )
    qcon.commit()
    qcon.close()
    return vpath, cpath


def test_future_scheduled_slot_flushes_tiktok_draft_immediately_and_defers_ytfb_until_slot(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 18, 19, 30, 0, tzinfo=BANGKOK_TZ)
    slot_dt = datetime(2026, 12, 19, 16, 0, 0, tzinfo=BANGKOK_TZ)

    clock = {"ts": now_dt.timestamp()}
    monkeypatch.setattr(bfm.time, "time", lambda: clock["ts"])
    monkeypatch.setattr(bfm, "now_bkk", lambda: datetime.fromtimestamp(clock["ts"], tz=BANGKOK_TZ))

    vpath, cpath = _seed_episode(
        isolated_env["queue_dir"],
        ep="EP78",
        state="SCHEDULED_SLOT",
        slot_dt_bkk=slot_dt,
        stamped_date="2026-12-19",
    )
    ep79_v, ep79_c = _seed_episode(
        isolated_env["queue_dir"],
        ep="EP79",
        state="NEEDS_REVISION",
        slot_dt_bkk=None,
        stamped_date="2026-12-20",
    )

    # Tick 1 (2026-12-18 19:30 BKK — 20.5h BEFORE scheduled_slot_ts):
    # Must immediately flush TikTok Draft + Telegram + MoonieX Poster Gmail, while holding YT/FB & staged files!
    bfm.tick_once()

    assert len(isolated_env["tiktok_calls"]) == 1
    assert len(isolated_env["stage3_calls"]) == 1
    stage3_cid = isolated_env["stage3_calls"][0]["card_id"]
    assert isolated_env["stage3_calls"][0]["publish_id"] == "v_inbox_file~v2.7720600000000000001"
    assert len(isolated_env["cmo_wake_calls"]) == 1
    assert isolated_env["cmo_wake_calls"][0]["ok"] is True
    assert isolated_env["cmo_wake_calls"][0]["stage3_card_id"] == stage3_cid
    assert len(isolated_env["ytfb_calls"]) == 0, "YT/FB must NOT fire before scheduled_slot_ts!"

    mail_lines = isolated_env["mail_outbox"].read_text(encoding="utf-8").strip().splitlines()
    assert len(mail_lines) == 1
    mail_entry = json.loads(mail_lines[0])
    assert mail_entry["from_name"] == "MoonieX Poster"
    assert mail_entry["thread_id"] == stage3_cid
    assert f"/run#{stage3_cid}" in mail_entry["body"]
    assert "Telegram" not in mail_entry["body"]
    assert "2026-12-19" in mail_entry["body"] or "19 ธ.ค." in mail_entry["body"]
    assert "16:00" in mail_entry["body"]
    assert "คิวโพสต์แนะนำ" in mail_entry["body"]

    qcon = bfm.get_db()
    row78 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP78'").fetchone())
    row79 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP79'").fetchone())
    enriched = bfm.list_enriched_status(qcon)
    qcon.close()

    assert row78["state"] == "AWAITING_YTFB_ONLY"
    assert row78["publish_id"] == "v_inbox_file~v2.7720600000000000001"
    assert vpath.is_file(), "Staged MP4 must NOT be deleted before YT/FB publish!"
    assert cpath.is_file(), "Staged cover must NOT be deleted before YT/FB publish!"

    # EP79 (NEEDS_REVISION) must remain completely untouched
    assert row79["state"] == "NEEDS_REVISION"
    assert not row79["publish_id"]
    assert ep79_v.is_file() and ep79_c.is_file()

    # Status API must clearly expose that TikTok Draft is delivered and YT/FB are scheduled for 2026-12-19 16:00
    e78 = next(e for e in enriched if e["ep"] == "EP78")
    assert e78["tiktok_draft_delivered"] is True
    assert e78["publish_id"] == "v_inbox_file~v2.7720600000000000001"
    assert e78["ytfb_scheduled_bkk"] == "2026-12-19 16:00"
    assert e78["remaining_s"] == int(slot_dt.timestamp() - now_dt.timestamp())

    # Tick 2 (1 hour later, still 19.5h before scheduled_slot_ts): 100% idempotent no-op!
    clock["ts"] += 3600.0
    bfm.tick_once()
    assert len(isolated_env["tiktok_calls"]) == 1
    assert len(isolated_env["stage3_calls"]) == 1
    assert len(isolated_env["cmo_wake_calls"]) == 1
    assert len(isolated_env["mail_outbox"].read_text(encoding="utf-8").strip().splitlines()) == 1
    assert len(isolated_env["ytfb_calls"]) == 0
    assert vpath.is_file() and cpath.is_file()

    # Tick 3 (clock reaches 2026-12-19 16:00:05 BKK >= scheduled_slot_ts):
    # Must fire YT + FB WITHOUT re-uploading TikTok/Stage3/Gmail, then archive & unlink staged files!
    clock["ts"] = slot_dt.timestamp() + 5.0
    bfm.tick_once()

    assert len(isolated_env["tiktok_calls"]) == 1
    assert len(isolated_env["stage3_calls"]) == 1
    assert len(isolated_env["cmo_wake_calls"]) == 1
    assert len(isolated_env["ytfb_calls"]) == 1
    assert isolated_env["ytfb_calls"][0] == ("black_liquidity", "EP78")
    assert not vpath.exists(), "Staged MP4 should be cleaned after YT/FB complete!"
    assert not cpath.exists(), "Staged cover should be cleaned after YT/FB complete!"

    qcon2 = bfm.get_db()
    assert qcon2.execute("SELECT * FROM bl_episodes WHERE ep='EP78'").fetchone() is None
    comp = dict(qcon2.execute("SELECT * FROM bl_completed_log WHERE ep='EP78'").fetchone())
    qcon2.close()
    assert comp["publish_id"] == "v_inbox_file~v2.7720600000000000001"
    assert comp["yt_url"] == "https://youtube.com/shorts/yt123"
    assert comp["fb_url"] == "https://facebook.com/reel/fb456"


def test_future_scheduled_slot_rerenders_mismatched_header_date_before_tiktok_draft(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 18, 20, 0, 0, tzinfo=BANGKOK_TZ)
    slot_dt = datetime(2026, 12, 20, 16, 0, 0, tzinfo=BANGKOK_TZ)

    clock = {"ts": now_dt.timestamp()}
    monkeypatch.setattr(bfm.time, "time", lambda: clock["ts"])
    monkeypatch.setattr(bfm, "now_bkk", lambda: datetime.fromtimestamp(clock["ts"], tz=BANGKOK_TZ))

    stamp_trace: list[str] = []

    def check_stamped_before_tiktok(account: str, vpath: Path, caption: str) -> tuple[bool, str, str]:
        # Verify the re-rendered video bytes carry the updated 20 DEC 2026 header BEFORE TikTok upload runs!
        raw = vpath.read_bytes().decode("utf-8", errors="replace")
        stamp_trace.append(raw)
        return True, "v_inbox_file~v2.7720600000000000099", "publish_id: v_inbox_file~v2.7720600000000000099"

    monkeypatch.setattr(bfm, "upload_to_tiktok_draft", check_stamped_before_tiktok)

    _seed_episode(
        isolated_env["queue_dir"],
        ep="EP80",
        state="SCHEDULED_SLOT",
        slot_dt_bkk=slot_dt,
        stamped_date="2026-12-18",
        date_label="18 DEC 2026",
        rerender_cmd='printf "rerendered-%s" "$HEADER_DATE_ISO" > "$OUT_VIDEO"',
    )

    bfm.tick_once()

    assert stamp_trace == ["rerendered-2026-12-20"]
    qcon = bfm.get_db()
    row80 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP80'").fetchone())
    qcon.close()
    assert row80["stamped_date"] == "2026-12-20"
    assert row80["state"] == "AWAITING_YTFB_ONLY"
    assert row80["publish_id"] == "v_inbox_file~v2.7720600000000000099"


def test_snowflake_full_5_of_5_flushes_tiktok_draft_when_slot_opens_before_scheduled_slot_ts(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 18, 20, 0, 0, tzinfo=BANGKOK_TZ)
    slot_dt = datetime(2026, 12, 20, 16, 0, 0, tzinfo=BANGKOK_TZ)  # +44h in the future
    now_ts = int(now_dt.timestamp())

    clock = {"ts": float(now_ts)}
    monkeypatch.setattr(bfm.time, "time", lambda: clock["ts"])
    monkeypatch.setattr(bfm, "now_bkk", lambda: datetime.fromtimestamp(clock["ts"], tz=BANGKOK_TZ))

    # Fill 5/5 active TikTok Snowflake slots, oldest uploaded 23h ago (unlocks in +1h, NOT +44h!)
    qcon = bfm.get_db()
    for i in range(5):
        uts = (now_ts - 23 * 3600) + i * 600
        qcon.execute(
            "INSERT INTO tiktok_slot_ledger (account, publish_id, ep, uploaded_ts, status, checked_ts) VALUES (?, ?, ?, ?, 'SEND_TO_USER_INBOX', ?)",
            ("black_liquidity", f"pid_{i}", f"OLD{i}", uts, float(now_ts)),
        )
    qcon.commit()
    qcon.close()

    _seed_episode(
        isolated_env["queue_dir"],
        ep="EP81",
        state="SCHEDULED_SLOT",
        slot_dt_bkk=slot_dt,
        stamped_date="2026-12-20",
    )

    # Tick 1 at T=0: 5/5 full -> enters QUEUED_FOR_TIKTOK_SLOT, 0 YT/FB calls, 0 TikTok calls
    bfm.tick_once()
    assert len(isolated_env["tiktok_calls"]) == 0
    assert len(isolated_env["ytfb_calls"]) == 0
    qcon = bfm.get_db()
    row81 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP81'").fetchone())
    qcon.close()
    assert row81["state"] == "QUEUED_FOR_TIKTOK_SLOT"

    # Tick 2 at T=+1h + 10s (oldest Snowflake slot expired! Still 43h BEFORE scheduled_slot_ts!):
    # Must upload TikTok Draft immediately without waiting for scheduled_slot_ts, while still holding YT/FB!
    clock["ts"] = float(now_ts + 3615)
    bfm.tick_once()
    assert len(isolated_env["tiktok_calls"]) == 1
    assert len(isolated_env["ytfb_calls"]) == 0
    qcon = bfm.get_db()
    row81_after = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP81'").fetchone())
    qcon.close()
    assert row81_after["state"] == "AWAITING_YTFB_ONLY"
    assert row81_after["publish_id"] == "v_inbox_file~v2.7720600000000000001"


def test_idempotency_never_reuploads_tiktok_when_publish_id_already_present(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 18, 20, 0, 0, tzinfo=BANGKOK_TZ)
    slot_dt = datetime(2026, 12, 19, 16, 0, 0, tzinfo=BANGKOK_TZ)

    monkeypatch.setattr(bfm.time, "time", lambda: now_dt.timestamp())
    monkeypatch.setattr(bfm, "now_bkk", lambda: now_dt)

    _seed_episode(
        isolated_env["queue_dir"],
        ep="EP82",
        state="SCHEDULED_SLOT",
        slot_dt_bkk=slot_dt,
        stamped_date="2026-12-19",
        publish_id="v_inbox_file~v2.7720599999999999999",
    )

    bfm.tick_once()
    assert len(isolated_env["tiktok_calls"]) == 0, "Must NEVER re-upload to TikTok when publish_id is already set!"
    assert len(isolated_env["ytfb_calls"]) == 0

    qcon = bfm.get_db()
    row82 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP82'").fetchone())
    qcon.close()
    assert row82["state"] == "AWAITING_YTFB_ONLY"
    assert row82["publish_id"] == "v_inbox_file~v2.7720599999999999999"


def test_tiktok_only_and_due_now_episodes_clean_up_immediately(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 18, 20, 0, 0, tzinfo=BANGKOK_TZ)
    future_slot = datetime(2026, 12, 19, 16, 0, 0, tzinfo=BANGKOK_TZ)

    monkeypatch.setattr(bfm.time, "time", lambda: now_dt.timestamp())
    monkeypatch.setattr(bfm, "now_bkk", lambda: now_dt)

    # 1. tiktok_only=1 with future scheduled_slot_ts -> cleans up immediately after TikTok Draft!
    v_tt, c_tt = _seed_episode(
        isolated_env["queue_dir"],
        ep="EP83",
        state="SCHEDULED_SLOT",
        slot_dt_bkk=future_slot,
        stamped_date="2026-12-19",
        tiktok_only=1,
    )
    # 2. Full cross-publish episode whose scheduled_slot_ts <= now -> publishes TikTok + YT/FB and cleans up immediately!
    v_due, c_due = _seed_episode(
        isolated_env["queue_dir"],
        ep="EP84",
        state="SCHEDULED_SLOT",
        slot_dt_bkk=now_dt,
        stamped_date="2026-12-18",
        tiktok_only=0,
    )

    bfm.tick_once()

    assert len(isolated_env["tiktok_calls"]) == 2
    assert isolated_env["ytfb_calls"] == [("black_liquidity", "EP84")]
    assert not v_tt.exists() and not c_tt.exists()
    assert not v_due.exists() and not c_due.exists()

    qcon = bfm.get_db()
    assert qcon.execute("SELECT COUNT(*) FROM bl_episodes").fetchone()[0] == 0
    done_eps = {r[0] for r in qcon.execute("SELECT ep FROM bl_completed_log").fetchall()}
    qcon.close()
    assert done_eps == {"EP83", "EP84"}


def test_wait_stage1_approval_in_queue_mode_delivers_tiktok_draft_on_same_tick_and_holds_ytfb(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 18, 20, 15, 0, tzinfo=BANGKOK_TZ)  # Past 16:00 today -> queue schedules 2026-12-19 16:00
    monkeypatch.setattr(bfm.time, "time", lambda: now_dt.timestamp())
    monkeypatch.setattr(bfm, "now_bkk", lambda: now_dt)

    vpath, cpath = _seed_episode(
        isolated_env["queue_dir"],
        ep="EP85",
        state="WAIT_STAGE1",
        slot_dt_bkk=None,
        stamped_date="2026-12-19",
    )

    con = sqlite3.connect(str(isolated_env["console_db"]))
    con.execute(
        "INSERT INTO run_questions (id, status, answer_choice, answer_label, answer_text, answered_at) VALUES (?, 'answered', 1, ?, '', ?)",
        ("Q-20261218-0410-530a", bfm.REVIEW_CARD_OPTIONS[1], "2026-12-18T13:15:00Z"),
    )
    con.commit()
    con.close()

    bfm.tick_once()

    assert len(isolated_env["tiktok_calls"]) == 1
    assert len(isolated_env["stage3_calls"]) == 1
    assert len(isolated_env["cmo_wake_calls"]) == 1
    assert len(isolated_env["ytfb_calls"]) == 0
    assert vpath.is_file() and cpath.is_file()

    qcon = bfm.get_db()
    row85 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP85'").fetchone())
    qcon.close()
    assert row85["state"] == "AWAITING_YTFB_ONLY"
    assert row85["slot_date_bkk"] == "2026-12-19"
    assert row85["slot_time_bkk"] == "16:00"
    assert row85["publish_id"] == "v_inbox_file~v2.7720600000000000001"


def test_posting_guard_yaml_loads_and_matches_stdlib_parser() -> None:
    cfg_path = bfm.POSTING_GUARD_CONFIG
    assert cfg_path.is_file(), f"Missing {cfg_path}"
    cfg = bfm.load_posting_guard_config(cfg_path)
    assert cfg["error"] == ""
    assert cfg["enabled"] is True
    assert cfg["blocked_window_bkk"] == "22:30-07:30"
    assert cfg["min_same_channel_gap_minutes"] == 240
    fallback = bfm._parse_simple_yaml_kv(cfg_path.read_text(encoding="utf-8"))
    assert fallback["enabled"] == cfg["enabled"]
    assert fallback["blocked_window_bkk"] == cfg["blocked_window_bkk"]
    assert fallback["min_same_channel_gap_minutes"] == cfg["min_same_channel_gap_minutes"]


def test_posting_guard_blocks_quiet_window_without_dropping_queue_item(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    midnight_dt = datetime(2026, 12, 28, 0, 35, 0, tzinfo=BANGKOK_TZ)
    exit_dt = datetime(2026, 12, 28, 7, 30, 0, tzinfo=BANGKOK_TZ)
    clock = {"ts": midnight_dt.timestamp()}
    monkeypatch.setattr(bfm.time, "time", lambda: clock["ts"])
    monkeypatch.setattr(bfm, "now_bkk", lambda: datetime.fromtimestamp(clock["ts"], tz=BANGKOK_TZ))

    vpath, cpath = _seed_episode(
        isolated_env["queue_dir"],
        ep="EP90",
        state="SCHEDULED_SLOT",
        slot_dt_bkk=midnight_dt,
        stamped_date="2026-12-28",
    )

    # Tick at 00:35 BKK: TikTok Draft is prepared, live YT/FB publish is deferred until 07:30 BKK.
    bfm.tick_once()
    assert len(isolated_env["tiktok_calls"]) == 1
    assert len(isolated_env["ytfb_calls"]) == 0
    assert vpath.is_file() and cpath.is_file()
    out = capsys.readouterr().out
    assert "posting guard deferred live publish" in out
    assert "blocked_window_bkk:22:30-07:30" in out

    qcon = bfm.get_db()
    row90 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP90'").fetchone())
    qcon.close()
    assert row90["state"] == "AWAITING_YTFB_ONLY"
    assert abs(row90["ytfb_next_retry_ts"] - exit_dt.timestamp()) < 1.0

    # Tick at 07:29 BKK: still blocked.
    clock["ts"] = datetime(2026, 12, 28, 7, 29, 0, tzinfo=BANGKOK_TZ).timestamp()
    bfm.tick_once()
    assert len(isolated_env["ytfb_calls"]) == 0

    # Tick at 07:30 BKK: allowed -> live YT/FB publishes and cleans up!
    clock["ts"] = exit_dt.timestamp()
    bfm.tick_once()
    assert isolated_env["ytfb_calls"] == [("black_liquidity", "EP90")]
    assert not vpath.exists() and not cpath.exists()


def test_posting_guard_enforces_same_channel_gap_and_ceo_override(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now_dt = datetime(2026, 12, 28, 18, 0, 0, tzinfo=BANGKOK_TZ)
    last_post_dt = datetime(2026, 12, 28, 17, 58, 0, tzinfo=BANGKOK_TZ)  # 2 min ago!
    monkeypatch.setattr(bfm.time, "time", lambda: now_dt.timestamp())
    monkeypatch.setattr(bfm, "now_bkk", lambda: now_dt)

    qcon = bfm.get_db()
    qcon.execute(
        "INSERT INTO bl_completed_log (account, ep, publish_id, cleaned_at, yt_url, fb_url, slot_date_bkk, slot_time_bkk, published_ts) "
        "VALUES ('black_liquidity', 'EP88', 'pid88', ?, 'https://yt', 'https://fb', '2026-12-28', '17:58', ?)",
        (bfm.now_iso(), last_post_dt.timestamp()),
    )
    qcon.commit()

    # Normal item: blocked (< 240 min gap)
    allowed, reason, next_ts = bfm.check_posting_guard(
        qcon, {"account": "black_liquidity", "ep": "EP91", "approval_mode": "queue", "ceo_override": 0}, now_dt.timestamp()
    )
    assert allowed is False
    assert "min_same_channel_gap:" in reason
    assert abs(next_ts - (last_post_dt.timestamp() + 240 * 60)) < 1.0

    # Different channel: allowed
    allowed_other, _, _ = bfm.check_posting_guard(
        qcon, {"account": "mypasakon", "ep": "MP01", "approval_mode": "queue", "ceo_override": 0}, now_dt.timestamp()
    )
    assert allowed_other is True

    # If last_post + 240m lands inside quiet window (20:00 + 4h = 00:00), next_ts pushes to 07:30 BKK!
    late_post_dt = datetime(2026, 12, 28, 20, 0, 0, tzinfo=BANGKOK_TZ)
    at_2100 = datetime(2026, 12, 28, 21, 0, 0, tzinfo=BANGKOK_TZ)
    qcon.execute("UPDATE bl_completed_log SET published_ts=? WHERE ep='EP88'", (late_post_dt.timestamp(),))
    qcon.commit()
    allowed_late, _, next_ts_late = bfm.check_posting_guard(
        qcon, {"account": "black_liquidity", "ep": "EP91", "approval_mode": "queue", "ceo_override": 0}, at_2100.timestamp()
    )
    assert allowed_late is False
    assert abs(next_ts_late - datetime(2026, 12, 29, 7, 30, 0, tzinfo=BANGKOK_TZ).timestamp()) < 1.0

    # Explicit ceo_override=1 AND approval_mode='urgent' bypass both window and spacing gap!
    midnight_dt = datetime(2026, 12, 28, 0, 45, 0, tzinfo=BANGKOK_TZ)
    assert bfm.check_posting_guard(
        qcon, {"account": "black_liquidity", "ep": "EP92", "ceo_override": 1, "approval_mode": "queue"}, midnight_dt.timestamp()
    )[0] is True
    assert bfm.check_posting_guard(
        qcon, {"account": "black_liquidity", "ep": "EP93", "ceo_override": 0, "approval_mode": "urgent"}, midnight_dt.timestamp()
    )[0] is True
    qcon.close()

    # End-to-end: approval_mode='urgent' at 00:45 BKK publishes immediately without deferral
    monkeypatch.setattr(bfm.time, "time", lambda: midnight_dt.timestamp())
    monkeypatch.setattr(bfm, "now_bkk", lambda: midnight_dt)
    _seed_episode(isolated_env["queue_dir"], ep="EP93", state="SCHEDULED_SLOT", slot_dt_bkk=midnight_dt, stamped_date="2026-12-28")
    qcon2 = bfm.get_db()
    qcon2.execute("UPDATE bl_episodes SET approval_mode='urgent' WHERE ep='EP93'")
    qcon2.commit()
    qcon2.close()
    bfm.tick_once()
    assert isolated_env["ytfb_calls"] == [("black_liquidity", "EP93")]
    assert "posting guard deferred" not in capsys.readouterr().out


def test_stage2_upload_failure_logs_sanitized_500_char_tail(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now_dt = datetime(2026, 12, 28, 16, 0, 0, tzinfo=BANGKOK_TZ)
    monkeypatch.setattr(bfm.time, "time", lambda: now_dt.timestamp())
    monkeypatch.setattr(bfm, "now_bkk", lambda: now_dt)
    _seed_episode(isolated_env["queue_dir"], ep="EP94", state="SCHEDULED_SLOT", slot_dt_bkk=now_dt, stamped_date="2026-12-28")

    # 700-char stderr/stdout with a secret and a unique marker 420 chars from the end (> 300, <= 500)
    marker = "MARKER_AT_420_CHARS"
    detail = ("P" * 280) + marker + (" Authorization: Bearer SUPER_SECRET_99 ") + ("E" * 360)
    monkeypatch.setattr(bfm, "upload_to_tiktok_draft", lambda *a: (False, "", detail))

    qcon = bfm.get_db()
    row94 = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP94'").fetchone())
    bfm.execute_due_scheduled_episode(qcon, row94)
    qcon.close()

    out = capsys.readouterr().out
    assert marker in out, "Expected up to 500 chars of sanitized failure tail to be logged"
    assert "SUPER_SECRET_99" not in out
    assert "[REDACTED]" in out
    fail_line = next(ln for ln in out.splitlines() if "TikTok Draft upload failed" in ln)
    logged_tail = fail_line.split("retry_in=300s): ", 1)[1]
    assert len(logged_tail) <= 500
    assert len(logged_tail) > 300


def test_raise_stage3_copy_post_card_always_passes_explicit_options_with_or_without_cover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bfm, "QUEUE_DIR", tmp_path)
    captured: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: Any) -> Any:
        captured.append(cmd)
        return SimpleNamespace(returncode=0, stdout="Q-20261230-1100-beef\n", stderr="")

    monkeypatch.setattr(bfm.subprocess, "run", fake_run)
    cover = tmp_path / "mypasakon_EP10_cover.jpg"
    cover.write_bytes(b"jpg-bytes")

    base_row = {
        "account": "mypasakon",
        "ep": "EP10",
        "project": "MyPasakon",
        "channel_label": "MyPasakon",
        "title": "Test Title",
        "description": "Body\n\n#mypasakon #fx #gold #trade",
        "cover_file": cover.name,
    }
    bfm.raise_stage3_copy_post_card(base_row, "v_inbox~v2.1", "ลง 19:00 น.")
    bfm.raise_stage3_copy_post_card({**base_row, "cover_file": "missing.jpg"}, "v_inbox~v2.2", "ลง 19:00 น.")

    assert len(captured) == 2
    cmd_with_cover, cmd_no_cover = captured
    assert "--media" in cmd_with_cover and cmd_with_cover[cmd_with_cover.index("--media") + 1] == str(cover)
    assert "--media" not in cmd_no_cover

    for cmd in captured:
        opts = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--option"]
        assert opts == ["ยืนยันโพสต์ลง TikTok แล้ว", "ขอแก้ข้อความ/ปกใหม่"]
        assert "--recommended" in cmd and cmd[cmd.index("--recommended") + 1] == "1"


def test_reconcile_missing_copy_post_cards_backfills_idempotently_and_skips_completed(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 30, 12, 0, 0, tzinfo=BANGKOK_TZ)
    monkeypatch.setattr(bfm.time, "time", lambda: now_dt.timestamp())
    monkeypatch.setattr(bfm, "now_bkk", lambda: now_dt)
    bfm._RECONCILE_BACKOFF.clear()

    # Add template/fields_json columns to offline console.db for lookup checks
    ccon = sqlite3.connect(str(isolated_env["console_db"]))
    ccon.execute("ALTER TABLE run_questions ADD COLUMN template TEXT")
    ccon.execute("ALTER TABLE run_questions ADD COLUMN fields_json TEXT")
    # 1. Existing pending copy_post card for EP96 (must be linked & NOT duplicated!)
    ccon.execute(
        "INSERT INTO run_questions (id, status, template, fields_json) VALUES (?, 'pending', 'copy_post', ?)",
        ("Q-20261230-1100-aaaa", json.dumps({"publish_id": "pid_ep96_existing"})),
    )
    # 2. Expired copy_post card for EP97 (must backfill ONCE!)
    ccon.execute(
        "INSERT INTO run_questions (id, status, template, fields_json) VALUES (?, 'expired', 'copy_post', ?)",
        ("Q-20261229-1100-dead", json.dumps({"publish_id": "pid_ep97_expired"})),
    )
    ccon.commit()
    ccon.close()

    # EP95: active AWAITING_YTFB_ONLY draft in SEND_TO_USER_INBOX with NO card -> MUST backfill ONCE
    _seed_episode(isolated_env["queue_dir"], ep="EP95", state="AWAITING_YTFB_ONLY", publish_id="pid_ep95_missing", stamped_date="2026-12-30")
    # EP96: active draft with NO stage3_card_id in bl_queue.db, but pending card already exists in console.db -> LINK ONLY
    _seed_episode(isolated_env["queue_dir"], ep="EP96", state="AWAITING_YTFB_ONLY", publish_id="pid_ep96_existing", stamped_date="2026-12-30")
    # EP97: completed row in SEND_TO_USER_INBOX with expired card -> MUST backfill ONCE
    _seed_episode(isolated_env["queue_dir"], ep="EP97", state="AWAITING_YTFB_ONLY", publish_id="pid_ep97_expired", stamped_date="2026-12-30")
    # EP98: PUBLISH_COMPLETE in ledger -> MUST SKIP
    _seed_episode(isolated_env["queue_dir"], ep="EP98", state="AWAITING_YTFB_ONLY", publish_id="pid_ep98_done", stamped_date="2026-12-30")

    qcon = bfm.get_db()
    qcon.execute("UPDATE bl_episodes SET stage3_card_id='Q-20261229-1100-dead' WHERE ep='EP97'")
    for pid, ep, st in (
        ("pid_ep95_missing", "EP95", "SEND_TO_USER_INBOX"),
        ("pid_ep96_existing", "EP96", "SEND_TO_USER_INBOX"),
        ("pid_ep97_expired", "EP97", "SEND_TO_USER_INBOX"),
        ("pid_ep98_done", "EP98", "PUBLISH_COMPLETE"),
    ):
        qcon.execute(
            "INSERT INTO tiktok_slot_ledger (account, publish_id, ep, uploaded_ts, status, checked_ts, copy_post_card_id) VALUES ('black_liquidity', ?, ?, ?, ?, ?, '')",
            (pid, ep, int(now_dt.timestamp()), st, now_dt.timestamp()),
        )
    # Also add one completed-log row sitting in SEND_TO_USER_INBOX with no card (and cover unlinked)
    qcon.execute(
        "INSERT INTO tiktok_slot_ledger (account, publish_id, ep, uploaded_ts, status, checked_ts, copy_post_card_id) VALUES ('black_liquidity', 'pid_ep99_comp', 'EP99', ?, 'SEND_TO_USER_INBOX', ?, '')",
        (int(now_dt.timestamp()), now_dt.timestamp()),
    )
    qcon.execute(
        "INSERT INTO bl_completed_log (account, ep, publish_id, cleaned_at, slot_date_bkk, slot_time_bkk, published_ts, copy_post_card_id) VALUES ('black_liquidity', 'EP99', 'pid_ep99_comp', ?, '2026-12-30', '16:00', ?, '')",
        (bfm.now_iso(), now_dt.timestamp()),
    )
    qcon.commit()

    # Override fake_stage3 to allow empty cover_file on the completed-log backfill case
    created_calls: list[dict[str, Any]] = []
    def fake_reconcile_card(row: dict[str, Any], pub_id: str, timing_post: str) -> str:
        cid = f"Q-20261230-1200-{len(created_calls) + 1:04x}"
        created_calls.append({"ep": row["ep"], "publish_id": pub_id, "card_id": cid, "timing_post": timing_post})
        return cid

    monkeypatch.setattr(bfm, "raise_stage3_copy_post_card", fake_reconcile_card)

    con_ro = sqlite3.connect(isolated_env["console_db"].as_uri() + "?mode=ro", uri=True)
    con_ro.row_factory = sqlite3.Row
    first = bfm.reconcile_missing_copy_post_cards(qcon, con_ro, now_f=now_dt.timestamp())
    second = bfm.reconcile_missing_copy_post_cards(qcon, con_ro, now_f=now_dt.timestamp())
    con_ro.close()

    assert {c["ep"] for c in created_calls} == {"EP95", "EP97", "EP99"}
    assert len(first) == 3
    assert second == []

    # Verify idempotent persistence across both tables
    row96 = dict(qcon.execute("SELECT stage3_card_id FROM bl_episodes WHERE ep='EP96'").fetchone())
    assert row96["stage3_card_id"] == "Q-20261230-1100-aaaa"
    l95 = dict(qcon.execute("SELECT copy_post_card_id FROM tiktok_slot_ledger WHERE publish_id='pid_ep95_missing'").fetchone())
    assert l95["copy_post_card_id"]
    c99 = dict(qcon.execute("SELECT copy_post_card_id FROM bl_completed_log WHERE publish_id='pid_ep99_comp'").fetchone())
    assert c99["copy_post_card_id"]
    qcon.close()


def test_reconcile_skips_ancient_and_cancelled_copy_post_cards(
    isolated_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_dt = datetime(2026, 12, 30, 12, 0, 0, tzinfo=BANGKOK_TZ)
    now_ts = now_dt.timestamp()
    ancient_ts = int(now_ts - (bfm.RECONCILE_MAX_AGE_S + 3600.0))
    fresh_ts = int(now_ts - 3600.0)
    monkeypatch.setattr(bfm.time, "time", lambda: now_ts)
    monkeypatch.setattr(bfm, "now_bkk", lambda: now_dt)
    bfm._RECONCILE_BACKOFF.clear()

    ccon = sqlite3.connect(str(isolated_env["console_db"]))
    ccon.execute("ALTER TABLE run_questions ADD COLUMN template TEXT")
    ccon.execute("ALTER TABLE run_questions ADD COLUMN fields_json TEXT")
    ccon.executemany(
        "INSERT INTO run_questions (id, status, template, fields_json) VALUES (?, ?, 'copy_post', ?)",
        [
            ("Q-20261230-1100-c001", "cancelled", json.dumps({"publish_id": "pid_ep81_cancel_ref"})),
            ("Q-20261230-1100-c002", "cancelled", json.dumps({"publish_id": "pid_ep82_cancel_lookup"})),
            ("Q-20261230-1100-e001", "expired", json.dumps({"publish_id": "pid_ep83_expired"})),
        ],
    )
    ccon.commit()
    ccon.close()

    _seed_episode(isolated_env["queue_dir"], ep="EP80", state="AWAITING_YTFB_ONLY", publish_id="pid_ep80_ancient_ep", stamped_date="2026-12-26")
    _seed_episode(isolated_env["queue_dir"], ep="EP81", state="AWAITING_YTFB_ONLY", publish_id="pid_ep81_cancel_ref", stamped_date="2026-12-30")
    _seed_episode(isolated_env["queue_dir"], ep="EP82", state="AWAITING_YTFB_ONLY", publish_id="pid_ep82_cancel_lookup", stamped_date="2026-12-30")
    _seed_episode(isolated_env["queue_dir"], ep="EP83", state="AWAITING_YTFB_ONLY", publish_id="pid_ep83_expired", stamped_date="2026-12-30")

    qcon = bfm.get_db()
    qcon.execute("UPDATE bl_episodes SET stage3_card_id='Q-20261230-1100-c001' WHERE ep='EP81'")
    qcon.execute("UPDATE bl_episodes SET stage3_card_id='Q-20261230-1100-e001' WHERE ep='EP83'")
    for pid, ep, up_ts in (
        ("pid_ep80_ancient_ep", "EP80", ancient_ts),
        ("pid_ep84_ancient_comp", "EP84", ancient_ts),
        ("pid_ep81_cancel_ref", "EP81", fresh_ts),
        ("pid_ep82_cancel_lookup", "EP82", fresh_ts),
        ("pid_ep83_expired", "EP83", fresh_ts),
    ):
        qcon.execute(
            "INSERT INTO tiktok_slot_ledger (account, publish_id, ep, uploaded_ts, status, checked_ts, copy_post_card_id) VALUES ('black_liquidity', ?, ?, ?, 'SEND_TO_USER_INBOX', ?, '')",
            (pid, ep, up_ts, now_ts),
        )
    qcon.execute(
        "INSERT INTO bl_completed_log (account, ep, publish_id, cleaned_at, slot_date_bkk, slot_time_bkk, published_ts, copy_post_card_id) VALUES ('black_liquidity', 'EP84', 'pid_ep84_ancient_comp', ?, '2026-12-26', '16:00', ?, '')",
        (bfm.now_iso(), float(ancient_ts)),
    )
    qcon.commit()

    created_eps: list[str] = []

    def fake_card(row: dict[str, Any], pub_id: str, timing_post: str) -> str:
        created_eps.append(row["ep"])
        return f"Q-20261230-1200-f{len(created_eps):03x}"

    monkeypatch.setattr(bfm, "raise_stage3_copy_post_card", fake_card)

    con_ro = sqlite3.connect(isolated_env["console_db"].as_uri() + "?mode=ro", uri=True)
    con_ro.row_factory = sqlite3.Row
    res = bfm.reconcile_missing_copy_post_cards(qcon, con_ro, now_f=now_ts)
    con_ro.close()

    # Ancient (>72h) and cancelled cards stay skipped/settled; expired card still recreates once.
    assert created_eps == ["EP83"]
    assert res == ["Q-20261230-1200-f001"]
    row82 = dict(qcon.execute("SELECT stage3_card_id FROM bl_episodes WHERE ep='EP82'").fetchone())
    assert row82["stage3_card_id"] == "Q-20261230-1100-c002"
    qcon.close()
