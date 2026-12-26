"""Tests for O-20261226-1936-a1a1: /run quiet/wake mode, copy_post, client_copy, and multi-channel poster flow."""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mailbox
from tools import ask_run, bl_flow_manager as bfm, client_copy_card, escalation_watch, mail_wake_sweep, org_pipes, owner_relay
from tools.poster_smart_queue import BANGKOK_TZ

BANNED_CHARS = ("—", "–", "…", "“", "”", "‘", "’", "«", "»", "·", "→", "←", "×")


def _assert_no_banned(text: str) -> None:
    for ch in BANNED_CHARS:
        assert ch not in text, f"Found banned HumanVoice char {ch!r} in: {text!r}"


# ---------------------------------------------------------------------------
# 1. ask_run.py: --delivery / --quiet, copy_post, client_copy, review 2-media
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fallback_agents_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """In sparse worktrees where policies/agents.yaml is omitted, fall back to the main checkout's copy."""
    if not ask_run.AGENTS_POLICY.is_file():
        main_policy = Path("/opt/MoonieXHQ/Agents/Core/policies/agents.yaml")
        if main_policy.is_file():
            monkeypatch.setattr(ask_run, "AGENTS_POLICY", main_policy)


def _c_level_env() -> dict[str, str]:
    return {"CXO_ROLE": "cmo", "CXO_SESSION_ID": "aabbccdd", "ORG_HOST": "contabo"}


