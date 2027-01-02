#!/usr/bin/env python3
"""TikTok DM real-bot test pipe (V1, CEO Q-20270101-0928-9976).

Drives Browser Home `tiktok-testviewer` (strictly `http://127.0.0.1:9273`, lock `home:contabo:9273`)
by reusing `tools/bl_dm/browser.py` (`BlDmBrowser`) and `tools/bl_dm/channel.py` (`ChannelSettings`)
without modifying live bot code or `config/tiktok-keywords.yaml`.

Usage (dry-run by default; no CLI flags may override port, viewer config, or state dir):
  python -m tools.dm_test_pipe send --channel black_liquidity|mypasakon --text '...' [--live]

Safety invariants (all refused BEFORE touching Browser Home or `home_lock`):
  - Source CDP is hardcoded to loopback `http://127.0.0.1:9273` (`port == 9273`, `home:contabo:9273`).
  - Target channel must be strictly `black_liquidity` or `mypasakon`.
  - Viewer handle is NEVER stored in this public repo or printed in stdout/stderr; read from
    `/opt/MoonieXHQ/Work/dm-test/viewer.json` (regular non-symlink file, mode `0600` strictly).
  - Signed-in TikTok profile handle on port `9273` is verified against `viewer_handle` (and rejected
    if it equals either org channel or cannot be read) BEFORE sending.
  - Live mode requires `check_live_gate(state_dir, env)` (`BL_DM_LIVE=1` + `<state>/LIVE_APPROVED`),
    and refuses with exit 2 whenever sticky `<state>/STOPPED` exists.
  - Persistent pacing ledger (`<state>/send_log.jsonl`, `0600` + `flock`): records `status=attempt`
    BEFORE `send_dm`, then appends `event=result` without double-counting. Corrupt/unreadable log
    fails closed (exit 2). >= 45s gap, <= 20 attempts/hour.
  - CAPTCHA / verification wall / sign-out / rate-limit notice writes sticky `<state>/STOPPED`
    and stops immediately (exit 4); never solved or retried.

Exit codes:
  0  ok (dry-run ready, or live send exactly matched expected dm_reply / no expected reply)
  2  refused before send (bad target/port, viewer config/mismatch, STOPPED latch, live gate,
     pacing/corrupt log, LiveGateBlocked, DmRefused, HomeLockHeld)
  3  live send failed comparison (missing/extra/out-of-order bubbles, timeout, brand leak) or error
  4  stopped immediately on CAPTCHA, verification wall, login wall, or TikTok rate-limit warning
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import clip_keywords  # noqa: E402
from lib.brand_isolation import brand_leaks  # noqa: E402
from tools.bl_dm import browser as dm_browser  # noqa: E402
from tools.bl_dm import channel as dm_channel  # noqa: E402
from tools.home_lock import HomeLockHeld, HubError as HomeLockHubError  # noqa: E402

ALLOWED_CDP_PORT = 9273
ALLOWED_CDP_URL = f"http://127.0.0.1:{ALLOWED_CDP_PORT}"
ALLOWED_HOME_LOCK_KEY = f"home:contabo:{ALLOWED_CDP_PORT}"
ALLOWED_TARGET_CHANNELS: frozenset[str] = frozenset({"black_liquidity", "mypasakon"})
FORBIDDEN_VIEWER_HANDLES: frozenset[str] = frozenset({
    dm_channel.BLACK_LIQUIDITY_CHANNEL.self_handle.strip().lstrip("@").lower(),
    dm_channel.MYPASAKON_CHANNEL.self_handle.strip().lstrip("@").lower(),
})

DEFAULT_WORK_DIR = Path("/opt/MoonieXHQ/Work/dm-test")
DEFAULT_VIEWER_CONFIG = DEFAULT_WORK_DIR / "viewer.json"
DEFAULT_STATE_DIR = DEFAULT_WORK_DIR / "state"
SEND_LOG_FILENAME = "send_log.jsonl"
STOPPED_FILENAME = "STOPPED"

MIN_GAP_S = 45.0
MAX_PER_HOUR = 20
HOUR_WINDOW_S = 3600.0

DEFAULT_WAIT_TIMEOUT_BY_CHANNEL: dict[str, float] = {
    "black_liquidity": 1200.0,
    "mypasakon": 2700.0,
}
DEFAULT_WAIT_TIMEOUT_S = 1200.0
DEFAULT_SETTLE_S = 12.0
DEFAULT_POLL_S = 20.0

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_FAILED = 3
EXIT_STOPPED_WARNING = 4

_HANDLE_RE = re.compile(r"^[A-Za-z0-9_.]{2,64}$")
_SAFE_REASON_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_SAFE_STAGE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,48}$")
_DM_REFUSED_STAGE_MAP: tuple[tuple[str, str], ...] = (
    ("page_slow_msg_btn", "page_slow_msg_btn"),
    ("page_slow_chat_ui", "page_slow_chat_ui"),
    ("page_slow", "page_slow"),
    ("frame_loading", "frame_loading"),
    ("no message button", "no_msg_btn"),
    ("no_msg_btn", "no_msg_btn"),
    ("not the message control", "not_msg_control"),
    ("follow_forbidden", "follow_forbidden"),
    ("0 follow", "follow_forbidden"),
    ("dms closed", "dm_closed"),
    ("closed_notice", "dm_closed"),
    ("privacy_settings_block_dm", "privacy_settings_block_dm"),
    ("dm_privacy_blocked", "dm_privacy_blocked"),
    ("send_failure_detected", "send_failure_detected"),
    ("chat_bottom_locked", "chat_bottom_locked"),
    ("thread_unreadable", "thread_unreadable"),
    ("signedout", "signed_out"),
    ("verificationwall", "verification_wall"),
)
_STEP_FAILED_STAGE_MAP: tuple[tuple[str, str], ...] = (
    ("page_slow_chat_ui", "page_slow_chat_ui"),
    ("page_slow_msg_btn", "page_slow_msg_btn"),
    ("0 parts", "zero_parts_transmitted"),
    ("zero_parts_transmitted", "zero_parts_transmitted"),
    ("dm_open", "click_dm_open"),
    ("dm_composer", "click_dm_composer"),
    ("dm_send", "click_dm_send"),
    ("frame_loading", "frame_loading"),
)


def _map_stage_allowlist(detail: str, table: tuple[tuple[str, str], ...]) -> str | None:
    low = str(detail or "").strip().lower()
    if not low:
        return None
    for needle, code in table:
        if needle in low and _SAFE_STAGE_RE.fullmatch(code):
            return code
    return None


def _map_dm_refused_stage(detail: str) -> str | None:
    """Map `DmRefused.detail` strictly through a closed allowlist (never echoes DOM/URL/handles)."""
    return _map_stage_allowlist(detail, _DM_REFUSED_STAGE_MAP)


def _map_step_failed_stage(detail: str) -> str | None:
    """Map `StepFailed` message strictly through a closed allowlist (never echoes DOM/URL/handles)."""
    return _map_stage_allowlist(detail, _STEP_FAILED_STAGE_MAP)
_SAFE_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
CASE_SEPARATOR_PREFIX = "===DM-TEST-CASE:"
CASE_SEPARATOR_RE = re.compile(r"^\s*===DM-TEST-CASE:([A-Za-z0-9_.-]{1,40})===\s*$")
_THAI_DIGIT_TRANS = str.maketrans("0123456789", "๐๑๒๓๔๕๖๗๘๙")
SUITE_PATTERNS: tuple[str, ...] = (
    "exact",
    "spaces",
    "polite_suffix",
    "typo",
    "thai_digits",
    "mixed_sentence",
    "greet_then_keyword",
    "repeat",
    "two_keywords",
    "follow_up",
)

_JS_READ_SIGNED_IN_HANDLE = """
() => {
  try {
    const u = window.__UNIVERSAL_DATA_FOR_REHYDRATION__;
    const id1 = u && u.__DEFAULT_SCOPE__ && u.__DEFAULT_SCOPE__['webapp.app-context']
      && u.__DEFAULT_SCOPE__['webapp.app-context'].user
      && u.__DEFAULT_SCOPE__['webapp.app-context'].user.uniqueId;
    if (typeof id1 === 'string' && id1.trim()) return id1.trim();
  } catch (_) {}
  try {
    const s1 = document.querySelector('script#__UNIVERSAL_DATA_FOR_REHYDRATION__');
    if (s1 && s1.textContent) {
      const p1 = JSON.parse(s1.textContent);
      const id2 = p1 && p1.__DEFAULT_SCOPE__ && p1.__DEFAULT_SCOPE__['webapp.app-context']
        && p1.__DEFAULT_SCOPE__['webapp.app-context'].user
        && p1.__DEFAULT_SCOPE__['webapp.app-context'].user.uniqueId;
      if (typeof id2 === 'string' && id2.trim()) return id2.trim();
    }
  } catch (_) {}
  try {
    const s2 = document.querySelector('script#SIGI_STATE');
    if (s2 && s2.textContent) {
      const p2 = JSON.parse(s2.textContent);
      const id3 = p2 && p2.AppContext && p2.AppContext.appContext
        && p2.AppContext.appContext.user
        && p2.AppContext.appContext.user.uniqueId;
      if (typeof id3 === 'string' && id3.trim()) return id3.trim();
    }
  } catch (_) {}
  try {
    const nav = document.querySelector('[data-e2e="nav-profile"]');
    const href = nav && nav.getAttribute ? (nav.getAttribute('href') || '') : '';
    const m = href.match(/\\/@([A-Za-z0-9_.]+)/);
    if (m && m[1]) return m[1];
  } catch (_) {}
  return '';
}
"""


class PipeRefused(ValueError):
    """Raised BEFORE sending (message is always hardcoded and handle-free)."""


class SourcePortRefused(PipeRefused):
    """Source CDP URL/port/lock is not `http://127.0.0.1:9273` (`home:contabo:9273`)."""


class TargetRefused(PipeRefused):
    """Target channel is not one of the two allowed MoonieX channels."""


class ViewerConfigError(PipeRefused):
    """Viewer handle config is missing, symlinked, insecurely permissioned, or malformed."""


class SignedInAccountRefused(PipeRefused):
    """Signed-in account on port 9273 could not be verified as the configured test viewer."""


class StoppedLatchRefused(PipeRefused):
    """Sticky `state/STOPPED` exists until a human inspects and deletes it."""


class PacingRefused(PipeRefused):
    """Send violates 45s gap / 20/hour cap, or `send_log.jsonl` is unreadable/corrupt."""


class CaptchaOrWarningStop(RuntimeError):
    """Immediate stop on CAPTCHA, verification wall, sign-out, or rate-limit banner."""


def _norm_spaces(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _utc_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def validate_target_channel(channel_slug: str) -> dm_channel.ChannelSettings:
    """Allow strictly `black_liquidity` or `mypasakon`; refuse anything else before browser."""
    slug = str(channel_slug or "").strip().lower()
    if slug not in ALLOWED_TARGET_CHANNELS:
        raise TargetRefused("target channel refused; allowed targets: black_liquidity, mypasakon")
    try:
        return dm_channel.resolve_channel(slug)
    except dm_channel.UnknownChannelError as exc:
        raise TargetRefused("target channel refused; unknown channel") from exc


def validate_source_port(
    *,
    cdp_url: str | None = None,
    cdp_port: int | None = None,
    home_lock_key: str | None = None,
) -> tuple[str, int, str]:
    """Allow strictly loopback `http://127.0.0.1:9273` and lock `home:contabo:9273`."""
    eff_url = (cdp_url or ALLOWED_CDP_URL).strip().rstrip("/")
    parsed = urlsplit(eff_url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1":
        raise SourcePortRefused("source CDP must be loopback http://127.0.0.1:9273")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise SourcePortRefused("source CDP URL must not contain path, query, or fragment")
    if parsed.port != ALLOWED_CDP_PORT:
        raise SourcePortRefused("source CDP port must be 9273")
    if cdp_port is not None and int(cdp_port) != ALLOWED_CDP_PORT:
        raise SourcePortRefused("source cdp_port must be 9273")
    eff_lock = (home_lock_key or ALLOWED_HOME_LOCK_KEY).strip()
    if eff_lock != ALLOWED_HOME_LOCK_KEY:
        raise SourcePortRefused("home_lock_key must be home:contabo:9273")
    return ALLOWED_CDP_URL, ALLOWED_CDP_PORT, ALLOWED_HOME_LOCK_KEY


def load_viewer_handle(config_path: Path = DEFAULT_VIEWER_CONFIG) -> str:
    """Read viewer handle from external `0600` JSON file (never stored in repo or printed)."""
    path = Path(config_path)
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise ViewerConfigError("viewer config missing") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ViewerConfigError("viewer config must be a regular non-symlink file")
    if sys.platform != "win32" and (stat.S_IMODE(st.st_mode) & 0o077) != 0:
        raise ViewerConfigError("viewer config must have mode 0600")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ViewerConfigError("viewer config unreadable or invalid JSON") from exc
    if not isinstance(data, Mapping):
        raise ViewerConfigError("viewer config JSON must be an object with viewer_handle")
    handle = str(data.get("viewer_handle") or "").strip().lstrip("@")
    if not _HANDLE_RE.fullmatch(handle):
        raise ViewerConfigError("viewer_handle is missing or invalid")
    if handle.lower() in FORBIDDEN_VIEWER_HANDLES:
        raise ViewerConfigError("viewer_handle must not be an org channel handle")
    return handle


def build_testviewer_channel(
    viewer_handle: str,
    *,
    state_dir: Path = DEFAULT_STATE_DIR,
    viewer_config_path: Path = DEFAULT_VIEWER_CONFIG,
) -> dm_channel.ChannelSettings:
    """Construct isolated `ChannelSettings` for `tiktok-testviewer` on port `9273`."""
    return dm_channel.ChannelSettings(
        slug="tiktok_testviewer",
        self_handle=viewer_handle,
        cdp_url=ALLOWED_CDP_URL,
        cdp_port=ALLOWED_CDP_PORT,
        home_lock_key=ALLOWED_HOME_LOCK_KEY,
        config_path=viewer_config_path,
        state_dir=Path(state_dir),
        ledger_filename="dm_test.sqlite3",
        account_slug="dm-test-viewer",
        tutorial_links={},
    )


def _stopped_path(state_dir: Path) -> Path:
    return Path(state_dir) / STOPPED_FILENAME


def check_stopped(state_dir: Path) -> None:
    """Refuse every live run with exit 2 while sticky `state/STOPPED` exists."""
    path = _stopped_path(state_dir)
    if not os.path.lexists(path):
        return
    reason = "stopped"
    at = ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, Mapping):
            r_raw = str(raw.get("reason") or "")
            if _SAFE_REASON_RE.fullmatch(r_raw):
                reason = r_raw
            a_raw = str(raw.get("at") or "")
            if re.fullmatch(r"[0-9T:Z+-]{10,32}", a_raw):
                at = a_raw
    except (OSError, ValueError):
        pass
    detail = f" ({reason} at {at})" if at else f" ({reason})"
    raise StoppedLatchRefused(f"STOPPED latch active{detail}; delete state/STOPPED after review")


def write_stopped(state_dir: Path, reason: str, *, now_ts: float | None = None) -> None:
    """Write sticky `state/STOPPED` (0600) with sanitized reason code and UTC timestamp."""
    sdir = Path(state_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    path = _stopped_path(sdir)
    now = float(time.time() if now_ts is None else now_ts)
    clean_reason = reason if _SAFE_REASON_RE.fullmatch(reason) else "captcha_or_warning"
    payload = json.dumps({"reason": clean_reason, "at": _utc_iso(now)}, ensure_ascii=False) + "\n"
    tmp = sdir / f".{STOPPED_FILENAME}.{uuid.uuid4().hex[:8]}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@contextmanager
def _pacing_lock(state_dir: Path) -> Iterator[None]:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / ".send_log.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fh = os.fdopen(fd, "a+b")
    try:
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if sys.platform == "win32":
            try:
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        fh.close()


def _read_attempt_timestamps_strict(log_path: Path) -> list[float]:
    """Read attempt timestamps strictly; any unreadable or corrupt line fails closed."""
    if not os.path.lexists(log_path):
        return []
    try:
        st = os.lstat(log_path)
    except OSError as exc:
        raise PacingRefused("send_log unreadable") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise PacingRefused("send_log must be a regular non-symlink file")
    try:
        raw_text = log_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PacingRefused("send_log unreadable") from exc

    out: list[float] = []
    for raw in raw_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError as exc:
            raise PacingRefused("send_log corrupt") from exc
        if not isinstance(rec, Mapping):
            raise PacingRefused("send_log corrupt")
        epoch = rec.get("epoch")
        if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
            raise PacingRefused("send_log corrupt")
        event = rec.get("event")
        status = str(rec.get("status") or "")
        # Result rows update an earlier attempt and must never count as a second send.
        if event == "result":
            continue
        if event == "attempt" or status == "attempt" or event is None:
            out.append(float(epoch))
        else:
            raise PacingRefused("send_log corrupt")
    return sorted(out)


def check_pacing(
    state_dir: Path,
    *,
    now_ts: float | None = None,
    min_gap_s: float = MIN_GAP_S,
    max_per_hour: int = MAX_PER_HOUR,
) -> tuple[bool, str, float]:
    """Enforce >= 45s gap between attempts and <= 20 attempts per rolling 3600s window."""
    now = float(time.time() if now_ts is None else now_ts)
    log_path = Path(state_dir) / SEND_LOG_FILENAME
    stamps = _read_attempt_timestamps_strict(log_path)
    if stamps:
        gap = now - stamps[-1]
        if gap < min_gap_s:
            return False, f"min_gap_{int(min_gap_s)}s", round(min_gap_s - gap, 1)
    recent = [t for t in stamps if (now - t) < HOUR_WINDOW_S]
    if len(recent) >= max_per_hour:
        wait_s = round(HOUR_WINDOW_S - (now - recent[0]), 1)
        return False, f"max_{max_per_hour}_per_hour", max(0.0, wait_s)
    return True, "ok", 0.0


def _append_send_log(state_dir: Path, rec: Mapping[str, Any]) -> None:
    sdir = Path(state_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    log_path = sdir / SEND_LOG_FILENAME
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(rec), ensure_ascii=False) + "\n")
    finally:
        if sys.platform != "win32":
            try:
                os.chmod(log_path, 0o600)
            except OSError:
                pass


def record_attempt(
    state_dir: Path,
    *,
    target_channel: str,
    text: str,
    now_ts: float | None = None,
    attempt_id: str | None = None,
) -> str:
    """Append `event=attempt, status=attempt` BEFORE `send_dm` (0600, no viewer handle/text)."""
    now = float(time.time() if now_ts is None else now_ts)
    aid = attempt_id or uuid.uuid4().hex[:12]
    _append_send_log(state_dir, {
        "event": "attempt",
        "attempt_id": aid,
        "epoch": now,
        "at": _utc_iso(now),
        "channel": target_channel,
        "text_sha256": hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16],
        "status": "attempt",
    })
    return aid


def record_result(
    state_dir: Path,
    *,
    attempt_id: str,
    target_channel: str,
    text: str,
    status: str,
    now_ts: float | None = None,
) -> None:
    """Append `event=result` for an earlier attempt (never counted as a second send)."""
    now = float(time.time() if now_ts is None else now_ts)
    _append_send_log(state_dir, {
        "event": "result",
        "attempt_id": attempt_id,
        "epoch": now,
        "at": _utc_iso(now),
        "channel": target_channel,
        "text_sha256": hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16],
        "status": str(status or "unknown")[:60],
    })


def record_send(
    state_dir: Path,
    *,
    target_channel: str,
    text: str,
    status: str = "attempt",
    now_ts: float | None = None,
) -> str:
    """Compatibility helper writing one `attempt` record (plus optional `result` if not attempt)."""
    aid = record_attempt(state_dir, target_channel=target_channel, text=text, now_ts=now_ts)
    if status != "attempt":
        record_result(state_dir, attempt_id=aid, target_channel=target_channel, text=text, status=status, now_ts=now_ts)
    return aid


def _read_signed_in_handle(browser: Any) -> str:
    """Read the logged-in TikTok handle from port 9273 without modifying bot code."""
    ensure = getattr(browser, "_ensure_page", None)
    if callable(ensure):
        ensure()
    open_inbox = getattr(browser, "open_inbox", None)
    page = getattr(browser, "page", None)
    cur_url = str(getattr(page, "url", "") or "")
    if "tiktok.com" not in cur_url and callable(open_inbox):
        open_inbox()
        page = getattr(browser, "page", None)
    _check_browser_warning(browser)
    if page is None or not callable(getattr(page, "evaluate", None)):
        return ""
    try:
        raw = page.evaluate(_JS_READ_SIGNED_IN_HANDLE)
    except Exception:
        return ""
    return str(raw or "").strip().lstrip("@").lower()


def verify_signed_in_viewer(
    browser: Any,
    expected_handle: str,
    *,
    handle_reader: Callable[[Any], str] | None = None,
) -> None:
    """Verify the signed-in account on 9273 equals `viewer_handle` and is not an org channel."""
    reader = handle_reader or _read_signed_in_handle
    try:
        detected = str(reader(browser) or "").strip().lstrip("@").lower()
    except (CaptchaOrWarningStop, dm_browser.VerificationWall, dm_browser.SignedOut):
        raise
    except Exception as exc:
        raise SignedInAccountRefused(f"signed_in_account_unreadable:{type(exc).__name__}") from exc
    if not detected:
        raise SignedInAccountRefused("signed_in_account_unknown")
    if detected in FORBIDDEN_VIEWER_HANDLES:
        raise SignedInAccountRefused("signed_in_account_is_org_channel")
    if detected != expected_handle.strip().lstrip("@").lower():
        raise SignedInAccountRefused("signed_in_account_mismatch")


def match_expected_dm_reply(
    text: str,
    *,
    channel: str,
    keywords_yaml: Path | None = None,
) -> dict[str, Any] | None:
    """Look up expected `dm_reply` bubbles from `config/tiktok-keywords.yaml` (read-only)."""
    return clip_keywords.match_clip_dm_reply(text, channel=channel, config_path=keywords_yaml)


def compare_replies(
    actual_bubbles: Sequence[str],
    expected_bubbles: Sequence[str] | None,
    *,
    target_channel: str,
) -> dict[str, Any]:
    """Compare actual bot bubbles strictly (missing, extra/duplicate, wrong order, brand leak)."""
    cleaned_actual = [_norm_spaces(b) for b in actual_bubbles if _norm_spaces(b)]
    leaks = brand_leaks(target_channel, cleaned_actual) if cleaned_actual else []
    if leaks:
        return {
            "passed": False,
            "reason": f"brand_leak:{','.join(leaks)}",
            "matched_bubbles": 0,
            "expected_count": len(expected_bubbles or ()),
            "missing_bubbles": [],
            "extra_bubbles": [],
            "wrong_order": False,
            "brand_leaks": list(leaks),
        }
    exp_norm = [_norm_spaces(b) for b in (expected_bubbles or ()) if _norm_spaces(b)]
    if not exp_norm:
        return {
            "passed": None,
            "reason": "no_expected_dm_reply",
            "matched_bubbles": 0,
            "expected_count": 0,
            "missing_bubbles": [],
            "extra_bubbles": [],
            "wrong_order": False,
            "brand_leaks": [],
        }
    if not cleaned_actual:
        return {
            "passed": False,
            "reason": "no_reply",
            "matched_bubbles": 0,
            "expected_count": len(exp_norm),
            "missing_bubbles": exp_norm,
            "extra_bubbles": [],
            "wrong_order": False,
            "brand_leaks": [],
        }

    used_exp: set[int] = set()
    matched_exp_indices: list[int] = []
    extra_bubbles: list[str] = []
    for act in cleaned_actual:
        found_idx: int | None = None
        for idx, exp in enumerate(exp_norm):
            if idx not in used_exp and act == exp:
                found_idx = idx
                break
        if found_idx is not None:
            used_exp.add(found_idx)
            matched_exp_indices.append(found_idx)
        else:
            extra_bubbles.append(act)

    missing_bubbles = [exp_norm[i] for i in range(len(exp_norm)) if i not in used_exp]
    wrong_order = any(a > b for a, b in zip(matched_exp_indices, matched_exp_indices[1:]))
    issues: list[str] = []
    if missing_bubbles:
        issues.append("missing_expected_bubbles")
    if extra_bubbles:
        issues.append("extra_bubbles")
    if wrong_order:
        issues.append("wrong_order")
    ok = not issues
    return {
        "passed": ok,
        "reason": "matched_expected_dm_reply" if ok else ",".join(issues),
        "matched_bubbles": len(matched_exp_indices),
        "expected_count": len(exp_norm),
        "missing_bubbles": missing_bubbles,
        "extra_bubbles": extra_bubbles,
        "wrong_order": wrong_order,
        "brand_leaks": [],
    }


def _extract_reply_bubbles_after_send(
    messages: Sequence[Any],
    sent_text: str,
    before_peer_texts: Sequence[str],
) -> list[str]:
    """Extract new bot (`side == 'peer'`) bubbles after the viewer message we just sent."""
    target_norm = _norm_spaces(sent_text)
    last_self_idx = -1
    for i, msg in enumerate(messages):
        if getattr(msg, "side", "") == "self" and _norm_spaces(getattr(msg, "text", "")) == target_norm:
            last_self_idx = i
    if last_self_idx >= 0:
        return [
            _norm_spaces(getattr(m, "text", ""))
            for m in messages[last_self_idx + 1 :]
            if getattr(m, "side", "") == "peer" and _norm_spaces(getattr(m, "text", ""))
        ]
    cur_peer = [
        _norm_spaces(getattr(m, "text", ""))
        for m in messages
        if getattr(m, "side", "") == "peer" and _norm_spaces(getattr(m, "text", ""))
    ]
    prev_norm = [_norm_spaces(t) for t in before_peer_texts if _norm_spaces(t)]
    if len(cur_peer) >= len(prev_norm) and cur_peer[: len(prev_norm)] == prev_norm:
        return cur_peer[len(prev_norm) :]
    max_ov = min(len(prev_norm), len(cur_peer))
    for ov in range(max_ov, 0, -1):
        if prev_norm[-ov:] == cur_peer[:ov]:
            return cur_peer[ov:]
    return cur_peer if len(cur_peer) > len(prev_norm) else []


def _check_browser_warning(browser: Any) -> None:
    guard = getattr(browser, "_guard_page", None)
    if callable(guard):
        try:
            guard()
        except (dm_browser.VerificationWall, dm_browser.SignedOut) as exc:
            raise CaptchaOrWarningStop(type(exc).__name__) from exc
    notice_fn = getattr(browser, "limit_notice", None)
    if callable(notice_fn):
        notice = notice_fn()
        if notice:
            raise CaptchaOrWarningStop("rate_limit_notice")


def _wait_for_settled_replies(
    browser: Any,
    *,
    target_handle: str,
    sent_text: str,
    before_peer_texts: Sequence[str],
    wait_timeout_s: float = DEFAULT_WAIT_TIMEOUT_S,
    settle_s: float = DEFAULT_SETTLE_S,
    poll_s: float = DEFAULT_POLL_S,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> tuple[list[str], float | None, bool]:
    """Poll the thread until new bot bubbles appear and stay quiet for `settle_s`.

    Returns `(bubbles, first_bubble_s, timed_out)`.
    """
    t_start = monotonic_fn()
    last_bubbles: list[str] = []
    first_bubble_s: float | None = None
    last_change_ts: float | None = None
    while True:
        _check_browser_warning(browser)
        try:
            state = browser.read_thread(target_handle)
        except (dm_browser.VerificationWall, dm_browser.SignedOut) as exc:
            raise CaptchaOrWarningStop(type(exc).__name__) from exc
        now_m = monotonic_fn()
        if state.exists and state.messages:
            cur = _extract_reply_bubbles_after_send(state.messages, sent_text, before_peer_texts)
            if cur != last_bubbles:
                if cur and first_bubble_s is None:
                    first_bubble_s = round(max(0.0, now_m - t_start), 2)
                last_bubbles = cur
                last_change_ts = now_m if cur else None
        if last_bubbles and last_change_ts is not None and (now_m - last_change_ts) >= settle_s:
            return last_bubbles, first_bubble_s, False
        if (now_m - t_start) >= wait_timeout_s:
            return last_bubbles, first_bubble_s, True
        sleep_fn(min(max(0.0, poll_s), max(0.0, wait_timeout_s - (now_m - t_start))))


def format_case_separator(case_id: str) -> str:
    """Format a deterministic case-separator marker honored ONLY for the `0600` test viewer."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(case_id or "").strip()).strip("_")[:40] or "case"
    if not _SAFE_CASE_ID_RE.fullmatch(cleaned):
        cleaned = "case"
    return f"{CASE_SEPARATOR_PREFIX}{cleaned}==="


