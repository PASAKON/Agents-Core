"""Runtime exclusion helper for the TikTok DM test-viewer account.

Reads `/opt/MoonieXHQ/Work/dm-test/viewer.json` (regular non-symlink file, mode `0600`) at run time.
The test handle is NEVER stored in the repo, logged, printed, or emitted in any warning code.
If the file is missing, unreadable, symlinked, looser than `0600`, or invalid JSON, callers count
rows as today and emit one fixed warning code to stderr.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any, Mapping

DEFAULT_VIEWER_CONFIG = Path("/opt/MoonieXHQ/Work/dm-test/viewer.json")
EXCLUSION_CUTOFF_UTC = datetime(2027, 1, 1, 10, 26, 0, tzinfo=timezone.utc)  # 2027-01-01 17:26 TH

WARN_VIEWER_MISSING = "dm_test_viewer_missing"
WARN_VIEWER_UNREADABLE = "dm_test_viewer_unreadable"
WARN_VIEWER_INVALID = "dm_test_viewer_invalid"

_HANDLE_RE = re.compile(r"^[A-Za-z0-9_.]{2,64}$")


def normalize_handle(raw: Any) -> str:
    """Normalize a TikTok handle for case-insensitive comparison without `@`."""
    return str(raw or "").strip().lstrip("@").strip().casefold()


def parse_ts_utc(raw: Any) -> datetime | None:
    """Parse ISO-8601 or epoch seconds/milliseconds into aware UTC datetime."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        if val > 1e12:
            val /= 1000.0
        try:
            return datetime.fromtimestamp(val, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        return parse_ts_utc(int(s))
    iso = s.replace("Z", "+00:00")
    if " " in iso and "T" not in iso:
        iso = iso.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(iso)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def print_viewer_warning(warn_code: str | None) -> None:
    """Emit exactly one fixed warning code to stderr (never includes any handle or file content)."""
    if warn_code:
        print(f"WARN:{warn_code}", file=sys.stderr)


def load_excluded_test_viewer(
    config_path: Path | None = None,
    *,
    warn: bool = False,
) -> tuple[str | None, str | None]:
    """Read the test viewer handle from the `0600` JSON config at runtime.

    Returns `(normalized_handle, None)` on success, or `(None, fixed_warning_code)` when missing,
    unreadable, symlinked, insecurely permissioned, or invalid.
    """
    path = Path(config_path) if config_path is not None else DEFAULT_VIEWER_CONFIG
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        if warn:
            print_viewer_warning(WARN_VIEWER_MISSING)
        return None, WARN_VIEWER_MISSING
    except OSError:
        if warn:
            print_viewer_warning(WARN_VIEWER_UNREADABLE)
        return None, WARN_VIEWER_UNREADABLE

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        if warn:
            print_viewer_warning(WARN_VIEWER_UNREADABLE)
        return None, WARN_VIEWER_UNREADABLE

    if sys.platform != "win32" and (stat.S_IMODE(st.st_mode) & 0o077) != 0:
        if warn:
            print_viewer_warning(WARN_VIEWER_INVALID)
        return None, WARN_VIEWER_INVALID

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        if warn:
            print_viewer_warning(WARN_VIEWER_UNREADABLE)
        return None, WARN_VIEWER_UNREADABLE

    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            if warn:
                print_viewer_warning(WARN_VIEWER_UNREADABLE)
            return None, WARN_VIEWER_UNREADABLE
        raw_bytes = os.read(fd, 65536)
        data = json.loads(raw_bytes.decode("utf-8"))
    except OSError:
        if warn:
            print_viewer_warning(WARN_VIEWER_UNREADABLE)
        return None, WARN_VIEWER_UNREADABLE
    except (UnicodeDecodeError, ValueError):
        if warn:
            print_viewer_warning(WARN_VIEWER_INVALID)
        return None, WARN_VIEWER_INVALID
    finally:
        os.close(fd)

    if not isinstance(data, Mapping):
        if warn:
            print_viewer_warning(WARN_VIEWER_INVALID)
        return None, WARN_VIEWER_INVALID
    handle_raw = str(data.get("viewer_handle") or "").strip().lstrip("@").strip()
    if not _HANDLE_RE.fullmatch(handle_raw):
        if warn:
            print_viewer_warning(WARN_VIEWER_INVALID)
        return None, WARN_VIEWER_INVALID
    return handle_raw.casefold(), None


def is_excluded_test_account(
    handle: Any,
    ts_raw: Any,
    *,
    excluded_handle: str | None,
    cutoff_utc: datetime = EXCLUSION_CUTOFF_UTC,
) -> bool:
    """Return True iff `handle` matches `excluded_handle` and `ts_raw >= cutoff_utc`."""
    if not excluded_handle:
        return False
    norm = normalize_handle(handle)
    if not norm or norm != excluded_handle:
        return False
    ts_dt = parse_ts_utc(ts_raw)
    if ts_dt is None:
        return False
    return ts_dt >= cutoff_utc
