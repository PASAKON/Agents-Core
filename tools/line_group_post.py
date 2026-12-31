#!/usr/bin/env python3
"""Unified Safe Self-Serve LINE OpenChat Post Pipe (coo-line-group-post, #167).

Order O-20261230-2156-4606 (PM-20261230-030):
  - Self-serve for COS (coo) and CMO (cmo) via /run card (0 routine CTO handoff).
  - Gate 1: Allow-listed OpenChats only (TTTM parked), Mentor.G (G.) sentinel locked (Gob refused),
            check-post-text.sh + URL/%/profit/BOM/bidi checks + 14-day duplicate check + incident pause check.
  - Gate 2: Winbox CEO hold check + SHA-256-pinned Session-1 helper deploy + 4x6s cold-start peek loop
            + auto /relay QR bridge when LINE.exe reports login_required (exit 12).
  - Gate 3: SQLite WAL FIFO queue + LuNar non-collision guard (home:winbox:9285 + Winbox task check)
            + pc-lease take/give-back in finally.
  - Gate 4: Mandatory Keep Memo UI/UX dry-test before every live group post (exit 14 on failure).
  - Gate 5: Remote SHA-256/MD5 checksum lock + open-room header guard via lib/send_incidents.py (exit 5 + auto-pause).
  - Gate 6: Verified send + partial-send auto-abort + unsend rollback + 0750/0640 sompong proofs.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import errno
import grp
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import sqlite3
import stat
import subprocess
import sys
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib import send_incidents  # noqa: E402

PIPE_ID = "coo-line-group-post"
ACCOUNT_SENTINEL = "G."
FORBIDDEN_ACCOUNT_TOKENS = ("mentor.gob", "gob")
ALLOWED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
MAX_BUBBLES = 6
MAX_CHARS = 1000
DUPLICATE_WINDOW_DAYS = 14
STALE_QUEUE_AGE_S = 45 * 60
DEFAULT_LUNAR_KEY = "home:winbox:9285"
LUNAR_WAITERS = ("care_runner", "care_inbox", "ceo_card_replies", "lunar")
RELAY_URL = "https://terminal.mooniex.com/relay"

WORK_ROOT = Path("/opt/MoonieXHQ/Work/line-group-post")
QUEUE_DB_PATH = WORK_ROOT / "queue.sqlite3"
POSTS_DIR = WORK_ROOT / "posts"
SCHEDULED_DIR = WORK_ROOT / "scheduled"
TH_TZ = ZoneInfo("Asia/Bangkok")
SCHEDULED_DUE_GRACE_S = 15.0
DEFAULT_INTER_POST_GAP_S = 45.0

WIN_REPO = r"C:\Users\passg\MoonieXHQ\Projects\MoonieX\LineAutomation"
WIN_HELPER_DIR = WIN_REPO + r"\state\pipe_helpers"
WIN_HELPER_PATH = WIN_HELPER_DIR + r"\line_keep_memo_and_relay.py"
LOCAL_HELPER_PATH = REPO_ROOT / "windows" / "line_keep_memo_and_relay.py"
CHECK_POST_TEXT_SH = REPO_ROOT / "scripts" / "check-post-text.sh"
PC_LEASE_SH = REPO_ROOT / "scripts" / "pc-lease.sh"

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_PAUSED_OR_HASH = 4
EXIT_WRONG_ROOM = 5
EXIT_CEO_HOLD = 9
EXIT_RELAY_OPENED = 12
EXIT_KEEP_MEMO_FAILED = 14
EXIT_PARTIAL_OR_UNCONFIRMED = 15
EXIT_QUEUE_TIMEOUT = 16

# Short alias -> (canonical OpenChat title, lib.send_incidents slug)
ALLOWED_OPENCHATS: dict[str, tuple[str, str]] = {
    "MoonieX VIP": ("(\U0001f319) MoonieX VIP", "mooniex_vip"),
    "MoonieX TradeTech": ("(\U0001f319) MoonieX TradeTech", "mooniex_tradetech"),
    "BLACK LIQUIDITY": ("BLACK LIQUIDITY | \u0e2b\u0e49\u0e2d\u0e07\u0e27\u0e07\u0e43\u0e19 & \u0e23\u0e35\u0e27\u0e34\u0e27\u0e04\u0e37\u0e19\u0e2a\u0e40\u0e1b\u0e23\u0e14\u0e08\u0e23\u0e34\u0e07", "black_liquidity"),
}
PARKED_GROUPS = frozenset({"tttm", "tradetothemoon"})

_URL_RE = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)
_REBATE_PCT_RE = re.compile(r"(?:รีเบต|rebate|ค่าคอม|เงินคืน|คืนค่าสเปรด|โบนัส)[^\n]{0,40}%", re.IGNORECASE)
_PROFIT_100_RE = re.compile(r"(?:buy|sell|กำไร|การันตี|แม่น)[^\n]{0,20}100%", re.IGNORECASE)
_HIDDEN_CHAR_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u061c]")
_POST_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
_SCHED_SPACE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?$")
_SCHED_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?$")


def parse_scheduled_at(raw: str) -> tuple[str, str]:
    """Parse `<WHEN>` in Asia/Bangkok or ISO-8601 into `(scheduled_at_utc, scheduled_at_th)`."""
    txt = str(raw or "").strip()
    if not txt:
        raise PipeError("scheduled --at timestamp cannot be empty", EXIT_REFUSED)
    try:
        if _SCHED_SPACE_RE.fullmatch(txt):
            fmt = "%Y-%m-%d %H:%M:%S" if txt.count(":") == 2 else "%Y-%m-%d %H:%M"
            dt_th = datetime.strptime(txt, fmt).replace(tzinfo=TH_TZ)
        elif _SCHED_ISO_RE.fullmatch(txt):
            norm = txt[:-1] + "+00:00" if txt.endswith("Z") else txt
            dt = datetime.fromisoformat(norm)
            dt_th = dt.replace(tzinfo=TH_TZ) if dt.tzinfo is None else dt.astimezone(TH_TZ)
        else:
            raise ValueError(f"unsupported format: {txt}")
    except ValueError as exc:
        raise PipeError(
            f"invalid --at timestamp {raw!r} (use 'YYYY-MM-DD HH:MM', 'YYYY-MM-DD HH:MM:SS', or ISO-8601)",
            EXIT_REFUSED,
        ) from exc
    dt_utc = dt_th.astimezone(timezone.utc)
    return (
        dt_utc.isoformat(timespec="seconds").replace("+00:00", "Z"),
        dt_th.isoformat(timespec="seconds"),
    )


def _parse_iso_utc(raw: str) -> datetime:
    txt = str(raw or "").strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    dt = datetime.fromisoformat(txt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _write_bytes_atomic_private(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    parent = path.parent
    if parent.is_symlink():
        raise PipeError(f"refusing symlink directory: {parent}", EXIT_PAUSED_OR_HASH)
    parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise PipeError(f"refusing symlink target: {path}", EXIT_PAUSED_OR_HASH)
    tmp = parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), flags, mode)
    try:
        view = memoryview(data)
        sent = 0
        while sent < len(view):
            sent += os.write(fd, view[sent:])
        os.fsync(fd)
    except Exception:
        os.close(fd)
        tmp.unlink(missing_ok=True)
        raise
    os.close(fd)
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)


def _read_regular_bytes_nofollow(path: Path) -> bytes:
    if path.is_symlink():
        raise PipeError(f"refusing symlink file: {path}", EXIT_PAUSED_OR_HASH)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PipeError(f"refusing symlink file: {path}", EXIT_PAUSED_OR_HASH) from exc
        raise PipeError(f"cannot read file {path}: {exc}", EXIT_REFUSED) from exc
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise PipeError(f"refusing non-regular file: {path}", EXIT_PAUSED_OR_HASH)
    with os.fdopen(fd, "rb") as fh:
        return fh.read()


class PipeError(RuntimeError):
    """Structured error carrying the process exit code."""

    def __init__(self, message: str, exit_code: int = EXIT_REFUSED):
        super().__init__(message)
        self.exit_code = exit_code


class GroupParkedError(PipeError):
    """Raised when targeting a parked Phase 3 group such as TTTM."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _fit(text: str, limit: int) -> str:
    s = " ".join(str(text or "").split()).strip()
    return s if len(s) <= limit else s[: limit - 1] + "."


def resolve_group(raw: str) -> tuple[str, str, str]:
    """Return ``(alias, canonical_title, slug)`` or raise GroupParkedError/PipeError."""
    txt = str(raw or "").strip()
    low = txt.lower()
    if not txt:
        raise PipeError("group is required", EXIT_REFUSED)
    for parked in PARKED_GROUPS:
        if parked in low:
            raise GroupParkedError(f"group {txt!r} is parked (Phase 3); refusing to post", EXIT_REFUSED)
    for alias, (canonical, slug) in ALLOWED_OPENCHATS.items():
        if low in {alias.lower(), canonical.lower(), slug.lower()}:
            return alias, canonical, slug
    raise PipeError(
        f"group {txt!r} is not in ALLOWED_OPENCHATS ({', '.join(ALLOWED_OPENCHATS)})",
        EXIT_REFUSED,
    )


def assert_account_mentor_g(account: str) -> str:
    """Lock persona/account strictly to Mentor.G (G.); hard-refuse Mentor.Gob / Gob."""
    raw = str(account or "").strip()
    low = raw.lower()
    if any(tok in low for tok in FORBIDDEN_ACCOUNT_TOKENS):
        raise PipeError(f"account {raw!r} is forbidden: Mentor.Gob may never post via coo-line-group-post", EXIT_REFUSED)
    if raw not in ("G.", "Mentor.G", "G. (Mentor.G)"):
        raise PipeError(f"account sentinel must be 'G.' (Mentor.G), got {raw!r}", EXIT_REFUSED)
    return ACCOUNT_SENTINEL


