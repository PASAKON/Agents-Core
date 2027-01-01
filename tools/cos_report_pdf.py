#!/usr/bin/env python3
"""Zero-model 5-cadence COS Operations & Customer Care PDF generator (ISO A4 v2.0).

Reuses `lib/report_pdf_layout.py` (no duplicated CSS/HTML/Chromium/pdftoppm/LINE helpers)
and `tools/broker_revenue.py` partner env/HTTP helpers (`internal/sompong/partner/summary`).
Matches the CFO report CLI, JSON output, and exit-code contract 1:1:
  bash scripts/hub/org-python.sh tools/cos_report_pdf.py \
    --cadence daily|weekly|monthly|quarterly|annual --period <key> --out-dir <dir> \
    [--backfill] [--allow-partial-gross] [--private-meta PATH] [--render-png] [--json]

Exit codes:
  0  ok      -> PDF written, md5 computed, `line_text` emitted for daily/weekly ONLY.
  2  waiting -> all primary sources missing (unless `--allow-partial-gross` is passed).
  1  error   -> unexpected failure; runner records and retries.

Privacy & honesty invariants:
  - Agents-Core is PUBLIC: ZERO real figures, customer names, handles, account numbers,
    Drive folder IDs, company reg IDs, or PII in code, PDF, LINE, logs, tests, or PRs.
  - Any unavailable/unreadable source prints `ไม่มีข้อมูล` (never `0`, never an estimate).
  - Point-in-time snapshots (`exness_pending_bind`, `care_followups.sent_total`,
    `open_handoffs`, `OPEN.md`) are explicitly labeled as snapshot/running totals and
    return `None` (`ไม่มีข้อมูล`) on backfilled / historical periods.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Callable, Mapping
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import dm_test_account as dta  # noqa: E402
from lib import report_pdf_layout as layout  # noqa: E402
from tools import (  # noqa: E402
    broker_revenue,
    care_counts,
    exness_group_bind,
    line_group_post,
    lunar_daily_audit_card,
)

DEFAULT_PRIVATE_META = Path("/opt/MoonieXHQ/Work/cfo-pdf-suite/private_meta.json")
TH_TZ = timezone(timedelta(hours=7))
HQ = Path(str(ROOT).replace("\\", "/").split("/worktrees/")[0]).parents[1]
DEFAULT_OPEN_MD = HQ / "Projects" / "MoonieX" / "SomPong" / "docs" / "coo" / "OPEN.md"
DEFAULT_DM_DBS: tuple[tuple[str, Path], ...] = (
    ("@black_liquidity", HQ / "Work" / "bl-dm" / "state" / "bl_dm.sqlite3"),
    ("@mypasakon", HQ / "Work" / "mpk-dm" / "state" / "mpk_dm.sqlite3"),
)
DEFAULT_COMMENT_DBS: tuple[tuple[str, Path], ...] = (
    ("@black_liquidity", ROOT / "state" / "bl-comment-reply" / "ledger.sqlite3"),
    ("@mypasakon", ROOT / "state" / "mpk-comment-reply" / "ledger.sqlite3"),
)
DEFAULT_CARE_DBS: tuple[tuple[str, Path], ...] = (
    ("@mooniex", care_counts.STATE / "care_runtime.db"),
    ("@484hmkqs", care_counts.STATE / "care_bl_runtime.db"),
)

_EXNESS_PENDING_RE = re.compile(
    r"^(\d+)\s+port\(s\)\s+of\s+a\s+known\s+channel\s+sit\s+in\s+the\s+default\s+group\b"
)
_EXNESS_KNOWN_OTHER_SUBSTRS = ("is not AUTO:", "claimed by two channels")
_NEG_DONE_RE = re.compile(r"\bnot\s+(?:yet\s+)?(?:done|closed)\b")
_PARKED_RE = re.compile(r"\bparked\b")
_DONE_CHECK_RE = re.compile(r"\b(?:closed|done)\b")
_DONE_STATE_HEAD_RE = re.compile(r"^\s*\*{0,2}(?:closed|done)\b")
_SNAPSHOT_MAX_STALE_DAYS = 3


def _fmt_int(val: int | None) -> str:
    return layout.NO_DATA_LABEL if val is None else f"{int(val):,}"


def _fmt_pct(val: float | None) -> str:
    return layout.NO_DATA_LABEL if val is None else f"{float(val):.1f}%"


def _sum_ints_strict(vals: list[int | None]) -> int | None:
    if not vals or any(v is None for v in vals):
        return None
    return sum(int(v) for v in vals if v is not None)


def _as_nonneg_int(val: Any) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
        return val
    return None


def _parse_bkk_dt(raw: Any) -> datetime | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(TH_TZ)


def _parse_bkk_date(raw: Any) -> date | None:
    dt = _parse_bkk_dt(raw)
    return dt.date() if dt is not None else None


def _default_filename(cadence: str, period_key: str) -> str:
    start, end = layout.period_bounds(cadence, period_key)
    if cadence == "daily":
        return f"{start.isoformat()}_DAILY_MoonieX_Ops.pdf"
    if cadence == "weekly":
        iso_w = f"W{period_key.split('-W')[1]}"
        return f"{end.isoformat()}_WEEKLY_{iso_w}_MoonieX_Ops.pdf"
    if cadence == "monthly":
        iss_y, iss_m = layout.next_month_ym(start.year, start.month)
        return f"{iss_y:04d}-{iss_m:02d}_MONTHLY_{start.year:04d}-{start.month:02d}_MoonieX_Ops.pdf"
    if cadence == "quarterly":
        q = period_key.split("-Q")[1]
        return f"{start.year:04d}-Q{q}_QUARTERLY_MoonieX_Ops.pdf"
    return f"{start.year:04d}_ANNUAL_FY{start.year:04d}_MoonieX_Ops.pdf"


def _parse_exness_pending_bind(ledger_path: Path) -> tuple[int | None, str | None, str | None]:
    """Read latest entry from `exness_group_bind.CHECK_LEDGER` (`{at, moved, said}`)."""
    if not ledger_path.is_file():
        return None, None, "ledger_missing"
    try:
        lines = [
            ln.strip()
            for ln in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()
        ]
    except OSError:
        return None, None, "ledger_unreadable"

    for ln in reversed(lines):
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(rec, Mapping):
            continue
        said = rec.get("said")
        at_raw = rec.get("at")
        if not isinstance(said, list) or not isinstance(at_raw, str):
            continue
        dt_bkk = _parse_bkk_dt(at_raw)
        at_label = dt_bkk.strftime("%Y-%m-%d %H:%M TH") if dt_bkk is not None else None
        pending: int | None = None
        for entry in said:
            msg = str(entry or "").strip()
            if not msg:
                continue
            match = _EXNESS_PENDING_RE.match(msg)
            if match:
                pending = int(match.group(1))
            elif any(tok in msg for tok in _EXNESS_KNOWN_OTHER_SUBSTRS):
                continue
            else:
                # Unknown/error string from note() (e.g. "hub unreachable", "read failed") -> never assume 0.
                return None, at_label, "last_check_error"
        return (0 if pending is None else pending), at_label, None
    return None, None, "ledger_empty_or_invalid"


def _fetch_partner_summary_counts(
    broker: str,
    start: date,
    end: date,
    eff_env: Mapping[str, str],
    do_http: Callable[..., tuple[int, Any]],
) -> tuple[int | None, int | None, list[dict[str, str]]]:
    """Query ClaudeFlow `/internal/sompong/partner/summary` (max 31 days per call)."""
    missing: list[dict[str, str]] = []
    sompong_key = (
        eff_env.get("SOMPONG_INTERNAL_KEY")
        or eff_env.get("SOMPONG_INTERNAL_BEARER")
        or ""
    ).strip()
    if not sompong_key:
        missing.append({"source": f"partner_api:{broker}", "reason": "no_partner_key"})
        return None, None, missing

    partner_base = (
        eff_env.get("LUNAR_PARTNER_API_URL") or broker_revenue._DEFAULT_PARTNER_API_URL
    ).strip().rstrip("/")
    chunks: list[tuple[date, date]] = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=30), end)
        chunks.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)

    acct_total = 0
    acct_ok = True
    active_single: int | None = None
    active_reason: str | None = None
    for c_from, c_to in chunks:
        qs = urlencode({"broker": broker, "from": c_from.isoformat(), "to": c_to.isoformat()})
        try:
            status, payload = do_http(
                "GET",
                f"{partner_base}/internal/sompong/partner/summary?{qs}",
                headers={"Authorization": f"Bearer {sompong_key}"},
                timeout_s=15.0,
            )
        except OSError:
            missing.append({"source": f"partner_api:{broker}", "reason": "unreachable"})
            return None, None, missing
        if status != 200 or not isinstance(payload, Mapping):
            missing.append({"source": f"partner_api:{broker}", "reason": f"http_{status}"})
            return None, None, missing

        rows_n = _as_nonneg_int(payload.get("account_rows"))
        if rows_n is None:
            acct_ok = False
        else:
            acct_total += rows_n

        if len(chunks) == 1:
            act_n = _as_nonneg_int(payload.get("active_accounts"))
            if act_n is None:
                active_reason = "active_accounts_unavailable"
            else:
                active_single = act_n

    if not acct_ok:
        missing.append({"source": f"partner_api:{broker}:accounts", "reason": "account_rows_unavailable"})
    if len(chunks) > 1:
        active_reason = "range_exceeds_31d_not_distinct"
    if active_reason is not None:
        missing.append({"source": f"partner_api:{broker}:active", "reason": active_reason})

    return (acct_total if acct_ok else None), active_single, missing


def _collect_partner_signups(
    start: date,
    end: date,
    *,
    snapshot_allowed: bool = True,
    partner_env: Mapping[str, str] | None = None,
    do_http: Callable[..., tuple[int, Any]] | None = None,
    exness_check_ledger: Path = exness_group_bind.CHECK_LEDGER,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Read XM/Exness aggregate counts from ClaudeFlow internal partner API + Exness bind snapshot."""
    missing: list[dict[str, str]] = []
    out: dict[str, Any] = {
        "xm_new": None,
        "exness_new": None,
        "xm_active_traded": None,
        "exness_active_traded": None,
        "active_traded": None,
        "exness_pending_bind": None,
        "exness_pending_bind_at": None,
    }
    if snapshot_allowed:
        pending, checked_at, err_reason = _parse_exness_pending_bind(Path(exness_check_ledger))
        out["exness_pending_bind"] = pending
        out["exness_pending_bind_at"] = checked_at
        if err_reason is not None:
            missing.append({"source": "exness_group_bind", "reason": err_reason})
    else:
        missing.append({"source": "exness_group_bind", "reason": "snapshot_unavailable_for_backfill"})

    eff_env = broker_revenue._load_partner_env(partner_env)
    eff_http = do_http or broker_revenue._http_json
    for broker in ("xm", "exness"):
        acct_n, act_n, b_missing = _fetch_partner_summary_counts(broker, start, end, eff_env, eff_http)
        missing.extend(b_missing)
        if broker == "xm":
            out["xm_new"] = acct_n
            out["xm_active_traded"] = act_n
        else:
            out["exness_new"] = acct_n
            out["exness_active_traded"] = act_n

    out["active_traded"] = _sum_ints_strict([out["xm_active_traded"], out["exness_active_traded"]])
    return out, missing


