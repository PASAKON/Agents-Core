#!/usr/bin/env python3
"""Self-serve cross-host image review card pipe (`cto-send-image`, stdlib-only).

Sends 1..6 masked PNG/JPEG/GIF/WebP screenshots or charts to `/run` via `tools/ask_run.py`
with `lossless_image=True` (no `ffmpeg` required). Defaults to `--quiet` so informational
screenshots do not spam wakes unless `--wake` is explicitly passed.

Guards enforced before upload:
  - Refuses symlinks (upfront `islink` + `O_NOFOLLOW` in `ask_run.stage_media`).
  - Refuses paths inside live MT5/EA directories (`mt5-xm-micro`, `Program Files/MetaTrader 5`,
    `mt5-bt`, `ea-live`).
  - Refuses secret-shaped strings (`ask_run.find_secret_shapes`) in title, why, captions, or names.
  - Refuses raw 7..12-digit broker login/account IDs (except `YYYYMMDD` dates `202xxxxx`).
  - Enforces `lib/ceo_text.py` (<= 5 lines of <= 90 chars) and `ask_run.CAPTION_MAX` (60 chars).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.ceo_text import TooLong, check_ceo_text  # noqa: E402
from tools import ask_run  # noqa: E402

MAX_IMAGES = 6
DEFAULT_WHY = "Masked screenshot for CEO review on /run."
SINGLE_IMAGE_OPTIONS = ["รับทราบ", "ขอแก้ไข"]
_FORBIDDEN_PATH_RE = re.compile(
    r"(?:^|/)(?:mt5-xm-micro|mt5-bt|program files(?:\s*\(x86\))?/metatrader 5|[^/]*ea-live[^/]*)(?:/|$)",
    re.IGNORECASE,
)
_DIGIT_RUN_RE = re.compile(r"(?<!\d)(\d{7,12})(?!\d)")
_DATE_YYYYMMDD_RE = re.compile(r"^202\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")


class CardRefused(ValueError):
    """Input violated a send_image_card safety, privacy, or formatting guard."""


def _check_safe_image_path(raw: str) -> str:
    if not raw or not str(raw).strip():
        raise CardRefused("empty_image_path: --image requires a file path")
    for candidate in (raw, os.path.realpath(raw)):
        norm = str(candidate).replace("\\", "/").lower()
        if _FORBIDDEN_PATH_RE.search(norm):
            raise CardRefused(f"forbidden_image_path: {raw} is inside a live MT5/EA directory")
    if os.path.islink(raw):
        raise CardRefused(f"symlink_refused: {raw} is a symlink")
    return raw


def _find_unmasked_account_digits(label: str, text: str) -> str | None:
    for m in _DIGIT_RUN_RE.finditer(str(text or "")):
        token = m.group(1)
        if len(token) == 8 and _DATE_YYYYMMDD_RE.match(token):
            continue
        return f"{label} contains raw 7-12 digit number (mask account/login IDs first)"
    return None


def _validate_inputs(args: argparse.Namespace) -> None:
    images = list(args.image or [])
    if not images or len(images) > MAX_IMAGES:
        raise CardRefused(f"invalid_image_count: provide 1..{MAX_IMAGES} --image paths (got {len(images)})")
    for img in images:
        _check_safe_image_path(img)

    title = str(args.title or "")
    if not title.strip():
        raise CardRefused("title_required: --title is required")
    if "\n" in title or "\r" in title:
        raise CardRefused("invalid_title: --title must be one line")
    if len(title) > 90:
        raise CardRefused(f"invalid_title: --title must be <= 90 chars (got {len(title)})")

    why = str(args.why if args.why is not None else DEFAULT_WHY)
    why_lines = why.splitlines() if why else []
    if len(why_lines) > 3:
        raise CardRefused(f"invalid_why: --why must be 1..3 lines (got {len(why_lines)})")
    for line in why_lines:
        if len(line) > 90:
            raise CardRefused(f"invalid_why: each --why line must be <= 90 chars (got {len(line)})")

    captions = list(args.caption or [])
    if len(captions) > len(images):
        raise CardRefused(f"invalid_caption: {len(captions)} captions for {len(images)} images")
    for i, cap in enumerate(captions):
        if "\n" in cap or "\r" in cap or len(cap) > ask_run.CAPTION_MAX:
            raise CardRefused(f"invalid_caption: caption[{i}] must be 1 line <= {ask_run.CAPTION_MAX} chars")

    try:
        check_ceo_text({"question": title, "why": why})
    except TooLong as exc:
        raise CardRefused(str(exc)) from None

    fields_to_scan: dict[str, str] = {"title": title, "why": why}
    for i, cap in enumerate(captions):
        fields_to_scan[f"caption[{i}]"] = cap
    for i, img in enumerate(images):
        fields_to_scan[f"image[{i}].name"] = os.path.basename(img.replace("\\", "/"))

    secret_hits = ask_run.find_secret_shapes(fields_to_scan)
    if secret_hits:
        raise CardRefused("secret_shaped_value: " + "; ".join(secret_hits))

    for label, text in fields_to_scan.items():
        digit_err = _find_unmasked_account_digits(label, text)
        if digit_err:
            raise CardRefused(f"unmasked_digits: {digit_err}")


def build_question_namespace(args: argparse.Namespace) -> argparse.Namespace:
    images = list(args.image or [])
    single = len(images) == 1
    return argparse.Namespace(
        question=str(args.title).strip(),
        why=str(args.why if args.why is not None else DEFAULT_WHY).strip(),
        option=list(SINGLE_IMAGE_OPTIONS) if single else [],
        recommended=None,
        job=None,
        batch=None,
        media=images,
        caption=list(args.caption or []),
        pick=None if single else "many",
        no_free_text=False,
        expires_h=ask_run.EXPIRES_DEFAULT_H,
        host=args.host,
        session=args.session,
        role=args.role,
        project=args.project,
        lane=args.lane,
        template=None,
        fields=None,
        delivery="wake" if args.wake else "quiet",
        quiet=not bool(args.wake),
        lossless_image=True,
        dry_run=bool(args.dry_run),
        json=bool(args.json),
        # Brief keys expected by prepare_question
        **{k: None for k in ask_run.BRIEF_LIMITS},
    )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python tools/send_image_card.py",
        description="Send 1..6 masked PNG/JPEG/GIF/WebP images to /run (lossless, no ffmpeg required).",
    )
    ap.add_argument("--image", action="append", required=True, metavar="PATH",
                    help=f"masked image file path (repeat 1..{MAX_IMAGES} times)")
    ap.add_argument("--title", required=True, metavar="TEXT",
                    help="1-line card title (<= 90 chars, no raw 7-12 digit account IDs)")
    ap.add_argument("--why", default=None, metavar="TEXT",
                    help="1-3 line review context (<= 90 chars/line)")
    ap.add_argument("--caption", action="append", default=[], metavar="TEXT",
                    help=f"optional per-image caption (<= {ask_run.CAPTION_MAX} chars, 1 line; repeatable)")
    ap.add_argument("--wake", action="store_true",
                    help="wake the requester when CEO answers (default: quiet delivery)")
    ap.add_argument("--host", help="contabo | mac | winbox")
    ap.add_argument("--session", help="requester session <role>-<id>")
    ap.add_argument("--role", help="requester role")
    ap.add_argument("--project", help="project name on sender pill")
    ap.add_argument("--lane", help="C-level lane (cto | cmo | coo | cfo | cgo)")
    ap.add_argument("--dry-run", action="store_true", help="validate and print JSON body; upload nothing")
    ap.add_argument("--json", action="store_true", help="print JSON output")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        _validate_inputs(args)
        ns = build_question_namespace(args)
        payload = ask_run.prepare_question(ns)
        body, resp, lines = ask_run.send_media_question(
            payload,
            list(ns.media),
            dry_run=ns.dry_run,
            lossless_image=True,
        )
    except (CardRefused, ask_run.Refused) as exc:
        print(f"send_image_card: refused: {exc}", file=sys.stderr)
        return 2
    except ask_run.HubError as exc:
        print(f"send_image_card: hub error: {exc}", file=sys.stderr)
        return 3

    for line in lines:
        print(line, file=sys.stderr)

    if resp is None:
        print(json.dumps(body, ensure_ascii=False, indent=2))
        return 0

    qid = str(resp.get("id") or "")
    url = str(resp.get("url") or (f"https://terminal.mooniex.com/run#{qid}" if qid else ""))
    ask_run._auto_bind_agy_session(payload, qid)
    if args.json:
        print(json.dumps({**resp, "id": qid, "url": url, "media_lines": lines}, ensure_ascii=False, indent=2))
    else:
        print(qid)
        print(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