def test_ask_run_quiet_and_delivery_modes(capsys: pytest.CaptureFixture[str]) -> None:
    # --quiet shorthand on ask
    rc = ask_run.main([
        "ask", "--quiet", "--dry-run", "--host", "contabo",
        "--session", "cmo-aabbccdd", "--role", "cmo",
        "--question", "ยืนยันโพสต์แล้วหรือยัง",
        "--option", "ยืนยันโพสต์แล้ว", "--option", "ยังไม่โพสต์",
        "--why", "ทดสอบ quiet mode",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["delivery"] == "quiet"

    # --delivery wake explicit on ask
    rc = ask_run.main([
        "ask", "--delivery", "wake", "--dry-run", "--host", "contabo",
        "--session", "cmo-aabbccdd", "--role", "cmo",
        "--question", "เลือกแนวทาง",
        "--option", "ทาง A", "--option", "ทาง B",
        "--why", "ทดสอบ wake mode",
    ])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["delivery"] == "wake"

    # --quiet on create
    rc = ask_run.main([
        "create", "--quiet", "--dry-run", "--host", "contabo",
        "--session", "cmo-aabbccdd", "--role", "cmo",
        "--command", "echo ok", "--why", "ทดสอบ quiet command",
    ])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["delivery"] == "quiet"

    # conflict: --quiet + --delivery wake -> refused (exit 2)
    rc = ask_run.main([
        "ask", "--quiet", "--delivery", "wake", "--dry-run", "--host", "contabo",
        "--session", "cmo-aabbccdd", "--role", "cmo",
        "--question", "ทดสอบ conflict",
        "--option", "A", "--option", "B", "--why", "test",
    ])
    assert rc == ask_run.EXIT_REFUSED
    assert "invalid_delivery" in capsys.readouterr().err

    # invalid --delivery choice
    with pytest.raises(SystemExit):
        ask_run.main(["ask", "--delivery", "silent", "--question", "x", "--option", "a", "--option", "b", "--why", "y"])


def test_ask_run_copy_post_template_and_limits() -> None:
    fields = {
        "title": "EP.14 Fake Broker Bust",
        "channel": "Black Liquidity",
        "episode": "EP.14",
        "timing_post": "ลง 16:00 น.",
        "caption_text": "บรรทัดแรก\nบรรทัดสอง\n#blackliquidity #forex #scam #news",
        "publish_id": "v_inbox_file~v2.123",
    }
    tpl, validated = ask_run.validate_card_template("copy_post", fields)
    assert tpl == "copy_post"
    assert validated == fields

    bad = dict(fields, caption_text="x" * 2201)
    with pytest.raises(ask_run.Refused, match="caption_text"):
        ask_run.validate_card_template("copy_post", bad)


@pytest.mark.parametrize("bad_ep,bad_copy", [
    ("EP.01-03", "EP.01-03 Title\nVideo: https://drive.google.com/v\nCover: https://drive.google.com/c"),
    ("EP.01", "EP.01 และ EP.02\nVideo: https://drive.google.com/v\nCover: https://drive.google.com/c"),
    ("EP1-2", "EP1-2 Title\nVideo: https://drive.google.com/v\nCover: https://drive.google.com/c"),
    ("EP.01", "EP1, 2 Title\nVideo: https://drive.google.com/v\nCover: https://drive.google.com/c"),
    ("EP.01", "EP1/2 Title\nVideo: https://drive.google.com/v\nCover: https://drive.google.com/c"),
])
def test_client_copy_rejects_multi_ep(bad_ep: str, bad_copy: str) -> None:
    fields = {
        "title": "Test",
        "client_name": "XM",
        "episode": bad_ep,
        "video_drive_url": "https://drive.google.com/video",
        "cover_drive_url": "https://drive.google.com/cover",
        "copy_text": bad_copy,
    }
    with pytest.raises(ask_run.Refused, match="multi_ep_not_allowed"):
        ask_run.validate_card_template("client_copy", fields)


@pytest.mark.parametrize("filler", ask_run.CLIENT_COPY_FILLER_PHRASES)
def test_client_copy_rejects_conversational_filler(filler: str) -> None:
    fields = {
        "title": "Intro",
        "client_name": "XM",
        "episode": "EP.01",
        "video_drive_url": "https://drive.google.com/video",
        "cover_drive_url": "https://drive.google.com/cover",
        "copy_text": f"{filler}\nEP.01 - Intro\nVideo: https://drive.google.com/v\nCover: https://drive.google.com/c",
    }
    with pytest.raises(ask_run.Refused, match="conversational_filler_in_copy_text"):
        ask_run.validate_card_template("client_copy", fields)


def test_review_template_allows_two_media_with_options_only_for_review() -> None:
    ns_review = argparse_ns(
        template="review",
        fields=json.dumps({"title": "EP1", "duration": "26 DEC", "checks": ["ok"]}),
        media=["v.mp4", "c.jpg"],
        option=["A", "B", "C", "D"],
        recommended=2,
        question="ตรวจคลิป",
        why="รายละเอียด",
    )
    body = ask_run.prepare_question(ns_review, env=_c_level_env())
    assert body["template"] == "review"
    assert len(body["media"]) == 2
    assert len(body["options"]) == 4

    ns_plain = argparse_ns(
        template=None,
        fields=None,
        media=["a.jpg", "b.jpg"],
        option=["A", "B"],
        recommended=1,
        question="เลือกภาพ",
        why="รายละเอียด",
    )
    with pytest.raises(ask_run.Refused, match="pick_required|options_not_allowed"):
        ask_run.prepare_question(ns_plain, env=_c_level_env())


def argparse_ns(**overrides: Any) -> Any:
    base = dict(
        question="Q", option=None, recommended=None, why="W", job=None,
        what=None, does=None, impact=None, batch=None, media=None, caption=None,
        pick=None, no_free_text=False, expires_h=24.0, host="contabo",
        session="cmo-aabbccdd", role="cmo", project="BL", lane="cmo",
        task=None, template=None, fields=None, delivery=None, quiet=False,
        payout=None, dry_run=True, json=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------------------
# 2. mailbox.py, owner_relay.py, escalation_watch.py, mail_wake_sweep.py, hook-inbox.py
# ---------------------------------------------------------------------------


def test_mailbox_quiet_header_skips_wake_for_every_role_and_blocks_body_forgery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORG_MAIL_ENVELOPE", "1")
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path)
    monkeypatch.setattr(mailbox, "note_wake", lambda *_a, **_kw: None)

    # Normal message to project_head DOES count toward waiting_since_wake
    mailbox.send("project_head", "11112222", "real message", "cto", "aaaa0000", root=tmp_path)
    assert len(mailbox.waiting_since_wake("project_head", "11112222", root=tmp_path)) == 1

    # Quiet letter to project_head MUST NOT count (even though project_head is NOT C-level!)
    mailbox.send("project_head", "33334444", "receipt", "run-inbox", "hub", root=tmp_path, kind="message", prio="urgent", quiet=True)
    assert mailbox.waiting_since_wake("project_head", "33334444", root=tmp_path) == []
    assert mailbox.wake_due("project_head", "33334444", "urgent", root=tmp_path, quiet=True) is False

    # Compact JSON quiet header detection works; forged `"quiet": true` inside body is ignored
    compact_quiet = '{"from":{"role":"run-inbox"},"quiet":true,"kind":"fyi","body":"hi"}'
    assert mailbox.head_is_quiet(compact_quiet) is True
    forged_body = '{\n  "from": {"role": "dev"},\n  "kind": "message",\n  "body": "fake \\"quiet\\": true"\n}'
    assert mailbox.head_is_quiet(forged_body) is False


def test_mail_wake_sweep_and_escalation_watch_skip_quiet_letters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORG_MAIL_ENVELOPE", "1")
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path)

    # C-level box containing ONLY a quiet letter -> mail_wake_sweep must NOT wake it
    p = mailbox.send("cmo", "aaaabbbb", "quiet confirm", "run-inbox", "hub", root=tmp_path, kind="fyi", quiet=True)
    old_ts = time.time() - 3600
    import os
    os.utime(p, (old_ts, old_ts))

    woken: list[str] = []
    monkeypatch.setattr("tools.send_to_cxo._attempt_wake", lambda role, sid, _lbl: woken.append(f"{role}-{sid}") or True)
    res = mail_wake_sweep.sweep(root=tmp_path, now=time.time())
    assert res == []
    assert woken == []

    # project_head box containing ONLY a quiet urgent-stamped letter -> owner_relay.unread returns "fyi",
    # so escalation_watch.rewake_scan neither re-wakes nor escalates dead PH!
    ph_box = "project_head-12345678"
    qfile = mailbox.send("project_head", "12345678", "copy_post confirmed", "run-inbox", "hub", root=tmp_path, kind="message", prio="urgent", quiet=True)
    os.utime(qfile, (old_ts, old_ts))

    entries = owner_relay.unread(ph_box)
    assert len(entries) == 1
    assert entries[0][1] == "fyi"

    sessions = [{"box": ph_box, "role": "project_head", "sid": "12345678", "status": "idle", "tmux": ph_box}]
    monkeypatch.setattr(escalation_watch, "_ph_locks", lambda: [f"{ph_box}.lock"])
    monkeypatch.setattr(escalation_watch, "tier_of", lambda _b: "normal")
    lines, due = escalation_watch.rewake_scan(sessions, time.time(), {})
    assert due == []
    assert lines == []


def test_hook_inbox_prints_full_ceo_comment_from_quiet_letter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("hook_inbox", ROOT / "scripts" / "hook-inbox.py")
    assert spec and spec.loader
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)

    long_note = "บรรทัด 1\n" + ("ข้อความจาก CEO " * 60)
    letter = {
        "id": "L-1226-1936-abcd",
        "kind": "fyi",
        "prio": "normal",
        "quiet": True,
        "sent_at": "2026-12-26T12:36:00Z",
        "from": {"role": "run-inbox", "session_id": "hub"},
        "card_id": "Q-20261226-1936-0001",
        "body": "CEO tapped ยืนยันโพสต์แล้ว on Q-20261226-1936-0001 (note cut at 120 chars)",
        "answer": {"text": long_note},
    }
    monkeypatch.setenv("ORG_MAIL_ENVELOPE", "1")
    rendered = hook._render_letters([letter])
    assert "Q-20261226-1936-0001" in rendered
    assert "CEO note in full" in rendered
    assert long_note.splitlines()[1][:200] in rendered


