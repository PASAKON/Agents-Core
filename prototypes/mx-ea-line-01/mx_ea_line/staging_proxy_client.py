"""Scoped Stage B test proxy client contract (6 narrow verbs only, zero raw secrets).

Implements the client side for CTO's Stage B proxy (tools/ea_line_staging_proxy.py)
granted under CEO Q-20261230-0958-2b7a (MoonieX EA Lab).
Strictly dry-run unless a real injectable transport + non-placeholder HTTPS endpoint
are provided.
"""

from __future__ import annotations

import ipaddress
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

ALLOWED_PROXY_VERBS: frozenset[str] = frozenset(
    {
        "bot-info",
        "validate-flex",
        "reply-tester",
        "richmenu-tester",
        "mock-reset",
        "logs",
    }
)

FORBIDDEN_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "channel_secret",
        "channel_access_token",
        "authorization",
        "bearer",
        "password",
        "mt5_password",
        "investor_password",
        "webhook_url",
        "default_richmenu",
    }
)

ProxyTransportFn = Callable[[str, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class CollisionCheckResult:
    collision_free: bool
    conflicts: tuple[str, ...]
    staging_basic_id: str | None


def _validate_proxy_endpoint(endpoint: str) -> str:
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ValueError("proxy endpoint is required")
    cleaned = endpoint.strip()
    lower = cleaned.lower()
    for marker in ("{{", "}}", "<", ">", "placeholder", "todo"):
        if marker in lower:
            raise ValueError(f"proxy endpoint contains placeholder marker: {marker!r}")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme != "https":
        raise ValueError("proxy endpoint must use https://")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "." not in host or host.endswith(".invalid"):
        raise ValueError(f"proxy endpoint host is invalid or placeholder: {host!r}")
    if parsed.username or parsed.password:
        raise ValueError("proxy endpoint must not embed credentials")
    try:
        ipaddress.ip_address(host)
        raise ValueError("proxy endpoint must not use raw IP literal")
    except ValueError as exc:
        if "raw IP literal" in str(exc):
            raise
    return cleaned.rstrip("/")


def _assert_no_secret_keys(payload: dict[str, Any]) -> None:
    for k in payload:
        if str(k).strip().lower() in FORBIDDEN_PAYLOAD_KEYS:
            raise ValueError(f"forbidden secret/unsafe key in proxy payload: {k!r}")


def check_bot_id_collision(
    staging_bot_info: dict[str, Any],
    prod_identifiers: dict[str, set[str]],
) -> CollisionCheckResult:
    """Ensure staging OA basicId/premiumId/userId never collide with any prod LINE OA."""
    conflicts: list[str] = []
    for field_name in ("basicId", "premiumId", "userId"):
        val = staging_bot_info.get(field_name)
        if not val:
            continue
        known = prod_identifiers.get(field_name) or set()
        if str(val) in known:
            conflicts.append(f"{field_name}:{val}")
    return CollisionCheckResult(
        collision_free=len(conflicts) == 0,
        conflicts=tuple(conflicts),
        staging_basic_id=staging_bot_info.get("basicId"),
    )


class StageBProxyClient:
    """Strict 6-verb client for the CTO-scoped MoonieX EA Lab test proxy."""

    def __init__(self, endpoint: str, *, transport: ProxyTransportFn | None = None) -> None:
        self.endpoint = _validate_proxy_endpoint(endpoint)
        self._transport = transport

    def call(self, verb: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if verb not in ALLOWED_PROXY_VERBS:
            raise ValueError(f"unsupported proxy verb {verb!r}; allowed: {sorted(ALLOWED_PROXY_VERBS)}")
        body = dict(payload or {})
        _assert_no_secret_keys(body)
        if self._transport is None:
            return {
                "dry_run": True,
                "url": f"{self.endpoint}/{verb}",
                "verb": verb,
                "payload_keys": sorted(body.keys()),
            }
        return self._transport(f"{self.endpoint}/{verb}", body)

    def bot_info(self) -> dict[str, Any]:
        return self.call("bot-info")

    def validate_flex(self, flex_message: dict[str, Any]) -> dict[str, Any]:
        return self.call("validate-flex", {"flex": flex_message})

    def reply_tester(self, reply_token: str, message: dict[str, Any]) -> dict[str, Any]:
        if message.get("push_allowed") is True:
            raise ValueError("reply-tester forbids push_allowed=True")
        return self.call("reply-tester", {"reply_token": reply_token, "message": message})

    def richmenu_tester(self, *, op: str, menu_spec: dict[str, Any] | None = None) -> dict[str, Any]:
        if op not in ("snapshot", "bind", "switch", "restore"):
            raise ValueError(f"unsupported richmenu-tester op: {op!r}")
        payload: dict[str, Any] = {"op": op, "scope": "single_tester_only"}
        if menu_spec is not None:
            payload["menu_spec"] = menu_spec
        return self.call("richmenu-tester", payload)

    def mock_reset(self) -> dict[str, Any]:
        return self.call("mock-reset")

    def logs(self, *, limit: int = 50) -> dict[str, Any]:
        return self.call("logs", {"limit": max(1, min(int(limit), 200))})
