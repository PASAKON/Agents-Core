"""Spend Control & Waste Ledger (state/cfo/spend-control-plan-2026-12-26.md §5, §11, §13).

Provides:
  - Pure Asia/Bangkok (UTC+7) carry-over allowance math (`compute_allowance`).
    Unused daily allowance carries forward within the same Mon-Sun week; unused
    weekly allowance carries forward within the same calendar month; month end
    resets to 0 and never carries into the next month.
  - Postgres DDL (`PG_DDL`) matching the org hub schema, plus a zero-dependency
    SQLite backend (`SpendLedger`) so tests run 100% offline inside box.sh.
  - Pre-call reserve / settle / release lifecycle with §13 waste grading:
      * maker (`set_by == reserved_by`) may NOT grade its own item `used`/`rejected`.
      * `rejected` requires a valid `cause`.
      * third-attempt refusal (>=2 prior `rejected` in same `redo_of` chain) applies
        ONLY when `reserved_amount > 0` AND `refuse_third_redo=True` (default OFF).
  - Special budget grant recording (`spend_grants`), `scope` in `('day', 'week')` only,
    always clipped to the hard monthly cap (`month_cap` is never raised by grants).
  - Postgres backend (`PostgresSpendLedger`) via `lib.db.get_conn()` with transactional
    advisory lock on `reserve()`.
"""
from __future__ import annotations

import calendar
import datetime as dt
import os
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BKK = dt.timezone(dt.timedelta(hours=7))

LANES = frozenset({"cto", "cmo", "coo", "cfo", "cgo", "shared"})
UNITS = frozenset({"usd", "flow_credits", "colab_cu", "elevenlabs_chars", "flow_images", "intel_scraper_usd"})
GRANT_SCOPES = frozenset({"day", "week"})
STATUSES = frozenset({"reserved", "settled", "released"})
RESULTS = frozenset({"used", "rejected", "failed-charged", "failed-free", "test"})
CAUSES = frozenset({
    "brief",
    "prompt",
    "reference_continuity",
    "model_limit",
    "pipe_tool_bug",
    "skill_wrong",
    "wrong_recipient",
    "duplicate_send",
    "changed_mind",
})