# ---------------------------------------------------------------------------
# 3. tools/client_copy_card.py + config/org-pipes.yaml
# ---------------------------------------------------------------------------


def test_client_copy_pipe_registered_and_valid(capsys: pytest.CaptureFixture[str]) -> None:
    import yaml
    pipes = org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")
    by_id = {p["id"]: p for p in pipes}
    assert "client-copy-card" in by_id
    row = by_id["client-copy-card"]
    assert row["owner_lane"] == "cmo"
    assert row["status"] == "working"
    assert row["tool"] == "tools/client_copy_card.py"
    raw_pipes = yaml.safe_load((ROOT / "config" / "org-pipes.yaml").read_text(encoding="utf-8"))["pipes"]
    raw_row = next(p for p in raw_pipes if p["id"] == "client-copy-card")
    assert raw_row["card"] == "client_copy"

    rc = client_copy_card.main([
        "--client-name", "XM",
        "--episode", "EP.01",
        "--title", "Intro Rebate",
        "--video-drive-url", "https://drive.google.com/video1",
        "--cover-drive-url", "https://drive.google.com/cover1",
        "--session", "cmo-aabbccdd",
        "--role", "cmo",
        "--host", "contabo",
        "--dry-run",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["template"] == "client_copy"
    assert payload["delivery"] == "quiet"
    assert payload["fields"]["copy_text"] == (
        "EP.01 - Intro Rebate\n"
        "Video: https://drive.google.com/video1\n"
        "Cover: https://drive.google.com/cover1"
    )
    _assert_no_banned(payload["question"])
    _assert_no_banned(payload["why"])

    # Rejects greeting filler
    rc_bad = client_copy_card.main([
        "--client-name", "XM",
        "--episode", "EP.01",
        "--title", "Intro",
        "--video-drive-url", "https://drive.google.com/v",
        "--cover-drive-url", "https://drive.google.com/c",
        "--copy-text", "สวัสดีครับ ส่งคลิปให้ตรวจ\nhttps://drive.google.com/v",
        "--dry-run",
    ])
    assert rc_bad == ask_run.EXIT_REFUSED
    assert "conversational_filler_in_copy_text" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 4. Multi-channel bl_flow_manager Stage 1 -> Stage 2 wake -> Stage 3 copy_post
# ---------------------------------------------------------------------------


def test_bl_flow_stage1_attaches_video_and_cover_for_any_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bfm, "QUEUE_DIR", tmp_path)
    captured: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: Any) -> Any:
        captured.append(cmd)
        return SimpleNamespace(returncode=0, stdout="Q-20261226-1936-abcd\nhttps://terminal.mooniex.com/run#Q-20261226-1936-abcd\n", stderr="")

    monkeypatch.setattr(bfm.subprocess, "run", fake_run)
    for acc, proj, ch, tag in (
        ("black_liquidity", "BlackLiquidity", "Black Liquidity", "#blackliquidity"),
        ("mypasakon", "MyPasakon", "MyPasakon", "#mypasakon"),
        ("ilag", "ILAG", "ILAG", "#ilag"),
    ):
        v = tmp_path / f"{acc}_EP01.mp4"
        c = tmp_path / f"{acc}_EP01_cover.jpg"
        v.write_bytes(b"mp4")
        c.write_bytes(b"jpg")
        qid = bfm.raise_stage1_card({
            "account": acc,
            "ep": "EP01",
            "project": proj,
            "channel_label": ch,
            "short_date": "26 DEC",
            "title": "Test Title",
            "description": f"Test description body\n\n{tag} #a #b #c",
            "video_file": v.name,
            "cover_file": c.name,
        })
        assert qid == "Q-20261226-1936-abcd"
        cmd = captured[-1]
        media_args = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--media"]
        assert media_args == [str(v), str(c)], f"{acc} must attach BOTH video and cover!"
        assert "--template" in cmd and cmd[cmd.index("--template") + 1] == "review"
        why_txt = cmd[cmd.index("--why") + 1]
        assert "Test Title" in why_txt and tag in why_txt
        assert "Telegram" not in " ".join(cmd)
        # Check all newly authored text flags for banned HumanVoice chars (legacy REVIEW_CARD_OPTIONS unchanged)
        for flag in ("--what", "--does", "--impact", "--question", "--why", "--fields"):
            _assert_no_banned(cmd[cmd.index(flag) + 1])


