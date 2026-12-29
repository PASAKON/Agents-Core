#!/usr/bin/env python3
"""CLI for LuNar v2 plug-and-play multi-platform x multi-playbook engine (#141)."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.lunar_v2 import (  # noqa: E402
    CanonicalTurn,
    IntentRouter,
    LunarV2Kernel,
    load_playbooks,
    load_plugs,
    validate_plug_and_playbooks,
)


def _synthetic_private_vars(plug_id: str, line_oa_buffer: str) -> dict[str, str]:
    tag = plug_id.upper().replace("-", "_")[:8]
    return {
        "xm_code": f"SYNTH{tag}",
        "exness_link": "",
        "line_oa_id": line_oa_buffer or "@mooniex",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list-plugs", help="List configured LuNar v2 plugs")
    p_list.add_argument("--json", action="store_true")

    p_val = sub.add_parser("validate", help="Validate all lunar-playbooks and lunar-plugs YAML files")
    p_val.add_argument("--json", action="store_true")

    p_route = sub.add_parser("route", help="Route one message through a plug's IntentRouter")
    p_route.add_argument("--plug", required=True)
    p_route.add_argument("--text", required=True)
    p_route.add_argument("--active-playbook", default=None)
    p_route.add_argument("--json", action="store_true")

    p_sim = sub.add_parser("simulate", help="Simulate one full kernel dry-run turn")
    p_sim.add_argument("--plug", required=True)
    p_sim.add_argument("--text", required=True)
    p_sim.add_argument("--user-handle", default="")
    p_sim.add_argument("--active-playbook", default=None)
    p_sim.add_argument("--reply-token-age-s", type=float, default=None)
    p_sim.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    playbooks = load_playbooks()
    plugs = load_plugs()

    if args.cmd == "list-plugs":
        rows = [
            {
                "plug_id": p.plug_id,
                "channel_slug": p.channel_slug,
                "platform": p.platform,
                "active": p.active,
                "default_playbook": next((r.playbook for r in p.routes if r.default), ""),
                "route_count": len(p.routes),
            }
            for p in plugs.values()
        ]
        if args.json:
            print(json.dumps({"plugs": rows}, ensure_ascii=False))
        else:
            for r in rows:
                state = "active" if r["active"] else "inactive"
                print(f"{r['plug_id']:22s} {r['platform']:18s} {state:8s} default={r['default_playbook']} routes={r['route_count']}")
        return 0

    if args.cmd == "validate":
        errors = validate_plug_and_playbooks(plugs, playbooks)
        payload = {"ok": not errors, "plugs": len(plugs), "playbooks": len(playbooks), "errors": errors}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        elif errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
        else:
            print(f"OK: {len(playbooks)} playbooks, {len(plugs)} plugs valid")
        return 0 if not errors else 1

    if args.cmd == "route":
        if args.plug not in plugs:
            print(json.dumps({"error": "unknown_plug", "plug": args.plug}), file=sys.stderr)
            return 2
        router = IntentRouter(playbooks)
        route_id, playbook_id = router.route(plugs[args.plug], args.text, active_playbook=args.active_playbook)
        payload = {"plug": args.plug, "route_id": route_id, "playbook_id": playbook_id}
        print(json.dumps(payload, ensure_ascii=False) if args.json else f"{args.plug} -> {route_id} -> {playbook_id}")
        return 0

    if args.cmd == "simulate":
        if args.plug not in plugs:
            print(json.dumps({"error": "unknown_plug", "plug": args.plug}), file=sys.stderr)
            return 2
        plug = plugs[args.plug]
        kernel = LunarV2Kernel(plugs, playbooks)
        turn = CanonicalTurn(
            plug_id=plug.plug_id,
            platform=plug.platform,
            thread_id="sim-thread",
            text=args.text,
            user_handle=args.user_handle,
            reply_token="sim-token" if args.reply_token_age_s is not None else None,
            reply_token_age_s=args.reply_token_age_s,
            active_playbook=args.active_playbook,
        )
        outcome = kernel.handle_turn(
            plug.plug_id,
            turn,
            private_vars=_synthetic_private_vars(plug.plug_id, plug.line_oa_buffer),
            use_outbound_facts=False,
        )
        if args.json:
            print(json.dumps(asdict(outcome), ensure_ascii=False))
        else:
            print(f"plug={outcome.plug_id} playbook={outcome.playbook_id} action={outcome.action} transport={outcome.transport} fw_ok={outcome.firewall_ok}")
            for b in outcome.bubbles:
                print(f"  - {b}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
