#!/usr/bin/env python3
"""Zero-model daily summary for LuNar stateless shadow mode JSONL logs.

Reads `shadow-YYYY-MM-DD.jsonl` (0600, outside git) and prints:
- turn count (total, by status, by channel)
- action match / mismatch / match_rate + confusion matrix (agno -> shadow)
- facts gate summary for BOTH sides (categories only, zero customer text)
- shadow rule counts, spend USD totals, cap/gate stops, error counts

Usage:
    python tools/lunar_shadow_summary.py [--date YYYY-MM-DD] [--store-dir <path>] [--prune] [--json]
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.care.lunar_shadow import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    load_shadow_config,
    prune_old_shadow_files,
)

BKK = timezone(timedelta(hours=7))


def summarize_day(
    store_dir: Path,
    day_bkk: str,
    *,
    daily_cap_usd: float | None = None,
    pruned_files: list[str] | None = None,
) -> dict[str, Any]:
    path = Path(store_dir) / f"shadow-{day_bkk}.jsonl"
    by_status: Counter[str] = Counter()
    by_channel: Counter[str] = Counter()
    by_broker_context: Counter[str] = Counter()
    samples_by_reason: Counter[str] = Counter()
    action_matrix: Counter[str] = Counter()
    shadow_rules: Counter[str] = Counter()
    agno_reasons: Counter[str] = Counter()
    agno_policy: Counter[str] = Counter()
    shadow_reasons: Counter[str] = Counter()
    shadow_policy: Counter[str] = Counter()
    errors: Counter[str] = Counter()

    total_turns = 0
    compared = 0
    excluded_missing_broker = 0
    match_count = 0
    mismatch_count = 0
    agno_ok = 0
    agno_fail = 0
    shadow_ok = 0
    shadow_fail = 0
    total_usd = 0.0
    ok_usd = 0.0
    ok_count = 0

    if path.is_file():
        with path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    rec = json.loads(raw_line)
                except ValueError:
                    errors["corrupt_jsonl_line"] += 1
                    continue
                if not isinstance(rec, dict):
                    continue
                total_turns += 1
                st = str(rec.get("status") or "unknown")
                by_status[st] += 1
                by_channel[str(rec.get("channel") or "unknown")] += 1
                usd = float(rec.get("usd") or 0.0)
                total_usd += usd

                af = rec.get("agno_facts")
                if isinstance(af, dict):
                    if af.get("ok"):
                        agno_ok += 1
                    else:
                        agno_fail += 1
                    for r in af.get("reason_categories") or ():
                        agno_reasons[str(r)] += 1
                    for p in af.get("policy_claim_categories") or ():
                        agno_policy[str(p)] += 1

                if st == "ok":
                    ok_count += 1
                    ok_usd += usd
                    bctx = str(rec.get("broker_context") or "none")
                    by_broker_context[bctx] += 1
                    sample = rec.get("sample")
                    if isinstance(sample, dict) and sample.get("sample_reason"):
                        samples_by_reason[str(sample["sample_reason"])] += 1
                    if rec.get("shadow_rule"):
                        shadow_rules[str(rec["shadow_rule"])] += 1
                    sf = rec.get("shadow_facts")
                    if isinstance(sf, dict):
                        if sf.get("ok"):
                            shadow_ok += 1
                        else:
                            shadow_fail += 1
                        for r in sf.get("reason_categories") or ():
                            shadow_reasons[str(r)] += 1
                        for p in sf.get("policy_claim_categories") or ():
                            shadow_policy[str(p)] += 1
                    if bctx == "missing":
                        excluded_missing_broker += 1
                    else:
                        compared += 1
                        if rec.get("action_match") is True:
                            match_count += 1
                        else:
                            mismatch_count += 1
                        aa = str(rec.get("agno_action") or "unknown")
                        sa = str(rec.get("shadow_action") or "unknown")
                        action_matrix[f"{aa}->{sa}"] += 1
                elif rec.get("error_kind"):
                    errors[str(rec["error_kind"])] += 1

    return {
        "date": day_bkk,
        "file_exists": path.is_file(),
        "total_turns": total_turns,
        "by_status": dict(sorted(by_status.items())),
        "by_channel": dict(sorted(by_channel.items())),
        "by_broker_context": dict(sorted(by_broker_context.items())),
        "excluded_missing_broker": excluded_missing_broker,
        "compared_turns": compared,
        "action_match": match_count,
        "action_mismatch": mismatch_count,
        "match_rate": round(match_count / compared, 4) if compared else None,
        "action_matrix": dict(sorted(action_matrix.items())),
        "samples_saved": dict(sorted(samples_by_reason.items())),
        "facts_both_sides": {
            "agno_ok": agno_ok,
            "agno_fail": agno_fail,
            "agno_reasons": dict(sorted(agno_reasons.items())),
            "agno_policy_claims": dict(sorted(agno_policy.items())),
            "shadow_ok": shadow_ok,
            "shadow_fail": shadow_fail,
            "shadow_reasons": dict(sorted(shadow_reasons.items())),
            "shadow_policy_claims": dict(sorted(shadow_policy.items())),
        },
        "shadow_rules": dict(sorted(shadow_rules.items())),
        "spend": {
            "total_usd": round(total_usd, 6),
            "avg_usd_per_ok_turn": round(ok_usd / ok_count, 6) if ok_count else 0.0,
            "stopped_daily_cap": int(by_status.get("stopped_daily_cap", 0)),
            "stopped_spend_gate": int(by_status.get("stopped_spend_gate", 0)),
            "daily_cap_usd": daily_cap_usd,
        },
        "errors": dict(sorted(errors.items())),
        "pruned_files": list(pruned_files or []),
    }


def format_text_summary(summary: dict[str, Any]) -> str:
    fb = summary["facts_both_sides"]
    sp = summary["spend"]
    mr = f"{summary['match_rate'] * 100:.1f}%" if summary["match_rate"] is not None else "n/a"
    lines = [
        f"LuNar Shadow Summary ({summary['date']})",
        f"- turns: {summary['total_turns']} (status={summary['by_status']}, channels={summary['by_channel']})",
        f"- action match: {summary['action_match']}/{summary['compared_turns']} ({mr}), mismatch={summary['action_mismatch']}, excluded_missing_broker={summary['excluded_missing_broker']}, matrix={summary['action_matrix']}",
        f"- broker_context: {summary['by_broker_context']} samples={summary['samples_saved']}",
        f"- facts (agno): ok={fb['agno_ok']} fail={fb['agno_fail']} reasons={fb['agno_reasons']} policy={fb['agno_policy_claims']}",
        f"- facts (shadow): ok={fb['shadow_ok']} fail={fb['shadow_fail']} reasons={fb['shadow_reasons']} policy={fb['shadow_policy_claims']}",
        f"- spend: total=${sp['total_usd']:.5f} avg=${sp['avg_usd_per_ok_turn']:.5f}/ok cap_stops={sp['stopped_daily_cap']} gate_stops={sp['stopped_spend_gate']}",
    ]
    if summary["shadow_rules"]:
        lines.append(f"- shadow rules: {summary['shadow_rules']}")
    if summary["errors"]:
        lines.append(f"- errors: {summary['errors']}")
    if summary["pruned_files"]:
        lines.append(f"- pruned (>14d): {len(summary['pruned_files'])} files")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Zero-model daily summary for LuNar shadow JSONL logs")
    p.add_argument("--date", default=None, help="Bangkok date YYYY-MM-DD (default: today BKK)")
    p.add_argument("--store-dir", default=None, help="override shadow store directory")
    p.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="path to config/care.yaml")
    p.add_argument("--prune", action="store_true", help="prune shadow JSONL files older than retention_days")
    p.add_argument("--json", action="store_true", help="output JSON")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_shadow_config(Path(args.config))
    store_dir = Path(args.store_dir) if args.store_dir else cfg.store_dir
    day_bkk = args.date or datetime.now(BKK).strftime("%Y-%m-%d")
    pruned = (
        prune_old_shadow_files(store_dir, retention_days=cfg.retention_days)
        if args.prune
        else []
    )
    summary = summarize_day(
        store_dir,
        day_bkk,
        daily_cap_usd=cfg.daily_cap_usd,
        pruned_files=pruned,
    )
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_text_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
