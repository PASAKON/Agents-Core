"""Tests for #167 scheduled --at LINE OpenChat posts + 2027 zero-token Festival Cron (O-20261231-1344-e936)."""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import yaml

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import routine_registry as rr  # noqa: E402
from tools import festival_cron as fc, line_group_post as lgp  # noqa: E402


def _write_text(path: Path, body: str = "สวัสดีปีใหม่ครับ\nเติบโตไปด้วยกันครับ\n") -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def _write_png(path: Path, payload: bytes = b"img-v1") -> Path:
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + payload)
    return path


class RecordingWinbox:
    def __init__(self, header_by_slug: dict[str, str] | None = None) -> None:
        self.calls: list[str] = []
        self.sent_payloads: list[tuple[str, bytes, list[bytes]]] = []
        self.header_by_slug = header_by_slug or {
            "mooniex_vip": "(\U0001f319) MoonieX VIP",
            "mooniex_tradetech": "(\U0001f319) MoonieX TradeTech",
            "black_liquidity": "BLACK LIQUIDITY",
        }
        self.fail_on_slug: str | None = None

    def check_ceo_hold(self) -> None:
        self.calls.append("ceo_check")

    def deploy_helper(self) -> str:
        self.calls.append("deploy_helper")
        return "A" * 64

    def tasks_busy(self) -> bool:
        return False

    def take_lease(self, who: str, minutes: int = 15) -> None:
        self.calls.append(f"lease_take:{who}")

    def give_back_lease(self) -> None:
        self.calls.append("lease_give_back")

    def peek(self, post_key: str, local_dir: Path, attempt: int) -> dict:
        self.calls.append(f"peek:{attempt}")
        return {"ok": True, "line_state": "logged_in_ready", "account_sentinel": "G."}

    def stage_payload(self, pf: lgp.PreflightResult, local_dir: Path) -> dict:
        self.calls.append(f"stage:{pf.slug}")
        return {
            "win_dir": r"C:\tmp\job",
            "text_path": r"C:\tmp\job\message_utf8.txt",
            "images": [r"C:\tmp\job\img_0.png"] if pf.images else [],
        }

    def keep_memo_drytest(self, pf: lgp.PreflightResult, staged: dict, local_dir: Path, *, no_send: bool = False) -> dict:
        self.calls.append(f"keep_memo:{pf.slug}")
        return {"ok": True, "header_text": "Keep Memo"}

    def open_group(self, pf: lgp.PreflightResult, staged: dict, local_dir: Path) -> dict:
        self.calls.append(f"open:{pf.slug}")
        return {"ok": True, "header_text": self.header_by_slug[pf.slug]}

    def post_group(self, pf: lgp.PreflightResult, staged: dict, local_dir: Path) -> dict:
        self.calls.append(f"post:{pf.slug}")
        if self.fail_on_slug == pf.slug:
            return {"ok": False, "error": "boom"}
        img_bytes = [Path(img["path"]).read_bytes() for img in pf.images]
        self.sent_payloads.append((pf.alias, pf.text_bytes, img_bytes))
        return {"ok": True, "account_confirmed": "G.", "shot_sent": "shot-sent.png"}


