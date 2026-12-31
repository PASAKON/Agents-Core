"""Shared ISO A4 v2.0 Thai CPA accounting PDF layout & rendering helpers.

Used by both `tools/cfo_report_pdf.py` and `tools/cos_report_pdf.py` so neither tool
duplicates CSS, HTML escaping, font embedding, Chromium rendering, `pdftoppm` rasterization,
or the locked plain-text LINE summary formatter.

Privacy invariant: zero hardcoded company names, registration IDs, personal names,
client names, Drive folder IDs, or real money figures anywhere in this module.
All private entity/policy/render metadata is loaded at runtime from an external JSON file.
"""
from __future__ import annotations

import base64
import calendar
from datetime import date, timedelta
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Mapping, Sequence

NO_DATA_LABEL = "ไม่มีข้อมูล"
VALID_CADENCES = ("daily", "weekly", "monthly", "quarterly", "annual")
PERIOD_KEY_PATTERNS: dict[str, re.Pattern[str]] = {
    "daily": re.compile(r"^(?P<y>[0-9]{4})-(?P<m>0[1-9]|1[0-2])-(?P<d>0[1-9]|[12][0-9]|3[01])$"),
    "weekly": re.compile(r"^(?P<y>[0-9]{4})-W(?P<w>0[1-9]|[1-4][0-9]|5[0-3])$"),
    "monthly": re.compile(r"^(?P<y>[0-9]{4})-(?P<m>0[1-9]|1[0-2])$"),
    "quarterly": re.compile(r"^(?P<y>[0-9]{4})-Q(?P<q>[1-4])$"),
    "annual": re.compile(r"^(?P<y>[0-9]{4})$"),
}
_TH_MONTHS_SHORT = (
    "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
    "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.",
)
_TH_MONTHS_FULL = (
    "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม",
)
_MD_STRIP_RE = re.compile(r"[*`]+")
_PDF_MAGIC = b"%PDF-"


class PrivateMetaError(RuntimeError):
    """Raised when the external private metadata JSON file is missing or malformed."""


class PdfRenderError(RuntimeError):
    """Raised when Chromium PDF generation or pdftoppm rasterization fails."""


def esc(value: Any) -> str:
    """HTML-escape any cell value; None renders as em dash."""
    return html.escape(str(value if value is not None else "—"), quote=True)


def validate_period_key(cadence: str, period_key: str) -> bool:
    pat = PERIOD_KEY_PATTERNS.get(cadence)
    return bool(pat and pat.fullmatch((period_key or "").strip()))


def period_bounds(cadence: str, period_key: str) -> tuple[date, date]:
    """Return inclusive (start_date, end_date) for a validated cadence + period_key."""
    key = (period_key or "").strip()
    pat = PERIOD_KEY_PATTERNS.get(cadence)
    if pat is None:
        raise ValueError("invalid_cadence")
    m = pat.fullmatch(key)
    if not m:
        raise ValueError("invalid_period_key")
    year = int(m.group("y"))
    if cadence == "daily":
        d = date(year, int(m.group("m")), int(m.group("d")))
        return d, d
    if cadence == "weekly":
        week = int(m.group("w"))
        start = date.fromisocalendar(year, week, 1)
        end = date.fromisocalendar(year, week, 7)
        return start, end
    if cadence == "monthly":
        mon = int(m.group("m"))
        last = calendar.monthrange(year, mon)[1]
        return date(year, mon, 1), date(year, mon, last)
    if cadence == "quarterly":
        q = int(m.group("q"))
        m_start = (q - 1) * 3 + 1
        m_end = m_start + 2
        last = calendar.monthrange(year, m_end)[1]
        return date(year, m_start, 1), date(year, m_end, last)
    return date(year, 1, 1), date(year, 12, 31)


def thai_short_date(d: date) -> str:
    return f"{d.day} {_TH_MONTHS_SHORT[d.month - 1]} {d.year}"


def thai_full_date(d: date) -> str:
    return f"{d.day} {_TH_MONTHS_FULL[d.month - 1]} {d.year}"


def thai_period_label(cadence: str, period_key: str) -> str:
    start, end = period_bounds(cadence, period_key)
    if cadence == "daily":
        return thai_full_date(start)
    if cadence == "weekly":
        iso_w = period_key.split("-W")[1]
        return f"สัปดาห์ที่ W{iso_w} ({thai_short_date(start)} – {thai_short_date(end)})"
    if cadence == "monthly":
        return f"เดือน{_TH_MONTHS_FULL[start.month - 1]} {start.year}"
    if cadence == "quarterly":
        q = period_key.split("-Q")[1]
        return f"ไตรมาสที่ Q{q}/{start.year} ({thai_short_date(start)} – {thai_short_date(end)})"
    return f"ประจำปี {start.year} ({thai_full_date(start)} – {thai_full_date(end)})"


