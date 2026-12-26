#!/usr/bin/env python3
"""Push the Usage Monitor snapshot (Spend + Tokens) to MoonieX-Console (IRON-RULES §54).

Mirrors tools/portfolio_push.py: Console has no Postgres driver and never reads
Agents-Core's files. Reads hub tables read-only (never issues DDL) plus
state/spend_guard/snapshots.jsonl, builds a strict v1 JSON payload matching
MoonieX-Console/src/usage/validate.js, and POSTs to:

    POST <url>/api/admin/usage/monitor   (Authorization: Bearer PORTFOLIO_PUSH_TOKEN)

Usage:
    python3 tools/usage_monitor_push.py --dry-run
    bash scripts/hub/org-python.sh tools/usage_monitor_push.py
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BKK = dt.timezone(dt.timedelta(hours=7))
DEFAULT_URL = "https://terminal.mooniex.com"
PATH = "/api/admin/usage/monitor"
TIMEOUT_S = 10
STALE_ALERT_S = 900  # 15 min
KNOWN_HOSTS = ("contabo", "mac", "winbox")
DEFAULT_SNAPSHOTS = ROOT / "state" / "spend_guard" / "snapshots.jsonl"
EXIT_OK, EXIT_NOT_CONFIGURED, EXIT_NO_PAYLOAD, EXIT_REFUSED = 0, 2, 3, 4
PREFIX = "usage_monitor_push: "
_TOKEN_RE = re.compile(r"[\x21-\x7e]{1,512}")
_LOOPBACK = ("127.0.0.1", "localhost", "::1")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _iso_z(ts: dt.datetime | str | None) -> str | None:
    if ts is None:
        return None
    if isinstance(ts, dt.datetime):
        val = ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
        return val.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = str(ts).strip()
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def _is_missing_table(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "no such table" in msg or "does not exist" in msg or "undefinedtable" in type(exc).__name__.lower()


def _parse_dt(val: Any) -> dt.datetime | None:
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)
    raw = str(val).strip()
    if not raw:
        return None
    try:
        p = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return p if p.tzinfo else p.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


_PROVIDER_LABELS = {
    "fal": "fal.ai",
    "openrouter": "OpenRouter",
    "gemini": "Gemini API",
    "elevenlabs": "ElevenLabs",
    "runpod": "RunPod",
}
_SNAP_META_KEYS = frozenset({"at", "ts", "observed_at", "providers", "provider", "balance", "balance_usd", "label", "unit", "currency"})


def _record_provider_entry(
    latest: dict[str, dict[str, Any]],
    pid: str,
    info: dict[str, Any],
    ts: str | None,
) -> None:
    key = str(pid).strip().lower()[:40]
    if not key:
        return
    label = str(info.get("label") or _PROVIDER_LABELS.get(key) or pid)[:80]
    unit = str(info.get("unit") or info.get("currency") or "usd").strip().lower()[:24] or "usd"
    if info.get("ok") is False:
        latest[key] = {
            "id": key,
            "label": label,
            "balance": None,
            "unit": unit,
            "freshness": "unknown",
            "read_at": ts,
            "note": "snapshots.jsonl (read failed)",
        }
        return
    bal = info.get("balance_usd")
    if bal is None:
        bal = info.get("balance")
    if isinstance(bal, (int, float)) and not isinstance(bal, bool):
        latest[key] = {
            "id": key,
            "label": label,
            "balance": round(float(bal), 4),
            "unit": unit,
            "freshness": "read_at" if ts else "unknown",
            "read_at": ts,
            "note": "snapshots.jsonl",
        }
    else:
        latest[key] = {
            "id": key,
            "label": label,
            "balance": None,
            "unit": unit,
            "freshness": "unknown",
            "read_at": ts,
            "note": "snapshots.jsonl (missing balance)",
        }


def _read_provider_snapshots(snapshots_path: Path) -> list[dict[str, Any]]:
    """Read latest per-provider balance from state/spend_guard/snapshots.jsonl.

    Supports the live top-level shape (`{"at": ..., "openrouter": {"ok": true, "balance": ...},
    "fal": {"ok": true, "balance": ...}}`) as well as nested `providers` / `provider` entries.
    Never emits 0 for an unreadable, failed (`ok: false`), or missing provider balance:
    uses balance=None and freshness='unknown' instead.
    """
    latest: dict[str, dict[str, Any]] = {}
    if snapshots_path.is_file():
        try:
            lines = snapshots_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for raw in lines:
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            ts = _iso_z(rec.get("ts") or rec.get("at") or rec.get("observed_at"))
            matched_nested = False
            providers_map = rec.get("providers") if isinstance(rec.get("providers"), dict) else None
            if providers_map:
                matched_nested = True
                for pid, info in providers_map.items():
                    if isinstance(info, dict):
                        _record_provider_entry(latest, str(pid), info, ts)
            elif rec.get("provider"):
                matched_nested = True
                _record_provider_entry(latest, str(rec["provider"]), rec, ts)
            if not matched_nested:
                for key, val in rec.items():
                    if key in _SNAP_META_KEYS or not isinstance(val, dict):
                        continue
                    if "ok" in val or "balance" in val or "balance_usd" in val:
                        _record_provider_entry(latest, str(key), val, ts)
    # Ensure core providers always appear explicitly (unknown if no balance feed exists).
    for pid, label in (("fal", "fal.ai"), ("openrouter", "OpenRouter"), ("gemini", "Gemini API")):
        if pid not in latest:
            latest[pid] = {
                "id": pid,
                "label": label,
                "balance": None,
                "unit": "usd",
                "freshness": "unknown",
                "read_at": None,
                "note": "no balance feed",
            }
    return [latest[k] for k in sorted(latest)][:30]


def _empty_window() -> dict[str, Any]:
    return {
        "calls": 0,
        "input_tokens": 0,
        "cache_write_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "unassigned_pct": 0.0,
        "by_lane": [],
        "by_app": [],
        "by_model": [],
        "by_host": [],
    }


def _agg_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return _empty_window()
    tot_calls = tot_in = tot_cw = tot_cr = tot_out = tot_th = 0
    unassigned_in = 0
    total_weighted = 0
    buckets: dict[str, dict[str, dict[str, Any]]] = {
        "lane": {},
        "app": {},
        "model": {},
        "host": {},
    }
    for r in rows:
        calls = max(0, int(r.get("calls") or 0))
        inp = max(0, int(r.get("input_tokens") or 0))
        cw = max(0, int(r.get("cache_write_tokens") or 0))
        cr = max(0, int(r.get("cache_read_tokens") or 0))
        out = max(0, int(r.get("output_tokens") or 0))
        th = max(0, int(r.get("thinking_tokens") or 0))
        tot_calls += calls
        tot_in += inp
        tot_cw += cw
        tot_cr += cr
        tot_out += out
        tot_th += th
        row_total = inp + cw + cr + out + th
        total_weighted += row_total
        lane_key = str(r.get("lane") or "unassigned")[:80] or "unassigned"
        if lane_key == "unassigned":
            unassigned_in += row_total
        for dim, val in (
            ("lane", lane_key),
            ("app", str(r.get("app") or "unknown")[:80] or "unknown"),
            ("model", str(r.get("model") or "unknown")[:80] or "unknown"),
            ("host", str(r.get("host") or "unknown")[:80] or "unknown"),
        ):
            b = buckets[dim].setdefault(val, {
                "key": val,
                "calls": 0,
                "input_tokens": 0,
                "cache_write_tokens": 0,
                "cache_read_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
            })
            b["calls"] += calls
            b["input_tokens"] += inp
            b["cache_write_tokens"] += cw
            b["cache_read_tokens"] += cr
            b["output_tokens"] += out
            b["thinking_tokens"] += th

    def _top(d: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(
            d.values(),
            key=lambda x: (-(x["input_tokens"] + x["cache_read_tokens"] + x["output_tokens"]), x["key"]),
        )[:80]

    unassigned_pct = round((unassigned_in / total_weighted) * 100.0, 2) if total_weighted > 0 else 0.0
    return {
        "calls": tot_calls,
        "input_tokens": tot_in,
        "cache_write_tokens": tot_cw,
        "cache_read_tokens": tot_cr,
        "output_tokens": tot_out,
        "thinking_tokens": tot_th,
        "unassigned_pct": min(100.0, max(0.0, unassigned_pct)),
        "by_lane": _top(buckets["lane"]),
        "by_app": _top(buckets["app"]),
        "by_model": _top(buckets["model"]),
        "by_host": _top(buckets["host"]),
    }


def _month_bounds_bkk(now: dt.datetime) -> tuple[dt.datetime, dt.datetime, int]:
    local = now.astimezone(BKK)
    days = calendar.monthrange(local.year, local.month)[1]
    start = dt.datetime(local.year, local.month, 1, 0, 0, 0, tzinfo=BKK)
    end = (
        dt.datetime(local.year + 1, 1, 1, 0, 0, 0, tzinfo=BKK)
        if local.month == 12
        else dt.datetime(local.year, local.month + 1, 1, 0, 0, 0, tzinfo=BKK)
    )
    return start, end, days


def _week_start_bkk(now: dt.datetime) -> dt.datetime:
    local = now.astimezone(BKK)
    mon = dt.datetime(local.year, local.month, local.day, 0, 0, 0, tzinfo=BKK) - dt.timedelta(days=local.weekday())
    m_start, _, _ = _month_bounds_bkk(now)
    return max(mon, m_start)


def _build_spend(conn, *, now: dt.datetime, snapshots_path: Path, month_cap: float | None) -> dict[str, Any]:
    providers = _read_provider_snapshots(snapshots_path)
    out: dict[str, Any] = {
        "ready": False,
        "unit": "usd",
        "month_cap": round(float(month_cap), 4) if month_cap is not None else None,
        "day_room": None,
        "week_room": None,
        "month_room": None,
        "spent_month": None,
        "spent_week": None,
        "spent_day": None,
        "providers": providers,
        "grants": [],
        "waste": {"used": 0, "rejected": 0, "failed_charged": 0, "unreviewed": 0, "by_cause": []},
    }
    if conn is None:
        return out

    m_start, m_end, days_in_month = _month_bounds_bkk(now)
    w_start = _week_start_bkk(now)
    now_bkk = now.astimezone(BKK)
    today_start = dt.datetime(now_bkk.year, now_bkk.month, now_bkk.day, 0, 0, 0, tzinfo=BKK)

    try:
        entries = conn.execute(
            "SELECT unit, reserved_amount, settled_amount, status, created_at, result, cause "
            "FROM spend_entries"
        ).fetchall()
    except Exception as exc:
        if _is_missing_table(exc):
            return out
        return out

    spent_m = spent_w = spent_d = 0.0
    used_n = rej_n = fc_n = unrev_n = 0
    by_cause: dict[str, dict[str, Any]] = {}
    for r in entries:
        ts = _parse_dt(r["created_at"])
        if ts is None:
            continue
        ts_bkk = ts.astimezone(BKK)
        if not (m_start <= ts_bkk < m_end):
            continue
        status = str(r["status"] or "")
        amt = 0.0 if status == "released" else float(
            r["settled_amount"] if (status == "settled" and r["settled_amount"] is not None) else (r["reserved_amount"] or 0.0)
        )
        if str(r["unit"] or "") == "usd":
            spent_m += amt
            if ts_bkk >= w_start:
                spent_w += amt
            if ts_bkk >= today_start:
                spent_d += amt
        res = str(r["result"] or "").strip()
        if res == "used":
            used_n += 1
        elif res == "rejected":
            rej_n += 1
            cause = str(r["cause"] or "unknown")[:40]
            c = by_cause.setdefault(cause, {"cause": cause, "count": 0, "amount": 0.0})
            c["count"] += 1
            c["amount"] = round(c["amount"] + amt, 4)
        elif res == "failed-charged":
            fc_n += 1
        elif not res and status != "released" and (now - ts).total_seconds() >= 48 * 3600:
            unrev_n += 1

    day_g = week_g = 0.0
    grants_out: list[dict[str, Any]] = []
    try:
        g_rows = conn.execute(
            "SELECT grant_id, lane, unit, amount, scope, granted_at, expires_at FROM spend_grants"
        ).fetchall()
        for g in g_rows:
            scope = str(g["scope"] or "").strip().lower()
            if scope not in ("day", "week"):
                continue
            exp = _parse_dt(g["expires_at"])
            g_at = _parse_dt(g["granted_at"])
            if exp is None or exp <= now or g_at is None or not (m_start <= g_at.astimezone(BKK) < m_end):
                continue
            amt = max(0.0, float(g["amount"] or 0.0))
            if str(g["unit"] or "") == "usd":
                if scope == "day":
                    day_g += amt
                else:
                    week_g += amt
            grants_out.append({
                "grant_id": str(g["grant_id"])[:64],
                "lane": str(g["lane"] or "shared")[:24],
                "unit": str(g["unit"] or "usd")[:24],
                "amount": round(amt, 4),
                "scope": scope,
                "expires_at": _iso_z(exp),
            })
    except Exception:
        pass

    out["ready"] = True
    out["spent_month"] = round(spent_m, 4)
    out["spent_week"] = round(spent_w, 4)
    out["spent_day"] = round(spent_d, 4)
    if month_cap is not None and month_cap >= 0:
        cap = float(month_cap)
        daily_base = cap / days_in_month if days_in_month > 0 else 0.0
        sun = w_start + dt.timedelta(days=6 - w_start.weekday())
        week_end_day = min(sun.day if sun.month == now_bkk.month else days_in_month, days_in_month)
        # Hard monthly cap (CFO §2 & §11): grants never raise month_room.
        month_room = max(0.0, cap - spent_m)
        day_room = max(0.0, (daily_base * now_bkk.day + day_g + week_g) - spent_m)
        week_room = max(0.0, (daily_base * week_end_day + week_g) - spent_m)
        out["day_room"] = round(min(month_room, day_room, week_room), 4)
        out["week_room"] = round(min(month_room, week_room), 4)
        out["month_room"] = round(month_room, 4)
    out["grants"] = grants_out[:50]
    out["waste"] = {
        "used": used_n,
        "rejected": rej_n,
        "failed_charged": fc_n,
        "unreviewed": unrev_n,
        "by_cause": sorted(by_cause.values(), key=lambda x: (-x["count"], x["cause"]))[:30],
    }
    return out


def _build_tokens(conn, *, now: dt.datetime) -> dict[str, Any]:
    empty = {
        "ready": False,
        "windows": {"today": _empty_window(), "7d": _empty_window(), "30d": _empty_window()},
        "collectors": [
            {
                "host": h,
                "status": "no_data",
                "last_success_at": None,
                "last_error": None,
                "spool_bytes": 0,
                "rows_written_total": 0,
                "age_s": None,
            }
            for h in KNOWN_HOSTS
        ],
    }
    if conn is None:
        return empty

    today_bkk = now.astimezone(BKK).date()
    d_today = today_bkk.isoformat()
    d_7 = (today_bkk - dt.timedelta(days=6)).isoformat()
    d_30 = (today_bkk - dt.timedelta(days=29)).isoformat()

    raw_rows: list[dict[str, Any]] = []
    ready = False
    try:
        r_roll = conn.execute(
            "SELECT date_bkk, host, app, model, lane, calls, input_tokens, cache_write_tokens, "
            "cache_read_tokens, output_tokens, thinking_tokens FROM token_daily_rollups WHERE date_bkk >= ?",
            (d_30,),
        ).fetchall()
        ready = True
        for r in r_roll:
            raw_rows.append({
                "date_bkk": str(r["date_bkk"])[:10],
                "host": r["host"], "app": r["app"], "model": r["model"], "lane": r["lane"],
                "calls": r["calls"], "input_tokens": r["input_tokens"],
                "cache_write_tokens": r["cache_write_tokens"], "cache_read_tokens": r["cache_read_tokens"],
                "output_tokens": r["output_tokens"], "thinking_tokens": r["thinking_tokens"],
            })
    except Exception as exc:
        if not _is_missing_table(exc):
            pass

    # Include all unrolled raw token_usage days in [d_30..d_today] without double-counting
    # dates already present in token_daily_rollups.
    rolled_days = {r["date_bkk"] for r in raw_rows}
    try:
        r_raw = conn.execute(
            "SELECT date_bkk, host, app, model, lane, COUNT(*) AS calls, "
            "COALESCE(SUM(input_tokens),0) AS input_tokens, "
            "COALESCE(SUM(cache_write_tokens),0) AS cache_write_tokens, "
            "COALESCE(SUM(cache_read_tokens),0) AS cache_read_tokens, "
            "COALESCE(SUM(output_tokens),0) AS output_tokens, "
            "COALESCE(SUM(thinking_tokens),0) AS thinking_tokens "
            "FROM token_usage WHERE date_bkk >= ? GROUP BY date_bkk, host, app, model, lane",
            (d_30,),
        ).fetchall()
        ready = True
        for r in r_raw:
            day_key = str(r["date_bkk"])[:10]
            if day_key in rolled_days:
                continue
            raw_rows.append({
                "date_bkk": day_key,
                "host": r["host"], "app": r["app"], "model": r["model"], "lane": r["lane"],
                "calls": r["calls"], "input_tokens": r["input_tokens"],
                "cache_write_tokens": r["cache_write_tokens"], "cache_read_tokens": r["cache_read_tokens"],
                "output_tokens": r["output_tokens"], "thinking_tokens": r["thinking_tokens"],
            })
    except Exception as exc:
        if not _is_missing_table(exc):
            pass

    health_by_host: dict[str, dict[str, Any]] = {}
    try:
        h_rows = conn.execute(
            "SELECT host, last_success_at, last_error_at, last_error, spool_bytes, rows_written_total "
            "FROM token_collector_health"
        ).fetchall()
        ready = True
        for h in h_rows:
            health_by_host[str(h["host"])] = dict(h)
    except Exception:
        pass

    collectors: list[dict[str, Any]] = []
    hosts = list(dict.fromkeys([*KNOWN_HOSTS, *sorted(health_by_host)]))[:16]
    for host in hosts:
        h = health_by_host.get(host)
        if not h:
            collectors.append({
                "host": host, "status": "no_data", "last_success_at": None,
                "last_error": None, "spool_bytes": 0, "rows_written_total": 0, "age_s": None,
            })
            continue
        last_ok = _parse_dt(h.get("last_success_at"))
        age_s = round(max(0.0, (now - last_ok).total_seconds()), 1) if last_ok else None
        last_err = str(h.get("last_error") or "").strip()[:300] or None
        err_dt = _parse_dt(h.get("last_error_at"))
        spool_b = max(0, int(h.get("spool_bytes") or 0))
        if last_ok is None:
            status = "error" if last_err else "no_data"
        elif age_s is not None and age_s > STALE_ALERT_S:
            status = "stale"
        elif last_err and (err_dt is None or err_dt >= last_ok):
            status = "error"
        else:
            status = "healthy"
        collectors.append({
            "host": host,
            "status": status,
            "last_success_at": _iso_z(last_ok),
            "last_error": last_err,
            "spool_bytes": spool_b,
            "rows_written_total": max(0, int(h.get("rows_written_total") or 0)),
            "age_s": age_s,
        })

    return {
        "ready": ready,
        "windows": {
            "today": _agg_rows([r for r in raw_rows if r["date_bkk"] == d_today]),
            "7d": _agg_rows([r for r in raw_rows if r["date_bkk"] >= d_7]),
            "30d": _agg_rows([r for r in raw_rows if r["date_bkk"] >= d_30]),
        },
        "collectors": collectors,
    }


def _default_month_cap() -> float | None:
    raw = os.environ.get("SPEND_MONTH_CAP_USD", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            return None
    return None


def build_payload(
    *,
    conn_ctx: Callable[[], Any] | None = None,
    snapshots_path: Path = DEFAULT_SNAPSHOTS,
    now: dt.datetime | None = None,
    month_cap: float | None = None,
) -> dict[str, Any]:
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    eff_cap = _default_month_cap() if month_cap is None else month_cap

    if conn_ctx is not None:
        with conn_ctx() as conn:
            spend = _build_spend(conn, now=cur, snapshots_path=snapshots_path, month_cap=eff_cap)
            tokens = _build_tokens(conn, now=cur)
    elif os.environ.get("ORG_DB_URL", "").strip():
        try:
            from lib import db
            with db.get_conn(readonly=True) as conn:
                spend = _build_spend(conn, now=cur, snapshots_path=snapshots_path, month_cap=eff_cap)
                tokens = _build_tokens(conn, now=cur)
        except Exception:
            spend = _build_spend(None, now=cur, snapshots_path=snapshots_path, month_cap=eff_cap)
            tokens = _build_tokens(None, now=cur)
    else:
        spend = _build_spend(None, now=cur, snapshots_path=snapshots_path, month_cap=eff_cap)
        tokens = _build_tokens(None, now=cur)

    return {
        "v": 1,
        "generated_at": _iso_z(cur),
        "spend": spend,
        "tokens": tokens,
    }


def _validate_target(url: str) -> str | None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme == "https" and parsed.hostname:
        return url.rstrip("/")
    if parsed.scheme == "http" and parsed.hostname in _LOOPBACK:
        return url.rstrip("/")
    return None


def push_payload(payload: dict[str, Any], *, url: str, token: str) -> int:
    target = _validate_target(url)
    if not target or not _TOKEN_RE.fullmatch(token):
        print(f"{PREFIX}not configured (bad url or missing token)", file=sys.stderr)
        return EXIT_NOT_CONFIGURED
    req = urllib.request.Request(
        f"{target}{PATH}",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "mooniex-agents-usage-push/1",
        },
    )
    try:
        with _OPENER.open(req, timeout=TIMEOUT_S) as resp:
            code = getattr(resp, "status", 200)
            if code == 204:
                print(f"{PREFIX}pushed 204", file=sys.stderr)
                return EXIT_OK
            print(f"{PREFIX}unexpected status {code}", file=sys.stderr)
            return EXIT_REFUSED
    except urllib.error.HTTPError as exc:
        print(f"{PREFIX}refused status {exc.code}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as exc:
        print(f"{PREFIX}failed {type(exc).__name__}", file=sys.stderr)
        return EXIT_REFUSED


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Push Usage Monitor snapshot to MoonieX-Console")
    ap.add_argument("--dry-run", action="store_true", help="Print JSON payload without POSTing")
    ap.add_argument("--url", default=os.environ.get("CONSOLE_URL") or os.environ.get("PORTFOLIO_PUSH_URL") or DEFAULT_URL)
    ap.add_argument("--month-cap", type=float, default=None)
    ap.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPSHOTS)
    args = ap.parse_args(argv)

    payload = build_payload(snapshots_path=args.snapshots, month_cap=args.month_cap)
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    token = os.environ.get("PORTFOLIO_PUSH_TOKEN", "").strip()
    if not token:
        print(f"{PREFIX}PORTFOLIO_PUSH_TOKEN unset", file=sys.stderr)
        return EXIT_NOT_CONFIGURED
    return push_payload(payload, url=args.url, token=token)


if __name__ == "__main__":
    sys.exit(main())
