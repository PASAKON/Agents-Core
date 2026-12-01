#!/usr/bin/env python3
"""Wake the CMO for each `#content` message the CEO posted (CEO ruling 2, 1 Dec 2026).

The SomPong inbox saves `#content <text>` (+0-2 images) to
`/var/lib/sompong-inbox/content-intake/<ts>-<event_id>/` and drops a marker in `.queue/`.
`content-intake-wake.path` starts this tool when a marker appears: one `order` letter to the
CMO per folder (text, image names, the path), then the marker is removed. A failed letter
keeps its marker for the next run. Prints folder names only.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUEUE_ROOT = Path("/var/lib/sompong-inbox/content-intake")
MAX_TEXT = 1500


def letter_for(folder: Path) -> tuple[str, str]:
    text = (folder / "text.md").read_text(encoding="utf-8").strip() if (folder / "text.md").exists() else ""
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    images = meta.get("images") or []
    errors = meta.get("errors") or []
    first = " ".join(text.split())[:60]
    lines = [
        "CEO sent #content on Telegram (CEO ruling 2, 1 Dec 2026: it comes to you, not SomPong).",
        f"Folder: {folder}",
        f"Images: {', '.join(images) if images else 'none'}" + (f" (failed: {len(errors)})" if errors else ""),
        "Text:",
        text[:MAX_TEXT] + (" …(cut, full text in text.md)" if len(text) > MAX_TEXT else ""),
    ]
    return f"#content: {first}" if first else "#content (images only)", "\n".join(lines)


def send(subject: str, body: str) -> bool:
    out = subprocess.run(
        ["bash", str(ROOT / "scripts/hub/org-python.sh"), "tools/send_to_cxo.py", "--from", "cto",
         "--kind", "order", "--subject", subject, "cmo", body],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    return out.returncode == 0


def run(root: Path = QUEUE_ROOT, sender=send, dry: bool = False) -> int:
    queue = root / ".queue"
    if not queue.is_dir():
        return 0
    rc = 0
    for marker in sorted(queue.glob("*.json")):
        try:
            folder = Path(json.loads(marker.read_text(encoding="utf-8"))["folder"])
        except (OSError, ValueError, KeyError):
            print(f"bad marker {marker.name}")
            rc = 1
            continue
        if folder.parent.resolve() != root.resolve() or not folder.is_dir():
            print(f"marker {marker.name} points outside the intake folder; skipped")
            rc = 1
            continue
        subject, body = letter_for(folder)
        if dry:
            print(f"DRY {folder.name}: {subject}")
            continue
        if sender(subject, body):
            marker.unlink()
            print(f"cmo woken for {folder.name}")
        else:
            print(f"letter failed for {folder.name}; marker kept")
            rc = 1
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=QUEUE_ROOT)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    return run(args.root, dry=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
