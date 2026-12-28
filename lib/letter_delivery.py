"""ORG-283133 S2: pure letter-delivery policy, config, and state helpers.

No database writes and no network calls live here; callers pass rows and clocks.
All cross-host new behavior is gated behind host flag `ORG_LETTER_OUTBOX` (default off)
via `lib.org_flags.on`, so older peers (e.g. Mac running pre-S2 code) keep working.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib import org_flags

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "letter-delivery.yaml"
OUTBOX_FLAG = "ORG_LETTER_OUTBOX"

STATE_RANK: dict[str, int] = {
    "stored": 1,
    "queued": 2,
    "received": 3,
    "read": 4,
}
TERMINAL_STATES: frozenset[str] = frozenset({"failed", "expired"})
ALL_STATES: frozenset[str] = frozenset({*STATE_RANK, *TERMINAL_STATES})
DEFAULT_BACKOFF_S: tuple[int, ...] = (30, 90, 270, 600, 1200)
DEFAULT_UNREACHABLE_MIN_S = 30
DEFAULT_UNREACHABLE_MAX_S = 1800
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_EXPIRE_AFTER_S = 86400
DEFAULT_STALL_MINUTES = 20

_HUB_KEY_RE = re.compile(r"hub-([0-9]{1,12})")


def outbox_enabled() -> bool:
    """True when host flag `ORG_LETTER_OUTBOX` is enabled (env=1 or flag file)."""
    return org_flags.on(OUTBOX_FLAG)


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load `config/letter-delivery.yaml` with safe defaults on missing/bad YAML."""
    defaults: dict[str, Any] = {
        "retry": {
            "start_at": None,
            "max_attempts": DEFAULT_MAX_ATTEMPTS,
            "backoff_s": list(DEFAULT_BACKOFF_S),
            "expire_after_s": DEFAULT_EXPIRE_AFTER_S,
        },
        "stall": {
            "minutes": DEFAULT_STALL_MINUTES,
        },
    }
    cfg_path = DEFAULT_CONFIG_PATH if path is None else path
    try:
        import yaml  # type: ignore
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- missing/corrupt config falls back to safe defaults (start_at=None)
        return defaults
    if not isinstance(raw, dict):
        return defaults
    retry_raw = raw.get("retry") if isinstance(raw.get("retry"), dict) else {}
    stall_raw = raw.get("stall") if isinstance(raw.get("stall"), dict) else {}

    start_at = retry_raw.get("start_at")
    if isinstance(start_at, str):
        start_at = start_at.strip() or None
    elif isinstance(start_at, datetime):
        start_at = _iso_utc(start_at)
    else:
        start_at = None

    try:
        max_attempts = max(1, int(retry_raw.get("max_attempts", DEFAULT_MAX_ATTEMPTS)))
    except (TypeError, ValueError):
        max_attempts = DEFAULT_MAX_ATTEMPTS

    raw_backoff = retry_raw.get("backoff_s")
    backoff: list[int] = []
    if isinstance(raw_backoff, (list, tuple)):
        for item in raw_backoff:
            try:
                val = int(item)
                if val >= 0:
                    backoff.append(val)
            except (TypeError, ValueError):
                continue
    if not backoff:
        backoff = list(DEFAULT_BACKOFF_S)

    try:
        unreachable_min_s = max(0, int(retry_raw.get("unreachable_min_s", DEFAULT_UNREACHABLE_MIN_S)))
    except (TypeError, ValueError):
        unreachable_min_s = DEFAULT_UNREACHABLE_MIN_S

    try:
        unreachable_max_s = max(unreachable_min_s, int(retry_raw.get("unreachable_max_s", DEFAULT_UNREACHABLE_MAX_S)))
    except (TypeError, ValueError):
        unreachable_max_s = DEFAULT_UNREACHABLE_MAX_S

    try:
        expire_after_s = max(0, int(retry_raw.get("expire_after_s", DEFAULT_EXPIRE_AFTER_S)))
    except (TypeError, ValueError):
        expire_after_s = DEFAULT_EXPIRE_AFTER_S

    try:
        stall_minutes = max(1, int(stall_raw.get("minutes", DEFAULT_STALL_MINUTES)))
    except (TypeError, ValueError):
        stall_minutes = DEFAULT_STALL_MINUTES

    return {
        "retry": {
            "start_at": start_at,
            "max_attempts": max_attempts,
            "backoff_s": backoff,
            "unreachable_min_s": unreachable_min_s,
            "unreachable_max_s": unreachable_max_s,
            "expire_after_s": expire_after_s,
        },
        "stall": {
            "minutes": stall_minutes,
        },
    }


def _iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into aware UTC datetime, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def retry_start_at(cfg: dict[str, Any] | None = None) -> str | None:
    """Configured ISO-8601 UTC cutover timestamp; None means retry nothing automatically."""
    data = load_config() if cfg is None else cfg
    val = (data.get("retry") or {}).get("start_at")
    return val if isinstance(val, str) and val.strip() else None


