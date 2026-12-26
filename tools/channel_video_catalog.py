#!/usr/bin/env python3
"""CLI for MoonieX Multi-Channel Video Catalog (`channel_videos`).

Usage:
  python tools/channel_video_catalog.py list --channel black_liquidity
  python tools/channel_video_catalog.py sync --channel black_liquidity
  python tools/channel_video_catalog.py upsert --channel black_liquidity --video-id <id> --title "..." --broker exness
  python tools/channel_video_catalog.py match --channel black_liquidity --video-id <id>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.channel_video_catalog import (  # noqa: E402
    DEFAULT_SOMPONG_KEYWORDS_MD,
    DEFAULT_VIDEO_CATALOG_DB,
    ChannelVideoCatalogStore,
    match_shared_dm_video,
    sync_channel_videos,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MoonieX Multi-Channel Video Catalog CLI")
    p.add_argument("--db", default=str(DEFAULT_VIDEO_CATALOG_DB), help="Path to channel_videos.sqlite3")
    sub = p.add_subparsers(dest="command", required=True)

    ls = sub.add_parser("list", help="List indexed channel videos")
    ls.add_argument("--channel", default="black_liquidity")
    ls.add_argument("--limit", type=int, default=100)

    sy = sub.add_parser("sync", help="Sync channel videos from TikTok Studio + ledgers + Vision OCR")
    sy.add_argument("--channel", default="black_liquidity")
    sy.add_argument("--cdp-url", default="http://127.0.0.1:9282")
    sy.add_argument(
        "--comment-ledger",
        default=str(ROOT / "state" / "bl-comment-reply" / "ledger.sqlite3"),
    )
    sy.add_argument("--keywords-md", default=str(DEFAULT_SOMPONG_KEYWORDS_MD))
    sy.add_argument("--no-browser", action="store_true", help="Skip live TikTok Studio CDP scrape")
    sy.add_argument("--no-vision", action="store_true", help="Skip Gemini Vision cover OCR")
    sy.add_argument("--max-vision", type=int, default=20)

    up = sub.add_parser("upsert", help="Register or update a single video post-publish")
    up.add_argument("--channel", default="black_liquidity")
    up.add_argument("--video-id", required=True)
    up.add_argument("--author-handle", default="")
    up.add_argument("--title", default="")
    up.add_argument("--cover-text", default="")
    up.add_argument("--broker", default="", choices=["", "exness", "xm", "general"])
    up.add_argument("--script-summary", default="")
    up.add_argument("--cta-intent", default="")
    up.add_argument("--cta-keyword", default="")
    up.add_argument("--posted-at", default="")

    mt = sub.add_parser("match", help="Test 2-tier shared-video DM matcher")
    mt.add_argument("--channel", default="black_liquidity")
    mt.add_argument("--video-id", default="")
    mt.add_argument("--author-handle", default="")
    mt.add_argument("--title", default="")
    mt.add_argument("--cover-image", default="")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = ChannelVideoCatalogStore(Path(args.db))

    if args.command == "list":
        videos = store.list_videos(args.channel, limit=args.limit)
        print(json.dumps({"ok": True, "channel": args.channel, "count": len(videos), "videos": videos}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "sync":
        res = sync_channel_videos(
            store,
            channel_slug=args.channel,
            comment_ledger_path=Path(args.comment_ledger),
            keywords_md_path=Path(args.keywords_md),
            use_studio_browser=not bool(args.no_browser),
            run_vision_ocr=not bool(args.no_vision),
            max_vision_ocr=int(args.max_vision),
            cdp_url=args.cdp_url,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "upsert":
        rec = store.upsert_video(
            {
                "channel_slug": args.channel,
                "video_id": args.video_id,
                "author_handle": args.author_handle,
                "title": args.title,
                "cover_text": args.cover_text,
                "broker": args.broker,
                "script_summary": args.script_summary,
                "cta_intent": args.cta_intent,
                "cta_keyword": args.cta_keyword,
                "posted_at": args.posted_at,
                "source": "cli_post_publish",
            }
        )
        print(json.dumps({"ok": True, "video": rec}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "match":
        m = match_shared_dm_video(
            store,
            channel_slug=args.channel,
            shared_video_id=args.video_id,
            shared_video_author=args.author_handle,
            shared_video_title=args.title,
            cover_image_path=args.cover_image or None,
        )
        print(json.dumps(m.to_dict(), ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
