"""LINE OA `unfollow` / `follow` cursor sync, latest-state resolution, and follow-up cancellation (`#174`).

Reads `public.care_follow_events` from Supabase using a monotonic cursor on `id`,
resolves each `(account_slug, line_user_id)` strictly by latest `event_at` (so a late
`unfollow` never cancels after a newer `follow` or inbound `message`), writes
user-id-free daily counts into `care_follow_event_counts`, records `line_unfollow` /
`line_follow` on open `crm_cases` via `crm_identities` (no fake case), and cancels
only still-queued follow-ups with reason `cancelled_line_unfollow` (never touches
`sent` or `sending` rows).

Never logs LINE user ids, never sends outbound messages, and never raises into chat intake.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse

from lib.care.channels import get_channel_profile

TH = timezone(timedelta(hours=7))
CANCEL_REASON = "cancelled_line_unfollow"
VALID_STATES = frozenset({"unfollow", "follow", "message"})
VALID_FOLLOW_EVENTS = frozenset({"unfollow", "follow"})
_STATE_ORDER = {"unfollow": 0, "follow": 1, "message": 2}

FOLLOW_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS care_follow_cursor (
    account_slug TEXT PRIMARY KEY,
    last_event_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS care_follow_status (
    account_slug TEXT NOT NULL,
    line_user_id TEXT NOT NULL,
    latest_state TEXT NOT NULL CHECK (latest_state IN ('unfollow', 'follow', 'message')),
    latest_event_at TEXT NOT NULL,
    latest_event_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_slug, line_user_id)
);
CREATE TABLE IF NOT EXISTS care_follow_event_counts (
    account_slug TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    event_date_th TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('unfollow', 'follow')),
    PRIMARY KEY (account_slug, event_id)
);
"""