def fmt_num(val: float | int | None, *, prefix: str = "", decimals: int = 2, paren: bool = False) -> str:
    """Format a number for accounting tables; None ALWAYS returns NO_DATA_LABEL (never 0)."""
    if val is None:
        return NO_DATA_LABEL
    num = float(val)
    formatted = f"{abs(num):,.{decimals}f}"
    if paren or num < 0:
        return f"({prefix}{formatted})"
    return f"{prefix}{formatted}"


def fmt_usd(val: float | int | None, *, decimals: int = 2, paren: bool = False, sign_dollar: bool = False) -> str:
    return fmt_num(val, prefix="$" if sign_dollar else "", decimals=decimals, paren=paren)


def fmt_thb(val: float | int | None, *, decimals: int = 2, paren: bool = False) -> str:
    return fmt_num(val, prefix="", decimals=decimals, paren=paren)


def load_private_meta(path: Path) -> dict[str, Any]:
    """Load private runtime metadata JSON without logging any of its contents."""
    p = Path(path)
    if not p.is_file():
        raise PrivateMetaError("private_meta_missing")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PrivateMetaError("private_meta_invalid_json") from exc
    if not isinstance(data, dict):
        raise PrivateMetaError("private_meta_invalid_root")
    return data


def font_to_base64(font_ttf_path: Path | None) -> str:
    """Read an offline TTF font file and return base64 string (empty string if omitted)."""
    if font_ttf_path is None:
        return ""
    p = Path(font_ttf_path)
    if not p.is_file():
        raise FileNotFoundError(f"thai_font_missing: {p}")
    return base64.b64encode(p.read_bytes()).decode("ascii")


def base_cpa_css(
    font_b64: str = "",
    *,
    margins_mm: Mapping[str, int | float] | None = None,
) -> str:
    """ISO A4 portrait Thai CPA accounting stylesheet (clean white/charcoal, binder-safe margins)."""
    m = dict(margins_mm or {})
    top = m.get("top", 15)
    right = m.get("right", 15)
    bottom = m.get("bottom", 15)
    left = m.get("left", 18)
    font_face = (
        f"@font-face {{\n"
        f"  font-family: 'NotoThai';\n"
        f"  src: url('data:font/ttf;base64,{font_b64}') format('truetype');\n"
        f"  font-weight: 100 900;\n"
        f"  font-style: normal;\n"
        f"}}\n"
        if font_b64
        else ""
    )
    return f"""{font_face}@page {{
  size: A4 portrait;
  margin: {top}mm {right}mm {bottom}mm {left}mm;
}}
* {{ box-sizing: border-box; }}
html, body {{
  margin: 0;
  padding: 0;
  background: #ffffff;
  color: #111827;
  font-family: 'NotoThai', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
  font-size: 9.8px;
  line-height: 1.42;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}}
.page {{
  width: 100%;
  page-break-after: always;
}}
.page:last-child {{
  page-break-after: auto;
}}
.cpa-header {{
  text-align: center;
  border-bottom: 2px solid #0f172a;
  padding-bottom: 7px;
  margin-bottom: 10px;
  position: relative;
}}
.cpa-header-subrule {{
  border-bottom: 0.6px solid #475569;
  margin-top: -8px;
  margin-bottom: 10px;
}}
.co-th {{
  font-size: 13px;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: 0.2px;
}}
.stmt-title {{
  font-size: 11.2px;
  font-weight: 700;
  color: #1e293b;
  margin-top: 2px;
}}
.stmt-period {{
  font-size: 9.6px;
  font-weight: 600;
  color: #334155;
  margin-top: 1px;
}}
.stmt-meta {{
  font-size: 8.4px;
  color: #475569;
  margin-top: 3px;
}}
.meta-bar {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 8.4px;
  color: #334155;
  margin-bottom: 8px;
  gap: 10px;
}}
.doc-tag {{
  border: 0.8px solid #334155;
  padding: 1px 6px;
  font-weight: 600;
  font-size: 8.2px;
  color: #0f172a;
  background: #f8fafc;
  white-space: nowrap;
}}
.doc-tag-warn {{
  border-color: #92400e;
  color: #92400e;
  background: #fffbeb;
}}
.sec-head {{
  font-size: 9.8px;
  font-weight: 700;
  color: #0f172a;
  background: #f8fafc;
  border-top: 1px solid #334155;
  border-bottom: 1px solid #cbd5e1;
  padding: 3.5px 6px;
  margin: 8px 0 3px 0;
  letter-spacing: 0.1px;
}}
table.acct {{
  width: 100%;
  border-collapse: collapse;
  margin-bottom: 7px;
}}
table.acct th {{
  text-align: left;
  font-size: 8.6px;
  font-weight: 700;
  color: #1e293b;
  border-top: 1.2px solid #0f172a;
  border-bottom: 1.2px solid #0f172a;
  padding: 4px 5px;
  background: #ffffff;
}}
table.acct td {{
  padding: 3.5px 5px;
  border-bottom: 0.4px solid #e2e8f0;
  vertical-align: top;
  font-size: 9.2px;
}}
table.acct th.r, table.acct td.r {{
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}}
table.acct th.c, table.acct td.c {{
  text-align: center;
  white-space: nowrap;
}}
tr.grp-row td {{
  font-weight: 700;
  color: #0f172a;
  background: #f8fafc;
  padding-top: 5px;
  padding-bottom: 3.5px;
  border-bottom: 0.8px solid #cbd5e1;
}}
tr.sub-grp td {{
  font-weight: 600;
  color: #334155;
  padding-left: 10px;
  border-bottom: 0.4px solid #e2e8f0;
  background: #fcfcfd;
}}
td.indent-1 {{ padding-left: 14px !important; }}
td.indent-2 {{ padding-left: 24px !important; }}
tr.subtotal td {{
  font-weight: 700;
  color: #0f172a;
  border-top: 1px solid #334155;
  border-bottom: 1px solid #334155;
  background: #ffffff;
  padding-top: 4px;
  padding-bottom: 4px;
}}
tr.net-total td {{
  font-weight: 700;
  font-size: 9.6px;
  color: #0f172a;
  border-top: 1.2px solid #0f172a;
  border-bottom: 3px double #0f172a;
  background: #f8fafc;
  padding-top: 4.5px;
  padding-bottom: 4.5px;
}}
.deduct {{ color: #7f1d1d; }}
.muted {{ color: #64748b; font-size: 8.2px; }}
.note-item {{
  margin-bottom: 5.5px;
  font-size: 8.9px;
  color: #1f2937;
}}
.note-item b {{ color: #0f172a; }}
.risk-box {{
  border: 0.8px solid #64748b;
  border-left: 3px solid #1e293b;
  background: #f8fafc;
  padding: 5.5px 8px;
  margin: 6px 0 8px 0;
  font-size: 8.7px;
  color: #1e293b;
}}
.sign-grid {{
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 28px;
  margin-top: 16px;
  page-break-inside: avoid;
}}
.sign-box {{
  text-align: center;
  padding-top: 24px;
}}
.sign-line {{
  border-top: 0.8px solid #334155;
  padding-top: 4px;
  font-size: 8.8px;
  color: #1e293b;
}}
.footer {{
  margin-top: 10px;
  padding-top: 4px;
  border-top: 0.6px solid #94a3b8;
  display: flex;
  justify-content: space-between;
  font-size: 7.9px;
  color: #64748b;
  gap: 12px;
}}
"""


