#!/usr/bin/env python3
"""Who can open a Drive file, inherited sharing included. Reads only; it never changes sharing.

A file takes the sharing of the folder it sits in, so "I created no link" does not prove a file is private.
Run this before a report says "private":

    python3 tools/drive_privacy.py FILE_ID [FILE_ID ...]                 # needs: owner only
    python3 tools/drive_privacy.py --allow named FILE_ID                 # owner and invited people

Exit 0 only when every file was read and passes. A file that cannot be read fails.
Prints ids and audience words, never an e-mail address or a file name.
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

FIELDS = "id,shared,permissions(type,role,view)"
OWNER, NAMED, OPEN, UNKNOWN = "owner_only", "named_people", "open", "unknown"


def audience(meta: Any) -> str:
    """owner_only | named_people | open (a link or a whole domain) | unknown."""
    perms = meta.get("permissions") if isinstance(meta, dict) else None
    if not isinstance(perms, list) or not perms or not all(isinstance(p, dict) for p in perms):
        return UNKNOWN      # Drive leaves the list out when this account may not read it
    # A limited-access folder still lists what its parent shares, as view=metadata: they see its name, not its files.
    opens = [p for p in perms if p.get("view") != "metadata"]
    kinds = {p.get("type") for p in opens}
    if kinds & {"anyone", "domain"}:
        return OPEN
    if not kinds or not kinds <= {"user", "group"}:
        return UNKNOWN
    if len(opens) != len(perms) or any(p.get("role") != "owner" for p in opens):
        return NAMED
    return OWNER if meta.get("shared") is False else UNKNOWN


def check(client: Any, file_id: str) -> dict[str, str]:
    """One file's audience. Any failure to read it is `unknown`, never a pass."""
    try:
        meta = client.s.api(f"{client.s.DRIVE_FILES}/{file_id}", params={"fields": FIELDS})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - every failure must fail closed
        return {"id": file_id, "audience": UNKNOWN, "error": type(exc).__name__}
    if not isinstance(meta, dict) or meta.get("id") != file_id:
        return {"id": file_id, "audience": UNKNOWN, "error": "wrong_answer"}
    return {"id": file_id, "audience": audience(meta)}


def passes(row: dict[str, str], allow: str = "owner") -> bool:
    return row["audience"] in ({OWNER, NAMED} if allow == "named" else {OWNER})


def main(argv: list[str] | None = None, client: Any = None) -> int:
    ap = argparse.ArgumentParser(description="Check who can open Drive files (inherited sharing included)")
    ap.add_argument("file_id", nargs="+")
    ap.add_argument("--allow", choices=("owner", "named"), default="owner")
    args = ap.parse_args(argv)
    if client is None:
        from tools.episode_kit import _load_drive_client
        client = _load_drive_client()
    rows = [check(client, fid) for fid in args.file_id]
    ok = all(passes(row, args.allow) for row in rows)
    print(json.dumps({"private": ok, "allow": args.allow, "files": rows}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
