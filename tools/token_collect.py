#!/usr/bin/env python3
"""Zero-model token usage collector v1 (Order O-20261226-0753-f840).

Authoritative spec: state/cfo/token-usage-design-2026-12-26.md §9.
  - Parses Claude Code, AGY (CLI + Desktop App transcript.jsonl), and Codex JSONLs
    via lib/token_parsers.py (counts + opaque IDs ONLY; zero message text ever stored).
  - Resolves attribution via bindings.jsonl -> state/locks/*.uuid & agy-sessions -> hub,
    falling back to lane="unassigned" (never guesses).
  - Offline 20 MB spool (state/token_collect/spool.jsonl): never drops rows silently;
    raises spool_full alert without advancing byte offsets.
  - Tracks token_collector_health (last_success_at, last_error_at, last_error, spool_bytes)
    separately from hosts.probed_at so stale collectors alert within 15 min.
  - 45-day raw retention: deletes raw token_usage rows for a date_bkk ONLY AFTER
    rebuilding token_daily_rollups and verifying exact sum match.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.token_bindings import DEFAULT_STATE_DIR, load_bindings  # noqa: E402
from lib.token_parsers import parse_agy_transcript_jsonl, parse_claude_jsonl, parse_codex_jsonl  # noqa: E402

BKK = dt.timezone(dt.timedelta(hours=7))
MAX_SPOOL_BYTES = 20 * 1024 * 1024
DEFAULT_TICK_INTERVAL_S = 300
STALE_ALERT_S = 900  # 15 min

PG_DDL = """
CREATE TABLE IF NOT EXISTS token_usage (
    app                 TEXT NOT NULL,
    call_id             TEXT NOT NULL,
    ts                  TIMESTAMPTZ,
    date_bkk            DATE NOT NULL,
    host                TEXT NOT NULL,
    surface             TEXT NOT NULL,
    plan_or_api         TEXT NOT NULL DEFAULT 'plan',
    model               TEXT NOT NULL,
    role                TEXT NOT NULL DEFAULT 'unassigned',
    lane                TEXT NOT NULL DEFAULT 'unassigned',
    session_id          TEXT NOT NULL DEFAULT '',
    parent_session      TEXT NOT NULL DEFAULT '',
    task_id             TEXT NOT NULL DEFAULT '',
    project             TEXT NOT NULL DEFAULT '',
    input_tokens        BIGINT NOT NULL DEFAULT 0,
    cache_write_tokens  BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens   BIGINT NOT NULL DEFAULT 0,
    output_tokens       BIGINT NOT NULL DEFAULT 0,
    thinking_tokens     BIGINT NOT NULL DEFAULT 0,
    source_version      TEXT NOT NULL,
    PRIMARY KEY (app, call_id)
);

CREATE TABLE IF NOT EXISTS token_daily_rollups (
    date_bkk            DATE NOT NULL,
    host                TEXT NOT NULL,
    app                 TEXT NOT NULL,
    surface             TEXT NOT NULL,
    plan_or_api         TEXT NOT NULL,
    model               TEXT NOT NULL,
    lane                TEXT NOT NULL,
    role                TEXT NOT NULL,
    project             TEXT NOT NULL,
    session_id          TEXT NOT NULL,
    calls               BIGINT NOT NULL DEFAULT 0,
    input_tokens        BIGINT NOT NULL DEFAULT 0,
    cache_write_tokens  BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens   BIGINT NOT NULL DEFAULT 0,
    output_tokens       BIGINT NOT NULL DEFAULT 0,
    thinking_tokens     BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id)
);

CREATE TABLE IF NOT EXISTS token_collector_health (
    host                TEXT PRIMARY KEY,
    last_success_at     TIMESTAMPTZ,
    last_error_at       TIMESTAMPTZ,
    last_error          TEXT,
    spool_bytes         BIGINT NOT NULL DEFAULT 0,
    rows_written_total  BIGINT NOT NULL DEFAULT 0
);
"""

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS token_usage (
    app                 TEXT NOT NULL,
    call_id             TEXT NOT NULL,
    ts                  TEXT,
    date_bkk            TEXT NOT NULL,
    host                TEXT NOT NULL,
    surface             TEXT NOT NULL,
    plan_or_api         TEXT NOT NULL DEFAULT 'plan',
    model               TEXT NOT NULL,
    role                TEXT NOT NULL DEFAULT 'unassigned',
    lane                TEXT NOT NULL DEFAULT 'unassigned',
    session_id          TEXT NOT NULL DEFAULT '',
    parent_session      TEXT NOT NULL DEFAULT '',
    task_id             TEXT NOT NULL DEFAULT '',
    project             TEXT NOT NULL DEFAULT '',
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    thinking_tokens     INTEGER NOT NULL DEFAULT 0,
    source_version      TEXT NOT NULL,
    PRIMARY KEY (app, call_id)
);

CREATE TABLE IF NOT EXISTS token_daily_rollups (
    date_bkk            TEXT NOT NULL,
    host                TEXT NOT NULL,
    app                 TEXT NOT NULL,
    surface             TEXT NOT NULL,
    plan_or_api         TEXT NOT NULL,
    model               TEXT NOT NULL,
    lane                TEXT NOT NULL,
    role                TEXT NOT NULL,
    project             TEXT NOT NULL,
    session_id          TEXT NOT NULL,
    calls               INTEGER NOT NULL DEFAULT 0,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    thinking_tokens     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id)
);

CREATE TABLE IF NOT EXISTS token_collector_health (
    host                TEXT PRIMARY KEY,
    last_success_at     TEXT,
    last_error_at       TEXT,
    last_error          TEXT,
    spool_bytes         INTEGER NOT NULL DEFAULT 0,
    rows_written_total  INTEGER NOT NULL DEFAULT 0
);
"""

