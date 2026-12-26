#!/usr/bin/env python3
"""Credit balance snapshot and local ledgers for the iOS Scriptable widget.

Stdlib-only, offline (no network calls, reads no secrets). Reads local files and writes
`/opt/usage/credit-balance.json` atomically so the iOS widget can display every active
credit balance and flag low balances red.

Subcommands:
    credit_balance.py snapshot [--out PATH] [--config PATH] [--data-root PATH]
    credit_balance.py set <id> <value> [--note TEXT] [--data-root PATH]
    credit_balance.py deposit <bucket> <usd> [--thb N] [--date YYYY-MM-DD] [--note TEXT] [--data-root PATH]
    credit_balance.py spend google <usd> --by <who> [--note TEXT] [--data-root PATH]

Ops: docs/ops/credit-balance.md
"""
from __future__ import annotations

import argparse
import calendar
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "credit-balance.yaml"
DEFAULT_OUTPUT = Path("/opt/usage/credit-balance.json")
UTC = timezone.utc
THAI = timezone(timedelta(hours=7))

VALID_DEPOSIT_BUCKETS = ("google_paid", "google_free")
SPEND_GUARD_REL = Path("state") / "spend_guard" / "snapshots.jsonl"
DEPOSITS_REL = Path("state") / "credits" / "deposits.jsonl"
GOOGLE_SPEND_REL = Path("state") / "credits" / "google-spend.jsonl"
MANUAL_REL = Path("state") / "credits" / "manual.jsonl"
SPEND_LEDGER_REL = Path("state") / "spend_ledger.sqlite3"
FLOW_IMAGE_DAILY_REL = Path("state") / "flow_image_daily.json"
USAGE_BUDGET_REL = Path("state") / "usage-budget" / "usage-budget.json"
OPENROUTER_CAPS_CONFIG = ROOT / "config" / "openrouter_key_caps.yaml"
SPEND_BUDGETS_CONFIG = ROOT / "config" / "spend-budgets.yaml"
COLLECTOR_STALE_S = 900
DOW_TH = ("จ", "อ", "พ", "พฤ", "ศ", "ส", "อา")  # datetime.weekday(): Mon=0..Sun=6
DEFAULT_FLOW_MAX = 25000
DEFAULT_ELEVENLABS_MAX = 40000
DEFAULT_FLOW_IMAGE_MAX = 600

DEFAULT_CONFIG_DATA: dict[str, Any] = {
    "currency": "USD",
    "budget_usd": 80,
    "thresholds": {
        "openrouter": 5,
        "fal": 5,
        "google_paid": 5,
        "flow": 1000,
        "colab_cu": 50,
    },
    "topup_urls": {
        "openrouter": "https://openrouter.ai/settings/credits",
        "fal": "https://fal.ai/dashboard/billing",
        "google_free": "https://aistudio.google.com/billing",
        "google_paid": "https://aistudio.google.com/billing",
        "flow": "https://labs.google/fx/tools/flow",
        "colab_cu": "https://colab.research.google.com/signup",
    },
    "labels": {
        "openrouter": "OpenRouter",
        "fal": "fal.ai",
        "google_free": "Google Free",
        "google_paid": "Google Paid",
        "flow": "Google Flow",
        "colab_cu": "Colab",
    },
    "max": {},
    "deposits": [],
}

_KV_RE = re.compile(r"^([^:\s][^:]*?)\s*:(?:\s+(.*)|\s*)$")
_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)$")


# --------------------------------------------------------------------------- helpers

def _default_data_root() -> Path:
    return Path(os.environ.get("ORG_ROOT") or ROOT)


def _now_iso(now: datetime | None = None) -> str:
    dt = now or datetime.now(UTC)
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def _today_thai(now: datetime | None = None) -> str:
    dt = now or datetime.now(UTC)
    return dt.astimezone(THAI).strftime("%Y-%m-%d")


def _finite_num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _clean_number(v: float, unit: str) -> int | float:
    r = round(float(v), 6)
    if unit in ("credits", "cu") and r.is_integer():
        return int(r)
    return r


def _is_low(value: float, threshold: Any) -> bool:
    t = _finite_num(threshold)
    if t is None:
        return False
    return value <= t


