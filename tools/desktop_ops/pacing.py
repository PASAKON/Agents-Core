"""Human pace: random delays, per-hour / per-day caps, quiet hours, no bursts.

Ported from MoonieX-LineAutomation agent/antiban.py (gaps and jitter). Pure functions: every
clock and random source is a parameter, so tests never sleep and never flake.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

TH_TZ = ZoneInfo("Asia/Bangkok")


@dataclass(frozen=True)
class PaceConfig:
    """Defaults are deliberately slow. A comment bot that looks like a person is the point."""

    per_hour: int = 8
    per_day: int = 40
    likes_per_hour: int = 20
    likes_per_day: int = 120
    dm_per_hour: int = 3       # a first DM is the riskiest action: slowest caps (CEO ruling 2026-12-15)
    dm_per_day: int = 12
    gap_min_s: int = 75
    gap_max_s: int = 260
    quiet_start: time = time(0, 0)   # Thai time; the window may wrap past midnight
    quiet_end: time = time(7, 0)
    tz: ZoneInfo = TH_TZ
    # No burst right after a new clip lands: wait this long after the first comment is seen.
    new_clip_cooldown_s: int = 600


def in_quiet_hours(now: datetime, cfg: PaceConfig = PaceConfig()) -> bool:
    """True when `now` (any tz; converted to cfg.tz) is inside the quiet window."""
    local = now.astimezone(cfg.tz).time()
    s, e = cfg.quiet_start, cfg.quiet_end
    if s == e:
        return False
    if s < e:
        return s <= local < e
    return local >= s or local < e  # wraps midnight


def next_active_time(now: datetime, cfg: PaceConfig = PaceConfig()) -> datetime:
    """The first moment at or after `now` that is outside quiet hours."""
    if not in_quiet_hours(now, cfg):
        return now
    local = now.astimezone(cfg.tz)
    end = datetime.combine(local.date(), cfg.quiet_end, tzinfo=cfg.tz)
    if end <= local:
        end += timedelta(days=1)
    return end


def inter_action_gap_sec(
    cfg: PaceConfig = PaceConfig(),
    *,
    prev_gap_sec: float | None = None,
    rng: random.Random | None = None,
) -> float:
    """Wide, non-repeating gap between two public actions (two consecutive gaps never
    land within 15 s of each other)."""
    r = rng or random.Random()
    lo = max(30.0, float(cfg.gap_min_s))
    hi = max(lo + 30.0, float(cfg.gap_max_s))
    span = hi - lo
    for _ in range(8):
        cand = lo + span * r.betavariate(1.35, 1.35) + r.uniform(-3.5, 3.5)
        cand = min(hi, max(lo, cand))
        if prev_gap_sec is None or abs(cand - prev_gap_sec) >= min(15.0, span * 0.2):
            return round(cand, 2)
    return round(min(hi, max(lo, lo + span * r.random())), 2)


def typing_pause_sec(char_count: int, *, rng: random.Random | None = None) -> float:
    """Reading glance between typing a reply and pressing send: scales with length, never fixed."""
    r = rng or random.Random()
    length_term = min(3.2, math.sqrt(max(1, char_count)) * 0.16)
    jitter = r.triangular(0.35, 1.85, 0.75)
    return round(min(5.5, max(0.95, 0.65 + length_term + jitter)), 3)


def keystroke_delay_ms(*, rng: random.Random | None = None) -> int:
    """Per-key delay for Playwright `type(..., delay=)`: 45-140 ms, right-skewed."""
    r = rng or random.Random()
    return int(min(140, max(45, r.lognormvariate(4.45, 0.35))))


@dataclass(frozen=True)
class CapDecision:
    allowed: bool
    reason: str = ""
    wait_s: float = 0.0


def check_caps(
    *,
    hour_count: int,
    day_count: int,
    kind: str,
    cfg: PaceConfig = PaceConfig(),
    now: datetime | None = None,
    last_action_at: datetime | None = None,
    min_gap_s: float | None = None,
) -> CapDecision:
    """Gate one more action of `kind` ('reply', 'like' or 'dm') against the caps, the quiet window
    and the minimum gap since the previous action."""
    now = now or datetime.now(cfg.tz)
    if in_quiet_hours(now, cfg):
        return CapDecision(False, "quiet_hours", (next_active_time(now, cfg) - now).total_seconds())
    per_hour, per_day = {
        "like": (cfg.likes_per_hour, cfg.likes_per_day),
        "dm": (cfg.dm_per_hour, cfg.dm_per_day),
    }.get(kind, (cfg.per_hour, cfg.per_day))
    if day_count >= per_day:
        return CapDecision(False, f"{kind}_day_cap", 0.0)
    if hour_count >= per_hour:
        return CapDecision(False, f"{kind}_hour_cap", 0.0)
    if last_action_at is not None and min_gap_s:
        since = (now - last_action_at).total_seconds()
        if since < min_gap_s:
            return CapDecision(False, "gap_not_elapsed", min_gap_s - since)
    return CapDecision(True)
