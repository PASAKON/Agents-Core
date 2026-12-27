#!/usr/bin/env python3
"""Meta Graph API v21.0 Pure-Stdlib Client for MoonieX Facebook Pages (Phase 1: Reels/Video Post + Comments).

Approved by CEO (`Q-20261217-2001-8eef` "ทำโพสกับ คอมเม้น ก่อน" & `Q-20261217-2055-46fa`):
  - Zero AI tokens, zero third-party SDK dependencies, ZERO Winbox PC Lease (runs headless on Contabo 24/7).
  - Supports `--page blackliquidity` (`https://www.facebook.com/blackliquidity/` · `Black Liquidity`):
      * `whoami`: verify Page Access Token & locked Page identity (`/me?fields=id,name,username,link`)
      * `upload`: publish 9:16 Reels (`/{page_id}/video_reels` 3-phase upload for <=90s clips) or
        resumable Page Videos (`graph-video.facebook.com/v21.0/{page_id}/videos` for >90s clips or fallback,
        including optional `--cover` custom thumbnail)
      * `list-posts`: list recent published posts/videos on the Page
      * `list-comments`: fetch top-level comments + replies (`--unanswered` skips threads already answered by Page)
      * `reply-comment`: post an idempotent public comment reply (`/{comment_id}/comments`) guarded by a local ledger

Compliance & Safety Guarantees (`ALL_Rules_Secrets`, `ALL_Rules_HumanVoice` Rules 1 & 7, `CMO_Rules_TikTok_Hashtags`):
  1. Reads `FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW` (and optional `FB_BLACKLIQUIDITY_PAGE_ID`) from environment
     via `tools/infisical_setup.py run Agents-Core prod --as contabo -- ...`. Never prints or logs tokens.
  2. Strips/rejects all 13 banned social glyphs (`check-post-text.sh --mode social`).
  3. Enforces Rule 7 zero-link / zero-partner-code guard (`898DY`, `QPHQ7`, URLs, affiliate/bare domains)
     on every video description AND every public comment reply.
  4. Enforces purposeful moderate hashtag ceiling on Facebook (`<= 8` `#tags`, CEO ruling 2026-12-18).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
import unicodedata
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

GRAPH_API_VERSION = "v21.0"
GRAPH_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
GRAPH_VIDEO_BASE_URL = f"https://graph-video.facebook.com/{GRAPH_API_VERSION}"

REEL_MAX_DURATION_SEC = 90.0
VIDEO_CHUNK_BYTES = 8 * 1024 * 1024  # 8 MB resumable transfer chunk
MAX_FB_HASHTAGS = 8
CAPTION_MAX_CHARS = 2200
# Facebook counts bytes, not letters: a 280-byte Thai title (94 letters) was refused as "file name too
# long" (error 1363143), every title up to 253 bytes passed (2026-12-27).
VIDEO_TITLE_MAX_BYTES = 255

PAGE_PROFILES: dict[str, dict[str, Any]] = {
    "blackliquidity": {
        "slug": "blackliquidity",
        "display_name": "Black Liquidity",
        "expected_usernames": ("blackliquidity",),
        "expected_names": ("black liquidity",),
        "public_url": "https://www.facebook.com/blackliquidity/",
        "token_env": "FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW",
        "page_id_env": "FB_BLACKLIQUIDITY_PAGE_ID",
        "default_ledger": "fb_blackliquidity_replies.json",
        "human_voice_social": True,
        "enforce_zero_links_codes": True,
    },
    "mypasakon": {
        "slug": "mypasakon",
        "display_name": "กอล์ฟ พัสกร : จิตวิทยาการเทรด",
        "expected_usernames": ("mypasakon",),
        "expected_names": ("กอล์ฟ พัสกร : จิตวิทยาการเทรด", "กอล์ฟ พัสกร"),
        "public_url": "https://www.facebook.com/myPasakon/",
        "token_env": "FB_MYPASAKON_PAGE_ACCESS_TOKEN_RW",
        "page_id_env": "FB_MYPASAKON_PAGE_ID",
        "default_ledger": "fb_mypasakon_replies.json",
        "human_voice_social": True,
        "enforce_zero_links_codes": True,
    },
    "mooniex": {
        "slug": "mooniex",
        "display_name": "MoonieX TradeTech",
        "expected_usernames": ("mooniex.facebook",),
        "expected_names": ("mooniex tradetech",),
        "public_url": "https://www.facebook.com/mooniex.facebook/",
        "token_env": "FB_MOONIEX_PAGE_ACCESS_TOKEN_RW",
        "page_id_env": "FB_MOONIEX_PAGE_ID",
        "default_ledger": "fb_mooniex_replies.json",
        "human_voice_social": True,
        "enforce_zero_links_codes": True,
    },
}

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
_INLINE_HASHTAG_RE = re.compile(r"(?<!\S)#([^\s#]+)")
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(\b(?:access_token|page_access_token|client_secret|fb_exchange_token|Bearer|OAuth)\b[\s:=\"']+)([^\s\"'&,;}]+)"),
    re.compile(r"\bEAA[A-Za-z0-9]{16,}\b"),
)


class FacebookAPIError(RuntimeError):
    """Base error for Meta Graph API Page operations (always secret-redacted)."""


class PageLockMismatchError(FacebookAPIError):
    """Raised when the Page Access Token does not match the locked Facebook Page profile."""


class FacebookComplianceError(FacebookAPIError):
    """Raised when public text violates ALL_Rules_HumanVoice Rule 1/7 or hashtag moderation."""


def get_page_profile(page_key: str = "blackliquidity") -> dict[str, Any]:
    key = (page_key or "blackliquidity").strip().lower()
    if key not in PAGE_PROFILES:
        raise FacebookAPIError(f"Unknown --page {page_key!r}; expected one of {sorted(PAGE_PROFILES)}")
    return dict(PAGE_PROFILES[key])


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


def strip_banned_social_chars(text: str) -> str:
    out = text or ""
    for bad, rep in SOCIAL_CHAR_REPLACEMENTS.items():
        if bad in out:
            out = out.replace(bad, rep)
    return out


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


def validate_zero_links_and_codes(text: str, *, field_name: str = "text") -> None:
    raw = text or ""
    for kind, rx in _RULE7_URL_PATTERNS:
        m = rx.search(raw)
        if m:
            raise FacebookComplianceError(
                f"ALL_Rules_HumanVoice Rule 7 violation in {field_name}: zero links allowed "
                f"({kind}: {m.group(0)!r})"
            )
    m_code = _RULE7_PARTNER_CODE_RE.search(raw)
    if m_code:
        raise FacebookComplianceError(
            f"ALL_Rules_HumanVoice Rule 7 violation in {field_name}: zero partner codes allowed "
            f"({m_code.group(0)!r})"
        )


def sanitize_facebook_public_text(
    raw: str,
    *,
    field_name: str = "caption",
    page_key: str = "blackliquidity",
    max_hashtags: int = MAX_FB_HASHTAGS,
    max_chars: int = CAPTION_MAX_CHARS,
) -> str:
    """Sanitize and validate public Facebook caption or comment reply."""
    profile = get_page_profile(page_key)
    s = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    if profile["enforce_zero_links_codes"]:
        validate_zero_links_and_codes(s, field_name=field_name)
    if profile["human_voice_social"]:
        s = strip_banned_social_chars(s)
        s = s.replace("->", "-").replace("<-", "-")
    s = _strip_hidden(s, allow_newlines=True).strip()
    if not s:
        raise FacebookComplianceError(f"{field_name} is empty after sanitization")
    if len(s) > max_chars:
        raise FacebookComplianceError(f"{field_name} is {len(s)} chars (max {max_chars})")
    hashtags = _INLINE_HASHTAG_RE.findall(s)
    if len(hashtags) > max_hashtags:
        raise FacebookComplianceError(
            f"{field_name} contains {len(hashtags)} #hashtags (max {max_hashtags} for moderate FB tagging)"
        )
    return s


def fit_video_title(title: str, max_bytes: int = VIDEO_TITLE_MAX_BYTES) -> str:
    """Shorten a video title to Facebook's byte limit, at a space where one is near the end."""
    if len(title.encode("utf-8")) <= max_bytes:
        return title
    cut = title.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")
    if " " in cut[len(cut) // 2 :]:
        return cut.rsplit(" ", 1)[0].rstrip()
    # No space: never leave a Thai vowel or tone mark without its consonant.
    if unicodedata.category(title[len(cut)]) == "Mn":
        while cut and unicodedata.category(cut[-1]) == "Mn":
            cut = cut[:-1]
        cut = cut[:-1]
    return cut.rstrip()


def probe_video_duration_sec(video_path: Path) -> float | None:
    """Return duration in seconds via `ffprobe` if available, else `None`."""
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin or not video_path.is_file():
        return None
    cp = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if cp.returncode != 0:
        return None
    try:
        val = float((cp.stdout or "").strip())
        return val if val > 0 else None
    except ValueError:
        return None


def _encode_multipart_form(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
) -> tuple[bytes, str]:
    boundary = "fb_mooniex_" + secrets.token_hex(12)
    chunks: list[bytes] = []
    for key, val in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(val).encode("utf-8"))
        chunks.append(b"\r\n")
    for field_name, (filename, raw_bytes, mime) in files.items():
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {mime}\r\n\r\n".encode("ascii"))
        chunks.append(raw_bytes)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


