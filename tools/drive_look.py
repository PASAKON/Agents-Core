#!/usr/bin/env python3
"""Reads the CEO's Drive and changes nothing there: the way a room looks into Drive without a question to him.

    bash scripts/hub/org-python.sh tools/drive_look.py ls <folder id>
    bash scripts/hub/org-python.sh tools/drive_look.py find <part of a name>
    bash scripts/hub/org-python.sh tools/drive_look.py get <file id> <folder in Work/>

`ls` and `find` print id, size, md5, kind and name. `get` checks the md5 against Drive's and never overwrites a file.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "gdrive-bridge"))
from ilag_sync import DRIVE_FILES, access_token, api  # noqa: E402

FIELDS = "id,name,mimeType,size,md5Checksum,modifiedTime"
ID = re.compile(r"[A-Za-z0-9_-]{10,}")


def listing(query: str, most: int = 1000) -> list[dict]:
    out: list[dict] = []
    params = {"q": query, "fields": f"nextPageToken,files({FIELDS})", "orderBy": "folder,name", "pageSize": 200}
    while len(out) < most:
        page = api(DRIVE_FILES, params=params)
        out += page.get("files", [])
        if not page.get("nextPageToken"):
            break
        params["pageToken"] = page["nextPageToken"]
    return out[:most]


def show(rows: list[dict]) -> None:
    for f in rows:
        kind = f["mimeType"].removeprefix("application/vnd.google-apps.")
        print(f"{f['id']}\t{f.get('size', '-')}\t{f.get('md5Checksum', '-')}\t{kind}\t{f['name']}")
    print(f"{len(rows)} items")


def get(file_id: str, folder: Path) -> int:
    meta = api(f"{DRIVE_FILES}/{file_id}", params={"fields": FIELDS})
    if not meta.get("md5Checksum"):
        print(f"{meta.get('name')} has no file content (a folder or a Google document)", file=sys.stderr)
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / (re.sub(r"[/\0]", "_", meta["name"]).lstrip(".") or file_id)
    request = urllib.request.Request(f"{DRIVE_FILES}/{file_id}?alt=media",
                                     headers={"Authorization": "Bearer " + access_token()})
    if dest.exists() or dest.is_symlink():
        print(f"{dest} exists already; nothing was fetched", file=sys.stderr)
        return 3
    try:
        with dest.open("xb") as out, urllib.request.urlopen(request, timeout=900) as got:
            shutil.copyfileobj(got, out)
    except OSError:
        dest.unlink(missing_ok=True)
        raise
    with dest.open("rb") as fh:
        md5 = hashlib.file_digest(fh, "md5").hexdigest()
    if md5 != meta["md5Checksum"]:
        dest.unlink()
        print("the md5 is not the one on Drive; the file was removed again", file=sys.stderr)
        return 4
    print(f"{dest}\t{meta['size']}\t{md5}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="verb", required=True)
    sub.add_parser("ls").add_argument("id")
    sub.add_parser("find").add_argument("name")
    fetch = sub.add_parser("get")
    fetch.add_argument("id")
    fetch.add_argument("folder", type=Path)
    a = ap.parse_args(argv)
    if a.verb != "find" and not ID.fullmatch(a.id):
        ap.error("that is not a Drive id")
    if a.verb == "ls":
        show(listing(f"'{a.id}' in parents and trashed=false"))
    elif a.verb == "find":
        name = a.name.replace("\\", "\\\\").replace("'", "\\'")
        show(listing(f"name contains '{name}' and trashed=false", most=100))
    else:
        return get(a.id, a.folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