_ROW_COLS = (
    "app", "call_id", "ts", "date_bkk", "host", "surface", "plan_or_api",
    "model", "role", "lane", "session_id", "parent_session", "task_id", "project",
    "input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens",
    "thinking_tokens", "source_version",
)
_SUM_COLS = ("input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens")


def _to_date_bkk(ts_str: str, fallback: dt.datetime | None = None) -> str:
    if ts_str:
        try:
            parsed = dt.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(BKK).date().isoformat()
        except ValueError:
            pass
    base = fallback or dt.datetime.now(dt.timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=dt.timezone.utc)
    return base.astimezone(BKK).date().isoformat()


def _now_iso(now: dt.datetime | None = None) -> str:
    ts = now or dt.datetime.now(dt.timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def _parse_iso(val: str | None) -> dt.datetime | None:
    if not val:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


class TokenStore:
    """Offline SQLite store matching PG_DDL for unit tests and local runs."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SQLITE_DDL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "TokenStore":
        return self

    def __exit__(self, *_a) -> None:
        self.close()

    def insert_rows(self, rows: list[dict[str, Any]]) -> int:
        """Insert rows with ON CONFLICT DO NOTHING on (app, call_id); return newly inserted count."""
        if not rows:
            return 0
        placeholders = ", ".join("?" for _ in _ROW_COLS)
        sql = (
            f"INSERT INTO token_usage ({', '.join(_ROW_COLS)}) VALUES ({placeholders}) "
            "ON CONFLICT (app, call_id) DO NOTHING"
        )
        before = self.conn.total_changes
        self.conn.executemany(
            sql,
            [
                tuple(
                    r.get(c, "") if c in _ROW_COLS[:14] or c == "source_version" else int(r.get(c) or 0)
                    for c in _ROW_COLS
                )
                for r in rows
            ],
        )
        self.conn.commit()
        return self.conn.total_changes - before

    def record_health(
        self,
        host: str,
        *,
        success: bool,
        now: dt.datetime | None = None,
        error: str | None = None,
        spool_bytes: int = 0,
        rows_added: int = 0,
    ) -> None:
        stamp = _now_iso(now)
        cur = self.conn.execute(
            "SELECT last_success_at, last_error_at, last_error, rows_written_total FROM token_collector_health WHERE host=?",
            (host,),
        ).fetchone()
        prev_ok = cur["last_success_at"] if cur else None
        prev_err_at = cur["last_error_at"] if cur else None
        prev_err = cur["last_error"] if cur else None
        prev_total = int(cur["rows_written_total"]) if cur else 0
        if success:
            last_ok, last_err_at, last_err, total = stamp, prev_err_at, prev_err, prev_total + rows_added
        else:
            last_ok, last_err_at, last_err, total = prev_ok, stamp, (error or "unknown")[:300], prev_total
        self.conn.execute(
            """
            INSERT INTO token_collector_health (host, last_success_at, last_error_at, last_error, spool_bytes, rows_written_total)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(host) DO UPDATE SET
                last_success_at=excluded.last_success_at,
                last_error_at=excluded.last_error_at,
                last_error=excluded.last_error,
                spool_bytes=excluded.spool_bytes,
                rows_written_total=excluded.rows_written_total
            """,
            (host, last_ok, last_err_at, last_err, int(spool_bytes), total),
        )
        self.conn.commit()

    def get_health(self, host: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM token_collector_health WHERE host=?", (host,)).fetchone()
        return dict(row) if row else None

    def rebuild_rollup_for_day(self, date_bkk: str) -> None:
        self.conn.execute("DELETE FROM token_daily_rollups WHERE date_bkk=?", (date_bkk,))
        self.conn.execute(
            """
            INSERT INTO token_daily_rollups (
                date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id,
                calls, input_tokens, cache_write_tokens, cache_read_tokens, output_tokens, thinking_tokens
            )
            SELECT
                date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id,
                COUNT(*),
                SUM(input_tokens), SUM(cache_write_tokens), SUM(cache_read_tokens),
                SUM(output_tokens), SUM(thinking_tokens)
            FROM token_usage
            WHERE date_bkk=?
            GROUP BY date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id
            """,
            (date_bkk,),
        )
        self.conn.commit()

    def day_raw_sums(self, date_bkk: str) -> tuple[int, int, int, int, int]:
        row = self.conn.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_write_tokens),0),
                   COALESCE(SUM(cache_read_tokens),0), COALESCE(SUM(output_tokens),0)
            FROM token_usage WHERE date_bkk=?
            """,
            (date_bkk,),
        ).fetchone()
        return tuple(int(x) for x in row)

    def day_rollup_sums(self, date_bkk: str) -> tuple[int, int, int, int, int]:
        row = self.conn.execute(
            """
            SELECT COALESCE(SUM(calls),0), COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_write_tokens),0),
                   COALESCE(SUM(cache_read_tokens),0), COALESCE(SUM(output_tokens),0)
            FROM token_daily_rollups WHERE date_bkk=?
            """,
            (date_bkk,),
        ).fetchone()
        return tuple(int(x) for x in row)

    def list_old_raw_days(self, cutoff: str) -> list[str]:
        return [
            str(r[0])
            for r in self.conn.execute(
                "SELECT DISTINCT date_bkk FROM token_usage WHERE date_bkk < ? ORDER BY date_bkk",
                (cutoff,),
            ).fetchall()
        ]

    def delete_raw_day(self, date_bkk: str) -> None:
        self.conn.execute("DELETE FROM token_usage WHERE date_bkk=?", (date_bkk,))
        self.conn.commit()

    def load_hub_sessions(self) -> dict[str, dict[str, str]]:
        return {}


