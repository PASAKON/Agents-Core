"""One lock per account + a SQLite ledger that writes "sending" BEFORE any public action.

Ported from MoonieX-LineAutomation agent/state.py (SQLite WAL, idempotent inserts, text
fingerprints) and agent/blocking_procs.py (the host-wide gate lock). The never-twice rules
(CEO 2026-12-15, stressed):

1. `begin()` inserts status=sending in its own transaction and returns False when ANY row
   already exists for (account, subject, kind). Only `retry_ok` (a live recheck proved nothing
   went out) may be taken again.
2. A run that dies between "sending" and "sent" leaves the row at `sending`. The next run
   calls `recover()`, which asks a caller-supplied LIVE check (re-read the page) and then:
       check says posted     -> sent
       check says not posted -> retry_ok (eligible again)
       check cannot tell     -> unsure (never re-sent; goes on the daily card)
3. The ledger alone is never enough (hand replies, a lost DB, a second host): the caller still
   re-reads the live thread before every reply. The ledger is the second lock, not the first.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import sys
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterator

NEAR_DUPLICATE_RATIO = 0.85
MIN_NEAR_DUP_CHARS = 16
DEDUP_WINDOW_H = 336  # 14 days, the LINE system's window

STATUS_SENDING = "sending"
STATUS_SENT = "sent"
STATUS_SKIPPED = "skipped"
STATUS_UNSURE = "unsure"
STATUS_RETRY_OK = "retry_ok"
BLOCKING_STATUSES = (STATUS_SENDING, STATUS_SENT, STATUS_SKIPPED, STATUS_UNSURE)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account     TEXT NOT NULL,
    subject     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    author      TEXT NOT NULL DEFAULT '',
    context     TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    text_norm   TEXT NOT NULL DEFAULT '',
    text_sha    TEXT NOT NULL DEFAULT '',
    attempts    INTEGER NOT NULL DEFAULT 1,
    card_sent_on TEXT NOT NULL DEFAULT '',
    comment_text TEXT NOT NULL DEFAULT '',
    post_title  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE(account, subject, kind)
);
CREATE INDEX IF NOT EXISTS idx_actions_status ON actions(account, status);
CREATE INDEX IF NOT EXISTS idx_actions_text ON actions(account, kind, updated_at);
CREATE INDEX IF NOT EXISTS idx_actions_author ON actions(account, context, author);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clip_watermarks (
    account            TEXT NOT NULL,
    item_id            TEXT NOT NULL,
    last_comment_count INTEGER NOT NULL,
    updated_at         TEXT NOT NULL,
    PRIMARY KEY(account, item_id)
);
"""

_WS_RE = re.compile(r"[\s​-‏﻿]+")


class LockHeld(RuntimeError):
    """Another runner holds this account's lock."""


class DuplicateTextError(RuntimeError):
    """The text is identical or near-identical to one we already sent."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def fingerprint(text: str) -> tuple[str, str]:
    norm = unicodedata.normalize("NFKC", text or "").casefold()
    norm = _WS_RE.sub(" ", norm).strip()
    return norm, hashlib.sha256(norm.encode("utf-8")).hexdigest()


def similarity(a_norm: str, b_norm: str) -> float:
    if not a_norm or not b_norm:
        return 0.0
    if a_norm == b_norm:
        return 1.0
    return SequenceMatcher(None, a_norm, b_norm).ratio()


def dm_subject(handle: str) -> str:
    """Ledger subject for a first DM. One row per user for the life of the account: the UNIQUE
    (account, subject, kind) key is what makes "one first DM per user, ever" a database fact."""
    return "user:" + (handle or "").strip().lstrip("@").casefold()


# ── lock ───────────────────────────────────────────────────────────────────────────────────
def _try_flock(fh) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextmanager
def account_lock(state_dir: Path, account: str) -> Iterator[Path]:
    """Exclusive, non-blocking, per account. The OS drops it when the process dies, so a crash
    never leaves a stale lock. Raises LockHeld when another runner has it."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", account) or "account"
    path = Path(state_dir) / f"{safe}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    try:
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        if not _try_flock(fh):
            raise LockHeld(f"another runner holds {path.name}; not starting a second one for {account}")
        yield path
    finally:
        fh.close()


