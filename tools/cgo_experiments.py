#!/usr/bin/env python3
"""Offline-first experiment registry CLI & reconciler (#124 PR 3).

Schema: schemas/cgo_experiments_124.sql (Postgres table `cgo_experiments`, NOT applied automatically).
Offline atomic mirror: `state/cgo/store/experiments.jsonl`.

Subcommands:
    upsert    --file <exp.json> [--store-dir <dir>] [--sync-db]
    activate  <exp_id> [--pass-bar <expr>] [--start-date YYYY-MM-DD] [--eval-date YYYY-MM-DD] [--store-dir <dir>]
    status    <exp_id> <new_status> [--date YYYY-MM-DD] [--evidence <path>] [--store-dir <dir>]
    list      [--status <st>] [--store-dir <dir>]
    due       [--date YYYY-MM-DD] [--store-dir <dir>] [--no-persist]
    export-arms [--store-dir <dir>] [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BKK = timezone(timedelta(hours=7))
DEFAULT_STORE_DIR = ROOT / "state" / "cgo" / "store"
EXPERIMENTS_FILENAME = "experiments.jsonl"
SCHEMA_PATH = ROOT / "schemas" / "cgo_experiments_124.sql"

EXP_ID_RE = re.compile(r"^K-(\d{8})-(\d{3})$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

COLUMNS = (
    "exp_id",
    "source_ref",
    "lane",
    "channel_or_scope",
    "owner_role",
    "axis",
    "hypothesis",
    "baseline_arm",
    "candidate_arm",
    "metric_primary",
    "pass_bar_expr",
    "rollback_rule",
    "guardrails",
    "sample_size_target",
    "sample_size_done",
    "confounder_tag",
    "grant_id",
    "real_cash_usd",
    "free_credit_used",
    "sub_quota_note",
    "start_date_th",
    "eval_date_th",
    "evergreen_eval_date_th",
    "status",
    "last_checked_th",
    "evidence_path",
)

VALID_STATUSES = (
    "draft",
    "pending",
    "active",
    "evergreen_watch",
    "passed",
    "failed",
    "rolled_back",
    "archived",
)
UNSTARTED_STATUSES = frozenset({"draft", "pending"})
ACTIVE_STATUSES = frozenset({"active", "evergreen_watch"})

VIDEO_LANES = frozenset({"cmo", "video", "content", "tiktok", "youtube"})
VIDEO_SCOPE_PREFIXES = ("black_liquidity", "mypasakon", "jadetally", "tiktok", "youtube", "yt_", "tt_")

UNSTARTED_TTL_DAYS = 14
NON_VIDEO_OVERDUE_DAYS = 3
EVERGREEN_D7_D3_RATIO = 1.40
EVERGREEN_SEARCH_PCT = 20.0
EVERGREEN_SAVES_PER_1K = 15.0
EVERGREEN_SHIELD_DAYS = 30


def today_bkk() -> str:
    return datetime.now(BKK).strftime("%Y-%m-%d")


def _parse_date(raw: Any) -> date | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not DATE_RE.fullmatch(s):
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def _exp_created_date(exp_id: str) -> date | None:
    m = EXP_ID_RE.fullmatch(str(exp_id or "").strip())
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def validate_exp_id(exp_id: str) -> str:
    s = str(exp_id or "").strip()
    if not EXP_ID_RE.fullmatch(s):
        raise ValueError(f"invalid exp_id {exp_id!r}: expected K-YYYYMMDD-NNN")
    _ = datetime.strptime(s[2:10], "%Y%m%d")
    return s


def _opt_int(val: Any, default: int | None = None) -> int | None:
    if val is None or isinstance(val, bool) or val == "":
        return default
    return int(val)


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    return float(val)


def _opt_date_str(val: Any, field: str) -> str | None:
    if val is None or str(val).strip() == "":
        return None
    s = str(val).strip()
    if _parse_date(s) is None:
        raise ValueError(f"invalid date for {field}: {val!r} (expected YYYY-MM-DD)")
    return s


def normalize_experiment(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize one experiment row covering all 26 schema columns."""
    exp_id = validate_exp_id(str(raw.get("exp_id") or ""))
    status = str(raw.get("status") or "draft").strip().lower()
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid status {status!r}; allowed: {', '.join(VALID_STATUSES)}")

    pass_bar_raw = raw.get("pass_bar_expr")
    pass_bar = str(pass_bar_raw).strip() if pass_bar_raw is not None and str(pass_bar_raw).strip() != "" else None
    if status == "active" and not pass_bar:
        raise ValueError(f"exp {exp_id}: non-null pass_bar_expr is required before status -> active")

    row: dict[str, Any] = {
        "exp_id": exp_id,
        "source_ref": str(raw.get("source_ref") or "").strip(),
        "lane": str(raw.get("lane") or "").strip().lower(),
        "channel_or_scope": str(raw.get("channel_or_scope") or "").strip(),
        "owner_role": str(raw.get("owner_role") or "").strip().lower(),
        "axis": str(raw.get("axis") or "").strip(),
        "hypothesis": str(raw.get("hypothesis") or "").strip(),
        "baseline_arm": str(raw.get("baseline_arm") or "").strip(),
        "candidate_arm": str(raw.get("candidate_arm") or "").strip(),
        "metric_primary": str(raw.get("metric_primary") or "").strip(),
        "pass_bar_expr": pass_bar,
        "rollback_rule": str(raw.get("rollback_rule") or "").strip(),
        "guardrails": str(raw.get("guardrails") or "").strip(),
        "sample_size_target": _opt_int(raw.get("sample_size_target"), None),
        "sample_size_done": int(_opt_int(raw.get("sample_size_done"), 0) or 0),
        "confounder_tag": str(raw.get("confounder_tag") or "").strip(),
        "grant_id": str(raw.get("grant_id") or "").strip(),
        "real_cash_usd": _opt_float(raw.get("real_cash_usd")),
        "free_credit_used": _opt_float(raw.get("free_credit_used")),
        "sub_quota_note": str(raw.get("sub_quota_note") or "").strip(),
        "start_date_th": _opt_date_str(raw.get("start_date_th"), "start_date_th"),
        "eval_date_th": _opt_date_str(raw.get("eval_date_th"), "eval_date_th"),
        "evergreen_eval_date_th": _opt_date_str(raw.get("evergreen_eval_date_th"), "evergreen_eval_date_th"),
        "status": status,
        "last_checked_th": _opt_date_str(raw.get("last_checked_th"), "last_checked_th"),
        "evidence_path": str(raw.get("evidence_path") or "").strip(),
    }
    return row