def validate_message_text(text_bytes: bytes) -> list[str]:
    """Validate UTF-8 post text and return the cleaned bubble list (1..6 lines)."""
    try:
        decoded = text_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PipeError(f"text file must be valid UTF-8: {exc}", EXIT_REFUSED) from exc

    # Strip one optional file-leading BOM only; reject any BOM inside lines.
    if decoded.startswith("\ufeff"):
        decoded = decoded[1:]
    if "\ufeff" in decoded:
        raise PipeError("text contains stray BOM character inside body", EXIT_REFUSED)

    raw_lines = decoded.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    bubbles = [ln.strip() for ln in raw_lines if ln.strip()]
    if not (1 <= len(bubbles) <= MAX_BUBBLES):
        raise PipeError(f"message must have 1 to {MAX_BUBBLES} non-empty bubbles (got {len(bubbles)})", EXIT_REFUSED)

    for idx, line in enumerate(bubbles, 1):
        if len(line) > MAX_CHARS:
            raise PipeError(f"bubble {idx} exceeds {MAX_CHARS} chars ({len(line)})", EXIT_REFUSED)
        if any(ord(ch) < 32 for ch in line) or _HIDDEN_CHAR_RE.search(line):
            raise PipeError(f"bubble {idx} contains control or hidden/bidi character", EXIT_REFUSED)
        if _URL_RE.search(line):
            raise PipeError(f"bubble {idx} contains forbidden URL scheme (http/https/www.)", EXIT_REFUSED)
        if _REBATE_PCT_RE.search(line):
            raise PipeError(f"bubble {idx} contains forbidden rebate/bonus % promise", EXIT_REFUSED)
        if "ไม่จำกัด" in line:
            raise PipeError(f"bubble {idx} contains forbidden phrase 'ไม่จำกัด'", EXIT_REFUSED)
        if _PROFIT_100_RE.search(line):
            raise PipeError(f"bubble {idx} contains forbidden guaranteed-profit 100% claim", EXIT_REFUSED)
    return bubbles


def validate_images(image_paths: list[Path]) -> list[dict[str, Any]]:
    """Validate every --image exists, has an allowed extension, and is non-empty."""
    out: list[dict[str, Any]] = []
    for p in image_paths:
        if not p.is_file():
            raise PipeError(f"image not found: {p}", EXIT_REFUSED)
        if p.suffix.lower() not in ALLOWED_IMAGE_EXTS:
            raise PipeError(f"image extension not allowed ({p.suffix}): {p}", EXIT_REFUSED)
        data = p.read_bytes()
        if not data:
            raise PipeError(f"image is empty (0 bytes): {p}", EXIT_REFUSED)
        out.append({
            "path": str(p.resolve()),
            "name": p.name,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "md5": hashlib.md5(data).hexdigest().upper(),
        })
    return out


