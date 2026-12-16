"""SendPulse TikTok Chatbot API client with fail-closed live safety gate.

Endpoints (per SendPulse API docs):
- OAuth 2.0: POST https://api.sendpulse.com/oauth/access_token (grant_type=client_credentials)
- TikTok API base: https://api.sendpulse.com/tiktok
  - GET  /bots
  - GET  /contacts/get?bot_id=...&contact_id=...
  - GET  /contacts/getByVariable?bot_id=...&variable_name=...&variable_value=...
  - GET  /contacts/getByTag?bot_id=...&tag=...
  - POST /contacts/send  {"contact_id": "...", "message": {"type": "text", "text": "..."}}

Safety:
- Dry-run is ALWAYS the default.
- Live sends require BOTH:
  1. Environment variable BL_DM_LIVE=1
  2. File <state-dir>/LIVE_APPROVED containing a valid CEO question-card ID (Q-...).
- Credentials (SENDPULSE_CLIENT_ID / SENDPULSE_CLIENT_SECRET) are never logged or exposed.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from tools.bl_dm.ledger import DEFAULT_STATE_DIR


TOKEN_URL = "https://api.sendpulse.com/oauth/access_token"
TIKTOK_API_BASE = "https://api.sendpulse.com/tiktok"

LIVE_ENV_VAR = "BL_DM_LIVE"
LIVE_APPROVED_FILENAME = "LIVE_APPROVED"
_Q_ID_RE = re.compile(r"^Q-[A-Za-z0-9][A-Za-z0-9_-]*$")

ENV_CLIENT_ID = "SENDPULSE_CLIENT_ID"
ENV_CLIENT_SECRET = "SENDPULSE_CLIENT_SECRET"


class SendPulseError(RuntimeError):
    """Base error for SendPulse API failures (never contains secret values)."""


class LiveGateBlocked(SendPulseError):
    """Raised when a live send is attempted without passing the dual live gate."""


@dataclass(frozen=True)
class SendResult:
    ok: bool
    dry_run: bool
    status: str
    contact_id: str
    message_id: str | None = None
    payload: dict[str, Any] | None = None
    response: dict[str, Any] | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "dry_run": self.dry_run,
            "status": self.status,
            "contact_id": self.contact_id,
            "message_id": self.message_id,
            "payload": self.payload,
            "response": self.response,
            "error": self.error,
        }


def check_live_gate(
    state_dir: str | Path = DEFAULT_STATE_DIR,
    *,
    env: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Verify dual live-send gate: BL_DM_LIVE=1 AND <state-dir>/LIVE_APPROVED with Q- id."""
    environ = env if env is not None else os.environ
    if environ.get(LIVE_ENV_VAR) != "1":
        return False, f"env {LIVE_ENV_VAR}=1 is not set"

    gate_file = Path(state_dir) / LIVE_APPROVED_FILENAME
    if not gate_file.is_file():
        return False, f"approval file missing: {gate_file}"

    try:
        raw = gate_file.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"cannot read approval file: {exc}"

    lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not lines:
        return False, f"approval file {gate_file} is empty (expected a Q- id)"

    q_id = lines[0]
    if not _Q_ID_RE.match(q_id):
        return False, f"invalid approval id in {gate_file} (expected Q-...)"
    return True, q_id


HttpRequester = Callable[[str, str, dict[str, str], dict[str, Any] | None, float], tuple[int, dict[str, Any]]]


def _default_http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any] | None,
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req_headers = dict(headers)
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib_request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
            status = getattr(resp, "status", 200)
    except urllib_error.HTTPError as exc:
        err_bytes = exc.read() if hasattr(exc, "read") else b""
        try:
            err_json = json.loads(err_bytes.decode("utf-8", errors="replace")) if err_bytes else {}
        except ValueError:
            err_json = {"raw_error": err_bytes.decode("utf-8", errors="replace")[:300]}
        return int(exc.code), err_json
    except urllib_error.URLError as exc:
        raise SendPulseError(f"SendPulse network error: {exc.reason}") from exc

    if not raw_bytes:
        return int(status), {}
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except ValueError as exc:
        raise SendPulseError(f"Invalid JSON from SendPulse ({status})") from exc
    if not isinstance(parsed, dict):
        parsed = {"data": parsed}
    return int(status), parsed