def test_bl_flow_stage2_draft_ok_creates_stage3_before_cleanup_and_wakes_cmo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qdir = tmp_path / "queue"
    qdir.mkdir()
    cdir = tmp_path / "console"
    cdir.mkdir()
    locks = tmp_path / "state" / "locks"
    locks.mkdir(parents=True)
    (locks / "cmo-active").write_text("deadbeef\n", encoding="utf-8")

    monkeypatch.setattr(bfm, "AGENTS_CORE", tmp_path)
    monkeypatch.setattr(bfm, "QUEUE_DIR", qdir)
    monkeypatch.setattr(bfm, "QUEUE_DB", qdir / "bl_queue.db")
    monkeypatch.setattr(bfm, "CONSOLE_DATA_DIR", cdir)
    monkeypatch.setattr(bfm, "MAIL_OUTBOX", cdir / "outbox.jsonl")
    monkeypatch.setattr(bfm, "MAIL_CURSOR", cdir / "cursor.json")
    monkeypatch.setattr(bfm, "drain_ep_inbox", lambda *_a, **_kw: None)
    monkeypatch.setattr(bfm, "send_to_ceo", lambda _msg: {"ok": True})
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "state" / "inbox")

    v = qdir / "mypasakon_EP09.mp4"
    c = qdir / "mypasakon_EP09_cover.jpg"
    v.write_bytes(b"video")
    c.write_bytes(b"cover")

    ask_cmds: list[list[str]] = []
    agy_msgs: list[str] = []
    wakes: list[tuple[str, str, str]] = []

    def fake_sub_run(cmd: list[str], **_kw: Any) -> Any:
        if cmd and cmd[0] == "systemctl":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if bfm.ASK_RUN in cmd:
            # Cover MUST still exist on disk when Stage 3 card is raised!
            assert c.is_file(), "Cover was deleted before Stage 3 copy_post card was created!"
            ask_cmds.append(cmd)
            return SimpleNamespace(returncode=0, stdout="Q-20261226-1936-cafe\n", stderr="")
        raise AssertionError(f"unexpected subprocess: {cmd}")

    monkeypatch.setattr(bfm.subprocess, "run", fake_sub_run)
    monkeypatch.setattr(bfm, "_send_agy_message", lambda _r, msg: agy_msgs.append(msg))
    monkeypatch.setattr("tools.send_to_cxo._attempt_wake", lambda r, s, l: wakes.append((r, s, l)) or True)

    qcon = bfm.get_db()
    slot_dt = datetime(2026, 12, 27, 16, 0, 0, tzinfo=BANGKOK_TZ)
    qcon.execute(
        """
        INSERT INTO bl_episodes (
            account, ep, project, channel_label, wake_box, date_label, short_date, title,
            video_file, cover_file, tiktok_caption, description, state, tiktok_only,
            scheduled_slot_ts, slot_date_bkk, slot_time_bkk, stage1_note, stage1_comment_images, updated_at
        ) VALUES ('mypasakon', 'EP09', 'MyPasakon', 'MyPasakon', 'project_head-5e00df47',
                  '27 DEC 26', '27 DEC', 'Gold Strategy', ?, ?, 'cap',
                  'Desc line\n\n#mypasakon #gold #trading #fx', 'SCHEDULED_SLOT', 1,
                  ?, '2026-12-27', '16:00', 'CEO note here', 'img_1.png', ?)
        """,
        (v.name, c.name, slot_dt.timestamp(), bfm.now_iso()),
    )
    qcon.commit()
    row = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP09'").fetchone())
    monkeypatch.setattr(bfm.time, "time", lambda: datetime(2026, 12, 26, 19, 40, 0, tzinfo=BANGKOK_TZ).timestamp())
    bfm.complete_delivery_and_clean(qcon, row, "v_inbox_file~v2.999")
    qcon.close()

    # Cover cleaned AFTER Stage 3 card was created
    assert not v.exists() and not c.exists()
    assert len(ask_cmds) == 1
    cmd = ask_cmds[0]
    assert "--template" in cmd and cmd[cmd.index("--template") + 1] == "copy_post"
    assert "--quiet" in cmd
    assert cmd[cmd.index("--session") + 1] == "cmo-deadbeef"
    assert cmd[cmd.index("--role") + 1] == "cmo"
    fields = json.loads(cmd[cmd.index("--fields") + 1])
    assert fields["channel"] == "MyPasakon"
    assert fields["episode"] == "EP.9"
    assert fields["publish_id"] == "v_inbox_file~v2.999"
    assert "Gold Strategy" in fields["caption_text"] and "#mypasakon" in fields["caption_text"]
    assert fields["timing_post"] == "ลง 27 ธ.ค. 16:00 น."

    # Gmail links to Stage 3 card (zero Telegram)
    mail = json.loads((cdir / "outbox.jsonl").read_text(encoding="utf-8").strip())
    assert mail["thread_id"] == "Q-20261226-1936-cafe"
    assert "/run#Q-20261226-1936-cafe" in mail["body"]
    assert "Telegram" not in mail["body"]

    # Both CMO active box and distinct wake_box woken with publish_id, stage3_card_id, timing_post, CEO note
    assert ("cmo", "deadbeef", "POSTER-STAGE2") in wakes
    assert ("project_head", "5e00df47", "POSTER-STAGE2") in wakes
    assert len(agy_msgs) == 1
    for txt in (agy_msgs[0],):
        assert "v_inbox_file~v2.999" in txt
        assert "Q-20261226-1936-cafe" in txt
        assert "27 ธ.ค. 16:00" in txt
        assert "CEO note here" in txt
        assert "img_1.png" in txt
        _assert_no_banned(txt)