def render_cpa_header(
    company_line: str,
    stmt_title: str,
    period_label: str,
    meta_line: str,
) -> str:
    return (
        '<div class="cpa-header">'
        f'<div class="co-th">{esc(company_line)}</div>'
        f'<div class="stmt-title">{esc(stmt_title)}</div>'
        f'<div class="stmt-period">{esc(period_label)}</div>'
        f'<div class="stmt-meta">{esc(meta_line)}</div>'
        '</div>'
        '<div class="cpa-header-subrule"></div>'
    )


def render_meta_bar(left_text: str, badge_text: str, *, warn: bool = False) -> str:
    cls = "doc-tag doc-tag-warn" if warn else "doc-tag"
    return (
        '<div class="meta-bar">'
        f'<span>{esc(left_text)}</span>'
        f'<span class="{cls}">{esc(badge_text)}</span>'
        '</div>'
    )


def render_sign_grid(
    prepared_title: str,
    prepared_name: str,
    approved_title: str,
    approved_name: str,
) -> str:
    return (
        '<div class="sign-grid">'
        '<div class="sign-box"><div class="sign-line">'
        f'<b>{esc(prepared_title)}</b><br>{esc(prepared_name)}<br>'
        'วันที่ ............................................................'
        '</div></div>'
        '<div class="sign-box"><div class="sign-line">'
        f'<b>{esc(approved_title)}</b><br>{esc(approved_name)}<br>'
        'วันที่ ............................................................'
        '</div></div>'
        '</div>'
    )


def render_cpa_page(
    header_html: str,
    meta_bar_html: str,
    body_html: str,
    footer_left: str,
    footer_right: str,
) -> str:
    return (
        '<div class="page">'
        f'{header_html}{meta_bar_html}{body_html}'
        f'<div class="footer"><span>{esc(footer_left)}</span><span>{esc(footer_right)}</span></div>'
        '</div>'
    )


def render_cpa_document(doc_title: str, pages_html: Sequence[str], css: str) -> str:
    joined = "\n".join(pages_html)
    return (
        f'<!DOCTYPE html><html lang="th"><head><meta charset="utf-8">'
        f'<title>{esc(doc_title)}</title><style>{css}</style></head><body>\n'
        f'{joined}\n</body></html>'
    )