class SendPulseClient:
    """Minimal SendPulse TikTok Chatbot API client."""

    def __init__(
        self,
        *,
        state_dir: str | Path = DEFAULT_STATE_DIR,
        client_id: str | None = None,
        client_secret: str | None = None,
        token_url: str = TOKEN_URL,
        api_base: str = TIKTOK_API_BASE,
        timeout: float = 15.0,
        http_request: HttpRequester | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self._env = env if env is not None else os.environ
        self._client_id = client_id if client_id is not None else self._env.get(ENV_CLIENT_ID, "")
        self._client_secret = client_secret if client_secret is not None else self._env.get(ENV_CLIENT_SECRET, "")
        self.token_url = token_url.rstrip("/")
        self.api_base = api_base.rstrip("/")
        self.timeout = float(timeout)
        self._http_request = http_request or _default_http_request
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def __repr__(self) -> str:
        # Never leak client_id, client_secret, or access_token.
        has_creds = bool(self._client_id and self._client_secret)
        return f"SendPulseClient(api_base={self.api_base!r}, credentials_configured={has_creds})"

    def _get_access_token(self, *, force_refresh: bool = False) -> str:
        now = time.monotonic()
        if not force_refresh and self._access_token and now < self._token_expires_at:
            return self._access_token

        if not self._client_id or not self._client_secret:
            raise SendPulseError(
                f"Missing SendPulse credentials: set {ENV_CLIENT_ID} and {ENV_CLIENT_SECRET}"
            )

        status, resp = self._http_request(
            "POST",
            self.token_url,
            {"Accept": "application/json"},
            {
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
            self.timeout,
        )
        if status >= 400:
            raise SendPulseError(f"SendPulse OAuth failed with HTTP {status}")

        token = resp.get("access_token")
        if not token or not isinstance(token, str):
            raise SendPulseError("SendPulse OAuth response missing access_token")

        expires_in = int(resp.get("expires_in", 3600))
        self._access_token = token
        self._token_expires_at = now + max(30, expires_in - 60)
        return token

    def _api_call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = self._get_access_token()
        url = f"{self.api_base}/{path.lstrip('/')}"
        if params:
            query = urllib_parse.urlencode({k: v for k, v in params.items() if v is not None})
            if query:
                url = f"{url}?{query}"

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        status, resp = self._http_request(method, url, headers, body, self.timeout)
        if status == 401:
            # Retry once with a fresh OAuth token.
            token = self._get_access_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            status, resp = self._http_request(method, url, headers, body, self.timeout)
        if status >= 400:
            err_msg = resp.get("message") or resp.get("error") or f"HTTP {status}"
            raise SendPulseError(f"SendPulse API {method} {path} failed ({status}): {err_msg}")
        return resp

    def get_bots(self) -> list[dict[str, Any]]:
        resp = self._api_call("GET", "/bots")
        data = resp.get("data")
        return list(data) if isinstance(data, list) else []

    def get_contact(self, bot_id: str, contact_id: str) -> dict[str, Any]:
        resp = self._api_call(
            "GET",
            "/contacts/get",
            params={"bot_id": bot_id, "contact_id": contact_id},
        )
        data = resp.get("data")
        return dict(data) if isinstance(data, dict) else resp

    def find_contacts_by_variable(
        self,
        bot_id: str,
        variable_name: str,
        variable_value: str,
    ) -> list[dict[str, Any]]:
        resp = self._api_call(
            "GET",
            "/contacts/getByVariable",
            params={
                "bot_id": bot_id,
                "variable_name": variable_name,
                "variable_value": variable_value,
            },
        )
        data = resp.get("data")
        return list(data) if isinstance(data, list) else []

    def find_contacts_by_tag(self, bot_id: str, tag: str) -> list[dict[str, Any]]:
        resp = self._api_call(
            "GET",
            "/contacts/getByTag",
            params={"bot_id": bot_id, "tag": tag},
        )
        data = resp.get("data")
        return list(data) if isinstance(data, list) else []

    def send_text_message(
        self,
        contact_id: str,
        text: str,
        *,
        dry_run: bool = True,
    ) -> SendResult:
        """Send a TikTok DM text message via POST /tiktok/contacts/send.

        Dry-run is the default. Setting ``dry_run=False`` requires passing the dual
        live gate (BL_DM_LIVE=1 AND <state-dir>/LIVE_APPROVED holding a Q- id).
        """
        payload = {
            "contact_id": str(contact_id),
            "message": {
                "type": "text",
                "text": str(text),
            },
        }
        if dry_run:
            return SendResult(
                ok=True,
                dry_run=True,
                status="dry_run",
                contact_id=str(contact_id),
                message_id=None,
                payload=payload,
            )

        allowed, detail = check_live_gate(self.state_dir, env=self._env)
        if not allowed:
            raise LiveGateBlocked(f"Live SendPulse DM blocked: {detail}")

        resp = self._api_call("POST", "/contacts/send", body=payload)
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        msg_id = (
            data.get("message_id")
            or data.get("id")
            or resp.get("message_id")
            or resp.get("id")
        )
        return SendResult(
            ok=True,
            dry_run=False,
            status="sent",
            contact_id=str(contact_id),
            message_id=str(msg_id) if msg_id is not None else None,
            payload=payload,
            response=resp,
        )
