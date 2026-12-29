#!/usr/bin/env python3
"""Universal 9-System Channel Plug-In CLI (#140B).

Usage:
  python3 tools/channel_onboard.py list [--archetype trader_ib|entertainment_ip] [--active-only] [--json]
  python3 tools/channel_onboard.py validate [--json]
  python3 tools/channel_onboard.py systems --channel <slug> [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.channel_registry import (  # noqa: E402
    ARCHETYPES,
    active_channels,
    load_all_channels,
    validate_registry,
)


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_list(args: argparse.Namespace) -> int:
    channels_dir = Path(args.channels_dir) if args.channels_dir else None
    if args.active_only:
        rows = active_channels(archetype=args.archetype, channels_dir=channels_dir)
    else:
        all_ch = load_all_channels(channels_dir)
        want = str(args.archetype or "").strip().lower() or None
        rows = [ch for ch in all_ch.values() if want is None or ch.archetype == want]

    if args.json:
        _print_json({"count": len(rows), "channels": [r.to_dict() for r in rows]})
        return 0
    for ch in rows:
        state = "active" if ch.active else "inactive"
        ids = ",".join(str(i) for i in ch.enabled_system_ids)
        port = str(ch.cdp_port) if ch.cdp_port is not None else "-"
        print(f"{ch.slug}\t{ch.archetype}\t{state}\tport={port}\tsystems=[{ids}]")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    channels_dir = Path(args.channels_dir) if args.channels_dir else None
    repo_root = Path(args.repo_root) if args.repo_root else None
    errors = validate_registry(channels_dir, repo_root=repo_root)
    if args.json:
        _print_json({"ok": not errors, "errors": errors})
    elif errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
    else:
        n_active = len(active_channels(channels_dir=channels_dir))
        print(f"OK: registry valid ({n_active} active channels, 0 collisions, 0 public leaks)")
    return 0 if not errors else 1


def cmd_systems(args: argparse.Namespace) -> int:
    channels_dir = Path(args.channels_dir) if args.channels_dir else None
    all_ch = load_all_channels(channels_dir)
    slug = str(args.channel or "").strip().lower()
    if slug not in all_ch:
        known = ", ".join(sorted(all_ch)) or "(none)"
        print(f"Unknown channel {slug!r}. Known: {known}", file=sys.stderr)
        return 1
    ch = all_ch[slug]
    systems = ch.enabled_systems
    if args.json:
        _print_json(
            {
                "channel": ch.slug,
                "archetype": ch.archetype,
                "active": ch.active,
                "enabled_system_ids": list(ch.enabled_system_ids),
                "systems": systems,
            }
        )
        return 0
    print(f"Channel: {ch.slug} (archetype={ch.archetype}, active={ch.active})")
    for s in systems:
        print(f"  [{s['id']}] {s['key']} — {s['name']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Universal 9-System Channel Plug-In CLI (#140B)")
    p.add_argument("--channels-dir", default="", help="override config/channels directory")
    p.add_argument("--repo-root", default="", help="override repo root for leak scan")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="list registered channels and routed systems")
    p_list.add_argument("--archetype", choices=ARCHETYPES, default=None)
    p_list.add_argument("--active-only", action="store_true")
    p_list.add_argument("--json", action="store_true")

    p_val = sub.add_parser("validate", help="validate manifests, collisions, and public secret leaks")
    p_val.add_argument("--json", action="store_true")

    p_sys = sub.add_parser("systems", help="show canonical systems attached to one channel")
    p_sys.add_argument("--channel", required=True)
    p_sys.add_argument("--json", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "validate":
        return cmd_validate(args)
    if args.cmd == "systems":
        return cmd_systems(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
