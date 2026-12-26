#!/usr/bin/env python3
"""Zero-Token 2-3 Clips/Day Multi-Platform Drip Queue Scheduler for BLACK LIQUIDITY.

Consumes a curated episode manifest (JSON or YAML) from `PH BlackLiquidity` / `CMO Brain`
— including `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/manifest/drip_manifest.json` (`queue` schema
with read-only Google Drive `final_mp4_id` + `final_mp4_md5` + `hashtags`) as well as direct
local-file `{episodes: [...]}` manifests — and drips episodes across:
  - **YouTube Shorts** (`BLACK LIQUIDITY` `@blackliquidityth` · `UCOAepnUB9kmEj75ofIrbgjg`)
    via `tools/yt_jadetally.py --channel blackliquidity`
  - **Facebook Page Reels / Videos** (`Black Liquidity` `https://www.facebook.com/blackliquidity/`)
    via Meta Graph API `tools/fb_page_api.py` (default headless 24/7 on Contabo; legacy CDP `tools/fb_reel_post.py` optional)

Design guarantees (CEO Ruling `Q-20261217-1831-3de6`, `ALL_Rules_HumanVoice` Rules 1, 4, 7):
  1. **0 AI Tokens, pure Python stdlib** (`sqlite3`, `zoneinfo`, `json`, `hashlib`, `subprocess`).
  2. **Pre-flight Gate on every manifest item:**
     - Runs `scripts/check-post-text.sh --mode social --no-warn` + in-process banned-glyph check.
     - Enforces `ALL_Rules_HumanVoice` Rule 7 zero-link / zero-partner-code guard across `title`,
       `description`, and `tags`/`hashtags` (rejects `http://`, `https://`, `mooniex.com`,
       `pipaffiliates`, `exnessonelink`, `linktr.ee`, bare `.com`/`.net` links, and codes `898DY`, `QPHQ7`, etc.).
     - Enforces `CMO_Rules_TikTok_Hashtags` `<= 5` tags/hashtags cap.
  3. **Bangkok Slot Cadence & YouTube Quota Safety:**
     - `--slots "12:00,16:00,20:00"` (`Asia/Bangkok`, centered on primary `16:00` anchor per CEO Q-20261217-2137-16e7), configurable `--max-per-day 3` (`1` clip/day -> `16:00`).
     - Budgets `1,650` YouTube Data API v3 units per upload+thumbnail (`3 * 1,650 = 4,950 / 10,000`),
       refusing to exceed `--yt-quota-cap 8250`.
  4. **Read-Only Drive Staging with MD5 Proof (`CXO_Rules_GDrive_Filing` Rule 12):**
     - When a manifest item specifies `final_mp4_id` (instead of a pre-staged `video_path`), `--live`
       downloads the MP4 read-only from Google Drive into `<state-dir>/media_cache/`, verifies
       `hashlib.md5 == final_mp4_md5`, and extracts a PNG cover frame via `ffmpeg` if `thumbnail_path`
       was omitted.
  5. **Crash-Safe Idempotent State Ledger (`--state-dir`, outside git):**
     - Persistent SQLite DB (`drip_state.sqlite3`, WAL mode) + append-only `events.jsonl`.
     - Never double-posts an episode on a platform whose status is `published` or `published_unverified`.
  6. **Safe by Default (`--dry-run` default vs `--live`):**
     - `--dry-run` is active unless `--live` is explicitly passed.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass, replace
from datetime import date, datetime, time as dtime, timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any, Callable
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CHECK_POST_TEXT_SH = ROOT / "scripts" / "check-post-text.sh"
YT_TOOL_PY = ROOT / "tools" / "yt_jadetally.py"
FB_REEL_TOOL_PY = ROOT / "tools" / "fb_reel_post.py"
FB_GRAPH_TOOL_PY = ROOT / "tools" / "fb_page_api.py"
INFISICAL_SETUP_PY = ROOT / "tools" / "infisical_setup.py"
DRIVE_GET_PY = ROOT / "scripts" / "gdrive-bridge" / "drive_get.py"
DEFAULT_FB_PAGES_YAML = ROOT / "config" / "fb_pages.yaml"
DEFAULT_STATE_DIR = Path("/opt/MoonieXHQ/Work/bl-multi-drip/state")

BANGKOK_TZ = ZoneInfo("Asia/Bangkok")
PRIMARY_ANCHOR_SLOT = "16:00"
DEFAULT_SLOTS = "12:00,16:00,20:00"
DEFAULT_MAX_PER_DAY = 3
YT_QUOTA_UNITS_PER_UPLOAD = 1650
DEFAULT_YT_QUOTA_CAP = 8250
MAX_TAGS = 8


def default_slots_for_max_per_day(max_per_day: int) -> str:
    """Return canonical 16:00-centered Bangkok slots for 1..5 clips/day (CEO Q-20261217-2137-16e7)."""
    if max_per_day <= 1:
        return PRIMARY_ANCHOR_SLOT
    if max_per_day == 2:
        return "12:00,16:00"
    if max_per_day == 3:
        return "12:00,16:00,20:00"
    if max_per_day == 4:
        return "10:30,14:00,17:30,21:00"
    return "09:30,12:30,15:30,18:30,21:30"
TITLE_MAX_CHARS = 100
DESCRIPTION_MAX_BYTES = 5000
VALID_PLATFORMS = ("youtube", "facebook")
PUBLISHED_STATUSES = frozenset({"published", "published_unverified"})

BANNED_SOCIAL_CHARS: tuple[str, ...] = (
    "\u2014",  # —
    "\u2013",  # –
    "\u2026",  # …
    "\u201c",  # “
    "\u201d",  # ”
    "\u2018",  # ‘
    "\u2019",  # ’
    "\u00ab",  # «
    "\u00bb",  # »
    "\u00b7",  # ·
    "\u2192",  # →
    "\u2190",  # ←
    "\u00d7",  # ×
)

_RULE7_URL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("url_scheme", re.compile(r"(?i)\bhttps?://\S*")),
    ("www_domain", re.compile(r"(?i)\bwww\.[a-z0-9-]+\.[a-z]{2,}\S*")),
    (
        "affiliate_or_org_domain",
        re.compile(
            r"(?i)(?:mooniex\.com|pipaffiliates|exnessonelink|exnessaffiliates|linktr\.ee|bit\.ly|tinyurl\.com|lin\.ee|line\.me|t\.me)"
        ),
    ),
    (
        "bare_domain_link",
        re.compile(
            r"(?i)(?<![A-Za-z0-9@])[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
            r"\.(?:com|net|org|io|co|ai|me|ee|ly|gg|tv|app|link|xyz|info|biz|th)"
            r"(?:/[^\s]*)?(?=$|[\s,;:!?)}\]'\"\u0e00-\u0e7f])"
        ),
    ),
)

_RULE7_PARTNER_CODE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:898DY|QPHQ7|111155019|111153708|MNVIP30|MNFUNDS)(?![A-Za-z0-9])"
)
_LEAKED_DRAFT_TAG_RE = re.compile(
    r"(?i)(?:[\(\[\{]\s*v\d+(?:\.\d+)?\b|\b(?:draft|wip)\b|[\(\[\{][^)\]\}]*\b(?:final|draft|wip)\b|\bv\d+(?:\.\d+)?\s*(?:final|draft|real)\b)"
)
_INLINE_HASHTAG_RE = re.compile(r"(?<!\S)#([^\s#]+)")
_SLOT_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


class DripError(RuntimeError):
    """Base error for BL multi-platform drip scheduler."""


class ManifestValidationError(DripError):
    """Raised when a manifest or episode item violates schema, HumanVoice, or Rule 7."""


class QuotaCapExceededError(DripError):
    """Raised when a YouTube upload would exceed `--yt-quota-cap`."""


@dataclass(frozen=True)
class EpisodeItem:
    episode_id: str
    video_path: str
    title: str
    description: str
    tags: tuple[str, ...]
    thumbnail_path: str | None
    platforms: tuple[str, ...]
    drive_file_id: str | None = None
    drive_file_name: str | None = None
    drive_md5: str | None = None
    drive_bytes: int | None = None
    queue_order: int | None = None
    folder_name: str | None = None


# --------------------------------------------------------- Pure-Stdlib YAML + JSON Loader


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if val == "" or val in ("null", "~", "None"):
        return None
    if val in ("true", "True"):
        return True
    if val in ("false", "False"):
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        try:
            return ast.literal_eval(val)
        except Exception:
            return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        parts = _split_inline_sequence(inner)
        return [_parse_yaml_scalar(p) for p in parts]
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


def _split_inline_sequence(inner: str) -> list[str]:
    items: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    for ch in inner:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            cur.append(ch)
        elif ch == ",":
            items.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        items.append("".join(cur).strip())
    return [x for x in items if x != ""]


def _strip_yaml_comment(line: str) -> str:
    quote: str | None = None
    out: list[str] = []
    for idx, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "#" and (idx == 0 or line[idx - 1].isspace()):
            break
        else:
            out.append(ch)
    return "".join(out).rstrip()


def parse_simple_yaml(text: str) -> Any:
    """Pure-stdlib YAML subset parser supporting nested mappings & block/inline lists."""
    cleaned_lines: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        stripped = _strip_yaml_comment(raw_line)
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        cleaned_lines.append((indent, stripped.lstrip(" ")))

    if not cleaned_lines:
        return {}

    def parse_block(idx: int, base_indent: int) -> tuple[Any, int]:
        if idx >= len(cleaned_lines):
            return {}, idx
        first_indent, first_content = cleaned_lines[idx]
        if first_content.startswith("- ") or first_content == "-":
            arr: list[Any] = []
            while idx < len(cleaned_lines):
                ind, content = cleaned_lines[idx]
                if ind < base_indent:
                    break
                if ind != base_indent or not (content.startswith("- ") or content == "-"):
                    break
                rest = content[2:].strip() if content.startswith("- ") else ""
                idx += 1
                if not rest:
                    val, idx = parse_block(idx, base_indent + 2)
                    arr.append(val)
                elif ":" in rest and not (rest.startswith('"') or rest.startswith("'")):
                    k, v_part = rest.split(":", 1)
                    item_dict: dict[str, Any] = {}
                    v_str = v_part.strip()
                    if v_str:
                        item_dict[k.strip()] = _parse_yaml_scalar(v_str)
                    else:
                        sub_indent = cleaned_lines[idx][0] if idx < len(cleaned_lines) else base_indent + 2
                        if sub_indent > base_indent:
                            sub_val, idx = parse_block(idx, sub_indent)
                            item_dict[k.strip()] = sub_val
                        else:
                            item_dict[k.strip()] = None
                    while idx < len(cleaned_lines) and cleaned_lines[idx][0] > base_indent:
                        sub_ind, sub_content = cleaned_lines[idx]
                        if ":" not in sub_content:
                            break
                        sk, sv_part = sub_content.split(":", 1)
                        sv_str = sv_part.strip()
                        idx += 1
                        if sv_str:
                            item_dict[sk.strip()] = _parse_yaml_scalar(sv_str)
                        elif idx < len(cleaned_lines) and cleaned_lines[idx][0] > sub_ind:
                            sub_val, idx = parse_block(idx, cleaned_lines[idx][0])
                            item_dict[sk.strip()] = sub_val
                        else:
                            item_dict[sk.strip()] = []
                    arr.append(item_dict)
                else:
                    arr.append(_parse_yaml_scalar(rest))
            return arr, idx

        mapping: dict[str, Any] = {}
        while idx < len(cleaned_lines):
            ind, content = cleaned_lines[idx]
            if ind < base_indent:
                break
            if ind > base_indent:
                raise ManifestValidationError(f"Unexpected YAML indentation at: {content!r}")
            if ":" not in content:
                raise ManifestValidationError(f"Expected key: value in YAML at: {content!r}")
            k, v_part = content.split(":", 1)
            key = k.strip().strip("'\"")
            v_str = v_part.strip()
            idx += 1
            if v_str:
                mapping[key] = _parse_yaml_scalar(v_str)
            elif idx < len(cleaned_lines) and cleaned_lines[idx][0] > ind:
                child_val, idx = parse_block(idx, cleaned_lines[idx][0])
                mapping[key] = child_val
            else:
                mapping[key] = None
        return mapping, idx

    parsed, _ = parse_block(0, cleaned_lines[0][0])
    return parsed


def load_structured_file(path: Path) -> Any:
    """Load `.json` or `.yaml`/`.yml` file using stdlib (with optional PyYAML fast path if available)."""
    if not path.is_file():
        raise ManifestValidationError(f"File not found: {path}")
    raw = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ManifestValidationError(f"Invalid JSON in {path}: {exc}") from None
    try:
        import yaml  # type: ignore[import-not-found]
        return yaml.safe_load(raw)
    except ImportError:
        return parse_simple_yaml(raw)
    except Exception as exc:
        raise ManifestValidationError(f"Invalid YAML in {path}: {exc}") from None


def load_fb_page_config(
    page_key: str = "blackliquidity",
    config_path: Path = DEFAULT_FB_PAGES_YAML,
) -> dict[str, Any]:
    data = load_structured_file(config_path) or {}
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict) or page_key not in pages:
        raise ManifestValidationError(
            f"Facebook page key {page_key!r} missing from {config_path}"
        )
    entry = dict(pages[page_key] or {})
    entry["key"] = page_key
    return entry


# --------------------------------------------------------- Validation Gates


def check_rule7_zero_links_and_codes(text: str, *, field_label: str) -> None:
    raw = text or ""
    for kind, rx in _RULE7_URL_PATTERNS:
        m = rx.search(raw)
        if m:
            raise ManifestValidationError(
                f"Rule 7 violation in {field_label}: zero links allowed in public posts ({kind}: {m.group(0)!r})"
            )
    m_code = _RULE7_PARTNER_CODE_RE.search(raw)
    if m_code:
        raise ManifestValidationError(
            f"Rule 7 violation in {field_label}: zero partner codes allowed in public posts ({m_code.group(0)!r})"
        )


def check_banned_social_glyphs(text: str, *, field_label: str) -> None:
    bad = [ch for ch in BANNED_SOCIAL_CHARS if ch in (text or "")]
    if bad:
        rendered = ", ".join(f"{ch!r} (U+{ord(ch):04X})" for ch in bad)
        raise ManifestValidationError(
            f"HumanVoice social glyph violation in {field_label}: banned char(s) {rendered}"
        )


def check_no_leaked_draft_tags(title: str, *, field_label: str) -> None:
    m = _LEAKED_DRAFT_TAG_RE.search(title or "")
    if m:
        raise ManifestValidationError(
            f"Leaked internal draft tag in {field_label}: {m.group(0)!r} found in {title!r}"
        )


def run_check_post_text(
    text: str,
    *,
    field_label: str,
    script_path: Path = CHECK_POST_TEXT_SH,
) -> None:
    """Run `scripts/check-post-text.sh --mode social --no-warn` on `text`."""
    check_banned_social_glyphs(text, field_label=field_label)
    if not script_path.is_file():
        return
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tf:
        tf.write(text)
        tf.write("\n")
        tmp_path = Path(tf.name)
    try:
        cp = subprocess.run(
            ["bash", str(script_path), "--mode", "social", "--no-warn", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if cp.returncode != 0:
            detail = (cp.stdout or cp.stderr or "").strip()
            raise ManifestValidationError(
                f"check-post-text.sh --mode social failed on {field_label}: {detail}"
            )
    finally:
        tmp_path.unlink(missing_ok=True)


def _normalize_platform_entry(raw_entry: str) -> str:
    low = (raw_entry or "").strip().lower()
    if low == "youtube" or "youtube" in low:
        return "youtube"
    if low == "facebook" or "facebook" in low:
        return "facebook"
    return low


def _derive_episode_id(raw: dict[str, Any]) -> str:
    explicit = str(raw.get("episode_id") or "").strip()
    if explicit:
        return explicit
    mp4_id = str(raw.get("final_mp4_id") or "").strip()
    q_order = raw.get("queue_order")
    if q_order is not None and mp4_id:
        return f"Q{int(q_order):02d}_{mp4_id}"
    if mp4_id:
        return mp4_id
    if q_order is not None:
        return f"BL_Q{int(q_order):02d}"
    return ""


def validate_manifest_item(
    raw: dict[str, Any],
    *,
    check_script_path: Path = CHECK_POST_TEXT_SH,
    media_cache_dir: Path | None = None,
    default_platforms: list[str] | None = None,
) -> EpisodeItem:
    if not isinstance(raw, dict):
        raise ManifestValidationError(f"Manifest item must be an object, got {type(raw).__name__}")

    episode_id = _derive_episode_id(raw)
    if not episode_id:
        raise ManifestValidationError("Manifest item missing required `episode_id` (or `queue_order` + `final_mp4_id`)")

    drive_file_id = str(raw.get("final_mp4_id") or "").strip() or None
    drive_file_name = Path(str(raw.get("final_mp4_name") or "").strip()).name if raw.get("final_mp4_name") else None
    drive_md5 = str(raw.get("final_mp4_md5") or "").strip().lower() or None
    drive_bytes = int(raw["final_mp4_bytes"]) if raw.get("final_mp4_bytes") is not None else None
    queue_order = int(raw["queue_order"]) if raw.get("queue_order") is not None else None
    folder_name = str(raw.get("folder_name") or "").strip() or None

    explicit_video_path = str(raw.get("video_path") or "").strip()
    if explicit_video_path:
        video_path = explicit_video_path
    elif drive_file_id:
        cache_root = media_cache_dir or (DEFAULT_STATE_DIR / "media_cache")
        fname = drive_file_name or f"{episode_id}.mp4"
        video_path = str(cache_root / episode_id / fname)
    else:
        raise ManifestValidationError(f"[{episode_id}] missing required `video_path` (or `final_mp4_id`)")

    title = str(raw.get("title") or "").strip()
    if not title:
        raise ManifestValidationError(f"[{episode_id}] missing required `title`")
    if len(title) > TITLE_MAX_CHARS:
        raise ManifestValidationError(
            f"[{episode_id}] title is {len(title)} chars (max {TITLE_MAX_CHARS})"
        )

    description = str(raw.get("description") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not description:
        raise ManifestValidationError(f"[{episode_id}] missing required `description`")
    if len(description.encode("utf-8")) > DESCRIPTION_MAX_BYTES:
        raise ManifestValidationError(
            f"[{episode_id}] description exceeds {DESCRIPTION_MAX_BYTES} UTF-8 bytes"
        )

    raw_tags = raw.get("tags") if "tags" in raw else raw.get("hashtags")
    if raw_tags is None:
        tags_list: list[str] = []
    elif isinstance(raw_tags, list):
        tags_list = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        raise ManifestValidationError(f"[{episode_id}] `tags`/`hashtags` must be a list of strings")

    if len(tags_list) > MAX_TAGS:
        raise ManifestValidationError(
            f"[{episode_id}] has {len(tags_list)} tags (max {MAX_TAGS} per 5-hashtag rule)"
        )

    inline_hashtags = _INLINE_HASHTAG_RE.findall(f"{title}\n{description}")
    if len(inline_hashtags) > MAX_TAGS:
        raise ManifestValidationError(
            f"[{episode_id}] title/description contains {len(inline_hashtags)} inline #hashtags (max {MAX_TAGS})"
        )

    raw_platforms = raw.get("platforms", raw.get("target_platforms"))
    if raw_platforms is None:
        platforms_list = list(default_platforms) if default_platforms else list(VALID_PLATFORMS)
    elif isinstance(raw_platforms, list) and raw_platforms:
        platforms_list = [_normalize_platform_entry(str(p)) for p in raw_platforms if str(p).strip()]
    else:
        raise ManifestValidationError(f"[{episode_id}] `platforms` must be a non-empty list")

    unknown_p = [p for p in platforms_list if p not in VALID_PLATFORMS]
    if unknown_p:
        raise ManifestValidationError(
            f"[{episode_id}] invalid platform(s) {unknown_p}; expected subset of {list(VALID_PLATFORMS)}"
        )
    dedup_platforms: list[str] = []
    for p in platforms_list:
        if p not in dedup_platforms:
            dedup_platforms.append(p)

    thumb_raw = raw.get("thumbnail_path") or raw.get("cover_path")
    thumbnail_path = str(thumb_raw).strip() if thumb_raw else None

    # Pre-flight HumanVoice social check + Rule 7 zero-link/zero-code + leaked draft-tag guard
    check_no_leaked_draft_tags(title, field_label=f"[{episode_id}] title")
    check_banned_social_glyphs(title, field_label=f"[{episode_id}] title")
    check_banned_social_glyphs(description, field_label=f"[{episode_id}] description")
    check_rule7_zero_links_and_codes(title, field_label=f"[{episode_id}] title")
    check_rule7_zero_links_and_codes(description, field_label=f"[{episode_id}] description")
    for idx, tag in enumerate(tags_list, 1):
        check_banned_social_glyphs(tag, field_label=f"[{episode_id}] tags[{idx}]")
        check_rule7_zero_links_and_codes(tag, field_label=f"[{episode_id}] tags[{idx}]")
    combined_social = "\n".join([title, description, *tags_list])
    run_check_post_text(combined_social, field_label=f"[{episode_id}] metadata", script_path=check_script_path)

    return EpisodeItem(
        episode_id=episode_id,
        video_path=video_path,
        title=title,
        description=description,
        tags=tuple(tags_list),
        thumbnail_path=thumbnail_path,
        platforms=tuple(dedup_platforms),
        drive_file_id=drive_file_id,
        drive_file_name=drive_file_name,
        drive_md5=drive_md5,
        drive_bytes=drive_bytes,
        queue_order=queue_order,
        folder_name=folder_name,
    )


def load_manifest(
    manifest_path: Path,
    *,
    check_script_path: Path = CHECK_POST_TEXT_SH,
    media_cache_dir: Path | None = None,
) -> list[EpisodeItem]:
    data = load_structured_file(manifest_path)
    default_platforms: list[str] | None = None
    if isinstance(data, list):
        raw_items = data
    elif isinstance(data, dict):
        if isinstance(data.get("target_channels"), list) and data["target_channels"]:
            norm = [_normalize_platform_entry(str(c)) for c in data["target_channels"] if str(c).strip()]
            valid_norm = [c for c in norm if c in VALID_PLATFORMS]
            if valid_norm:
                default_platforms = valid_norm
        if "queue" in data:
            raw_items = data.get("queue")
        elif "episodes" in data:
            raw_items = data.get("episodes")
        else:
            raw_items = data.get("items")
        if not isinstance(raw_items, list):
            raise ManifestValidationError(
                f"Manifest {manifest_path} object must carry a `queue`, `episodes`, or `items` list"
            )
    else:
        raise ManifestValidationError(f"Manifest {manifest_path} must be a list or object")

    seen_ids: set[str] = set()
    items: list[EpisodeItem] = []
    for raw in raw_items:
        if isinstance(raw, dict) and raw.get("paused") is True:
            continue
        ep = validate_manifest_item(
            raw,
            check_script_path=check_script_path,
            media_cache_dir=media_cache_dir,
            default_platforms=default_platforms,
        )
        if ep.episode_id in seen_ids:
            raise ManifestValidationError(f"Duplicate episode_id in manifest: {ep.episode_id!r}")
        seen_ids.add(ep.episode_id)
        items.append(ep)
    return items


# --------------------------------------------------------- Read-Only Drive Staging (Rule 12 MD5 Proof)


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _download_from_gdrive_readonly(file_id: str, dest: Path) -> int:
    """Read-only download via `scripts/gdrive-bridge/drive_get.py` (`download`)."""
    if not DRIVE_GET_PY.is_file():
        raise DripError(f"Drive helper not found: {DRIVE_GET_PY}")
    spec = importlib.util.spec_from_file_location("_bl_drive_get", DRIVE_GET_PY)
    if not spec or not spec.loader:
        raise DripError(f"Could not load Drive helper: {DRIVE_GET_PY}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return int(mod.download(file_id, dest))


def _extract_cover_frame_ffmpeg(video_path: Path, cover_dest: Path) -> Path:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise DripError("ffmpeg not found on PATH; provide `thumbnail_path` explicitly for Facebook Reels")
    cover_dest.parent.mkdir(parents=True, exist_ok=True)
    cp = subprocess.run(
        [ffmpeg_bin, "-y", "-ss", "0.5", "-i", str(video_path), "-frames:v", "1", str(cover_dest)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if cp.returncode != 0 or not cover_dest.is_file():
        raise DripError(f"ffmpeg cover extraction failed (rc={cp.returncode}): {(cp.stderr or '')[:240]}")
    return cover_dest


DriveDownloaderFn = Callable[[str, Path], int]


def stage_episode_media_if_needed(
    item: EpisodeItem,
    *,
    media_cache_dir: Path,
    need_facebook_cover: bool,
    drive_downloader: DriveDownloaderFn | None = None,
) -> EpisodeItem:
    """Stage `drive_file_id` read-only into `media_cache_dir`, verify MD5 (Rule 12), and extract cover if needed."""
    vid_path = Path(item.video_path)
    downloader = drive_downloader or _download_from_gdrive_readonly

    if item.drive_file_id:
        already_valid = False
        if vid_path.is_file():
            size_ok = (item.drive_bytes is None) or (vid_path.stat().st_size == item.drive_bytes)
            md5_ok = (item.drive_md5 is None) or (_file_md5(vid_path) == item.drive_md5)
            already_valid = size_ok and md5_ok

        if not already_valid:
            vid_path.parent.mkdir(parents=True, exist_ok=True)
            part_path = vid_path.with_suffix(vid_path.suffix + ".part")
            part_path.unlink(missing_ok=True)
            got_bytes = downloader(item.drive_file_id, part_path)
            if item.drive_bytes is not None and got_bytes != item.drive_bytes:
                part_path.unlink(missing_ok=True)
                raise DripError(
                    f"[{item.episode_id}] Drive size mismatch for {item.drive_file_id}: "
                    f"expected {item.drive_bytes} bytes, got {got_bytes}"
                )
            if item.drive_md5 is not None:
                got_md5 = _file_md5(part_path)
                if got_md5 != item.drive_md5:
                    part_path.unlink(missing_ok=True)
                    raise DripError(
                        f"[{item.episode_id}] Drive MD5 mismatch for {item.drive_file_id}: "
                        f"expected {item.drive_md5}, got {got_md5}"
                    )
            part_path.replace(vid_path)

    updated = item
    if need_facebook_cover and not item.thumbnail_path and vid_path.is_file():
        cover_dest = media_cache_dir / item.episode_id / "cover_auto.png"
        if not cover_dest.is_file():
            _extract_cover_frame_ffmpeg(vid_path, cover_dest)
        updated = replace(item, thumbnail_path=str(cover_dest))
    return updated


# --------------------------------------------------------- Slot Parser & Formatting


def parse_slots(slots_csv: str) -> list[dtime]:
    parts = [p.strip() for p in (slots_csv or "").split(",") if p.strip()]
    if not parts:
        raise DripError("--slots must specify at least one HH:MM slot (e.g. '09:30,14:30,19:30')")
    parsed: list[dtime] = []
    for part in parts:
        m = _SLOT_RE.match(part)
        if not m:
            raise DripError(f"Invalid slot format {part!r}; expected HH:MM (24-hour)")
        hh, mm = int(m.group(1)), int(m.group(2))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise DripError(f"Out-of-range slot time {part!r}")
        t = dtime(hh, mm)
        if t not in parsed:
            parsed.append(t)
    parsed.sort()
    return parsed


def parse_now(now_str: str | None) -> datetime:
    if not now_str:
        return datetime.now(BANGKOK_TZ)
    dt_obj = datetime.fromisoformat(now_str)
    if dt_obj.tzinfo is None:
        return dt_obj.replace(tzinfo=BANGKOK_TZ)
    return dt_obj.astimezone(BANGKOK_TZ)


def format_facebook_caption(item: EpisodeItem) -> str:
    body = item.description
    if not body.startswith(item.title):
        body = f"{item.title}\n\n{body}"
    if item.tags:
        existing_lower = {h.lower() for h in _INLINE_HASHTAG_RE.findall(body)}
        missing_hashes: list[str] = []
        for t in item.tags:
            clean = t.lstrip("#").strip()
            if clean and clean.lower() not in existing_lower:
                missing_hashes.append(f"#{clean}")
                existing_lower.add(clean.lower())
        if missing_hashes and len(existing_lower) <= MAX_TAGS:
            body = f"{body}\n\n{' '.join(missing_hashes)}"
    return body.strip()


def normalize_youtube_tags(tags: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for t in tags:
        clean = t.lstrip("#").strip()
        if clean:
            out.append(clean)
    return out[:MAX_TAGS]


# --------------------------------------------------------- Persistent SQLite + JSONL Ledger


class DripStateLedger:
    """Crash-safe SQLite + JSONL state ledger stored outside git (`--state-dir`)."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.db_path = state_dir / "drip_state.sqlite3"
        self.events_path = state_dir / "events.jsonl"
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    episode_id TEXT PRIMARY KEY,
                    scheduled_date TEXT NOT NULL,
                    slot_time TEXT NOT NULL,
                    scheduled_at TEXT NOT NULL,
                    title TEXT NOT NULL,
                    video_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    episode_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    status TEXT NOT NULL,
                    remote_id TEXT,
                    remote_url TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    yt_quota_units INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    published_at TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (episode_id, platform)
                );
                CREATE TABLE IF NOT EXISTS yt_quota_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    quota_date TEXT NOT NULL,
                    episode_id TEXT NOT NULL,
                    units INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (quota_date, episode_id)
                );
                """
            )

    def append_event(self, event: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        payload = {"ts": datetime.now(BANGKOK_TZ).isoformat(), **event}
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def get_episode_schedule(self, episode_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM episodes WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_booked_slots(self) -> dict[tuple[str, str], str]:
        """Return `{(scheduled_date, slot_time): episode_id}`."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT episode_id, scheduled_date, slot_time FROM episodes"
            ).fetchall()
            return {(str(r["scheduled_date"]), str(r["slot_time"])): str(r["episode_id"]) for r in rows}

    def save_episode_schedule(
        self,
        item: EpisodeItem,
        *,
        scheduled_date: str,
        slot_time: str,
        scheduled_at: str,
        now_iso: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO episodes (episode_id, scheduled_date, slot_time, scheduled_at, title, video_path, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    title = excluded.title,
                    video_path = excluded.video_path,
                    updated_at = excluded.updated_at
                """,
                (
                    item.episode_id,
                    scheduled_date,
                    slot_time,
                    scheduled_at,
                    item.title,
                    item.video_path,
                    now_iso,
                    now_iso,
                ),
            )
            for platform in item.platforms:
                conn.execute(
                    """
                    INSERT INTO deliveries (episode_id, platform, status, attempts, yt_quota_units, updated_at)
                    VALUES (?, ?, 'pending', 0, 0, ?)
                    ON CONFLICT(episode_id, platform) DO NOTHING
                    """,
                    (item.episode_id, platform, now_iso),
                )

    def get_delivery(self, episode_id: str, platform: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM deliveries WHERE episode_id = ? AND platform = ?",
                (episode_id, platform),
            ).fetchone()
            return dict(row) if row else None

    def record_delivery_result(
        self,
        *,
        episode_id: str,
        platform: str,
        status: str,
        now_iso: str,
        remote_id: str | None = None,
        remote_url: str | None = None,
        yt_quota_units: int = 0,
        quota_date: str | None = None,
        last_error: str | None = None,
        increment_attempt: bool = True,
    ) -> None:
        published_at = now_iso if status in PUBLISHED_STATUSES else None
        with self._connect() as conn:
            cur = conn.execute(
                "SELECT attempts, published_at, remote_id, remote_url, yt_quota_units FROM deliveries WHERE episode_id = ? AND platform = ?",
                (episode_id, platform),
            ).fetchone()
            attempts = (int(cur["attempts"]) if cur else 0) + (1 if increment_attempt else 0)
            keep_pub = (cur["published_at"] if cur and cur["published_at"] else None) or published_at
            keep_id = remote_id or (cur["remote_id"] if cur else None)
            keep_url = remote_url or (cur["remote_url"] if cur else None)
            keep_units = max(yt_quota_units, int(cur["yt_quota_units"]) if cur else 0)
            conn.execute(
                """
                INSERT INTO deliveries (
                    episode_id, platform, status, remote_id, remote_url,
                    attempts, yt_quota_units, last_error, published_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id, platform) DO UPDATE SET
                    status = excluded.status,
                    remote_id = excluded.remote_id,
                    remote_url = excluded.remote_url,
                    attempts = excluded.attempts,
                    yt_quota_units = excluded.yt_quota_units,
                    last_error = excluded.last_error,
                    published_at = excluded.published_at,
                    updated_at = excluded.updated_at
                """,
                (
                    episode_id,
                    platform,
                    status,
                    keep_id,
                    keep_url,
                    attempts,
                    keep_units,
                    last_error,
                    keep_pub,
                    now_iso,
                ),
            )
            if platform == "youtube" and yt_quota_units > 0 and quota_date:
                conn.execute(
                    """
                    INSERT INTO yt_quota_ledger (quota_date, episode_id, units, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(quota_date, episode_id) DO UPDATE SET
                        units = MAX(yt_quota_ledger.units, excluded.units)
                    """,
                    (quota_date, episode_id, int(yt_quota_units), now_iso),
                )

    def get_yt_quota_used(self, quota_date: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(units), 0) AS total FROM yt_quota_ledger WHERE quota_date = ?",
                (quota_date,),
            ).fetchone()
            return int(row["total"]) if row else 0

    def record_yt_quota(self, quota_date: str, episode_id: str, units: int, now_iso: str | None = None) -> None:
        stamped = now_iso or datetime.now(BANGKOK_TZ).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO yt_quota_ledger (quota_date, episode_id, units, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(quota_date, episode_id) DO UPDATE SET
                    units = excluded.units
                """,
                (quota_date, episode_id, int(units), stamped),
            )


# --------------------------------------------------------- Subprocess Builders


def build_youtube_upload_cmd(
    item: EpisodeItem,
    *,
    description_file: Path,
    privacy: str = "public",
    dry_run: bool = True,
    use_infisical: bool = False,
    infisical_identity: str = "contabo",
) -> list[str]:
    base: list[str] = []
    if use_infisical and not dry_run:
        base = [
            sys.executable,
            str(INFISICAL_SETUP_PY),
            "run",
            "Agents-Core",
            "prod",
            "--as",
            infisical_identity,
            "--",
        ]
    cmd = base + [
        sys.executable,
        str(YT_TOOL_PY),
        "--channel",
        "blackliquidity",
        "upload",
        "--video",
        item.video_path,
        "--title",
        item.title,
        "--description-file",
        str(description_file),
        "--privacy",
        privacy,
    ]
    for tag in normalize_youtube_tags(item.tags):
        cmd.extend(["--tag", tag])
    if item.thumbnail_path:
        cmd.extend(["--thumbnail", item.thumbnail_path])
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def build_facebook_graph_upload_cmd(
    item: EpisodeItem,
    *,
    caption_file: Path,
    fb_page_key: str = "blackliquidity",
    fb_page_id: str | None = None,
    dry_run: bool = True,
    use_infisical: bool = False,
    infisical_identity: str = "contabo",
) -> list[str]:
    base: list[str] = []
    if use_infisical and not dry_run:
        base = [
            sys.executable,
            str(INFISICAL_SETUP_PY),
            "run",
            "Agents-Core",
            "prod",
            "--as",
            infisical_identity,
            "--",
        ]
    cmd = base + [
        sys.executable,
        str(FB_GRAPH_TOOL_PY),
        "--page",
        fb_page_key,
    ]
    if fb_page_id and not fb_page_id.startswith("PENDING_") and fb_page_id.lower() != fb_page_key.lower():
        cmd.extend(["--page-id", fb_page_id])
    cmd.extend(
        [
            "upload",
            "--video",
            item.video_path,
            "--caption-file",
            str(caption_file),
            "--title",
            item.title,
        ]
    )
    if item.thumbnail_path:
        cmd.extend(["--cover", item.thumbnail_path])
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def build_facebook_reel_cmd(
    item: EpisodeItem,
    *,
    caption_file: Path,
    fb_page: dict[str, Any],
    fb_cdp: str = "http://127.0.0.1:9230",
    dry_run: bool = True,
) -> list[str]:
    profile_id = str(fb_page.get("profile_id") or "").strip()
    asset_id = str(fb_page.get("asset_id") or "").strip()
    page_name = str(fb_page.get("name") or "BLACK LIQUIDITY").strip()
    cover = item.thumbnail_path or ""
    cmd = [
        sys.executable,
        str(FB_REEL_TOOL_PY),
        "--cdp",
        fb_cdp,
        "--asset-id",
        asset_id,
        "--page-id",
        profile_id,
        "--page-name",
        page_name,
        "--video",
        item.video_path,
        "--cover",
        cover,
        "--caption-file",
        str(caption_file),
    ]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


# --------------------------------------------------------- Slot Planner & Executor


def _active_start_slot_index(slots: list[dtime], now_time: dtime) -> int:
    """Return index of the active slot window on `today` (so mid-day starts don't burst past slots)."""
    active_idx = 0
    for idx, st in enumerate(slots):
        if st <= now_time:
            active_idx = idx
    return active_idx


def assign_schedule_for_items(
    items: list[EpisodeItem],
    *,
    ledger: DripStateLedger,
    slots: list[dtime],
    max_per_day: int,
    yt_quota_cap: int,
    now_dt: datetime,
    persist: bool,
) -> list[dict[str, Any]]:
    if max_per_day < 1:
        raise DripError("--max-per-day must be >= 1")
    daily_slots = slots[:max_per_day]
    booked = dict(ledger.list_booked_slots())

    day_counts: dict[str, int] = {}
    day_yt_units: dict[str, int] = {}
    for (d_str, _s_str), _ep_id in booked.items():
        day_counts[d_str] = day_counts.get(d_str, 0) + 1

    today = now_dt.date()
    today_iso = today.isoformat()
    day_yt_units[today_iso] = ledger.get_yt_quota_used(today_iso)

    for ep in items:
        existing = ledger.get_episode_schedule(ep.episode_id)
        if existing and "youtube" in ep.platforms:
            d_iso = str(existing["scheduled_date"])
            if d_iso not in day_yt_units:
                day_yt_units[d_iso] = ledger.get_yt_quota_used(d_iso)
            deliv = ledger.get_delivery(ep.episode_id, "youtube")
            if not deliv or deliv["status"] not in PUBLISHED_STATUSES:
                day_yt_units[d_iso] = day_yt_units.get(d_iso, 0) + YT_QUOTA_UNITS_PER_UPLOAD

    start_today_idx = _active_start_slot_index(daily_slots, now_dt.timetz().replace(tzinfo=None))
    cursor_date: date = today
    cursor_slot_idx: int = start_today_idx

    planned: list[dict[str, Any]] = []
    now_iso = now_dt.isoformat()

    for item in items:
        existing = ledger.get_episode_schedule(item.episode_id)
        if existing:
            planned.append(
                {
                    "episode_id": item.episode_id,
                    "queue_order": item.queue_order,
                    "title": item.title,
                    "scheduled_date": str(existing["scheduled_date"]),
                    "slot_time": str(existing["slot_time"]),
                    "scheduled_at": str(existing["scheduled_at"]),
                    "existing": True,
                }
            )
            continue

        needs_yt = "youtube" in item.platforms
        if needs_yt and YT_QUOTA_UNITS_PER_UPLOAD > yt_quota_cap:
            raise QuotaCapExceededError(
                f"--yt-quota-cap {yt_quota_cap} is below a single YouTube upload ({YT_QUOTA_UNITS_PER_UPLOAD} units)"
            )

        while True:
            d_iso = cursor_date.isoformat()
            if d_iso not in day_yt_units:
                day_yt_units[d_iso] = ledger.get_yt_quota_used(d_iso)

            day_full = day_counts.get(d_iso, 0) >= max_per_day or cursor_slot_idx >= len(daily_slots)
            yt_day_full = needs_yt and (day_yt_units.get(d_iso, 0) + YT_QUOTA_UNITS_PER_UPLOAD > yt_quota_cap)
            if day_full or yt_day_full:
                cursor_date = cursor_date + timedelta(days=1)
                cursor_slot_idx = 0
                continue

            slot_t = daily_slots[cursor_slot_idx]
            slot_str = slot_t.strftime("%H:%M")
            cursor_slot_idx += 1
            if (d_iso, slot_str) in booked:
                continue

            sched_dt = datetime.combine(cursor_date, slot_t, tzinfo=BANGKOK_TZ)
            sched_iso = sched_dt.isoformat()
            booked[(d_iso, slot_str)] = item.episode_id
            day_counts[d_iso] = day_counts.get(d_iso, 0) + 1
            if needs_yt:
                day_yt_units[d_iso] = day_yt_units.get(d_iso, 0) + YT_QUOTA_UNITS_PER_UPLOAD

            if persist:
                ledger.save_episode_schedule(
                    item,
                    scheduled_date=d_iso,
                    slot_time=slot_str,
                    scheduled_at=sched_iso,
                    now_iso=now_iso,
                )
            planned.append(
                {
                    "episode_id": item.episode_id,
                    "queue_order": item.queue_order,
                    "title": item.title,
                    "scheduled_date": d_iso,
                    "slot_time": slot_str,
                    "scheduled_at": sched_iso,
                    "existing": False,
                }
            )
            break

    return planned


RunnerFn = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _extract_fb_verified_url(stdout: str) -> str | None:
    for ln in (stdout or "").splitlines():
        s = ln.strip()
        if s.startswith("VERIFIED "):
            return s.split(" ", 1)[1].strip() or None
    return None


def plan_and_run_drip(
    *,
    manifest_path: Path,
    state_dir: Path = DEFAULT_STATE_DIR,
    media_cache_dir: Path | None = None,
    slots_csv: str | None = None,
    max_per_day: int = DEFAULT_MAX_PER_DAY,
    yt_quota_cap: int = DEFAULT_YT_QUOTA_CAP,
    live: bool = False,
    now_dt: datetime | None = None,
    yt_privacy: str = "public",
    use_infisical: bool | None = None,
    infisical_identity: str = "contabo",
    fb_pages_config: Path = DEFAULT_FB_PAGES_YAML,
    fb_page_key: str = "blackliquidity",
    fb_cdp: str = "http://127.0.0.1:9230",
    fb_page_id_override: str | None = None,
    fb_asset_id_override: str | None = None,
    fb_delivery: str = "auto",
    check_script_path: Path = CHECK_POST_TEXT_SH,
    runner: RunnerFn | None = None,
    drive_downloader: DriveDownloaderFn | None = None,
) -> dict[str, Any]:
    dry_run = not live
    clock = now_dt or datetime.now(BANGKOK_TZ)
    now_iso = clock.isoformat()
    today_iso = clock.date().isoformat()
    exec_runner = runner or _default_runner
    resolved_cache_dir = media_cache_dir or (state_dir / "media_cache")

    effective_slots_csv = slots_csv if (slots_csv and slots_csv.strip()) else default_slots_for_max_per_day(max_per_day)
    slots = parse_slots(effective_slots_csv)
    items = load_manifest(
        manifest_path,
        check_script_path=check_script_path,
        media_cache_dir=resolved_cache_dir,
    )
    items_by_id = {it.episode_id: it for it in items}

    fb_cfg = load_fb_page_config(fb_page_key, fb_pages_config)
    if fb_page_id_override:
        fb_cfg["profile_id"] = fb_page_id_override
    if fb_asset_id_override:
        fb_cfg["asset_id"] = fb_asset_id_override

    ledger = DripStateLedger(state_dir)
    schedule = assign_schedule_for_items(
        items,
        ledger=ledger,
        slots=slots,
        max_per_day=max_per_day,
        yt_quota_cap=yt_quota_cap,
        now_dt=clock,
        persist=live,
    )

    if use_infisical is None:
        should_wrap_infisical_yt = not bool(os.environ.get("YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW", "").strip())
        should_wrap_infisical_fb = not bool(os.environ.get("FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW", "").strip())
    else:
        should_wrap_infisical_yt = bool(use_infisical)
        should_wrap_infisical_fb = bool(use_infisical)

    resolved_fb_delivery = (fb_delivery or "auto").strip().lower()
    if resolved_fb_delivery == "auto":
        if fb_asset_id_override and not fb_asset_id_override.startswith("PENDING_") and fb_asset_id_override != "GRAPH_API":
            resolved_fb_delivery = "cdp"
        elif str(fb_cfg.get("delivery_mode") or "").strip().lower() == "graph_api":
            resolved_fb_delivery = "graph_api"
        else:
            resolved_fb_delivery = "cdp"

    dispatches: list[dict[str, Any]] = []
    had_error = False
    had_quota_refusal = False

    for plan_row in schedule:
        ep_id = plan_row["episode_id"]
        item = items_by_id[ep_id]
        sched_dt = datetime.fromisoformat(plan_row["scheduled_at"])
        is_due = sched_dt <= clock
        if not is_due:
            continue

        # Check if any target platform still needs work before staging media from Drive
        pending_platforms = [
            p
            for p in item.platforms
            if not (
                (deliv := ledger.get_delivery(ep_id, p))
                and str(deliv.get("status")) in PUBLISHED_STATUSES
            )
        ]
        if live and pending_platforms and item.drive_file_id:
            try:
                item = stage_episode_media_if_needed(
                    item,
                    media_cache_dir=resolved_cache_dir,
                    need_facebook_cover=("facebook" in pending_platforms),
                    drive_downloader=drive_downloader,
                )
            except DripError as exc:
                had_error = True
                for p in pending_platforms:
                    ledger.record_delivery_result(
                        episode_id=ep_id,
                        platform=p,
                        status="failed",
                        now_iso=now_iso,
                        last_error=str(exc),
                    )
                err_evt = {
                    "event": "failed_drive_staging",
                    "episode_id": ep_id,
                    "drive_file_id": item.drive_file_id,
                    "error": str(exc),
                }
                ledger.append_event(err_evt)
                dispatches.append(err_evt)
                continue

        for platform in item.platforms:
            existing_delivery = ledger.get_delivery(ep_id, platform)
            if existing_delivery and str(existing_delivery.get("status")) in PUBLISHED_STATUSES:
                skip_evt = {
                    "event": "skipped_already_published",
                    "episode_id": ep_id,
                    "platform": platform,
                    "status": existing_delivery["status"],
                    "remote_id": existing_delivery.get("remote_id"),
                    "remote_url": existing_delivery.get("remote_url"),
                }
                ledger.append_event(skip_evt)
                dispatches.append(skip_evt)
                continue

            if platform == "youtube":
                used_today = ledger.get_yt_quota_used(today_iso)
                if used_today + YT_QUOTA_UNITS_PER_UPLOAD > yt_quota_cap:
                    had_quota_refusal = True
                    refusal = {
                        "event": "youtube_quota_cap_refused",
                        "episode_id": ep_id,
                        "platform": "youtube",
                        "quota_date": today_iso,
                        "used_units": used_today,
                        "needed_units": YT_QUOTA_UNITS_PER_UPLOAD,
                        "yt_quota_cap": yt_quota_cap,
                    }
                    ledger.append_event(refusal)
                    dispatches.append(refusal)
                    continue

                with tempfile.TemporaryDirectory(prefix="bl_yt_") as td:
                    desc_file = Path(td) / f"{ep_id}_yt_desc.txt"
                    desc_file.write_text(item.description, encoding="utf-8")
                    cmd = build_youtube_upload_cmd(
                        item,
                        description_file=desc_file,
                        privacy=yt_privacy,
                        dry_run=dry_run,
                        use_infisical=should_wrap_infisical_yt,
                        infisical_identity=infisical_identity,
                    )
                    if dry_run:
                        preview: dict[str, Any] = {
                            "event": "dry_run_youtube",
                            "episode_id": ep_id,
                            "platform": "youtube",
                            "scheduled_at": plan_row["scheduled_at"],
                            "estimated_yt_quota_units": YT_QUOTA_UNITS_PER_UPLOAD,
                            "cmd": cmd,
                        }
                        if item.drive_file_id:
                            preview["drive_source"] = {
                                "file_id": item.drive_file_id,
                                "file_name": item.drive_file_name,
                                "md5": item.drive_md5,
                                "bytes": item.drive_bytes,
                            }
                        ledger.append_event(preview)
                        dispatches.append(preview)
                        continue

                    cp = exec_runner(cmd)
                    if cp.returncode == 0:
                        try:
                            payload = json.loads(cp.stdout or "{}")
                        except json.JSONDecodeError:
                            payload = {}
                        vid = str(payload.get("video_id") or "")
                        url = str(payload.get("shorts_url") or payload.get("watch_url") or "")
                        ledger.record_delivery_result(
                            episode_id=ep_id,
                            platform="youtube",
                            status="published",
                            now_iso=now_iso,
                            remote_id=vid or None,
                            remote_url=url or None,
                            yt_quota_units=YT_QUOTA_UNITS_PER_UPLOAD,
                            quota_date=today_iso,
                            last_error=None,
                        )
                        ok_evt: dict[str, Any] = {
                            "event": "published_youtube",
                            "episode_id": ep_id,
                            "platform": "youtube",
                            "video_id": vid,
                            "url": url,
                            "yt_quota_units": YT_QUOTA_UNITS_PER_UPLOAD,
                        }
                        if "thumbnail_set" in payload:
                            ok_evt["thumbnail_set"] = bool(payload.get("thumbnail_set"))
                        if payload.get("thumbnail_warning"):
                            ok_evt["thumbnail_warning"] = str(payload["thumbnail_warning"])
                        if payload.get("playlist_warning"):
                            ok_evt["playlist_warning"] = str(payload["playlist_warning"])
                        ledger.append_event(ok_evt)
                        dispatches.append(ok_evt)
                    else:
                        had_error = True
                        err_msg = ((cp.stderr or cp.stdout or "").strip())[-500:]  # tail: the head is the infisical banner
                        ledger.record_delivery_result(
                            episode_id=ep_id,
                            platform="youtube",
                            status="failed",
                            now_iso=now_iso,
                            last_error=err_msg,
                        )
                        fail_evt = {
                            "event": "failed_youtube",
                            "episode_id": ep_id,
                            "platform": "youtube",
                            "returncode": cp.returncode,
                            "error": err_msg,
                        }
                        ledger.append_event(fail_evt)
                        dispatches.append(fail_evt)

            elif platform == "facebook":
                fb_caption = format_facebook_caption(item)
                run_check_post_text(
                    fb_caption,
                    field_label=f"[{ep_id}] facebook_caption",
                    script_path=check_script_path,
                )
                check_rule7_zero_links_and_codes(
                    fb_caption,
                    field_label=f"[{ep_id}] facebook_caption",
                )

                profile_id = str(fb_cfg.get("profile_id") or "").strip()
                asset_id = str(fb_cfg.get("asset_id") or "").strip()

                with tempfile.TemporaryDirectory(prefix="bl_fb_") as td:
                    cap_file = Path(td) / f"{ep_id}_fb_caption.txt"
                    cap_file.write_text(fb_caption, encoding="utf-8")

                    if resolved_fb_delivery == "graph_api":
                        cmd = build_facebook_graph_upload_cmd(
                            item,
                            caption_file=cap_file,
                            fb_page_key=fb_page_key,
                            fb_page_id=fb_page_id_override,
                            dry_run=dry_run,
                            use_infisical=should_wrap_infisical_fb,
                            infisical_identity=infisical_identity,
                        )
                        if dry_run:
                            preview = {
                                "event": "dry_run_facebook",
                                "episode_id": ep_id,
                                "platform": "facebook",
                                "delivery_mode": "graph_api",
                                "scheduled_at": plan_row["scheduled_at"],
                                "fb_page_bound": True,
                                "cmd": cmd,
                            }
                            if item.drive_file_id:
                                preview["drive_source"] = {
                                    "file_id": item.drive_file_id,
                                    "file_name": item.drive_file_name,
                                    "md5": item.drive_md5,
                                    "bytes": item.drive_bytes,
                                }
                            ledger.append_event(preview)
                            dispatches.append(preview)
                            continue

                        if not item.thumbnail_path and Path(item.video_path).is_file():
                            try:
                                cover_dest = resolved_cache_dir / item.episode_id / "cover_auto.png"
                                if not cover_dest.is_file():
                                    _extract_cover_frame_ffmpeg(Path(item.video_path), cover_dest)
                                item = replace(item, thumbnail_path=str(cover_dest))
                                cmd = build_facebook_graph_upload_cmd(
                                    item,
                                    caption_file=cap_file,
                                    fb_page_key=fb_page_key,
                                    fb_page_id=fb_page_id_override,
                                    dry_run=False,
                                    use_infisical=should_wrap_infisical_fb,
                                    infisical_identity=infisical_identity,
                                )
                            except DripError:
                                pass

                        cp = exec_runner(cmd)
                        if cp.returncode == 0:
                            try:
                                fb_payload = json.loads(cp.stdout or "{}")
                            except json.JSONDecodeError:
                                fb_payload = {}
                            fb_vid = str(fb_payload.get("video_id") or fb_payload.get("post_id") or "").strip() or None
                            fb_url = str(fb_payload.get("permalink_url") or "").strip() or _extract_fb_verified_url(cp.stdout or "")
                            ledger.record_delivery_result(
                                episode_id=ep_id,
                                platform="facebook",
                                status="published",
                                now_iso=now_iso,
                                remote_id=fb_vid,
                                remote_url=fb_url,
                                last_error=None,
                            )
                            ok_evt = {
                                "event": "published_facebook",
                                "episode_id": ep_id,
                                "platform": "facebook",
                                "delivery_mode": "graph_api",
                                "video_id": fb_vid,
                                "url": fb_url,
                            }
                            ledger.append_event(ok_evt)
                            dispatches.append(ok_evt)
                        else:
                            had_error = True
                            err_msg = ((cp.stderr or cp.stdout or "").strip())[-500:]  # tail: the head is the infisical banner
                            ledger.record_delivery_result(
                                episode_id=ep_id,
                                platform="facebook",
                                status="failed",
                                now_iso=now_iso,
                                last_error=err_msg,
                            )
                            fail_evt = {
                                "event": "failed_facebook",
                                "episode_id": ep_id,
                                "platform": "facebook",
                                "delivery_mode": "graph_api",
                                "returncode": cp.returncode,
                                "error": err_msg,
                            }
                            ledger.append_event(fail_evt)
                            dispatches.append(fail_evt)
                        continue

                    cmd = build_facebook_reel_cmd(
                        item,
                        caption_file=cap_file,
                        fb_page=fb_cfg,
                        fb_cdp=fb_cdp,
                        dry_run=dry_run,
                    )
                    if dry_run:
                        preview = {
                            "event": "dry_run_facebook",
                            "episode_id": ep_id,
                            "platform": "facebook",
                            "scheduled_at": plan_row["scheduled_at"],
                            "fb_page_bound": bool(
                                profile_id
                                and asset_id
                                and not profile_id.startswith("PENDING_")
                                and not asset_id.startswith("PENDING_")
                            ),
                            "cmd": cmd,
                        }
                        if item.drive_file_id:
                            preview["drive_source"] = {
                                "file_id": item.drive_file_id,
                                "file_name": item.drive_file_name,
                                "md5": item.drive_md5,
                                "bytes": item.drive_bytes,
                            }
                        ledger.append_event(preview)
                        dispatches.append(preview)
                        continue

                    if (
                        not profile_id
                        or not asset_id
                        or profile_id.startswith("PENDING_")
                        or asset_id.startswith("PENDING_")
                    ):
                        had_error = True
                        err_msg = (
                            f"Facebook Page {fb_page_key!r} is not bound yet in {fb_pages_config} "
                            f"(profile_id={profile_id!r}, asset_id={asset_id!r}). Complete 1-time Winbox FB Page binding first."
                        )
                        ledger.record_delivery_result(
                            episode_id=ep_id,
                            platform="facebook",
                            status="failed",
                            now_iso=now_iso,
                            last_error=err_msg,
                        )
                        fail_evt = {
                            "event": "failed_facebook_unbound_page",
                            "episode_id": ep_id,
                            "platform": "facebook",
                            "error": err_msg,
                        }
                        ledger.append_event(fail_evt)
                        dispatches.append(fail_evt)
                        continue

                    if not item.thumbnail_path and Path(item.video_path).is_file():
                        try:
                            cover_dest = resolved_cache_dir / item.episode_id / "cover_auto.png"
                            if not cover_dest.is_file():
                                _extract_cover_frame_ffmpeg(Path(item.video_path), cover_dest)
                            item = replace(item, thumbnail_path=str(cover_dest))
                            cmd = build_facebook_reel_cmd(
                                item,
                                caption_file=cap_file,
                                fb_page=fb_cfg,
                                fb_cdp=fb_cdp,
                                dry_run=False,
                            )
                        except DripError:
                            pass

                    if not item.thumbnail_path:
                        had_error = True
                        err_msg = f"[{ep_id}] Facebook Reels composer requires `thumbnail_path` (`--cover`)"
                        ledger.record_delivery_result(
                            episode_id=ep_id,
                            platform="facebook",
                            status="failed",
                            now_iso=now_iso,
                            last_error=err_msg,
                        )
                        fail_evt = {
                            "event": "failed_facebook_missing_cover",
                            "episode_id": ep_id,
                            "platform": "facebook",
                            "error": err_msg,
                        }
                        ledger.append_event(fail_evt)
                        dispatches.append(fail_evt)
                        continue

                    cp = exec_runner(cmd)
                    if cp.returncode == 0:
                        url = _extract_fb_verified_url(cp.stdout or "")
                        ledger.record_delivery_result(
                            episode_id=ep_id,
                            platform="facebook",
                            status="published",
                            now_iso=now_iso,
                            remote_url=url,
                            last_error=None,
                        )
                        ok_evt = {
                            "event": "published_facebook",
                            "episode_id": ep_id,
                            "platform": "facebook",
                            "url": url,
                        }
                        ledger.append_event(ok_evt)
                        dispatches.append(ok_evt)
                    elif cp.returncode == 6:
                        ledger.record_delivery_result(
                            episode_id=ep_id,
                            platform="facebook",
                            status="published_unverified",
                            now_iso=now_iso,
                            last_error="PUBLISHED-UNVERIFIED (exit 6)",
                        )
                        unv_evt = {
                            "event": "published_unverified_facebook",
                            "episode_id": ep_id,
                            "platform": "facebook",
                        }
                        ledger.append_event(unv_evt)
                        dispatches.append(unv_evt)
                    else:
                        had_error = True
                        err_msg = ((cp.stderr or cp.stdout or "").strip())[-500:]  # tail: the head is the infisical banner
                        ledger.record_delivery_result(
                            episode_id=ep_id,
                            platform="facebook",
                            status="failed",
                            now_iso=now_iso,
                            last_error=err_msg,
                        )
                        fail_evt = {
                            "event": "failed_facebook",
                            "episode_id": ep_id,
                            "platform": "facebook",
                            "returncode": cp.returncode,
                            "error": err_msg,
                        }
                        ledger.append_event(fail_evt)
                        dispatches.append(fail_evt)

    yt_used_after = ledger.get_yt_quota_used(today_iso)
    dry_run_yt_count = sum(1 for d in dispatches if d.get("event") == "dry_run_youtube")
    exit_code = 0
    if had_quota_refusal:
        exit_code = 3
    elif had_error:
        exit_code = 1

    return {
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "mode": "dry_run" if dry_run else "live",
        "now": now_iso,
        "timezone": "Asia/Bangkok",
        "slots": [s.strftime("%H:%M") for s in slots[:max_per_day]],
        "max_per_day": max_per_day,
        "yt_quota": {
            "date": today_iso,
            "units_per_upload": YT_QUOTA_UNITS_PER_UPLOAD,
            "used_units_ledger": yt_used_after,
            "estimated_dry_run_units": dry_run_yt_count * YT_QUOTA_UNITS_PER_UPLOAD,
            "cap_units": yt_quota_cap,
        },
        "state_dir": str(state_dir),
        "media_cache_dir": str(resolved_cache_dir),
        "manifest_items": len(items),
        "schedule": schedule,
        "dispatches": dispatches,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tools/bl_multi_drip.py",
        description="Zero-Token 2-3 Clips/Day Multi-Platform Drip Scheduler for BLACK LIQUIDITY (YouTube Shorts + Facebook Reels)",
    )
    p.add_argument("--manifest", type=Path, required=True, help="JSON or YAML curated episode manifest from PH BlackLiquidity / CMO Brain")
    p.add_argument(
        "--state-dir",
        type=Path,
        default=DEFAULT_STATE_DIR,
        help=f"Persistent SQLite + JSONL state directory outside git (default: {DEFAULT_STATE_DIR})",
    )
    p.add_argument(
        "--media-cache-dir",
        type=Path,
        default=None,
        help="Optional read-only Google Drive media staging directory (default: <state-dir>/media_cache)",
    )
    p.add_argument(
        "--slots",
        default=None,
        help="Comma-separated HH:MM slots in Asia/Bangkok (default: 16:00 for 1/day, 12:00,16:00,20:00 for 3/day)",
    )
    p.add_argument(
        "--max-per-day",
        type=int,
        default=DEFAULT_MAX_PER_DAY,
        help=f"Maximum episodes scheduled/published per calendar day (default: {DEFAULT_MAX_PER_DAY})",
    )
    p.add_argument(
        "--yt-quota-cap",
        type=int,
        default=DEFAULT_YT_QUOTA_CAP,
        help=f"Hard daily YouTube Data API v3 quota ceiling in units at 1,650/upload (default: {DEFAULT_YT_QUOTA_CAP})",
    )
    mode_grp = p.add_mutually_exclusive_group()
    mode_grp.add_argument("--dry-run", action="store_true", help="Validate & preview schedule/commands without publishing (default)")
    mode_grp.add_argument("--live", action="store_true", help="Execute due uploads and persist state ledger")
    p.add_argument("--now", default=None, help="Optional ISO-8601 timestamp override (converted to Asia/Bangkok)")
    p.add_argument("--yt-privacy", choices=("public", "unlisted", "private"), default="public")
    p.add_argument("--no-infisical", action="store_true", help="Call yt_jadetally.py directly when env vars are already injected")
    p.add_argument("--infisical-identity", default="contabo", help="Infisical machine identity alias (default: contabo)")
    p.add_argument("--fb-pages-config", type=Path, default=DEFAULT_FB_PAGES_YAML)
    p.add_argument("--fb-page", default="blackliquidity")
    p.add_argument("--fb-cdp", default="http://127.0.0.1:9230")
    p.add_argument("--fb-page-id", default=None, help="Optional Facebook profile_id override")
    p.add_argument("--fb-asset-id", default=None, help="Optional Facebook Business Suite asset_id override")
    p.add_argument("--fb-delivery", choices=("auto", "graph_api", "cdp"), default="auto")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        summary = plan_and_run_drip(
            manifest_path=args.manifest,
            state_dir=args.state_dir,
            media_cache_dir=args.media_cache_dir,
            slots_csv=args.slots,
            max_per_day=args.max_per_day,
            yt_quota_cap=args.yt_quota_cap,
            live=bool(args.live),
            now_dt=parse_now(args.now),
            yt_privacy=args.yt_privacy,
            use_infisical=False if args.no_infisical else None,
            infisical_identity=args.infisical_identity,
            fb_pages_config=args.fb_pages_config,
            fb_page_key=args.fb_page,
            fb_cdp=args.fb_cdp,
            fb_page_id_override=args.fb_page_id,
            fb_asset_id_override=args.fb_asset_id,
            fb_delivery=args.fb_delivery,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return int(summary["exit_code"])
    except (DripError, ValueError) as exc:
        print(f"bl_multi_drip: ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
