"""care_outbox store (S1, docs/design/mooniex-care.md §2).

Portable SQL: runs on sqlite3 (tests) and, via the same statements with the
migration in `lib/care/care_outbox.pg.sql`, on the Postgres hub. The store
takes a DB-API connection with qmark params (sqlite3 style). No customer text
or token is ever written to logs by this module.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

_LOG = logging.getLogger(__name__)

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


_TS_EARLIEST = "0000-00-00T00:00:00+00:00"
_TS_LATEST = "9999-99-99T99:99:99+00:00"


def _ts_key(raw: str | None, *, default: str = _TS_LATEST) -> str:
    """Normalise an ISO timestamp for earliest-sighting comparisons; unparseable uses `default`."""
    s = str(raw or "").strip()
    if not s:
        return default
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        return default


def _record_first(store: dict[str, str], nums: set[str], ts: str | None, *, default: str = _TS_LATEST) -> None:
    key = _ts_key(ts, default=default)
    for n in nums:
        prev = store.get(n)
        if prev is None or key < prev:
            store[n] = key


def _conn_db_path(conn: Any) -> Path | None:
    try:
        for _seq, name, fname in conn.execute("PRAGMA database_list").fetchall():
            if name == "main" and fname:
                return Path(str(fname)).resolve()
    except Exception:  # noqa: BLE001
        pass
    return None


def _default_sibling_dbs(conn: Any) -> list[Path]:
    """Other LINE care databases on this host (excludes `conn`'s own file)."""
    cur = _conn_db_path(conn)
    if cur is None:
        return []
    out: list[Path] = []
    try:
        from lib.care.channels import CARE_CHANNELS

        for prof in CARE_CHANNELS.values():
            p = Path(prof.default_db_path)
            if p.resolve() != cur and p not in out:
                out.append(p)
    except Exception:  # noqa: BLE001
        pass
    return out


def _scan_other_db(
    path: Path,
    cid: str,
    wanted: set[str],
    other_first: dict[str, str],
) -> None:
    try:
        sconn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("account guard could not open sibling db %s: %s", path.name, type(exc).__name__)
        return
    try:
        _scan_other_conn(sconn, cid, wanted, other_first, is_sibling=True)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("account guard failed scanning sibling db %s: %s", path.name, type(exc).__name__)
    finally:
        sconn.close()


def _is_missing_table(exc: Exception) -> bool:
    return "no such table" in str(exc).lower()


def _scan_other_conn(
    conn: Any,
    cid: str,
    wanted: set[str],
    other_first: dict[str, str],
    *,
    is_sibling: bool = False,
) -> None:
    """Record earliest timestamp where any OTHER customer mentions a number in `wanted`.

    On the customer's OWN database (`is_sibling=False`), any query error raises so the caller
    fails closed and blocks the send (routed to human). On a sibling database, a missing table
    only logs a warning.
    """
    try:
        for o_cid, txt, ts in conn.execute(
            "SELECT customer_id, text, received_at FROM care_queue WHERE customer_id != ?",
            (cid,),
        ).fetchall():
            if str(o_cid or "") == cid:
                continue
            hit = extract_account_numbers(str(txt or "")) & wanted
            if hit:
                _record_first(other_first, hit, str(ts or ""), default=_TS_EARLIEST)
    except Exception as exc:  # noqa: BLE001
        if is_sibling and _is_missing_table(exc):
            _LOG.warning("account guard sibling db missing care_queue")
        else:
            raise
    try:
        for o_cid, reason, rid in conn.execute(
            "SELECT customer_id, reason, round_id FROM care_escalations WHERE customer_id != ?",
            (cid,),
        ).fetchall():
            if str(o_cid or "") == cid:
                continue
            hit = extract_account_numbers(str(reason or "")) & wanted
            if hit:
                # Escalations use round_id (ISO time); unparseable OTHER escalation sorts earliest.
                _record_first(other_first, hit, str(rid or ""), default=_TS_EARLIEST)
    except Exception as exc:  # noqa: BLE001
        if is_sibling and _is_missing_table(exc):
            _LOG.warning("account guard sibling db missing care_escalations")
        else:
            raise
    try:
        for o_cid, payload_json, ts in conn.execute(
            "SELECT recipient_id, payload_json, created_at FROM care_outbox WHERE recipient_id != ?",
            (cid,),
        ).fetchall():
            if str(o_cid or "") == cid:
                continue
            nums: set[str] = set()
            for t in _payload_texts(str(payload_json or "")):
                nums.update(extract_account_numbers(t))
            hit = nums & wanted
            if hit:
                _record_first(other_first, hit, str(ts or ""), default=_TS_EARLIEST)
    except Exception as exc:  # noqa: BLE001
        if is_sibling and _is_missing_table(exc):
            _LOG.warning("account guard sibling db missing care_outbox")
        else:
            raise


def _is_picture_row(media: str | None, text: str | None) -> bool:
    m = str(media or "").strip()
    if m and m not in ("[]", "{}", "null", "None"):
        return True
    t = str(text or "").lower()
    return "[image" in t or "[photo" in t


def find_foreign_account_numbers(
    row: dict[str, Any],
    conn: Any,
    *,
    extra_allowed: set[str] | None = None,
    other_db_paths: list[Path] | None = None,
) -> list[str]:
    """Return sorted 6+-digit numbers in `row`'s reply blocked by the 4-branch privacy rule.

    For each 6+-digit number N in the reply (outside URLs) that is not one of our published
    partner numbers (or `extra_allowed`):
      a) N appears at ANOTHER customer (care_queue.text, care_escalations.reason, or
         care_outbox payload in either LINE DB) earlier than at this customer, OR this
         customer never wrote N -> BLOCK.
      b) else N is in this customer's own care_queue.text or earlier care_escalations -> ALLOW.
      c) else this customer sent a picture before the reply -> ALLOW (read from picture).
      d) else -> BLOCK.
    If the sibling LINE DB cannot be read, logs a warning and still enforces the rule on `conn`.
    """
    reply_nums: set[str] = set()
    for t in _payload_texts(str(row.get("payload_json") or "")):
        reply_nums.update(extract_account_numbers(t))
    skip = set(published_partner_numbers())
    if extra_allowed:
        skip.update(extra_allowed)
    candidates = reply_nums - skip
    if not candidates:
        return []

    cid = str(row.get("recipient_id") or "").strip()
    reply_ts = _ts_key(str(row.get("created_at") or "")) if row.get("created_at") else "9999-99-99T99:99:99+00:00"
    own_first: dict[str, str] = {}
    own_has_picture = False
    other_first: dict[str, str] = {}

    if cid and conn is not None:
        try:
            for txt, media, ts in conn.execute(
                "SELECT text, media, received_at FROM care_queue WHERE customer_id=?",
                (cid,),
            ).fetchall():
                hit = extract_account_numbers(str(txt or "")) & candidates
                if hit:
                    _record_first(own_first, hit, str(ts or ""), default=_TS_LATEST)
                if _is_picture_row(media, txt) and _ts_key(str(ts or "")) <= reply_ts:
                    own_has_picture = True
            for reason, rid in conn.execute(
                "SELECT reason, round_id FROM care_escalations WHERE customer_id=?",
                (cid,),
            ).fetchall():
                hit = extract_account_numbers(str(reason or "")) & candidates
                if hit:
                    # Escalations use round_id (ISO time); unparseable OWN escalation sorts latest.
                    _record_first(own_first, hit, str(rid or ""), default=_TS_LATEST)
            _scan_other_conn(conn, cid, candidates, other_first, is_sibling=False)
        except Exception as exc:  # noqa: BLE001 -- fail closed on own DB error
            _LOG.warning("account guard failed scanning own db: %s", type(exc).__name__)
            return sorted(candidates)

    siblings = other_db_paths if other_db_paths is not None else _default_sibling_dbs(conn)
    for sp in siblings:
        _scan_other_db(sp, cid, candidates, other_first)

    blocked: list[str] = []
    for n in sorted(candidates):
        if n in other_first and (n not in own_first or other_first[n] < own_first[n]):
            blocked.append(n)  # (a) known from another customer first, or never written here
        elif n in own_first:
            continue  # (b) in this customer's own text or earlier care_escalations
        elif own_has_picture:
            continue  # (c) customer sent a picture before the reply
        else:
            blocked.append(n)  # (d) unknown origin, no picture
    return blocked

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
    def __init__(self, conn, clock=_now, notify_fn=None):
        self.conn = conn
        self.clock = clock
        self.notify_fn = notify_fn

    def init_schema(self) -> None:
        self.conn.executescript(SQLITE_SCHEMA)
        self.conn.commit()

    def _ts(self) -> str:
        return _iso(self.clock())

    def enqueue(self, *, idempotency_key: str, recipient_id: str, recipient_display_name: str,
                message_kind: str, payload: Any, reply_token: Optional[str] = None,
                reply_token_expires_at: Optional[datetime] = None, critical: bool = False,
                channel_basic_id: str = DEFAULT_BASIC_ID, commit: bool = True,
                author: Optional[str] = None, customer_text: str = "",
                allowed_extra_numbers: tuple[str, ...] | list[str] = (),
                facts_mode: Optional[str] = None) -> tuple[int, bool]:
        """Insert once per key; return (row_id, created).

        commit=False lets a trusted caller include this write in its own
        transaction; the caller must commit or roll back before sending.
        """
        if message_kind not in KINDS:
            raise ValueError("bad message_kind")
        payload_json = json.dumps(payload)
        texts = _payload_texts(payload_json)
        if texts:
            from lib.care.outbound_facts import OutboundFactsBlockedError, evaluate_outbound_facts

            eff_customer_text = customer_text or self._customer_inbound_text(recipient_id)
            gate = evaluate_outbound_facts(
                channel_basic_id,
                texts,
                customer_text=eff_customer_text,
                allowed_extra_numbers=allowed_extra_numbers,
                row_id="enqueue",
                author=author,
                mode=facts_mode,
            )
            if gate["blocked"]:
                raise OutboundFactsBlockedError(gate["safe_reasons"], channel=gate["channel"], row_id=None)
        ts = self._ts()
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO care_outbox (idempotency_key, channel_basic_id, recipient_id,"
            " recipient_display_name, message_kind, critical, payload_json, reply_token,"
            " reply_token_expires_at, state, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?, 'queued', ?, ?)",
            (idempotency_key, channel_basic_id, recipient_id, recipient_display_name,
             message_kind, 1 if critical else 0, payload_json, reply_token,
             _iso(reply_token_expires_at), ts, ts))
        created = cur.rowcount == 1
        row = self.conn.execute("SELECT id FROM care_outbox WHERE idempotency_key=?",
                                (idempotency_key,)).fetchone()
        if created and author:
            from lib.care.outbound_facts import is_human_author

            if is_human_author(author):
                try:
                    self.conn.execute(
                        "INSERT OR IGNORE INTO care_state (key, value, updated_at) VALUES (?, '1', ?)",
                        (f"human_outbox:{row[0]}", ts),
                    )
                except Exception:  # noqa: BLE001 -- minimal DBs may omit care_state
                    pass
        if commit:
            self.conn.commit()
        return row[0], created

    def _customer_inbound_text(self, recipient_id: str) -> str:
        cid = str(recipient_id or "").strip()
        if not cid:
            return ""
        try:
            rows = self.conn.execute(
                "SELECT text FROM care_queue WHERE customer_id=?",
                (cid,),
            ).fetchall()
            return "\n".join(str(r[0] or "") for r in rows if r and r[0])
        except Exception:  # noqa: BLE001 -- minimal DBs may omit care_queue
            return ""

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

    def _notify_outbound_facts_blocked(self, row_id: int, channel: str, reasons: list[str]) -> None:
        """Notify COS once per blocked outbox row (channel, row_id, sanitized reason only)."""
        try:
            first_time = self.set_flag_once(f"outbound_facts_alerted:{row_id}", "1")
        except Exception:  # noqa: BLE001 -- minimal DBs may omit care_state
            first_time = True
        if not first_time:
            return
        body = (
            f"outbound_facts blocked outbox row_id={row_id} "
            f"channel={channel} reasons={','.join(reasons) or 'unknown'}"
        )
        try:
            if self.notify_fn is not None:
                self.notify_fn(body)
            else:
                from tools import care_outbox

                care_outbox._letter_to_cos("outbound_facts blocked", body, "blocker")
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("outbound_facts notify failed row_id=%s err=%s", row_id, type(exc).__name__)

    def claim_sending(self, row_id: int, via: str, *, author: Optional[str] = None,
                      customer_text: str = "", allowed_extra_numbers: tuple[str, ...] | list[str] = (),
                      facts_mode: Optional[str] = None, notify_fn=None) -> bool:
        """Atomic queued/deferred/fallback -> sending. MUST run before any send."""
        if via not in VIAS:
            raise ValueError("bad via")
        allowed_states = ("queued", "deferred", "fallback") if via == "api_reply" else ("queued", "deferred")
        try:
            row = self.get(row_id)
        except KeyError:
            return False
        if row.get("state") in allowed_states:
            texts = _payload_texts(str(row.get("payload_json") or ""))
            if texts:
                from lib.care.outbound_facts import evaluate_outbound_facts

                eff_author = author
                if not eff_author:
                    try:
                        if self.get_flag(f"human_outbox:{row_id}") == "1":
                            eff_author = "human"
                    except Exception:  # noqa: BLE001
                        pass
                eff_customer_text = customer_text or self._customer_inbound_text(str(row.get("recipient_id") or ""))
                gate = evaluate_outbound_facts(
                    str(row.get("channel_basic_id") or ""),
                    texts,
                    customer_text=eff_customer_text,
                    allowed_extra_numbers=allowed_extra_numbers,
                    row_id=row_id,
                    author=eff_author,
                    mode=facts_mode,
                )
                if gate["blocked"]:
                    self._finish(
                        row_id,
                        "failed",
                        f"outbound_facts_blocked:{','.join(gate['safe_reasons'])}",
                        from_states=allowed_states,
                    )
                    if notify_fn is not None:
                        prev = self.notify_fn
                        self.notify_fn = notify_fn
                        try:
                            self._notify_outbound_facts_blocked(row_id, gate["channel"], gate["safe_reasons"])
                        finally:
                            self.notify_fn = prev
                    else:
                        self._notify_outbound_facts_blocked(row_id, gate["channel"], gate["safe_reasons"])
                    return False
        ts = self._ts()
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