class PostgresTokenStore:
    """Postgres hub store wrapping lib.db.get_conn() with standard portable SQL."""

    def __init__(self) -> None:
        self._schema_ready = False

    def close(self) -> None:
        return None

    def __enter__(self) -> "PostgresTokenStore":
        return self

    def __exit__(self, *_a) -> None:
        self.close()

    def _get_conn(self, *, readonly: bool = False):
        from lib import db
        return db.get_conn(readonly=readonly)

    def _ensure_schema(self, conn) -> None:
        if not self._schema_ready:
            conn.executescript(PG_DDL)
            self._schema_ready = True

    @staticmethod
    def _row_tuple(r: dict[str, Any]) -> tuple[Any, ...]:
        out: list[Any] = []
        for c in _ROW_COLS:
            if c == "ts":
                val = str(r.get(c) or "").strip()
                out.append(val or None)
            elif c in _ROW_COLS[:14] or c == "source_version":
                out.append(str(r.get(c) or ""))
            else:
                out.append(int(r.get(c) or 0))
        return tuple(out)

    def insert_rows(self, rows: list[dict[str, Any]]) -> int:
        """Insert rows with chunked multi-row INSERT ... ON CONFLICT DO NOTHING.

        Using a single multi-row statement per chunk (200 rows) ensures cur.rowcount
        is the exact count of newly inserted rows in psycopg3 (unlike executemany).
        """
        if not rows:
            return 0
        cols_sql = ", ".join(_ROW_COLS)
        row_ph = f"({', '.join('?' for _ in _ROW_COLS)})"
        chunk_size = 200
        inserted = 0
        with self._get_conn() as conn:
            self._ensure_schema(conn)
            for i in range(0, len(rows), chunk_size):
                chunk = rows[i : i + chunk_size]
                values_sql = ", ".join(row_ph for _ in chunk)
                sql = (
                    f"INSERT INTO token_usage ({cols_sql}) VALUES {values_sql} "
                    "ON CONFLICT (app, call_id) DO NOTHING"
                )
                flat_params: list[Any] = []
                for r in chunk:
                    flat_params.extend(self._row_tuple(r))
                cur = conn.execute(sql, tuple(flat_params))
                rc = getattr(cur, "rowcount", None)
                if isinstance(rc, int) and rc >= 0:
                    inserted += rc
        return inserted

    def record_health(
        self,
        host: str,
        *,
        success: bool,
        now: dt.datetime | None = None,
        error: str | None = None,
        spool_bytes: int = 0,
        rows_added: int = 0,
    ) -> None:
        stamp = _now_iso(now)
        with self._get_conn() as conn:
            self._ensure_schema(conn)
            cur = conn.execute(
                "SELECT last_success_at, last_error_at, last_error, rows_written_total "
                "FROM token_collector_health WHERE host=?",
                (host,),
            ).fetchone()
            prev_ok = cur["last_success_at"] if cur else None
            prev_err_at = cur["last_error_at"] if cur else None
            prev_err = cur["last_error"] if cur else None
            prev_total = int(cur["rows_written_total"]) if cur else 0
            if success:
                last_ok, last_err_at, last_err, total = stamp, prev_err_at, prev_err, prev_total + rows_added
            else:
                last_ok, last_err_at, last_err, total = prev_ok, stamp, (error or "unknown")[:300], prev_total
            conn.execute(
                """
                INSERT INTO token_collector_health (
                    host, last_success_at, last_error_at, last_error, spool_bytes, rows_written_total
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(host) DO UPDATE SET
                    last_success_at=excluded.last_success_at,
                    last_error_at=excluded.last_error_at,
                    last_error=excluded.last_error,
                    spool_bytes=excluded.spool_bytes,
                    rows_written_total=excluded.rows_written_total
                """,
                (host, last_ok, last_err_at, last_err, int(spool_bytes), total),
            )

    @staticmethod
    def _is_missing_table(exc: Exception) -> bool:
        msg = str(exc).lower()
        return "no such table" in msg or "does not exist" in msg or "undefinedtable" in type(exc).__name__.lower()

    def get_health(self, host: str) -> dict[str, Any] | None:
        try:
            with self._get_conn(readonly=True) as conn:
                row = conn.execute("SELECT * FROM token_collector_health WHERE host=?", (host,)).fetchone()
                return dict(row) if row else None
        except Exception as exc:
            if self._is_missing_table(exc):
                return None
            raise

    def rebuild_rollup_for_day(self, date_bkk: str) -> None:
        with self._get_conn() as conn:
            self._ensure_schema(conn)
            conn.execute("DELETE FROM token_daily_rollups WHERE date_bkk=?", (date_bkk,))
            conn.execute(
                """
                INSERT INTO token_daily_rollups (
                    date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id,
                    calls, input_tokens, cache_write_tokens, cache_read_tokens, output_tokens, thinking_tokens
                )
                SELECT
                    date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id,
                    COUNT(*),
                    SUM(input_tokens), SUM(cache_write_tokens), SUM(cache_read_tokens),
                    SUM(output_tokens), SUM(thinking_tokens)
                FROM token_usage
                WHERE date_bkk=?
                GROUP BY date_bkk, host, app, surface, plan_or_api, model, lane, role, project, session_id
                """,
                (date_bkk,),
            )

    def day_raw_sums(self, date_bkk: str) -> tuple[int, int, int, int, int]:
        try:
            with self._get_conn(readonly=True) as conn:
                row = conn.execute(
                    """
                    SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_write_tokens),0),
                           COALESCE(SUM(cache_read_tokens),0), COALESCE(SUM(output_tokens),0)
                    FROM token_usage WHERE date_bkk=?
                    """,
                    (date_bkk,),
                ).fetchone()
                return tuple(int(x) for x in row)
        except Exception as exc:
            if self._is_missing_table(exc):
                return (0, 0, 0, 0, 0)
            raise

    def day_rollup_sums(self, date_bkk: str) -> tuple[int, int, int, int, int]:
        try:
            with self._get_conn(readonly=True) as conn:
                row = conn.execute(
                    """
                    SELECT COALESCE(SUM(calls),0), COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_write_tokens),0),
                           COALESCE(SUM(cache_read_tokens),0), COALESCE(SUM(output_tokens),0)
                    FROM token_daily_rollups WHERE date_bkk=?
                    """,
                    (date_bkk,),
                ).fetchone()
                return tuple(int(x) for x in row)
        except Exception as exc:
            if self._is_missing_table(exc):
                return (0, 0, 0, 0, 0)
            raise

    def list_old_raw_days(self, cutoff: str) -> list[str]:
        try:
            with self._get_conn(readonly=True) as conn:
                return [
                    str(r[0])
                    for r in conn.execute(
                        "SELECT DISTINCT date_bkk FROM token_usage WHERE date_bkk < ? ORDER BY date_bkk",
                        (cutoff,),
                    ).fetchall()
                ]
        except Exception as exc:
            if self._is_missing_table(exc):
                return []
            raise

    def delete_raw_day(self, date_bkk: str) -> None:
        with self._get_conn() as conn:
            self._ensure_schema(conn)
            conn.execute("DELETE FROM token_usage WHERE date_bkk=?", (date_bkk,))

    def load_hub_sessions(self) -> dict[str, dict[str, str]]:
        """Best-effort SELECT on tasks, c_level_sessions, and ph_state for fallback attribution."""
        out: dict[str, dict[str, str]] = {}
        tasks_by_id: dict[str, dict[str, str]] = {}
        try:
            with self._get_conn(readonly=True) as conn:
                try:
                    t_rows = conn.execute(
                        "SELECT id, project, role, session_id FROM tasks"
                    ).fetchall()
                    for r in t_rows:
                        tid = str(r["id"] or "").strip()
                        proj = str(r["project"] or "").strip()
                        role = str(r["role"] or "").strip()
                        sid = str(r["session_id"] or "").strip()
                        if tid:
                            tasks_by_id[tid] = {"project": proj, "role": role, "session_id": sid}
                        if sid and role:
                            out.setdefault(
                                sid,
                                {
                                    "role": role,
                                    "lane": role,
                                    "session_id": sid,
                                    "task_id": tid,
                                    "project": proj,
                                },
                            )
                except Exception:
                    pass
                try:
                    s_rows = conn.execute(
                        "SELECT role, session_id, resume_uuid, active_task_id FROM c_level_sessions"
                    ).fetchall()
                    for r in s_rows:
                        role = str(r["role"] or "").strip()
                        sid = str(r["session_id"] or "").strip()
                        ruuid = str(r["resume_uuid"] or "").strip()
                        atid = str(r["active_task_id"] or "").strip()
                        if not role:
                            continue
                        tinfo = tasks_by_id.get(atid, {})
                        meta = {
                            "role": role,
                            "lane": role,
                            "session_id": sid,
                            "task_id": atid,
                            "project": tinfo.get("project", ""),
                        }
                        if ruuid:
                            out[ruuid] = meta
                        if sid:
                            out[sid] = meta
                except Exception:
                    pass
                try:
                    p_rows = conn.execute(
                        "SELECT session_id, project, owner, lane FROM ph_state"
                    ).fetchall()
                    for r in p_rows:
                        sid = str(r["session_id"] or "").strip()
                        proj = str(r["project"] or "").strip()
                        owner = str(r["owner"] or "").strip()
                        lane = str(r["lane"] or "").strip() or owner.split("-", 1)[0] or "unassigned"
                        if not sid:
                            continue
                        meta = {
                            "role": "project_head",
                            "lane": lane,
                            "session_id": sid,
                            "task_id": "",
                            "project": proj,
                        }
                        out.setdefault(sid, meta)
                        out.setdefault(f"project_head-{sid}", meta)
                except Exception:
                    pass
        except Exception:
            return out
        return out


