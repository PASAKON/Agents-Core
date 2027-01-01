"""SQLite ledger for Black Liquidity TikTok DM conversations and funnel tracking.

State lives outside the repository (default: /opt/MoonieXHQ/Work/bl-dm/state).
Enforces:
- Monotonic funnel stage progression:
  commented -> dm_first_sent -> replied -> intent_matched -> closing_sent -> done
- Idempotency: at most one offense first-message per (user_handle, intent).
- Runtime private placeholders ({xm_code}, {exness_link}) loaded from <state-dir>/private.yaml.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE_DIR = Path("/opt/MoonieXHQ/Work/bl-dm/state")
LEDGER_FILENAME = "bl_dm.sqlite3"
PRIVATE_VARS_FILENAME = "private.yaml"

FUNNEL_STAGES: tuple[str, ...] = (
    "commented",
    "dm_first_sent",
    "replied",
    "intent_matched",
    "closing_sent",
    "done",
)
_STAGE_RANK: dict[str, int] = {stage: idx for idx, stage in enumerate(FUNNEL_STAGES)}

# TikTok Business Messaging API window limits.
TIKTOK_WINDOW_HOURS = 48
TIKTOK_WINDOW_MAX_OUTBOUND = 10

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_utc_iso(ts: str | int | float | None) -> datetime | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        try:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    raw = str(ts).strip()
    if not raw:
        return None
    if raw.isdigit():
        try:
            return datetime.fromtimestamp(float(raw), tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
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


def format_utc_iso(ts: str | int | float | None) -> str:
    """Normalize an ISO string or Unix timestamp to UTC ISO-8601 (fallback: utc_now_iso)."""
    dt = parse_utc_iso(ts)
    if dt is None:
        return utc_now_iso()
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def validate_state_dir(state_dir: str | Path) -> Path:
    """Resolve state_dir and refuse placing runtime state inside the git repository."""
    resolved = Path(state_dir).expanduser().resolve()
    try:
        resolved.relative_to(REPO_ROOT.resolve())
    except ValueError:
        return resolved
    raise ValueError(
        f"Refusing to place bl-dm state directory inside the repository: {resolved}. "
        f"Use {DEFAULT_STATE_DIR} or another directory outside the repo."
    )


def load_private_vars(state_dir: str | Path) -> dict[str, str]:
    """Load private placeholders (e.g. xm_code, exness_link) from <state-dir>/private.yaml."""
    path = Path(state_dir) / PRIVATE_VARS_FILENAME
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    return {str(k): str(v) for k, v in data.items() if v is not None}


def render_script(template: str, private_vars: dict[str, str] | None = None) -> str:
    """Render {placeholder} tokens using private_vars; unknown placeholders stay intact."""
    if not template:
        return ""
    mapping = private_vars or {}

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in mapping:
            return str(mapping[key])
        return match.group(0)

    return _PLACEHOLDER_RE.sub(_replace, template)


class DMLedger:
    """SQLite-backed conversation & message ledger for Black Liquidity TikTok DMs."""

    def __init__(
        self,
        state_dir: str | Path = DEFAULT_STATE_DIR,
        *,
        ledger_filename: str = LEDGER_FILENAME,
    ) -> None:
        self.state_dir = validate_state_dir(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_filename = str(ledger_filename or LEDGER_FILENAME).strip() or LEDGER_FILENAME
        self.db_path = self.state_dir / self.ledger_filename
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "DMLedger":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_handle TEXT NOT NULL UNIQUE,
                external_id TEXT,
                source_comment_id TEXT,
                intent TEXT,
                broker TEXT,
                stage TEXT NOT NULL DEFAULT 'commented',
                needs_human INTEGER NOT NULL DEFAULT 0 CHECK(needs_human IN (0, 1)),
                needs_human_reason TEXT,
                last_user_msg_at TEXT,
                window_expires_at TEXT,
                outbound_in_window INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_conversations_external_id
                ON conversations(external_id);

            CREATE INDEX IF NOT EXISTS idx_conversations_stage
                ON conversations(stage);

            CREATE INDEX IF NOT EXISTS idx_conversations_needs_human
                ON conversations(needs_human);

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                user_handle TEXT NOT NULL,
                source_comment_id TEXT,
                direction TEXT NOT NULL CHECK(direction IN ('in', 'out')),
                mode TEXT NOT NULL CHECK(mode IN ('defense', 'offense')),
                first_message INTEGER NOT NULL DEFAULT 0 CHECK(first_message IN (0, 1)),
                intent TEXT,
                text TEXT NOT NULL,
                ts TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'tiktok',
                external_id TEXT,
                status TEXT NOT NULL,
                error TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_messages_conv
                ON messages(conversation_id, ts);

            CREATE INDEX IF NOT EXISTS idx_messages_first
                ON messages(first_message, mode, ts);

            -- One first DM per person per intent, EVER. A dry run is excluded on purpose: it must
            -- never spend the single message request a non-follower gets (research 2026-12-16).
            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_offense_first_unique
                ON messages(user_handle, intent)
                WHERE mode = 'offense' AND first_message = 1 AND status != 'dry_run';

            CREATE TABLE IF NOT EXISTS escalations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conv_key TEXT NOT NULL,
                user_handle TEXT NOT NULL,
                external_id TEXT,
                inbound_key TEXT NOT NULL,
                stage TEXT NOT NULL,
                reason TEXT NOT NULL,
                mode TEXT NOT NULL CHECK(mode IN ('live', 'dry_run')),
                coo_recipient TEXT,
                screenshot_path TEXT,
                delivered INTEGER NOT NULL DEFAULT 0 CHECK(delivered IN (0, 1)),
                delivery_detail TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(conv_key, inbound_key, mode)
            );

            CREATE INDEX IF NOT EXISTS idx_escalations_lookup
                ON escalations(inbound_key, mode);

            CREATE TABLE IF NOT EXISTS offense_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_handle_norm TEXT NOT NULL UNIQUE,
                user_handle TEXT NOT NULL,
                source_comment_id TEXT,
                context TEXT,
                intent TEXT,
                status TEXT NOT NULL CHECK(status IN ('sent', 'already_has_history', 'dm_privacy_blocked', 'failed')),
                reason TEXT,
                opener_text TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_offense_attempts_status
                ON offense_attempts(status, updated_at);

            CREATE TABLE IF NOT EXISTS runtime_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS typing_settle (
                conv_key TEXT PRIMARY KEY,
                preview_norm TEXT NOT NULL,
                last_changed_at TEXT NOT NULL
            );
            """
        )
        existing_cols = {
            str(r["name"])
            for r in self._conn.execute("PRAGMA table_info(conversations)").fetchall()
        }
        for col_name, col_ddl in (
            ("followup_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_out_at", "TEXT"),
            ("last_followup_at", "TEXT"),
            ("last_handled_preview", "TEXT"),
            ("standby_until", "TEXT"),
            ("tutorial_video_shared_at", "TEXT"),
            ("tutorial_video_url", "TEXT"),
        ):
            if col_name not in existing_cols:
                self._conn.execute(f"ALTER TABLE conversations ADD COLUMN {col_name} {col_ddl}")
        self._conn.commit()

    def get_conversation(
        self,
        *,
        user_handle: str | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any] | None:
        if user_handle:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE user_handle = ?",
                (user_handle.strip(),),
            ).fetchone()
            if row is not None:
                return dict(row)
        if external_id:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE external_id = ?",
                (external_id.strip(),),
            ).fetchone()
            if row is not None:
                return dict(row)
        return None

    def upsert_conversation(
        self,
        user_handle: str,
        *,
        external_id: str | None = None,
        source_comment_id: str | None = None,
        intent: str | None = None,
        broker: str | None = None,
        stage: str = "commented",
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        if stage not in _STAGE_RANK:
            raise ValueError(f"Unknown funnel stage: {stage!r}. Expected one of {FUNNEL_STAGES}")
        handle = user_handle.strip()
        if not handle:
            raise ValueError("user_handle must be non-empty")
        ts = now_iso or utc_now_iso()

        existing = self.get_conversation(user_handle=handle)
        if existing is None:
            self._conn.execute(
                """
                INSERT INTO conversations (
                    user_handle, external_id, source_comment_id,
                    intent, broker, stage, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    handle,
                    external_id,
                    source_comment_id,
                    intent,
                    broker,
                    stage,
                    ts,
                    ts,
                ),
            )
            self._conn.commit()
            result = self.get_conversation(user_handle=handle)
            assert result is not None
            return result

        # Advance stage monotonically (never regress).
        current_rank = _STAGE_RANK.get(existing["stage"], 0)
        next_stage = stage if _STAGE_RANK[stage] > current_rank else existing["stage"]

        self._conn.execute(
            """
            UPDATE conversations
            SET external_id = COALESCE(?, external_id),
                source_comment_id = COALESCE(?, source_comment_id),
                intent = COALESCE(?, intent),
                broker = COALESCE(?, broker),
                stage = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                external_id,
                source_comment_id,
                intent,
                broker,
                next_stage,
                ts,
                existing["id"],
            ),
        )
        self._conn.commit()
        result = self.get_conversation(user_handle=handle)
        assert result is not None
        return result

    def advance_stage(self, user_handle: str, stage: str, *, now_iso: str | None = None) -> dict[str, Any]:
        if stage not in _STAGE_RANK:
            raise ValueError(f"Unknown funnel stage: {stage!r}")
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None:
            raise KeyError(f"Conversation not found for user_handle={user_handle!r}")
        current_rank = _STAGE_RANK.get(conv["stage"], 0)
        if _STAGE_RANK[stage] > current_rank:
            ts = now_iso or utc_now_iso()
            self._conn.execute(
                "UPDATE conversations SET stage = ?, updated_at = ? WHERE id = ?",
                (stage, ts, conv["id"]),
            )
            self._conn.commit()
        updated = self.get_conversation(user_handle=user_handle)
        assert updated is not None
        return updated

    def set_broker(
        self,
        user_handle: str,
        broker: str | None,
        *,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly set (or clear to None) a conversation's broker label (used by backfill)."""
        norm = None if broker is None else (str(broker).strip().lower() or None)
        if norm is not None and norm not in ("xm", "exness"):
            raise ValueError(f"Unsupported broker label: {broker!r}")
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None:
            raise KeyError(f"Conversation not found for user_handle={user_handle!r}")
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            "UPDATE conversations SET broker = ?, updated_at = ? WHERE id = ?",
            (norm, ts, conv["id"]),
        )
        self._conn.commit()
        updated = self.get_conversation(user_handle=user_handle)
        assert updated is not None
        return updated

    def mark_user_message_window(
        self,
        user_handle: str,
        *,
        msg_ts: str | None = None,
    ) -> dict[str, Any]:
        """Reset TikTok's 48-hour / 10-message response window on an incoming user DM."""
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None:
            raise KeyError(f"Conversation not found for user_handle={user_handle!r}")
        dt = parse_utc_iso(msg_ts) or utc_now()
        ts_iso = dt.isoformat(timespec="seconds").replace("+00:00", "Z")
        expires_iso = (
            (dt + timedelta(hours=TIKTOK_WINDOW_HOURS))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
        self._conn.execute(
            """
            UPDATE conversations
            SET last_user_msg_at = ?,
                window_expires_at = ?,
                outbound_in_window = 0,
                updated_at = ?
            WHERE id = ?
            """,
            (ts_iso, expires_iso, ts_iso, conv["id"]),
        )
        self._conn.commit()
        updated = self.get_conversation(user_handle=user_handle)
        assert updated is not None
        return updated

    def increment_outbound_in_window(self, user_handle: str, *, now_iso: str | None = None) -> None:
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None:
            return
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            """
            UPDATE conversations
            SET outbound_in_window = outbound_in_window + 1,
                updated_at = ?
            WHERE id = ?
            """,
            (ts, conv["id"]),
        )
        self._conn.commit()

    def is_window_active(self, conv: dict[str, Any], *, now: datetime | None = None) -> bool:
        """Return True iff the TikTok 48h window is open and under the 10-message cap."""
        expires = parse_utc_iso(conv.get("window_expires_at"))
        if expires is None:
            return False
        ref_now = now or utc_now()
        if ref_now >= expires:
            return False
        outbound = int(conv.get("outbound_in_window") or 0)
        return outbound < TIKTOK_WINDOW_MAX_OUTBOUND

    def has_offense_first_message(self, user_handle: str, intent: str) -> bool:
        """True when a first DM really went out (or is in flight) for this person and intent.

        `status = 'dry_run'` rows do not count: re-running a dry run must plan the same people again,
        and only a real send may consume the one shot.
        """
        row = self._conn.execute(
            """
            SELECT 1 FROM messages
            WHERE user_handle = ?
              AND intent = ?
              AND mode = 'offense'
              AND first_message = 1
              AND status != 'dry_run'
            LIMIT 1
            """,
            (user_handle.strip(), intent.strip()),
        ).fetchone()
        return row is not None

    def has_external_id(self, external_id: str | None) -> bool:
        """True when this platform message id is already in the ledger (a webhook replay)."""
        if not external_id:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM messages WHERE external_id = ? LIMIT 1",
            (external_id.strip(),),
        ).fetchone()
        return row is not None

    def mark_needs_human(self, user_handle: str, reason: str, *, now_iso: str | None = None) -> dict[str, Any]:
        """Flag a conversation for a person: an image/sticker/long or ambiguous message.

        The bot then replies nothing (CTO-FEEDBACK, CEO 2026-12-17) and the cli report lists it.
        """
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None:
            raise KeyError(f"Conversation not found for user_handle={user_handle!r}")
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            "UPDATE conversations SET needs_human = 1, needs_human_reason = ?, standby_until = NULL, updated_at = ? WHERE id = ?",
            (reason.strip()[:200], ts, conv["id"]),
        )
        self._conn.commit()
        updated = self.get_conversation(user_handle=user_handle)
        assert updated is not None
        return updated

    def clear_needs_human(self, user_handle: str, *, now_iso: str | None = None) -> None:
        """Clear `needs_human = 0` once an operator/admin has manually answered the thread."""
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None or int(conv.get("needs_human") or 0) == 0:
            return
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            "UPDATE conversations SET needs_human = 0, needs_human_reason = NULL, updated_at = ? WHERE id = ?",
            (ts, conv["id"]),
        )
        self._conn.commit()

    def check_typing_settled(
        self,
        conv_key: str,
        preview_norm: str,
        *,
        settle_seconds: float,
        now: datetime | None = None,
    ) -> tuple[bool, float]:
        """Quiet Typing-Settle Debounce (CEO UX Rule 2026-12-19):
        Wait until `preview_norm` remains unchanged for `>= settle_seconds` (75s) before opening & replying."""
        ckey = (conv_key or "").strip()
        pnorm = (preview_norm or "").strip()
        if settle_seconds <= 0 or not ckey or not pnorm:
            return True, 0.0
        ref = (now or utc_now()).astimezone(timezone.utc)
        ref_iso = ref.isoformat(timespec="seconds").replace("+00:00", "Z")
        row = self._conn.execute(
            "SELECT preview_norm, last_changed_at FROM typing_settle WHERE conv_key = ?",
            (ckey,),
        ).fetchone()
        if row is None or str(row["preview_norm"]) != pnorm:
            self._conn.execute(
                """
                INSERT INTO typing_settle(conv_key, preview_norm, last_changed_at)
                VALUES (?, ?, ?)
                ON CONFLICT(conv_key) DO UPDATE SET
                    preview_norm = excluded.preview_norm,
                    last_changed_at = excluded.last_changed_at
                """,
                (ckey, pnorm, ref_iso),
            )
            self._conn.commit()
            return False, float(settle_seconds)

        changed_dt = parse_utc_iso(str(row["last_changed_at"]))
        if changed_dt is None:
            self._conn.execute("DELETE FROM typing_settle WHERE conv_key = ?", (ckey,))
            self._conn.commit()
            return True, 0.0
        elapsed = (ref - changed_dt).total_seconds()
        if elapsed >= float(settle_seconds):
            self._conn.execute("DELETE FROM typing_settle WHERE conv_key = ?", (ckey,))
            self._conn.commit()
            return True, 0.0
        return False, max(0.0, float(settle_seconds) - elapsed)

    def count_pending_typing_settle(
        self,
        *,
        max_age_s: float = 600.0,
        now: datetime | None = None,
    ) -> int:
        ref = (now or utc_now()).astimezone(timezone.utc)
        cutoff_iso = (ref - timedelta(seconds=max(60.0, float(max_age_s)))).isoformat(timespec="seconds").replace("+00:00", "Z")
        row = self._conn.execute(
            "SELECT COUNT(*) FROM typing_settle WHERE last_changed_at >= ?",
            (cutoff_iso,),
        ).fetchone()
        return int(row[0]) if row else 0

    def count_outbound_since(self, since_iso: str, *, mode: str | None = None) -> int:
        """Outbound messages since `since_iso` (UTC ISO), for the per-hour / per-day pacing caps."""
        sql = "SELECT COUNT(*) FROM messages WHERE direction = 'out' AND ts >= ? AND status != 'dry_run'"
        params: list[Any] = [since_iso]
        if mode:
            sql += " AND mode = ?"
            params.append(mode)
        row = self._conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    def count_replies_since(self, since_iso: str) -> int:
        """Like count_outbound_since, but the bubbles of one reply (same chat, within 60 s) count once."""
        row = self._conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT ts, LAG(ts) OVER (PARTITION BY conversation_id ORDER BY ts, id) AS prev
                FROM messages WHERE direction = 'out' AND ts >= ? AND status != 'dry_run'
            ) WHERE prev IS NULL OR (julianday(ts) - julianday(prev)) * 86400 > 60
            """,
            (since_iso,),
        ).fetchone()
        return int(row[0]) if row else 0

    def last_outbound_at(self, *, mode: str | None = None) -> str | None:
        """The timestamp of the newest outbound message, or None. The min-gap rule reads this."""
        sql = "SELECT MAX(ts) FROM messages WHERE direction = 'out' AND status != 'dry_run'"
        params: list[Any] = []
        if mode:
            sql += " AND mode = ?"
            params.append(mode)
        row = self._conn.execute(sql, params).fetchone()
        return str(row[0]) if row and row[0] else None

    def sent_offense_handles(self) -> set[str]:
        """Handles whose first DM really went out (dry-run rows excluded)."""
        rows = self._conn.execute(
            "SELECT DISTINCT user_handle FROM messages "
            "WHERE mode = 'offense' AND first_message = 1 AND status != 'dry_run'"
        ).fetchall()
        return {str(r["user_handle"]) for r in rows}

    def record_message(
        self,
        *,
        conversation_id: int,
        user_handle: str,
        direction: str,
        mode: str,
        text: str,
        status: str,
        first_message: bool = False,
        intent: str | None = None,
        source_comment_id: str | None = None,
        ts: str | None = None,
        channel: str = "tiktok",
        external_id: str | None = None,
        error: str | None = None,
    ) -> int:
        """Insert a message row; raises sqlite3.IntegrityError on duplicate offense first_message."""
        if direction not in ("in", "out"):
            raise ValueError(f"direction must be 'in' or 'out', got {direction!r}")
        if mode not in ("defense", "offense"):
            raise ValueError(f"mode must be 'defense' or 'offense', got {mode!r}")
        msg_ts = ts or utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO messages (
                conversation_id, user_handle, source_comment_id, direction, mode,
                first_message, intent, text, ts, channel,
                external_id, status, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                conversation_id,
                user_handle.strip(),
                source_comment_id,
                direction,
                mode,
                1 if first_message else 0,
                intent,
                text,
                msg_ts,
                channel,
                external_id,
                status,
                error,
            ),
        )
        if status != "dry_run":
            if direction == "in":
                self._conn.execute(
                    "UPDATE conversations SET followup_count = 0, last_user_msg_at = ?, updated_at = ? WHERE id = ?",
                    (msg_ts, msg_ts, conversation_id),
                )
            elif direction == "out":
                self._conn.execute(
                    "UPDATE conversations SET last_out_at = ?, updated_at = ? WHERE id = ?",
                    (msg_ts, msg_ts, conversation_id),
                )
        self._conn.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)

    def reset_followup(self, user_handle: str, *, now_iso: str | None = None) -> None:
        """Reset `followup_count = 0` immediately whenever an inbound customer reply is observed."""
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None:
            return
        if int(conv.get("followup_count") or 0) == 0:
            return
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            "UPDATE conversations SET followup_count = 0, updated_at = ? WHERE id = ?",
            (ts, conv["id"]),
        )
        self._conn.commit()

    def record_followup(self, user_handle: str, *, now_iso: str | None = None) -> dict[str, Any]:
        """Increment `followup_count` (1 -> +24h sent, 2 -> +47h final sent) and stamp `last_followup_at`."""
        conv = self.get_conversation(user_handle=user_handle)
        if conv is None:
            raise KeyError(f"Conversation not found for user_handle={user_handle!r}")
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            """
            UPDATE conversations
            SET followup_count = COALESCE(followup_count, 0) + 1,
                last_followup_at = ?,
                last_out_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (ts, ts, ts, conv["id"]),
        )
        self._conn.commit()
        updated = self.get_conversation(user_handle=user_handle)
        assert updated is not None
        return updated

    def has_shared_tutorial_video(
        self,
        user_handle: str,
        *,
        external_id: str | None = None,
    ) -> bool:
        """True if a tutorial TikTok video card was already shared into this conversation."""
        conv = self.get_conversation(user_handle=user_handle, external_id=external_id)
        if conv is None:
            return False
        return bool(str(conv.get("tutorial_video_shared_at") or "").strip())

    def record_tutorial_video_shared(
        self,
        user_handle: str,
        video_url: str,
        *,
        external_id: str | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Stamp `tutorial_video_shared_at` and `tutorial_video_url` so a clip is never shared twice."""
        ts = now_iso or utc_now_iso()
        conv = self.get_conversation(user_handle=user_handle, external_id=external_id)
        if conv is None:
            conv = self.upsert_conversation(
                user_handle,
                external_id=external_id,
                stage="replied",
                now_iso=ts,
            )
        self._conn.execute(
            """
            UPDATE conversations
            SET tutorial_video_shared_at = ?,
                tutorial_video_url = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (ts, str(video_url or "").strip()[:300], ts, conv["id"]),
        )
        self._conn.commit()
        updated = self.get_conversation(user_handle=conv["user_handle"])
        assert updated is not None
        return updated

    def get_meta(self, key: str) -> str:
        row = self._conn.execute("SELECT value FROM runtime_meta WHERE key = ?", (key,)).fetchone()
        return "" if row is None else str(row["value"] or "")

    def set_meta(self, key: str, value: str) -> None:
        """Store one runtime value; an empty value removes the key."""
        if value:
            self._conn.execute(
                "INSERT INTO runtime_meta (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, value, utc_now_iso()),
            )
        else:
            self._conn.execute("DELETE FROM runtime_meta WHERE key = ?", (key,))
        self._conn.commit()

    def list_followup_candidates(self) -> list[dict[str, Any]]:
        """Open conversations eligible for a +24h or +47h follow-up check (< 2 follow-ups, not done/escalated)."""
        rows = self._conn.execute(
            """
            SELECT * FROM conversations
            WHERE needs_human = 0
              AND stage != 'done'
              AND COALESCE(followup_count, 0) < 2
            ORDER BY updated_at ASC, id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def list_conversations(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM conversations ORDER BY updated_at DESC, id DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_messages(self, *, conversation_id: int | None = None) -> list[dict[str, Any]]:
        if conversation_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY ts ASC, id ASC",
                (conversation_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM messages ORDER BY ts ASC, id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation_and_recent_messages(
        self,
        *,
        external_id: str | None = None,
        user_handle: str | None = None,
        limit: int = 5,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Look up a conversation (by `external_id` first when given, then `user_handle`) together
        with its newest non-`dry_run` message rows (newest-first, up to `limit`)."""
        conv: dict[str, Any] | None = None
        if external_id and external_id.strip():
            conv = self.get_conversation(external_id=external_id.strip())
        if conv is None and user_handle and user_handle.strip():
            conv = self.get_conversation(user_handle=user_handle.strip())
        if conv is None:
            return None, []
        rows = self._conn.execute(
            """
            SELECT * FROM messages
            WHERE conversation_id = ?
              AND status != 'dry_run'
            ORDER BY id DESC
            LIMIT ?
            """,
            (conv["id"], max(1, int(limit))),
        ).fetchall()
        return conv, [dict(r) for r in rows]

    def update_last_handled_preview(
        self,
        user_handle: str,
        preview: str,
        *,
        external_id: str | None = None,
        now_iso: str | None = None,
    ) -> None:
        """Record the normalized/raw latest handled message or sidebar preview on `conversations` so
        `defense --inbox` does not re-open an already-escalated `needs_human` thread on every tick."""
        conv = None
        if user_handle and user_handle.strip():
            conv = self.get_conversation(user_handle=user_handle.strip())
        if conv is None and external_id and external_id.strip():
            conv = self.get_conversation(external_id=external_id.strip())
        if conv is None:
            return
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            """
            UPDATE conversations
            SET last_handled_preview = ?,
                external_id = COALESCE(?, external_id),
                updated_at = ?
            WHERE id = ?
            """,
            (str(preview or "").strip()[:300], external_id or None, ts, conv["id"]),
        )
        self._conn.commit()

    def has_escalation(
        self,
        *,
        inbound_key: str,
        conv_key: str | None = None,
        user_handle: str | None = None,
        external_id: str | None = None,
        mode: str = "live",
    ) -> bool:
        """True if this exact `(conversation, inbound_key)` was already escalated in `mode`."""
        ikey = (inbound_key or "").strip()
        if not ikey:
            return False
        ckey = (conv_key or "").strip()
        uhandle = (user_handle or "").strip()
        extid = (external_id or "").strip()
        row = self._conn.execute(
            """
            SELECT 1 FROM escalations
            WHERE inbound_key = ?
              AND mode = ?
              AND (
                  (? != '' AND conv_key = ?)
                  OR (? != '' AND user_handle = ?)
                  OR (? != '' AND external_id = ?)
              )
            LIMIT 1
            """,
            (ikey, mode, ckey, ckey, uhandle, uhandle, extid, extid),
        ).fetchone()
        return row is not None

    def record_escalation(
        self,
        *,
        conv_key: str,
        user_handle: str,
        inbound_key: str,
        stage: str,
        reason: str,
        mode: str = "live",
        external_id: str | None = None,
        coo_recipient: str | None = None,
        screenshot_path: str | None = None,
        delivered: bool = False,
        delivery_detail: str | None = None,
        created_at: str | None = None,
    ) -> int:
        """Idempotently record an escalation row (`INSERT OR IGNORE`) so repeated ticks never spam COS."""
        if mode not in ("live", "dry_run"):
            raise ValueError(f"mode must be 'live' or 'dry_run', got {mode!r}")
        ts = created_at or utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO escalations (
                conv_key, user_handle, external_id, inbound_key,
                stage, reason, mode, coo_recipient, screenshot_path,
                delivered, delivery_detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                conv_key.strip(),
                user_handle.strip(),
                (external_id or "").strip() or None,
                inbound_key.strip(),
                stage.strip(),
                reason.strip()[:200],
                mode,
                (coo_recipient or "").strip() or None,
                (screenshot_path or "").strip() or None,
                1 if delivered else 0,
                (delivery_detail or "").strip()[:500] or None,
                ts,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid or 0)

    def list_escalations(self, *, mode: str | None = None) -> list[dict[str, Any]]:
        if mode:
            rows = self._conn.execute(
                "SELECT * FROM escalations WHERE mode = ? ORDER BY id ASC",
                (mode,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM escalations ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def _ensure_standby_started_col(self) -> None:
        try:
            self._conn.execute("ALTER TABLE conversations ADD COLUMN standby_started_at TEXT")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass

    def mark_standby(
        self,
        user_handle: str,
        *,
        external_id: str | None = None,
        duration_s: int = 900,
        hard_cap_s: int = 3600,
        now: datetime | None = None,
    ) -> str:
        """Stamp `standby_until = min(now + duration_s [15m], started_at + hard_cap_s [60m])` for Gear-2 active holdtime."""
        self._ensure_standby_started_col()
        ref = (now or utc_now()).astimezone(timezone.utc)
        now_iso = ref.isoformat(timespec="seconds").replace("+00:00", "Z")
        conv = self.get_conversation(user_handle=user_handle, external_id=external_id)
        if conv is None:
            conv = self.upsert_conversation(user_handle, external_id=external_id, stage="replied", now_iso=now_iso)

        eff_started = ref
        prev_until_dt = parse_utc_iso(str(conv.get("standby_until") or ""))
        prev_started_dt = parse_utc_iso(str(conv.get("standby_started_at") or ""))
        if prev_until_dt is not None and prev_until_dt > ref and prev_started_dt is not None:
            eff_started = prev_started_dt

        sliding_dt = ref + timedelta(seconds=max(0, int(duration_s)))
        capped_dt = eff_started + timedelta(seconds=max(int(duration_s), int(hard_cap_s)))
        until_dt = min(sliding_dt, capped_dt)
        if until_dt < ref:
            until_dt = ref
        until_iso = until_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
        started_iso = eff_started.isoformat(timespec="seconds").replace("+00:00", "Z")

        self._conn.execute(
            "UPDATE conversations SET standby_until = ?, standby_started_at = ?, updated_at = ? WHERE id = ?",
            (until_iso, started_iso, now_iso, conv["id"]),
        )
        self._conn.commit()
        return until_iso

    def clear_standby(
        self,
        user_handle: str,
        *,
        external_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Immediately exit Gear-2 active standby upon closing completion or escalation."""
        self._ensure_standby_started_col()
        conv = self.get_conversation(user_handle=user_handle, external_id=external_id)
        if conv is None:
            return
        now_iso = (now or utc_now()).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        self._conn.execute(
            "UPDATE conversations SET standby_until = NULL, standby_started_at = NULL, updated_at = ? WHERE id = ?",
            (now_iso, conv["id"]),
        )
        self._conn.commit()

    def list_active_standby(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """Return conversations whose Gear-2 `standby_until` holdtime is still active."""
        ref_iso = (now or utc_now()).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        rows = self._conn.execute(
            """
            SELECT * FROM conversations
            WHERE standby_until IS NOT NULL AND standby_until > ?
            ORDER BY standby_until DESC, id ASC
            """,
            (ref_iso,),
        ).fetchall()
        return [dict(r) for r in rows]

    def has_lifetime_cold_dm_or_history(self, user_handle: str) -> tuple[bool, str]:
        """True if `user_handle` (case-insensitive) has EVER received a cold DM, already has DM
        message/conversation history in `bl_dm.sqlite3`, or was permanently skipped due to DM privacy."""
        raw = str(user_handle or "").strip().lstrip("@").strip()
        norm = raw.casefold()
        if not norm:
            return True, "empty_handle"
        attempt = self._conn.execute(
            """
            SELECT status, reason FROM offense_attempts
            WHERE user_handle_norm = ?
              AND status IN ('sent', 'already_has_history', 'dm_privacy_blocked')
            LIMIT 1
            """,
            (norm,),
        ).fetchone()
        if attempt is not None:
            st = str(attempt["status"])
            return True, st if st in ("already_has_history", "dm_privacy_blocked") else "already_cold_dm_sent"
        msg = self._conn.execute(
            """
            SELECT mode, direction FROM messages
            WHERE LOWER(user_handle) = ?
              AND status != 'dry_run'
            ORDER BY id ASC
            LIMIT 1
            """,
            (norm,),
        ).fetchone()
        if msg is not None:
            if str(msg["mode"]) == "offense":
                return True, "already_cold_dm_sent"
            return True, "already_has_history"
        conv = self._conn.execute(
            """
            SELECT stage FROM conversations
            WHERE LOWER(user_handle) = ?
              AND stage != 'commented'
            LIMIT 1
            """,
            (norm,),
        ).fetchone()
        if conv is not None:
            st = str(conv["stage"])
            return True, "already_cold_dm_sent" if st == "dm_first_sent" else "already_has_history"
        return False, ""

    def record_offense_attempt(
        self,
        user_handle: str,
        *,
        status: str,
        reason: str = "",
        source_comment_id: str | None = None,
        context: str | None = None,
        intent: str | None = None,
        opener_text: str | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Persist a lifetime cold-DM outcome (`sent`, `already_has_history`, `dm_privacy_blocked`, `failed`)."""
        if status not in ("sent", "already_has_history", "dm_privacy_blocked", "failed"):
            raise ValueError(f"Unsupported offense_attempt status: {status!r}")
        raw = str(user_handle or "").strip().lstrip("@").strip()
        norm = raw.casefold()
        if not norm:
            raise ValueError("user_handle must be non-empty")
        ts = now_iso or utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO offense_attempts (
                user_handle_norm, user_handle, source_comment_id, context,
                intent, status, reason, opener_text, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_handle_norm) DO UPDATE SET
                user_handle = excluded.user_handle,
                source_comment_id = COALESCE(excluded.source_comment_id, offense_attempts.source_comment_id),
                context = COALESCE(excluded.context, offense_attempts.context),
                intent = COALESCE(excluded.intent, offense_attempts.intent),
                status = CASE
                    WHEN offense_attempts.status = 'sent' THEN 'sent'
                    ELSE excluded.status
                END,
                reason = excluded.reason,
                opener_text = COALESCE(excluded.opener_text, offense_attempts.opener_text),
                updated_at = excluded.updated_at
            """,
            (
                norm,
                raw,
                (source_comment_id or "").strip() or None,
                (context or "").strip() or None,
                (intent or "").strip() or None,
                status,
                str(reason or "").strip()[:300] or None,
                (opener_text or "").strip() or None,
                ts,
                ts,
            ),
        )
        self._conn.commit()
        got = self.get_offense_attempt(raw)
        assert got is not None
        return got

    def get_offense_attempt(self, user_handle: str) -> dict[str, Any] | None:
        norm = str(user_handle or "").strip().lstrip("@").strip().casefold()
        if not norm:
            return None
        row = self._conn.execute(
            "SELECT * FROM offense_attempts WHERE user_handle_norm = ? LIMIT 1",
            (norm,),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_offense_attempts(self, *, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            rows = self._conn.execute(
                "SELECT * FROM offense_attempts WHERE status = ? ORDER BY id ASC",
                (status,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM offense_attempts ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def recent_offense_openers(self, *, limit: int = 30) -> list[str]:
        """Newest non-dry-run offense openers for `< 0.85` similarity enforcement."""
        rows = self._conn.execute(
            """
            SELECT text FROM messages
            WHERE mode = 'offense'
              AND direction = 'out'
              AND first_message = 1
              AND status != 'dry_run'
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        out = [str(r["text"]) for r in rows if str(r["text"] or "").strip()]
        att_rows = self._conn.execute(
            """
            SELECT opener_text FROM offense_attempts
            WHERE status = 'sent' AND opener_text IS NOT NULL AND opener_text != ''
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        for r in att_rows:
            txt = str(r["opener_text"] or "").strip()
            if txt and txt not in out:
                out.append(txt)
        return out[: max(1, int(limit))]

    def trip_offense_circuit_breaker(
        self,
        reason: str,
        *,
        hours: float = 24.0,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Trip a persistent 24-hour Offense DM circuit breaker on rate-limit, red (!), or CAPTCHA."""
        ref = (now or utc_now()).astimezone(timezone.utc)
        tripped_iso = ref.isoformat(timespec="seconds").replace("+00:00", "Z")
        until_dt = ref + timedelta(hours=max(0.1, float(hours)))
        until_iso = until_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
        payload = {
            "active": True,
            "reason": str(reason or "unknown").strip()[:300],
            "tripped_at": tripped_iso,
            "paused_until": until_iso,
            "hours": float(hours),
        }
        self._conn.execute(
            """
            INSERT INTO runtime_meta (key, value, updated_at)
            VALUES ('offense_circuit_breaker', ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (json.dumps(payload, ensure_ascii=False), tripped_iso),
        )
        self._conn.commit()
        return {**payload, "remaining_s": round((until_dt - ref).total_seconds(), 1)}

    def clear_offense_circuit_breaker(self) -> None:
        self._conn.execute("DELETE FROM runtime_meta WHERE key = 'offense_circuit_breaker'")
        self._conn.commit()

    def get_offense_circuit_breaker(self, *, now: datetime | None = None) -> dict[str, Any] | None:
        """Return active circuit breaker dict if `paused_until > now`, else None."""
        row = self._conn.execute(
            "SELECT value FROM runtime_meta WHERE key = 'offense_circuit_breaker' LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(str(row["value"] or "{}"))
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        until_dt = parse_utc_iso(data.get("paused_until"))
        if until_dt is None:
            return None
        ref = (now or utc_now()).astimezone(timezone.utc)
        if ref >= until_dt:
            return None
        return {
            **data,
            "active": True,
            "remaining_s": round((until_dt - ref).total_seconds(), 1),
        }

    def build_report(self, *, viewer_config: Path | None = None) -> dict[str, Any]:
        """Build a structured JSON report for AI analysis and drop-off tracking."""
        from lib import dm_test_account as dta

        excluded_viewer, _viewer_warn = dta.load_excluded_test_viewer(viewer_config, warn=True)
        conversations = [
            c for c in self.list_conversations()
            if not dta.is_excluded_test_account(
                c.get("user_handle"),
                c.get("created_at"),
                excluded_handle=excluded_viewer,
            )
        ]
        stage_counts = {stage: 0 for stage in FUNNEL_STAGES}
        for conv in conversations:
            st = conv.get("stage", "commented")
            stage_counts[st] = stage_counts.get(st, 0) + 1

        first_rows = self._conn.execute(
            """
            SELECT user_handle, source_comment_id, intent, text, ts, channel,
                   mode, external_id, status, error
            FROM messages
            WHERE first_message = 1
            ORDER BY ts ASC, id ASC
            """
        ).fetchall()
        first_messages = [
            dict(r) for r in first_rows
            if not dta.is_excluded_test_account(
                r["user_handle"],
                r["ts"],
                excluded_handle=excluded_viewer,
            )
        ]

        open_no_reply = [
            {
                "user_handle": c["user_handle"],
                "stage": c["stage"],
                "intent": c["intent"],
                "broker": c["broker"],
                "source_comment_id": c["source_comment_id"],
                "updated_at": c["updated_at"],
            }
            for c in conversations
            if c["stage"] in ("commented", "dm_first_sent") and not c.get("needs_human")
        ]

        # The CEO's rule (CTO-FEEDBACK 2026-12-17): anything the bot must not guess at is listed here,
        # with the reason, so a person picks it up instead of the bot answering.
        needs_human = [
            {
                "user_handle": c["user_handle"],
                "stage": c["stage"],
                "intent": c["intent"],
                "reason": c["needs_human_reason"],
                "source_comment_id": c["source_comment_id"],
                "last_user_msg_at": c["last_user_msg_at"],
                "updated_at": c["updated_at"],
            }
            for c in conversations
            if c.get("needs_human")
        ]

        return {
            "generated_at": utc_now_iso(),
            "state_dir": str(self.state_dir),
            "summary": {
                "total_conversations": len(conversations),
                "total_first_messages": len(first_messages),
                "open_no_reply_count": len(open_no_reply),
                "needs_human_count": len(needs_human),
                "by_stage": stage_counts,
            },
            "conversations": conversations,
            "first_messages": first_messages,
            "open_no_reply": open_no_reply,
            "needs_human": needs_human,
        }
