"""Keep a chat transcript inside the size LuNar's `/v1/chat/turn` accepts (`message`, 6,000 characters).

A longer message is refused with HTTP 422, and the caller then falls back to canned onboarding replies
(LINE, 24 Dec 2026), so the oldest lines go first and the newest customer message always stays.
"""
from __future__ import annotations

from collections.abc import Sequence

MAX_CHARS = 5800
LEFT_OUT = "(older messages left out)"


def fit_transcript(header: str, lines: Sequence[str], latest: str, *, limit: int = MAX_CHARS) -> str:
    """`header`, as many of the newest `lines` as fit, then `latest`."""
    latest = latest[-(limit // 2):]
    room = limit - len(header) - len(latest) - len(LEFT_OUT) - 4
    kept: list[str] = []
    for line in reversed(lines):
        room -= len(line) + 1
        if room < 0:
            kept.append(LEFT_OUT)
            break
        kept.append(line)
    return "\n".join([header, *reversed(kept), "", latest])