def is_video_experiment(exp: Mapping[str, Any]) -> bool:
    """True when an experiment targets a video channel/lane (eligible for latest.yaml arm injection)."""
    lane = str(exp.get("lane") or "").strip().lower()
    scope = str(exp.get("channel_or_scope") or "").strip().lower()
    if lane in VIDEO_LANES:
        return True
    if any(scope == p or scope.startswith(p + ":") or scope.startswith(p + "/") for p in VIDEO_SCOPE_PREFIXES):
        return True
    return False


def experiments_path(store_dir: Path = DEFAULT_STORE_DIR) -> Path:
    return Path(store_dir) / EXPERIMENTS_FILENAME


def load_experiments_with_errors(store_dir: Path = DEFAULT_STORE_DIR) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load valid experiment rows and report any malformed JSON/schema lines without raising."""
    path = experiments_path(store_dir)
    if not path.is_file():
        return [], []
    out: list[dict[str, Any]] = []
    bad_lines: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError("expected JSON object")
            out.append(normalize_experiment(obj))
        except (ValueError, TypeError) as exc:
            bad_lines.append({"line_no": line_no, "reason": f"{type(exc).__name__}: {exc}"})
    out.sort(key=lambda r: r["exp_id"])
    return out, bad_lines


def load_experiments(store_dir: Path = DEFAULT_STORE_DIR) -> list[dict[str, Any]]:
    rows, _bad = load_experiments_with_errors(store_dir)
    return rows


def save_experiments(store_dir: Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    path = experiments_path(store_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    by_id: dict[str, dict[str, Any]] = {}
    for r in rows:
        norm = normalize_experiment(r)
        by_id[norm["exp_id"]] = norm
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for exp_id in sorted(by_id):
            fh.write(json.dumps(by_id[exp_id], ensure_ascii=False) + "\n")
    os.replace(tmp, path)
    return path


def _require_db_url() -> str:
    url = os.environ.get("ORG_DB_URL", "").strip()
    if not url:
        raise RuntimeError("ORG_DB_URL is required when --sync-db is specified")
    return url


def _guard_no_bad_lines(store_dir: Path, bad_lines: list[dict[str, Any]]) -> None:
    if bad_lines:
        first = bad_lines[0]
        raise ValueError(
            f"refusing to overwrite {experiments_path(store_dir)}: "
            f"{len(bad_lines)} malformed line(s) (first at line {first['line_no']}: {first['reason']})"
        )


def upsert_experiment(store_dir: Path, data: Mapping[str, Any], *, sync_db: bool = False) -> dict[str, Any]:
    if sync_db:
        _require_db_url()
    loaded, bad_lines = load_experiments_with_errors(store_dir)
    _guard_no_bad_lines(store_dir, bad_lines)
    rows = {r["exp_id"]: r for r in loaded}
    exp_id = validate_exp_id(str(data.get("exp_id") or ""))
    merged = dict(rows.get(exp_id) or {})
    merged.update(data)
    norm = normalize_experiment(merged)
    rows[exp_id] = norm
    save_experiments(store_dir, rows.values())
    if sync_db:
        sync_postgres([norm])
    return norm


def set_experiment_status(
    store_dir: Path,
    exp_id: str,
    new_status: str,
    *,
    date_th: str | None = None,
    pass_bar_expr: str | None = None,
    start_date_th: str | None = None,
    eval_date_th: str | None = None,
    evidence_path: str | None = None,
    sync_db: bool = False,
) -> dict[str, Any]:
    if sync_db:
        _require_db_url()
    loaded, bad_lines = load_experiments_with_errors(store_dir)
    _guard_no_bad_lines(store_dir, bad_lines)
    rows = {r["exp_id"]: r for r in loaded}
    eid = validate_exp_id(exp_id)
    if eid not in rows:
        raise KeyError(f"unknown exp_id: {eid}")
    rec = dict(rows[eid])
    rec["status"] = new_status
    if pass_bar_expr is not None:
        rec["pass_bar_expr"] = pass_bar_expr
    if start_date_th is not None:
        rec["start_date_th"] = start_date_th
    if eval_date_th is not None:
        rec["eval_date_th"] = eval_date_th
    if evidence_path is not None:
        rec["evidence_path"] = evidence_path
    rec["last_checked_th"] = date_th or today_bkk()
    norm = normalize_experiment(rec)
    rows[eid] = norm
    save_experiments(store_dir, rows.values())
    if sync_db:
        sync_postgres([norm])
    return norm


def evaluate_evergreen_shield(
    *,
    d3_views: float | None = None,
    d7_views: float | None = None,
    search_pct: float | None = None,
    saves_per_1k: float | None = None,
) -> tuple[bool, list[str]]:
    """EVERGREEN_WATCH shield: D+7/D+3 >= 1.4x OR search_pct >= 20% OR saves/1k >= 15."""
    reasons: list[str] = []
    if d3_views is not None and d7_views is not None and float(d3_views) > 0:
        ratio = float(d7_views) / float(d3_views)
        if ratio >= EVERGREEN_D7_D3_RATIO:
            reasons.append(f"d7_over_d3={ratio:.2f}x>={EVERGREEN_D7_D3_RATIO:.1f}x")
    if search_pct is not None and float(search_pct) >= EVERGREEN_SEARCH_PCT:
        reasons.append(f"search_pct={float(search_pct):.1f}%>={EVERGREEN_SEARCH_PCT:.0f}%")
    if saves_per_1k is not None and float(saves_per_1k) >= EVERGREEN_SAVES_PER_1K:
        reasons.append(f"saves_per_1k={float(saves_per_1k):.1f}>={EVERGREEN_SAVES_PER_1K:.0f}")
    return (len(reasons) > 0), reasons


def collect_exp_content_metrics(store_dir: Path = DEFAULT_STORE_DIR) -> dict[str, dict[str, float | None]]:
    """Join `content_registry.jsonl` + `content_snapshots-*.jsonl` on `exp_id` for evergreen shield checks."""
    sd = Path(store_dir)
    reg_file = sd / "content_registry.jsonl"
    if not reg_file.is_file():
        return {}
    exp_by_pk: dict[tuple[str, str], str] = {}
    for line in reg_file.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        eid = str(obj.get("exp_id") or "").strip()
        if eid:
            exp_by_pk[(str(obj.get("platform") or ""), str(obj.get("content_id") or ""))] = eid
    if not exp_by_pk:
        return {}

    snaps_by_exp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for snap_path in sorted(sd.glob("content_snapshots-*.jsonl")):
        for line in snap_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            eid = exp_by_pk.get((str(obj.get("platform") or ""), str(obj.get("content_id") or "")))
            if eid:
                snaps_by_exp[eid].append(obj)

    metrics: dict[str, dict[str, float | None]] = {}
    for eid, snaps in snaps_by_exp.items():
        snaps.sort(key=lambda x: str(x.get("snapshot_date_th") or ""))
        d3 = next((x for x in snaps if x.get("age_days") == 3 and x.get("views_or_impressions") is not None), None)
        d7 = next((x for x in snaps if x.get("age_days") == 7 and x.get("views_or_impressions") is not None), None)
        latest = snaps[-1]
        ext = latest.get("metrics_ext") if isinstance(latest.get("metrics_ext"), Mapping) else {}
        views = latest.get("views_or_impressions")
        saves = latest.get("saves")
        saves_1k = (
            round((float(saves) / float(views)) * 1000.0, 2)
            if (isinstance(saves, (int, float)) and isinstance(views, (int, float)) and float(views) > 0)
            else None
        )
        search_pct = float(ext["search_pct"]) if isinstance(ext.get("search_pct"), (int, float)) else None
        metrics[eid] = {
            "d3_views": float(d3["views_or_impressions"]) if d3 else None,
            "d7_views": float(d7["views_or_impressions"]) if d7 else None,
            "search_pct": search_pct,
            "saves_per_1k": saves_1k,
        }
    return metrics


def reconcile_experiments(
    store_dir: Path = DEFAULT_STORE_DIR,
    *,
    date_th: str | None = None,
    content_metrics_by_exp: Mapping[str, Mapping[str, Any]] | None = None,
    persist: bool = True,
    unstarted_ttl_days: int = UNSTARTED_TTL_DAYS,
    non_video_overdue_days: int = NON_VIDEO_OVERDUE_DAYS,
) -> dict[str, Any]:
    """Apply 14d unstarted TTL auto-archive, EVERGREEN_WATCH shield, and build `exp_due[]`."""
    eff_date_str = date_th or today_bkk()
    today = _parse_date(eff_date_str)
    if today is None:
        raise ValueError(f"invalid date_th: {eff_date_str!r}")

    rows, bad_lines = load_experiments_with_errors(store_dir)
    if not rows:
        return {
            "date_th": eff_date_str,
            "exp_due": [],
            "overdue_non_video": [],
            "auto_archived": [],
            "evergreen_shielded": [],
            "active_video_arms": [],
            "bad_lines": bad_lines,
            "bad_line_count": len(bad_lines),
            "persist_skipped": bool(bad_lines),
        }

    metrics_map = content_metrics_by_exp if content_metrics_by_exp is not None else collect_exp_content_metrics(store_dir)
    mutated = False
    exp_due: list[dict[str, Any]] = []
    overdue_non_video: list[dict[str, Any]] = []
    auto_archived: list[dict[str, Any]] = []
    evergreen_shielded: list[dict[str, Any]] = []
    active_video_arms: list[dict[str, Any]] = []

    for rec in rows:
        eid = rec["exp_id"]
        status = rec["status"]
        is_video = is_video_experiment(rec)

        # 1. 14d unstarted TTL auto-archive (draft/pending with no start_date_th)
        if status in UNSTARTED_STATUSES and not rec.get("start_date_th"):
            created = _exp_created_date(eid)
            if created is not None:
                age_days = (today - created).days
                if age_days >= unstarted_ttl_days:
                    rec["status"] = "archived"
                    rec["last_checked_th"] = eff_date_str
                    mutated = True
                    auto_archived.append({
                        "exp_id": eid,
                        "previous_status": status,
                        "age_days": age_days,
                        "reason": f"unstarted_ttl_{unstarted_ttl_days}d",
                    })
                    continue

        # 2. Active / Evergreen eval checks + EVERGREEN_WATCH shield (defer kill check to D+30)
        if status == "active":
            eval_dt = _parse_date(rec.get("eval_date_th"))
            if eval_dt is not None and today >= eval_dt:
                m = metrics_map.get(eid) or {}
                shielded, shield_reasons = evaluate_evergreen_shield(
                    d3_views=m.get("d3_views"),
                    d7_views=m.get("d7_views"),
                    search_pct=m.get("search_pct"),
                    saves_per_1k=m.get("saves_per_1k"),
                )
                if shielded:
                    start_dt = _parse_date(rec.get("start_date_th"))
                    if start_dt is not None:
                        deferred_dt = start_dt + timedelta(days=EVERGREEN_SHIELD_DAYS)
                        if deferred_dt <= today:
                            deferred_dt = today + timedelta(days=EVERGREEN_SHIELD_DAYS)
                    else:
                        deferred_dt = today + timedelta(days=EVERGREEN_SHIELD_DAYS)
                    rec["status"] = "evergreen_watch"
                    rec["evergreen_eval_date_th"] = deferred_dt.isoformat()
                    rec["last_checked_th"] = eff_date_str
                    status = "evergreen_watch"
                    mutated = True
                    evergreen_shielded.append({
                        "exp_id": eid,
                        "deferred_to": rec["evergreen_eval_date_th"],
                        "reasons": shield_reasons,
                    })
                else:
                    overdue_days = max(0, (today - eval_dt).days)
                    flag_overdue = (not is_video) and overdue_days > non_video_overdue_days
                    item = {
                        "exp_id": eid,
                        "lane": rec["lane"],
                        "channel_or_scope": rec["channel_or_scope"],
                        "owner_role": rec["owner_role"],
                        "status": status,
                        "eval_date_th": rec["eval_date_th"],
                        "overdue_days": overdue_days,
                        "is_video": is_video,
                        "owner_overdue_flag": flag_overdue,
                        "flag_reason": f"non_video_overdue_{overdue_days}d" if flag_overdue else None,
                        "metric_primary": rec["metric_primary"],
                        "pass_bar_expr": rec["pass_bar_expr"],
                    }
                    exp_due.append(item)
                    if flag_overdue:
                        overdue_non_video.append(item)
        elif status == "evergreen_watch":
            eg_dt = _parse_date(rec.get("evergreen_eval_date_th"))
            if eg_dt is not None and today >= eg_dt:
                overdue_days = max(0, (today - eg_dt).days)
                flag_overdue = (not is_video) and overdue_days > non_video_overdue_days
                item = {
                    "exp_id": eid,
                    "lane": rec["lane"],
                    "channel_or_scope": rec["channel_or_scope"],
                    "owner_role": rec["owner_role"],
                    "status": status,
                    "eval_date_th": rec["evergreen_eval_date_th"],
                    "overdue_days": overdue_days,
                    "is_video": is_video,
                    "owner_overdue_flag": flag_overdue,
                    "flag_reason": f"non_video_overdue_{overdue_days}d" if flag_overdue else None,
                    "metric_primary": rec["metric_primary"],
                    "pass_bar_expr": rec["pass_bar_expr"],
                }
                exp_due.append(item)
                if flag_overdue:
                    overdue_non_video.append(item)

        # 3. Active video arms for injection into state/cgo/daily-intel/latest.yaml
        if rec["status"] in ACTIVE_STATUSES and is_video:
            active_video_arms.append({
                "exp_id": rec["exp_id"],
                "channel_or_scope": rec["channel_or_scope"],
                "owner_role": rec["owner_role"],
                "axis": rec["axis"],
                "baseline_arm": rec["baseline_arm"],
                "candidate_arm": rec["candidate_arm"],
                "metric_primary": rec["metric_primary"],
                "pass_bar_expr": rec["pass_bar_expr"],
                "start_date_th": rec["start_date_th"],
                "eval_date_th": rec["eval_date_th"],
                "evergreen_eval_date_th": rec["evergreen_eval_date_th"],
                "status": rec["status"],
            })

    persist_skipped = False
    if mutated and persist:
        if bad_lines:
            # Never overwrite experiments.jsonl while malformed lines are present.
            persist_skipped = True
        else:
            save_experiments(store_dir, rows)
    elif bad_lines:
        persist_skipped = True

    return {
        "date_th": eff_date_str,
        "exp_due": exp_due,
        "overdue_non_video": overdue_non_video,
        "auto_archived": auto_archived,
        "evergreen_shielded": evergreen_shielded,
        "active_video_arms": active_video_arms,
        "bad_lines": bad_lines,
        "bad_line_count": len(bad_lines),
        "persist_skipped": persist_skipped,
    }


def _is_missing_table_error(exc: Exception) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "undefinedtable" in name:
        return True
    if "cgo_experiments" in msg and ("does not exist" in msg or "no such table" in msg or "undefined table" in msg):
        return True
    return False


def sync_postgres(rows: Iterable[Mapping[str, Any]], *, conn: Any | None = None) -> dict[str, int]:
    """Idempotently upsert rows into Postgres Hub (`ORG_DB_URL`). Never runs DDL / CREATE TABLE."""
    items = [normalize_experiment(r) for r in rows]
    cols_sql = ", ".join(COLUMNS)
    placeholders = ", ".join("?" for _ in COLUMNS)
    updates = ", ".join(f"{c}=EXCLUDED.{c}" for c in COLUMNS if c != "exp_id")
    sql = (
        f"INSERT INTO cgo_experiments ({cols_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT (exp_id) DO UPDATE SET {updates}"
    )

    def _run_with(active_conn: Any) -> None:
        try:
            for item in items:
                active_conn.execute(sql, tuple(item[c] for c in COLUMNS))
        except Exception as exc:
            if _is_missing_table_error(exc):
                raise RuntimeError(
                    "table cgo_experiments is missing; apply schemas/cgo_experiments_124.sql via a CEO card first"
                ) from exc
            raise

    if conn is not None:
        _run_with(conn)
    else:
        _require_db_url()
        from lib import db

        with db.get_conn() as db_conn:
            _run_with(db_conn)
    return {"experiments_synced": len(items)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    pu = sub.add_parser("upsert")
    pu.add_argument("--file", type=Path, required=True)
    pu.add_argument("--store-dir", type=Path, default=DEFAULT_STORE_DIR)
    pu.add_argument("--sync-db", action="store_true")

    pa = sub.add_parser("activate")
    pa.add_argument("exp_id")
    pa.add_argument("--pass-bar", default=None)
    pa.add_argument("--start-date", default=None)
    pa.add_argument("--eval-date", default=None)
    pa.add_argument("--date", default=None)
    pa.add_argument("--store-dir", type=Path, default=DEFAULT_STORE_DIR)
    pa.add_argument("--sync-db", action="store_true")

    ps = sub.add_parser("status")
    ps.add_argument("exp_id")
    ps.add_argument("new_status", choices=VALID_STATUSES)
    ps.add_argument("--date", default=None)
    ps.add_argument("--evidence", default=None)
    ps.add_argument("--store-dir", type=Path, default=DEFAULT_STORE_DIR)
    ps.add_argument("--sync-db", action="store_true")

    pl = sub.add_parser("list")
    pl.add_argument("--status", default=None, choices=VALID_STATUSES)
    pl.add_argument("--store-dir", type=Path, default=DEFAULT_STORE_DIR)

    pd = sub.add_parser("due")
    pd.add_argument("--date", default=None)
    pd.add_argument("--store-dir", type=Path, default=DEFAULT_STORE_DIR)
    pd.add_argument("--no-persist", action="store_true")

    pe = sub.add_parser("export-arms")
    pe.add_argument("--date", default=None)
    pe.add_argument("--store-dir", type=Path, default=DEFAULT_STORE_DIR)

    args = ap.parse_args(argv)
    try:
        if args.command == "upsert":
            data = json.loads(args.file.read_text(encoding="utf-8"))
            out: Any = upsert_experiment(args.store_dir, data, sync_db=args.sync_db)
        elif args.command == "activate":
            out = set_experiment_status(
                args.store_dir,
                args.exp_id,
                "active",
                date_th=args.date,
                pass_bar_expr=args.pass_bar,
                start_date_th=args.start_date or args.date,
                eval_date_th=args.eval_date,
                sync_db=args.sync_db,
            )
        elif args.command == "status":
            out = set_experiment_status(
                args.store_dir,
                args.exp_id,
                args.new_status,
                date_th=args.date,
                evidence_path=args.evidence,
                sync_db=args.sync_db,
            )
        elif args.command == "list":
            rows = load_experiments(args.store_dir)
            out = [r for r in rows if args.status is None or r["status"] == args.status]
        elif args.command == "due":
            out = reconcile_experiments(args.store_dir, date_th=args.date, persist=not args.no_persist)
        else:
            res = reconcile_experiments(args.store_dir, date_th=args.date, persist=False)
            out = res["active_video_arms"]
    except (RuntimeError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
