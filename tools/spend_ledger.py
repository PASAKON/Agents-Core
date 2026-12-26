#!/usr/bin/env python3
"""CLI for the spend & waste ledger and special grant cards (Part A + B + §13).

Enforcement defaults to OFF until enabled in config/spend-budgets.yaml after the CEO card.
Usage:
    python3 tools/spend_ledger.py status --unit usd --month-cap 80
    python3 tools/spend_ledger.py grant-prepare --lane cmo --unit usd --amount 10 --why "extra shoot"
    python3 tools/spend_ledger.py grant-record --card-id RUN-20261226-0001-abcd --lane cmo --unit usd --amount 10 --expires-end-of-month
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.spend_ledger import CAUSES, LANES, RESULTS, UNITS, SpendLedger, SpendRuleError, month_bounds_bkk  # noqa: E402

DEFAULT_DB = ROOT / "state" / "spend_ledger.sqlite3"


def build_grant_card_args(lane: str, unit: str, amount: float, why: str) -> list[str]:
    """Return exact `tools/ask_run.py create --template grant ...` argv."""
    if lane not in LANES:
        raise SpendRuleError(f"invalid lane {lane!r}")
    if unit not in UNITS:
        raise SpendRuleError(f"invalid unit {unit!r}")
    if amount <= 0:
        raise SpendRuleError("amount must be > 0")
    return [
        "bash", "scripts/hub/org-python.sh", "tools/ask_run.py", "create",
        "--template", "grant",
        "--title", f"Special budget grant: {lane} +{amount:g} {unit}",
        "--reason", why.strip()[:200],
        "--unit", unit,
        "--amount", f"{amount:g}",
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite ledger path")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Show carry-over allowance for a unit")
    p_st.add_argument("--unit", required=True, choices=sorted(UNITS))
    p_st.add_argument("--month-cap", required=True, type=float)
    p_st.add_argument("--lane", default=None, choices=sorted(LANES))

    p_res = sub.add_parser("reserve", help="Reserve amount before a paid call")
    p_res.add_argument("--lane", required=True, choices=sorted(LANES))
    p_res.add_argument("--provider", required=True)
    p_res.add_argument("--unit", required=True, choices=sorted(UNITS))
    p_res.add_argument("--amount", required=True, type=float)
    p_res.add_argument("--by", required=True)
    p_res.add_argument("--card-id", default=None)
    p_res.add_argument("--episode-id", default=None)
    p_res.add_argument("--redo-of", default=None)
    p_res.add_argument("--month-cap", type=float, default=None)
    p_res.add_argument("--enforce-budget", action="store_true")
    p_res.add_argument("--refuse-third-redo", action="store_true")

    p_set = sub.add_parser("settle", help="Settle a reservation at actual cost")
    p_set.add_argument("--spend-id", required=True)
    p_set.add_argument("--actual", required=True, type=float)

    p_gr = sub.add_parser("grade", help="Grade a spend item result (§13)")
    p_gr.add_argument("--spend-id", required=True)
    p_gr.add_argument("--result", required=True, choices=sorted(RESULTS))
    p_gr.add_argument("--set-by", required=True)
    p_gr.add_argument("--cause", default=None, choices=sorted(CAUSES))

    p_gp = sub.add_parser("grant-prepare", help="Print exact ask_run.py create --template grant args")
    p_gp.add_argument("--lane", required=True, choices=sorted(LANES))
    p_gp.add_argument("--unit", required=True, choices=sorted(UNITS))
    p_gp.add_argument("--amount", required=True, type=float)
    p_gp.add_argument("--why", required=True)

    p_grc = sub.add_parser("grant-record", help="Record an approved special grant card")
    p_grc.add_argument("--card-id", required=True)
    p_grc.add_argument("--lane", required=True, choices=sorted(LANES))
    p_grc.add_argument("--unit", required=True, choices=sorted(UNITS))
    p_grc.add_argument("--amount", required=True, type=float)
    p_grc.add_argument("--expires-end-of-month", action="store_true")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "grant-prepare":
            argv_out = build_grant_card_args(args.lane, args.unit, args.amount, args.why)
            print(json.dumps({"argv": argv_out}, ensure_ascii=False, indent=2))
            return 0
        with SpendLedger(args.db) as ledger:
            if args.cmd == "status":
                snap = ledger.allowance(args.unit, args.month_cap, lane=args.lane)
                print(json.dumps(snap.__dict__, indent=2))
            elif args.cmd == "reserve":
                sid = ledger.reserve(
                    lane=args.lane,
                    provider=args.provider,
                    unit=args.unit,
                    reserved_amount=args.amount,
                    reserved_by=args.by,
                    card_id=args.card_id,
                    episode_id=args.episode_id,
                    redo_of=args.redo_of,
                    month_cap=args.month_cap,
                    enforce_budget=args.enforce_budget,
                    refuse_third_redo=args.refuse_third_redo,
                )
                print(json.dumps({"spend_id": sid}))
            elif args.cmd == "settle":
                ledger.settle(args.spend_id, args.actual)
                print(json.dumps({"settled": args.spend_id, "actual": args.actual}))
            elif args.cmd == "grade":
                ledger.grade_result(args.spend_id, result=args.result, set_by=args.set_by, cause=args.cause)
                print(json.dumps({"graded": args.spend_id, "result": args.result, "cause": args.cause}))
            elif args.cmd == "grant-record":
                now = dt.datetime.now(dt.timezone.utc)
                _, m_end, _ = month_bounds_bkk(now)
                gid = ledger.record_grant(
                    card_id=args.card_id,
                    lane=args.lane,
                    unit=args.unit,
                    amount=args.amount,
                    granted_at=now,
                    expires_at=m_end if args.expires_end_of_month else m_end,
                )
                print(json.dumps({"grant_id": gid, "card_id": args.card_id, "expires_at": m_end.isoformat()}))
    except SpendRuleError as exc:
        print(f"spend_ledger: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