# ── ledger ─────────────────────────────────────────────────────────────────────────────────
class Ledger:
    def __init__(self, db_path: Path, *, clock: Callable[[], datetime] = utc_now):
        self._path = Path(db_path)
        self._clock = clock
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            have = {str(r[1]) for r in c.execute("PRAGMA table_info(actions)").fetchall()}
            for col in ("comment_text", "post_title"):      # ledgers made before 2027-01-01 lack both
                if col in have:
                    continue
                try:
                    c.execute(f"ALTER TABLE actions ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
                except sqlite3.OperationalError as exc:     # another runner added it first
                    if "duplicate column" not in str(exc).lower():
                        raise

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, isolation_level=None, timeout=15)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
        finally:
            conn.close()

    def _now(self) -> str:
        return _iso(self._clock())

    # -- the write-ahead step ------------------------------------------------------------
    def begin(
        self,
        account: str,
        subject: str,
        kind: str,
        *,
        text: str = "",
        author: str = "",
        context: str = "",
        comment_text: str = "",
        post_title: str = "",
    ) -> bool:
        """Write status=sending BEFORE the public action. False = do not act (a row exists).
        `comment_text` is what the viewer wrote and `post_title` the clip's caption: the daily audit shows them,
        because `context` is only the clip's id."""
        norm, sha = fingerprint(text) if text.strip() else ("", "")
        now = self._now()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE;")
            try:
                row = c.execute(
                    "SELECT id, status FROM actions WHERE account=? AND subject=? AND kind=?",
                    (account, subject, kind),
                ).fetchone()
                if row is None:
                    c.execute(
                        "INSERT INTO actions (account, subject, kind, status, author, context, text,"
                        " text_norm, text_sha, comment_text, post_title, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (account, subject, kind, STATUS_SENDING, author, context, text, norm, sha,
                         comment_text, post_title, now, now),
                    )
                    ok = True
                elif row[1] == STATUS_RETRY_OK:
                    c.execute(
                        "UPDATE actions SET status=?, text=?, text_norm=?, text_sha=?, author=?, context=?,"
                        " comment_text=?, post_title=?, attempts=attempts+1, updated_at=? WHERE id=?",
                        (STATUS_SENDING, text, norm, sha, author, context, comment_text, post_title, now, row[0]),
                    )
                    ok = True
                else:
                    ok = False
                c.execute("COMMIT;")
                return ok
            except Exception:
                c.execute("ROLLBACK;")
                raise

    def mark(self, account: str, subject: str, kind: str, status: str, reason: str = "") -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE actions SET status=?, reason=?, updated_at=? WHERE account=? AND subject=? AND kind=?",
                (status, reason, self._now(), account, subject, kind),
            )

    def record_skip(self, account: str, subject: str, reason: str, *, author: str = "",
                    context: str = "", status: str = STATUS_SKIPPED, kind: str = "skip") -> bool:
        """Log a decision not to act. Idempotent; never downgrades a sent/sending row.
        `kind="dm"` records "we will not first-DM this user" under the same UNIQUE key a sent DM uses,
        so a skipped user is never DM'd later by a second run."""
        now = self._now()
        with self._conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO actions (account, subject, kind, status, reason, author, context,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (account, subject, kind, status, reason, author, context, now, now),
            )
            return cur.rowcount == 1

    def get(self, account: str, subject: str, kind: str) -> dict | None:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            row = c.execute(
                "SELECT * FROM actions WHERE account=? AND subject=? AND kind=?", (account, subject, kind)
            ).fetchone()
            return dict(row) if row else None

    def is_settled(self, account: str, subject: str, kind: str) -> bool:
        """True when a row exists that blocks a second action (sending, sent, skipped, unsure)."""
        row = self.get(account, subject, kind)
        return bool(row and row["status"] in BLOCKING_STATUSES)

    def replied_to_author(self, account: str, context: str, author: str) -> bool:
        """Same user, same clip: we never reply twice (the plan's guard)."""
        if not author:
            return False
        with self._conn() as c:
            row = c.execute(
                "SELECT 1 FROM actions WHERE account=? AND kind='reply' AND context=? AND author=?"
                " AND status IN ('sending','sent','unsure') LIMIT 1",
                (account, context, author),
            ).fetchone()
            return row is not None

    # -- counts for the caps ------------------------------------------------------------
    def count_since(self, account: str, kind: str, since: datetime) -> int:
        """sending counts too: a row we cannot prove did not go out is treated as gone."""
        with self._conn() as c:
            row = c.execute(
                "SELECT COUNT(*) FROM actions WHERE account=? AND kind=? AND status IN ('sending','sent')"
                " AND updated_at>=?",
                (account, kind, _iso(since)),
            ).fetchone()
            return int(row[0])

    def last_action_at(self, account: str, kinds: tuple[str, ...] = ("reply", "like")) -> datetime | None:
        marks = ",".join("?" for _ in kinds)
        with self._conn() as c:
            row = c.execute(
                f"SELECT updated_at FROM actions WHERE account=? AND kind IN ({marks})"
                " AND status IN ('sending','sent') ORDER BY updated_at DESC LIMIT 1",
                (account, *kinds),
            ).fetchone()
            return datetime.fromisoformat(row[0]) if row else None

    # -- duplicate text ------------------------------------------------------------------
    def assert_text_unique(
        self,
        account: str,
        text: str,
        *,
        kind: str = "reply",
        threshold: float = NEAR_DUPLICATE_RATIO,
        window_h: int = DEDUP_WINDOW_H,
        near_window_h: int | None = None,
        extra_recent: list[str] | None = None,
    ) -> None:
        """Raise DuplicateTextError if `text` equals or nearly equals a recent reply of ours.

        `window_h` is how far back an IDENTICAL text counts. `near_window_h` is how far back a NEAR
        duplicate (similarity >= threshold) counts; None means the same as `window_h`. A consumer
        that answers many people with a short, same-shaped invite sets it short: copy-paste across
        users is a burst, not a thing that repeats a week later (CTO iter 1b, 2026-12-15).
        `extra_recent` lets the caller add texts seen live on the page (hand replies too); those are
        always compared, window or not."""
        norm, sha = fingerprint(text)
        if not norm:
            return
        now = self._clock()
        cutoff = _iso(now - timedelta(hours=max(1, window_h)))
        near_cutoff = _iso(now - timedelta(hours=max(1, near_window_h if near_window_h is not None else window_h)))
        with self._conn() as c:
            rows = c.execute(
                "SELECT text_sha, text_norm, updated_at FROM actions WHERE account=? AND kind=? AND text_norm!=''"
                " AND status IN ('sending','sent','unsure') AND updated_at>=?"
                " ORDER BY updated_at DESC LIMIT 400",
                (account, kind, cutoff),
            ).fetchall()
        prior = [(r[0], r[1], r[2] >= near_cutoff) for r in rows]
        for t in extra_recent or []:
            n2, s2 = fingerprint(t)
            if n2:
                prior.append((s2, n2, True))
        for p_sha, p_norm, near_ok in prior:
            if p_sha == sha:
                raise DuplicateTextError(f"identical to a recent reply (sha {sha[:10]})")
            if near_ok and len(norm) >= MIN_NEAR_DUP_CHARS and len(p_norm) >= MIN_NEAR_DUP_CHARS:
                shorter, longer = sorted((len(norm), len(p_norm)))
                if shorter / longer < threshold * 0.75:
                    continue
                ratio = similarity(norm, p_norm)
                if ratio >= threshold:
                    raise DuplicateTextError(f"near-duplicate {ratio:.0%} of a recent reply")

    def recent_texts(self, account: str, *, kind: str = "reply", since_h: int = DEDUP_WINDOW_H) -> list[str]:
        """Texts of our sending/sent/unsure actions of `kind` in the last `since_h` hours, newest first.
        A writer uses it to steer away from what was just said; assert_text_unique is still the guard."""
        cutoff = _iso(self._clock() - timedelta(hours=max(1, since_h)))
        with self._conn() as c:
            return [r[0] for r in c.execute(
                "SELECT text FROM actions WHERE account=? AND kind=? AND text!=''"
                " AND status IN ('sending','sent','unsure') AND updated_at>=? ORDER BY updated_at DESC LIMIT 400",
                (account, kind, cutoff)).fetchall()]

    # -- crash recovery -------------------------------------------------------------------
    def stuck_sending(self, account: str) -> list[dict]:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute(
                "SELECT * FROM actions WHERE account=? AND status='sending' ORDER BY id", (account,)
            ).fetchall()]

    def recover(self, account: str, live_check: Callable[[dict], bool | None]) -> dict[str, int]:
        """Resolve every row left at `sending` by a crashed run. `live_check(row)` must re-read
        the LIVE page: True = the action is visible, False = it is provably absent,
        None = could not tell. Never re-sends anything itself."""
        out = {"sent": 0, "retry_ok": 0, "unsure": 0}
        for row in self.stuck_sending(account):
            try:
                seen = live_check(row)
            except Exception as exc:  # a failed look is "cannot tell", never "not there"
                seen = None
                reason = f"recheck_error:{type(exc).__name__}"
            else:
                reason = ""
            if seen is True:
                self.mark(account, row["subject"], row["kind"], STATUS_SENT, "recovered_visible_live")
                out["sent"] += 1
            elif seen is False:
                self.mark(account, row["subject"], row["kind"], STATUS_RETRY_OK, "recovered_absent_live")
                out["retry_ok"] += 1
            else:
                self.mark(account, row["subject"], row["kind"], STATUS_UNSURE, reason or "recheck_inconclusive")
                out["unsure"] += 1
        return out

    # -- stop for the day (a TikTok limit or warning) --------------------------------------
    def stop_for_day(self, account: str, day_iso: str, reason: str) -> None:
        self.meta_set(f"stop:{account}:{day_iso}", reason[:200] or "limit_or_warning")

    def stopped_for(self, account: str, day_iso: str) -> str | None:
        return self.meta_get(f"stop:{account}:{day_iso}")

    # -- meta (daily card) -------------------------------------------------------------
    def meta_get(self, key: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def meta_set(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, value))

    def rows_by_status(self, account: str, status: str, *, uncarded_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM actions WHERE account=? AND status=?"
        if uncarded_only:
            sql += " AND card_sent_on=''"
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute(sql + " ORDER BY id", (account, status)).fetchall()]

    def mark_carded(self, ids: list[int], on_date: str) -> None:
        if not ids:
            return
        with self._conn() as c:
            c.executemany("UPDATE actions SET card_sent_on=? WHERE id=?", [(on_date, i) for i in ids])

    # -- transient unsure retry & clip high-water marks (CEO 2026-12-18) ----------------
    def author_reply_rows(self, account: str, context: str, author: str) -> list[dict]:
        """All reply rows for (account, context, author), used to distinguish permanent vs transient unsure."""
        if not author:
            return []
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute(
                "SELECT * FROM actions WHERE account=? AND kind='reply' AND context=? AND author=?",
                (account, context, author),
            ).fetchall()]

    def unlock_for_retry(self, account: str, subject: str, note_prefix: str = "retry_unlocked") -> bool:
        """Transition a transient `unsure` reply row to `retry_ok` and remove stale skip rows for `subject`."""
        now = self._now()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE;")
            try:
                cur1 = c.execute(
                    "UPDATE actions SET status=?, reason=? || ':' || substr(reason, 1, 180), updated_at=?"
                    " WHERE account=? AND subject=? AND kind='reply' AND status=?",
                    (STATUS_RETRY_OK, note_prefix, now, account, subject, STATUS_UNSURE),
                )
                cur2 = c.execute(
                    "DELETE FROM actions WHERE account=? AND subject=? AND kind='skip'"
                    " AND (status=? OR reason LIKE 'already_in_ledger:unsure%')",
                    (account, subject, STATUS_UNSURE),
                )
                c.execute("COMMIT;")
                return (cur1.rowcount + cur2.rowcount) > 0
            except Exception:
                c.execute("ROLLBACK;")
                raise

    def get_clip_watermark(self, account: str, item_id: str) -> int | None:
        if not item_id:
            return None
        with self._conn() as c:
            row = c.execute(
                "SELECT last_comment_count FROM clip_watermarks WHERE account=? AND item_id=?",
                (account, item_id),
            ).fetchone()
            return int(row[0]) if row is not None else None

    def set_clip_watermark(self, account: str, item_id: str, comment_count: int) -> None:
        if not item_id:
            return
        now = self._now()
        with self._conn() as c:
            c.execute(
                "INSERT INTO clip_watermarks (account, item_id, last_comment_count, updated_at)"
                " VALUES (?,?,?,?)"
                " ON CONFLICT(account, item_id) DO UPDATE SET"
                " last_comment_count=excluded.last_comment_count, updated_at=excluded.updated_at",
                (account, item_id, max(0, int(comment_count)), now),
            )

    def all_clip_watermarks(self, account: str) -> dict[str, int]:
        with self._conn() as c:
            return {
                str(r[0]): int(r[1])
                for r in c.execute(
                    "SELECT item_id, last_comment_count FROM clip_watermarks WHERE account=?",
                    (account,),
                ).fetchall()
            }