def check_stale_collectors(
    store: TokenStore,
    hosts_probed_at: dict[str, str],
    *,
    now: dt.datetime | None = None,
    max_age_s: int = STALE_ALERT_S,
) -> list[dict[str, Any]]:
    """Return hosts whose probe is fresh but collector last_success_at is stale or missing."""
    cur_dt = now or dt.datetime.now(dt.timezone.utc)
    if cur_dt.tzinfo is None:
        cur_dt = cur_dt.replace(tzinfo=dt.timezone.utc)
    alerts: list[dict[str, Any]] = []
    for host, probed_iso in hosts_probed_at.items():
        probed_dt = _parse_iso(probed_iso)
        if probed_dt is None or (cur_dt - probed_dt).total_seconds() > max_age_s:
            continue  # host probe itself is not alive
        health = store.get_health(host)
        last_ok = _parse_iso(health.get("last_success_at") if health else None)
        if last_ok is None or (cur_dt - last_ok).total_seconds() > max_age_s:
            age_s = None if last_ok is None else round((cur_dt - last_ok).total_seconds(), 1)
            alerts.append({
                "host": host,
                "reason": "stale_collector" if last_ok is not None else "missing_collector_heartbeat",
                "age_s": age_s,
                "last_error": (health or {}).get("last_error"),
                "spool_bytes": (health or {}).get("spool_bytes", 0),
            })
    return alerts