def test_bl_flow_stage2_draft_fail_wakes_cmo_with_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qdir = tmp_path / "queue"
    qdir.mkdir()
    locks = tmp_path / "state" / "locks"
    locks.mkdir(parents=True)
    (locks / "cmo-active").write_text("deadbeef\n", encoding="utf-8")

    monkeypatch.setattr(bfm, "AGENTS_CORE", tmp_path)
    monkeypatch.setattr(bfm, "QUEUE_DIR", qdir)
    monkeypatch.setattr(bfm, "QUEUE_DB", qdir / "bl_queue.db")
    monkeypatch.setattr(bfm, "drain_ep_inbox", lambda *_a, **_kw: None)
    monkeypatch.setattr(bfm, "refresh_active_slot_statuses", lambda *_a, **_kw: None)
    monkeypatch.setattr(bfm, "ensure_episode_header_date_ready", lambda *_a, **_kw: True)
    monkeypatch.setattr(bfm, "send_to_ceo", lambda _msg: {"ok": True})
    monkeypatch.setattr(bfm, "upload_to_tiktok_draft", lambda *_a: (False, "", "TOKEN_REFRESH_FAILED: invalid_grant"))
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "state" / "inbox")

    wakes: list[tuple[str, str, str]] = []
    monkeypatch.setattr("tools.send_to_cxo._attempt_wake", lambda r, s, l: wakes.append((r, s, l)) or True)
    monkeypatch.setattr(bfm, "_send_agy_message", lambda *_a: None)

    v = qdir / "black_liquidity_EP99.mp4"
    v.write_bytes(b"mp4")
    qcon = bfm.get_db()
    qcon.execute(
        """
        INSERT INTO bl_episodes (
            account, ep, project, channel_label, date_label, short_date, title,
            video_file, cover_file, tiktok_caption, description, state,
            scheduled_slot_ts, slot_date_bkk, slot_time_bkk, updated_at, next_retry_ts
        ) VALUES ('black_liquidity', 'EP99', 'BlackLiquidity', 'Black Liquidity',
                  '26 DEC 26', '26 DEC', 'Fail Case', ?, 'c.jpg', 'cap', 'desc #blackliquidity',
                  'SCHEDULED_SLOT', 0, '', '', ?, 0)
        """,
        (v.name, bfm.now_iso()),
    )
    qcon.commit()
    row = dict(qcon.execute("SELECT * FROM bl_episodes WHERE ep='EP99'").fetchone())
    bfm.execute_due_scheduled_episode(qcon, row)
    qcon.close()

    assert ("cmo", "deadbeef", "POSTER-STAGE2") in wakes
    letters = mailbox.peek("cmo", "deadbeef", root=tmp_path / "state" / "inbox")
    assert len(letters) == 1
    assert "STAGE2 DRAFT FAIL" in letters[0]["body"]
    assert "TOKEN_REFRESH_FAILED: invalid_grant" in letters[0]["body"]
    _assert_no_banned(letters[0]["body"])
