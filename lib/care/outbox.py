"""care_outbox store (S1, docs/design/mooniex-care.md §2).

Portable SQL: runs on sqlite3 (tests) and, via the same statements with the
migration in `lib/care/care_outbox.pg.sql`, on the Postgres hub. The store
takes a DB-API connection with qmark params (sqlite3 style). No customer text
or token is ever written to logs by this module.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

STATES = ("queued", "sending", "sent", "deferred", "dropped", "failed", "fallback")
KINDS = ("care_reply", "important_announcement")
VIAS = ("api_reply", "oa_browser", "api_push")
DEFAULT_BASIC_ID = "@587kfqpt"
FOREIGN_ACCOUNT_REASON = "blocked_foreign_account_number"
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_ACCOUNT_NUMBER_RE = re.compile(r"(?<!\d)\d{6,}(?!\d)")


def published_partner_numbers() -> frozenset[str]:
    """Our own published partner IDs and official campaign numbers (always allowed in replies)."""
    nums: set[str] = {"1371559", "1371560", "111153708", "111155019"}
    try:
        from lib.care.channels import CARE_CHANNELS

        for prof in CARE_CHANNELS.values():
            for val in (prof.partner_config or {}).values():
                s = str(val or "")
                if s.lower().startswith("http"):
                    continue
                nums.update(_ACCOUNT_NUMBER_RE.findall(s))
    except Exception:  # noqa: BLE001
        pass
    return frozenset(nums)


def extract_account_numbers(text: str) -> set[str]:
    """Extract standalone 6+-digit numbers after stripping URLs (never flags link/video IDs)."""
    return set(_ACCOUNT_NUMBER_RE.findall(_URL_RE.sub(" ", str(text or ""))))


def _payload_texts(payload_json: str) -> list[str]:
    try:
        items = json.loads(payload_json or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    return [str(it.get("text") or "") for it in items if isinstance(it, dict) and it.get("type") == "text"]


def find_foreign_account_numbers(
    row: dict[str, Any],
    conn: Any,
    *,
    extra_allowed: set[str] | None = None,
) -> list[str]:
    """Return sorted 6+-digit numbers in `row`'s reply that do not belong to THIS customer.

    Allowed: our own published partner numbers, `extra_allowed`, and numbers occurring in
    `care_queue.text` for `row['recipient_id']`. Never trusts prior `care_outbox` rows.
    """
    reply_nums: set[str] = set()
    for t in _payload_texts(str(row.get("payload_json") or "")):
        reply_nums.update(extract_account_numbers(t))
    if not reply_nums:
        return []
    allowed: set[str] = set(published_partner_numbers())
    if extra_allowed:
        allowed.update(extra_allowed)
    cid = str(row.get("recipient_id") or "").strip()
    if cid and conn is not None:
        try:
            for (qtxt,) in conn.execute(
                "SELECT text FROM care_queue WHERE customer_id=?", (cid,)
            ).fetchall():
                allowed.update(extract_account_numbers(str(qtxt or "")))
        except Exception:  # noqa: BLE001 -- fail closed when care_queue is absent
            pass
    return sorted(reply_nums - allowed)

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS care_outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  channel_basic_id TEXT NOT NULL DEFAULT '@587kfqpt',
  recipient_id TEXT NOT NULL,
  recipient_display_name TEXT NOT NULL,
  message_kind TEXT NOT NULL CHECK (message_kind IN ('care_reply','important_announcement')),
  critical INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL,
  reply_token TEXT,
  reply_token_expires_at TEXT,
  state TEXT NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued','sending','sent','deferred','dropped','failed','fallback')),
  delivery_via TEXT CHECK (delivery_via IS NULL OR delivery_via IN ('api_reply','oa_browser','api_push')),
  attempt_count INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  sending_started_at TEXT,
  sent_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS care_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""

PG_MIGRATION_PATH = Path(__file__).with_name("care_outbox.pg.sql")


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def make_idempotency_key(channel_id: str, recipient_id: str, source_event_id: str, seq: str) -> str:
    raw = ":".join((channel_id, recipient_id, source_event_id, seq))
    return hashlib.sha256(raw.encode()).hexdigest()


class Outbox:
    def __init__(self, conn, clock=_now):
        self.conn = conn
        self.clock = clock

    def init_schema(self) -> None:
        self.conn.executescript(SQLITE_SCHEMA)
        self.conn.commit()

    def _ts(self) -> str:
        return _iso(self.clock())

    def enqueue(self, *, idempotency_key: str, recipient_id: str, recipient_display_name: str,
                message_kind: str, payload: Any, reply_token: Optional[str] = None,
                reply_token_expires_at: Optional[datetime] = None, critical: bool = False,
                channel_basic_id: str = DEFAULT_BASIC_ID, commit: bool = True) -> tuple[int, bool]:
        """Insert once per key; return (row_id, created).

        commit=False lets a trusted caller include this write in its own
        transaction; the caller must commit or roll back before sending.
        """
        if message_kind not in KINDS:
            raise ValueError("bad message_kind")
        ts = self._ts()
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO care_outbox (idempotency_key, channel_basic_id, recipient_id,"
            " recipient_display_name, message_kind, critical, payload_json, reply_token,"
            " reply_token_expires_at, state, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?, 'queued', ?, ?)",
            (idempotency_key, channel_basic_id, recipient_id, recipient_display_name,
             message_kind, 1 if critical else 0, json.dumps(payload), reply_token,
             _iso(reply_token_expires_at), ts, ts))
        created = cur.rowcount == 1
        if commit:
            self.conn.commit()
        row = self.conn.execute("SELECT id FROM care_outbox WHERE idempotency_key=?",
                                (idempotency_key,)).fetchone()
        return row[0], created

    def get(self, row_id: int) -> dict:
        cur = self.conn.execute("SELECT * FROM care_outbox WHERE id=?", (row_id,))
        cols = [c[0] for c in cur.description]
        r = cur.fetchone()
        if r is None:
            raise KeyError(row_id)
        return dict(zip(cols, r))

    def foreign_account_numbers(self, row_or_id: int | dict[str, Any]) -> list[str]:
        row = self.get(row_or_id) if isinstance(row_or_id, int) else row_or_id
        return find_foreign_account_numbers(row, self.conn)

    def claim_sending(self, row_id: int, via: str) -> bool:
        """Atomic queued/deferred/fallback -> sending. MUST run before any send."""
        if via not in VIAS:
            raise ValueError("bad via")
        ts = self._ts()
        allowed_states = ("queued", "deferred", "fallback") if via == "api_reply" else ("queued", "deferred")
        marks = ",".join("?" * len(allowed_states))
        cur = self.conn.execute(
            "UPDATE care_outbox SET state='sending', delivery_via=?, sending_started_at=?,"
            " attempt_count=attempt_count+1, updated_at=?"
            f" WHERE id=? AND state IN ({marks})", (via, ts, ts, row_id, *allowed_states))
        self.conn.commit()
        return cur.rowcount == 1

    def _finish(self, row_id: int, state: str, error: Optional[str], sent: bool = False,
                from_states=("sending",)) -> bool:
        ts = self._ts()
        marks = ",".join("?" * len(from_states))
        cur = self.conn.execute(
            f"UPDATE care_outbox SET state=?, last_error=?, sent_at=CASE WHEN ? THEN ? ELSE sent_at END,"
            f" updated_at=? WHERE id=? AND state IN ({marks})",
            (state, error, 1 if sent else 0, ts, ts, row_id, *from_states))
        self.conn.commit()
        return cur.rowcount == 1

    def mark_sent(self, row_id: int) -> bool:
        return self._finish(row_id, "sent", None, sent=True)

    def mark_failed(self, row_id: int, error: str) -> bool:
        return self._finish(row_id, "failed", error, from_states=("sending", "queued", "deferred"))

    def mark_deferred(self, row_id: int, error: str) -> bool:
        return self._finish(row_id, "deferred", error, from_states=("sending", "queued", "deferred"))

    def mark_dropped(self, row_id: int, error: str) -> bool:
        return self._finish(row_id, "dropped", error, from_states=("sending", "queued", "deferred"))

    def mark_fallback(self, row_id: int, error: str) -> bool:
        return self._finish(row_id, "fallback", error, from_states=("sending", "queued", "deferred"))

    def clear_reply_token(self, row_id: int) -> None:
        self.conn.execute("UPDATE care_outbox SET reply_token=NULL, updated_at=? WHERE id=?",
                          (self._ts(), row_id))
        self.conn.commit()

    def attach_reply_token(self, row_id: int, reply_token: str,
                           reply_token_expires_at: Optional[datetime] = None) -> bool:
        """Attach a fresh webhook replyToken to a queued/deferred/fallback row."""
        if not reply_token:
            raise ValueError("empty reply_token")
        ts = self._ts()
        cur = self.conn.execute(
            "UPDATE care_outbox SET reply_token=?, reply_token_expires_at=?, updated_at=?"
            " WHERE id=? AND state IN ('queued','deferred','fallback')",
            (reply_token, _iso(reply_token_expires_at), ts, row_id))
        self.conn.commit()
        return cur.rowcount == 1

    def count_browser_sends_since(self, cutoff: datetime) -> int:
        """Count oa_browser sends (sending or sent) whose timestamp is >= cutoff."""
        cutoff_utc = cutoff.astimezone(timezone.utc)
        rows = self.conn.execute(
            "SELECT COALESCE(sent_at, sending_started_at, updated_at)"
            " FROM care_outbox"
            " WHERE delivery_via='oa_browser' AND state IN ('sending','sent')"
        ).fetchall()
        count = 0
        for (ts_str,) in rows:
            if not ts_str:
                continue
            dt = datetime.fromisoformat(ts_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt.astimezone(timezone.utc) >= cutoff_utc:
                count += 1
        return count

    def stuck_sending(self) -> list[int]:
        """Rows left in `sending` after a crash: never auto-retried (design §2.3.3)."""
        return [r[0] for r in self.conn.execute(
            "SELECT id FROM care_outbox WHERE state='sending' ORDER BY id")]

    def pending(self) -> list[int]:
        return [r[0] for r in self.conn.execute(
            "SELECT id FROM care_outbox WHERE state IN ('queued','deferred') ORDER BY id")]

    # key/value flags (alert dedupe, monthly push halt)
    def get_flag(self, key: str) -> Optional[str]:
        r = self.conn.execute("SELECT value FROM care_state WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_flag(self, key: str, value: str) -> None:
        self.set_flags({key: value})

    def set_flags(self, flags: dict[str, str]) -> None:
        """Write several flags at once, with one shared timestamp."""
        ts = self._ts()
        self.conn.executemany(
            "INSERT INTO care_state (key,value,updated_at) VALUES (?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            [(key, value, ts) for key, value in flags.items()])
        self.conn.commit()

    def clear_flag(self, key: str) -> None:
        self.conn.execute("DELETE FROM care_state WHERE key=?", (key,))
        self.conn.commit()

    def set_flag_once(self, key: str, value: str) -> bool:
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO care_state (key,value,updated_at) VALUES (?,?,?)",
            (key, value, self._ts()))
        self.conn.commit()
        return cur.rowcount == 1
