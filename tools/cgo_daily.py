#!/usr/bin/env python3
"""Zero-model daily CGO viral-loop pipeline (pull -> digest -> conditional 00:30+ wake).

Shared pipeline for CGO (`state/cgo/daily-digest-YYYY-MM-DD.json`) and CMO
(`state/cgo/daily/YYYY-MM-DD/`). Zero AI tokens. All thresholds come from `config/cgo-daily.yaml`.

Subcommands:
    python -m tools.cgo_daily pull   [--date YYYY-MM-DD] [--config <yaml>] [--dry-run] [--json]
    python -m tools.cgo_daily digest [--date YYYY-MM-DD] [--config <yaml>] [--json]
    python -m tools.cgo_daily wake   [--date YYYY-MM-DD] [--config <yaml>] [--wait-for-pull] [--dry-run] [--json]

Safety invariants:
- Never solves a captcha (exit 3) and never signs in (exit 4); alerts CGO once per issue per day.
- Never requests extra YouTube OAuth scopes or writes Reporting API jobs (strictly read-only).
- Every missing metric is written as `null` plus an explicit `reason` (never fabricated as 0).
- Pull failures always wake CGO once the pull ends (00:30+ TH, never treated as "no changes").
- Uses existing browser locks inside `tools/bl_studio_pull.py` (`--wait-lock 1800`).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Callable, Iterator, Mapping, Sequence

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_CONFIG_PATH = ROOT / "config" / "cgo-daily.yaml"
BKK = timezone(timedelta(hours=7))

EXIT_CAPTCHA = 3
EXIT_SIGNED_OUT = 4

_HASHTAG_TOKEN_RE = re.compile(r"#[^\s#]+")
_GLUED_HASHTAG_RE = re.compile(r"#[A-Za-z0-9_\u0E00-\u0E7F]+#[A-Za-z0-9_\u0E00-\u0E7F]+")
_MALFORMED_HASHTAG_RE = re.compile(r"#(?:$|[!?,.:;()\[\]{}\"']|[^\s#]*[!@$%^&*()+=\\|<>/]+)")
_PULL_DATE_RE = re.compile(r"^pull-(\d{4}-\d{2}-\d{2})\.(json|csv)$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SNOWFLAKE_ID_RE = re.compile(r"^\d{18,20}$")
_MIN_EPOCH_TS = 1_451_606_400  # 2016-01-01T00:00:00Z
_MAX_EPOCH_TS = 2_524_608_000  # 2050-01-01T00:00:00Z
_CSV_FLOAT_FIELDS = (
    "duration_s",
    "avg_watch_time_s",
    "watched_full_video_pct",
    "hold_3s_pct",
    "hold_5s_pct",
    "hold_10s_pct",
    "drop_3s_to_5s_pts",
)
_CSV_INT_FIELDS = (
    "views",
    "likes",
    "comments",
    "shares",
    "saves",
    "new_followers",
)


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"invalid YAML config at {path}")
    return raw


def _today_bkk(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(BKK).strftime("%Y-%m-%d")


def _parse_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_epoch_utc(raw: Any) -> datetime | None:
    """Parse Unix epoch seconds (or milliseconds when > 1e12) within a sane 2016-2050 window."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if not s or not re.fullmatch(r"\d+(?:\.\d+)?", s):
            return None
        val = float(s)
    elif isinstance(raw, (int, float)):
        val = float(raw)
    else:
        return None
    if val > 1_000_000_000_000.0:
        val /= 1000.0
    if not (_MIN_EPOCH_TS <= val <= _MAX_EPOCH_TS):
        return None
    return datetime.fromtimestamp(val, tz=timezone.utc)


def _decode_tiktok_snowflake_utc(video_id: Any) -> datetime | None:
    """Decode exact UTC creation time embedded in a TikTok 19-digit Snowflake ID (`int(id) >> 32`)."""
    s = str(video_id or "").strip()
    if not _SNOWFLAKE_ID_RE.fullmatch(s):
        return None
    ts = int(s) >> 32
    if not (_MIN_EPOCH_TS <= ts <= _MAX_EPOCH_TS):
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def _resolve_post_time_utc(video: Mapping[str, Any]) -> tuple[datetime | None, bool]:
    """Return `(post_dt_utc, has_exact_timestamp)` using ISO/epoch -> Snowflake ID -> date-only fallback."""
    date_only_candidate: str | None = None
    for key in ("post_time_utc", "published_at", "create_time_utc", "create_time"):
        raw = video.get(key)
        if raw is None or isinstance(raw, bool) or str(raw).strip() == "":
            continue
        if isinstance(raw, (int, float)):
            ep = _parse_epoch_utc(raw)
            if ep is not None:
                return ep, True
            continue
        s = str(raw).strip()
        if _DATE_ONLY_RE.fullmatch(s):
            if date_only_candidate is None:
                date_only_candidate = s
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            ep = _parse_epoch_utc(s)
            if ep is not None:
                return ep, True
            continue
        dt = _parse_utc(s)
        if dt is not None:
            return dt, True

    sf_dt = _decode_tiktok_snowflake_utc(video.get("video_id"))
    if sf_dt is not None:
        return sf_dt, True

    if date_only_candidate is None:
        raw_pd = str(video.get("post_date") or "").strip()
        if _DATE_ONLY_RE.fullmatch(raw_pd):
            date_only_candidate = raw_pd
    if date_only_candidate is not None:
        d = datetime.strptime(date_only_candidate, "%Y-%m-%d").date()
        return datetime(d.year, d.month, d.day, tzinfo=BKK).astimezone(timezone.utc), False

    return None, False


