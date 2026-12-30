#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TikTok Content Posting API v2 & Login Kit v2 CLI (task-9ba3e449, Order O-20261119-0006-c311).

Posts a video to TikTok (e.g. @black_liquidity) through the official Content Posting API
using the sandbox/production app "MoonieX Poster" (Login Kit + Content Posting API).

Run via org-python so Infisical Agents-Core/prod injects TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET:
    bash scripts/hub/org-python.sh tools/tiktok_post.py auth-url --account black_liquidity
    bash scripts/hub/org-python.sh tools/tiktok_post.py exchange --state <state>
    bash scripts/hub/org-python.sh tools/tiktok_post.py refresh --account black_liquidity
    bash scripts/hub/org-python.sh tools/tiktok_post.py creator-info --account black_liquidity
    bash scripts/hub/org-python.sh tools/tiktok_post.py post --account black_liquidity --file clip.mp4 --caption "..." [--draft]
    bash scripts/hub/org-python.sh tools/tiktok_post.py post-photo --account mypasakon --draft --images 01.png 02.png --title "..." --description-file desc.txt

Official documentation references & exact field names quoted from developers.tiktok.com:
- Login Kit for Web (`doc/login-kit-web`):
  - Endpoint: `GET https://www.tiktok.com/v2/auth/authorize/`
  - Query parameters: `client_key`, `scope`, `response_type` ("code"), `redirect_uri`, `state`.
  - PKCE (`code_challenge` / `code_verifier`): per `doc/oauth-user-access-token-management`,
    `code_verifier` is "Required for mobile and desktop apps" and is NOT required for Web
    server-side confidential-client OAuth flows.
- OAuth User Access Token Management (`doc/oauth-user-access-token-management`):
  - Endpoint: `POST https://open.tiktokapis.com/v2/oauth/token/`
  - Header: `Content-Type: application/x-www-form-urlencoded`
  - Authorization-code exchange fields: `client_key`, `client_secret`, `code`,
    `grant_type` ("authorization_code"), `redirect_uri`.
  - Refresh-token fields: `client_key`, `client_secret`, `grant_type` ("refresh_token"),
    `refresh_token`.
  - Token response fields: `open_id`, `scope`, `access_token`, `expires_in`,
    `refresh_token`, `refresh_expires_in`, `token_type`.
- Content Posting API — Get Creator Info (`doc/content-posting-api-reference-get-creator-info`):
  - Endpoint: `POST https://open.tiktokapis.com/v2/post/publish/creator_info/query/`
  - Response `data` fields: `creator_avatar_url`, `creator_username`, `creator_nickname`,
    `privacy_level_options`, `comment_disabled`, `duet_disabled`, `stitch_disabled`,
    `max_video_post_duration_sec`.
- Content Posting API — Direct Post (`doc/content-posting-api-reference-direct-post`):
  - Endpoint: `POST https://open.tiktokapis.com/v2/post/publish/video/init/`
  - Request `post_info` fields: `title`, `privacy_level` ("SELF_ONLY" for unaudited apps;
    options: "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"),
    `disable_comment`, `disable_duet`, `disable_stitch`, `video_cover_timestamp_ms`.
  - Request `source_info` fields: `source` ("FILE_UPLOAD" or "PULL_FROM_URL"),
    `video_size`, `chunk_size`, `total_chunk_count`.
  - Response `data` fields: `publish_id`, `upload_url`.
- Content Posting API — Upload Video / Inbox Draft (`doc/content-posting-api-reference-upload-video`):
  - Endpoint: `POST https://open.tiktokapis.com/v2/post/publish/inbox/video/init/`
  - Request `source_info` fields: `source` ("FILE_UPLOAD"), `video_size`, `chunk_size`,
    `total_chunk_count`.
  - Response `data` fields: `publish_id`, `upload_url`.
- Content Posting API — Photo Post (`doc/content-posting-api-reference-photo-post`):
  - Endpoint: `POST https://open.tiktokapis.com/v2/post/publish/content/init/`
  - Request top-level fields: `media_type` ("PHOTO"), `post_mode` ("MEDIA_UPLOAD" for
    inbox/draft or "DIRECT_POST"), `post_info`, `source_info`.
  - Request `post_info` fields: `title`, `description` (plus `privacy_level`,
    `disable_comment` for "DIRECT_POST").
  - Request `source_info` fields: `source` ("PULL_FROM_URL"), `photo_cover_index`,
    `photo_images` (1 to 35 HTTPS URLs under a verified URL prefix).
  - Response `data` fields: `publish_id`.
- Content Posting API — Media Transfer Guide (`doc/content-posting-api-media-transfer-guide`):
  - Chunk upload: `PUT <upload_url>` with headers `Content-Type: video/mp4`,
    `Content-Length: <chunk_bytes>`, `Content-Range: bytes <start>-<end>/<video_size>`.
  - Chunk size rules: each chunk must be between 5 MB and 64 MB, except videos < 5 MB
    which must be uploaded in a single chunk (`chunk_size = video_size`, `total_chunk_count = 1`).
    `total_chunk_count = floor(video_size / chunk_size)`; the final chunk absorbs trailing
    bytes up to 128 MB.
- Content Posting API — Get Post Status (`doc/content-posting-api-reference-get-upload-status`):
  - Endpoint: `POST https://open.tiktokapis.com/v2/post/publish/status/fetch/`
  - Request fields: `publish_id`.
  - Response `data` fields: `status` ("PROCESSING_UPLOAD", "PROCESSING_DOWNLOAD",
    "SEND_TO_AUDIT", "SEND_TO_USER_INBOX", "PUBLISH_COMPLETE", "FAILED"),
    `fail_reason`, `publicaly_available_post_id`, `uploaded_bytes`.

Security rule: Never print, log, or commit a key, authorization code, or token.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # run as a script, only tools/ is on the path and `lib` is not found
    sys.path.insert(0, str(ROOT))
CANONICAL_CALLBACK_DIR = Path("/opt/MoonieXHQ/Agents/Core/state/tiktok")
STATE_DIR = Path(os.environ.get("TIKTOK_STATE_DIR", str(ROOT / "state" / "tiktok")))
MEDIA_STAGE_DIR = Path(os.environ.get("TIKTOK_MEDIA_DIR", str(ROOT / "state" / "tiktok-media")))

AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
CREATOR_INFO_URL = "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"
DIRECT_POST_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
INBOX_VIDEO_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
CONTENT_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/content/init/"
STATUS_FETCH_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"

DEFAULT_ACCOUNT = "black_liquidity"
DEFAULT_SCOPES = "user.info.basic,video.upload,video.publish"
DEFAULT_REDIRECT_URI = "https://terminal.mooniex.com/tiktok/callback"
DEFAULT_PRIVACY_LEVEL = "SELF_ONLY"
DEFAULT_MEDIA_BASE_URL = "https://terminal.mooniex.com/tiktok-media"
DEFAULT_TIMING_POST = "ลงทันที / ตามสล็อต"

CHECK_POST_TEXT_SH = ROOT / "scripts" / "check-post-text.sh"
ASK_RUN_PY = ROOT / "tools" / "ask_run.py"
ORG_PYTHON_SH = ROOT / "scripts" / "hub" / "org-python.sh"

BRAND_HASHTAGS: dict[str, str] = {
    "black_liquidity": "#blackliquidity",
    "mypasakon": "#mypasakon",
}
CHANNEL_LABELS: dict[str, str] = {
    "black_liquidity": "Black Liquidity",
    "mypasakon": "MYPASAKON",
    "trader_uncut": "Trader Uncut",
    "ilag": "ILAG",
    "khaohom": "KhaoHom",
}
DEFAULT_PROJECTS: dict[str, str] = {
    "black_liquidity": "BlackLiquidity",
    "mypasakon": "MYPASAKON",
    "trader_uncut": "TraderUncut",
    "ilag": "ILAG",
    "khaohom": "KhaoHom",
}

DRAFT_GATE_EXIT_CODE = 2
HASHTAG_RE = re.compile(r"#[A-Za-z0-9_\u0E00-\u0E7F]+")
GLUED_HASHTAG_RE = re.compile(r"#[A-Za-z0-9_\u0E00-\u0E7F]+#[A-Za-z0-9_\u0E00-\u0E7F]+")
INTERNAL_TAG_RE = re.compile(r"\b(?:EXP|K)-(?:\d{4,8}-\d+|\d+)\b")
RUN_CARD_ID_RE = re.compile(r"\b(Q-\d{8}-\d{4}-[0-9a-f]{4})\b")

MAX_PHOTO_IMAGES = 35
ALLOWED_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
URL_OWNERSHIP_EXIT_CODE = 3
URL_OWNERSHIP_ERROR_CODES = frozenset({
    "url_ownership_unverified",
    "url_prefix_unverified",
    "domain_ownership_unverified",
    "domain_unverified",
    "unverified_url",
    "url_not_verified",
})

MIN_CHUNK_SIZE = 5 * 1024 * 1024          # 5 MiB (5,242,880 bytes)
MAX_CHUNK_SIZE = 64 * 1024 * 1024         # 64 MiB (67,108,864 bytes)
MAX_FINAL_CHUNK_SIZE = 128 * 1024 * 1024  # 128 MiB (134,217,728 bytes)
DEFAULT_CHUNK_SIZE = 10 * 1024 * 1024     # 10 MiB (10,485,760 bytes)
MAX_TOTAL_CHUNKS = 1000