def is_case_separator(text: str) -> bool:
    """Return True if `text` is strictly a DM test case separator line."""
    return bool(CASE_SEPARATOR_RE.fullmatch(str(text or "")))


def slice_after_case_separator(
    messages: Sequence[Any],
    *,
    sender_handle: str,
    fallback_handle: str = "",
    viewer_config: Path | None = None,
) -> tuple[list[Any], bool]:
    """Return messages strictly after the last case separator ONLY for the `0600` test viewer.

    Any other sender (or any missing/unreadable/invalid viewer file) gets `(list(messages), False)`
    so a customer sending the marker string is always treated as plain normal text.
    """
    all_msgs = list(messages or ())
    if not all_msgs:
        return all_msgs, False
    try:
        viewer_handle = load_viewer_handle(viewer_config or DEFAULT_VIEWER_CONFIG)
    except ViewerConfigError:
        return all_msgs, False
    viewer_norm = viewer_handle.strip().lstrip("@").casefold()
    candidates = []
    for raw in (sender_handle, fallback_handle):
        s = str(raw or "").strip()
        if s and not s.startswith("conv:"):
            candidates.append(s.lstrip("@").casefold())
    if not any(c == viewer_norm for c in candidates):
        return all_msgs, False
    last_sep_idx = -1
    for i, msg in enumerate(all_msgs):
        direction = str(getattr(msg, "direction", "") or "")
        side = str(getattr(msg, "side", "") or "")
        if direction != "in" and side != "peer":
            continue
        if is_case_separator(str(getattr(msg, "text", "") or "")):
            last_sep_idx = i
    if last_sep_idx < 0:
        return all_msgs, False
    return all_msgs[last_sep_idx + 1 :], True