TransportFn = Callable[[urllib.request.Request, float], bytes]


def _default_transport(req: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


class FacebookPageClient:
    """Pure-stdlib Meta Graph API v21.0 client locked to a target Facebook Page."""

    def __init__(
        self,
        *,
        page_key: str = "blackliquidity",
        page_id_override: str | None = None,
        env: dict[str, str] | None = None,
        transport: TransportFn | None = None,
    ) -> None:
        self.page_key = (page_key or "blackliquidity").strip().lower()
        self.profile = get_page_profile(self.page_key)
        self._env = os.environ if env is None else env
        self._transport = transport or _default_transport
        self._page_id_override = (page_id_override or "").strip() or None
        self._verified_page: dict[str, Any] | None = None

    def _require_token(self) -> str:
        env_name = str(self.profile["token_env"])
        tok = (self._env.get(env_name) or "").strip()
        if not tok:
            raise FacebookAPIError(
                f"Missing {env_name} in environment. Complete 1-time Facebook Page token setup first "
                f"(`python3 scripts/facebook-page-auth.py --page {self.page_key}`) and run under Infisical."
            )
        return tok

    def _configured_page_id(self) -> str | None:
        if self._page_id_override and not self._page_id_override.startswith("PENDING_"):
            return self._page_id_override
        env_id = (self._env.get(str(self.profile["page_id_env"])) or "").strip()
        if env_id and not env_id.startswith("PENDING_"):
            return env_id
        return None

    def request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        raw_bytes: bytes | None = None,
        content_type: str | None = None,
        auth_scheme: str = "Bearer",
        extra_headers: dict[str, str] | None = None,
        timeout: float = 90.0,
    ) -> dict[str, Any]:
        token = self._require_token()
        full_url = url
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                sep = "&" if "?" in full_url else "?"
                full_url = f"{full_url}{sep}{urllib.parse.urlencode(clean)}"

        headers: dict[str, str] = {
            "Authorization": f"{auth_scheme} {token}",
            "Accept": "application/json",
        }
        payload: bytes | None = None
        if json_body is not None:
            payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = content_type or "application/json; charset=utf-8"
        elif form is not None:
            clean_form = {k: str(v) for k, v in form.items() if v is not None}
            payload = urllib.parse.urlencode(clean_form).encode("utf-8")
            headers["Content-Type"] = content_type or "application/x-www-form-urlencoded"
        elif raw_bytes is not None:
            payload = raw_bytes
            if content_type:
                headers["Content-Type"] = content_type
            headers["Content-Length"] = str(len(raw_bytes))

        if extra_headers:
            headers.update(extra_headers)

        req = urllib.request.Request(full_url, data=payload, method=method, headers=headers)
        try:
            raw_resp = self._transport(req, timeout)
            return json.loads(raw_resp.decode("utf-8")) if raw_resp.strip() else {}
        except urllib.error.HTTPError as exc:
            err_raw = exc.read().decode("utf-8", "replace")
            raise FacebookAPIError(
                f"Graph API {method} {urllib.parse.urlparse(full_url).path} failed (HTTP {exc.code}): "
                f"{redact_secrets(err_raw[:450], (token,))}"
            ) from None

    def verify_page_lock(self) -> dict[str, Any]:
        """Verify the Page Access Token acts strictly as the expected Facebook Page."""
        if self._verified_page is not None:
            return self._verified_page
        me = self.request_json(
            "GET",
            f"{GRAPH_BASE_URL}/me",
            params={"fields": "id,name,username,link"},
            timeout=30.0,
        )
        got_id = str(me.get("id") or "").strip()
        got_name = str(me.get("name") or "").strip()
        got_username = str(me.get("username") or "").strip().lower()
        got_link = str(me.get("link") or "").strip()

        if not got_id:
            raise PageLockMismatchError("Graph API /me returned empty id; token is invalid or not a Page token")

        expected_id = self._configured_page_id()
        if expected_id and got_id != expected_id:
            raise PageLockMismatchError(
                f"HARD PAGE LOCK REFUSED: expected Page ID {expected_id!r}, but token acts as "
                f"{got_id!r} ({got_name!r})"
            )

        allowed_users = tuple(u.lower() for u in self.profile.get("expected_usernames", ()))
        allowed_names = tuple(n.lower() for n in self.profile.get("expected_names", ()))
        user_ok = bool(got_username and got_username in allowed_users)
        name_ok = bool(got_name and got_name.lower() in allowed_names)
        link_ok = any(f"/{u}" in got_link.lower() for u in allowed_users if u)
        if not (expected_id or user_ok or name_ok or link_ok):
            raise PageLockMismatchError(
                f"HARD PAGE LOCK REFUSED: token acts as {got_name!r} (id={got_id}, username={got_username!r}), "
                f"which does not match {self.profile['display_name']!r}"
            )

        info = {
            "id": got_id,
            "name": got_name or self.profile["display_name"],
            "username": got_username or self.profile["slug"],
            "link": got_link or self.profile["public_url"],
        }
        self._verified_page = info
        return info

    def _fetch_permalink(self, object_id: str) -> str | None:
        if not object_id:
            return None
        try:
            info = self.request_json(
                "GET",
                f"{GRAPH_BASE_URL}/{object_id}",
                params={"fields": "id,permalink_url"},
                timeout=20.0,
            )
            perm = str(info.get("permalink_url") or "").strip()
            if perm:
                if perm.startswith("/"):
                    return f"https://www.facebook.com{perm}"
                return perm
        except FacebookAPIError:
            pass
        return f"https://www.facebook.com/{object_id}"

    def upload_reel(
        self,
        *,
        video_path: Path,
        caption: str,
    ) -> dict[str, Any]:
        """3-phase Meta Graph API Page Reel upload (`/{page_id}/video_reels`)."""
        page = self.verify_page_lock()
        page_id = page["id"]
        clean_caption = sanitize_facebook_public_text(caption, field_name="reel description", page_key=self.page_key)
        if not video_path.is_file():
            raise FacebookAPIError(f"Video file not found: {video_path}")
        file_size = video_path.stat().st_size
        if file_size <= 0:
            raise FacebookAPIError(f"Video file is empty: {video_path}")

        # Phase 1: start
        init_res = self.request_json(
            "POST",
            f"{GRAPH_BASE_URL}/{page_id}/video_reels",
            json_body={"upload_phase": "start"},
            timeout=45.0,
        )
        video_id = str(init_res.get("video_id") or "").strip()
        upload_url = str(init_res.get("upload_url") or "").strip()
        if not video_id or not upload_url:
            raise FacebookAPIError(f"video_reels start returned incomplete response: {init_res!r}")

        # Phase 2: binary upload to rupload.facebook.com
        raw_video = video_path.read_bytes()
        up_res = self.request_json(
            "POST",
            upload_url,
            raw_bytes=raw_video,
            content_type="application/octet-stream",
            auth_scheme="OAuth",
            extra_headers={
                "offset": "0",
                "file_size": str(file_size),
            },
            timeout=300.0,
        )

        # Phase 3: finish & publish
        fin_res = self.request_json(
            "POST",
            f"{GRAPH_BASE_URL}/{page_id}/video_reels",
            form={
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "PUBLISHED",
                "description": clean_caption,
            },
            timeout=90.0,
        )
        post_id = str(fin_res.get("post_id") or video_id).strip()
        permalink = f"https://www.facebook.com/reel/{video_id}"
        return {
            "ok": True,
            "mode": "reel",
            "page_id": page_id,
            "page_name": page["name"],
            "video_id": video_id,
            "post_id": post_id,
            "permalink_url": permalink,
            "upload_result": up_res,
            "finish_result": fin_res,
        }

    def upload_page_video_resumable(
        self,
        *,
        video_path: Path,
        caption: str,
        title: str | None = None,
        cover_path: Path | None = None,
    ) -> dict[str, Any]:
        """Resumable chunked video upload (`graph-video.facebook.com/v21.0/{page_id}/videos`) for any duration."""
        page = self.verify_page_lock()
        page_id = page["id"]
        clean_caption = sanitize_facebook_public_text(caption, field_name="video description", page_key=self.page_key)
        clean_title = (
            fit_video_title(
                sanitize_facebook_public_text(title, field_name="video title", page_key=self.page_key, max_chars=255)
            )
            if title
            else None
        )
        if not video_path.is_file():
            raise FacebookAPIError(f"Video file not found: {video_path}")
        file_size = video_path.stat().st_size
        if file_size <= 0:
            raise FacebookAPIError(f"Video file is empty: {video_path}")

        videos_url = f"{GRAPH_VIDEO_BASE_URL}/{page_id}/videos"
        start_res = self.request_json(
            "POST",
            videos_url,
            form={
                "upload_phase": "start",
                "file_size": str(file_size),
            },
            timeout=45.0,
        )
        session_id = str(start_res.get("upload_session_id") or "").strip()
        video_id = str(start_res.get("video_id") or "").strip()
        start_offset = int(start_res.get("start_offset") or 0)
        end_offset = int(start_res.get("end_offset") or min(file_size, VIDEO_CHUNK_BYTES))
        if not session_id or not video_id:
            raise FacebookAPIError(f"videos start returned incomplete session: {start_res!r}")

        with video_path.open("rb") as fh:
            while start_offset < file_size:
                fh.seek(start_offset)
                read_len = max(1, end_offset - start_offset)
                chunk = fh.read(read_len)
                if not chunk:
                    break
                body, ctype = _encode_multipart_form(
                    fields={
                        "upload_phase": "transfer",
                        "upload_session_id": session_id,
                        "start_offset": str(start_offset),
                    },
                    files={
                        "video_file_chunk": ("chunk.mp4", chunk, "application/octet-stream"),
                    },
                )
                tr_res = self.request_json(
                    "POST",
                    videos_url,
                    raw_bytes=body,
                    content_type=ctype,
                    timeout=300.0,
                )
                start_offset = int(tr_res.get("start_offset") or file_size)
                end_offset = int(tr_res.get("end_offset") or file_size)

        finish_fields: dict[str, str] = {
            "upload_phase": "finish",
            "upload_session_id": session_id,
            "description": clean_caption,
            "published": "true",
        }
        if clean_title:
            finish_fields["title"] = clean_title

        finish_files: dict[str, tuple[str, bytes, str]] = {}
        if cover_path and cover_path.is_file():
            cov_bytes = cover_path.read_bytes()
            if cov_bytes:
                mime = mimetypes.guess_type(cover_path.name)[0] or "image/jpeg"
                ext = cover_path.suffix.lower()
                safe_ext = ext if ext in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"
                finish_files["thumb"] = (f"thumb{safe_ext}", cov_bytes, mime)

        if finish_files:
            f_body, f_ctype = _encode_multipart_form(finish_fields, finish_files)
            fin_res = self.request_json(
                "POST",
                videos_url,
                raw_bytes=f_body,
                content_type=f_ctype,
                timeout=120.0,
            )
        else:
            fin_res = self.request_json(
                "POST",
                videos_url,
                form=finish_fields,
                timeout=120.0,
            )

        permalink = self._fetch_permalink(video_id) or f"https://www.facebook.com/{page['username']}/videos/{video_id}/"
        return {
            "ok": True,
            "mode": "video",
            "page_id": page_id,
            "page_name": page["name"],
            "video_id": video_id,
            "post_id": str(fin_res.get("post_id") or video_id),
            "permalink_url": permalink,
            "finish_result": fin_res,
        }

    def publish_video_auto(
        self,
        *,
        video_path: Path,
        caption: str,
        title: str | None = None,
        cover_path: Path | None = None,
        mode: str = "auto",
        duration_sec: float | None = None,
    ) -> dict[str, Any]:
        """Publish vertical video via Reels API (`<=90s`) or resumable Page Videos API (`>90s` or fallback)."""
        chosen = (mode or "auto").strip().lower()
        if chosen not in ("auto", "reel", "video"):
            raise FacebookAPIError(f"Unsupported upload mode {mode!r}; expected auto, reel, or video")

        if chosen == "reel":
            return self.upload_reel(video_path=video_path, caption=caption)
        if chosen == "video":
            return self.upload_page_video_resumable(
                video_path=video_path,
                caption=caption,
                title=title,
                cover_path=cover_path,
            )

        dur = duration_sec if duration_sec is not None else probe_video_duration_sec(video_path)
        if dur is not None and dur > REEL_MAX_DURATION_SEC:
            return self.upload_page_video_resumable(
                video_path=video_path,
                caption=caption,
                title=title,
                cover_path=cover_path,
            )
        try:
            return self.upload_reel(video_path=video_path, caption=caption)
        except FacebookAPIError as exc:
            msg_low = str(exc).lower()
            if any(k in msg_low for k in ("duration", "length", "90", "aspect", "reel")):
                return self.upload_page_video_resumable(
                    video_path=video_path,
                    caption=caption,
                    title=title,
                    cover_path=cover_path,
                )
            raise

    def list_posts(self, *, limit: int = 20) -> list[dict[str, Any]]:
        page = self.verify_page_lock()
        res = self.request_json(
            "GET",
            f"{GRAPH_BASE_URL}/{page['id']}/published_posts",
            params={
                "fields": "id,message,created_time,permalink_url",
                "limit": max(1, min(100, int(limit))),
            },
            timeout=30.0,
        )
        return list(res.get("data") or [])

    def list_comments(
        self,
        *,
        object_id: str,
        unanswered_only: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        page = self.verify_page_lock()
        page_id = page["id"]
        res = self.request_json(
            "GET",
            f"{GRAPH_BASE_URL}/{object_id}/comments",
            params={
                "fields": "id,message,created_time,from{id,name},comment_count,comments.limit(25){id,message,created_time,from{id,name}}",
                "filter": "toplevel",
                "limit": max(1, min(100, int(limit))),
            },
            timeout=30.0,
        )
        items = list(res.get("data") or [])
        out: list[dict[str, Any]] = []
        for item in items:
            author = item.get("from") or {}
            if str(author.get("id") or "") == page_id:
                continue
            sub_comments = list(((item.get("comments") or {}).get("data")) or [])
            page_replied = any(str((r.get("from") or {}).get("id") or "") == page_id for r in sub_comments)
            if unanswered_only and page_replied:
                continue
            enriched = dict(item)
            enriched["page_replied"] = page_replied
            out.append(enriched)
        return out

    def reply_comment(
        self,
        *,
        comment_id: str,
        message: str,
        ledger_path: Path | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Reply to a Facebook Page comment (`POST /{comment_id}/comments`) with Rule 7 + idempotency guard."""
        clean_cid = (comment_id or "").strip()
        if not clean_cid:
            raise FacebookAPIError("comment_id is required")
        clean_msg = sanitize_facebook_public_text(
            message,
            field_name="comment reply",
            page_key=self.page_key,
            max_hashtags=2,
            max_chars=1000,
        )

        ledger_data: dict[str, Any] = {}
        if ledger_path and ledger_path.is_file():
            try:
                ledger_data = json.loads(ledger_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                ledger_data = {}
        replies_map = dict(ledger_data.get("replies") or {})
        if clean_cid in replies_map:
            return {
                "ok": True,
                "skipped": "already_replied_in_ledger",
                "comment_id": clean_cid,
                "existing": replies_map[clean_cid],
            }

        if dry_run:
            return {
                "ok": True,
                "mode": "dry_run",
                "comment_id": clean_cid,
                "message": clean_msg,
            }

        page = self.verify_page_lock()
        res = self.request_json(
            "POST",
            f"{GRAPH_BASE_URL}/{clean_cid}/comments",
            form={"message": clean_msg},
            timeout=30.0,
        )
        reply_id = str(res.get("id") or "").strip()
        if ledger_path:
            ledger_path.parent.mkdir(parents=True, exist_ok=True)
            replies_map[clean_cid] = {
                "reply_id": reply_id,
                "message": clean_msg,
                "page_id": page["id"],
                "replied_at": datetime.now(timezone.utc).isoformat(),
            }
            ledger_data["replies"] = replies_map
            ledger_path.write_text(json.dumps(ledger_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        return {
            "ok": True,
            "mode": "live",
            "page_id": page["id"],
            "comment_id": clean_cid,
            "reply_id": reply_id,
            "message": clean_msg,
        }


# --------------------------------------------------------- CLI


def _read_caption_arg(caption: str | None, caption_file: Path | None) -> str:
    if caption_file is not None:
        if not caption_file.is_file():
            raise FacebookAPIError(f"Caption file not found: {caption_file}")
        return caption_file.read_text(encoding="utf-8")
    if caption is not None:
        return caption
    raise FacebookAPIError("Provide --caption or --caption-file")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="tools/fb_page_api.py",
        description="Meta Graph API v21.0 Pure-Stdlib Client for MoonieX Facebook Pages (Reels/Videos + Comments)",
    )
    ap.add_argument("--page", choices=tuple(PAGE_PROFILES.keys()), default="blackliquidity")
    ap.add_argument("--page-id", default=None, help="Optional explicit Facebook Page ID override")
    sub = ap.add_subparsers(dest="verb", required=True)

    sub.add_parser("whoami", help="Verify Page Access Token and locked Page identity")

    p_up = sub.add_parser("upload", help="Upload vertical Reel (<=90s) or Page Video (>90s) via Graph API")
    p_up.add_argument("--video", type=Path, required=True)
    p_up.add_argument("--caption", default=None)
    p_up.add_argument("--caption-file", type=Path, default=None)
    p_up.add_argument("--title", default=None)
    p_up.add_argument("--cover", type=Path, default=None)
    p_up.add_argument("--mode", choices=("auto", "reel", "video"), default="auto")
    p_up.add_argument("--dry-run", action="store_true")

    p_lp = sub.add_parser("list-posts", help="List recent published posts on the Page")
    p_lp.add_argument("--limit", type=int, default=20)

    p_lc = sub.add_parser("list-comments", help="List top-level comments on a post/video/reel")
    p_lc.add_argument("--object-id", required=True)
    p_lc.add_argument("--unanswered", action="store_true")
    p_lc.add_argument("--limit", type=int, default=50)

    p_rc = sub.add_parser("reply-comment", help="Reply to a Page comment with Rule 7 + idempotency guard")
    p_rc.add_argument("--comment-id", required=True)
    p_rc.add_argument("--message", required=True)
    p_rc.add_argument("--ledger", type=Path, default=None)
    p_rc.add_argument("--dry-run", action="store_true")

    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        client = FacebookPageClient(page_key=args.page, page_id_override=args.page_id)
        if args.verb == "whoami":
            info = client.verify_page_lock()
            print(json.dumps({"ok": True, "page": info}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "upload":
            raw_cap = _read_caption_arg(args.caption, args.caption_file)
            clean_cap = sanitize_facebook_public_text(raw_cap, field_name="caption", page_key=args.page)
            if not args.video.is_file() and not args.dry_run:
                raise FacebookAPIError(f"Video file not found: {args.video}")
            if args.dry_run:
                dur = probe_video_duration_sec(args.video) if args.video.is_file() else None
                chosen_mode = args.mode
                if chosen_mode == "auto":
                    chosen_mode = "video" if (dur is not None and dur > REEL_MAX_DURATION_SEC) else "reel"
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "mode": "dry_run",
                            "upload_mode": chosen_mode,
                            "page": args.page,
                            "video": str(args.video),
                            "cover": str(args.cover) if args.cover else None,
                            "duration_sec": dur,
                            "caption_chars": len(clean_cap),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            res = client.publish_video_auto(
                video_path=args.video,
                caption=clean_cap,
                title=args.title,
                cover_path=args.cover,
                mode=args.mode,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "list-posts":
            posts = client.list_posts(limit=args.limit)
            print(json.dumps({"ok": True, "count": len(posts), "posts": posts}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "list-comments":
            comments = client.list_comments(
                object_id=args.object_id,
                unanswered_only=bool(args.unanswered),
                limit=args.limit,
            )
            print(json.dumps({"ok": True, "count": len(comments), "comments": comments}, ensure_ascii=False, indent=2))
            return 0

        if args.verb == "reply-comment":
            default_ledger = (
                Path("/opt/MoonieXHQ/Agents/Core/state/fb-comments")
                / str(client.profile["default_ledger"])
            )
            res = client.reply_comment(
                comment_id=args.comment_id,
                message=args.message,
                ledger_path=args.ledger or default_ledger,
                dry_run=bool(args.dry_run),
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        return 2
    except FacebookAPIError as exc:
        print(f"fb_page_api: ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