PG_DDL = """
CREATE TABLE IF NOT EXISTS spend_entries (
    spend_id        TEXT PRIMARY KEY,
    lane            TEXT NOT NULL,
    provider        TEXT NOT NULL,
    unit            TEXT NOT NULL,
    reserved_amount DOUBLE PRECISION NOT NULL CHECK (reserved_amount >= 0),
    settled_amount  DOUBLE PRECISION,
    status          TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'released')),
    reserved_by     TEXT NOT NULL,
    card_id         TEXT,
    episode_id      TEXT,
    created_at      TIMESTAMPTZ NOT NULL,
    settled_at      TIMESTAMPTZ,
    result          TEXT,
    cause           TEXT,
    set_by          TEXT,
    graded_at       TIMESTAMPTZ,
    redo_of         TEXT
);
CREATE INDEX IF NOT EXISTS idx_spend_entries_unit_created ON spend_entries (unit, created_at);
CREATE INDEX IF NOT EXISTS idx_spend_entries_redo_of ON spend_entries (redo_of);

CREATE TABLE IF NOT EXISTS spend_grants (
    grant_id        TEXT PRIMARY KEY,
    card_id         TEXT NOT NULL UNIQUE,
    lane            TEXT NOT NULL,
    unit            TEXT NOT NULL,
    amount          DOUBLE PRECISION NOT NULL CHECK (amount > 0),
    granted_at      TIMESTAMPTZ NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL,
    scope           TEXT NOT NULL DEFAULT 'day' CHECK (scope IN ('day', 'week'))
);
"""

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS spend_entries (
    spend_id        TEXT PRIMARY KEY,
    lane            TEXT NOT NULL,
    provider        TEXT NOT NULL,
    unit            TEXT NOT NULL,
    reserved_amount REAL NOT NULL CHECK (reserved_amount >= 0),
    settled_amount  REAL,
    status          TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'released')),
    reserved_by     TEXT NOT NULL,
    card_id         TEXT,
    episode_id      TEXT,
    created_at      TEXT NOT NULL,
    settled_at      TEXT,
    result          TEXT,
    cause           TEXT,
    set_by          TEXT,
    graded_at       TEXT,
    redo_of         TEXT
);
CREATE TABLE IF NOT EXISTS spend_grants (
    grant_id        TEXT PRIMARY KEY,
    card_id         TEXT NOT NULL UNIQUE,
    lane            TEXT NOT NULL,
    unit            TEXT NOT NULL,
    amount          REAL NOT NULL CHECK (amount > 0),
    granted_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    scope           TEXT NOT NULL DEFAULT 'day' CHECK (scope IN ('day', 'week'))
);
"""


class SpendRuleError(ValueError):
    """Raised when a reservation, grant, or waste grading violates spend policy."""


def _to_bkk(ts: dt.datetime) -> dt.datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=dt.timezone.utc).astimezone(BKK)
    return ts.astimezone(BKK)


def month_bounds_bkk(now: dt.datetime) -> tuple[dt.datetime, dt.datetime, int]:
    """Return (month_start_bkk, month_end_bkk_exclusive, days_in_month)."""
    local = _to_bkk(now)
    days = calendar.monthrange(local.year, local.month)[1]
    start = dt.datetime(local.year, local.month, 1, 0, 0, 0, tzinfo=BKK)
    if local.month == 12:
        end = dt.datetime(local.year + 1, 1, 1, 0, 0, 0, tzinfo=BKK)
    else:
        end = dt.datetime(local.year, local.month + 1, 1, 0, 0, 0, tzinfo=BKK)
    return start, end, days


def week_start_bkk(now: dt.datetime) -> dt.datetime:
    """Return Monday 00:00 BKK of `now`'s week, clipped to the start of the current month."""
    local = _to_bkk(now)
    mon = dt.datetime(local.year, local.month, local.day, 0, 0, 0, tzinfo=BKK) - dt.timedelta(days=local.weekday())
    m_start, _, _ = month_bounds_bkk(now)
    return max(mon, m_start)


def day_end_bkk(now: dt.datetime) -> dt.datetime:
    """Return midnight 24:00 BKK (start of next BKK day) for a `day` grant."""
    local = _to_bkk(now)
    start = dt.datetime(local.year, local.month, local.day, 0, 0, 0, tzinfo=BKK)
    return start + dt.timedelta(days=1)


def week_end_bkk(now: dt.datetime) -> dt.datetime:
    """Return Sunday 24:00 BKK, clipped to the end of the current calendar month."""
    local = _to_bkk(now)
    _, m_end, _ = month_bounds_bkk(local)
    today_start = dt.datetime(local.year, local.month, local.day, 0, 0, 0, tzinfo=BKK)
    next_mon = today_start + dt.timedelta(days=7 - local.weekday())
    return min(next_mon, m_end)


@dataclass(frozen=True)
class AllowanceSnapshot:
    month_cap: float
    daily_base: float
    days_elapsed_in_month: int
    days_in_month: int
    spent_month: float
    spent_week: float
    month_grants: float
    week_grants: float
    month_room: float
    week_room: float
    day_room: float
    available_today: float
    day_grants: float = 0.0


