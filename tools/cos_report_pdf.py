#!/usr/bin/env python3
"""Zero-model 5-cadence COS Operations & Customer Care PDF generator (ISO A4 v2.0).

Reuses `lib/report_pdf_layout.py` (no duplicated CSS/HTML/Chromium/pdftoppm/LINE helpers).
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
  - `lib.db.get_conn()` queries strictly use `?` placeholders (never `%s`).
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import report_pdf_layout as layout  # noqa: E402
from tools import care_counts, exness_group_bind, line_group_post, lunar_daily_audit_card  # noqa: E402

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


def _fmt_int(val: int | None) -> str:
    return layout.NO_DATA_LABEL if val is None else f"{int(val):,}"


def _fmt_pct(val: float | None) -> str:
    return layout.NO_DATA_LABEL if val is None else f"{float(val):.1f}%"


def _sum_ints_strict(vals: list[int | None]) -> int | None:
    if not vals or any(v is None for v in vals):
        return None
    return sum(int(v) for v in vals if v is not None)


def _parse_bkk_date(raw: Any) -> date | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(TH_TZ).date()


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


def _collect_partner_signups(
    start: date,
    end: date,
    *,
    conn_ctx: Callable[[], Any] | None = None,
) -> tuple[dict[str, int | None], list[dict[str, str]]]:
    """Read aggregate broker signups & active ports via lib.db.get_conn() using '?' placeholders."""
    missing: list[dict[str, str]] = []
    out: dict[str, int | None] = {
        "xm_new": None,
        "exness_new": None,
        "exness_pending_bind": None,
        "active_traded": None,
    }
    # 1. Exness pending-bind count from exness_group_bind check ledger (read-only).
    try:
        chk = exness_group_bind.CHECK_LEDGER
        if chk.is_file():
            lines = [ln.strip() for ln in chk.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            for ln in reversed(lines):
                try:
                    rec = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(rec, Mapping) and "pending_bind" in rec:
                    out["exness_pending_bind"] = int(rec["pending_bind"])
                    break
        if out["exness_pending_bind"] is None:
            missing.append({"source": "exness_group_bind", "reason": "ledger_missing_or_no_count"})
    except (OSError, ValueError):
        missing.append({"source": "exness_group_bind", "reason": "ledger_unreadable"})

    # 2. Aggregate signups & traded ports from partner_accounts / partner_volume (strictly '?').
    if conn_ctx is None and not os.environ.get("ORG_DB_URL", "").strip():
        missing.append({"source": "partner_accounts", "reason": "no_db_configured"})
        return out, missing
    try:
        if conn_ctx is not None:
            ctx = conn_ctx()
        else:
            from lib import db  # noqa: PLC0415

            ctx = db.get_conn(readonly=True)
        with ctx as conn:
            rows = conn.execute(
                "SELECT broker, COUNT(*) FROM partner_accounts WHERE created_date >= ? AND created_date <= ? GROUP BY broker",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            counts = {str(r[0] or "").strip().lower(): int(r[1]) for r in rows}
            out["xm_new"] = counts.get("xm", 0)
            out["exness_new"] = counts.get("exness", 0)
            vol_row = conn.execute(
                "SELECT COUNT(DISTINCT account_id) FROM partner_volume WHERE trade_date >= ? AND trade_date <= ? AND lots > 0",
                (start.isoformat(), end.isoformat()),
            ).fetchone()
            out["active_traded"] = int(vol_row[0]) if vol_row and vol_row[0] is not None else 0
    except Exception:  # noqa: BLE001 -- source absent or inaccessible -> NO_DATA_LABEL
        missing.append({"source": "partner_accounts", "reason": "table_unavailable"})
    return out, missing


def _collect_line_oa(
    start: date,
    end: date,
    *,
    care_dbs: tuple[tuple[str, Path], ...] = DEFAULT_CARE_DBS,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    days_back = max((eff_now.astimezone(TH_TZ).date() - start).days + 2, 2)
    per_ch: dict[str, dict[str, int | None]] = {}
    in_sum = out_sum = unfollow_sum = follow_sum = fu_sum = open_sum = 0
    ok_any = False

    for channel, db_path in care_dbs:
        if not db_path.is_file():
            missing.append({"source": f"line_oa:{channel}", "reason": "db_missing"})
            per_ch[channel] = {"in": None, "out": None, "follows": None, "unfollows": None, "followups": None, "open": None}
            continue
        try:
            res = care_counts.account_counts(db_path, now=eff_now, days=days_back)
        except Exception:  # noqa: BLE001
            missing.append({"source": f"line_oa:{channel}", "reason": "db_unreadable"})
            per_ch[channel] = {"in": None, "out": None, "follows": None, "unfollows": None, "followups": None, "open": None}
            continue
        ok_any = True
        ch_in = ch_out = ch_f = ch_u = 0
        for d_str, cnt_map in (res.get("days") or {}).items():
            d_obj = _parse_bkk_date(d_str)
            if d_obj is None or not (start <= d_obj <= end):
                continue
            ch_in += int(cnt_map.get("messages_received", 0))
            ch_out += int(cnt_map.get("replies_sent", 0))
            ch_f += int(cnt_map.get("follows", 0))
            ch_u += int(cnt_map.get("unfollows", 0))
        fu_obj = res.get("followups") or {}
        fu_total = int(fu_obj["sent_total"]) if isinstance(fu_obj, Mapping) and "sent_total" in fu_obj else None
        open_n = len(res.get("open_handoffs") or [])
        per_ch[channel] = {
            "in": ch_in,
            "out": ch_out,
            "follows": ch_f,
            "unfollows": ch_u,
            "followups": fu_total,
            "open": open_n,
        }
        in_sum += ch_in
        out_sum += ch_out
        follow_sum += ch_f
        unfollow_sum += ch_u
        open_sum += open_n
        if fu_total is not None:
            fu_sum += fu_total

    all_ok = ok_any and all(v["in"] is not None for v in per_ch.values())
    return {
        "channels": per_ch,
        "ok_any": ok_any,
        "total_in": in_sum if all_ok else None,
        "total_out": out_sum if all_ok else None,
        "total_follows": follow_sum if all_ok else None,
        "total_unfollows": unfollow_sum if all_ok else None,
        "total_followups": fu_sum if all_ok else None,
        "open_handoffs": open_sum if all_ok else None,
    }, missing


def _collect_tiktok_dm(
    start: date,
    end: date,
    *,
    dm_dbs: tuple[tuple[str, Path], ...] = DEFAULT_DM_DBS,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    per_ch: dict[str, dict[str, int | None]] = {}
    ok_any = False
    for channel, db_path in dm_dbs:
        if not db_path.is_file():
            missing.append({"source": f"tiktok_dm:{channel}", "reason": "db_missing"})
            per_ch[channel] = {"in": None, "out": None, "escalated": None}
            continue
        try:
            with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
                m_rows = conn.execute("SELECT direction, status, ts FROM messages").fetchall()
                in_c = out_c = 0
                for direction, status, ts in m_rows:
                    d_obj = _parse_bkk_date(ts)
                    if d_obj is None or not (start <= d_obj <= end):
                        continue
                    if direction == "in":
                        in_c += 1
                    elif direction == "out" and str(status or "") in ("sent", "ok"):
                        out_c += 1
                esc_rows = conn.execute("SELECT mode, created_at FROM escalations").fetchall()
                esc_c = sum(
                    1
                    for mode, ts in esc_rows
                    if mode == "live" and (d_obj := _parse_bkk_date(ts)) is not None and start <= d_obj <= end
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
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    per_ch: dict[str, int | None] = {}
    ok_any = False
    for channel, db_path in comment_dbs:
        if not db_path.is_file():
            missing.append({"source": f"tiktok_comments:{channel}", "reason": "db_missing"})
            per_ch[channel] = None
            continue
        try:
            with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)) as conn:
                rows = conn.execute(
                    "SELECT updated_at FROM actions WHERE kind='reply' AND status IN ('sent', 'retry_ok')"
                ).fetchall()
            cnt = sum(1 for (ts,) in rows if (d_obj := _parse_bkk_date(ts)) is not None and start <= d_obj <= end)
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


def _collect_audit_and_issues(
    start: date,
    end: date,
    *,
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
                d_obj = _parse_bkk_date(rec.get("ts") or rec.get("answered_at") or rec.get("date"))
                if d_obj is None or not (start <= d_obj <= end):
                    continue
                st = rec.get("rating_stars")
                if isinstance(st, (int, float)) and not isinstance(st, bool):
                    stars.append(float(st))
            review_count = len(stars)
            avg_stars = round(sum(stars) / len(stars), 2) if stars else None
        except Exception:  # noqa: BLE001
            missing.append({"source": "lunar_audit", "reason": "reviews_unreadable"})
    else:
        missing.append({"source": "lunar_audit", "reason": "reviews_missing"})

    issues_open: int | None = None
    issues_done: int | None = None
    if Path(open_md_path).is_file():
        try:
            o_cnt = d_cnt = 0
            for ln in Path(open_md_path).read_text(encoding="utf-8", errors="replace").splitlines():
                if not ln.startswith("|"):
                    continue
                cols = [c.strip() for c in ln.split("|")]
                if len(cols) < 5 or not cols[1].isdigit():
                    continue
                state = cols[4].lower()
                if "done" in state or "closed" in state or "parked" in state:
                    d_cnt += 1
                else:
                    o_cnt += 1
            issues_open = o_cnt
            issues_done = d_cnt
        except OSError:
            missing.append({"source": "open_md", "reason": "unreadable"})
    else:
        missing.append({"source": "open_md", "reason": "file_missing"})

    return {
        "avg_stars": avg_stars,
        "review_count": review_count,
        "issues_open": issues_open,
        "issues_done": issues_done,
        "sla_pct": None,
    }, missing


def collect_cos_data(
    cadence: str,
    period_key: str,
    *,
    is_backfill: bool = False,
    now_utc: datetime | None = None,
    partner_conn_ctx: Callable[[], Any] | None = None,
    care_dbs: tuple[tuple[str, Path], ...] = DEFAULT_CARE_DBS,
    dm_dbs: tuple[tuple[str, Path], ...] = DEFAULT_DM_DBS,
    comment_dbs: tuple[tuple[str, Path], ...] = DEFAULT_COMMENT_DBS,
    openchat_db: Path = line_group_post.QUEUE_DB_PATH,
    reviews_path: Path = lunar_daily_audit_card.DEFAULT_REVIEWS_JSONL,
    open_md_path: Path = DEFAULT_OPEN_MD,
) -> dict[str, Any]:
    start, end = layout.period_bounds(cadence, period_key)
    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    missing: list[dict[str, str]] = []

    signups, m_s = _collect_partner_signups(start, end, conn_ctx=partner_conn_ctx)
    missing.extend(m_s)
    line_oa, m_l = _collect_line_oa(start, end, care_dbs=care_dbs, now_utc=eff_now)
    missing.extend(m_l)
    tiktok_dm, m_d = _collect_tiktok_dm(start, end, dm_dbs=dm_dbs)
    missing.extend(m_d)
    tiktok_comments, m_c = _collect_tiktok_comments(start, end, comment_dbs=comment_dbs)
    missing.extend(m_c)
    openchat, m_o = _collect_openchat_posts(start, end, queue_db=openchat_db)
    missing.extend(m_o)
    quality, m_q = _collect_audit_and_issues(start, end, reviews_path=reviews_path, open_md_path=open_md_path)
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
    total_out = _sum_ints_strict([line_oa["total_out"], tiktok_dm["total_out"], tiktok_comments["total_sent"], openchat["posts_sent"]])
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

    channel_rows: list[str] = []
    for ch, vals in lo["channels"].items():
        channel_rows.append(
            f'<tr><td class="indent-1">LINE OA {layout.esc(ch)}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["in"]))}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["out"]))}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["follows"]))}</td>'
            f'<td class="r deduct">{layout.esc(_fmt_int(vals["unfollows"]))}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["followups"]))}</td></tr>'
        )
    for ch, vals in dm["channels"].items():
        channel_rows.append(
            f'<tr><td class="indent-1">TikTok DM {layout.esc(ch)}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["in"]))}</td>'
            f'<td class="r">{layout.esc(_fmt_int(vals["out"]))}</td>'
            f'<td class="c">—</td><td class="c">—</td>'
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
        '<th style="width:46%;">รายการยอดสมัครโบรกเกอร์ (IB Signups)</th>'
        '<th class="c" style="width:10%;">หมายเหตุ</th>'
        '<th class="r" style="width:22%;">จำนวน (พอร์ต)</th>'
        '<th class="r" style="width:22%;">สถานะ</th>'
        '</tr></thead><tbody>'
        f'<tr><td class="indent-1">XM Partner สมัครใหม่</td><td class="c">1</td><td class="r">{layout.esc(_fmt_int(s["xm_new"]))}</td><td class="r">EET cutoff</td></tr>'
        f'<tr><td class="indent-1">Exness Partner สมัครใหม่</td><td class="c">1</td><td class="r">{layout.esc(_fmt_int(s["exness_new"]))}</td><td class="r">รอผูกกลุ่ม {layout.esc(_fmt_int(s["exness_pending_bind"]))}</td></tr>'
        f'<tr><td class="indent-1">พอร์ตเริ่มเทรดจริง (&gt; 0 lot)</td><td class="c">1</td><td class="r">{layout.esc(_fmt_int(s["active_traded"]))}</td><td class="r">Active</td></tr>'
        f'<tr class="subtotal"><td colspan="2">รวมยอดสมัครใหม่ (XM + Exness)</td><td class="r">{layout.esc(_fmt_int(d["total_signups"]))}</td><td class="r">ข้อมูลจริงเท่านั้น</td></tr>'
        '</tbody></table>'
        '<table class="acct"><thead><tr>'
        '<th style="width:34%;">ช่องทาง (Omnichannel Volume)</th>'
        '<th class="r" style="width:12%;">ทักเข้า</th>'
        '<th class="r" style="width:12%;">ส่งออก</th>'
        '<th class="r" style="width:12%;">Follow</th>'
        '<th class="r" style="width:12%;">Unfollow</th>'
        '<th class="r" style="width:18%;">ติดตาม / หมายเหตุ</th>'
        f'</tr></thead><tbody>{"".join(channel_rows)}'
        f'<tr class="net-total"><td>รวมทุกช่องทางที่มีข้อมูลครบ</td><td class="r">{layout.esc(_fmt_int(d["total_in"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(d["total_out"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(lo["total_follows"]))}</td>'
        f'<td class="r deduct">{layout.esc(_fmt_int(lo["total_unfollows"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(d["active_channels"]))} ช่องทาง</td></tr>'
        '</tbody></table>'
        '<table class="acct"><thead><tr>'
        '<th style="width:46%;">คุณภาพการดูแลลูกค้า &amp; สถานะปัญหา</th>'
        '<th class="r" style="width:18%;">แก้จบ / ปิดแล้ว</th>'
        '<th class="r" style="width:18%;">ค้างอยู่</th>'
        '<th class="r" style="width:18%;">คะแนน / SLA</th>'
        '</tr></thead><tbody>'
        f'<tr><td class="indent-1">รายการปัญหา (OPEN.md)</td><td class="r">{layout.esc(_fmt_int(ql["issues_done"]))}</td>'
        f'<td class="r">{layout.esc(_fmt_int(ql["issues_open"]))}</td>'
        f'<td class="r">{layout.esc(avg_stars_txt)}</td></tr>'
        f'<tr><td class="indent-1">Handoff LINE OA ที่รอคน</td><td class="c">—</td>'
        f'<td class="r">{layout.esc(_fmt_int(lo["open_handoffs"]))}</td>'
        f'<td class="r">SLA {layout.esc(_fmt_pct(ql["sla_pct"]))}</td></tr>'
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
        '<div class="note-item"><b>หมายเหตุ 1 — กฎข้อมูลจริง:</b> แหล่งข้อมูลที่ขาดหรือไม่สามารถอ่านได้แสดงเป็น '
        f'{layout.NO_DATA_LABEL} เสมอ ห้ามประมาณการเป็น 0</div>'
        '<div class="note-item"><b>หมายเหตุ 2 — กฎความเป็นส่วนตัว:</b> เอกสารนี้ไม่มีชื่อลูกค้า, Handle, เลขบัญชีเทรด, เบอร์โทร, อีเมล หรือข้อมูลส่วนบุคคลใดๆ</div>'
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
            f"ยอดสมัครรวม{span_word}: {_fmt_int(d['total_signups'])} พอร์ต (XM {_fmt_int(s['xm_new'])} | Exness {_fmt_int(s['exness_new'])})",
            f"แชทเข้า-ส่งออก{span_word}: ทักเข้า {_fmt_int(d['total_in'])} | ส่งออก {_fmt_int(d['total_out'])} ({_fmt_int(d['active_channels'])} ช่องทาง)",
        ],
        sections=[
            (
                f"ยอดสมัครและพอร์ต{span_word}",
                [
                    f"XM สมัครใหม่: {_fmt_int(s['xm_new'])}",
                    f"Exness สมัครใหม่: {_fmt_int(s['exness_new'])} (รอผูกกลุ่ม {_fmt_int(s['exness_pending_bind'])})",
                    f"เริ่มเทรดจริง{span_word}: {_fmt_int(s['active_traded'])}",
                ],
            ),
            (
                f"แชทและการติดตาม{span_word}",
                [
                    f"LINE OA: ทัก {_fmt_int(lo['total_in'])} | ส่ง {_fmt_int(lo['total_out'])} | บล็อก {_fmt_int(lo['total_unfollows'])}",
                    f"TikTok DM: ทัก {_fmt_int(dm['total_in'])} | ส่ง {_fmt_int(dm['total_out'])}",
                    f"TikTok Comments / OpenChat: ส่ง {_fmt_int(cm['total_sent'])} / โพสต์ {_fmt_int(oc['posts_sent'])}",
                    f"ติดตามรวม LINE OA: {_fmt_int(lo['total_followups'])}",
                ],
            ),
            (
                f"สถานะปัญหาและคุณภาพ{span_word}",
                [
                    f"แก้จบ/ปิดแล้ว: {_fmt_int(ql['issues_done'])}",
                    f"ค้างอยู่: {_fmt_int(ql['issues_open'])}",
                    f"SLA 24/7: {_fmt_pct(ql['sla_pct'])} | LuNar Audit: {star_txt}",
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