def compute_post_key(canonical_group: str, text_sha256: str, image_sha256s: list[str], adhoc: bool) -> str:
    payload = [canonical_group, text_sha256, *image_sha256s, bool(adhoc)]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def run_check_post_text(text_file: Path, *, script_path: Path = CHECK_POST_TEXT_SH) -> None:
    if not script_path.is_file():
        raise PipeError(f"check-post-text.sh missing at {script_path}", EXIT_REFUSED)
    cp = subprocess.run(
        ["bash", str(script_path), str(text_file)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if cp.returncode != 0:
        msg = (cp.stderr or cp.stdout or "check-post-text.sh failed").strip()
        raise PipeError(f"check-post-text.sh refused text ({cp.returncode}): {msg}", EXIT_REFUSED)


def apply_sompong_perms(target: Path) -> None:
    """Apply 0750 on dirs and 0640 on files + best-effort chgrp sompong."""
    gid: int | None = None
    try:
        gid = grp.getgrnam("sompong").gr_gid
    except KeyError:
        gid = None
    paths = [target]
    if target.is_dir():
        paths.extend(target.rglob("*"))
    for p in paths:
        try:
            if gid is not None:
                os.chown(p, -1, gid)
        except OSError:
            pass
        try:
            os.chmod(p, 0o750 if p.is_dir() else 0o640)
        except OSError:
            pass


# ---- Gate 3: SQLite WAL FIFO Queue + LuNar Non-Collision ------------------------------------

class PostQueue:
    """SQLite WAL FIFO ticket queue coordinating concurrent OpenChat posts and 14-day dedupe."""

    def __init__(self, db_path: Path = QUEUE_DB_PATH):
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS post_queue (
                ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_key TEXT NOT NULL,
                group_slug TEXT NOT NULL,
                canonical_group TEXT NOT NULL,
                state TEXT NOT NULL,
                holder TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                detail TEXT,
                text_sha256 TEXT
            )
            """
        )
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(post_queue)").fetchall()}
        if "text_sha256" not in cols:
            conn.execute("ALTER TABLE post_queue ADD COLUMN text_sha256 TEXT")
        conn.commit()
        return conn

    def has_recent_duplicate(self, text_sha256: str, *, days: int = DUPLICATE_WINDOW_DAYS) -> dict[str, Any] | None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds").replace("+00:00", "Z")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT ticket_id, post_key, group_slug, canonical_group, state, created_at
                FROM post_queue
                WHERE text_sha256 = ? AND state = 'done' AND created_at >= ?
                ORDER BY ticket_id DESC LIMIT 1
                """,
                (text_sha256, cutoff),
            ).fetchone()
        return dict(row) if row else None

    def reap_stale(self, *, max_age_s: int = STALE_QUEUE_AGE_S, now: datetime | None = None) -> int:
        ref = now or datetime.now(timezone.utc)
        cutoff = (ref - timedelta(seconds=max_age_s)).isoformat(timespec="seconds").replace("+00:00", "Z")
        now_iso = ref.isoformat(timespec="seconds").replace("+00:00", "Z")
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE post_queue
                SET state = 'aborted', finished_at = ?, detail = COALESCE(detail, 'reaped stale >45m')
                WHERE state IN ('queued', 'running') AND created_at < ?
                """,
                (now_iso, cutoff),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def enqueue(self, *, post_key: str, group_slug: str, canonical_group: str, holder: str, text_sha256: str = "") -> int:
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO post_queue (post_key, group_slug, canonical_group, state, holder, created_at, text_sha256)
                VALUES (?, ?, ?, 'queued', ?, ?, ?)
                """,
                (post_key, group_slug, canonical_group, holder, now_iso, text_sha256 or None),
            )
            conn.commit()
            return int(cur.lastrowid)

    def mark_running(self, ticket_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE post_queue SET state = 'running', started_at = ? WHERE ticket_id = ?",
                (_utc_now_iso(), ticket_id),
            )
            conn.commit()

    def finish(self, ticket_id: int, state: str, detail: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE post_queue SET state = ?, finished_at = ?, detail = ? WHERE ticket_id = ?",
                (state, _utc_now_iso(), detail[:400], ticket_id),
            )
            conn.commit()

    def list_rows(self, *, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM post_queue ORDER BY ticket_id DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
        return [dict(r) for r in rows]

    def earlier_active(self, ticket_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM post_queue WHERE ticket_id < ? AND state IN ('queued', 'running')",
                (ticket_id,),
            ).fetchone()
        return int(row["c"]) if row else 0

    def wait_turn(
        self,
        ticket_id: int,
        *,
        wait_s: float = 600.0,
        poll_s: float = 3.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        deadline = clock_fn() + max(0.0, wait_s)
        while True:
            self.reap_stale()
            if self.earlier_active(ticket_id) == 0:
                return
            if clock_fn() >= deadline:
                raise PipeError(f"FIFO queue wait timed out after {int(wait_s)}s (ticket {ticket_id})", EXIT_QUEUE_TIMEOUT)
            sleep_fn(poll_s)


def _is_lunar_busy(info: dict[str, Any]) -> bool:
    if not isinstance(info, dict):
        return False
    if info.get("holder"):
        return True
    for w in info.get("waiters") or []:
        text = f"{w.get('owner', '')} {w.get('purpose', '')}".lower()
        if any(tok in text for tok in LUNAR_WAITERS):
            return True
    return False


def wait_for_lunar_clear(
    *,
    key: str = DEFAULT_LUNAR_KEY,
    wait_s: float = 180.0,
    poll_s: float = 5.0,
    offline_test: bool = False,
    home_lock_fn: Callable[[str], dict[str, Any]] | None = None,
    winbox_tasks_busy_fn: Callable[[], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> None:
    """Wait politely while LuNar (home:winbox:9285) or ApprovedReply_*/MooniexLine_* tasks are active."""
    if home_lock_fn is None:
        from tools import home_lock as _hl

        def _query(k: str) -> dict[str, Any]:
            st_fn = getattr(_hl, "status", None)
            st = st_fn(k) if callable(st_fn) else None
            qs = _hl.queue_status(k)
            if isinstance(st, dict) and st.get("holder") and not qs.get("holder"):
                qs = {**qs, "holder": st["holder"]}
            return qs

        home_lock_fn = _query

    deadline = clock_fn() + max(0.0, wait_s)
    while True:
        busy = False
        reason = ""
        try:
            info = home_lock_fn(key)
            if _is_lunar_busy(info):
                busy = True
                reason = f"LuNar active on {key}"
        except Exception as exc:  # noqa: BLE001
            if not offline_test:
                raise PipeError(f"cannot verify LuNar lock {key} (fail-closed): {exc}", EXIT_QUEUE_TIMEOUT) from exc
        if not busy and winbox_tasks_busy_fn is not None:
            if winbox_tasks_busy_fn():
                busy = True
                reason = "Winbox ApprovedReply_*/MooniexLine_* task running"
        if not busy:
            return
        if clock_fn() >= deadline:
            raise PipeError(f"timed out waiting for LuNar clear after {int(wait_s)}s ({reason})", EXIT_QUEUE_TIMEOUT)
        sleep_fn(poll_s)


# ---- Gate 1: Preflight & /run Card Builders -------------------------------------------------

@dataclass(frozen=True)
class RoomProbe:
    canonical_group: str
    slug: str
    post_key: str


@dataclass
class PreflightResult:
    alias: str
    canonical_group: str
    slug: str
    account: str
    text_file: str
    text_bytes: bytes
    bubbles: list[str]
    text_sha256: str
    text_md5: str
    images: list[dict[str, Any]]
    post_key: str
    adhoc: bool
    duplicate_skipped_perm: bool = False
    scheduled_at_utc: str | None = None
    scheduled_at_th: str | None = None

    def to_summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": True,
            "pipe_id": PIPE_ID,
            "group_alias": self.alias,
            "canonical_group": self.canonical_group,
            "group_slug": self.slug,
            "account_sentinel": self.account,
            "post_key": self.post_key,
            "bubble_count": len(self.bubbles),
            "text_sha256": self.text_sha256,
            "text_md5": self.text_md5,
            "image_count": len(self.images),
            "image_sha256s": [img["sha256"] for img in self.images],
            "images": self.images,
            "adhoc": self.adhoc,
            "duplicate_skipped_perm": self.duplicate_skipped_perm,
        }
        if self.scheduled_at_utc:
            out["scheduled_at_utc"] = self.scheduled_at_utc
        if self.scheduled_at_th:
            out["scheduled_at_th"] = self.scheduled_at_th
        return out


def run_preflight(
    *,
    group: str,
    text_file: Path,
    images: list[Path] | None = None,
    account: str = ACCOUNT_SENTINEL,
    adhoc: bool = False,
    dry_run: bool = False,
    incidents_dir: Path | None = None,
    queue_db: Path = QUEUE_DB_PATH,
    check_text_fn: Callable[[Path], None] = run_check_post_text,
    expect_text_sha256: str = "",
    expect_image_sha256s: list[str] | None = None,
    at: str | None = None,
) -> PreflightResult:
    alias, canonical, slug = resolve_group(group)
    acct = assert_account_mentor_g(account)
    sched_utc: str | None = None
    sched_th: str | None = None
    if at is not None and str(at).strip():
        sched_utc, sched_th = parse_scheduled_at(at)

    if send_incidents.is_pipe_paused(PIPE_ID, state_dir=incidents_dir):
        raise PipeError(f"pipe {PIPE_ID} is PAUSED by send_incidents; inspect and clear before posting", EXIT_PAUSED_OR_HASH)

    if not text_file.is_file():
        raise PipeError(f"text file not found: {text_file}", EXIT_REFUSED)
    raw_bytes = text_file.read_bytes()
    bubbles = validate_message_text(raw_bytes)
    text_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    text_md5 = hashlib.md5(raw_bytes).hexdigest().upper()
    if expect_text_sha256 and text_sha256.lower() != expect_text_sha256.strip().lower():
        raise PipeError(
            f"text SHA-256 mismatch: expected {expect_text_sha256}, got {text_sha256}",
            EXIT_PAUSED_OR_HASH,
        )

    check_text_fn(text_file)

    img_meta = validate_images(list(images or []))
    if expect_image_sha256s is not None:
        if len(expect_image_sha256s) != len(img_meta):
            raise PipeError("image count does not match --expect-image-sha256 count", EXIT_PAUSED_OR_HASH)
        for idx, (exp, meta) in enumerate(zip(expect_image_sha256s, img_meta)):
            if exp and meta["sha256"].lower() != exp.strip().lower():
                raise PipeError(f"image[{idx}] SHA-256 mismatch: expected {exp}, got {meta['sha256']}", EXIT_PAUSED_OR_HASH)

    dup_skipped_perm = False
    if queue_db.exists() or not dry_run:
        try:
            dup = PostQueue(queue_db).has_recent_duplicate(text_sha256)
            if dup:
                raise PipeError(
                    f"duplicate post detected within {DUPLICATE_WINDOW_DAYS}d (key={dup['post_key']} group={dup['group_slug']})",
                    EXIT_REFUSED,
                )
        except PermissionError:
            if not dry_run:
                raise
            dup_skipped_perm = True
        except sqlite3.OperationalError:
            if not dry_run:
                raise
            dup_skipped_perm = True

    post_key = compute_post_key(canonical, text_sha256, [i["sha256"] for i in img_meta], adhoc)
    return PreflightResult(
        alias=alias,
        canonical_group=canonical,
        slug=slug,
        account=acct,
        text_file=str(text_file.resolve()),
        text_bytes=raw_bytes,
        bubbles=bubbles,
        text_sha256=text_sha256,
        text_md5=text_md5,
        images=img_meta,
        post_key=post_key,
        adhoc=adhoc,
        duplicate_skipped_perm=dup_skipped_perm,
        scheduled_at_utc=sched_utc,
        scheduled_at_th=sched_th,
    )


def card_command(pf: PreflightResult) -> str:
    parts = [
        ".venv/bin/python",
        "tools/line_group_post.py",
        "send",
        "--from-run-card",
        f"--group={pf.alias}",
        f"--text-file={pf.text_file}",
        f"--expect-text-sha256={pf.text_sha256}",
    ]
    for img in pf.images:
        parts.append(f"--image={img['path']}")
        parts.append(f"--expect-image-sha256={img['sha256']}")
    if pf.scheduled_at_th:
        parts.append(f"--at={pf.scheduled_at_th}")
    if pf.adhoc:
        parts.append("--adhoc")
    return f"cd {REPO_ROOT} && " + " ".join(shlex.quote(p) for p in parts)


def build_ask_run_argv(pf: PreflightResult, *, why: str, quiet: bool = False) -> list[str]:
    cmd = card_command(pf)
    what = _fit(f"โพสต์ LINE {pf.alias}", 40)
    does = _fit(f"{len(pf.bubbles)} ข้อความ + {len(pf.images)} รูป (Mentor.G)", 70)
    if pf.scheduled_at_th:
        when_disp = pf.scheduled_at_th[:16]
        impact = _fit(f"ตั้งคิวส่งเข้า {pf.alias} เวลา {when_disp} TH", 70)
        when_field = f"ตั้งเวลาส่งอัตโนมัติ: {when_disp} TH"
        expected = "ล็อกไฟล์ SHA-256 เข้าคิวตั้งเวลาส่งอัตโนมัติสำเร็จ"
    else:
        impact = _fit(f"สมาชิกกลุ่ม {pf.alias} เห็นทันที", 70)
        when_field = "ทันทีเมื่อกดอนุมัติ"
        expected = "Keep Memo ผ่าน + ห้องตรง + ส่งครบ"
    fields = {
        "title": what,
        "channel": f"LINE OpenChat {pf.canonical_group}",
        "when": when_field,
        "hashtags": "Mentor.G (G.)",
    }
    argv = [
        sys.executable,
        str(REPO_ROOT / "tools" / "ask_run.py"),
        "create",
        "--host", "contabo",
        "--risk", "amber",
        "--timeout", "600",
        "--template", "post",
        "--fields", json.dumps(fields, ensure_ascii=False),
        "--no-spend", "LINE OpenChat post via Mentor.G; spends nothing",
        "--what", what,
        "--does", does,
        "--impact", impact,
        "--why", _fit(why, 200),
        "--expected", expected,
        "--command", cmd,
    ]
    if quiet:
        argv.append("--quiet")
    return argv


def unsend_card_command(post_key: str) -> str:
    if not _POST_KEY_RE.fullmatch(post_key or ""):
        raise PipeError(f"invalid post key {post_key!r} (expected 16 lowercase hex)", EXIT_REFUSED)
    return (
        f"cd {REPO_ROOT} && "
        + " ".join(shlex.quote(p) for p in [
            ".venv/bin/python", "tools/line_group_post.py", "unsend", "--from-run-card", f"--key={post_key}",
        ])
    )


def build_unsend_ask_run_argv(post_key: str, *, why: str, quiet: bool = False) -> list[str]:
    cmd = unsend_card_command(post_key)
    what = _fit(f"ยกเลิกโพสต์ LINE {post_key[:8]}", 40)
    does = _fit(f"unsend โพสต์ key={post_key} บน Winbox", 70)
    impact = _fit("ลบข้อความที่โพสต์ไปแล้วออกจากกลุ่ม", 70)
    fields = {
        "title": what,
        "channel": "LINE OpenChat (Mentor.G)",
        "when": "ทันทีเมื่อกดอนุมัติ",
        "hashtags": f"unsend {post_key}",
    }
    argv = [
        sys.executable,
        str(REPO_ROOT / "tools" / "ask_run.py"),
        "create",
        "--host", "contabo",
        "--risk", "amber",
        "--timeout", "600",
        "--template", "post",
        "--fields", json.dumps(fields, ensure_ascii=False),
        "--no-spend", "unsend rollback on Winbox; spends nothing",
        "--what", what,
        "--does", does,
        "--impact", impact,
        "--why", _fit(why, 200),
        "--expected", "unsend ครบและเก็บภาพหลักฐานแล้ว",
        "--command", cmd,
    ]
    if quiet:
        argv.append("--quiet")
    return argv


# ---- Winbox Transport Helpers (Real Defaults, Injectable for Offline Tests) ----------------

def _win_ps(script: str) -> str:
    cp = subprocess.run(
        ["ssh", "winbox", "powershell -NoProfile -Command -"],
        input=script,
        text=True,
        capture_output=True,
        timeout=58,
        check=False,
    )
    if cp.returncode != 0:
        raise PipeError(f"winbox powershell failed ({cp.returncode}): {(cp.stderr or '').strip()}", EXIT_QUEUE_TIMEOUT)
    return cp.stdout


def _win_scp(*args: str) -> None:
    subprocess.run(["scp", "-q", *args], check=True, timeout=58, capture_output=True)


def _check_ceo_hold() -> None:
    cp = subprocess.run(["bash", str(PC_LEASE_SH), "ceo-check"], capture_output=True, text=True, timeout=30, check=False)
    if cp.returncode != 0:
        raise PipeError("CEO currently holds Winbox (pc-lease ceo-check refused)", EXIT_CEO_HOLD)


def _take_pc_lease(who: str, minutes: int = 15) -> None:
    cp = subprocess.run(
        ["bash", str(PC_LEASE_SH), "take", "--who", who, "--minutes", str(minutes)],
        capture_output=True,
        text=True,
        timeout=35,
        check=False,
    )
    if cp.returncode != 0:
        raise PipeError(f"pc-lease take refused ({cp.returncode}): {(cp.stderr or cp.stdout).strip()}", EXIT_CEO_HOLD)


def _give_back_pc_lease() -> None:
    subprocess.run(["bash", str(PC_LEASE_SH), "give-back"], capture_output=True, text=True, timeout=35, check=False)


def _winbox_tasks_busy() -> bool:
    out = _win_ps(
        "Get-ScheduledTask | Where-Object { ($_.TaskName -like 'ApprovedReply_*' -or $_.TaskName -like 'MooniexLine_*') -and $_.State -eq 'Running' } | Select-Object -ExpandProperty TaskName\n"
    )
    return bool(out.strip())


def _deploy_winbox_helper(local_path: Path = LOCAL_HELPER_PATH) -> str:
    if not local_path.is_file():
        raise PipeError(f"Winbox helper missing at {local_path}", EXIT_REFUSED)
    expect_sha = hashlib.sha256(local_path.read_bytes()).hexdigest().upper()
    fwd = WIN_HELPER_PATH.replace("\\", "/")
    _win_ps(f"New-Item -ItemType Directory -Force '{WIN_HELPER_DIR}' | Out-Null\n")
    _win_scp(str(local_path), f"winbox:{fwd}")
    got_sha = _win_ps(f"(Get-FileHash -Algorithm SHA256 -Path '{WIN_HELPER_PATH}').Hash\n").strip().upper()
    if got_sha != expect_sha:
        raise PipeError(f"Winbox helper SHA-256 mismatch: expected {expect_sha}, got {got_sha}", EXIT_PAUSED_OR_HASH)
    return expect_sha


def _run_session1_task(
    *,
    task_name: str,
    exe: str,
    arguments: str,
    win_dir: str,
    local_dir: Path,
    wait_for_result: bool = True,
    max_polls: int = 30,
    poll_s: float = 4.0,
) -> dict[str, Any]:
    fwd = win_dir.replace("\\", "/")
    result_path = local_dir / f"{task_name}.result.json"
    _win_ps(f"""$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
$a=New-ScheduledTaskAction -Execute '{exe}' -Argument '{arguments.replace("'", "''")}' -WorkingDirectory '{WIN_REPO}'
$p=New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive
$s=New-ScheduledTaskSettingsSet -Priority 4 -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
Register-ScheduledTask -TaskName {task_name} -Action $a -Principal $p -Settings $s -Force | Out-Null
Start-ScheduledTask {task_name}
""")
    if not wait_for_result:
        time.sleep(5.0)
        try:
            _win_scp(f"winbox:{fwd}/result.json", str(result_path))
            return json.loads(result_path.read_text(encoding="utf-8-sig"))
        except (subprocess.SubprocessError, OSError, ValueError):
            return {"ok": True}
    ended = False
    for _ in range(max_polls):
        time.sleep(poll_s)
        try:
            ended = _win_ps(f"(Get-ScheduledTask {task_name}).State\n").strip() == "Ready"
        except PipeError:
            continue
        if ended:
            break
    try:
        if ended:
            _win_scp(f"winbox:{fwd}/result.json", str(result_path))
            return json.loads(result_path.read_text(encoding="utf-8-sig"))
        return {"ok": False, "error": "task_timeout"}
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"result_missing:{exc}"}
    finally:
        if ended:
            try:
                _win_ps(f"Unregister-ScheduledTask {task_name} -Confirm:$false\n")
            except PipeError:
                pass


class WinboxOps:
    """Default production Winbox operations (subclassed/replaced in offline tests)."""

    def check_ceo_hold(self) -> None:
        _check_ceo_hold()

    def deploy_helper(self) -> str:
        return _deploy_winbox_helper()

    def tasks_busy(self) -> bool:
        return _winbox_tasks_busy()

    def take_lease(self, who: str, minutes: int = 15) -> None:
        _take_pc_lease(who, minutes=minutes)

    def give_back_lease(self) -> None:
        _give_back_pc_lease()

    def peek(self, post_key: str, local_dir: Path, attempt: int) -> dict[str, Any]:
        win_dir = f"{WIN_REPO}\\state\\jobs\\pipe-peek-{post_key}-{attempt}"
        fwd = win_dir.replace("\\", "/")
        shot_dir = win_dir + "\\shots"
        job = {"shot_dir": shot_dir, "result_json": win_dir + "\\result.json", "state_dir": WIN_REPO + "\\state", "launch_if_closed": True}
        local_dir.mkdir(parents=True, exist_ok=True)
        job_path = local_dir / f"peek-{attempt}.job.json"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        _win_ps(f"New-Item -ItemType Directory -Force '{shot_dir}' | Out-Null\n")
        _win_scp(str(job_path), f"winbox:{fwd}/job.json")
        res = _run_session1_task(
            task_name=f"LinePipePeek_{post_key}_{attempt}",
            exe=f"{WIN_REPO}\\.venv\\Scripts\\pythonw.exe",
            arguments=f'"{WIN_HELPER_PATH}" --mode peek --job-json "{win_dir}\\job.json"',
            win_dir=win_dir,
            local_dir=local_dir,
            max_polls=15,
            poll_s=2.0,
        )
        try:
            _win_scp(f"winbox:{fwd}/shots/shot-peek.png", str(local_dir / "shot-peek.png"))
        except subprocess.SubprocessError:
            pass
        return res

    def open_relay(self, post_key: str, local_dir: Path, by_session: str) -> dict[str, Any]:
        win_dir = f"{WIN_REPO}\\state\\jobs\\pipe-relay-{post_key}"
        fwd = win_dir.replace("\\", "/")
        shot_dir = win_dir + "\\shots"
        job = {
            "shot_dir": shot_dir,
            "result_json": win_dir + "\\result.json",
            "by_session": by_session,
            "relay_home": "line-desktop-win",
            "relay_port": 18985,
            "relay_ttl_s": 900,
        }
        local_dir.mkdir(parents=True, exist_ok=True)
        job_path = local_dir / "relay.job.json"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        _win_ps(f"New-Item -ItemType Directory -Force '{shot_dir}' | Out-Null\n")
        _win_scp(str(job_path), f"winbox:{fwd}/job.json")
        res = _run_session1_task(
            task_name=f"LinePipeRelay_{post_key}",
            exe=f"{WIN_REPO}\\.venv\\Scripts\\pythonw.exe",
            arguments=f'"{WIN_HELPER_PATH}" --mode open-relay --job-json "{win_dir}\\job.json"',
            win_dir=win_dir,
            local_dir=local_dir,
            wait_for_result=False,
        )
        try:
            _win_scp(f"winbox:{fwd}/shots/shot-peek.png", str(local_dir / "shot-peek.png"))
        except subprocess.SubprocessError:
            pass
        (local_dir / "relay_info.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return res

    def stage_payload(self, pf: PreflightResult, local_dir: Path) -> dict[str, Any]:
        win_dir = f"{WIN_REPO}\\state\\jobs\\pipe-post-{pf.post_key}"
        fwd = win_dir.replace("\\", "/")
        _win_ps(f"New-Item -ItemType Directory -Force '{win_dir}\\shots' | Out-Null\n")
        msg_path = local_dir / "message.txt"
        msg_path.write_bytes(pf.text_bytes)
        _win_scp(str(msg_path), f"winbox:{fwd}/message_utf8.txt")
        remote_images: list[str] = []
        for idx, img in enumerate(pf.images):
            rname = f"img_{idx}{Path(img['name']).suffix.lower()}"
            _win_scp(img["path"], f"winbox:{fwd}/{rname}")
            remote_images.append(f"{win_dir}\\{rname}")
        # Gate 5: verify SHA-256 and MD5 of staged text + images directly on Winbox.
        got_txt_sha = _win_ps(f"(Get-FileHash -Algorithm SHA256 -Path '{win_dir}\\message_utf8.txt').Hash\n").strip().upper()
        got_txt_md5 = _win_ps(f"(Get-FileHash -Algorithm MD5 -Path '{win_dir}\\message_utf8.txt').Hash\n").strip().upper()
        if got_txt_sha != pf.text_sha256.upper() or got_txt_md5 != pf.text_md5.upper():
            raise PipeError("staged message_utf8.txt checksum mismatch on Winbox", EXIT_PAUSED_OR_HASH)
        for idx, (img, rpath) in enumerate(zip(pf.images, remote_images)):
            got_sha = _win_ps(f"(Get-FileHash -Algorithm SHA256 -Path '{rpath}').Hash\n").strip().upper()
            got_md5 = _win_ps(f"(Get-FileHash -Algorithm MD5 -Path '{rpath}').Hash\n").strip().upper()
            if got_sha != img["sha256"].upper() or got_md5 != img["md5"].upper():
                raise PipeError(f"staged image[{idx}] checksum mismatch on Winbox", EXIT_PAUSED_OR_HASH)
        return {"win_dir": win_dir, "text_path": f"{win_dir}\\message_utf8.txt", "images": remote_images}

    def keep_memo_drytest(
        self,
        pf: PreflightResult | RoomProbe,
        staged: dict[str, Any],
        local_dir: Path,
        *,
        no_send: bool = False,
    ) -> dict[str, Any]:
        win_dir = f"{staged['win_dir']}\\keep-memo"
        fwd = win_dir.replace("\\", "/")
        shot_dir = win_dir + "\\shots"
        job = {
            "post_key": pf.post_key,
            "image_path": staged["images"][0] if staged.get("images") else "",
            "keep_memo_no_send": bool(no_send),
            "shot_dir": shot_dir,
            "result_json": win_dir + "\\result.json",
        }
        job_path = local_dir / "keep-memo.job.json"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        _win_ps(f"New-Item -ItemType Directory -Force '{shot_dir}' | Out-Null\n")
        _win_scp(str(job_path), f"winbox:{fwd}/job.json")
        res = _run_session1_task(
            task_name=f"LinePipeKM_{pf.post_key}",
            exe=f"{WIN_REPO}\\.venv\\Scripts\\pythonw.exe",
            arguments=f'"{WIN_HELPER_PATH}" --mode keep-memo-drytest --job-json "{win_dir}\\job.json"',
            win_dir=win_dir,
            local_dir=local_dir,
            max_polls=30,
            poll_s=2.5,
        )
        for shot_name in ("shot-keep-memo.png", "shot-keep-memo-open.png"):
            try:
                _win_scp(f"winbox:{fwd}/shots/{shot_name}", str(local_dir / shot_name))
            except subprocess.SubprocessError:
                pass
        return res

    def build_open_group_job(self, pf: PreflightResult | RoomProbe, win_dir: str, *, now: datetime | None = None) -> dict[str, Any]:
        ref = now or datetime.now(timezone.utc)
        return {
            "mode": "open",
            "group": pf.canonical_group,
            "screen_guard": True,
            "on_game": "wait",
            "assume_leased": True,
            "deadline": (ref + timedelta(minutes=15)).isoformat(),
            "shot_dir": win_dir + "\\shots",
            "result_json": win_dir + "\\result.json",
            "env_file": WIN_REPO + "\\.env",
        }

    def ocr_remote_header(self, post_key: str, win_image_path: str, local_dir: Path) -> str:
        ocr_dir = f"{WIN_REPO}\\state\\jobs\\pipe-ocr-{post_key}"
        fwd = ocr_dir.replace("\\", "/")
        job = {"image_path": win_image_path, "result_json": ocr_dir + "\\result.json"}
        job_path = local_dir / "ocr-header.job.json"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        _win_ps(f"New-Item -ItemType Directory -Force '{ocr_dir}' | Out-Null\n")
        _win_scp(str(job_path), f"winbox:{fwd}/job.json")
        res = _run_session1_task(
            task_name=f"LinePipeOCR_{post_key}",
            exe=f"{WIN_REPO}\\.venv\\Scripts\\pythonw.exe",
            arguments=f'"{WIN_HELPER_PATH}" --mode ocr-header --job-json "{ocr_dir}\\job.json"',
            win_dir=ocr_dir,
            local_dir=local_dir,
            max_polls=12,
            poll_s=2.0,
        )
        return str(res.get("header_text") or "").strip() if res.get("ok") else ""

    def open_group(self, pf: PreflightResult | RoomProbe, staged: dict[str, Any], local_dir: Path) -> dict[str, Any]:
        win_dir = f"{staged['win_dir']}\\open"
        fwd = win_dir.replace("\\", "/")
        job = self.build_open_group_job(pf, win_dir)
        job_path = local_dir / "open.job.json"
        job_path.write_text(json.dumps(job), encoding="utf-8")
        _win_ps(f"New-Item -ItemType Directory -Force '{win_dir}\\shots' | Out-Null\n")
        _win_scp(str(job_path), f"winbox:{fwd}/job.json")
        res = _run_session1_task(
            task_name=f"LinePipeOpen_{pf.post_key}",
            exe=f"{WIN_REPO}\\.venv\\Scripts\\pythonw.exe",
            arguments=f'-m agent.post_once --job-json "{win_dir}\\job.json"',
            win_dir=win_dir,
            local_dir=local_dir,
            max_polls=30,
            poll_s=3.0,
        )
        try:
            _win_scp(f"winbox:{fwd}/shots/shot-open.png", str(local_dir / "shot-open.png"))
        except subprocess.SubprocessError:
            pass
        if res.get("ok") and not str(res.get("header_text") or "").strip():
            ocr_text = self.ocr_remote_header(pf.post_key, f"{win_dir}\\shots\\shot-open.png", local_dir)
            if ocr_text:
                res["header_text"] = ocr_text
                res["header_source"] = "tesseract_ocr"
        return res

    def post_group(self, pf: PreflightResult, staged: dict[str, Any], local_dir: Path) -> dict[str, Any]:
        win_dir = staged["win_dir"]
        fwd = win_dir.replace("\\", "/")
        now = datetime.now(timezone.utc)
        job = {
            "mode": "post",
            "group": pf.canonical_group,
            "text_file": staged["text_path"],
            "expect_md5": pf.text_md5.upper(),
            "images": staged.get("images") or [],
            "raw": True,
            "split_bubbles": True,
            "adhoc": bool(pf.adhoc),
            "screen_guard": True,
            "on_game": "wait",
            "assume_leased": True,
            "deadline": (now + timedelta(minutes=25)).isoformat(),
            "slot_name": "coo-line-group-post",
            "post_id": int(now.strftime("%Y%m%d%H%M")),
            "shot_dir": win_dir + "\\shots",
            "result_json": win_dir + "\\result.json",
            "env_file": WIN_REPO + "\\.env",
        }
        job_path = local_dir / "post.job.json"
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _win_scp(str(job_path), f"winbox:{fwd}/job.json")
        res = _run_session1_task(
            task_name=f"LinePipePost_{pf.post_key}",
            exe=f"{WIN_REPO}\\.venv\\Scripts\\pythonw.exe",
            arguments=f'-m agent.post_once --job-json "{win_dir}\\job.json"',
            win_dir=win_dir,
            local_dir=local_dir,
            max_polls=60,
            poll_s=5.0,
        )
        for shot_name in ("shot-open.png", "shot-pasted.png", "shot-sent.png"):
            try:
                _win_scp(f"winbox:{fwd}/shots/{shot_name}", str(local_dir / shot_name))
            except subprocess.SubprocessError:
                pass
        return res

    def unsend_group(self, post_key: str, job_data: dict[str, Any], body: bytes, local_dir: Path) -> dict[str, Any]:
        win_dir = f"{WIN_REPO}\\state\\jobs\\pipe-unsend-{post_key}"
        fwd = win_dir.replace("\\", "/")
        unsend_dir = local_dir / "unsend"
        unsend_dir.mkdir(parents=True, exist_ok=True)
        (unsend_dir / "message.txt").write_bytes(body)
        md5_hex = hashlib.md5(body).hexdigest().upper()
        bubbles = len([ln for ln in body.decode("utf-8-sig").splitlines() if ln.strip()])
        img_count = len(job_data.get("images") or [])
        now = datetime.now(timezone.utc)
        u_job = {
            "mode": "unsend",
            "group": job_data["canonical_group"],
            "text_file": win_dir + "\\message.txt",
            "expect_md5": md5_hex,
            "max_unsend": bubbles + img_count,
            "screen_guard": True,
            "on_game": "wait",
            "assume_leased": True,
            "deadline": (now + timedelta(minutes=25)).isoformat(),
            "shot_dir": win_dir + "\\shots",
            "result_json": win_dir + "\\result.json",
            "env_file": WIN_REPO + "\\.env",
        }
        job_path = unsend_dir / "job.json"
        job_path.write_text(json.dumps(u_job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _win_ps(f"New-Item -ItemType Directory -Force '{win_dir}\\shots' | Out-Null\n")
        _win_scp(str(unsend_dir / "message.txt"), str(job_path), f"winbox:{fwd}/")
        res = _run_session1_task(
            task_name=f"LinePipeUnsend_{post_key}",
            exe=f"{WIN_REPO}\\.venv\\Scripts\\pythonw.exe",
            arguments=f'-m agent.post_once --job-json "{win_dir}\\job.json"',
            win_dir=win_dir,
            local_dir=unsend_dir,
            max_polls=45,
            poll_s=5.0,
        )
        for shot_name in ("shot-open.png", "shot-sent.png"):
            try:
                _win_scp(f"winbox:{fwd}/shots/{shot_name}", str(unsend_dir / shot_name))
            except subprocess.SubprocessError:
                pass
        return res


# ---- End-to-End Safe Send & Unsend Orchestrators -------------------------------------------

def check_rooms(
    *, ops: WinboxOps | None = None, root: Path = WORK_ROOT,
    home_lock_fn: Callable[[str], dict[str, Any]] | None = None,
) -> list[str]:
    """Check the live UI without staging a post, sending or changing the incident state."""
    win = ops or WinboxOps()
    wait_for_lunar_clear(home_lock_fn=home_lock_fn, winbox_tasks_busy_fn=win.tasks_busy)
    win.check_ceo_hold()
    key = secrets.token_hex(8)
    folder = root / f"room-check-{key}"
    folder.mkdir(mode=0o700)
    checked = []
    win.take_lease(f"{PIPE_ID}:check:{key}", minutes=15)
    try:
        win.deploy_helper()
        peek = win.peek(key, folder, 1)
        if not peek.get("ok") or peek.get("line_state") != "logged_in_ready":
            raise PipeError("LINE is not ready for a room check", EXIT_REFUSED)
        assert_account_mentor_g(peek.get("account_sentinel") or "")
        for canonical, slug in ALLOWED_OPENCHATS.values():
            win.check_ceo_hold()
            target = RoomProbe(canonical, slug, secrets.token_hex(8))
            local = folder / slug
            local.mkdir(mode=0o700)
            staged = {"win_dir": f"{WIN_REPO}\\state\\jobs\\pipe-check-{target.post_key}"}
            if not checked:
                memo = win.keep_memo_drytest(target, staged, local, no_send=True)
                if not memo.get("ok") or memo.get("canary_sent") or str(memo.get("header_text")).strip().lower() != "keep memo":
                    raise PipeError("Keep Memo dry check failed", EXIT_KEEP_MEMO_FAILED)
            opened = win.open_group(target, staged, local)
            header = str(opened.get("header_text") or "").casefold()
            matches = [name for name, titles in send_incidents.LINE_ROOM_ALLOWLIST.items()
                       if any(title.casefold() in header for title in titles)]
            if not opened.get("ok") or matches != [slug] or not (local / "shot-open.png").is_file():
                raise PipeError(f"Room check failed: {slug}; evidence: {local}", EXIT_WRONG_ROOM)
            checked.append(slug)
            print(f"Verified {slug}: {local / 'shot-open.png'}", flush=True)
    finally:
        win.give_back_lease()
    return checked


def execute_send(
    pf: PreflightResult,
    *,
    from_run_card: bool,
    relay_on_logout: bool = True,
    keep_memo_check: bool = True,
    keep_memo_no_send: bool = False,
    queue_wait_s: float = 600.0,
    lunar_wait_s: float = 180.0,
    offline_test: bool = False,
    posts_dir: Path = POSTS_DIR,
    queue_db: Path = QUEUE_DB_PATH,
    incidents_dir: Path | None = None,
    ops: WinboxOps | None = None,
    home_lock_fn: Callable[[str], dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    by_session: str = "coo-pipe",
) -> dict[str, Any]:
    if not from_run_card:
        raise PipeError("send requires --from-run-card (run only from an approved /run card)", EXIT_REFUSED)

    win = ops or WinboxOps()
    q = PostQueue(queue_db)
    q.reap_stale()
    holder = f"{PIPE_ID}:{os.environ.get('RUN_CARD_ID') or 'manual'}"
    local_dir = posts_dir / pf.post_key
    local_dir.mkdir(parents=True, exist_ok=True)
    run_card_id = (os.environ.get("RUN_CARD_ID") or "").strip()

    job_meta = {
        "post_key": pf.post_key,
        "pipe_id": PIPE_ID,
        "run_card_id": run_card_id,
        "group_alias": pf.alias,
        "canonical_group": pf.canonical_group,
        "group_slug": pf.slug,
        "account_sentinel": pf.account,
        "text_sha256": pf.text_sha256,
        "expect_md5": pf.text_md5,
        "bubble_count": len(pf.bubbles),
        "images": pf.images,
        "adhoc": pf.adhoc,
        "created_at": _utc_now_iso(),
    }
    (local_dir / "job.json").write_text(json.dumps(job_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (local_dir / "message.txt").write_bytes(pf.text_bytes)

    ticket_id = q.enqueue(
        post_key=pf.post_key,
        group_slug=pf.slug,
        canonical_group=pf.canonical_group,
        holder=holder,
        text_sha256=pf.text_sha256,
    )
    lease_held = False
    final_state = "failed"
    final_detail = ""
    try:
        # Gate 3A: FIFO queue order
        q.wait_turn(ticket_id, wait_s=queue_wait_s, sleep_fn=sleep_fn)

        # Gate 3B: LuNar non-collision before touching Winbox desktop lease
        wait_for_lunar_clear(
            key=DEFAULT_LUNAR_KEY,
            wait_s=lunar_wait_s,
            offline_test=offline_test,
            home_lock_fn=home_lock_fn,
            winbox_tasks_busy_fn=win.tasks_busy,
            sleep_fn=sleep_fn,
        )

        # Gate 2A: CEO hold check + lease + SHA-256 helper deploy
        win.check_ceo_hold()
        win.take_lease(f"{PIPE_ID}:{pf.post_key}", minutes=15)
        lease_held = True
        q.mark_running(ticket_id)
        helper_sha = win.deploy_helper()

        # Gate 2B: 4x6s cold-start peek loop + Account sentinel lock
        peek_res: dict[str, Any] = {}
        for attempt in range(1, 5):
            peek_res = win.peek(pf.post_key, local_dir, attempt)
            sentinel = str(peek_res.get("account_sentinel") or "").strip()
            if sentinel:
                assert_account_mentor_g(sentinel)
            if peek_res.get("line_state") == "logged_in_ready":
                break
            if peek_res.get("line_state") == "login_required":
                break
            if attempt < 4:
                sleep_fn(6.0)

        line_state = str(peek_res.get("line_state") or "")
        if line_state == "login_required":
            if relay_on_logout:
                relay = win.open_relay(pf.post_key, local_dir, by_session)
                rq_id = str(relay.get("rq_id") or "rq-pending")
                final_state = "aborted"
                final_detail = f"LINE_LOGIN_RELAY_OPENED {rq_id}"
                raise PipeError(f"LINE_LOGIN_RELAY_OPENED {rq_id} {RELAY_URL}", EXIT_RELAY_OPENED)
            final_state = "aborted"
            final_detail = "line_login_required"
            raise PipeError("LINE on Winbox requires login (0 bubbles sent)", EXIT_RELAY_OPENED)
        if line_state != "logged_in_ready":
            final_state = "aborted"
            final_detail = f"line_not_ready:{line_state}"
            raise PipeError(f"LINE Desktop is not ready ({line_state or 'unknown'})", EXIT_QUEUE_TIMEOUT)

        # Gate 5A: stage & verify checksums on Winbox
        staged = win.stage_payload(pf, local_dir)

        # Gate 4: mandatory Keep Memo UI/UX dry-test before real group
        if keep_memo_check:
            km = win.keep_memo_drytest(pf, staged, local_dir, no_send=keep_memo_no_send)
            km_hdr = str(km.get("header_text") or "")
            km_ok_room = False
            if km.get("ok"):
                km_ok_room, km_room_msg = send_incidents.verify_line_room_match(
                    expected_room="keep_memo",
                    observed_peek=f"OK {km_hdr}",
                    state_dir=incidents_dir,
                    pipe_id=PIPE_ID,
                )
            else:
                km_room_msg = str(km.get("error") or "keep_memo_failed")
            if not km.get("ok") or not km_ok_room:
                final_state = "aborted"
                final_detail = f"KEEP_MEMO_DRYTEST_FAILED:{km_room_msg}"
                raise PipeError(f"KEEP_MEMO_DRYTEST_FAILED: {km_room_msg}", EXIT_KEEP_MEMO_FAILED)

        # Gate 5B: open target room and verify header matches expected allowlisted room
        opened = win.open_group(pf, staged, local_dir)
        header_text = str(opened.get("header_text") or "")
        ok_room, room_msg = send_incidents.verify_line_room_match(
            expected_room=pf.slug,
            observed_peek=f"OK {header_text}" if opened.get("ok") else "",
            state_dir=incidents_dir,
            pipe_id=PIPE_ID,
        )
        if not ok_room:
            final_state = "aborted"
            final_detail = f"wrong_room:{room_msg}"
            raise PipeError(f"WRONG_ROOM_ABORTED (pipe auto-paused): {room_msg}", EXIT_WRONG_ROOM)

        # Gate 6: verified post + partial-send rollback guidance
        res = win.post_group(pf, staged, local_dir)
        res["helper_sha256"] = helper_sha
        res["post_key"] = pf.post_key
        res["run_card_id"] = run_card_id
        (local_dir / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        if res.get("partial"):
            send_incidents.record_send_incident(
                pipe_id=PIPE_ID,
                channel=f"line_openchat:{pf.slug}",
                kind="unconfirmed_send",
                expected_target_tag=pf.slug,
                actual_target_tag="partial_send",
                state_dir=incidents_dir,
                pause_pipe=True,
            )
            final_state = "failed"
            final_detail = "partial_send_paused"
            rollback = f"bash scripts/hub/org-python.sh tools/line_group_post.py raise-unsend --key {pf.post_key}"
            raise PipeError(f"PARTIAL_SEND: pipe paused. Rollback with: {rollback}", EXIT_PARTIAL_OR_UNCONFIRMED)

        acct_confirmed = str(res.get("account_confirmed") or "").strip()
        if not res.get("ok") or acct_confirmed not in ("G.", "Mentor.G") or not res.get("shot_sent"):
            final_state = "failed"
            final_detail = f"unconfirmed:{res.get('error') or 'missing_confirmation'}"
            raise PipeError(
                f"UNCONFIRMED_SEND: {final_detail} (do not resend blindly; check room or raise-unsend --key {pf.post_key})",
                EXIT_PARTIAL_OR_UNCONFIRMED,
            )

        final_state = "done"
        final_detail = f"sent bubbles={len(pf.bubbles)} images={len(pf.images)}"
        return res
    except PipeError as exc:
        if final_state == "failed" and not final_detail:
            final_detail = str(exc)
        raise
    finally:
        if lease_held:
            try:
                win.give_back_lease()
            except Exception:
                pass
        q.finish(ticket_id, final_state, final_detail)
        apply_sompong_perms(local_dir)


def execute_unsend(
    post_key: str,
    *,
    from_run_card: bool,
    queue_wait_s: float = 600.0,
    lunar_wait_s: float = 180.0,
    offline_test: bool = False,
    posts_dir: Path = POSTS_DIR,
    queue_db: Path = QUEUE_DB_PATH,
    ops: WinboxOps | None = None,
    home_lock_fn: Callable[[str], dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    if not from_run_card:
        raise PipeError("unsend requires --from-run-card", EXIT_REFUSED)
    if not _POST_KEY_RE.fullmatch(post_key or ""):
        raise PipeError(f"invalid post key {post_key!r}", EXIT_REFUSED)
    local_dir = posts_dir / post_key
    job_path = local_dir / "job.json"
    msg_path = local_dir / "message.txt"
    if not job_path.is_file() or not msg_path.is_file():
        raise PipeError(f"post {post_key} missing job.json or message.txt in {local_dir}", EXIT_REFUSED)
    job_data = json.loads(job_path.read_text(encoding="utf-8-sig"))
    body = msg_path.read_bytes()
    actual_md5 = hashlib.md5(body).hexdigest().upper()
    expect_md5 = str(job_data.get("expect_md5") or "").strip().upper()
    if not expect_md5 or actual_md5 != expect_md5:
        raise PipeError(f"post {post_key} MD5 mismatch: expected {expect_md5}, got {actual_md5}", EXIT_PAUSED_OR_HASH)

    win = ops or WinboxOps()
    q = PostQueue(queue_db)
    q.reap_stale()
    ticket_id = q.enqueue(
        post_key=f"u-{post_key[:14]}",
        group_slug=str(job_data.get("group_slug") or "unknown"),
        canonical_group=str(job_data.get("canonical_group") or ""),
        holder=f"{PIPE_ID}:unsend:{post_key}",
    )
    lease_held = False
    final_state = "failed"
    final_detail = ""
    try:
        q.wait_turn(ticket_id, wait_s=queue_wait_s, sleep_fn=sleep_fn)
        wait_for_lunar_clear(
            key=DEFAULT_LUNAR_KEY,
            wait_s=lunar_wait_s,
            offline_test=offline_test,
            home_lock_fn=home_lock_fn,
            winbox_tasks_busy_fn=win.tasks_busy,
            sleep_fn=sleep_fn,
        )
        win.check_ceo_hold()
        win.take_lease(f"{PIPE_ID}:unsend:{post_key}", minutes=15)
        lease_held = True
        q.mark_running(ticket_id)
        res = win.unsend_group(post_key, job_data, body, local_dir)
        (local_dir / "unsend_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not res.get("ok"):
            final_detail = f"unsend_failed:{res.get('error') or 'unknown'}"
            raise PipeError(f"UNSEND_FAILED: {final_detail}", EXIT_PARTIAL_OR_UNCONFIRMED)
        final_state = "done"
        final_detail = f"unsent key={post_key}"
        return res
    finally:
        if lease_held:
            try:
                win.give_back_lease()
            except Exception:
                pass
        q.finish(ticket_id, final_state, final_detail)
        apply_sompong_perms(local_dir)


def list_posts(posts_dir: Path = POSTS_DIR, *, limit: int = 20) -> list[dict[str, Any]]:
    if not posts_dir.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for entry in sorted(posts_dir.iterdir()):
        if not entry.is_dir() or not _POST_KEY_RE.fullmatch(entry.name):
            continue
        job_path = entry / "job.json"
        if not job_path.is_file():
            continue
        try:
            job = json.loads(job_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        res_ok = None
        res_path = entry / "result.json"
        if res_path.is_file():
            try:
                result = json.loads(res_path.read_text(encoding="utf-8-sig"))
                res_ok = (
                    isinstance(result, dict)
                    and result.get("post_key") == entry.name
                    and result.get("ok") is True
                    and not result.get("partial")
                    and result.get("account_confirmed") in ("G.", "Mentor.G")
                    and bool(result.get("shot_sent"))
                    and (entry / "shot-sent.png").is_file()
                )
            except (OSError, ValueError):
                res_ok = None
        rows.append({
            "key": entry.name,
            "created_at": str(job.get("created_at") or ""),
            "group_alias": str(job.get("group_alias") or ""),
            "group_slug": str(job.get("group_slug") or ""),
            "bubbles": int(job.get("bubble_count") or 0),
            "images": len(job.get("images") or []),
            "ok": res_ok,
        })
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return rows[: max(1, min(200, int(limit)))]


def _default_notify_scheduled(kind: str, subject: str, body: str) -> None:
    """Best-effort report/blocker letter to cmo and coo (zero C-level spoofing)."""
    try:
        from lib import mailbox
        from tools import agent_transport, mail_wake
    except Exception:
        return
    locks_dir = REPO_ROOT / "state" / "locks"
    prio = "urgent" if kind == "blocker" else "normal"
    for role in ("cmo", "coo"):
        try:
            active_file = locks_dir / f"{role}-active"
            if not active_file.is_file():
                continue
            sid = active_file.read_text(encoding="utf-8", errors="ignore").strip()
            if not sid:
                continue
            mailbox.send(role, sid, body, "system", PIPE_ID, kind=kind, prio=prio, subject=subject)
            woke = agent_transport.paseo_wake(role, sid, "LINE-SCHED", "line_group_post")
            if woke is None:
                try:
                    mail_wake.wake(f"{role}-{sid}", "LINE-SCHED")
                except Exception:
                    pass
        except Exception:
            continue


def stage_scheduled_post(
    pf: PreflightResult,
    *,
    from_run_card: bool,
    scheduled_dir: Path = SCHEDULED_DIR,
    run_card_id: str | None = None,
    by_session: str = "coo-pipe",
) -> dict[str, Any]:
    """Snapshot approved bytes into an immutable root-only folder (0700/0600, O_NOFOLLOW)."""
    if not from_run_card:
        raise PipeError("scheduled send requires --from-run-card (run only from an approved /run card)", EXIT_REFUSED)
    if not pf.scheduled_at_utc or not pf.scheduled_at_th:
        raise PipeError("scheduled_at timestamp missing on preflight result", EXIT_REFUSED)
    if not _POST_KEY_RE.fullmatch(pf.post_key):
        raise PipeError(f"invalid post_key {pf.post_key!r}", EXIT_REFUSED)

    if scheduled_dir.is_symlink():
        raise PipeError(f"refusing symlink scheduled dir: {scheduled_dir}", EXIT_PAUSED_OR_HASH)
    scheduled_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(scheduled_dir, 0o700)
    except OSError:
        pass

    payload_dir = scheduled_dir / f"payload-{pf.post_key}"
    if payload_dir.is_symlink():
        raise PipeError(f"refusing symlink payload dir: {payload_dir}", EXIT_PAUSED_OR_HASH)
    payload_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(payload_dir, 0o700)
    except OSError:
        pass

    msg_snap = payload_dir / "message.txt"
    if hashlib.sha256(pf.text_bytes).hexdigest().lower() != pf.text_sha256.lower():
        raise PipeError("approved text bytes do not match SHA-256", EXIT_PAUSED_OR_HASH)
    _write_bytes_atomic_private(msg_snap, pf.text_bytes, mode=0o600)

    snap_images: list[dict[str, Any]] = []
    for idx, img in enumerate(pf.images):
        src_path = Path(img["path"])
        raw = _read_regular_bytes_nofollow(src_path)
        got_sha = hashlib.sha256(raw).hexdigest()
        if got_sha.lower() != str(img["sha256"]).lower():
            raise PipeError(f"image[{idx}] changed during staging (TOCTOU SHA-256 mismatch)", EXIT_PAUSED_OR_HASH)
        ext = Path(img["name"]).suffix.lower()
        dest = payload_dir / f"img_{idx}{ext}"
        _write_bytes_atomic_private(dest, raw, mode=0o600)
        snap_images.append({
            "path": str(dest.resolve()),
            "sha256": got_sha,
            "md5": hashlib.md5(raw).hexdigest().upper(),
            "name": img["name"],
            "bytes": len(raw),
        })

    eff_card = (run_card_id if run_card_id is not None else os.environ.get("RUN_CARD_ID") or "").strip()
    rec = {
        "post_key": pf.post_key,
        "group_alias": pf.alias,
        "canonical_group": pf.canonical_group,
        "group_slug": pf.slug,
        "account": pf.account,
        "adhoc": bool(pf.adhoc),
        "scheduled_at_utc": pf.scheduled_at_utc,
        "scheduled_at_th": pf.scheduled_at_th,
        "run_card_id": eff_card,
        "text_path": str(msg_snap.resolve()),
        "expect_text_sha256": pf.text_sha256,
        "expect_md5": pf.text_md5,
        "images": snap_images,
        "state": "scheduled",
        "queued_at": _utc_now_iso(),
        "by_session": str(by_session or "coo-pipe"),
    }
    rec_path = scheduled_dir / f"{pf.post_key}.json"
    _write_bytes_atomic_private(
        rec_path,
        (json.dumps(rec, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        mode=0o600,
    )
    return {
        "ok": True,
        "scheduled": True,
        "post_key": pf.post_key,
        "group_alias": pf.alias,
        "scheduled_at_th": pf.scheduled_at_th,
        "run_card_id": eff_card,
    }


def list_scheduled(scheduled_dir: Path = SCHEDULED_DIR) -> list[dict[str, Any]]:
    if not scheduled_dir.is_dir() or scheduled_dir.is_symlink():
        return []
    rows: list[dict[str, Any]] = []
    for entry in sorted(scheduled_dir.iterdir()):
        if entry.name.startswith(".") or entry.suffix != ".json" or entry.is_symlink() or not entry.is_file():
            continue
        try:
            rec = json.loads(_read_regular_bytes_nofollow(entry).decode("utf-8-sig"))
        except (OSError, ValueError, PipeError):
            continue
        if isinstance(rec, dict) and rec.get("post_key") and rec.get("scheduled_at_utc"):
            rows.append(rec)
    rows.sort(key=lambda r: (str(r.get("scheduled_at_utc") or ""), str(r.get("queued_at") or ""), str(r.get("post_key") or "")))
    return rows


def drain_scheduled(
    *,
    scheduled_dir: Path = SCHEDULED_DIR,
    posts_dir: Path = POSTS_DIR,
    queue_db: Path = QUEUE_DB_PATH,
    incidents_dir: Path | None = None,
    ops: WinboxOps | None = None,
    home_lock_fn: Callable[[str], dict[str, Any]] | None = None,
    check_text_fn: Callable[[Path], None] = run_check_post_text,
    now: datetime | None = None,
    dry_run: bool = False,
    offline_test: bool = False,
    inter_post_gap_s: float = DEFAULT_INTER_POST_GAP_S,
    sleep_fn: Callable[[float], None] = time.sleep,
    notify_fn: Callable[[str, str, str], None] | None = None,
) -> dict[str, Any]:
    """Drain all due `state == 'scheduled'` posts strictly in FIFO `(scheduled_at_utc, queued_at, post_key)` order."""
    ref_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    recs = list_scheduled(scheduled_dir)
    due: list[dict[str, Any]] = []
    for rec in recs:
        if rec.get("state") != "scheduled":
            continue
        try:
            sched_dt = _parse_iso_utc(str(rec["scheduled_at_utc"]))
        except (KeyError, ValueError):
            continue
        if sched_dt <= ref_utc:
            due.append(rec)

    if not due:
        return {"ok": True, "due": 0, "failed": 0, "processed": []}

    notify = notify_fn or _default_notify_scheduled
    processed: list[dict[str, Any]] = []
    failed_count = 0

    for idx, rec in enumerate(due):
        pk = str(rec.get("post_key") or "")
        alias = str(rec.get("group_alias") or "")
        rec_path = scheduled_dir / f"{pk}.json"
        if dry_run:
            processed.append({"post_key": pk, "group_alias": alias, "scheduled_at_th": rec.get("scheduled_at_th"), "action": "would_send"})
            continue

        if idx > 0 and inter_post_gap_s > 0:
            sleep_fn(inter_post_gap_s)

        prev_card_env = os.environ.get("RUN_CARD_ID")
        try:
            payload_dir = (scheduled_dir / f"payload-{pk}").resolve()
            if not _POST_KEY_RE.fullmatch(pk) or (scheduled_dir / f"payload-{pk}").is_symlink():
                raise PipeError(f"invalid or symlinked payload dir for {pk}", EXIT_PAUSED_OR_HASH)
            text_path = Path(str(rec.get("text_path") or ""))
            if text_path.is_symlink() or not text_path.resolve().is_relative_to(payload_dir):
                raise PipeError(f"scheduled text_path escapes payload dir for {pk}", EXIT_PAUSED_OR_HASH)
            img_paths: list[Path] = []
            img_shas: list[str] = []
            for img in rec.get("images") or ():
                ip = Path(str(img.get("path") or ""))
                if ip.is_symlink() or not ip.resolve().is_relative_to(payload_dir):
                    raise PipeError(f"scheduled image path escapes payload dir for {pk}", EXIT_PAUSED_OR_HASH)
                img_paths.append(ip)
                img_shas.append(str(img.get("sha256") or ""))

            pf = run_preflight(
                group=alias,
                text_file=text_path,
                images=img_paths,
                account=str(rec.get("account") or ACCOUNT_SENTINEL),
                adhoc=bool(rec.get("adhoc")),
                dry_run=False,
                incidents_dir=incidents_dir,
                queue_db=queue_db,
                check_text_fn=check_text_fn,
                expect_text_sha256=str(rec.get("expect_text_sha256") or ""),
                expect_image_sha256s=img_shas,
                at=str(rec.get("scheduled_at_th") or ""),
            )
            os.environ["RUN_CARD_ID"] = str(rec.get("run_card_id") or "")
            send_res = execute_send(
                pf,
                from_run_card=True,
                offline_test=offline_test,
                posts_dir=posts_dir,
                queue_db=queue_db,
                incidents_dir=incidents_dir,
                ops=ops,
                home_lock_fn=home_lock_fn,
                sleep_fn=sleep_fn,
                by_session=str(rec.get("by_session") or "coo-pipe"),
            )
            rec["state"] = "done"
            rec["finished_at"] = _utc_now_iso()
            rec["error"] = ""
            _write_bytes_atomic_private(rec_path, (json.dumps(rec, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), mode=0o600)
            processed.append({"post_key": pk, "group_alias": alias, "state": "done", "result": send_res})
            notify(
                "report",
                f"Scheduled LINE post sent: {alias} ({pk})",
                f"post_key={pk} group={alias} scheduled_at_th={rec.get('scheduled_at_th')} run_card_id={rec.get('run_card_id')} status=done",
            )
        except Exception as exc:  # noqa: BLE001 -- mark failed & notify once; never infinite-retry
            failed_count += 1
            rec["state"] = "failed"
            rec["finished_at"] = _utc_now_iso()
            rec["error"] = str(exc)[:400]
            try:
                _write_bytes_atomic_private(rec_path, (json.dumps(rec, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), mode=0o600)
            except PipeError:
                pass
            processed.append({"post_key": pk, "group_alias": alias, "state": "failed", "error": rec["error"]})
            notify(
                "blocker",
                f"Scheduled LINE post FAILED: {alias} ({pk})",
                f"post_key={pk} group={alias} scheduled_at_th={rec.get('scheduled_at_th')} run_card_id={rec.get('run_card_id')} error={rec['error']}",
            )
        finally:
            if prev_card_env is None:
                os.environ.pop("RUN_CARD_ID", None)
            else:
                os.environ["RUN_CARD_ID"] = prev_card_env

    return {"ok": failed_count == 0, "due": len(due), "failed": failed_count, "processed": processed}


# ---- CLI ------------------------------------------------------------------------------------

def _add_post_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--group", required=True, help="MoonieX VIP | MoonieX TradeTech | BLACK LIQUIDITY")
    p.add_argument("--text-file", required=True, help="UTF-8 text file (1-6 bubbles, one per line)")
    p.add_argument("--image", action="append", default=[], help="Optional image (.jpg/.jpeg/.png/.webp)")
    p.add_argument("--account", default=ACCOUNT_SENTINEL, help="Locked to G. (Mentor.G); Gob is refused")
    p.add_argument("--adhoc", action="store_true")
    p.add_argument("--at", default=None, help="Schedule in Asia/Bangkok ('YYYY-MM-DD HH:MM', 'YYYY-MM-DD HH:MM:SS', or ISO-8601)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="line_group_post.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_pre = sub.add_parser("preflight", help="Run Gate 1 checks without sending")
    _add_post_args(p_pre)
    p_pre.add_argument("--dry-run", action="store_true")
    p_pre.add_argument("--json", action="store_true")

    p_card = sub.add_parser("card", help="Run preflight --dry-run and print exact /run send command")
    _add_post_args(p_card)

    p_raise = sub.add_parser("raise", help="Run preflight --dry-run and raise a /run post card")
    _add_post_args(p_raise)
    p_raise.add_argument("--why", required=True)
    p_raise.add_argument("--quiet", action="store_true")

    p_send = sub.add_parser("send", help="Execute full 6-gate post (only from /run card)")
    _add_post_args(p_send)
    p_send.add_argument("--from-run-card", action="store_true")
    p_send.add_argument("--expect-text-sha256", required=True)
    p_send.add_argument("--expect-image-sha256", action="append", default=[])
    p_send.add_argument("--no-relay-on-logout", action="store_true")
    p_send.add_argument("--no-keep-memo-check", action="store_true")
    p_send.add_argument("--keep-memo-no-send", action="store_true")
    p_send.add_argument("--queue-wait-s", type=float, default=600.0)
    p_send.add_argument("--lunar-wait-s", type=float, default=180.0)
    p_send.add_argument("--by-session", default="coo-pipe")
    p_send.add_argument("--offline-test", action="store_true")

    p_cu = sub.add_parser("card-unsend", help="Print /run unsend rollback command for a post key")
    p_cu.add_argument("--key", required=True)

    p_ru = sub.add_parser("raise-unsend", help="Raise a /run unsend rollback card for a post key")
    p_ru.add_argument("--key", required=True)
    p_ru.add_argument("--why", default="Rollback OpenChat post")
    p_ru.add_argument("--quiet", action="store_true")

    p_un = sub.add_parser("unsend", help="Execute unsend rollback (only from /run card)")
    p_un.add_argument("--key", required=True)
    p_un.add_argument("--from-run-card", action="store_true")
    p_un.add_argument("--queue-wait-s", type=float, default=600.0)
    p_un.add_argument("--lunar-wait-s", type=float, default=180.0)
    p_un.add_argument("--offline-test", action="store_true")

    sub.add_parser("check-rooms", help="Check Keep Memo and all live OpenChat headers without posting")
    p_posts = sub.add_parser("posts", help="List recorded OpenChat posts")
    p_posts.add_argument("--limit", type=int, default=20)
    p_posts.add_argument("--json", action="store_true")

    p_q = sub.add_parser("queue", help="Show FIFO post queue rows and scheduled posts")
    p_q.add_argument("--limit", type=int, default=25)
    p_q.add_argument("--json", action="store_true")

    p_ds = sub.add_parser("drain-scheduled", help="Drain due scheduled pre-approved LINE OpenChat posts")
    p_ds.add_argument("--now", default=None, help="Override reference timestamp (Asia/Bangkok or ISO-8601)")
    p_ds.add_argument("--dry-run", action="store_true")
    p_ds.add_argument("--offline-test", action="store_true")
    p_ds.add_argument("--inter-post-gap-s", type=float, default=DEFAULT_INTER_POST_GAP_S)
    p_ds.add_argument("--json", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "check-rooms":
            check_rooms()
            return EXIT_OK
        if args.cmd == "preflight":
            pf = run_preflight(
                group=args.group,
                text_file=Path(args.text_file),
                images=[Path(p) for p in args.image],
                account=args.account,
                adhoc=args.adhoc,
                dry_run=args.dry_run,
                at=args.at,
            )
            if args.json:
                print(json.dumps(pf.to_summary(), ensure_ascii=False, indent=2))
            else:
                s = pf.to_summary()
                at_part = f" at={s['scheduled_at_th']}" if s.get("scheduled_at_th") else ""
                print(f"OK key={s['post_key']} group={s['group_alias']} bubbles={s['bubble_count']} images={s['image_count']}{at_part} sha256={s['text_sha256']} md5={s['text_md5']}")
            return EXIT_OK

        if args.cmd == "card":
            pf = run_preflight(
                group=args.group,
                text_file=Path(args.text_file),
                images=[Path(p) for p in args.image],
                account=args.account,
                adhoc=args.adhoc,
                dry_run=True,
                at=args.at,
            )
            print(card_command(pf))
            return EXIT_OK

        if args.cmd == "raise":
            pf = run_preflight(
                group=args.group,
                text_file=Path(args.text_file),
                images=[Path(p) for p in args.image],
                account=args.account,
                adhoc=args.adhoc,
                dry_run=True,
                at=args.at,
            )
            cp = subprocess.run(build_ask_run_argv(pf, why=args.why, quiet=args.quiet), capture_output=True, text=True, timeout=60, check=False)
            if cp.returncode != 0:
                raise PipeError(f"ask_run failed ({cp.returncode}): {(cp.stderr or cp.stdout).strip()}", EXIT_REFUSED)
            print((cp.stdout or "").strip())
            return EXIT_OK

        if args.cmd == "send":
            pf = run_preflight(
                group=args.group,
                text_file=Path(args.text_file),
                images=[Path(p) for p in args.image],
                account=args.account,
                adhoc=args.adhoc,
                dry_run=False,
                expect_text_sha256=args.expect_text_sha256,
                expect_image_sha256s=args.expect_image_sha256 or ([] if not args.image else None),
                at=args.at,
            )
            if pf.scheduled_at_utc:
                now_utc = datetime.now(timezone.utc)
                sched_dt = _parse_iso_utc(pf.scheduled_at_utc)
                if sched_dt > now_utc + timedelta(seconds=SCHEDULED_DUE_GRACE_S):
                    staged_res = stage_scheduled_post(
                        pf,
                        from_run_card=args.from_run_card,
                        by_session=args.by_session,
                    )
                    print(json.dumps(staged_res, ensure_ascii=False))
                    return EXIT_OK
            res = execute_send(
                pf,
                from_run_card=args.from_run_card,
                relay_on_logout=not args.no_relay_on_logout,
                keep_memo_check=not args.no_keep_memo_check,
                keep_memo_no_send=args.keep_memo_no_send,
                queue_wait_s=args.queue_wait_s,
                lunar_wait_s=args.lunar_wait_s,
                by_session=args.by_session,
                offline_test=args.offline_test,
            )
            print(json.dumps(res, ensure_ascii=False))
            return EXIT_OK

        if args.cmd == "card-unsend":
            print(unsend_card_command(args.key))
            return EXIT_OK

        if args.cmd == "raise-unsend":
            cp = subprocess.run(build_unsend_ask_run_argv(args.key, why=args.why, quiet=args.quiet), capture_output=True, text=True, timeout=60, check=False)
            if cp.returncode != 0:
                raise PipeError(f"ask_run failed ({cp.returncode}): {(cp.stderr or cp.stdout).strip()}", EXIT_REFUSED)
            print((cp.stdout or "").strip())
            return EXIT_OK

        if args.cmd == "unsend":
            res = execute_unsend(
                args.key,
                from_run_card=args.from_run_card,
                queue_wait_s=args.queue_wait_s,
                lunar_wait_s=args.lunar_wait_s,
                offline_test=args.offline_test,
            )
            print(json.dumps(res, ensure_ascii=False))
            return EXIT_OK

        if args.cmd == "posts":
            rows = list_posts(limit=args.limit)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for r in rows:
                    print(f"{r['key']}  {r['created_at']}  {r['group_alias']}  bubbles={r['bubbles']} images={r['images']} ok={r['ok']}")
                if not rows:
                    print("no posts recorded")
            return EXIT_OK

        if args.cmd == "queue":
            try:
                rows = PostQueue().list_rows(limit=args.limit)
            except (PermissionError, sqlite3.OperationalError):
                rows = []
            try:
                sched = list_scheduled()
            except (PermissionError, OSError):
                sched = []
            if args.json:
                print(json.dumps({"rows": rows, "scheduled": sched}, ensure_ascii=False, indent=2))
            else:
                for s in sched:
                    if s.get("state") == "scheduled":
                        print(f"SCHEDULED {s['scheduled_at_th']} {s['post_key']} {s['group_alias']}")
                for r in rows:
                    print(f"#{r['ticket_id']}  {r['state']}  {r['post_key']}  {r['group_slug']}  {r['created_at']}")
                if not rows and not any(s.get("state") == "scheduled" for s in sched):
                    print("queue empty")
            return EXIT_OK

        if args.cmd == "drain-scheduled":
            now_dt: datetime | None = None
            if args.now:
                now_utc_iso, _ = parse_scheduled_at(args.now)
                now_dt = _parse_iso_utc(now_utc_iso)
            res = drain_scheduled(
                now=now_dt,
                dry_run=args.dry_run,
                offline_test=args.offline_test,
                inter_post_gap_s=args.inter_post_gap_s,
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False))
            elif res["due"]:
                print(json.dumps(res, ensure_ascii=False))
            return EXIT_OK if res["ok"] else 1
    except PipeError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return exc.exit_code
    return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