def test_parse_scheduled_at_and_card_builders(tmp_path: Path) -> None:
    utc_iso, th_iso = lgp.parse_scheduled_at("2027-01-01 00:00")
    assert utc_iso == "2026-12-31T17:00:00Z"
    assert th_iso == "2027-01-01T00:00:00+07:00"

    utc2, th2 = lgp.parse_scheduled_at("2027-01-01T00:02:30+07:00")
    assert utc2 == "2026-12-31T17:02:30Z"
    assert th2 == "2027-01-01T00:02:30+07:00"

    utc3, th3 = lgp.parse_scheduled_at("2026-12-31T17:04:00Z")
    assert utc3 == "2026-12-31T17:04:00Z"
    assert th3 == "2027-01-01T00:04:00+07:00"

    for bad in ("", "tomorrow", "2027-13-01 00:00", "2027/01/01 00:00"):
        with pytest.raises(lgp.PipeError) as exc:
            lgp.parse_scheduled_at(bad)
        assert exc.value.exit_code == lgp.EXIT_REFUSED

    txt = _write_text(tmp_path / "hny.txt")
    img = _write_png(tmp_path / "hny.png")
    pf = lgp.run_preflight(
        group="MoonieX VIP",
        text_file=txt,
        images=[img],
        incidents_dir=tmp_path / "inc",
        queue_db=tmp_path / "q.sqlite3",
        check_text_fn=lambda _: None,
        at="2027-01-01 00:00",
    )
    summary = pf.to_summary()
    assert summary["scheduled_at_utc"] == "2026-12-31T17:00:00Z"
    assert summary["scheduled_at_th"] == "2027-01-01T00:00:00+07:00"

    cmd = lgp.card_command(pf)
    assert "--at=2027-01-01T00:00:00+07:00" in cmd
    argv = lgp.build_ask_run_argv(pf, why="HNY 2027 VIP")
    fields = json.loads(argv[argv.index("--fields") + 1])
    assert fields["when"] == "ตั้งเวลาส่งอัตโนมัติ: 2027-01-01T00:00 TH"
    assert "2027-01-01T00:00 TH" in argv[argv.index("--impact") + 1]
    assert argv[argv.index("--expected") + 1] == "ล็อกไฟล์ SHA-256 เข้าคิวตั้งเวลาส่งอัตโนมัติสำเร็จ"

    # Immediate (no --at) stays unchanged
    pf_now = lgp.run_preflight(
        group="MoonieX VIP",
        text_file=txt,
        incidents_dir=tmp_path / "inc",
        queue_db=tmp_path / "q.sqlite3",
        check_text_fn=lambda _: None,
    )
    assert "--at=" not in lgp.card_command(pf_now)
    fields_now = json.loads(lgp.build_ask_run_argv(pf_now, why="Now")[lgp.build_ask_run_argv(pf_now, why="Now").index("--fields") + 1])
    assert fields_now["when"] == "ทันทีเมื่อกดอนุมัติ"


