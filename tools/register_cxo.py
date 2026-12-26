"""Register a CXO session in c_level_sessions on spawn.

Called by scripts/cxo-claude.sh after tab is up:
  python3 -m tools.register_cxo --role <role> --session <sid> [--host <key>]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib.db import register_cxo_session  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--role", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--host", default=None,
                   help="config/hosts.yaml key (mac/winbox/contabo) this "
                        "session was spawned on")
    p.add_argument("--keep-spawned", action="store_true",
                   help="leave spawned_at of an existing row alone (Paseo)")
    args = p.parse_args()
    register_cxo_session(args.role, args.session, host=args.host,
                         keep_spawned=args.keep_spawned)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