def compute_allowance(
    *,
    month_cap: float,
    now: dt.datetime,
    spent_month_to_date: float,
    spent_week_to_date: float = 0.0,
    month_grants: float = 0.0,  # deprecated & ignored: month_cap is a hard ceiling
    week_grants: float = 0.0,
    day_grants: float = 0.0,
) -> AllowanceSnapshot:
    """Pure carry-over math (CFO §2, §5 & §11).

    - Daily base = month_cap / days_in_month.
    - Hard monthly cap: month_room = month_cap - spent_month_to_date (NO grant ever raises it).
    - `day` grants raise `day_room` only (expire midnight BKK).
    - `week` grants raise both `day_room` and `week_room` (expire Sunday 24:00 BKK).
    - `available_today = min(month_room, day_room, week_room)`, so every grant is clipped
      to remaining `month_room`.
    """
    _ = month_grants  # explicitly never added to month_cap
    local = _to_bkk(now)
    _, _, days_in_month = month_bounds_bkk(local)
    days_elapsed = local.day  # 1..days_in_month
    daily_base = month_cap / days_in_month if days_in_month > 0 else 0.0

    w_start = week_start_bkk(local)
    sun = w_start + dt.timedelta(days=6 - w_start.weekday())
    week_end_day = min(sun.day if sun.month == local.month else days_in_month, days_in_month)
    week_cum_cap = daily_base * week_end_day + week_grants

    month_room = max(0.0, month_cap - spent_month_to_date)
    day_room = max(0.0, (daily_base * days_elapsed + day_grants + week_grants) - spent_month_to_date)
    week_room = max(0.0, week_cum_cap - spent_month_to_date)
    available = min(month_room, day_room, week_room)

    return AllowanceSnapshot(
        month_cap=round(month_cap, 6),
        daily_base=round(daily_base, 6),
        days_elapsed_in_month=days_elapsed,
        days_in_month=days_in_month,
        spent_month=round(spent_month_to_date, 6),
        spent_week=round(spent_week_to_date, 6),
        month_grants=0.0,
        week_grants=round(week_grants, 6),
        month_room=round(month_room, 6),
        week_room=round(week_room, 6),
        day_room=round(day_room, 6),
        available_today=round(available, 6),
        day_grants=round(day_grants, 6),
    )


def _iso_utc(ts: dt.datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def _parse_iso(val: Any) -> dt.datetime:
    if isinstance(val, dt.datetime):
        return val if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)
    return dt.datetime.fromisoformat(str(val).replace("Z", "+00:00"))


