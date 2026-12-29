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
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.spend_ledger import (  # noqa: E402
    CAUSES,
    GRANT_SCOPES,
    LANES,
    RESULTS,
    UNITS,
    SpendRuleError,
    day_end_bkk,
    open_spend_ledger,
    week_end_bkk,
)

DEFAULT_DB = ROOT / "state" / "spend_ledger.sqlite3"
_RUN_CARD_ID_RE = re.compile(r"^RUN-\d{8}-\d{4}-[0-9a-zA-Z]+$")


_GRANT_CAN_DO_RE = re.compile(r"\bgrant\s+(\d+(?:\.\d+)?)\s+([a-z_]+)\b", re.IGNORECASE)
_GRANT_LANE_KV_RE = re.compile(r"\blane=([a-z]+)\b", re.IGNORECASE)
_GRANT_SCOPE_KV_RE = re.compile(r"\bscope=(day|week)\b", re.IGNORECASE)
_CMD_UNIT_RE = re.compile(r"--unit\s+([a-z_]+)\b", re.IGNORECASE)
_CMD_AMOUNT_RE = re.compile(r"--(?:amount|cap)\s+(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_CMD_LANE_RE = re.compile(r"--lane\s+([a-z]+)\b", re.IGNORECASE)
_CMD_SCOPE_RE = re.compile(r"--scope\s+(day|week)\b", re.IGNORECASE)


def _fetch_hub_card(card_id: str) -> dict[str, Any]:
    from tools import ask_run

    return ask_run._unwrap(ask_run._call("GET", ask_run._record_path(card_id)))


def verify_grant_card(
    card_id: str,
    *,
    unit: str,
    amount: float,
    lane: str | None = None,
    scope: str | None = None,
    fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify a grant card against Run Inbox hub before recording it.

    Requires:
      - valid `RUN-...` id and card exists on Run Inbox hub
      - `status` in `('done', 'approved')` and `risk == 'red'` (Face ID)
      - explicit grant purpose (`template == 'grant'` or explicit grant fields/command)
      - matching `unit` and `approved_amount >= requested amount`
      - matching `lane` (and `scope`) when present on the card
    """
    cid = str(card_id or "").strip()
    if not _RUN_CARD_ID_RE.match(cid):
        raise SpendRuleError(f"invalid grant card_id format {cid!r}")
    fetch = fetcher or _fetch_hub_card
    try:
        rec = fetch(cid)
    except Exception as exc:
        raise SpendRuleError(f"cannot verify grant card {cid!r} on Run Inbox hub: {exc}") from exc
    if not isinstance(rec, dict) or str(rec.get("id") or "") != cid:
        raise SpendRuleError(f"grant card {cid!r} not found on Run Inbox hub")
    status = str(rec.get("status") or "").strip().lower()
    if status not in ("done", "approved"):
        raise SpendRuleError(f"grant card {cid!r} is in status {status!r} (must be done/approved)")
    risk = str(rec.get("risk") or "").strip().lower()
    if risk != "red":
        raise SpendRuleError(f"grant card {cid!r} has risk {risk!r} (must be red / Face ID approved)")

    template = str(rec.get("template") or "").strip().lower()
    raw_fields = rec.get("fields")
    fields: dict[str, Any] = {}
    if isinstance(raw_fields, str):
        try:
            parsed = json.loads(raw_fields)
            if isinstance(parsed, dict):
                fields = parsed
        except ValueError:
            fields = {}
    elif isinstance(raw_fields, dict):
        fields = raw_fields
    spend = rec.get("spend") if isinstance(rec.get("spend"), dict) else {}
    command = str(rec.get("command") or "")

    # Refuse non-grant templates outright (e.g. delete / deploy / update red cards).
    if template and template != "grant":
        raise SpendRuleError(f"grant card {cid!r} has template {template!r} (must be 'grant')")

    fields_text = " ".join(str(v) for v in fields.values() if v is not None)
    combined_text = f"{fields_text} {command}"

    has_grant_purpose = (template == "grant") or bool(_GRANT_CAN_DO_RE.search(combined_text))
    if not has_grant_purpose:
        raise SpendRuleError(f"grant card {cid!r} is not a budget grant card (missing grant template/metadata)")

    # Extract approved (unit, amount) from spend metadata, fields, or command.
    card_unit: str | None = None
    card_amount: float | None = None
    if spend.get("unit") and (spend.get("cap") is not None or spend.get("amount") is not None):
        card_unit = str(spend["unit"]).strip().lower()
        raw_amt = spend.get("cap") if spend.get("cap") is not None else spend.get("amount")
        try:
            card_amount = float(raw_amt)
        except (TypeError, ValueError):
            card_amount = None
    if card_unit is None or card_amount is None:
        m = _GRANT_CAN_DO_RE.search(fields_text) or _GRANT_CAN_DO_RE.search(command)
        if m:
            card_amount = float(m.group(1))
            card_unit = m.group(2).lower()
    if card_unit is None or card_amount is None:
        mu = _CMD_UNIT_RE.search(command)
        ma = _CMD_AMOUNT_RE.search(command)
        if mu and ma:
            card_unit = mu.group(1).lower()
            card_amount = float(ma.group(1))

    if card_unit is None or card_amount is None:
        raise SpendRuleError(f"grant card {cid!r} missing approved grant unit/amount metadata")
    if card_unit != unit.strip().lower():
        raise SpendRuleError(
            f"grant card {cid!r} unit mismatch: card has {card_unit!r}, requested {unit!r}"
        )
    if float(amount) > card_amount + 1e-9:
        raise SpendRuleError(
            f"grant card {cid!r} approved {card_amount:g} {card_unit}, requested {amount:g} {unit}"
        )

    # Check lane if present on the card.
    card_lane = str(rec.get("lane") or "").strip().lower()
    if not card_lane:
        ml = _GRANT_LANE_KV_RE.search(fields_text) or _CMD_LANE_RE.search(command)
        if ml:
            card_lane = ml.group(1).lower()
    if card_lane and lane and card_lane != lane.strip().lower():
        raise SpendRuleError(
            f"grant card {cid!r} lane mismatch: card has {card_lane!r}, requested {lane!r}"
        )

    # Check scope if explicitly named on the card.
    ms = _GRANT_SCOPE_KV_RE.search(fields_text) or _CMD_SCOPE_RE.search(command)
    if ms and scope and ms.group(1).lower() != scope.strip().lower():
        raise SpendRuleError(
            f"grant card {cid!r} scope mismatch: card has {ms.group(1)!r}, requested {scope!r}"
        )
    return rec


def build_grant_card_args(
    lane: str,
    unit: str,
    amount: float,
    why: str,
    *,
    scope: str = "day",
) -> list[str]:
    """Return valid `tools/ask_run.py create --template grant ...` argv."""
    eff_scope = str(scope or "").strip().lower()
    if eff_scope not in GRANT_SCOPES:
        raise SpendRuleError(f"invalid grant scope {scope!r}: only 'day' or 'week' allowed")
    if lane not in LANES:
        raise SpendRuleError(f"invalid lane {lane!r}")
    if unit not in UNITS:
        raise SpendRuleError(f"invalid unit {unit!r}")
    if amount <= 0:
        raise SpendRuleError("amount must be > 0")
    clean_why = " ".join(why.split()).strip()[:200] or f"Special budget grant: {lane} +{amount:g} {unit}"
    fields = {
        "title": f"Grant {amount:g} {unit} for {lane} ({eff_scope})",
        "can_do": f"grant {amount:g} {unit} for lane={lane} scope={eff_scope}",
        "must_ask": "Exceeding hard monthly cap or another unit/scope",
        "until": f"{eff_scope} end BKK (clipped to month cap)",
    }
    argv = [
        "bash", "scripts/hub/org-python.sh", "tools/ask_run.py", "create",
        "--host", "contabo",
        "--risk", "red",
        "--why", clean_why,
        "--what", f"Grant {lane} +{amount:g} {unit}"[:40],
        "--does", f"Raise {eff_scope} room by {amount:g} {unit} (clipped to month cap)"[:70],
        "--impact", "Red Face ID grant; hard monthly cap unchanged"[:70],
        "--command", f"python3 tools/spend_ledger.py status --unit {unit} --month-cap 0 --lane {lane}",
        "--no-spend", f"grant approval only (unit={unit} amount={amount:g} scope={eff_scope})",
        "--template", "grant",
        "--fields", json.dumps(fields, ensure_ascii=False),
    ]
    if lane != "shared":
        argv.extend(["--lane", lane])
    return argv


def main(
    argv: list[str] | None = None,
    *,
    card_fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", type=Path, default=None, help="Explicit SQLite ledger path (bypasses ORG_DB_URL)")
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

    p_so = sub.add_parser("settle-orphan", help="Settle a stuck reserved row from a killed run with an audit reason")
    p_so.add_argument("--entry-id", "--spend-id", dest="entry_id", required=True)
    p_so.add_argument("--actual", required=True, type=float)
    p_so.add_argument("--reason", required=True)
    p_so.add_argument("--set-by", default="cli:settle-orphan")
    p_so.add_argument("--result", default=None, choices=sorted(RESULTS))
    p_so.add_argument("--cause", default=None, choices=sorted(CAUSES))

    p_rel = sub.add_parser("release", help="Release an unsettled reservation")
    p_rel.add_argument("--spend-id", required=True)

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
    p_gp.add_argument("--scope", default="day", choices=sorted(GRANT_SCOPES))

    p_grc = sub.add_parser("grant-record", help="Record a hub-verified red/Face ID special grant card")
    p_grc.add_argument("--card-id", required=True)
    p_grc.add_argument("--lane", required=True, choices=sorted(LANES))
    p_grc.add_argument("--unit", required=True, choices=sorted(UNITS))
    p_grc.add_argument("--amount", required=True, type=float)
    p_grc.add_argument("--scope", default="day", choices=sorted(GRANT_SCOPES))
    p_grc.add_argument("--expires-end-of-month", action="store_true", help="Forbidden: month cap is hard")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "grant-prepare":
            argv_out = build_grant_card_args(args.lane, args.unit, args.amount, args.why, scope=args.scope)
            print(json.dumps({"argv": argv_out}, ensure_ascii=False, indent=2))
            return 0
        eff_db = args.db
        if eff_db is None and not os.environ.get("ORG_DB_URL", "").strip():
            eff_db = DEFAULT_DB
        with open_spend_ledger(eff_db) as ledger:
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
            elif args.cmd == "settle-orphan":
                audit = ledger.settle_orphan(
                    args.entry_id,
                    args.actual,
                    reason=args.reason,
                    set_by=args.set_by,
                    result=args.result,
                    cause=args.cause,
                )
                print(json.dumps(audit, ensure_ascii=False))
            elif args.cmd == "release":
                ledger.release(args.spend_id)
                print(json.dumps({"released": args.spend_id}))
            elif args.cmd == "grade":
                ledger.grade_result(args.spend_id, result=args.result, set_by=args.set_by, cause=args.cause)
                print(json.dumps({"graded": args.spend_id, "result": args.result, "cause": args.cause}))
            elif args.cmd == "grant-record":
                if args.expires_end_of_month:
                    raise SpendRuleError("month-end grant expiry is forbidden (month cap is hard); use --scope day or --scope week")
                verify_grant_card(
                    args.card_id,
                    unit=args.unit,
                    amount=args.amount,
                    lane=args.lane,
                    scope=args.scope,
                    fetcher=card_fetcher,
                )
                now = dt.datetime.now(dt.timezone.utc)
                expires_at = day_end_bkk(now) if args.scope == "day" else week_end_bkk(now)
                gid = ledger.record_grant(
                    card_id=args.card_id,
                    lane=args.lane,
                    unit=args.unit,
                    amount=args.amount,
                    granted_at=now,
                    expires_at=expires_at,
                    scope=args.scope,
                )
                print(json.dumps({
                    "grant_id": gid,
                    "card_id": args.card_id,
                    "scope": args.scope,
                    "expires_at": expires_at.isoformat(),
                }))
    except SpendRuleError as exc:
        print(f"spend_ledger: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
