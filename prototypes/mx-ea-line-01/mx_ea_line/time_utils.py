"""Thai timezone (Asia/Bangkok, UTC+7) helpers and injectable clock."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

BANGKOK_TZ = timezone(timedelta(hours=7), name="Asia/Bangkok")

THAI_MONTHS_SHORT = (
    "",
    "ม.ค.",
    "ก.พ.",
    "มี.ค.",
    "เม.ย.",
    "พ.ค.",
    "มิ.ย.",
    "ก.ค.",
    "ส.ค.",
    "ก.ย.",
    "ต.ค.",
    "พ.ย.",
    "ธ.ค.",
)


class FakeClock:
    """Deterministic clock for offline tests."""

    def __init__(self, start_ts: float = 1798623600.0) -> None:
        self._now = float(start_ts)

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("FakeClock.advance requires non-negative seconds")
        self._now += float(seconds)
        return self._now


def format_thai_time(epoch_seconds: float | None, *, empty_text: str = "ยังไม่มีข้อมูล") -> str:
    """Format an epoch timestamp as readable Thai Buddhist-Era date/time (UTC+7)."""
    if epoch_seconds is None:
        return empty_text
    dt = datetime.fromtimestamp(float(epoch_seconds), tz=BANGKOK_TZ)
    be_year = dt.year + 543
    month = THAI_MONTHS_SHORT[dt.month]
    return f"{dt.day} {month} {be_year} {dt.hour:02d}:{dt.minute:02d}:{dt.second:02d} น. (TH)"


def format_thai_iso(epoch_seconds: float | None) -> str | None:
    """Format an epoch timestamp as ISO-8601 with +07:00 offset."""
    if epoch_seconds is None:
        return None
    return datetime.fromtimestamp(float(epoch_seconds), tz=BANGKOK_TZ).isoformat()


ClockFn = Callable[[], float]
