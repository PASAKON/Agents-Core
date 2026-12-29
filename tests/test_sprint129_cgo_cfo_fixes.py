"""Sprint #129 win4 offline regression tests for CGO/CFO/Paseo/Portfolio live fixes."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import sys
import wave

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import portfolio  # noqa: E402
from lib.spend_ledger import SpendLedger, SpendRuleError  # noqa: E402
from tools import broker_revenue as br  # noqa: E402
from tools import fal_lipsync  # noqa: E402
from tools import fal_tts  # noqa: E402
from tools import paseo_ph  # noqa: E402
from tools import rebate_leads_export as rle  # noqa: E402
from tools import spend_ledger as spend_cli  # noqa: E402


# ---------------------------------------------------------------------------
# 1. CGO line_mooniex false-stale bug (tools/rebate_leads_export.py)
# ---------------------------------------------------------------------------

def _make_care_db(path: Path, *, latest_ts: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE care_queue (event_id TEXT, customer_id TEXT, display_name TEXT, text TEXT, received_at TEXT, round_id TEXT)"
    )
    con.execute("CREATE TABLE care_threads (customer_id TEXT, last_received TEXT)")
    con.execute("CREATE TABLE care_escalations (round_id TEXT, customer_id TEXT, reason TEXT, state TEXT)")
    con.execute(
        "INSERT INTO care_queue VALUES ('e1', 'Uold', 'Old', 'สนใจ XM', ?, 'r1')",
        (latest_ts,),
    )
    con.execute("INSERT INTO care_threads VALUES ('Uold', ?)", (latest_ts,))
    con.commit()
    con.close()


def _base_rebate_cfg() -> dict:
    return {
        "settings": {"anchor_hour_th": 6, "anchor_minute_th": 30, "stale_after_hours": 24},
        "broker_keywords": {"xm": ["xm"], "exness": ["exness"]},
        "unique_clip_keywords": [],
        "generic_intent_keywords": [],
    }


def test_line_mooniex_fresh_collector_with_zero_new_msgs_is_ok_and_emits_zero(tmp_path: Path) -> None:
    care_db = tmp_path / "care_runtime.db"
    _make_care_db(care_db, latest_ts="2026-12-25T08:55:01Z")
    lc = tmp_path / "line-counts.json"
    lc.write_text(
        json.dumps({
            "generated": "2026-12-29T06:55:22+07:00",
            "days_covered": 7,
            "accounts": {"mooniex": {"customers": {"wrote_in": 0, "sent_to": 0}, "open_handoffs": []}},
        }),
        encoding="utf-8",
    )

    payload = rle.build_rebate_leads(
        date_str="2026-12-29",
        cfg=_base_rebate_cfg(),
        comments_db=tmp_path / "missing_comments.sqlite3",
        dm_db=tmp_path / "missing_dm.sqlite3",
        care_db=care_db,
        line_counts_json=lc,
    )
    assert payload["sources"]["line_mooniex"]["status"] == "ok"
    assert payload["totals"]["h24"]["line_inquiries"] == 0
    assert payload["totals"]["d7"]["line_inquiries"] == 1
    assert not any("line_mooniex" in f and f.startswith("stale_source_gt_24h:") for f in payload["data_quality_flags"])


def test_line_mooniex_stale_collector_is_stale_and_emits_null(tmp_path: Path) -> None:
    care_db = tmp_path / "care_runtime.db"
    _make_care_db(care_db, latest_ts="2026-12-28T22:00:00Z")
    lc = tmp_path / "line-counts.json"
    lc.write_text(
        json.dumps({
            "generated": "2026-12-27T05:00:00+07:00",
            "days_covered": 7,
            "accounts": {"mooniex": {"customers": {"wrote_in": 1, "sent_to": 1}, "open_handoffs": []}},
        }),
        encoding="utf-8",
    )

    payload = rle.build_rebate_leads(
        date_str="2026-12-29",
        cfg=_base_rebate_cfg(),
        comments_db=tmp_path / "missing_comments.sqlite3",
        dm_db=tmp_path / "missing_dm.sqlite3",
        care_db=care_db,
        line_counts_json=lc,
    )
    assert payload["sources"]["line_mooniex"]["status"] == "stale"
    assert payload["totals"]["h24"]["line_inquiries"] is None
    assert "stale_source_gt_24h:line_mooniex" in payload["data_quality_flags"]


# ---------------------------------------------------------------------------
# 2a. CFO fal_tts: bill prompt chars only (keep style_chars as metadata)
# ---------------------------------------------------------------------------

def test_fal_tts_gemini_prices_prompt_only_and_keeps_style_chars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fal_tts, "WORK", tmp_path)
    text_file = tmp_path / "line.txt"
    text_file.write_text("สวัสดีครับ", encoding="utf-8")
    style = "A warm Thai narrator speaking slowly and clearly." * 4
    job_file = tmp_path / "job.json"
    job_file.write_text(
        json.dumps({
            "model": fal_tts.GEMINI,
            "out_dir": str(tmp_path / "takes"),
            "calls": [{
                "name": "g1",
                "text_file": str(text_file),
                "voice": "Charon",
                "style_instructions": style,
                "language_code": "th",
            }],
        }),
        encoding="utf-8",
    )
    loaded = fal_tts.load_job(job_file)
    call = loaded["calls"][0]
    assert call["chars"] == len("สวัสดีครับ")
    assert call["style_chars"] == len(style)
    assert call["body"]["style_instructions"] == style


# ---------------------------------------------------------------------------
# 2b. CFO fal_lipsync: whole-second ceil billing/estimation
# ---------------------------------------------------------------------------

def _write_wav(path: Path, seconds: float, rate: int = 8000) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * round(seconds * rate))


def test_fal_lipsync_bills_whole_seconds_ceil(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(fal_lipsync, "WORK", tmp_path)
    vid = tmp_path / "avatar.mp4"
    vid.write_bytes(b"mp4")
    aud = tmp_path / "part1.wav"
    _write_wav(aud, seconds=2.2)
    job_file = tmp_path / "job.json"
    job_file.write_text(
        json.dumps({
            "model": fal_lipsync.V2,
            "reference_video": str(vid),
            "out_dir": str(tmp_path / "parts"),
            "calls": [{"name": "p1", "audio_file": str(aud), "sync_mode": "cut_off"}],
        }),
        encoding="utf-8",
    )
    loaded = fal_lipsync.load_job(job_file)
    call = loaded["calls"][0]
    assert call["seconds"] == pytest.approx(2.2, abs=0.05)
    assert call["billed_seconds"] == math.ceil(call["seconds"]) == 3

    # $0.05/s * 3 s = $0.15 -> $0.12 cap must stop (whereas unceiled 2.2 * $0.05 = $0.11 would pass)
    rc_stop = fal_lipsync.main(["--job", str(job_file), "--max-usd", "0.12", "--dry-run"])
    assert rc_stop == fal_lipsync.EXIT_CAP
    rc_ok = fal_lipsync.main(["--job", str(job_file), "--max-usd", "0.15", "--dry-run"])
    assert rc_ok == 0
    assert "3 s billed" in capsys.readouterr().out

    # IEEE-754 frame-summed 6.0 s MP3 must stay 6 s billed, not bump to 7 s.
    drifted = 0.0
    for _ in range(250):
        drifted += 1152 / 48000
    assert fal_lipsync._billed_seconds(drifted) == 6
    assert fal_lipsync._billed_seconds(6.000000000000002) == 6
    assert fal_lipsync._billed_seconds(6.01) == 7


# ---------------------------------------------------------------------------
# 2c. CFO spend_ledger: settle-orphan CLI verb without deleting rows
# ---------------------------------------------------------------------------

def test_spend_ledger_settle_orphan_cli_and_guards(tmp_path: Path, capsys) -> None:
    db_path = tmp_path / "spend.sqlite3"
    with SpendLedger(db_path) as led:
        sid = led.reserve(
            lane="cmo",
            provider="fal",
            unit="usd",
            reserved_amount=0.50,
            reserved_by="fal_tts",
            episode_id="ep99",
        )

    rc = spend_cli.main([
        "--db", str(db_path),
        "settle-orphan",
        "--entry-id", sid,
        "--actual", "0.12",
        "--reason", "killed run sp-orphan reconciliation",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["settled_orphan"] == sid
    assert out["prior_status"] == "reserved"
    assert out["actual"] == 0.12
    assert "killed run sp-orphan reconciliation" in out["set_by"]

    with SpendLedger(db_path) as led:
        entry = led.get_entry(sid)
        assert entry is not None
        assert entry["status"] == "settled"
        assert entry["settled_amount"] == 0.12
        assert "killed run sp-orphan reconciliation" in entry["set_by"]
        # Already settled row must be refused, never deleted or overwritten.
        with pytest.raises(SpendRuleError, match="must be 'reserved'"):
            led.settle_orphan(sid, 0.0, reason="retry")
        with pytest.raises(SpendRuleError, match="reason is required"):
            led.settle_orphan(sid, 0.0, reason="   ")


# ---------------------------------------------------------------------------
# 3. CFO broker_revenue: --broker flag and unconfigured status
# ---------------------------------------------------------------------------

XM_OK_HTML = """
<html><body>
  <div data-metric="period">2026-12-01 - 2026-12-31</div>
  <div data-metric="gross_commission_usd">$1,250.00</div>
  <div data-metric="rebate_paid_usd">$250.00</div>
  <div data-metric="data_as_of">2026-12-31</div>
