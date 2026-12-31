"""Scoped Stage B test proxy client aligned 1:1 with tools/ea_line_staging_proxy.py.

CEO Grant: Q-20261230-0958-2b7a (MoonieX EA Lab, PR #1385).
Strictly dry-run unless an injectable transport + validated non-placeholder HTTPS
endpoint are supplied. Zero raw secrets, zero alias calls, zero push calls.
"""

from __future__ import annotations

import ipaddress
import json
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

from .flex_messages import to_line_api_message

ALLOWED_PROXY_VERBS: frozenset[str] = frozenset(
    {
        "status",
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
    """Strict wire-compatible client for tools/ea_line_staging_proxy.py (/proxy/ea-lab-staging/*)."""

    def __init__(self, endpoint: str, *, transport: ProxyTransportFn | None = None) -> None:
        self.endpoint = _validate_proxy_endpoint(endpoint)
        self._transport = transport

    def call(self, verb: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if verb not in ALLOWED_PROXY_VERBS:
            raise ValueError(f"unsupported proxy verb {verb!r}; allowed: {sorted(ALLOWED_PROXY_VERBS)}")
        body = dict(payload or {})
        _assert_no_secret_keys(body)
        url = f"{self.endpoint}/{verb}"
        if self._transport is None:
            return {"dry_run": True, "url": url, "verb": verb, "payload_keys": sorted(body.keys())}
        return self._transport(url, body)

    def status(self) -> dict[str, Any]:
        return self.call("status")

    def bot_info(self) -> dict[str, Any]:
        return self.call("bot-info")

    def validate_flex(
        self,
        messages: dict[str, Any] | list[dict[str, Any]],
        *,
        mode: str = "reply",
    ) -> dict[str, Any]:
        if mode not in ("reply", "push"):
            raise ValueError(f"invalid validate-flex mode: {mode!r}")
        raw_list = [messages] if isinstance(messages, dict) else list(messages)
        if not (1 <= len(raw_list) <= 5):
            raise ValueError("LINE validate-flex requires 1..5 messages per request")
        cleaned = [to_line_api_message(m) for m in raw_list]
        return self.call("validate-flex", {"messages": cleaned, "mode": mode})

    def reply_tester(
        self,
        reply_token: str,
        messages: dict[str, Any] | list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not reply_token or not str(reply_token).strip():
            raise ValueError("reply_token is required")
        raw_list = [messages] if isinstance(messages, dict) else list(messages)
        if not (1 <= len(raw_list) <= 5):
            raise ValueError("LINE reply-tester requires 1..5 messages")
        for m in raw_list:
            if m.get("push_allowed") is True:
                raise ValueError("reply-tester forbids push_allowed=True")
        cleaned = [to_line_api_message(m) for m in raw_list]
        return self.call("reply-tester", {"reply_token": reply_token, "messages": cleaned})

    def richmenu_tester(
        self,
        *,
        action: str,
        user_id: str = "",
        richmenu_id: str = "",
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if action not in ("create", "link", "unlink", "get"):
            raise ValueError(f"unsupported richmenu-tester action: {action!r}")
        if user_id and user_id.strip().lower() == "all":
            raise ValueError("richmenu-tester refuses user_id='all'")
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False)
            if "richMenuAliasId" in raw or "richmenuswitch" in raw:
                raise ValueError("Stage B proxy blocks /v2/bot/richmenu/alias; use postback switch_tab menus")
        payload: dict[str, Any] = {
            "action": action,
            "user_id": user_id,
            "richmenu_id": richmenu_id,
        }
        if body is not None:
            payload["body"] = body
        return self.call("richmenu-tester", payload)

    def mock_reset(self, *, tester: str = "A") -> dict[str, Any]:
        if not tester or not tester.strip():
            raise ValueError("tester label required (e.g. A or B)")
        return self.call("mock-reset", {"tester": tester.strip().upper()})

    def logs(self, *, limit: int = 50) -> dict[str, Any]:
        return self.call("logs", {"limit": max(1, min(int(limit), 200))})
