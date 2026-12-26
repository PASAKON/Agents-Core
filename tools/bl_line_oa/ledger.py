"""SQLite ledger for BLACK LIQUIDITY LINE OA (@484hmkqs) idempotency, 2-gear standby, and COO dedupe.

Runtime state lives strictly outside git (default `/opt/MoonieXHQ/Work/bl-line-oa/state`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import sqlite3
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE_DIR = Path("/opt/MoonieXHQ/Work/bl-line-oa/state")
LEDGER_FILENAME = "bl_line_oa.sqlite3"
PRIVATE_VARS_FILENAME = "private.yaml"
FALLBACK_BL_DM_PRIVATE_VARS = Path("/opt/MoonieXHQ/Work/bl-dm/state/private.yaml")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    ref = (dt or utc_now()).astimezone(timezone.utc)
    return ref.isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_utc_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_state_dir(state_dir: str | Path) -> Path:
    resolved = Path(state_dir).expanduser().resolve()
    try:
        resolved.relative_to(REPO_ROOT.resolve())
    except ValueError:
        return resolved
    raise ValueError(
        f"Refusing to place bl-line-oa state directory inside repository: {resolved}. "
        f"Use {DEFAULT_STATE_DIR} or another directory outside git."
    )


def message_hash(chat_key: str, direction: str, text: str, msg_id: str = "") -> str:
    seed = f"{chat_key.strip()}\x00{direction.strip()}\x00{msg_id.strip()}\x00{' '.join((text or '').split())}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


def load_private_vars(state_dir: str | Path) -> dict[str, str]:
    """Load private vars from `<state_dir>/private.yaml`, falling back to `/opt/MoonieXHQ/Work/bl-dm/state/private.yaml`."""
    merged: dict[str, str] = {}
    for candidate in (FALLBACK_BL_DM_PRIVATE_VARS, Path(state_dir) / PRIVATE_VARS_FILENAME):
        if not candidate.is_file():
            continue
        with candidate.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        if isinstance(data, dict):
            for k, v in data.items():
                if v is not None and str(v).strip():
                    merged[str(k)] = str(v).strip()
    return merged


class BlLineOaLedger:
    """SQLite state store for thread watermarks, message history, 2-gear standby, and escalation dedupe."""

    def __init__(self, state_dir: str | Path = DEFAULT_STATE_DIR) -> None:
        self.state_dir = validate_state_dir(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.state_dir, 0o700)
        except OSError:
            pass
        self.db_path = self.state_dir / LEDGER_FILENAME
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        try:
            if self.db_path.is_file():
                os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "BlLineOaLedger":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS threads (
                chat_key TEXT PRIMARY KEY,
                chat_id TEXT,
                display_name TEXT NOT NULL,
                last_msg_direction TEXT,
                last_msg_id TEXT,
                last_msg_hash TEXT,
                last_sidebar_preview TEXT,
                stage TEXT,
                broker TEXT,
                needs_human INTEGER NOT NULL DEFAULT 0 CHECK(needs_human IN (0, 1)),
                needs_human_reason TEXT,
                active_until TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_threads_display_name
                ON threads(display_name);

            CREATE INDEX IF NOT EXISTS idx_threads_active_until
                ON threads(active_until);

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                direction TEXT NOT NULL CHECK(direction IN ('in', 'out')),
                msg_id TEXT,
                msg_hash TEXT NOT NULL,
                text TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_unique_live
                ON messages(chat_key, direction, msg_hash)
                WHERE status != 'dry_run';

            CREATE TABLE IF NOT EXISTS escalations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                msg_hash TEXT NOT NULL,
                stage TEXT NOT NULL,
                reason TEXT NOT NULL,
                mode TEXT NOT NULL CHECK(mode IN ('live', 'dry_run')),
                coo_recipient TEXT,
                delivered INTEGER NOT NULL DEFAULT 0 CHECK(delivered IN (0, 1)),
                delivery_detail TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(chat_key, msg_hash, mode)
            );
            """
        )
        self._conn.commit()

    def get_thread(self, *, chat_key: str | None = None, display_name: str | None = None) -> dict[str, Any] | None:
        if chat_key and chat_key.strip():
            row = self._conn.execute(
                "SELECT * FROM threads WHERE chat_key = ? OR chat_id = ? LIMIT 1",
                (chat_key.strip(), chat_key.strip()),
            ).fetchone()
            if row is not None:
                return dict(row)
        if display_name and display_name.strip():
            row = self._conn.execute(
                "SELECT * FROM threads WHERE display_name = ? ORDER BY updated_at DESC LIMIT 1",
                (display_name.strip(),),
            ).fetchone()
            if row is not None:
                return dict(row)
        return None

    def upsert_thread(
        self,
        *,
        chat_key: str,
        display_name: str,
        chat_id: str | None = None,
        last_msg_direction: str | None = None,
        last_msg_id: str | None = None,
        last_msg_hash: str | None = None,
        last_sidebar_preview: str | None = None,
        stage: str | None = None,
        broker: str | None = None,
        needs_human: bool | None = None,
        needs_human_reason: str | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        ts = now_iso or utc_iso()
        ckey = chat_key.strip()
        dname = display_name.strip()

        # Migrate placeholder `name:<display_name>` row if real `chat_id` (`U...`) is now known
        if chat_id and ckey == chat_id.strip():
            placeholder_key = f"name:{dname}"
            if placeholder_key != ckey:
                old = self._conn.execute(
                    "SELECT 1 FROM threads WHERE chat_key = ?",
                    (placeholder_key,),
                ).fetchone()
                new_exists = self._conn.execute(
                    "SELECT 1 FROM threads WHERE chat_key = ?",
                    (ckey,),
                ).fetchone()
                if old is not None and new_exists is None:
                    self._conn.execute(
                        "UPDATE threads SET chat_key = ?, chat_id = ? WHERE chat_key = ?",
                        (ckey, chat_id.strip(), placeholder_key),
                    )
                    self._conn.commit()

        existing = self._conn.execute("SELECT * FROM threads WHERE chat_key = ?", (ckey,)).fetchone()
        nh_val = (1 if needs_human else 0) if needs_human is not None else (int(existing["needs_human"]) if existing else 0)
        nh_reason = (
            (needs_human_reason or "")[:200]
            if needs_human is not None
            else (existing["needs_human_reason"] if existing else None)
        )

        if existing is None:
            self._conn.execute(
                """
                INSERT INTO threads (
                    chat_key, chat_id, display_name, last_msg_direction, last_msg_id,
                    last_msg_hash, last_sidebar_preview, stage, broker,
                    needs_human, needs_human_reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ckey,
                    (chat_id or "").strip() or None,
                    dname,
                    last_msg_direction,
                    (last_msg_id or "").strip() or None,
                    (last_msg_hash or "").strip() or None,
                    (last_sidebar_preview or "").strip()[:300] or None,
                    stage,
                    broker,
                    nh_val,
                    nh_reason,
                    ts,
                    ts,
                ),
            )
        else:
            self._conn.execute(
                """
                UPDATE threads
                SET chat_id = COALESCE(?, chat_id),
                    display_name = ?,
                    last_msg_direction = COALESCE(?, last_msg_direction),
                    last_msg_id = COALESCE(?, last_msg_id),
                    last_msg_hash = COALESCE(?, last_msg_hash),
                    last_sidebar_preview = COALESCE(?, last_sidebar_preview),
                    stage = COALESCE(?, stage),
                    broker = COALESCE(?, broker),
                    needs_human = ?,
                    needs_human_reason = ?,
                    updated_at = ?
                WHERE chat_key = ?
                """,
                (
                    (chat_id or "").strip() or None,
                    dname,
                    last_msg_direction,
                    (last_msg_id or "").strip() or None,
                    (last_msg_hash or "").strip() or None,
                    (last_sidebar_preview or "").strip()[:300] or None,
                    stage,
                    broker,
                    nh_val,
                    nh_reason,
                    ts,
                    ckey,
                ),
            )
        self._conn.commit()
        out = self.get_thread(chat_key=ckey)
        assert out is not None
        return out

    def mark_active_standby(
        self,
        chat_key: str,
        *,
        duration_s: int = 1200,
        now: datetime | None = None,
    ) -> str:
        """Activate or extend Gear-2 20-minute rapid-poll standby window for `chat_key`."""
        ref = (now or utc_now()).astimezone(timezone.utc)
        until_iso = utc_iso(ref + timedelta(seconds=max(0, int(duration_s))))
        self._conn.execute(
            "UPDATE threads SET active_until = ?, updated_at = ? WHERE chat_key = ?",
            (until_iso, utc_iso(ref), chat_key.strip()),
        )
        self._conn.commit()
        return until_iso

    def list_active_standby_threads(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """Return threads currently inside their Gear-2 active standby window (`active_until > now`)."""
        ref = (now or utc_now()).astimezone(timezone.utc)
        rows = self._conn.execute(
            "SELECT * FROM threads WHERE active_until IS NOT NULL ORDER BY updated_at DESC"
        ).fetchall()
        active: list[dict[str, Any]] = []
        for r in rows:
            exp = parse_utc_iso(r["active_until"])
            if exp is not None and exp > ref:
                active.append(dict(r))
        return active

    def record_message(
        self,
        *,
        chat_key: str,
        display_name: str,
        direction: str,
        text: str,
        status: str,
        msg_id: str = "",
        msg_hash: str | None = None,
        created_at: str | None = None,
    ) -> int:
        mhash = msg_hash or message_hash(chat_key, direction, text, msg_id)
        ts = created_at or utc_iso()
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO messages (
                chat_key, display_name, direction, msg_id, msg_hash, text, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_key.strip(),
                display_name.strip(),
                direction,
                (msg_id or "").strip() or None,
                mhash,
                text,
                status,
                ts,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid or 0)

    def has_escalation(self, *, chat_key: str, msg_hash: str, mode: str = "live") -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM escalations WHERE chat_key = ? AND msg_hash = ? AND mode = ? LIMIT 1",
            (chat_key.strip(), msg_hash.strip(), mode),
        ).fetchone()
        return row is not None

    def record_escalation(
        self,
        *,
        chat_key: str,
        display_name: str,
        msg_hash: str,
        stage: str,
        reason: str,
        mode: str = "live",
        coo_recipient: str | None = None,
        delivered: bool = False,
        delivery_detail: str | None = None,
        created_at: str | None = None,
    ) -> int:
        ts = created_at or utc_iso()
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO escalations (
                chat_key, display_name, msg_hash, stage, reason, mode,
                coo_recipient, delivered, delivery_detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_key.strip(),
                display_name.strip(),
                msg_hash.strip(),
                stage.strip(),
                reason.strip()[:200],
                mode,
                (coo_recipient or "").strip() or None,
                1 if delivered else 0,
                (delivery_detail or "").strip()[:500] or None,
                ts,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid or 0)

    def list_threads(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM threads ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def list_escalations(self, *, mode: str | None = None) -> list[dict[str, Any]]:
        if mode:
            rows = self._conn.execute(
                "SELECT * FROM escalations WHERE mode = ? ORDER BY id ASC",
                (mode,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM escalations ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]
