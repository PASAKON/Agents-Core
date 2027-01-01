"""Read-only monthly XM and Exness partner revenue pipe: tools/broker_revenue.py --month YYYY-MM.

Runs on Contabo (where tools/home_lock.py holds the fcntl-backed Browser Home lock) and
reaches winbox's Chrome CDP port over an SSH port-forward tunnel, matching
tools/relay_keepalive.py.

Output is JSON only:
  {
    "xm": {
      "gross_commission_usd": ...,
      "rebate_paid_usd": ...,
      "net_after_rebate_usd": ...,
      "data_as_of": ...,
      "period_from": ...,
      "period_to": ...
    },
    "exness": { ... }
  }

Guardrails:
- Takes the Browser Home lock (home:<host>:<port>) on Contabo before touching the browser and releases it on exit.
- Sets the requested --month period picker on the page, reads the period back, and returns null with 'period_mismatch'
  (or 'period_not_found') unless the displayed period matches --month exactly.
- GET-only navigation to an explicit allowlist of report routes; payout, rebate-edit, and settings routes are refused.
- Never prints or logs client names, account numbers, raw URLs, or page text.
- Missing numbers are always null with a fixed reason code, never 0.
- A sign-in page exits 3 printing only 'login_needed'.
- Net is computed as gross - rebate and compared against the page's net when shown.
"""
from __future__ import annotations

import argparse
import calendar
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import urllib.error
from urllib.parse import urlencode, urlsplit
import urllib.request
try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

import yaml

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "broker-revenue.yaml"
EXIT_OK = 0
EXIT_ARGS = 2
EXIT_LOGIN = 3

MONTH_RE = re.compile(r"^(?P<year>\d{4})-(?P<month>\d{2})$")
ISO_DATE_STRICT_RE = re.compile(r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})$")
MAX_RANGE_DAYS = 366
_TH_MONTHS = ("ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.")
_TH_MONTH_MAP = {m: i + 1 for i, m in enumerate(_TH_MONTHS)}
_EN_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
# The portal follows the account's language, which can change after a new login (Thai -> English, 2027-01-01).
_XM_RUN_REPORT_SEL = 'button:has-text("สร้างรายงาน"), button:has-text("Run report")'
_DMY_MON_RE = re.compile(r"\b(\d{1,2})\s+([^\s\d]+)\s+(\d{4})\b")
_TOTAL_LABELS = ("total", "summary", "รวม", "ยอดรวม", "ทั้งหมด", "totals")
_XM_PAGER_RANGE_RE = re.compile(r"(\d+)\s*(?:[-–—]|to|ถึง)\s*(\d+)\s*(?:of|จาก|ของ|/)\s*(\d+)", re.IGNORECASE)
_EXNESS_DEFAULT_CONTAINER = "mooniex-claudeflow-claudeflow-webhook-1"
_EXNESS_API_MAX_ROWS = 100_000
_MONEY_TOL = 0.02
_LOGIN_ROUTE_RE = re.compile(r"(?:^|[#/])(?:login|signin|sign-in|auth)(?:$|[/?#])", re.IGNORECASE)
_PASSWORD_INPUT_RE = re.compile(r"<input\b[^>]*\btype\s*=\s*['\"]?password\b", re.IGNORECASE)
_TITLE_LOGIN_RE = re.compile(r"<title[^>]*>[^<]*(?:login|sign\s*in)[^<]*</title>", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY_DATE_RE = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
_RANGE_ISO_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:-|to|–|—)\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
_RANGE_DMY_RE = re.compile(r"(\d{2}/\d{2}/\d{4})\s*(?:-|to|–|—)\s*(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
_AMOUNT_RE = re.compile(
    r"^\(?-?\$?\s*(?:USD\s*)?-?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?$"
    r"|^\(?-?\$?\s*(?:USD\s*)?-?\d+(?:\.\d+)?\)?$",
    re.IGNORECASE,
)
_BIDI_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069\u200e\u200f]")

_METRIC_LABELS: dict[str, dict[str, tuple[str, ...]]] = {
    "xm": {
        "gross_commission_usd": (
            "gross commission",
            "affiliate commission",
            "total commission",
            "แอฟฟิลิเอตคอมฯ",
            "คอมมิชชั่นรวม",
            "ผลตอบแทนรวม",
        ),
        "rebate_paid_usd": (
            "rebate paid",
            "trader rebate commission",
            "trader rebate",
            "auto rebate",
            "auto-rebate",
            "ค่าคอมรีเบตสำหรับนักเทรด",
            "แคมเปญ รีเบต คอมมิชชั่น",
        ),
        "page_net_usd": (
            "net after rebate",
            "net commission",
            "net earnings",
            "คอมมิชชั่นสุทธิ",
            "สุทธิ",
        ),
        "data_as_of": (
            "data as of",
            "as of",
            "updated",
            "ข้อมูล ณ วันที่",
            "อัปเดตล่าสุด",
        ),
        "period": (
            "period",
            "date range",
            "กรอบระยะเวลา",
            "ช่วงเวลา",
        ),
    },
    "exness": {
        # Explicit full labels only (never bare "commission", "reward", "rebate", or "net").
        "gross_commission_usd": (
            "gross commission",
            "total commission",
            "partner reward",
            "total reward",
        ),
        "rebate_paid_usd": (
            "rebate paid",
            "rebates paid",
            "client rebate",
            "auto rebate",
            "auto-rebate",
        ),
        "page_net_usd": (
            "net after rebate",
            "net commission",
            "net reward",
        ),
        "data_as_of": (
            "data as of",
            "as of",
            "updated",
            "period end",
        ),
        "period": (
            "period",
            "date range",
            "report period",
        ),
    },
}


class LoginNeeded(Exception):
    """Raised when a broker session renders a sign-in page."""


class RouteRefused(ValueError):
    """Raised when a URL is forbidden or outside the read-only report allowlist."""


class PeriodNotApplied(Exception):
    """Raised when the report period picker could not be confirmed or generated."""


def parse_month(month: str) -> tuple[int, int]:
    """Validate YYYY-MM and return (year, month)."""
    m = MONTH_RE.fullmatch((month or "").strip())
    if not m:
        raise ValueError("invalid_month")
    year, mon = int(m.group("year")), int(m.group("month"))
    if not (2000 <= year <= 2100 and 1 <= mon <= 12):
        raise ValueError("invalid_month")
    return year, mon


def month_bounds(month: str) -> tuple[str, str]:
    """Return (YYYY-MM-01, YYYY-MM-DD) for the requested month."""
    year, mon = parse_month(month)
    last_day = calendar.monthrange(year, mon)[1]
    return f"{year:04d}-{mon:02d}-01", f"{year:04d}-{mon:02d}-{last_day:02d}"


def parse_iso_date(raw: str) -> str:
    """Validate strict YYYY-MM-DD date string and return normalized ISO date."""
    text = (raw or "").strip()
    m = ISO_DATE_STRICT_RE.fullmatch(text)
    if not m:
        raise ValueError("invalid_date_range")
    year, mon, day = int(m.group("year")), int(m.group("month")), int(m.group("day"))
    if not (2000 <= year <= 2100):
        raise ValueError("invalid_date_range")
    try:
        return date(year, mon, day).isoformat()
    except ValueError as exc:
        raise ValueError("invalid_date_range") from exc


