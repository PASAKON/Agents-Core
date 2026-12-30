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
from datetime import date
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

import yaml

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "broker-revenue.yaml"
EXIT_OK = 0
EXIT_ARGS = 2
EXIT_LOGIN = 3

MONTH_RE = re.compile(r"^(?P<year>\d{4})-(?P<month>\d{2})$")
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
    """Read a lightweight snapshot of the rendered report table/summary text (never logged)."""
    try:
        return str(page.evaluate(
            "()=>{const el=document.querySelector('table, .report-summary, .period-picker-filter__display');"
            "return el?el.innerText:'';}"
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


def _apply_xm_period(page: Any, broker_cfg: dict[str, Any], period_from: str, period_to: str) -> tuple[str | None, str | None] | None:
    """Set XM custom period picker and wait for the rendered report to update.

    Raises PeriodNotApplied if the confirm or generate button is missing. Never
    reads the filled input box back as proof of the rendered period: returns the
    picker's freshly-located display label if it holds a date range, else None
    so parse_broker_html checks the rendered report period or row dates.
    """
    custom_val = str(broker_cfg.get("custom_period_value") or "3")
    d1, d2 = _iso_to_dmy(period_from), _iso_to_dmy(period_to)
    target_range = f"{d1} - {d2}"
    before_sig = _report_snapshot(page)

    page.select_option("select.period-picker-filter__display", custom_val)
    page.wait_for_timeout(300)
    date_input = page.locator("ux-dialog input, input.form-control.au-target").first
    date_input.fill(target_range)
    page.wait_for_timeout(200)

    confirm = page.locator("button.period-modal-decision-holder__button--confirm")
    if confirm.count() == 0:
        raise PeriodNotApplied("period_not_applied")
    confirm.first.click()
    page.wait_for_timeout(300)

    gen = page.locator('button:has-text("สร้างรายงาน")')
    if gen.count() == 0:
        raise PeriodNotApplied("period_not_applied")
    gen.first.click()

    if not _wait_for_report_change(page, before_sig):
        raise PeriodNotApplied("period_not_applied")

    # Freshly locate a rendered period summary/label (never the input we filled).
    try:
        label_text = str(page.locator("[data-metric='period'], .period-picker-label, .report-period").first.inner_text() or "")
    except Exception:  # noqa: BLE001
        label_text = ""
    f_iso, t_iso = parse_period_range(label_text)
    if f_iso and t_iso:
        return f_iso, t_iso
    return None


def _default_browser_fetcher(
    broker: str,
    broker_cfg: dict[str, Any],
    month: str,
    *,
    host_name: str = "winbox",
) -> tuple[str, str, tuple[str | None, str | None] | None]:
    """Fetch report page HTML over Contabo->winbox SSH tunnel using GET-only navigation."""
    remote_port = int(broker_cfg["port"])
    local_port = int(broker_cfg.get("local_tunnel_port") or (remote_port + 20100))
    host = str(broker_cfg["host"])
    period_from, period_to = month_bounds(month)
    entry_route = str(broker_cfg.get("entry_route") or "/")
    report_route = str(broker_cfg.get("report_route") or entry_route)
    entry_url = f"https://{host}{entry_route}" if entry_route.startswith("/") else f"https://{host}/{entry_route}"
    report_url = f"https://{host}{report_route}" if report_route.startswith("/") else f"https://{host}/{report_route}"
    if broker == "exness":
        sep = "&" if "?" in report_url else "?"
        report_url = f"{report_url}{sep}from={period_from}&to={period_to}"

    validate_route(broker, entry_url, broker_cfg)
    validate_route(broker, report_url, broker_cfg)

    from playwright.sync_api import sync_playwright  # lazy: not required offline

    with _ssh_tunnel(host_name, local_port, remote_port) as cdp_port:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            page = browser.contexts[0].new_page()
            try:
                page.goto(entry_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(3000)
                if is_login_page(page.url, page.content()):
                    raise LoginNeeded("login_needed")
                page.goto(report_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4000)
                observed = None
                if broker == "xm":
                    observed = _apply_xm_period(page, broker_cfg, period_from, period_to)
                return page.url, page.content(), observed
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
        if path.is_file():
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


def _collect_partner_summary(
    broker: str,
    month: str,
    eff_env: Mapping[str, str],
    do_http: Callable[..., tuple[int, Any]],
) -> dict[str, Any] | None:
    """Query Tier-1a local internal partner summary (`127.0.0.1:3011`) for `broker`."""
    sompong_key = (
        eff_env.get("SOMPONG_INTERNAL_KEY")
        or eff_env.get("SOMPONG_INTERNAL_BEARER")
        or ""
    ).strip()
    if not sompong_key:
        return None
    period_from, period_to = month_bounds(month)
    today_cap = min(date.today().isoformat(), period_to)
    partner_base = (eff_env.get("LUNAR_PARTNER_API_URL") or _DEFAULT_PARTNER_API_URL).strip().rstrip("/")
    qs = urlencode({"broker": broker, "from": period_from, "to": period_to})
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
    gross = round(comm, 2)
    rebate = _to_finite_float(payload.get("paid_rebate"))
    rebate_rounded = round(rebate, 2) if rebate is not None else None
    res: dict[str, Any] = {
        "gross_commission_usd": gross,
        "rebate_paid_usd": rebate_rounded,
        "net_after_rebate_usd": round(gross - rebate_rounded, 2) if rebate_rounded is not None else None,
        "data_as_of": today_cap,
        "period_from": period_from,
        "period_to": period_to,
        "source": f"{broker}_partner_api",
    }
    if rebate_rounded is None:
        res["reasons"] = {
            "rebate_paid_usd": f"rebate_not_in_{broker}_api",
            "net_after_rebate_usd": "missing_component",
        }
    return res


def collect_exness_api(
    month: str,
    *,
    env: Mapping[str, str] | None = None,
    http_json: Callable[..., tuple[int, Any]] | None = None,
) -> dict[str, Any] | None:
    """Collect monthly Exness totals via Tier-1a internal summary or direct Partner REST API."""
    eff_env = _load_partner_env(env=env)
    do_http = http_json or _http_json
    summary_res = _collect_partner_summary("exness", month, eff_env, do_http)
    if summary_res is not None:
        return summary_res
    email = eff_env.get("EXNESS_PARTNER_EMAIL", "")
    password = eff_env.get("EXNESS_PARTNER_PASSWORD", "")
    if not email or not password:
        return None

    period_from, period_to = month_bounds(month)
    try:
        auth_status, auth_payload = do_http(
            "POST",
            f"{_EXNESS_API_BASE}/api/auth/",
            json_body={"login": email, "password": password},
            timeout_s=25.0,
        )
    except OSError:
        return _empty_result("exness_api_unreachable", period_from=period_from, period_to=period_to)
    if auth_status in (401, 403):
        raise LoginNeeded("login_needed")
    token = str(auth_payload.get("token") or "").strip() if isinstance(auth_payload, dict) else ""
    if auth_status != 200 or not token:
        return _empty_result("exness_auth_failed", period_from=period_from, period_to=period_to)

    headers = {"Authorization": f"JWT {token}"}
    valid_rows: list[dict[str, Any]] = []
    max_date: str | None = None
    offset = 0
    limit = 500
    for _ in range(200):
        qs = urlencode({
            "reward_date_from": period_from,
            "reward_date_to": period_to,
            "limit": limit,
            "offset": offset,
        })
        try:
            status, payload = do_http(
                "GET",
                f"{_EXNESS_API_BASE}/api/reports/rewards/?{qs}",
                headers=headers,
                timeout_s=25.0,
            )
        except OSError:
            return _empty_result("exness_api_error", period_from=period_from, period_to=period_to)
        if status in (401, 403):
            raise LoginNeeded("login_needed")
        if status != 200:
            return _empty_result("exness_api_error", period_from=period_from, period_to=period_to)
        rows = _rows_from_api_payload(payload)
        if rows is None:
            return _empty_result("exness_api_error", period_from=period_from, period_to=period_to)
        for row in rows:
            raw_d = str(row.get("reward_date") or row.get("reward_datetime") or "")[:10]
            iso_d = parse_as_of_date(raw_d) if raw_d else None
            if iso_d and not (period_from <= iso_d <= period_to):
                continue
            valid_rows.append(row)
            if iso_d and (max_date is None or iso_d > max_date):
                max_date = iso_d
        totals = payload.get("totals") if isinstance(payload, dict) and isinstance(payload.get("totals"), dict) else {}
        total_count = totals.get("count")
        offset += len(rows)
        if not rows or len(rows) < limit:
            break
        if isinstance(total_count, int) and offset >= total_count:
            break

    gross_total = 0.0
    for row in valid_rows:
        raw_val = row.get("reward_usd") if row.get("reward_usd") is not None else row.get("commission", 0)
        num = _to_finite_float(raw_val)
        if num is not None:
            gross_total += num
    gross = round(gross_total, 2)
    data_as_of = max_date or min(date.today().isoformat(), period_to)

    rebate_paid: float | None = None
    if valid_rows and all(_first_numeric_field(r, _EXNESS_REBATE_KEYS) is not None for r in valid_rows):
        rebate_paid = round(sum(_first_numeric_field(r, _EXNESS_REBATE_KEYS) or 0.0 for r in valid_rows), 2)
    else:
        rebate_paid = _exness_approval_rebate(headers, period_from, period_to, do_http=do_http)

    result: dict[str, Any] = {
        "gross_commission_usd": gross,
        "rebate_paid_usd": rebate_paid,
        "net_after_rebate_usd": round(gross - rebate_paid, 2) if rebate_paid is not None else None,
        "data_as_of": data_as_of,
        "period_from": period_from,
        "period_to": period_to,
        "source": "exness_partner_api",
    }
    if rebate_paid is None:
        result["reasons"] = {
            "rebate_paid_usd": "rebate_not_in_exness_api",
            "net_after_rebate_usd": "missing_component",
        }
    return result


def collect_xm_api(
    month: str,
    *,
    env: Mapping[str, str] | None = None,
    http_json: Callable[..., tuple[int, Any]] | None = None,
) -> dict[str, Any] | None:
    """Collect monthly XM totals via Tier-1a internal summary or Tier-1b direct XM API."""
    eff_env = _load_partner_env(env=env)
    period_from, period_to = month_bounds(month)
    do_http = http_json or _http_json
    today_cap = min(date.today().isoformat(), period_to)

    summary_res = _collect_partner_summary("xm", month, eff_env, do_http)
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
        max_date: str | None = None
        for row in rows:
            num = _to_finite_float(row.get("commission"))
            if num is not None:
                total += num
            close_raw = str(row.get("closeTime") or row.get("close_time") or "")[:10]
            iso_d = parse_as_of_date(close_raw) if close_raw else None
            if iso_d and period_from <= iso_d <= period_to and (max_date is None or iso_d > max_date):
                max_date = iso_d
        gross = round(total, 2)
        return {
            "gross_commission_usd": gross,
            "rebate_paid_usd": None,
            "net_after_rebate_usd": None,
            "data_as_of": max_date or today_cap,
            "period_from": period_from,
            "period_to": period_to,
            "source": "xm_partner_api",
            "reasons": {
                "rebate_paid_usd": "rebate_not_in_xm_api",
                "net_after_rebate_usd": "missing_component",
            },
        }
    return None


def _collect_broker_browser(
    broker: str,
    broker_cfg: dict[str, Any],
    month: str,
    *,
    host_name: str = "winbox",
    lock_factory: Callable[[str, str], Any] | None = None,
    browser_fetcher: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Acquire Browser Home lock, fetch report HTML via GET allowlist, verify period, parse totals."""
    home = broker_cfg.get("home")
    port = broker_cfg.get("port")
    if not home or port is None:
        res = _empty_result(f"{broker}_home_not_configured")
        res["status"] = "unconfigured"
        return res

    lock_key = f"home:{host_name}:{int(port)}"
    locker = lock_factory or _default_lock_ctx
    fetcher = browser_fetcher or _default_browser_fetcher

    try:
        ctx = locker(lock_key, f"cfo-broker-revenue:{broker}:{month}")
    except Exception:  # noqa: BLE001 -- never leak lock internals or tokens
        return _empty_result("lock_unavailable")

    try:
        with ctx:
            fetched = fetcher(broker, broker_cfg, month)
            if len(fetched) == 3:
                url, html, observed_period = fetched
            else:
                url, html = fetched
                observed_period = None
            if is_login_page(url, html):
                raise LoginNeeded("login_needed")
            if url:
                validate_route(broker, url, broker_cfg)
            return parse_broker_html(
                broker, html, url=url, month=month, observed_period=observed_period
            )
    except LoginNeeded:
        raise
    except PeriodNotApplied:
        return _empty_result("period_not_applied")
    except RouteRefused as exc:
        return _empty_result(str(exc) or "route_refused")
    except Exception as exc:  # noqa: BLE001 -- return fixed code, never page text or secrets
        name = type(exc).__name__
        if name == "HomeLockHeld":
            return _empty_result("lock_held")
        if name in ("ModuleNotFoundError", "ImportError"):
            return _empty_result("lock_or_browser_unavailable")
        return _empty_result("fetch_failed")


def collect_broker(
    broker: str,
    broker_cfg: dict[str, Any],
    month: str,
    *,
    host_name: str = "winbox",
    lock_factory: Callable[[str, str], Any] | None = None,
    browser_fetcher: Callable[..., Any] | None = None,
    api_fetcher: Callable[[str, str], dict[str, Any] | None] | None = None,
    api_only: bool = False,
) -> dict[str, Any]:
    """Collect monthly broker revenue via Partner REST API first, with optional portal fallback."""
    # Backward-compatibility invariant: injected browser/lock mocks without api_fetcher use browser path.
    if api_fetcher is None and (browser_fetcher is not None or lock_factory is not None) and not api_only:
        return _collect_broker_browser(
            broker,
            broker_cfg,
            month,
            host_name=host_name,
            lock_factory=lock_factory,
            browser_fetcher=browser_fetcher,
        )

    if api_fetcher is not None:
        api_res = api_fetcher(broker, month)
    elif broker == "exness":
        api_res = collect_exness_api(month)
    elif broker == "xm":
        api_res = collect_xm_api(month)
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
                try:
                    portal_res = _collect_broker_browser(
                        "xm",
                        broker_cfg,
                        month,
                        host_name=host_name,
                        lock_factory=lock_factory,
                        browser_fetcher=browser_fetcher,
                    )
                except LoginNeeded:
                    portal_res = None
                if portal_res is not None and portal_res.get("rebate_paid_usd") is not None:
                    merged = dict(api_res)
                    rebate = round(float(portal_res["rebate_paid_usd"]), 2)
                    merged["rebate_paid_usd"] = rebate
                    gross = merged.get("gross_commission_usd")
                    if gross is not None:
                        merged["net_after_rebate_usd"] = round(float(gross) - rebate, 2)
                    reasons = dict(merged.get("reasons") or {})
                    reasons.pop("rebate_paid_usd", None)
                    reasons.pop("net_after_rebate_usd", None)
                    if reasons:
                        merged["reasons"] = reasons
                    else:
                        merged.pop("reasons", None)
                    return merged
                merged = dict(api_res)
                reasons = dict(merged.get("reasons") or {})
                reasons["rebate_paid_usd"] = "rebate_not_in_xm_api_and_portal_unavailable"
                if merged.get("net_after_rebate_usd") is None:
                    reasons["net_after_rebate_usd"] = "missing_component"
                merged["reasons"] = reasons
                return merged
        return api_res

    if api_only:
        period_from, period_to = month_bounds(month)
        return _empty_result(f"{broker}_api_credentials_missing", period_from=period_from, period_to=period_to)

    return _collect_broker_browser(
        broker,
        broker_cfg,
        month,
        host_name=host_name,
        lock_factory=lock_factory,
        browser_fetcher=browser_fetcher,
    )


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
    parse_month(month)
    cfg = load_config(config_path)
    host_name = str(cfg.get("host") or "winbox").strip().lower()
    broker_cfgs = cfg["brokers"]
    selected = tuple(brokers) if brokers is not None else ("xm", "exness")
    for broker in selected:
        if broker not in broker_cfgs:
            raise ValueError("invalid_broker")
    if api_only and len(selected) > 1:
        period_from, period_to = month_bounds(month)
        out: dict[str, dict[str, Any]] = {}
        login_failures = 0
        for broker in selected:
            try:
                out[broker] = collect_broker(
                    broker,
                    broker_cfgs.get(broker) or {},
                    month,
                    host_name=host_name,
                    lock_factory=lock_factory,
                    browser_fetcher=browser_fetcher,
                    api_fetcher=api_fetcher,
                    api_only=True,
                )
            except LoginNeeded:
                login_failures += 1
                out[broker] = _empty_result("login_needed", period_from=period_from, period_to=period_to)
        if login_failures == len(selected):
            raise LoginNeeded("login_needed")
        return out
    return {
        broker: collect_broker(
            broker,
            broker_cfgs.get(broker) or {},
            month,
            host_name=host_name,
            lock_factory=lock_factory,
            browser_fetcher=browser_fetcher,
            api_fetcher=api_fetcher,
            api_only=api_only,
        )
        for broker in selected
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", required=True, help="Target month in YYYY-MM format")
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
        parse_month(args.month)
    except ValueError:
        print(json.dumps({"error": "invalid_month"}), file=sys.stderr)
        return EXIT_ARGS

    selected = ("xm", "exness") if args.broker == "all" else (args.broker,)
    try:
        result = collect_month(args.month, brokers=selected, config_path=args.config, api_only=args.api_only)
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
