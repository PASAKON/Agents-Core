"""Unified 2-Table Append-Only Competitor & Own-Channel Intel Store (v2.1).

Spec: docs/plans/daily-competitor-intel-living-skill-2026-12-28.md (§3–§5).
CEO authority: Q-20261228-1118-c6b2. Zero model tokens, $0.

Features:
  - 12 deterministic Thai temporal & calendar confounder fields from `post_ts_th`.
  - Dual storage: offline JSONL mirror (`content_registry.jsonl`, `content_snapshots-YYYY-MM.jsonl`)
    + optional Postgres Hub sync (`cgo_content_registry`, `cgo_content_snapshots`) when `ORG_DB_URL` is set.
  - Dual growth curve classifier (`SUPER_HIT`, `VIRAL_SPIKE`, `EVERGREEN_WATCH`, `EVERGREEN_COMPOUNDER`,
    `FLOP`, `PENDING_WINDOW`) with D+7 shield and null-safe fail-loud handling (never fake 0).
  - Trimmed median (10% each tail when N>=5) for M3 and CAVI.
  - Sales attribution join from `rebate_leads.json` on `video_id`.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import statistics
from typing import Any, Iterable, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
BKK = timezone(timedelta(hours=7))
DEFAULT_CALENDAR_PATH = ROOT / "config" / "calendar" / "th-calendar-2026-2027.yaml"
DEFAULT_STORE_DIR = ROOT / "state" / "cgo" / "store"

DEFAULT_SLOT_BUCKETS = {
    "AM_06_10": (6, 11),
    "LUNCH_11_14": (11, 15),
    "PM_15_17": (15, 18),
    "PRIME_18_21": (18, 22),
    "LATE_22_01": (22, 2),
    "DEAD_01_06": (2, 6),
}

PG_DDL = """
CREATE TABLE IF NOT EXISTS cgo_content_registry (
    platform                       TEXT NOT NULL,
    content_id                     TEXT NOT NULL,
    entity_type                    TEXT NOT NULL,
    channel_id                     TEXT NOT NULL,
    format_type                    TEXT NOT NULL,
    category                       TEXT NOT NULL DEFAULT '',
    ep_code                        TEXT NOT NULL DEFAULT '',
    exp_id                         TEXT NOT NULL DEFAULT '',
    arm                            TEXT NOT NULL DEFAULT '',
    edit_template_id               TEXT NOT NULL DEFAULT '',
    script_pattern_id              TEXT NOT NULL DEFAULT '',
    dba_anchors_json               TEXT NOT NULL DEFAULT '[]',
    duration_s                     DOUBLE PRECISION,
    slide_count                    INTEGER,
    keyword_cta                    TEXT NOT NULL DEFAULT '',
    post_ts_th                     TEXT,
    post_hour_th                   INTEGER,
    slot_bucket                    TEXT,
    day_of_week                    TEXT,
    is_weekend                     BOOLEAN,
    is_fri_sat_night               BOOLEAN,
    is_th_holiday                  BOOLEAN,
    holiday_name                   TEXT,
    is_long_weekend                BOOLEAN,
    is_payday_window               BOOLEAN,
    market_session_flag            TEXT,
    hours_since_prev_post_same_channel DOUBLE PRECISION,
    updated_at_utc                 TEXT NOT NULL,
    PRIMARY KEY (platform, content_id)
);