def _make_space_variant(keyword: str) -> str:
    kw = str(keyword or "").strip()
    m = re.match(r"^([^\d\s]+)(\d+)$", kw)
    if m:
        return f"  {m.group(1)} {m.group(2)}  "
    if len(kw) >= 4:
        mid = len(kw) // 2
        return f"  {kw[:mid]} {kw[mid:]}  "
    return f"  {kw}  "


def _make_typo_variant(keyword: str) -> str:
    chars = list(str(keyword or "").strip())
    if len(chars) < 2:
        return "".join(chars) + "ก"
    # Swap two adjacent base characters (skip Thai combining marks when possible).
    combining = set(range(0x0E31, 0x0E3B)) | set(range(0x0E47, 0x0E4F))
    base_idxs = [i for i, ch in enumerate(chars) if ord(ch) not in combining]
    if len(base_idxs) >= 2:
        a, b = base_idxs[-2], base_idxs[-1]
        if chars[a] != chars[b]:
            chars[a], chars[b] = chars[b], chars[a]
            return "".join(chars)
    chars[-1] = "x" if chars[-1].isascii() else "ท"
    return "".join(chars)


def _make_thai_digit_variant(keyword: str) -> str:
    kw = str(keyword or "").strip()
    converted = kw.translate(_THAI_DIGIT_TRANS)
    if converted != kw:
        return converted
    return f"{kw} ๑"


