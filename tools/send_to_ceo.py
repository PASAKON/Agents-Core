"""Submit a LINE message to the fixed CEO recipient through MoonieX's Winbox sender."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.care.browser_sender import ATTACHMENT_TYPES
from lib.config import self_host
from tools.care_outbox import AppendLineItem, DEFAULT_COO_BOX, DEFAULT_DB_PATH, ceo_caller, cmd_send_to_ceo

CONTABO_RECEIVER = (
    "/opt/MoonieXHQ/Agents/Core/.venv/bin/python "
    "/opt/MoonieXHQ/Agents/Core/tools/send_to_ceo.py --receive"
)
REQUEST_ID = re.compile(r"[A-Za-z0-9_.:-]{1,120}")


def pack_items(items: list[tuple[str, str]]) -> list[dict]:
    packed = []
    for kind, value in items:
        if kind == "text":
            packed.append({"kind": kind, "text": value.strip()})
        else:
            path = Path(value)
            packed.append({"kind": kind, "name": path.name,
                           "data": base64.b64encode(path.read_bytes()).decode("ascii")})
    return packed


def store_attachment(spool: Path, item: dict) -> Path:
    name = item.get("name")
    if (not isinstance(name, str) or name in ("", ".", "..")
            or any(c in name for c in ("/", "\\", "\x00", "\n", "\r"))):
        raise ValueError("invalid attachment filename")
    data = base64.b64decode(item["data"], validate=True)
    if not data:
        raise ValueError("empty LINE attachment")
    digest = hashlib.sha256(data).hexdigest()
    folder = spool / digest
    for directory in (spool, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        meta = directory.lstat()
        if (directory.is_symlink() or not directory.is_dir()
                or meta.st_uid != os.geteuid() or meta.st_mode & 0o077):
            raise PermissionError("LINE attachment spool is not private")
    destination = folder / name
    if not destination.exists():
        with NamedTemporaryFile(dir=folder) as temporary:
            temporary.write(data)
            temporary.flush()
            try:
                os.link(temporary.name, destination)
            except FileExistsError:
                pass
    if destination.is_symlink() or destination.read_bytes() != data:
        raise ValueError("LINE attachment spool differs from the submitted bytes")
    return destination


def receive(request: dict, *, db_path: Path = DEFAULT_DB_PATH) -> int:
    if not isinstance(request, dict):
        raise ValueError("invalid LINE request")
    # Only the existing trusted Contabo shell executes --receive. Caller labels are audit
    # metadata, not authentication and never decide the destination or grant access.
    caller = request.get("caller")
    request_id = request.get("request_id")
    packed = request.get("items")
    mode = request.get("mode")
    if not isinstance(caller, str) or not caller or len(caller) > 160 or not caller.isprintable():
        raise ValueError("missing launcher identity")
    if (not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id)
            or not isinstance(packed, list) or not 1 <= len(packed) <= 6
            or mode not in ("dry-run", "live", "queue")):
        raise ValueError("invalid LINE request")
    items = []
    for item in packed:
        if not isinstance(item, dict):
            raise ValueError("invalid LINE item")
        kind = item.get("kind")
        if kind == "text" and isinstance(item.get("text"), str) and item["text"].strip():
            items.append((kind, item["text"]))
        elif kind in ATTACHMENT_TYPES:
            if mode == "dry-run":
                value = item.get("name")
                if not isinstance(value, str) or not value:
                    raise ValueError("missing LINE attachment filename")
            else:
                db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                value = str(store_attachment(db_path.parent / "line-spool", item))
            items.append((kind, value))
        else:
            raise ValueError("invalid LINE item")
    if mode == "dry-run":
        print(json.dumps({"mode": "dry-run", "caller": caller, "destination": "ceo:mooniex",
                          "items": [kind for kind, _ in items], "transport": "winbox_oa_browser"}))
        return 0
    return cmd_send_to_ceo(argparse.Namespace(
        db=db_path, items=items, request_id=request_id, live=mode == "live",
        transport_caller=caller, coo_box=DEFAULT_COO_BOX,
    ))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--receive", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--request-id")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    for kind in ("text", *sorted(ATTACHMENT_TYPES)):
        parser.add_argument(f"--{kind}", dest="items", action=AppendLineItem)
    args = parser.parse_args(argv)
    try:
        if args.receive:
            if self_host() != "contabo":
                raise PermissionError("the LINE receiver runs on Contabo")
            request = json.load(sys.stdin)
            return receive(request)
        if not args.request_id or not args.items:
            parser.error("--request-id and at least one item are required")
        request = {"caller": ceo_caller(), "request_id": args.request_id, "items": pack_items(args.items),
                   "mode": "live" if args.live else "dry-run" if args.dry_run else "queue"}
        if self_host() == "contabo":
            return receive(request)
        result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                                 "mooniex-vps", CONTABO_RECEIVER],
                                input=json.dumps(request), text=True, check=False)
        return result.returncode
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
