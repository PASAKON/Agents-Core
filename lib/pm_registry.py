"""Project Manager Worker Registry (`pm_tasks`, `pm_events`, `pm_watch_state`).

Grounded in CEO rulings Q-20261226-1700-e065 and QG-20261226-1651-f189.
Design spec: SomPong/docs/coo/project-manager-design-2026-12-26.md (§3, §4, §5).

Provides:
  - Deterministic priority scoring (`compute_priority`) matching §4.
  - Strict anti-spam nudge ladder (`MAX_NUDGES = 2` -> `stale_escalated` + COO escalation).
  - SQLite backend (`PMRegistry`) for offline tests and local development.
  - Postgres hub backend (`PostgresPMRegistry`) via `lib.db.get_conn()` when `ORG_DB_URL` is set.
  - Idempotent DDL matching `deploy/hub/pm_tasks.sql`.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

BKK = timezone(timedelta(hours=7))
LANES = frozenset({"cto", "cmo", "coo", "cfo", "cgo"})
STATES = frozenset({
    "not_started",
    "in_progress",
    "waiting_ceo",
    "blocked",
    "done",
    "parked",
    "stale_escalated",
})
INACTIVE_STATES = frozenset({"done", "parked"})
PRIORITY_RANKS = ("P0", "P1", "P2", "P3")
IMPACT_TAGS = frozenset({"customer", "revenue", "care", "rebate"})
MAX_TITLE_CHARS = 60
MAX_NUDGES = 2
PM_ID_RE = re.compile(r"^PM-\d{8}-\d{3,}$")

DEFAULT_DDL_PATH = Path(__file__).resolve().parent.parent / "deploy" / "hub" / "pm_tasks.sql"
PG_DDL = DEFAULT_DDL_PATH.read_text(encoding="utf-8") if DEFAULT_DDL_PATH.is_file() else ""

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS pm_tasks (
    pm_id            TEXT PRIMARY KEY,
    lane             TEXT NOT NULL CHECK (lane IN ('cto', 'cmo', 'coo', 'cfo', 'cgo')),
    owner_session    TEXT NOT NULL,
    title            TEXT NOT NULL,
    state            TEXT NOT NULL DEFAULT 'not_started' CHECK (
                         state IN (
                             'not_started',
                             'in_progress',
                             'waiting_ceo',
                             'blocked',
                             'done',
                             'parked',
                             'stale_escalated'
                         )
                     ),
    tags             TEXT NOT NULL DEFAULT '[]',
    priority_rank    TEXT NOT NULL DEFAULT 'P3' CHECK (priority_rank IN ('P0', 'P1', 'P2', 'P3')),
    priority_score   INTEGER NOT NULL DEFAULT 0,
    due_at           TEXT,
    order_example    TEXT NOT NULL,
    done_example     TEXT NOT NULL DEFAULT '',
    source_ref       TEXT NOT NULL DEFAULT '',
    pct              INTEGER NOT NULL DEFAULT 0 CHECK (pct BETWEEN 0 AND 100),
    nudge_count      INTEGER NOT NULL DEFAULT 0 CHECK (nudge_count BETWEEN 0 AND 2),
    last_nudge_at    TEXT,
    last_progress_at TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pm_tasks_lane_state ON pm_tasks (lane, state);
CREATE INDEX IF NOT EXISTS idx_pm_tasks_priority ON pm_tasks (priority_score DESC, due_at ASC, created_at ASC);

CREATE TABLE IF NOT EXISTS pm_events (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    pm_id         TEXT NOT NULL REFERENCES pm_tasks (pm_id) ON DELETE CASCADE,
    actor         TEXT NOT NULL,
    event_type    TEXT NOT NULL CHECK (event_type IN ('add', 'update', 'done', 'nudge', 'stale_escalated')),
    payload_json  TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pm_events_pm_created ON pm_events (pm_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pm_watch_state (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    last_wake_at        TEXT,
    next_wake_at        TEXT,
    cadence_min         INTEGER NOT NULL DEFAULT 60 CHECK (cadence_min BETWEEN 15 AND 480),
    last_heartbeat_at   TEXT,
    last_heartbeat_note TEXT NOT NULL DEFAULT '',
    updated_at          TEXT NOT NULL
);
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    raw = str(value).strip()
    if not raw:
        return None
    return parse_due_at(raw)


def _iso(value: datetime | str | None) -> str | None:
    dt = _to_utc(value)
    return dt.isoformat().replace("+00:00", "Z") if dt is not None else None


def parse_due_at(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp or naive Bangkok (UTC+7) date/datetime string into UTC."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    norm = text[:-1] + "+00:00" if text.endswith("Z") else text
    norm = norm.replace(" ", "T", 1) if " " in norm and "T" not in norm else norm
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError as exc:
        raise ValueError(f"invalid timestamp {raw!r}; use ISO-8601 or 'YYYY-MM-DD HH:MM' (TH)") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BKK)
    return dt.astimezone(timezone.utc)


def normalize_tags(tags: str | Iterable[str] | None) -> list[str]:
    if tags is None:
        return []
    raw_items = tags.split(",") if isinstance(tags, str) else list(tags)
    seen: list[str] = []
    for item in raw_items:
        clean = str(item or "").strip().lower().lstrip("#")
        if clean and clean not in seen:
            seen.append(clean)
    return seen


def validate_lane(lane: str) -> str:
    clean = str(lane or "").strip().lower()
    if clean not in LANES:
        raise ValueError(f"lane must be one of {sorted(LANES)}, got {lane!r}")
    return clean


def validate_state(state: str) -> str:
    clean = str(state or "").strip().lower()
    if clean not in STATES:
        raise ValueError(f"state must be one of {sorted(STATES)}, got {state!r}")
    return clean


def validate_title(title: str) -> str:
    clean = " ".join(str(title or "").split())
    if not clean:
        raise ValueError("title must be non-empty")
    if len(clean) > MAX_TITLE_CHARS:
        raise ValueError(f"title must be <= {MAX_TITLE_CHARS} chars (got {len(clean)})")
    return clean


def validate_pct(pct: int) -> int:
    val = int(pct)
    if not 0 <= val <= 100:
        raise ValueError(f"pct must be between 0 and 100 (got {pct!r})")
    return val


def score_to_rank(score: int) -> str:
    if score >= 100:
        return "P0"
    if score >= 70:
        return "P1"
    if score >= 40:
        return "P2"
    return "P3"


def compute_priority(
    due_at: datetime | str | None,
    tags: Iterable[str] | str | None,
    state: str,
    created_at: datetime | str | None,
    last_progress_at: datetime | str | None,
    now: datetime | str | None = None,
) -> tuple[str, int]:
    """Deterministically compute (priority_rank, priority_score) per §4 of the PM design spec.

    Tier 1 (deadline): overdue or <=6h (+100), <=24h (+70), <=72h (+40).
    Tier 2 (impact): tag in {customer, revenue, care, rebate} (+50).
    Tier 3 (staleness): no progress >=72h (+45) or >=24h (+30); not_started >2h (+25).
    Inactive states ('done', 'parked') always return ('P3', 0).
    """
    st = str(state or "not_started").strip().lower()
    if st in INACTIVE_STATES:
        return ("P3", 0)

    ref_now = _to_utc(now) or utc_now()
    score = 0

    due_dt = _to_utc(due_at)
    if due_dt is not None:
        hours_left = (due_dt - ref_now).total_seconds() / 3600.0
        if hours_left <= 6.0:
            score += 100
        elif hours_left <= 24.0:
            score += 70
        elif hours_left <= 72.0:
            score += 40

    tag_set = set(normalize_tags(tags))
    if tag_set & IMPACT_TAGS:
        score += 50

    created_dt = _to_utc(created_at)
    progress_dt = _to_utc(last_progress_at) or created_dt
    if progress_dt is not None:
        stale_hours = (ref_now - progress_dt).total_seconds() / 3600.0
        if stale_hours >= 72.0:
            score += 45
        elif stale_hours >= 24.0:
            score += 30

    if st == "not_started" and created_dt is not None:
        age_hours = (ref_now - created_dt).total_seconds() / 3600.0
        if age_hours > 2.0:
            score += 25

    return (score_to_rank(score), score)


def _format_pm_id(day_bkk: str, seq: int) -> str:
    return f"PM-{day_bkk}-{seq:03d}"


def _row_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    raw_tags = row.get("tags")
    if isinstance(raw_tags, str):
        try:
            parsed_tags = json.loads(raw_tags)
            tags = [str(t) for t in parsed_tags] if isinstance(parsed_tags, list) else normalize_tags(raw_tags)
        except ValueError:
            tags = normalize_tags(raw_tags)
    elif isinstance(raw_tags, (list, tuple)):
        tags = [str(t) for t in raw_tags]
    else:
        tags = []
    return {
        "pm_id": str(row["pm_id"]),
        "lane": str(row["lane"]),
        "owner_session": str(row["owner_session"]),
        "title": str(row["title"]),
        "state": str(row["state"]),
        "tags": tags,
        "priority_rank": str(row["priority_rank"]),
        "priority_score": int(row["priority_score"]),
        "due_at": _iso(row.get("due_at")),
        "order_example": str(row.get("order_example") or ""),
        "done_example": str(row.get("done_example") or ""),
        "source_ref": str(row.get("source_ref") or ""),
        "pct": int(row.get("pct") or 0),
        "nudge_count": int(row.get("nudge_count") or 0),
        "last_nudge_at": _iso(row.get("last_nudge_at")),
        "last_progress_at": _iso(row.get("last_progress_at")),
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
    }


def _priority_sort_key(task: Mapping[str, Any]) -> tuple[int, int, str, str]:
    due = task.get("due_at") or ""
    return (
        -int(task.get("priority_score") or 0),
        0 if due else 1,
        due,
        str(task.get("created_at") or ""),
    )


class PMRegistry:
    """Offline SQLite backend for Project Manager tasks, events, and watch state."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._ensure_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "PMRegistry":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _ensure_schema(self) -> None:
        self._conn.executescript(_SQLITE_DDL)
        now_iso = _iso(utc_now())
        self._conn.execute(
            "INSERT OR IGNORE INTO pm_watch_state (id, cadence_min, updated_at) VALUES (1, 60, ?)",
            (now_iso,),
        )
        self._conn.commit()

    def _next_pm_id(self, now_dt: datetime) -> str:
        day_bkk = now_dt.astimezone(BKK).strftime("%Y%m%d")
        prefix = f"PM-{day_bkk}-"
        rows = self._conn.execute(
            "SELECT pm_id FROM pm_tasks WHERE pm_id LIKE ?",
            (f"{prefix}%",),
        ).fetchall()
        max_seq = 0
        for row in rows:
            tail = str(row["pm_id"]).removeprefix(prefix)
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        return _format_pm_id(day_bkk, max_seq + 1)

    def _record_event(self, pm_id: str, actor: str, event_type: str, payload: Mapping[str, Any], now_iso: str) -> None:
        self._conn.execute(
            "INSERT INTO pm_events (pm_id, actor, event_type, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (pm_id, actor, event_type, json.dumps(dict(payload), ensure_ascii=False), now_iso),
        )

    def get_task(self, pm_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM pm_tasks WHERE pm_id = ?", (pm_id,)).fetchone()
        return _row_to_dict(dict(row)) if row is not None else None

    def list_events(self, pm_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT event_id, pm_id, actor, event_type, payload_json, created_at "
            "FROM pm_events WHERE pm_id = ? ORDER BY event_id ASC",
            (pm_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append({
                "event_id": int(r["event_id"]),
                "pm_id": str(r["pm_id"]),
                "actor": str(r["actor"]),
                "event_type": str(r["event_type"]),
                "payload": json.loads(str(r["payload_json"] or "{}")),
                "created_at": str(r["created_at"]),
            })
        return out

    def add_task(
        self,
        *,
        lane: str,
        owner_session: str,
        title: str,
        order_example: str,
        tags: str | Iterable[str] | None = None,
        due_at: str | datetime | None = None,
        source_ref: str = "",
        actor: str = "system",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        clean_lane = validate_lane(lane)
        clean_owner = str(owner_session or "").strip()
        if not clean_owner:
            raise ValueError("owner_session must be non-empty")
        clean_title = validate_title(title)
        clean_order = str(order_example or "").strip()
        if not clean_order:
            raise ValueError("order_example (--order-sample) is required; PM never invents tasks without a source")
        clean_tags = normalize_tags(tags)
        due_dt = _to_utc(due_at)
        now_dt = _to_utc(now) or utc_now()
        now_iso = _iso(now_dt) or ""
        due_iso = _iso(due_dt)
        rank, score = compute_priority(due_dt, clean_tags, "not_started", now_dt, now_dt, now=now_dt)
        pm_id = self._next_pm_id(now_dt)
        clean_source = str(source_ref or "").strip()

        self._conn.execute(
            """
            INSERT INTO pm_tasks (
                pm_id, lane, owner_session, title, state, tags,
                priority_rank, priority_score, due_at, order_example,
                done_example, source_ref, pct, nudge_count,
                last_nudge_at, last_progress_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'not_started', ?, ?, ?, ?, ?, '', ?, 0, 0, NULL, ?, ?, ?)
            """,
            (
                pm_id,
                clean_lane,
                clean_owner,
                clean_title,
                json.dumps(clean_tags, ensure_ascii=False),
                rank,
                score,
                due_iso,
                clean_order,
                clean_source,
                now_iso,
                now_iso,
                now_iso,
            ),
        )
        self._record_event(
            pm_id,
            actor,
            "add",
            {"lane": clean_lane, "owner": clean_owner, "title": clean_title, "tags": clean_tags, "source_ref": clean_source},
            now_iso,
        )
        self._conn.commit()
        return self.get_task(pm_id) or {}

    def update_task(
        self,
        pm_id: str,
        *,
        state: str | None = None,
        pct: int | None = None,
        tags: str | Iterable[str] | None = None,
        note: str | None = None,
        owner_session: str | None = None,
        due_at: str | datetime | None = None,
        actor: str = "system",
        reset_nudges: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        task = self.get_task(pm_id)
        if task is None:
            raise KeyError(f"PM task not found: {pm_id}")
        now_dt = _to_utc(now) or utc_now()
        now_iso = _iso(now_dt) or ""

        new_state = validate_state(state) if state is not None else task["state"]
        new_pct = validate_pct(pct) if pct is not None else task["pct"]
        new_tags = normalize_tags(tags) if tags is not None else task["tags"]
        new_owner = str(owner_session).strip() if owner_session is not None else task["owner_session"]
        if not new_owner:
            raise ValueError("owner_session must be non-empty")
        new_due_iso = _iso(due_at) if due_at is not None else task["due_at"]
        new_nudge_count = 0 if reset_nudges else task["nudge_count"]
        rank, score = compute_priority(new_due_iso, new_tags, new_state, task["created_at"], now_dt, now=now_dt)

        self._conn.execute(
            """
            UPDATE pm_tasks
            SET state = ?, pct = ?, tags = ?, owner_session = ?, due_at = ?,
                priority_rank = ?, priority_score = ?, nudge_count = ?,
                last_progress_at = ?, updated_at = ?
            WHERE pm_id = ?
            """,
            (
                new_state,
                new_pct,
                json.dumps(new_tags, ensure_ascii=False),
                new_owner,
                new_due_iso,
                rank,
                score,
                new_nudge_count,
                now_iso,
                now_iso,
                pm_id,
            ),
        )
        self._record_event(
            pm_id,
            actor,
            "update",
            {
                "state": new_state,
                "pct": new_pct,
                "tags": new_tags,
                "note": str(note or "").strip(),
                "reset_nudges": bool(reset_nudges),
            },
            now_iso,
        )
        self._conn.commit()
        return self.get_task(pm_id) or {}

    def complete_task(
        self,
        pm_id: str,
        *,
        result: str,
        proof: str,
        actor: str = "system",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        task = self.get_task(pm_id)
        if task is None:
            raise KeyError(f"PM task not found: {pm_id}")
        clean_result = str(result or "").strip()
        clean_proof = str(proof or "").strip()
        if not clean_result:
            raise ValueError("--result is required when closing a PM task")
        if not clean_proof:
            raise ValueError("--proof (PR/RUN/path) is required when closing a PM task")
        now_dt = _to_utc(now) or utc_now()
        now_iso = _iso(now_dt) or ""
        done_example = f"{clean_result} | proof: {clean_proof}"
        rank, score = compute_priority(task["due_at"], task["tags"], "done", task["created_at"], now_dt, now=now_dt)

        self._conn.execute(
            """
            UPDATE pm_tasks
            SET state = 'done', pct = 100, done_example = ?,
                priority_rank = ?, priority_score = ?, nudge_count = 0,
                last_progress_at = ?, updated_at = ?
            WHERE pm_id = ?
            """,
            (done_example, rank, score, now_iso, now_iso, pm_id),
        )
        self._record_event(
            pm_id,
            actor,
            "done",
            {"result": clean_result, "proof": clean_proof, "done_example": done_example},
            now_iso,
        )
        self._conn.commit()
        return self.get_task(pm_id) or {}

    def list_tasks(
        self,
        *,
        lane: str | None = None,
        state: str | None = None,
        tag: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if lane:
            clauses.append("lane = ?")
            params.append(validate_lane(lane))
        if state:
            clauses.append("state = ?")
            params.append(validate_state(state))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(f"SELECT * FROM pm_tasks {where}", params).fetchall()
        items = [_row_to_dict(dict(r)) for r in rows]
        if tag:
            want = tag.strip().lower().lstrip("#")
            items = [it for it in items if want in it["tags"]]
        items.sort(key=_priority_sort_key)
        return items

    def record_nudge(
        self,
        pm_id: str,
        *,
        message: str,
        sender: Callable[[dict[str, Any], str, int], Any] | None = None,
        escalator: Callable[[dict[str, Any], str], Any] | None = None,
        actor: str = "project_manager",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Enforce max 2 nudges per task; on 3rd attempt refuse C-level send and escalate to COO."""
        task = self.get_task(pm_id)
        if task is None:
            raise KeyError(f"PM task not found: {pm_id}")
        if task["state"] in INACTIVE_STATES:
            raise ValueError(f"cannot nudge task {pm_id} in state {task['state']!r}")
        clean_msg = str(message or "").strip()
        if not clean_msg:
            raise ValueError("nudge message must be non-empty")

        now_dt = _to_utc(now) or utc_now()
        now_iso = _iso(now_dt) or ""

        if int(task["nudge_count"]) >= MAX_NUDGES:
            reason = f"{pm_id} stale after {MAX_NUDGES} nudges with no owner update"
            esc_result = escalator(task, reason) if escalator is not None else None
            self._conn.execute(
                "UPDATE pm_tasks SET state = 'stale_escalated', updated_at = ? WHERE pm_id = ?",
                (now_iso, pm_id),
            )
            self._record_event(
                pm_id,
                actor,
                "stale_escalated",
                {"nudge_count": task["nudge_count"], "reason": reason, "escalated_to": "coo"},
                now_iso,
            )
            self._conn.commit()
            return {
                "action": "escalated_to_coo",
                "pm_id": pm_id,
                "owner_session": task["owner_session"],
                "nudge_count": int(task["nudge_count"]),
                "state": "stale_escalated",
                "reason": reason,
                "delivery": esc_result,
            }

        new_count = int(task["nudge_count"]) + 1
        send_result = sender(task, clean_msg, new_count) if sender is not None else None
        self._conn.execute(
            "UPDATE pm_tasks SET nudge_count = ?, last_nudge_at = ?, updated_at = ? WHERE pm_id = ?",
            (new_count, now_iso, now_iso, pm_id),
        )
        self._record_event(
            pm_id,
            actor,
            "nudge",
            {"nudge_number": new_count, "max_nudges": MAX_NUDGES, "message": clean_msg},
            now_iso,
        )
        self._conn.commit()
        return {
            "action": "nudged",
            "pm_id": pm_id,
            "owner_session": task["owner_session"],
            "nudge_count": new_count,
            "max_nudges": MAX_NUDGES,
            "state": task["state"],
            "delivery": send_result,
        }


class _HubCursor:
    """The psycopg cursor calls used below, on top of `lib.db_pg.Connection`.

    That wrapper has no `cursor().execute`, no `description`, returns rows that are not a `Mapping`, and doubles every
    `%` when params are given, so SQL written with `%s` must reach it as `?` (none of the PM SQL holds a literal `?`).
    """

    def __init__(self, conn: Any):
        self._conn = conn
        self._cur: Any = None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> "_HubCursor":
        self._cur = self._conn.execute(sql.replace("%s", "?"), tuple(params))
        return self

    def fetchone(self) -> dict[str, Any] | None:
        row = self._cur.fetchone()
        return None if row is None else dict(row)

    def fetchall(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._cur.fetchall()]


class _HubConn:
    def __init__(self, conn: Any):
        self._conn = conn

    def cursor(self) -> _HubCursor:
        return _HubCursor(self._conn)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _HubCursor:
        return _HubCursor(self._conn).execute(sql, params)

    def commit(self) -> None:
        self._conn.commit()


@contextmanager
def _hub_conn():
    from lib import db as db_lib

    with db_lib.get_conn() as conn:
        yield _HubConn(conn)


class PostgresPMRegistry:
    """Postgres Hub backend using `lib.db.get_conn()` (reads ORG_DB_URL from env)."""

    def __init__(self, conn_factory: Callable[[], Any] | None = None) -> None:
        if conn_factory is None:
            conn_factory = _hub_conn
        self._conn_factory = conn_factory

    def _next_pm_id(self, cur: Any, now_dt: datetime) -> str:
        day_bkk = now_dt.astimezone(BKK).strftime("%Y%m%d")
        prefix = f"PM-{day_bkk}-"
        cur.execute("SELECT pm_id FROM pm_tasks WHERE pm_id LIKE %s", (f"{prefix}%",))
        max_seq = 0
        for row in cur.fetchall():
            val = row["pm_id"] if isinstance(row, Mapping) else row[0]
            tail = str(val).removeprefix(prefix)
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        return _format_pm_id(day_bkk, max_seq + 1)

    @staticmethod
    def _fetch_dict(cur: Any) -> dict[str, Any] | None:
        row = cur.fetchone()
        if row is None:
            return None
        if isinstance(row, Mapping):
            return _row_to_dict(row)
        cols = [d[0] for d in cur.description]
        return _row_to_dict(dict(zip(cols, row)))

    @staticmethod
    def _fetch_all_dicts(cur: Any) -> list[dict[str, Any]]:
        rows = cur.fetchall()
        if not rows:
            return []
        if isinstance(rows[0], Mapping):
            return [_row_to_dict(r) for r in rows]
        cols = [d[0] for d in cur.description]
        return [_row_to_dict(dict(zip(cols, r))) for r in rows]

    def get_task(self, pm_id: str) -> dict[str, Any] | None:
        with self._conn_factory() as conn:
            cur = conn.execute("SELECT * FROM pm_tasks WHERE pm_id = %s", (pm_id,))
            return self._fetch_dict(cur)

    def add_task(
        self,
        *,
        lane: str,
        owner_session: str,
        title: str,
        order_example: str,
        tags: str | Iterable[str] | None = None,
        due_at: str | datetime | None = None,
        source_ref: str = "",
        actor: str = "system",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        clean_lane = validate_lane(lane)
        clean_owner = str(owner_session or "").strip()
        if not clean_owner:
            raise ValueError("owner_session must be non-empty")
        clean_title = validate_title(title)
        clean_order = str(order_example or "").strip()
        if not clean_order:
            raise ValueError("order_example (--order-sample) is required; PM never invents tasks without a source")
        clean_tags = normalize_tags(tags)
        due_dt = _to_utc(due_at)
        now_dt = _to_utc(now) or utc_now()
        rank, score = compute_priority(due_dt, clean_tags, "not_started", now_dt, now_dt, now=now_dt)
        clean_source = str(source_ref or "").strip()
        with self._conn_factory() as conn:
            cur = conn.cursor()
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('pm_tasks_add'))")
            pm_id = self._next_pm_id(cur, now_dt)
            cur.execute(
                """
                INSERT INTO pm_tasks (
                    pm_id, lane, owner_session, title, state, tags,
                    priority_rank, priority_score, due_at, order_example,
                    done_example, source_ref, pct, nudge_count,
                    last_nudge_at, last_progress_at, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, 'not_started', %s, %s, %s, %s, %s, '', %s, 0, 0, NULL, %s, %s, %s)
                RETURNING *
                """,
                (pm_id, clean_lane, clean_owner, clean_title, clean_tags, rank, score, due_dt, clean_order, clean_source, now_dt, now_dt, now_dt),
            )
            created = self._fetch_dict(cur) or {}
            cur.execute(
                "INSERT INTO pm_events (pm_id, actor, event_type, payload_json, created_at) VALUES (%s, %s, 'add', %s::jsonb, %s)",
                (pm_id, actor, json.dumps({"lane": clean_lane, "owner": clean_owner, "title": clean_title, "tags": clean_tags, "source_ref": clean_source}, ensure_ascii=False), now_dt),
            )
            conn.commit()
            return created

    def update_task(
        self,
        pm_id: str,
        *,
        state: str | None = None,
        pct: int | None = None,
        tags: str | Iterable[str] | None = None,
        note: str | None = None,
        owner_session: str | None = None,
        due_at: str | datetime | None = None,
        actor: str = "system",
        reset_nudges: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_dt = _to_utc(now) or utc_now()
        with self._conn_factory() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM pm_tasks WHERE pm_id = %s FOR UPDATE", (pm_id,))
            task = self._fetch_dict(cur)
            if task is None:
                raise KeyError(f"PM task not found: {pm_id}")
            new_state = validate_state(state) if state is not None else task["state"]
            new_pct = validate_pct(pct) if pct is not None else task["pct"]
            new_tags = normalize_tags(tags) if tags is not None else task["tags"]
            new_owner = str(owner_session).strip() if owner_session is not None else task["owner_session"]
            if not new_owner:
                raise ValueError("owner_session must be non-empty")
            new_due = _to_utc(due_at) if due_at is not None else _to_utc(task["due_at"])
            new_nudge_count = 0 if reset_nudges else task["nudge_count"]
            rank, score = compute_priority(new_due, new_tags, new_state, task["created_at"], now_dt, now=now_dt)
            cur.execute(
                """
                UPDATE pm_tasks
                SET state = %s, pct = %s, tags = %s, owner_session = %s, due_at = %s,
                    priority_rank = %s, priority_score = %s, nudge_count = %s,
                    last_progress_at = %s, updated_at = %s
                WHERE pm_id = %s
                RETURNING *
                """,
                (new_state, new_pct, new_tags, new_owner, new_due, rank, score, new_nudge_count, now_dt, now_dt, pm_id),
            )
            updated = self._fetch_dict(cur) or {}
            cur.execute(
                "INSERT INTO pm_events (pm_id, actor, event_type, payload_json, created_at) VALUES (%s, %s, 'update', %s::jsonb, %s)",
                (pm_id, actor, json.dumps({"state": new_state, "pct": new_pct, "tags": new_tags, "note": str(note or "").strip(), "reset_nudges": bool(reset_nudges)}, ensure_ascii=False), now_dt),
            )
            conn.commit()
            return updated

    def complete_task(
        self,
        pm_id: str,
        *,
        result: str,
        proof: str,
        actor: str = "system",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        clean_result = str(result or "").strip()
        clean_proof = str(proof or "").strip()
        if not clean_result:
            raise ValueError("--result is required when closing a PM task")
        if not clean_proof:
            raise ValueError("--proof (PR/RUN/path) is required when closing a PM task")
        now_dt = _to_utc(now) or utc_now()
        done_example = f"{clean_result} | proof: {clean_proof}"
        with self._conn_factory() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM pm_tasks WHERE pm_id = %s FOR UPDATE", (pm_id,))
            task = self._fetch_dict(cur)
            if task is None:
                raise KeyError(f"PM task not found: {pm_id}")
            rank, score = compute_priority(task["due_at"], task["tags"], "done", task["created_at"], now_dt, now=now_dt)
            cur.execute(
                """
                UPDATE pm_tasks
                SET state = 'done', pct = 100, done_example = %s,
                    priority_rank = %s, priority_score = %s, nudge_count = 0,
                    last_progress_at = %s, updated_at = %s
                WHERE pm_id = %s
                RETURNING *
                """,
                (done_example, rank, score, now_dt, now_dt, pm_id),
            )
            done_task = self._fetch_dict(cur) or {}
            cur.execute(
                "INSERT INTO pm_events (pm_id, actor, event_type, payload_json, created_at) VALUES (%s, %s, 'done', %s::jsonb, %s)",
                (pm_id, actor, json.dumps({"result": clean_result, "proof": clean_proof, "done_example": done_example}, ensure_ascii=False), now_dt),
            )
            conn.commit()
            return done_task

    def list_tasks(
        self,
        *,
        lane: str | None = None,
        state: str | None = None,
        tag: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if lane:
            clauses.append("lane = %s")
            params.append(validate_lane(lane))
        if state:
            clauses.append("state = %s")
            params.append(validate_state(state))
        if tag:
            clauses.append("%s = ANY(tags)")
            params.append(tag.strip().lower().lstrip("#"))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._conn_factory() as conn:
            cur = conn.execute(f"SELECT * FROM pm_tasks {where}", tuple(params))
            items = self._fetch_all_dicts(cur)
        items.sort(key=_priority_sort_key)
        return items

    def record_nudge(
        self,
        pm_id: str,
        *,
        message: str,
        sender: Callable[[dict[str, Any], str, int], Any] | None = None,
        escalator: Callable[[dict[str, Any], str], Any] | None = None,
        actor: str = "project_manager",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        clean_msg = str(message or "").strip()
        if not clean_msg:
            raise ValueError("nudge message must be non-empty")
        now_dt = _to_utc(now) or utc_now()
        with self._conn_factory() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM pm_tasks WHERE pm_id = %s FOR UPDATE", (pm_id,))
            task = self._fetch_dict(cur)
            if task is None:
                raise KeyError(f"PM task not found: {pm_id}")
            if task["state"] in INACTIVE_STATES:
                raise ValueError(f"cannot nudge task {pm_id} in state {task['state']!r}")
            if int(task["nudge_count"]) >= MAX_NUDGES:
                reason = f"{pm_id} stale after {MAX_NUDGES} nudges with no owner update"
                esc_result = escalator(task, reason) if escalator is not None else None
                cur.execute(
                    "UPDATE pm_tasks SET state = 'stale_escalated', updated_at = %s WHERE pm_id = %s",
                    (now_dt, pm_id),
                )
                cur.execute(
                    "INSERT INTO pm_events (pm_id, actor, event_type, payload_json, created_at) VALUES (%s, %s, 'stale_escalated', %s::jsonb, %s)",
                    (pm_id, actor, json.dumps({"nudge_count": task["nudge_count"], "reason": reason, "escalated_to": "coo"}, ensure_ascii=False), now_dt),
                )
                conn.commit()
                return {
                    "action": "escalated_to_coo",
                    "pm_id": pm_id,
                    "owner_session": task["owner_session"],
                    "nudge_count": int(task["nudge_count"]),
                    "state": "stale_escalated",
                    "reason": reason,
                    "delivery": esc_result,
                }
            new_count = int(task["nudge_count"]) + 1
            send_result = sender(task, clean_msg, new_count) if sender is not None else None
            cur.execute(
                "UPDATE pm_tasks SET nudge_count = %s, last_nudge_at = %s, updated_at = %s WHERE pm_id = %s",
                (new_count, now_dt, now_dt, pm_id),
            )
            cur.execute(
                "INSERT INTO pm_events (pm_id, actor, event_type, payload_json, created_at) VALUES (%s, %s, 'nudge', %s::jsonb, %s)",
                (pm_id, actor, json.dumps({"nudge_number": new_count, "max_nudges": MAX_NUDGES, "message": clean_msg}, ensure_ascii=False), now_dt),
            )
            conn.commit()
            return {
                "action": "nudged",
                "pm_id": pm_id,
                "owner_session": task["owner_session"],
                "nudge_count": new_count,
                "max_nudges": MAX_NUDGES,
                "state": task["state"],
                "delivery": send_result,
            }


def open_registry(db_path: str | Path | None = None) -> PMRegistry | PostgresPMRegistry:
    """Open SQLite when `db_path` (or `PM_REGISTRY_DB`) is given, else Postgres Hub if `ORG_DB_URL` is set."""
    explicit = str(db_path).strip() if db_path is not None else os.environ.get("PM_REGISTRY_DB", "").strip()
    if explicit:
        return PMRegistry(explicit)
    if os.environ.get("ORG_DB_URL", "").strip():
        return PostgresPMRegistry()
    raise RuntimeError("Neither --db/PM_REGISTRY_DB nor ORG_DB_URL is set")
