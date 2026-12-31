"""Offline tests for tools/report_runner.py, config/report-runs.yaml, routines, and systemd units.

Uses an in-memory SQLite mirror matching EVERY constraint in docs/design/report-runs-ddl.sql.
Zero real money figures, bank details, client names, or LINE IDs.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Sequence

import pytest
import yaml

from tools import report_runner as rr

ROOT = Path(__file__).resolve().parent.parent
TH = timezone(timedelta(hours=7))


class MemoryRunStore:
    """SQLite mirror enforcing every CHECK and UNIQUE constraint of public.report_runs."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.create_function(
            "check_period_key",
            2,
            lambda cad, key: 1 if rr.validate_period_key(str(cad), str(key)) else 0,
        )
        self.conn.create_function(
            "check_md5",
            1,
            lambda val: 1 if (val is None or rr.MD5_RE.fullmatch(str(val))) else 0,
        )
        self.conn.execute(
            """
            CREATE TABLE report_runs (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                lane             TEXT NOT NULL CHECK (lane IN ('cfo', 'coo')),
                cadence          TEXT NOT NULL CHECK (cadence IN ('daily', 'weekly', 'monthly', 'quarterly', 'annual')),
                period_key       TEXT NOT NULL,
                status           TEXT NOT NULL DEFAULT 'pending'
                                 CHECK (status IN ('pending', 'running', 'waiting', 'failed', 'done')),
                is_backfill      INTEGER NOT NULL DEFAULT 0 CHECK (is_backfill IN (0, 1)),
                drive_file_id    TEXT,
                md5              TEXT CHECK (check_md5(md5) = 1),
                generated_at     TEXT,
                attempts         INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                last_error       TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
                missing_inputs   TEXT NOT NULL DEFAULT '[]',
                claimed_by       TEXT,
                claimed_at       TEXT,
                lease_expires_at TEXT,
                card_id          TEXT,
                line_status      TEXT NOT NULL DEFAULT 'none'
                                 CHECK (line_status IN ('none', 'claimed', 'sent', 'unknown')),
                line_at          TEXT,
                created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (lane, cadence, period_key),
                CHECK (check_period_key(cadence, period_key) = 1),
                CHECK (status <> 'done' OR (drive_file_id IS NOT NULL AND md5 IS NOT NULL AND generated_at IS NOT NULL)),
                CHECK (status <> 'running' OR (claimed_by IS NOT NULL AND claimed_at IS NOT NULL AND lease_expires_at IS NOT NULL)),
                CHECK (line_status = 'none' OR cadence IN ('daily', 'weekly'))
            )
            """
        )
        self.conn.commit()
        self.events: list[str] = []

    def _to_dict(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["is_backfill"] = bool(d["is_backfill"])
        d["missing_inputs"] = json.loads(d["missing_inputs"])
        return d

    def ensure_rows(self, lane: str, items: Sequence[rr.DuePeriod]) -> None:
        for it in items:
            self.conn.execute(
                """
                INSERT INTO report_runs (lane, cadence, period_key, status, is_backfill)
                VALUES (?, ?, ?, 'pending', ?)
                ON CONFLICT (lane, cadence, period_key) DO UPDATE
                SET is_backfill = 1
                WHERE status <> 'done' AND is_backfill = 0 AND excluded.is_backfill = 1
                """,
                (lane, it.cadence, it.period_key, 1 if it.is_backfill else 0),
            )
        self.conn.commit()

    def get_row(self, lane: str, cadence: str, period_key: str) -> dict[str, Any] | None:
        cur = self.conn.execute(
            "SELECT * FROM report_runs WHERE lane=? AND cadence=? AND period_key=?",
            (lane, cadence, period_key),
        )
        return self._to_dict(cur.fetchone())

    def claim_period(
        self,
        lane: str,
        cadence: str,
        period_key: str,
        owner: str,
        lease_seconds: int,
        now_utc: datetime,
        max_attempts: int,
    ) -> dict[str, Any] | None:
        now_s = now_utc.isoformat()
        lease_s = (now_utc + timedelta(seconds=lease_seconds)).isoformat()
        cur = self.conn.execute(
            """
            UPDATE report_runs
            SET status='running',
                attempts=CASE WHEN status='running' THEN attempts+1 ELSE attempts END,
                claimed_by=?, claimed_at=?, lease_expires_at=?, updated_at=?
            WHERE lane=? AND cadence=? AND period_key=? AND attempts < ?
              AND (status IN ('pending','waiting','failed') OR (status='running' AND lease_expires_at < ?))
            """,
            (owner, now_s, lease_s, now_s, lane, cadence, period_key, max_attempts, now_s),
        )
        self.conn.commit()
        if cur.rowcount == 0:
            return None
        return self.get_row(lane, cadence, period_key)

    def mark_waiting(self, row_id: int, missing_inputs: list[dict[str, str]], reason: str, now_utc: datetime) -> None:
        self.conn.execute(
            """
            UPDATE report_runs
            SET status='waiting', missing_inputs=?, last_error=?, claimed_by=NULL, claimed_at=NULL, lease_expires_at=NULL, updated_at=?
            WHERE id=? AND status <> 'done'
            """,
            (json.dumps(missing_inputs), rr._trim_err(reason), now_utc.isoformat(), row_id),
        )
        self.conn.commit()

    def mark_failed(self, row_id: int, reason: str, now_utc: datetime) -> None:
        self.conn.execute(
            """
            UPDATE report_runs
            SET status='failed', attempts=attempts+1, last_error=?, claimed_by=NULL, claimed_at=NULL, lease_expires_at=NULL, updated_at=?
            WHERE id=? AND status <> 'done'
            """,
            (rr._trim_err(reason), now_utc.isoformat(), row_id),
        )
        self.conn.commit()

    def mark_done(self, row_id: int, drive_file_id: str, md5_hex: str, generated_at: datetime) -> None:
        self.conn.execute(
            """
            UPDATE report_runs
            SET status='done', drive_file_id=?, md5=?, generated_at=?, last_error=NULL,
                missing_inputs='[]', claimed_by=NULL, claimed_at=NULL, lease_expires_at=NULL, updated_at=?
            WHERE id=?
            """,
            (drive_file_id, md5_hex.lower(), generated_at.isoformat(), generated_at.isoformat(), row_id),
        )
        self.conn.commit()

    def upsert_manual_done(
        self,
        lane: str,
        cadence: str,
        period_key: str,
        drive_file_id: str,
        md5_hex: str,
        generated_at: datetime,
    ) -> dict[str, Any]:
        md5_clean = md5_hex.strip().lower()
        fid_clean = drive_file_id.strip()
        existing = self.get_row(lane, cadence, period_key)
        if existing is not None and existing["status"] == "done":
            if existing["drive_file_id"] == fid_clean and str(existing["md5"] or "").lower() == md5_clean:
                return existing
            raise ValueError("period_already_done_different_file")
        self.conn.execute(
            """
            INSERT INTO report_runs (lane, cadence, period_key, status, is_backfill, drive_file_id, md5, generated_at, claimed_by, line_status, updated_at)
            VALUES (?, ?, ?, 'done', 0, ?, ?, ?, 'manual', 'none', ?)
            ON CONFLICT (lane, cadence, period_key) DO UPDATE
            SET status='done', drive_file_id=excluded.drive_file_id, md5=excluded.md5,
                generated_at=excluded.generated_at, last_error=NULL, missing_inputs='[]',
                claimed_by='manual', claimed_at=NULL, lease_expires_at=NULL, updated_at=excluded.updated_at
            WHERE status <> 'done'
            """,
            (lane, cadence, period_key, fid_clean, md5_clean, generated_at.isoformat(), generated_at.isoformat()),
        )
        self.conn.commit()
        row = self.get_row(lane, cadence, period_key)
        assert row is not None
        return row

    def list_unnotified_backfills(self, lane: str) -> list[dict[str, Any]]:
        cur = self.conn.execute(
            """
            SELECT id, cadence, period_key, drive_file_id
            FROM report_runs
            WHERE lane=? AND status='done' AND is_backfill=1 AND card_id IS NULL
            ORDER BY cadence, period_key
            """,
            (lane,),
        )
        return [dict(r) for r in cur.fetchall()]

    def list_lane_rows(self, lane: str) -> list[dict[str, Any]]:
        cur = self.conn.execute(
            """
            SELECT id, cadence, period_key, status, is_backfill, attempts,
                   last_error, missing_inputs, claimed_by, line_status, card_id, drive_file_id
            FROM report_runs
            WHERE lane=?
            ORDER BY cadence, period_key
            """,
            (lane,),
        )
        return [self._to_dict(r) for r in cur.fetchall()]

    def set_card_id(self, row_ids: Sequence[int], card_id: str, now_utc: datetime) -> None:
        if not row_ids:
            return
        q = ",".join("?" for _ in row_ids)
        self.conn.execute(
            f"UPDATE report_runs SET card_id=?, updated_at=? WHERE id IN ({q}) AND card_id IS NULL",
            (card_id, now_utc.isoformat(), *row_ids),
        )
        self.conn.commit()

    def claim_line_send(self, row_id: int, now_utc: datetime) -> bool:
        cur = self.conn.execute(
            """
            UPDATE report_runs SET line_status='claimed', line_at=?, updated_at=?
            WHERE id=? AND line_status='none' AND cadence IN ('daily','weekly')
            """,
            (now_utc.isoformat(), now_utc.isoformat(), row_id),
        )
        self.conn.commit()
        if cur.rowcount > 0:
            self.events.append(f"claim_line:{row_id}")
            return True
        return False

    def mark_line_status(self, row_id: int, status: str, now_utc: datetime) -> None:
        self.conn.execute(
            "UPDATE report_runs SET line_status=?, line_at=?, updated_at=? WHERE id=? AND line_status='claimed'",
            (status, now_utc.isoformat(), now_utc.isoformat(), row_id),
        )
        self.conn.commit()
        self.events.append(f"line_status:{row_id}:{status}")

    def dump_all_text(self) -> str:
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM report_runs").fetchall()]
        return json.dumps(rows, ensure_ascii=False)


class FakeDriveOps:
    def __init__(self, *, corrupt_md5: bool = False) -> None:
        self.corrupt_md5 = corrupt_md5
        self.files: dict[str, dict[str, Any]] = {}
        self.uploads: list[str] = []
        self.renames: list[tuple[str, str]] = []
        self._seq = 0

    def list_children(self, parent_id: str) -> list[dict[str, Any]]:
        return [dict(v) for v in self.files.values() if v["parent"] == parent_id]

    def create_folder(self, parent_id: str, name: str) -> str:
        self._seq += 1
        return f"fld_{self._seq}"

    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict[str, Any]:
        self._seq += 1
        fid = f"drv_{self._seq}"
        md5 = hashlib.md5(local_path.read_bytes()).hexdigest()
        stored_md5 = "0" * 32 if self.corrupt_md5 else md5
        rec = {"id": fid, "name": name, "parent": parent_id, "md5Checksum": stored_md5, "mimeType": "application/pdf"}
        self.files[fid] = rec
        self.uploads.append(name)
        return dict(rec)

    def get_file_meta(self, file_id: str) -> dict[str, Any]:
        return dict(self.files[file_id])

    def rename_file(self, file_id: str, new_name: str) -> dict[str, Any]:
        self.files[file_id]["name"] = new_name
        self.renames.append((file_id, new_name))
        return dict(self.files[file_id])


def _make_pdf(tmp_path: Path, name: str, body: bytes) -> tuple[Path, str]:
    p = tmp_path / name
    p.write_bytes(body)
    return p, hashlib.md5(body).hexdigest()


def _write_cfg(tmp_path: Path, *, coo_enabled: bool = False, first_daily: str = "2027-01-01") -> Path:
    cfg = {
        "schema_version": "report-runs.v1",
        "lanes": {
            "cfo": {
                "enabled": True,
                "pdf_cmd": ["fake-cfo"],
                "drive_folder_id": "folder_cfo",
                "out_dir": str(tmp_path / "out"),
                "card_title": "CFO Report",
                "line_enabled": True,
                "line_target": "ceo",
                "backfill_window_days": 15,
                "lease_seconds": 600,
                "max_attempts": 5,
                "schedule_bkk": {
                    "daily": "09:00",
                    "last_wake_hhmm": "17:00",
                    "weekly_sat": "12:30",
                    "monthly_day1": "10:00",
                    "quarterly_day3": "10:00",
                    "annual_jan5": "10:00",
                },
                "first_period": {
                    "daily": first_daily,
                    "weekly": "2027-W01",
                    "monthly": "2026-12",
                    "quarterly": "2026-Q4",
                    "annual": "2026",
                },
            },
            "coo": {
                "enabled": coo_enabled,
                "pdf_cmd": ["fake-coo"],
                "drive_folder_id": "folder_coo",
                "out_dir": str(tmp_path / "out-coo"),
                "card_title": "COS Ops Report",
                "line_enabled": True,
                "line_target": "ceo",
                "backfill_window_days": 15,
                "lease_seconds": 600,
                "max_attempts": 5,
                "schedule_bkk": {
                    "daily": "09:05",
                    "last_wake_hhmm": "17:05",
                    "weekly_sat": "12:35",
                    "monthly_day1": "10:05",
                    "quarterly_day3": "10:05",
                    "annual_jan5": "10:05",
                },
                "first_period": {
                    "daily": first_daily,
                    "weekly": "2027-W01",
                    "monthly": "2026-12",
                    "quarterly": "2026-Q4",
                    "annual": "2026",
                },
            },
        },
    }
    p = tmp_path / "report-runs.yaml"
    p.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return p


def test_due_periods_all_5_cadences_and_oldest_first():
    # Sunday 2027-01-05 11:00 TH -> Jan 5 annual due, Jan 3 Q4 due, Jan 1 Dec due, Sat Jan 2 W53/W01 due, dailies due.
    now_bkk = datetime(2027, 1, 5, 11, 0, tzinfo=TH)
    due = rr.compute_due_periods(
        now_bkk,
        {"daily": "2027-01-01", "weekly": "2026-W53", "monthly": "2026-12", "quarterly": "2026-Q4", "annual": "2026"},
        window_days=15,
    )
    keys = [(d.cadence, d.period_key, d.is_backfill) for d in due]
    assert ("monthly", "2026-12", True) in keys
    assert ("weekly", "2026-W53", True) in keys
    assert ("quarterly", "2026-Q4", True) in keys
    assert ("daily", "2027-01-01", True) in keys
    assert ("daily", "2027-01-04", False) in keys
    assert ("annual", "2026", False) in keys
    # Oldest due_at first
    assert [d.due_at_bkk for d in due] == sorted(d.due_at_bkk for d in due)
    # Before 09:00 TH on Jan 5: 2027-01-04 daily and 2026 annual are NOT due yet.
    early = rr.compute_due_periods(
        datetime(2027, 1, 5, 8, 59, tzinfo=TH),
        {"daily": "2027-01-01", "weekly": "2026-W53", "monthly": "2026-12", "quarterly": "2026-Q4", "annual": "2026"},
    )
    assert ("daily", "2027-01-04", False) not in [(d.cadence, d.period_key, d.is_backfill) for d in early]
    assert ("annual", "2026", False) not in [(d.cadence, d.period_key, d.is_backfill) for d in early]


def test_backfill_single_card_idempotent_rerun_line_once_and_zero_money_leak(tmp_path: Path):
    cfg = _write_cfg(tmp_path, first_daily="2027-01-01")
    store = MemoryRunStore()
    drive = FakeDriveOps()
    cards: list[tuple[str, list[dict[str, Any]]]] = []
    line_calls: list[tuple[str, str]] = []
    secret_totals = "FAKE_TOTAL_99999"
    secret_line_text = "FAKE_DAILY_LINE_88888"
    fake_ceo_id = "U0000000000000000000000000000TEST"

    # 2027-01-04 09:30 TH -> monthly 2026-12 (backfill), quarterly 2026-Q4 (backfill),
    # daily 2027-01-01 (backfill), daily 2027-01-02 (backfill), daily 2027-01-03 (normal today).
    now = datetime(2027, 1, 4, 9, 30, tzinfo=TH)

    def fake_pdf(lane_cfg, item: rr.DuePeriod):
        pdf, md5 = _make_pdf(tmp_path, f"{item.cadence}-{item.period_key}.pdf", f"pdf:{item.cadence}:{item.period_key}:{item.is_backfill}".encode())
        return 0, {
            "status": "ok",
            "cadence": item.cadence,
            "period_key": item.period_key,
            "filename": pdf.name,
            "pdf_path": str(pdf),
            "md5": md5,
            "is_backfill": item.is_backfill,
            "totals": {"net": secret_totals},
            "line_text": secret_line_text,
            "missing_inputs": [],
        }, None

    def fake_line(target: str, text: str):
        # Claim MUST already be committed in DB before HTTP call!
        row = store.get_row("cfo", "daily", "2027-01-03")
        assert row is not None and row["line_status"] == "claimed"
        store.events.append("socket_send")
        line_calls.append((target, text))
        return {"ok": True, "_http_status": 200}

    def fake_card(lane, lane_cfg, rows, today_bkk):
        cards.append((lane, list(rows)))
        return "Q-20270104-0001-test"

    out1 = rr.run_lane(
        "cfo", config_path=cfg, now_utc=now, store=store, drive_ops=drive,
        pdf_runner=fake_pdf, line_sender=fake_line, card_sender=fake_card,
        alert_sender=lambda r, s, b: True, alert_state_path=tmp_path / "alerts.json",
        env={},
    )
    assert out1["status"] == "ok"
    assert out1["late_filed_count"] == 4
    assert out1["backfill_card_id"] == "Q-20270104-0001-test"
    # ONE summary card for all 4 late periods!
    assert len(cards) == 1 and len(cards[0][1]) == 4
    # ONE LINE message only (for today's non-backfill daily report), sent to alias 'ceo', reporting late count 4!
    assert len(line_calls) == 1
    assert "4" in line_calls[0][1]
    assert line_calls[0][0] == "ceo"
    # Claim committed BEFORE socket send!
    assert store.events.index("claim_line:5") < store.events.index("socket_send")

    # Zero secret/money/LINE leaks in DB, card payload, or runner output!
    leaked_blob = store.dump_all_text() + json.dumps(cards) + json.dumps(out1)
    for forbidden in (secret_totals, secret_line_text, fake_ceo_id):
        assert forbidden not in leaked_blob

    # Re-run: NO second upload, NO second card, NO second LINE send!
    out2 = rr.run_lane(
        "cfo", config_path=cfg, now_utc=now, store=store, drive_ops=drive,
        pdf_runner=fake_pdf, line_sender=fake_line, card_sender=fake_card,
        alert_sender=lambda r, s, b: True, alert_state_path=tmp_path / "alerts.json",
        env={},
    )
    assert len(drive.uploads) == 5
    assert len(cards) == 1
    assert len(line_calls) == 1
    assert all(p["outcome"] == "skipped_done" for p in out2["processed"])


def test_drive_md5_mismatch_renames_broken_and_never_marks_done(tmp_path: Path):
    cfg = _write_cfg(tmp_path, first_daily="2027-01-03")
    store = MemoryRunStore()
    drive = FakeDriveOps(corrupt_md5=True)
    now = datetime(2027, 1, 4, 9, 30, tzinfo=TH)

    def fake_pdf(lane_cfg, item: rr.DuePeriod):
        pdf, md5 = _make_pdf(tmp_path, f"{item.cadence}-{item.period_key}.pdf", f"x:{item.period_key}".encode())
        return 0, {"status": "ok", "cadence": item.cadence, "period_key": item.period_key, "filename": pdf.name, "pdf_path": str(pdf), "md5": md5, "is_backfill": item.is_backfill, "totals": {}, "missing_inputs": []}, None

    rr.run_lane(
        "cfo", config_path=cfg, now_utc=now, store=store, drive_ops=drive, pdf_runner=fake_pdf,
        alert_sender=lambda r, s, b: True, alert_state_path=tmp_path / "alerts-md5.json", env={},
    )
    row = store.get_row("cfo", "daily", "2027-01-03")
    assert row is not None and row["status"] == "failed" and row["last_error"] == "drive_md5_mismatch"
    assert any(name.startswith("BROKEN-") for _, name in drive.renames)


def test_waiting_failed_lease_overlap_and_line_unknown_never_resends(tmp_path: Path):
    cfg = _write_cfg(tmp_path, first_daily="2027-01-03")
    store = MemoryRunStore()
    drive = FakeDriveOps()
    now = datetime(2027, 1, 4, 9, 30, tzinfo=TH)

    # Exit 2 -> waiting with missing_inputs
    rr.run_lane(
        "cfo", config_path=cfg, now_utc=now, store=store, drive_ops=drive,
        pdf_runner=lambda lc, it: (2, {"status": "waiting", "cadence": it.cadence, "period_key": it.period_key, "pdf_path": None, "missing_inputs": [{"source": "broker", "reason": "portal_offline"}]}, None),
        alert_sender=lambda r, s, b: True, alert_state_path=tmp_path / "alerts-w.json", env={},
    )
    w_row = store.get_row("cfo", "daily", "2027-01-03")
    assert w_row is not None and w_row["status"] == "waiting"
    assert w_row["missing_inputs"] == [{"source": "broker", "reason": "portal_offline"}]
    assert drive.uploads == []

    # Active lease prevents overlap; expired lease allows reclaim.
    c1 = store.claim_period("cfo", "daily", "2027-01-03", "worker-a", 600, now, 5)
    assert c1 is not None
    assert store.claim_period("cfo", "daily", "2027-01-03", "worker-b", 600, now + timedelta(seconds=60), 5) is None
    assert store.claim_period("cfo", "daily", "2027-01-03", "worker-b", 600, now + timedelta(seconds=601), 5) is not None

    # LINE timeout marks 'unknown' and NEVER resends!
    line_attempts = []
    assert store.claim_line_send(c1["id"], now) is True
    store.mark_line_status(c1["id"], "unknown", now)
    res = rr._send_line_once(
        store, c1["id"], "daily", "secret", {"line_enabled": True, "ceo_line_env_key": "CEO_LINE_USER_ID"}, 0, now,
        env={"CEO_LINE_USER_ID": "Utest"}, line_sender=lambda t, m: line_attempts.append(1) or {"ok": True},
    )
    assert res == "already_claimed_or_sent"
    assert line_attempts == []

    # Empty line_target skips without burning line_status.
    store.ensure_rows("cfo", [rr.DuePeriod("daily", "2027-01-02", now, False)])
    r2 = store.get_row("cfo", "daily", "2027-01-02")
    assert r2 is not None
    sk = rr._send_line_once(
        store, r2["id"], "daily", "secret", {"line_enabled": True, "line_target": ""}, 0, now,
        env={}, line_sender=lambda t, m: {"ok": True},
    )
    assert sk == "skipped_missing_target"
    assert store.get_row("cfo", "daily", "2027-01-02")["line_status"] == "none"

    # Bad exit code records failed with last_error <= 200
    cfg2 = _write_cfg(tmp_path, first_daily="2027-01-04")
    st2 = MemoryRunStore()
    now2 = datetime(2027, 1, 5, 9, 30, tzinfo=TH)
    rr.run_lane(
        "cfo", config_path=cfg2, now_utc=now2, store=st2, drive_ops=drive,
        pdf_runner=lambda lc, it: (1, None, "x" * 400),
        alert_sender=lambda r, s, b: True, alert_state_path=tmp_path / "alerts-f.json", env={},
    )
    f_row = st2.get_row("cfo", "daily", "2027-01-04")
    assert f_row is not None and f_row["status"] == "failed" and len(f_row["last_error"]) <= 200


def test_coo_lane_disabled_and_config_timers_and_ddl_parity():
    out = rr.run_lane("coo", config_path=ROOT / "config" / "report-runs.yaml")
    assert out == {"status": "disabled", "lane": "coo", "processed": []}

    # Real config sanity (exact FolderMap IDs, COS times +5m, cos_report_pdf.py, line_target=ceo)
    cfg = rr.load_config(ROOT / "config" / "report-runs.yaml")
    assert cfg["lanes"]["cfo"]["drive_folder_id"] == "156Iv885P4jcfpquKkoiH7WHgO18hw2h_"
    assert cfg["lanes"]["cfo"]["line_target"] == "ceo"
    assert cfg["lanes"]["cfo"]["first_period"] == {
        "daily": "2027-01-01",
        "weekly": "2026-W53",
        "monthly": "2027-01",
        "quarterly": "2027-Q1",
        "annual": "2027",
    }
    assert cfg["lanes"]["coo"]["first_period"]["weekly"] == "2027-W01"
    assert cfg["lanes"]["cfo"]["render_lock_path"] == cfg["lanes"]["coo"]["render_lock_path"]
    assert cfg["lanes"]["coo"]["enabled"] is False
    assert cfg["lanes"]["coo"]["drive_folder_id"] == "1rgD2lh8pK9Wkjhh560JcoqZ8WPbMKY34"
    assert "tools/cos_report_pdf.py" in cfg["lanes"]["coo"]["pdf_cmd"]
    assert cfg["lanes"]["coo"]["schedule_bkk"]["daily"] == "09:05"
    assert cfg["lanes"]["coo"]["schedule_bkk"]["weekly_sat"] == "12:35"

    # Systemd timers have Asia/Bangkok, Persistent=true, and same-day retries
    cfo_timer = (ROOT / "deploy" / "systemd" / "org-cfo-reports.timer").read_text(encoding="utf-8")
    coo_timer = (ROOT / "deploy" / "systemd" / "org-coo-reports.timer").read_text(encoding="utf-8")
    for t_txt in ("09:00:00", "10:30:00", "13:00:00", "17:00:00", "12:30:00"):
        assert t_txt in cfo_timer
    for t_txt in ("09:05:00", "10:35:00", "13:05:00", "17:05:00", "12:35:00"):
        assert t_txt in coo_timer
    for name in ("org-cfo-reports.timer", "org-coo-reports.timer", "org-coo-gmail-billing-harvest.timer"):
        txt = (ROOT / "deploy" / "systemd" / name).read_text(encoding="utf-8")
        assert "Asia/Bangkok" in txt
        assert "Persistent=true" in txt
    assert "*-*~01 18:00:00 Asia/Bangkok" in (ROOT / "deploy" / "systemd" / "org-coo-gmail-billing-harvest.timer").read_text(encoding="utf-8")
    harvest_svc = (ROOT / "deploy" / "systemd" / "org-coo-gmail-billing-harvest.service").read_text(encoding="utf-8")
    assert "tools.report_runner --wake-billing-harvest" in harvest_svc
    assert "send_to_cxo" not in harvest_svc

    # routines.yaml carries all 3 origin:ceo entries with real order IDs
    routines = yaml.safe_load((ROOT / "config" / "routines.yaml").read_text(encoding="utf-8"))
    by_id = {e["id"]: e for e in routines["entries"]}
    assert by_id["cfo-reports-5cadence"]["origin"] == "ceo"
    assert by_id["cfo-reports-5cadence"]["order_ref"] == "O-20261231-1928-35e6"
    assert by_id["coo-ops-reports-5cadence"]["origin"] == "ceo"
    assert by_id["coo-ops-reports-5cadence"]["order_ref"] == "O-20261231-2048-18b8"
    assert by_id["coo-monthly-gmail-billing-harvest"]["origin"] == "ceo"
    assert by_id["coo-monthly-gmail-billing-harvest"]["order_ref"] == "O-20261231-2048-18b8"

    # DDL regexes exist verbatim in docs/design/report-runs-ddl.sql
    ddl = (ROOT / "docs" / "design" / "report-runs-ddl.sql").read_text(encoding="utf-8")
    for cad, pat in rr.PERIOD_KEY_PATTERNS.items():
        assert pat.pattern in ddl, f"pattern mismatch for {cad}"


def test_14_daily_waits_do_not_consume_attempts_then_succeeds(tmp_path: Path):
    cfg = _write_cfg(tmp_path, first_daily="2027-01-03")
    store = MemoryRunStore()
    drive = FakeDriveOps()
    alerts: list[tuple[str, str, str]] = []
    alert_file = tmp_path / "alerts-wait.json"
    now = datetime(2027, 1, 4, 9, 30, tzinfo=TH)

    for _ in range(14):
        rr.run_lane(
            "cfo", config_path=cfg, now_utc=now, store=store, drive_ops=drive,
            pdf_runner=lambda lc, it: (2, {"status": "waiting", "cadence": it.cadence, "period_key": it.period_key, "pdf_path": None, "missing_inputs": [{"source": "xm", "reason": "data_delayed"}]}, None),
            alert_sender=lambda r, s, b: alerts.append((r, s, b)) or True,
            alert_state_path=alert_file,
            env={},
        )
    w_row = store.get_row("cfo", "daily", "2027-01-03")
    assert w_row is not None and w_row["status"] == "waiting" and w_row["attempts"] == 0

    # Data finally arrives -> same-day retry succeeds, sends LINE once to 'ceo', attempts still 0!
    line_sent: list[tuple[str, str]] = []

    def ok_pdf(lc, it: rr.DuePeriod):
        pdf, md5 = _make_pdf(tmp_path, "daily-2027-01-03.pdf", b"ready-now")
        return 0, {"status": "ok", "cadence": it.cadence, "period_key": it.period_key, "filename": pdf.name, "pdf_path": str(pdf), "md5": md5, "is_backfill": it.is_backfill, "totals": {}, "line_text": "SECRET_LINE", "missing_inputs": []}, None

    rr.run_lane(
        "cfo", config_path=cfg, now_utc=datetime(2027, 1, 4, 13, 0, tzinfo=TH), store=store, drive_ops=drive,
        pdf_runner=ok_pdf, line_sender=lambda t, m: line_sent.append((t, m)) or {"ok": True, "_http_status": 200},
        alert_sender=lambda r, s, b: alerts.append((r, s, b)) or True,
        alert_state_path=alert_file,
        env={},
    )
    done_row = store.get_row("cfo", "daily", "2027-01-03")
    assert done_row is not None and done_row["status"] == "done" and done_row["attempts"] == 0
    assert len(line_sent) == 1 and line_sent[0][0] == "ceo"


def test_silent_failure_alerts_deduped_and_harvest_works_without_cxo_role(tmp_path: Path, monkeypatch):
    cfg = _write_cfg(tmp_path, first_daily="2027-01-03")
    raw_cfg = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    raw_cfg["lanes"]["cfo"]["first_period"].update({"weekly": "2027-W02", "monthly": "2027-01", "quarterly": "2027-Q1", "annual": "2027"})
    cfg.write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")
    store = MemoryRunStore()
    drive = FakeDriveOps()
    alerts: list[tuple[str, str, str]] = []
    alert_file = tmp_path / "alerts-fail.json"

    # At 10:30 TH (not last wake yet): waiting produces NO due_day_not_done alert.
    rr.run_lane(
        "cfo", config_path=cfg, now_utc=datetime(2027, 1, 4, 10, 30, tzinfo=TH), store=store, drive_ops=drive,
        pdf_runner=lambda lc, it: (2, {"status": "waiting", "cadence": it.cadence, "period_key": it.period_key, "pdf_path": None, "missing_inputs": [{"source": "xm", "reason": "delayed"}]}, None),
        alert_sender=lambda r, s, b: alerts.append((r, s, b)) or True,
        alert_state_path=alert_file, env={},
    )
    assert alerts == []

    # At 17:00 TH (last wake of due day): emits ONE due_day_not_done letter, deduped on rerun.
    for _ in range(2):
        rr.run_lane(
            "cfo", config_path=cfg, now_utc=datetime(2027, 1, 4, 17, 0, tzinfo=TH), store=store, drive_ops=drive,
            pdf_runner=lambda lc, it: (2, {"status": "waiting", "cadence": it.cadence, "period_key": it.period_key, "pdf_path": None, "missing_inputs": [{"source": "xm", "reason": "delayed"}]}, None),
            alert_sender=lambda r, s, b: alerts.append((r, s, b)) or True,
            alert_state_path=alert_file, env={},
        )
    assert len(alerts) == 1 and "due_day_not_done" in alerts[0][1]

    # Done daily non-backfill row with line_status='unknown' alerts line_not_sent once!
    alerts.clear()
    st2 = MemoryRunStore()
    af2 = tmp_path / "alerts-line.json"

    def ok_pdf(lc, it):
        pdf, md5 = _make_pdf(tmp_path, "d.pdf", b"ok")
        return 0, {"status": "ok", "cadence": it.cadence, "period_key": it.period_key, "filename": pdf.name, "pdf_path": str(pdf), "md5": md5, "is_backfill": it.is_backfill, "totals": {"x": "MONEY_SECRET"}, "line_text": "LINE_SECRET", "missing_inputs": []}, None

    rr.run_lane(
        "cfo", config_path=cfg, now_utc=datetime(2027, 1, 4, 13, 0, tzinfo=TH), store=st2, drive_ops=drive,
        pdf_runner=ok_pdf, line_sender=lambda t, m: (_ for _ in ()).throw(TimeoutError("timeout")),
        alert_sender=lambda r, s, b: alerts.append((r, s, b)) or True,
        alert_state_path=af2, env={},
    )
    assert len(alerts) == 1 and "line_not_sent" in alerts[0][1]
    assert "MONEY_SECRET" not in alerts[0][2] and "LINE_SECRET" not in alerts[0][2]

    # Harvest wake works cleanly with NO CXO_ROLE / CXO_SESSION_ID / CTO_SESSION_ID / WORKER_TASK_ID!
    for k in ("CXO_ROLE", "CXO_SESSION_ID", "CTO_SESSION_ID", "WORKER_TASK_ID"):
        monkeypatch.delenv(k, raising=False)
    sent_harvest: list[tuple[str, str, str, str, str]] = []
    from lib import mailbox as _mb
    from tools import agent_transport as _at, mail_wake as _mw
    monkeypatch.setattr(_at, "_active_session_id", lambda role: "4da7cfa6" if role == "coo" else None)
    monkeypatch.setattr(_mb, "send", lambda role, sid, body, from_r, from_s, **kw: sent_harvest.append((role, sid, from_r, from_s, kw.get("kind", ""))))
    monkeypatch.setattr(_mw, "wake", lambda target, sender: True)
    res_h = rr.wake_billing_harvest()
    assert res_h == {"status": "ok", "target": "coo"}
    assert sent_harvest == [("coo", "4da7cfa6", "system", "gmail-billing-harvest", "ask")]


def test_mark_done_manual_verifies_drive_md5_and_never_sends_line(tmp_path: Path):
    store = MemoryRunStore()
    drive = FakeDriveOps()
    pdf, md5 = _make_pdf(tmp_path, "2026-12.pdf", b"manual-december-report")
    uploaded = drive.upload_file(pdf, pdf.name, "fld_cfo")
    fid = uploaded["id"]

    # Wrong MD5 -> refused, nothing written to DB.
    with pytest.raises(ValueError, match="drive_md5_mismatch"):
        rr.mark_done_manual("cfo", "monthly", "2026-12", fid, "f" * 32, store=store, drive_ops=drive)
    assert store.get_row("cfo", "monthly", "2026-12") is None

    # Matching MD5 -> done, line_status remains 'none' (never sends LINE).
    out = rr.mark_done_manual("cfo", "monthly", "2026-12", fid, md5, store=store, drive_ops=drive)
    assert out["status"] == "done" and out["drive_file_id"] == fid and out["line_status"] == "none"
    row = store.get_row("cfo", "monthly", "2026-12")
    assert row is not None and row["status"] == "done" and row["line_status"] == "none"

    # Re-marking same file id + md5 is idempotent.
    out2 = rr.mark_done_manual("cfo", "monthly", "2026-12", fid, md5, store=store, drive_ops=drive)
    assert out2["drive_file_id"] == fid

    # Overwriting with a different file id is refused.
    pdf2, md5_2 = _make_pdf(tmp_path, "2026-12-other.pdf", b"other")
    fid2 = drive.upload_file(pdf2, pdf2.name, "fld_cfo")["id"]
    with pytest.raises(ValueError, match="period_already_done_different_file"):
        rr.mark_done_manual("cfo", "monthly", "2026-12", fid2, md5_2, store=store, drive_ops=drive)


def test_mark_done_daily_weekly_suppresses_false_line_alert_only_for_manual_none(tmp_path: Path):
    cfg = _write_cfg(tmp_path, first_daily="2027-01-03")
    raw_cfg = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    raw_cfg["lanes"]["cfo"]["first_period"].update({
        "weekly": "2026-W53",
        "monthly": "2027-01",
        "quarterly": "2027-Q1",
        "annual": "2027",
    })
    cfg.write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")

    store = MemoryRunStore()
    drive = FakeDriveOps()
    alerts: list[tuple[str, str, str]] = []
    alert_file = tmp_path / "alerts-manual.json"
    pdf_d, md5_d = _make_pdf(tmp_path, "d-manual.pdf", b"daily-manual")
    fid_d = drive.upload_file(pdf_d, pdf_d.name, "fld_cfo")["id"]
    pdf_w, md5_w = _make_pdf(tmp_path, "w-manual.pdf", b"weekly-manual")
    fid_w = drive.upload_file(pdf_w, pdf_w.name, "fld_cfo")["id"]

    # Mark daily + weekly hand-filed: claimed_by='manual', is_backfill=False, line_status='none'.
    rr.mark_done_manual("cfo", "daily", "2027-01-03", fid_d, md5_d, store=store, drive_ops=drive)
    rr.mark_done_manual("cfo", "weekly", "2026-W53", fid_w, md5_w, store=store, drive_ops=drive)
    assert store.get_row("cfo", "daily", "2027-01-03")["claimed_by"] == "manual"
    assert store.get_row("cfo", "daily", "2027-01-03")["is_backfill"] is False
    assert store.get_row("cfo", "weekly", "2026-W53")["claimed_by"] == "manual"

    out = rr.run_lane(
        "cfo", config_path=cfg, now_utc=datetime(2027, 1, 4, 17, 30, tzinfo=TH),
        store=store, drive_ops=drive,
        alert_sender=lambda r, s, b: alerts.append((r, s, b)) or True,
        card_sender=lambda *a: (_ for _ in ()).throw(AssertionError("no backfill card expected")),
        alert_state_path=alert_file, env={},
    )
    assert alerts == []
    assert out["backfill_card_id"] is None

    # Runner-done daily row (claimed_by=NULL) with line_status='none' MUST still alert line_not_sent.
    st2 = MemoryRunStore()
    rr.mark_done_manual("cfo", "weekly", "2026-W53", fid_w, md5_w, store=st2, drive_ops=drive)
    st2.ensure_rows("cfo", [rr.DuePeriod("daily", "2027-01-03", datetime(2027, 1, 4, 9, 0, tzinfo=TH), False)])
    row2 = st2.get_row("cfo", "daily", "2027-01-03")
    assert row2 is not None
    st2.mark_done(int(row2["id"]), fid_d, md5_d, datetime(2027, 1, 4, 9, 5, tzinfo=TH))
    assert st2.get_row("cfo", "daily", "2027-01-03")["claimed_by"] is None
    alerts2: list[tuple[str, str, str]] = []
    rr.run_lane(
        "cfo", config_path=cfg, now_utc=datetime(2027, 1, 4, 17, 30, tzinfo=TH),
        store=st2, drive_ops=drive,
        alert_sender=lambda r, s, b: alerts2.append((r, s, b)) or True,
        alert_state_path=tmp_path / "alerts-runner-none.json", env={},
    )
    assert len(alerts2) == 1 and "line_not_sent" in alerts2[0][1]

    # Defense-in-depth: manual row whose line_status somehow reached 'unknown' still alerts.
    st3 = MemoryRunStore()
    rr.mark_done_manual("cfo", "weekly", "2026-W53", fid_w, md5_w, store=st3, drive_ops=drive)
    rr.mark_done_manual("cfo", "daily", "2027-01-03", fid_d, md5_d, store=st3, drive_ops=drive)
    st3.conn.execute("UPDATE report_runs SET line_status='unknown' WHERE cadence='daily' AND period_key='2027-01-03'")
    st3.conn.commit()
    alerts3: list[tuple[str, str, str]] = []
    rr.run_lane(
        "cfo", config_path=cfg, now_utc=datetime(2027, 1, 4, 17, 30, tzinfo=TH),
        store=st3, drive_ops=drive,
        alert_sender=lambda r, s, b: alerts3.append((r, s, b)) or True,
        alert_state_path=tmp_path / "alerts-manual-unk.json", env={},
    )
    assert len(alerts3) == 1 and "line_not_sent" in alerts3[0][1]


def test_shared_render_lock_blocks_second_holder_until_timeout(tmp_path: Path):
    import fcntl
    import os

    lock_file = tmp_path / "render.lock"
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(TimeoutError, match="render_lock_timeout"):
            with rr._shared_render_lock(lock_file, wait_s=0.3):
                pass
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    # After release, lock acquires cleanly.
    entered = False
    with rr._shared_render_lock(lock_file, wait_s=0.5):
        entered = True
    assert entered is True