def _is_missing_table(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "no such table" in msg or "does not exist" in msg or "undefinedtable" in type(exc).__name__.lower()


class _BaseSpendLedger:
    """Shared portable spend & waste ledger operations for SQLite and Postgres."""

    def _read_conn(self):
        raise NotImplementedError

    def _write_conn(self):
        raise NotImplementedError

    def _lock_for_reserve(self, conn, provider: str, scope_key: str) -> None:
        return None

    @staticmethod
    def _effective_amount(row: Any) -> float:
        if row["status"] == "released":
            return 0.0
        if row["status"] == "settled" and row["settled_amount"] is not None:
            return float(row["settled_amount"])
        return float(row["reserved_amount"])

    def _spent_totals_on(self, conn, unit: str, now: dt.datetime) -> tuple[float, float]:
        m_start, m_end, _ = month_bounds_bkk(now)
        w_start = week_start_bkk(now)
        try:
            rows = conn.execute(
                "SELECT reserved_amount, settled_amount, status, created_at FROM spend_entries WHERE unit=?",
                (unit,),
            ).fetchall()
        except Exception as exc:
            if _is_missing_table(exc):
                return 0.0, 0.0
            raise
        month_total = 0.0
        week_total = 0.0
        for row in rows:
            ts = _to_bkk(_parse_iso(row["created_at"]))
            if not (m_start <= ts < m_end):
                continue
            amt = self._effective_amount(row)
            month_total += amt
            if ts >= w_start:
                week_total += amt
        return month_total, week_total

    def spent_totals(self, unit: str, now: dt.datetime) -> tuple[float, float]:
        """Return (spent_month_to_date, spent_week_to_date) in BKK calendar windows."""
        with self._read_conn() as conn:
            return self._spent_totals_on(conn, unit, now)

    def _active_grants_on(
        self, conn, unit: str, now: dt.datetime, *, lane: str | None = None
    ) -> tuple[float, float]:
        """Return (day_grants, week_grants) active and unexpired at `now`.

        Strictly filters by `scope IN ('day', 'week')` and `expires_at > now`.
        Legacy/unknown `scope='month'` rows are ignored so the hard monthly cap holds.
        """
        m_start, m_end, _ = month_bounds_bkk(now)
        now_bkk = _to_bkk(now)
        try:
            rows = conn.execute(
                "SELECT lane, amount, granted_at, expires_at, scope FROM spend_grants WHERE unit=?",
                (unit,),
            ).fetchall()
        except Exception as exc:
            if _is_missing_table(exc):
                return 0.0, 0.0
            raise
        day_g = 0.0
        week_g = 0.0
        for row in rows:
            scope = str(row["scope"] or "").strip().lower()
            if scope not in GRANT_SCOPES:
                continue
            if lane and row["lane"] not in (lane, "shared"):
                continue
            exp = _to_bkk(_parse_iso(row["expires_at"]))
            g_at = _to_bkk(_parse_iso(row["granted_at"]))
            if exp <= now_bkk or not (m_start <= g_at < m_end):
                continue
            amt = float(row["amount"])
            if scope == "day":
                day_g += amt
            elif scope == "week":
                week_g += amt
        return day_g, week_g

    def active_grants(self, unit: str, now: dt.datetime, *, lane: str | None = None) -> tuple[float, float]:
        """Return (day_grants, week_grants) active and unexpired at `now`."""
        with self._read_conn() as conn:
            return self._active_grants_on(conn, unit, now, lane=lane)

    def allowance(
        self,
        unit: str,
        month_cap: float,
        now: dt.datetime | None = None,
        *,
        lane: str | None = None,
    ) -> AllowanceSnapshot:
        ts = now or dt.datetime.now(dt.timezone.utc)
        with self._read_conn() as conn:
            m_spent, w_spent = self._spent_totals_on(conn, unit, ts)
            d_grants, w_grants = self._active_grants_on(conn, unit, ts, lane=lane)
        return compute_allowance(
            month_cap=month_cap,
            now=ts,
            spent_month_to_date=m_spent,
            spent_week_to_date=w_spent,
            day_grants=d_grants,
            week_grants=w_grants,
        )

    def _prior_rejects_on(self, conn, redo_of: str) -> int:
        """Walk the full `redo_of` ancestor + descendant chain with a cycle guard."""
        # Step 1: walk upward to find the chain root(s)
        visited: set[str] = set()
        frontier = [redo_of]
        roots: set[str] = set()
        while frontier:
            cur_id = frontier.pop()
            if cur_id in visited:
                continue
            visited.add(cur_id)
            row = conn.execute(
                "SELECT redo_of FROM spend_entries WHERE spend_id=?", (cur_id,)
            ).fetchone()
            if row is None or not row["redo_of"]:
                roots.add(cur_id)
            else:
                parent = str(row["redo_of"])
                if parent in visited:
                    roots.add(cur_id)
                else:
                    frontier.append(parent)

        # Step 2: walk downward from every root to count all rejected items in the chain
        seen_chain: set[str] = set()
        stack = list(roots)
        rejects = 0
        while stack:
            cur_id = stack.pop()
            if cur_id in seen_chain:
                continue
            seen_chain.add(cur_id)
            row = conn.execute(
                "SELECT result FROM spend_entries WHERE spend_id=?", (cur_id,)
            ).fetchone()
            if row is not None and row["result"] == "rejected":
                rejects += 1
            children = conn.execute(
                "SELECT spend_id FROM spend_entries WHERE redo_of=?", (cur_id,)
            ).fetchall()
            for child in children:
                cid = str(child["spend_id"])
                if cid not in seen_chain:
                    stack.append(cid)
        return rejects

    def _prior_rejects(self, redo_of: str) -> int:
        with self._read_conn() as conn:
            return self._prior_rejects_on(conn, redo_of)

    def reserve(
        self,
        *,
        lane: str,
        provider: str,
        unit: str,
        reserved_amount: float,
        reserved_by: str,
        card_id: str | None = None,
        episode_id: str | None = None,
        redo_of: str | None = None,
        now: dt.datetime | None = None,
        month_cap: float | None = None,
        enforce_budget: bool = False,
        refuse_third_redo: bool = False,
    ) -> str:
        from lib import cawo_policy
        cawo_policy.check_spend(lane, action="reserve spend")
        cawo_policy.check_spend(reserved_by, action="reserve spend")
        cawo_policy.check_ledger_write(reserved_by, "spend_entries")
        if lane not in LANES:
            raise SpendRuleError(f"invalid lane {lane!r}")
        if unit not in UNITS:
            raise SpendRuleError(f"invalid unit {unit!r}")
        if reserved_amount < 0:
            raise SpendRuleError("reserved_amount must be >= 0")
        ts = now or dt.datetime.now(dt.timezone.utc)
        m_start, _, _ = month_bounds_bkk(ts)
        scope_key = f"{unit}:{m_start.strftime('%Y-%m')}"
        spend_id = f"sp-{uuid.uuid4().hex[:12]}"

        with self._write_conn() as conn:
            self._lock_for_reserve(conn, provider, scope_key)

            # §13.1: third-attempt refusal applies ONLY to paid calls (> 0) and when opted in.
            if refuse_third_redo and redo_of and reserved_amount > 0:
                rejects = self._prior_rejects_on(conn, redo_of)
                if rejects >= 2:
                    raise SpendRuleError(
                        f"third attempt refused: {redo_of} already has {rejects} rejected items"
                    )

            if enforce_budget and month_cap is not None and reserved_amount > 0:
                m_spent, w_spent = self._spent_totals_on(conn, unit, ts)
                d_grants, w_grants = self._active_grants_on(conn, unit, ts, lane=lane)
                snap = compute_allowance(
                    month_cap=month_cap,
                    now=ts,
                    spent_month_to_date=m_spent,
                    spent_week_to_date=w_spent,
                    day_grants=d_grants,
                    week_grants=w_grants,
                )
                if reserved_amount > snap.available_today + 1e-12:
                    raise SpendRuleError(
                        f"budget exceeded: need {reserved_amount:g} {unit}, available {snap.available_today:g}"
                    )

            conn.execute(
                """
                INSERT INTO spend_entries (
                    spend_id, lane, provider, unit, reserved_amount, status,
                    reserved_by, card_id, episode_id, created_at, redo_of
                ) VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?, ?)
                """,
                (
                    spend_id, lane, provider, unit, float(reserved_amount),
                    reserved_by, card_id, episode_id, _iso_utc(ts), redo_of,
                ),
            )
        return spend_id

    def settle(self, spend_id: str, settled_amount: float, *, now: dt.datetime | None = None) -> None:
        if settled_amount < 0:
            raise SpendRuleError("settled_amount must be >= 0")
        ts = now or dt.datetime.now(dt.timezone.utc)
        with self._write_conn() as conn:
            cur = conn.execute(
                "UPDATE spend_entries SET status='settled', settled_amount=?, settled_at=? "
                "WHERE spend_id=? AND status='reserved'",
                (float(settled_amount), _iso_utc(ts), spend_id),
            )
            if cur.rowcount != 1:
                row = conn.execute(
                    "SELECT status FROM spend_entries WHERE spend_id=?", (spend_id,)
                ).fetchone()
                if row is None:
                    raise SpendRuleError(f"unknown spend_id {spend_id!r}")
                raise SpendRuleError(
                    f"cannot settle spend_id {spend_id!r} in status {row['status']!r} (must be 'reserved')"
                )

    def settle_orphan(
        self,
        spend_id: str,
        settled_amount: float,
        *,
        reason: str,
        set_by: str = "cli:settle-orphan",
        result: str | None = None,
        cause: str | None = None,
        now: dt.datetime | None = None,
    ) -> dict[str, Any]:
        """Settle a stuck 'reserved' row from a killed run with an audit reason (never deletes)."""
        from lib import cawo_policy
        cawo_policy.check_ledger_write(set_by, "spend_entries")
        if settled_amount < 0:
            raise SpendRuleError("settled_amount must be >= 0")
        clean_reason = " ".join(str(reason or "").split()).strip()
        if not clean_reason:
            raise SpendRuleError("reason is required for settle_orphan")
        if result is not None and result not in RESULTS:
            raise SpendRuleError(f"invalid result {result!r}")
        if cause is not None and cause not in CAUSES:
            raise SpendRuleError(f"invalid cause {cause!r}")
        if result == "rejected" and not cause:
            raise SpendRuleError(f"rejected requires a valid cause from {sorted(CAUSES)}")
        eff_set_by = " ".join(str(set_by or "cli:settle-orphan").split()).strip() or "cli:settle-orphan"
        audit_actor = f"{eff_set_by} | orphan_reason={clean_reason[:200]}"
        ts = now or dt.datetime.now(dt.timezone.utc)
        ts_iso = _iso_utc(ts)
        with self._write_conn() as conn:
            row = conn.execute(
                "SELECT status, reserved_amount, reserved_by FROM spend_entries WHERE spend_id=?",
                (spend_id,),
            ).fetchone()
            if row is None:
                raise SpendRuleError(f"unknown spend_id {spend_id!r}")
            if row["status"] != "reserved":
                raise SpendRuleError(
                    f"cannot settle orphan spend_id {spend_id!r} in status {row['status']!r} (must be 'reserved')"
                )
            if result in ("used", "rejected") and eff_set_by == str(row["reserved_by"]).strip():
                raise SpendRuleError("maker cannot grade its own spend item as used or rejected")
            sets = ["status='settled'", "settled_amount=?", "settled_at=?", "set_by=?"]
            params: list[Any] = [float(settled_amount), ts_iso, audit_actor]
            if result is not None:
                sets.extend(["result=?", "graded_at=?"])
                params.extend([result, ts_iso])
            if cause is not None:
                sets.append("cause=?")
                params.append(cause)
            params.append(spend_id)
            cur = conn.execute(
                f"UPDATE spend_entries SET {', '.join(sets)} WHERE spend_id=? AND status='reserved'",
                tuple(params),
            )
            if cur.rowcount != 1:
                raise SpendRuleError(f"cannot settle orphan spend_id {spend_id!r}: concurrent update")
        return {
            "settled_orphan": spend_id,
            "prior_status": "reserved",
            "reserved_amount": float(row["reserved_amount"]),
            "actual": float(settled_amount),
            "reason": clean_reason,
            "set_by": audit_actor,
            "settled_at": ts_iso,
            "result": result,
            "cause": cause,
        }

    def release(self, spend_id: str, *, now: dt.datetime | None = None) -> None:
        ts = now or dt.datetime.now(dt.timezone.utc)
        with self._write_conn() as conn:
            cur = conn.execute(
                "UPDATE spend_entries SET status='released', settled_amount=0.0, settled_at=? "
                "WHERE spend_id=? AND status='reserved'",
                (_iso_utc(ts), spend_id),
            )
            if cur.rowcount != 1:
                row = conn.execute(
                    "SELECT status FROM spend_entries WHERE spend_id=?", (spend_id,)
                ).fetchone()
                if row is None:
                    raise SpendRuleError(f"unknown spend_id {spend_id!r}")
                raise SpendRuleError(
                    f"cannot release spend_id {spend_id!r} in status {row['status']!r} (must be 'reserved')"
                )

    def grade_result(
        self,
        spend_id: str,
        *,
        result: str,
        set_by: str,
        cause: str | None = None,
        now: dt.datetime | None = None,
    ) -> None:
        from lib import cawo_policy
        cawo_policy.check_ledger_write(set_by, "spend_entries")
        if result not in RESULTS:
            raise SpendRuleError(f"invalid result {result!r}")
        ts = now or dt.datetime.now(dt.timezone.utc)
        with self._write_conn() as conn:
            row = conn.execute(
                "SELECT reserved_by FROM spend_entries WHERE spend_id=?", (spend_id,)
            ).fetchone()
            if row is None:
                raise SpendRuleError(f"unknown spend_id {spend_id!r}")
            # §13 rule 2: maker may NOT grade its own work `used` or `rejected`.
            if result in ("used", "rejected") and set_by.strip() == str(row["reserved_by"]).strip():
                raise SpendRuleError("maker cannot grade its own spend item as used or rejected")
            if result == "rejected":
                if not cause or cause not in CAUSES:
                    raise SpendRuleError(f"rejected requires a valid cause from {sorted(CAUSES)}")
            elif cause is not None and cause not in CAUSES:
                raise SpendRuleError(f"invalid cause {cause!r}")

            conn.execute(
                "UPDATE spend_entries SET result=?, cause=?, set_by=?, graded_at=? WHERE spend_id=?",
                (result, cause, set_by, _iso_utc(ts), spend_id),
            )

    def record_grant(
        self,
        *,
        card_id: str,
        lane: str,
        unit: str,
        amount: float,
        granted_at: dt.datetime | None = None,
        expires_at: dt.datetime | None = None,
        scope: str = "day",
    ) -> str:
        from lib import cawo_policy
        cawo_policy.check_spend(lane, action="record grant")
        cawo_policy.check_ledger_write(lane, "spend_grants")
        eff_scope = str(scope or "").strip().lower()
        if eff_scope not in GRANT_SCOPES:
            raise SpendRuleError(
                f"invalid grant scope {scope!r}: only 'day' or 'week' allowed (month cap is hard)"
            )
        if lane not in LANES:
            raise SpendRuleError(f"invalid lane {lane!r}")
        if unit not in UNITS:
            raise SpendRuleError(f"invalid unit {unit!r}")
        if amount <= 0:
            raise SpendRuleError("grant amount must be > 0")
        g_at = granted_at or dt.datetime.now(dt.timezone.utc)
        max_exp = day_end_bkk(g_at) if eff_scope == "day" else week_end_bkk(g_at)
        if expires_at is None:
            eff_exp = max_exp
        else:
            eff_exp = min(_to_bkk(expires_at), max_exp)
        if eff_exp <= _to_bkk(g_at):
            raise SpendRuleError("grant expires_at must be after granted_at")
        grant_id = f"gr-{uuid.uuid4().hex[:10]}"
        with self._write_conn() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO spend_grants (grant_id, card_id, lane, unit, amount, granted_at, expires_at, scope)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (grant_id, card_id, lane, unit, float(amount), _iso_utc(g_at), _iso_utc(eff_exp), eff_scope),
                )
            except Exception as exc:
                msg = str(exc).lower()
                if "unique" in msg or "duplicate key" in msg or "integrityerror" in type(exc).__name__.lower():
                    raise SpendRuleError(f"duplicate grant card_id {card_id!r} already recorded") from exc
                raise
        return grant_id

    def get_entry(self, spend_id: str) -> dict[str, Any] | None:
        try:
            with self._read_conn() as conn:
                row = conn.execute("SELECT * FROM spend_entries WHERE spend_id=?", (spend_id,)).fetchone()
                return dict(row) if row else None
        except Exception as exc:
            if _is_missing_table(exc):
                return None
            raise