def _resolve_suite_keywords(
    channel: str,
    *,
    keyword: str | None = None,
    secondary_keyword: str | None = None,
    keywords_yaml: Path | None = None,
) -> tuple[str, str]:
    target = validate_target_channel(channel)
    cfg_path = Path(keywords_yaml) if keywords_yaml is not None else clip_keywords.DEFAULT_KEYWORDS_YAML
    found: list[str] = []
    if cfg_path.is_file():
        import yaml

        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if not isinstance(cfg, Mapping):
            cfg = {}
        for entry in cfg.get("unique_clip_keywords") or ():
            if not isinstance(entry, Mapping):
                continue
            if str(entry.get("channel") or "").strip().lower() != target.slug:
                continue
            if not entry.get("enabled", False):
                continue
            kw = str(entry.get("keyword") or "").strip()
            if kw and kw not in found:
                found.append(kw)
    primary = str(keyword or "").strip() or (found[0] if found else ("ตรุษจีน88" if target.slug == "black_liquidity" else "ทองตรุษจีน"))
    secondary = str(secondary_keyword or "").strip()
    if not secondary:
        others = [k for k in found if k != primary]
        secondary = others[0] if others else ("รีเบต" if target.slug == "black_liquidity" else "ชีททอง1")
    return primary, secondary


