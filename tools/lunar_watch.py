#!/usr/bin/env python3
"""One event log and one alarm for every LuNar feature. Plain code, no model (CEO, Q-20261224-1042-1cb2).

Every run (deploy/systemd/lunar-watch.timer, 5 minutes) reads the ledgers LuNar already keeps, read-only, and:
- logs every failed job run and every failed AI turn;
- logs tokens per AI turn, by feature (Agno stores them per run; its own table can be pruned, this one is not);
- opens a problem when a feature fails three times in a row, goes silent, leaves a customer without an answer,
  cannot send, or has its sender switched off;
- sends the COS one letter with the problems that are new, and again after a day if they are still open.

A letter names row ids and TikTok handles, never what a customer wrote. The numbers for the COS are in
coo-report/lunar-health.json.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.care_counts import when, write_private  # noqa: E402

AGENT = Path("/opt/MoonieXHQ/Work/LunarAgent/state")
CARE = Path("/opt/MoonieXHQ/Work/MoonieXCare/state")
DM = Path("/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3")
MPK_DM = Path("/opt/MoonieXHQ/Work/mpk-dm/state/mpk_dm.sqlite3")
OUT = Path("/opt/MoonieXHQ/Work/MoonieXCare/coo-report/lunar-health.json")
CHANNEL_DM_CONFIGS: dict[str, dict[str, Any]] = {
    "black_liquidity": {
        "feature": "tiktok_dm",
        "dm": DM,
        "lock_key": "home:contabo:9282",
    },
    "mypasakon": {
        "feature": "tiktok_dm_mypasakon",
        "dm": MPK_DM,
        "lock_key": "home:contabo:9292",
    },
}

# Minutes without one finished run before a job counts as silent. Each is above the longest gap measured
# 21-24 Dec 2026, when jobs that share a browser wait for each other.
SILENT_AFTER_MIN = {
    "skill_sync": 40,
    "line_oa_gear2_standby": 30,
    "line_oa_gear1_batch": 120,
    "line_oa_followup": 150,
    "tiktok_gear2_standby": 300,
    "bl_tiktok_dm_defense": 60,
    "bl_comments_sweep": 120,
    "bl_tiktok_dm_offense": 180,
    "bl_tiktok_dm_followup": 120,
    "channel_video_catalog_sync": 30 * 60,
}
FAILS_IN_A_ROW = 3
UNANSWERED_MIN = 60
UNSENT_MIN = 20
SENDER_OFF_MIN = 30
FAILED_ROW_DAYS = 7
REMIND_AFTER = timedelta(hours=24)
LINE_ACCOUNTS = {"line_mooniex": "care_runtime.db", "line_black_liquidity": "care_bl_runtime.db"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, at TEXT NOT NULL,
    feature TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS problems (key TEXT PRIMARY KEY, feature TEXT NOT NULL, detail TEXT NOT NULL,
    opened_at TEXT NOT NULL, told_at TEXT);
CREATE TABLE IF NOT EXISTS turns (run_id TEXT PRIMARY KEY, at TEXT NOT NULL, feature TEXT NOT NULL, model TEXT,
    status TEXT, input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER, seconds REAL);
CREATE TABLE IF NOT EXISTS cursors (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""

Problem = tuple[str, str, str]  # key, feature, detail


def _read(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)


def _minutes(value: Any, now: datetime) -> float:
    t = when(value) if value else None
    return (now - t).total_seconds() / 60 if t else 0.0


def _error_kind(summary: str) -> str:
    """Our own word for the failure. The raw text can quote a customer, so it is never copied."""
    if "HomeLockHeld" in summary or '"lock_held": true' in summary:
        return "browser_busy"
    for mark, kind in (("Timeout", "timeout"), ("waitForTimeout", "browser_error"), ("HTTP 502", "gateway_502"),
                       ("HTTP 500", "gateway_500"), ("Connect", "gateway_down")):
        if mark in summary:
            return kind
    return "job_failed"


def check_jobs(log: sqlite3.Connection, cron: Path, now: datetime) -> list[Problem]:
    found: list[Problem] = []
    row = log.execute("SELECT value FROM cursors WHERE name='cron'").fetchone()
    last = row[0] if row else 0
    with closing(_read(cron)) as conn:
        newest = conn.execute("SELECT coalesce(max(id), 0) FROM lunar_cron_runs").fetchone()[0]
        for rid, job, at, summary in conn.execute(
                "SELECT id, job_id, finished_at, summary FROM lunar_cron_runs WHERE ok=0 AND id>? AND id<=?",
                (last, newest)):
            log.execute("INSERT OR IGNORE INTO events(key, at, feature, kind, detail) VALUES (?,?,?,?,?)",
                        (f"cron:{rid}", at, job, _error_kind(summary), f"run {rid}"))
        busy_jobs: list[str] = []
        for job, limit in SILENT_AFTER_MIN.items():
            runs = conn.execute("SELECT ok, finished_at, summary FROM lunar_cron_runs WHERE job_id=? "
                                "ORDER BY id DESC LIMIT ?", (job, FAILS_IN_A_ROW)).fetchall()
            if not runs:
                continue
            quiet = _minutes(runs[0][1], now)
            if quiet > limit:
                found.append((f"silent:{job}", job, f"ไม่ได้ทำงานมา {quiet:.0f} นาที (ปกติไม่เกิน {limit})"))
            if len(runs) == FAILS_IN_A_ROW and not any(r[0] for r in runs):
                kind = _error_kind(runs[0][2])
                if kind == "browser_busy":
                    busy_jobs.append(job)
                else:
                    found.append((f"failing:{job}", job, f"ล้มเหลว {FAILS_IN_A_ROW} รอบติดกัน: {kind}"))
        if busy_jobs:
            # Review 1 #6: ONE hold = ONE alarm per lock, listing the holder and all waiting jobs!
            by_lock: dict[str, list[str]] = {}
            for j in busy_jobs:
                lk = "home:contabo:9292" if j.startswith("mpk_") else "home:contabo:9282"
                by_lock.setdefault(lk, []).append(j)
            for lock_key, jobs_for_lock in sorted(by_lock.items()):
                holder_note = ""
                try:
                    from tools import home_lock
                    q = home_lock.queue_status(lock_key)
                    holder = (q.get("holder") or {}).get("owner")
                    if holder:
                        holder_note = f" (ผู้ถือ lock: {holder})"
                except Exception:
                    holder_note = ""
                found.append((
                    f"browser_busy:{lock_key}",
                    lock_key,
                    f"งานรอเบราว์เซอร์นานติดกัน (browser_busy: {', '.join(sorted(jobs_for_lock))}){holder_note}",
                ))
    log.execute("INSERT OR REPLACE INTO cursors VALUES ('cron', ?)", (newest,))
    return found


def check_line(db: Path, feature: str, now: datetime) -> list[Problem]:
    found: list[Problem] = []
    with closing(_read(db)) as conn:
        flags = {k: (v, at) for k, v, at in conn.execute("SELECT key, value, updated_at FROM care_state")}
        enabled, since = flags.get("care_sender_enabled", ("true", None))
        if enabled != "true" and _minutes(since, now) > SENDER_OFF_MIN:
            found.append((f"sender_off:{feature}", feature, f"ปิดการส่งอยู่ {_minutes(since, now):.0f} นาที"))
        for rid, state, at in conn.execute(
                "SELECT id, state, updated_at FROM care_outbox WHERE state NOT IN ('sent', 'dropped')"):
            if state == "failed":
                if _minutes(at, now) > FAILED_ROW_DAYS * 24 * 60:
                    continue  # told every day for a week; nobody clears these rows by hand
                found.append((f"unsent:{feature}:{rid}", feature, f"ข้อความแถว {rid} ส่งไม่สำเร็จ ให้คนเปิดห้องแชทดู"))
            elif _minutes(at, now) > UNSENT_MIN:
                found.append((f"stuck:{feature}:{rid}", feature, f"ข้อความแถว {rid} ค้างส่ง ({state})"))
        waiting = conn.execute("SELECT customer_id, min(received_at) FROM care_queue WHERE round_id IS NULL "
                               "GROUP BY customer_id").fetchall()
    late = [_minutes(at, now) for _, at in waiting if _minutes(at, now) > UNANSWERED_MIN]
    if late:
        found.append((f"unread:{feature}", feature, f"ลูกค้า {len(late)} คนยังไม่ถูกอ่าน นานสุด {max(late) / 60:.1f} ชม."))
    return found


def _start(text: Any) -> str:
    return re.sub(r"\s+", "", re.sub(r"^(You|คุณ):", "", str(text or "").strip()))[:30]


def check_dm(db: Path, now: datetime, *, feature: str = "tiktok_dm") -> list[Problem]:
    """A customer wrote last and LuNar never finished looking at it.

    Every finished look (answered by a person, needs no reply, handed over) saves the newest line of the chat in
    `last_handled_preview`. So the chat is unhandled only while that line is empty or older than the customer's.
    """
    found: list[Problem] = []
    key_prefix = "dm" if feature == "tiktok_dm" else f"dm:{feature}"
    with closing(_read(db)) as conn:
        for cid, handle, at, preview in conn.execute(
                "SELECT id, user_handle, last_user_msg_at, last_handled_preview FROM conversations "
                "WHERE coalesce(needs_human, 0) = 0 AND last_user_msg_at > coalesce(last_out_at, '')").fetchall():
            older = {_start(t) for (text,) in conn.execute(
                "SELECT text FROM messages WHERE conversation_id=? AND ts < ?", (cid, at))
                for t in [text, *str(text or "").splitlines()]}
            if _minutes(at, now) > UNANSWERED_MIN and (not _start(preview) or _start(preview) in older):
                found.append((f"{key_prefix}:{cid}:{at}", feature,
                              f"@{handle} ทักล่าสุด {when(at):%d/%m %H:%M} น. ยังไม่ได้ตอบ"))
    return found


def record_turns(log: sqlite3.Connection, agno: Path) -> list[Problem]:
    row = log.execute("SELECT value FROM cursors WHERE name='turns'").fetchone()
    last = row[0] if row else 0
    with closing(_read(agno)) as conn:
        # one hour of overlap: a run is saved when it ends, and may be older than the newest one
        rows = conn.execute("SELECT run_id, session_id, status, created_at, run_data FROM lunar_sessions_runs "
                            "WHERE created_at >= ?", (last - 3600,)).fetchall()
    for run_id, session, status, created, data in rows:
        try:
            run = json.loads(data)
            run = json.loads(run) if isinstance(run, str) else run
        except (TypeError, ValueError):
            run = {}
        m = run.get("metrics") or {}
        at = datetime.fromtimestamp(created, timezone.utc).isoformat(timespec="seconds")
        feature = str(session).split(":", 1)[0]
        log.execute("INSERT OR REPLACE INTO turns VALUES (?,?,?,?,?,?,?,?,?)",
                    (run_id, at, feature, run.get("model"), status, m.get("input_tokens") or 0,
                     m.get("cache_read_tokens") or 0, m.get("output_tokens") or 0, m.get("duration") or 0.0))
        if str(status).upper() in ("ERROR", "CANCELLED"):
            log.execute("INSERT OR IGNORE INTO events(key, at, feature, kind, detail) VALUES (?,?,?,?,?)",
                        (f"turn:{run_id}", at, feature, "ai_turn_failed", str(run.get("model") or "")))
        last = max(last, created)
    log.execute("INSERT OR REPLACE INTO cursors VALUES ('turns', ?)", (last,))
    bad = log.execute("SELECT status FROM turns ORDER BY at DESC LIMIT ?", (FAILS_IN_A_ROW,)).fetchall()
    if len(bad) == FAILS_IN_A_ROW and all(str(s).upper() == "ERROR" for (s,) in bad):
        return [("failing:ai", "ai_turn", f"AI ตอบไม่ได้ {FAILS_IN_A_ROW} ครั้งติดกัน")]
    return []


def token_table(log: sqlite3.Connection, now: datetime, days: int = 7) -> dict[str, dict[str, dict[str, Any]]]:
    since = (now - timedelta(days=days)).astimezone(timezone.utc).isoformat(timespec="seconds")
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for day, feature, n, tin, cached, tout in log.execute(
            "SELECT date(at, '+7 hours'), feature, count(*), sum(input_tokens), sum(cached_tokens), "
            "sum(output_tokens) FROM turns WHERE at>=? GROUP BY 1, 2 ORDER BY 1, 2", (since,)):
        out.setdefault(day, {})[feature] = {"turns": n, "input": tin, "cached": cached, "output": tout,
                                            "per_turn": round((tin + tout) / n)}
    return out


def _guard(name: str, fn: Callable[[], list[Problem]]) -> list[Problem]:
    """One unreadable ledger is itself a problem; it must not hide the others."""
    try:
        return fn()
    except (sqlite3.Error, OSError) as exc:
        return [(f"unreadable:{name}", name, f"อ่านบัญชีงานไม่ได้ ({type(exc).__name__})")]


def run(log_path: Path, *, agent: Path, care: Path, dm: Path | None, now: datetime,
        tell: Callable[[str], bool], extra_dms: dict[str, Path] | None = None,
        dm_feature: str = "tiktok_dm") -> dict[str, Any]:
    with closing(sqlite3.connect(log_path, timeout=10)) as log, log:
        log.executescript(SCHEMA)
        found = _guard("jobs", lambda: check_jobs(log, agent / "lunar_cron.sqlite3", now))
        found += _guard("ai_turn", lambda: record_turns(log, agent / "lunar_agno.db"))
        for feature, name in LINE_ACCOUNTS.items():
            found += _guard(feature, lambda f=feature, n=name: check_line(care / n, f, now))
        if dm is not None:
            found += _guard(dm_feature, lambda d=dm, f=dm_feature: check_dm(d, now, feature=f))
        for feat, extra_path in (extra_dms or {}).items():
            found += _guard(feat, lambda d=extra_path, f=feat: check_dm(d, now, feature=f))

        stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
        keys = {k for k, _, _ in found}
        known = {k: told for k, told in log.execute("SELECT key, told_at FROM problems")}
        for key in set(known) - keys:
            log.execute("DELETE FROM problems WHERE key=?", (key,))
            log.execute("INSERT OR IGNORE INTO events(key, at, feature, kind, detail) VALUES (?,?,?,?,?)",
                        (f"closed:{key}:{stamp}", stamp, "watch", "problem_closed", key))
        due: list[Problem] = []
        for key, feature, detail in found:
            if key not in known:
                log.execute("INSERT INTO problems VALUES (?,?,?,?,NULL)", (key, feature, detail, stamp))
                log.execute("INSERT OR IGNORE INTO events(key, at, feature, kind, detail) VALUES (?,?,?,?,?)",
                            (f"opened:{key}:{stamp}", stamp, feature, "problem_opened", detail))
            else:
                log.execute("UPDATE problems SET detail=? WHERE key=?", (detail, key))
            told = when(known.get(key)) if known.get(key) else None
            if told is None or now - told >= REMIND_AFTER:
                due.append((key, feature, detail))
        log.commit()  # the log stands even when the letter cannot be sent
        sent = False
        if due:
            lines = [f"- {feature}: {detail}" for _, feature, detail in due]
            sent = tell(f"[LuNar] พบปัญหา {len(due)} เรื่อง\n" + "\n".join(lines[:30])
                        + (f"\n- และอีก {len(lines) - 30} เรื่อง" if len(lines) > 30 else "")
                        + "\nดูทั้งหมด: coo-report/lunar-health.json. ระบบไม่ส่งข้อความซ้ำให้ลูกค้าเอง")
            if sent:
                log.executemany("UPDATE problems SET told_at=? WHERE key=?", [(stamp, k) for k, _, _ in due])
        day_ago = (now - timedelta(hours=24)).astimezone(timezone.utc).isoformat(timespec="seconds")
        return {
            "generated": now.astimezone(timezone(timedelta(hours=7))).isoformat(timespec="seconds"),
            "open_problems": [{"feature": f, "detail": d} for _, f, d in found],
            "events_24h": {f"{f}/{k}": n for f, k, n in log.execute(
                "SELECT feature, kind, count(*) FROM events WHERE replace(at, 'Z', '+00:00')>=? "
                "GROUP BY 1, 2 ORDER BY 3 DESC", (day_ago,))},
            "tokens_by_day": token_table(log, now),
            "tokens_note": "AI turns that run through Agno; picture reading and comment drafting call the model directly and are not in here",
            "letter": {"due": len(due), "sent": sent},
        }


def tell_cos(body: str) -> bool:
    from tools.care_outbox import _letter_to_cos

    try:
        return _letter_to_cos("lunar watch", body, "blocker", "coo")
    except Exception as exc:  # noqa: BLE001 -- not told means the next run tries again
        print(f"letter failed: {type(exc).__name__}", file=sys.stderr)
        return False


tell_coo = tell_cos


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--log", type=Path, default=AGENT / "lunar_watch.sqlite3")
    p.add_argument("--agent-state", type=Path, default=AGENT)
    p.add_argument("--care-state", type=Path, default=CARE)
    p.add_argument("--channel", choices=("black_liquidity", "mypasakon", "all"), default="black_liquidity",
                   help="channel DM ledger(s) to monitor (default: black_liquidity; 'all' adds mypasakon when present)")
    p.add_argument("--dm-ledger", type=Path, default=None)
    p.add_argument("--mpk-dm-ledger", type=Path, default=MPK_DM)
    p.add_argument("--out", type=Path, default=OUT)
    p.add_argument("--group", default="sompong", help="group that may read the report; '' leaves it alone")
    p.add_argument("--dry-run", action="store_true", help="print the letter and the report; send and write nothing "
                                                          "except --log")
    a = p.parse_args(argv)

    def show(body: str) -> bool:
        print(body)
        return False

    extra_dms: dict[str, Path] = {}
    if a.channel == "mypasakon":
        dm_path: Path | None = a.dm_ledger or a.mpk_dm_ledger
        dm_feature = "tiktok_dm_mypasakon"
    else:
        dm_path = a.dm_ledger or DM
        dm_feature = "tiktok_dm"
        if a.channel == "all" and a.mpk_dm_ledger.is_file():
            extra_dms["tiktok_dm_mypasakon"] = a.mpk_dm_ledger

    report = run(a.log, agent=a.agent_state, care=a.care_state, dm=dm_path, now=datetime.now(timezone.utc),
                 tell=show if a.dry_run else tell_coo, extra_dms=extra_dms, dm_feature=dm_feature)
    text = json.dumps(report, ensure_ascii=False, indent=1) + "\n"
    if a.dry_run:
        print(text)
        return 0
    write_private(a.out, text, a.group)
    print(f"{len(report['open_problems'])} open, letter {report['letter']}")
    return 1 if report["letter"]["due"] and not report["letter"]["sent"] else 0


if __name__ == "__main__":
    sys.exit(main())