def test_scheduled_staging_tamper_resistance_fifo_and_no_retry_on_fail(tmp_path: Path) -> None:
    sched_dir = tmp_path / "scheduled"
    posts_dir = tmp_path / "posts"
    inc_dir = tmp_path / "inc"
    q_db = tmp_path / "q.sqlite3"

    orig_vip_txt = _write_text(tmp_path / "vip.txt", "ข้อความ VIP ต้นฉบับครับ\n")
    orig_vip_img = _write_png(tmp_path / "vip.png", b"vip-bytes-v1")
    orig_tt_txt = _write_text(tmp_path / "tt.txt", "ข้อความ TradeTech ต้นฉบับครับ\n")
    orig_bl_txt = _write_text(tmp_path / "bl.txt", "ข้อความ BL ต้นฉบับครับ\n")

    pf_vip = lgp.run_preflight(
        group="MoonieX VIP", text_file=orig_vip_txt, images=[orig_vip_img],
        incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None, at="2027-01-01 00:00",
    )
    pf_tt = lgp.run_preflight(
        group="MoonieX TradeTech", text_file=orig_tt_txt,
        incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None, at="2027-01-01 00:02",
    )
    pf_bl = lgp.run_preflight(
        group="BLACK LIQUIDITY", text_file=orig_bl_txt,
        incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None, at="2027-01-01 00:04",
    )

    # Refuses staging without --from-run-card
    with pytest.raises(lgp.PipeError) as exc:
        lgp.stage_scheduled_post(pf_vip, from_run_card=False, scheduled_dir=sched_dir)
    assert exc.value.exit_code == lgp.EXIT_REFUSED

    # Stage out of order (BL, VIP, TT) to prove strict FIFO by scheduled_at_utc
    r_bl = lgp.stage_scheduled_post(pf_bl, from_run_card=True, scheduled_dir=sched_dir, run_card_id="RUN-BL")
    r_vip = lgp.stage_scheduled_post(pf_vip, from_run_card=True, scheduled_dir=sched_dir, run_card_id="RUN-VIP")
    r_tt = lgp.stage_scheduled_post(pf_tt, from_run_card=True, scheduled_dir=sched_dir, run_card_id="RUN-TT")
    assert r_vip["scheduled"] is True and r_tt["scheduled"] is True and r_bl["scheduled"] is True

    # Tampering with ORIGINAL files after staging must NOT affect the immutable snapshot!
    expected_vip_bytes = orig_vip_txt.read_bytes()
    expected_vip_img = orig_vip_img.read_bytes()
    orig_vip_txt.write_text("TAMPERED!\n", encoding="utf-8")
    orig_vip_img.write_bytes(b"TAMPERED")

    # Silent no-op before 00:00 TH (2026-12-31T16:59:50Z)
    ops = RecordingWinbox()
    early = lgp.drain_scheduled(
        scheduled_dir=sched_dir, posts_dir=posts_dir, queue_db=q_db, incidents_dir=inc_dir,
        ops=ops, home_lock_fn=lambda _: {"holder": None, "waiters": []},
        check_text_fn=lambda _: None, offline_test=True, inter_post_gap_s=0.0,
        now=datetime(2026, 12, 31, 16, 59, 50, tzinfo=timezone.utc),
    )
    assert early == {"ok": True, "due": 0, "failed": 0, "processed": []}
    assert ops.calls == []

    # At 2027-01-01 00:05 TH, all 3 fire strictly FIFO: VIP -> TradeTech -> BL
    notices: list[tuple[str, str, str]] = []
    gaps: list[float] = []
    drained = lgp.drain_scheduled(
        scheduled_dir=sched_dir, posts_dir=posts_dir, queue_db=q_db, incidents_dir=inc_dir,
        ops=ops, home_lock_fn=lambda _: {"holder": None, "waiters": []},
        check_text_fn=lambda _: None, offline_test=True, inter_post_gap_s=45.0,
        sleep_fn=lambda s: gaps.append(s),
        notify_fn=lambda kind, subj, body: notices.append((kind, subj, body)),
        now=datetime(2026, 12, 31, 17, 5, 0, tzinfo=timezone.utc),
    )
    assert drained["ok"] is True and drained["due"] == 3 and drained["failed"] == 0
    assert [p["group_alias"] for p in drained["processed"]] == [
        "MoonieX VIP",
        "MoonieX TradeTech",
        "BLACK LIQUIDITY",
    ]
    assert ops.sent_payloads[0][1] == expected_vip_bytes
    assert ops.sent_payloads[0][2] == [expected_vip_img]
    assert gaps.count(45.0) == 2
    assert len(notices) == 3 and all(n[0] == "report" for n in notices)

    # Tampering with SNAPSHOTTED file fails SHA-256 -> marks failed, alerts blocker, never retries!
    bad_txt = _write_text(tmp_path / "bad.txt", "ข้อความสั้นสำหรับเทสต์แฮชครับ\n")
    pf_bad = lgp.run_preflight(
        group="MoonieX VIP", text_file=bad_txt,
        incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None, at="2027-01-02 00:00",
    )
    lgp.stage_scheduled_post(pf_bad, from_run_card=True, scheduled_dir=sched_dir, run_card_id="RUN-BAD")
    (sched_dir / f"payload-{pf_bad.post_key}" / "message.txt").write_text("CORRUPTED\n", encoding="utf-8")

    bad_notices: list[tuple[str, str, str]] = []
    res_bad = lgp.drain_scheduled(
        scheduled_dir=sched_dir, posts_dir=posts_dir, queue_db=q_db, incidents_dir=inc_dir,
        ops=RecordingWinbox(), home_lock_fn=lambda _: {"holder": None, "waiters": []},
        check_text_fn=lambda _: None, offline_test=True, inter_post_gap_s=0.0,
        notify_fn=lambda kind, subj, body: bad_notices.append((kind, subj, body)),
        now=datetime(2027, 1, 1, 17, 1, 0, tzinfo=timezone.utc),
    )
    assert res_bad["ok"] is False and res_bad["due"] == 1 and res_bad["failed"] == 1
    rec_bad = json.loads((sched_dir / f"{pf_bad.post_key}.json").read_text(encoding="utf-8"))
    assert rec_bad["state"] == "failed" and "SHA-256 mismatch" in rec_bad["error"]
    assert bad_notices and bad_notices[0][0] == "blocker"

    # Second drain pass does NOT retry the failed post!
    res_bad2 = lgp.drain_scheduled(
        scheduled_dir=sched_dir, posts_dir=posts_dir, queue_db=q_db, incidents_dir=inc_dir,
        ops=RecordingWinbox(), home_lock_fn=lambda _: {"holder": None, "waiters": []},
        check_text_fn=lambda _: None, offline_test=True, inter_post_gap_s=0.0,
        now=datetime(2027, 1, 1, 17, 5, 0, tzinfo=timezone.utc),
    )
    assert res_bad2 == {"ok": True, "due": 0, "failed": 0, "processed": []}