def resolve_period(
    *,
    month: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[str, str]:
    """Resolve mutually exclusive --month or (--from, --to) into inclusive ISO bounds."""
    has_month = month is not None
    has_from = date_from is not None
    has_to = date_to is not None
    if has_month and (has_from or has_to):
        raise ValueError("invalid_date_range")
    if has_month:
        return month_bounds(month or "")
    if has_from != has_to:
        raise ValueError("invalid_date_range")
    if not has_from:
        raise ValueError("invalid_date_range")
    p_from = parse_iso_date(date_from or "")
    p_to = parse_iso_date(date_to or "")
    d_from = date.fromisoformat(p_from)
    d_to = date.fromisoformat(p_to)
    if d_from > d_to or (d_to - d_from).days + 1 > MAX_RANGE_DAYS:
        raise ValueError("invalid_date_range")
    return p_from, p_to


def _period_key(period_from: str, period_to: str) -> str:
    d_from = date.fromisoformat(period_from)
    d_to = date.fromisoformat(period_to)
    last_day = calendar.monthrange(d_from.year, d_from.month)[1]
    if d_from.day == 1 and d_to.year == d_from.year and d_to.month == d_from.month and d_to.day == last_day:
        return f"{d_from.year:04d}-{d_from.month:02d}"
    return f"{period_from}..{period_to}"


def _eet_today(now_utc: datetime | None = None) -> date:
    ts = datetime.now(timezone.utc) if now_utc is None else now_utc
    if ZoneInfo is not None:
        try:
            return ts.astimezone(ZoneInfo("Europe/Athens")).date()
        except Exception:  # noqa: BLE001
            pass
    return ts.astimezone(timezone(timedelta(hours=2))).date()


def _xm_period_option(
    period_from: str,
    period_to: str,
    *,
    custom_val: str,
    this_month_val: str = "1",
    last_month_val: str = "2",
    today_eet: date | None = None,
) -> tuple[str, str]:
    """Choose XM preset ('1' this month, '2' last month) when exact EET full month, else custom."""
    today = _eet_today() if today_eet is None else today_eet
    cur_key = f"{today.year:04d}-{today.month:02d}"
    prev_last = today.replace(day=1) - timedelta(days=1)
    prev_key = f"{prev_last.year:04d}-{prev_last.month:02d}"
    if (period_from, period_to) == month_bounds(cur_key):
        return "preset", this_month_val
    if (period_from, period_to) == month_bounds(prev_key):
        return "preset", last_month_val
    return "custom", custom_val


def _clock_and_basis(broker: str, *, gross_source: str | None = None, rebate_source: str | None = None) -> dict[str, Any]:
    if broker == "xm":
        return {
            "broker_clock": "EET",
            "bangkok_offset_note": "EET (UTC+2 winter, UTC+3 summer; Bangkok UTC+7 = EET+5h winter / EET+4h summer)",
            "gross_source": gross_source or "xm_partner_api (/api/trader-statistics/trades)",
            "gross_date_basis": "UTC per ClaudeFlow xmApi.js (verify against EET close time on live proof)",
            "rebate_source": rebate_source or "xm_portal (#/reports/lot-rebate-statistics)",
            "rebate_date_basis": "trade_close_date (EET; portal does not expose MyWallet credit timestamp)",
            "same_date_basis": "trade_close_date_with_possible_utc_vs_eet_clock_diff",
        }
    return {
        "broker_clock": "UTC",
        "bangkok_offset_note": "UTC+0 (Bangkok UTC+7 = UTC+7h; UTC day 00:00-23:59 = Bangkok 07:00-06:59+1d)",
        "gross_source": gross_source or "exness_api (/api/reports/rewards/)",
        "gross_date_basis": "reward_date (UTC)",
        "rebate_source": rebate_source or "exness_api (/api/v2/autorebates/clients/)",
        "rebate_date_basis": "date_from/date_to query window (verify against reward_date on live proof)",
        "same_date_basis": "unverified_until_live_reconciliation",
    }


def _parse_xm_date_cell(raw: str | None) -> str | None:
    text = _norm_text(raw or "")
    if not text:
        return None
    iso = parse_as_of_date(text)
    if iso is not None:
        return iso
    m = _DMY_MON_RE.search(text)
    if m:
        day_i = int(m.group(1))
        mon_tok = m.group(2).strip().rstrip(".,").lower()
        year_i = int(m.group(3))
        mon_i = _TH_MONTH_MAP.get(m.group(2).strip()) or _TH_MONTH_MAP.get(mon_tok + ".") or _EN_MONTH_MAP.get(mon_tok)
        if mon_i:
            try:
                return date(year_i, mon_i, day_i).isoformat()
            except ValueError:
                return None
    return None


def _parse_number_strict(raw: Any) -> float | None:
    """Parse USD or decimal string into an unrounded finite float (preserves up to 5+ decimals)."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(float(raw)) else None
    text = _norm_text(str(raw))
    if not text or text in ("-", "--", "N/A", "n/a"):
        return None
    if not _AMOUNT_RE.fullmatch(text):
        cleaned = text.replace(",", "")
        try:
            val = float(cleaned)
        except ValueError:
            return None
        return val if math.isfinite(val) else None
    negative = text.startswith("(") and text.endswith(")")
    cleaned = text.strip("()")
    cleaned = re.sub(r"(?i)usd", "", cleaned)
    cleaned = cleaned.replace("$", "").replace(",", "").replace(" ", "")
    if cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[1:]
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(val):
        return None
    return -val if negative else val


def _xm_rounding_tol(row_count: int) -> float:
    """XM rows carry up to 5 decimals while footers round to 2: allow 0.005 * rows + 0.005."""
    return round(0.005 * max(int(row_count), 0) + 0.005, 6)


def _find_col_index(headers: Sequence[str], aliases: Sequence[str]) -> int | None:
    norm_headers = [_norm_label(h) for h in headers]
    norm_aliases = [_norm_label(a) for a in aliases]
    for idx, h in enumerate(norm_headers):
        if h in norm_aliases:
            return idx
    for idx, h in enumerate(norm_headers):
        if any(a and a in h for a in norm_aliases):
            return idx
    return None


def _empty_portal_reason(reason: str, *, period_from: str, period_to: str, broker: str) -> dict[str, Any]:
    res = _empty_result(reason, period_from=period_from, period_to=period_to)
    res["clock_and_basis"] = _clock_and_basis(broker)
    return res


def parse_xm_lot_rebate_stats_table(
    headers: Sequence[str],
    body_rows: Sequence[Sequence[str]],
    footer_rows: Sequence[Sequence[str]] = (),
    *,
    period_from: str,
    period_to: str,
) -> dict[str, Any]:
    """Parse XM `#/reports/lot-rebate-statistics` daily rows + footer strictly (fail-closed)."""
    idx_date = _find_col_index(headers, ("ช่วงเวลา", "period", "date", "วันที่"))
    idx_lots = _find_col_index(headers, ("lots", "lot"))
    idx_rebate = _find_col_index(headers, ("ค่าคอมรีเบตสำหรับนักเทรด", "trader rebate commission", "trader rebate", "traders rebate comm."))
    idx_sub = _find_col_index(headers, ("คอมมิชชั่นซับแอฟฟิลิเอท", "sub-affiliate commission", "sub affiliate commission", "sub aff. comm."))
    idx_adj = _find_col_index(headers, ("การปรับค่า", "การปรับเปลี่ยน", "adjustments", "adjustment"))
    idx_total = _find_col_index(headers, ("คอมมิชชั่นรวม", "total commission", "total comm.", "รวมค่าคอมมิชชั่น"))

    if idx_date is None or idx_rebate is None or idx_total is None:
        return _empty_portal_reason("lot_stats_headers_missing", period_from=period_from, period_to=period_to, broker="xm")

    footer_candidates: list[list[str]] = [[_norm_text(c) for c in r] for r in footer_rows if any(_norm_text(c) for c in r)]
    daily_raw: list[list[str]] = []
    for row in body_rows:
        cells = [_norm_text(c) for c in row]
        if not any(cells):
            continue
        first_norm = _norm_label(cells[0])
        if first_norm in _TOTAL_LABELS or first_norm.startswith("รวม"):
            footer_candidates.append(cells)
        else:
            daily_raw.append(cells)

    if not daily_raw:
        return _empty_portal_reason("lot_stats_empty_table", period_from=period_from, period_to=period_to, broker="xm")
    if not footer_candidates:
        return _empty_portal_reason("lot_stats_footer_missing", period_from=period_from, period_to=period_to, broker="xm")

    daily_rows: list[dict[str, Any]] = []
    seen_dates: set[str] = set()
    sum_rebate_raw = 0.0
    sum_total_raw = 0.0
    sum_lots_raw = 0.0
    sum_sub_raw = 0.0
    sum_adj_raw = 0.0
    for row in daily_raw:
        if len(row) <= max(idx_date, idx_rebate, idx_total):
            return _empty_portal_reason("lot_stats_row_shape_error", period_from=period_from, period_to=period_to, broker="xm")
        iso_d = _parse_xm_date_cell(row[idx_date])
        if iso_d is None:
            return _empty_portal_reason("lot_stats_invalid_date", period_from=period_from, period_to=period_to, broker="xm")
        if not (period_from <= iso_d <= period_to):
            out = _empty_portal_reason("period_mismatch", period_from=iso_d, period_to=iso_d, broker="xm")
            out["expected_period_from"] = period_from
            out["expected_period_to"] = period_to
            return out
        if iso_d in seen_dates:
            return _empty_portal_reason("lot_stats_duplicate_date", period_from=period_from, period_to=period_to, broker="xm")
        seen_dates.add(iso_d)

        rebate_v = _parse_number_strict(row[idx_rebate])
        total_v = _parse_number_strict(row[idx_total])
        lots_v = _parse_number_strict(row[idx_lots]) if idx_lots is not None and idx_lots < len(row) else None
        sub_v = _parse_number_strict(row[idx_sub]) if idx_sub is not None and idx_sub < len(row) else None
        adj_v = _parse_number_strict(row[idx_adj]) if idx_adj is not None and idx_adj < len(row) else None
        if rebate_v is None or total_v is None:
            return _empty_portal_reason("lot_stats_missing_amount", period_from=period_from, period_to=period_to, broker="xm")
        if idx_lots is not None and lots_v is None:
            return _empty_portal_reason("lot_stats_missing_amount", period_from=period_from, period_to=period_to, broker="xm")
        if idx_sub is not None and sub_v is None:
            return _empty_portal_reason("lot_stats_missing_amount", period_from=period_from, period_to=period_to, broker="xm")
        if idx_adj is not None and adj_v is None:
            return _empty_portal_reason("lot_stats_missing_amount", period_from=period_from, period_to=period_to, broker="xm")

        sum_rebate_raw += rebate_v
        sum_total_raw += total_v
        if lots_v is not None:
            sum_lots_raw += lots_v
        if sub_v is not None:
            sum_sub_raw += sub_v
        if adj_v is not None:
            sum_adj_raw += adj_v

        daily_rows.append({
            "date": iso_d,
            "lots": round(lots_v, 5) if lots_v is not None else None,
            "rebate_paid_usd": round(rebate_v, 5),
            "sub_affiliate_commission_usd": round(sub_v, 5) if sub_v is not None else None,
            "adjustments_usd": round(adj_v, 5) if adj_v is not None else None,
            "total_commission_usd": round(total_v, 5),
        })

    daily_rows.sort(key=lambda r: r["date"])
    footer = footer_candidates[-1]
    if len(footer) <= max(idx_rebate, idx_total):
        return _empty_portal_reason("lot_stats_footer_shape_error", period_from=period_from, period_to=period_to, broker="xm")
    f_rebate = _parse_number_strict(footer[idx_rebate])
    f_total = _parse_number_strict(footer[idx_total])
    f_lots = _parse_number_strict(footer[idx_lots]) if idx_lots is not None and idx_lots < len(footer) else None
    f_sub = _parse_number_strict(footer[idx_sub]) if idx_sub is not None and idx_sub < len(footer) else None
    f_adj = _parse_number_strict(footer[idx_adj]) if idx_adj is not None and idx_adj < len(footer) else None
    if f_rebate is None or f_total is None:
        return _empty_portal_reason("lot_stats_footer_missing_amount", period_from=period_from, period_to=period_to, broker="xm")

    tol = _xm_rounding_tol(len(daily_rows))
    footer_rebate = round(f_rebate, 2)
    footer_total = round(f_total, 2)
    footer_lots = round(f_lots, 4) if f_lots is not None else None
    footer_sub = round(f_sub, 2) if f_sub is not None else None
    footer_adj = round(f_adj, 2) if f_adj is not None else None

    checks: dict[str, Any] = {
        "daily_rows_count": len(daily_rows),
        "tolerance_usd": tol,
        "rebate_daily_sum_usd": round(sum_rebate_raw, 5),
        "rebate_footer_usd": footer_rebate,
        "rebate_diff_usd": round(sum_rebate_raw - f_rebate, 5),
        "rebate_daily_matches_footer": abs(sum_rebate_raw - f_rebate) <= tol,
        "total_daily_sum_usd": round(sum_total_raw, 5),
        "total_footer_usd": footer_total,
        "total_diff_usd": round(sum_total_raw - f_total, 5),
        "total_daily_matches_footer": abs(sum_total_raw - f_total) <= tol,
    }
    if idx_lots is not None and f_lots is not None:
        checks["lots_daily_sum"] = round(sum_lots_raw, 5)
        checks["lots_footer"] = footer_lots
        checks["lots_diff"] = round(sum_lots_raw - f_lots, 5)
        checks["lots_daily_matches_footer"] = abs(sum_lots_raw - f_lots) <= tol
    if idx_sub is not None and f_sub is not None:
        checks["sub_affiliate_daily_matches_footer"] = abs(sum_sub_raw - f_sub) <= tol
    if idx_adj is not None and f_adj is not None:
        checks["adjustments_daily_matches_footer"] = abs(sum_adj_raw - f_adj) <= tol

    all_match = (
        checks["rebate_daily_matches_footer"]
        and checks["total_daily_matches_footer"]
        and checks.get("lots_daily_matches_footer", True)
        and checks.get("sub_affiliate_daily_matches_footer", True)
        and checks.get("adjustments_daily_matches_footer", True)
    )
    if not all_match:
        out = _empty_portal_reason("daily_sum_mismatch_footer", period_from=period_from, period_to=period_to, broker="xm")
        out["checks"] = checks
        return out

    # Basis proven live: คอมมิชชั่นรวม IS gross commission (ratio to API gross = 1.0000).
    # Take month figures from the broker's footer.
    portal_lot_stats = {
        "source_route": "#/reports/lot-rebate-statistics",
        "lots": footer_lots if footer_lots is not None else (round(sum_lots_raw, 4) if idx_lots is not None else None),
        "rebate_paid_usd": footer_rebate,
        "sub_affiliate_commission_usd": footer_sub if footer_sub is not None else (round(sum_sub_raw, 2) if idx_sub is not None else None),
        "adjustments_usd": footer_adj if footer_adj is not None else (round(sum_adj_raw, 2) if idx_adj is not None else None),
        "total_commission_usd": footer_total,
        "daily_rows": daily_rows,
        "daily_count": len(daily_rows),
        "footer_match": True,
        "tolerance_usd": tol,
    }
    return {
        "gross_commission_usd": footer_total,
        "rebate_paid_usd": footer_rebate,
        "net_after_rebate_usd": round(footer_total - footer_rebate, 2),
        "data_as_of": daily_rows[-1]["date"],
        "period_from": period_from,
        "period_to": period_to,
        "source": "xm_portal_lot_rebate_statistics",
        "gross_source": "xm_portal_lot_rebate_statistics",
        "portal_lot_stats": portal_lot_stats,
        "checks": checks,
        "clock_and_basis": _clock_and_basis(
            "xm",
            gross_source="xm_portal_lot_rebate_statistics (คอมมิชชั่นรวม footer)",
        ),
    }


def parse_xm_traders_trades_rows(
    headers: Sequence[str],
    body_rows: Sequence[Sequence[str]],
    footer_rows: Sequence[Sequence[str]] = (),
    *,
    period_from: str,
    period_to: str,
    complete: bool = True,
    reported_total_rows: int | None = None,
) -> dict[str, Any]:
    """Aggregate XM `#/reports/traders-trades` rows by campaign and EET close date (fail-closed).

    Live-verified column semantics:
      - คอมมิชชั่นรวม = GROSS commission
      - ค่าคอมรีเบตสำหรับนักเทรด = rebate paid to traders
      - แอฟฟิลิเอตคอมฯ = GROSS minus rebate (already NET)
    """
    if not complete:
        return {"ok": False, "reason": "traders_trades_truncated", "by_campaign": None, "by_date": None}
    idx_camp = _find_col_index(headers, ("แคมเปญ", "campaign"))
    idx_close = _find_col_index(headers, ("เวลาปิด", "close time"))
    idx_lots = _find_col_index(headers, ("lots", "lot"))
    idx_aff = _find_col_index(headers, ("แอฟฟิลิเอตคอมฯ", "affiliate commission", "affiliate comm."))
    idx_rebate = _find_col_index(headers, ("ค่าคอมรีเบตสำหรับนักเทรด", "trader rebate commission", "trader rebate", "traders rebate comm."))
    idx_total = _find_col_index(headers, ("คอมมิชชั่นรวม", "total commission", "total comm."))
    if idx_camp is None or idx_close is None or idx_aff is None or idx_rebate is None or idx_total is None:
        return {"ok": False, "reason": "traders_trades_headers_missing", "by_campaign": None, "by_date": None}

    footer_candidates: list[list[str]] = [[_norm_text(c) for c in r] for r in footer_rows if any(_norm_text(c) for c in r)]
    trade_rows: list[list[str]] = []
    for row in body_rows:
        cells = [_norm_text(c) for c in row]
        if not any(cells):
            continue
        first_norm = _norm_label(cells[0])
        if first_norm in _TOTAL_LABELS or first_norm.startswith("รวม"):
            footer_candidates.append(cells)
        else:
            trade_rows.append(cells)

    if reported_total_rows is not None and len(trade_rows) != reported_total_rows:
        return {
            "ok": False,
            "reason": "traders_trades_count_mismatch",
            "rows_read": len(trade_rows),
            "reported_count": reported_total_rows,
            "by_campaign": None,
            "by_date": None,
        }

    by_campaign: dict[str, dict[str, Any]] = {}
    by_date: dict[str, dict[str, Any]] = {}
    sum_aff = 0.0
    sum_rebate = 0.0
    sum_total = 0.0
    for row in trade_rows:
        if len(row) <= max(idx_camp, idx_close, idx_aff, idx_rebate, idx_total):
            return {"ok": False, "reason": "traders_trades_row_shape_error", "by_campaign": None, "by_date": None}
        close_d = _parse_xm_date_cell(row[idx_close])
        if close_d is None:
            return {"ok": False, "reason": "traders_trades_invalid_date", "by_campaign": None, "by_date": None}
        if not (period_from <= close_d <= period_to):
            return {"ok": False, "reason": "period_mismatch", "by_campaign": None, "by_date": None}
        aff_v = _parse_number_strict(row[idx_aff])
        reb_v = _parse_number_strict(row[idx_rebate])
        tot_v = _parse_number_strict(row[idx_total])
        lots_v = _parse_number_strict(row[idx_lots]) if idx_lots is not None and idx_lots < len(row) else None
        if aff_v is None or reb_v is None or tot_v is None:
            return {"ok": False, "reason": "traders_trades_missing_amount", "by_campaign": None, "by_date": None}
        camp = row[idx_camp] or "unknown"
        sum_aff += aff_v
        sum_rebate += reb_v
        sum_total += tot_v

        cb = by_campaign.setdefault(
            camp,
            {"trades": 0, "lots": 0.0, "gross_commission_usd": 0.0, "rebate_paid_usd": 0.0, "net_after_rebate_usd": 0.0},
        )
        cb["trades"] += 1
        cb["lots"] += lots_v or 0.0
        cb["gross_commission_usd"] += tot_v
        cb["rebate_paid_usd"] += reb_v
        cb["net_after_rebate_usd"] += aff_v

        db = by_date.setdefault(
            close_d,
            {"trades": 0, "lots": 0.0, "gross_commission_usd": 0.0, "rebate_paid_usd": 0.0, "net_after_rebate_usd": 0.0},
        )
        db["trades"] += 1
        db["lots"] += lots_v or 0.0
        db["gross_commission_usd"] += tot_v
        db["rebate_paid_usd"] += reb_v
        db["net_after_rebate_usd"] += aff_v

    tol = _xm_rounding_tol(len(trade_rows))
    if abs((sum_total - sum_rebate) - sum_aff) > tol:
        return {"ok": False, "reason": "traders_trades_identity_mismatch", "by_campaign": None, "by_date": None}

    for bucket in list(by_campaign.values()) + list(by_date.values()):
        bucket["lots"] = round(bucket["lots"], 4)
        bucket["gross_commission_usd"] = round(bucket["gross_commission_usd"], 2)
        bucket["rebate_paid_usd"] = round(bucket["rebate_paid_usd"], 2)
        bucket["net_after_rebate_usd"] = round(bucket["net_after_rebate_usd"], 2)

    sum_aff_r = round(sum_aff, 2)
    sum_reb_r = round(sum_rebate, 2)
    sum_tot_r = round(sum_total, 2)
    footer_match: bool | None = None
    if footer_candidates:
        f = footer_candidates[-1]
        f_aff = _parse_number_strict(f[idx_aff]) if idx_aff < len(f) else None
        f_reb = _parse_number_strict(f[idx_rebate]) if idx_rebate < len(f) else None
        f_tot = _parse_number_strict(f[idx_total]) if idx_total < len(f) else None
        if f_aff is not None and f_reb is not None and f_tot is not None:
            footer_match = (
                abs(sum_aff - f_aff) <= tol
                and abs(sum_rebate - f_reb) <= tol
                and abs(sum_total - f_tot) <= tol
            )
            if not footer_match:
                return {"ok": False, "reason": "traders_trades_footer_mismatch", "by_campaign": None, "by_date": None}

    return {
        "ok": True,
        "rows_read": len(trade_rows),
        "reported_count": reported_total_rows,
        "gross_commission_usd": sum_tot_r,
        "rebate_paid_usd": sum_reb_r,
        "net_after_rebate_usd": sum_aff_r,
        "affiliate_commission_usd": sum_aff_r,
        "total_commission_usd": sum_tot_r,
        "footer_match": footer_match,
        "identity_check_ok": True,
        "by_campaign": dict(sorted(by_campaign.items())),
        "by_date": dict(sorted(by_date.items())),
        "tiers_match_total": abs(sum(v["rebate_paid_usd"] for v in by_campaign.values()) - sum_reb_r) <= tol,
    }


def _iso_to_dmy(iso_date: str) -> str:
    y, m, d = iso_date.split("-")
    return f"{d}/{m}/{y}"


def load_config(path: Path | None = None) -> dict[str, Any]:
    target = DEFAULT_CONFIG if path is None else Path(path)
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("brokers"), dict):
        raise ValueError("invalid_config")
    return data


def _norm_text(raw: str) -> str:
    cleaned = _BIDI_RE.sub("", raw or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def _norm_label(raw: str) -> str:
    return _norm_text(raw).lower().rstrip(":").strip()


def _norm_route(path: str, fragment: str) -> str:
    if fragment:
        frag_path = fragment.split("?", 1)[0]
        frag = frag_path if frag_path.startswith("/") else "/" + frag_path
        return "#" + frag.rstrip("/") if frag != "/" else "#/"
    clean = (path or "/").rstrip("/")
    return clean if clean else "/"


def validate_route(broker: str, url: str, broker_cfg: dict[str, Any]) -> str:
    """Allow only HTTPS GET navigation to an explicit allowlist of report routes.

    Raises RouteRefused with a fixed code only (never echoes URL query or PII).
    """
    parts = urlsplit((url or "").strip())
    if parts.scheme.lower() != "https":
        raise RouteRefused("route_scheme_refused")
    allowed_host = str(broker_cfg.get("host") or "").strip().lower()
    if not allowed_host or (parts.hostname or "").lower() != allowed_host:
        raise RouteRefused("route_host_refused")

    combined = f"{parts.path}#{parts.fragment}".lower()
    for bad in broker_cfg.get("forbidden_substrings") or ():
        token = str(bad).strip().lower()
        if token and token in combined:
            raise RouteRefused("route_forbidden")

    normalized = _norm_route(parts.path, parts.fragment)
    allowed = {
        (str(r).rstrip("/") if str(r) not in ("/", "#/") else str(r))
        for r in (broker_cfg.get("allowed_routes") or ())
    }
    if normalized not in allowed:
        raise RouteRefused("route_not_allowlisted")
    return normalized


def is_login_page(url: str, html: str) -> bool:
    """Detect whether the current URL or HTML is a sign-in page."""
    parts = urlsplit(url or "")
    route = f"{parts.path}#{parts.fragment}"
    if _LOGIN_ROUTE_RE.search(route):
        return True
    body = html or ""
    if _PASSWORD_INPUT_RE.search(body):
        return True
    if _TITLE_LOGIN_RE.search(body):
        return True
    low = _norm_text(body).lower()
    if "หมายเลขพันธมิตร" in low and "รหัสผ่าน" in low:
        return True
    if "sign in to your account" in low:
        return True
    return False


def parse_usd_amount(raw: str | None) -> float | None:
    """Parse a USD amount string into a rounded float; return None when missing/invalid."""
    text = _norm_text(raw or "")
    if not text or text in ("-", "--", "N/A", "n/a"):
        return None
    if not _AMOUNT_RE.fullmatch(text):
        return None
    negative = text.startswith("(") and text.endswith(")")
    cleaned = text.strip("()")
    cleaned = re.sub(r"(?i)usd", "", cleaned)
    cleaned = cleaned.replace("$", "").replace(",", "").replace(" ", "")
    if cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[1:]
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(val):
        return None
    return round(-val if negative else val, 2)


def parse_as_of_date(raw: str | None) -> str | None:
    """Extract a YYYY-MM-DD date string; return None when missing/invalid."""
    text = _norm_text(raw or "")
    if not text:
        return None
    m = _ISO_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return None
    m2 = _DMY_DATE_RE.search(text)
    if m2:
        d, mo, y = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return None
    return None


def parse_period_range(raw: str | None) -> tuple[str | None, str | None]:
    """Extract (period_from, period_to) as ISO YYYY-MM-DD dates from a range string."""
    text = _norm_text(raw or "")
    if not text:
        return None, None
    m_iso = _RANGE_ISO_RE.search(text)
    if m_iso:
        return parse_as_of_date(m_iso.group(1)), parse_as_of_date(m_iso.group(2))
    m_dmy = _RANGE_DMY_RE.search(text)
    if m_dmy:
        return parse_as_of_date(m_dmy.group(1)), parse_as_of_date(m_dmy.group(2))
    return None, None


class _ReportHTMLParser(HTMLParser):
    """Stdlib HTML extractor capturing data-metric attributes, input values, table rows, dt/dd, and label/value pairs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.metrics: dict[str, str] = {}
        self.pairs: list[tuple[str, str]] = []
        self.row_dates: list[str] = []
        self._in_ignored = 0
        self._cur_metric: str | None = None
        self._metric_buf: list[str] = []

        self._in_row = False
        self._cur_row: list[str] = []
        self._in_cell = False
        self._cell_buf: list[str] = []
        self._header_rows: list[list[str]] = []
        self._body_rows: list[list[str]] = []
        self._row_is_header = False

        self._in_dt = False
        self._in_dd = False
        self._last_dt: str | None = None
        self._dl_buf: list[str] = []

        self._last_label: str | None = None
        self._in_span_like = False
        self._span_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("script", "style", "noscript"):
            self._in_ignored += 1
            return
        if self._in_ignored:
            return

        metric_name = attr_map.get("data-metric") or attr_map.get("data-field")
        if metric_name:
            self._cur_metric = metric_name.strip().lower()
            self._metric_buf = []

        if t == "tr":
            self._in_row = True
            self._cur_row = []
            self._row_is_header = False
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cell_buf = []
            if t == "th":
                self._row_is_header = True
        elif t == "dt":
            self._in_dt = True
            self._dl_buf = []
        elif t == "dd":
            self._in_dd = True
            self._dl_buf = []
        elif t in ("span", "div", "p", "strong", "b"):
            self._in_span_like = True
            self._span_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            if self._in_ignored:
                self._in_ignored -= 1
            return
        if self._in_ignored:
            return

        if self._cur_metric is not None and t in ("span", "div", "td", "th", "dd", "p", "strong", "b", "time"):
            val = _norm_text("".join(self._metric_buf))
            if val and self._cur_metric not in self.metrics:
                self.metrics[self._cur_metric] = val
            self._cur_metric = None
            self._metric_buf = []

        if t in ("td", "th") and self._in_cell:
            self._cur_row.append(_norm_text("".join(self._cell_buf)))
            self._in_cell = False
            self._cell_buf = []
        elif t == "tr" and self._in_row:
            if self._cur_row:
                if self._row_is_header:
                    self._header_rows.append(self._cur_row)
                else:
                    self._body_rows.append(self._cur_row)
                    if len(self._cur_row) == 2:
                        self.pairs.append((self._cur_row[0], self._cur_row[1]))
                    first = _norm_label(self._cur_row[0]) if self._cur_row else ""
                    if first not in ("total", "summary", "รวม", "ยอดรวม", "data as of", "as of", "updated", "ข้อมูล ณ วันที่", "อัปเดตล่าสุด"):
                        for cell in self._cur_row:
                            if parse_period_range(cell) != (None, None):
                                continue
                            iso_d = parse_as_of_date(cell)
                            if iso_d is not None:
                                self.row_dates.append(iso_d)
            self._in_row = False
            self._cur_row = []
        elif t == "dt" and self._in_dt:
            self._last_dt = _norm_text("".join(self._dl_buf))
            self._in_dt = False
            self._dl_buf = []
        elif t == "dd" and self._in_dd:
            val = _norm_text("".join(self._dl_buf))
            if self._last_dt and val:
                self.pairs.append((self._last_dt, val))
            self._last_dt = None
            self._in_dd = False
            self._dl_buf = []
        elif t in ("span", "div", "p", "strong", "b") and self._in_span_like:
            txt = _norm_text("".join(self._span_buf))
            self._in_span_like = False
            self._span_buf = []
            if txt:
                if ":" in txt and len(txt.split(":", 1)) == 2:
                    left, right = txt.split(":", 1)
                    if left.strip() and right.strip():
                        self.pairs.append((left.strip(), right.strip()))
                if self._last_label and (
                    parse_usd_amount(txt) is not None
                    or parse_as_of_date(txt) is not None
                    or parse_period_range(txt) != (None, None)
                ):
                    self.pairs.append((self._last_label, txt))
                    self._last_label = None
                else:
                    self._last_label = txt

    def handle_data(self, data: str) -> None:
        if self._in_ignored:
            return
        if self._cur_metric is not None:
            self._metric_buf.append(data)
        if self._in_cell:
            self._cell_buf.append(data)
        if self._in_dt or self._in_dd:
            self._dl_buf.append(data)
        if self._in_span_like:
            self._span_buf.append(data)

    def column_totals(self) -> list[tuple[str, str]]:
        """Pair header labels with an explicit total/summary row (or single body row)."""
        if not self._header_rows or not self._body_rows:
            return []
        headers = self._header_rows[-1]
        total_row = None
        for row in reversed(self._body_rows):
            first = _norm_label(row[0]) if row else ""
            if first in ("total", "summary", "รวม", "ยอดรวม"):
                total_row = row
                break
        if total_row is None and len(self._body_rows) == 1:
            total_row = self._body_rows[0]
        if total_row is None or len(total_row) != len(headers):
            return []
        return list(zip(headers, total_row))


def _match_field(broker: str, label: str) -> str | None:
    norm = _norm_label(label)
    if not norm:
        return None
    table = _METRIC_LABELS.get(broker, {})
    for field, aliases in table.items():
        if norm in aliases:
            return field
    return None


def _empty_result(reason: str, *, period_from: str | None = None, period_to: str | None = None) -> dict[str, Any]:
    return {
        "gross_commission_usd": None,
        "rebate_paid_usd": None,
        "net_after_rebate_usd": None,
        "data_as_of": None,
        "period_from": period_from,
        "period_to": period_to,
        "reasons": {
            "gross_commission_usd": reason,
            "rebate_paid_usd": reason,
            "net_after_rebate_usd": reason,
            "data_as_of": reason,
        },
    }


def _extract_period(
    parser: _ReportHTMLParser,
    raw: dict[str, str],
    *,
    month: str | None = None,
) -> tuple[str | None, str | None, bool]:
    """Read period from rendered report metadata/labels (never filled <input> boxes).

    Returns (period_from, period_to, from_rows). When no explicit period banner is
    present and row dates exist, returns (min_row_date, max_row_date, True).
    """
    p_from = parse_as_of_date(parser.metrics.get("period_from"))
    p_to = parse_as_of_date(parser.metrics.get("period_to"))
    if p_from and p_to:
        return p_from, p_to, False
    for cand in (parser.metrics.get("period"), raw.get("period")):
        f_iso, t_iso = parse_period_range(cand)
        if f_iso and t_iso:
            return f_iso, t_iso, False
    if parser.row_dates:
        ordered = sorted(parser.row_dates)
        return ordered[0], ordered[-1], True
    return p_from, p_to, False


def parse_broker_html(
    broker: str,
    html: str,
    *,
    url: str = "",
    month: str | None = None,
    observed_period: tuple[str | None, str | None] | None = None,
) -> dict[str, Any]:
    """Parse saved partner-report HTML into sanitized monthly totals.

    When `month` is supplied, verifies that the displayed report period matches
    `month_bounds(month)` exactly; otherwise returns null money fields with
    reason 'period_mismatch' (or 'period_not_found'). Raises LoginNeeded on
    sign-in pages. Never includes page text, names, or account numbers.
    """
    if is_login_page(url, html):
        raise LoginNeeded("login_needed")

    parser = _ReportHTMLParser()
    parser.feed(html or "")
    parser.close()

    raw: dict[str, str] = {}
    attr_aliases = {
        "gross_commission_usd": ("gross_commission_usd", "gross_commission", "gross"),
        "rebate_paid_usd": ("rebate_paid_usd", "rebate_paid", "rebate"),
        "page_net_usd": ("page_net_usd", "net_after_rebate_usd", "net_after_rebate", "net"),
        "data_as_of": ("data_as_of", "as_of", "updated_at"),
        "period": ("period", "date_range"),
    }
    for field, keys in attr_aliases.items():
        for k in keys:
            if k in parser.metrics:
                raw[field] = parser.metrics[k]
                break

    for label, value in list(parser.pairs) + parser.column_totals():
        field = _match_field(broker, label)
        if field and field not in raw:
            raw[field] = value

    if observed_period is not None:
        period_from, period_to = observed_period
        period_from_rows = False
    else:
        period_from, period_to, period_from_rows = _extract_period(parser, raw, month=month)
    as_of = parse_as_of_date(raw.get("data_as_of"))

    if month is not None:
        exp_from, exp_to = month_bounds(month)
        if period_from is None or period_to is None:
            return {
                "gross_commission_usd": None,
                "rebate_paid_usd": None,
                "net_after_rebate_usd": None,
                "data_as_of": as_of,
                "period_from": period_from,
                "period_to": period_to,
                "reasons": {
                    "gross_commission_usd": "period_not_found",
                    "rebate_paid_usd": "period_not_found",
                    "net_after_rebate_usd": "period_not_found",
                },
            }
        period_ok = (
            (exp_from <= period_from and period_to <= exp_to)
            if period_from_rows
            else ((period_from, period_to) == (exp_from, exp_to))
        )
        if not period_ok:
            return {
                "gross_commission_usd": None,
                "rebate_paid_usd": None,
                "net_after_rebate_usd": None,
                "data_as_of": as_of,
                "period_from": period_from,
                "period_to": period_to,
                "reasons": {
                    "gross_commission_usd": "period_mismatch",
                    "rebate_paid_usd": "period_mismatch",
                    "net_after_rebate_usd": "period_mismatch",
                },
            }

    gross = parse_usd_amount(raw.get("gross_commission_usd"))
    rebate = parse_usd_amount(raw.get("rebate_paid_usd"))
    page_net = parse_usd_amount(raw.get("page_net_usd"))

    reasons: dict[str, str] = {}
    if gross is None:
        reasons["gross_commission_usd"] = "gross_not_found"
    if rebate is None:
        reasons["rebate_paid_usd"] = "rebate_not_found"

    if gross is not None and rebate is not None:
        net = round(gross - rebate, 2)
    else:
        net = None
        reasons["net_after_rebate_usd"] = "missing_component"

    if as_of is None:
        reasons["data_as_of"] = "as_of_not_found"

    result: dict[str, Any] = {
        "gross_commission_usd": gross,
        "rebate_paid_usd": rebate,
        "net_after_rebate_usd": net,
        "data_as_of": as_of,
        "period_from": period_from,
        "period_to": period_to,
    }
    if page_net is not None:
        result["page_net_usd"] = page_net
        if net is not None:
            diff = round(net - page_net, 2)
            result["net_matches_page"] = abs(diff) <= 0.01
            if not result["net_matches_page"]:
                result["net_diff_usd"] = diff
        else:
            result["net_matches_page"] = None
    if reasons:
        result["reasons"] = reasons
    return result


@contextmanager
def _default_lock_ctx(lock_key: str, purpose: str) -> Iterator[None]:
    """Acquire and release the org Browser Home lock (tools/home_lock.py, Contabo/POSIX)."""
    from tools import home_lock  # lazy: uses fcntl on Contabo
    with home_lock.home_lock(lock_key, purpose=purpose, wait_s=0):
        yield


@contextmanager
def _ssh_tunnel(host_alias: str, local_port: int, remote_port: int) -> Iterator[int]:
    """Forward 127.0.0.1:<local_port> on Contabo to 127.0.0.1:<remote_port> on winbox."""
    cmd = [
        "ssh", "-N", "-S", "none",
        "-o", "ControlMaster=no",
        "-o", "ConnectTimeout=10",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=15",
        "-L", f"{local_port}:127.0.0.1:{remote_port}",
        host_alias,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if proc.poll() is not None:
                raise OSError("ssh_tunnel_failed")
            try:
                with socket.create_connection(("127.0.0.1", local_port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            raise OSError("ssh_tunnel_timeout")
        yield local_port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _report_snapshot(page: Any) -> str:
    """Read a lightweight snapshot of the rendered report table ONLY when it has a tbody row (never the <select> picker)."""
    try:
        return str(page.evaluate(
            "()=>{const t=document.querySelector('table');"
            "if(!t||t.querySelectorAll('tbody tr').length===0)return '';"
            "return t.innerText||'';}"
        ) or "")
    except Exception:  # noqa: BLE001
        return ""


def _wait_for_report_change(page: Any, before_sig: str, *, timeout_ms: int = 15000, poll_ms: int = 250) -> bool:
    """Wait until rendered report text changes after clicking generate (bounded poll)."""
    elapsed = 0
    while elapsed < timeout_ms:
        page.wait_for_timeout(poll_ms)
        elapsed += poll_ms
        if _report_snapshot(page) != before_sig:
            return True
    return False


def _wake_page(page: Any) -> None:
    """Wake a backgrounded/stalled Chrome tab via CDP before navigating."""
    cdp = None
    try:
        cdp = page.context.new_cdp_session(page)
    except Exception:  # noqa: BLE001
        return
    try:
        for method in ("Page.enable", "Runtime.runIfWaitingForDebugger", "Page.bringToFront"):
            try:
                cdp.send(method)
            except Exception:  # noqa: BLE001
                pass
    finally:
        try:
            cdp.detach()
        except Exception:  # noqa: BLE001
            pass


def _select_calendar_year(container: Any, target_year: int) -> None:
    """Best-effort select target year if the Aurelia date picker renders a year <select>."""
    selects = container.locator("select")
    count = selects.count()
    if count >= 2:
        year_sel = selects.nth(1)
        try:
            year_sel.select_option(label=str(target_year))
            return
        except Exception:  # noqa: BLE001
            try:
                year_sel.select_option(value=str(target_year))
                return
            except Exception:  # noqa: BLE001
                pass


def _month_number(label: str) -> int | None:
    """Month number of a Thai or English picker label ('ธ.ค. ', 'Dec', 'December')."""
    text = str(label or "").strip()
    return _TH_MONTH_MAP.get(text) or _EN_MONTH_MAP.get(text.rstrip(".").lower())


def _select_calendar_month(select: Any, month: int) -> None:
    """Select a month by the label the picker really shows, in either portal language."""
    try:
        labels = list(select.evaluate("e=>[...e.options].map(o=>o.text)") or [])
    except Exception:  # noqa: BLE001
        labels = []
    for text in labels:
        if _month_number(text) == month:
            select.select_option(label=text)
            return
    if labels:
        raise PeriodNotApplied("period_month_not_offered")
    select.select_option(label=_TH_MONTHS[month - 1])


def _pick_xm_custom_range(page: Any, custom_val: str, period_from: str, period_to: str) -> None:
    """Select custom date range on XM Aurelia picker by clicking calendar cells, btn-red, and confirm."""
    y1, m1, d1 = (int(x) for x in period_from.split("-"))
    y2, m2, d2 = (int(x) for x in period_to.split("-"))
    page.select_option("select.period-picker-filter__display", custom_val)
    page.wait_for_timeout(600)
    page.locator("ux-dialog input").first.click()
    page.wait_for_timeout(600)

    cont = page.locator(".date-picker__calendar-container")
    _select_calendar_year(cont.nth(0), y1)
    _select_calendar_month(cont.nth(0).locator("select").nth(0), m1)
    page.wait_for_timeout(200)

    def _day_cell(cal_idx: int, day_num: int) -> Any:
        return (
            cont.nth(cal_idx)
            .locator("td.date-picker__calendar-day-number:not(.date-picker__calendar-day-number--not-in-month)")
            .filter(has_text=re.compile(rf"^\s*{day_num}\s*$"))
            .first
        )

    _day_cell(0, d1).click(force=True)
    page.wait_for_timeout(300)
    if (m2, y2) == (m1, y1):
        _day_cell(0, d2).click(force=True)
    else:
        for _ in range(24):
            cur_mon = str(cont.nth(1).locator("select").nth(0).evaluate("e=>e.selectedOptions[0].text.trim()") or "")
            cur_year = ""
            if cont.nth(1).locator("select").count() >= 2:
                cur_year = str(cont.nth(1).locator("select").nth(1).evaluate("e=>e.selectedOptions[0].text.trim()") or "")
            if _month_number(cur_mon) == m2 and (not cur_year or cur_year == str(y2)):
                break
            cont.nth(1).locator("button.date-picker__arrow-button").last.click(force=True)
            page.wait_for_timeout(200)
        _day_cell(1, d2).click(force=True)
    page.wait_for_timeout(300)

    apply_btn = page.locator("button.date-picker__button.btn-red")
    if apply_btn.count() == 0:
        raise PeriodNotApplied("period_apply_button_missing")
    apply_btn.first.click(force=True)
    page.wait_for_timeout(500)

    confirm = page.locator("button.period-modal-decision-holder__button--confirm")
    if confirm.count() == 0:
        raise PeriodNotApplied("period_confirm_button_missing")
    confirm.first.click(force=True)
    page.wait_for_timeout(600)


def _apply_xm_period(
    page: Any,
    broker_cfg: dict[str, Any],
    period_from: str,
    period_to: str,
    *,
    custom_val: str | None = None,
    use_presets: bool = False,
) -> tuple[str | None, str | None] | None:
    """Set XM period picker (preset for current/prev EET month, or calendar clicks) and generate report."""
    eff_custom = str(custom_val or broker_cfg.get("custom_period_value") or "6")
    before_sig = _report_snapshot(page)

    mode, option_val = (
        _xm_period_option(period_from, period_to, custom_val=eff_custom)
        if use_presets
        else ("custom", eff_custom)
    )
    if mode == "preset":
        page.select_option("select.period-picker-filter__display", option_val)
        page.wait_for_timeout(400)
    else:
        _pick_xm_custom_range(page, option_val, period_from, period_to)

    gen = page.locator(_XM_RUN_REPORT_SEL)
    if gen.count() == 0:
        raise PeriodNotApplied("period_not_applied")
    gen.first.click()

    if not _wait_for_report_change(page, before_sig, timeout_ms=20000):
        raise PeriodNotApplied("period_not_applied")

    try:
        label_text = str(page.locator("[data-metric='period'], .period-picker-label, .report-period").first.inner_text() or "")
    except Exception:  # noqa: BLE001
        label_text = ""
    f_iso, t_iso = parse_period_range(label_text)
    if f_iso and t_iso:
        return f_iso, t_iso
    return None


_XM_DOM_TABLE_JS = r"""() => {
  const clean = s => String(s || '').replace(/[\u202a-\u202e\u2066-\u2069\u200e\u200f]/g, '').replace(/\s+/g, ' ').trim();
  const tbl = document.querySelector('table');
  if (!tbl) return { headers: [], body_rows: [], footer_rows: [], pager_text: '' };
  const headers = [...tbl.querySelectorAll('thead th')].map(c => clean(c.innerText));
  const body_rows = [...tbl.querySelectorAll('tbody tr')].map(r => [...r.querySelectorAll('td')].map(c => clean(c.innerText)));
  const footer_rows = [...tbl.querySelectorAll('tfoot tr')].map(r => [...r.querySelectorAll('td,th')].map(c => clean(c.innerText)));
  const pagerEl = document.querySelector('.pagination, .pager, .dataTables_info, [class*="pagination"], [class*="pager"]');
  return { headers, body_rows, footer_rows, pager_text: pagerEl ? clean(pagerEl.innerText) : '' };
}"""


def _extract_xm_traders_trades_dom(page: Any, *, max_pages: int = 60) -> tuple[list[str], list[list[str]], list[list[str]], bool, int | None]:
    """Read all pages of XM `#/reports/traders-trades` (50 rows/page); returns complete=False if truncated."""
    headers: list[str] = []
    all_rows: list[list[str]] = []
    footer_rows: list[list[str]] = []
    reported_total: int | None = None
    seen_page_sigs: set[str] = set()
    complete = True

    for page_idx in range(max_pages):
        snap = page.evaluate(_XM_DOM_TABLE_JS) or {}
        if not headers:
            headers = list(snap.get("headers") or [])
        body = list(snap.get("body_rows") or [])
        if snap.get("footer_rows"):
            footer_rows = list(snap.get("footer_rows") or [])
        pager_text = str(snap.get("pager_text") or "")
        m_pager = _XM_PAGER_RANGE_RE.search(pager_text)
        if m_pager and reported_total is None:
            reported_total = int(m_pager.group(3))
        sig = json.dumps(body, ensure_ascii=False)
        if page_idx > 0 and sig in seen_page_sigs:
            complete = False
            break
        seen_page_sigs.add(sig)
        all_rows.extend(body)

        if reported_total is not None and len(all_rows) >= reported_total:
            break
        next_btn = page.locator(
            'button:has-text("ถัดไป"):not([disabled]), a:has-text("ถัดไป"), '
            'button:text-is("Next"):not([disabled]), a:text-is("Next"), '
            '.pagination .next:not(.disabled) a, .pagination .next:not(.disabled) button, '
            'button[aria-label*="Next"]:not([disabled]), a[rel="next"]'
        )
        if next_btn.count() == 0:
            if reported_total is not None and len(all_rows) < reported_total:
                complete = False
            break
        if page_idx == max_pages - 1:
            complete = False
            break
        before_sig = sig
        next_btn.first.click()
        elapsed = 0
        while elapsed < 15000:
            page.wait_for_timeout(300)
            elapsed += 300
            new_snap = page.evaluate(_XM_DOM_TABLE_JS) or {}
            if json.dumps(list(new_snap.get("body_rows") or []), ensure_ascii=False) != before_sig:
                break
        else:
            complete = False
            break
    return headers, all_rows, footer_rows, complete, reported_total


def _default_browser_fetcher(
    broker: str,
    broker_cfg: dict[str, Any],
    month_or_from: str,
    *,
    period_to: str | None = None,
    host_name: str = "winbox",
) -> Any:
    """Fetch report data over Contabo->winbox SSH tunnel using GET-only navigation."""
    remote_port = int(broker_cfg["port"])
    local_port = int(broker_cfg.get("local_tunnel_port") or (remote_port + 20100))
    host = str(broker_cfg["host"])
    if period_to is None:
        period_from, eff_to = month_bounds(month_or_from)
    else:
        period_from, eff_to = month_or_from, period_to
    entry_route = str(broker_cfg.get("entry_route") or "/")
    lot_route = str(broker_cfg.get("lot_stats_route") or broker_cfg.get("report_route") or entry_route)
    trades_route = str(broker_cfg.get("traders_trades_route") or "#/reports/traders-trades")
    entry_url = f"https://{host}{entry_route}" if entry_route.startswith("/") else f"https://{host}/{entry_route}"
    lot_url = f"https://{host}{lot_route}" if lot_route.startswith("/") else f"https://{host}/{lot_route}"
    trades_url = f"https://{host}{trades_route}" if trades_route.startswith("/") else f"https://{host}/{trades_route}"
    if broker == "exness":
        sep = "&" if "?" in lot_url else "?"
        lot_url = f"{lot_url}{sep}from={period_from}&to={eff_to}"

    validate_route(broker, entry_url, broker_cfg)
    validate_route(broker, lot_url, broker_cfg)
    if broker == "xm":
        validate_route(broker, trades_url, broker_cfg)

    from playwright.sync_api import sync_playwright  # lazy: not required offline

    with _ssh_tunnel(host_name, local_port, remote_port) as cdp_port:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            page = browser.contexts[0].new_page()
            try:
                _wake_page(page)
                page.goto(entry_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(8000 if broker == "xm" else 3000)
                if is_login_page(page.url, page.content()):
                    raise LoginNeeded("login_needed")
                if broker != "xm":
                    page.goto(lot_url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(4000)
                    return page.url, page.content(), None

                # XM primary: #/reports/lot-rebate-statistics (1 table: daily rows + footer).
                page.goto(lot_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4000)
                if is_login_page(page.url, page.content()):
                    raise LoginNeeded("login_needed")
                lot_custom = str(broker_cfg.get("lot_stats_custom_period_value") or "6")
                _apply_xm_period(page, broker_cfg, period_from, eff_to, custom_val=lot_custom, use_presets=True)
                lot_dom = page.evaluate(_XM_DOM_TABLE_JS) or {}
                lot_res = parse_xm_lot_rebate_stats_table(
                    lot_dom.get("headers") or [],
                    lot_dom.get("body_rows") or [],
                    lot_dom.get("footer_rows") or [],
                    period_from=period_from,
                    period_to=eff_to,
                )

                # XM secondary (disabled by default: December has 226 pages of 50 rows).
                campaign_res: dict[str, Any]
                if broker_cfg.get("fetch_campaign_breakdown", False):
                    try:
                        page.goto(trades_url, wait_until="domcontentloaded", timeout=30000)
                        page.wait_for_timeout(4000)
                        trades_custom = str(broker_cfg.get("traders_trades_custom_period_value") or "3")
                        _apply_xm_period(page, broker_cfg, period_from, eff_to, custom_val=trades_custom, use_presets=True)
                        t_headers, t_rows, t_footer, t_complete, t_total = _extract_xm_traders_trades_dom(
                            page,
                            max_pages=int(broker_cfg.get("traders_trades_max_pages") or 60),
                        )
                        campaign_res = parse_xm_traders_trades_rows(
                            t_headers,
                            t_rows,
                            t_footer,
                            period_from=period_from,
                            period_to=eff_to,
                            complete=t_complete,
                            reported_total_rows=t_total,
                        )
                    except LoginNeeded:
                        campaign_res = {"ok": False, "reason": "login_needed", "by_campaign": None, "by_date": None}
                    except PeriodNotApplied as exc:
                        campaign_res = {"ok": False, "reason": str(exc) or "period_not_applied", "by_campaign": None, "by_date": None}
                    except Exception as exc:  # noqa: BLE001
                        campaign_res = {"ok": False, "reason": f"traders_trades_{type(exc).__name__.lower()}", "by_campaign": None, "by_date": None}
                else:
                    campaign_res = {"ok": False, "reason": "disabled_too_many_pages", "by_campaign": None, "by_date": None}

                return {
                    "kind": "xm_portal_v2",
                    "url": page.url,
                    "lot_stats": lot_res,
                    "traders_trades": campaign_res,
                }
            finally:
                page.close()


_PARTNER_ENV_KEYS = (
    "EXNESS_PARTNER_EMAIL",
    "EXNESS_PARTNER_PASSWORD",
    "XM_API_TOKEN",
    "SOMPONG_INTERNAL_KEY",
    "SOMPONG_INTERNAL_BEARER",
    "LUNAR_PARTNER_API_URL",
)
_DEFAULT_CLAUDEFLOW_ENV_FILES = (
    Path("/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow/.env"),
    Path("/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow/.env.local"),
)
_EXNESS_API_BASE = "https://my.exnessaffiliates.com"
_XM_API_BASE = "https://mypartners.xm.com/api"
_DEFAULT_PARTNER_API_URL = "http://127.0.0.1:3011"
_EXNESS_REBATE_KEYS = ("processed_rebate_usd", "rebate_usd", "client_rebate_usd")
_EXNESS_APPROVAL_DATE_KEYS = ("approved_at", "payment_date", "created_at", "date")
_EXNESS_APPROVAL_AMT_KEYS = ("processed_rebate_usd", "rebate_usd", "amount_usd")


def _parse_dotenv_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return values
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        if key not in _PARTNER_ENV_KEYS:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if val:
            values[key] = val
    return values


def _fetch_claudeflow_infisical_partner_keys() -> dict[str, str]:
    """Fetch missing partner API keys from MoonieX-ClaudeFlow/prod via infisical_setup.py.

    Never prints, logs, or writes any secret value. Parses only the last valid JSON line.
    """
    helper = ROOT / "tools" / "infisical_setup.py"
    if not helper.is_file():
        return {}
    cmd = [
        sys.executable,
        str(helper),
        "run",
        "MoonieX-ClaudeFlow",
        "prod",
        "--as",
        os.environ.get("ORG_HOST") or "contabo",
        "--",
        sys.executable,
        "-c",
        "import json,os; keys=('SOMPONG_INTERNAL_KEY','SOMPONG_INTERNAL_BEARER','LUNAR_PARTNER_API_URL','EXNESS_PARTNER_EMAIL','EXNESS_PARTNER_PASSWORD'); print(json.dumps({k:os.environ[k] for k in keys if os.environ.get(k)}))",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0 or not proc.stdout:
        return {}
    for line in reversed(proc.stdout.splitlines()):
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            data = json.loads(s)
        except ValueError:
            continue
        if isinstance(data, dict):
            return {
                k: str(v).strip()
                for k, v in data.items()
                if k in _PARTNER_ENV_KEYS and isinstance(v, str) and v.strip()
            }
    return {}


def _load_partner_env(
    env: Mapping[str, str] | None = None,
    env_files: Sequence[Path] | None = None,
) -> dict[str, str]:
    """Load partner API env keys from explicit `env` or `os.environ` + ClaudeFlow dotenv / Infisical fallback."""
    if env is not None:
        return {k: str(env[k]).strip() for k in _PARTNER_ENV_KEYS if env.get(k)}
    found = {k: str(os.environ[k]).strip() for k in _PARTNER_ENV_KEYS if os.environ.get(k)}
    candidates: list[Path] = []
    if env_files is not None:
        candidates.extend(Path(p) for p in env_files)
    else:
        override = (os.environ.get("MOONIEX_CLAUDEFLOW_ENV") or "").strip()
        if override:
            candidates.append(Path(override))
        candidates.extend(_DEFAULT_CLAUDEFLOW_ENV_FILES)
    for path in candidates:
        if all(found.get(k) for k in _PARTNER_ENV_KEYS):
            break
        try:
            exists = path.is_file()
        except OSError:
            continue
        if exists:
            for key, val in _parse_dotenv_file(path).items():
                if not found.get(key):
                    found[key] = val
    if (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and not (found.get("SOMPONG_INTERNAL_KEY") or found.get("SOMPONG_INTERNAL_BEARER"))
        and (ROOT / "tools" / "infisical_setup.py").is_file()
    ):
        for key, val in _fetch_claudeflow_infisical_partner_keys().items():
            if not found.get(key):
                found[key] = val
    return found


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _http_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout_s: float = 25.0,
) -> tuple[int, Any]:
    """JSON HTTP request without following redirects; never leaks raw response text or secrets."""
    body = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    req_headers = {"Accept": "application/json", **dict(headers or {})}
    if json_body is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method.upper())
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else None
        except Exception:  # noqa: BLE001
            parsed = None
        return int(exc.code), parsed
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise OSError("partner_http_error") from None


def _to_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _rows_from_api_payload(payload: Any) -> list[dict[str, Any]] | None:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("data", "results"):
            val = payload.get(key)
            if isinstance(val, list):
                return [r for r in val if isinstance(r, dict)]
    return None


def _first_numeric_field(row: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    for key in keys:
        val = _to_finite_float(row.get(key))
        if val is not None:
            return val
    return None


def _exness_approval_rebate(
    headers: dict[str, str],
    period_from: str,
    period_to: str,
    *,
    do_http: Callable[..., tuple[int, Any]],
    max_pages: int = 5,
) -> float | None:
    total = 0.0
    saw_valid_row = False
    offset = 0
    limit = 500
    for _ in range(max_pages):
        qs = urlencode({"limit": limit, "offset": offset})
        try:
            status, payload = do_http(
                "GET",
                f"{_EXNESS_API_BASE}/api/v2/autorebates/approvals/history/?{qs}",
                headers=headers,
                timeout_s=25.0,
            )
        except OSError:
            return None
        if status != 200:
            return None
        rows = _rows_from_api_payload(payload)
        if not rows:
            break
        page_dates: list[str] = []
        for row in rows:
            iso_d = None
            for dk in _EXNESS_APPROVAL_DATE_KEYS:
                raw_dk = str(row.get(dk) or "").strip()
                cand = parse_as_of_date(raw_dk[:10] if len(raw_dk) >= 10 else raw_dk)
                if cand:
                    iso_d = cand
                    break
            if iso_d:
                page_dates.append(iso_d)
            amt = _first_numeric_field(row, _EXNESS_APPROVAL_AMT_KEYS)
            if iso_d and period_from <= iso_d <= period_to and amt is not None:
                total += amt
                saw_valid_row = True
        if len(rows) < limit:
            break
        if page_dates and max(page_dates) < period_from:
            break
        offset += len(rows)
    return round(total, 2) if saw_valid_row else None


_EXNESS_DOCKER_NODE_SCRIPT = r"""
const BASE = "https://my.exnessaffiliates.com";
const PERIOD_FROM = process.env.EXNESS_PERIOD_FROM || "";
const PERIOD_TO = process.env.EXNESS_PERIOD_TO || "";
const MAX_ROWS = 100000;
const LIMIT = 500;
const out = (obj) => { process.stdout.write(JSON.stringify(obj)); };

function extractRows(payload) {
  if (Array.isArray(payload)) return { rows: payload, totals: {} };
  if (payload && typeof payload === "object") {
    const rows = Array.isArray(payload.data) ? payload.data
      : Array.isArray(payload.results) ? payload.results : null;
    if (rows) return { rows, totals: (payload.totals && typeof payload.totals === "object") ? payload.totals : {} };
  }
  return null;
}

async function fetchPaged(path, paramsObj, headers) {
  const all = [];
  let offset = 0;
  let totals = {};
  let complete = true;
  while (true) {
    const qs = new URLSearchParams({ ...paramsObj, limit: String(LIMIT), offset: String(offset) });
    const res = await fetch(`${BASE}${path}?${qs.toString()}`, {
      method: "GET",
      redirect: "error",
      headers,
      signal: AbortSignal.timeout(30000),
    });
    if (!res.ok) return { ok: false, status: res.status, rows: [], totals: {}, complete: false };
    const parsed = extractRows(await res.json());
    if (!parsed) return { ok: false, status: 502, rows: [], totals: {}, complete: false };
    if (offset === 0) totals = parsed.totals;
    all.push(...parsed.rows);
    offset += parsed.rows.length;
    const count = totals && Number.isInteger(totals.count) && totals.count >= 0 ? totals.count : null;
    if (count !== null) {
      if (offset >= count) break;
      if (parsed.rows.length === 0 || offset >= MAX_ROWS) { complete = false; break; }
    } else {
      if (parsed.rows.length < LIMIT) break;
      if (offset >= MAX_ROWS) { complete = false; break; }
    }
  }
  return { ok: true, status: 200, rows: all, totals, complete };
}

(async () => {
  const login = process.env.EXNESS_PARTNER_EMAIL || "";
  const password = process.env.EXNESS_PARTNER_PASSWORD || "";
  if (!login || !password) return out({ ok: false, error: "exness_api_credentials_missing" });

  const authRes = await fetch(`${BASE}/api/auth/`, {
    method: "POST",
    redirect: "error",
    headers: { "Content-Type": "application/json", "Accept": "application/json" },
    body: JSON.stringify({ login, password }),
    signal: AbortSignal.timeout(25000),
  });
  if (authRes.status === 401 || authRes.status === 403) return out({ ok: false, error: "login_needed", auth_status: authRes.status });
  if (!authRes.ok) return out({ ok: false, error: `exness_auth_http_${authRes.status}` });
  const authData = await authRes.json();
  const token = authData && typeof authData.token === "string" ? authData.token : "";
  if (!token) return out({ ok: false, error: "exness_auth_failed" });

  const headers = { Authorization: `JWT ${token}`, Accept: "application/json" };
  // Read-only GET allowlist only; NEVER call approvals/history (404) or any payments/retry route.
  const [rewards, groups, clients] = await Promise.all([
    fetchPaged("/api/reports/rewards/", { reward_date_from: PERIOD_FROM, reward_date_to: PERIOD_TO }, headers),
    fetchPaged("/api/v2/autorebates/groups/", {}, headers),
    fetchPaged("/api/v2/autorebates/clients/", { date_from: PERIOD_FROM, date_to: PERIOD_TO }, headers),
  ]);

  if (!rewards.ok) {
    if (rewards.status === 401 || rewards.status === 403) return out({ ok: false, error: "login_needed" });
    return out({ ok: false, error: `exness_rewards_http_${rewards.status}` });
  }
  if (!clients.ok) {
    if (clients.status === 401 || clients.status === 403) return out({ ok: false, error: "login_needed" });
    return out({ ok: false, error: `exness_clients_http_${clients.status}` });
  }

  // Strip 100% of client PII inside the container before emitting stdout.
  const rewardsOut = rewards.rows.map(r => ({
    reward_date: String(r.reward_date || r.reward_datetime || "").slice(0, 10),
    reward_usd: r.reward_usd !== undefined ? r.reward_usd : r.commission,
    volume_lots: r.volume_lots,
    client_account_type: r.client_account_type ?? null,
  }));
  const groupsOut = groups.ok ? groups.rows.map(g => ({
    group_id: g.group_id ?? g.id ?? null,
    group_title: g.group_title ?? g.title ?? g.name ?? null,
    group_type: g.group_type ?? null,
    rebate_period: g.rebate_period ?? null,
    rebate_percent: g.rebate_percent ?? null,
  })) : [];
  const clientsOut = clients.rows.map(c => ({
    group_id: c.group_id ?? null,
    group_title: c.group_title ?? null,
    rebate_percent: c.rebate_percent ?? null,
    rebate_size: (c.rebate_size && typeof c.rebate_size === "object")
      ? { min: c.rebate_size.min ?? null, max: c.rebate_size.max ?? null }
      : (c.rebate_size ?? null),
    client_account_type: c.client_account_type ?? null,
    reward_usd: c.reward_usd ?? null,
    processed_rebate_usd: c.processed_rebate_usd ?? null,
  }));

  return out({
    ok: true,
    rewards_rows: rewardsOut,
    rewards_totals: rewards.totals || {},
    rewards_complete: rewards.complete,
    groups_ok: groups.ok,
    groups_status: groups.status,
    groups_rows: groupsOut,
    clients_rows: clientsOut,
    clients_totals: clients.totals || {},
    clients_complete: clients.complete,
  });
})().catch(() => out({ ok: false, error: "exness_node_error" }));
"""


def _exness_docker_node_fetch(
    period_from: str,
    period_to: str,
    *,
    container: str = _EXNESS_DEFAULT_CONTAINER,
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    """Run read-only Exness API fetch via Node inside the ClaudeFlow webhook container (urllib gets 403)."""
    cmd = [
        "docker", "exec", "-i",
        "-e", f"EXNESS_PERIOD_FROM={period_from}",
        "-e", f"EXNESS_PERIOD_TO={period_to}",
        container,
        "node", "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=_EXNESS_DOCKER_NODE_SCRIPT,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (FileNotFoundError, OSError):
        return {"ok": False, "error": "exness_docker_unavailable"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "exness_docker_timeout"}
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return {"ok": False, "error": "exness_docker_exec_failed"}
    try:
        parsed = json.loads(proc.stdout.strip())
    except ValueError:
        return {"ok": False, "error": "exness_docker_bad_json"}
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "exness_docker_bad_json"}
    return parsed


def _fmt_pct(val: float) -> str:
    return f"{int(val)}%" if float(val).is_integer() else f"{val:g}%"


def _format_rebate_size(raw_size: Any) -> tuple[float | None, float | None, str]:
    if isinstance(raw_size, Mapping):
        lo = _to_finite_float(raw_size.get("min"))
        hi = _to_finite_float(raw_size.get("max"))
        if lo is not None and hi is not None:
            return lo, hi, (_fmt_pct(lo) if abs(lo - hi) <= 1e-9 else f"{_fmt_pct(lo)}-{_fmt_pct(hi)}")
        if lo is not None:
            return lo, None, f">={_fmt_pct(lo)}"
        if hi is not None:
            return None, hi, f"<={_fmt_pct(hi)}"
        return None, None, "unknown"
    num = _to_finite_float(raw_size)
    if num is not None:
        return num, num, _fmt_pct(num)
    return None, None, "unknown"


def _exness_aggregate_direct(
    period_from: str,
    period_to: str,
    rewards_rows: Sequence[Mapping[str, Any]],
    rewards_totals: Mapping[str, Any] | None,
    groups_rows: Sequence[Mapping[str, Any]],
    clients_rows: Sequence[Mapping[str, Any]],
    clients_totals: Mapping[str, Any] | None,
    *,
    rewards_complete: bool = True,
    clients_complete: bool = True,
    groups_ok: bool = True,
    groups_status: int | None = None,
) -> dict[str, Any]:
    """Reconcile Exness rewards + autorebates/clients + groups with strict no-partial-sum guarantees."""
    reasons: dict[str, str] = {}
    r_totals = dict(rewards_totals or {})
    c_totals = dict(clients_totals or {})
    r_reported = r_totals.get("count") if isinstance(r_totals.get("count"), int) else None
    c_reported = c_totals.get("count") if isinstance(c_totals.get("count"), int) else None
    r_count_match = (len(rewards_rows) == r_reported) if r_reported is not None else rewards_complete
    c_count_match = (len(clients_rows) == c_reported) if c_reported is not None else clients_complete

    # 1. Gross from /api/reports/rewards/ (UTC reward_date).
    in_period_rewards: list[Mapping[str, Any]] = []
    out_of_period_rewards = 0
    max_date: str | None = None
    missing_reward_amt = 0
    gross_raw = 0.0
    daily_gross: dict[str, float] = {}
    for row in rewards_rows:
        raw_d = str(row.get("reward_date") or row.get("reward_datetime") or "")[:10]
        iso_d = parse_as_of_date(raw_d) if raw_d else None
        if iso_d and not (period_from <= iso_d <= period_to):
            out_of_period_rewards += 1
            continue
        in_period_rewards.append(row)
        raw_val = row.get("reward_usd") if row.get("reward_usd") is not None else row.get("commission")
        num = _to_finite_float(raw_val)
        if num is None:
            missing_reward_amt += 1
        else:
            gross_raw += num
            if iso_d:
                daily_gross[iso_d] = daily_gross.get(iso_d, 0.0) + num
        if iso_d and (max_date is None or iso_d > max_date):
            max_date = iso_d

    gross_rows_sum = round(gross_raw, 2) if missing_reward_amt == 0 else None
    api_totals_reward = _to_finite_float(r_totals.get("reward_usd"))
    rewards_sum_match: bool | None = None
    if gross_rows_sum is not None and api_totals_reward is not None and out_of_period_rewards == 0:
        rewards_sum_match = abs(gross_rows_sum - api_totals_reward) <= _MONEY_TOL

    gross: float | None
    if not rewards_complete or not r_count_match:
        gross = None
        reasons["gross_commission_usd"] = "exness_rewards_truncated_or_count_mismatch"
    elif missing_reward_amt > 0:
        gross = None
        reasons["gross_commission_usd"] = "exness_rewards_missing_amount"
    elif rewards_sum_match is False:
        gross = None
        reasons["gross_commission_usd"] = "exness_rewards_total_mismatch"
    else:
        gross = gross_rows_sum

    daily_gross_rounded = {k: round(v, 2) for k, v in sorted(daily_gross.items())}
    daily_gross_sum = round(sum(daily_gross_rounded.values()), 2) if daily_gross_rounded else 0.0

    # 2. Group metadata from /api/v2/autorebates/groups/ (rebate_percent is 0 on all groups; tiers use rebate_size).
    group_meta: dict[str, dict[str, Any]] = {}
    for g in groups_rows:
        gid = str(g.get("group_id") if g.get("group_id") is not None else (g.get("id") or "")).strip()
        if not gid:
            continue
        group_meta[gid] = {
            "group_id": gid,
            "group_title": str(g.get("group_title") or g.get("title") or g.get("name") or "").strip(),
            "group_type": str(g.get("group_type") or "UNKNOWN").strip().upper() or "UNKNOWN",
            "rebate_period": str(g.get("rebate_period") or "").strip().upper(),
            "rebate_percent": _to_finite_float(g.get("rebate_percent")),
        }

    # 3. Rebate paid & tiers from /api/v2/autorebates/clients/ (filtered by date_from/date_to).
    missing_rebate_rows = 0
    missing_client_reward_rows = 0
    clients_rebate_raw = 0.0
    clients_reward_raw = 0.0
    tier_buckets: dict[tuple[str, str, str, float | None, float | None, str], dict[str, Any]] = {}
    size_buckets: dict[str, dict[str, Any]] = {}
    type_buckets: dict[str, dict[str, Any]] = {}

    for row in clients_rows:
        reb = _to_finite_float(row.get("processed_rebate_usd"))
        rew = _to_finite_float(row.get("reward_usd"))
        if reb is None:
            missing_rebate_rows += 1
        else:
            clients_rebate_raw += reb
        if rew is None:
            missing_client_reward_rows += 1
        else:
            clients_reward_raw += rew

        gid = str(row.get("group_id") or "").strip() or "ungrouped"
        meta = group_meta.get(gid) or {}
        g_title = str(row.get("group_title") or meta.get("group_title") or "").strip()
        g_type = str(meta.get("group_type") or "UNKNOWN")
        g_period = str(meta.get("rebate_period") or "")
        lo, hi, size_label = _format_rebate_size(row.get("rebate_size"))

        tkey = (gid, g_title, g_type, lo, hi, size_label)
        tb = tier_buckets.setdefault(
            tkey,
            {
                "group_id": gid,
                "group_title": g_title,
                "group_type": g_type,
                "rebate_period": g_period,
                "rebate_size": {"min": lo, "max": hi, "label": size_label},
                "rebate_percent": _to_finite_float(row.get("rebate_percent")),
                "rows": 0,
                "_gross_sum": 0.0,
                "_gross_missing": 0,
                "_reb_sum": 0.0,
                "_reb_missing": 0,
            },
        )
        tb["rows"] += 1
        if rew is None:
            tb["_gross_missing"] += 1
        else:
            tb["_gross_sum"] += rew
        if reb is None:
            tb["_reb_missing"] += 1
        else:
            tb["_reb_sum"] += reb

        sb = size_buckets.setdefault(size_label, {"rows": 0, "_gross_sum": 0.0, "_gross_missing": 0, "_reb_sum": 0.0, "_reb_missing": 0})
        sb["rows"] += 1
        if rew is None:
            sb["_gross_missing"] += 1
        else:
            sb["_gross_sum"] += rew
        if reb is None:
            sb["_reb_missing"] += 1
        else:
            sb["_reb_sum"] += reb

        gb = type_buckets.setdefault(g_type, {"rows": 0, "_gross_sum": 0.0, "_gross_missing": 0, "_reb_sum": 0.0, "_reb_missing": 0})
        gb["rows"] += 1
        if rew is None:
            gb["_gross_missing"] += 1
        else:
            gb["_gross_sum"] += rew
        if reb is None:
            gb["_reb_missing"] += 1
        else:
            gb["_reb_sum"] += reb

    def _finalize_bucket(b: dict[str, Any]) -> dict[str, Any]:
        g_val = round(b.pop("_gross_sum"), 2) if b.pop("_gross_missing") == 0 else None
        r_val = round(b.pop("_reb_sum"), 2) if b.pop("_reb_missing") == 0 else None
        b["gross_commission_usd"] = g_val
        b["rebate_paid_usd"] = r_val
        b["net_after_rebate_usd"] = round(g_val - r_val, 2) if (g_val is not None and r_val is not None) else None
        return b

    tiers_out = [
        _finalize_bucket(tier_buckets[k])
        for k in sorted(tier_buckets.keys(), key=lambda x: (x[2], x[3] if x[3] is not None else -1.0, x[0]))
    ]
    by_rebate_size = {k: _finalize_bucket(size_buckets[k]) for k in sorted(size_buckets.keys())}
    by_group_type = {k: _finalize_bucket(type_buckets[k]) for k in sorted(type_buckets.keys())}

    rebate_paid: float | None
    if not clients_complete or not c_count_match:
        rebate_paid = None
        reasons["rebate_paid_usd"] = "exness_clients_truncated_or_count_mismatch"
    elif missing_rebate_rows > 0:
        rebate_paid = None
        reasons["rebate_paid_usd"] = "exness_clients_missing_rebate_amount"
    elif not clients_rows and gross is not None and gross > 0:
        rebate_paid = None
        reasons["rebate_paid_usd"] = "exness_clients_empty_with_nonzero_gross"
    else:
        rebate_paid = round(clients_rebate_raw, 2)

    tiers_rebate_sum = (
        round(sum(t["rebate_paid_usd"] for t in tiers_out), 2)
        if tiers_out and all(t["rebate_paid_usd"] is not None for t in tiers_out)
        else (0.0 if not tiers_out and rebate_paid == 0.0 else None)
    )
    tiers_match_total = (
        abs(tiers_rebate_sum - rebate_paid) <= _MONEY_TOL
        if (tiers_rebate_sum is not None and rebate_paid is not None)
        else None
    )
    if rebate_paid is not None and tiers_match_total is False:
        rebate_paid = None
        reasons["rebate_paid_usd"] = "exness_tiers_sum_mismatch"

    net = round(gross - rebate_paid, 2) if (gross is not None and rebate_paid is not None) else None
    if net is None:
        reasons["net_after_rebate_usd"] = "missing_component"

    clients_reward_sum = round(clients_reward_raw, 2) if (clients_rows and missing_client_reward_rows == 0) else (0.0 if not clients_rows else None)
    checks: dict[str, Any] = {
        "rewards_rows_read": len(rewards_rows),
        "rewards_in_period_rows": len(in_period_rewards),
        "rewards_out_of_period_filtered": out_of_period_rewards,
        "rewards_reported_count": r_reported,
        "rewards_count_match": r_count_match,
        "rewards_missing_amount_rows": missing_reward_amt,
        "rewards_rows_sum_usd": gross_rows_sum,
        "rewards_api_totals_usd": round(api_totals_reward, 2) if api_totals_reward is not None else None,
        "rewards_rows_sum_match_totals": rewards_sum_match,
        "rewards_daily_sum_usd": daily_gross_sum,
        "rewards_daily_match_total": abs(daily_gross_sum - gross) <= _MONEY_TOL if gross is not None else None,
        "groups_ok": groups_ok,
        "groups_status": groups_status,
        "groups_count": len(group_meta),
        "clients_rows_read": len(clients_rows),
        "clients_reported_count": c_reported,
        "clients_count_match": c_count_match,
        "clients_missing_rebate_rows": missing_rebate_rows,
        "clients_missing_reward_rows": missing_client_reward_rows,
        "clients_reward_sum_usd": clients_reward_sum,
        "rewards_minus_clients_gross_usd": (
            round(gross - clients_reward_sum, 2)
            if (gross is not None and clients_reward_sum is not None)
            else None
        ),
        "tiers_sum_rebate_usd": tiers_rebate_sum,
        "tiers_match_total": tiers_match_total,
    }

    result: dict[str, Any] = {
        "gross_commission_usd": gross,
        "rebate_paid_usd": rebate_paid,
        "net_after_rebate_usd": net,
        "gross_without_rebate_group_usd": checks["rewards_minus_clients_gross_usd"],
        "data_as_of": max_date or min(date.today().isoformat(), period_to),
        "period_from": period_from,
        "period_to": period_to,
        "source": "exness_partner_api",
        "tiers": tiers_out,
        "by_rebate_size": by_rebate_size,
        "by_group_type": by_group_type,
        "daily_gross_usd": daily_gross_rounded,
        "checks": checks,
        "clock_and_basis": _clock_and_basis("exness"),
    }
    if reasons:
        result["reasons"] = reasons
    return result


def _collect_partner_summary(
    broker: str,
    period_from: str,
    period_to: str,
    eff_env: Mapping[str, str],
    do_http: Callable[..., tuple[int, Any]],
) -> dict[str, Any] | None:
    """Query Tier-1a local internal partner summary (`127.0.0.1:3011`), chunking ranges > 31 days."""
    sompong_key = (
        eff_env.get("SOMPONG_INTERNAL_KEY")
        or eff_env.get("SOMPONG_INTERNAL_BEARER")
        or ""
    ).strip()
    if not sompong_key:
        return None
    today_cap = min(date.today().isoformat(), period_to)
    partner_base = (eff_env.get("LUNAR_PARTNER_API_URL") or _DEFAULT_PARTNER_API_URL).strip().rstrip("/")
    gross_sum = 0.0
    rebate_sum = 0.0
    saw_missing_rebate = False
    cur = date.fromisoformat(period_from)
    end = date.fromisoformat(period_to)
    while cur <= end:
        chunk_end = min(cur + timedelta(days=30), end)
        qs = urlencode({"broker": broker, "from": cur.isoformat(), "to": chunk_end.isoformat()})
        try:
            status, payload = do_http(
                "GET",
                f"{partner_base}/internal/sompong/partner/summary?{qs}",
                headers={"Authorization": f"Bearer {sompong_key}"},
                timeout_s=15.0,
            )
        except OSError:
            return None
        if status != 200 or not isinstance(payload, dict):
            return None
        comm = _to_finite_float(payload.get("commission"))
        if comm is None:
            return None
        gross_sum += comm
        rebate = _to_finite_float(payload.get("paid_rebate"))
        if rebate is None:
            saw_missing_rebate = True
        else:
            rebate_sum += rebate
        cur = chunk_end + timedelta(days=1)

    gross = round(gross_sum, 2)
    rebate_rounded = None if saw_missing_rebate else round(rebate_sum, 2)
    res: dict[str, Any] = {
        "gross_commission_usd": gross,
        "rebate_paid_usd": rebate_rounded,
        "net_after_rebate_usd": round(gross - rebate_rounded, 2) if rebate_rounded is not None else None,
        "data_as_of": today_cap,
        "period_from": period_from,
        "period_to": period_to,
        "source": f"{broker}_partner_api",
        "clock_and_basis": _clock_and_basis(broker, gross_source=f"{broker}_partner_summary_127_0_0_1_3011"),
    }
    if rebate_rounded is None:
        res["reasons"] = {
            "rebate_paid_usd": f"rebate_not_in_{broker}_api",
            "net_after_rebate_usd": "missing_component",
        }
    return res


def _fetch_exness_paged_http(
    path: str,
    base_params: Mapping[str, Any],
    headers: dict[str, str],
    do_http: Callable[..., tuple[int, Any]],
    *,
    limit: int = 500,
) -> tuple[bool, int, list[dict[str, Any]], dict[str, Any], bool]:
    all_rows: list[dict[str, Any]] = []
    offset = 0
    totals: dict[str, Any] = {}
    complete = True
    while True:
        qs = urlencode({**base_params, "limit": limit, "offset": offset})
        try:
            status, payload = do_http("GET", f"{_EXNESS_API_BASE}{path}?{qs}", headers=headers, timeout_s=25.0)
        except OSError:
            return False, 0, [], {}, False
        if status != 200:
            return False, status, [], {}, False
        rows = _rows_from_api_payload(payload)
        if rows is None:
            return False, 502, [], {}, False
        if offset == 0 and isinstance(payload, dict) and isinstance(payload.get("totals"), dict):
            totals = dict(payload["totals"])
        all_rows.extend(rows)
        offset += len(rows)
        reported = totals.get("count") if isinstance(totals.get("count"), int) and totals.get("count") >= 0 else None
        if reported is not None:
            if offset >= reported:
                break
            if not rows or offset >= _EXNESS_API_MAX_ROWS:
                complete = False
                break
        else:
            if len(rows) < limit:
                break
            if offset >= _EXNESS_API_MAX_ROWS:
                complete = False
                break
    return True, 200, all_rows, totals, complete


def _collect_exness_api_range(
    period_from: str,
    period_to: str,
    *,
    env: Mapping[str, str] | None = None,
    http_json: Callable[..., tuple[int, Any]] | None = None,
    docker_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
    container: str = _EXNESS_DEFAULT_CONTAINER,
) -> dict[str, Any] | None:
    """Collect Exness totals via direct Partner API first (docker exec node in prod); summary is fallback only."""
    do_http = http_json or _http_json
    direct_err: str | None = None
    if docker_fetcher is not None or (http_json is None and env is None):
        fetcher = docker_fetcher or (lambda f, t: _exness_docker_node_fetch(f, t, container=container))
        raw = fetcher(period_from, period_to)
        if raw.get("ok") is True:
            return _exness_aggregate_direct(
                period_from,
                period_to,
                raw.get("rewards_rows") or [],
                raw.get("rewards_totals") or {},
                raw.get("groups_rows") or [],
                raw.get("clients_rows") or [],
                raw.get("clients_totals") or {},
                rewards_complete=bool(raw.get("rewards_complete", True)),
                clients_complete=bool(raw.get("clients_complete", True)),
                groups_ok=bool(raw.get("groups_ok", True)),
                groups_status=raw.get("groups_status"),
            )
        err = str(raw.get("error") or "exness_direct_failed")
        if err == "login_needed":
            raise LoginNeeded("login_needed")
        direct_err = err
        eff_env = _load_partner_env(env=env)
    else:
        eff_env = _load_partner_env(env=env)
        email = eff_env.get("EXNESS_PARTNER_EMAIL", "")
        password = eff_env.get("EXNESS_PARTNER_PASSWORD", "")
        if email and password:
            try:
                auth_status, auth_payload = do_http(
                    "POST",
                    f"{_EXNESS_API_BASE}/api/auth/",
                    json_body={"login": email, "password": password},
                    timeout_s=25.0,
                )
            except OSError:
                direct_err = "exness_api_unreachable"
            else:
                if auth_status in (401, 403):
                    raise LoginNeeded("login_needed")
                token = str(auth_payload.get("token") or "").strip() if isinstance(auth_payload, dict) else ""
                if auth_status != 200 or not token:
                    direct_err = "exness_auth_failed"
                else:
                    headers = {"Authorization": f"JWT {token}"}
                    r_ok, r_st, r_rows, r_totals, r_done = _fetch_exness_paged_http(
                        "/api/reports/rewards/",
                        {"reward_date_from": period_from, "reward_date_to": period_to},
                        headers,
                        do_http,
                    )
                    if not r_ok:
                        if r_st in (401, 403):
                            raise LoginNeeded("login_needed")
                        direct_err = f"exness_rewards_http_{r_st}" if r_st else "exness_api_error"
                    else:
                        g_ok, g_st, g_rows, _g_totals, _g_done = _fetch_exness_paged_http(
                            "/api/v2/autorebates/groups/",
                            {},
                            headers,
                            do_http,
                        )
                        # Filter with date_from/date_to (reward_date_from/to is silently ignored by Exness).
                        c_ok, c_st, c_rows, c_totals, c_done = _fetch_exness_paged_http(
                            "/api/v2/autorebates/clients/",
                            {"date_from": period_from, "date_to": period_to},
                            headers,
                            do_http,
                        )
                        if not c_ok:
                            if c_st in (401, 403):
                                raise LoginNeeded("login_needed")
                            # Preserve verified gross from rewards, fail closed on rebate (never partial).
                            out = _exness_aggregate_direct(
                                period_from, period_to, r_rows, r_totals, g_rows, [], {},
                                rewards_complete=r_done, clients_complete=False, groups_ok=g_ok, groups_status=g_st,
                            )
                            out.setdefault("reasons", {})["rebate_paid_usd"] = f"exness_clients_http_{c_st}" if c_st else "exness_clients_api_error"
                            out["reasons"]["net_after_rebate_usd"] = "missing_component"
                            return out
                        return _exness_aggregate_direct(
                            period_from, period_to, r_rows, r_totals, g_rows, c_rows, c_totals,
                            rewards_complete=r_done, clients_complete=c_done, groups_ok=g_ok, groups_status=g_st,
                        )

    # Fallback ONLY when direct API failed or lacks creds: preserve summary gross + direct reason.
    summary_res = _collect_partner_summary("exness", period_from, period_to, eff_env, do_http)
    if summary_res is not None:
        if direct_err:
            reasons = dict(summary_res.get("reasons") or {})
            reasons["rebate_paid_usd"] = f"rebate_not_in_exness_api_and_{direct_err}"
            summary_res["reasons"] = reasons
            summary_res["direct_api_reason"] = direct_err
        return summary_res
    if direct_err:
        res = _empty_result(direct_err, period_from=period_from, period_to=period_to)
        res["clock_and_basis"] = _clock_and_basis("exness")
        return res
    return None


def collect_exness_api(
    month: str,
    *,
    env: Mapping[str, str] | None = None,
    http_json: Callable[..., tuple[int, Any]] | None = None,
    docker_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
    container: str = _EXNESS_DEFAULT_CONTAINER,
) -> dict[str, Any] | None:
    """Collect monthly Exness totals via direct Partner API first (summary fallback only)."""
    period_from, period_to = month_bounds(month)
    return _collect_exness_api_range(
        period_from,
        period_to,
        env=env,
        http_json=http_json,
        docker_fetcher=docker_fetcher,
        container=container,
    )


def _collect_xm_api_range(
    period_from: str,
    period_to: str,
    *,
    env: Mapping[str, str] | None = None,
    http_json: Callable[..., tuple[int, Any]] | None = None,
) -> dict[str, Any] | None:
    """Collect XM range totals via Tier-1a internal summary or Tier-1b direct XM API."""
    eff_env = _load_partner_env(env=env)
    do_http = http_json or _http_json
    today_cap = min(date.today().isoformat(), period_to)

    summary_res = _collect_partner_summary("xm", period_from, period_to, eff_env, do_http)
    if summary_res is not None:
        return summary_res

    xm_token = eff_env.get("XM_API_TOKEN", "").strip()
    if xm_token:
        qs = urlencode({
            "startTime": f"{period_from}T00:00:00",
            "endTime": f"{period_to}T23:59:59",
        })
        try:
            status, payload = do_http(
                "GET",
                f"{_XM_API_BASE}/trader-statistics/trades?{qs}",
                headers={"Authorization": f"Bearer {xm_token}"},
                timeout_s=30.0,
            )
        except OSError:
            return _empty_result("xm_api_error", period_from=period_from, period_to=period_to)
        if status in (401, 403):
            raise LoginNeeded("login_needed")
        if status != 200:
            return _empty_result("xm_api_error", period_from=period_from, period_to=period_to)
        rows = _rows_from_api_payload(payload)
        if rows is None:
            return _empty_result("xm_api_error", period_from=period_from, period_to=period_to)
        total = 0.0
        missing_comm = 0
        max_date: str | None = None
        for row in rows:
            close_raw = str(row.get("closeTime") or row.get("close_time") or "")[:10]
            iso_d = parse_as_of_date(close_raw) if close_raw else None
            if iso_d and not (period_from <= iso_d <= period_to):
                continue
            num = _to_finite_float(row.get("commission"))
            if num is None:
                missing_comm += 1
            else:
                total += num
            if iso_d and (max_date is None or iso_d > max_date):
                max_date = iso_d
        gross = round(total, 2) if missing_comm == 0 else None
        reasons: dict[str, str] = {
            "rebate_paid_usd": "rebate_not_in_xm_api",
            "net_after_rebate_usd": "missing_component",
        }
        if missing_comm > 0:
            reasons["gross_commission_usd"] = "xm_api_missing_commission"
        return {
            "gross_commission_usd": gross,
            "rebate_paid_usd": None,
            "net_after_rebate_usd": None,
            "data_as_of": max_date or today_cap,
            "period_from": period_from,
            "period_to": period_to,
            "source": "xm_partner_api",
            "clock_and_basis": _clock_and_basis("xm", gross_source="xm_partner_api (/api/trader-statistics/trades)"),
            "reasons": reasons,
        }
    return None


def collect_xm_api(
    month: str,
    *,
    env: Mapping[str, str] | None = None,
    http_json: Callable[..., tuple[int, Any]] | None = None,
) -> dict[str, Any] | None:
    """Collect monthly XM totals via Tier-1a internal summary or Tier-1b direct XM API."""
    period_from, period_to = month_bounds(month)
    return _collect_xm_api_range(period_from, period_to, env=env, http_json=http_json)


def _classify_fetch_exception(exc: Exception) -> str:
    name = type(exc).__name__
    msg = str(exc) if isinstance(exc, OSError) else ""
    if name == "HomeLockHeld":
        return "lock_held"
    if msg in ("ssh_tunnel_failed", "ssh_tunnel_timeout"):
        return msg
    if name in ("TimeoutError",) or "Timeout" in name:
        return "playwright_timeout"
    if name in ("ModuleNotFoundError", "ImportError"):
        return "lock_or_browser_unavailable"
    safe_name = re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_") or "error"
    return f"fetch_failed_{safe_name}"


def _collect_broker_browser(
    broker: str,
    broker_cfg: dict[str, Any],
    period_label: str,
    *,
    period_from: str | None = None,
    period_to: str | None = None,
    host_name: str = "winbox",
    lock_factory: Callable[[str, str], Any] | None = None,
    browser_fetcher: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Acquire Browser Home lock, fetch report via GET allowlist, verify period, parse totals."""
    home = broker_cfg.get("home")
    port = broker_cfg.get("port")
    if not home or port is None:
        res = _empty_result(f"{broker}_home_not_configured", period_from=period_from, period_to=period_to)
        res["status"] = "unconfigured"
        return res

    lock_key = f"home:{host_name}:{int(port)}"
    locker = lock_factory or _default_lock_ctx
    fetcher = browser_fetcher or _default_browser_fetcher

    try:
        ctx = locker(lock_key, f"cfo-broker-revenue:{broker}:{period_label}")
    except Exception:  # noqa: BLE001 -- never leak lock internals or tokens
        return _empty_result("lock_unavailable", period_from=period_from, period_to=period_to)

    try:
        with ctx:
            if browser_fetcher is None and period_from is not None and period_to is not None:
                fetched = fetcher(broker, broker_cfg, period_from, period_to=period_to, host_name=host_name)
            else:
                fetched = fetcher(broker, broker_cfg, period_label)
            if isinstance(fetched, Mapping) and fetched.get("kind") == "xm_portal_v2":
                lot_res = dict(fetched.get("lot_stats") or _empty_result("lot_stats_missing", period_from=period_from, period_to=period_to))
                trades_res = fetched.get("traders_trades")
                if isinstance(trades_res, Mapping):
                    if trades_res.get("ok") is True:
                        lot_res["by_campaign"] = trades_res.get("by_campaign")
                        lot_res["traders_trades_checks"] = {
                            "rows_read": trades_res.get("rows_read"),
                            "reported_count": trades_res.get("reported_count"),
                            "affiliate_commission_usd": trades_res.get("affiliate_commission_usd"),
                            "rebate_paid_usd": trades_res.get("rebate_paid_usd"),
                            "total_commission_usd": trades_res.get("total_commission_usd"),
                            "footer_match": trades_res.get("footer_match"),
                            "tiers_match_total": trades_res.get("tiers_match_total"),
                        }
                    else:
                        lot_res["by_campaign"] = None
                        lot_res["by_campaign_reason"] = str(trades_res.get("reason") or "traders_trades_unavailable")
                return lot_res
            if len(fetched) == 3:
                url, html, observed_period = fetched
            else:
                url, html = fetched
                observed_period = None
            if is_login_page(url, html):
                raise LoginNeeded("login_needed")
            if url:
                validate_route(broker, url, broker_cfg)
            parse_month_arg = period_label if MONTH_RE.fullmatch(period_label) else None
            parsed = parse_broker_html(
                broker, html, url=url, month=parse_month_arg, observed_period=observed_period
            )
            return parsed
    except LoginNeeded:
        raise
    except PeriodNotApplied as exc:
        return _empty_result(str(exc) or "period_not_applied", period_from=period_from, period_to=period_to)
    except RouteRefused as exc:
        return _empty_result(str(exc) or "route_refused", period_from=period_from, period_to=period_to)
    except Exception as exc:  # noqa: BLE001 -- return fixed code, never page text or secrets
        return _empty_result(_classify_fetch_exception(exc), period_from=period_from, period_to=period_to)


def _merge_xm_api_and_portal(api_res: dict[str, Any], portal_res: dict[str, Any] | None, portal_login: bool) -> dict[str, Any]:
    merged = dict(api_res)
    if portal_login:
        portal_reason = "login_needed"
    elif portal_res is None:
        portal_reason = "portal_unavailable"
    elif portal_res.get("rebate_paid_usd") is not None:
        rebate = round(float(portal_res["rebate_paid_usd"]), 2)
        gross = merged.get("gross_commission_usd")
        merged["rebate_paid_usd"] = rebate
        reasons = dict(merged.get("reasons") or {})
        reasons.pop("rebate_paid_usd", None)

        portal_gross_mismatch = False
        if "portal_lot_stats" in portal_res:
            pls = portal_res["portal_lot_stats"]
            merged["portal_lot_stats"] = pls
            portal_total = pls.get("total_commission_usd")
            tol = _xm_rounding_tol(int(pls.get("daily_count") or 1))
            gross_matches = (
                abs(float(gross) - float(portal_total)) <= tol
                if (gross is not None and portal_total is not None)
                else None
            )
            gross_diff = (
                round(float(gross) - float(portal_total), 2)
                if (gross is not None and portal_total is not None)
                else None
            )
            merged["portal_reconciliation"] = {
                "api_gross_usd": gross,
                "portal_total_commission_usd": portal_total,
                "gross_diff_usd": gross_diff,
                "tolerance_usd": tol,
                "matches_portal_total_vs_gross": gross_matches,
                "portal_rebate_paid_usd": rebate,
                "portal_sub_affiliate_usd": pls.get("sub_affiliate_commission_usd"),
                "portal_adjustments_usd": pls.get("adjustments_usd"),
            }
            if gross_matches is False:
                portal_gross_mismatch = True

        if gross is None:
            merged["net_after_rebate_usd"] = None
            reasons["net_after_rebate_usd"] = "missing_component"
        elif portal_gross_mismatch:
            merged["net_after_rebate_usd"] = None
            reasons["net_after_rebate_usd"] = "xm_api_gross_mismatch_portal_total"
        else:
            merged["net_after_rebate_usd"] = round(float(gross) - rebate, 2)
            reasons.pop("net_after_rebate_usd", None)
        if reasons:
            merged["reasons"] = reasons
        else:
            merged.pop("reasons", None)
        if "checks" in portal_res:
            merged["checks"] = portal_res["checks"]
        if "by_campaign" in portal_res:
            merged["by_campaign"] = portal_res["by_campaign"]
        if "by_campaign_reason" in portal_res:
            merged["by_campaign_reason"] = portal_res["by_campaign_reason"]
        if "traders_trades_checks" in portal_res:
            merged["traders_trades_checks"] = portal_res["traders_trades_checks"]
            if "portal_reconciliation" in merged:
                merged["portal_reconciliation"]["traders_trades_affiliate_commission_usd"] = (
                    portal_res["traders_trades_checks"].get("affiliate_commission_usd")
                )
        merged["clock_and_basis"] = _clock_and_basis("xm")
        return merged
    else:
        portal_reason = str((portal_res.get("reasons") or {}).get("rebate_paid_usd") or "portal_unavailable")

    reasons = dict(merged.get("reasons") or {})
    reasons["rebate_paid_usd"] = f"rebate_not_in_xm_api_and_portal_{portal_reason}"
    if merged.get("net_after_rebate_usd") is None:
        reasons["net_after_rebate_usd"] = "missing_component"
    merged["reasons"] = reasons
    merged["portal_reason"] = portal_reason
    merged["clock_and_basis"] = _clock_and_basis("xm")
    return merged


def collect_broker(
    broker: str,
    broker_cfg: dict[str, Any],
    month: str,
    *,
    period_from: str | None = None,
    period_to: str | None = None,
    host_name: str = "winbox",
    lock_factory: Callable[[str, str], Any] | None = None,
    browser_fetcher: Callable[..., Any] | None = None,
    api_fetcher: Callable[[str, str], dict[str, Any] | None] | None = None,
    api_only: bool = False,
) -> dict[str, Any]:
    """Collect broker revenue via Partner API first, with optional portal fallback."""
    if period_from is None or period_to is None:
        eff_from, eff_to = month_bounds(month)
    else:
        eff_from, eff_to = period_from, period_to
    p_key = _period_key(eff_from, eff_to)

    # Backward-compatibility invariant: injected browser/lock mocks without api_fetcher use browser path.
    if api_fetcher is None and (browser_fetcher is not None or lock_factory is not None) and not api_only:
        return _collect_broker_browser(
            broker,
            broker_cfg,
            p_key,
            period_from=eff_from,
            period_to=eff_to,
            host_name=host_name,
            lock_factory=lock_factory,
            browser_fetcher=browser_fetcher,
        )

    if api_fetcher is not None:
        api_res = api_fetcher(broker, p_key)
    elif broker == "exness":
        container = str(broker_cfg.get("docker_container") or _EXNESS_DEFAULT_CONTAINER)
        api_res = _collect_exness_api_range(eff_from, eff_to, container=container)
    elif broker == "xm":
        api_res = _collect_xm_api_range(eff_from, eff_to)
    else:
        api_res = None

    if api_res is not None:
        if (
            broker == "xm"
            and api_res.get("gross_commission_usd") is not None
            and api_res.get("rebate_paid_usd") is None
            and not api_only
        ):
            home = broker_cfg.get("home")
            port = broker_cfg.get("port")
            if home and port is not None:
                portal_res: dict[str, Any] | None = None
                portal_login = False
                try:
                    portal_res = _collect_broker_browser(
                        "xm",
                        broker_cfg,
                        p_key,
                        period_from=eff_from,
                        period_to=eff_to,
                        host_name=host_name,
                        lock_factory=lock_factory,
                        browser_fetcher=browser_fetcher,
                    )
                except LoginNeeded:
                    portal_login = True
                return _merge_xm_api_and_portal(api_res, portal_res, portal_login)
        return api_res

    if api_only:
        res = _empty_result(f"{broker}_api_credentials_missing", period_from=eff_from, period_to=eff_to)
        res["clock_and_basis"] = _clock_and_basis(broker)
        return res

    return _collect_broker_browser(
        broker,
        broker_cfg,
        p_key,
        period_from=eff_from,
        period_to=eff_to,
        host_name=host_name,
        lock_factory=lock_factory,
        browser_fetcher=browser_fetcher,
    )


def collect_range(
    period_from: str,
    period_to: str,
    *,
    brokers: tuple[str, ...] | list[str] | None = None,
    config_path: Path | None = None,
    lock_factory: Callable[[str, str], Any] | None = None,
    browser_fetcher: Callable[..., Any] | None = None,
    api_fetcher: Callable[[str, str], dict[str, Any] | None] | None = None,
    api_only: bool = False,
) -> dict[str, dict[str, Any]]:
    """Collect broker revenue for an inclusive YYYY-MM-DD range (XM EET, Exness UTC)."""
    p_from, p_to = resolve_period(date_from=period_from, date_to=period_to)
    p_key = _period_key(p_from, p_to)
    cfg = load_config(config_path)
    host_name = str(cfg.get("host") or "winbox").strip().lower()
    broker_cfgs = cfg["brokers"]
    selected = tuple(brokers) if brokers is not None else ("xm", "exness")
    for broker in selected:
        if broker not in broker_cfgs:
            raise ValueError("invalid_broker")
    if api_only and len(selected) > 1:
        out: dict[str, dict[str, Any]] = {}
        login_failures = 0
        for broker in selected:
            try:
                out[broker] = collect_broker(
                    broker,
                    broker_cfgs.get(broker) or {},
                    p_key,
                    period_from=p_from,
                    period_to=p_to,
                    host_name=host_name,
                    lock_factory=lock_factory,
                    browser_fetcher=browser_fetcher,
                    api_fetcher=api_fetcher,
                    api_only=True,
                )
            except LoginNeeded:
                login_failures += 1
                out[broker] = _empty_result("login_needed", period_from=p_from, period_to=p_to)
        if login_failures == len(selected):
            raise LoginNeeded("login_needed")
        return out
    return {
        broker: collect_broker(
            broker,
            broker_cfgs.get(broker) or {},
            p_key,
            period_from=p_from,
            period_to=p_to,
            host_name=host_name,
            lock_factory=lock_factory,
            browser_fetcher=browser_fetcher,
            api_fetcher=api_fetcher,
            api_only=api_only,
        )
        for broker in selected
    }


def collect_month(
    month: str,
    *,
    brokers: tuple[str, ...] | list[str] | None = None,
    config_path: Path | None = None,
    lock_factory: Callable[[str, str], Any] | None = None,
    browser_fetcher: Callable[..., Any] | None = None,
    api_fetcher: Callable[[str, str], dict[str, Any] | None] | None = None,
    api_only: bool = False,
) -> dict[str, dict[str, Any]]:
    """Collect monthly totals for selected brokers (default: XM and Exness); raises LoginNeeded on sign-in page."""
    p_from, p_to = month_bounds(month)
    return collect_range(
        p_from,
        p_to,
        brokers=brokers,
        config_path=config_path,
        lock_factory=lock_factory,
        browser_fetcher=browser_fetcher,
        api_fetcher=api_fetcher,
        api_only=api_only,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", default=None, help="Target month in YYYY-MM format")
    parser.add_argument("--from", dest="date_from", default=None, help="Inclusive start date YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", default=None, help="Inclusive end date YYYY-MM-DD")
    parser.add_argument(
        "--broker",
        default="all",
        choices=("xm", "exness", "all"),
        help="Target broker (xm, exness, or all; default: all)",
    )
    parser.add_argument("--api-only", action="store_true", help="Use Partner REST APIs only (never touch Winbox browser)")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        p_from, p_to = resolve_period(month=args.month, date_from=args.date_from, date_to=args.date_to)
    except ValueError:
        err_code = "invalid_month" if (args.month is not None and args.date_from is None and args.date_to is None) else "invalid_date_range"
        print(json.dumps({"error": err_code}), file=sys.stderr)
        return EXIT_ARGS

    selected = ("xm", "exness") if args.broker == "all" else (args.broker,)
    try:
        if args.month is not None:
            result = collect_month(args.month, brokers=selected, config_path=args.config, api_only=args.api_only)
        else:
            result = collect_range(p_from, p_to, brokers=selected, config_path=args.config, api_only=args.api_only)
    except LoginNeeded:
        print("login_needed")
        return EXIT_LOGIN
    except Exception:  # noqa: BLE001 -- never leak page text or secrets
        print(json.dumps({"error": "broker_revenue_failed"}), file=sys.stderr)
        return 1

    print(json.dumps(result, allow_nan=False))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