DEFAULT_EXCHANGE_WAIT_S = 600.0           # 10 minutes
DEFAULT_EXCHANGE_POLL_S = 1.0
DEFAULT_STATUS_POLL_S = 3.0
DEFAULT_STATUS_TIMEOUT_S = 300.0
HTTP_TIMEOUT_S = 60.0

STATE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

IN_PROGRESS_STATUSES = frozenset({
    "PROCESSING_UPLOAD",
    "PROCESSING_DOWNLOAD",
    "SEND_TO_AUDIT",
})


class TikTokError(RuntimeError):
    """Base error for TikTok posting tool (guaranteed secret-redacted)."""


class TikTokConfigError(TikTokError):
    """Missing or invalid configuration/credentials."""


class TikTokAPIError(TikTokError):
    """HTTP or API-level failure returned by TikTok."""

    def __init__(self, message: str, status_code: int | None = None,
                 error_code: str | None = None, log_id: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.log_id = log_id


class TikTokUrlOwnershipError(TikTokAPIError):
    """TikTok rejected PULL_FROM_URL because the URL prefix is not verified."""


class TikTokDraftGateError(TikTokError):
    """Pre-upload Single-Door Code Gate refusal for `--draft` (exit 2)."""


@dataclass(frozen=True)
class ChunkSpec:
    index: int
    start: int
    end: int
    total_size: int

    @property
    def size(self) -> int:
        return self.end - self.start + 1

    @property
    def content_range(self) -> str:
        return f"bytes {self.start}-{self.end}/{self.total_size}"


@dataclass(frozen=True)
class ChunkPlan:
    video_size: int
    chunk_size: int
    total_chunk_count: int
    chunks: list[ChunkSpec]


HttpFunc = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


def _redact(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub any known client key, client secret, token, or auth code from text."""
    if not text:
        return text
    candidates = [
        os.environ.get("TIKTOK_CLIENT_KEY", ""),
        os.environ.get("TIKTOK_CLIENT_SECRET", ""),
        *extra_secrets,
    ]
    out = text
    for secret in candidates:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "[REDACTED]")
    out = re.sub(r"\b(?:act|rft)\.[A-Za-z0-9._~-]+", "[REDACTED]", out)
    out = re.sub(
        r"(?i)(\b(?:access_token|refresh_token|client_secret|client_key|Bearer)\b[\s:=\"']+)([^\s\"'&,;}]+)",
        r"\1[REDACTED]",
        out,
    )
    return out


def _require_client_key() -> str:
    val = os.environ.get("TIKTOK_CLIENT_KEY", "").strip()
    if not val:
        raise TikTokConfigError("TIKTOK_CLIENT_KEY is not set in environment")
    return val


def _require_client_credentials() -> tuple[str, str]:
    key = _require_client_key()
    secret = os.environ.get("TIKTOK_CLIENT_SECRET", "").strip()
    if not secret:
        raise TikTokConfigError("TIKTOK_CLIENT_SECRET is not set in environment")
    return key, secret


def validate_state(state: str) -> str:
    if not isinstance(state, str) or not STATE_RE.fullmatch(state):
        raise ValueError("state must match [A-Za-z0-9_-]{16,64}")
    return state


def validate_account(account: str) -> str:
    if not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account):
        raise ValueError("account must match [A-Za-z0-9_.-]{1,64}")
    return account


def generate_state() -> str:
    """Generate a random URL-safe state string matching [A-Za-z0-9_-]{16,64}."""
    state = secrets.token_urlsafe(24)
    return validate_state(state)


def _resolve_state_dir(state_dir: Path | None = None) -> Path:
    if state_dir is not None:
        return Path(state_dir)
    env_override = os.environ.get("TIKTOK_STATE_DIR")
    if env_override:
        return Path(env_override)
    return STATE_DIR


def _resolve_media_dir(media_dir: Path | None = None) -> Path:
    if media_dir is not None:
        return Path(media_dir)
    env_override = os.environ.get("TIKTOK_MEDIA_DIR")
    if env_override:
        return Path(env_override)
    return MEDIA_STAGE_DIR


def _is_url_ownership_error(error_code: str | None, message: str = "") -> bool:
    """Return True when TikTok indicates the PULL_FROM_URL prefix/domain is unverified."""
    code = (error_code or "").strip().lower()
    if code in URL_OWNERSHIP_ERROR_CODES:
        return True
    if "url_ownership" in code or (
        "unverified" in code and any(tok in code for tok in ("url", "domain", "prefix"))
    ):
        return True
    msg = (message or "").lower()
    if "url_ownership_unverified" in msg:
        return True
    if "ownership" in msg and ("unverified" in msg or "not verified" in msg):
        return True
    if ("url prefix" in msg or "domain" in msg) and ("unverified" in msg or "not verified" in msg):
        return True
    return False


def pending_state_path(state: str, state_dir: Path | None = None) -> Path:
    validate_state(state)
    return _resolve_state_dir(state_dir) / f"pending-{state}.json"


def callback_state_path(state: str, state_dir: Path | None = None) -> Path:
    validate_state(state)
    return _resolve_state_dir(state_dir) / f"callback-{state}.json"


def tokens_path(account: str, state_dir: Path | None = None) -> Path:
    validate_account(account)
    return _resolve_state_dir(state_dir) / f"tokens-{account}.json"


def write_json_0600(path: Path, payload: dict[str, Any]) -> Path:
    """Atomically write JSON with strict 0600 permissions from file creation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(tmp), flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except AttributeError:
            os.chmod(tmp, 0o600)
        encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        os.write(fd, encoded)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    return path


def read_json_file(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TikTokError(f"Expected JSON object in {path.name}")
    return data


def _http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None = None,
    timeout: float = HTTP_TIMEOUT_S,
) -> tuple[int, dict[str, str], bytes]:
    """Low-level stdlib HTTP request wrapper. Easy to mock via urlopen or http_fn."""
    req = urllib.request.Request(url=url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode() or 200
            resp_headers = dict(resp.headers.items()) if getattr(resp, "headers", None) else {}
            raw = resp.read()
            return int(status), resp_headers, raw
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read()
        except Exception:
            pass
        resp_headers = dict(exc.headers.items()) if getattr(exc, "headers", None) else {}
        return int(exc.code), resp_headers, raw
    except urllib.error.URLError as exc:
        raise TikTokAPIError(_redact(f"Network error calling {url}: {exc}")) from exc


def _parse_json_response(
    status: int,
    raw: bytes,
    context: str,
    extra_secrets: Iterable[str] = (),
) -> dict[str, Any]:
    text = raw.decode("utf-8", errors="replace") if raw else "{}"
    try:
        parsed = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as exc:
        raise TikTokAPIError(
            _redact(f"{context}: invalid JSON response (HTTP {status})", extra_secrets),
            status_code=status,
        ) from exc
    if not isinstance(parsed, dict):
        raise TikTokAPIError(
            _redact(f"{context}: expected JSON object (HTTP {status})", extra_secrets),
            status_code=status,
        )
    return parsed


def _check_v2_api_error(
    status: int,
    payload: dict[str, Any],
    context: str,
    extra_secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """Validate TikTok v2 JSON response `{data: {...}, error: {code, message, log_id}}`."""
    err = payload.get("error")
    err_code = None
    err_msg = ""
    log_id = payload.get("log_id")
    if isinstance(err, dict):
        err_code = err.get("code")
        err_msg = str(err.get("message") or "")
        log_id = err.get("log_id") or log_id
    elif isinstance(err, str) and err:
        err_code = err
        err_msg = str(payload.get("error_description") or payload.get("message") or "")

    if status >= 400 or (err_code not in (None, "", "ok")):
        safe_msg = _redact(
            f"{context} failed (HTTP {status}, code={err_code or 'http_error'}, "
            f"message={err_msg}, log_id={log_id or ''})",
            extra_secrets,
        )
        raise TikTokAPIError(
            safe_msg,
            status_code=status,
            error_code=str(err_code or "http_error"),
            log_id=str(log_id) if log_id else None,
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


# ── 1. auth-url ──────────────────────────────────────────────────────────────

def build_auth_url(
    account: str = DEFAULT_ACCOUNT,
    *,
    state: str | None = None,
    client_key: str | None = None,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    scopes: str = DEFAULT_SCOPES,
    state_dir: Path | None = None,
) -> tuple[str, str, Path]:
    """Build the TikTok Login Kit v2 authorize URL and save pending-<state>.json (0600).

    Per `developers.tiktok.com/doc/login-kit-web` and
    `developers.tiktok.com/doc/oauth-user-access-token-management`:
    - Authorize endpoint: `https://www.tiktok.com/v2/auth/authorize/`
    - Query params: `client_key`, `scope`, `response_type=code`, `redirect_uri`, `state`.
    - PKCE (`code_challenge` / `code_verifier`) is NOT included because TikTok's official
      web Login Kit flow uses confidential server-side `client_secret` and explicitly marks
      `code_verifier` as "Required for mobile and desktop apps".

    Returns `(authorize_url, state, pending_file_path)`.
    """
    validate_account(account)
    key = (client_key or _require_client_key()).strip()
    if not key:
        raise TikTokConfigError("TIKTOK_CLIENT_KEY is required")
    st = validate_state(state) if state is not None else generate_state()

    params = {
        "client_key": key,
        "scope": scopes,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": st,
    }
    query = urllib.parse.urlencode(params, safe=",")
    url = f"{AUTHORIZE_URL}?{query}"

    pending_file = pending_state_path(st, state_dir=state_dir)
    record = {
        "state": st,
        "account": account,
        "redirect_uri": redirect_uri,
        "scope": scopes,
        "response_type": "code",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    write_json_0600(pending_file, record)
    return url, st, pending_file


# ── 2. callback-file & exchange ──────────────────────────────────────────────

def _locate_callback_file(state: str, state_dir: Path | None = None) -> Path | None:
    """Return the callback-<state>.json path if it exists in state_dir (or canonical path)."""
    primary = callback_state_path(state, state_dir=state_dir)
    if primary.exists():
        return primary
    # When running from a worktree without an explicit state_dir override, also check
    # the canonical Console write destination /opt/MoonieXHQ/Agents/Core/state/tiktok/.
    if state_dir is None and not os.environ.get("TIKTOK_STATE_DIR"):
        canonical = CANONICAL_CALLBACK_DIR / f"callback-{state}.json"
        if canonical != primary and canonical.exists():
            return canonical
    return None


def wait_for_callback_file(
    state: str,
    *,
    timeout_s: float = DEFAULT_EXCHANGE_WAIT_S,
    poll_interval_s: float = DEFAULT_EXCHANGE_POLL_S,
    state_dir: Path | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
) -> tuple[Path, str]:
    """Wait up to `timeout_s` (default 600s = 10 min) for `callback-<state>.json`
    containing `{"state", "code"}` and return `(path, code)`."""
    if sleep_fn is None:
        sleep_fn = time.sleep
    if clock_fn is None:
        clock_fn = time.monotonic
    validate_state(state)
    deadline = clock_fn() + max(0.0, float(timeout_s))
    while True:
        found = _locate_callback_file(state, state_dir=state_dir)
        if found is not None:
            payload = read_json_file(found)
            cb_state = payload.get("state")
            cb_code = payload.get("code")
            if cb_state != state:
                raise TikTokError(f"Callback state mismatch in {found.name}")
            if not isinstance(cb_code, str) or not cb_code.strip():
                raise TikTokError(f"Callback file {found.name} is missing a valid 'code'")
            return found, cb_code.strip()

        now = clock_fn()
        if now >= deadline:
            expected = callback_state_path(state, state_dir=state_dir)
            raise TimeoutError(
                f"Timed out after {timeout_s}s waiting for callback file {expected}"
            )
        remaining = deadline - now
        sleep_fn(min(poll_interval_s, remaining) if poll_interval_s > 0 else 0.0)


def _store_token_response(
    account: str,
    payload: dict[str, Any],
    *,
    state_dir: Path | None = None,
    extra_secrets: Iterable[str] = (),
) -> tuple[Path, dict[str, Any]]:
    """Validate OAuth token response and save to `state/tiktok/tokens-<account>.json` (0600)."""
    token_src = payload
    if "access_token" not in token_src and isinstance(payload.get("data"), dict):
        token_src = payload["data"]

    if "error" in token_src and "access_token" not in token_src:
        err = token_src.get("error")
        desc = token_src.get("error_description") or token_src.get("message") or ""
        log_id = token_src.get("log_id") or payload.get("log_id")
        raise TikTokAPIError(
            _redact(
                f"OAuth token request failed: error={err}, error_description={desc}, log_id={log_id or ''}",
                extra_secrets,
            ),
            error_code=str(err),
            log_id=str(log_id) if log_id else None,
        )

    access_token = str(token_src.get("access_token") or "").strip()
    refresh_token = str(token_src.get("refresh_token") or "").strip()
    open_id = str(token_src.get("open_id") or "").strip()
    if not access_token or not refresh_token or not open_id:
        raise TikTokAPIError(
            _redact(
                "OAuth token response missing required fields (access_token, refresh_token, open_id)",
                extra_secrets,
            )
        )

    now_ts = int(time.time())
    expires_in = int(token_src.get("expires_in", 86400))
    refresh_expires_in = int(token_src.get("refresh_expires_in", 31536000))
    expires_at = now_ts + expires_in
    refresh_expires_at = now_ts + refresh_expires_in
    expiry_iso = datetime.fromtimestamp(expires_at, tz=timezone.utc).isoformat(timespec="seconds")

    record = {
        "account": account,
        "open_id": open_id,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": str(token_src.get("token_type") or "Bearer"),
        "scope": str(token_src.get("scope") or DEFAULT_SCOPES),
        "expires_in": expires_in,
        "refresh_expires_in": refresh_expires_in,
        "expiry": expiry_iso,
        "expires_at": expires_at,
        "refresh_expires_at": refresh_expires_at,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    out_path = tokens_path(account, state_dir=state_dir)
    write_json_0600(out_path, record)
    return out_path, record


def exchange_code(
    state: str,
    *,
    account: str | None = None,
    redirect_uri: str | None = None,
    timeout_s: float = DEFAULT_EXCHANGE_WAIT_S,
    poll_interval_s: float = DEFAULT_EXCHANGE_POLL_S,
    state_dir: Path | None = None,
    http_fn: HttpFunc | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Wait for `callback-<state>.json`, exchange `code` at `/v2/oauth/token/`,
    save `tokens-<account>.json` (0600), and delete the callback file after."""
    if http_fn is None:
        http_fn = _http_request
    validate_state(state)
    client_key, client_secret = _require_client_credentials()

    pending_file = pending_state_path(state, state_dir=state_dir)
    resolved_account = account
    resolved_redirect = redirect_uri
    if pending_file.exists():
        pending_data = read_json_file(pending_file)
        if pending_data.get("state") and pending_data.get("state") != state:
            raise TikTokError("Pending state file does not match requested state")
        if not resolved_account:
            resolved_account = str(pending_data.get("account") or DEFAULT_ACCOUNT)
        if not resolved_redirect:
            resolved_redirect = str(pending_data.get("redirect_uri") or DEFAULT_REDIRECT_URI)

    resolved_account = validate_account(resolved_account or DEFAULT_ACCOUNT)
    resolved_redirect = resolved_redirect or DEFAULT_REDIRECT_URI

    cb_path, code = wait_for_callback_file(
        state,
        timeout_s=timeout_s,
        poll_interval_s=poll_interval_s,
        state_dir=state_dir,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    form = {
        "client_key": client_key,
        "client_secret": client_secret,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": resolved_redirect,
    }
    body = urllib.parse.urlencode(form).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Cache-Control": "no-cache",
    }

    try:
        status, _, raw = http_fn("POST", TOKEN_URL, headers, body)
        payload = _parse_json_response(
            status, raw, "OAuth token exchange", extra_secrets=(client_key, client_secret, code)
        )
        if status >= 400 and "error" not in payload:
            raise TikTokAPIError(
                f"OAuth token exchange failed with HTTP {status}", status_code=status
            )
        _, record = _store_token_response(
            resolved_account,
            payload,
            state_dir=state_dir,
            extra_secrets=(client_key, client_secret, code),
        )
    finally:
        try:
            cb_path.unlink(missing_ok=True)
        except OSError:
            pass

    return record


# ── 3. refresh & creator-info ────────────────────────────────────────────────

def load_tokens(account: str = DEFAULT_ACCOUNT, *, state_dir: Path | None = None) -> dict[str, Any]:
    path = tokens_path(account, state_dir=state_dir)
    if not path.exists():
        raise TikTokConfigError(f"Token file not found for account '{account}': {path}")
    return read_json_file(path)


def refresh_tokens(
    account: str = DEFAULT_ACCOUNT,
    *,
    state_dir: Path | None = None,
    http_fn: HttpFunc | None = None,
) -> dict[str, Any]:
    """Refresh user access token via `POST /v2/oauth/token/` (`grant_type=refresh_token`)."""
    if http_fn is None:
        http_fn = _http_request
    validate_account(account)
    client_key, client_secret = _require_client_credentials()
    current = load_tokens(account, state_dir=state_dir)
    current_refresh = str(current.get("refresh_token") or "").strip()
    if not current_refresh:
        raise TikTokConfigError(f"Stored token file for '{account}' has no refresh_token")

    form = {
        "client_key": client_key,
        "client_secret": client_secret,
        "grant_type": "refresh_token",
        "refresh_token": current_refresh,
    }
    body = urllib.parse.urlencode(form).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Cache-Control": "no-cache",
    }
    status, _, raw = http_fn("POST", TOKEN_URL, headers, body)
    payload = _parse_json_response(
        status,
        raw,
        "OAuth token refresh",
        extra_secrets=(client_key, client_secret, current_refresh),
    )
    if status >= 400 and "error" not in payload:
        raise TikTokAPIError(f"OAuth token refresh failed with HTTP {status}", status_code=status)
    _, record = _store_token_response(
        account,
        payload,
        state_dir=state_dir,
        extra_secrets=(client_key, client_secret, current_refresh),
    )
    return record


def _is_auth_expired_error(exc: TikTokAPIError) -> bool:
    return (
        exc.status_code == 401
        or str(exc.error_code or "").strip().lower() == "access_token_invalid"
    )


def _refresh_once(
    account: str,
    *,
    state_dir: Path | None,
    http_fn: HttpFunc | None,
    current_refresh_token: str,
) -> tuple[str, str]:
    if not current_refresh_token:
        raise TikTokAPIError(
            f"TikTok token expired for '{account}' and no refresh_token is available"
        )
    record = refresh_tokens(account, state_dir=state_dir, http_fn=http_fn)
    new_access = str(record.get("access_token") or "").strip()
    new_refresh = str(record.get("refresh_token") or "").strip()
    if not new_access:
        raise TikTokConfigError(
            f"Refreshed token record for '{account}' has no access_token"
        )
    return new_access, new_refresh


def _format_ep_label(ep: str) -> str:
    clean = (ep or "").strip()
    if not clean:
        return ""
    m = re.fullmatch(r"EP\.?(\d+)", clean, flags=re.IGNORECASE)
    return f"EP.{int(m.group(1))}" if m else clean


def validate_draft_cover(cover_path: Path | None) -> Path:
    """Refuse `--draft` before upload unless `--cover` is an existing non-empty image file."""
    if cover_path is None:
        raise TikTokDraftGateError(
            "Draft gate refused: --cover <image> is required for `post --draft` "
            "(TikTok inbox draft omits captions; CEO needs the Stage 3 /run copy_post card)."
        )
    path = Path(cover_path)
    if not path.exists() or not path.is_file():
        raise TikTokDraftGateError(f"Draft gate refused: cover file not found: {path}")
    if path.suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
        raise TikTokDraftGateError(
            f"Draft gate refused: cover must be an image ({', '.join(sorted(ALLOWED_IMAGE_SUFFIXES))}), got {path.name}"
        )
    if path.stat().st_size <= 0:
        raise TikTokDraftGateError(f"Draft gate refused: cover file is empty: {path}")
    return path


def _default_check_post_text(text: str) -> tuple[bool, str]:
    if not CHECK_POST_TEXT_SH.is_file():
        return False, f"canonical checker missing: {CHECK_POST_TEXT_SH}"
    proc = subprocess.run(
        ["bash", str(CHECK_POST_TEXT_SH), "--mode", "social", "-"],
        input=text,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return False, detail[:400] or f"check-post-text.sh exited {proc.returncode}"
    return True, "ok"


def validate_draft_description(
    account: str,
    description: str,
    *,
    check_post_text_fn: Callable[[str], tuple[bool, str]] | None = None,
) -> list[str]:
    """Enforce 4-hashtag brand-first cap, no glued/internal tags, and HumanVoice social check."""
    text = (description or "").strip()
    if not text:
        raise TikTokDraftGateError(
            "Draft gate refused: non-empty description is required "
            "(--description-file or --description) before uploading a TikTok draft."
        )
    if GLUED_HASHTAG_RE.search(text):
        raise TikTokDraftGateError(
            "Draft gate refused: glued hashtags detected (separate every #tag with a space)."
        )
    tags = HASHTAG_RE.findall(text)
    if len(tags) < 1 or len(tags) > 4:
        raise TikTokDraftGateError(
            f"Draft gate refused: TikTok AI description requires 1..4 hashtags "
            f"(Slot #5 reserved for CEO), got {len(tags)}: {tags}"
        )
    expected_first = BRAND_HASHTAGS.get((account or "").strip().lower())
    if expected_first and tags[0].lower() != expected_first.lower():
        raise TikTokDraftGateError(
            f"Draft gate refused: first hashtag for '{account}' must be {expected_first} "
            f"(got {tags[0]})."
        )
    internal_hit = INTERNAL_TAG_RE.search(text)
    if internal_hit:
        raise TikTokDraftGateError(
            f"Draft gate refused: internal tag {internal_hit.group(0)!r} must not appear in public description."
        )
    checker = check_post_text_fn or _default_check_post_text
    ok, msg = checker(text)
    if not ok:
        raise TikTokDraftGateError(
            f"Draft gate refused by check-post-text.sh --mode social: {msg}"
        )
    return tags


REQUESTER_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BARE_SID_RE = re.compile(r"^[A-Za-z0-9]{4,32}$")


def resolve_requester_session(
    req_role: str = "cmo",
    explicit_session: str | None = None,
    *,
    locks_dir: Path | None = None,
) -> str:
    """Resolve Stage 3 copy_post requester session: explicit -> CXO_SESSION_ID -> active lock -> fallback."""
    role = (req_role or "cmo").strip().lower()
    if explicit_session is not None and explicit_session.strip():
        explicit = explicit_session.strip()
        if not REQUESTER_SESSION_RE.fullmatch(explicit):
            raise ValueError(f"Invalid requester_session: {explicit!r}")
        if explicit.startswith(f"{role}-") or "-" in explicit:
            return explicit
        return f"{role}-{explicit}"

    cxo_sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
    if cxo_sid and REQUESTER_SESSION_RE.fullmatch(cxo_sid):
        return cxo_sid if cxo_sid.startswith(f"{role}-") else f"{role}-{cxo_sid}"

    lock_dirs = [locks_dir] if locks_dir is not None else [
        ROOT / "state" / "locks",
        CANONICAL_CALLBACK_DIR.parent / "locks",
    ]
    role_prefixed_re = re.compile(rf"^{re.escape(role)}-[A-Za-z0-9._-]{{4,64}}$")
    for ldir in lock_dirs:
        lock_file = ldir / f"{role}-active"
        if not lock_file.is_file():
            continue
        try:
            raw = lock_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        tok = raw.split()[0] if raw else ""
        if tok and REQUESTER_SESSION_RE.fullmatch(tok):
            if role_prefixed_re.fullmatch(tok):
                return tok
            if _BARE_SID_RE.fullmatch(tok):
                return f"{role}-{tok}"

    return f"{role}-tiktok-post"


def emit_copy_post_card(
    *,
    account: str,
    cover_path: Path,
    title: str,
    description: str,
    publish_id: str,
    ep: str = "",
    timing_post: str = DEFAULT_TIMING_POST,
    requester_session: str | None = None,
    run_cmd_fn: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> str:
    """Create quiet Stage 3 `/run` `copy_post` card matching `bl_flow_manager.raise_stage3_copy_post_card`."""
    acc = (account or DEFAULT_ACCOUNT).strip().lower()
    ch_name = CHANNEL_LABELS.get(acc, acc)
    ep_disp = _format_ep_label(ep) or "DRAFT"
    project = DEFAULT_PROJECTS.get(acc, re.sub(r"[^A-Za-z0-9_-]+", "", acc) or "MoonieXPoster")
    clean_title = (title or "").strip()
    clean_desc = (description or "").strip()
    if clean_title and not clean_desc.startswith(clean_title):
        caption_text = f"{clean_title}\n\n{clean_desc}".strip()
    else:
        caption_text = clean_desc or clean_title
    card_title = (clean_title or ep_disp)[:120]

    fields: dict[str, str] = {
        "title": card_title,
        "channel": ch_name,
        "episode": ep_disp,
        "timing_post": (timing_post or DEFAULT_TIMING_POST).strip(),
        "caption_text": caption_text,
    }
    if publish_id:
        fields["publish_id"] = publish_id

    cxo_role = (os.environ.get("CXO_ROLE") or "cmo").strip().lower()
    req_role = cxo_role if cxo_role in ("cmo", "project_head", "cto", "cgo", "cfo", "coo") else "cmo"
    req_session = resolve_requester_session(req_role, requester_session)

    env = os.environ.copy()
    env["AGY_NO_WATCH"] = "1"
    env.setdefault("RUN_INBOX_URL", "https://terminal.mooniex.com:8443")

    cmd = [
        "bash", str(ORG_PYTHON_SH), str(ASK_RUN_PY), "ask",
        "--host", "contabo",
        "--session", req_session,
        "--role", req_role,
        "--project", project,
        "--lane", "cmo",
        "--template", "copy_post",
        "--fields", json.dumps(fields, ensure_ascii=False),
        "--quiet",
        "--what", f"โพสต์ [{ch_name}] {ep_disp} ({fields['timing_post']})"[:40],
        "--does", "บันทึกรูปปก + คัดลอกข้อความโพสต์ TikTok แล้วกดยืนยัน"[:70],
        "--impact", "ยืนยันโพสต์แล้วปิดการ์ดแบบเงียบ ไม่ปลุก CMO"[:70],
        "--question", f"พร้อมโพสต์ [{ch_name}] {ep_disp} ({fields['timing_post']})"[:88],
        "--why", card_title[:85],
        "--option", "ยืนยันโพสต์ลง TikTok แล้ว (กดหลังโพสต์จริง)",
        "--option", "ขอแก้ไขแคปชันหรือปก",
        "--recommended", "1",
        "--expires-h", "168",
        "--media", str(cover_path),
    ]
    runner = run_cmd_fn or subprocess.run
    proc = runner(cmd, cwd=str(ROOT), env=env, text=True, capture_output=True)
    if proc.returncode != 0:
        raise TikTokError(
            f"ask_run copy_post failed ({proc.returncode}): "
            f"{(proc.stderr or '').strip()} {(proc.stdout or '').strip()}"
        )
    m = RUN_CARD_ID_RE.search(proc.stdout or "")
    if not m:
        raise TikTokError(f"No Q-id in ask_run copy_post output: {(proc.stdout or '').strip()}")
    return m.group(1)


def query_creator_info(
    account: str = DEFAULT_ACCOUNT,
    *,
    state_dir: Path | None = None,
    http_fn: HttpFunc | None = None,
) -> dict[str, Any]:
    """Call `POST /v2/post/publish/creator_info/query/` and return `data`.

    Auto-refreshes once via `refresh_tokens()` if TikTok returns HTTP 401 or `access_token_invalid`.
    """
    if http_fn is None:
        http_fn = _http_request
    tokens = load_tokens(account, state_dir=state_dir)
    access_token = str(tokens.get("access_token") or "").strip()
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    if not access_token:
        raise TikTokConfigError(f"Stored token file for '{account}' has no access_token")

    def _call(tok: str, rtok: str) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        status, _, raw = http_fn("POST", CREATOR_INFO_URL, headers, b"{}")
        payload = _parse_json_response(
            status, raw, "creator_info/query", extra_secrets=(tok, rtok)
        )
        return _check_v2_api_error(
            status, payload, "creator_info/query", extra_secrets=(tok, rtok)
        )

    try:
        return _call(access_token, refresh_token)
    except TikTokAPIError as exc:
        if not (_is_auth_expired_error(exc) and refresh_token):
            raise
        new_access, new_refresh = _refresh_once(
            account, state_dir=state_dir, http_fn=http_fn, current_refresh_token=refresh_token
        )
        return _call(new_access, new_refresh)


def _record_draft_event(
    account: str,
    *,
    kind: str,
    publish_id: str,
    copy_post_card_id: str = "",
    ep: str = "",
    state_dir: Path | None = None,
) -> None:
    """Append a zero-PII draft submission record so shared 24h draft counts and copy_post reconciliation stay linked."""
    try:
        path = _resolve_state_dir(state_dir) / "drafts.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "account": str(account or "").strip().lower(),
            "kind": kind,
            "publish_id": str(publish_id or ""),
        }
        if copy_post_card_id:
            row["copy_post_card_id"] = str(copy_post_card_id)
        if ep:
            row["ep"] = str(ep)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def verify_creator_account_match(
    account: str,
    *,
    state_dir: Path | None = None,
    http_fn: HttpFunc | None = None,
    expected_handles: dict[str, str] | None = None,
    incident_state_dir: Path | None = None,
    pipe_id: str = "tiktok_post",
) -> dict[str, Any]:
    """P2 guard: check paused state and assert ``creator_username`` matches ``account`` before upload."""
    from lib.send_incidents import is_pipe_paused, verify_tiktok_creator_handle

    if is_pipe_paused(pipe_id, state_dir=incident_state_dir):
        raise TikTokAPIError(f"Pipe '{pipe_id}' is paused due to a prior send incident")
    data = query_creator_info(account, state_dir=state_dir, http_fn=http_fn)
    returned_username = str(data.get("creator_username") or "")
    ok, msg = verify_tiktok_creator_handle(
        account=account,
        returned_username=returned_username,
        expected_handles=expected_handles,
        state_dir=incident_state_dir,
        pipe_id=pipe_id,
    )
    if not ok:
        raise TikTokAPIError(f"Pre-send creator handle check refused: {msg}")
    return data


# ── 4. post (Direct Post / Inbox Draft, chunk math, status polling) ──────────

def compute_chunks(video_size: int, chunk_size: int = DEFAULT_CHUNK_SIZE) -> ChunkPlan:
    """Compute TikTok Content Posting API chunk plan per the official Media Transfer Guide.

    Rules from `developers.tiktok.com/doc/content-posting-api-media-transfer-guide`:
    - `video_size` > 0.
    - Videos smaller than 5 MB (`MIN_CHUNK_SIZE`) must be uploaded whole in 1 chunk:
      `chunk_size = video_size`, `total_chunk_count = 1`.
    - Otherwise each chunk must be between 5 MB and 64 MB (`MAX_CHUNK_SIZE`).
      If `video_size < chunk_size`, `chunk_size = video_size` and `total_chunk_count = 1`.
    - When `video_size >= chunk_size`, `total_chunk_count = video_size // chunk_size`
      (rounded down to the nearest integer). Any leftover bytes (`video_size % chunk_size`)
      are merged into the final chunk, which may be up to 128 MB (`MAX_FINAL_CHUNK_SIZE`).
    - `1 <= total_chunk_count <= 1000`.
    """
    if not isinstance(video_size, int) or video_size <= 0:
        raise ValueError("video_size must be a positive integer")
    if not isinstance(chunk_size, int) or chunk_size <= 0:
        raise ValueError("chunk_size must be a positive integer")

    if video_size < MIN_CHUNK_SIZE:
        eff_chunk_size = video_size
        total_chunks = 1
    else:
        if chunk_size < MIN_CHUNK_SIZE or chunk_size > MAX_CHUNK_SIZE:
            raise ValueError(
                f"chunk_size must be between {MIN_CHUNK_SIZE} (5 MiB) and {MAX_CHUNK_SIZE} (64 MiB)"
            )
        if video_size < chunk_size:
            eff_chunk_size = video_size
            total_chunks = 1
        else:
            eff_chunk_size = chunk_size
            total_chunks = video_size // eff_chunk_size
            if total_chunks > MAX_TOTAL_CHUNKS:
                raise ValueError(
                    f"total_chunk_count ({total_chunks}) exceeds maximum {MAX_TOTAL_CHUNKS}; "
                    f"increase chunk_size up to {MAX_CHUNK_SIZE}"
                )

    chunks: list[ChunkSpec] = []
    for idx in range(total_chunks):
        start = idx * eff_chunk_size
        if idx == total_chunks - 1:
            end = video_size - 1
        else:
            end = (idx + 1) * eff_chunk_size - 1
        spec = ChunkSpec(index=idx, start=start, end=end, total_size=video_size)
        if spec.size > MAX_FINAL_CHUNK_SIZE:
            raise ValueError(
                f"Final chunk size ({spec.size}) exceeds 128 MiB limit ({MAX_FINAL_CHUNK_SIZE})"
            )
        chunks.append(spec)

    return ChunkPlan(
        video_size=video_size,
        chunk_size=eff_chunk_size,
        total_chunk_count=total_chunks,
        chunks=chunks,
    )


def build_init_payload(
    plan: ChunkPlan,
    *,
    caption: str = "",
    draft: bool = False,
    privacy_level: str = DEFAULT_PRIVACY_LEVEL,
) -> dict[str, Any]:
    """Build JSON request body for `/v2/post/publish/video/init/` (Direct Post)
    or `/v2/post/publish/inbox/video/init/` (`--draft`)."""
    source_info = {
        "source": "FILE_UPLOAD",
        "video_size": plan.video_size,
        "chunk_size": plan.chunk_size,
        "total_chunk_count": plan.total_chunk_count,
    }
    if draft:
        return {"source_info": source_info}
    post_info = {
        "title": caption,
        "privacy_level": privacy_level,
        "disable_comment": False,
        "disable_duet": False,
        "disable_stitch": False,
    }
    return {
        "post_info": post_info,
        "source_info": source_info,
    }


def poll_publish_status(
    publish_id: str,
    access_token: str,
    *,
    draft: bool = False,
    poll_interval_s: float = DEFAULT_STATUS_POLL_S,
    timeout_s: float = DEFAULT_STATUS_TIMEOUT_S,
    http_fn: HttpFunc | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Poll `POST /v2/post/publish/status/fetch/` until `PUBLISH_COMPLETE`
    (or `SEND_TO_USER_INBOX` in draft mode) or failure (`FAILED`)."""
    if http_fn is None:
        http_fn = _http_request
    if sleep_fn is None:
        sleep_fn = time.sleep
    if clock_fn is None:
        clock_fn = time.monotonic
    if not publish_id:
        raise ValueError("publish_id is required")

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    body = json.dumps({"publish_id": publish_id}).encode("utf-8")
    deadline = clock_fn() + max(0.0, float(timeout_s))

    terminal_success = {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"} if draft else {"PUBLISH_COMPLETE"}

    while True:
        status_code, _, raw = http_fn("POST", STATUS_FETCH_URL, headers, body)
        payload = _parse_json_response(
            status_code, raw, "status/fetch", extra_secrets=(access_token,)
        )
        data = _check_v2_api_error(
            status_code, payload, "status/fetch", extra_secrets=(access_token,)
        )
        current_status = str(data.get("status") or "").strip()
        if not current_status:
            raise TikTokAPIError("status/fetch response missing 'status' field")

        if current_status in terminal_success:
            return data
        if current_status == "FAILED" or current_status not in IN_PROGRESS_STATUSES:
            if current_status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX") and not draft:
                if current_status == "PUBLISH_COMPLETE":
                    return data
            return data

        now = clock_fn()
        if now >= deadline:
            raise TimeoutError(
                f"Timed out after {timeout_s}s polling status/fetch for publish_id={publish_id} "
                f"(last status={current_status})"
            )
        sleep_fn(min(poll_interval_s, deadline - now) if poll_interval_s > 0 else 0.0)


def post_video(
    account: str,
    file_path: Path,
    caption: str = "",
    *,
    draft: bool = False,
    privacy_level: str = DEFAULT_PRIVACY_LEVEL,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    poll_interval_s: float = DEFAULT_STATUS_POLL_S,
    poll_timeout_s: float = DEFAULT_STATUS_TIMEOUT_S,
    state_dir: Path | None = None,
    http_fn: HttpFunc | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
    verify_creator: bool | None = None,
    expected_handles: dict[str, str] | None = None,
    incident_state_dir: Path | None = None,
    pipe_id: str = "tiktok_post",
) -> tuple[str, dict[str, Any]]:
    """Initialize video post, upload chunks via PUT, and poll status/fetch.

    Returns `(publish_id, final_status_data)`.
    """
    do_verify = (http_fn is None) if verify_creator is None else bool(verify_creator)
    if http_fn is None:
        http_fn = _http_request
    validate_account(account)
    if do_verify:
        verify_creator_account_match(
            account,
            state_dir=state_dir,
            http_fn=http_fn,
            expected_handles=expected_handles,
            incident_state_dir=incident_state_dir,
            pipe_id=pipe_id,
        )
    video_path = Path(file_path)
    if not video_path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")
    video_size = video_path.stat().st_size
    plan = compute_chunks(video_size, chunk_size=chunk_size)

    tokens = load_tokens(account, state_dir=state_dir)
    access_token = str(tokens.get("access_token") or "").strip()
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    if not access_token:
        raise TikTokConfigError(f"Stored token file for '{account}' has no access_token")

    init_url = INBOX_VIDEO_INIT_URL if draft else DIRECT_POST_INIT_URL
    init_body_dict = build_init_payload(
        plan, caption=caption, draft=draft, privacy_level=privacy_level
    )
    init_body = json.dumps(init_body_dict, ensure_ascii=False).encode("utf-8")

    def _init_call(tok: str, rtok: str) -> dict[str, Any]:
        init_headers = {
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        status_code, _, raw = http_fn("POST", init_url, init_headers, init_body)
        init_payload = _parse_json_response(
            status_code, raw, "video/init", extra_secrets=(tok, rtok)
        )
        return _check_v2_api_error(
            status_code, init_payload, "video/init", extra_secrets=(tok, rtok)
        )

    try:
        init_data = _init_call(access_token, refresh_token)
    except TikTokAPIError as exc:
        if not (_is_auth_expired_error(exc) and refresh_token):
            raise
        access_token, refresh_token = _refresh_once(
            account, state_dir=state_dir, http_fn=http_fn, current_refresh_token=refresh_token
        )
        init_data = _init_call(access_token, refresh_token)

    publish_id = str(init_data.get("publish_id") or "").strip()
    upload_url = str(init_data.get("upload_url") or "").strip()
    if not publish_id or not upload_url:
        raise TikTokAPIError("video/init response missing 'publish_id' or 'upload_url'")

    with open(video_path, "rb") as f:
        for chunk in plan.chunks:
            f.seek(chunk.start)
            data_bytes = f.read(chunk.size)
            if len(data_bytes) != chunk.size:
                raise TikTokError(
                    f"Short read on {video_path.name} chunk {chunk.index}: "
                    f"expected {chunk.size} bytes, got {len(data_bytes)}"
                )
            put_headers = {
                "Content-Type": "video/mp4",
                "Content-Length": str(chunk.size),
                "Content-Range": chunk.content_range,
            }
            put_status, _, put_raw = http_fn("PUT", upload_url, put_headers, data_bytes)
            if put_status < 200 or put_status >= 300:
                raise TikTokAPIError(
                    _redact(
                        f"Chunk {chunk.index + 1}/{plan.total_chunk_count} PUT failed "
                        f"with HTTP {put_status}",
                        (access_token, upload_url),
                    ),
                    status_code=put_status,
                )

    try:
        final_data = poll_publish_status(
            publish_id,
            access_token,
            draft=draft,
            poll_interval_s=poll_interval_s,
            timeout_s=poll_timeout_s,
            http_fn=http_fn,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
    except TikTokAPIError as exc:
        if not (_is_auth_expired_error(exc) and refresh_token):
            raise
        access_token, refresh_token = _refresh_once(
            account, state_dir=state_dir, http_fn=http_fn, current_refresh_token=refresh_token
        )
        final_data = poll_publish_status(
            publish_id,
            access_token,
            draft=draft,
            poll_interval_s=poll_interval_s,
            timeout_s=poll_timeout_s,
            http_fn=http_fn,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
    return publish_id, final_data


# ── 5. post-photo (Photo Post via PULL_FROM_URL staging) ─────────────────────

def validate_base_url(base_url: str) -> str:
    """Validate that `base_url` is a clean `https://` URL prefix for TikTok PULL_FROM_URL."""
    url = (base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"base_url must be an https:// URL (got {base_url!r})")
    if parsed.query or parsed.fragment:
        raise ValueError(f"base_url must not contain query or fragment (got {base_url!r})")
    return url


def validate_image_paths(images: Iterable[Path | str]) -> list[Path]:
    """Validate photo carousel input paths and enforce TikTok's 35-image cap."""
    raw_list = list(images)
    if not raw_list:
        raise ValueError("At least 1 image is required")
    if len(raw_list) > MAX_PHOTO_IMAGES:
        raise ValueError(
            f"Too many images ({len(raw_list)}); TikTok allows at most {MAX_PHOTO_IMAGES}"
        )
    validated: list[Path] = []
    for item in raw_list:
        if isinstance(item, str) and (not item.strip() or "\x00" in item):
            raise ValueError(f"Invalid image path: {item!r}")
        p = Path(item)
        if "\x00" in str(p):
            raise ValueError(f"Invalid image path containing NUL byte: {p!r}")
        if not p.exists():
            raise FileNotFoundError(f"Image file not found: {p}")
        if p.is_dir():
            raise ValueError(f"Image path is a directory, not a file: {p}")
        if not p.is_file():
            raise ValueError(f"Image path is not a regular file: {p}")
        suffix = p.suffix.lower()
        if suffix not in ALLOWED_IMAGE_SUFFIXES:
            raise ValueError(
                f"Unsupported image extension '{p.suffix}' for {p.name}; "
                f"allowed: {', '.join(sorted(ALLOWED_IMAGE_SUFFIXES))}"
            )
        if p.stat().st_size <= 0:
            raise ValueError(f"Image file is empty (0 bytes): {p}")
        validated.append(p)
    return validated


def stage_photo_images(
    images: Iterable[Path | str],
    *,
    base_url: str = DEFAULT_MEDIA_BASE_URL,
    media_dir: Path | None = None,
    token: str | None = None,
) -> tuple[Path, list[str]]:
    """Stage images into `state/tiktok-media/<token>/NN.<ext>` by copying (never symlinking).

    Sets directory permissions to `0755` and each staged file to `0644`.
    Returns `(token_dir, staged_urls)`.
    """
    validated = validate_image_paths(images)
    clean_base = validate_base_url(base_url)
    tok = validate_state(token) if token is not None else validate_state(secrets.token_urlsafe(24))

    media_root = _resolve_media_dir(media_dir)
    media_root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(media_root, 0o755)
    except OSError:
        pass

    token_dir = media_root / tok
    token_dir.mkdir(parents=True, exist_ok=False)
    try:
        os.chmod(token_dir, 0o755)
        urls: list[str] = []
        for idx, src in enumerate(validated, start=1):
            ext = src.suffix.lower()
            name = f"{idx:02d}{ext}"
            dst = token_dir / name
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o644)
            urls.append(f"{clean_base}/{tok}/{name}")
    except Exception:
        shutil.rmtree(token_dir, ignore_errors=True)
        raise
    return token_dir, urls


def build_photo_init_payload(
    photo_images: list[str],
    *,
    title: str = "",
    description: str = "",
    cover_index: int = 0,
    draft: bool = True,
    privacy_level: str = DEFAULT_PRIVACY_LEVEL,
) -> dict[str, Any]:
    """Build JSON request body for `POST /v2/post/publish/content/init/` (Photo Post).

    Exact field names from TikTok's Content Posting API Photo Post docs
    (`developers.tiktok.com/doc/content-posting-api-reference-photo-post`):
    - `media_type`: `"PHOTO"`
    - `post_mode`: `"MEDIA_UPLOAD"` (draft/inbox) or `"DIRECT_POST"`
    - `post_info`: `title`, `description` (plus `privacy_level`, `disable_comment` for `DIRECT_POST`)
    - `source_info`: `source` (`"PULL_FROM_URL"`), `photo_cover_index`, `photo_images`
    """
    if not photo_images:
        raise ValueError("photo_images must contain at least one image URL")
    if len(photo_images) > MAX_PHOTO_IMAGES:
        raise ValueError(
            f"Too many images ({len(photo_images)}); TikTok allows at most {MAX_PHOTO_IMAGES}"
        )
    if (
        not isinstance(cover_index, int)
        or isinstance(cover_index, bool)
        or cover_index < 0
        or cover_index >= len(photo_images)
    ):
        raise ValueError(
            f"photo_cover_index ({cover_index}) must be between 0 and {len(photo_images) - 1}"
        )
    source_info: dict[str, Any] = {
        "source": "PULL_FROM_URL",
        "photo_cover_index": cover_index,
        "photo_images": list(photo_images),
    }
    post_info: dict[str, Any] = {
        "title": title,
        "description": description,
    }
    if draft:
        post_mode = "MEDIA_UPLOAD"
    else:
        post_mode = "DIRECT_POST"
        post_info["privacy_level"] = privacy_level
        post_info["disable_comment"] = False
    return {
        "post_info": post_info,
        "source_info": source_info,
        "post_mode": post_mode,
        "media_type": "PHOTO",
    }


def _read_description(description: str | None, description_file: Path | None) -> str:
    if description is not None and description_file is not None:
        raise ValueError("Specify either --description or --description-file, not both")
    if description_file is not None:
        path = Path(description_file)
        if not path.exists():
            raise FileNotFoundError(f"Description file not found: {path}")
        if not path.is_file():
            raise ValueError(f"Description path is not a regular file: {path}")
        return path.read_text(encoding="utf-8").strip()
    return description or ""


def post_photo(
    account: str,
    images: Iterable[Path | str],
    *,
    title: str = "",
    description: str = "",
    cover_index: int = 0,
    draft: bool = True,
    privacy_level: str = DEFAULT_PRIVACY_LEVEL,
    base_url: str = DEFAULT_MEDIA_BASE_URL,
    keep: bool = False,
    poll_interval_s: float = DEFAULT_STATUS_POLL_S,
    poll_timeout_s: float = DEFAULT_STATUS_TIMEOUT_S,
    state_dir: Path | None = None,
    media_dir: Path | None = None,
    http_fn: HttpFunc | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
    verify_creator: bool | None = None,
    expected_handles: dict[str, str] | None = None,
    incident_state_dir: Path | None = None,
    pipe_id: str = "tiktok_post",
) -> tuple[str, dict[str, Any], int]:
    """Stage images, POST `/v2/post/publish/content/init/`, poll status, and clean up.

    Returns `(publish_id, final_status_data, n_images)`.
    Raises `TikTokUrlOwnershipError` (exit 3 in CLI) without retrying if TikTok
    reports `url_ownership_unverified` (or similar prefix verification error).
    """
    do_verify = (http_fn is None) if verify_creator is None else bool(verify_creator)
    if http_fn is None:
        http_fn = _http_request
    validate_account(account)
    validated_images = validate_image_paths(images)
    n_images = len(validated_images)
    if (
        not isinstance(cover_index, int)
        or isinstance(cover_index, bool)
        or cover_index < 0
        or cover_index >= n_images
    ):
        raise ValueError(
            f"cover_index ({cover_index}) must be between 0 and {n_images - 1}"
        )
    clean_base = validate_base_url(base_url)

    tokens = load_tokens(account, state_dir=state_dir)
    access_token = str(tokens.get("access_token") or "").strip()
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    if not access_token:
        raise TikTokConfigError(f"Stored token file for '{account}' has no access_token")

    if do_verify:
        verify_creator_account_match(
            account,
            state_dir=state_dir,
            http_fn=http_fn,
            expected_handles=expected_handles,
            incident_state_dir=incident_state_dir,
            pipe_id=pipe_id,
        )

    token_dir, photo_urls = stage_photo_images(
        validated_images,
        base_url=clean_base,
        media_dir=media_dir,
    )
    try:
        init_body_dict = build_photo_init_payload(
            photo_urls,
            title=title,
            description=description,
            cover_index=cover_index,
            draft=draft,
            privacy_level=privacy_level,
        )
        init_body = json.dumps(init_body_dict, ensure_ascii=False).encode("utf-8")

        def _photo_init(tok: str, rtok: str) -> dict[str, Any]:
            init_headers = {
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json; charset=UTF-8",
            }
            status_code, _, raw = http_fn("POST", CONTENT_INIT_URL, init_headers, init_body)
            init_payload = _parse_json_response(
                status_code, raw, "content/init", extra_secrets=(tok, rtok)
            )
            return _check_v2_api_error(
                status_code, init_payload, "content/init", extra_secrets=(tok, rtok)
            )

        try:
            init_data = _photo_init(access_token, refresh_token)
        except TikTokAPIError as exc:
            if _is_url_ownership_error(exc.error_code, str(exc)):
                raise TikTokUrlOwnershipError(
                    _redact(
                        f"TikTok rejected PULL_FROM_URL because URL prefix {clean_base!r} "
                        f"is not verified (code={exc.error_code}): verify the URL prefix in "
                        f"the TikTok Developer Portal before retrying. ({exc})",
                        (access_token, refresh_token),
                    ),
                    status_code=exc.status_code,
                    error_code=exc.error_code,
                    log_id=exc.log_id,
                ) from exc
            if not (_is_auth_expired_error(exc) and refresh_token):
                raise
            access_token, refresh_token = _refresh_once(
                account, state_dir=state_dir, http_fn=http_fn, current_refresh_token=refresh_token
            )
            init_data = _photo_init(access_token, refresh_token)

        publish_id = str(init_data.get("publish_id") or "").strip()
        if not publish_id:
            raise TikTokAPIError("content/init response missing 'publish_id'")

        try:
            final_data = poll_publish_status(
                publish_id,
                access_token,
                draft=draft,
                poll_interval_s=poll_interval_s,
                timeout_s=poll_timeout_s,
                http_fn=http_fn,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
        except TikTokAPIError as exc:
            if not (_is_auth_expired_error(exc) and refresh_token):
                raise
            access_token, refresh_token = _refresh_once(
                account, state_dir=state_dir, http_fn=http_fn, current_refresh_token=refresh_token
            )
            final_data = poll_publish_status(
                publish_id,
                access_token,
                draft=draft,
                poll_interval_s=poll_interval_s,
                timeout_s=poll_timeout_s,
                http_fn=http_fn,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
        if str(final_data.get("status") or "").strip() == "FAILED":
            fail_reason = str(final_data.get("fail_reason") or "").strip()
            if _is_url_ownership_error(fail_reason, fail_reason):
                raise TikTokUrlOwnershipError(
                    _redact(
                        f"TikTok rejected PULL_FROM_URL because URL prefix {clean_base!r} "
                        f"is not verified (fail_reason={fail_reason}): verify the URL prefix in "
                        f"the TikTok Developer Portal before retrying.",
                        (access_token, refresh_token),
                    ),
                    error_code=fail_reason or "url_ownership_unverified",
                )
        return publish_id, final_data, n_images
    finally:
        if not keep:
            shutil.rmtree(token_dir, ignore_errors=True)


# ── CLI commands ─────────────────────────────────────────────────────────────

def cmd_auth_url(args: argparse.Namespace) -> int:
    url, _, _ = build_auth_url(
        account=args.account,
        state=args.state,
        redirect_uri=args.redirect_uri,
        scopes=args.scopes,
        state_dir=args.state_dir,
    )
    print(url)
    return 0


def cmd_callback_file(args: argparse.Namespace) -> int:
    path = callback_state_path(args.state, state_dir=args.state_dir)
    print(path)
    return 0


def cmd_exchange(args: argparse.Namespace) -> int:
    record = exchange_code(
        args.state,
        account=args.account,
        timeout_s=args.timeout,
        poll_interval_s=args.poll_interval,
        state_dir=args.state_dir,
    )
    print(f"account: {record['account']}")
    print(f"open_id: {record['open_id']}")
    print(f"expiry: {record['expiry']}")
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    record = refresh_tokens(
        account=args.account,
        state_dir=args.state_dir,
    )
    print(f"account: {record['account']}")
    print(f"open_id: {record['open_id']}")
    print(f"expiry: {record['expiry']}")
    return 0


def cmd_creator_info(args: argparse.Namespace) -> int:
    data = query_creator_info(
        account=args.account,
        state_dir=args.state_dir,
    )
    nickname = data.get("creator_nickname", "")
    privacy_opts = data.get("privacy_level_options", [])
    max_dur = data.get("max_video_post_duration_sec", "")
    if isinstance(privacy_opts, list):
        privacy_str = ",".join(str(x) for x in privacy_opts)
    else:
        privacy_str = str(privacy_opts)
    print(f"creator_nickname: {nickname}")
    print(f"privacy_level_options: {privacy_str}")
    print(f"max_video_post_duration_sec: {max_dur}")
    return 0


def _resolve_post_description(args: argparse.Namespace) -> str:
    desc = getattr(args, "description", None)
    desc_file = getattr(args, "description_file", None)
    if desc is not None and desc_file is not None:
        raise TikTokDraftGateError("Specify either --description or --description-file, not both")
    if desc_file is not None:
        try:
            return _read_description(None, desc_file)
        except (FileNotFoundError, ValueError) as exc:
            raise TikTokDraftGateError(str(exc)) from exc
    if desc is not None:
        return desc.strip()
    return (getattr(args, "caption", "") or "").strip()


def cmd_post(args: argparse.Namespace) -> int:
    use_draft_gate = bool(args.draft and not getattr(args, "called_by_flow_manager", False))
    cover_path: Path | None = None
    description = ""
    if use_draft_gate:
        cover_path = validate_draft_cover(getattr(args, "cover", None))
        description = _resolve_post_description(args)
        validate_draft_description(args.account, description)

    effective_caption = args.caption or description
    publish_id, final_data = post_video(
        account=args.account,
        file_path=args.file,
        caption=effective_caption,
        draft=args.draft,
        chunk_size=args.chunk_size,
        poll_interval_s=args.poll_interval,
        poll_timeout_s=args.poll_timeout,
        state_dir=args.state_dir,
    )
    final_status = str(final_data.get("status") or "")
    print(f"publish_id: {publish_id}")
    print(f"status: {final_status}")
    terminal_ok = {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"} if args.draft else {"PUBLISH_COMPLETE"}
    if final_status not in terminal_ok:
        return 1
    if use_draft_gate and cover_path is not None:
        card_id = emit_copy_post_card(
            account=args.account,
            cover_path=cover_path,
            title=getattr(args, "title", "") or "",
            description=description,
            publish_id=publish_id,
            ep=getattr(args, "ep", "") or "",
            timing_post=getattr(args, "timing_post", DEFAULT_TIMING_POST) or DEFAULT_TIMING_POST,
            requester_session=getattr(args, "requester_session", None),
        )
        _record_draft_event(
            args.account,
            kind="video",
            publish_id=publish_id,
            copy_post_card_id=card_id,
            ep=getattr(args, "ep", "") or "",
            state_dir=args.state_dir,
        )
        print(f"copy_post_card_id: {card_id}")
    return 0


def cmd_post_photo(args: argparse.Namespace) -> int:
    use_draft_gate = bool(args.draft and not getattr(args, "called_by_flow_manager", False))
    try:
        description = _read_description(args.description, args.description_file)
    except (FileNotFoundError, ValueError) as exc:
        if use_draft_gate:
            raise TikTokDraftGateError(str(exc)) from exc
        raise
    cover_path: Path | None = None
    if use_draft_gate:
        validated_images = validate_image_paths(args.images)
        if (
            not isinstance(args.cover_index, int)
            or isinstance(args.cover_index, bool)
            or args.cover_index < 0
            or args.cover_index >= len(validated_images)
        ):
            raise ValueError(
                f"cover_index ({args.cover_index}) must be between 0 and {len(validated_images) - 1}"
            )
        cover_path = validated_images[args.cover_index]
        validate_draft_description(args.account, description)

    publish_id, final_data, n_images = post_photo(
        account=args.account,
        images=args.images,
        title=args.title,
        description=description,
        cover_index=args.cover_index,
        draft=args.draft,
        privacy_level=args.privacy_level,
        base_url=args.base_url,
        keep=args.keep,
        poll_interval_s=args.poll_interval,
        poll_timeout_s=args.poll_timeout,
        state_dir=args.state_dir,
        media_dir=args.media_dir,
    )
    final_status = str(final_data.get("status") or "")
    terminal_ok = {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"} if args.draft else {"PUBLISH_COMPLETE"}
    out_obj: dict[str, Any] = {
        "publish_id": publish_id,
        "status": final_status,
        "n_images": n_images,
    }
    if final_status in terminal_ok and use_draft_gate and cover_path is not None:
        card_id = emit_copy_post_card(
            account=args.account,
            cover_path=cover_path,
            title=args.title or "",
            description=description,
            publish_id=publish_id,
            ep=getattr(args, "ep", "") or "",
            timing_post=getattr(args, "timing_post", DEFAULT_TIMING_POST) or DEFAULT_TIMING_POST,
            requester_session=getattr(args, "requester_session", None),
        )
        _record_draft_event(
            args.account,
            kind="photo",
            publish_id=publish_id,
            copy_post_card_id=card_id,
            ep=getattr(args, "ep", "") or "",
            state_dir=args.state_dir,
        )
        out_obj["copy_post_card_id"] = card_id
    print(json.dumps(out_obj, ensure_ascii=False))
    return 0 if final_status in terminal_ok else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="TikTok Content Posting API v2 CLI (Login Kit + Direct Post / Draft)"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_auth = sub.add_parser("auth-url", help="Print Login Kit v2 authorize URL and save pending state")
    p_auth.add_argument("--account", default=DEFAULT_ACCOUNT)
    p_auth.add_argument("--state", default=None)
    p_auth.add_argument("--redirect-uri", default=DEFAULT_REDIRECT_URI)
    p_auth.add_argument("--scopes", default=DEFAULT_SCOPES)
    p_auth.add_argument("--state-dir", type=Path, default=None)
    p_auth.set_defaults(func=cmd_auth_url)

    p_cb = sub.add_parser("callback-file", help="Print expected Console callback file path for state")
    p_cb.add_argument("--state", required=True)
    p_cb.add_argument("--state-dir", type=Path, default=None)
    p_cb.set_defaults(func=cmd_callback_file)

    p_ex = sub.add_parser(
        "exchange",
        help="Wait for callback-<state>.json, exchange code for tokens, and delete callback file",
    )
    p_ex.add_argument("--state", required=True)
    p_ex.add_argument("--account", default=None)
    p_ex.add_argument("--timeout", type=float, default=DEFAULT_EXCHANGE_WAIT_S)
    p_ex.add_argument("--poll-interval", type=float, default=DEFAULT_EXCHANGE_POLL_S)
    p_ex.add_argument("--state-dir", type=Path, default=None)
    p_ex.set_defaults(func=cmd_exchange)

    p_ref = sub.add_parser("refresh", help="Refresh access_token and rotated refresh_token")
    p_ref.add_argument("--account", default=DEFAULT_ACCOUNT)
    p_ref.add_argument("--state-dir", type=Path, default=None)
    p_ref.set_defaults(func=cmd_refresh)

    p_ci = sub.add_parser(
        "creator-info",
        help="POST /v2/post/publish/creator_info/query/ and print nickname, privacy options, max duration",
    )
    p_ci.add_argument("--account", default=DEFAULT_ACCOUNT)
    p_ci.add_argument("--state-dir", type=Path, default=None)
    p_ci.set_defaults(func=cmd_creator_info)

    p_post = sub.add_parser(
        "post",
        help="Upload and post video via Direct Post (/v2/post/publish/video/init/) or --draft (/v2/post/publish/inbox/video/init/)",
    )
    p_post.add_argument("--account", default=DEFAULT_ACCOUNT)
    p_post.add_argument("--file", type=Path, required=True)
    p_post.add_argument("--caption", default="")
    p_post.add_argument("--cover", type=Path, default=None)
    p_post.add_argument("--description", default=None)
    p_post.add_argument("--description-file", type=Path, default=None)
    p_post.add_argument("--title", default="")
    p_post.add_argument("--ep", default="")
    p_post.add_argument("--timing-post", default=DEFAULT_TIMING_POST)
    p_post.add_argument("--requester-session", default=None)
    p_post.add_argument("--called-by-flow-manager", action="store_true")
    p_post.add_argument("--draft", action="store_true")
    p_post.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    p_post.add_argument("--poll-interval", type=float, default=DEFAULT_STATUS_POLL_S)
    p_post.add_argument("--poll-timeout", type=float, default=DEFAULT_STATUS_TIMEOUT_S)
    p_post.add_argument("--state-dir", type=Path, default=None)
    p_post.set_defaults(func=cmd_post)

    p_photo = sub.add_parser(
        "post-photo",
        help="Stage photos and post carousel via /v2/post/publish/content/init/ (PULL_FROM_URL)",
    )
    p_photo.add_argument("--account", default=DEFAULT_ACCOUNT)
    p_photo.add_argument("--draft", action="store_true")
    p_photo.add_argument("--images", nargs="+", action="extend", type=Path, required=True)
    p_photo.add_argument("--title", default="")
    p_photo.add_argument("--description", default=None)
    p_photo.add_argument("--description-file", type=Path, default=None)
    p_photo.add_argument("--ep", default="")
    p_photo.add_argument("--timing-post", default=DEFAULT_TIMING_POST)
    p_photo.add_argument("--requester-session", default=None)
    p_photo.add_argument("--called-by-flow-manager", action="store_true")
    p_photo.add_argument("--cover-index", type=int, default=0)
    p_photo.add_argument("--base-url", default=DEFAULT_MEDIA_BASE_URL)
    p_photo.add_argument("--privacy-level", default=DEFAULT_PRIVACY_LEVEL)
    p_photo.add_argument("--keep", action="store_true")
    p_photo.add_argument("--poll-interval", type=float, default=DEFAULT_STATUS_POLL_S)
    p_photo.add_argument("--poll-timeout", type=float, default=DEFAULT_STATUS_TIMEOUT_S)
    p_photo.add_argument("--state-dir", type=Path, default=None)
    p_photo.add_argument("--media-dir", type=Path, default=None)
    p_photo.set_defaults(func=cmd_post_photo)

    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except TikTokDraftGateError as exc:
        print(_redact(f"ERROR: {exc}"), file=sys.stderr)
        return DRAFT_GATE_EXIT_CODE
    except TikTokUrlOwnershipError as exc:
        print(_redact(f"ERROR: {exc}"), file=sys.stderr)
        return URL_OWNERSHIP_EXIT_CODE
    except Exception as exc:
        print(_redact(f"ERROR: {exc}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
