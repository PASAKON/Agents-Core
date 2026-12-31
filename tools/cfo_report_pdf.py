#!/usr/bin/env python3
"""Zero-model 5-cadence CFO formal financial statement PDF generator (ISO A4 v2.0).

Contract (`state/ph-briefs/ctotools-cfo-reporting.md` Job 2):
  bash scripts/hub/org-python.sh tools/cfo_report_pdf.py \
    --cadence daily|weekly|monthly|quarterly|annual --period <key> --out-dir <dir> \
    [--backfill] [--allow-partial-gross] [--private-meta PATH] [--render-png] [--json]

Exit codes:
  0  ok      -> PDF written, md5 computed, `line_text` emitted for daily/weekly ONLY.
  2  waiting -> required upstream input missing (unless `--allow-partial-gross` is passed).
  1  error   -> unexpected failure; runner records and retries.

Privacy invariant:
  Agents-Core is PUBLIC. ZERO company names, registration IDs, personal names, client names,
  Drive folder IDs, or real money figures live in this file. Everything private is loaded at
  runtime from `/opt/MoonieXHQ/Work/cfo-pdf-suite/private_meta.json` (or `--private-meta`).
  `totals`, `line_text`, and private metadata are NEVER logged to stderr.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import report_pdf_layout as layout  # noqa: E402
from lib.spend_ledger import open_spend_ledger  # noqa: E402
from tools import broker_revenue, credit_balance, credit_ledger  # noqa: E402

DEFAULT_PRIVATE_META = Path("/opt/MoonieXHQ/Work/cfo-pdf-suite/private_meta.json")
TH_TZ = timezone(timedelta(hours=7))


def _default_filename(cadence: str, period_key: str, meta: Mapping[str, Any]) -> str:
    start, end = layout.period_bounds(cadence, period_key)
    numbering = meta.get("numbering") or {}
    fmts = numbering.get("report_filenames") or {}
    if cadence == "daily":
        tmpl = str(fmts.get("daily") or "{YYYY}-{MM}-{DD}_DAILY_Finance.pdf")
        return tmpl.format(YYYY=f"{start.year:04d}", MM=f"{start.month:02d}", DD=f"{start.day:02d}")
    if cadence == "weekly":
        iso_w = f"W{period_key.split('-W')[1]}"
        tmpl = str(fmts.get("weekly") or "{YYYY}-{MM}-{DD}_WEEKLY_{ISO_WEEK}_Finance.pdf")
        return tmpl.format(
            YYYY=f"{end.year:04d}",
            MM=f"{end.month:02d}",
            DD=f"{end.day:02d}",
            ISO_WEEK=iso_w,
        )
    if cadence == "monthly":
        iss_y, iss_m = layout.next_month_ym(start.year, start.month)
        tmpl = str(fmts.get("monthly") or "{ISSUE_YYYY}-{ISSUE_MM}_MONTHLY_{PERIOD_YYYY}-{PERIOD_MM}_Finance.pdf")
        return tmpl.format(
            ISSUE_YYYY=f"{iss_y:04d}",
            ISSUE_MM=f"{iss_m:02d}",
            PERIOD_YYYY=f"{start.year:04d}",
            PERIOD_MM=f"{start.month:02d}",
        )
    if cadence == "quarterly":
        q = period_key.split("-Q")[1]
        tmpl = str(fmts.get("quarterly") or "{YYYY}-Q{Q}_QUARTERLY_Finance.pdf")
        return tmpl.format(YYYY=f"{start.year:04d}", Q=q)
    tmpl = str(fmts.get("annual") or "{YYYY}_ANNUAL_FY{YYYY}_Finance.pdf")
    return tmpl.format(YYYY=f"{start.year:04d}")


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _sum_strict(values: list[float | None]) -> float | None:
    """Sum numbers strictly: if ANY component is None, return None (never a partial sum disguised as total)."""
    if not values or any(v is None for v in values):
        return None
    return round(sum(float(v) for v in values if v is not None), 4)


def _sum_or_none_if_empty(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values), 4)


def _collect_brokers(
    start: date,
    end: date,
    *,
    api_only: bool = True,
    broker_fn: Callable[..., Mapping[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    fn = broker_fn or (lambda pf, pt: broker_revenue.collect_range(pf, pt, api_only=api_only))
    try:
        raw = dict(fn(start.isoformat(), end.isoformat()))
    except broker_revenue.LoginNeeded:
        raw = {}
        missing.append({"source": "broker_revenue", "reason": "login_needed"})
    except Exception as exc:  # noqa: BLE001
        raw = {}
        missing.append({"source": "broker_revenue", "reason": f"error_{type(exc).__name__.lower()}"})

    out: dict[str, dict[str, Any]] = {}
    for br in ("xm", "exness"):
        rec = dict(raw.get(br) or {}) if isinstance(raw.get(br), Mapping) else {}
        reasons = dict(rec.get("reasons") or {}) if isinstance(rec.get("reasons"), Mapping) else {}
        gross = _safe_float(rec.get("gross_commission_usd"))
        rebate = _safe_float(rec.get("rebate_paid_usd"))
        net = _safe_float(rec.get("net_after_rebate_usd"))
        if gross is None:
            missing.append({"source": f"{br}_gross", "reason": str(reasons.get("gross_commission_usd") or "no_data")})
        if rebate is None:
            missing.append({"source": f"{br}_rebate", "reason": str(reasons.get("rebate_paid_usd") or "no_data")})
        out[br] = {
            "gross_usd": gross,
            "rebate_usd": rebate,
            "net_usd": net,
            "reasons": reasons,
            "data_as_of": rec.get("data_as_of"),
            "clock_and_basis": rec.get("clock_and_basis"),
        }
    return out, missing


def _collect_spend_ledger_period(
    start: date,
    end: date,
    *,
    ledger_factory: Callable[[], Any] | None = None,
) -> tuple[dict[str, float] | None, dict[str, str] | None, list[dict[str, str]]]:
    """Read settled/reserved USD entries from spend_ledger inside [start, end] BKK."""
    missing: list[dict[str, str]] = []
    factory = ledger_factory or open_spend_ledger
    try:
        ledger = factory()
        # Avoid silently treating an empty in-memory fallback as live zero spend.
        if ledger_factory is None and not os.environ.get("ORG_DB_URL", "").strip():
            default_sqlite = ROOT / "state" / "spend_ledger.sqlite3"
            if not default_sqlite.is_file():
                missing.append({"source": "spend_ledger", "reason": "no_db_configured"})
                return None, None, missing
            ledger = open_spend_ledger(default_sqlite)
        with ledger._read_conn() as conn:
            rows = conn.execute(
                "SELECT provider, reserved_amount, settled_amount, status, created_at FROM spend_entries WHERE unit=?",
                ("usd",),
            ).fetchall()
    except Exception as exc:  # noqa: BLE001
        missing.append({"source": "spend_ledger", "reason": f"error_{type(exc).__name__.lower()}"})
        return None, None, missing

    by_prov: dict[str, float] = {}
    matched = 0
    for row in rows:
        status = str(row["status"] or "")
        if status == "released":
            continue
        ts_raw = row["created_at"]
        ts = credit_balance._parse_iso_dt(ts_raw)
        if ts is None:
            continue
        d_bkk = ts.astimezone(TH_TZ).date()
        if not (start <= d_bkk <= end):
            continue
        amt = _safe_float(
            row["settled_amount"] if (status == "settled" and row["settled_amount"] is not None) else row["reserved_amount"]
        )
        if amt is None:
            continue
        prov = str(row["provider"] or "other").strip().lower()
        by_prov[prov] = round(by_prov.get(prov, 0.0) + amt, 4)
        matched += 1
    if matched == 0:
        missing.append({"source": "spend_ledger", "reason": "empty_for_period"})
        return None, {"note": "empty_for_period"}, missing
    return by_prov, {"note": f"{matched}_entries"}, missing


def _collect_spend_guard_period(
    start: date,
    end: date,
    *,
    data_root: Path | None = None,
) -> tuple[dict[str, float] | None, dict[str, float | None], list[dict[str, str]]]:
    """Read positive balance drops per provider inside [start, end] BKK plus latest balances."""
    missing: list[dict[str, str]] = []
    root = Path(data_root) if data_root is not None else Path(os.environ.get("ORG_ROOT") or ROOT)
    snap_path = root / "state" / "spend_guard" / "snapshots.jsonl"
    if not snap_path.is_file():
        missing.append({"source": "spend_guard", "reason": "snapshots_missing"})
        return None, {}, missing

    prev_bal: dict[str, float] = {}
    by_prov: dict[str, float] = {}
    latest_bal: dict[str, float | None] = {}
    saw_in_period = False
    try:
        with snap_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                ts = credit_balance._parse_iso_dt(rec.get("at"))
                if ts is None:
                    continue
                d_bkk = ts.astimezone(TH_TZ).date()
                for prov in ("openrouter", "fal"):
                    info = rec.get(prov)
                    if not isinstance(info, dict) or info.get("ok") is not True:
                        continue
                    bal = _safe_float(info.get("balance"))
                    if bal is None:
                        continue
                    latest_bal[prov] = round(bal, 4)
                    if start <= d_bkk <= end:
                        saw_in_period = True
                        if prov in prev_bal:
                            delta = prev_bal[prov] - bal
                            if delta > 0:
                                by_prov[prov] = round(by_prov.get(prov, 0.0) + delta, 4)
                    prev_bal[prov] = bal
    except OSError:
        missing.append({"source": "spend_guard", "reason": "snapshots_unreadable"})
        return None, {}, missing

    if not saw_in_period:
        missing.append({"source": "spend_guard", "reason": "no_snapshots_for_period"})
        return None, latest_bal, missing
    return by_prov, latest_bal, missing


def _collect_credit_ledger_period(
    start: date,
    end: date,
    *,
    ledger_path: Path | None = None,
) -> tuple[dict[tuple[str, str], float] | None, list[dict[str, str]]]:
    """Read off-cash credit spend grouped by (engine, unit) for [start, end] BKK."""
    missing: list[dict[str, str]] = []
    target = Path(ledger_path) if ledger_path is not None else credit_ledger.LEDGER
    if not target.is_file():
        missing.append({"source": "credit_ledger", "reason": "ledger_missing"})
        return None, missing
    try:
        rows = credit_ledger.read_rows(target)
    except (OSError, SystemExit, ValueError):
        missing.append({"source": "credit_ledger", "reason": "ledger_unreadable"})
        return None, missing

    grouped: dict[tuple[str, str], float] = {}
    matched = 0
    for r in rows:
        ts = credit_balance._parse_iso_dt(r.get("ts"))
        if ts is None:
            continue
        d_bkk = ts.astimezone(TH_TZ).date()
        if not (start <= d_bkk <= end):
            continue
        amt = _safe_float(r.get("amount"))
        if amt is None:
            continue
        key = (str(r.get("engine") or "unknown"), str(r.get("unit") or "credits"))
        grouped[key] = round(grouped.get(key, 0.0) + amt, 4)
        matched += 1
    if matched == 0:
        missing.append({"source": "credit_ledger", "reason": "empty_for_period"})
        return None, missing
    return grouped, missing


def _collect_credit_snapshot(
    *,
    data_root: Path | None = None,
    now_utc: datetime | None = None,
    snapshot_fn: Callable[[], Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    try:
        if snapshot_fn is not None:
            snap = dict(snapshot_fn())
        else:
            snap = dict(credit_balance.build_snapshot(data_root=data_root, now=now_utc))
    except Exception as exc:  # noqa: BLE001
        missing.append({"source": "credit_balance", "reason": f"error_{type(exc).__name__.lower()}"})
        return None, missing
    return snap, missing


def _collect_sponsor_deals(
    start: date,
    end: date,
    *,
    sponsor_fn: Callable[[date, date], Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Read sponsor revenue strictly from PAID_RECOGNIZED rows (Job 3 table may not exist yet)."""
    missing: list[dict[str, str]] = []
    if sponsor_fn is not None:
        try:
            data = dict(sponsor_fn(start, end))
            return data, missing
        except Exception as exc:  # noqa: BLE001
            missing.append({"source": "sponsor_deals", "reason": f"error_{type(exc).__name__.lower()}"})
            return None, missing

    if not os.environ.get("ORG_DB_URL", "").strip():
        missing.append({"source": "sponsor_deals", "reason": "no_db_configured"})
        return None, missing
    try:
        from lib import db  # noqa: PLC0415

        with db.get_conn(readonly=True) as conn:
            paid_rows = conn.execute(
                """
                SELECT quote_no, sponsor_label, receipt_no, quoted_amount, confirmed_amount,
                       wht_amount, quoted_currency, paid_at
                FROM public.sponsor_deals
                WHERE status = 'PAID_RECOGNIZED'
                  AND (paid_at AT TIME ZONE 'Asia/Bangkok')::date BETWEEN %s AND %s
                ORDER BY paid_at, quote_no
                """,
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            ar_rows = conn.execute(
                """
                SELECT quote_no, sponsor_label, status, quoted_amount, quoted_currency
                FROM public.sponsor_deals
                WHERE status IN ('QUOTED_UNPAID', 'PROOF_RECEIVED')
                ORDER BY quote_no
                """
            ).fetchall()
    except Exception:  # noqa: BLE001 -- table not applied yet until Job 3 go-live
        missing.append({"source": "sponsor_deals", "reason": "table_unavailable"})
        return None, missing
    return {"paid": [dict(r) for r in paid_rows], "ar": [dict(r) for r in ar_rows]}, missing


def _fixed_subs_for_period(meta: Mapping[str, Any], start: date, end: date) -> tuple[list[dict[str, Any]] | None, list[dict[str, str]]]:
    missing: list[dict[str, str]] = []
    collected: list[dict[str, Any]] = []
    for y, m in layout.months_in_range(start, end):
        key = f"fixed_subscriptions_{y:04d}_{m:02d}"
        rows = meta.get(key)
        if not isinstance(rows, list) or not rows:
            missing.append({"source": key, "reason": "missing_in_private_meta"})
            continue
        for item in rows:
            if isinstance(item, Mapping):
                collected.append({
                    "month": f"{y:04d}-{m:02d}",
                    "vendor": str(item.get("vendor") or ""),
                    "orig": str(item.get("orig") or ""),
                    "usd": _safe_float(item.get("usd")),
                    "thb": _safe_float(item.get("thb")),
                    "billing_day": item.get("billing_day"),
                })
    if not collected:
        return None, missing
    return collected, missing


def _pick_variable_api_spend(
    sg_spend: Mapping[str, float] | None,
    ledger_spend: Mapping[str, float] | None,
) -> tuple[dict[str, float] | None, float | None]:
    """Merge provider spend preferring spend_guard snapshots for openrouter/fal, spend_ledger for others."""
    if sg_spend is None and ledger_spend is None:
        return None, None
    merged: dict[str, float] = {}
    if ledger_spend:
        for prov, amt in ledger_spend.items():
            merged[prov] = round(amt, 4)
    if sg_spend:
        for prov, amt in sg_spend.items():
            merged[prov] = round(amt, 4)
    total = round(sum(merged.values()), 4) if merged else None
    return (merged if merged else None), total


def collect_cfo_data(
    cadence: str,
    period_key: str,
    meta: Mapping[str, Any],
    *,
    is_backfill: bool = False,
    now_utc: datetime | None = None,
    data_root: Path | None = None,
    broker_fn: Callable[..., Mapping[str, Any]] | None = None,
    ledger_factory: Callable[[], Any] | None = None,
    credit_ledger_path: Path | None = None,
    credit_snapshot_fn: Callable[[], Mapping[str, Any]] | None = None,
    sponsor_fn: Callable[[date, date], Mapping[str, Any]] | None = None,
    api_only: bool = True,
) -> dict[str, Any]:
    start, end = layout.period_bounds(cadence, period_key)
    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    policy = meta.get("policy") or {}
    fx = _safe_float(policy.get("default_fx_thb_per_usd"))

    missing: list[dict[str, str]] = []
    brokers, m_br = _collect_brokers(start, end, api_only=api_only, broker_fn=broker_fn)
    missing.extend(m_br)

    # For daily PDF MTD column only (never included in daily LINE summary!).
    mtd_brokers: dict[str, dict[str, Any]] | None = None
    if cadence == "daily":
        m_start = date(start.year, start.month, 1)
        if m_start == start:
            mtd_brokers = brokers
        else:
            mtd_brokers, _ = _collect_brokers(m_start, end, api_only=api_only, broker_fn=broker_fn)

    ledger_spend, ledger_meta, m_led = _collect_spend_ledger_period(start, end, ledger_factory=ledger_factory)
    missing.extend(m_led)

    sg_spend, sg_balances, m_sg = _collect_spend_guard_period(start, end, data_root=data_root)
    missing.extend(m_sg)

    credit_usage, m_cl = _collect_credit_ledger_period(start, end, ledger_path=credit_ledger_path)
    missing.extend(m_cl)

    credit_snap, m_cb = _collect_credit_snapshot(data_root=data_root, now_utc=eff_now, snapshot_fn=credit_snapshot_fn)
    missing.extend(m_cb)

    sponsors, m_sp = _collect_sponsor_deals(start, end, sponsor_fn=sponsor_fn)
    missing.extend(m_sp)

    fixed_subs: list[dict[str, Any]] | None = None
    if cadence in ("monthly", "quarterly", "annual"):
        fixed_subs, m_fx = _fixed_subs_for_period(meta, start, end)
        missing.extend(m_fx)

    var_by_prov, var_total_usd = _pick_variable_api_spend(sg_spend, ledger_spend)

    # Strict broker totals (never partial sum as total).
    xm = brokers["xm"]
    ex = brokers["exness"]
    total_gross = _sum_strict([xm["gross_usd"], ex["gross_usd"]])
    total_rebate = _sum_strict([xm["rebate_usd"], ex["rebate_usd"]])
    total_net = _sum_strict([xm["net_usd"], ex["net_usd"]])

    fixed_total_usd: float | None = None
    fixed_total_thb: float | None = None
    if fixed_subs is not None:
        fixed_total_usd = _sum_strict([r.get("usd") for r in fixed_subs])
        fixed_total_thb = _sum_strict([r.get("thb") for r in fixed_subs])

    all_cash_usd: float | None = None
    if cadence == "daily" or cadence == "weekly":
        all_cash_usd = var_total_usd
    else:
        all_cash_usd = _sum_strict([fixed_total_usd, var_total_usd])

    sponsor_paid_thb: float | None = None
    sponsor_ar_thb: float | None = None
    if sponsors is not None:
        paid_list = sponsors.get("paid") or []
        ar_list = sponsors.get("ar") or []
        paid_vals: list[float | None] = []
        for r in paid_list:
            amt = _safe_float(r.get("confirmed_amount"))
            cur = str(r.get("quoted_currency") or "THB").upper()
            if amt is None:
                paid_vals.append(None)
            elif cur == "THB":
                paid_vals.append(amt)
            elif fx is not None:
                paid_vals.append(round(amt * fx, 2))
            else:
                paid_vals.append(None)
        sponsor_paid_thb = 0.0 if not paid_list else _sum_strict(paid_vals)
        ar_vals: list[float | None] = []
        for r in ar_list:
            amt = _safe_float(r.get("quoted_amount"))
            cur = str(r.get("quoted_currency") or "THB").upper()
            if amt is None:
                ar_vals.append(None)
            elif cur == "THB":
                ar_vals.append(amt)
            elif fx is not None:
                ar_vals.append(round(amt * fx, 2))
            else:
                ar_vals.append(None)
        sponsor_ar_thb = 0.0 if not ar_list else _sum_strict(ar_vals)

    return {
        "cadence": cadence,
        "period_key": period_key,
        "start_date": start,
        "end_date": end,
        "period_label": layout.thai_period_label(cadence, period_key),
        "is_backfill": bool(is_backfill),
        "generated_at": eff_now.astimezone(TH_TZ).strftime("%Y-%m-%d %H:%M TH"),
        "fx_rate": fx,
        "brokers": brokers,
        "mtd_brokers": mtd_brokers,
        "total_gross_usd": total_gross,
        "total_rebate_usd": total_rebate,
        "total_net_usd": total_net,
        "sponsors": sponsors,
        "sponsor_paid_thb": sponsor_paid_thb,
        "sponsor_ar_thb": sponsor_ar_thb,
        "fixed_subs": fixed_subs,
        "fixed_total_usd": fixed_total_usd,
        "fixed_total_thb": fixed_total_thb,
        "variable_api_by_prov": var_by_prov,
        "variable_api_total_usd": var_total_usd,
        "all_cash_usd": all_cash_usd,
        "spend_ledger_meta": ledger_meta,
        "spend_guard_balances": sg_balances,
        "credit_usage": credit_usage,
        "credit_snap": credit_snap,
        "missing_inputs": missing,
    }


def _balances_from_snap(d: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    snap = d.get("credit_snap") or {}
    out: dict[str, dict[str, Any]] = {}
    for row in list(snap.get("api_rows") or []) + list(snap.get("sub_rows") or []):
        if isinstance(row, Mapping) and row.get("id"):
            out[str(row["id"])] = dict(row)
    return out


def _build_credit_rows_html(d: Mapping[str, Any]) -> str:
    bal_map = _balances_from_snap(d)
    usage = d.get("credit_usage") or {}
    specs = (
        ("fal", "fal.ai (Prepaid)", "usd", "flow/api"),
        ("openrouter", "OpenRouter", "usd", "usage"),
        ("google_free", "Google Free (FIFO)", "usd", "credit"),
        ("flow", "Google Flow", "credits", "+50/วัน"),
        ("colab", "Colab CU", "cu", "monthly cap"),
        ("elevenlabs", "ElevenLabs", "chars", "monthly quota"),
    )
    rows_html: list[str] = []
    for key, label, unit, reset_txt in specs:
        rec = bal_map.get(key) or {}
        val = _safe_float(rec.get("value"))
        if val is None:
            rem_s = layout.NO_DATA_LABEL
        elif unit == "usd":
            rem_s = layout.fmt_usd(val, sign_dollar=True)
        elif unit == "credits":
            rem_s = f"{val:,.0f} cr"
        elif unit == "cu":
            rem_s = f"{val:,.2f} CU"
        else:
            rem_s = f"{val:,.0f} {unit}"

        used_val: float | None = None
        if usage:
            matches = [v for (eng, _u), v in usage.items() if eng.lower().startswith(key.split("_")[0])]
            used_val = round(sum(matches), 4) if matches else None
        if used_val is None:
            used_s = layout.NO_DATA_LABEL
        elif unit == "usd":
            used_s = layout.fmt_usd(used_val, sign_dollar=True)
        else:
            used_s = f"{used_val:,.2f} {unit}"
        rows_html.append(
            f'<tr><td>{layout.esc(label)}</td>'
            f'<td class="r">{layout.esc(used_s)}</td>'
            f'<td class="r">{layout.esc(rem_s)}</td>'
            f'<td>{layout.esc(reset_txt)}</td></tr>'
        )
    return "".join(rows_html)


def _broker_display_rows(d: Mapping[str, Any], meta: Mapping[str, Any], *, include_mtd: bool) -> str:
    policy = meta.get("policy") or {}
    ex_label = str(policy.get("exness_manual_rebate_label") or "ก่อนหักรีเบตที่จ่ายเอง")
    miss_label = str(policy.get("missing_rebate_label") or layout.NO_DATA_LABEL)
    mtd = d.get("mtd_brokers") or {}
    parts: list[str] = []
    for br, title, note_ref, note in (
        ("xm", "XM Partner", "1", "EET server clock"),
        ("exness", "Exness Partner", "2", f"UTC clock · {ex_label}"),
    ):
        rec = d["brokers"][br]
        g_s = layout.fmt_usd(rec["gross_usd"])
        r_s = layout.fmt_usd(rec["rebate_usd"], paren=True) if rec["rebate_usd"] is not None else miss_label
        n_s = layout.fmt_usd(rec["net_usd"])
        if include_mtd:
            mtd_rec = mtd.get(br) or {}
            m_s = layout.fmt_usd(_safe_float(mtd_rec.get("gross_usd")))
            parts.append(
                f'<tr><td class="indent-1"><b>{layout.esc(title)}</b><div class="muted">{layout.esc(note)}</div></td>'
                f'<td class="c">{note_ref}</td>'
                f'<td class="r">{layout.esc(g_s)}</td>'
                f'<td class="r deduct">{layout.esc(r_s)}</td>'
                f'<td class="r"><b>{layout.esc(n_s)}</b></td>'
                f'<td class="r">{layout.esc(m_s)}</td></tr>'
            )
        else:
            fx = d.get("fx_rate")
            g_thb = (rec["gross_usd"] * fx) if (rec["gross_usd"] is not None and fx is not None) else None
            r_thb = (rec["rebate_usd"] * fx) if (rec["rebate_usd"] is not None and fx is not None) else None
            parts.append(
                f'<tr><td class="indent-1">รายได้ค่าคอมมิชชั่น IB — {layout.esc(title)} ({layout.esc(note)})</td>'
                f'<td class="c">{note_ref}</td>'
                f'<td class="r">{layout.esc(g_s)}</td>'
                f'<td class="r">{layout.esc(layout.fmt_thb(g_thb))}</td></tr>'
                f'<tr><td class="indent-2 deduct">หัก: รีเบตจ่ายคืนลูกค้าตามจริง — {layout.esc(title)}</td>'
                f'<td class="c">{note_ref}</td>'
                f'<td class="r deduct">{layout.esc(r_s)}</td>'
                f'<td class="r deduct">{layout.esc(layout.fmt_thb(r_thb, paren=True) if r_thb is not None else miss_label)}</td></tr>'
            )
    return "".join(parts)


def _sponsor_rows_html(d: Mapping[str, Any]) -> str:
    sp = d.get("sponsors")
    if sp is None:
        return (
            '<tr><td colspan="6" class="muted">'
            f'ข้อมูลสปอนเซอร์: {layout.NO_DATA_LABEL} (รอตาราง sponsor_deals / Job 3)'
            '</td></tr>'
        )
    out: list[str] = []
    for r in sp.get("paid") or []:
        cur = str(r.get("quoted_currency") or "THB").upper()
        amt = _safe_float(r.get("confirmed_amount"))
        wht = _safe_float(r.get("wht_amount"))
        disp = f"{amt:,.2f} {cur}" if amt is not None else layout.NO_DATA_LABEL
        note = f"WHT {wht:,.2f}" if (wht is not None and wht > 0) else "ชำระแล้ว"
        out.append(
            f'<tr><td>{layout.esc(r.get("quote_no"))}</td>'
            f'<td>{layout.esc(r.get("sponsor_label"))}</td>'
            f'<td class="c">{layout.esc(note)}</td>'
            f'<td class="c">{layout.esc(r.get("receipt_no"))}</td>'
            f'<td class="r">—</td>'
            f'<td class="r"><b>{layout.esc(disp)}</b></td></tr>'
        )
    for r in sp.get("ar") or []:
        cur = str(r.get("quoted_currency") or "THB").upper()
        amt = _safe_float(r.get("quoted_amount"))
        disp = f"{amt:,.2f} {cur}" if amt is not None else layout.NO_DATA_LABEL
        out.append(
            f'<tr><td>{layout.esc(r.get("quote_no"))}</td>'
            f'<td>{layout.esc(r.get("sponsor_label"))}</td>'
            f'<td class="c">{layout.esc(r.get("status"))}</td>'
            f'<td class="c">—</td>'
            f'<td class="r">{layout.esc(disp)}</td>'
            f'<td class="r">{layout.esc("0.00")}</td></tr>'
        )
    if not out:
        return '<tr><td colspan="6" class="muted">ไม่มีรายการสปอนเซอร์ในช่วงเวลานี้</td></tr>'
    return "".join(out)


def _variable_api_rows_html(d: Mapping[str, Any], fx: float | None, *, four_col: bool) -> str:
    var_map = d.get("variable_api_by_prov")
    if var_map is None:
        span = 4 if four_col else 5
        return f'<tr><td colspan="{span}" class="muted">ค่าใช้จ่าย API ผันแปร: {layout.NO_DATA_LABEL}</td></tr>'
    bal_map = d.get("spend_guard_balances") or {}
    out: list[str] = []
    for prov in sorted(var_map.keys()):
        usd = var_map[prov]
        thb = (usd * fx) if fx is not None else None
        if four_col:
            out.append(
                f'<tr><td class="indent-2">{layout.esc(prov)}</td>'
                f'<td class="c">5</td>'
                f'<td class="r deduct">{layout.esc(layout.fmt_usd(usd, decimals=4, paren=True))}</td>'
                f'<td class="r deduct">{layout.esc(layout.fmt_thb(thb, paren=True))}</td></tr>'
            )
        else:
            bal = bal_map.get(prov)
            out.append(
                f'<tr><td class="indent-1">{layout.esc(prov)}</td>'
                f'<td class="r deduct">{layout.esc(layout.fmt_usd(usd, decimals=4, paren=True))}</td>'
                f'<td class="r deduct">{layout.esc(layout.fmt_thb(thb, paren=True))}</td>'
                f'<td class="r">{layout.esc(layout.fmt_usd(bal, sign_dollar=True))}</td>'
                f'<td>spend_guard / spend_ledger</td></tr>'
            )
    return "".join(out)


def render_cfo_html(d: Mapping[str, Any], meta: Mapping[str, Any], filename: str) -> str:
    """Render ISO A4 v2.0 Thai CPA HTML for all 5 CFO cadences."""
    company = meta.get("company") or {}
    policy = meta.get("policy") or {}
    fr = meta.get("fonts_and_render") or {}
    font_path_raw = fr.get("thai_font_ttf")
    font_b64 = layout.font_to_base64(Path(font_path_raw)) if font_path_raw else ""
    css = layout.base_cpa_css(font_b64, margins_mm=fr.get("margins_mm"))

    co_line = f"{company.get('name_th', 'Company')} ({company.get('name_en', 'CO., LTD.')})"
    reg_id = str(company.get("reg_id") or "")
    office = str(company.get("office_label") or "Finance Office")
    fx = d.get("fx_rate")
    fx_txt = f"{fx:,.4f} บาท/USD" if fx is not None else layout.NO_DATA_LABEL
    cadence = str(d["cadence"])
    period_key = str(d["period_key"])
    badge = f"CFO-{cadence.upper()}-{period_key}" + (" · [BACKFILL]" if d.get("is_backfill") else "")
    warn = bool(d.get("is_backfill") or d.get("missing_inputs"))
    meta_line = f"ทะเบียนนิติบุคคล {reg_id} · เกณฑ์เงินสดและใบเสร็จรับเงิน · อัตราอ้างอิง {fx_txt}"

    if cadence == "daily":
        title = "รายงานสรุปการเงินประจำวัน (DAILY FINANCIAL STATEMENT)"
        header = layout.render_cpa_header(co_line, title, f"สำหรับวันที่ {d['period_label']}", meta_line)
        meta_bar = layout.render_meta_bar(f"หน่วยงาน: {office} · มาตรฐานกระดาษ A4", badge, warn=warn)
        mtd = d.get("mtd_brokers") or {}
        mtd_gross = _sum_strict([_safe_float((mtd.get("xm") or {}).get("gross_usd")), _safe_float((mtd.get("exness") or {}).get("gross_usd"))]) if mtd else None
        body = (
            '<table class="acct"><thead><tr>'
            '<th style="width:42%;">รายได้ค่าคอมมิชชั่นโบรกเกอร์ (IB Revenue)</th>'
            '<th class="c" style="width:8%;">หมายเหตุ</th>'
            '<th class="r" style="width:12%;">Gross (USD)</th>'
            '<th class="r" style="width:13%;">หัก: รีเบตจริง</th>'
            '<th class="r" style="width:12%;">สุทธิ (USD)</th>'
            '<th class="r" style="width:13%;">สะสม MTD</th>'
            '</tr></thead><tbody>'
            f'{_broker_display_rows(d, meta, include_mtd=True)}'
            '<tr class="subtotal"><td colspan="2">รวมรายได้โบรกเกอร์ประจำวัน</td>'
            f'<td class="r">{layout.esc(layout.fmt_usd(d["total_gross_usd"]))}</td>'
            f'<td class="r deduct">{layout.esc(layout.fmt_usd(d["total_rebate_usd"], paren=True))}</td>'
            f'<td class="r">{layout.esc(layout.fmt_usd(d["total_net_usd"]))}</td>'
            f'<td class="r">{layout.esc(layout.fmt_usd(mtd_gross))}</td></tr>'
            '</tbody></table>'
            '<table class="acct"><thead><tr>'
            '<th style="width:15%;">สปอนเซอร์ (QT)</th>'
            '<th style="width:31%;">ลูกค้า / งาน (QT + สลิป + REC)</th>'
            '<th class="c" style="width:18%;">สถานะ</th>'
            '<th class="c" style="width:12%;">เลขที่ REC</th>'
            '<th class="r" style="width:12%;">ลูกหนี้ AR (฿)</th>'
            '<th class="r" style="width:12%;">รับรู้รายได้ (฿)</th>'
            '</tr></thead><tbody>'
            f'{_sponsor_rows_html(d)}'
            '<tr class="subtotal"><td colspan="4">รวมรายได้สปอนเซอร์ที่รับรู้ตามใบเสร็จ</td>'
            f'<td class="r">{layout.esc(layout.fmt_thb(d["sponsor_ar_thb"]))}</td>'
            f'<td class="r">{layout.esc(layout.fmt_thb(d["sponsor_paid_thb"]))}</td></tr>'
            '</tbody></table>'
            '<table class="acct"><thead><tr>'
            '<th style="width:27%;">ค่าใช้จ่าย API เงินสดจริง</th>'
            '<th class="r" style="width:14%;">จ่ายวันนี้ (USD)</th>'
            '<th class="r" style="width:14%;">ประมาณ (THB)</th>'
            '<th class="r" style="width:17%;">คงเหลือล่าสุด</th>'
            '<th style="width:28%;">แหล่งข้อมูล</th>'
            '</tr></thead><tbody>'
            f'{_variable_api_rows_html(d, fx, four_col=False)}'
            '<tr class="net-total"><td>รวมค่าใช้จ่าย API เงินสดจริงประจำวัน</td>'
            f'<td class="r deduct">{layout.esc(layout.fmt_usd(d["variable_api_total_usd"], decimals=4, paren=True, sign_dollar=True))}</td>'
            f'<td class="r deduct">{layout.esc(layout.fmt_thb((d["variable_api_total_usd"] * fx) if (d["variable_api_total_usd"] is not None and fx is not None) else None, paren=True))}</td>'
            '<td></td><td>ข้อมูลจริงเท่านั้น</td></tr>'
            '</tbody></table>'
            '<table class="acct"><thead><tr>'
            '<th style="width:34%;">ทะเบียนเครดิตฟรี & โควตาแพ็กเกจ (Off-Cash)</th>'
            '<th class="r" style="width:19%;">ใช้ประจำวัน</th>'
            '<th class="r" style="width:18%;">คงเหลือ</th>'
            '<th style="width:29%;">รอบรีเซ็ต</th>'
            f'</tr></thead><tbody>{_build_credit_rows_html(d)}</tbody></table>'
        )
        page1 = layout.render_cpa_page(header, meta_bar, body, f"Archive: {filename} · ISO A4 Standard", f"Generated: {d['generated_at']} · Page 1 / 1")
        return layout.render_cpa_document(badge, [page1], css)

    # Weekly / Monthly / Quarterly / Annual -> 2-page formal Income Statement + Notes & Sign-Off.
    title_map = {
        "weekly": "สรุปการเงินประจำสัปดาห์ (WEEKLY FINANCIAL STATEMENT)",
        "monthly": "งบกำไรขาดทุนและสรุปฐานะการเงินประจำเดือน (STATEMENT OF INCOME)",
        "quarterly": "งบกำไรขาดทุนและสรุปฐานะการเงินประจำไตรมาส (QUARTERLY STATEMENT OF INCOME)",
        "annual": "งบกำไรขาดทุนและสรุปฐานะการเงินประจำปี (ANNUAL STATEMENT OF INCOME)",
    }
    header1 = layout.render_cpa_header(co_line, title_map[cadence], f"สำหรับงวด {d['period_label']}", meta_line)
    meta_bar1 = layout.render_meta_bar(f"หน่วยงาน: {office} · มาตรฐานกระดาษ A4", badge, warn=warn)

    fixed_rows_html = ""
    if cadence in ("monthly", "quarterly", "annual"):
        fsubs = d.get("fixed_subs")
        if fsubs is None:
            fixed_rows_html = f'<tr><td colspan="4" class="muted">ค่าแพ็กเกจคงที่: {layout.NO_DATA_LABEL}</td></tr>'
        else:
            fixed_rows_html = "".join(
                f'<tr><td class="indent-2">{layout.esc(r["vendor"])} <span class="muted">({layout.esc(r["month"])} · {layout.esc(r["orig"])})</span></td>'
                '<td class="c">4</td>'
                f'<td class="r deduct">{layout.esc(layout.fmt_usd(r["usd"], paren=True))}</td>'
                f'<td class="r deduct">{layout.esc(layout.fmt_thb(r["thb"], paren=True))}</td></tr>'
                for r in fsubs
            )
    sponsor_thb = d.get("sponsor_paid_thb")
    sponsor_usd = (sponsor_thb / fx) if (sponsor_thb is not None and fx is not None and fx > 0) else None
    tot_gross_usd = _sum_strict([d["total_gross_usd"], sponsor_usd])
    tot_gross_thb = (tot_gross_usd * fx) if (tot_gross_usd is not None and fx is not None) else None
    cash_usd = d.get("all_cash_usd")
    cash_thb = (cash_usd * fx) if (cash_usd is not None and fx is not None) else None
    tot_net_rev_usd = _sum_strict([d["total_net_usd"], sponsor_usd])
    net_before_split = (tot_net_rev_usd - cash_usd) if (tot_net_rev_usd is not None and cash_usd is not None) else None

    split_name = str(policy.get("xm_partner_split_name") or "Partner Split")
    split_ratio = _safe_float(policy.get("xm_partner_split_ratio"))
    cap_usd = _safe_float(policy.get("xm_expense_deduction_cap_usd"))
    xm_net = d["brokers"]["xm"]["net_usd"]
    partner_ded_usd: float | None = None
    if xm_net is not None and cash_usd is not None and split_ratio is not None:
        ded_exp = min(cash_usd, cap_usd) if cap_usd is not None else cash_usd
        partner_ded_usd = round(max(0.0, xm_net - ded_exp) * split_ratio, 2)
    before_tax_usd = (net_before_split - partner_ded_usd) if (net_before_split is not None and partner_ded_usd is not None) else None
    tax_rate = _safe_float(policy.get("sme_tax_reserve_rate"))
    tax_usd = round(max(0.0, before_tax_usd) * tax_rate, 2) if (before_tax_usd is not None and tax_rate is not None) else None
    after_tax_usd = round(before_tax_usd - tax_usd, 2) if (before_tax_usd is not None and tax_usd is not None) else None

    fixed_section = ""
    if cadence in ("monthly", "quarterly", "annual"):
        fixed_section = (
            '<tr class="sub-grp"><td colspan="4">ก. ค่าแพ็กเกจ Subscription และโครงสร้างพื้นฐานคงที่</td></tr>'
            f'{fixed_rows_html}'
            '<tr class="subtotal"><td class="indent-1">รวมค่าใช้จ่ายคงที่</td><td class="c">4</td>'
            f'<td class="r deduct">{layout.esc(layout.fmt_usd(d["fixed_total_usd"], paren=True))}</td>'
            f'<td class="r deduct">{layout.esc(layout.fmt_thb(d["fixed_total_thb"], paren=True))}</td></tr>'
        )
    body1 = (
        '<table class="acct"><thead><tr>'
        '<th style="width:62%;">รายการ (Description)</th>'
        '<th class="c" style="width:10%;">หมายเหตุ</th>'
        '<th class="r" style="width:14%;">ดอลลาร์ (USD)</th>'
        '<th class="r" style="width:14%;">บาท (THB)</th>'
        '</tr></thead><tbody>'
        '<tr class="grp-row"><td colspan="4">รายได้ (REVENUE)</td></tr>'
        f'{_broker_display_rows(d, meta, include_mtd=False)}'
        '<tr><td class="indent-1">รายได้ค่าสปอนเซอร์รับชำระและออกใบเสร็จแล้ว (QT + สลิป + REC)</td>'
        '<td class="c">3</td>'
        f'<td class="r">{layout.esc(layout.fmt_usd(sponsor_usd))}</td>'
        f'<td class="r">{layout.esc(layout.fmt_thb(sponsor_thb))}</td></tr>'
        '<tr class="subtotal"><td>รวมรายได้ก่อนหักรีเบตจริง (Total Gross Revenue)</td><td class="c">1–3</td>'
        f'<td class="r">{layout.esc(layout.fmt_usd(tot_gross_usd))}</td>'
        f'<td class="r">{layout.esc(layout.fmt_thb(tot_gross_thb))}</td></tr>'
        '<tr class="grp-row"><td colspan="4">หัก: ค่าใช้จ่ายดำเนินงานเงินสดจริง (OPERATING EXPENSES — REAL CASH)</td></tr>'
        f'{fixed_section}'
        '<tr class="sub-grp"><td colspan="4">ข. ค่าใช้จ่าย API ผันแปร (Pay-Per-Use)</td></tr>'
        f'{_variable_api_rows_html(d, fx, four_col=True)}'
        '<tr class="subtotal"><td class="indent-1">รวมค่าใช้จ่าย API ผันแปร</td><td class="c">5</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_usd(d["variable_api_total_usd"], paren=True))}</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_thb((d["variable_api_total_usd"] * fx) if (d["variable_api_total_usd"] is not None and fx is not None) else None, paren=True))}</td></tr>'
        '<tr class="subtotal"><td>รวมค่าใช้จ่ายเงินสดจริงทั้งหมด</td><td class="c">4–5</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_usd(cash_usd, paren=True))}</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_thb(cash_thb, paren=True))}</td></tr>'
        '<tr class="grp-row"><td colspan="4">การจัดสรรส่วนแบ่งพาร์ทเนอร์และกำไรสุทธิ</td></tr>'
        f'<tr><td class="indent-1 deduct">หัก: ส่วนแบ่งพาร์ทเนอร์ — {layout.esc(split_name)}</td><td class="c">6</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_usd(partner_ded_usd, paren=True))}</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_thb((partner_ded_usd * fx) if (partner_ded_usd is not None and fx is not None) else None, paren=True))}</td></tr>'
        '<tr class="subtotal"><td>กำไรสุทธิก่อนภาษีเงินได้</td><td class="c">6</td>'
        f'<td class="r">{layout.esc(layout.fmt_usd(before_tax_usd))}</td>'
        f'<td class="r">{layout.esc(layout.fmt_thb((before_tax_usd * fx) if (before_tax_usd is not None and fx is not None) else None))}</td></tr>'
        '<tr><td class="indent-1 deduct">หัก: สำรองภาษีเงินได้นิติบุคคลประมาณการ</td><td class="c">6</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_usd(tax_usd, paren=True))}</td>'
        f'<td class="r deduct">{layout.esc(layout.fmt_thb((tax_usd * fx) if (tax_usd is not None and fx is not None) else None, paren=True))}</td></tr>'
        '<tr class="net-total"><td>กำไรสุทธิหลังหักภาษีประมาณการ</td><td class="c">—</td>'
        f'<td class="r">{layout.esc(layout.fmt_usd(after_tax_usd))}</td>'
        f'<td class="r">{layout.esc(layout.fmt_thb((after_tax_usd * fx) if (after_tax_usd is not None and fx is not None) else None))}</td></tr>'
        '</tbody></table>'
    )
    page1 = layout.render_cpa_page(header1, meta_bar1, body1, "หมายเหตุประกอบงบการเงินหน้า 2 ถือเป็นส่วนหนึ่งของงบการเงินนี้ · ISO A4", f"Generated: {d['generated_at']} · Page 1 / 2")

    header2 = layout.render_cpa_header(co_line, "หมายเหตุประกอบงบการเงิน (NOTES TO FINANCIAL STATEMENTS)", f"สำหรับงวด {d['period_label']}", meta_line)
    missing_summary = (
        ", ".join(f"{m['source']} ({m['reason']})" for m in d["missing_inputs"])
        if d["missing_inputs"]
        else "ครบถ้วนทุกแหล่งข้อมูล"
    )
    sign_html = layout.render_sign_grid(
        str(company.get("prepared_by_title") or "ผู้จัดทำงบการเงิน (Prepared by)"),
        str(company.get("prepared_by_name") or office),
        str(company.get("approved_by_title") or "ผู้ตรวจสอบและอนุมัติงบ (Approved by)"),
        str(company.get("approved_by_name") or "Authorized Signatory"),
    )
    body2 = (
        '<div class="note-item"><b>หมายเหตุ 1 — XM Partner:</b> ดึงจาก XM Partner API/portal ตามเวลาเซิร์ฟเวอร์ EET ข้อมูลที่ขาดแสดงเป็น '
        f'{layout.NO_DATA_LABEL} เสมอ (ไม่ประมาณการเป็น 0)</div>'
        '<div class="note-item"><b>หมายเหตุ 2 — Exness Partner:</b> ดึงจาก Exness Partner API ตามเวลา UTC '
        f'({layout.esc(policy.get("exness_manual_rebate_label") or "ก่อนหักรีเบตที่จ่ายเอง")})</div>'
        '<div class="note-item"><b>หมายเหตุ 3 — สปอนเซอร์ 3 ขั้น:</b> รับรู้รายได้เฉพาะรายการที่มีครบ QT + สลิปโอนยืนยันแล้ว + REC '
        f'(สถานะ PAID_RECOGNIZED เท่านั้น)</div>'
        f'<div class="risk-box"><b>สถานะความครบถ้วนของแหล่งข้อมูล:</b> {layout.esc(missing_summary)}</div>'
        '<div class="sec-head">หมายเหตุ 7 — ทะเบียนเครดิตฟรีและโควตาแพ็กเกจ (Off-Cash)</div>'
        '<table class="acct"><thead><tr>'
        '<th style="width:34%;">ถังเครดิต / โควตา</th>'
        '<th class="r" style="width:19%;">ใช้ในงวด</th>'
        '<th class="r" style="width:18%;">คงเหลือ</th>'
        '<th style="width:29%;">รอบรีเซ็ต</th>'
        f'</tr></thead><tbody>{_build_credit_rows_html(d)}</tbody></table>'
        f'{sign_html}'
    )
    page2 = layout.render_cpa_page(header2, meta_bar1, body2, f"Archive: {filename} · ISO A4 Standard", f"Generated: {d['generated_at']} · Page 2 / 2")
    return layout.render_cpa_document(badge, [page1, page2], css)


def build_cfo_line_text(d: Mapping[str, Any], meta: Mapping[str, Any]) -> str | None:
    """Emit plain-text LINE summary ONLY for daily and weekly (locked golden template)."""
    cadence = str(d["cadence"])
    if cadence not in ("daily", "weekly"):
        return None
    company = meta.get("company") or {}
    policy = meta.get("policy") or {}
    fx = d.get("fx_rate")
    max_chars = int(policy.get("daily_line_max_chars") or 4500)
    fal_floor = _safe_float(policy.get("fal_floor_usd")) or 3.0
    office = str(company.get("office_label") or "Finance Office")
    start, end = d["start_date"], d["end_date"]

    if cadence == "daily":
        title = f"สรุปการเงินรายวัน ({layout.thai_short_date(start)})"
        span_word = "วันนี้"
    else:
        iso_w = f"W{str(d['period_key']).split('-W')[1]}"
        title = f"สรุปการเงินรายสัปดาห์ ({iso_w} · {start.day}–{layout.thai_short_date(end)})"
        span_word = "สัปดาห์นี้"

    tot_in_usd = d.get("total_net_usd")
    tot_in_thb = (tot_in_usd * fx) if (tot_in_usd is not None and fx is not None) else None
    tot_out_usd = d.get("variable_api_total_usd")
    tot_out_thb = (tot_out_usd * fx) if (tot_out_usd is not None and fx is not None) else None

    def _usd_thb_str(usd: float | None, thb: float | None) -> str:
        if usd is None:
            return layout.NO_DATA_LABEL
        if thb is None:
            return f"${usd:,.2f}"
        return f"${usd:,.2f} (~{thb:,.0f} ฿)"

    xm_net = d["brokers"]["xm"]["net_usd"]
    ex_net = d["brokers"]["exness"]["net_usd"]
    ex_label = str(policy.get("exness_manual_rebate_label") or "ก่อนหักรีเบตจ่ายเอง")
    sp_thb = d.get("sponsor_paid_thb")

    cash_items: list[str] = []
    var_map = d.get("variable_api_by_prov")
    if var_map:
        for prov in sorted(var_map.keys()):
            amt = var_map[prov]
            thb = (amt * fx) if fx is not None else None
            cash_items.append(f"{prov}: {_usd_thb_str(amt, thb)}")
    else:
        cash_items.append(f"API เงินสด: {layout.NO_DATA_LABEL}")

    bal_map = _balances_from_snap(d)
    credit_items: list[str] = []
    fal_bal = _safe_float((bal_map.get("fal") or {}).get("value"))
    flow_bal = _safe_float((bal_map.get("flow") or {}).get("value"))
    colab_bal = _safe_float((bal_map.get("colab") or {}).get("value"))
    credit_items.append(f"fal.ai: ${fal_bal:,.2f}" if fal_bal is not None else f"fal.ai: {layout.NO_DATA_LABEL}")
    credit_items.append(f"Flow: ~{flow_bal:,.0f} cr" if flow_bal is not None else f"Flow: {layout.NO_DATA_LABEL}")
    credit_items.append(f"Colab: {colab_bal:,.2f} CU" if colab_bal is not None else f"Colab: {layout.NO_DATA_LABEL}")
    if cadence == "weekly":
        plans = (d.get("credit_snap") or {}).get("plans") or {}
        parts = []
        for k, label in (("claude", "Claude"), ("agy", "AGY"), ("chatgpt", "Codex")):
            pct = _safe_float((plans.get(k) or {}).get("left_pct"))
            parts.append(f"{label} {pct:.0f}%" if pct is not None else f"{label} {layout.NO_DATA_LABEL}")
        credit_items.append(f"โควตา 3 Subs: {' · '.join(parts)}")

    alerts: list[str] = []
    if fal_bal is not None and fal_bal < fal_floor:
        alerts.append(f"fal.ai ใกล้พื้น ${fal_floor:,.2f}")
    if d.get("missing_inputs"):
        alerts.append(f"มีข้อมูลขาด {len(d['missing_inputs'])} แหล่ง")
    alerts.append("PDF เต็มอยู่ใน Drive แล้ว")

    return layout.format_line_summary(
        title=title,
        subtitle=office,
        top_totals=[
            f"รายรับรวม{span_word}: {_usd_thb_str(tot_in_usd, tot_in_thb)}",
            f"รายจ่ายรวม{span_word}: {_usd_thb_str(tot_out_usd, tot_out_thb)}",
        ],
        sections=[
            (
                f"รายรับ{span_word}",
                [
                    f"XM: {layout.fmt_usd(xm_net, sign_dollar=True)} (Net หลังรีเบตจริง)" if xm_net is not None else f"XM: {layout.NO_DATA_LABEL}",
                    f"Exness: {layout.fmt_usd(ex_net, sign_dollar=True)} ({ex_label})" if ex_net is not None else f"Exness: {layout.NO_DATA_LABEL}",
                    f"สปอนเซอร์รับจริง (REC): {sp_thb:,.0f} ฿" if sp_thb is not None else f"สปอนเซอร์รับจริง (REC): {layout.NO_DATA_LABEL}",
                ],
            ),
            (f"รายจ่ายเงินสด{span_word}", cash_items),
            ("เครดิตคงเหลือ (ไม่เสียเงินสดเพิ่ม)", credit_items),
        ],
        alerts=alerts,
        max_chars=max_chars,
    )


def generate_cfo_report(
    cadence: str,
    period_key: str,
    out_dir: Path,
    *,
    is_backfill: bool = False,
    allow_partial_gross: bool = False,
    private_meta_path: Path = DEFAULT_PRIVATE_META,
    render_png: bool = False,
    now_utc: datetime | None = None,
    data_root: Path | None = None,
    collector_fn: Callable[..., dict[str, Any]] | None = None,
    pdf_renderer: Callable[..., Path] | None = None,
    png_renderer: Callable[..., list[Path]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run CFO report pipeline returning (exit_code, contract_payload)."""
    if cadence not in layout.VALID_CADENCES:
        raise ValueError("invalid_cadence")
    if not layout.validate_period_key(cadence, period_key):
        raise ValueError("invalid_period_key")

    meta = layout.load_private_meta(private_meta_path)
    if collector_fn is not None:
        data = collector_fn(cadence, period_key, meta, is_backfill=is_backfill, now_utc=now_utc, data_root=data_root)
    else:
        data = collect_cfo_data(cadence, period_key, meta, is_backfill=is_backfill, now_utc=now_utc, data_root=data_root)

    xm_gross = data["brokers"]["xm"]["gross_usd"]
    ex_gross = data["brokers"]["exness"]["gross_usd"]
    if (xm_gross is None or ex_gross is None) and not allow_partial_gross:
        broker_missing = [
            m for m in data["missing_inputs"]
            if m.get("source") in ("broker_revenue", "xm_gross", "exness_gross")
        ]
        if not broker_missing:
            if xm_gross is None:
                broker_missing.append({"source": "xm_gross", "reason": "no_data"})
            if ex_gross is None:
                broker_missing.append({"source": "exness_gross", "reason": "no_data"})
        return 2, {
            "status": "waiting",
            "cadence": cadence,
            "period_key": period_key,
            "pdf_path": None,
            "missing_inputs": broker_missing,
            "line_text": None,
        }

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    filename = _default_filename(cadence, period_key, meta)
    stem = Path(filename).stem
    html_path = out / f"{stem}.html"
    pdf_path = out / filename
    html_content = render_cfo_html(data, meta, filename)
    html_path.write_text(html_content, encoding="utf-8")

    fr = meta.get("fonts_and_render") or {}
    eff_pdf = pdf_renderer or layout.render_html_to_pdf
    eff_pdf(html_path, pdf_path, chromium_bin=fr.get("chromium_bin"))
    md5_hex = layout.file_md5(pdf_path)

    png_paths: list[str] = []
    if render_png:
        dpi = int(fr.get("pdftoppm_dpi") or 180)
        eff_png = png_renderer or layout.rasterize_pdf_to_pngs
        png_paths = [str(p) for p in eff_png(pdf_path, out / f"{stem}_p", dpi=dpi)]

    line_text = build_cfo_line_text(data, meta)
    totals = {
        "gross_usd": data["total_gross_usd"],
        "rebate_usd": data["total_rebate_usd"],
        "net_usd": data["total_net_usd"],
        "sponsor_paid_thb": data["sponsor_paid_thb"],
        "fixed_cash_usd": data["fixed_total_usd"],
        "variable_api_usd": data["variable_api_total_usd"],
        "all_cash_usd": data["all_cash_usd"],
    }
    payload: dict[str, Any] = {
        "status": "ok",
        "cadence": cadence,
        "period_key": period_key,
        "filename": filename,
        "pdf_path": str(pdf_path),
        "md5": md5_hex,
        "is_backfill": bool(is_backfill),
        "totals": totals,
        "missing_inputs": data["missing_inputs"],
        "line_text": line_text,
    }
    if render_png:
        payload["png_paths"] = png_paths
    return 0, payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cadence", required=True, choices=layout.VALID_CADENCES)
    ap.add_argument("--period", required=True, help="Period key matching cadence")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--allow-partial-gross", action="store_true")
    ap.add_argument("--private-meta", type=Path, default=DEFAULT_PRIVATE_META)
    ap.add_argument("--render-png", action="store_true", help="Also rasterize PDF via pdftoppm -r <dpi>")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        rc, payload = generate_cfo_report(
            args.cadence,
            args.period,
            args.out_dir,
            is_backfill=args.backfill,
            allow_partial_gross=args.allow_partial_gross,
            private_meta_path=args.private_meta,
            render_png=args.render_png,
        )
    except (ValueError, layout.PrivateMetaError, layout.PdfRenderError, FileNotFoundError) as exc:
        err = {"status": "error", "error": str(exc)[:120]}
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 -- never leak private data
        print(json.dumps({"status": "error", "error": type(exc).__name__}), file=sys.stderr)
        return 1

    print(json.dumps(payload, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
