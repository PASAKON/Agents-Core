#!/usr/bin/env python3
"""Daily-counted 0-credit Google Flow image pipe (spend-control-plan §12).

Tracks Asia/Bangkok daily image counts locally for Flow's 0-credit quotas:
  - nano-banana-3-1k:   600 / day
  - nano-banana-3-2k:   300 / day
  - nano-banana-2.1:   1000 / day
  - nano-banana-2-lite:1000 / day

HARD RULE: ZERO paid API fallback. When the daily quota is reached, this tool
refuses cleanly (exit 3) and never falls back to Gemini API or fal.ai.

Usage:
    python3 tools/flow_image.py --model nano-banana-3-2k --check-quota
    python3 tools/flow_image.py --model nano-banana-3-2k --prompt "art" --dry-run
    python3 tools/flow_image.py --model nano-banana-3-2k --count 1 --record
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BKK = dt.timezone(dt.timedelta(hours=7))
DEFAULT_COUNTER = ROOT / "state" / "flow_image_daily.json"

DAILY_CAPS: dict[str, int] = {
    "nano-banana-3-1k": 600,
    "nano-banana-3-2k": 300,
    "nano-banana-2.1": 1000,
    "nano-banana-2-lite": 1000,
}

# Google Flow groups 2.1 and 2-lite into one shared 1,000/day bucket.
CAP_GROUP: dict[str, str] = {
    "nano-banana-3-1k": "nano-banana-3-1k",
    "nano-banana-3-2k": "nano-banana-3-2k",
    "nano-banana-2.1": "nano-banana-2-shared",
    "nano-banana-2-lite": "nano-banana-2-shared",
}
GROUP_CAPS: dict[str, int] = {
    "nano-banana-3-1k": 600,
    "nano-banana-3-2k": 300,
    "nano-banana-2-shared": 1000,
}

EXIT_OK = 0
EXIT_CAP = 3


def bkk_today(now: dt.datetime | None = None) -> str:
    ts = now or dt.datetime.now(dt.timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(BKK).strftime("%Y-%m-%d")


def _load_counts(path: Path, day: str) -> dict[str, int]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("day") == day and isinstance(data.get("counts"), dict):
            return {str(k): int(v) for k, v in data["counts"].items()}
    except (OSError, ValueError):
        pass
    return {}


def _save_counts(path: Path, day: str, counts: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"day": day, "counts": counts}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def check_and_optionally_record(
    model: str,
    count: int = 1,
    *,
    counter_path: Path = DEFAULT_COUNTER,
    record: bool = False,
    now: dt.datetime | None = None,
) -> dict:
    if model not in DAILY_CAPS:
        raise ValueError(f"unsupported Flow image model {model!r}; allowed: {sorted(DAILY_CAPS)}")
    if count < 0:
        raise ValueError("count must be >= 0")
    day = bkk_today(now)
    group = CAP_GROUP[model]
    cap = GROUP_CAPS[group]

    counter_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = counter_path.with_suffix(".lock")
    with open(lock_file, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        counts = _load_counts(counter_path, day)
        used = int(counts.get(group, 0))
        allowed = (used + count) <= cap
        if record and count > 0 and allowed:
            counts[group] = used + count
            _save_counts(counter_path, day, counts)
            used = counts[group]
    return {
        "day": day,
        "model": model,
        "group": group,
        "used": used,
        "cap": cap,
        "remaining": max(0, cap - used),
        "allowed": allowed,
        "cost_credits": 0,
        "paid_fallback": False,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", required=True, choices=sorted(DAILY_CAPS))
    ap.add_argument("--count", type=int, default=1, help="Number of images to generate/record")
    ap.add_argument("--prompt", default="", help="Prompt text for Winbox Flow browser image spec")
    ap.add_argument("--counter", type=Path, default=DEFAULT_COUNTER, help="Daily counter JSON path")
    ap.add_argument("--check-quota", action="store_true", help="Print daily remaining quota and exit")
    ap.add_argument("--dry-run", action="store_true", help="Verify quota and print action spec without recording")
    ap.add_argument("--record", action="store_true", help="Record image count against today's BKK quota")
    args = ap.parse_args(argv)

    if args.check_quota:
        info = check_and_optionally_record(args.model, count=0, counter_path=args.counter, record=False)
        print(json.dumps(info, indent=2))
        return EXIT_OK

    info = check_and_optionally_record(
        args.model,
        count=args.count,
        counter_path=args.counter,
        record=bool(args.record and not args.dry_run),
    )
    if not info["allowed"]:
        print(
            f"flow_image: daily 0-credit cap reached for {args.model} "
            f"({info['used']}/{info['cap']} on {info['day']}); refusing with NO paid API fallback",
            file=sys.stderr,
        )
        print(json.dumps(info, indent=2))
        return EXIT_CAP
    if args.dry_run:
        info["dry_run"] = True
        info["prompt_preview"] = args.prompt[:120]
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
