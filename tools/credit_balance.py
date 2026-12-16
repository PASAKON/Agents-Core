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
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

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


def build_snapshot(
    *,
    config_path: Path = DEFAULT_CONFIG,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Assemble the credit-balance widget payload from local files only."""
    cfg = load_config(config_path)
    root = data_root or _default_data_root()
    at_iso = _now_iso(now)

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
    low_count = sum(1 for r in rows if r["low"])
    budget_usd = _finite_num(cfg.get("budget_usd"))

    return {
        "at": at_iso,
        "currency": str(cfg.get("currency") or "USD"),
        "total_usd": total_usd,
        "low_count": low_count,
        "budget_usd": budget_usd if budget_usd is not None else 80,
        "rows": rows,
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