def prune_old_raw_rows(
    store: TokenStore | PostgresTokenStore,
    *,
    keep_days: int = 45,
    now: dt.datetime | None = None,
    rebuild_rollups: bool = True,
) -> dict[str, Any]:
    """Delete raw token_usage rows older than `keep_days` ONLY if daily rollup sums strictly match."""
    cur_dt = (now or dt.datetime.now(dt.timezone.utc)).astimezone(BKK).date()
    cutoff = (cur_dt - dt.timedelta(days=keep_days)).isoformat()
    days = store.list_old_raw_days(cutoff)
    pruned: list[str] = []
    refused: list[dict[str, Any]] = []
    for day in days:
        if rebuild_rollups:
            store.rebuild_rollup_for_day(day)
        raw_s = store.day_raw_sums(day)
        rol_s = store.day_rollup_sums(day)
        if raw_s == rol_s:
            store.delete_raw_day(day)
            pruned.append(day)
        else:
            refused.append({"date_bkk": day, "raw": raw_s, "rollup": rol_s})
    return {"cutoff": cutoff, "pruned_days": pruned, "refused_days": refused}


def _load_uuid_locks(locks_dir: Path | None) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    if not locks_dir or not locks_dir.is_dir():
        return out
    for p in locks_dir.glob("*.uuid"):
        role, _, sid = p.stem.rpartition("-")
        if not role or not sid:
            continue
        try:
            u = p.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if u:
            lane = role
            if role == "project_head":
                sp = locks_dir / f"{role}-{sid}.spawned_by"
                if sp.is_file():
                    try:
                        parts = sp.read_text(encoding="utf-8").strip().split(":")
                        if len(parts) >= 2 and parts[1]:
                            lane = parts[1]
                    except OSError:
                        pass
            out[u] = {"role": role, "lane": lane, "session_id": sid}
    return out