CREATE TABLE IF NOT EXISTS cgo_content_snapshots (
    platform               TEXT NOT NULL,
    content_id             TEXT NOT NULL,
    snapshot_date_th       TEXT NOT NULL,
    age_days               INTEGER,
    snapshot_tier          TEXT NOT NULL DEFAULT '',
    views_or_impressions   DOUBLE PRECISION,
    likes                  DOUBLE PRECISION,
    comments               DOUBLE PRECISION,
    shares                 DOUBLE PRECISION,
    saves                  DOUBLE PRECISION,
    new_follows            DOUBLE PRECISION,
    delta_views            DOUBLE PRECISION,
    cavi_score             DOUBLE PRECISION,
    curve_status           TEXT,
    metrics_ext_json       TEXT NOT NULL DEFAULT '{}',
    sales_attribution_json TEXT NOT NULL DEFAULT '{}',
    recorded_at_utc        TEXT NOT NULL,
    PRIMARY KEY (platform, content_id, snapshot_date_th)
);
"""


def load_calendar_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path is not None else DEFAULT_CALENDAR_PATH
    if not cfg_path.is_file():
        return {"holidays": {}, "macro_event_dates": [], "payday_window": {"start_day_end_of_month": 25, "end_day_start_of_month": 3}, "slot_buckets": DEFAULT_SLOT_BUCKETS}
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return raw if isinstance(raw, dict) else {}


def parse_ts(raw: Any) -> datetime | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        if val > 1e12:
            val /= 1000.0
        return datetime.fromtimestamp(val, tz=timezone.utc)
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        return parse_ts(int(s))
    iso = s.replace("Z", "+00:00")
    if " " in iso and "T" not in iso:
        iso = iso.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(iso)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _slot_bucket(hour_th: int, buckets: Mapping[str, Any]) -> str:
    for name, span in buckets.items():
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            continue
        start_h, end_h = int(span[0]), int(span[1])
        if start_h < end_h:
            if start_h <= hour_th < end_h:
                return str(name)
        else:  # wraps midnight, e.g. [22, 2)
            if hour_th >= start_h or hour_th < end_h:
                return str(name)
    return "DEAD_01_06"


def _is_day_off(d: date, holidays: Mapping[str, str]) -> bool:
    return d.weekday() >= 5 or d.isoformat() in holidays


def _is_long_weekend(d: date, holidays: Mapping[str, str]) -> bool:
    if not _is_day_off(d, holidays):
        return False
    count = 1
    cur = d - timedelta(days=1)
    while _is_day_off(cur, holidays):
        count += 1
        cur -= timedelta(days=1)
    cur = d + timedelta(days=1)
    while _is_day_off(cur, holidays):
        count += 1
        cur += timedelta(days=1)
    return count >= 3


def compute_calendar_fields(
    post_ts: Any,
    *,
    calendar_cfg: Mapping[str, Any] | None = None,
    prev_post_ts_same_channel: Any = None,
) -> dict[str, Any]:
    """Compute all 12 v2.1 temporal & calendar confounder fields deterministically."""
    cfg = dict(calendar_cfg) if calendar_cfg is not None else load_calendar_config()
    dt_utc = parse_ts(post_ts)
    if dt_utc is None:
        return {
            "post_ts_th": None,
            "post_hour_th": None,
            "slot_bucket": None,
            "day_of_week": None,
            "is_weekend": None,
            "is_fri_sat_night": None,
            "is_th_holiday": None,
            "holiday_name": None,
            "is_long_weekend": None,
            "is_payday_window": None,
            "market_session_flag": None,
            "hours_since_prev_post_same_channel": None,
        }
    dt_th = dt_utc.astimezone(BKK)
    d_th = dt_th.date()
    hour_th = dt_th.hour
    wd = d_th.weekday()  # Mon=0 .. Sun=6
    day_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    holidays = {str(k): str(v) for k, v in (cfg.get("holidays") or {}).items()}
    macro_dates = {str(x) for x in (cfg.get("macro_event_dates") or ())}
    pay = cfg.get("payday_window") or {}
    pay_start = int(pay.get("start_day_end_of_month", 25))
    pay_end = int(pay.get("end_day_start_of_month", 3))
    buckets = cfg.get("slot_buckets") or DEFAULT_SLOT_BUCKETS

    d_iso = d_th.isoformat()
    holiday_name = holidays.get(d_iso)
    is_holiday = holiday_name is not None
    is_weekend = wd >= 5
    is_fri_sat_night = wd in (4, 5) and hour_th >= 18
    is_long_wk = _is_long_weekend(d_th, holidays)
    is_payday = (d_th.day >= pay_start) or (d_th.day <= pay_end)

    # FX market session: closed Sat >=04:00 TH to Mon <04:00 TH; else macro or open.
    fx_closed = (wd == 5 and hour_th >= 4) or (wd == 6) or (wd == 0 and hour_th < 4)
    if fx_closed:
        market_flag = "FX_CLOSED_WEEKEND"
    elif d_iso in macro_dates:
        market_flag = "MAJOR_MACRO_EVENT"
    else:
        market_flag = "FX_OPEN"

    hrs_prev: float | None = None
    prev_utc = parse_ts(prev_post_ts_same_channel)
    if prev_utc is not None and dt_utc >= prev_utc:
        hrs_prev = round((dt_utc - prev_utc).total_seconds() / 3600.0, 2)

    return {
        "post_ts_th": dt_th.isoformat(timespec="seconds"),
        "post_hour_th": hour_th,
        "slot_bucket": _slot_bucket(hour_th, buckets),
        "day_of_week": day_names[wd],
        "is_weekend": is_weekend,
        "is_fri_sat_night": is_fri_sat_night,
        "is_th_holiday": is_holiday,
        "holiday_name": holiday_name,
        "is_long_weekend": is_long_wk,
        "is_payday_window": is_payday,
        "market_session_flag": market_flag,
        "hours_since_prev_post_same_channel": hrs_prev,
    }


def is_snapshot_due(age_days: int, weekday_th: int, *, weekly_delta_views: float | None = None) -> tuple[bool, str]:
    """Return `(due, tier)`: Sprint daily (D+0,1,2,3,7) + Evergreen Sundays (D+14,21,30,60,90; >90 monthly if delta>=300)."""
    if age_days in (0, 1, 2, 3, 7):
        return True, f"sprint_d{age_days}"
    is_sunday = weekday_th == 6
    if is_sunday and age_days in (14, 21, 30, 60, 90):
        return True, f"evergreen_d{age_days}"
    if age_days > 90 and age_days % 30 == 0 and (weekly_delta_views is not None and weekly_delta_views >= 300):
        return True, "evergreen_monthly"
    return False, "not_due"


def trimmed_median(values: Iterable[float | int | None], trim_frac: float = 0.10) -> float | None:
    """10% trimmed median when N >= 5, plain median otherwise; returns None when empty."""
    clean = sorted(float(v) for v in values if v is not None)
    n = len(clean)
    if n == 0:
        return None
    if n >= 5:
        k = max(1, int(n * trim_frac))
        if n - 2 * k >= 1:
            clean = clean[k : n - k]
    return round(float(statistics.median(clean)), 2)


def compute_cavi(clip_d3_views: float | None, peer_d3_views: Iterable[float | int | None]) -> float | None:
    """CAVI = clip_D3_views / trimmed_median(same slot_bucket & is_weekend, rolling 60d)."""
    if clip_d3_views is None:
        return None
    base = trimmed_median(peer_d3_views)
    if base is None or base <= 0:
        return None
    return round(float(clip_d3_views) / base, 4)


def classify_curve(
    *,
    entity_type: str = "own",
    d3_views: float | None = None,
    d7_views: float | None = None,
    d30_views: float | None = None,
    m3_channel_median: float | None = None,
    search_pct: float | None = None,
    saves_per_1k: float | None = None,
    positive_weekly_deltas_14_21_30: int | None = None,
) -> str:
    """Exact Dual Growth Curve classifier (v2.1 §4). Never coerces None to 0."""
    if d3_views is None:
        return "PENDING_WINDOW"
    m3 = float(m3_channel_median) if (m3_channel_median is not None and m3_channel_median > 0) else 0.0
    is_own = entity_type == "own"
    spike_floor = max(1000.0, 1.5 * m3) if is_own else (1.5 * m3 if m3 > 0 else 1000.0)
    super_floor = max(2000.0, 2.0 * m3) if is_own else (2.0 * m3 if m3 > 0 else 2000.0)
    flop_floor = 1000.0 if is_own else (0.5 * m3 if m3 > 0 else 1000.0)

    ratio_30_7 = (float(d30_views) / float(d7_views)) if (d30_views is not None and d7_views is not None and d7_views > 0) else None
    ratio_7_3 = (float(d7_views) / float(d3_views)) if (d7_views is not None and d3_views > 0) else None

    if d3_views >= super_floor and ratio_30_7 is not None and ratio_30_7 >= 1.50:
        return "SUPER_HIT"

    if (
        ratio_30_7 is not None
        and ratio_30_7 >= 1.50
        and d30_views is not None
        and d7_views is not None
        and (d30_views - d7_views) >= 500.0
        and (positive_weekly_deltas_14_21_30 is None or positive_weekly_deltas_14_21_30 >= 2)
    ):
        return "EVERGREEN_COMPOUNDER"

    if d3_views >= spike_floor and (ratio_30_7 is None or ratio_30_7 < 1.50):
        return "VIRAL_SPIKE"

    if d7_views is not None or search_pct is not None or saves_per_1k is not None:
        watch = (
            (ratio_7_3 is not None and ratio_7_3 >= 1.40)
            or (search_pct is not None and search_pct >= 20.0)
            or (saves_per_1k is not None and saves_per_1k >= 15.0)
        )
        if watch:
            return "EVERGREEN_WATCH"
        if d3_views < flop_floor and d7_views is not None:
            return "FLOP"

    return "PENDING_WINDOW"


def join_sales_attribution(rebate_leads: Mapping[str, Any] | None, video_id: str | None, *, views: float | None = None) -> dict[str, Any]:
    """Join inquiries & signups from rebate_leads.json on video_id (None when un-wired/missing)."""
    empty = {"inquiries": None, "signups": None, "inquiries_per_1k": None, "signups_per_1k": None}
    if not isinstance(rebate_leads, Mapping) or not video_id:
        return empty
    hit = None
    for row in rebate_leads.get("by_channel_clip") or ():
        if isinstance(row, Mapping) and str(row.get("video_id") or "") == str(video_id):
            hit = row
            break
    if hit is None:
        return empty
    bucket = hit.get("d7") or hit.get("h72") or hit.get("h24") or {}
    if not isinstance(bucket, Mapping):
        return empty
    dm = bucket.get("dm_inquiries")
    li = bucket.get("line_inquiries")
    inquiries = (int(dm or 0) + int(li or 0)) if (dm is not None or li is not None) else None
    signups = bucket.get("signup_verified")
    inq_1k = round((inquiries / views) * 1000.0, 2) if (inquiries is not None and views is not None and views > 0) else None
    sig_1k = round((signups / views) * 1000.0, 2) if (signups is not None and views is not None and views > 0) else None
    return {
        "inquiries": inquiries,
        "signups": signups,
        "inquiries_per_1k": inq_1k,
        "signups_per_1k": sig_1k,
    }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                out.append(obj)
        except ValueError:
            continue
    return out


def _write_jsonl_atomic(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(dict(r), ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def upsert_registry(store_dir: Path, rows: Iterable[Mapping[str, Any]]) -> int:
    """Upsert `content_registry.jsonl` keyed by `(platform, content_id)`."""
    path = Path(store_dir) / "content_registry.jsonl"
    existing = _read_jsonl(path)
    by_pk: dict[tuple[str, str], dict[str, Any]] = {}
    for r in existing:
        pk = (str(r.get("platform") or ""), str(r.get("content_id") or ""))
        if pk[0] and pk[1]:
            by_pk[pk] = r
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    changed = 0
    for r in rows:
        plat = str(r.get("platform") or "")
        cid = str(r.get("content_id") or "")
        if not plat or not cid:
            continue
        rec = dict(r)
        rec["updated_at_utc"] = now_utc
        by_pk[(plat, cid)] = rec
        changed += 1
    _write_jsonl_atomic(path, (by_pk[k] for k in sorted(by_pk)))
    return changed


def append_snapshots(store_dir: Path, rows: Iterable[Mapping[str, Any]]) -> int:
    """Append-only monthly `content_snapshots-YYYY-MM.jsonl`, deduped by PK `(platform, content_id, snapshot_date_th)`."""
    by_month: dict[str, list[dict[str, Any]]] = {}
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    for r in rows:
        plat = str(r.get("platform") or "")
        cid = str(r.get("content_id") or "")
        sdate = str(r.get("snapshot_date_th") or "")
        if not plat or not cid or len(sdate) < 7:
            continue
        month = sdate[:7]
        rec = dict(r)
        rec.setdefault("recorded_at_utc", now_utc)
        by_month.setdefault(month, []).append(rec)

    added = 0
    for month, incoming in by_month.items():
        path = Path(store_dir) / f"content_snapshots-{month}.jsonl"
        existing = _read_jsonl(path)
        by_pk: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in existing:
            pk = (str(r.get("platform") or ""), str(r.get("content_id") or ""), str(r.get("snapshot_date_th") or ""))
            by_pk[pk] = r
        for r in incoming:
            pk = (str(r["platform"]), str(r["content_id"]), str(r["snapshot_date_th"]))
            if pk not in by_pk:
                added += 1
            by_pk[pk] = r
        _write_jsonl_atomic(path, (by_pk[k] for k in sorted(by_pk)))
    return added


def load_all_registry(store_dir: Path) -> list[dict[str, Any]]:
    return _read_jsonl(Path(store_dir) / "content_registry.jsonl")


def load_all_snapshots(store_dir: Path) -> list[dict[str, Any]]:
    sd = Path(store_dir)
    if not sd.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(sd.glob("content_snapshots-*.jsonl")):
        out.extend(_read_jsonl(p))
    return out


def sync_postgres(registry_rows: Iterable[Mapping[str, Any]], snapshot_rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Idempotently sync JSONL rows into Postgres Hub (`ORG_DB_URL`) via `lib.db.get_conn()`."""
    from lib import db

    reg_list = list(registry_rows)
    snap_list = list(snapshot_rows)
    with db.get_conn() as conn:
        for stmt in PG_DDL.split(";"):
            s = stmt.strip()
            if s:
                conn.execute(s)
        for r in reg_list:
            conn.execute(
                """
                INSERT INTO cgo_content_registry (
                    platform, content_id, entity_type, channel_id, format_type, category, ep_code,
                    exp_id, arm, edit_template_id, script_pattern_id, dba_anchors_json, duration_s,
                    slide_count, keyword_cta, post_ts_th, post_hour_th, slot_bucket, day_of_week,
                    is_weekend, is_fri_sat_night, is_th_holiday, holiday_name, is_long_weekend,
                    is_payday_window, market_session_flag, hours_since_prev_post_same_channel, updated_at_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (platform, content_id) DO UPDATE SET
                    entity_type=EXCLUDED.entity_type,
                    channel_id=EXCLUDED.channel_id,
                    format_type=EXCLUDED.format_type,
                    post_ts_th=EXCLUDED.post_ts_th,
                    slot_bucket=EXCLUDED.slot_bucket,
                    is_weekend=EXCLUDED.is_weekend,
                    is_th_holiday=EXCLUDED.is_th_holiday,
                    updated_at_utc=EXCLUDED.updated_at_utc
                """,
                (
                    str(r.get("platform") or ""), str(r.get("content_id") or ""),
                    str(r.get("entity_type") or "own"), str(r.get("channel_id") or ""),
                    str(r.get("format_type") or "short_video"), str(r.get("category") or ""),
                    str(r.get("ep_code") or ""), str(r.get("exp_id") or ""),
                    str(r.get("arm") or ""), str(r.get("edit_template_id") or ""),
                    str(r.get("script_pattern_id") or ""),
                    json.dumps(r.get("dba_anchors_present") or [], ensure_ascii=False),
                    r.get("duration_s"), r.get("slide_count"), str(r.get("keyword_cta") or ""),
                    r.get("post_ts_th"), r.get("post_hour_th"), r.get("slot_bucket"), r.get("day_of_week"),
                    r.get("is_weekend"), r.get("is_fri_sat_night"), r.get("is_th_holiday"), r.get("holiday_name"),
                    r.get("is_long_weekend"), r.get("is_payday_window"), r.get("market_session_flag"),
                    r.get("hours_since_prev_post_same_channel"),
                    str(r.get("updated_at_utc") or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")),
                ),
            )
        for s in snap_list:
            conn.execute(
                """
                INSERT INTO cgo_content_snapshots (
                    platform, content_id, snapshot_date_th, age_days, snapshot_tier,
                    views_or_impressions, likes, comments, shares, saves, new_follows,
                    delta_views, cavi_score, curve_status, metrics_ext_json, sales_attribution_json, recorded_at_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (platform, content_id, snapshot_date_th) DO UPDATE SET
                    views_or_impressions=EXCLUDED.views_or_impressions,
                    likes=EXCLUDED.likes,
                    comments=EXCLUDED.comments,
                    shares=EXCLUDED.shares,
                    saves=EXCLUDED.saves,
                    cavi_score=EXCLUDED.cavi_score,
                    curve_status=EXCLUDED.curve_status,
                    metrics_ext_json=EXCLUDED.metrics_ext_json,
                    sales_attribution_json=EXCLUDED.sales_attribution_json
                """,
                (
                    str(s.get("platform") or ""), str(s.get("content_id") or ""), str(s.get("snapshot_date_th") or ""),
                    s.get("age_days"), str(s.get("snapshot_tier") or ""),
                    s.get("views_or_impressions"), s.get("likes"), s.get("comments"), s.get("shares"),
                    s.get("saves"), s.get("new_follows"), s.get("delta_views"), s.get("cavi_score"),
                    s.get("curve_status"),
                    json.dumps(s.get("metrics_ext") or {}, ensure_ascii=False),
                    json.dumps(s.get("sales_attribution") or {}, ensure_ascii=False),
                    str(s.get("recorded_at_utc") or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")),
                ),
            )
    return {"registry_synced": len(reg_list), "snapshots_synced": len(snap_list)}
