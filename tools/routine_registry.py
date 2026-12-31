#!/usr/bin/env python3
"""CLI for the 2-tier KPI & Routine Registry (origin: cxo vs origin: ceo)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.routine_registry import (  # noqa: E402
    DEFAULT_SEED_PATH,
    DEFAULT_STORE_PATH,
    VALID_KINDS,
    VALID_ORIGINS,
    RoutineRegistryError,
    RoutineRegistryForbidden,
    delete_entry,
    list_entries,
    upsert_entry,
)


def _check_not_family_turn(
    action: str,
    *,
    environ: dict[str, str] | None = None,
    gate_fn: Callable[[str, dict[str, Any], str], tuple[bool, str, bool]] | None = None,
) -> None:
    env = os.environ if environ is None else environ
    if env.get("SOMPONG_COO_SESSION") != "1":
        return
    if env.get("ORG_COS_UNIFIED_GATE") != "1" and gate_fn is None:
        raise RoutineRegistryForbidden(
            "routine_registry refused: SOMPONG_COO_SESSION=1 without ORG_COS_UNIFIED_GATE=1"
        )
    if gate_fn is None:
        paseo_dir = str(ROOT / "scripts" / "paseo")
        if paseo_dir not in sys.path:
            sys.path.insert(0, paseo_dir)
        import cos_family_gate  # type: ignore[import-not-found]
        checker = cos_family_gate.check_cos_tool
    else:
        checker = gate_fn
    cmd = f"bash scripts/hub/org-python.sh -m tools.routine_registry {action}"
    ok, reason, is_family = checker("Bash", {"command": cmd}, str(ROOT))
    if is_family or not ok:
        raise RoutineRegistryForbidden(reason or "routine_registry write refused during a Family Turn")


def _parse_bool(raw: str) -> bool:
    val = str(raw).strip().lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    raise RoutineRegistryError(f"invalid --enabled value {raw!r} (expected true|false)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="list routines and KPIs merged from seed + overrides")
    p_list.add_argument("--lane", default=None)
    p_list.add_argument("--origin", choices=("all", *VALID_ORIGINS), default="all")
    p_list.add_argument("--seed", type=Path, default=DEFAULT_SEED_PATH)
    p_list.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    p_list.add_argument("--json", action="store_true")

    p_up = sub.add_parser("upsert", help="create or update a routine/KPI (origin=ceo requires CEO /run unlock)")
    p_up.add_argument("--id", required=True)
    p_up.add_argument("--lane", required=True)
    p_up.add_argument("--kind", required=True, choices=VALID_KINDS)
    p_up.add_argument("--origin", choices=VALID_ORIGINS, default="cxo")
    p_up.add_argument("--order-ref", default=None)
    p_up.add_argument("--title", required=True)
    p_up.add_argument("--schedule", default=None)
    p_up.add_argument("--target", default=None)
    p_up.add_argument("--enabled", default="true")
    p_up.add_argument("--approved-card", default=None)
    p_up.add_argument("--seed", type=Path, default=DEFAULT_SEED_PATH)
    p_up.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    p_up.add_argument("--json", action="store_true")

    p_del = sub.add_parser("delete", help="delete a routine/KPI (origin=ceo requires CEO /run unlock)")
    p_del.add_argument("--id", required=True)
    p_del.add_argument("--approved-card", default=None)
    p_del.add_argument("--seed", type=Path, default=DEFAULT_SEED_PATH)
    p_del.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    p_del.add_argument("--json", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "list":
            items = list_entries(lane=args.lane, origin=args.origin, seed_path=args.seed, store_path=args.store)
            if args.json:
                print(json.dumps({"items": items, "count": len(items)}, ensure_ascii=False, indent=2))
            else:
                for it in items:
                    lock_tag = "LOCKED" if it.get("locked") else "open"
                    print(f"{it['id']} [{it['lane']}/{it['kind']}/{it['origin']}/{lock_tag}] {it.get('title', '')}")
            return 0
        if args.command == "upsert":
            _check_not_family_turn("upsert")
            rec = upsert_entry(
                args.id,
                lane=args.lane,
                kind=args.kind,
                origin=args.origin,
                order_ref=args.order_ref,
                title=args.title,
                schedule=args.schedule,
                target=args.target,
                enabled=_parse_bool(args.enabled),
                approved_card=args.approved_card,
                seed_path=args.seed,
                store_path=args.store,
            )
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0
        if args.command == "delete":
            _check_not_family_turn("delete")
            res = delete_entry(
                args.id,
                approved_card=args.approved_card,
                seed_path=args.seed,
                store_path=args.store,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except (RoutineRegistryError, RoutineRegistryForbidden) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