def _load_agy_sessions(agy_sessions_dir: Path | None) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    if not agy_sessions_dir or not agy_sessions_dir.is_dir():
        return out
    for p in agy_sessions_dir.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        conv = str(d.get("conversation_id") or d.get("uuid") or p.stem).strip()
        role = str(d.get("role") or "").strip()
        lane = str(d.get("lane") or role or "").strip()
        sid = str(d.get("session_id") or "").strip()
        if conv and lane:
            out[conv] = {"role": role or lane, "lane": lane, "session_id": sid}
    return out


def _resolve_meta(
    app: str,
    transcript_id: str,
    bindings: dict[tuple[str, str], dict[str, Any]],
    uuid_locks: dict[str, dict[str, str]],
    agy_sessions: dict[str, dict[str, str]],
    hub_sessions: dict[str, dict[str, str]] | None = None,
) -> dict[str, str]:
    b = bindings.get((app, transcript_id))
    if b:
        return {
            "role": str(b.get("role") or "unassigned"),
            "lane": str(b.get("lane") or "unassigned"),
            "session_id": str(b.get("session_id") or ""),
            "parent_session": str(b.get("parent_session") or ""),
            "task_id": str(b.get("task_id") or ""),
            "project": str(b.get("project") or ""),
        }
    u = uuid_locks.get(transcript_id)
    if u:
        return {
            "role": u["role"],
            "lane": u["lane"],
            "session_id": u["session_id"],
            "parent_session": "",
            "task_id": "",
            "project": "",
        }
    if app == "agy":
        a = agy_sessions.get(transcript_id)
        if a:
            return {
                "role": a["role"],
                "lane": a["lane"],
                "session_id": a["session_id"],
                "parent_session": "",
                "task_id": "",
                "project": "",
            }
    if hub_sessions:
        h = hub_sessions.get(transcript_id)
        if h:
            return {
                "role": str(h.get("role") or "unassigned"),
                "lane": str(h.get("lane") or "unassigned"),
                "session_id": str(h.get("session_id") or ""),
                "parent_session": "",
                "task_id": str(h.get("task_id") or ""),
                "project": str(h.get("project") or ""),
            }
    return {
        "role": "unassigned",
        "lane": "unassigned",
        "session_id": "",
        "parent_session": "",
        "task_id": "",
        "project": "",
    }


def _sanitize_row(raw: dict[str, Any], host: str, meta: dict[str, str], now: dt.datetime) -> dict[str, Any]:
    """Keep strictly numeric counts and opaque IDs — never any message text."""
    ts = str(raw.get("ts") or "")
    return {
        "app": str(raw["app"]),
        "call_id": str(raw["call_id"]),
        "ts": ts,
        "date_bkk": _to_date_bkk(ts, now),
        "host": host,
        "surface": str(raw.get("surface") or "cli"),
        "plan_or_api": "api" if raw.get("app") == "api" else "plan",
        "model": str(raw.get("model") or "unknown") or "unknown",
        "role": meta["role"],
        "lane": meta["lane"],
        "session_id": meta["session_id"],
        "parent_session": meta["parent_session"],
        "task_id": meta["task_id"],
        "project": meta["project"],
        "input_tokens": int(raw.get("input_tokens") or 0),
        "cache_write_tokens": int(raw.get("cache_write_tokens") or 0),
        "cache_read_tokens": int(raw.get("cache_read_tokens") or 0),
        "output_tokens": int(raw.get("output_tokens") or 0),
        "thinking_tokens": int(raw.get("thinking_tokens") or 0),
        "source_version": str(raw.get("source_version") or "v1"),
    }