def _compute_maturity(
    post_dt: datetime | None,
    has_exact_ts: bool,
    ref_now: datetime,
    *,
    d1_age_days: int = 1,
    d3_age_days: int = 3,
    d7_age_days: int = 7,
    d30_age_days: int = 30,
) -> dict[str, Any]:
    """Compute D+1/D+3/D+7/D+30 maturity by exact elapsed hours, guarding pre-noon date-only posts."""
    if post_dt is None:
        return {
            "age_hours": None,
            "age_days": None,
            "d1_mature": False,
            "d3_mature": False,
            "d7_mature": False,
            "d30_mature": False,
            "maturity_source": "missing",
        }
    if has_exact_ts:
        age_h = (ref_now - post_dt).total_seconds() / 3600.0
        elapsed_days = int(age_h // 24.0) if age_h >= 0 else None
        return {
            "age_hours": age_h,
            "age_days": elapsed_days,
            "d1_mature": age_h >= d1_age_days * 24.0,
            "d3_mature": age_h >= d3_age_days * 24.0,
            "d7_mature": age_h >= d7_age_days * 24.0,
            "d30_mature": age_h >= d30_age_days * 24.0,
            "maturity_source": "elapsed_hours",
        }
    now_bkk = ref_now.astimezone(BKK)
    cal_days = (now_bkk.date() - post_dt.astimezone(BKK).date()).days
    if cal_days > 0 and now_bkk.hour < 12:
        eff_days = cal_days - 1
        source = "calendar_date_pre_noon_guard"
    else:
        eff_days = cal_days
        source = "calendar_date"
    return {
        "age_hours": None,
        "age_days": eff_days,
        "d1_mature": eff_days >= d1_age_days,
        "d3_mature": eff_days >= d3_age_days,
        "d7_mature": eff_days >= d7_age_days,
        "d30_mature": eff_days >= d30_age_days,
        "maturity_source": source,
    }


def _resolve_path(root: Path, raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (root / p)


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(data), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def _load_alerts_state(path: Path) -> dict[str, Any]:
    obj = _read_json(path) or {}
    if not isinstance(obj.get("sent_keys"), list):
        obj["sent_keys"] = []
    return obj


def _save_alerts_state(path: Path, state: Mapping[str, Any]) -> None:
    _write_json_atomic(path, state)


def _default_send_cgo_letter(subject: str, body: str, *, role: str = "cgo", preferred_sid: str = "") -> bool:
    """Deliver a system letter directly to CGO's mailbox + wake (zero C-level spoofing)."""
    from lib import mailbox
    from tools import agent_transport, mail_wake

    locks_dir = ROOT / "state" / "locks"
    sid = ""
    active_file = locks_dir / f"{role}-active"
    if active_file.is_file():
        sid = active_file.read_text(encoding="utf-8", errors="ignore").strip()
    if not sid and preferred_sid:
        if (locks_dir / f"{role}-{preferred_sid}.paseo").is_file() or (locks_dir / f"{role}-{preferred_sid}.lock").is_file():
            sid = preferred_sid
    if not sid:
        return False
    mailbox.send(role, sid, body, "system", "cgo-daily", kind="report", subject=subject)
    woke = agent_transport.paseo_wake(role, sid, "CGO-DAILY", "cgo_daily")
    if woke is None:
        try:
            mail_wake.wake(f"{role}-{sid}", "CGO-DAILY")
        except Exception:
            pass
    return True


def _send_alert_once(
    alerts_path: Path,
    dedupe_key: str,
    subject: str,
    body: str,
    *,
    role: str = "cgo",
    preferred_sid: str = "",
    sender_fn: Callable[[str, str], bool] | None = None,
) -> bool:
    state = _load_alerts_state(alerts_path)
    sent_keys = set(str(k) for k in state.get("sent_keys") or ())
    if dedupe_key in sent_keys:
        return False
    ok = (
        bool(sender_fn(subject, body))
        if sender_fn is not None
        else _default_send_cgo_letter(subject, body, role=role, preferred_sid=preferred_sid)
    )
    if ok:
        sent_keys.add(dedupe_key)
        state["sent_keys"] = sorted(sent_keys)
        _save_alerts_state(alerts_path, state)
    return ok


def _normalize_retention_curve(raw_curve: Any, duration_s: float | None = None) -> list[tuple[float, float]]:
    """Return sorted `[(t_seconds, pct), ...]`; handles both seconds and milliseconds `t_s`."""
    if not isinstance(raw_curve, list) or not raw_curve:
        return []
    pts: list[tuple[float, float]] = []
    for entry in raw_curve:
        if not isinstance(entry, Mapping):
            continue
        t_val = entry.get("t_s")
        p_val = entry.get("pct")
        if t_val is None or p_val is None:
            continue
        try:
            t_f = float(t_val)
            p_f = float(p_val)
        except (TypeError, ValueError):
            continue
        pts.append((t_f, p_f))
    if not pts:
        return []
    max_t = max(t for t, _ in pts)
    is_ms = max_t > 1000.0 or (duration_s is not None and duration_s > 0 and max_t > duration_s * 10.0)
    if is_ms:
        pts = [(t / 1000.0, p) for t, p in pts]
    pts.sort(key=lambda x: x[0])
    return pts


def _pct_at_second(pts: list[tuple[float, float]], target_s: float) -> float | None:
    if not pts:
        return None
    best = min(pts, key=lambda x: abs(x[0] - target_s))
    return best[1] if abs(best[0] - target_s) <= 0.6 else None


def _video_retention_metrics(video: Mapping[str, Any]) -> dict[str, Any]:
    """Extract hold_3s_pct, hold_5s_pct, hold_10s_pct, and positive drop_3s_to_5s_pts (or None + reason)."""
    dur = video.get("duration_s")
    dur_f = float(dur) if isinstance(dur, (int, float)) else None
    pts = _normalize_retention_curve(video.get("retention_curve"), duration_s=dur_f)

    h3 = video.get("hold_3s_pct")
    if not isinstance(h3, (int, float)):
        h3 = _pct_at_second(pts, 3.0)
    h5 = video.get("hold_5s_pct")
    if not isinstance(h5, (int, float)):
        h5 = _pct_at_second(pts, 5.0)
    h10 = video.get("hold_10s_pct")
    if not isinstance(h10, (int, float)):
        h10 = _pct_at_second(pts, 10.0)

    drop_raw = video.get("drop_3s_to_5s_pts")
    if isinstance(drop_raw, (int, float)):
        # Live bl_studio_pull stores hold_5s - hold_3s (negative means drop); convert to positive drop pts.
        drop_pts = round(max(0.0, -float(drop_raw)) if float(drop_raw) <= 0 else float(drop_raw), 2)
        if h3 is not None and h5 is not None:
            drop_pts = round(float(h3) - float(h5), 2)
    elif h3 is not None and h5 is not None:
        drop_pts = round(float(h3) - float(h5), 2)
    else:
        drop_pts = None

    hold_10_over_3 = (
        round(float(h10) / float(h3), 4)
        if (isinstance(h10, (int, float)) and isinstance(h3, (int, float)) and float(h3) > 0)
        else None
    )
    return {
        "hold_3s_pct": round(float(h3), 2) if isinstance(h3, (int, float)) else None,
        "hold_5s_pct": round(float(h5), 2) if isinstance(h5, (int, float)) else None,
        "hold_10s_pct": round(float(h10), 2) if isinstance(h10, (int, float)) else None,
        "drop_3s_to_5s_pts": drop_pts,
        "hold_10s_over_3s": hold_10_over_3,
    }


def _has_real_penalty(video: Mapping[str, Any]) -> bool:
    """True iff video is genuinely flagged FYP-ineligible or carries a non-zero penalty.

    Guards against false positives from clean dicts like
    `{"type": 0, "source": 0, "trigger": 0, "is_adult_group": False}` (truthy in Python!).
    """
    if video.get("fyp_ineligible") is True:
        return True
    pen = video.get("penalty")
    if not isinstance(pen, Mapping):
        if isinstance(pen, bool):
            return pen
        if isinstance(pen, (int, float)):
            return pen > 0
        if isinstance(pen, str):
            s = pen.strip().lower()
            return s not in ("", "0", "false", "none", "null")
        return False
    if pen.get("is_adult_group") is True:
        return True
    for k in ("type", "source", "trigger", "penalty_type", "penalty_source", "penalty_trigger"):
        val = pen.get(k)
        if val is None or isinstance(val, bool):
            continue
        try:
            if float(val) > 0:
                return True
        except (TypeError, ValueError):
            if str(val).strip().lower() not in ("", "0", "false", "none", "null"):
                return True
    return False


def _check_hashtags(text: str, *, max_tags: int) -> list[str]:
    issues: list[str] = []
    if not text:
        return issues
    if _GLUED_HASHTAG_RE.search(text):
        issues.append("glued_hashtags")
    # Ignore trailing incomplete hashtag when text is truncated at caption_80 (80 chars).
    scan_text = text
    if len(text) == 80 and "#" in text.rsplit(" ", 1)[-1]:
        scan_text = text.rsplit("#", 1)[0]
    tags = _HASHTAG_TOKEN_RE.findall(scan_text)
    if len(tags) > max_tags:
        issues.append(f"too_many_hashtags:{len(tags)}>{max_tags}")
    if _MALFORMED_HASHTAG_RE.search(scan_text):
        issues.append("malformed_hashtag")
    return issues


def _find_latest_pull(out_dir: Path, target_date: str) -> Path | None:
    exact = out_dir / f"pull-{target_date}.json"
    if exact.is_file():
        return exact
    return None


def _parse_bool_cell(raw: Any) -> bool | None:
    if raw is None or str(raw).strip() == "":
        return None
    s = str(raw).strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no"):
        return False
    return None


def _read_pull_csv(path: Path, snap_date: str) -> dict[str, Any] | None:
    """Load a prior `pull-YYYY-MM-DD.csv` snapshot into the normalized pull JSON dict shape."""
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            for raw in csv.DictReader(fh):
                if not raw:
                    continue
                vid = str(raw.get("video_id") or "").strip()
                if not vid:
                    continue
                item: dict[str, Any] = {
                    "video_id": vid,
                    "post_time_utc": (raw.get("post_time_utc") or "").strip() or None,
                    "caption_80": raw.get("caption_80") or raw.get("caption") or "",
                }
                for key in _CSV_INT_FIELDS:
                    val = str(raw.get(key) or "").strip()
                    if val != "":
                        try:
                            item[key] = int(float(val))
                        except ValueError:
                            pass
                for key in _CSV_FLOAT_FIELDS:
                    val = str(raw.get(key) or "").strip()
                    if val != "":
                        try:
                            item[key] = float(val)
                        except ValueError:
                            pass
                srch = str(raw.get("traffic_search_pct") or "").strip()
                if srch != "":
                    try:
                        item["traffic_sources"] = {"search": float(srch)}
                    except ValueError:
                        pass
                fyp_val = _parse_bool_cell(raw.get("fyp_ineligible"))
                if fyp_val is not None:
                    item["fyp_ineligible"] = fyp_val
                if raw.get("fyp_ineligible_reason"):
                    item["fyp_ineligible_reason"] = str(raw["fyp_ineligible_reason"])
                older_val = _parse_bool_cell(raw.get("older_than_30d"))
                if older_val is not None:
                    item["older_than_30d"] = older_val
                pen: dict[str, Any] = {}
                for pk, col in (("type", "penalty_type"), ("source", "penalty_source"), ("trigger", "penalty_trigger")):
                    cv = str(raw.get(col) or "").strip()
                    if cv != "":
                        pen[pk] = cv
                if pen:
                    item["penalty"] = pen
                rows.append(item)
    except OSError:
        return None
    if not rows:
        return None
    return {"pull_date": snap_date, "videos": rows, "source_format": "csv"}


def _read_pull_snapshot(path: Path, snap_date: str) -> dict[str, Any] | None:
    if path.suffix.lower() == ".json":
        obj = _read_json(path)
        if not isinstance(obj, dict):
            return None
        videos = obj.get("videos")
        if not isinstance(videos, list) or len(videos) == 0:
            return None
        return obj
    if path.suffix.lower() == ".csv":
        return _read_pull_csv(path, snap_date)
    return None


def _snapshot_timestamp_utc(data: Mapping[str, Any], snap_date: str) -> datetime:
    for key in ("pulled_at_utc", "generated_at_utc"):
        dt = _parse_utc(data.get(key))
        if dt is not None:
            return dt
    d = datetime.strptime(snap_date, "%Y-%m-%d").date()
    return datetime(d.year, d.month, d.day, 0, 5, tzinfo=BKK).astimezone(timezone.utc)


def _find_previous_valid_pull(out_dir: Path, target_date: str, ref_now: datetime) -> dict[str, Any] | None:
    """Return the newest valid `pull-<prev>.json` (or `.csv`) strictly earlier than `target_date`."""
    if not out_dir.is_dir():
        return None
    candidates: list[tuple[str, int, str, Path]] = []
    for entry in out_dir.iterdir():
        if not entry.is_file():
            continue
        m = _PULL_DATE_RE.match(entry.name)
        if not m:
            continue
        snap_date, ext = m.group(1), m.group(2)
        if snap_date >= target_date:
            continue
        candidates.append((snap_date, 1 if ext == "json" else 0, ext, entry))
    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
    for snap_date, _rank, ext, path in candidates:
        data = _read_pull_snapshot(path, snap_date)
        if data is None:
            continue
        snap_dt = _snapshot_timestamp_utc(data, snap_date)
        stale_h = round(max(0.0, (ref_now - snap_dt).total_seconds() / 3600.0), 2)
        return {
            "path": path,
            "date": snap_date,
            "format": ext,
            "data": data,
            "snapshot_at_utc": snap_dt.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "stale_hours": stale_h,
        }
    return None


def _find_d3_views_snapshot(out_dir: Path, video_id: str, post_dt: datetime, d3_age_days: int) -> int | None:
    """Look up a video's views from its historical D+3 pull JSON if present."""
    d3_date = (post_dt.astimezone(BKK).date() + timedelta(days=d3_age_days)).isoformat()
    cand = out_dir / f"pull-{d3_date}.json"
    data = _read_json(cand)
    if not data:
        return None
    for v in data.get("videos") or ():
        if isinstance(v, Mapping) and str(v.get("video_id") or "") == video_id:
            vw = v.get("views")
            if isinstance(vw, (int, float)):
                return int(vw)
    return None


def parse_retention_map_csv(path: Path, *, top_n: int = 3) -> dict[str, Any]:
    """Find the steepest 1-second drops in `retention_map.csv` (or return `null` + reason)."""
    if not path.is_file():
        return {"items": None, "reason": "missing_retention_map_csv"}
    rows: list[tuple[float, float]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                t_raw = row.get("t_s") or row.get("second") or row.get("time_s")
                p_raw = row.get("pct") or row.get("retention_pct") or row.get("avg_pct")
                if t_raw is None or p_raw is None:
                    continue
                try:
                    rows.append((float(t_raw), float(p_raw)))
                except ValueError:
                    continue
    except OSError as exc:
        return {"items": None, "reason": f"retention_map_read_error:{type(exc).__name__}"}
    if len(rows) < 2:
        return {"items": None, "reason": "retention_map_insufficient_rows"}
    rows.sort(key=lambda x: x[0])
    drops: list[dict[str, Any]] = []
    for (t0, p0), (t1, p1) in zip(rows, rows[1:]):
        drop = round(p0 - p1, 2)
        if drop > 0:
            drops.append({
                "second": t0,
                "next_second": t1,
                "from_pct": round(p0, 2),
                "to_pct": round(p1, 2),
                "drop_pct": drop,
            })
    drops.sort(key=lambda d: (-d["drop_pct"], d["second"]))
    return {"items": drops[:max(1, int(top_n))], "reason": None}


def _check_yt_shorts_zero_streak(yt_data: Mapping[str, Any] | None, *, min_streak: int) -> tuple[dict[str, Any] | None, str | None]:
    """Detect >= `min_streak` consecutive YouTube Shorts with 0 views when per-video data is present."""
    if not isinstance(yt_data, Mapping):
        return None, "missing_yt_data"
    videos = yt_data.get("shorts") or yt_data.get("videos")
    if not isinstance(videos, list):
        return None, "yt_analytics_has_no_per_video_shorts_list"
    ordered = sorted(
        (v for v in videos if isinstance(v, Mapping)),
        key=lambda x: str(x.get("published_at") or x.get("post_time_utc") or ""),
        reverse=True,
    )
    streak = 0
    zero_ids: list[str] = []
    for v in ordered:
        vw = v.get("views")
        if not isinstance(vw, (int, float)):
            break
        if int(vw) == 0:
            streak += 1
            zero_ids.append(str(v.get("video_id") or v.get("id") or ""))
        else:
            break
    if streak >= min_streak:
        return {"streak": streak, "video_ids": zero_ids}, None
    return None, None


def _load_step_statuses_from_manifest(daily_dir: Path, date_str: str) -> dict[str, dict[str, Any]]:
    """Read `step_statuses` from the day's manifest.json; missing manifest counts as a failed step."""
    manifest = _read_json(daily_dir / "manifest.json")
    if isinstance(manifest, dict) and isinstance(manifest.get("step_statuses"), dict):
        return {str(k): dict(v) for k, v in manifest["step_statuses"].items() if isinstance(v, Mapping)}
    return {
        "manifest": {
            "status": "failed",
            "exit_code": None,
            "reason": f"missing_manifest_json:{date_str}",
        }
    }


def build_daily_digest(
    *,
    date_str: str,
    cfg: Mapping[str, Any],
    step_statuses: Mapping[str, Mapping[str, Any]] | None = None,
    root: Path = ROOT,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Pure-Python digest generator writing zero fabricated numbers (`null` + `reason` on missing)."""
    th = cfg.get("thresholds") or {}
    recent_h = float(th.get("recent_hours", 24))
    d1_age = int(th.get("d1_age_days", 1))
    d3_age = int(th.get("d3_age_days", 3))
    d7_age = int(th.get("d7_age_days", 7))
    d30_age = int(th.get("d30_age_days", 30))
    d3_pass_views = int(th.get("d3_pass_views", 1000))
    max_drop_pts = float(th.get("max_drop_3s_to_5s_pts", 15.0))
    min_yt_streak = int(th.get("min_yt_zero_view_streak", 2))
    max_hashtags = int(th.get("max_tiktok_hashtags", 5))
    top_drop_n = int(th.get("top_drop_seconds", 3))

    ref_now = now or datetime.now(timezone.utc)
    daily_dir = _resolve_path(root, str(cfg["daily_dir_template"]).format(date=date_str))
    digest_path = _resolve_path(root, str(cfg["digest_path_template"]).format(date=date_str))
    ret_map_path = daily_dir / str(cfg.get("retention_map_filename") or "retention_map.csv")

    statuses = (
        {str(k): dict(v) for k, v in step_statuses.items()}
        if step_statuses is not None
        else _load_step_statuses_from_manifest(daily_dir, date_str)
    )
    failed_steps = [
        {"step": k, "status": v.get("status"), "reason": v.get("reason"), "exit_code": v.get("exit_code")}
        for k, v in sorted(statuses.items())
        if v.get("status") == "failed"
    ]

    anomalies: list[dict[str, Any]] = []
    new_clips: list[dict[str, Any]] = []
    d1_due: list[dict[str, Any]] = []
    d3_due: list[dict[str, Any]] = []
    d7_due: list[dict[str, Any]] = []
    d30_due: list[dict[str, Any]] = []
    missing_data: list[dict[str, str]] = []
    accounts_summary: dict[str, Any] = {}
    captcha_channels: list[dict[str, Any]] = []

    for acct in cfg.get("tiktok_accounts") or ():
        name = str(acct["name"])
        out_dir = _resolve_path(root, str(acct["out_dir"]))
        step_key = f"tiktok_{name}"
        step_st = statuses.get(step_key) or {}
        is_captcha = (
            step_st.get("exit_code") == EXIT_CAPTCHA
            or step_st.get("reason") == "captcha"
            or step_st.get("studio_pull_status") == "captcha_fallback"
        )
        pull_path = _find_latest_pull(out_dir, date_str)
        pull_data = _read_json(pull_path) if pull_path is not None else None
        is_stale_fallback = False
        fb_meta: dict[str, Any] | None = None
        if pull_data is None and is_captcha:
            fb_meta = _find_previous_valid_pull(out_dir, date_str, ref_now)
            if fb_meta is not None:
                pull_path = fb_meta["path"]
                pull_data = fb_meta["data"]
                is_stale_fallback = True
            captcha_entry: dict[str, Any] = {
                "account": name,
                "exit_code": EXIT_CAPTCHA,
                "studio_pull_status": "captcha_fallback",
                "relay_login_needed": True,
                "fallback_available": fb_meta is not None,
                "fallback_path": str(fb_meta["path"]) if fb_meta is not None else None,
                "fallback_date": fb_meta["date"] if fb_meta is not None else None,
                "fallback_format": fb_meta["format"] if fb_meta is not None else None,
                "stale_hours": fb_meta["stale_hours"] if fb_meta is not None else None,
            }
            captcha_channels.append(captcha_entry)
            if fb_meta is not None:
                missing_data.append({
                    "source": step_key,
                    "field": "pull_json",
                    "reason": f"captcha_fallback_using_{fb_meta['date']}_stale_{fb_meta['stale_hours']}h",
                })
            else:
                missing_data.append({
                    "source": step_key,
                    "field": "pull_json",
                    "reason": "captcha_no_previous_pull",
                })
                accounts_summary[name] = {
                    "available": False,
                    "reason": "captcha_no_previous_pull",
                    "video_count": None,
                    "studio_pull_status": "captcha_fallback",
                    "is_stale_fallback": False,
                    "stale_hours": None,
                    "relay_login_needed": True,
                }
                continue
        if pull_data is None:
            missing_data.append({"source": step_key, "field": "pull_json", "reason": f"missing pull-{date_str}.json"})
            accounts_summary[name] = {"available": False, "reason": f"missing pull-{date_str}.json", "video_count": None}
            continue
        videos = [v for v in (pull_data.get("videos") or ()) if isinstance(v, Mapping)]
        if is_stale_fallback and fb_meta is not None:
            accounts_summary[name] = {
                "available": True,
                "pull_path": str(pull_path),
                "video_count": len(videos),
                "studio_pull_status": "captcha_fallback",
                "is_stale_fallback": True,
                "fallback_date": fb_meta["date"],
                "fallback_format": fb_meta["format"],
                "stale_hours": fb_meta["stale_hours"],
                "relay_login_needed": True,
            }
        else:
            accounts_summary[name] = {
                "available": True,
                "pull_path": str(pull_path),
                "video_count": len(videos),
                "studio_pull_status": "ok",
            }
        if len(videos) == 0:
            prev_st = statuses.get(step_key) or {}
            if prev_st.get("status") != "failed":
                statuses[step_key] = {
                    "status": "failed",
                    "exit_code": prev_st.get("exit_code"),
                    "reason": "empty_video_list",
                }
            if not any(f.get("step") == step_key for f in failed_steps):
                failed_steps.append({
                    "step": step_key,
                    "status": "failed",
                    "reason": statuses[step_key].get("reason"),
                    "exit_code": statuses[step_key].get("exit_code"),
                })
            missing_data.append({"source": step_key, "field": "videos", "reason": "empty_video_list"})

        for v in videos:
            vid = str(v.get("video_id") or "")
            post_dt, has_exact_ts = _resolve_post_time_utc(v)
            mat = _compute_maturity(
                post_dt,
                has_exact_ts,
                ref_now,
                d1_age_days=d1_age,
                d3_age_days=d3_age,
                d7_age_days=d7_age,
                d30_age_days=d30_age,
            )
            age_h = mat["age_hours"]
            age_days = mat["age_days"]
            age_h_rounded = round(age_h, 2) if age_h is not None else None
            views = int(v["views"]) if isinstance(v.get("views"), (int, float)) else None
            caption = str(v.get("caption") or v.get("caption_80") or "")
            ret = _video_retention_metrics(v)
            traffic = v.get("traffic_sources") if isinstance(v.get("traffic_sources"), Mapping) else {}
            search_pct = float(traffic["search"]) if isinstance(traffic.get("search"), (int, float)) else None
            new_followers = int(v["new_followers"]) if isinstance(v.get("new_followers"), (int, float)) else None
            saves = int(v["saves"]) if isinstance(v.get("saves"), (int, float)) else None

            if age_h is not None and 0 <= age_h <= recent_h:
                new_clips.append({
                    "account": name,
                    "video_id": vid,
                    "views": views,
                    "post_time_utc": v.get("post_time_utc") or (post_dt.isoformat(timespec="seconds").replace("+00:00", "Z") if post_dt else None),
                    "age_hours": age_h_rounded,
                    "d1_mature": mat["d1_mature"],
                    "maturity_source": mat["maturity_source"],
                })
                # [a] 24h anomalies
                for h_issue in _check_hashtags(caption, max_tags=max_hashtags):
                    anomalies.append({
                        "source": "tiktok",
                        "account": name,
                        "video_id": vid,
                        "kind": "hashtag_issue",
                        "detail": h_issue,
                        "value": caption,
                        "threshold": max_hashtags,
                    })
                if _has_real_penalty(v):
                    anomalies.append({
                        "source": "tiktok",
                        "account": name,
                        "video_id": vid,
                        "kind": "fyp_ineligible",
                        "detail": str(v.get("fyp_ineligible_reason") or "penalty_or_fyp_ineligible"),
                        "value": True,
                        "threshold": False,
                    })
                if ret["drop_3s_to_5s_pts"] is not None and ret["drop_3s_to_5s_pts"] > max_drop_pts:
                    anomalies.append({
                        "source": "tiktok",
                        "account": name,
                        "video_id": vid,
                        "kind": "drop_3s_to_5s",
                        "detail": f"drop {ret['drop_3s_to_5s_pts']} pts > {max_drop_pts}",
                        "value": ret["drop_3s_to_5s_pts"],
                        "threshold": max_drop_pts,
                    })

            # [a2] D+1 maturity (>= 24h elapsed, or conservative pre-noon calendar guard)
            if mat["d1_mature"] and age_days == d1_age:
                d1_due.append({
                    "account": name,
                    "video_id": vid,
                    "age_days": age_days,
                    "age_hours": age_h_rounded,
                    "d1_mature": True,
                    "maturity_source": mat["maturity_source"],
                    "views": views,
                })

            # [b] D+3
            if mat["d3_mature"] and age_days == d3_age:
                verdict = ("PASS" if views >= d3_pass_views else "FAIL") if views is not None else None
                follows_1k = (
                    round((new_followers / views) * 1000.0, 2)
                    if (new_followers is not None and views is not None and views > 0)
                    else None
                )
                d3_due.append({
                    "account": name,
                    "video_id": vid,
                    "age_days": age_days,
                    "age_hours": age_h_rounded,
                    "d3_mature": True,
                    "maturity_source": mat["maturity_source"],
                    "views": views,
                    "verdict": verdict,
                    "verdict_reason": None if verdict is not None else "missing_views",
                    "hold_10s_over_3s": ret["hold_10s_over_3s"],
                    "hold_10s_over_3s_reason": None if ret["hold_10s_over_3s"] is not None else "missing_hold_3s_or_10s",
                    "drop_3s_to_5s_pts": ret["drop_3s_to_5s_pts"],
                    "drop_reason": None if ret["drop_3s_to_5s_pts"] is not None else "missing_hold_3s_or_5s",
                    "follows_per_1k": follows_1k,
                    "follows_reason": None if follows_1k is not None else "missing_new_followers_or_zero_views",
                })

            # [c] D+7 and D+30
            if (mat["d7_mature"] and age_days == d7_age) or (mat["d30_mature"] and age_days == d30_age):
                saves_1k = (
                    round((saves / views) * 1000.0, 2)
                    if (saves is not None and views is not None and views > 0)
                    else None
                )
                d3_views = _find_d3_views_snapshot(out_dir, vid, post_dt, d3_age) if post_dt is not None else None
                ratio_30_3 = (
                    round(views / d3_views, 3)
                    if (age_days == d30_age and views is not None and d3_views is not None and d3_views > 0)
                    else None
                )
                older_than_30 = bool(v.get("older_than_30d") is True)
                if age_days == d30_age and older_than_30 and search_pct is None:
                    search_reason = "outside_bl_studio_pull_30d_analytics_window"
                    missing_data.append({
                        "source": f"tiktok_{name}",
                        "field": "d30_per_video_analytics",
                        "reason": "bl_studio_pull_skips_per_video_analytics_when_older_than_30d",
                    })
                else:
                    search_reason = None if search_pct is not None else "missing_traffic_search_pct"
                entry = {
                    "account": name,
                    "video_id": vid,
                    "age_days": age_days,
                    "age_hours": age_h_rounded,
                    "maturity_source": mat["maturity_source"],
                    "views": views,
                    "ratio_30d_over_3d": ratio_30_3,
                    "ratio_reason": (
                        None if ratio_30_3 is not None
                        else ("not_d30_yet" if age_days != d30_age else "missing_d3_snapshot")
                    ),
                    "search_pct": search_pct,
                    "search_reason": search_reason,
                    "saves_per_1k": saves_1k,
                    "saves_reason": None if saves_1k is not None else "missing_saves_or_zero_views",
                }
                if age_days == d7_age:
                    entry["d7_mature"] = True
                    d7_due.append(entry)
                else:
                    entry["d30_mature"] = True
                    d30_due.append(entry)

    # YouTube read-only check (streak anomaly if per-video Shorts list is present).
    yt_summary: dict[str, Any] = {}
    for ych in cfg.get("youtube_channels") or ():
        ch_name = str(ych["name"])
        if not ych.get("configured_in_yt_jadetally"):
            reason = str(ych.get("reason") or "not_configured_in_yt_jadetally")
            yt_summary[ch_name] = {"available": False, "reason": reason}
            missing_data.append({"source": f"yt_{ch_name}", "field": "analytics", "reason": reason})
            continue
        yt_path = daily_dir / f"yt-{ch_name}.json"
        yt_data = _read_json(yt_path)
        if yt_data is None:
            yt_summary[ch_name] = {"available": False, "reason": f"missing yt-{ch_name}.json"}
            missing_data.append({"source": f"yt_{ch_name}", "field": "analytics", "reason": f"missing yt-{ch_name}.json"})
            continue
        yt_summary[ch_name] = {"available": True, "path": str(yt_path), "summary": yt_data.get("summary")}
        streak, streak_reason = _check_yt_shorts_zero_streak(yt_data, min_streak=min_yt_streak)
        if streak is not None:
            anomalies.append({
                "source": "youtube",
                "account": ch_name,
                "video_id": ",".join(streak["video_ids"]),
                "kind": "yt_shorts_zero_views_streak",
                "detail": f"{streak['streak']} consecutive Shorts with 0 views",
                "value": streak["streak"],
                "threshold": min_yt_streak,
            })
        elif streak_reason:
            missing_data.append({"source": f"yt_{ch_name}", "field": "shorts_zero_streak", "reason": streak_reason})

    # [d] Top 3 retention drop seconds from retention_map.csv
    top_drops = parse_retention_map_csv(ret_map_path, top_n=top_drop_n)
    if top_drops["items"] is None:
        missing_data.append({"source": "retention_map", "field": "top_drop_seconds", "reason": str(top_drops["reason"])})

    rl_cfg = cfg.get("rebate_leads") or {}
    rl_name = str(rl_cfg.get("output_filename") or "rebate_leads.json")
    rl_path = daily_dir / rl_name
    rl_data = _read_json(rl_path)
    if rl_data is not None:
        rebate_leads_summary: dict[str, Any] = {
            "available": True,
            "path": str(rl_path),
            "sources": {k: (v.get("status") if isinstance(v, Mapping) else None) for k, v in (rl_data.get("sources") or {}).items()},
            "data_quality_flags": rl_data.get("data_quality_flags") or [],
        }
    else:
        rebate_leads_summary = {"available": False, "path": str(rl_path), "reason": f"missing {rl_name}"}
        missing_data.append({"source": "rebate_leads", "field": rl_name, "reason": f"missing {rl_name}"})

    ibf_name = "ib_activation_funnel.json"
    ibf_path = daily_dir / ibf_name
    ibf_data = _read_json(ibf_path)
    if ibf_data is not None:
        try:
            from tools import ib_activation_funnel

            ib_activation_funnel.validate_funnel_artifact(ibf_data)
            ib_funnel_summary: dict[str, Any] = {
                "available": True,
                "path": str(ibf_path),
                "schema_version": ibf_data.get("schema_version"),
                "sources": ibf_data.get("sources"),
                "totals": ibf_data.get("totals"),
                "by_campaign": ibf_data.get("by_campaign"),
                "wave1_pilots": ibf_data.get("wave1_pilots"),
            }
        except Exception as exc:  # noqa: BLE001 -- never abort digest on invalid funnel artifact
            ib_funnel_summary = {"available": False, "path": str(ibf_path), "reason": f"invalid:{exc}"}
            missing_data.append({"source": "ib_activation_funnel", "field": ibf_name, "reason": str(exc)})
    else:
        ib_funnel_summary = {"available": False, "path": str(ibf_path), "reason": f"missing {ibf_name}"}

    # [e] Knowledge #124 experiments due / 14d unstarted TTL / EVERGREEN_WATCH shield / >3d non-video overdue
    store_dir = _resolve_path(root, str(cfg.get("intel_store_dir") or "state/cgo/store"))
    exp_result: dict[str, Any] = {
        "exp_due": [],
        "overdue_non_video": [],
        "auto_archived": [],
        "evergreen_shielded": [],
        "active_video_arms": [],
    }
    if (store_dir / "experiments.jsonl").is_file():
        try:
            from tools import cgo_experiments

            exp_result = cgo_experiments.reconcile_experiments(
                store_dir,
                date_th=date_str,
                persist=True,
            )
            bad_lines = list(exp_result.get("bad_lines") or ())
            if bad_lines:
                first = bad_lines[0]
                missing_data.append({
                    "source": "experiments",
                    "field": "experiments.jsonl",
                    "reason": (
                        f"malformed_lines:{len(bad_lines)} "
                        f"(first line {first.get('line_no')}: {first.get('reason')}); persist skipped"
                    ),
                })
        except Exception as exc:  # noqa: BLE001 -- never abort 06:30 digest on bad experiments store
            missing_data.append({
                "source": "experiments",
                "field": "experiments.jsonl",
                "reason": f"{type(exc).__name__}: {exc}",
            })

    studio_pull_status = (
        "captcha_fallback"
        if captcha_channels
        else ("ok" if all(a.get("available") for a in accounts_summary.values()) else "degraded")
    )

    digest: dict[str, Any] = {
        "schema_version": "cgo-daily-digest.v1",
        "date": date_str,
        "generated_at_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "daily_dir": str(daily_dir),
        "studio_pull_status": studio_pull_status,
        "relay_login_needed": bool(captcha_channels),
        "captcha_channels": captcha_channels,
        "step_statuses": statuses,
        "failed_steps": failed_steps,
        "accounts": accounts_summary,
        "youtube": yt_summary,
        "new_clips": new_clips,
        "anomalies": anomalies,
        "d1_due": d1_due,
        "d3_due": d3_due,
        "d7_due": d7_due,
        "d30_due": d30_due,
        "exp_due": exp_result["exp_due"],
        "exp_overdue_non_video": exp_result["overdue_non_video"],
        "exp_auto_archived": exp_result["auto_archived"],
        "exp_evergreen_shielded": exp_result["evergreen_shielded"],
        "top_retention_drops": top_drops,
        "rebate_leads": rebate_leads_summary,
        "ib_activation_funnel": ib_funnel_summary,
        "missing_data": missing_data,
        "out_of_scope": {
            "competitor_channels": "pending_ceo_list_and_g1",
        },
    }
    _write_json_atomic(digest_path, digest)
    return digest


def _default_run_cmd(cmd: Sequence[str], *, timeout: float, grace_s: float = 30.0) -> subprocess.CompletedProcess:
    """Run subprocess with graceful SIGTERM -> grace_s wait -> SIGKILL on timeout so child finally blocks release locks."""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(ROOT),
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.communicate(timeout=grace_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        raise


def _existing_intel_date_th(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        obj = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(obj, Mapping):
        return None
    raw = str(obj.get("date_th") or "").strip()
    return raw if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw) else None


def _refresh_daily_intel(
    *,
    date_str: str,
    cfg: Mapping[str, Any],
    step_statuses: dict[str, dict[str, Any]],
    daily_dir: Path,
    root: Path,
    dry_run: bool,
) -> None:
    """Refresh the unified CGO intel store and atomically replace `latest.yaml`.

    Reuses `tools/cgo_intel_store.py` directly (no second store, no copied logic).
    Failed or missing pulls never abort later steps and never overwrite a good
    `latest.yaml` with an empty or older file.
    """
    store_dir = _resolve_path(root, str(cfg.get("intel_store_dir") or "state/cgo/store"))
    latest_path = _resolve_path(root, str(cfg.get("intel_latest_yaml") or "state/cgo/daily-intel/latest.yaml"))
    if dry_run:
        step_statuses["intel_ingest_own"] = {"status": "dry_run", "store_dir": str(store_dir), "exit_code": None, "reason": None}
        step_statuses["intel_ingest_competitors"] = {"status": "dry_run", "store_dir": str(store_dir), "exit_code": None, "reason": None}
        step_statuses["intel_score"] = {"status": "dry_run", "store_dir": str(store_dir), "exit_code": None, "reason": None}
        step_statuses["intel_export_latest"] = {"status": "dry_run", "out_path": str(latest_path), "exit_code": None, "reason": None}
        return

    from tools import cgo_intel_store

    rl_cfg = cfg.get("rebate_leads") or {}
    rl_name = str(rl_cfg.get("output_filename") or "rebate_leads.json")
    rl_path = daily_dir / rl_name
    rl_data = _read_json(rl_path) if rl_path.is_file() else None

    ingested_sources = 0
    ingest_errors: list[str] = []

    # 5a. ingest-own for each own channel whose pull of that day succeeded.
    for acct in cfg.get("tiktok_accounts") or ():
        name = str(acct["name"])
        platform = str(acct.get("platform") or "tiktok")
        src_key = f"tiktok_{name}"
        step_key = f"intel_ingest_own_{name}"
        if (step_statuses.get(src_key) or {}).get("status") != "ok":
            step_statuses[step_key] = {"status": "skipped", "exit_code": None, "reason": f"{src_key}_not_ok"}
            continue
        pull_path = _resolve_path(root, str(acct["out_dir"])) / f"pull-{date_str}.json"
        pull_data = _read_json(pull_path)
        if not isinstance(pull_data, dict):
            step_statuses[step_key] = {"status": "skipped", "exit_code": None, "reason": f"missing_pull_{date_str}"}
            continue
        videos = [v for v in (pull_data.get("videos") or ()) if isinstance(v, Mapping)]
        if not videos:
            step_statuses[step_key] = {"status": "skipped", "exit_code": None, "reason": "empty_video_list"}
            continue
        try:
            res = cgo_intel_store.ingest_own_pull(
                pull_data,
                channel_id=name,
                platform=platform,
                store_dir=store_dir,
                rebate_leads=rl_data,
                snapshot_date_th=date_str,
            )
            step_statuses[step_key] = {
                "status": "ok",
                "exit_code": 0,
                "reason": None,
                "registry_upserted": res.get("registry_upserted"),
                "snapshots_added": res.get("snapshots_added"),
            }
            ingested_sources += 1
        except Exception as exc:  # noqa: BLE001 -- never abort subsequent steps
            reason = f"{type(exc).__name__}"
            ingest_errors.append(f"{step_key}:{reason}")
            step_statuses[step_key] = {"status": "failed", "exit_code": None, "reason": reason}

    # 5b. ingest-competitors when a competitor pull of that day exists with items.
    cf_out = daily_dir / "competitors.json"
    cf_data = _read_json(cf_out) if cf_out.is_file() else None
    cf_items = [x for x in (cf_data.get("items") or ()) if isinstance(x, Mapping)] if isinstance(cf_data, dict) else []
    if not cf_items:
        step_statuses["intel_ingest_competitors"] = {
            "status": "skipped",
            "exit_code": None,
            "reason": "no_competitor_items" if cf_out.is_file() else "missing_competitors_json",
        }
    else:
        try:
            res = cgo_intel_store.ingest_competitor_fetch(
                cf_data,
                store_dir=store_dir,
                snapshot_date_th=date_str,
            )
            step_statuses["intel_ingest_competitors"] = {
                "status": "ok",
                "exit_code": 0,
                "reason": None,
                "registry_upserted": res.get("registry_upserted"),
                "snapshots_added": res.get("snapshots_added"),
            }
            ingested_sources += 1
        except Exception as exc:  # noqa: BLE001 -- never abort score/export
            reason = f"{type(exc).__name__}"
            ingest_errors.append(f"intel_ingest_competitors:{reason}")
            step_statuses["intel_ingest_competitors"] = {"status": "failed", "exit_code": None, "reason": reason}

    # 5c. score + 5d. export-latest (atomic temp+replace; never overwrite good file with empty/older).
    if ingested_sources == 0:
        detail = ",".join(ingest_errors) if ingest_errors else "no_successful_pull_ingested"
        step_statuses["intel_score"] = {"status": "skipped", "exit_code": None, "reason": detail}
        step_statuses["intel_export_latest"] = {"status": "failed", "exit_code": None, "reason": detail}
        return

    try:
        score_res = cgo_intel_store.score_store(store_dir)
        scored_items = int(score_res.get("scored_items") or 0)
        step_statuses["intel_score"] = {
            "status": "ok",
            "exit_code": 0,
            "reason": None,
            "scored_items": scored_items,
        }
    except Exception as exc:  # noqa: BLE001
        reason = f"score_failed:{type(exc).__name__}"
        step_statuses["intel_score"] = {"status": "failed", "exit_code": None, "reason": f"{type(exc).__name__}"}
        step_statuses["intel_export_latest"] = {"status": "failed", "exit_code": None, "reason": reason}
        return

    if scored_items <= 0:
        step_statuses["intel_export_latest"] = {"status": "failed", "exit_code": None, "reason": "empty_store"}
        return

    existing_date = _existing_intel_date_th(latest_path)
    if existing_date is not None and existing_date > date_str:
        step_statuses["intel_export_latest"] = {
            "status": "failed",
            "exit_code": None,
            "reason": f"existing_latest_newer:{existing_date}>{date_str}",
        }
        return

    try:
        doc = cgo_intel_store.export_latest_yaml(store_dir, out_path=latest_path, date_str=date_str)
        need_rewrite = False
        # Inject active video experiment arms into latest.yaml when experiments.jsonl exists (#124 PR 3).
        if (store_dir / "experiments.jsonl").is_file():
            try:
                from tools import cgo_experiments

                exp_rec = cgo_experiments.reconcile_experiments(store_dir, date_th=date_str, persist=False)
                arms = exp_rec["active_video_arms"]
                if arms:
                    doc["active_experiments"] = arms
                    need_rewrite = True
                bad_lines = list(exp_rec.get("bad_lines") or ())
                if bad_lines:
                    step_statuses["intel_experiments_inject"] = {
                        "status": "degraded",
                        "exit_code": 0,
                        "reason": f"malformed_lines:{len(bad_lines)}",
                    }
            except Exception as exc:  # noqa: BLE001 -- never abort latest.yaml export on bad experiments store
                step_statuses["intel_experiments_inject"] = {
                    "status": "failed",
                    "exit_code": None,
                    "reason": f"{type(exc).__name__}: {exc}",
                }
        captcha_flags = [
            {
                "account": k.removeprefix("tiktok_"),
                "studio_pull_status": "captcha_fallback",
                "fallback_date": v.get("fallback_date"),
                "stale_hours": v.get("stale_hours"),
                "relay_login_needed": True,
            }
            for k, v in sorted(step_statuses.items())
            if k.startswith("tiktok_") and v.get("studio_pull_status") == "captcha_fallback"
        ]
        if captcha_flags:
            doc["studio_pull_status"] = "captcha_fallback"
            doc["relay_login_needed"] = True
            doc["captcha_channels"] = captcha_flags
            need_rewrite = True
        if need_rewrite:
            tmp_yaml = latest_path.with_suffix(latest_path.suffix + ".tmp")
            tmp_yaml.write_text(yaml.safe_dump(dict(doc), allow_unicode=True, sort_keys=False), encoding="utf-8")
            os.replace(tmp_yaml, latest_path)
        step_statuses["intel_export_latest"] = {
            "status": "ok",
            "exit_code": 0,
            "reason": None,
            "out_path": str(latest_path),
            "registry_count": doc.get("registry_count"),
            "snapshot_count": doc.get("snapshot_count"),
        }
    except Exception as exc:  # noqa: BLE001
        step_statuses["intel_export_latest"] = {
            "status": "failed",
            "exit_code": None,
            "reason": f"export_failed:{type(exc).__name__}",
        }


def run_pull_pipeline(
    *,
    date_str: str | None = None,
    cfg: Mapping[str, Any] | None = None,
    config_path: Path | None = None,
    root: Path = ROOT,
    run_cmd: Callable[..., Any] | None = None,
    alert_sender: Callable[[str, str], bool] | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run all daily read-only pulls (failures never abort later steps), then write the digest.
    When `dry_run=True`, writes NO directories or files at all (safe to run after 06:30 TH)."""
    eff_cfg = dict(cfg) if cfg is not None else load_config(config_path)
    eff_date = date_str or _today_bkk(now)
    th = eff_cfg.get("thresholds") or {}
    step_timeout = float(th.get("step_timeout_seconds", 2700))
    term_grace = float(th.get("term_grace_seconds", 30))
    yt_timeout = float(th.get("yt_timeout_seconds", 120))
    cgo_role = str(eff_cfg.get("cgo_target_role") or "cgo")
    cgo_sid = str(eff_cfg.get("cgo_preferred_sid") or "")

    daily_dir = _resolve_path(root, str(eff_cfg["daily_dir_template"]).format(date=eff_date))
    digest_path = _resolve_path(root, str(eff_cfg["digest_path_template"]).format(date=eff_date))
    alerts_path = _resolve_path(root, str(eff_cfg["alerts_path_template"]).format(date=eff_date))
    runner = run_cmd or _default_run_cmd
    py_bin = sys.executable

    step_statuses: dict[str, dict[str, Any]] = {}
    pull_lock_path = _resolve_path(root, str(eff_cfg.get("state_dir") or "state/cgo")) / "pull.lock"

    if not dry_run:
        daily_dir.mkdir(parents=True, exist_ok=True)

    with _hold_pull_lock(pull_lock_path, enabled=not dry_run):
        return _run_pull_pipeline_locked(
            eff_cfg=eff_cfg,
            eff_date=eff_date,
            step_timeout=step_timeout,
            term_grace=term_grace,
            yt_timeout=yt_timeout,
            cgo_role=cgo_role,
            cgo_sid=cgo_sid,
            daily_dir=daily_dir,
            digest_path=digest_path,
            alerts_path=alerts_path,
            runner=runner,
            run_cmd=run_cmd,
            alert_sender=alert_sender,
            py_bin=py_bin,
            step_statuses=step_statuses,
            root=root,
            dry_run=dry_run,
            now=now,
        )


@contextmanager
def _hold_pull_lock(lock_path: Path, *, enabled: bool) -> Iterator[None]:
    if not enabled or fcntl is None:
        yield
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+", encoding="utf-8")
    locked = False
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            locked = False
        yield
    finally:
        if locked:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def _is_pull_lock_held(lock_path: Path) -> bool:
    if fcntl is None or not lock_path.exists():
        return False
    try:
        with lock_path.open("r", encoding="utf-8") as fh:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            return False
    except OSError:
        return False


def _is_systemd_pull_active(unit_name: str = "org-cgo-daily.service") -> bool:
    try:
        cp = subprocess.run(
            ["systemctl", "is-active", unit_name],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        state = (cp.stdout or "").strip().lower()
        return state in ("active", "activating", "reloading")
    except (OSError, subprocess.SubprocessError):
        return False


def _is_pull_running(pull_lock_path: Path, *, check_systemd: bool = True) -> bool:
    if _is_pull_lock_held(pull_lock_path):
        return True
    if check_systemd and _is_systemd_pull_active():
        return True
    return False


def _run_pull_pipeline_locked(
    *,
    eff_cfg: Mapping[str, Any],
    eff_date: str,
    step_timeout: float,
    term_grace: float,
    yt_timeout: float,
    cgo_role: str,
    cgo_sid: str,
    daily_dir: Path,
    digest_path: Path,
    alerts_path: Path,
    runner: Callable[..., Any],
    run_cmd: Callable[..., Any] | None,
    alert_sender: Callable[[str, str], bool] | None,
    py_bin: str,
    step_statuses: dict[str, dict[str, Any]],
    root: Path,
    dry_run: bool,
    now: datetime | None,
) -> dict[str, Any]:

    def _exec(cmd: Sequence[str], timeout: float) -> Any:
        if run_cmd is not None:
            return runner(cmd, timeout=timeout)
        return _default_run_cmd(cmd, timeout=timeout, grace_s=term_grace)

    # 1. TikTok Studio pulls (sequential, respects existing home_lock via --wait-lock).
    for acct in eff_cfg.get("tiktok_accounts") or ():
        name = str(acct["name"])
        wait_lock = int(acct.get("wait_lock_seconds", 1800))
        step_key = f"tiktok_{name}"
        cmd = [
            py_bin, "-m", "tools.bl_studio_pull",
            "--account", name,
            "--wait-lock", str(wait_lock),
            "--date", eff_date,
        ]
        if dry_run:
            step_statuses[step_key] = {"status": "dry_run", "cmd": cmd, "exit_code": None, "reason": None}
            continue
        try:
            proc = _exec(cmd, step_timeout)
            rc = int(getattr(proc, "returncode", 1))
            if rc == 0:
                step_statuses[step_key] = {"status": "ok", "exit_code": 0, "reason": None}
            elif rc in (EXIT_CAPTCHA, EXIT_SIGNED_OUT):
                kind = "captcha" if rc == EXIT_CAPTCHA else "signed_out"
                if rc == EXIT_CAPTCHA:
                    ref_now = now or datetime.now(timezone.utc)
                    fb = _find_previous_valid_pull(_resolve_path(root, str(acct["out_dir"])), eff_date, ref_now)
                    step_statuses[step_key] = {
                        "status": "failed",
                        "exit_code": rc,
                        "reason": kind,
                        "studio_pull_status": "captcha_fallback",
                        "relay_login_needed": True,
                        "fallback_available": fb is not None,
                        "fallback_path": str(fb["path"]) if fb is not None else None,
                        "fallback_date": fb["date"] if fb is not None else None,
                        "fallback_format": fb["format"] if fb is not None else None,
                        "stale_hours": fb["stale_hours"] if fb is not None else None,
                    }
                    fb_note = (
                        f"Fallback loaded: {fb['path'].name} (stale_hours={fb['stale_hours']})."
                        if fb is not None
                        else "No prior valid pull snapshot available for fallback."
                    )
                    alert_body = (
                        f"bl_studio_pull for {name} exited {rc} ({kind}) on {eff_date}.\n"
                        f"relay_login_needed=true. {fb_note}\n"
                        "Pipeline did NOT attempt to solve captcha or sign in; "
                        "remaining daily pull steps continued."
                    )
                else:
                    step_statuses[step_key] = {"status": "failed", "exit_code": rc, "reason": kind}
                    alert_body = (
                        f"bl_studio_pull for {name} exited {rc} ({kind}) on {eff_date}.\n"
                        "Pipeline did NOT attempt to solve captcha or sign in; please resolve manually. "
                        "Remaining daily pull steps continued."
                    )
                _send_alert_once(
                    alerts_path,
                    f"{step_key}:{kind}",
                    f"CGO pull blocked ({kind}): {name} {eff_date}",
                    alert_body,
                    role=cgo_role,
                    preferred_sid=cgo_sid,
                    sender_fn=alert_sender,
                )
            else:
                tail = " ".join(str(getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").split())[-400:]
                step_statuses[step_key] = {"status": "failed", "exit_code": rc, "reason": tail or f"exit_{rc}"}
        except subprocess.TimeoutExpired:
            step_statuses[step_key] = {"status": "failed", "exit_code": None, "reason": f"timeout_after_{int(step_timeout)}s"}
        except Exception as exc:  # noqa: BLE001 -- never abort subsequent steps
            step_statuses[step_key] = {"status": "failed", "exit_code": None, "reason": f"{type(exc).__name__}"}

    # 2. YouTube read-only Analytics via tools/yt_jadetally.py (never writes Reporting jobs or requests scopes).
    end_d = datetime.strptime(eff_date, "%Y-%m-%d").date()
    for ych in eff_cfg.get("youtube_channels") or ():
        ch_name = str(ych["name"])
        step_key = f"yt_{ch_name}"
        if not ych.get("configured_in_yt_jadetally"):
            step_statuses[step_key] = {
                "status": "skipped",
                "exit_code": None,
                "reason": str(ych.get("reason") or "not_configured_in_yt_jadetally"),
            }
            continue
        lookback = int(ych.get("lookback_days", 28))
        start_d = end_d - timedelta(days=lookback)
        cmd = [
            py_bin, "-m", "tools.yt_jadetally",
            "--channel", ch_name,
            "analytics",
            "--start-date", start_d.isoformat(),
            "--end-date", end_d.isoformat(),
        ]
        if dry_run:
            step_statuses[step_key] = {"status": "dry_run", "cmd": cmd, "exit_code": None, "reason": None}
            continue
        try:
            proc = _exec(cmd, yt_timeout)
            rc = int(getattr(proc, "returncode", 1))
            if rc == 0:
                raw_out = str(getattr(proc, "stdout", "") or "")
                parsed = json.loads(raw_out)
                if not isinstance(parsed, dict):
                    raise ValueError("non_dict_yt_output")
                _write_json_atomic(daily_dir / f"yt-{ch_name}.json", parsed)
                step_statuses[step_key] = {"status": "ok", "exit_code": 0, "reason": None}
            else:
                tail = " ".join(str(getattr(proc, "stderr", "") or "").split())[-400:]
                step_statuses[step_key] = {"status": "failed", "exit_code": rc, "reason": tail or f"exit_{rc}"}
        except subprocess.TimeoutExpired:
            step_statuses[step_key] = {"status": "failed", "exit_code": None, "reason": f"timeout_after_{int(yt_timeout)}s"}
        except Exception as exc:  # noqa: BLE001
            step_statuses[step_key] = {"status": "failed", "exit_code": None, "reason": f"{type(exc).__name__}"}

    # 3. Zero-model read-only rebate_leads.json exporter (#107).
    rl_cfg = eff_cfg.get("rebate_leads") or {}
    if rl_cfg.get("enabled", True):
        rl_name = str(rl_cfg.get("output_filename") or "rebate_leads.json")
        rl_kw_cfg = _resolve_path(ROOT, str(rl_cfg.get("keywords_config") or "config/tiktok-keywords.yaml"))
        if dry_run:
            step_statuses["rebate_leads"] = {
                "status": "dry_run",
                "output": str(daily_dir / rl_name),
                "exit_code": None,
                "reason": None,
            }
        else:
            try:
                from tools import rebate_leads_export

                rl_payload, _rl_path = rebate_leads_export.export_rebate_leads(
                    date_str=eff_date,
                    out_path=daily_dir / rl_name,
                    keywords_config=rl_kw_cfg,
                    root=root,
                    channel="all",
                )
                rl_statuses = {k: (v.get("status") if isinstance(v, Mapping) else None) for k, v in (rl_payload.get("sources") or {}).items()}
                has_err = any(s in ("error", "stale") for s in rl_statuses.values())
                step_statuses["rebate_leads"] = {
                    "status": "degraded" if has_err else "ok",
                    "exit_code": 0,
                    "reason": ",".join(rl_payload.get("data_quality_flags") or []) if has_err else None,
                }
            except Exception as exc:  # noqa: BLE001 -- never abort digest write
                step_statuses["rebate_leads"] = {
                    "status": "failed",
                    "exit_code": None,
                    "reason": f"{type(exc).__name__}",
                }

    # 4. Optional read-only competitor fetch (v2.1 — reports awaiting_api_key cleanly when unset).
    if dry_run:
        step_statuses["competitor_fetch"] = {"status": "dry_run", "exit_code": None, "reason": None}
    else:
        try:
            from tools import competitor_fetch

            cf_out = daily_dir / "competitors.json"
            cf_payload = competitor_fetch.run_competitor_fetch(date_th=eff_date, out_path=cf_out)
            cf_sources = cf_payload.get("sources") or {}
            tt_st = str((cf_sources.get("competitor_tiktok") or {}).get("status") or "unknown")
            yt_st = str((cf_sources.get("competitor_youtube") or {}).get("status") or "unknown")
            step_statuses["competitor_tiktok"] = {"status": tt_st, "exit_code": 0, "reason": tt_st if tt_st != "ok" else None}
            step_statuses["competitor_youtube"] = {"status": yt_st, "exit_code": 0, "reason": yt_st if yt_st != "ok" else None}
        except Exception as exc:  # noqa: BLE001 -- never abort own-channel digest
            step_statuses["competitor_fetch"] = {"status": "failed", "exit_code": None, "reason": f"{type(exc).__name__}"}

    # 5. Refresh unified CGO intel store + latest.yaml (reuses tools/cgo_intel_store.py).
    _refresh_daily_intel(
        date_str=eff_date,
        cfg=eff_cfg,
        step_statuses=step_statuses,
        daily_dir=daily_dir,
        root=root,
        dry_run=dry_run,
    )

    if dry_run:
        return {
            "dry_run": True,
            "date": eff_date,
            "daily_dir": str(daily_dir),
            "digest_path": str(digest_path),
            "step_statuses": step_statuses,
        }

    digest = build_daily_digest(
        date_str=eff_date,
        cfg=eff_cfg,
        step_statuses=step_statuses,
        root=root,
        now=now,
    )
    _write_json_atomic(
        daily_dir / "manifest.json",
        {
            "date": eff_date,
            "digest_path": str(digest_path),
            "step_statuses": step_statuses,
        },
    )
    return digest


def evaluate_wake_decision(digest: Mapping[str, Any] | None) -> tuple[bool, list[str]]:
    """Return `(should_wake, reasons)`. Missing digest or failed pull ALWAYS wakes CGO."""
    if not isinstance(digest, Mapping):
        return True, ["digest_missing"]
    reasons: list[str] = []
    if digest.get("failed_steps"):
        reasons.append(f"failed_steps={len(digest['failed_steps'])}")
    if digest.get("anomalies"):
        reasons.append(f"anomalies={len(digest['anomalies'])}")
    if digest.get("new_clips"):
        reasons.append(f"new_clips={len(digest['new_clips'])}")
    if digest.get("d3_due"):
        reasons.append(f"d3_due={len(digest['d3_due'])}")
    if digest.get("d7_due"):
        reasons.append(f"d7_due={len(digest['d7_due'])}")
    if digest.get("d30_due"):
        reasons.append(f"d30_due={len(digest['d30_due'])}")
    if digest.get("exp_due"):
        reasons.append(f"exp_due={len(digest['exp_due'])}")
    if digest.get("exp_overdue_non_video"):
        reasons.append(f"exp_overdue_non_video={len(digest['exp_overdue_non_video'])}")
    return (len(reasons) > 0), reasons


def run_wake(
    *,
    date_str: str | None = None,
    cfg: Mapping[str, Any] | None = None,
    config_path: Path | None = None,
    root: Path = ROOT,
    sender_fn: Callable[[str, str], bool] | None = None,
    dry_run: bool = False,
    wait_for_pull: bool = False,
    is_pull_running_fn: Callable[[], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
    now: datetime | None = None,
) -> dict[str, Any]:
    eff_cfg = dict(cfg) if cfg is not None else load_config(config_path)
    eff_date = date_str or _today_bkk(now)
    th = eff_cfg.get("thresholds") or {}
    waited_s = 0.0
    if wait_for_pull and not dry_run:
        pull_lock_path = _resolve_path(root, str(eff_cfg.get("state_dir") or "state/cgo")) / "pull.lock"
        probe_fn = is_pull_running_fn or (lambda: _is_pull_running(pull_lock_path, check_systemd=True))
        poll_s = max(1.0, float(th.get("wake_poll_seconds", 30)))
        max_wait_s = max(0.0, float(th.get("wake_max_wait_seconds", 5400)))
        start_mono = monotonic_fn()
        while probe_fn():
            elapsed = monotonic_fn() - start_mono
            if elapsed >= max_wait_s:
                break
            sleep_fn(min(poll_s, max(0.0, max_wait_s - elapsed)))
        waited_s = round(max(0.0, monotonic_fn() - start_mono), 2)
    digest_path = _resolve_path(root, str(eff_cfg["digest_path_template"]).format(date=eff_date))
    alerts_path = _resolve_path(root, str(eff_cfg["alerts_path_template"]).format(date=eff_date))
    digest = _read_json(digest_path)
    should_wake, reasons = evaluate_wake_decision(digest)
    if not should_wake:
        return {"date": eff_date, "action": "skipped_quiet", "woken": False, "reasons": [], "waited_s": waited_s, "exit_code": 0}
    if dry_run:
        return {"date": eff_date, "action": "would_wake", "woken": False, "reasons": reasons, "waited_s": waited_s, "exit_code": 0}
    state = _load_alerts_state(alerts_path)
    wake_key = f"daily_wake:{eff_date}"
    if wake_key in {str(k) for k in state.get("sent_keys") or ()}:
        return {"date": eff_date, "action": "skipped_already_sent", "woken": False, "reasons": reasons, "waited_s": waited_s, "exit_code": 0}
    failed_summary = ""
    if isinstance(digest, Mapping) and digest.get("failed_steps"):
        failed_summary = ", ".join(
            f"{fs.get('step')}({fs.get('reason')})" for fs in digest["failed_steps"]
        )
    subj = f"CGO daily digest {eff_date}: {', '.join(reasons)}"
    body_lines = [
        f"Daily digest ready: {digest_path}",
        f"Triggers: {', '.join(reasons)}",
    ]
    if failed_summary:
        body_lines.append(f"Pull failures (do NOT treat as no change): {failed_summary}")
    intel_fail: str | None = None
    if isinstance(digest, Mapping):
        st_intel = (digest.get("step_statuses") or {}).get("intel_export_latest")
        if isinstance(st_intel, Mapping) and st_intel.get("status") == "failed":
            intel_fail = str(st_intel.get("reason") or "unknown")
        elif isinstance(digest.get("failed_steps"), list):
            for fs in digest["failed_steps"]:
                if isinstance(fs, Mapping) and fs.get("step") == "intel_export_latest":
                    intel_fail = str(fs.get("reason") or "unknown")
                    break
    if intel_fail:
        body_lines.append(f"Daily intel (latest.yaml) NOT renewed: {intel_fail}")
    if isinstance(digest, Mapping) and digest.get("missing_data"):
        body_lines.append(f"Missing data items: {len(digest['missing_data'])} (all marked null + reason)")
    sent = _send_alert_once(
        alerts_path,
        wake_key,
        subj,
        "\n".join(body_lines),
        role=str(eff_cfg.get("cgo_target_role") or "cgo"),
        preferred_sid=str(eff_cfg.get("cgo_preferred_sid") or ""),
        sender_fn=sender_fn,
    )
    if sent:
        return {"date": eff_date, "action": "woke_cgo", "woken": True, "reasons": reasons, "waited_s": waited_s, "exit_code": 0}
    return {"date": eff_date, "action": "cgo_unavailable", "woken": False, "reasons": reasons, "waited_s": waited_s, "exit_code": 1}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Zero-model daily CGO viral-loop pipeline")
    sub = p.add_subparsers(dest="command", required=True)

    for name, hlp in (
        ("pull", "run daily read-only TikTok + YouTube pulls and write daily digest"),
        ("digest", "rebuild daily-digest-YYYY-MM-DD.json offline from existing pulls"),
        ("wake", "conditionally wake CGO once per day (00:30+ TH, after pull ends)"),
    ):
        sp = sub.add_parser(name, help=hlp)
        sp.add_argument("--date", default=None, help="Bangkok date YYYY-MM-DD (default: today BKK)")
        sp.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="path to config/cgo-daily.yaml")
        sp.add_argument("--json", action="store_true", help="output JSON")
        if name in ("pull", "wake"):
            sp.add_argument("--dry-run", action="store_true", help="plan only, no pulls or sends")
        if name == "wake":
            sp.add_argument("--wait-for-pull", action="store_true", help="wait while 00:05 pull is still running before reading digest")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    if args.command == "pull":
        out = run_pull_pipeline(date_str=args.date, cfg=cfg, dry_run=bool(args.dry_run))
    elif args.command == "digest":
        eff_date = args.date or _today_bkk()
        out = build_daily_digest(date_str=eff_date, cfg=cfg)
    elif args.command == "wake":
        out = run_wake(date_str=args.date, cfg=cfg, dry_run=bool(args.dry_run), wait_for_pull=bool(args.wait_for_pull))
    else:
        raise ValueError(f"unknown command: {args.command}")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return int(out.get("exit_code", 0)) if args.command == "wake" else 0


if __name__ == "__main__":
    raise SystemExit(main())