def _collect_line_oa(
    start: date,
    end: date,
    *,
    snapshot_allowed: bool = True,
    care_dbs: tuple[tuple[str, Path], ...] = DEFAULT_CARE_DBS,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    days_back = max((eff_now.astimezone(TH_TZ).date() - start).days + 2, 2)
    per_ch: dict[str, dict[str, int | None]] = {}
    in_sum = out_sum = follow_sum = unfollow_sum = fu_sum = open_sum = 0
    ok_any = False
    follow_events_all_ok = True
    fu_all_ok = snapshot_allowed
    open_all_ok = snapshot_allowed

    if not snapshot_allowed:
        missing.append({"source": "line_oa_followups", "reason": "snapshot_unavailable_for_backfill"})
        missing.append({"source": "line_oa_open_handoffs", "reason": "snapshot_unavailable_for_backfill"})

    for channel, db_path in care_dbs:
        if not db_path.is_file():
            missing.append({"source": f"line_oa:{channel}", "reason": "db_missing"})
            per_ch[channel] = {
                "in": None,
                "out": None,
                "follows": None,
                "unfollows": None,
                "followups_running": None,
                "open_handoffs": None,
            }
            follow_events_all_ok = False
            fu_all_ok = False
            open_all_ok = False
            continue
        try:
            res = care_counts.account_counts(db_path, now=eff_now, days=days_back)
        except Exception:  # noqa: BLE001
            missing.append({"source": f"line_oa:{channel}", "reason": "db_unreadable"})
            per_ch[channel] = {
                "in": None,
                "out": None,
                "follows": None,
                "unfollows": None,
                "followups_running": None,
                "open_handoffs": None,
            }
            follow_events_all_ok = False
            fu_all_ok = False
            open_all_ok = False
            continue

        ok_any = True
        has_follow_events = res.get("follow_events") is not None
        if not has_follow_events:
            follow_events_all_ok = False
            missing.append({"source": f"line_oa_follow_events:{channel}", "reason": "table_missing"})

        ch_in = ch_out = ch_f = ch_u = 0
        for d_str, cnt_map in (res.get("days") or {}).items():
            d_obj = _parse_bkk_date(d_str)
            if d_obj is None or not (start <= d_obj <= end):
                continue
            ch_in += int(cnt_map.get("messages_received", 0))
            ch_out += int(cnt_map.get("replies_sent", 0))
            if has_follow_events:
                ch_f += int(cnt_map.get("follows", 0))
                ch_u += int(cnt_map.get("unfollows", 0))

        fu_running: int | None = None
        open_n: int | None = None
        if snapshot_allowed:
            fu_obj = res.get("followups")
            if isinstance(fu_obj, Mapping) and _as_nonneg_int(fu_obj.get("sent_total")) is not None:
                fu_running = int(fu_obj["sent_total"])
                fu_sum += fu_running
            else:
                fu_all_ok = False
                missing.append({"source": f"line_oa_followups:{channel}", "reason": "table_missing"})
            open_list = res.get("open_handoffs")
            if isinstance(open_list, list):
                open_n = len(open_list)
                open_sum += open_n
            else:
                open_all_ok = False

        per_ch[channel] = {
            "in": ch_in,
            "out": ch_out,
            "follows": ch_f if has_follow_events else None,
            "unfollows": ch_u if has_follow_events else None,
            "followups_running": fu_running,
            "open_handoffs": open_n,
        }
        in_sum += ch_in
        out_sum += ch_out
        if has_follow_events:
            follow_sum += ch_f
            unfollow_sum += ch_u

    all_ok = ok_any and all(v["in"] is not None for v in per_ch.values())
    return {
        "channels": per_ch,
        "ok_any": ok_any,
        "total_in": in_sum if all_ok else None,
        "total_out": out_sum if all_ok else None,
        "total_follows": follow_sum if (all_ok and follow_events_all_ok) else None,
        "total_unfollows": unfollow_sum if (all_ok and follow_events_all_ok) else None,
        "followups_running_total": fu_sum if (all_ok and fu_all_ok) else None,
        "open_handoffs": open_sum if (all_ok and open_all_ok) else None,
    }, missing


_UNSET: Any = object()


def _collect_tiktok_dm(
    start: date,
    end: date,
    *,
    dm_dbs: tuple[tuple[str, Path], ...] = DEFAULT_DM_DBS,
    viewer_config: Path | None = None,
    excluded_handle: Any = _UNSET,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    per_ch: dict[str, dict[str, int | None]] = {}
    ok_any = False
    excl = (
        dta.load_excluded_test_viewer(viewer_config, warn=True)[0]
        if excluded_handle is _UNSET
        else excluded_handle
    )
    for channel, db_path in dm_dbs:
        if not db_path.is_file():
            missing.append({"source": f"tiktok_dm:{channel}", "reason": "db_missing"})
            per_ch[channel] = {"in": None, "out": None, "escalated": None}
            continue
        try:
            with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
                m_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
                if "user_handle" in m_cols:
                    m_rows = conn.execute("SELECT user_handle, direction, status, ts FROM messages").fetchall()
                else:
                    m_rows = [(None, d, s, t) for d, s, t in conn.execute("SELECT direction, status, ts FROM messages").fetchall()]
                in_c = out_c = 0
                for handle, direction, status, ts in m_rows:
                    if dta.is_excluded_test_account(handle, ts, excluded_handle=excl):
                        continue
                    d_obj = _parse_bkk_date(ts)
                    if d_obj is None or not (start <= d_obj <= end):
                        continue
                    if direction == "in" and str(status or "") != "dry_run":
                        in_c += 1
                    elif direction == "out" and str(status or "") == "sent":
                        out_c += 1
                e_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(escalations)").fetchall()}
                if "user_handle" in e_cols:
                    esc_rows = conn.execute("SELECT user_handle, mode, created_at FROM escalations").fetchall()
                else:
                    esc_rows = [(None, m, t) for m, t in conn.execute("SELECT mode, created_at FROM escalations").fetchall()]
                esc_c = sum(
                    1
                    for handle, mode, ts in esc_rows
                    if mode == "live"
                    and not dta.is_excluded_test_account(handle, ts, excluded_handle=excl)
                    and (d_obj := _parse_bkk_date(ts)) is not None
                    and start <= d_obj <= end
                )
            ok_any = True
            per_ch[channel] = {"in": in_c, "out": out_c, "escalated": esc_c}
        except Exception:  # noqa: BLE001
            missing.append({"source": f"tiktok_dm:{channel}", "reason": "db_unreadable"})
            per_ch[channel] = {"in": None, "out": None, "escalated": None}

    all_ok = ok_any and all(v["in"] is not None for v in per_ch.values())
    return {
        "channels": per_ch,
        "ok_any": ok_any,
        "total_in": sum(int(v["in"] or 0) for v in per_ch.values()) if all_ok else None,
        "total_out": sum(int(v["out"] or 0) for v in per_ch.values()) if all_ok else None,
        "total_escalated": sum(int(v["escalated"] or 0) for v in per_ch.values()) if all_ok else None,
    }, missing


def _collect_tiktok_comments(
    start: date,
    end: date,
    *,
    comment_dbs: tuple[tuple[str, Path], ...] = DEFAULT_COMMENT_DBS,
    viewer_config: Path | None = None,
    excluded_handle: Any = _UNSET,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Count verified sent replies only (`status = 'sent'`; `retry_ok` means proved NOT sent)."""
    missing: list[dict[str, str]] = []
    per_ch: dict[str, int | None] = {}
    ok_any = False
    excl = (
        dta.load_excluded_test_viewer(viewer_config, warn=True)[0]
        if excluded_handle is _UNSET
        else excluded_handle
    )
    for channel, db_path in comment_dbs:
        if not db_path.is_file():
            missing.append({"source": f"tiktok_comments:{channel}", "reason": "db_missing"})
            per_ch[channel] = None
            continue
        try:
            with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
                a_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(actions)").fetchall()}
                if "author" in a_cols:
                    rows = conn.execute(
                        "SELECT author, updated_at FROM actions WHERE kind='reply' AND status = 'sent'"
                    ).fetchall()
                else:
                    rows = [
                        (None, ts)
                        for (ts,) in conn.execute(
                            "SELECT updated_at FROM actions WHERE kind='reply' AND status = 'sent'"
                        ).fetchall()
                    ]
            cnt = sum(
                1
                for author, ts in rows
                if not dta.is_excluded_test_account(author, ts, excluded_handle=excl)
                and (d_obj := _parse_bkk_date(ts)) is not None
                and start <= d_obj <= end
            )
            ok_any = True
            per_ch[channel] = cnt
        except Exception:  # noqa: BLE001
            missing.append({"source": f"tiktok_comments:{channel}", "reason": "db_unreadable"})
            per_ch[channel] = None
    all_ok = ok_any and all(v is not None for v in per_ch.values())
    return {
        "channels": per_ch,
        "ok_any": ok_any,
        "total_sent": sum(int(v or 0) for v in per_ch.values()) if all_ok else None,
    }, missing


def _collect_openchat_posts(
    start: date,
    end: date,
    *,
    queue_db: Path = line_group_post.QUEUE_DB_PATH,
) -> tuple[dict[str, int | None], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    if not Path(queue_db).is_file():
        missing.append({"source": "line_openchat", "reason": "queue_db_missing"})
        return {"posts_sent": None, "groups_active": None}, missing
    try:
        with closing(sqlite3.connect(f"file:{queue_db}?mode=ro", uri=True, timeout=5)) as conn:
            rows = conn.execute(
                "SELECT group_slug, COALESCE(finished_at, created_at) FROM post_queue WHERE state='done'"
            ).fetchall()
        matched_groups: set[str] = set()
        total = 0
        for slug, ts in rows:
            d_obj = _parse_bkk_date(ts)
            if d_obj is not None and start <= d_obj <= end:
                total += 1
                matched_groups.add(str(slug or ""))
        return {"posts_sent": total, "groups_active": len(matched_groups)}, missing
    except Exception:  # noqa: BLE001
        missing.append({"source": "line_openchat", "reason": "queue_db_unreadable"})
        return {"posts_sent": None, "groups_active": None}, missing


def _parse_open_md(open_md_path: Path) -> tuple[int, int, int]:
    """Parse 5-col (`|#|Order|Owner|State|Check|`) and 6-col (`|#|Date|Order|Owner|State|Check|`) rows.

    Returns `(issues_open, issues_done, issues_parked)`. Parked rows are counted separately, never as done.
    """
    open_cnt = done_cnt = parked_cnt = 0
    for ln in open_md_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln.startswith("|"):
            continue
        raw_parts = [c.strip() for c in ln.split("|")]
        if raw_parts and raw_parts[0] == "":
            raw_parts = raw_parts[1:]
        if ln.rstrip().endswith("|") and raw_parts and raw_parts[-1] == "":
            raw_parts = raw_parts[:-1]
        if len(raw_parts) < 5 or not raw_parts[0].isdigit():
            continue
        state_col = raw_parts[-2].lower()
        check_col = raw_parts[-1].lower()
        check_clean = _NEG_DONE_RE.sub("", check_col)
        state_clean = _NEG_DONE_RE.sub("", state_col)
        if _PARKED_RE.search(check_col) or (
            _PARKED_RE.search(state_col) and not _DONE_CHECK_RE.search(check_clean)
        ):
            parked_cnt += 1
        elif _DONE_CHECK_RE.search(check_clean) or _DONE_STATE_HEAD_RE.search(state_clean):
            done_cnt += 1
        else:
            open_cnt += 1
    return open_cnt, done_cnt, parked_cnt


def _collect_audit_and_issues(
    start: date,
    end: date,
    *,
    snapshot_allowed: bool = True,
    reviews_path: Path = lunar_daily_audit_card.DEFAULT_REVIEWS_JSONL,
    open_md_path: Path = DEFAULT_OPEN_MD,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    avg_stars: float | None = None
    review_count: int | None = None
    if Path(reviews_path).is_file():
        try:
            stars: list[float] = []
            for raw in Path(reviews_path).read_text(encoding="utf-8", errors="replace").splitlines():
                s = raw.strip()
                if not s:
                    continue
                rec = json.loads(s)
                if not isinstance(rec, Mapping):
                    continue
                # Real ingest_review() writer emits `recorded_at` and `stars`.
                d_obj = _parse_bkk_date(
                    rec.get("recorded_at") or rec.get("ts") or rec.get("answered_at") or rec.get("date")
                )
                if d_obj is None or not (start <= d_obj <= end):
                    continue
                st = rec.get("stars") if rec.get("stars") is not None else rec.get("rating_stars")
                if isinstance(st, (int, float)) and not isinstance(st, bool) and 1 <= float(st) <= 5:
                    stars.append(float(st))
            review_count = len(stars)
            avg_stars = round(sum(stars) / len(stars), 2) if stars else None
        except Exception:  # noqa: BLE001
            missing.append({"source": "lunar_audit", "reason": "reviews_unreadable"})
    else:
        missing.append({"source": "lunar_audit", "reason": "reviews_missing"})

    issues_open: int | None = None
    issues_done: int | None = None
    issues_parked: int | None = None
    if not snapshot_allowed:
        missing.append({"source": "open_md", "reason": "snapshot_unavailable_for_backfill"})
    elif Path(open_md_path).is_file():
        try:
            issues_open, issues_done, issues_parked = _parse_open_md(Path(open_md_path))
        except OSError:
            missing.append({"source": "open_md", "reason": "unreadable"})
    else:
        missing.append({"source": "open_md", "reason": "file_missing"})

    return {
        "avg_stars": avg_stars,
        "review_count": review_count,
        "issues_open": issues_open,
        "issues_done": issues_done,
        "issues_parked": issues_parked,
        "sla_pct": None,
    }, missing


def collect_cos_data(
    cadence: str,
    period_key: str,
    *,
    is_backfill: bool = False,
    now_utc: datetime | None = None,
    partner_env: Mapping[str, str] | None = None,
    do_http: Callable[..., tuple[int, Any]] | None = None,
    exness_check_ledger: Path = exness_group_bind.CHECK_LEDGER,
    care_dbs: tuple[tuple[str, Path], ...] = DEFAULT_CARE_DBS,
    dm_dbs: tuple[tuple[str, Path], ...] = DEFAULT_DM_DBS,
    comment_dbs: tuple[tuple[str, Path], ...] = DEFAULT_COMMENT_DBS,
    openchat_db: Path = line_group_post.QUEUE_DB_PATH,
    reviews_path: Path = lunar_daily_audit_card.DEFAULT_REVIEWS_JSONL,
    open_md_path: Path = DEFAULT_OPEN_MD,
    viewer_config: Path | None = None,
) -> dict[str, Any]:
    start, end = layout.period_bounds(cadence, period_key)
    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    today_th = eff_now.astimezone(TH_TZ).date()
    snapshot_allowed = (not bool(is_backfill)) and (end >= today_th - timedelta(days=_SNAPSHOT_MAX_STALE_DAYS))
    missing: list[dict[str, str]] = []

    signups, m_s = _collect_partner_signups(
        start,
        end,
        snapshot_allowed=snapshot_allowed,
        partner_env=partner_env,
        do_http=do_http,
        exness_check_ledger=exness_check_ledger,
    )
    missing.extend(m_s)
    line_oa, m_l = _collect_line_oa(
        start,
        end,
        snapshot_allowed=snapshot_allowed,
        care_dbs=care_dbs,
        now_utc=eff_now,
    )
    missing.extend(m_l)
    excluded_viewer, _viewer_warn = dta.load_excluded_test_viewer(viewer_config, warn=True)
    tiktok_dm, m_d = _collect_tiktok_dm(start, end, dm_dbs=dm_dbs, excluded_handle=excluded_viewer)
    missing.extend(m_d)
    tiktok_comments, m_c = _collect_tiktok_comments(start, end, comment_dbs=comment_dbs, excluded_handle=excluded_viewer)
    missing.extend(m_c)
    openchat, m_o = _collect_openchat_posts(start, end, queue_db=openchat_db)
    missing.extend(m_o)
    quality, m_q = _collect_audit_and_issues(
        start,
        end,
        snapshot_allowed=snapshot_allowed,
        reviews_path=reviews_path,
        open_md_path=open_md_path,
    )
    missing.extend(m_q)

    any_primary = any((
        signups["xm_new"] is not None,
        signups["exness_new"] is not None,
        line_oa["ok_any"],
        tiktok_dm["ok_any"],
        tiktok_comments["ok_any"],
        openchat["posts_sent"] is not None,
    ))
    total_signups = _sum_ints_strict([signups["xm_new"], signups["exness_new"]])
    total_in = _sum_ints_strict([line_oa["total_in"], tiktok_dm["total_in"]])
    total_out = _sum_ints_strict([
        line_oa["total_out"],
        tiktok_dm["total_out"],
        tiktok_comments["total_sent"],
        openchat["posts_sent"],
    ])
    active_channels = sum(
        1
        for flag in (
            line_oa["ok_any"],
            tiktok_dm["ok_any"],
            tiktok_comments["ok_any"],
            openchat["posts_sent"] is not None and (openchat["posts_sent"] or 0) > 0,
        )
        if flag
    )

    return {
        "cadence": cadence,
        "period_key": period_key,
        "start_date": start,
        "end_date": end,
        "period_label": layout.thai_period_label(cadence, period_key),
        "is_backfill": bool(is_backfill),
        "snapshot_allowed": snapshot_allowed,
        "generated_at": eff_now.astimezone(TH_TZ).strftime("%Y-%m-%d %H:%M TH"),
        "any_primary": any_primary,
        "signups": signups,
        "total_signups": total_signups,
        "line_oa": line_oa,
        "tiktok_dm": tiktok_dm,
        "tiktok_comments": tiktok_comments,
        "openchat": openchat,
        "quality": quality,
        "total_in": total_in,
        "total_out": total_out,
        "active_channels": active_channels if any_primary else None,
        "missing_inputs": missing,
    }


def render_cos_html(d: Mapping[str, Any], meta: Mapping[str, Any], filename: str) -> str:
    """Render ISO A4 v2.0 Thai CPA-style Operations & Care statement sharing `lib/report_pdf_layout.py`."""
    company = meta.get("company") or {}
    fr = meta.get("fonts_and_render") or {}
    font_path_raw = fr.get("thai_font_ttf")
    font_b64 = layout.font_to_base64(Path(font_path_raw)) if font_path_raw else ""
    css = layout.base_cpa_css(font_b64, margins_mm=fr.get("margins_mm"))

    co_line = f"{company.get('name_th', 'Company')} ({company.get('name_en', 'CO., LTD.')})"
    reg_id = str(company.get("reg_id") or "")
    cadence = str(d["cadence"])
    period_key = str(d["period_key"])
    badge = f"COS-{cadence.upper()}-{period_key}" + (" · [BACKFILL]" if d.get("is_backfill") else "")
    warn = bool(d.get("is_backfill") or d.get("missing_inputs"))
    meta_line = f"ทะเบียนนิติบุคคล {reg_id} · ข้อมูลรวมไร้ข้อมูลส่วนบุคคลลูกค้า (Zero-PII Aggregates)"
    office = "ฝ่ายปฏิบัติการและดูแลลูกค้า (COS SomPong)"

    s = d["signups"]
    lo = d["line_oa"]
    dm = d["tiktok_dm"]
    cm = d["tiktok_comments"]
    oc = d["openchat"]
    ql = d["quality"]

    ex_bind_note = (
        f"รอผูกกลุ่ม {_fmt_int(s['exness_pending_bind'])} (snapshot {s['exness_pending_bind_at']})"
        if s["exness_pending_bind"] is not None and s["exness_pending_bind_at"]
        else f"รอผูกกลุ่ม {_fmt_int(s['exness_pending_bind'])}"
    )

    channel_rows: list[str] = []
    for ch, vals in lo["channels"].items():
        channel_rows.append(
            f'<tr><td class="indent-1">LINE OA {layout.esc(ch)}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["in"]))}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["out"]))}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["follows"]))}</td>'
            f'<td class="r deduct">{layout.esc(_fmt_int(vals["unfollows"]))}</td>'
            f'<td class="r">—</td></tr>'
        )
    for ch, vals in dm["channels"].items():
        channel_rows.append(
            f'<tr><td class="indent-1">TikTok DM {layout.esc(ch)}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["in"]))}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["out"]))}</td>'
            '<td class="c">—</td><td class="c">—</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["escalated"]))} (ส่งคน)</td></tr>'
        )
    for ch, cnt in cm["channels"].items():
        channel_rows.append(
            f'<tr><td class="indent-1">TikTok Comments {layout.esc(ch)}</td>'
            '<td class="c">—</td>'
            f'<td class="r">{layout.esc(_fmt_int(cnt))}</td>'
            '<td class="c">—</td><td class="c">—</td><td class="c">—</td></tr>'
        )
    channel_rows.append(
        '<tr><td class="indent-1">LINE OpenChat (Mentor.G)</td>'
        '<td class="c">—</td>'
        f'<td class="r">{layout.esc(_fmt_int(oc["posts_sent"]))}</td>'
        '<td class="c">—</td><td class="c">—</td>'
        f'<td class="r">{layout.esc(_fmt_int(oc["groups_active"]))} กลุ่ม</td></tr>'
    )

    avg_stars_txt = f"{ql['avg_stars']:.2f}/5" if ql["avg_stars"] is not None else layout.NO_DATA_LABEL
    body_main = (
        '<table class="acct"><thead><tr>'
        '<th style="width:44%;">รายการพอร์ตโบรกเกอร์ในงวด (Partner API)</th>'
        '<th class="c" style="width:8%;">หมายเหตุ</th>'
        '<th class="r" style="width:18%;">จำนวน (พอร์ต)</th>'
        '<th class="r" style="width:30%;">ฐานข้อมูล / สถานะ</th>'
        '</tr></thead><tbody>'
        f'<tr><td class="indent-1">XM Partner (auto-rebate list rows)</td><td class="c">1</td><td class="r">{layout.esc(_fmt_int(s["xm_new"]))}</td><td class="r">Partner API (EET)</td></tr>'
        f'<tr><td class="indent-1">Exness Partner สมัครใหม่</td><td class="c">1</td><td class="r">{layout.esc(_fmt_int(s["exness_new"]))}</td><td class="r">{layout.esc(ex_bind_note)}</td></tr>'
        f'<tr><td class="indent-1">พอร์ตเริ่มเทรดจริง (XM / Exness)</td><td class="c">2</td><td class="r">{layout.esc(_fmt_int(s["active_traded"]))}</td><td class="r">XM {layout.esc(_fmt_int(s["xm_active_traded"]))} · EX {layout.esc(_fmt_int(s["exness_active_traded"]))}</td></tr>'
        f'<tr class="subtotal"><td colspan="2">รวมรายการพอร์ตจาก Partner API</td><td class="r">{layout.esc(_fmt_int(d["total_signups"]))}</td><td class="r">ข้อมูลจริงเท่านั้น</td></tr>'
        '</tbody></table>'
        '<table class="acct"><thead><tr>'
        '<th style="width:34%;">ช่องทาง (ปริมาณในงวดเท่านั้น)</th>'
        '<th class="r" style="width:12%;">ทักเข้า</th>'
        '<th class="r" style="width:12%;">ส่งออก</th>'
        '<th class="r" style="width:12%;">Follow</th>'
        '<th class="r" style="width:12%;">Unfollow</th>'
        '<th class="r" style="width:18%;">หมายเหตุ</th>'
        f'</tr></thead><tbody>{"".join(channel_rows)}'
        f'<tr class="net-total"><td>รวมทุกช่องทางที่มีข้อมูลครบ</td><td class="r">{layout.esc(_fmt_int(d["total_in"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(d["total_out"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(lo["total_follows"]))}</td>'
        f'<td class="r deduct">{layout.esc(_fmt_int(lo["total_unfollows"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(d["active_channels"]))} ช่องทาง</td></tr>'
        '</tbody></table>'
        '<table class="acct"><thead><tr>'
        '<th style="width:42%;">สถานะ ณ ปัจจุบัน (Snapshot / Running Total)</th>'
        '<th class="r" style="width:14%;">ปิดจบ</th>'
        '<th class="r" style="width:14%;">ค้างอยู่</th>'
        '<th class="r" style="width:14%;">พักไว้ (Parked)</th>'
        '<th class="r" style="width:16%;">คะแนน / SLA</th>'
        '</tr></thead><tbody>'
        f'<tr><td class="indent-1">รายการปัญหา (OPEN.md — snapshot)</td><td class="r">{layout.esc(_fmt_int(ql["issues_done"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(ql["issues_open"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(ql["issues_parked"]))}</td>'
        f'<td class="r">{layout.esc(avg_stars_txt)}</td></tr>'
        f'<tr><td class="indent-1">Handoff LINE OA รอคน (snapshot)</td><td class="c">—</td>'
        f'<td class="r">{layout.esc(_fmt_int(lo["open_handoffs"]))}</td>'
        '<td class="c">—</td>'
        f'<td class="r">SLA {layout.esc(_fmt_pct(ql["sla_pct"]))}</td></tr>'
        f'<tr><td class="indent-1">ติดตามสะสมค้าง LINE OA (running total)</td><td class="c">—</td>'
        f'<td class="r">{layout.esc(_fmt_int(lo["followups_running_total"]))}</td>'
        '<td class="c">—</td><td class="r">ไม่ใช่ยอดงวดนี้</td></tr>'
        '</tbody></table>'
    )

    if cadence == "daily":
        title = "รายงานปฏิบัติการและดูแลลูกค้าประจำวัน (DAILY OPERATIONS STATEMENT)"
        header = layout.render_cpa_header(co_line, title, f"สำหรับวันที่ {d['period_label']}", meta_line)
        meta_bar = layout.render_meta_bar(f"หน่วยงาน: {office} · มาตรฐานกระดาษ A4", badge, warn=warn)
        p1 = layout.render_cpa_page(header, meta_bar, body_main, f"Archive: {filename} · ISO A4 Standard", f"Generated: {d['generated_at']} · Page 1 / 1")
        return layout.render_cpa_document(badge, [p1], css)

    title_map = {
        "weekly": "รายงานปฏิบัติการและดูแลลูกค้าประจำสัปดาห์ (WEEKLY OPERATIONS REVIEW)",
        "monthly": "รายงานปฏิบัติการและดูแลลูกค้าประจำเดือน (MONTHLY OPERATIONS STATEMENT)",
        "quarterly": "รายงานปฏิบัติการและดูแลลูกค้าประจำไตรมาส (QUARTERLY OPERATIONS REVIEW)",
        "annual": "รายงานปฏิบัติการและดูแลลูกค้าประจำปี (ANNUAL OPERATIONS SCORECARD)",
    }
    header1 = layout.render_cpa_header(co_line, title_map[cadence], f"สำหรับงวด {d['period_label']}", meta_line)
    meta_bar1 = layout.render_meta_bar(f"หน่วยงาน: {office} · มาตรฐานกระดาษ A4", badge, warn=warn)
    p1 = layout.render_cpa_page(header1, meta_bar1, body_main, "หมายเหตุประกอบรายงานหน้า 2 · ISO A4 Standard", f"Generated: {d['generated_at']} · Page 1 / 2")

    header2 = layout.render_cpa_header(co_line, "หมายเหตุประกอบรายงานปฏิบัติการ (OPERATIONS NOTES)", f"สำหรับงวด {d['period_label']}", meta_line)
    missing_summary = (
        ", ".join(f"{m['source']} ({m['reason']})" for m in d["missing_inputs"])
        if d["missing_inputs"]
        else "ครบถ้วนทุกแหล่งข้อมูล"
    )
    sign_html = layout.render_sign_grid(
        "ผู้จัดทำรายงาน (Prepared by)",
        office,
        str(company.get("approved_by_title") or "ผู้ตรวจสอบและอนุมัติ (Approved by)"),
        str(company.get("approved_by_name") or "Authorized Signatory"),
    )
    body2 = (
        '<div class="note-item"><b>หมายเหตุ 1 — แหล่งข้อมูลโบรกเกอร์:</b> ดึงจาก ClaudeFlow internal read-only partner summary '
        '(`Exness`: `client_account_created_from/to`; `XM`: `trader-list/auto-rebate` rows ในช่วงเวลา)</div>'
        '<div class="note-item"><b>หมายเหตุ 2 — พอร์ตเริ่มเทรดจริง &amp; ช่วง > 31 วัน:</b> Partner summary จำกัดสูงสุด 31 วันต่อคำขอ '
        'จึงแสดงจำนวนพอร์ตเทรดจริงเฉพาะงวด ≤ 31 วันเท่านั้น (งวดไตรมาส/ปีแสดง '
        f'{layout.NO_DATA_LABEL} เพื่อไม่ให้นับซ้ำ)</div>'
        '<div class="note-item"><b>หมายเหตุ 3 — ข้อมูล Snapshot / Running Total:</b> `OPEN.md`, `open_handoffs`, `exness_pending_bind` '
        'และ `care_followups.sent_total` เป็นยอด ณ ปัจจุบัน/ยอดสะสมค้าง จึงไม่รวมในยอดงวด และงวดย้อนหลัง (`--backfill`) แสดง '
        f'{layout.NO_DATA_LABEL} เสมอ</div>'
        '<div class="note-item"><b>หมายเหตุ 4 — กฎข้อมูลจริงและความเป็นส่วนตัว:</b> ข้อมูลที่ขาดแสดง '
        f'{layout.NO_DATA_LABEL} เสมอ และเอกสารนี้ไม่มี PII ของลูกค้าใดๆ</div>'
        f'<div class="risk-box"><b>สถานะแหล่งข้อมูล:</b> {layout.esc(missing_summary)}</div>'
        f'{sign_html}'
    )
    p2 = layout.render_cpa_page(header2, meta_bar1, body2, f"Archive: {filename} · ISO A4 Standard", f"Generated: {d['generated_at']} · Page 2 / 2")
    return layout.render_cpa_document(badge, [p1, p2], css)


def build_cos_line_text(d: Mapping[str, Any]) -> str | None:
    """Emit locked plain-text Option B LINE OA summary for daily & weekly ONLY."""
    cadence = str(d["cadence"])
    if cadence not in ("daily", "weekly"):
        return None
    start, end = d["start_date"], d["end_date"]
    if cadence == "daily":
        title = f"สรุปงานปฏิบัติการและดูแลลูกค้ารายวัน ({layout.thai_short_date(start)})"
        span_word = "วันนี้"
    else:
        iso_w = f"W{str(d['period_key']).split('-W')[1]}"
        title = f"สรุปงานปฏิบัติการและดูแลลูกค้ารายสัปดาห์ ({iso_w} · {start.day}–{layout.thai_short_date(end)})"
        span_word = "สัปดาห์นี้"

    s = d["signups"]
    lo = d["line_oa"]
    dm = d["tiktok_dm"]
    cm = d["tiktok_comments"]
    oc = d["openchat"]
    ql = d["quality"]
    star_txt = f"★{ql['avg_stars']:.1f}/5" if ql["avg_stars"] is not None else layout.NO_DATA_LABEL
    bind_txt = (
        f"รอผูกกลุ่ม {_fmt_int(s['exness_pending_bind'])} (snapshot {s['exness_pending_bind_at']})"
        if s["exness_pending_bind"] is not None and s["exness_pending_bind_at"]
        else f"รอผูกกลุ่ม {_fmt_int(s['exness_pending_bind'])}"
    )

    alerts: list[str] = []
    if d.get("missing_inputs"):
        alerts.append(f"มีข้อมูลขาด {len(d['missing_inputs'])} แหล่ง")
    else:
        alerts.append("ไม่มีประเด็นเร่งด่วน")
    alerts.append("PDF เต็มอยู่ใน Drive แล้ว")

    return layout.format_line_summary(
        title=title,
        subtitle="MoonieX Operations (COS SomPong)",
        top_totals=[
            f"ยอดพอร์ต Partner API {span_word}: {_fmt_int(d['total_signups'])} พอร์ต (XM {_fmt_int(s['xm_new'])} | Exness {_fmt_int(s['exness_new'])})",
            f"แชทเข้า-ส่งออก{span_word}: ทักเข้า {_fmt_int(d['total_in'])} | ส่งออก {_fmt_int(d['total_out'])} ({_fmt_int(d['active_channels'])} ช่องทาง)",
        ],
        sections=[
            (
                f"ยอดพอร์ต{span_word}",
                [
                    f"XM (auto-rebate rows): {_fmt_int(s['xm_new'])}",
                    f"Exness สมัครใหม่: {_fmt_int(s['exness_new'])} ({bind_txt})",
                    f"เริ่มเทรดจริง{span_word}: {_fmt_int(s['active_traded'])}",
                ],
            ),
            (
                f"แชท{span_word}",
                [
                    f"LINE OA: ทัก {_fmt_int(lo['total_in'])} | ส่ง {_fmt_int(lo['total_out'])} | บล็อก {_fmt_int(lo['total_unfollows'])}",
                    f"TikTok DM: ทัก {_fmt_int(dm['total_in'])} | ส่ง {_fmt_int(dm['total_out'])}",
                    f"TikTok Comments / OpenChat: ส่ง {_fmt_int(cm['total_sent'])} / โพสต์ {_fmt_int(oc['posts_sent'])}",
                    f"ติดตามสะสมค้าง LINE OA (running total): {_fmt_int(lo['followups_running_total'])}",
                ],
            ),
            (
                "สถานะ ณ ปัจจุบัน (snapshot) และคุณภาพ",
                [
                    f"OPEN.md: ปิดจบ {_fmt_int(ql['issues_done'])} | ค้าง {_fmt_int(ql['issues_open'])} | พักไว้ {_fmt_int(ql['issues_parked'])}",
                    f"Handoff LINE OA รอคน: {_fmt_int(lo['open_handoffs'])}",
                    f"SLA 24/7: {_fmt_pct(ql['sla_pct'])} | LuNar Audit ({span_word}): {star_txt}",
                ],
            ),
        ],
        alerts=alerts,
    )


def generate_cos_report(
    cadence: str,
    period_key: str,
    out_dir: Path,
    *,
    is_backfill: bool = False,
    allow_partial_gross: bool = False,
    private_meta_path: Path = DEFAULT_PRIVATE_META,
    render_png: bool = False,
    now_utc: datetime | None = None,
    collector_fn: Callable[..., dict[str, Any]] | None = None,
    pdf_renderer: Callable[..., Path] | None = None,
    png_renderer: Callable[..., list[Path]] | None = None,
) -> tuple[int, dict[str, Any]]:
    if cadence not in layout.VALID_CADENCES:
        raise ValueError("invalid_cadence")
    if not layout.validate_period_key(cadence, period_key):
        raise ValueError("invalid_period_key")

    meta = layout.load_private_meta(private_meta_path)
    if collector_fn is not None:
        data = collector_fn(cadence, period_key, is_backfill=is_backfill, now_utc=now_utc)
    else:
        data = collect_cos_data(cadence, period_key, is_backfill=is_backfill, now_utc=now_utc)

    if not data.get("any_primary") and not allow_partial_gross:
        return 2, {
            "status": "waiting",
            "cadence": cadence,
            "period_key": period_key,
            "pdf_path": None,
            "missing_inputs": data["missing_inputs"],
            "line_text": None,
        }

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    filename = _default_filename(cadence, period_key)
    stem = Path(filename).stem
    html_path = out / f"{stem}.html"
    pdf_path = out / filename
    html_path.write_text(render_cos_html(data, meta, filename), encoding="utf-8")

    fr = meta.get("fonts_and_render") or {}
    eff_pdf = pdf_renderer or layout.render_html_to_pdf
    eff_pdf(html_path, pdf_path, chromium_bin=fr.get("chromium_bin"))
    md5_hex = layout.file_md5(pdf_path)

    png_paths: list[str] = []
    if render_png:
        dpi = int(fr.get("pdftoppm_dpi") or 180)
        eff_png = png_renderer or layout.rasterize_pdf_to_pngs
        png_paths = [str(p) for p in eff_png(pdf_path, out / f"{stem}_p", dpi=dpi)]

    line_text = build_cos_line_text(data)
    payload: dict[str, Any] = {
        "status": "ok",
        "cadence": cadence,
        "period_key": period_key,
        "filename": filename,
        "pdf_path": str(pdf_path),
        "md5": md5_hex,
        "is_backfill": bool(is_backfill),
        "totals": {
            "total_signups": data["total_signups"],
            "total_in": data["total_in"],
            "total_out": data["total_out"],
            "active_channels": data["active_channels"],
        },
        "missing_inputs": data["missing_inputs"],
        "line_text": line_text,
    }
    if render_png:
        payload["png_paths"] = png_paths
    return 0, payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cadence", required=True, choices=layout.VALID_CADENCES)
    ap.add_argument("--period", required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--allow-partial-gross", action="store_true")
    ap.add_argument("--private-meta", type=Path, default=DEFAULT_PRIVATE_META)
    ap.add_argument("--render-png", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        rc, payload = generate_cos_report(
            args.cadence,
            args.period,
            args.out_dir,
            is_backfill=args.backfill,
            allow_partial_gross=args.allow_partial_gross,
            private_meta_path=args.private_meta,
            render_png=args.render_png,
        )
    except (ValueError, layout.PrivateMetaError, layout.PdfRenderError, FileNotFoundError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)[:120]}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "error", "error": type(exc).__name__}), file=sys.stderr)
        return 1

    print(json.dumps(payload, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
