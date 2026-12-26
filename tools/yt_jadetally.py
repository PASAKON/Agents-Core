#!/usr/bin/env python3
"""YouTube Data API v3 + Analytics + Reporting CLI for MoonieX Channels (Hybrid Pipeline).

Supports `--channel {jadetally,blackliquidity}` (default: `jadetally` for 100% backward compatibility):
  - `jadetally`:      `@JadeTally` (`UCR_-P9I4Cyp5iDCltw7fk5w`)
                      Refresh token: `YOUTUBE_JADETALLY_REFRESH_TOKEN_RW`
  - `blackliquidity`: `BLACK LIQUIDITY` (`@blackliquidityth` · `UCOAepnUB9kmEj75ofIrbgjg`)
                      Refresh token: `YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW`
                      Enforces `ALL_Rules_HumanVoice` social character hygiene (never converts
                      `->` to `→`, strips/normalizes all 13 banned social glyphs), mandatory
                      `status.containsSyntheticMedia = True`, and Rule 7 zero-link / zero-partner-code
                      guard on public video metadata & comments.

Capabilities (0 AI tokens, ZERO Winbox PC Lease):
  - Resumable chunked MP4 upload (`videos.insert`, 16 MB chunks + 308 resume on network drop)
  - Channel-aware metadata sanitization & validation (`<= 100` char title, `<= 5000` byte description)
  - Built-in Synthetic / Altered AI Media disclosure (`status.containsSyntheticMedia = True`)
  - Primary Thumbnail upload (`thumbnails.set`)
  - Channel Branding API verbs: `set-banner`, `update-channel`, `set-watermark`
  - Single-call 6-language localizations (`th`, `en`, `vi`, `zh-TW`, `zh-CN`, `es`)
  - Series Playlist insertion (`playlistItems.insert`)
  - Comment listing (`--unanswered` filter) & idempotent comment replies (`comments.insert`)
  - Channel & per-video Analytics, Retention curve, Geography, Traffic Sources, and Reach/CTR
    bulk reporting job (`channel_reach_basic_a1` for Impressions & CTR)

Secrets contract (`ALL_Rules_Secrets` Rule 2 & Rule 5 — zero `.env` files, never printed):
  Run via Infisical:
      python3 tools/infisical_setup.py run Agents-Core prod -- python3 tools/yt_jadetally.py [--channel <ch>] <verb> ...
  Reads from environment:
      - YOUTUBE_JADETALLY_CLIENT_ID_RW     (fallback: GOOGLE_OAUTH_CLIENT_ID)
      - YOUTUBE_JADETALLY_CLIENT_SECRET_RW (fallback: GOOGLE_OAUTH_CLIENT_SECRET)
      - YOUTUBE_JADETALLY_REFRESH_TOKEN_RW or YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW
"""
from __future__ import annotations

import argparse
import base64
from datetime import date, timedelta
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import time
import unicodedata
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent

JADETALLY_CHANNEL_ID = "UCR_-P9I4Cyp5iDCltw7fk5w"
JADETALLY_HANDLE = "@JadeTally"

BLACKLIQUIDITY_CHANNEL_ID = "UCOAepnUB9kmEj75ofIrbgjg"
BLACKLIQUIDITY_HANDLE = "@blackliquidityth"

CHANNEL_PROFILES: dict[str, dict[str, Any]] = {
    "jadetally": {
        "channel_id": JADETALLY_CHANNEL_ID,
        "handle": JADETALLY_HANDLE,
        "display_name": "JadeTally",
        "refresh_token_env": "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW",
        "pkce_state_filename": "jadetally_pkce_pending.json",
        "provider_slug": "yt-jadetally",
        "default_ledger": "yt_jadetally_replies.json",
        "human_voice_social": False,
        "enforce_synthetic_media": False,
        "enforce_zero_links_codes": False,
    },
    "blackliquidity": {
        "channel_id": BLACKLIQUIDITY_CHANNEL_ID,
        "handle": BLACKLIQUIDITY_HANDLE,
        "display_name": "BLACK LIQUIDITY",
        "refresh_token_env": "YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW",
        "pkce_state_filename": "blackliquidity_pkce_pending.json",
        "provider_slug": "yt-blackliquidity",
        "default_ledger": "yt_blackliquidity_replies.json",
        "human_voice_social": True,
        "enforce_synthetic_media": True,
        "enforce_zero_links_codes": True,
    },
}

YT_DATA_API = "https://www.googleapis.com/youtube/v3"
YT_UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
YT_ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2"
YT_REPORTING_API = "https://youtubereporting.googleapis.com/v1"
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
DEFAULT_REDIRECT_URI = "http://localhost:8765/"

OAUTH_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/yt-analytics-monetary.readonly",
)

TITLE_MAX_CHARS = 100
DESCRIPTION_MAX_BYTES = 5000
TAGS_MAX_CHARS = 500
CHANNEL_DESCRIPTION_MAX_CHARS = 1000
THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024  # YouTube custom thumbnail limit = 2 MB
BANNER_MAX_BYTES = 6 * 1024 * 1024     # YouTube channelBanners.insert limit = 6 MB
WATERMARK_MAX_BYTES = 1 * 1024 * 1024  # YouTube watermarks.set limit = 1 MB
WATERMARK_REQUIRED_PX = (150, 150)
UPLOAD_CHUNK_BYTES = 16 * 1024 * 1024  # 16 MB multiple of 256 KB required by Google resumable API

# All 13 banned glyphs in `scripts/check-post-text.sh --mode social` (ALL_Rules_HumanVoice Rule 1)
BANNED_SOCIAL_CHARS: tuple[str, ...] = (
    "\u2014",  # — em dash
    "\u2013",  # – en dash
    "\u2026",  # … ellipsis
    "\u201c",  # “ left curly double quote
    "\u201d",  # ” right curly double quote
    "\u2018",  # ‘ left curly single quote
    "\u2019",  # ’ right curly single quote
    "\u00ab",  # « left guillemet
    "\u00bb",  # » right guillemet
    "\u00b7",  # · middle dot
    "\u2192",  # → rightwards arrow
    "\u2190",  # ← leftwards arrow
    "\u00d7",  # × multiplication sign
)

SOCIAL_CHAR_REPLACEMENTS: dict[str, str] = {
    "\u2014": "-",
    "\u2013": "-",
    "\u2026": "...",
    "\u201c": '"',
    "\u201d": '"',
    "\u2018": "'",
    "\u2019": "'",
    "\u00ab": "",
    "\u00bb": "",
    "\u00b7": "-",
    "\u2192": "-",
    "\u2190": "-",
    "\u00d7": "x",
}

# ALL_Rules_HumanVoice Rule 7 — zero links or partner codes in public titles/descriptions/captions/comments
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

_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(\b(?:access_token|refresh_token|client_secret|client_id|code|Bearer)\b[\s:=\"']+)([^\s\"'&,;}]+)"),
    re.compile(r"\bya29\.[A-Za-z0-9._-]+"),
    re.compile(r"\b1//[A-Za-z0-9._-]+"),
)


class YouTubeCLIError(RuntimeError):
    """Base error with guaranteed secret redaction."""


class ChannelMismatchError(YouTubeCLIError):
    """Raised when the active OAuth token does not belong to the locked YouTube channel."""


class MetadataValidationError(YouTubeCLIError):
    """Raised when title/description/tags violate YouTube limits or ALL_Rules_HumanVoice."""