class SpendLedger(_BaseSpendLedger):
    """SQLite-backed spend & waste ledger (in-memory `:memory:` or file path)."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SQLITE_DDL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SpendLedger":
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def _read_conn(self):
        from contextlib import nullcontext
        return nullcontext(self._conn)

    def _write_conn(self):
        from contextlib import contextmanager

        @contextmanager
        def _tx():
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        return _tx()


class PostgresSpendLedger(_BaseSpendLedger):
    """Postgres hub spend & waste ledger using lib.db.get_conn() + advisory xact lock."""

    def __init__(self) -> None:
        self._schema_ready = False

    def close(self) -> None:
        return None

    def __enter__(self) -> "PostgresSpendLedger":
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def _read_conn(self):
        from lib import db
        return db.get_conn(readonly=True)

    def _write_conn(self):
        from contextlib import contextmanager
        from lib import db

        @contextmanager
        def _tx():
            with db.get_conn() as conn:
                if not self._schema_ready:
                    conn.executescript(PG_DDL)
                    self._schema_ready = True
                yield conn

        return _tx()

    def _lock_for_reserve(self, conn, provider: str, scope_key: str) -> None:
        # Lock on the shared unit+month pool across ALL providers so parallel
        # jobs on different providers (e.g. fal + openrouter) cannot double-spend.
        _ = provider
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(?))",
            (f"spend_ledger:{scope_key}",),
        )


def open_spend_ledger(db_path: str | Path | None = None) -> _BaseSpendLedger:
    """Return PostgresSpendLedger when ORG_DB_URL is set and no explicit db_path is passed."""
    if db_path is None and os.environ.get("ORG_DB_URL", "").strip():
        return PostgresSpendLedger()
    return SpendLedger(db_path or ":memory:")