def test_festival_cron_2027_calendar_channels_windows_and_scaling(tmp_path: Path) -> None:
    cal = fc.load_calendar(ROOT / "config" / "festival_calendar_2027.yaml")
    channels = fc.load_channels(ROOT / "config" / "festival_channels.yaml")
    assert len(cal["festivals"]) == 20
    line_groups, tiktok_channels = fc.active_targets(channels)
    assert {g["id"] for g in line_groups} == {"mooniex_vip", "mooniex_tradetech", "black_liquidity_group"}
    assert "tttm" not in {g["id"] for g in line_groups}  # parked!
    assert {c["id"] for c in tiktok_channels} == {"mypasakon", "black_liquidity"}

    # Byte-exact copy check against CMO source YAMLs if present
    src_cal = Path("/opt/MoonieXHQ/Work/festival-system-2027/festival_calendar_2027.yaml")
    src_ch = Path("/opt/MoonieXHQ/Work/festival-system-2027/festival_channels.yaml")
    if src_cal.is_file():
        assert hashlib.sha256((ROOT / "config" / "festival_calendar_2027.yaml").read_bytes()).digest() == hashlib.sha256(src_cal.read_bytes()).digest()
    if src_ch.is_file():
        assert hashlib.sha256((ROOT / "config" / "festival_channels.yaml").read_bytes()).digest() == hashlib.sha256(src_ch.read_bytes()).digest()

    ledger = tmp_path / "wake_ledger.json"
    sent: list[tuple[str, str, str]] = []

    def fake_send(subject: str, body: str, *, prio: str = "normal") -> bool:
        sent.append((prio, subject, body))
        return True

    # Non-window date -> 0 wakes, silent
    r_quiet = fc.run_tick(ref_date=date(2027, 1, 4), ledger_path=ledger, sender_fn=fake_send)
    assert r_quiet["due_count"] == 0 and r_quiet["woke"] is False and sent == []

    # 2027-01-07 wakes childrens_day_2027 (Tier-2, D-2)
    r_child = fc.run_tick(ref_date=date(2027, 1, 7), ledger_path=ledger, sender_fn=fake_send)
    assert r_child["due_count"] == 1 and r_child["woke"] is True and r_child["priority"] == "normal"
    assert "childrens_day_2027" in sent[-1][1]
    assert "shared_image_group=mooniex_main" in sent[-1][2]
    assert "line_group_post.py raise --group 'MoonieX VIP' --at '2027-01-09 08:30'" in sent[-1][2]
    assert "TTTM" not in sent[-1][2]

    # Duplicate tick same day does not re-wake
    r_child_dup = fc.run_tick(ref_date=date(2027, 1, 7), ledger_path=ledger, sender_fn=fake_send)
    assert r_child_dup["due_count"] == 0

    # mark-ready suppresses D-1 escalation on 2027-01-08
    mr = fc.mark_festival_ready("childrens_day_2027", card_id="RUN-20270107-0900-abcd", ledger_path=ledger)
    assert mr["ok"] is True
    r_d1_suppressed = fc.run_tick(ref_date=date(2027, 1, 8), ledger_path=ledger, sender_fn=fake_send)
    assert r_d1_suppressed["due_count"] == 0

    # 2027-02-03 wakes chinese_new_year_2027 (Tier-1, D-3)
    r_cny = fc.run_tick(ref_date=date(2027, 2, 3), ledger_path=ledger, sender_fn=fake_send)
    assert r_cny["due_count"] == 1 and r_cny["items"][0]["festival_id"] == "chinese_new_year_2027"
    assert r_cny["items"][0]["stages"] == ["prep"]

    # Without mark-ready, D-1 (2027-02-05) escalates urgently!
    r_cny_d1 = fc.run_tick(ref_date=date(2027, 2, 5), ledger_path=ledger, sender_fn=fake_send)
    assert r_cny_d1["due_count"] == 1 and r_cny_d1["priority"] == "urgent"
    assert r_cny_d1["items"][0]["stages"] == ["d1_escalation"]

    # Adding a new active channel in YAML auto-appears in wake brief with 0 code edits
    scaled_ch = yaml.safe_load((ROOT / "config" / "festival_channels.yaml").read_text(encoding="utf-8"))
    for g in scaled_ch["line_groups"]:
        if g["id"] == "tttm":
            g["status"] = "active"
    scaled_ch["tiktok_channels"].append({
        "id": "new_channel_2027",
        "account": "new_channel_2027",
        "display_name": "NewChannel 2027",
        "status": "active",
        "brand_hashtag": "#newchannel2027",
    })
    ch_path = tmp_path / "channels_scaled.yaml"
    ch_path.write_text(yaml.safe_dump(scaled_ch, allow_unicode=True), encoding="utf-8")
    r_scaled = fc.run_tick(
        ref_date=date(2027, 4, 10),  # songkran_2027 D-3
        channels_path=ch_path,
        ledger_path=tmp_path / "ledger_scaled.json",
        sender_fn=fake_send,
    )
    assert r_scaled["due_count"] == 1
    assert "TTTM" in sent[-1][2]
    assert "NewChannel 2027" in sent[-1][2]


def test_routines_yaml_and_systemd_units_registered(tmp_path: Path) -> None:
    items = {it["id"]: it for it in rr.list_entries(store_path=tmp_path / "ov.json")}
    for rid, lane, unit in (
        ("cmo-festival-calendar", "cmo", "org-cmo-festival-wake.timer"),
        ("coo-line-group-post-scheduled", "coo", "org-line-group-post-scheduled.timer"),
    ):
        assert rid in items
        assert items[rid]["lane"] == lane
        assert items[rid]["origin"] == "ceo"
        assert items[rid]["locked"] is True
        assert items[rid]["unit"] == unit
        assert items[rid]["enabled"] is True

    for unit_name in (
        "org-line-group-post-scheduled.service",
        "org-line-group-post-scheduled.timer",
        "org-cmo-festival-wake.service",
        "org-cmo-festival-wake.timer",
    ):
        p = ROOT / "deploy" / "systemd" / unit_name
        assert p.is_file()
        assert p.read_text(encoding="utf-8").endswith("\n")
