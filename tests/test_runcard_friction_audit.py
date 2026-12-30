"""Offline unit tests for tools/runcard_friction_audit.py and systemd units (#159 §2A)."""
from __future__ import annotations

import configparser
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import runcard_friction_audit as audit  # noqa: E402


def _make_console_db(path: Path, asks: list[tuple], questions: list[tuple]) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE run_asks (
            id TEXT PRIMARY KEY,
            requester_json TEXT NOT NULL,
            kind TEXT NOT NULL,
            command TEXT NOT NULL,
            why TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE run_questions (
            id TEXT PRIMARY KEY,
            requester_json TEXT NOT NULL,
            question TEXT NOT NULL,
            why TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.executemany("INSERT INTO run_asks VALUES (?, ?, ?, ?, ?, ?, ?)", asks)
    conn.executemany("INSERT INTO run_questions VALUES (?, ?, ?, ?, ?, ?)", questions)
    conn.commit()
    conn.close()
    return path


def test_flags_repeated_and_plumbing_cards_and_cross_lane_letters_with_redaction(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 6, 20, tzinfo=timezone.utc)
    t_recent = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    t_day3 = (now - timedelta(days=3)).isoformat().replace("+00:00", "Z")
    t_old = (now - timedelta(days=10)).isoformat().replace("+00:00", "Z")

    db = _make_console_db(
        tmp_path / "console.db",
        asks=[
            ("RUN-1", json.dumps({"role": "coo"}), "cmd", "setfacl -m u:sompong:rx Work/bl-dm", "Grant sompong read access token=secret123456", "done", t_recent),
            ("RUN-2", json.dumps({"role": "coo"}), "cmd", "setfacl -m u:sompong:rx Work/bl-dm", "Grant sompong read access token=secret123456", "done", t_day3),
            ("RUN-3", json.dumps({"role": "cmo"}), "cmd", "node scripts/relay-home.mjs launch", "Relaunch browser home 9282", "done", t_recent),
            ("RUN-4", json.dumps({"role": "cfo"}), "cmd", "echo approve payout", "Monthly vendor payment", "done", t_recent),
            ("RUN-OLD", json.dumps({"role": "coo"}), "cmd", "chmod 0700 x", "Old card outside 7d", "done", t_old),
        ],
        questions=[
            ("Q-1", json.dumps({"role": "cmo"}), "Approve cover?", "Creative review", "answered", t_recent),
        ],
    )
    letters = [
        {"id": 1, "from_role": "coo", "to_role": "cto", "body": "Please run g2_queue add sk-abcdefgh123456", "created_at": t_recent},
        {"id": 2, "from_role": "cmo", "to_role": "cto", "body": "Need lead_magnet keyword bind for ebook", "created_at": t_day3},
        {"id": 3, "from_role": "cgo", "to_role": "cto", "body": "Need owner_lane cgo in org-pipes", "created_at": t_recent},
        {"id": 4, "from_role": "coo", "to_role": "cto", "body": "General product question, no plumbing", "created_at": t_recent},
        {"id": 5, "from_role": "coo", "to_role": "cto", "body": "Old g2_queue outside 7d", "created_at": t_old},
    ]

    out = tmp_path / "friction-audit-latest.json"
    rep = audit.run_audit(console_db=db, out_path=out, letter_rows=letters, now=now)

    assert out.is_file()
    assert rep["total_cards_7d"] == 5
    assert rep["total_cards_24h"] == 4
    assert rep["routine_plumbing_cards_7d"] == 3
    assert rep["ceo_noise_ratio"] == pytest.approx(3 / 5, rel=1e-4)
    assert rep["cross_lane_plumbing_handoffs"] == 3
    assert rep["cross_lane_plumbing_handoffs_24h"] == 2

    raw_json = out.read_text(encoding="utf-8")
    assert "secret123456" not in raw_json
    assert "sk-abcdefgh123456" not in raw_json
    assert "[REDACTED]" in raw_json

    sigs = {c["signature"] for c in rep["candidates"]}
    assert any(s.startswith("card:coo|run_ask:cmd|") for s in sigs)
    assert any(s.startswith("card:cmo|run_ask:cmd|") for s in sigs)
    assert "letter:coo|g2_queue" in sigs
    assert "letter:cmo|lead_magnet" in sigs
    assert "letter:cgo|owner_lane" in sigs

    ws = audit.weekly_summary(rep)
    assert ws["ceo_noise_ratio"] == rep["ceo_noise_ratio"]
    assert ws["cross_lane_plumbing_handoffs"] == 3
    assert ws["period_days"] == 7


def test_silent_on_zero_findings_and_dedupe_24h(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 6, 20, tzinfo=timezone.utc)
    t_recent = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    db = _make_console_db(
        tmp_path / "clean.db",
        asks=[("RUN-1", json.dumps({"role": "cfo"}), "cmd", "echo pay", "Vendor payout", "done", t_recent)],
        questions=[],
    )
    dedupe = tmp_path / "last-woke.json"
    calls: list[tuple[str, str]] = []

    clean_rep = audit.run_audit(console_db=db, out_path=tmp_path / "out.json", letter_rows=[], now=now)
    assert clean_rep["candidates_count"] == 0
    assert clean_rep["ceo_noise_ratio"] == 0.0
    wake_clean = audit.maybe_wake_on_findings(clean_rep, dedupe_path=dedupe, sender_fn=lambda s, b: calls.append((s, b)) or True, now=now)
    assert wake_clean["woken"] is False and wake_clean["action"] == "silent_no_findings"
    assert calls == [] and not dedupe.exists()

    # Now introduce 1 finding -> wakes once, dedupes within 24h, wakes again after 24h.
    dirty_rep = audit.run_audit(
        console_db=db,
        out_path=tmp_path / "out2.json",
        letter_rows=[{"id": 9, "from_role": "coo", "to_role": "cto", "body": "chmod permission denied", "created_at": t_recent}],
        now=now,
    )
    w1 = audit.maybe_wake_on_findings(dirty_rep, dedupe_path=dedupe, sender_fn=lambda s, b: calls.append((s, b)) or True, now=now)
    assert w1["woken"] is True and len(calls) == 1

    w2 = audit.maybe_wake_on_findings(
        dirty_rep,
        dedupe_path=dedupe,
        sender_fn=lambda s, b: calls.append((s, b)) or True,
        now=now + timedelta(hours=6),
    )
    assert w2["woken"] is False and w2["action"] == "skipped_dedupe" and len(calls) == 1

    w3 = audit.maybe_wake_on_findings(
        dirty_rep,
        dedupe_path=dedupe,
        sender_fn=lambda s, b: calls.append((s, b)) or True,
        now=now + timedelta(hours=25),
    )
    assert w3["woken"] is True and len(calls) == 2


def test_missing_console_db_degrades_gracefully(tmp_path: Path) -> None:
    rep = audit.run_audit(console_db=tmp_path / "nope.db", out_path=None, no_db=True)
    assert rep["candidates_count"] == 0
    assert any(m["source"] == "console_db" for m in rep["missing_sources"])


def test_systemd_timer_and_service_and_cto_role_doc() -> None:
    timer_txt = (ROOT / "scripts" / "systemd" / "org-cto-friction-audit.timer").read_text(encoding="utf-8")
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str  # type: ignore[assignment]
    cp.read_string(timer_txt)
    assert cp["Timer"]["OnCalendar"] == "*-*-* 23:20:00 UTC"
    assert cp["Timer"]["Persistent"] == "true"

    svc_txt = (ROOT / "scripts" / "systemd" / "org-cto-friction-audit.service").read_text(encoding="utf-8")
    assert "tools.runcard_friction_audit --wake-on-findings" in svc_txt
    assert "with-org-db-env.sh" in svc_txt

    role_txt = (ROOT / "roles" / "cto.md").read_text(encoding="utf-8")
    assert "tools/runcard_friction_audit.py" in role_txt
