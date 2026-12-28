#!/usr/bin/env python3
"""CLI for the Unified 2-Table CGO Intel Store (v2.1 — Q-20261228-1118-c6b2).

Subcommands:
    ingest-own          --pull <pull.json> --channel-id black_liquidity --platform tiktok [--rebate-leads <json>] [--store-dir <dir>] [--sync-db]
    ingest-competitors  --input <fetch.json> [--store-dir <dir>] [--sync-db]
    score               [--store-dir <dir>] [--date YYYY-MM-DD] [--sync-db]
    export-latest       [--store-dir <dir>] [--out state/cgo/daily-intel/latest.yaml] [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import cgo_store as cs  # noqa: E402

DEFAULT_LATEST_YAML = ROOT / "state" / "cgo" / "daily-intel" / "latest.yaml"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_yaml_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(yaml.safe_dump(dict(data), allow_unicode=True, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)


def _num_or_none(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def ingest_own_pull(
    pull_data: Mapping[str, Any],
    *,
    channel_id: str,
    platform: str,
    store_dir: Path = cs.DEFAULT_STORE_DIR,
    calendar_cfg: Mapping[str, Any] | None = None,
    rebate_leads: Mapping[str, Any] | None = None,
    snapshot_date_th: str | None = None,
    sync_db: bool = False,
) -> dict[str, Any]:
    sdate = snapshot_date_th or str(pull_data.get("pull_date") or datetime.now(cs.BKK).strftime("%Y-%m-%d"))
    sd_obj = datetime.strptime(sdate, "%Y-%m-%d").date()
    cal = dict(calendar_cfg) if calendar_cfg is not None else cs.load_calendar_config()

    videos = [v for v in (pull_data.get("videos") or ()) if isinstance(v, Mapping)]
    # Sort chronologically to compute hours_since_prev_post_same_channel accurately.
    videos_sorted = sorted(videos, key=lambda v: str(v.get("post_time_utc") or ""))

    reg_rows: list[dict[str, Any]] = []
    snap_rows: list[dict[str, Any]] = []
    prev_ts: str | None = None
    for v in videos_sorted:
        vid = str(v.get("video_id") or v.get("id") or "").strip()
        if not vid:
            continue
        post_raw = v.get("post_time_utc") or v.get("published_at")
        cal_fields = cs.compute_calendar_fields(post_raw, calendar_cfg=cal, prev_post_ts_same_channel=prev_ts)
        if post_raw:
            prev_ts = str(post_raw)
        post_dt = cs.parse_ts(post_raw)
        age_days = (sd_obj - post_dt.astimezone(cs.BKK).date()).days if post_dt is not None else None
        views = _num_or_none(v.get("views"))
        traffic = v.get("traffic_sources") if isinstance(v.get("traffic_sources"), Mapping) else {}
        search_pct = _num_or_none(traffic.get("search")) if traffic else _num_or_none(v.get("search_pct"))
        sales = cs.join_sales_attribution(rebate_leads, vid, views=views)

        reg_rows.append({
            "entity_type": "own",
            "channel_id": channel_id,
            "platform": platform,
            "format_type": str(v.get("format_type") or ("long_video" if platform == "yt_long" else "short_video")),
            "category": str(v.get("category") or ""),
            "content_id": vid,
            "ep_code": str(v.get("ep_code") or ""),
            "exp_id": str(v.get("exp_id") or ""),
            "arm": str(v.get("arm") or ""),
            "edit_template_id": str(v.get("edit_template_id") or ""),
            "script_pattern_id": str(v.get("script_pattern_id") or ""),
            "dba_anchors_present": list(v.get("dba_anchors_present") or []),
            "duration_s": _num_or_none(v.get("duration_s")),
            "slide_count": v.get("slide_count"),
            "keyword_cta": str(v.get("keyword_cta") or ""),
            **cal_fields,
        })
        snap_rows.append({
            "platform": platform,
            "content_id": vid,
            "snapshot_date_th": sdate,
            "age_days": age_days,
            "snapshot_tier": cs.is_snapshot_due(age_days or 0, sd_obj.weekday())[1] if age_days is not None else "",
            "views_or_impressions": views,
            "likes": _num_or_none(v.get("likes")),
            "comments": _num_or_none(v.get("comments")),
            "shares": _num_or_none(v.get("shares")),
            "saves": _num_or_none(v.get("saves")),
            "new_follows": _num_or_none(v.get("new_followers")),
            "delta_views": None,
            "cavi_score": None,
            "curve_status": "PENDING_WINDOW",
            "metrics_ext": {
                "hold_3s": _num_or_none(v.get("hold_3s_pct")),
                "hold_5s": _num_or_none(v.get("hold_5s_pct")),
                "hold_10s": _num_or_none(v.get("hold_10s_pct")),
                "avg_watch_s": _num_or_none(v.get("avg_watch_time_s")),
                "rewatch_rate": _num_or_none(v.get("rewatch_rate")),
                "search_pct": search_pct,
            },
            "sales_attribution": sales,
        })

    r_cnt = cs.upsert_registry(store_dir, reg_rows)
    s_cnt = cs.append_snapshots(store_dir, snap_rows)
    pg_res = cs.sync_postgres(reg_rows, snap_rows) if (sync_db and os.environ.get("ORG_DB_URL")) else None
    return {"registry_upserted": r_cnt, "snapshots_added": s_cnt, "postgres": pg_res}


def ingest_competitor_fetch(
    fetch_data: Mapping[str, Any],
    *,
    store_dir: Path = cs.DEFAULT_STORE_DIR,
    calendar_cfg: Mapping[str, Any] | None = None,
    snapshot_date_th: str | None = None,
    sync_db: bool = False,
) -> dict[str, Any]:
    sdate = snapshot_date_th or str(fetch_data.get("snapshot_date_th") or datetime.now(cs.BKK).strftime("%Y-%m-%d"))
    sd_obj = datetime.strptime(sdate, "%Y-%m-%d").date()
    cal = dict(calendar_cfg) if calendar_cfg is not None else cs.load_calendar_config()

    reg_rows: list[dict[str, Any]] = []
    snap_rows: list[dict[str, Any]] = []
    prev_by_channel: dict[tuple[str, str], str] = {}
    items = sorted(
        (x for x in (fetch_data.get("items") or ()) if isinstance(x, Mapping)),
        key=lambda x: str(x.get("post_time_utc") or ""),
    )
    for item in items:
        cid = str(item.get("content_id") or "").strip()
        plat = str(item.get("platform") or "").strip()
        ch = str(item.get("channel_id") or "").strip()
        if not cid or not plat:
            continue
        post_raw = item.get("post_time_utc")
        ch_key = (ch, str(item.get("account_handle") or ""))
        cal_fields = cs.compute_calendar_fields(
            post_raw,
            calendar_cfg=cal,
            prev_post_ts_same_channel=prev_by_channel.get(ch_key),
        )
        if post_raw:
            prev_by_channel[ch_key] = str(post_raw)
        post_dt = cs.parse_ts(post_raw)
        age_days = (sd_obj - post_dt.astimezone(cs.BKK).date()).days if post_dt is not None else None
        reg_rows.append({
            "entity_type": "competitor",
            "channel_id": ch,
            "platform": plat,
            "format_type": str(item.get("format_type") or "short_video"),
            "category": str(item.get("category") or ""),
            "content_id": cid,
            "account_handle": str(item.get("account_handle") or ""),
            "follower_count": _num_or_none(item.get("follower_count")),
            "ep_code": "",
            "exp_id": "",
            "arm": "",
            "edit_template_id": "",
            "script_pattern_id": "",
            "dba_anchors_present": [],
            "duration_s": _num_or_none(item.get("duration_s")),
            "slide_count": None,
            "keyword_cta": "",
            **cal_fields,
        })
        # Fail-loud rule: unexposed competitor metrics stay None (NEVER 0).
        snap_rows.append({
            "platform": plat,
            "content_id": cid,
            "snapshot_date_th": sdate,
            "age_days": age_days,
            "snapshot_tier": cs.is_snapshot_due(age_days or 0, sd_obj.weekday())[1] if age_days is not None else "",
            "views_or_impressions": _num_or_none(item.get("views")),
            "likes": _num_or_none(item.get("likes")),
            "comments": _num_or_none(item.get("comments")),
            "shares": _num_or_none(item.get("shares")),
            "saves": _num_or_none(item.get("saves")),
            "new_follows": None,
            "delta_views": None,
            "cavi_score": None,
            "curve_status": "PENDING_WINDOW",
            "metrics_ext": {
                "hold_3s": None,
                "hold_5s": None,
                "hold_10s": None,
                "avg_watch_s": None,
                "rewatch_rate": None,
                "search_pct": None,
            },
            "sales_attribution": {"inquiries": None, "signups": None, "inquiries_per_1k": None, "signups_per_1k": None},
        })

    r_cnt = cs.upsert_registry(store_dir, reg_rows)
    s_cnt = cs.append_snapshots(store_dir, snap_rows)
    pg_res = cs.sync_postgres(reg_rows, snap_rows) if (sync_db and os.environ.get("ORG_DB_URL")) else None
    return {"registry_upserted": r_cnt, "snapshots_added": s_cnt, "postgres": pg_res}


def score_store(store_dir: Path = cs.DEFAULT_STORE_DIR, *, sync_db: bool = False) -> dict[str, Any]:
    """Compute delta_views, CAVI (rolling 60d trimmed median), and Dual-Curve tags across the store."""
    reg_rows = cs.load_all_registry(store_dir)
    snap_rows = cs.load_all_snapshots(store_dir)
    reg_by_pk = {(str(r["platform"]), str(r["content_id"])): r for r in reg_rows}

    snaps_by_pk: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for s in snap_rows:
        snaps_by_pk[(str(s["platform"]), str(s["content_id"]))].append(s)

    # First pass: derive D+3 views per content item for M3 & CAVI baselines.
    d3_by_pk: dict[tuple[str, str], float] = {}
    peers_by_channel: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    peers_by_slot: dict[tuple[str, str, str, Any], list[float]] = defaultdict(list)
    for pk, hist in snaps_by_pk.items():
        hist.sort(key=lambda x: str(x.get("snapshot_date_th") or ""))
        d3 = next((s for s in hist if s.get("age_days") == 3 and s.get("views_or_impressions") is not None), None)
        if d3 is None:
            d3 = next((s for s in hist if s.get("age_days") is not None and 2 <= int(s["age_days"]) <= 4 and s.get("views_or_impressions") is not None), None)
        if d3 is not None:
            v3 = float(d3["views_or_impressions"])
            d3_by_pk[pk] = v3
            r = reg_by_pk.get(pk) or {}
            ch_key = (str(r.get("entity_type") or "own"), str(r.get("channel_id") or ""), str(r.get("platform") or ""))
            peers_by_channel[ch_key].append(v3)
            slot_key = (*ch_key, f"{r.get('slot_bucket')}|{r.get('is_weekend')}")
            peers_by_slot[slot_key].append(v3)

    # Second pass: compute delta_views, CAVI, and Dual-Curve tag per latest snapshot.
    updated_snaps: list[dict[str, Any]] = []
    curve_counts: dict[str, int] = defaultdict(int)
    for pk, hist in snaps_by_pk.items():
        r = reg_by_pk.get(pk) or {}
        etype = str(r.get("entity_type") or "own")
        ch_key = (etype, str(r.get("channel_id") or ""), str(r.get("platform") or ""))
        slot_key = (*ch_key, f"{r.get('slot_bucket')}|{r.get('is_weekend')}")
        m3 = cs.trimmed_median(peers_by_channel.get(ch_key) or [])

        d3_v = d3_by_pk.get(pk)
        d7_s = next((s for s in hist if s.get("age_days") is not None and 6 <= int(s["age_days"]) <= 8 and s.get("views_or_impressions") is not None), None)
        d30_s = next((s for s in hist if s.get("age_days") is not None and 27 <= int(s["age_days"]) <= 33 and s.get("views_or_impressions") is not None), None)
        d7_v = float(d7_s["views_or_impressions"]) if d7_s else None
        d30_v = float(d30_s["views_or_impressions"]) if d30_s else None
        latest_ext = (hist[-1].get("metrics_ext") or {}) if hist else {}
        search_pct = _num_or_none(latest_ext.get("search_pct"))
        saves_v = _num_or_none(hist[-1].get("saves")) if hist else None
        views_latest = _num_or_none(hist[-1].get("views_or_impressions")) if hist else None
        saves_1k = (saves_v / views_latest) * 1000.0 if (saves_v is not None and views_latest and views_latest > 0) else None
        cavi = cs.compute_cavi(d3_v, peers_by_slot.get(slot_key) or peers_by_channel.get(ch_key) or [])
        curve = cs.classify_curve(
            entity_type=etype,
            d3_views=d3_v,
            d7_views=d7_v,
            d30_views=d30_v,
            m3_channel_median=m3,
            search_pct=search_pct,
            saves_per_1k=saves_1k,
        )
        curve_counts[curve] += 1

        prev_views: float | None = None
        for s in hist:
            cur_v = _num_or_none(s.get("views_or_impressions"))
            if cur_v is not None and prev_views is not None:
                s["delta_views"] = round(cur_v - prev_views, 2)
            prev_views = cur_v if cur_v is not None else prev_views
            s["cavi_score"] = cavi
            s["curve_status"] = curve
            updated_snaps.append(s)

    cs.append_snapshots(store_dir, updated_snaps)
    pg_res = cs.sync_postgres(reg_rows, updated_snaps) if (sync_db and os.environ.get("ORG_DB_URL")) else None
    return {"scored_items": len(snaps_by_pk), "curve_counts": dict(curve_counts), "postgres": pg_res}


def export_latest_yaml(
    store_dir: Path = cs.DEFAULT_STORE_DIR,
    *,
    out_path: Path = DEFAULT_LATEST_YAML,
    date_str: str | None = None,
) -> dict[str, Any]:
    reg_rows = cs.load_all_registry(store_dir)
    snap_rows = cs.load_all_snapshots(store_dir)
    reg_by_pk = {(str(r["platform"]), str(r["content_id"])): r for r in reg_rows}
    latest_by_pk: dict[tuple[str, str], dict[str, Any]] = {}
    for s in sorted(snap_rows, key=lambda x: str(x.get("snapshot_date_th") or "")):
        latest_by_pk[(str(s["platform"]), str(s["content_id"]))] = s

    curve_summary: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pk, s in latest_by_pk.items():
        r = reg_by_pk.get(pk) or {}
        st = str(s.get("curve_status") or "PENDING_WINDOW")
        curve_summary[st].append({
            "entity_type": r.get("entity_type"),
            "channel_id": r.get("channel_id"),
            "platform": pk[0],
            "content_id": pk[1],
            "views": s.get("views_or_impressions"),
            "cavi_score": s.get("cavi_score"),
            "slot_bucket": r.get("slot_bucket"),
            "is_weekend": r.get("is_weekend"),
            "is_th_holiday": r.get("is_th_holiday"),
        })

    doc: dict[str, Any] = {
        "schema_version": "cgo-daily-intel.v2.1",
        "date_th": date_str or datetime.now(cs.BKK).strftime("%Y-%m-%d"),
        "registry_count": len(reg_rows),
        "snapshot_count": len(snap_rows),
        "curves": {
            k: sorted(v, key=lambda x: -(x.get("cavi_score") or 0.0))[:20]
            for k, v in sorted(curve_summary.items())
        },
        "avoid_rules": [
            {"channel_id": x["channel_id"], "platform": x["platform"], "content_id": x["content_id"]}
            for x in curve_summary.get("FLOP") or ()
        ],
    }
    _write_yaml_atomic(out_path, doc)
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("ingest-own")
    pi.add_argument("--pull", type=Path, required=True)
    pi.add_argument("--channel-id", required=True)
    pi.add_argument("--platform", default="tiktok")
    pi.add_argument("--rebate-leads", type=Path, default=None)
    pi.add_argument("--store-dir", type=Path, default=cs.DEFAULT_STORE_DIR)
    pi.add_argument("--calendar", type=Path, default=cs.DEFAULT_CALENDAR_PATH)
    pi.add_argument("--date", default=None)
    pi.add_argument("--sync-db", action="store_true")

    pc = sub.add_parser("ingest-competitors")
    pc.add_argument("--input", type=Path, required=True)
    pc.add_argument("--store-dir", type=Path, default=cs.DEFAULT_STORE_DIR)
    pc.add_argument("--calendar", type=Path, default=cs.DEFAULT_CALENDAR_PATH)
    pc.add_argument("--date", default=None)
    pc.add_argument("--sync-db", action="store_true")

    ps = sub.add_parser("score")
    ps.add_argument("--store-dir", type=Path, default=cs.DEFAULT_STORE_DIR)
    ps.add_argument("--sync-db", action="store_true")

    pe = sub.add_parser("export-latest")
    pe.add_argument("--store-dir", type=Path, default=cs.DEFAULT_STORE_DIR)
    pe.add_argument("--out", type=Path, default=DEFAULT_LATEST_YAML)
    pe.add_argument("--date", default=None)

    args = ap.parse_args(argv)
    if args.command == "ingest-own":
        rl = _read_json(args.rebate_leads) if (args.rebate_leads and args.rebate_leads.is_file()) else None
        out = ingest_own_pull(
            _read_json(args.pull),
            channel_id=args.channel_id,
            platform=args.platform,
            store_dir=args.store_dir,
            calendar_cfg=cs.load_calendar_config(args.calendar),
            rebate_leads=rl,
            snapshot_date_th=args.date,
            sync_db=args.sync_db,
        )
    elif args.command == "ingest-competitors":
        out = ingest_competitor_fetch(
            _read_json(args.input),
            store_dir=args.store_dir,
            calendar_cfg=cs.load_calendar_config(args.calendar),
            snapshot_date_th=args.date,
            sync_db=args.sync_db,
        )
    elif args.command == "score":
        out = score_store(args.store_dir, sync_db=args.sync_db)
    else:
        out = export_latest_yaml(args.store_dir, out_path=args.out, date_str=args.date)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
