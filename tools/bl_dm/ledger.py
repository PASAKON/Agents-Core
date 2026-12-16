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

    def __init__(self, state_dir: str | Path = DEFAULT_STATE_DIR) -> None:
        self.state_dir = validate_state_dir(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / LEDGER_FILENAME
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
                sendpulse_contact_id TEXT,
                bot_id TEXT,
                source_comment_id TEXT,
                intent TEXT,
                broker TEXT,
                stage TEXT NOT NULL DEFAULT 'commented',
                last_user_msg_at TEXT,
                window_expires_at TEXT,
                outbound_in_window INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_conversations_contact_id
                ON conversations(sendpulse_contact_id);

            CREATE INDEX IF NOT EXISTS idx_conversations_stage
                ON conversations(stage);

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
                sendpulse_contact_id TEXT,
                sendpulse_message_id TEXT,
                status TEXT NOT NULL,
                error TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_messages_conv
                ON messages(conversation_id, ts);

            CREATE INDEX IF NOT EXISTS idx_messages_first
                ON messages(first_message, mode, ts);

            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_offense_first_unique
                ON messages(user_handle, intent)
                WHERE mode = 'offense' AND first_message = 1;
            """
        )
        self._conn.commit()

    def get_conversation(
        self,
        *,
        user_handle: str | None = None,
        sendpulse_contact_id: str | None = None,
    ) -> dict[str, Any] | None:
        if user_handle:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE user_handle = ?",
                (user_handle.strip(),),
            ).fetchone()
            if row is not None:
                return dict(row)
        if sendpulse_contact_id:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE sendpulse_contact_id = ?",
                (sendpulse_contact_id.strip(),),
            ).fetchone()
            if row is not None:
                return dict(row)
        return None

    def upsert_conversation(
        self,
        user_handle: str,
        *,
        sendpulse_contact_id: str | None = None,
        bot_id: str | None = None,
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
                    user_handle, sendpulse_contact_id, bot_id, source_comment_id,
                    intent, broker, stage, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    handle,
                    sendpulse_contact_id,
                    bot_id,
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
            SET sendpulse_contact_id = COALESCE(?, sendpulse_contact_id),
                bot_id = COALESCE(?, bot_id),
                source_comment_id = COALESCE(?, source_comment_id),
                intent = COALESCE(?, intent),
                broker = COALESCE(?, broker),
                stage = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                sendpulse_contact_id,
                bot_id,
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
        row = self._conn.execute(
            """
            SELECT 1 FROM messages
            WHERE user_handle = ?
              AND intent = ?
              AND mode = 'offense'
              AND first_message = 1
            LIMIT 1
            """,
            (user_handle.strip(), intent.strip()),
        ).fetchone()
        return row is not None

    def has_sendpulse_message_id(self, sendpulse_message_id: str | None) -> bool:
        if not sendpulse_message_id:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM messages WHERE sendpulse_message_id = ? LIMIT 1",
            (sendpulse_message_id.strip(),),
        ).fetchone()
        return row is not None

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
        sendpulse_contact_id: str | None = None,
        sendpulse_message_id: str | None = None,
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
                sendpulse_contact_id, sendpulse_message_id, status, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                sendpulse_contact_id,
                sendpulse_message_id,
                status,
                error,
            ),
        )
        self._conn.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)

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

    def build_report(self) -> dict[str, Any]:
        """Build a structured JSON report for AI analysis and drop-off tracking."""
        conversations = self.list_conversations()
        stage_counts = {stage: 0 for stage in FUNNEL_STAGES}
        for conv in conversations:
            st = conv.get("stage", "commented")
            stage_counts[st] = stage_counts.get(st, 0) + 1

        first_rows = self._conn.execute(
            """
            SELECT user_handle, source_comment_id, intent, text, ts, channel,
                   mode, sendpulse_contact_id, sendpulse_message_id, status, error
            FROM messages
            WHERE first_message = 1
            ORDER BY ts ASC, id ASC
            """
        ).fetchall()
        first_messages = [dict(r) for r in first_rows]

        open_no_reply = [
            {
                "user_handle": c["user_handle"],
                "stage": c["stage"],
                "intent": c["intent"],
                "broker": c["broker"],
                "source_comment_id": c["source_comment_id"],
                "sendpulse_contact_id": c["sendpulse_contact_id"],
                "updated_at": c["updated_at"],
            }
            for c in conversations
            if c["stage"] in ("commented", "dm_first_sent")
        ]

        return {
            "generated_at": utc_now_iso(),
            "state_dir": str(self.state_dir),
            "summary": {
                "total_conversations": len(conversations),
                "total_first_messages": len(first_messages),
                "open_no_reply_count": len(open_no_reply),
                "by_stage": stage_counts,
            },
            "conversations": conversations,
            "first_messages": first_messages,
            "open_no_reply": open_no_reply,
        }
