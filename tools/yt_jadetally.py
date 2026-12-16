#!/usr/bin/env python3
"""YouTube Data API v3 + Analytics + Reporting CLI for @JadeTally (Hybrid Pipeline).

Built for PH JadeTally (`project_head-agy-f22cf62a`, CMO lane) so 90% of episode publishing
and 100% of comment triage & analytics run headlessly via API with ZERO Winbox PC Lease:
  - Resumable chunked MP4 upload (`videos.insert`, 16 MB chunks + 308 resume on network drop)
  - Auto-sanitized titles & descriptions (`'->'` -> `'→'`, `'<-'` -> `'←'`, strip `'<'` / `'>'`,
    hard `<= 100` char title check across all 6 languages so YouTube never rejects metadata)
  - Built-in Synthetic / Altered AI Media disclosure (`status.containsSyntheticMedia = True`)
  - Primary Thumbnail upload (`thumbnails.set`)
  - Single-call 6-language localizations (`th`, `en`, `vi`, `zh-TW`, `zh-CN`, `es`)
  - Series Playlist insertion (`playlistItems.insert`) & optional `.srt`/`.vtt` captions
  - Comment listing (`--unanswered` filter) & idempotent comment replies (`comments.insert`)
  - Channel & per-video Analytics, Retention curve, Geography, Traffic Sources, and Reach/CTR
    bulk reporting job (`channel_reach_basic_a1` for Impressions & CTR)

Secrets contract (`ALL_Rules_Secrets` Rule 2 & Rule 5 — zero `.env` files, never printed):
  Run via Infisical:
      python3 tools/infisical_setup.py run Agents-Core prod -- python3 tools/yt_jadetally.py <verb> ...
  Reads from environment:
      - YOUTUBE_JADETALLY_CLIENT_ID_RW     (fallback: GOOGLE_OAUTH_CLIENT_ID)
      - YOUTUBE_JADETALLY_CLIENT_SECRET_RW (fallback: GOOGLE_OAUTH_CLIENT_SECRET)
      - YOUTUBE_JADETALLY_REFRESH_TOKEN_RW

Hard channel safety lock:
  Every write verb verifies `channels?part=snippet&mine=true` equals `@JadeTally`
  (`UCR_-P9I4Cyp5iDCltw7fk5w`) before sending a single mutating request.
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
THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024  # YouTube custom thumbnail limit = 2 MB
UPLOAD_CHUNK_BYTES = 16 * 1024 * 1024  # 16 MB multiple of 256 KB required by Google resumable API

_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(\b(?:access_token|refresh_token|client_secret|client_id|code|Bearer)\b[\s:=\"']+)([^\s\"'&,;}]+)"),
    re.compile(r"\bya29\.[A-Za-z0-9._-]+"),
    re.compile(r"\b1//[A-Za-z0-9._-]+"),
)


class YouTubeCLIError(RuntimeError):
    """Base error with guaranteed secret redaction."""


class ChannelMismatchError(YouTubeCLIError):
    """Raised when the active OAuth token does not belong to @JadeTally."""


class MetadataValidationError(YouTubeCLIError):
    """Raised when title/description/tags violate YouTube limits."""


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


def sanitize_youtube_title(raw: str, *, lang: str = "default", truncate: bool = False) -> str:
    """Sanitize a YouTube title: `'->'` -> `'→'`, `'<-'` -> `'←'`, strip `'<'` & `'>'`, enforce <= 100 chars."""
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
        cut = s[: TITLE_MAX_CHARS - 1].rstrip()
        s = cut + "…"
    return s


def sanitize_youtube_description(raw: str, *, lang: str = "default") -> str:
    """Sanitize a YouTube description: `'->'` -> `'→'`, `'<-'` -> `'←'`, strip `'<'` & `'>'`, enforce <= 5000 UTF-8 bytes."""
    s = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("->", "→").replace("<-", "←")
    s = s.replace("<", "").replace(">", "")
    s = _strip_hidden(s, allow_newlines=True).strip()
    encoded = s.encode("utf-8")
    if len(encoded) > DESCRIPTION_MAX_BYTES:
        raise MetadataValidationError(
            f"[{lang}] description is {len(encoded)} UTF-8 bytes (max {DESCRIPTION_MAX_BYTES})"
        )
    return s


def sanitize_youtube_tags(tags: list[str] | None) -> list[str]:
    """Sanitize tags: strip `<` / `>`, deduplicate case-insensitively, keep total YouTube tag budget <= 500 chars."""
    if not tags:
        return []
    out: list[str] = []
    seen: set[str] = set()
    used_chars = 0
    for raw in tags:
        t = (raw or "").replace("->", "→").replace("<", "").replace(">", "")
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
        title = sanitize_youtube_title(str(entry.get("title") or ""), lang=code, truncate=truncate_titles)
        desc = sanitize_youtube_description(str(entry.get("description") or ""), lang=code)
        out[code] = {"title": title, "description": desc}
    if out and default_lang and default_lang not in out and default_title:
        out[default_lang] = {
            "title": sanitize_youtube_title(default_title, lang=default_lang, truncate=truncate_titles),
            "description": sanitize_youtube_description(default_description, lang=default_lang),
        }
    return out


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


def _require_refresh_token(env: dict[str, str] | None = None) -> str:
    e = os.environ if env is None else env
    rt = (e.get("YOUTUBE_JADETALLY_REFRESH_TOKEN_RW") or "").strip()
    if not rt:
        raise YouTubeCLIError(
            "Missing YOUTUBE_JADETALLY_REFRESH_TOKEN_RW in environment. Complete 1-time OAuth grant first."
        )
    return rt


class YouTubeClient:
    """Thin stdlib client for YouTube Data API v3, Analytics API v2, and Reporting API v1."""

    def __init__(
        self,
        *,
        expected_channel_id: str = JADETALLY_CHANNEL_ID,
        env: dict[str, str] | None = None,
    ) -> None:
        self.expected_channel_id = expected_channel_id
        self._env = os.environ if env is None else env
        self._cached_access_token: str | None = None
        self._token_expires_mono: float = 0.0
        self._verified_channel: dict[str, Any] | None = None

    def access_token(self) -> str:
        if self._cached_access_token and time.monotonic() < self._token_expires_mono:
            return self._cached_access_token
        cid, csec = _require_client_credentials(self._env)
        rt = _require_refresh_token(self._env)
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
        """Verify the authenticated channel is `@JadeTally` (`UCR_-P9I4Cyp5iDCltw7fk5w`)."""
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
                f"HARD CHANNEL LOCK REFUSED: expected {self.expected_channel_id} ({JADETALLY_HANDLE}), "
                f"but OAuth token acts as {found!r}. Refusing to mutate."
            )
        self._verified_channel = matches[0]
        return matches[0]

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
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif raw[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        else:
            raise MetadataValidationError("Primary thumbnail must be PNG or JPEG")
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
        """Merge & update 6-language titles/descriptions on an existing video in 1 call."""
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
        if contains_synthetic_media is not None:
            st = dict(cur.get("status") or {})
            body["status"] = {
                "privacyStatus": st.get("privacyStatus", "unlisted"),
                "selfDeclaredMadeForKids": bool(st.get("selfDeclaredMadeForKids", False)),
                "containsSyntheticMedia": bool(contains_synthetic_media),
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
            body={"reportTypeId": "channel_reach_basic_a1", "name": "JadeTally Reach & CTR"},
        )
        return {"status": "created", "job": created}


# --------------------------------------------------------- PKCE OAuth Helper


def _pkce_state_path() -> Path:
    base = ROOT / "state" / "yt-oauth"
    base.mkdir(parents=True, exist_ok=True)
    return base / "jadetally_pkce_pending.json"


def build_pkce_auth_url(
    *,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    state_file: Path | None = None,
    env: dict[str, str] | None = None,
) -> str:
    cid, _ = _require_client_credentials(env)
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(20)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    sp = state_file or _pkce_state_path()
    sp.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"verifier": verifier, "state": state, "redirect_uri": redirect_uri}, f)
    return GOOGLE_AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": cid,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(OAUTH_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )


def exchange_pkce_and_store_infisical(
    redirect_url_file: Path,
    *,
    expected_channel_id: str = JADETALLY_CHANNEL_ID,
    infisical_project: str = "Agents-Core",
    infisical_env: str = "prod",
    store_infisical: bool = True,
    state_file: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Exchange single-use PKCE redirect URL file for refresh token, verify channel ID, pipe straight to Infisical."""
    if not redirect_url_file.is_file():
        raise YouTubeCLIError(f"Redirect URL file not found: {redirect_url_file}")
    pasted = redirect_url_file.read_text(encoding="utf-8").strip()
    redirect_url_file.unlink(missing_ok=True)  # burn single-use code file immediately

    sp = state_file or _pkce_state_path()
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

    # Verify the authorized channel matches @JadeTally BEFORE storing anything in Infisical!
    verify_env = dict(os.environ if env is None else env)
    verify_env["YOUTUBE_JADETALLY_REFRESH_TOKEN_RW"] = rt
    yt = YouTubeClient(expected_channel_id=expected_channel_id, env=verify_env)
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
            "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW",
            "--stdin",
            "--comment",
            f"YouTube OAuth refresh token locked to {JADETALLY_HANDLE} ({expected_channel_id})",
            "--meta",
            f"provider_name=yt-jadetally-prod-rw-exp{rotate_by}",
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
) -> dict[str, Any]:
    """Build & validate the complete `videos.insert` JSON resource."""
    clean_title = sanitize_youtube_title(title, lang=default_lang, truncate=truncate_titles)
    clean_desc = sanitize_youtube_description(description, lang=default_lang)
    clean_tags = sanitize_youtube_tags(tags)

    if privacy not in ("private", "unlisted", "public"):
        raise MetadataValidationError(f"Invalid privacyStatus: {privacy!r}")
    if publish_at and privacy != "private":
        raise MetadataValidationError("YouTube requires --privacy private when --publish-at is set")

    status: dict[str, Any] = {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": bool(made_for_kids),
        "containsSyntheticMedia": bool(contains_synthetic_media),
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
        )
    return body


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tools/yt_jadetally.py", description="Hybrid YouTube API CLI for @JadeTally")
    p.add_argument("--channel-id", default=JADETALLY_CHANNEL_ID, help=f"Locked channel ID (default: {JADETALLY_CHANNEL_ID})")
    sub = p.add_subparsers(dest="verb", required=True)

    au = sub.add_parser("auth-url", help="Print PKCE OAuth consent URL for @JadeTally")
    au.add_argument("--redirect-uri", default=DEFAULT_REDIRECT_URI)

    ae = sub.add_parser("auth-exchange", help="Exchange redirect URL file & store refresh token straight into Infisical")
    ae.add_argument("--redirect-url-file", type=Path, required=True, help="File containing localhost redirect URL (unlinked immediately)")
    ae.add_argument("--project", default="Agents-Core")
    ae.add_argument("--env", default="prod")
    ae.add_argument("--no-store-infisical", action="store_true")

    sub.add_parser("whoami", help="Verify OAuth token & print @JadeTally channel summary JSON")

    up = sub.add_parser("upload", help="Resumable MP4 upload + cover + 6-lang localizations + synthetic flag + playlist")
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
    up.add_argument("--no-synthetic-media", action="store_true", help="Set containsSyntheticMedia=false (default: true)")
    up.add_argument("--truncate-titles", action="store_true", help="Trim titles >100 chars cleanly with …")
    up.add_argument("--thumbnail", type=Path, help="Optional primary thumbnail PNG/JPG (<= 2 MB)")
    up.add_argument("--playlist-id", help="Optional series playlist ID (PL...)")
    up.add_argument("--dry-run", action="store_true", help="Validate & print sanitized API payload without uploading")

    loc = sub.add_parser("localize", help="Update 6-language localized titles & descriptions on an existing video")
    loc.add_argument("--video-id", required=True)
    loc.add_argument("--localizations-json", type=Path, required=True)
    loc.add_argument("--default-lang", default="th")
    loc.add_argument("--truncate-titles", action="store_true")
    loc.add_argument("--synthetic-media", choices=("true", "false"), help="Optionally update containsSyntheticMedia")

    th = sub.add_parser("thumbnail", help="Set primary video thumbnail (PNG/JPG <= 2 MB)")
    th.add_argument("--video-id", required=True)
    th.add_argument("--image", type=Path, required=True)

    pl = sub.add_parser("playlist-add", help="Add video to a playlist")
    pl.add_argument("--video-id", required=True)
    pl.add_argument("--playlist-id", required=True)

    cm = sub.add_parser("comments", help="List or filter unanswered comments on a video")
    cm.add_argument("--video-id", required=True)
    cm.add_argument("--unanswered", action="store_true", help="Only threads where @JadeTally has not replied yet")
    cm.add_argument("--limit", type=int, default=100)

    rp = sub.add_parser("reply", help="Reply to a YouTube comment thread (idempotent ledger)")
    rp.add_argument("--comment-id", required=True)
    rp.add_argument("--text-file", type=Path, required=True, help="UTF-8 reply text file")
    rp.add_argument("--ledger", type=Path, default=ROOT / "state" / "yt_jadetally_replies.json")
    rp.add_argument("--dry-run", action="store_true")

    an = sub.add_parser("analytics", help="Fetch channel/video analytics, retention, geography & traffic sources")
    an.add_argument("--video-id", help="Specific video ID (omit for channel-wide summary)")
    days_default = (date.today() - timedelta(days=28)).isoformat()
    an.add_argument("--start-date", default=days_default)
    an.add_argument("--end-date", default=date.today().isoformat())
    an.add_argument("--init-reach-job", action="store_true", help="Ensure YouTube Reporting API job for Impressions/CTR exists")

    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.verb == "auth-url":
            print(build_pkce_auth_url(redirect_uri=args.redirect_uri))
            return 0

        if args.verb == "auth-exchange":
            out = exchange_pkce_and_store_infisical(
                args.redirect_url_file,
                expected_channel_id=args.channel_id,
                infisical_project=args.project,
                infisical_env=args.env,
                store_infisical=not args.no_store_infisical,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        yt = YouTubeClient(expected_channel_id=args.channel_id)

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

            meta = build_video_insert_metadata(
                title=title,
                description=desc,
                tags=tags,
                category_id=str(spec.get("category_id") or args.category_id),
                default_lang=str(spec.get("default_lang") or args.default_lang),
                privacy=str(spec.get("privacy") or args.privacy),
                publish_at=spec.get("publish_at") or args.publish_at,
                contains_synthetic_media=not args.no_synthetic_media,
                localizations_raw=locs,
                truncate_titles=args.truncate_titles,
            )
            if args.dry_run:
                print(json.dumps({"dry_run": True, "video": str(args.video), "metadata": meta}, ensure_ascii=False, indent=2))
                return 0

            parts = "snippet,status" + (",localizations" if "localizations" in meta else "")
            uploaded = yt.resumable_upload_video(args.video, meta, parts=parts)
            vid = str(uploaded.get("id") or "")
            if not vid:
                raise YouTubeCLIError(f"Upload succeeded without returning a video id: {uploaded!r}")

            thumb_res = None
            if args.thumbnail:
                thumb_res = yt.set_thumbnail(vid, args.thumbnail)
            pl_res = None
            playlist_id = args.playlist_id or spec.get("playlist_id")
            if playlist_id:
                pl_res = yt.add_to_playlist(vid, str(playlist_id))

            result = {
                "ok": True,
                "video_id": vid,
                "watch_url": f"https://www.youtube.com/watch?v={vid}",
                "studio_edit_url": f"https://studio.youtube.com/video/{vid}/edit",
                "studio_translations_url": f"https://studio.youtube.com/video/{vid}/translations",
                "privacy": meta["status"]["privacyStatus"],
                "contains_synthetic_media": meta["status"]["containsSyntheticMedia"],
                "languages_set": sorted((meta.get("localizations") or {}).keys()),
                "thumbnail_set": bool(thumb_res is not None),
                "playlist_added": playlist_id if pl_res is not None else None,
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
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
            dedup_key = f"{args.comment_id}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}"
            ledger: dict[str, Any] = {}
            if args.ledger.is_file():
                ledger = json.loads(args.ledger.read_text(encoding="utf-8"))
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
            args.ledger.parent.mkdir(parents=True, exist_ok=True)
            args.ledger.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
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
                "scope": args.video_id or JADETALLY_CHANNEL_ID,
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