def _load_offsets(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_offsets(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _append_spool(spool_path: Path, rows: list[dict[str, Any]], max_bytes: int = MAX_SPOOL_BYTES) -> tuple[bool, int]:
    """Append sanitized rows to offline spool.jsonl up to `max_bytes`.

    Returns (ok, current_bytes). When full, writes NOTHING and returns (False, size)
    so caller keeps file offsets unchanged and raises a `spool_full` alert.
    """
    spool_path.parent.mkdir(parents=True, exist_ok=True)
    cur_size = spool_path.stat().st_size if spool_path.exists() else 0
    payload = b"".join((json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8") for r in rows)
    if cur_size + len(payload) > max_bytes:
        return False, cur_size
    fd = os.open(spool_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return True, cur_size + len(payload)


def _spool_on_offline(
    store: TokenStore | PostgresTokenStore,
    *,
    host: str,
    spool_path: Path,
    offsets_path: Path,
    pending_offsets: dict[str, Any],
    collected: list[dict[str, Any]],
    cur_dt: dt.datetime,
    max_spool_bytes: int,
    error_tag: str = "db_offline_spooled",
) -> dict[str, Any]:
    if collected:
        ok, spool_bytes = _append_spool(spool_path, collected, max_bytes=max_spool_bytes)
        if not ok:
            try:
                store.record_health(host, success=False, now=cur_dt, error="spool_full", spool_bytes=spool_bytes)
            except Exception:
                pass
            return {"ok": False, "error": "spool_full", "spool_bytes": spool_bytes, "inserted": 0}
        _save_offsets(offsets_path, pending_offsets)
    else:
        spool_bytes = spool_path.stat().st_size if spool_path.exists() else 0
    try:
        store.record_health(host, success=False, now=cur_dt, error=error_tag, spool_bytes=spool_bytes)
    except Exception:
        pass
    return {"ok": False, "error": error_tag, "spool_bytes": spool_bytes, "inserted": 0}


def collect_once(
    store: TokenStore | PostgresTokenStore,
    *,
    host: str,
    state_dir: Path = DEFAULT_STATE_DIR,
    claude_dir: Path | None = None,
    agy_cli_dir: Path | None = None,
    agy_desktop_dir: Path | None = None,
    codex_dir: Path | None = None,
    locks_dir: Path | None = None,
    agy_sessions_dir: Path | None = None,
    hub_sessions: dict[str, dict[str, str]] | None = None,
    now: dt.datetime | None = None,
    max_spool_bytes: int = MAX_SPOOL_BYTES,
    simulate_db_offline: bool = False,
) -> dict[str, Any]:
    """Run one incremental collection tick across Claude, AGY (CLI + Desktop), and Codex."""
    cur_dt = now or dt.datetime.now(dt.timezone.utc)
    offsets_path = state_dir / "offsets.json"
    spool_path = state_dir / "spool.jsonl"
    offsets = _load_offsets(offsets_path)
    bindings = load_bindings(state_dir)
    uuid_locks = _load_uuid_locks(locks_dir)
    agy_sessions = _load_agy_sessions(agy_sessions_dir)
    eff_hub_sessions = hub_sessions
    if eff_hub_sessions is None:
        loader = getattr(store, "load_hub_sessions", None)
        eff_hub_sessions = loader() if callable(loader) else {}

    pending_offsets = dict(offsets)
    collected: list[dict[str, Any]] = []

    # 1. Claude Code JSONLs
    if claude_dir and claude_dir.is_dir():
        for p in sorted(claude_dir.rglob("*.jsonl")):
            key = str(p)
            st = pending_offsets.get(key) if isinstance(pending_offsets.get(key), dict) else {}
            rows, new_off, seen = parse_claude_jsonl(
                p, int(st.get("offset") or 0), seen_ids=set(st.get("seen") or ())
            )
            pending_offsets[key] = {"offset": new_off, "seen": sorted(seen)}
            for raw in rows:
                meta = _resolve_meta("claude", raw["transcript_id"], bindings, uuid_locks, agy_sessions, eff_hub_sessions)
                collected.append(_sanitize_row(raw, host, meta, cur_dt))

    # 2. AGY CLI & Desktop App transcript.jsonl
    for base_dir, surface in ((agy_cli_dir, "cli"), (agy_desktop_dir, "desktop_app")):
        if not base_dir or not base_dir.is_dir():
            continue
        for p in sorted(base_dir.glob("*/.system_generated/logs/transcript.jsonl")):
            conv_uuid = p.parents[2].name
            key = str(p)
            st = pending_offsets.get(key) if isinstance(pending_offsets.get(key), dict) else {}
            rows, new_off, seen = parse_agy_transcript_jsonl(
                p, conv_uuid, surface=surface, start_offset=int(st.get("offset") or 0),
                seen_ids=set(st.get("seen") or ()),
            )
            pending_offsets[key] = {"offset": new_off, "seen": sorted(seen)}
            for raw in rows:
                meta = _resolve_meta("agy", raw["transcript_id"], bindings, uuid_locks, agy_sessions, eff_hub_sessions)
                collected.append(_sanitize_row(raw, host, meta, cur_dt))

    # 3. Codex JSONLs
    if codex_dir and codex_dir.is_dir():
        for p in sorted(codex_dir.rglob("*.jsonl")):
            key = str(p)
            st = pending_offsets.get(key) if isinstance(pending_offsets.get(key), dict) else {}
            rows, new_off, tot, tid, model, idx = parse_codex_jsonl(
                p,
                int(st.get("offset") or 0),
                prev_total=st.get("prev_total"),
                thread_id=st.get("thread_id"),
                model_hint=st.get("model"),
                event_count=int(st.get("event_count") or 0),
            )
            pending_offsets[key] = {
                "offset": new_off, "prev_total": tot, "thread_id": tid,
                "model": model, "event_count": idx,
            }
            for raw in rows:
                meta = _resolve_meta("codex", raw["transcript_id"], bindings, uuid_locks, agy_sessions, eff_hub_sessions)
                collected.append(_sanitize_row(raw, host, meta, cur_dt))

    # If DB offline: write to spool.jsonl up to max_spool_bytes; NEVER advance offsets on spool_full.
    if simulate_db_offline:
        return _spool_on_offline(
            store,
            host=host,
            spool_path=spool_path,
            offsets_path=offsets_path,
            pending_offsets=pending_offsets,
            collected=collected,
            cur_dt=cur_dt,
            max_spool_bytes=max_spool_bytes,
            error_tag="db_offline_spooled",
        )

    # Online: drain spool.jsonl first (ON CONFLICT DO NOTHING)
    drained: list[dict[str, Any]] = []
    if spool_path.is_file():
        for line in spool_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
                if isinstance(r, dict) and r.get("app") and r.get("call_id"):
                    drained.append(r)
            except ValueError:
                continue

    inserted = 0
    if drained:
        try:
            inserted += store.insert_rows(drained)
            spool_path.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001 — real hub write outage triggers offline spool
            return _spool_on_offline(
                store,
                host=host,
                spool_path=spool_path,
                offsets_path=offsets_path,
                pending_offsets=pending_offsets,
                collected=collected,
                cur_dt=cur_dt,
                max_spool_bytes=max_spool_bytes,
                error_tag=f"db_offline_spooled: {type(exc).__name__}",
            )
    if collected:
        try:
            inserted += store.insert_rows(collected)
        except Exception as exc:  # noqa: BLE001 — real hub write outage triggers offline spool
            return _spool_on_offline(
                store,
                host=host,
                spool_path=spool_path,
                offsets_path=offsets_path,
                pending_offsets=pending_offsets,
                collected=collected,
                cur_dt=cur_dt,
                max_spool_bytes=max_spool_bytes,
                error_tag=f"db_offline_spooled: {type(exc).__name__}",
            )
    _save_offsets(offsets_path, pending_offsets)
    spool_bytes = spool_path.stat().st_size if spool_path.exists() else 0
    try:
        store.record_health(host, success=True, now=cur_dt, spool_bytes=spool_bytes, rows_added=inserted)
    except Exception as exc:  # noqa: BLE001 — do not report ok=True when DB health write fails
        return {
            "ok": False,
            "error": f"health_write_failed: {type(exc).__name__}",
            "inserted": inserted,
            "collected": len(collected),
            "spool_bytes": spool_bytes,
        }
    return {"ok": True, "inserted": inserted, "collected": len(collected), "spool_bytes": spool_bytes}


def _open_store(*, state_dir: Path, db_path: Path | None = None) -> TokenStore | PostgresTokenStore:
    if db_path is not None:
        return TokenStore(db_path)
    if os.environ.get("ORG_DB_URL", "").strip():
        return PostgresTokenStore()
    return TokenStore(state_dir / "token_usage.sqlite3")


def maybe_tick(
    *,
    min_interval_s: int = DEFAULT_TICK_INTERVAL_S,
    state_dir: Path = DEFAULT_STATE_DIR,
    host: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Throttled entry point called by node_dispatch.verb_probe().

    Runs at most once per `min_interval_s`. Uses PostgresTokenStore whenever ORG_DB_URL
    is set (unless an explicit `db_path` is passed). Never raises so verb_probe() stays healthy.
    """
    stamp_path = state_dir / "last_tick.stamp"
    now_mono = time.time()
    try:
        if stamp_path.is_file():
            last = float(stamp_path.read_text(encoding="utf-8").strip())
            if now_mono - last < min_interval_s:
                return None
    except (OSError, ValueError):
        pass
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        stamp_path.write_text(f"{now_mono:.3f}\n", encoding="utf-8")
        from lib import config
        eff_host = host or config.self_host()
        home = Path.home()
        with _open_store(state_dir=state_dir, db_path=db_path) as store:
            return collect_once(
                store,
                host=eff_host,
                state_dir=state_dir,
                claude_dir=home / ".claude" / "projects",
                agy_cli_dir=home / ".gemini" / "antigravity-cli" / "brain",
                agy_desktop_dir=home / ".gemini" / "antigravity" / "brain",
                codex_dir=home / ".codex" / "sessions",
                locks_dir=ROOT / "state" / "locks",
                agy_sessions_dir=ROOT / "state" / "agy-sessions",
            )
    except Exception as exc:  # noqa: BLE001 — probe must never fail because of collector
        try:
            with _open_store(state_dir=state_dir, db_path=db_path) as store:
                store.record_health(host or "unknown", success=False, error=f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Zero-model token usage collector v1")
    ap.add_argument("--host", default=None, help="Override host name (default: lib.config.self_host())")
    ap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    ap.add_argument("--db", type=Path, default=None, help="Explicit SQLite DB path (bypasses ORG_DB_URL)")
    ap.add_argument("--force", action="store_true", help="Ignore min_interval_s throttle")
    args = ap.parse_args(argv)
    res = maybe_tick(
        min_interval_s=0 if args.force else DEFAULT_TICK_INTERVAL_S,
        state_dir=args.state_dir,
        host=args.host,
        db_path=args.db,
    )
    print(json.dumps(res or {"ok": True, "skipped": "throttled"}))
    return 0 if (res is None or res.get("ok")) else 1


if __name__ == "__main__":
    sys.exit(main())