def _atomic_write_text(path: Path, content: str) -> None:
    """Write text atomically via a same-directory temporary file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(row, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as f:
        if fcntl is not None:
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
        finally:
            if fcntl is not None:
                fcntl.flock(f, fcntl.LOCK_UN)


# --------------------------------------------------------------------------- stdlib YAML

def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_double and ch == "\\":
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or line[i - 1].isspace():
                return line[:i]
    return line


def _split_kv(text: str) -> tuple[str, str] | None:
    m = _KV_RE.match(text)
    if not m:
        return None
    return m.group(1).strip(), (m.group(2) or "").strip()


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s or s in ("null", "Null", "NULL", "~"):
        return None
    if s == "[]":
        return []
    if s == "{}":
        return {}
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            return json.loads(s)
        except ValueError:
            return s[1:-1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if _INT_RE.fullmatch(s):
        return int(s)
    if _FLOAT_RE.fullmatch(s):
        return float(s)
    return s


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse the subset of YAML used by config/credit-balance.yaml using stdlib only."""
    data: dict[str, Any] = {}
    section: str | None = None
    for raw_line in text.splitlines():
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.strip()

        if indent == 0:
            kv = _split_kv(stripped)
            if kv is None:
                continue
            key, val_str = kv
            if val_str == "":
                data[key] = None
                section = key
            else:
                data[key] = _parse_yaml_scalar(val_str)
                section = key if isinstance(data[key], (dict, list)) else None
            continue

        if section is None:
            continue

        if stripped == "-" or stripped.startswith("- "):
            item_body = stripped[2:].strip() if stripped.startswith("- ") else ""
            if not isinstance(data.get(section), list):
                data[section] = []
            lst = data[section]
            if not item_body:
                lst.append({})
            else:
                kv = _split_kv(item_body)
                if kv is not None:
                    k, v = kv
                    lst.append({k: _parse_yaml_scalar(v)})
                else:
                    lst.append(_parse_yaml_scalar(item_body))
            continue

        kv = _split_kv(stripped)
        if kv is None:
            continue
        k, v = kv
        val = _parse_yaml_scalar(v)
        cur = data.get(section)
        if isinstance(cur, list):
            if cur and isinstance(cur[-1], dict):
                cur[-1][k] = val
        else:
            if not isinstance(cur, dict):
                data[section] = {}
            data[section][k] = val

    return data


