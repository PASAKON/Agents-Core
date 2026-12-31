#!/usr/bin/env python3
"""Zero-model 5-cadence report catch-up runner for CFO and COS (`public.report_runs`).

Usage:
  bash scripts/hub/org-python.sh tools/report_runner.py --lane cfo|coo [--now-iso ISO] [--dry-run] [--json]

Guarantees:
- Reads lane config from `config/report-runs.yaml` (`coo` stays `enabled: false` until approved).
- Lists due periods across 5 Bangkok-time cadences:
    * daily:     09:00 TH (for yesterday, last `backfill_window_days` days)
    * weekly:    Saturday 12:30 TH (ISO week key YYYY-Www, last `backfill_window_days` days)
    * monthly:   day 1 10:00 TH (previous month, latest due)
    * quarterly: day 3 after quarter end 10:00 TH (latest due)
    * annual:    5 Jan 10:00 TH (previous year, latest due)
- Processes oldest first; atomic row lease prevents two wakes from overlapping on the same period.
- Calls the lane's PDF command with the accepted contract:
    --cadence <c> --period <key> --out-dir <dir> [--backfill] [--allow-partial-gross] --json
  * exit 0 (`status: ok`)     -> verify local MD5, upload privately to Drive, read back MD5 by file id,
                                 rename broken uploads `BROKEN-<name>` (never trash), mark `done` ONLY
                                 when read-back MD5 matches local MD5.
  * exit 2 (`status: waiting`) -> mark `waiting` with `missing_inputs`; no Drive upload, card, or LINE.
  * other exit / bad JSON    -> mark `failed` with fixed `last_error` (<= 200 chars).
- Re-runs never create a second Drive file (`_pick_target_name` reuses matching md5) or a second Run card.
- Late (`is_backfill=True`) completions send NO LINE of their own and collapse into ONE quiet summary card.
- Daily/weekly non-backfill completions send `line_text` at most once via SomPong inbox `POST /v1/send`:
  commits `line_status='claimed'` BEFORE the send, `'sent'` on HTTP 200, `'unknown'` on timeout/error,
  and NEVER resends `claimed`, `sent`, or `unknown`.
- Privacy invariant: NEVER logs, prints, stores in DB, or puts in a card `totals`, `line_text`,
  money figures, bank details, client names, or CEO LINE user ID.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import care_drive_file as cdf  # noqa: E402
from tools import sompong_agy_fallback as inbox_sock  # noqa: E402

DEFAULT_CONFIG = ROOT / "config" / "report-runs.yaml"
TH_TZ = timezone(timedelta(hours=7))
CADENCES = ("daily", "weekly", "monthly", "quarterly", "annual")
CADENCE_ORDER = {c: i for i, c in enumerate(CADENCES)}
VALID_LANES = ("cfo", "coo")
MD5_RE = re.compile(r"^[0-9a-f]{32}$")
PERIOD_KEY_PATTERNS: dict[str, re.Pattern[str]] = {
    "daily": re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$"),
    "weekly": re.compile(r"^[0-9]{4}-W(0[1-9]|[1-4][0-9]|5[0-3])$"),
    "monthly": re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$"),
    "quarterly": re.compile(r"^[0-9]{4}-Q[1-4]$"),
    "annual": re.compile(r"^[0-9]{4}$"),
}
MAX_ERR_LEN = 200


@dataclass(frozen=True)
class DuePeriod:
    cadence: str
    period_key: str
    due_at_bkk: datetime
    is_backfill: bool


class RunStore(Protocol):
    def ensure_rows(self, lane: str, items: Sequence[DuePeriod]) -> None: ...
    def get_row(self, lane: str, cadence: str, period_key: str) -> dict[str, Any] | None: ...
    def claim_period(
        self,
        lane: str,
        cadence: str,
        period_key: str,
        owner: str,
        lease_seconds: int,
        now_utc: datetime,
        max_attempts: int,
    ) -> dict[str, Any] | None: ...
    def mark_waiting(self, row_id: int, missing_inputs: list[dict[str, str]], reason: str, now_utc: datetime) -> None: ...
    def mark_failed(self, row_id: int, reason: str, now_utc: datetime) -> None: ...
    def mark_done(self, row_id: int, drive_file_id: str, md5_hex: str, generated_at: datetime) -> None: ...
    def upsert_manual_done(
        self,
        lane: str,
        cadence: str,
        period_key: str,
        drive_file_id: str,
        md5_hex: str,
        generated_at: datetime,
    ) -> dict[str, Any]: ...
    def list_unnotified_backfills(self, lane: str) -> list[dict[str, Any]]: ...
    def list_lane_rows(self, lane: str) -> list[dict[str, Any]]: ...
    def set_card_id(self, row_ids: Sequence[int], card_id: str, now_utc: datetime) -> None: ...
    def claim_line_send(self, row_id: int, now_utc: datetime) -> bool: ...
    def mark_line_status(self, row_id: int, status: str, now_utc: datetime) -> None: ...


class PostgresRunStore:
    """Direct Postgres hub store for `public.report_runs` (no silent SQLite fallback)."""

    def __init__(self, db_url: str | None = None) -> None:
        url = (db_url or os.environ.get("ORG_DB_URL") or "").strip()
        if not url:
            raise RuntimeError("ORG_DB_URL_missing")
        import psycopg  # noqa: PLC0415
        from psycopg.rows import dict_row  # noqa: PLC0415

        self._psycopg = psycopg
        self._dict_row = dict_row
        self._url = url

    def _conn(self):
        return self._psycopg.connect(self._url, connect_timeout=5, row_factory=self._dict_row)

    def ensure_rows(self, lane: str, items: Sequence[DuePeriod]) -> None:
        if not items:
            return
        with self._conn() as conn:
            with conn.cursor() as cur:
                for it in items:
                    cur.execute(
                        """
                        INSERT INTO public.report_runs (lane, cadence, period_key, status, is_backfill)
                        VALUES (%s, %s, %s, 'pending', %s)
                        ON CONFLICT (lane, cadence, period_key) DO UPDATE
                        SET is_backfill = public.report_runs.is_backfill OR EXCLUDED.is_backfill
                        WHERE public.report_runs.status <> 'done'
                          AND public.report_runs.is_backfill = FALSE
                          AND EXCLUDED.is_backfill = TRUE
                        """,
                        (lane, it.cadence, it.period_key, bool(it.is_backfill)),
                    )
            conn.commit()

    def get_row(self, lane: str, cadence: str, period_key: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM public.report_runs WHERE lane=%s AND cadence=%s AND period_key=%s",
                    (lane, cadence, period_key),
                )
                row = cur.fetchone()
                return dict(row) if row else None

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
        lease_until = now_utc + timedelta(seconds=int(lease_seconds))
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.report_runs
                    SET status = 'running',
                        attempts = CASE WHEN status = 'running' THEN attempts + 1 ELSE attempts END,
                        claimed_by = %s,
                        claimed_at = %s,
                        lease_expires_at = %s,
                        updated_at = %s
                    WHERE lane = %s
                      AND cadence = %s
                      AND period_key = %s
                      AND attempts < %s
                      AND (
                            status IN ('pending', 'waiting', 'failed')
                            OR (status = 'running' AND lease_expires_at < %s)
                          )
                    RETURNING *
                    """,
                    (owner, now_utc, lease_until, now_utc, lane, cadence, period_key, int(max_attempts), now_utc),
                )
                row = cur.fetchone()
            conn.commit()
        return dict(row) if row else None

    def mark_waiting(self, row_id: int, missing_inputs: list[dict[str, str]], reason: str, now_utc: datetime) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.report_runs
                    SET status = 'waiting',
                        missing_inputs = %s::jsonb,
                        last_error = %s,
                        claimed_by = NULL,
                        claimed_at = NULL,
                        lease_expires_at = NULL,
                        updated_at = %s
                    WHERE id = %s AND status <> 'done'
                    """,
                    (json.dumps(missing_inputs, ensure_ascii=False), _trim_err(reason), now_utc, int(row_id)),
                )
            conn.commit()

    def mark_failed(self, row_id: int, reason: str, now_utc: datetime) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.report_runs
                    SET status = 'failed',
                        attempts = attempts + 1,
                        last_error = %s,
                        claimed_by = NULL,
                        claimed_at = NULL,
                        lease_expires_at = NULL,
                        updated_at = %s
                    WHERE id = %s AND status <> 'done'
                    """,
                    (_trim_err(reason), now_utc, int(row_id)),
                )
            conn.commit()

    def mark_done(self, row_id: int, drive_file_id: str, md5_hex: str, generated_at: datetime) -> None:
        md5_clean = str(md5_hex or "").strip().lower()
        if not MD5_RE.fullmatch(md5_clean):
            raise ValueError("invalid_md5")
        if not str(drive_file_id or "").strip():
            raise ValueError("invalid_drive_file_id")
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.report_runs
                    SET status = 'done',
                        drive_file_id = %s,
                        md5 = %s,
                        generated_at = %s,
                        last_error = NULL,
                        missing_inputs = '[]'::jsonb,
                        claimed_by = NULL,
                        claimed_at = NULL,
                        lease_expires_at = NULL,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (str(drive_file_id).strip(), md5_clean, generated_at, generated_at, int(row_id)),
                )
            conn.commit()

    def upsert_manual_done(
        self,
        lane: str,
        cadence: str,
        period_key: str,
        drive_file_id: str,
        md5_hex: str,
        generated_at: datetime,
    ) -> dict[str, Any]:
        md5_clean = str(md5_hex or "").strip().lower()
        fid_clean = str(drive_file_id or "").strip()
        if not MD5_RE.fullmatch(md5_clean):
            raise ValueError("invalid_md5")
        if not fid_clean:
            raise ValueError("invalid_drive_file_id")
        if not validate_period_key(cadence, period_key):
            raise ValueError("invalid_period_key")
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM public.report_runs WHERE lane=%s AND cadence=%s AND period_key=%s",
                    (lane, cadence, period_key),
                )
                existing = cur.fetchone()
                if existing is not None and existing["status"] == "done":
                    if existing["drive_file_id"] == fid_clean and str(existing["md5"] or "").lower() == md5_clean:
                        return dict(existing)
                    raise ValueError("period_already_done_different_file")
                cur.execute(
                    """
                    INSERT INTO public.report_runs
                        (lane, cadence, period_key, status, is_backfill, drive_file_id, md5, generated_at,
                         claimed_by, line_status, updated_at)
                    VALUES (%s, %s, %s, 'done', FALSE, %s, %s, %s, 'manual', 'none', %s)
                    ON CONFLICT (lane, cadence, period_key) DO UPDATE
                    SET status = 'done',
                        drive_file_id = EXCLUDED.drive_file_id,
                        md5 = EXCLUDED.md5,
                        generated_at = EXCLUDED.generated_at,
                        last_error = NULL,
                        missing_inputs = '[]'::jsonb,
                        claimed_by = 'manual',
                        claimed_at = NULL,
                        lease_expires_at = NULL,
                        updated_at = EXCLUDED.updated_at
                    WHERE public.report_runs.status <> 'done'
                    RETURNING *
                    """,
                    (lane, cadence, period_key, fid_clean, md5_clean, generated_at, generated_at),
                )
                row = cur.fetchone()
            conn.commit()
        if row is None:
            raise ValueError("period_already_done_different_file")
        return dict(row)

    def list_unnotified_backfills(self, lane: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, cadence, period_key, drive_file_id
                    FROM public.report_runs
                    WHERE lane = %s
                      AND status = 'done'
                      AND is_backfill = TRUE
                      AND card_id IS NULL
                    ORDER BY cadence, period_key
                    """,
                    (lane,),
                )
                return [dict(r) for r in cur.fetchall()]

    def list_lane_rows(self, lane: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, cadence, period_key, status, is_backfill, attempts,
                           last_error, claimed_by, line_status, card_id, drive_file_id
                    FROM public.report_runs
                    WHERE lane = %s
                    ORDER BY cadence, period_key
                    """,
                    (lane,),
                )
                return [dict(r) for r in cur.fetchall()]

    def set_card_id(self, row_ids: Sequence[int], card_id: str, now_utc: datetime) -> None:
        if not row_ids:
            return
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.report_runs
                    SET card_id = %s, updated_at = %s
                    WHERE id = ANY(%s) AND card_id IS NULL
                    """,
                    (str(card_id).strip(), now_utc, [int(x) for x in row_ids]),
                )
            conn.commit()

    def claim_line_send(self, row_id: int, now_utc: datetime) -> bool:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.report_runs
                    SET line_status = 'claimed',
                        line_at = %s,
                        updated_at = %s
                    WHERE id = %s
                      AND line_status = 'none'
                      AND cadence IN ('daily', 'weekly')
                    RETURNING id
                    """,
                    (now_utc, now_utc, int(row_id)),
                )
                hit = cur.fetchone() is not None
            conn.commit()
        return hit

    def mark_line_status(self, row_id: int, status: str, now_utc: datetime) -> None:
        if status not in ("sent", "unknown"):
            raise ValueError("invalid_line_status")
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.report_runs
                    SET line_status = %s,
                        line_at = %s,
                        updated_at = %s
                    WHERE id = %s AND line_status = 'claimed'
                    """,
                    (status, now_utc, now_utc, int(row_id)),
                )
            conn.commit()


def _trim_err(text: str | None) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    return clean[:MAX_ERR_LEN]


def load_config(path: Path | None = None) -> dict[str, Any]:
    target = DEFAULT_CONFIG if path is None else Path(path)
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("lanes"), dict):
        raise ValueError("invalid_report_runs_config")
    return data


def _parse_hhmm(raw: str) -> tuple[int, int]:
    parts = str(raw).strip().split(":")
    if len(parts) != 2:
        raise ValueError("invalid_schedule_time")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("invalid_schedule_time")
    return hh, mm


def _week_key(d: date) -> str:
    iso_y, iso_w, _ = d.isocalendar()
    return f"{iso_y:04d}-W{iso_w:02d}"


def _month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _prev_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _prev_quarter(year: int, quarter: int) -> tuple[int, int]:
    return (year - 1, 4) if quarter == 1 else (year, quarter - 1)


def _quarter_due_date(year: int, quarter: int) -> date:
    """Day 3 after quarter end: Q1->Apr 3, Q2->Jul 3, Q3->Oct 3, Q4->next Jan 3."""
    if quarter == 1:
        return date(year, 4, 3)
    if quarter == 2:
        return date(year, 7, 3)
    if quarter == 3:
        return date(year, 10, 3)
    return date(year + 1, 1, 3)


def validate_period_key(cadence: str, period_key: str) -> bool:
    pat = PERIOD_KEY_PATTERNS.get(cadence)
    return bool(pat and pat.fullmatch(period_key or ""))


def _period_ord(cadence: str, key: str) -> tuple[int, ...]:
    if cadence == "daily":
        d = date.fromisoformat(key)
        return (d.year, d.month, d.day)
    if cadence == "weekly":
        y_s, w_s = key.split("-W")
        return (int(y_s), int(w_s))
    if cadence == "monthly":
        y_s, m_s = key.split("-")
        return (int(y_s), int(m_s))
    if cadence == "quarterly":
        y_s, q_s = key.split("-Q")
        return (int(y_s), int(q_s))
    return (int(key),)


def compute_due_periods(
    now_bkk: datetime,
    first_period: Mapping[str, str],
    schedule_bkk: Mapping[str, str] | None = None,
    *,
    window_days: int = 15,
) -> list[DuePeriod]:
    """List due periods (last `window_days` days for daily/weekly + latest monthly/quarterly/annual), oldest first."""
    if now_bkk.tzinfo is None:
        now_bkk = now_bkk.replace(tzinfo=TH_TZ)
    else:
        now_bkk = now_bkk.astimezone(TH_TZ)

    sched = dict(schedule_bkk or {})
    d_h, d_m = _parse_hhmm(sched.get("daily", "09:00"))
    w_h, w_m = _parse_hhmm(sched.get("weekly_sat", "12:30"))
    m_h, m_m = _parse_hhmm(sched.get("monthly_day1", "10:00"))
    q_h, q_m = _parse_hhmm(sched.get("quarterly_day3", "10:00"))
    a_h, a_m = _parse_hhmm(sched.get("annual_jan5", "10:00"))
    today = now_bkk.date()

    items: list[DuePeriod] = []

    # 1. Daily: due at 09:00 TH for yesterday (offset 0 = today's run for yesterday).
    first_daily = str(first_period.get("daily") or "").strip()
    if first_daily:
        daily_candidates: list[tuple[str, datetime]] = []
        for offset in range(max(int(window_days), 1)):
            due_day = today - timedelta(days=offset)
            period_day = due_day - timedelta(days=1)
            due_at = datetime(due_day.year, due_day.month, due_day.day, d_h, d_m, tzinfo=TH_TZ)
            pkey = period_day.isoformat()
            if due_at <= now_bkk and _period_ord("daily", pkey) >= _period_ord("daily", first_daily):
                daily_candidates.append((pkey, due_at))
        if daily_candidates:
            latest_key = max(daily_candidates, key=lambda x: x[1])[0]
            for pkey, due_at in daily_candidates:
                is_bf = (pkey != latest_key) or (due_at.date() < today)
                items.append(DuePeriod("daily", pkey, due_at, is_bf))

    # 2. Weekly: due Saturday 12:30 TH.
    first_weekly = str(first_period.get("weekly") or "").strip()
    if first_weekly:
        weekly_candidates: list[tuple[str, datetime]] = []
        seen_weeks: set[str] = set()
        for offset in range(max(int(window_days), 1)):
            due_day = today - timedelta(days=offset)
            if due_day.weekday() != 5:  # Saturday == 5
                continue
            due_at = datetime(due_day.year, due_day.month, due_day.day, w_h, w_m, tzinfo=TH_TZ)
            pkey = _week_key(due_day)
            if pkey in seen_weeks:
                continue
            if due_at <= now_bkk and _period_ord("weekly", pkey) >= _period_ord("weekly", first_weekly):
                seen_weeks.add(pkey)
                weekly_candidates.append((pkey, due_at))
        if weekly_candidates:
            latest_w = max(weekly_candidates, key=lambda x: x[1])[0]
            for pkey, due_at in weekly_candidates:
                is_bf = (pkey != latest_w) or (due_at.date() < today)
                items.append(DuePeriod("weekly", pkey, due_at, is_bf))

    # 3. Monthly: latest month due day 1 10:00 TH.
    first_monthly = str(first_period.get("monthly") or "").strip()
    if first_monthly:
        due_y, due_m = today.year, today.month
        due_at = datetime(due_y, due_m, 1, m_h, m_m, tzinfo=TH_TZ)
        if due_at > now_bkk:
            due_y, due_m = _prev_month(due_y, due_m)
            due_at = datetime(due_y, due_m, 1, m_h, m_m, tzinfo=TH_TZ)
        rep_y, rep_m = _prev_month(due_y, due_m)
        pkey = _month_key(rep_y, rep_m)
        if _period_ord("monthly", pkey) >= _period_ord("monthly", first_monthly):
            items.append(DuePeriod("monthly", pkey, due_at, due_at.date() < today))

    # 4. Quarterly: latest quarter due day 3 after quarter end 10:00 TH.
    first_quarterly = str(first_period.get("quarterly") or "").strip()
    if first_quarterly:
        cur_q = (today.month - 1) // 3 + 1
        rep_y, rep_q = _prev_quarter(today.year, cur_q)
        due_d = _quarter_due_date(rep_y, rep_q)
        due_at = datetime(due_d.year, due_d.month, due_d.day, q_h, q_m, tzinfo=TH_TZ)
        if due_at > now_bkk:
            rep_y, rep_q = _prev_quarter(rep_y, rep_q)
            due_d = _quarter_due_date(rep_y, rep_q)
            due_at = datetime(due_d.year, due_d.month, due_d.day, q_h, q_m, tzinfo=TH_TZ)
        pkey = f"{rep_y:04d}-Q{rep_q}"
        if _period_ord("quarterly", pkey) >= _period_ord("quarterly", first_quarterly):
            items.append(DuePeriod("quarterly", pkey, due_at, due_at.date() < today))

    # 5. Annual: latest year due 5 Jan 10:00 TH.
    first_annual = str(first_period.get("annual") or "").strip()
    if first_annual:
        rep_y = today.year - 1
        due_at = datetime(today.year, 1, 5, a_h, a_m, tzinfo=TH_TZ)
        if due_at > now_bkk:
            rep_y -= 1
            due_at = datetime(today.year - 1, 1, 5, a_h, a_m, tzinfo=TH_TZ)
        pkey = f"{rep_y:04d}"
        if _period_ord("annual", pkey) >= _period_ord("annual", first_annual):
            items.append(DuePeriod("annual", pkey, due_at, due_at.date() < today))

    # Oldest first so backfills finish before today's daily/weekly report LINE summary counts them.
    items.sort(key=lambda it: (it.due_at_bkk, CADENCE_ORDER[it.cadence], it.period_key))
    return items


def _sanitize_missing_inputs(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for item in raw[:20]:
        if isinstance(item, Mapping):
            src = re.sub(r"\s+", " ", str(item.get("source") or "unknown")).strip()[:64]
            rsn = re.sub(r"\s+", " ", str(item.get("reason") or "missing")).strip()[:120]
            out.append({"source": src, "reason": rsn})
    return out


@contextmanager
def _shared_render_lock(lock_path: Path | None, *, wait_s: float = 600.0) -> Iterator[None]:
    """Serialize PDF renders across CFO and COS timers on the same host via flock."""
    if lock_path is None:
        yield
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + max(wait_s, 0.0)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("render_lock_timeout")
                time.sleep(0.25)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def mark_done_manual(
    lane: str,
    cadence: str,
    period_key: str,
    file_id: str,
    expected_md5: str,
    *,
    now_utc: datetime | None = None,
    store: RunStore | None = None,
    drive_ops: cdf.DriveOps | None = None,
) -> dict[str, Any]:
    """Record a hand-filed report as done ONLY after reading matching md5 back from Drive by file id.

    Never sends LINE. Refuses overwriting an already-done row with a different file id or md5.
    """
    if lane not in VALID_LANES:
        raise ValueError("invalid_lane")
    if not validate_period_key(cadence, period_key):
        raise ValueError("invalid_period_key")
    fid = str(file_id or "").strip()
    want_md5 = str(expected_md5 or "").strip().lower()
    if not fid:
        raise ValueError("invalid_drive_file_id")
    if not MD5_RE.fullmatch(want_md5):
        raise ValueError("invalid_md5")

    eff_drive = drive_ops or cdf.RestDriveOps()
    meta = eff_drive.get_file_meta(fid)
    got_md5 = str((meta or {}).get("md5Checksum") or "").strip().lower()
    if not got_md5 or got_md5 != want_md5:
        raise ValueError("drive_md5_mismatch")

    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    eff_store = store or PostgresRunStore()
    row = eff_store.upsert_manual_done(lane, cadence, period_key, fid, want_md5, eff_now)
    return {
        "status": "done",
        "lane": lane,
        "cadence": cadence,
        "period_key": period_key,
        "drive_file_id": row["drive_file_id"],
        "md5": row["md5"],
        "line_status": row.get("line_status", "none"),
    }


def _default_pdf_runner(
    lane_cfg: Mapping[str, Any],
    item: DuePeriod,
) -> tuple[int, dict[str, Any] | None, str | None]:
    base_cmd = [str(x) for x in (lane_cfg.get("pdf_cmd") or ())]
    if not base_cmd:
        return 1, None, "pdf_cmd_missing"
    out_dir = Path(str(lane_cfg.get("out_dir") or f"/tmp/report-runner-{item.cadence}"))
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        *base_cmd,
        "--cadence", item.cadence,
        "--period", item.period_key,
        "--out-dir", str(out_dir),
    ]
    if item.is_backfill:
        cmd.append("--backfill")
    if bool(lane_cfg.get("allow_partial_gross", False)):
        cmd.append("--allow-partial-gross")
    cmd.append("--json")
    timeout_s = int(lane_cfg.get("pdf_timeout_s") or 300)
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired:
        return 124, None, "pdf_timeout"
    except OSError as exc:
        return 127, None, f"pdf_os_error_{type(exc).__name__.lower()}"
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return proc.returncode, None, f"pdf_exit_{proc.returncode}_empty"
    payload = None
    for ln in reversed(lines):
        if ln.startswith("{"):
            try:
                parsed = json.loads(ln)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                payload = parsed
                break
    if payload is None:
        return proc.returncode, None, f"pdf_exit_{proc.returncode}_bad_json"
    return proc.returncode, payload, None


def _upload_and_verify_drive(
    drive_ops: cdf.DriveOps,
    folder_id: str,
    pdf_path: Path,
    target_name: str,
    local_md5: str,
) -> tuple[bool, str | None, str | None]:
    """Upload PDF privately (no sharing), reuse matching md5, verify md5Checksum read-back by file id."""
    existing = drive_ops.list_children(folder_id)
    chosen_name, match = cdf._pick_target_name(target_name, local_md5, existing)
    if match is not None and match.get("id"):
        fid = str(match["id"])
        meta = drive_ops.get_file_meta(fid)
        got = str(meta.get("md5Checksum") or "").strip().lower()
        if got == local_md5:
            return True, fid, None
        return False, None, "drive_existing_md5_mismatch"

    uploaded = drive_ops.upload_file(pdf_path, chosen_name, folder_id)
    fid = str(uploaded.get("id") or "").strip()
    if not fid:
        return False, None, "drive_upload_no_id"
    meta = drive_ops.get_file_meta(fid)
    got = str(meta.get("md5Checksum") or "").strip().lower()
    if got != local_md5:
        try:
            drive_ops.rename_file(fid, f"BROKEN-{chosen_name}")
        except Exception:  # noqa: BLE001
            pass
        return False, None, "drive_md5_mismatch"
    return True, fid, None


def _default_line_sender(target: str, text: str) -> dict[str, Any]:
    return inbox_sock.sock_json(
        "POST",
        "/v1/send",
        {"platform": "line", "target": target, "text": text},
        timeout=30.0,
    )


def _default_card_sender(lane: str, lane_cfg: Mapping[str, Any], rows: Sequence[dict[str, Any]], today_bkk: date) -> str | None:
    title = str(lane_cfg.get("card_title") or f"{lane.upper()} Report").strip()
    listed = ", ".join(f"{r['cadence']}:{r['period_key']}" for r in rows[:12])
    if len(rows) > 12:
        listed += f", +{len(rows) - 12} more"
    question = f"{title}: filed {len(rows)} late report(s)"
    why = f"Backfill verified on Drive (md5 checked): {listed}"
    job_key = f"{lane}-report-backfill-{today_bkk.isoformat()}"
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "ask_run.py"),
        "ask",
        "--question", question[:180],
        "--why", why[:400],
        "--option", "รับทราบ",
        "--option", "ตรวจสอบย้อนหลัง",
        "--recommended", "1",
        "--job", job_key,
        "--lane", lane,
        "--quiet",
        "--json",
    ]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return None
    for ln in reversed(proc.stdout.splitlines()):
        s = ln.strip()
        if s.startswith("{"):
            try:
                data = json.loads(s)
            except ValueError:
                continue
            qid = str(data.get("id") or data.get("question_id") or "").strip()
            if qid:
                return qid
    return None


def _send_system_letter(
    role: str,
    subject: str,
    body: str,
    *,
    sender_id: str = "report-runner",
    kind: str = "blocker",
) -> bool:
    """Deliver a system letter directly via lib.mailbox.send + mail_wake.wake (no CXO_ROLE needed)."""
    from lib import mailbox  # noqa: PLC0415
    from tools import agent_transport, mail_wake  # noqa: PLC0415

    sid = agent_transport._active_session_id(role)
    if not sid:
        return False
    mailbox.send(
        role,
        sid,
        body,
        "system",
        sender_id,
        kind=kind,
        subject=subject[:80],
    )
    try:
        mail_wake.wake(f"{role}-{sid}", sender_id.upper())
    except Exception:  # noqa: BLE001
        pass
    return True


def _load_alert_state(path: Path | None) -> set[str]:
    if path is None or not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(x) for x in data}
    except (OSError, ValueError):
        pass
    return set()


def _save_alert_state(path: Path | None, keys: set[str]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(sorted(keys)).encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _safe_reason_word(raw: Any, fallback: str) -> str:
    txt = re.sub(r"[^A-Za-z0-9_:-]", "_", str(raw or "").strip())[:64].strip("_")
    return txt or fallback


def _emit_silent_failure_alerts(
    lane: str,
    lane_cfg: Mapping[str, Any],
    store: RunStore,
    due_by_key: Mapping[tuple[str, str], DuePeriod],
    now_bkk: datetime,
    *,
    alert_sender: Callable[[str, str, str], bool],
    max_attempts: int,
    alert_state_path: Path | None = None,
) -> list[dict[str, str]]:
    """Send ONE letter per (lane, cadence, period_key, alert_kind) with fixed reason word only (no money/PII)."""
    sched = lane_cfg.get("schedule_bkk") or {}
    lw_h, lw_m = _parse_hhmm(sched.get("last_wake_hhmm") or "17:00")
    past_last_wake_today = (now_bkk.hour, now_bkk.minute) >= (lw_h, lw_m)

    sent_keys = _load_alert_state(alert_state_path)
    emitted: list[dict[str, str]] = []
    dirty = False

    for row in store.list_lane_rows(lane):
        cad = str(row["cadence"])
        pkey = str(row["period_key"])
        st = str(row["status"])
        is_bf = bool(row.get("is_backfill"))
        attempts = int(row.get("attempts") or 0)
        line_st = str(row.get("line_status") or "none")
        due_it = due_by_key.get((cad, pkey))

        problems: list[tuple[str, str]] = []
        if st != "done" and attempts >= max_attempts:
            problems.append(("attempts_capped", _safe_reason_word(row.get("last_error"), "max_attempts_reached")))
        if st != "done" and due_it is not None:
            if due_it.due_at_bkk.date() < now_bkk.date() or (due_it.due_at_bkk.date() == now_bkk.date() and past_last_wake_today):
                problems.append(("due_day_not_done", _safe_reason_word(row.get("last_error"), st)))
        if st == "done" and cad in ("daily", "weekly") and not is_bf and line_st in ("none", "claimed", "unknown"):
            # Hand-filed rows recorded via mark-done intentionally skip LINE (claimed_by='manual', line_status='none').
            if not (line_st == "none" and str(row.get("claimed_by") or "") == "manual"):
                problems.append(("line_not_sent", f"line_{_safe_reason_word(line_st, 'missing')}"))

        for kind, reason_word in problems:
            dedup_key = f"{lane}:{cad}:{pkey}:{kind}"
            if dedup_key in sent_keys:
                continue
            subject = f"report alert: {lane} {cad} {pkey} {kind}"
            body = f"blocker · normal · report_runner lane={lane} cadence={cad} period={pkey} alert={kind} reason={reason_word}"
            try:
                ok = bool(alert_sender(lane, subject, body))
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                sent_keys.add(dedup_key)
                dirty = True
                emitted.append({"cadence": cad, "period_key": pkey, "alert": kind, "reason": reason_word})

    if dirty:
        _save_alert_state(alert_state_path, sent_keys)
    return emitted


def _send_line_once(
    store: RunStore,
    row_id: int,
    cadence: str,
    line_text: str,
    lane_cfg: Mapping[str, Any],
    late_filed_count: int,
    now_utc: datetime,
    *,
    env: Mapping[str, str],
    line_sender: Callable[[str, str], dict[str, Any]],
) -> str:
    """Strictly at-most-once LINE send: commit `claimed` BEFORE calling POST /v1/send.

    Uses fixed target alias (`line_target`, default 'ceo') so the runner never holds CEO_LINE_USER_ID.
    """
    if cadence not in ("daily", "weekly"):
        return "skipped_cadence"
    if not bool(lane_cfg.get("line_enabled", True)):
        return "skipped_disabled"
    clean_text = str(line_text or "").strip()
    if not clean_text:
        return "skipped_empty_text"
    raw_target = lane_cfg["line_target"] if "line_target" in lane_cfg else "ceo"
    target = str(raw_target if raw_target is not None else "").strip()
    if not target:
        return "skipped_missing_target"

    if not store.claim_line_send(row_id, now_utc):
        return "already_claimed_or_sent"

    msg = clean_text
    if late_filed_count > 0:
        msg = f"{clean_text}\n(ย้อนหลังที่ส่งเพิ่มรอบนี้: {int(late_filed_count)} ฉบับ)"
    try:
        resp = line_sender(target, msg)
    except Exception:  # noqa: BLE001 -- timeout/crash -> unknown; NEVER resend
        store.mark_line_status(row_id, "unknown", now_utc)
        return "unknown"
    status_code = resp.get("_http_status") if isinstance(resp, Mapping) else None
    if isinstance(resp, Mapping) and (resp.get("ok") is True or (status_code == 200 and not resp.get("error"))):
        store.mark_line_status(row_id, "sent", now_utc)
        return "sent"
    store.mark_line_status(row_id, "unknown", now_utc)
    return "unknown"


def run_lane(
    lane: str,
    *,
    config_path: Path | None = None,
    now_utc: datetime | None = None,
    owner: str | None = None,
    dry_run: bool = False,
    store: RunStore | None = None,
    drive_ops: cdf.DriveOps | None = None,
    pdf_runner: Callable[[Mapping[str, Any], DuePeriod], tuple[int, dict[str, Any] | None, str | None]] | None = None,
    line_sender: Callable[[str, str], dict[str, Any]] | None = None,
    card_sender: Callable[[str, Mapping[str, Any], Sequence[dict[str, Any]], date], str | None] | None = None,
    alert_sender: Callable[[str, str, str], bool] | None = None,
    alert_state_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run one catch-up wake for `cfo` or `coo`. Never emits `totals`, `line_text`, or LINE IDs."""
    if lane not in VALID_LANES:
        raise ValueError("invalid_lane")
    cfg = load_config(config_path)
    lane_cfg = dict((cfg.get("lanes") or {}).get(lane) or {})
    if not lane_cfg:
        raise ValueError("lane_not_configured")
    if not bool(lane_cfg.get("enabled", False)):
        return {"status": "disabled", "lane": lane, "processed": []}

    eff_now_utc = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    now_bkk = eff_now_utc.astimezone(TH_TZ)
    eff_env = os.environ if env is None else env
    due = compute_due_periods(
        now_bkk,
        lane_cfg.get("first_period") or {},
        lane_cfg.get("schedule_bkk") or {},
        window_days=int(lane_cfg.get("backfill_window_days") or 15),
    )

    if dry_run:
        return {
            "status": "dry_run",
            "lane": lane,
            "now_bkk": now_bkk.isoformat(),
            "due": [
                {
                    "cadence": d.cadence,
                    "period_key": d.period_key,
                    "due_at_bkk": d.due_at_bkk.isoformat(),
                    "is_backfill": d.is_backfill,
                }
                for d in due
            ],
        }

    eff_store = store or PostgresRunStore()
    eff_pdf = pdf_runner or _default_pdf_runner
    eff_line = line_sender or _default_line_sender
    eff_card = card_sender or _default_card_sender
    eff_owner = owner or f"report-runner-{lane}-{os.getpid()}"
    lease_s = int(lane_cfg.get("lease_seconds") or 900)
    max_attempts = int(lane_cfg.get("max_attempts") or 5)

    folder_env = str(lane_cfg.get("drive_folder_env_key") or "").strip()
    folder_id = str(lane_cfg.get("drive_folder_id") or "").strip() or (
        str(eff_env.get(folder_env) or "").strip() if folder_env else ""
    )
    cfg_lock_path = lane_cfg.get("render_lock_path")
    render_lock_path = Path(str(cfg_lock_path)) if cfg_lock_path else None

    eff_store.ensure_rows(lane, due)
    processed: list[dict[str, Any]] = []
    late_filed_this_wake = 0
    pending_line: list[tuple[int, str, str]] = []

    for item in due:
        claimed = eff_store.claim_period(lane, item.cadence, item.period_key, eff_owner, lease_s, eff_now_utc, max_attempts)
        if claimed is None:
            existing = eff_store.get_row(lane, item.cadence, item.period_key)
            processed.append({
                "cadence": item.cadence,
                "period_key": item.period_key,
                "outcome": "skipped_done" if (existing and existing.get("status") == "done") else "skipped_claimed_or_capped",
            })
            continue

        row_id = int(claimed["id"])
        is_bf = bool(claimed.get("is_backfill", item.is_backfill))
        eff_item = DuePeriod(item.cadence, item.period_key, item.due_at_bkk, is_bf)

        if not folder_id:
            eff_store.mark_failed(row_id, "missing_drive_folder_id", eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "failed", "reason": "missing_drive_folder_id"})
            continue

        try:
            with _shared_render_lock(render_lock_path):
                rc, payload, call_err = eff_pdf(lane_cfg, eff_item)
        except TimeoutError:
            rc, payload, call_err = 124, None, "render_lock_timeout"
        if call_err is not None:
            eff_store.mark_failed(row_id, call_err, eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "failed", "reason": call_err})
            continue

        if rc == 2 and isinstance(payload, Mapping) and payload.get("status") == "waiting":
            missing = _sanitize_missing_inputs(payload.get("missing_inputs"))
            first_reason = missing[0]["reason"] if missing else "waiting_inputs"
            eff_store.mark_waiting(row_id, missing, first_reason, eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "waiting", "reason": first_reason})
            continue

        if rc != 0 or not isinstance(payload, Mapping) or payload.get("status") != "ok":
            rsn = f"pdf_exit_{rc}"
            eff_store.mark_failed(row_id, rsn, eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "failed", "reason": rsn})
            continue

        pdf_raw = str(payload.get("pdf_path") or "").strip()
        reported_md5 = str(payload.get("md5") or "").strip().lower()
        target_name = str(payload.get("filename") or (Path(pdf_raw).name if pdf_raw else "")).strip()
        if not pdf_raw or not target_name or not MD5_RE.fullmatch(reported_md5):
            eff_store.mark_failed(row_id, "pdf_invalid_ok_payload", eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "failed", "reason": "pdf_invalid_ok_payload"})
            continue

        pdf_path = Path(pdf_raw)
        if not pdf_path.is_file():
            eff_store.mark_failed(row_id, "pdf_file_missing", eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "failed", "reason": "pdf_file_missing"})
            continue

        local_md5 = cdf.file_md5(pdf_path).lower()
        if local_md5 != reported_md5:
            eff_store.mark_failed(row_id, "pdf_md5_mismatch", eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "failed", "reason": "pdf_md5_mismatch"})
            continue

        eff_drive = drive_ops or cdf.RestDriveOps()
        try:
            ok_up, file_id, up_err = _upload_and_verify_drive(eff_drive, folder_id, pdf_path, target_name, local_md5)
        except Exception as exc:  # noqa: BLE001
            ok_up, file_id, up_err = False, None, f"drive_error_{type(exc).__name__.lower()}"
        if not ok_up or not file_id:
            rsn = up_err or "drive_upload_failed"
            eff_store.mark_failed(row_id, rsn, eff_now_utc)
            processed.append({"cadence": item.cadence, "period_key": item.period_key, "outcome": "failed", "reason": rsn})
            continue

        eff_store.mark_done(row_id, file_id, local_md5, eff_now_utc)
        if is_bf:
            late_filed_this_wake += 1
        elif item.cadence in ("daily", "weekly"):
            # `line_text` stays strictly in memory (never logged, never stored in DB).
            line_text = str(payload.get("line_text") or "")
            if line_text.strip():
                pending_line.append((row_id, item.cadence, line_text))
        processed.append({
            "cadence": item.cadence,
            "period_key": item.period_key,
            "outcome": "done",
            "is_backfill": is_bf,
            "drive_file_id": file_id,
        })

    # Send LINE summary ONLY for non-backfill daily/weekly completions, with late-filed count appended.
    line_results: list[dict[str, str]] = []
    for row_id, cadence, line_text in pending_line:
        res_st = _send_line_once(
            eff_store, row_id, cadence, line_text, lane_cfg, late_filed_this_wake, eff_now_utc,
            env=eff_env, line_sender=eff_line,
        )
        line_results.append({"cadence": cadence, "line_status": res_st})

    # ONE summary Run card for all unnotified backfill completions (re-runs create NO second card).
    unnotified = eff_store.list_unnotified_backfills(lane)
    card_id: str | None = None
    if unnotified:
        try:
            card_id = eff_card(lane, lane_cfg, unnotified, now_bkk.date())
        except Exception:  # noqa: BLE001
            card_id = None
        if card_id:
            eff_store.set_card_id([int(r["id"]) for r in unnotified], card_id, eff_now_utc)

    # Alert the owning C-level once per (lane, cadence, period_key, alert_kind) for silent failures.
    eff_alert_sender = alert_sender or (lambda role, subj, body: _send_system_letter(role, subj, body))
    cfg_alert_path = lane_cfg.get("alert_state_path")
    eff_alert_path = alert_state_path if alert_state_path is not None else (Path(str(cfg_alert_path)) if cfg_alert_path else None)
    due_by_key = {(d.cadence, d.period_key): d for d in due}
    alerts = _emit_silent_failure_alerts(
        lane,
        lane_cfg,
        eff_store,
        due_by_key,
        now_bkk,
        alert_sender=eff_alert_sender,
        max_attempts=max_attempts,
        alert_state_path=eff_alert_path,
    )

    return {
        "status": "ok",
        "lane": lane,
        "now_bkk": now_bkk.isoformat(),
        "late_filed_count": late_filed_this_wake,
        "backfill_card_id": card_id,
        "processed": processed,
        "line_results": line_results,
        "alerts": alerts,
    }