def _parse_utc(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return (raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _safe_error_code(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return "unknown_error"
    head = text.split(":", 1)[0].strip()
    clean = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in head).strip("_")
    return clean[:48] or "sync_error"


def _log_one_line(account_slug: str, err_code: str) -> None:
    print(f"[follow-events] sync skipped account={account_slug} err={err_code}", file=sys.stderr)


def ensure_follow_state_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(FOLLOW_STATE_SCHEMA)
    conn.commit()


def mark_followup_outbox(conn: sqlite3.Connection, outbox_id: int, *, now_utc: datetime | None = None) -> None:
    """Tag a `care_outbox` row as a follow-up so `unfollow` cancels only queued follow-ups."""
    ts = _iso_utc(now_utc or datetime.now(timezone.utc))
    with conn:
        conn.execute(
            "INSERT INTO care_state (key, value, updated_at) VALUES (?, '1', ?) "
            "ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at",
            (f"followup_outbox:{int(outbox_id)}", ts),
        )


def is_followup_outbox(conn: sqlite3.Connection, outbox_id: int) -> bool:
    try:
        row = conn.execute(
            "SELECT value FROM care_state WHERE key = ?",
            (f"followup_outbox:{int(outbox_id)}",),
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and str(row[0]) == "1")


def record_follow_state(
    conn: sqlite3.Connection,
    *,
    account_slug: str,
    line_user_id: str,
    state: str,
    event_at: Any,
    event_id: int = 0,
    now_utc: datetime | None = None,
) -> tuple[bool, str]:
    """Update `(account_slug, line_user_id)` only when `(event_at, event_id)` is >= stored state."""
    slug = str(account_slug or "").strip()
    uid = str(line_user_id or "").strip()
    st = str(state or "").strip().lower()
    if not slug or not uid or st not in VALID_STATES:
        return False, ""
    ensure_follow_state_tables(conn)
    evt_dt = _parse_utc(event_at) or (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = _iso_utc(now_utc or datetime.now(timezone.utc))
    evt_iso = _iso_utc(evt_dt)

    with conn:
        prev = conn.execute(
            "SELECT latest_state, latest_event_at, latest_event_id FROM care_follow_status "
            "WHERE account_slug = ? AND line_user_id = ?",
            (slug, uid),
        ).fetchone()
        if prev is not None:
            prev_state = str(prev[0])
            prev_dt = _parse_utc(prev[1])
            prev_eid = int(prev[2] or 0)
            if prev_dt is not None:
                if evt_dt < prev_dt:
                    return False, prev_state
                if evt_dt == prev_dt and int(event_id or 0) < prev_eid:
                    return False, prev_state
                if evt_dt == prev_dt and int(event_id or 0) == prev_eid and _STATE_ORDER.get(st, 0) < _STATE_ORDER.get(prev_state, 0):
                    return False, prev_state
        conn.execute(
            "INSERT INTO care_follow_status "
            "(account_slug, line_user_id, latest_state, latest_event_at, latest_event_id, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(account_slug, line_user_id) DO UPDATE SET "
            "latest_state = excluded.latest_state, "
            "latest_event_at = excluded.latest_event_at, "
            "latest_event_id = excluded.latest_event_id, "
            "updated_at = excluded.updated_at",
            (slug, uid, st, evt_iso, int(event_id or 0), now_iso),
        )
    return True, st


def is_line_user_blocked(conn: sqlite3.Connection, *, account_slug: str, line_user_id: str) -> bool:
    slug = str(account_slug or "").strip()
    uid = str(line_user_id or "").strip()
    if not slug or not uid:
        return False
    try:
        row = conn.execute(
            "SELECT latest_state FROM care_follow_status WHERE account_slug = ? AND line_user_id = ?",
            (slug, uid),
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and str(row[0]) == "unfollow")


def is_line_user_blocked_in_state_dir(
    *,
    channel_slug: str,
    line_user_id: str,
    care_state_dir: Path | None = None,
) -> bool:
    """Read-only check against the channel's care SQLite DB (missing DB/table -> False)."""
    if channel_slug not in ("mooniex", "black_liquidity", "mypasakon"):
        return False
    try:
        prof = get_channel_profile(channel_slug)
    except ValueError:
        return False
    db_path = (Path(care_state_dir) / prof.default_db_path.name) if care_state_dir else prof.default_db_path
    if not db_path.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        try:
            return is_line_user_blocked(conn, account_slug=prof.account_slug, line_user_id=line_user_id)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        _log_one_line(prof.account_slug, type(exc).__name__)
        return False


def cancel_queued_line_followups(
    conn: sqlite3.Connection,
    *,
    line_user_id: str,
    now_utc: datetime | None = None,
    reason: str = CANCEL_REASON,
) -> list[int]:
    """Cancel only still-queued (`queued`/`deferred`) follow-up rows; never touch `sent` or `sending`."""
    uid = str(line_user_id or "").strip()
    if not uid:
        return []
    ts = _iso_utc(now_utc or datetime.now(timezone.utc))
    cancelled: list[int] = []
    try:
        rows = conn.execute(
            "SELECT id FROM care_outbox WHERE recipient_id = ? AND state IN ('queued', 'deferred') ORDER BY id",
            (uid,),
        ).fetchall()
    except sqlite3.Error:
        return []
    for (rid_raw,) in rows:
        rid = int(rid_raw)
        if not is_followup_outbox(conn, rid):
            continue
        with conn:
            cur = conn.execute(
                "UPDATE care_outbox SET state = 'dropped', last_error = ?, updated_at = ? "
                "WHERE id = ? AND state IN ('queued', 'deferred')",
                (reason, ts, rid),
            )
            if cur.rowcount == 1:
                cancelled.append(rid)
    return cancelled


def fetch_follow_events_after_id(
    *,
    account_slug: str,
    after_id: int = 0,
    limit: int = 200,
    env_path: Path | None = None,
    http_json: Callable[[str, dict[str, str], int], Any] | None = None,
) -> dict[str, Any]:
    """Query `public.care_follow_events` via Supabase PostgREST ordered by `id ASC`."""
    from tools import care_inbox

    eff_env = env_path if env_path is not None else care_inbox.CLAUDEFLOW_ENV_CONTABO
    eff_http = http_json if http_json is not None else care_inbox._default_http_json
    sb_url, sb_key = care_inbox._load_claudeflow_supabase_creds(eff_env)
    if not sb_url or not sb_key:
        return {"ok": False, "error": "missing_supabase_env", "rows": []}

    params = [
        ("select", "id,account_slug,line_user_id,event_type,event_at,webhook_event_id"),
        ("account_slug", f"eq.{account_slug}"),
        ("id", f"gt.{int(after_id)}"),
        ("order", "id.asc"),
        ("limit", str(max(1, min(int(limit), 500)))),
    ]
    endpoint = f"{sb_url.rstrip('/')}/rest/v1/care_follow_events?{urllib.parse.urlencode(params)}"
    headers = {
        "apikey": sb_key,
        "Authorization": f"Bearer {sb_key}",
        "Accept": "application/json",
    }
    try:
        rows = eff_http(endpoint, headers, 12)
        return {"ok": True, "rows": rows if isinstance(rows, list) else []}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="ignore")[:300]
        except Exception:  # noqa: BLE001
            pass
        if exc.code == 404 or "PGRST205" in body or "care_follow_events" in body:
            return {"ok": False, "error": "care_follow_events_table_missing", "rows": []}
        return {"ok": False, "error": f"http_{exc.code}", "rows": []}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "rows": []}


def _get_cursor(conn: sqlite3.Connection, account_slug: str) -> int:
    row = conn.execute(
        "SELECT last_event_id FROM care_follow_cursor WHERE account_slug = ?",
        (account_slug,),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def sync_follow_events_for_account(
    conn: sqlite3.Connection,
    *,
    outbox: Any | None = None,
    account_slug: str,
    crm_store: Any | None = None,
    fetch_fn: Callable[..., dict[str, Any]] | None = None,
    state_fn: Callable[..., tuple[bool, str]] | None = None,
    cancel_fn: Callable[..., list[int]] | None = None,
    page_size: int = 200,
    max_pages: int = 10,
    overlap_ids: int = 50,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Pull new `care_follow_events` rows after cursor with first-page overlap (handles late commits).

    Applies idempotent side-effects (`state -> cancel -> CRM`) FIRST, then commits `counts + cursor`
    last so a crash or transient SQLite error never skips an event. Any error logs one line without
    user ids and returns cleanly so message processing continues.
    """
    del outbox  # reserved for callers passing open_runtime tuple cleanly
    slug = str(account_slug or "").strip()
    eff_fetch = fetch_fn if fetch_fn is not None else fetch_follow_events_after_id
    eff_state = state_fn if state_fn is not None else record_follow_state
    eff_cancel = cancel_fn if cancel_fn is not None else cancel_queued_line_followups
    eff_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = _iso_utc(eff_now)
    try:
        ensure_follow_state_tables(conn)
        cursor = _get_cursor(conn, slug)
    except Exception as exc:  # noqa: BLE001 -- never break chat loop or log ids
        code = _safe_error_code(type(exc).__name__)
        _log_one_line(slug, code)
        return {"ok": False, "error": code, "processed": 0, "cursor_after": 0, "cancelled_outbox": []}

    processed = 0
    crm_recorded = 0
    cancelled_outbox: list[int] = []
    page_after = max(0, cursor - max(0, int(overlap_ids)))
    for _ in range(max(1, int(max_pages))):
        try:
            res = eff_fetch(account_slug=slug, after_id=page_after, limit=page_size)
        except Exception as exc:  # noqa: BLE001
            code = _safe_error_code(type(exc).__name__)
            _log_one_line(slug, code)
            return {
                "ok": False,
                "error": code,
                "processed": processed,
                "cursor_after": cursor,
                "cancelled_outbox": cancelled_outbox,
            }
        if not isinstance(res, Mapping) or not res.get("ok"):
            code = _safe_error_code((res or {}).get("error") if isinstance(res, Mapping) else "bad_response")
            _log_one_line(slug, code)
            return {
                "ok": False,
                "error": code,
                "processed": processed,
                "cursor_after": cursor,
                "cancelled_outbox": cancelled_outbox,
            }

        raw_rows = list(res.get("rows") or [])
        if not raw_rows:
            break
        raw_rows.sort(key=lambda r: int(r.get("id") or 0))
        had_error = False
        error_code = ""
        max_seen_id = page_after
        for row in raw_rows:
            try:
                eid = int(row.get("id") or 0)
                if eid > max_seen_id:
                    max_seen_id = eid
                ev_type = str(row.get("event_type") or "").strip().lower()
                uid = str(row.get("line_user_id") or "").strip()
                evt_dt = _parse_utc(row.get("event_at"))
                wh_id = str(row.get("webhook_event_id") or "").strip()
                if eid <= 0 or ev_type not in VALID_FOLLOW_EVENTS or not uid or evt_dt is None:
                    if eid > cursor:
                        with conn:
                            conn.execute(
                                "INSERT INTO care_follow_cursor (account_slug, last_event_id, updated_at) "
                                "VALUES (?, ?, ?) ON CONFLICT(account_slug) DO UPDATE SET "
                                "last_event_id = MAX(last_event_id, excluded.last_event_id), "
                                "updated_at = excluded.updated_at",
                                (slug, eid, now_iso),
                            )
                        cursor = eid
                    continue

                already = conn.execute(
                    "SELECT 1 FROM care_follow_event_counts WHERE account_slug = ? AND event_id = ? LIMIT 1",
                    (slug, eid),
                ).fetchone()
                if already is not None:
                    continue

                date_th = evt_dt.astimezone(TH).date().isoformat()
                event_key = hashlib.sha256(f"{slug}|{wh_id or eid}".encode("utf-8")).hexdigest()[:24]

                # Side-effects FIRST (all idempotent); counts + cursor committed LAST.
                updated, latest_state = eff_state(
                    conn,
                    account_slug=slug,
                    line_user_id=uid,
                    state=ev_type,
                    event_at=evt_dt,
                    event_id=eid,
                    now_utc=eff_now,
                )
                if updated and latest_state == "unfollow":
                    cancelled_outbox.extend(
                        eff_cancel(conn, line_user_id=uid, now_utc=eff_now)
                    )

                if crm_store is not None and hasattr(crm_store, "record_line_follow_crm_event"):
                    try:
                        crm_res = crm_store.record_line_follow_crm_event(
                            channel_slug=slug,
                            line_user_id=uid,
                            event_type=ev_type,
                            event_at_iso=_iso_utc(evt_dt),
                            event_key=event_key,
                        )
                        if isinstance(crm_res, Mapping) and crm_res.get("recorded"):
                            crm_recorded += 1
                    except Exception as exc:  # noqa: BLE001 -- never break sync or log user id
                        _log_one_line(slug, f"crm_{_safe_error_code(type(exc).__name__)}")

                with conn:
                    ins = conn.execute(
                        "INSERT OR IGNORE INTO care_follow_event_counts "
                        "(account_slug, event_id, event_date_th, event_type) VALUES (?, ?, ?, ?)",
                        (slug, eid, date_th, ev_type),
                    )
                    if ins.rowcount == 1:
                        processed += 1
                    conn.execute(
                        "INSERT INTO care_follow_cursor (account_slug, last_event_id, updated_at) "
                        "VALUES (?, ?, ?) ON CONFLICT(account_slug) DO UPDATE SET "
                        "last_event_id = MAX(last_event_id, excluded.last_event_id), "
                        "updated_at = excluded.updated_at",
                        (slug, eid, now_iso),
                    )
                cursor = max(cursor, eid)
            except Exception as exc:  # noqa: BLE001 -- log once without ids and stop before advancing cursor
                had_error = True
                error_code = _safe_error_code(type(exc).__name__)
                _log_one_line(slug, error_code)
                break

        if had_error:
            return {
                "ok": False,
                "error": error_code,
                "processed": processed,
                "crm_recorded": crm_recorded,
                "cursor_after": cursor,
                "cancelled_outbox": cancelled_outbox,
            }
        if len(raw_rows) < int(page_size) or max_seen_id <= page_after:
            break
        page_after = max_seen_id

    return {
        "ok": True,
        "processed": processed,
        "crm_recorded": crm_recorded,
        "cursor_after": cursor,
        "cancelled_outbox": cancelled_outbox,
    }