def load_config(path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    """Load config/credit-balance.yaml merged onto defaults."""
    parsed: dict[str, Any] = {}
    if path.exists():
        try:
            parsed = parse_simple_yaml(path.read_text(encoding="utf-8"))
        except OSError:
            parsed = {}

    cfg: dict[str, Any] = {
        "currency": str(parsed.get("currency") or DEFAULT_CONFIG_DATA["currency"]),
        "budget_usd": _finite_num(parsed.get("budget_usd"))
        if _finite_num(parsed.get("budget_usd")) is not None
        else DEFAULT_CONFIG_DATA["budget_usd"],
        "thresholds": dict(DEFAULT_CONFIG_DATA["thresholds"]),
        "topup_urls": dict(DEFAULT_CONFIG_DATA["topup_urls"]),
        "labels": dict(DEFAULT_CONFIG_DATA["labels"]),
        "max": dict(DEFAULT_CONFIG_DATA["max"]),
        "deposits": [],
    }
    for mapping_key in ("thresholds", "topup_urls", "labels", "max"):
        over = parsed.get(mapping_key)
        if isinstance(over, dict):
            cfg[mapping_key].update(over)
    raw_deposits = parsed.get("deposits")
    if isinstance(raw_deposits, list):
        cfg["deposits"] = [d for d in raw_deposits if isinstance(d, dict)]
    return cfg


# --------------------------------------------------------------------------- local readers

def read_last_spend_guard_snapshot(path: Path) -> dict[str, Any] | None:
    """Return the parsed LAST non-empty JSON object line from spend_guard/snapshots.jsonl."""
    if not path.exists():
        return None
    last_line = ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if s:
                    last_line = s
    except OSError:
        return None
    if not last_line:
        return None
    try:
        obj = json.loads(last_line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def read_deposits_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read valid deposit dicts from state/credits/deposits.jsonl."""
    out: list[dict[str, Any]] = []
    if not path.exists():
        return out
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except OSError:
        return []
    return out


def read_google_spend(path: Path) -> tuple[float, str]:
    """Sum valid paid Gemini spend lines in state/credits/google-spend.jsonl."""
    if not path.exists():
        return 0.0, ""
    total = 0.0
    latest_ts = ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                usd = _finite_num(obj.get("usd"))
                if usd is None or usd < 0:
                    continue
                total += usd
                ts = str(obj.get("ts") or "").strip()
                if ts and ts > latest_ts:
                    latest_ts = ts
    except OSError:
        return 0.0, ""
    return round(total, 6), latest_ts


def read_manual_latest(path: Path) -> dict[str, dict[str, Any]]:
    """Return the latest valid manual balance record per id from state/credits/manual.jsonl."""
    out: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return out
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                row_id = str(obj.get("id") or "").strip()
                val = _finite_num(obj.get("value"))
                if not row_id or val is None:
                    continue
                out[row_id] = {
                    "value": val,
                    "ts": str(obj.get("ts") or "").strip(),
                    "note": str(obj.get("note") or ""),
                }
    except OSError:
        return {}
    return out


# --------------------------------------------------------------------------- ledger writers

def record_deposit(
    bucket: str,
    usd: float,
    *,
    thb: float | None = None,
    date: str | None = None,
    note: str = "",
    data_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append one Google deposit entry to state/credits/deposits.jsonl (never edits YAML)."""
    if bucket not in VALID_DEPOSIT_BUCKETS:
        raise ValueError(f"bucket must be one of {', '.join(VALID_DEPOSIT_BUCKETS)}")
    usd_val = _finite_num(usd)
    if usd_val is None or usd_val <= 0:
        raise ValueError("usd must be a positive number")
    thb_val: float | int | None = None
    if thb is not None:
        parsed_thb = _finite_num(thb)
        if parsed_thb is None or parsed_thb < 0:
            raise ValueError("thb must be a non-negative number")
        thb_val = int(parsed_thb) if parsed_thb.is_integer() else round(parsed_thb, 2)

    entry: dict[str, Any] = {
        "ts": _now_iso(now),
        "id": bucket,
        "usd": round(usd_val, 6),
    }
    if thb_val is not None:
        entry["thb"] = thb_val
    entry["date"] = date or _today_thai(now)
    entry["note"] = note or ""

    root = data_root or _default_data_root()
    _append_jsonl(root / DEPOSITS_REL, entry)
    return entry


def record_manual(
    row_id: str,
    value: float,
    *,
    note: str = "",
    data_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append one manual balance reading to state/credits/manual.jsonl."""
    rid = row_id.strip()
    if not rid:
        raise ValueError("id must be non-empty")
    val = _finite_num(value)
    if val is None or val < 0:
        raise ValueError("value must be a non-negative number")
    clean_val: int | float = int(val) if val.is_integer() else round(val, 6)
    rec = {
        "ts": _now_iso(now),
        "id": rid,
        "value": clean_val,
        "note": note or "",
    }
    root = data_root or _default_data_root()
    _append_jsonl(root / MANUAL_REL, rec)
    return rec


def record_google_spend(
    usd: float,
    *,
    by: str,
    note: str = "",
    data_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append one paid Gemini call spend record to state/credits/google-spend.jsonl."""
    usd_val = _finite_num(usd)
    if usd_val is None or usd_val < 0:
        raise ValueError("usd must be a non-negative number")
    who = by.strip()
    if not who:
        raise ValueError("--by must be non-empty")
    rec: dict[str, Any] = {
        "ts": _now_iso(now),
        "usd": round(usd_val, 6),
        "by": who,
    }
    if note:
        rec["note"] = note
    root = data_root or _default_data_root()
    _append_jsonl(root / GOOGLE_SPEND_REL, rec)
    return rec


# --------------------------------------------------------------------------- snapshot builder

def _make_row(
    row_id: str,
    value: float,
    unit: str,
    *,
    cfg: dict[str, Any],
    source: str,
    estimated: bool,
    as_of: str,
    default_max: float | None = None,
) -> dict[str, Any] | None:
    if value <= 0:
        return None
    clean_val = _clean_number(value, unit)
    thresholds = cfg.get("thresholds") or {}
    topup_urls = cfg.get("topup_urls") or {}
    labels = cfg.get("labels") or {}
    max_map = cfg.get("max") or {}

    row: dict[str, Any] = {
        "id": row_id,
        "label": str(labels.get(row_id) or row_id),
        "value": clean_val,
        "unit": unit,
        "low": _is_low(float(clean_val), thresholds.get(row_id)),
        "topup_url": str(topup_urls.get(row_id) or ""),
        "source": source,
        "estimated": bool(estimated),
        "as_of": as_of,
    }
    cfg_max = _finite_num(max_map.get(row_id))
    chosen_max = cfg_max if (cfg_max is not None and cfg_max > 0) else default_max
    if chosen_max is not None and chosen_max > 0:
        row["max"] = _clean_number(chosen_max, unit)
    return row


def _parse_iso_dt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=UTC)
    raw = str(val or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _read_openrouter_cap_usd(path: Path = OPENROUTER_CAPS_CONFIG) -> float | None:
    """Sum monthly limit_usd from config/openrouter_key_caps.yaml using stdlib only."""
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    total = 0.0
    found = 0
    in_keys = False
    for raw_line in text.splitlines():
        line = _strip_yaml_comment(raw_line).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0:
            in_keys = stripped == "keys:"
            continue
        if in_keys and stripped.startswith("limit_usd:"):
            val = _parse_yaml_scalar(stripped.split(":", 1)[1])
            fval = _finite_num(val)
            if fval is not None and fval > 0:
                total += fval
                found += 1
    return round(total, 2) if found > 0 else None


def _read_usd_month_cap(path: Path = SPEND_BUDGETS_CONFIG, fallback: float = 80.0) -> float:
    """Read pools.usd.month_cap from config/spend-budgets.yaml using stdlib only."""
    if not path.is_file():
        return fallback
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return fallback
    in_pools = False
    in_usd = False
    for raw_line in text.splitlines():
        line = _strip_yaml_comment(raw_line).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0:
            in_pools = stripped == "pools:"
            in_usd = False
            continue
        if in_pools and indent == 2:
            in_usd = stripped == "usd:"
            continue
        if in_usd and indent >= 4 and stripped.startswith("month_cap:"):
            val = _finite_num(_parse_yaml_scalar(stripped.split(":", 1)[1]))
            if val is not None and val > 0:
                return float(val)
    return fallback


def _read_flow_image_remaining(path: Path, *, now: datetime) -> tuple[int | None, str]:
    """Read remaining daily 0-credit nano-banana-3-1k images from state/flow_image_daily.json."""
    if not path.is_file():
        return None, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, ""
    if not isinstance(data, dict) or not isinstance(data.get("day"), str):
        return None, ""
    today = _today_thai(now)
    if data["day"] != today:
        return DEFAULT_FLOW_IMAGE_MAX, today
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    used = _finite_num(counts.get("nano-banana-3-1k"))
    used_i = int(used) if used is not None and used >= 0 else 0
    return max(0, DEFAULT_FLOW_IMAGE_MAX - used_i), today


def _read_plans(path: Path) -> dict[str, dict[str, Any] | None]:
    """Read agy/claude/chatgpt daily quota & pace summary from usage-budget.json."""
    empty: dict[str, dict[str, Any] | None] = {"agy": None, "claude": None, "chatgpt": None}
    if not path.is_file():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    rows = raw.get("rows") if isinstance(raw, dict) and isinstance(raw.get("rows"), dict) else {}
    keys = (
        "bucket",
        "now_remaining",
        "used",
        "target",
        "pace",
        "headroom",
        "state",
        "days_left",
        "weekly_resets_at",
        "bonus",
    )
    out: dict[str, dict[str, Any] | None] = {}
    for plan in ("agy", "claude", "chatgpt"):
        entry = rows.get(plan)
        if not isinstance(entry, dict):
            out[plan] = None
            continue
        entry_dict = {k: entry.get(k) for k in keys if k in entry}
        nr = _finite_num(entry.get("now_remaining"))
        if nr is not None:
            entry_dict["left_pct"] = round(nr * 100.0, 1)
        out[plan] = entry_dict
    return out


def _snapshot_daily_spend(path: Path, *, now: datetime) -> tuple[dict[str, float], float, float, float]:
    """Estimate USD spend per BKK day from positive balance drops in spend_guard/snapshots.jsonl.

    Top-ups (balance rising between consecutive snapshots) are ignored so spend is never negative.
    Returns (by_day_map, month_spent, week_spent, day_spent).
    """
    by_day: dict[str, float] = {}
    if not path.is_file():
        return by_day, 0.0, 0.0, 0.0
    now_bkk = now.astimezone(THAI)
    m_start = datetime(now_bkk.year, now_bkk.month, 1, 0, 0, 0, tzinfo=THAI)
    w_start = max(
        datetime(now_bkk.year, now_bkk.month, now_bkk.day, 0, 0, 0, tzinfo=THAI) - timedelta(days=now_bkk.weekday()),
        m_start,
    )
    today_str = now_bkk.strftime("%Y-%m-%d")

    prev_bal: dict[str, float] = {}
    month_spent = 0.0
    week_spent = 0.0
    day_spent = 0.0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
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
                ts = _parse_iso_dt(rec.get("at"))
                if ts is None:
                    continue
                ts_bkk = ts.astimezone(THAI)
                day_key = ts_bkk.strftime("%Y-%m-%d")
                for prov in ("openrouter", "fal"):
                    info = rec.get(prov)
                    if not isinstance(info, dict) or info.get("ok") is not True:
                        continue
                    bal = _finite_num(info.get("balance"))
                    if bal is None:
                        continue
                    if prov in prev_bal:
                        delta = prev_bal[prov] - bal
                        if delta > 0:
                            by_day[day_key] = round(by_day.get(day_key, 0.0) + delta, 6)
                            if ts_bkk >= m_start:
                                month_spent += delta
                                if ts_bkk >= w_start:
                                    week_spent += delta
                                if day_key == today_str:
                                    day_spent += delta
                    prev_bal[prov] = bal
    except OSError:
        return {}, 0.0, 0.0, 0.0
    return by_day, round(month_spent, 4), round(week_spent, 4), round(day_spent, 4)


def _ledger_daily_spend(ledger: Any, *, now: datetime) -> tuple[dict[str, float], float, float, float] | None:
    """Read USD spend per BKK day from spend_entries when ledger is available."""
    if ledger is None:
        return None
    now_bkk = now.astimezone(THAI)
    days_in_month = calendar.monthrange(now_bkk.year, now_bkk.month)[1]
    m_start = datetime(now_bkk.year, now_bkk.month, 1, 0, 0, 0, tzinfo=THAI)
    m_end = (
        datetime(now_bkk.year + 1, 1, 1, 0, 0, 0, tzinfo=THAI)
        if now_bkk.month == 12
        else datetime(now_bkk.year, now_bkk.month + 1, 1, 0, 0, 0, tzinfo=THAI)
    )
    _ = days_in_month
    w_start = max(
        datetime(now_bkk.year, now_bkk.month, now_bkk.day, 0, 0, 0, tzinfo=THAI) - timedelta(days=now_bkk.weekday()),
        m_start,
    )
    today_str = now_bkk.strftime("%Y-%m-%d")
    by_day: dict[str, float] = {}
    month_spent = week_spent = day_spent = 0.0
    try:
        with ledger._read_conn() as conn:
            rows = conn.execute(
                "SELECT reserved_amount, settled_amount, status, created_at FROM spend_entries WHERE unit=?",
                ("usd",),
            ).fetchall()
    except Exception:
        return None
    for row in rows:
        status = str(row["status"] or "")
        if status == "released":
            continue
        amt = float(
            row["settled_amount"] if (status == "settled" and row["settled_amount"] is not None) else row["reserved_amount"]
        )
        ts = _parse_iso_dt(row["created_at"])
        if ts is None:
            continue
        ts_bkk = ts.astimezone(THAI)
        day_key = ts_bkk.strftime("%Y-%m-%d")
        by_day[day_key] = round(by_day.get(day_key, 0.0) + amt, 6)
        if m_start <= ts_bkk < m_end:
            month_spent += amt
            if ts_bkk >= w_start:
                week_spent += amt
            if day_key == today_str:
                day_spent += amt
    return by_day, round(month_spent, 4), round(week_spent, 4), round(day_spent, 4)


def _build_budget_and_7d(
    *,
    root: Path,
    now: datetime,
    month_cap: float,
    ledger: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build Large-widget `budget` and `daily_spend_7d` from ledger (or snapshots.jsonl fallback)."""
    led = ledger
    owns = False
    if led is None:
        sqlite_path = root / SPEND_LEDGER_REL
        if os.environ.get("ORG_DB_URL", "").strip() or sqlite_path.is_file():
            try:
                if str(ROOT) not in sys.path:
                    sys.path.insert(0, str(ROOT))
                from lib.spend_ledger import open_spend_ledger

                led = open_spend_ledger(None if os.environ.get("ORG_DB_URL", "").strip() else sqlite_path)
                owns = True
            except Exception:
                led = None

    by_day: dict[str, float] = {}
    month_spent = week_spent = day_spent = 0.0
    allowance: Any = None
    try:
        if led is not None:
            got = _ledger_daily_spend(led, now=now)
            if got is not None:
                by_day, month_spent, week_spent, day_spent = got
            try:
                allowance = led.allowance("usd", month_cap, now=now)
            except Exception:
                allowance = None
    finally:
        if owns and led is not None and hasattr(led, "close"):
            try:
                led.close()
            except Exception:
                pass

    if not by_day and month_spent == 0.0:
        by_day, month_spent, week_spent, day_spent = _snapshot_daily_spend(root / SPEND_GUARD_REL, now=now)

    now_bkk = now.astimezone(THAI)
    days_in_month = calendar.monthrange(now_bkk.year, now_bkk.month)[1]
    daily_target = round(month_cap / days_in_month, 2) if days_in_month > 0 else 0.0

    if allowance is not None:
        month_room = round(float(allowance.month_room), 4)
        day_room = round(float(allowance.available_today), 4)
        week_room = round(float(allowance.week_room), 4)
        day_cap = round(float(allowance.daily_base) + float(allowance.day_grants), 4)
        week_cap = round(week_spent + week_room, 4)
    else:
        w_start = datetime(now_bkk.year, now_bkk.month, now_bkk.day, 0, 0, 0, tzinfo=THAI) - timedelta(days=now_bkk.weekday())
        m_start = datetime(now_bkk.year, now_bkk.month, 1, 0, 0, 0, tzinfo=THAI)
        w_start = max(w_start, m_start)
        sun = w_start + timedelta(days=6 - w_start.weekday())
        week_end_day = min(sun.day if sun.month == now_bkk.month else days_in_month, days_in_month)
        daily_base = month_cap / days_in_month if days_in_month > 0 else 0.0
        month_room = round(max(0.0, month_cap - month_spent), 4)
        day_cap = round(daily_base, 4)
        week_cap = round(daily_base * week_end_day, 4)
        day_room_raw = max(0.0, daily_base * now_bkk.day - month_spent)
        week_room_raw = max(0.0, week_cap - month_spent)
        week_room = round(min(month_room, week_room_raw), 4)
        day_room = round(min(month_room, day_room_raw, week_room_raw), 4)

    budget = {
        "month_cap": round(float(month_cap), 4),
        "month_spent": round(float(month_spent), 4),
        "month_room": month_room,
        "day_spent": round(float(day_spent), 4),
        "day_cap": day_cap,
        "day_room": day_room,
        "week_spent": round(float(week_spent), 4),
        "week_cap": week_cap,
        "week_room": week_room,
        "daily_target_usd": daily_target,
        "day": {"spent": round(float(day_spent), 4), "cap": day_cap, "room": day_room},
        "week": {"spent": round(float(week_spent), 4), "cap": week_cap, "room": week_room},
        "month": {"spent": round(float(month_spent), 4), "cap": round(float(month_cap), 4), "room": month_room},
    }

    today_date = now_bkk.date()
    daily_7d: list[dict[str, Any]] = []
    for offset in range(6, -1, -1):
        d = today_date - timedelta(days=offset)
        d_str = d.isoformat()
        dow = "วันนี้" if offset == 0 else DOW_TH[d.weekday()]
        daily_7d.append({
            "date": d_str,
            "dow_th": dow,
            "label": dow,
            "usd": round(float(by_day.get(d_str, 0.0)), 4),
        })
    return budget, daily_7d


def _read_collectors(
    *,
    now: datetime,
    conn_ctx: Callable[[], Any] | None = None,
) -> list[dict[str, Any]]:
    """Read token_collector_health freshness (<=900s -> ok=True); offline returns ok=None."""
    labels = (("contabo", "Contabo"), ("mac", "Mac"), ("winbox", "Winbox"))
    health_by_host: dict[str, dict[str, Any]] = {}
    if conn_ctx is not None:
        try:
            with conn_ctx() as conn:
                for h in conn.execute(
                    "SELECT host, last_success_at, last_error_at, last_error FROM token_collector_health"
                ).fetchall():
                    health_by_host[str(h["host"]).strip().lower()] = dict(h)
        except Exception:
            pass
    elif os.environ.get("ORG_DB_URL", "").strip():
        try:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from lib import db

            with db.get_conn(readonly=True) as conn:
                for h in conn.execute(
                    "SELECT host, last_success_at, last_error_at, last_error FROM token_collector_health"
                ).fetchall():
                    health_by_host[str(h["host"]).strip().lower()] = dict(h)
        except Exception:
            pass

    out: list[dict[str, Any]] = []
    for host, label in labels:
        h = health_by_host.get(host)
        if not h:
            out.append({"host": host, "label": label, "ok": None, "status": "no_data"})
            continue
        last_ok = _parse_iso_dt(h.get("last_success_at"))
        last_err = str(h.get("last_error") or "").strip()
        err_dt = _parse_iso_dt(h.get("last_error_at"))
        if last_ok is None:
            st = "error" if last_err else "no_data"
            out.append({"host": host, "label": label, "ok": False if last_err else None, "status": st})
            continue
        age_s = max(0.0, (now - last_ok).total_seconds())
        has_err = bool(last_err and (err_dt is None or err_dt >= last_ok))
        if age_s > COLLECTOR_STALE_S:
            st = "stale"
            is_ok = False
        elif has_err:
            st = "error"
            is_ok = False
        else:
            st = "healthy"
            is_ok = True
        out.append({"host": host, "label": label, "ok": bool(is_ok), "status": st})
    return out


def build_snapshot(
    *,
    config_path: Path = DEFAULT_CONFIG,
    data_root: Path | None = None,
    now: datetime | None = None,
    ledger: Any = None,
    collectors_conn_ctx: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Assemble the credit-balance widget payload from local files only."""
    cfg = load_config(config_path)
    root = data_root or _default_data_root()
    cur_now = now or datetime.now(UTC)
    at_iso = _now_iso(cur_now)

    rows: list[dict[str, Any]] = []

    # 1. OpenRouter & fal from the LAST line of state/spend_guard/snapshots.jsonl
    sg_snap = read_last_spend_guard_snapshot(root / SPEND_GUARD_REL)
    if sg_snap is not None:
        sg_as_of = str(sg_snap.get("at") or "")
        for prov in ("openrouter", "fal"):
            rec = sg_snap.get(prov)
            if not isinstance(rec, dict) or rec.get("ok") is not True:
                continue
            bal = _finite_num(rec.get("balance"))
            if bal is None or bal <= 0:
                continue
            row = _make_row(
                prov,
                bal,
                "usd",
                cfg=cfg,
                source="spend_guard",
                estimated=False,
                as_of=sg_as_of,
            )
            if row is not None:
                rows.append(row)

    # 2. Google free & paid (estimated: YAML + deposits.jsonl minus google-spend.jsonl, free drawn first)
    free_deposits = 0.0
    paid_deposits = 0.0
    free_dep_date = ""
    paid_dep_date = ""
    all_deposits = list(cfg.get("deposits") or []) + read_deposits_jsonl(root / DEPOSITS_REL)
    for dep in all_deposits:
        dep_id = str(dep.get("id") or "").strip()
        dep_usd = _finite_num(dep.get("usd"))
        dep_date = str(dep.get("date") or dep.get("ts") or "").strip()
        if dep_usd is None or dep_usd <= 0:
            continue
        if dep_id == "google_free":
            free_deposits += dep_usd
            if dep_date and dep_date > free_dep_date:
                free_dep_date = dep_date
        elif dep_id == "google_paid":
            paid_deposits += dep_usd
            if dep_date and dep_date > paid_dep_date:
                paid_dep_date = dep_date

    google_spend, spend_ts = read_google_spend(root / GOOGLE_SPEND_REL)
    free_used = min(free_deposits, google_spend)
    free_rem = round(max(0.0, free_deposits - free_used), 6)
    paid_used = max(0.0, google_spend - free_deposits)
    paid_rem = round(max(0.0, paid_deposits - paid_used), 6)

    if free_rem > 0:
        as_of = max([x for x in (free_dep_date, spend_ts) if x], default=at_iso)
        row = _make_row(
            "google_free",
            free_rem,
            "usd",
            cfg=cfg,
            source="ledger",
            estimated=True,
            as_of=as_of,
            default_max=free_deposits,
        )
        if row is not None:
            rows.append(row)

    if paid_rem > 0:
        as_of = max([x for x in (paid_dep_date, spend_ts) if x], default=at_iso)
        row = _make_row(
            "google_paid",
            paid_rem,
            "usd",
            cfg=cfg,
            source="ledger",
            estimated=True,
            as_of=as_of,
        )
        if row is not None:
            rows.append(row)

    # 3. Flow & Colab CU from state/credits/manual.jsonl
    manual = read_manual_latest(root / MANUAL_REL)
    for row_id, unit in (("flow", "credits"), ("colab_cu", "cu")):
        entry = manual.get(row_id)
        if not entry:
            continue
        val = _finite_num(entry.get("value"))
        if val is None or val <= 0:
            continue
        row = _make_row(
            row_id,
            val,
            unit,
            cfg=cfg,
            source="manual",
            estimated=False,
            as_of=entry.get("ts") or "",
        )
        if row is not None:
            rows.append(row)

    total_usd = round(sum(float(r["value"]) for r in rows if r["unit"] == "usd"), 6)
    # Honest live cash total excludes unmeasured google_free.
    cash_total_usd = round(
        sum(float(r["value"]) for r in rows if r["unit"] == "usd" and r["id"] != "google_free"),
        6,
    )
    low_count = sum(1 for r in rows if r["low"])
    budget_usd = _finite_num(cfg.get("budget_usd"))
    month_cap = _read_usd_month_cap(SPEND_BUDGETS_CONFIG, fallback=float(budget_usd) if budget_usd is not None else 80.0)

    by_id = {r["id"]: r for r in rows}
    thresholds = cfg.get("thresholds") or {}
    topup_urls = cfg.get("topup_urls") or {}
    labels = cfg.get("labels") or {}
    or_cap = _read_openrouter_cap_usd(OPENROUTER_CAPS_CONFIG)

    def _api_row(row_id: str, default_label: str, *, cap_usd: float | None = None) -> dict[str, Any]:
        existing = by_id.get(row_id)
        if existing is not None:
            entry = dict(existing)
        else:
            m_entry = manual.get(row_id)
            m_val = _finite_num(m_entry.get("value")) if m_entry else None
            entry = {
                "id": row_id,
                "label": str(labels.get(row_id) or default_label),
                "value": _clean_number(m_val, "usd") if (m_val is not None and m_val >= 0) else None,
                "unit": "usd",
                "low": _is_low(float(m_val), thresholds.get(row_id)) if m_val is not None else False,
                "topup_url": str(topup_urls.get(row_id) or ""),
                "source": "manual" if m_val is not None else "unmeasured",
                "estimated": False,
                "as_of": (m_entry or {}).get("ts") or "",
            }
        if cap_usd is not None:
            entry["cap_usd"] = cap_usd
        return entry

    api_rows: list[dict[str, Any]] = [
        _api_row("fal", "fal.ai"),
        _api_row("openrouter", "OpenRouter", cap_usd=or_cap),
        _api_row("google_paid", "Google Paid"),
        _api_row("runpod", "RunPod"),
    ]

    def _sub_row(
        row_id: str,
        default_label: str,
        unit: str,
        *,
        value: int | float | None,
        max_val: int | float | None = None,
        sub_note: str = "",
        source: str = "manual",
        as_of: str = "",
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": row_id,
            "label": str(labels.get(row_id) or default_label),
            "value": value,
            "unit": unit,
            "low": _is_low(float(value), thresholds.get(row_id)) if value is not None else False,
            "topup_url": str(topup_urls.get(row_id) or ""),
            "source": source if value is not None else "unmeasured",
            "estimated": False,
            "as_of": as_of,
        }
        if max_val is not None:
            entry["max"] = max_val
        if sub_note:
            entry["sub_note"] = sub_note
            entry["sub"] = sub_note
        return entry

    flow_m = manual.get("flow")
    flow_val = _finite_num(flow_m.get("value")) if flow_m else None
    el_m = manual.get("elevenlabs")
    el_val = _finite_num(el_m.get("value")) if el_m else None
    cu_m = manual.get("colab") or manual.get("colab_cu")
    cu_val = _finite_num(cu_m.get("value")) if cu_m else None
    fi_rem, fi_day = _read_flow_image_remaining(root / FLOW_IMAGE_DAILY_REL, now=cur_now)

    sub_rows: list[dict[str, Any]] = [
        _sub_row(
            "flow",
            "Google Flow",
            "credits",
            value=_clean_number(flow_val, "credits") if flow_val is not None else None,
            max_val=DEFAULT_FLOW_MAX,
            sub_note="+50/วัน",
            as_of=(flow_m or {}).get("ts") or "",
        ),
        _sub_row(
            "elevenlabs",
            "ElevenLabs",
            "chars",
            value=_clean_number(el_val, "credits") if el_val is not None else None,
            max_val=DEFAULT_ELEVENLABS_MAX,
            as_of=(el_m or {}).get("ts") or "",
        ),
        _sub_row(
            "flow_image",
            "Flow Image",
            "images",
            value=fi_rem,
            max_val=DEFAULT_FLOW_IMAGE_MAX,
            sub_note="ฟรี/วัน",
            source="flow_image_daily",
            as_of=fi_day,
        ),
        _sub_row(
            "colab",
            "Colab",
            "cu",
            value=_clean_number(cu_val, "cu") if cu_val is not None else None,
            as_of=(cu_m or {}).get("ts") or "",
        ),
    ]

    budget, daily_spend_7d = _build_budget_and_7d(
        root=root,
        now=cur_now,
        month_cap=month_cap,
        ledger=ledger,
    )
    plans = _read_plans(root / USAGE_BUDGET_REL)
    collectors = _read_collectors(now=cur_now, conn_ctx=collectors_conn_ctx)

    return {
        "at": at_iso,
        "currency": str(cfg.get("currency") or "USD"),
        "total_usd": total_usd,
        "cash_total_usd": cash_total_usd,
        "low_count": low_count,
        "budget_usd": budget_usd if budget_usd is not None else 80,
        "daily_target_usd": budget["daily_target_usd"],
        "rows": rows,
        "api_rows": api_rows,
        "subscription_rows": sub_rows,
        "sub_rows": sub_rows,
        "budget": budget,
        "daily_spend_7d": daily_spend_7d,
        "plans": plans,
        "collectors": collectors,
    }


def write_snapshot(
    output_path: Path = DEFAULT_OUTPUT,
    *,
    config_path: Path = DEFAULT_CONFIG,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build snapshot and write it atomically to output_path."""
    payload = build_snapshot(config_path=config_path, data_root=data_root, now=now)
    _atomic_write_text(output_path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return payload


# --------------------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help="Path to credit-balance.yaml (default: config/credit-balance.yaml)",
    )
    common.add_argument(
        "--data-root",
        type=Path,
        default=None,
        help="Root directory containing state/ (default: $ORG_ROOT or repo root)",
    )

    ap = argparse.ArgumentParser(
        description="Build credit-balance widget snapshot and record local credit ledgers.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("snapshot", parents=[common], help="Write credit-balance.json atomically")
    p_snap.add_argument(
        "--out",
        "-o",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output JSON path (default: /opt/usage/credit-balance.json)",
    )

    p_set = sub.add_parser("set", parents=[common], help="Record a manual balance (flow, colab_cu)")
    p_set.add_argument("id", help="Row id, e.g. flow or colab_cu")
    p_set.add_argument("value", type=float, help="Current remaining balance (>= 0)")
    p_set.add_argument("--note", default="", help="Optional note")

    p_dep = sub.add_parser("deposit", parents=[common], help="Append a Google deposit to state/credits/deposits.jsonl")
    p_dep.add_argument("bucket", choices=list(VALID_DEPOSIT_BUCKETS), help="Deposit bucket (google_paid or google_free)")
    p_dep.add_argument("usd", type=float, help="Deposit amount in USD (> 0)")
    p_dep.add_argument("--thb", type=float, default=None, help="Optional amount paid in THB")
    p_dep.add_argument("--date", default=None, help="Deposit date YYYY-MM-DD (default: today TH)")
    p_dep.add_argument("--note", default="", help="Optional note")

    p_spend = sub.add_parser("spend", parents=[common], help="Record a paid Gemini call in google-spend.jsonl")
    p_spend.add_argument("provider", choices=["google"], help="Provider name (google)")
    p_spend.add_argument("usd", type=float, help="Estimated call cost in USD (>= 0)")
    p_spend.add_argument("--by", required=True, help="Caller / tool / session name")
    p_spend.add_argument("--note", default="", help="Optional note")

    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        if args.cmd == "snapshot":
            payload = write_snapshot(
                args.out,
                config_path=args.config,
                data_root=args.data_root,
            )
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "set":
            rec = record_manual(args.id, args.value, note=args.note, data_root=args.data_root)
            print(json.dumps(rec, ensure_ascii=False))
            return 0
        if args.cmd == "deposit":
            rec = record_deposit(
                args.bucket,
                args.usd,
                thb=args.thb,
                date=args.date,
                note=args.note,
                data_root=args.data_root,
            )
            print(json.dumps(rec, ensure_ascii=False))
            return 0
        if args.cmd == "spend":
            rec = record_google_spend(
                args.usd,
                by=args.by,
                note=args.note,
                data_root=args.data_root,
            )
            print(json.dumps(rec, ensure_ascii=False))
            return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
