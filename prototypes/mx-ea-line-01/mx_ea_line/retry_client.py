"""Retry/backoff LINE replyToken-only sender with Flex-to-text fallback."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .flex_messages import build_text_fallback


class LineSendError(RuntimeError):
    def __init__(
        self,
        status_code: int,
        message: str = "",
        *,
        retry_after_s: float | None = None,
        flex_rejected: bool = False,
    ) -> None:
        self.status_code = int(status_code)
        self.retry_after_s = retry_after_s
        self.flex_rejected = flex_rejected
        super().__init__(message or f"HTTP {status_code}")


@dataclass(frozen=True)
class LineSendResult:
    delivered: bool
    used_fallback: bool
    attempts: int
    delays_s: tuple[float, ...]
    payload: dict[str, Any]
    reply_token_used: bool


TransportFn = Callable[[str, dict[str, Any]], None]
SleepFn = Callable[[float], None]


class RetryableLineClient:
    def __init__(
        self,
        transport: TransportFn,
        *,
        max_retries: int = 3,
        base_backoff_s: float = 0.25,
        max_backoff_s: float = 5.0,
        sleep_fn: SleepFn | None = None,
    ) -> None:
        self._transport = transport
        self.max_retries = int(max_retries)
        self.base_backoff_s = float(base_backoff_s)
        self.max_backoff_s = float(max_backoff_s)
        self._sleep = sleep_fn or (lambda _s: None)

    def _compute_delay(self, attempt_idx: int, retry_after_s: float | None) -> float:
        if retry_after_s is not None and retry_after_s >= 0:
            return min(float(retry_after_s), self.max_backoff_s)
        return min(self.base_backoff_s * (2 ** attempt_idx), self.max_backoff_s)

    def reply(self, reply_token: str, message: dict[str, Any], *, push: bool = False) -> LineSendResult:
        if push or message.get("push_allowed") is True:
            raise ValueError("Stage A forbids LINE push messages; replyToken-only is enforced")
        if not reply_token or not str(reply_token).strip():
            raise ValueError("reply_token is required (replyToken-only)")

        attempts = 0
        delays: list[float] = []
        last_err: LineSendError | None = None

        for attempt in range(self.max_retries + 1):
            attempts += 1
            try:
                self._transport(reply_token, message)
                return LineSendResult(
                    delivered=True,
                    used_fallback=False,
                    attempts=attempts,
                    delays_s=tuple(delays),
                    payload=message,
                    reply_token_used=True,
                )
            except LineSendError as exc:
                last_err = exc
                if exc.flex_rejected and message.get("type") == "flex":
                    break
                is_retryable = exc.status_code == 429 or 500 <= exc.status_code <= 599
                if not is_retryable or attempt >= self.max_retries:
                    break
                delay = self._compute_delay(attempt, exc.retry_after_s)
                delays.append(delay)
                self._sleep(delay)

        assert last_err is not None
        should_fallback = message.get("type") == "flex" and (
            last_err.flex_rejected
            or last_err.status_code == 429
            or 500 <= last_err.status_code <= 599
        )
        if should_fallback:
            fallback = build_text_fallback(message)
            attempts += 1
            self._transport(reply_token, fallback)
            return LineSendResult(
                delivered=True,
                used_fallback=True,
                attempts=attempts,
                delays_s=tuple(delays),
                payload=fallback,
                reply_token_used=True,
            )

        raise last_err