def build_v2_suite_cases(
    channel: str,
    *,
    keyword: str | None = None,
    secondary_keyword: str | None = None,
    keywords_yaml: Path | None = None,
    patterns: Sequence[str] | None = None,
    case_prefix: str = "v2",
    use_separator: bool = True,
) -> list[dict[str, Any]]:
    """Build the 10 agreed V2 DM test pattern cases for `channel`."""
    validate_target_channel(channel)
    primary, secondary = _resolve_suite_keywords(
        channel, keyword=keyword, secondary_keyword=secondary_keyword, keywords_yaml=keywords_yaml
    )
    wanted = [p.strip().lower() for p in (patterns or SUITE_PATTERNS) if str(p).strip()]
    unknown = [p for p in wanted if p not in SUITE_PATTERNS]
    if unknown:
        raise PipeRefused(f"unknown suite patterns: {','.join(unknown)}")

    specs: dict[str, dict[str, Any]] = {
        "exact": {"label_th": "ตรงตัว", "turns": [primary]},
        "spaces": {"label_th": "เว้นวรรค", "turns": [_make_space_variant(primary)]},
        "polite_suffix": {"label_th": "ครับ/ค่ะ", "turns": [f"{primary}ครับ"]},
        "typo": {"label_th": "พิมพ์ผิด", "turns": [_make_typo_variant(primary)]},
        "thai_digits": {"label_th": "เลขไทย", "turns": [_make_thai_digit_variant(primary)]},
        "mixed_sentence": {"label_th": "มีประโยคอื่นปน", "turns": [f"สวัสดีครับ ดูคลิปมาเลยสนใจ {primary} ขอรายละเอียดหน่อยครับ"]},
        "greet_then_keyword": {"label_th": "ทักก่อนแล้วส่งคีย์", "turns": ["สวัสดีครับ", primary]},
        "repeat": {"label_th": "ส่งซ้ำ", "turns": [primary, primary]},
        "two_keywords": {"label_th": "สองคีย์", "turns": [f"{primary} {secondary}"]},
        "follow_up": {"label_th": "ถามต่อ", "turns": [primary, "แล้วต้องทำยังไงต่อครับ มีขั้นตอนไหม"]},
    }
    cases: list[dict[str, Any]] = []
    for pat in wanted:
        sp = specs[pat]
        sep = format_case_separator(f"{case_prefix}_{pat}") if use_separator else None
        cases.append({
            "case_id": pat,
            "label_th": sp["label_th"],
            "separator": sep,
            "turns": list(sp["turns"]),
            "primary_keyword": primary,
            "secondary_keyword": secondary if pat == "two_keywords" else None,
        })
    return cases