def get_channel_profile(channel: str = "jadetally") -> dict[str, Any]:
    key = (channel or "jadetally").strip().lower()
    if key not in CHANNEL_PROFILES:
        raise YouTubeCLIError(f"Unknown channel {channel!r}; expected one of {sorted(CHANNEL_PROFILES)}")
    return CHANNEL_PROFILES[key]


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    if not text:
        return ""
    out = text
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    for pat in _REDACT_PATTERNS:
        if pat.groups >= 2:
            out = pat.sub(r"\1[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


# --------------------------------------------------------- Metadata Sanitizer


def _strip_hidden(text: str, *, allow_newlines: bool) -> str:
    cleaned: list[str] = []
    for ch in text:
        if allow_newlines and ch == "\n":
            cleaned.append(ch)
        elif ch in ("\r", "\t"):
            cleaned.append(" " if not allow_newlines else ch.replace("\r", ""))
        elif unicodedata.category(ch) in _HIDDEN_CATEGORIES:
            continue
        else:
            cleaned.append(ch)
    return "".join(cleaned)


def find_banned_social_chars(text: str) -> list[str]:
    """Return distinct banned social glyphs present in `text` (check-post-text.sh --mode social)."""
    if not text:
        return []
    return [ch for ch in BANNED_SOCIAL_CHARS if ch in text]


def strip_banned_social_chars(text: str) -> str:
    """Replace/strip all 13 banned social glyphs so `text` passes `check-post-text.sh --mode social`."""
    out = text or ""
    for bad, rep in SOCIAL_CHAR_REPLACEMENTS.items():
        if bad in out:
            out = out.replace(bad, rep)
    return out


def validate_zero_links_and_codes(text: str, *, field_name: str = "text") -> None:
    """Enforce ALL_Rules_HumanVoice Rule 7: zero URLs or partner codes in public metadata."""
    raw = text or ""
    for kind, rx in _RULE7_URL_PATTERNS:
        m = rx.search(raw)
        if m:
            raise MetadataValidationError(
                f"ALL_Rules_HumanVoice Rule 7 violation in {field_name}: public metadata must carry "
                f"zero links ({kind}: {m.group(0)!r})"
            )
    m_code = _RULE7_PARTNER_CODE_RE.search(raw)
    if m_code:
        raise MetadataValidationError(
            f"ALL_Rules_HumanVoice Rule 7 violation in {field_name}: public metadata must carry "
            f"zero partner codes ({m_code.group(0)!r})"
        )


_BL_CHANNEL_BIO_LINK_RE = re.compile(
    r"(?i)(?:https?://)?mooniex\.com/c/@blackliquidity/?(?=$|[\s,;:!?)}\]'\"\u0e00-\u0e7f])"
)


def validate_social_text_strict(
    text: str,
    *,
    field_name: str = "text",
    enforce_rule7: bool = True,
    allow_bl_channel_bio_link: bool = False,
) -> None:
    """Reject text containing any banned social glyph (`check-post-text.sh --mode social`) or Rule 7 link/code."""
    bad = find_banned_social_chars(text)
    if bad:
        rendered = ", ".join(f"{ch!r} (U+{ord(ch):04X})" for ch in bad)
        raise MetadataValidationError(
            f"ALL_Rules_HumanVoice Rule 1 violation in {field_name}: banned social character(s) {rendered}"
        )
    if enforce_rule7:
        check_target = _BL_CHANNEL_BIO_LINK_RE.sub("", text or "") if allow_bl_channel_bio_link else (text or "")
        validate_zero_links_and_codes(check_target, field_name=field_name)


def sanitize_youtube_title(
    raw: str,
    *,
    lang: str = "default",
    truncate: bool = False,
    channel: str = "jadetally",
) -> str:
    """Sanitize a YouTube title (<= 100 chars).

    - `jadetally` (default): `'->'` -> `'→'`, `'<-'` -> `'←'`, strip `'<'` & `'>'`, truncate with `'…'`.
    - `blackliquidity`: enforces Rule 7 zero-link/zero-code, NEVER converts `'->'` to `'→'`,
      strips/replaces all 13 banned social chars, strips `'<'` & `'>'`, truncates with `'...'`.
    """
    profile = get_channel_profile(channel)
    if profile["enforce_zero_links_codes"]:
        validate_zero_links_and_codes(raw or "", field_name=f"[{lang}] title")

    if profile["human_voice_social"]:
        s = strip_banned_social_chars(raw or "")
        s = s.replace("->", "-").replace("<-", "-")
    else:
        s = (raw or "").replace("->", "→").replace("<-", "←")

    s = s.replace("<", "").replace(">", "")
    s = _strip_hidden(s, allow_newlines=False)
    s = " ".join(s.split()).strip()
    if not s:
        raise MetadataValidationError(f"[{lang}] title is empty after sanitization")
    if len(s) > TITLE_MAX_CHARS:
        if not truncate:
            raise MetadataValidationError(
                f"[{lang}] title is {len(s)} chars (max {TITLE_MAX_CHARS}): {s!r}"
            )
        if profile["human_voice_social"]:
            cut = s[: TITLE_MAX_CHARS - 3].rstrip()
            s = cut + "..."
        else:
            cut = s[: TITLE_MAX_CHARS - 1].rstrip()
            s = cut + "…"
    return s


def sanitize_youtube_description(
    raw: str,
    *,
    lang: str = "default",
    channel: str = "jadetally",
) -> str:
    """Sanitize a YouTube description (<= 5000 UTF-8 bytes)."""
    profile = get_channel_profile(channel)
    if profile["enforce_zero_links_codes"]:
        validate_zero_links_and_codes(raw or "", field_name=f"[{lang}] description")

    s = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    if profile["human_voice_social"]:
        s = strip_banned_social_chars(s)
        s = s.replace("->", "-").replace("<-", "-")
    else:
        s = s.replace("->", "→").replace("<-", "←")
    s = s.replace("<", "").replace(">", "")
    s = _strip_hidden(s, allow_newlines=True).strip()
    encoded = s.encode("utf-8")
    if len(encoded) > DESCRIPTION_MAX_BYTES:
        raise MetadataValidationError(
            f"[{lang}] description is {len(encoded)} UTF-8 bytes (max {DESCRIPTION_MAX_BYTES})"
        )
    return s


def sanitize_youtube_tags(
    tags: list[str] | None,
    *,
    channel: str = "jadetally",
) -> list[str]:
    """Sanitize tags: strip `<` / `>`, deduplicate case-insensitively, keep total YouTube tag budget <= 500 chars."""
    if not tags:
        return []
    profile = get_channel_profile(channel)
    out: list[str] = []
    seen: set[str] = set()
    used_chars = 0
    for raw in tags:
        if profile["enforce_zero_links_codes"]:
            validate_zero_links_and_codes(raw or "", field_name="tag")
        if profile["human_voice_social"]:
            t = strip_banned_social_chars(raw or "").replace("->", "-").replace("<-", "-")
        else:
            t = (raw or "").replace("->", "→")
        t = t.replace("<", "").replace(">", "")
        t = " ".join(_strip_hidden(t, allow_newlines=False).split()).strip()
        if not t or t.casefold() in seen:
            continue
        # YouTube counts quotes around multi-word tags toward the 500-char ceiling
        cost = len(t) + (2 if " " in t else 0) + (1 if out else 0)
        if used_chars + cost > TAGS_MAX_CHARS:
            break
        seen.add(t.casefold())
        out.append(t)
        used_chars += cost
    return out


def prepare_localizations(
    raw_map: dict[str, dict[str, str]],
    *,
    default_lang: str = "th",
    default_title: str = "",
    default_description: str = "",
    truncate_titles: bool = False,
    channel: str = "jadetally",
) -> dict[str, dict[str, str]]:
    """Validate & sanitize a `{lang: {title, description}}` map for `videos.insert` / `videos.update`.

    YouTube Data API v3 requires `defaultLanguage` to also appear inside `localizations` whenever
    `localizations` is non-empty; this helper ensures `default_lang` is populated automatically.
    """
    if not isinstance(raw_map, dict):
        raise MetadataValidationError("localizations JSON must be an object mapping BCP-47 lang -> {title, description}")
    out: dict[str, dict[str, str]] = {}
    for lang, entry in raw_map.items():
        code = (lang or "").strip()
        if not code or not isinstance(entry, dict):
            raise MetadataValidationError(f"invalid localization entry for {lang!r}")
        title = sanitize_youtube_title(
            str(entry.get("title") or ""),
            lang=code,
            truncate=truncate_titles,
            channel=channel,
        )
        desc = sanitize_youtube_description(
            str(entry.get("description") or ""),
            lang=code,
            channel=channel,
        )
        out[code] = {"title": title, "description": desc}
    if out and default_lang and default_lang not in out and default_title:
        out[default_lang] = {
            "title": sanitize_youtube_title(
                default_title,
                lang=default_lang,
                truncate=truncate_titles,
                channel=channel,
            ),
            "description": sanitize_youtube_description(
                default_description,
                lang=default_lang,
                channel=channel,
            ),
        }
    return out


def _detect_image_mime(raw: bytes, *, label: str, png_only: bool = False) -> str:
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if not png_only and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    expected = "PNG" if png_only else "PNG or JPEG"
    raise MetadataValidationError(f"{label} must be {expected}")


def _read_png_dimensions(raw: bytes) -> tuple[int, int] | None:
    """Return `(width, height)` if a standard PNG IHDR chunk is present, else `None`."""
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
        width, height = struct.unpack(">II", raw[16:24])
        return int(width), int(height)
    return None


def _encode_multipart_related(metadata: dict[str, Any], media_bytes: bytes, media_mime: str) -> tuple[bytes, str]:
    boundary = "yt_mooniex_" + secrets.token_hex(12)
    meta_json = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    parts = [
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("ascii"),
        meta_json,
        f"\r\n--{boundary}\r\nContent-Type: {media_mime}\r\n\r\n".encode("ascii"),
        media_bytes,
        f"\r\n--{boundary}--\r\n".encode("ascii"),
    ]
    return b"".join(parts), f"multipart/related; boundary={boundary}"


# --------------------------------------------------------- Credentials & HTTP


def _require_client_credentials(env: dict[str, str] | None = None) -> tuple[str, str]:
    e = os.environ if env is None else env
    cid = (e.get("YOUTUBE_JADETALLY_CLIENT_ID_RW") or e.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    csec = (e.get("YOUTUBE_JADETALLY_CLIENT_SECRET_RW") or e.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
    if not cid or not csec:
        raise YouTubeCLIError(
            "Missing OAuth client credentials in environment. Run under Infisical:\n"
            "  python3 tools/infisical_setup.py run Agents-Core prod -- python3 tools/yt_jadetally.py ...\n"
            "(Expected YOUTUBE_JADETALLY_CLIENT_ID_RW & YOUTUBE_JADETALLY_CLIENT_SECRET_RW)"
        )
    return cid, csec


def _require_refresh_token(
    env: dict[str, str] | None = None,
    *,
    channel: str = "jadetally",
    token_env_name: str | None = None,
) -> str:
    e = os.environ if env is None else env
    secret_name = token_env_name or get_channel_profile(channel)["refresh_token_env"]
    rt = (e.get(secret_name) or "").strip()
    if not rt:
        raise YouTubeCLIError(
            f"Missing {secret_name} in environment. Complete 1-time OAuth grant first "
            f"(`python3 scripts/youtube-jadetally-auth.py --channel {channel}`)."
        )
    return rt


class YouTubeClient:
    """Thin stdlib client for YouTube Data API v3, Analytics API v2, and Reporting API v1."""

    def __init__(
        self,
        *,
        expected_channel_id: str | None = None,
        channel: str = "jadetally",
        env: dict[str, str] | None = None,
    ) -> None:
        profile = get_channel_profile(channel)
        self.channel = channel.strip().lower()
        self.profile = profile
        locked_id = str(profile["channel_id"])
        if expected_channel_id is None:
            self.expected_channel_id = locked_id
        else:
            if self.channel != "jadetally" and expected_channel_id != locked_id:
                raise ChannelMismatchError(
                    f"HARD CHANNEL LOCK REFUSED: --channel {self.channel} is locked to {locked_id} "
                    f"({profile['handle']}), cannot override with {expected_channel_id!r}."
                )
            self.expected_channel_id = expected_channel_id
        self.expected_handle = str(profile["handle"])
        self.refresh_token_env = str(profile["refresh_token_env"])
        self._env = os.environ if env is None else env
        self._cached_access_token: str | None = None
        self._token_expires_mono: float = 0.0
        self._verified_channel: dict[str, Any] | None = None

    def access_token(self) -> str:
        if self._cached_access_token and time.monotonic() < self._token_expires_mono:
            return self._cached_access_token
        cid, csec = _require_client_credentials(self._env)
        rt = _require_refresh_token(self._env, channel=self.channel, token_env_name=self.refresh_token_env)
        data = urllib.parse.urlencode(
            {
                "client_id": cid,
                "client_secret": csec,
                "refresh_token": rt,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            GOOGLE_TOKEN_URL,
            data=data,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                tok = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            raise YouTubeCLIError(
                f"OAuth token refresh failed (HTTP {exc.code}): "
                f"{redact_secrets(raw[:300], (cid, csec, rt))}"
            ) from None
        token = str(tok.get("access_token") or "").strip()
        if not token:
            raise YouTubeCLIError("OAuth token refresh returned no access_token")
        ttl = int(tok.get("expires_in") or 3600)
        self._cached_access_token = token
        self._token_expires_mono = time.monotonic() + max(60, ttl - 120)
        return token

    def request_json(
        self,
        method: str,
        base_url: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        raw_bytes: bytes | None = None,
        content_type: str = "application/json; charset=utf-8",
        extra_headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        token = self.access_token()
        url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean_params:
                url += "?" + urllib.parse.urlencode(clean_params)
        payload: bytes | None = None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = content_type
        elif raw_bytes is not None:
            payload = raw_bytes
            headers["Content-Type"] = content_type
            headers["Content-Length"] = str(len(raw_bytes))
        if extra_headers:
            headers.update(extra_headers)

        req = urllib.request.Request(url, data=payload, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", "replace")
            raise YouTubeCLIError(
                f"YouTube API {method} {path} failed (HTTP {exc.code}): "
                f"{redact_secrets(err_body[:400], (token,))}"
            ) from None

    def verify_channel_lock(self) -> dict[str, Any]:
        """Verify the authenticated channel strictly matches `self.expected_channel_id`."""
        if self._verified_channel is not None:
            return self._verified_channel
        res = self.request_json(
            "GET",
            YT_DATA_API,
            "channels",
            params={"part": "snippet,statistics", "mine": "true"},
        )
        items = res.get("items") or []
        if not items:
            raise ChannelMismatchError("OAuth token returned 0 YouTube channels (mine=true)")
        found = [
            {
                "id": str(it.get("id") or ""),
                "title": str((it.get("snippet") or {}).get("title") or ""),
                "customUrl": str((it.get("snippet") or {}).get("customUrl") or ""),
                "statistics": it.get("statistics") or {},
            }
            for it in items
        ]
        matches = [c for c in found if c["id"] == self.expected_channel_id]
        if len(found) != 1 or not matches:
            raise ChannelMismatchError(
                f"HARD CHANNEL LOCK REFUSED: expected {self.expected_channel_id} ({self.expected_handle}), "
                f"but OAuth token acts as {found!r}. Refusing to mutate."
            )
        self._verified_channel = matches[0]
        return matches[0]

    def _fetch_current_branding_settings(self) -> dict[str, Any]:
        """Read `channels?part=brandingSettings&mine=true` and verify channel ID lock."""
        self.verify_channel_lock()
        res = self.request_json(
            "GET",
            YT_DATA_API,
            "channels",
            params={"part": "brandingSettings", "mine": "true"},
        )
        items = res.get("items") or []
        if not items:
            raise ChannelMismatchError("channels?part=brandingSettings&mine=true returned 0 items")
        ch = items[0]
        got_id = str(ch.get("id") or "")
        if got_id != self.expected_channel_id:
            raise ChannelMismatchError(
                f"HARD CHANNEL LOCK REFUSED on brandingSettings: expected {self.expected_channel_id}, got {got_id!r}"
            )
        return dict(ch.get("brandingSettings") or {})

    def set_banner(self, banner_path: Path) -> dict[str, Any]:
        """Upload channel banner via `channelBanners/insert` and bind via `PUT channels?part=brandingSettings`."""
        self.verify_channel_lock()
        if not banner_path.is_file():
            raise YouTubeCLIError(f"Banner file not found: {banner_path}")
        raw = banner_path.read_bytes()
        if not raw:
            raise MetadataValidationError(f"Banner file is empty: {banner_path}")
        if len(raw) > BANNER_MAX_BYTES:
            raise MetadataValidationError(
                f"Banner {banner_path.name} is {len(raw)} bytes (YouTube max is 6 MB)"
            )
        mime = _detect_image_mime(raw, label="Channel banner", png_only=False)

        branding = self._fetch_current_branding_settings()
        existing_channel_cfg = dict(branding.get("channel") or {})

        uploaded = self.request_json(
            "POST",
            YT_UPLOAD_API,
            "channelBanners/insert",
            raw_bytes=raw,
            content_type=mime,
            timeout=120.0,
        )
        banner_url = str(uploaded.get("url") or "").strip()
        if not banner_url:
            raise YouTubeCLIError(f"channelBanners/insert succeeded without returning `url`: {uploaded!r}")

        new_branding: dict[str, Any] = {"image": {"bannerExternalUrl": banner_url}}
        if existing_channel_cfg:
            new_branding["channel"] = existing_channel_cfg

        updated = self.request_json(
            "PUT",
            YT_DATA_API,
            "channels",
            params={"part": "brandingSettings"},
            body={
                "id": self.expected_channel_id,
                "brandingSettings": new_branding,
            },
        )
        return {
            "ok": True,
            "channel": self.channel,
            "channel_id": self.expected_channel_id,
            "banner_external_url": banner_url,
            "preserved_channel_fields": sorted(existing_channel_cfg.keys()),
            "updated": updated,
        }

    def update_channel_branding(
        self,
        *,
        description: str,
        keywords: str | None = None,
    ) -> dict[str, Any]:
        """Update `brandingSettings.channel.description` (and optional `keywords`) preserving existing fields."""
        clean_desc = (description or "").replace("\r\n", "\n").replace("\r", "\n")
        clean_desc = _strip_hidden(clean_desc, allow_newlines=True).strip()
        if "<" in clean_desc or ">" in clean_desc:
            raise MetadataValidationError("Channel description cannot contain '<' or '>'")
        if len(clean_desc) > CHANNEL_DESCRIPTION_MAX_CHARS:
            raise MetadataValidationError(
                f"Channel description is {len(clean_desc)} chars (YouTube max {CHANNEL_DESCRIPTION_MAX_CHARS})"
            )
        if self.profile["human_voice_social"]:
            validate_social_text_strict(
                clean_desc,
                field_name="channel description",
                enforce_rule7=bool(self.profile["enforce_zero_links_codes"]),
                allow_bl_channel_bio_link=(self.channel == "blackliquidity"),
            )

        clean_kw: str | None = None
        if keywords is not None:
            clean_kw = " ".join(_strip_hidden(keywords, allow_newlines=False).split()).strip()
            if "<" in clean_kw or ">" in clean_kw:
                raise MetadataValidationError("Channel keywords cannot contain '<' or '>'")
            if self.profile["human_voice_social"]:
                validate_social_text_strict(
                    clean_kw,
                    field_name="channel keywords",
                    enforce_rule7=bool(self.profile["enforce_zero_links_codes"]),
                )

        branding = self._fetch_current_branding_settings()
        channel_cfg = dict(branding.get("channel") or {})
        channel_cfg["description"] = clean_desc
        if clean_kw is not None:
            channel_cfg["keywords"] = clean_kw

        updated = self.request_json(
            "PUT",
            YT_DATA_API,
            "channels",
            params={"part": "brandingSettings"},
            body={
                "id": self.expected_channel_id,
                "brandingSettings": {"channel": channel_cfg},
            },
        )
        return {
            "ok": True,
            "channel": self.channel,
            "channel_id": self.expected_channel_id,
            "description": clean_desc,
            "keywords": channel_cfg.get("keywords"),
            "preserved_channel_fields": sorted(channel_cfg.keys()),
            "updated": updated,
        }

    def set_watermark(
        self,
        watermark_path: Path,
        *,
        timing_type: str = "fromStart",
        offset_ms: int = 0,
        duration_ms: int | None = None,
    ) -> dict[str, Any]:
        """Upload 150x150 PNG channel watermark via `POST upload/youtube/v3/watermarks/set?channelId=<id>`."""
        self.verify_channel_lock()
        if not watermark_path.is_file():
            raise YouTubeCLIError(f"Watermark file not found: {watermark_path}")
        raw = watermark_path.read_bytes()
        if not raw:
            raise MetadataValidationError(f"Watermark file is empty: {watermark_path}")
        if len(raw) > WATERMARK_MAX_BYTES:
            raise MetadataValidationError(
                f"Watermark {watermark_path.name} is {len(raw)} bytes (YouTube max is 1 MB)"
            )
        mime = _detect_image_mime(raw, label="Watermark image", png_only=True)
        dims = _read_png_dimensions(raw)
        if dims is not None and dims != WATERMARK_REQUIRED_PX:
            raise MetadataValidationError(
                f"Watermark PNG must be {WATERMARK_REQUIRED_PX[0]}x{WATERMARK_REQUIRED_PX[1]} px, got {dims[0]}x{dims[1]} px"
            )

        timing_map = {
            "fromStart": "offsetFromStart",
            "offsetFromStart": "offsetFromStart",
            "fromEnd": "offsetFromEnd",
            "offsetFromEnd": "offsetFromEnd",
        }
        if timing_type not in timing_map:
            raise MetadataValidationError(
                f"Invalid --timing-type {timing_type!r}; expected one of {sorted(timing_map)}"
            )
        if offset_ms < 0:
            raise MetadataValidationError("--offset-ms must be >= 0")

        api_timing = timing_map[timing_type]
        timing_obj: dict[str, Any] = {
            "type": api_timing,
            "offsetMs": int(offset_ms),
        }
        if duration_ms is not None and duration_ms > 0:
            timing_obj["durationMs"] = int(duration_ms)

        branding_meta = {
            "timing": timing_obj,
            "position": {"type": "corner", "cornerPosition": "bottomRight"},
        }
        multipart_bytes, multipart_ct = _encode_multipart_related(branding_meta, raw, mime)
        self.request_json(
            "POST",
            YT_UPLOAD_API,
            "watermarks/set",
            params={"channelId": self.expected_channel_id, "uploadType": "multipart"},
            raw_bytes=multipart_bytes,
            content_type=multipart_ct,
            timeout=120.0,
        )
        return {
            "ok": True,
            "channel": self.channel,
            "channel_id": self.expected_channel_id,
            "watermark": str(watermark_path),
            "dimensions_px": list(dims) if dims else None,
            "timing_type": api_timing,
            "offset_ms": int(offset_ms),
        }

    def resumable_upload_video(
        self,
        video_path: Path,
        metadata: dict[str, Any],
        *,
        parts: str = "snippet,status,localizations",
        chunk_size: int = UPLOAD_CHUNK_BYTES,
    ) -> dict[str, Any]:
        """Upload `video_path` using YouTube's chunked resumable upload protocol."""
        self.verify_channel_lock()
        if self.profile["enforce_synthetic_media"]:
            syn = bool((metadata.get("status") or {}).get("containsSyntheticMedia"))
            if not syn:
                raise MetadataValidationError(
                    "BLACK LIQUIDITY uploads require status.containsSyntheticMedia=True"
                )
        if not video_path.is_file():
            raise YouTubeCLIError(f"Video file not found: {video_path}")
        total_bytes = video_path.stat().st_size
        if total_bytes <= 0:
            raise YouTubeCLIError(f"Video file is empty: {video_path}")

        mime = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
        token = self.access_token()
        init_url = (
            f"{YT_UPLOAD_API}/videos?"
            + urllib.parse.urlencode({"uploadType": "resumable", "part": parts})
        )
        meta_bytes = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
        init_req = urllib.request.Request(
            init_url,
            data=meta_bytes,
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
                "X-Upload-Content-Length": str(total_bytes),
                "X-Upload-Content-Type": mime,
            },
        )
        try:
            with urllib.request.urlopen(init_req, timeout=60) as resp:
                session_uri = resp.headers.get("Location")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", "replace")
            raise YouTubeCLIError(
                f"Failed to start resumable upload (HTTP {exc.code}): "
                f"{redact_secrets(err_body[:400], (token,))}"
            ) from None
        if not session_uri:
            raise YouTubeCLIError("YouTube resumable upload init returned no Location header")

        offset = 0
        with video_path.open("rb") as fh:
            while offset < total_bytes:
                fh.seek(offset)
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                end_byte = offset + len(chunk) - 1
                put_req = urllib.request.Request(
                    session_uri,
                    data=chunk,
                    method="PUT",
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Type": mime,
                        "Content-Range": f"bytes {offset}-{end_byte}/{total_bytes}",
                    },
                )
                try:
                    with urllib.request.urlopen(put_req, timeout=300) as resp:
                        raw = resp.read().decode("utf-8")
                        return json.loads(raw) if raw.strip() else {}
                except urllib.error.HTTPError as exc:
                    if exc.code == 308:
                        range_hdr = exc.headers.get("Range") if exc.headers else None
                        if range_hdr and "-" in range_hdr:
                            offset = int(range_hdr.rsplit("-", 1)[1]) + 1
                        else:
                            offset = end_byte + 1
                        continue
                    err_body = exc.read().decode("utf-8", "replace")
                    raise YouTubeCLIError(
                        f"Chunk upload failed at byte {offset}/{total_bytes} (HTTP {exc.code}): "
                        f"{redact_secrets(err_body[:400], (token,))}"
                    ) from None
        raise YouTubeCLIError("Resumable upload loop ended without final 200/201 response")

    def set_thumbnail(self, video_id: str, image_path: Path) -> dict[str, Any]:
        self.verify_channel_lock()
        if not image_path.is_file():
            raise YouTubeCLIError(f"Thumbnail file not found: {image_path}")
        raw = image_path.read_bytes()
        if len(raw) > THUMBNAIL_MAX_BYTES:
            raise MetadataValidationError(
                f"Primary thumbnail {image_path.name} is {len(raw)} bytes (YouTube max is 2 MB)"
            )
        mime = _detect_image_mime(raw, label="Primary thumbnail", png_only=False)
        return self.request_json(
            "POST",
            YT_UPLOAD_API,
            "thumbnails/set",
            params={"videoId": video_id, "uploadType": "media"},
            raw_bytes=raw,
            content_type=mime,
            timeout=120.0,
        )

    def add_to_playlist(self, video_id: str, playlist_id: str) -> dict[str, Any]:
        self.verify_channel_lock()
        body = {
            "snippet": {
                "playlistId": playlist_id.strip(),
                "resourceId": {"kind": "youtube#video", "videoId": video_id.strip()},
            }
        }
        return self.request_json("POST", YT_DATA_API, "playlistItems", params={"part": "snippet"}, body=body)

    def update_localizations(
        self,
        video_id: str,
        localizations: dict[str, dict[str, str]],
        *,
        default_lang: str = "th",
        truncate_titles: bool = False,
        contains_synthetic_media: bool | None = None,
    ) -> dict[str, Any]:
        """Merge & update localized titles/descriptions on an existing video in 1 call."""
        if self.profile["enforce_synthetic_media"] and contains_synthetic_media is False:
            raise MetadataValidationError(
                "BLACK LIQUIDITY videos require status.containsSyntheticMedia=True"
            )
        self.verify_channel_lock()
        got = self.request_json(
            "GET",
            YT_DATA_API,
            "videos",
            params={"part": "snippet,status,localizations", "id": video_id},
        )
        items = got.get("items") or []
        if not items:
            raise YouTubeCLIError(f"Video not found: {video_id}")
        cur = items[0]
        snippet = dict(cur.get("snippet") or {})
        d_lang = snippet.get("defaultLanguage") or default_lang
        snippet["defaultLanguage"] = d_lang
        clean_locs = prepare_localizations(
            localizations,
            default_lang=d_lang,
            default_title=str(snippet.get("title") or ""),
            default_description=str(snippet.get("description") or ""),
            truncate_titles=truncate_titles,
            channel=self.channel,
        )
        existing_locs = dict(cur.get("localizations") or {})
        existing_locs.update(clean_locs)

        # Keep primary snippet title/description aligned if defaultLanguage was passed in localizations
        if d_lang in clean_locs:
            snippet["title"] = clean_locs[d_lang]["title"]
            snippet["description"] = clean_locs[d_lang]["description"]

        parts = ["snippet", "localizations"]
        body: dict[str, Any] = {
            "id": video_id,
            "snippet": {
                "title": snippet["title"],
                "description": snippet.get("description", ""),
                "categoryId": snippet.get("categoryId", "24"),
                "defaultLanguage": d_lang,
                **({"tags": snippet["tags"]} if snippet.get("tags") else {}),
                **({"defaultAudioLanguage": snippet["defaultAudioLanguage"]} if snippet.get("defaultAudioLanguage") else {}),
            },
            "localizations": existing_locs,
        }
        effective_syn = True if self.profile["enforce_synthetic_media"] else contains_synthetic_media
        if effective_syn is not None:
            st = dict(cur.get("status") or {})
            body["status"] = {
                "privacyStatus": st.get("privacyStatus", "unlisted"),
                "selfDeclaredMadeForKids": bool(st.get("selfDeclaredMadeForKids", False)),
                "containsSyntheticMedia": bool(effective_syn),
            }
            parts.append("status")

        return self.request_json(
            "PUT",
            YT_DATA_API,
            "videos",
            params={"part": ",".join(parts)},
            body=body,
        )

    def list_comments(
        self,
        video_id: str,
        *,
        unanswered_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        ch = self.verify_channel_lock()
        owner_id = ch["id"]
        threads: list[dict[str, Any]] = []
        page_token: str | None = None

        while len(threads) < limit:
            batch_size = min(100, limit - len(threads))
            res = self.request_json(
                "GET",
                YT_DATA_API,
                "commentThreads",
                params={
                    "part": "snippet,replies",
                    "videoId": video_id,
                    "maxResults": str(batch_size),
                    "order": "time",
                    "textFormat": "plainText",
                    "pageToken": page_token or "",
                },
            )
            for item in res.get("items") or []:
                top = ((item.get("snippet") or {}).get("topLevelComment") or {})
                top_snip = top.get("snippet") or {}
                author_ch = ((top_snip.get("authorChannelId") or {}).get("value") or "")
                replies_raw = ((item.get("replies") or {}).get("comments") or [])
                owner_replied = any(
                    (((r.get("snippet") or {}).get("authorChannelId") or {}).get("value") == owner_id)
                    for r in replies_raw
                )
                if unanswered_only and (owner_replied or author_ch == owner_id):
                    continue
                threads.append(
                    {
                        "comment_id": top.get("id"),
                        "author": top_snip.get("authorDisplayName"),
                        "author_channel_id": author_ch,
                        "text": top_snip.get("textDisplay"),
                        "likes": top_snip.get("likeCount", 0),
                        "published_at": top_snip.get("publishedAt"),
                        "reply_count": (item.get("snippet") or {}).get("totalReplyCount", 0),
                        "owner_replied": owner_replied,
                    }
                )
                if len(threads) >= limit:
                    break
            page_token = res.get("nextPageToken")
            if not page_token:
                break
        return threads

    def reply_comment(self, parent_comment_id: str, text: str) -> dict[str, Any]:
        self.verify_channel_lock()
        clean = _strip_hidden(text, allow_newlines=True).strip()
        if not clean:
            raise MetadataValidationError("Reply text is empty")
        if self.profile["human_voice_social"]:
            validate_social_text_strict(
                clean,
                field_name="comment reply",
                enforce_rule7=bool(self.profile["enforce_zero_links_codes"]),
            )
        parent = parent_comment_id.strip().split(".", 1)[0]
        return self.request_json(
            "POST",
            YT_DATA_API,
            "comments",
            params={"part": "snippet"},
            body={"snippet": {"parentId": parent, "textOriginal": clean}},
        )

    def query_analytics(
        self,
        *,
        start_date: str,
        end_date: str,
        metrics: str,
        dimensions: str = "",
        filters: str = "",
        sort: str = "",
        max_results: int | None = None,
    ) -> list[dict[str, Any]]:
        self.verify_channel_lock()
        res = self.request_json(
            "GET",
            YT_ANALYTICS_API,
            "reports",
            params={
                "ids": "channel==MINE",
                "startDate": start_date,
                "endDate": end_date,
                "metrics": metrics,
                "dimensions": dimensions,
                "filters": filters,
                "sort": sort,
                "maxResults": str(max_results) if max_results else "",
            },
        )
        headers = [str(h.get("name") or f"col_{i}") for i, h in enumerate(res.get("columnHeaders") or [])]
        return [dict(zip(headers, row)) for row in (res.get("rows") or [])]

    def ensure_reach_reporting_job(self) -> dict[str, Any]:
        """Ensure YouTube Reporting API bulk job `channel_reach_basic_a1` exists for Impressions & CTR."""
        self.verify_channel_lock()
        jobs = (self.request_json("GET", YT_REPORTING_API, "jobs").get("jobs") or [])
        for j in jobs:
            if j.get("reportTypeId") == "channel_reach_basic_a1":
                return {"status": "existing", "job": j}
        created = self.request_json(
            "POST",
            YT_REPORTING_API,
            "jobs",
            body={
                "reportTypeId": "channel_reach_basic_a1",
                "name": f"{self.profile['display_name']} Reach & CTR",
            },
        )
        return {"status": "created", "job": created}


# --------------------------------------------------------- PKCE OAuth Helper


def _pkce_state_path(channel: str = "jadetally") -> Path:
    profile = get_channel_profile(channel)
    base = ROOT / "state" / "yt-oauth"
    base.mkdir(parents=True, exist_ok=True)
    return base / str(profile["pkce_state_filename"])


def build_pkce_auth_url(
    *,
    channel: str = "jadetally",
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    state_file: Path | None = None,
    env: dict[str, str] | None = None,
) -> str:
    cid, _ = _require_client_credentials(env)
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(20)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    sp = state_file or _pkce_state_path(channel)
    sp.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"verifier": verifier, "state": state, "redirect_uri": redirect_uri, "channel": channel}, f)
    return GOOGLE_AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": cid,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(OAUTH_SCOPES),
            "access_type": "offline",
            "prompt": "select_account consent" if channel == "blackliquidity" else "consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )


def exchange_pkce_and_store_infisical(
    redirect_url_file: Path,
    *,
    channel: str = "jadetally",
    expected_channel_id: str | None = None,
    infisical_project: str = "Agents-Core",
    infisical_env: str = "prod",
    store_infisical: bool = True,
    state_file: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Exchange single-use PKCE redirect URL file for refresh token, verify channel ID, pipe straight to Infisical."""
    profile = get_channel_profile(channel)
    locked_id = expected_channel_id or str(profile["channel_id"])
    if channel != "jadetally" and locked_id != str(profile["channel_id"]):
        raise ChannelMismatchError(
            f"HARD CHANNEL LOCK REFUSED: --channel {channel} is locked to {profile['channel_id']}, got {locked_id!r}"
        )

    if not redirect_url_file.is_file():
        raise YouTubeCLIError(f"Redirect URL file not found: {redirect_url_file}")
    pasted = redirect_url_file.read_text(encoding="utf-8").strip()
    redirect_url_file.unlink(missing_ok=True)  # burn single-use code file immediately

    sp = state_file or _pkce_state_path(channel)
    if not sp.is_file():
        raise YouTubeCLIError("No pending PKCE session found; run `auth-url` first")
    pend = json.loads(sp.read_text(encoding="utf-8"))

    q = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)
    if q.get("state", [""])[0] != pend.get("state"):
        raise YouTubeCLIError("OAuth state mismatch; run `auth-url` again and authorize that link")
    code = q.get("code", [""])[0]
    if not code:
        raise YouTubeCLIError("Redirect URL contained no authorization `code` parameter")

    cid, csec = _require_client_credentials(env)
    form = urllib.parse.urlencode(
        {
            "client_id": cid,
            "client_secret": csec,
            "code": code,
            "code_verifier": pend["verifier"],
            "redirect_uri": pend.get("redirect_uri", DEFAULT_REDIRECT_URI),
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        GOOGLE_TOKEN_URL,
        data=form,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            tok = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        raise YouTubeCLIError(
            f"OAuth code exchange failed (HTTP {exc.code}): {redact_secrets(raw[:300], (cid, csec, code))}"
        ) from None

    rt = str(tok.get("refresh_token") or "").strip()
    if not rt:
        raise YouTubeCLIError("Google returned no refresh_token; re-run `auth-url` and accept consent")
    sp.unlink(missing_ok=True)

    token_secret_name = str(profile["refresh_token_env"])
    verify_env = dict(os.environ if env is None else env)
    verify_env[token_secret_name] = rt
    yt = YouTubeClient(expected_channel_id=locked_id, channel=channel, env=verify_env)
    channel_info = yt.verify_channel_lock()

    stored_line = ""
    if store_infisical:
        rotate_by = (date.today() + timedelta(days=365)).isoformat()
        put_cmd = [
            sys.executable,
            str(ROOT / "tools" / "infisical_setup.py"),
            "put",
            infisical_project,
            infisical_env,
            token_secret_name,
            "--stdin",
            "--comment",
            f"YouTube OAuth refresh token locked to {profile['handle']} ({locked_id})",
            "--meta",
            f"provider_name={profile['provider_slug']}-prod-rw-exp{rotate_by}",
            "--meta",
            "console_url=https://console.cloud.google.com/apis/credentials",
            "--meta",
            "scope=youtube.upload+youtube.force-ssl+yt-analytics.readonly",
            "--meta",
            "expires=none-offered",
            "--meta",
            "owner=cto",
        ]
        cp = subprocess.run(
            put_cmd,
            input=rt + "\n",
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if cp.returncode != 0:
            raise YouTubeCLIError(
                f"Failed to store refresh token in Infisical (rc={cp.returncode}): "
                f"{redact_secrets((cp.stderr or cp.stdout)[:300], (rt,))}"
            )
        stored_line = (cp.stdout or "").strip()

    return {
        "ok": True,
        "channel_key": channel,
        "token_secret_name": token_secret_name,
        "channel": channel_info,
        "infisical": stored_line or "skipped (--no-store-infisical)",
    }


# --------------------------------------------------------- CLI Entrypoint


def build_video_insert_metadata(
    *,
    title: str,
    description: str,
    tags: list[str] | None = None,
    category_id: str = "24",
    default_lang: str = "th",
    privacy: str = "unlisted",
    publish_at: str | None = None,
    made_for_kids: bool = False,
    contains_synthetic_media: bool = True,
    localizations_raw: dict[str, dict[str, str]] | None = None,
    truncate_titles: bool = False,
    channel: str = "jadetally",
) -> dict[str, Any]:
    """Build & validate the complete `videos.insert` JSON resource."""
    profile = get_channel_profile(channel)
    if profile["enforce_synthetic_media"] and not contains_synthetic_media:
        raise MetadataValidationError(
            "BLACK LIQUIDITY uploads require status.containsSyntheticMedia=True (ALL_Rules_HumanVoice Rule 4)"
        )
    effective_synthetic = True if profile["enforce_synthetic_media"] else bool(contains_synthetic_media)

    clean_title = sanitize_youtube_title(
        title,
        lang=default_lang,
        truncate=truncate_titles,
        channel=channel,
    )
    clean_desc = sanitize_youtube_description(
        description,
        lang=default_lang,
        channel=channel,
    )
    clean_tags = sanitize_youtube_tags(tags, channel=channel)

    if privacy not in ("private", "unlisted", "public"):
        raise MetadataValidationError(f"Invalid privacyStatus: {privacy!r}")
    if publish_at and privacy != "private":
        raise MetadataValidationError("YouTube requires --privacy private when --publish-at is set")

    status: dict[str, Any] = {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": bool(made_for_kids),
        "containsSyntheticMedia": effective_synthetic,
    }
    if publish_at:
        status["publishAt"] = publish_at.strip()

    snippet: dict[str, Any] = {
        "title": clean_title,
        "description": clean_desc,
        "categoryId": category_id,
        "defaultLanguage": default_lang,
        "defaultAudioLanguage": default_lang,
    }
    if clean_tags:
        snippet["tags"] = clean_tags

    body: dict[str, Any] = {"snippet": snippet, "status": status}
    if localizations_raw:
        body["localizations"] = prepare_localizations(
            localizations_raw,
            default_lang=default_lang,
            default_title=clean_title,
            default_description=clean_desc,
            truncate_titles=truncate_titles,
            channel=channel,
        )
    return body


def _parser() -> argparse.ArgumentParser:
    channel_choices = tuple(CHANNEL_PROFILES.keys())
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--channel",
        choices=channel_choices,
        default=argparse.SUPPRESS,
        help="Target channel profile (`jadetally` default, or `blackliquidity`)",
    )
    sub_common.add_argument(
        "--channel-id",
        default=argparse.SUPPRESS,
        help="Locked channel ID override (`jadetally` only)",
    )

    p = argparse.ArgumentParser(
        prog="tools/yt_jadetally.py",
        description="Hybrid YouTube API CLI for MoonieX channels (`jadetally`, `blackliquidity`)",
    )
    p.add_argument(
        "--channel",
        choices=channel_choices,
        default="jadetally",
        help="Target channel profile (default: jadetally)",
    )
    p.add_argument(
        "--channel-id",
        default=None,
        help=f"Locked channel ID (default: profile channel ID, {JADETALLY_CHANNEL_ID} for jadetally)",
    )
    sub = p.add_subparsers(dest="verb", required=True)

    au = sub.add_parser("auth-url", parents=[sub_common], help="Print PKCE OAuth consent URL")
    au.add_argument("--redirect-uri", default=DEFAULT_REDIRECT_URI)

    ae = sub.add_parser(
        "auth-exchange",
        parents=[sub_common],
        help="Exchange redirect URL file & store refresh token straight into Infisical",
    )
    ae.add_argument("--redirect-url-file", type=Path, required=True, help="File containing localhost redirect URL (unlinked immediately)")
    ae.add_argument("--project", default="Agents-Core")
    ae.add_argument("--env", default="prod")
    ae.add_argument("--no-store-infisical", action="store_true")

    sub.add_parser("whoami", parents=[sub_common], help="Verify OAuth token & print locked channel summary JSON")

    up = sub.add_parser(
        "upload",
        parents=[sub_common],
        help="Resumable MP4 upload + cover + localizations + synthetic flag + playlist",
    )
    up.add_argument("--video", type=Path, required=True, help="Path to MP4 video file")
    up.add_argument("--title", help="Primary title (or pass --spec-json)")
    up.add_argument("--description-file", type=Path, help="UTF-8 primary description file")
    up.add_argument("--spec-json", type=Path, help="Single JSON file holding {title, description, tags, localizations, ...}")
    up.add_argument("--localizations-json", type=Path, help="JSON mapping {en: {title, description}, vi: ..., zh-TW: ..., zh-CN: ..., es: ...}")
    up.add_argument("--tag", action="append", default=[], help="Repeatable tag")
    up.add_argument("--category-id", default="24", help="YouTube categoryId (default: 24 Entertainment)")
    up.add_argument("--default-lang", default="th")
    up.add_argument("--privacy", choices=("private", "unlisted", "public"), default="unlisted")
    up.add_argument("--publish-at", help="ISO-8601 schedule timestamp (requires --privacy private)")
    up.add_argument("--no-synthetic-media", action="store_true", help="Set containsSyntheticMedia=false (refused for blackliquidity)")
    up.add_argument("--truncate-titles", action="store_true", help="Trim titles >100 chars cleanly")
    up.add_argument("--thumbnail", type=Path, help="Optional primary thumbnail PNG/JPG (<= 2 MB)")
    up.add_argument("--playlist-id", help="Optional series playlist ID (PL...)")
    up.add_argument("--dry-run", action="store_true", help="Validate & print sanitized API payload without uploading")

    sb = sub.add_parser(
        "set-banner",
        parents=[sub_common],
        help="Upload channel banner (`channelBanners/insert`) and update `brandingSettings.image.bannerExternalUrl`",
    )
    sb.add_argument("--file", type=Path, required=True, help="Banner PNG/JPG file (<= 6 MB, recommended 2048x1152)")
    sb.add_argument("--dry-run", action="store_true", help="Validate banner file without calling live YouTube API")

    uc = sub.add_parser(
        "update-channel",
        parents=[sub_common],
        help="Update `brandingSettings.channel.description` (and optional `keywords`) preserving existing fields",
    )
    uc.add_argument("--description", help="Channel About description string (<= 1000 chars)")
    uc.add_argument("--description-file", type=Path, help="Optional UTF-8 file holding channel About description")
    uc.add_argument("--keywords", default=None, help="Optional space-separated/quoted channel keywords")
    uc.add_argument("--dry-run", action="store_true", help="Validate channel description/keywords without calling API")

    sw = sub.add_parser(
        "set-watermark",
        parents=[sub_common],
        help="Upload 150x150 PNG channel watermark (`watermarks/set`)",
    )
    sw.add_argument("--file", type=Path, required=True, help="150x150 PNG watermark file (<= 1 MB)")
    sw.add_argument(
        "--timing-type",
        choices=("fromStart", "fromEnd", "offsetFromStart", "offsetFromEnd"),
        default="fromStart",
    )
    sw.add_argument("--offset-ms", type=int, default=0)
    sw.add_argument("--duration-ms", type=int, default=None)
    sw.add_argument("--dry-run", action="store_true", help="Validate 150x150 PNG watermark without calling API")

    loc = sub.add_parser(
        "localize",
        parents=[sub_common],
        help="Update 6-language localized titles & descriptions on an existing video",
    )
    loc.add_argument("--video-id", required=True)
    loc.add_argument("--localizations-json", type=Path, required=True)
    loc.add_argument("--default-lang", default="th")
    loc.add_argument("--truncate-titles", action="store_true")
    loc.add_argument("--synthetic-media", choices=("true", "false"), help="Optionally update containsSyntheticMedia")

    th = sub.add_parser("thumbnail", parents=[sub_common], help="Set primary video thumbnail (PNG/JPG <= 2 MB)")
    th.add_argument("--video-id", required=True)
    th.add_argument("--image", type=Path, required=True)

    pl = sub.add_parser("playlist-add", parents=[sub_common], help="Add video to a playlist")
    pl.add_argument("--video-id", required=True)
    pl.add_argument("--playlist-id", required=True)

    cm = sub.add_parser("comments", parents=[sub_common], help="List or filter unanswered comments on a video")
    cm.add_argument("--video-id", required=True)
    cm.add_argument("--unanswered", action="store_true", help="Only threads where channel owner has not replied yet")
    cm.add_argument("--limit", type=int, default=100)

    rp = sub.add_parser("reply", parents=[sub_common], help="Reply to a YouTube comment thread (idempotent ledger)")
    rp.add_argument("--comment-id", required=True)
    rp.add_argument("--text-file", type=Path, required=True, help="UTF-8 reply text file")
    rp.add_argument("--ledger", type=Path, default=None)
    rp.add_argument("--dry-run", action="store_true")

    an = sub.add_parser(
        "analytics",
        parents=[sub_common],
        help="Fetch channel/video analytics, retention, geography & traffic sources",
    )
    an.add_argument("--video-id", help="Specific video ID (omit for channel-wide summary)")
    days_default = (date.today() - timedelta(days=28)).isoformat()
    an.add_argument("--start-date", default=days_default)
    an.add_argument("--end-date", default=date.today().isoformat())
    an.add_argument("--init-reach-job", action="store_true", help="Ensure YouTube Reporting API job for Impressions/CTR exists")

    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        profile = get_channel_profile(args.channel)
        resolved_channel_id = args.channel_id or str(profile["channel_id"])

        if args.verb == "auth-url":
            print(build_pkce_auth_url(channel=args.channel, redirect_uri=args.redirect_uri))
            return 0

        if args.verb == "auth-exchange":
            out = exchange_pkce_and_store_infisical(
                args.redirect_url_file,
                channel=args.channel,
                expected_channel_id=resolved_channel_id,
                infisical_project=args.project,
                infisical_env=args.env,
                store_infisical=not args.no_store_infisical,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        yt = YouTubeClient(expected_channel_id=resolved_channel_id, channel=args.channel)

        if args.verb == "whoami":
            print(json.dumps(yt.verify_channel_lock(), ensure_ascii=False, indent=2))
            return 0

        if args.verb == "upload":
            spec: dict[str, Any] = {}
            if args.spec_json:
                spec = json.loads(args.spec_json.read_text(encoding="utf-8"))
            title = args.title or str(spec.get("title") or "")
            if args.description_file:
                desc = args.description_file.read_text(encoding="utf-8")
            else:
                desc = str(spec.get("description") or "")
            tags = list(args.tag) or list(spec.get("tags") or [])
            locs = None
            if args.localizations_json:
                locs = json.loads(args.localizations_json.read_text(encoding="utf-8"))
            elif isinstance(spec.get("localizations"), dict):
                locs = spec["localizations"]

            spec_syn = spec.get("contains_synthetic_media")
            want_synthetic = (not args.no_synthetic_media) and (True if spec_syn is None else bool(spec_syn))

            meta = build_video_insert_metadata(
                title=title,
                description=desc,
                tags=tags,
                category_id=str(spec.get("category_id") or args.category_id),
                default_lang=str(spec.get("default_lang") or args.default_lang),
                privacy=str(spec.get("privacy") or args.privacy),
                publish_at=spec.get("publish_at") or args.publish_at,
                contains_synthetic_media=want_synthetic,
                localizations_raw=locs,
                truncate_titles=args.truncate_titles,
                channel=args.channel,
            )
            if args.dry_run:
                print(
                    json.dumps(
                        {
                            "dry_run": True,
                            "channel": args.channel,
                            "channel_id": yt.expected_channel_id,
                            "video": str(args.video),
                            "metadata": meta,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0

            parts = "snippet,status" + (",localizations" if "localizations" in meta else "")
            uploaded = yt.resumable_upload_video(args.video, meta, parts=parts)
            vid = str(uploaded.get("id") or "")
            if not vid:
                raise YouTubeCLIError(f"Upload succeeded without returning a video id: {uploaded!r}")

            thumb_res = None
            thumb_warning: str | None = None
            if args.thumbnail:
                try:
                    thumb_res = yt.set_thumbnail(vid, args.thumbnail)
                except YouTubeCLIError as exc:
                    thumb_warning = redact_secrets(str(exc))
                    print(
                        f"yt_jadetally: WARNING: custom thumbnail skipped for uploaded video {vid}: {thumb_warning}",
                        file=sys.stderr,
                    )

            pl_res = None
            playlist_warning: str | None = None
            playlist_id = args.playlist_id or spec.get("playlist_id")
            if playlist_id:
                try:
                    pl_res = yt.add_to_playlist(vid, str(playlist_id))
                except YouTubeCLIError as exc:
                    playlist_warning = redact_secrets(str(exc))
                    print(
                        f"yt_jadetally: WARNING: playlist-add skipped for uploaded video {vid}: {playlist_warning}",
                        file=sys.stderr,
                    )

            result: dict[str, Any] = {
                "ok": True,
                "channel": args.channel,
                "channel_id": yt.expected_channel_id,
                "video_id": vid,
                "watch_url": f"https://www.youtube.com/watch?v={vid}",
                "shorts_url": f"https://www.youtube.com/shorts/{vid}",
                "studio_edit_url": f"https://studio.youtube.com/video/{vid}/edit",
                "studio_translations_url": f"https://studio.youtube.com/video/{vid}/translations",
                "privacy": meta["status"]["privacyStatus"],
                "contains_synthetic_media": meta["status"]["containsSyntheticMedia"],
                "languages_set": sorted((meta.get("localizations") or {}).keys()),
                "thumbnail_set": bool(thumb_res is not None),
                "playlist_added": playlist_id if pl_res is not None else None,
            }
            if thumb_warning is not None:
                result["thumbnail_warning"] = thumb_warning
            if playlist_warning is not None:
                result["playlist_warning"] = playlist_warning
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "set-banner":
            if args.dry_run:
                if not args.file.is_file():
                    raise YouTubeCLIError(f"Banner file not found: {args.file}")
                raw = args.file.read_bytes()
                if len(raw) > BANNER_MAX_BYTES:
                    raise MetadataValidationError(f"Banner {args.file.name} exceeds 6 MB")
                mime = _detect_image_mime(raw, label="Channel banner", png_only=False)
                print(
                    json.dumps(
                        {
                            "dry_run": True,
                            "channel": args.channel,
                            "channel_id": yt.expected_channel_id,
                            "file": str(args.file),
                            "mime": mime,
                            "bytes": len(raw),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print(json.dumps(yt.set_banner(args.file), ensure_ascii=False, indent=2))
            return 0

        if args.verb == "update-channel":
            if args.description is None and args.description_file is None:
                raise MetadataValidationError("update-channel requires --description or --description-file")
            desc_val = (
                args.description_file.read_text(encoding="utf-8")
                if args.description_file is not None
                else str(args.description or "")
            )
            if args.dry_run:
                clean_desc = _strip_hidden(desc_val.replace("\r\n", "\n").replace("\r", "\n"), allow_newlines=True).strip()
                if "<" in clean_desc or ">" in clean_desc:
                    raise MetadataValidationError("Channel description cannot contain '<' or '>'")
                if len(clean_desc) > CHANNEL_DESCRIPTION_MAX_CHARS:
                    raise MetadataValidationError(f"Channel description exceeds {CHANNEL_DESCRIPTION_MAX_CHARS} chars")
                if profile["human_voice_social"]:
                    validate_social_text_strict(
                        clean_desc,
                        field_name="channel description",
                        enforce_rule7=bool(profile["enforce_zero_links_codes"]),
                        allow_bl_channel_bio_link=(args.channel == "blackliquidity"),
                    )
                    if args.keywords is not None:
                        validate_social_text_strict(
                            args.keywords,
                            field_name="channel keywords",
                            enforce_rule7=bool(profile["enforce_zero_links_codes"]),
                        )
                print(
                    json.dumps(
                        {
                            "dry_run": True,
                            "channel": args.channel,
                            "channel_id": yt.expected_channel_id,
                            "description": clean_desc,
                            "keywords": args.keywords,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print(
                json.dumps(
                    yt.update_channel_branding(description=desc_val, keywords=args.keywords),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if args.verb == "set-watermark":
            if args.dry_run:
                if not args.file.is_file():
                    raise YouTubeCLIError(f"Watermark file not found: {args.file}")
                raw = args.file.read_bytes()
                if len(raw) > WATERMARK_MAX_BYTES:
                    raise MetadataValidationError(f"Watermark {args.file.name} exceeds 1 MB")
                _detect_image_mime(raw, label="Watermark image", png_only=True)
                dims = _read_png_dimensions(raw)
                if dims is not None and dims != WATERMARK_REQUIRED_PX:
                    raise MetadataValidationError(
                        f"Watermark PNG must be 150x150 px, got {dims[0]}x{dims[1]} px"
                    )
                print(
                    json.dumps(
                        {
                            "dry_run": True,
                            "channel": args.channel,
                            "channel_id": yt.expected_channel_id,
                            "file": str(args.file),
                            "dimensions_px": list(dims) if dims else None,
                            "timing_type": args.timing_type,
                            "offset_ms": args.offset_ms,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print(
                json.dumps(
                    yt.set_watermark(
                        args.file,
                        timing_type=args.timing_type,
                        offset_ms=args.offset_ms,
                        duration_ms=args.duration_ms,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if args.verb == "localize":
            locs = json.loads(args.localizations_json.read_text(encoding="utf-8"))
            syn = None if args.synthetic_media is None else (args.synthetic_media == "true")
            res = yt.update_localizations(
                args.video_id,
                locs,
                default_lang=args.default_lang,
                truncate_titles=args.truncate_titles,
                contains_synthetic_media=syn,
            )
            print(json.dumps({"ok": True, "video_id": args.video_id, "languages": sorted((res.get("localizations") or {}).keys())}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "thumbnail":
            yt.set_thumbnail(args.video_id, args.image)
            print(json.dumps({"ok": True, "video_id": args.video_id, "thumbnail": str(args.image)}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "playlist-add":
            res = yt.add_to_playlist(args.video_id, args.playlist_id)
            print(json.dumps({"ok": True, "playlist_item_id": res.get("id"), "video_id": args.video_id}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "comments":
            rows = yt.list_comments(args.video_id, unanswered_only=args.unanswered, limit=args.limit)
            print(json.dumps({"video_id": args.video_id, "count": len(rows), "comments": rows}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "reply":
            text = args.text_file.read_text(encoding="utf-8").strip()
            if profile["human_voice_social"]:
                validate_social_text_strict(
                    text,
                    field_name="comment reply",
                    enforce_rule7=bool(profile["enforce_zero_links_codes"]),
                )
            ledger_path = args.ledger or (ROOT / "state" / str(profile["default_ledger"]))
            dedup_key = f"{args.comment_id}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}"
            ledger: dict[str, Any] = {}
            if ledger_path.is_file():
                ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            if dedup_key in ledger:
                print(json.dumps({"ok": True, "duplicate": True, "existing": ledger[dedup_key]}, ensure_ascii=False, indent=2))
                return 0
            if args.dry_run:
                yt.verify_channel_lock()
                print(json.dumps({"dry_run": True, "comment_id": args.comment_id, "text": text}, ensure_ascii=False, indent=2))
                return 0
            res = yt.reply_comment(args.comment_id, text)
            entry = {"reply_id": res.get("id"), "comment_id": args.comment_id, "text": text, "sent_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            ledger[dedup_key] = entry
            ledger_path.parent.mkdir(parents=True, exist_ok=True)
            ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"ok": True, **entry}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "analytics":
            vid_filter = f"video=={args.video_id}" if args.video_id else ""
            core = yt.query_analytics(
                start_date=args.start_date,
                end_date=args.end_date,
                metrics="views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,subscribersGained,subscribersLost",
                filters=vid_filter,
            )
            geo = yt.query_analytics(
                start_date=args.start_date,
                end_date=args.end_date,
                metrics="views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage",
                dimensions="country",
                filters=vid_filter,
                sort="-views",
                max_results=15,
            )
            traffic = yt.query_analytics(
                start_date=args.start_date,
                end_date=args.end_date,
                metrics="views,estimatedMinutesWatched",
                dimensions="insightTrafficSourceType",
                filters=vid_filter,
                sort="-views",
            )
            out: dict[str, Any] = {
                "scope": args.video_id or yt.expected_channel_id,
                "window": {"start_date": args.start_date, "end_date": args.end_date},
                "summary": core[0] if core else {},
                "geography": geo,
                "traffic_sources": traffic,
            }
            if args.video_id:
                v_info = yt.request_json("GET", YT_DATA_API, "videos", params={"part": "snippet,statistics,contentDetails", "id": args.video_id})
                items = v_info.get("items") or []
                if items:
                    out["video_realtime_statistics"] = items[0].get("statistics")
                    out["duration"] = (items[0].get("contentDetails") or {}).get("duration")
                out["retention_curve"] = yt.query_analytics(
                    start_date=args.start_date,
                    end_date=args.end_date,
                    metrics="audienceWatchRatio,relativeRetentionPerformance",
                    dimensions="elapsedVideoTimeRatio",
                    filters=f"video=={args.video_id};audienceType==ORGANIC",
                )
            if args.init_reach_job:
                out["reach_reporting_job"] = yt.ensure_reach_reporting_job()
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        return 0
    except (YouTubeCLIError, ValueError) as exc:
        print(f"yt_jadetally: ERROR: {redact_secrets(str(exc))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