def wake_billing_harvest(*, sender: Callable[..., bool] | None = None) -> dict[str, Any]:
    """Wake COS for the monthly Gmail billing harvest without needing CXO_ROLE in the unit env."""
    fn = sender or _send_system_letter
    ok = bool(
        fn(
            "coo",
            "Monthly Gmail billing harvest due",
            "ask · normal · Monthly Gmail billing harvest is due (last day of month, 18:00 TH). "
            "Prepare receipts and invoices for CFO monthly close tomorrow 10:00 TH.",
            sender_id="gmail-billing-harvest",
            kind="ask",
        )
    )
    return {"status": "ok" if ok else "no_active_session", "target": "coo"}


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "mark-done":
        mp = argparse.ArgumentParser(prog="report_runner.py mark-done")
        mp.add_argument("--lane", required=True, choices=VALID_LANES)
        mp.add_argument("--cadence", required=True, choices=CADENCES)
        mp.add_argument("--period", required=True)
        mp.add_argument("--file-id", required=True)
        mp.add_argument("--md5", required=True)
        mp.add_argument("--json", action="store_true")
        margs = mp.parse_args(raw_argv[1:])
        try:
            out = mark_done_manual(margs.lane, margs.cadence, margs.period, margs.file_id, margs.md5)
        except Exception as exc:  # noqa: BLE001
            code = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            print(json.dumps({"status": "error", "error": _trim_err(code)}), file=sys.stderr)
            return 1
        print(json.dumps(out, ensure_ascii=False))
        return 0

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", default=None, choices=VALID_LANES)
    parser.add_argument("--wake-billing-harvest", action="store_true", help="Send monthly Gmail billing harvest wake to COS (no CXO_ROLE needed)")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--now-iso", default=None, help="Optional ISO timestamp override for dry-run/testing")
    parser.add_argument("--owner", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(raw_argv)

    if args.wake_billing_harvest:
        try:
            out = wake_billing_harvest()
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"status": "error", "error": _trim_err(type(exc).__name__)}), file=sys.stderr)
            return 1
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out["status"] == "ok" else 1

    if not args.lane:
        parser.error("--lane is required unless --wake-billing-harvest is set")

    now_utc: datetime | None = None
    if args.now_iso:
        raw_ts = args.now_iso.strip()
        if raw_ts.endswith("Z"):
            raw_ts = raw_ts[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw_ts)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=TH_TZ)
        now_utc = parsed.astimezone(timezone.utc)

    try:
        out = run_lane(
            args.lane,
            config_path=args.config,
            now_utc=now_utc,
            owner=args.owner,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "error", "error": _trim_err(type(exc).__name__)}), file=sys.stderr)
        return 1

    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