def run_send(
    *,
    channel: str,
    text: str,
    live: bool = False,
    expect_reply: bool = True,
    cdp_url: str | None = None,
    cdp_port: int | None = None,
    home_lock_key: str | None = None,
    viewer_config: Path = DEFAULT_VIEWER_CONFIG,
    state_dir: Path = DEFAULT_STATE_DIR,
    keywords_yaml: Path | None = None,
    wait_timeout_s: float | None = None,
    settle_s: float = DEFAULT_SETTLE_S,
    poll_s: float = DEFAULT_POLL_S,
    env: Mapping[str, str] | None = None,
    browser_factory: Callable[..., Any] | None = None,
    viewer_handle_reader: Callable[[Any], str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
    now_fn: Callable[[], float] = time.time,
) -> tuple[int, dict[str, Any]]:
    """Validate guardrails, optionally send 1 DM via `tiktok-testviewer` (9273), and read bot reply."""
    msg = str(text or "").strip()
    if not msg:
        raise PipeRefused("message --text must be non-empty")
    target = validate_target_channel(channel)
    src_url, src_port, src_lock = validate_source_port(
        cdp_url=cdp_url, cdp_port=cdp_port, home_lock_key=home_lock_key
    )
    viewer_handle = load_viewer_handle(viewer_config)
    eff_state_dir = Path(state_dir)
    eff_env = dict(os.environ if env is None else env)
    eff_wait_timeout_s = (
        float(wait_timeout_s)
        if wait_timeout_s is not None
        else DEFAULT_WAIT_TIMEOUT_BY_CHANNEL.get(target.slug, DEFAULT_WAIT_TIMEOUT_S)
    )

    expected_entry = (
        match_expected_dm_reply(msg, channel=target.slug, keywords_yaml=keywords_yaml)
        if expect_reply
        else None
    )
    expected_kw = expected_entry["keyword"] if expected_entry else None
    expected_bubbles = list(expected_entry["dm_reply"]) if expected_entry else None

    if not live:
        return EXIT_OK, {
            "mode": "dry_run",
            "channel": target.slug,
            "source_port": src_port,
            "sent_text": msg,
            "reply_bubbles": [],
            "reply_text": "",
            "first_bubble_s": None,
            "elapsed_s": 0.0,
            "wait_timeout_s": eff_wait_timeout_s,
            "poll_s": poll_s,
            "expected_keyword": expected_kw,
            "expected_dm_reply": expected_bubbles,
            "comparison": {
                "passed": None,
                "reason": "dry_run",
                "matched_bubbles": 0,
                "expected_count": len(expected_bubbles or ()),
                "missing_bubbles": [],
                "extra_bubbles": [],
                "wrong_order": False,
                "brand_leaks": [],
            },
            "stopped_reason": None,
        }

    check_stopped(eff_state_dir)
    gate_ok, _gate_refusal = dm_browser.check_live_gate(eff_state_dir, eff_env)
    if not gate_ok:
        raise PipeRefused("live refused: missing BL_DM_LIVE=1 or state/LIVE_APPROVED")

    pace_ok, pace_reason, wait_s = check_pacing(eff_state_dir, now_ts=now_fn())
    if not pace_ok:
        raise PacingRefused(f"pacing refused ({pace_reason}); retry after {wait_s}s")

    viewer_ch = build_testviewer_channel(
        viewer_handle, state_dir=eff_state_dir, viewer_config_path=Path(viewer_config)
    )
    factory = browser_factory or dm_browser.BlDmBrowser
    base_kwargs = {
        "channel": viewer_ch,
        "cdp_url": src_url,
        "home_lock_key": src_lock,
        "state_dir": eff_state_dir,
        "dry_run": False,
        "env": eff_env,
        "lock_owner": "dm_test_pipe",
        "lock_purpose": "dm_test_pipe",
        "lock_wait_s": 20.0,
    }
    try:
        browser = factory(**base_kwargs, own_tab=True)
    except TypeError:
        browser = factory(**base_kwargs)
    t0 = monotonic_fn()
    try:
        _check_browser_warning(browser)
        verify_signed_in_viewer(browser, viewer_handle, handle_reader=viewer_handle_reader)
        before_state = browser.read_thread(target.self_handle)
        _check_browser_warning(browser)
        refused_kind = getattr(before_state, "refused_kind", None)
        if refused_kind:
            raise dm_browser.DmRefused(str(refused_kind), str(getattr(before_state, "detail", "") or ""))
        if getattr(before_state, "exists", None) is None:
            raise dm_browser.DmRefused(
                "unreadable",
                str(getattr(before_state, "detail", "") or "thread_unreadable"),
            )
        before_peer = [
            _norm_spaces(getattr(m, "text", ""))
            for m in (before_state.messages or ())
            if getattr(m, "side", "") == "peer" and _norm_spaces(getattr(m, "text", ""))
        ]

        with _pacing_lock(eff_state_dir):
            check_stopped(eff_state_dir)
            pace_ok2, pace_reason2, wait_s2 = check_pacing(eff_state_dir, now_ts=now_fn())
            if not pace_ok2:
                raise PacingRefused(f"pacing refused ({pace_reason2}); retry after {wait_s2}s")
            # Record attempt BEFORE send_dm so a crash/exception still enforces 45s & 20/hr.
            attempt_id = record_attempt(
                eff_state_dir,
                target_channel=target.slug,
                text=msg,
                now_ts=now_fn(),
            )
            try:
                send_res = browser.send_dm(
                    target.self_handle,
                    msg,
                    allow_existing=True,
                    allow_after_out=True,
                )
            except Exception as exc:
                err_status = f"error:{type(exc).__name__}"
                if isinstance(exc, dm_browser.StepFailed):
                    st_code = _map_step_failed_stage(str(exc))
                    if st_code:
                        err_status = f"error:StepFailed:{st_code}"
                elif isinstance(exc, dm_browser.DmRefused):
                    st_code = _map_dm_refused_stage(str(getattr(exc, "detail", "") or ""))
                    if st_code:
                        err_status = f"error:DmRefused:{st_code}"
                record_result(
                    eff_state_dir,
                    attempt_id=attempt_id,
                    target_channel=target.slug,
                    text=msg,
                    status=err_status,
                    now_ts=now_fn(),
                )
                raise
            record_result(
                eff_state_dir,
                attempt_id=attempt_id,
                target_channel=target.slug,
                text=msg,
                status=str(send_res.get("status") or "sent"),
                now_ts=now_fn(),
            )

        if not expect_reply:
            elapsed_s = round(max(0.0, monotonic_fn() - t0), 2)
            return EXIT_OK, {
                "mode": "live",
                "channel": target.slug,
                "source_port": src_port,
                "sent_text": msg,
                "reply_bubbles": [],
                "reply_text": "",
                "first_bubble_s": None,
                "elapsed_s": elapsed_s,
                "expected_keyword": None,
                "expected_dm_reply": None,
                "comparison": {
                    "passed": True,
                    "reason": "separator_sent",
                    "matched_bubbles": 0,
                    "expected_count": 0,
                    "missing_bubbles": [],
                    "extra_bubbles": [],
                    "wrong_order": False,
                    "brand_leaks": [],
                },
                "stopped_reason": None,
            }

        replies, first_bubble_s, timed_out = _wait_for_settled_replies(
            browser,
            target_handle=target.self_handle,
            sent_text=msg,
            before_peer_texts=before_peer,
            wait_timeout_s=eff_wait_timeout_s,
            settle_s=settle_s,
            poll_s=poll_s,
            sleep_fn=sleep_fn,
            monotonic_fn=monotonic_fn,
        )
        elapsed_s = round(max(0.0, monotonic_fn() - t0), 2)
        comp = compare_replies(replies, expected_bubbles, target_channel=target.slug)
        stopped_reason = "timeout" if (timed_out and not replies) else ("timeout_unsettled" if timed_out else None)
        exit_code = EXIT_OK if comp["passed"] is not False else EXIT_FAILED
        return exit_code, {
            "mode": "live",
            "channel": target.slug,
            "source_port": src_port,
            "sent_text": msg,
            "reply_bubbles": replies,
            "reply_text": "\n".join(replies),
            "first_bubble_s": first_bubble_s,
            "elapsed_s": elapsed_s,
            "expected_keyword": expected_kw,
            "expected_dm_reply": expected_bubbles,
            "comparison": comp,
            "stopped_reason": stopped_reason,
        }
    except (CaptchaOrWarningStop, dm_browser.VerificationWall, dm_browser.SignedOut) as exc:
        stop_code = str(exc) if isinstance(exc, CaptchaOrWarningStop) else type(exc).__name__
        reason_tag = f"captcha_or_warning:{stop_code}"
        write_stopped(eff_state_dir, reason_tag, now_ts=now_fn())
        elapsed_s = round(max(0.0, monotonic_fn() - t0), 2)
        return EXIT_STOPPED_WARNING, {
            "mode": "live",
            "channel": target.slug,
            "source_port": src_port,
            "sent_text": msg,
            "reply_bubbles": [],
            "reply_text": "",
            "first_bubble_s": None,
            "elapsed_s": elapsed_s,
            "expected_keyword": expected_kw,
            "expected_dm_reply": expected_bubbles,
            "comparison": {
                "passed": False,
                "reason": "captcha_or_warning",
                "matched_bubbles": 0,
                "expected_count": len(expected_bubbles or ()),
                "missing_bubbles": [],
                "extra_bubbles": [],
                "wrong_order": False,
                "brand_leaks": [],
            },
            "stopped_reason": reason_tag,
        }
    finally:
        close_fn = getattr(browser, "close", None)
        if callable(close_fn):
            close_fn()


def run_suite(
    *,
    channel: str,
    keyword: str | None = None,
    secondary_keyword: str | None = None,
    patterns: Sequence[str] | None = None,
    case_prefix: str = "v2",
    use_separator: bool = True,
    live: bool = False,
    cdp_url: str | None = None,
    cdp_port: int | None = None,
    home_lock_key: str | None = None,
    viewer_config: Path = DEFAULT_VIEWER_CONFIG,
    state_dir: Path = DEFAULT_STATE_DIR,
    keywords_yaml: Path | None = None,
    wait_timeout_s: float | None = None,
    settle_s: float = DEFAULT_SETTLE_S,
    poll_s: float = DEFAULT_POLL_S,
    env: Mapping[str, str] | None = None,
    browser_factory: Callable[..., Any] | None = None,
    viewer_handle_reader: Callable[[Any], str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
    now_fn: Callable[[], float] = time.time,
) -> tuple[int, dict[str, Any]]:
    """Run the 10-pattern V2 test suite (dry-run by default; honors 45s gap, 20/hr cap, and STOPPED)."""
    target = validate_target_channel(channel)
    _src_url, src_port, _src_lock = validate_source_port(
        cdp_url=cdp_url, cdp_port=cdp_port, home_lock_key=home_lock_key
    )
    load_viewer_handle(viewer_config)
    cases = build_v2_suite_cases(
        target.slug,
        keyword=keyword,
        secondary_keyword=secondary_keyword,
        keywords_yaml=keywords_yaml,
        patterns=patterns,
        case_prefix=case_prefix,
        use_separator=use_separator,
    )
    total_msgs = sum((1 if c["separator"] else 0) + len(c["turns"]) for c in cases)

    if not live:
        dry_cases: list[dict[str, Any]] = []
        for c in cases:
            turn_previews = []
            for t_txt in c["turns"]:
                _rc, preview = run_send(
                    channel=target.slug,
                    text=t_txt,
                    live=False,
                    cdp_url=cdp_url,
                    cdp_port=cdp_port,
                    home_lock_key=home_lock_key,
                    viewer_config=viewer_config,
                    state_dir=state_dir,
                    keywords_yaml=keywords_yaml,
                    wait_timeout_s=wait_timeout_s,
                    settle_s=settle_s,
                    poll_s=poll_s,
                )
                turn_previews.append(preview)
            dry_cases.append({**c, "turn_results": turn_previews})
        return EXIT_OK, {
            "mode": "dry_run",
            "channel": target.slug,
            "source_port": src_port,
            "case_isolation": "separator_after_marker" if use_separator else "disabled",
            "pattern_count": len(dry_cases),
            "total_live_messages": total_msgs,
            "requires_multi_hour_window": total_msgs > MAX_PER_HOUR,
            "cases": dry_cases,
            "stopped_reason": None,
        }

    eff_state_dir = Path(state_dir)
    check_stopped(eff_state_dir)
    results: list[dict[str, Any]] = []
    any_failed = False
    stopped_reason: str | None = None
    final_rc = EXIT_OK

    for c in cases:
        case_turns: list[dict[str, Any]] = []
        seq: list[tuple[str, bool]] = []
        if c["separator"]:
            seq.append((str(c["separator"]), False))
        for t_txt in c["turns"]:
            seq.append((t_txt, True))
        sep_res: dict[str, Any] | None = None
        for msg_text, expect_rep in seq:
            pace_ok, pace_reason, wait_s = check_pacing(eff_state_dir, now_ts=now_fn())
            if not pace_ok and pace_reason.startswith("min_gap_") and wait_s > 0:
                sleep_fn(wait_s)
                pace_ok, pace_reason, wait_s = check_pacing(eff_state_dir, now_ts=now_fn())
            if not pace_ok:
                stopped_reason = f"paused_pacing_limit:{pace_reason}"
                final_rc = EXIT_REFUSED
                break
            rc, res = run_send(
                channel=target.slug,
                text=msg_text,
                live=True,
                expect_reply=expect_rep,
                cdp_url=cdp_url,
                cdp_port=cdp_port,
                home_lock_key=home_lock_key,
                viewer_config=viewer_config,
                state_dir=eff_state_dir,
                keywords_yaml=keywords_yaml,
                wait_timeout_s=wait_timeout_s,
                settle_s=settle_s,
                poll_s=poll_s,
                env=env,
                browser_factory=browser_factory,
                viewer_handle_reader=viewer_handle_reader,
                sleep_fn=sleep_fn,
                monotonic_fn=monotonic_fn,
                now_fn=now_fn,
            )
            if rc == EXIT_STOPPED_WARNING:
                stopped_reason = str(res.get("stopped_reason") or "captcha_or_warning")
                final_rc = EXIT_STOPPED_WARNING
                if not expect_rep:
                    sep_res = res
                else:
                    case_turns.append(res)
                break
            if not expect_rep:
                sep_res = res
            else:
                case_turns.append(res)
                if rc != EXIT_OK:
                    any_failed = True
        results.append({
            "case_id": c["case_id"],
            "label_th": c["label_th"],
            "separator": c["separator"],
            "separator_result": sep_res,
            "turn_results": case_turns,
        })
        if stopped_reason is not None:
            break

    if final_rc == EXIT_OK and any_failed:
        final_rc = EXIT_FAILED
    return final_rc, {
        "mode": "live",
        "channel": target.slug,
        "source_port": src_port,
        "case_isolation": "separator_after_marker" if use_separator else "disabled",
        "pattern_count": len(cases),
        "cases_executed": len(results),
        "total_live_messages": total_msgs,
        "requires_multi_hour_window": total_msgs > MAX_PER_HOUR,
        "cases": results,
        "stopped_reason": stopped_reason,
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("send", help="Send 1 test message from tiktok-testviewer (port 9273)")
    sp.add_argument("--channel", required=True, help="black_liquidity or mypasakon")
    sp.add_argument("--text", required=True, help="Single message text to send")
    sp.add_argument("--live", action="store_true", help="Send live (default is dry-run)")
    sp.add_argument("--wait-timeout", type=float, default=None, help="Defaults: black_liquidity=1200s, mypasakon=2700s")
    sp.add_argument("--settle-seconds", type=float, default=DEFAULT_SETTLE_S)
    sp.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_S)
    st = sub.add_parser("suite", help="Run the 10-pattern V2 DM test suite (dry-run by default)")
    st.add_argument("--channel", required=True, help="black_liquidity or mypasakon")
    st.add_argument("--keyword", default=None, help="Primary clip keyword (defaults to channel enabled YAML keyword)")
    st.add_argument("--secondary-keyword", default=None, help="Secondary keyword for the two_keywords case")
    st.add_argument("--patterns", default=None, help="Comma-separated subset of patterns")
    st.add_argument("--case-prefix", default="v2", help="Prefix for case-separator markers")
    st.add_argument("--no-separator", action="store_true", help="Do not prepend case-separator markers")
    st.add_argument("--live", action="store_true", help="Send live (default is dry-run)")
    st.add_argument("--wait-timeout", type=float, default=None, help="Defaults: black_liquidity=1200s, mypasakon=2700s")
    st.add_argument("--settle-seconds", type=float, default=DEFAULT_SETTLE_S)
    st.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_S)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    if args.command in ("send", "suite"):
        try:
            if args.command == "send":
                rc, payload = run_send(
                    channel=args.channel,
                    text=args.text,
                    live=bool(args.live),
                    wait_timeout_s=args.wait_timeout,
                    settle_s=args.settle_seconds,
                    poll_s=args.poll_seconds,
                )
            else:
                pat_list = [p.strip() for p in str(args.patterns).split(",") if p.strip()] if args.patterns else None
                rc, payload = run_suite(
                    channel=args.channel,
                    keyword=args.keyword,
                    secondary_keyword=args.secondary_keyword,
                    patterns=pat_list,
                    case_prefix=args.case_prefix,
                    use_separator=not bool(args.no_separator),
                    live=bool(args.live),
                    wait_timeout_s=args.wait_timeout,
                    settle_s=args.settle_seconds,
                    poll_s=args.poll_seconds,
                )
        except PipeRefused as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
            return EXIT_REFUSED
        except dm_browser.DmRefused as exc:
            kind = str(getattr(exc, "kind", "") or "")
            safe_kind = kind if _SAFE_REASON_RE.fullmatch(kind) else "unknown"
            err_body: dict[str, str] = {"error": "DmRefused", "kind": safe_kind}
            stage = _map_dm_refused_stage(str(getattr(exc, "detail", "") or ""))
            if stage:
                err_body["stage"] = stage
            print(json.dumps(err_body))
            return EXIT_REFUSED
        except dm_browser.StepFailed as exc:
            err_body = {"error": "StepFailed"}
            stage = _map_step_failed_stage(str(exc))
            if stage:
                err_body["stage"] = stage
            print(json.dumps(err_body))
            return EXIT_FAILED
        except (dm_browser.LiveGateBlocked, HomeLockHeld, HomeLockHubError) as exc:
            print(json.dumps({"error": type(exc).__name__}))
            return EXIT_REFUSED
        except Exception as exc:  # noqa: BLE001 -- never emit traceback, URL, or handle
            print(json.dumps({"error": type(exc).__name__}))
            return EXIT_FAILED
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return rc
    return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