def _strip_plain_text(raw: str) -> str:
    txt = _MD_STRIP_RE.sub("", str(raw or ""))
    txt = txt.replace("\r", " ").replace("\n", " ").strip()
    if txt.startswith("#"):
        txt = txt.lstrip("#").strip()
    return txt


def format_line_summary(
    *,
    title: str,
    subtitle: str,
    top_totals: Sequence[str],
    sections: Sequence[tuple[str, Sequence[str]]],
    alerts: Sequence[str],
    max_chars: int = 4500,
) -> str:
    """Format the locked plain-text LINE OA summary (no Markdown, no section numbers, '- ' bullets)."""
    lines: list[str] = [_strip_plain_text(title), _strip_plain_text(subtitle), ""]
    for t in top_totals:
        clean_t = _strip_plain_text(t)
        if clean_t:
            lines.append(clean_t)
    for heading, items in sections:
        clean_h = _strip_plain_text(heading)
        if not clean_h:
            continue
        lines.append("")
        lines.append(clean_h)
        for item in items:
            clean_i = _strip_plain_text(item)
            if clean_i:
                lines.append(f"- {clean_i}")
    lines.append("")
    lines.append("⚠️ แจ้งเตือนเพิ่มเติม")
    clean_alerts = [_strip_plain_text(a) for a in alerts if _strip_plain_text(a)]
    if not clean_alerts:
        clean_alerts = ["PDF เต็มอยู่ใน Drive แล้ว"]
    for a in clean_alerts:
        lines.append(f"- {a}")
    text = "\n".join(lines).strip()
    if len(text) > max_chars:
        text = text[: max(max_chars - 1, 0)].rstrip() + "…"
    return text


def file_md5(path: Path) -> str:
    h = hashlib.md5()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_chromium(configured: str | None) -> str | None:
    if configured and Path(configured).is_file():
        return str(configured)
    for cand in ("chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(cand)
        if found:
            return found
    return None


def render_html_to_pdf(
    html_path: Path,
    pdf_path: Path,
    *,
    chromium_bin: str | None = None,
    timeout_s: int = 120,
) -> Path:
    """Render an HTML file to ISO A4 PDF using headless Chromium (single-shot, no network needed)."""
    exe = _resolve_chromium(chromium_bin)
    if not exe:
        raise PdfRenderError("chromium_not_found")
    src = Path(html_path).resolve()
    dst = Path(pdf_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    env = {k: v for k, v in os.environ.items() if k != "DBUS_SESSION_BUS_ADDRESS"}
    cmd = [
        exe,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-dbus",
        "--disable-extensions",
        "--no-pdf-header-footer",
        f"--print-to-pdf={dst}",
        src.as_uri(),
    ]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired as exc:
        raise PdfRenderError("chromium_timeout") from exc
    except OSError as exc:
        raise PdfRenderError(f"chromium_os_error_{type(exc).__name__.lower()}") from exc
    if proc.returncode != 0 or not dst.is_file():
        raise PdfRenderError(f"chromium_exit_{proc.returncode}")
    with dst.open("rb") as f:
        magic = f.read(5)
    if magic != _PDF_MAGIC:
        raise PdfRenderError("invalid_pdf_magic")
    return dst


def rasterize_pdf_to_pngs(
    pdf_path: Path,
    out_prefix: Path,
    *,
    dpi: int = 180,
    timeout_s: int = 60,
) -> list[Path]:
    """Rasterize a PDF to PNG pages via pdftoppm -png -r <dpi> (preserves exact A4 geometry)."""
    exe = shutil.which("pdftoppm")
    if not exe:
        raise PdfRenderError("pdftoppm_not_found")
    src = Path(pdf_path).resolve()
    prefix = Path(out_prefix).resolve()
    prefix.parent.mkdir(parents=True, exist_ok=True)
    for old in prefix.parent.glob(f"{prefix.name}-*.png"):
        old.unlink()
    cmd = [exe, "-png", "-r", str(int(dpi)), str(src), str(prefix)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired as exc:
        raise PdfRenderError("pdftoppm_timeout") from exc
    except OSError as exc:
        raise PdfRenderError(f"pdftoppm_os_error_{type(exc).__name__.lower()}") from exc
    if proc.returncode != 0:
        raise PdfRenderError(f"pdftoppm_exit_{proc.returncode}")
    return sorted(prefix.parent.glob(f"{prefix.name}-*.png"))


def next_month_ym(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def months_in_range(start: date, end: date) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = next_month_ym(y, m)
    return out


def daterange_days(start: date, end: date) -> list[date]:
    days = (end - start).days
    return [start + timedelta(days=i) for i in range(days + 1)]
