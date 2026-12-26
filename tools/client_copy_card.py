#!/usr/bin/env python3
"""CMO pipe: raise a quiet /run `client_copy` card for 1 completed client episode.

CEO rulings (O-20261226-1936-a1a1 / Q-20261226-1225-c8c1):
  - Strict 1 EP = 1 card (`multi_ep_not_allowed`).
  - Pure copy payload only: zero conversational greeting/filler phrases
    (`conversational_filler_in_copy_text`). The CEO writes his own greeting.
  - Always sends with `--template client_copy --quiet`.

Usage:
    python3 tools/client_copy_card.py \
        --client-name "XM" \
        --episode "EP.01" \
        --title "Intro to Rebates" \
        --video-drive-url "https://drive.google.com/..." \
        --cover-drive-url "https://drive.google.com/..." \
        [--cover /path/to/cover.jpg] \
        [--copy-text "..."] \
        [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import ask_run  # noqa: E402


def build_pure_copy_text(episode: str, title: str, video_drive_url: str, cover_drive_url: str) -> str:
    """Format pure client copy payload (EP/Title + Video Drive link + Cover Drive link)."""
    ep = episode.strip()
    ti = title.strip()
    header = f"{ep} - {ti}" if ep and ti else (ep or ti)
    return "\n".join([
        header,
        f"Video: {video_drive_url.strip()}",
        f"Cover: {cover_drive_url.strip()}",
    ])


def build_ask_argv(args: argparse.Namespace) -> list[str]:
    client_name = args.client_name.strip()
    episode = args.episode.strip()
    title = args.title.strip()
    video_url = args.video_drive_url.strip()
    cover_url = args.cover_drive_url.strip()
    copy_text = (
        args.copy_text.strip()
        if args.copy_text is not None and args.copy_text.strip()
        else build_pure_copy_text(episode, title, video_url, cover_url)
    )

    fields: dict[str, str] = {
        "title": title,
        "client_name": client_name,
        "episode": episode,
        "video_drive_url": video_url,
        "cover_drive_url": cover_url,
        "copy_text": copy_text,
    }
    if args.media_url:
        fields["media_url"] = args.media_url.strip()

    # Reuse ask_run's single source of truth for template + Code Gates 1 & 2
    ask_run.validate_card_template("client_copy", fields)

    question = f"ส่งงานลูกค้า {client_name} - {episode}"[:88]
    why = f"{title[:85]}"
    argv = [
        "ask",
        "--template", "client_copy",
        "--fields", json.dumps(fields, ensure_ascii=False),
        "--quiet",
        "--question", question,
        "--why", why,
        "--what", f"ส่งงาน {client_name} {episode}"[:40],
        "--does", "ตรวจลิงก์ Drive และกดคัดลอกข้อมูลส่งลูกค้า"[:70],
        "--impact", "ยืนยันส่งแล้วปิดการ์ดแบบเงียบ ไม่ปลุก CMO"[:70],
        "--lane", args.lane,
        "--expires-h", str(args.expires_h),
    ]
    if args.cover:
        argv.extend(["--media", args.cover])
    else:
        argv.extend(["--option", "ยืนยันส่งแล้ว", "--option", "ยังไม่ส่งตอนนี้", "--recommended", "1"])
    if args.session:
        argv.extend(["--session", args.session])
    if args.role:
        argv.extend(["--role", args.role])
    if args.project:
        argv.extend(["--project", args.project])
    if args.host:
        argv.extend(["--host", args.host])
    if args.dry_run:
        argv.append("--dry-run")
    if args.json:
        argv.append("--json")
    return argv


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="tools/client_copy_card.py",
        description="Raise a quiet /run client_copy card (strict 1 EP = 1 card, zero greeting filler).",
    )
    ap.add_argument("--client-name", required=True, help="Client or broker name")
    ap.add_argument("--episode", required=True, help="Single episode code, e.g. EP.01")
    ap.add_argument("--title", required=True, help="Episode title")
    ap.add_argument("--video-drive-url", required=True, help="https:// Google Drive URL for the video")
    ap.add_argument("--cover-drive-url", required=True, help="https:// Google Drive URL for the cover")
    ap.add_argument("--copy-text", default=None, help="Optional custom pure payload (auto-formatted if omitted)")
    ap.add_argument("--cover", default=None, help="Optional local cover image path attached via --media")
    ap.add_argument("--media-url", default=None, help="Optional fallback cover preview URL")
    ap.add_argument("--session", default=None, help="Requester mailbox name <role>-<id>")
    ap.add_argument("--role", default=None, help="Requester role")
    ap.add_argument("--project", default=None, help="Project label on sender pill")
    ap.add_argument("--lane", default="cmo", help="Lane on sender pill (default: cmo)")
    ap.add_argument("--host", default=None, help="Host id (contabo | mac | winbox)")
    ap.add_argument("--expires-h", type=float, default=168.0, help="Expiry in hours (default: 168)")
    ap.add_argument("--dry-run", action="store_true", help="Print JSON payload without sending")
    ap.add_argument("--json", action="store_true", help="Print JSON response from hub")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        ask_argv = build_ask_argv(args)
    except ask_run.Refused as exc:
        print(f"client_copy_card: refused: {exc}", file=sys.stderr)
        return ask_run.EXIT_REFUSED
    return ask_run.main(ask_argv)


if __name__ == "__main__":
    sys.exit(main())
