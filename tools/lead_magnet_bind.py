#!/usr/bin/env python3
"""Self-serve CMO/COS lead-magnet keyword binding pipe (#159 §3.4).

Manages `config/lead-magnets.yaml` deterministically so CMO/COS can bind a
CEO-approved E-Book PDF (`drive_file_id` + `md5` + `Q-` approval card) to a
channel keyword without opening a routine CTO handoff.

Verbs:
    list  [--channel <slug>] [--config <path>] [--json]
    check [--config <path>] [--json]
    bind  --channel <slug> --keyword <kw> --drive-file-id <id> --md5 <32hex>
          --approved-card <Q-id> [--title <t>] [--config <path>] [--json]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "lead-magnets.yaml"

ALLOWED_CHANNELS = ("mypasakon", "black_liquidity", "mooniex")
DRIVE_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
MD5_RE = re.compile(r"^[0-9a-f]{32}$")
APPROVED_CARD_RE = re.compile(r"^Q-\d{8}-\d{4}-[0-9a-f]{4}$")
_DOMAIN_OR_URL_RE = re.compile(
    r"(?i)(?:https?://|www\.|\b[a-z0-9-]+\.(?:com|net|org|io|co|th|me|ly|app|gg|xyz|info|biz|ai|dev|tv)\b|[a-z0-9-]\.[a-z]{2,})"
)
MAX_KEYWORD_LEN = 40
MAX_TITLE_LEN = 120


class BindingError(ValueError):
    """Deterministic validation error for lead-magnet bindings."""


def validate_channel(channel: str) -> str:
    slug = (channel or "").strip().lower()
    if slug not in ALLOWED_CHANNELS:
        raise BindingError(f"invalid channel {channel!r} (expected one of {ALLOWED_CHANNELS})")
    return slug


def validate_keyword(keyword: str) -> str:
    kw = (keyword or "").strip()
    if not kw:
        raise BindingError("keyword must be non-empty")
    if len(kw) > MAX_KEYWORD_LEN:
        raise BindingError(f"keyword too long ({len(kw)} > {MAX_KEYWORD_LEN})")
    if any(ch in kw for ch in ("\r", "\n", "\t", "\0")):
        raise BindingError("keyword must be a single line without control characters")
    if _DOMAIN_OR_URL_RE.search(kw):
        raise BindingError("keyword must not contain a URL or domain")
    return kw


def validate_drive_file_id(drive_file_id: str) -> str:
    fid = (drive_file_id or "").strip()
    if not DRIVE_FILE_ID_RE.fullmatch(fid):
        raise BindingError(f"invalid drive_file_id {drive_file_id!r} (expected ^[A-Za-z0-9_-]{{20,64}}$)")
    return fid


def validate_md5(md5: str) -> str:
    digest = (md5 or "").strip()
    if not MD5_RE.fullmatch(digest):
        raise BindingError(f"invalid md5 {md5!r} (expected 32 lowercase hex chars)")
    return digest


def validate_approved_card(card_id: str) -> str:
    cid = (card_id or "").strip()
    if not APPROVED_CARD_RE.fullmatch(cid):
        raise BindingError(f"invalid approved_card {card_id!r} (expected ^Q-YYYYMMDD-HHMM-xxxx$)")
    return cid


def validate_title(title: str | None) -> str:
    if title is None:
        return ""
    clean = str(title).strip()
    if len(clean) > MAX_TITLE_LEN:
        raise BindingError(f"title too long ({len(clean)} > {MAX_TITLE_LEN})")
    if any(ch in clean for ch in ("\r", "\n", "\0")):
        raise BindingError("title must be single-line")
    if "http://" in clean.lower() or "https://" in clean.lower():
        raise BindingError("title must not contain URLs")
    return clean


def validate_entry(channel: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise BindingError(f"{channel}: binding entry must be a mapping")
    out: dict[str, Any] = {
        "keyword": validate_keyword(str(entry.get("keyword") or "")),
        "drive_file_id": validate_drive_file_id(str(entry.get("drive_file_id") or "")),
        "md5": validate_md5(str(entry.get("md5") or "")),
        "title": validate_title(entry.get("title")),
        "approved_card": validate_approved_card(str(entry.get("approved_card") or "")),
    }
    if entry.get("bound_at"):
        out["bound_at"] = str(entry["bound_at"]).strip()
    return out


def load_config(path: Path = DEFAULT_CONFIG) -> dict[str, list[dict[str, Any]]]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("channels"), dict):
        raise BindingError(f"{path}: top-level 'channels' mapping required")
    channels: dict[str, list[dict[str, Any]]] = {slug: [] for slug in ALLOWED_CHANNELS}
    for slug_raw, rows in raw["channels"].items():
        slug = validate_channel(str(slug_raw))
        if rows is None:
            continue
        if not isinstance(rows, list):
            raise BindingError(f"{path}: channels.{slug} must be a list")
        seen_kw: set[str] = set()
        for row in rows:
            clean = validate_entry(slug, row)
            kw_key = clean["keyword"].casefold()
            if kw_key in seen_kw:
                raise BindingError(f"{path}: duplicate keyword {clean['keyword']!r} in channel {slug}")
            seen_kw.add(kw_key)
            channels[slug].append(clean)
    return channels


def save_config(path: Path, channels: Mapping[str, list[dict[str, Any]]]) -> None:
    payload = {
        "channels": {slug: list(channels.get(slug) or ()) for slug in ALLOWED_CHANNELS}
    }
    header = (
        "# Self-serve lead-magnet keyword binding registry (#159 §3.4).\n"
        "# Public repo: zero URLs, emails, IPs, or customer data.\n"
    )
    body = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(header + body, encoding="utf-8")
    os.replace(tmp, path)


def drive_pdf_url(entry: Mapping[str, Any]) -> str:
    """Build the shareable Google Drive view URL from a validated `drive_file_id`."""
    return f"https://drive.google.com/file/d/{entry['drive_file_id']}/view"


def resolve_binding(
    channel: str,
    keyword: str,
    *,
    lead_magnets_path: Path = DEFAULT_CONFIG,
    clip_keywords_path: Path | None = None,
) -> dict[str, Any] | None:
    """Resolve a lead-magnet binding from `lead-magnets.yaml` (or a CMO-confirmed clip keyword alias).

    Fail-safe: returns `None` on missing/bad YAML or unconfirmed clip keyword.
    """
    try:
        slug = validate_channel(channel)
        channels = load_config(lead_magnets_path)
    except Exception:  # noqa: BLE001 -- bad/missing YAML falls back cleanly
        return None
    kw_norm = (keyword or "").strip().casefold()
    if not kw_norm:
        return None
    for entry in channels.get(slug) or ():
        if str(entry.get("keyword") or "").strip().casefold() == kw_norm:
            return dict(entry)
    try:
        from lib import clip_keywords

        hit = clip_keywords.match_unique_clip_keyword(
            keyword,
            channel=slug,
            config_path=clip_keywords_path,
            whole_only=True,
        )
    except Exception:  # noqa: BLE001
        return None
    if hit and clip_keywords.is_confirmed_ebook_entry(hit):
        target_kw = str(hit.get("lead_magnet_keyword") or "").strip().casefold()
        for entry in channels.get(slug) or ():
            if target_kw and str(entry.get("keyword") or "").strip().casefold() == target_kw:
                return dict(entry)
    return None


def bind_keyword(
    *,
    config_path: Path = DEFAULT_CONFIG,
    channel: str,
    keyword: str,
    drive_file_id: str,
    md5: str,
    approved_card: str,
    title: str = "",
) -> dict[str, Any]:
    slug = validate_channel(channel)
    entry = validate_entry(
        slug,
        {
            "keyword": keyword,
            "drive_file_id": drive_file_id,
            "md5": md5,
            "approved_card": approved_card,
            "title": title,
            "bound_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        },
    )
    channels = load_config(config_path) if config_path.is_file() else {s: [] for s in ALLOWED_CHANNELS}
    existing = channels[slug]
    kw_key = entry["keyword"].casefold()
    action = "created"
    for idx, cur in enumerate(existing):
        if cur["keyword"].casefold() == kw_key:
            existing[idx] = entry
            action = "updated"
            break
    else:
        existing.append(entry)
    save_config(config_path, channels)
    return {"status": "ok", "action": action, "channel": slug, "binding": entry}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="verb", required=True)

    p_list = sub.add_parser("list", help="list lead-magnet keyword bindings")
    p_list.add_argument("--channel", choices=ALLOWED_CHANNELS, default=None)
    p_list.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p_list.add_argument("--json", action="store_true")

    p_check = sub.add_parser("check", help="validate all lead-magnet bindings in YAML")
    p_check.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p_check.add_argument("--json", action="store_true")

    p_bind = sub.add_parser("bind", help="bind a CEO-approved Drive PDF to a channel keyword")
    p_bind.add_argument("--channel", required=True)
    p_bind.add_argument("--keyword", required=True)
    p_bind.add_argument("--drive-file-id", required=True)
    p_bind.add_argument("--md5", required=True)
    p_bind.add_argument("--approved-card", required=True)
    p_bind.add_argument("--title", default="")
    p_bind.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p_bind.add_argument("--json", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.verb == "list":
            channels = load_config(args.config)
            out: Any = {args.channel: channels[args.channel]} if args.channel else channels
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        if args.verb == "check":
            channels = load_config(args.config)
            total = sum(len(v) for v in channels.values())
            print(json.dumps({"status": "ok", "total": total, "counts": {k: len(v) for k, v in channels.items()}}, ensure_ascii=False, indent=2))
            return 0
        if args.verb == "bind":
            res = bind_keyword(
                config_path=args.config,
                channel=args.channel,
                keyword=args.keyword,
                drive_file_id=args.drive_file_id,
                md5=args.md5,
                approved_card=args.approved_card,
                title=args.title,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except BindingError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except OSError as exc:
        print(json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