</body></html>
"""


def test_broker_revenue_broker_flag_and_unconfigured_status(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    @contextmanager
    def fake_lock(_key, _purpose):
        yield

    out = br.collect_month(
        "2026-12",
        lock_factory=fake_lock,
        browser_fetcher=lambda _b, _c, _m: ("https://mypartners.xm.com/#/reports/traders-trades", XM_OK_HTML),
    )
    assert out["xm"]["net_after_rebate_usd"] == 1000.0
    assert out["exness"]["status"] == "unconfigured"
    assert out["exness"]["gross_commission_usd"] is None
    assert out["exness"]["reasons"]["gross_commission_usd"] == "exness_home_not_configured"

    # CLI --broker xm --month 2026-12 returns only xm cleanly.
    monkeypatch.setattr(br, "_default_lock_ctx", fake_lock)
    monkeypatch.setattr(
        br,
        "_default_browser_fetcher",
        lambda _b, _c, _m: ("https://mypartners.xm.com/#/reports/traders-trades", XM_OK_HTML),
    )
    rc = br.main(["--broker", "xm", "--month", "2026-12"])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert list(parsed.keys()) == ["xm"]
    assert parsed["xm"]["period_from"] == "2026-12-01"
    assert parsed["xm"]["period_to"] == "2026-12-31"


# ---------------------------------------------------------------------------
# 4. CTO paseo_ph.shadow_tab_send: >8000 guard + best-effort binding write
# ---------------------------------------------------------------------------

def test_shadow_tab_send_rejects_over_8000_before_send(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(paseo_ph, "_run", lambda *a, **kw: calls.append(a))
    with pytest.raises(ValueError, match="8000"):
        paseo_ph.shadow_tab_send("9981093b", "x" * 8001, tabs_dir=tmp_path / "tabs")
    assert calls == []


def test_shadow_tab_send_writes_missing_binding_best_effort(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    paseo_home = tmp_path / "paseo"
    paseo_home.mkdir()
    (paseo_home / "org-on").touch()
    py = str(paseo_ph.ROOT / ".venv/bin/python")
    script = str(paseo_ph.ROOT / "scripts/paseo/shadow-acp.py")
    (paseo_home / "config.json").write_text(
        json.dumps({
            "agents": {
                "providers": {
                    "win-agy": {"extends": "acp", "label": "Win AGY", "command": [py, script, "--host", "winbox", "--family", "agy"]},
                }
            }
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(paseo_ph, "home", lambda: paseo_home)
    monkeypatch.setattr(
        paseo_ph,
        "_shadow_rooms_by_ph",
        lambda _cfg=None: {"5d0d6f7a": {"id": "a1b2c3d4", "ph_sid": "5d0d6f7a", "host": "winbox", "label": "CtoWin4"}},
    )
    aid = "11111111-2222-3333-4444-555555555555"

    class _Proc:
        def __init__(self, stdout: str, rc: int = 0) -> None:
            self.stdout = stdout
            self.returncode = rc

    monkeypatch.setattr(
        paseo_ph,
        "_run",
        lambda *args, **_kw: _Proc(json.dumps([{"id": aid, "provider": "win-agy", "title": "Editor#a1b CtoWin4", "archivedAt": None}]))
        if args[:2] == ("agent", "ls")
        else _Proc("", 0),
    )

    tdir = tmp_path / "tabs"
    assert paseo_ph.shadow_tab_send("5d0d6f7a", "hello", tabs_dir=tdir) is True
    binding = json.loads((tdir / f"{aid}.json").read_text(encoding="utf-8"))
    assert binding["room_id"] == "a1b2c3d4"
    assert binding["ph_sid"] == "5d0d6f7a"
    assert binding["host"] == "winbox"

    # OSError during best-effort write must not block sending.
    monkeypatch.setattr(paseo_ph, "_write_shadow_tab_binding", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ro fs")))
    tdir2 = tmp_path / "tabs_ro"
    assert paseo_ph.shadow_tab_send("5d0d6f7a", "hello2", tabs_dir=tdir2) is True


# ---------------------------------------------------------------------------
# 5. lib/portfolio.py order_take id collision retry + explicit order_id error
# ---------------------------------------------------------------------------

def test_order_take_retries_collision_and_refuses_duplicate_explicit_id(monkeypatch: pytest.MonkeyPatch) -> None:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE orders (id TEXT PRIMARY KEY, words TEXT, channel TEXT, taken_by TEXT, "
        "taken_at TEXT, project_id TEXT, due_at TEXT, due_set_by TEXT, closed_at TEXT, outcome TEXT)"
    )
    now = datetime(2026, 12, 29, 11, 0, tzinfo=timezone.utc)
    first_id = portfolio.order_take("first", "chat:cto-abc1", actor="cto-abc1", now=now, conn=con, order_id="O-20261229-1800-aaaa")

    seq = iter(["aaaa", "aaaa", "bbbb"])
    monkeypatch.setattr(portfolio.secrets, "token_hex", lambda _n=2: next(seq))
    second_id = portfolio.order_take("second", "chat:cto-abc1", actor="cto-abc1", now=now, conn=con)
    assert first_id == "O-20261229-1800-aaaa"
    assert second_id == "O-20261229-1800-bbbb"

    # Explicit duplicate order_id must still fail.
    with pytest.raises(sqlite3.IntegrityError):
        portfolio.order_take("dup", "chat:cto-abc1", actor="cto-abc1", now=now, conn=con, order_id="O-20261229-1800-aaaa")

    # Exhausting all 20 retries must raise PortfolioError.
    monkeypatch.setattr(portfolio.secrets, "token_hex", lambda _n=2: "aaaa")
    with pytest.raises(portfolio.PortfolioError, match="20 tries"):
        portfolio.order_take("exhausted", "chat:cto-abc1", actor="cto-abc1", now=now, conn=con)
    con.close()