def max_attempts(cfg: dict[str, Any] | None = None) -> int:
    data = load_config() if cfg is None else cfg
    try:
        return max(1, int((data.get("retry") or {}).get("max_attempts", DEFAULT_MAX_ATTEMPTS)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_ATTEMPTS


def backoff_delay_s(attempt_number: int, cfg: dict[str, Any] | None = None) -> int:
    """Backoff delay in seconds after the Nth failed attempt (1-indexed), clamped at tail."""
    data = load_config() if cfg is None else cfg
    schedule = (data.get("retry") or {}).get("backoff_s") or DEFAULT_BACKOFF_S
    idx = max(0, min(int(attempt_number) - 1, len(schedule) - 1))
    return max(0, int(schedule[idx]))


def unreachable_backoff_s(
    letter: dict[str, Any],
    *,
    now: datetime | None = None,
    cfg: dict[str, Any] | None = None,
) -> int:
    """Review 2 #5: backoff for an unreachable/sleeping host is `age / 2`,
    clamped between `unreachable_min_s` (30 s) and `unreachable_max_s` (30 min)."""
    data = load_config() if cfg is None else cfg
    retry_cfg = data.get("retry") or {}
    min_s = max(0, int(retry_cfg.get("unreachable_min_s", DEFAULT_UNREACHABLE_MIN_S)))
    max_s = max(min_s, int(retry_cfg.get("unreachable_max_s", DEFAULT_UNREACHABLE_MAX_S)))
    created = parse_ts(letter.get("created_at"))
    if created is None:
        return min_s
    cur = now or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    age_s = max(0.0, (cur.astimezone(timezone.utc) - created).total_seconds())
    return int(max(min_s, min(max_s, age_s / 2.0)))


def is_eligible_for_retry(letter: dict[str, Any], start_at: str | None) -> bool:
    """True only when `start_at` is configured and `letter.created_at` is strictly later.

    Historical rows with NULL or older timestamps MUST NEVER be retried.
    """
    cutoff = parse_ts(start_at)
    created = parse_ts(letter.get("created_at"))
    if cutoff is None or created is None:
        return False
    return created > cutoff


def is_expired(
    letter: dict[str, Any],
    *,
    now: datetime | None = None,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """True when `letter` is older than `retry.expire_after_s` (0 disables expiry)."""
    data = load_config() if cfg is None else cfg
    ttl = int((data.get("retry") or {}).get("expire_after_s", DEFAULT_EXPIRE_AFTER_S))
    if ttl <= 0:
        return False
    created = parse_ts(letter.get("created_at"))
    if created is None:
        return False
    cur = now or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    return (cur.astimezone(timezone.utc) - created).total_seconds() >= ttl


def stable_hub_letter_key(letter_id: int) -> str:
    """Stable idempotency key for a hub `letters` row."""
    return f"hub-{int(letter_id)}"


def parse_hub_letter_id(letter_id: str | None) -> int | None:
    """Extract numeric hub letter id from `hub-<id>`, or None."""
    if not isinstance(letter_id, str):
        return None
    m = _HUB_KEY_RE.fullmatch(letter_id.strip())
    return int(m.group(1)) if m else None


def derive_state(letter: dict[str, Any]) -> str:
    """Honest delivery state for a `letters` row — never higher than proof present.

    Legacy rows with `status='delivered'` and no S2 column only prove storage in the
    target inbox (`stored`), never `received` or `read`.
    """
    ds = str(letter.get("delivery_state") or "").strip().lower()
    if ds in ALL_STATES:
        return ds
    st = str(letter.get("status") or "").strip().lower()
    if st == "failed":
        return "failed"
    if st == "expired":
        return "expired"
    return "stored"


def may_advance(current: str, target: str) -> bool:
    """Return True iff moving from `current` -> `target` obeys the monotonic state machine."""
    cur = str(current or "").strip().lower()
    tgt = str(target or "").strip().lower()
    if tgt not in ALL_STATES:
        return False
    if cur == tgt:
        return False
    if tgt in TERMINAL_STATES:
        # Never overwrite a letter already proven received or read, or another terminal state.
        if cur in ("received", "read") or cur in TERMINAL_STATES:
            return False
        return True
    if cur in TERMINAL_STATES:
        # Re-proof of actual receipt/read beats a previous failed/expired timeout guess.
        return tgt in ("received", "read")
    return STATE_RANK.get(tgt, 0) > STATE_RANK.get(cur, 0)


def state_from_reply(reply_result: dict[str, Any] | None) -> str:
    """Highest state strictly proven by a `deliver_letter` reply dict.

    An older far side returning `{"delivered": True}` proves only `stored`.
    """
    res = reply_result if isinstance(reply_result, dict) else {}
    explicit = str(res.get("delivery_state") or "").strip().lower()
    if explicit in STATE_RANK:
        return explicit
    if res.get("read") is True:
        return "read"
    if res.get("received") is True:
        return "received"
    if res.get("woke") is True:
        return "queued"
    return "stored"
