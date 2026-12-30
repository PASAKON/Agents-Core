#!/usr/bin/env python3
"""Isolated Staging Webhook, LIFF Verify & Scoped Test Proxy for MX-EA-LINE-01 (#161 Stage B).

CEO Grant: Q-20261230-0958-2b7a (sha256 139ad23f7e51f2e06740301da9a12037a58d1c69072982bdacf0b9f28af59869).
Winbox PH#d2edb2cf never holds raw LINE secrets or touches production OAs. All secrets are
injected at spawn time from Infisical and never printed, logged, or accepted on CLI flags.

Stdlib-only implementation with injectable `line_http` and `id_token_verifier` seams for
deterministic offline testing.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import posixpath
import re
import secrets
import sqlite3
import sys
import threading
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_DB_PATH = Path("/var/lib/org-ea-line-staging/ea_lab_staging.sqlite3")
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_BIND_PORT = 18795
LINE_API_BASE = "https://api.line.me"
LINE_OAUTH_VERIFY_URL = "https://api.line.me/oauth2/v2.1/verify"
LINE_ISSUER = "https://access.line.me"
POSTBACK_NAMESPACE = "mxea.v1"
LIFF_SESSION_TTL_S = 15 * 60
REPLY_TOKEN_TTL_S = 5 * 60
MAX_BODY_BYTES = 128 * 1024
MAX_LOG_LIMIT = 200

# Hardcoded forbidden production Official Account identifiers (fail-closed).
FORBIDDEN_PROD_OA_IDS: frozenset[str] = frozenset({
    "@587kfqpt",
    "@mooniex",
    "@484hmkqs",
    "@blackliquidity",
    "@590jexxd",
    "@sompong",
    "@mypasakon",
})
_FORBIDDEN_PROD_OA_NORM: frozenset[str] = frozenset(
    x.lstrip("@").casefold() for x in FORBIDDEN_PROD_OA_IDS
)

# Forbidden outbound LINE Messaging API path prefixes (hard-blocked in code).
FORBIDDEN_LINE_PATHS: tuple[str, ...] = (
    "/v2/bot/message/broadcast",
    "/v2/bot/message/multicast",
    "/v2/bot/message/narrowcast",
    "/v2/bot/richmenu/alias",
    "/v2/bot/user/all/richmenu",
)

_REDACT_RE = re.compile(
    r"(?:sk-[A-Za-z0-9._-]{8,}|ghp_[A-Za-z0-9]{10,}|Bearer\s+[A-Za-z0-9._+/=-]{8,}"
    r"|(?:password|passwd|pwd|secret|token|api[_-]?key|signature)\s*[:=]\s*[^\s,;]+"
    r"|\b\d{8,}\b)",
    re.IGNORECASE,
)


class IsolationViolation(PermissionError):
    """Raised when a configuration or request violates staging-vs-production isolation."""


class AuthError(PermissionError):
    """Raised when webhook signature, LIFF token, or proxy bearer auth fails."""


def _iso_utc(dt: datetime | None = None) -> str:
    ref = (dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return ref.isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _sha256_hex(val: str) -> str:
    return hashlib.sha256((val or "").encode("utf-8")).hexdigest()


def pseudonymize(user_id: str) -> str:
    return f"u_{_sha256_hex(user_id)[:12]}" if user_id else "u_unknown"


def redact_audit_text(text: Any, limit: int = 160) -> str:
    cleaned = _REDACT_RE.sub("[REDACTED]", str(text or ""))
    collapsed = " ".join(cleaned.splitlines()).strip()
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 3] + "..."


def _normalize_id(raw: str) -> str:
    return (raw or "").strip().lstrip("@").casefold()


def assert_not_forbidden_oa(basic_id: str, *, label: str = "channel_basic_id") -> None:
    norm = _normalize_id(basic_id)
    if norm and norm in _FORBIDDEN_PROD_OA_NORM:
        raise IsolationViolation(f"forbidden production OA refused for {label}: {basic_id!r}")


def assert_not_forbidden_destination(destination: str, prod_destinations: frozenset[str]) -> None:
    norm = _normalize_id(destination)
    if not norm:
        return
    if norm in _FORBIDDEN_PROD_OA_NORM or destination.strip() in prod_destinations or norm in {
        _normalize_id(d) for d in prod_destinations
    }:
        raise IsolationViolation("forbidden production destination refused")


def assert_line_path_allowed(path: str) -> str:
    """Normalize and reject any forbidden LINE broadcast/multicast/alias/all-user path."""
    raw = str(path or "").split("?", 1)[0].split("#", 1)[0].strip()
    if not raw.startswith("/"):
        raw = "/" + raw
    norm = posixpath.normpath(raw).lower()
    for blocked in FORBIDDEN_LINE_PATHS:
        if norm == blocked or norm.startswith(blocked + "/"):
            raise IsolationViolation(f"LINE endpoint hard-blocked in staging proxy: {norm}")
    return norm


def verify_line_signature(raw_body: bytes, signature_header: str, channel_secret: str) -> bool:
    """Verify LINE X-Line-Signature (base64 HMAC-SHA256) fail-closed."""
    if not channel_secret or not channel_secret.strip():
        return False
    if not signature_header or not signature_header.strip():
        return False
    mac = hmac.new(channel_secret.strip().encode("utf-8"), raw_body, hashlib.sha256).digest()
    expected = base64.b64encode(mac).decode("ascii")
    return hmac.compare_digest(expected, signature_header.strip())


def parse_postback_data(raw_data: str) -> dict[str, str]:
    """Parse mxea.v1 postback payload from JSON object or query string."""
    s = (raw_data or "").strip()
    if not s:
        return {}
    if s.startswith("{"):
        try:
            obj = json.loads(s)
        except ValueError:
            return {}
        if isinstance(obj, Mapping):
            return {str(k): str(v) for k, v in obj.items() if v is not None}
        return {}
    parsed = urllib.parse.parse_qs(s, keep_blank_values=False)
    return {k: v[0] for k, v in parsed.items() if v}


@dataclass(frozen=True)
class StagingConfig:
    channel_basic_id: str
    channel_secret: str
    channel_access_token: str
    liff_channel_id: str
    proxy_token: str
    tester_user_ids: tuple[str, ...]
    prod_destinations: frozenset[str]
    db_path: Path = DEFAULT_DB_PATH
    bind_host: str = DEFAULT_BIND_HOST
    bind_port: int = DEFAULT_BIND_PORT

    @property
    def tester_labels(self) -> dict[str, str]:
        """Map allowlisted LINE userIds deterministically to tester labels A, B, ..."""
        labels: dict[str, str] = {}
        for idx, uid in enumerate(self.tester_user_ids):
            labels[uid] = chr(ord("A") + idx) if idx < 26 else f"T{idx + 1}"
        return labels

    @property
    def label_to_user_id(self) -> dict[str, str]:
        return {lbl: uid for uid, lbl in self.tester_labels.items()}

    def validate_boot(self, *, require_live_secrets: bool = False) -> None:
        assert_not_forbidden_oa(self.channel_basic_id, label="EA_LAB_STAGING_BASIC_ID")
        for dest in self.prod_destinations:
            if dest and _normalize_id(dest) == _normalize_id(self.channel_basic_id) and self.channel_basic_id:
                raise IsolationViolation("channel_basic_id matches EA_LAB_PROD_DESTINATIONS")
        if self.bind_host not in ("127.0.0.1", "localhost", "::1"):
            raise IsolationViolation(f"refusing non-loopback bind_host {self.bind_host!r}")
        if require_live_secrets:
            self.validate_live_outbound()

    def validate_live_outbound(self) -> None:
        assert_not_forbidden_oa(self.channel_basic_id, label="EA_LAB_STAGING_BASIC_ID")
        if not self.channel_secret.strip():
            raise IsolationViolation("LINE_EA_LAB_STAGING_CHANNEL_SECRET_RW is empty")
        if not self.tester_user_ids:
            raise IsolationViolation("EA_LAB_TESTER_USER_IDS allowlist is empty")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "StagingConfig":
        src = os.environ if env is None else env
        basic_id = str(src.get("EA_LAB_STAGING_BASIC_ID") or "").strip()
        secret = str(
            src.get("LINE_EA_LAB_STAGING_CHANNEL_SECRET_RW")
            or src.get("EA_LAB_STAGING_CHANNEL_SECRET")
            or ""
        ).strip()
        access_tok = str(
            src.get("LINE_EA_LAB_STAGING_CHANNEL_ACCESS_TOKEN_RW")
            or src.get("EA_LAB_STAGING_CHANNEL_ACCESS_TOKEN")
            or ""
        ).strip()
        liff_id = str(src.get("LINE_EA_LAB_STAGING_LIFF_CHANNEL_ID") or "").strip()
        proxy_tok = str(src.get("EA_LAB_PROXY_TOKEN") or "").strip()
        testers = tuple(
            x.strip() for x in str(src.get("EA_LAB_TESTER_USER_IDS") or "").split(",") if x.strip()
        )
        prod_dests = frozenset(
            x.strip() for x in str(src.get("EA_LAB_PROD_DESTINATIONS") or "").split(",") if x.strip()
        )
        db_raw = str(src.get("EA_LAB_STAGING_DB") or str(DEFAULT_DB_PATH)).strip()
        bind_host = str(src.get("EA_LAB_BIND_HOST") or DEFAULT_BIND_HOST).strip()
        bind_port = int(str(src.get("EA_LAB_BIND_PORT") or DEFAULT_BIND_PORT).strip())
        return cls(
            channel_basic_id=basic_id,
            channel_secret=secret,
            channel_access_token=access_tok,
            liff_channel_id=liff_id,
            proxy_token=proxy_tok,
            tester_user_ids=testers,
            prod_destinations=prod_dests,
            db_path=Path(db_raw),
            bind_host=bind_host,
            bind_port=bind_port,
        )


def _default_line_http(
    method: str,
    path: str,
    *,
    access_token: str,
    body: Any = None,
    content_type: str = "application/json",
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    norm_path = assert_line_path_allowed(path)
    if not access_token:
        raise IsolationViolation("LINE_EA_LAB_STAGING_CHANNEL_ACCESS_TOKEN_RW is empty")
    url = LINE_API_BASE + norm_path
    data: bytes | None = None
    headers = {"Authorization": f"Bearer {access_token}"}
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw.strip() else {}
        except ValueError:
            payload = {"error": redact_audit_text(raw, limit=120)}
        return int(exc.code), payload


def _default_id_token_verifier(id_token: str, client_id: str) -> dict[str, Any]:
    form = urllib.parse.urlencode({"id_token": id_token, "client_id": client_id}).encode("utf-8")
    req = urllib.request.Request(
        LINE_OAUTH_VERIFY_URL,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


class StagingStore:
    """Isolated SQLite store (0750 dir, 0600 DB, WAL mode) for staging webhook/LIFF/proxy state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.db_path.parent, 0o750)
        except OSError:
            pass
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS webhook_events (
                webhook_event_id TEXT PRIMARY KEY,
                destination TEXT NOT NULL,
                sender_hash TEXT NOT NULL,
                event_type TEXT NOT NULL,
                postback_namespace TEXT NOT NULL DEFAULT '',
                tester_label TEXT NOT NULL DEFAULT '',
                reply_token_hash TEXT NOT NULL DEFAULT '',
                reply_token_expires_at TEXT NOT NULL DEFAULT '',
                received_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS commands (
                command_id TEXT PRIMARY KEY,
                nonce TEXT NOT NULL UNIQUE,
                tester_label TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('pending','acknowledged','rejected','expired')),
                expires_at TEXT NOT NULL,
                account_binding_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mock_bindings (
                tester_label TEXT PRIMARY KEY,
                account_binding_id TEXT NOT NULL DEFAULT '',
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS liff_sessions (
                session_hash TEXT PRIMARY KEY,
                tester_label TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS redacted_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                correlation_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                actor_pseudonym TEXT NOT NULL,
                action TEXT NOT NULL,
                state TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def audit(
        self,
        *,
        correlation_id: str,
        actor_pseudonym: str,
        action: str,
        state: str,
        reason: str = "",
        now: datetime | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO redacted_audit_log (correlation_id, ts, actor_pseudonym, action, state, reason) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(correlation_id or secrets.token_hex(6))[:40],
                    _iso_utc(now),
                    redact_audit_text(actor_pseudonym, limit=32),
                    redact_audit_text(action, limit=48),
                    redact_audit_text(state, limit=32),
                    redact_audit_text(reason, limit=160),
                ),
            )
            self._conn.commit()

    def recent_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        capped = max(1, min(MAX_LOG_LIMIT, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT correlation_id, ts, actor_pseudonym, action, state, reason "
                "FROM redacted_audit_log ORDER BY id DESC LIMIT ?",
                (capped,),
            ).fetchall()
        return [dict(r) for r in rows]

    def issue_command(
        self,
        *,
        command_id: str,
        tester_label: str,
        ttl_s: int = 300,
        account_binding_id: str = "",
        now: datetime | None = None,
    ) -> str:
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        nonce = secrets.token_urlsafe(18)
        exp = ref + timedelta(seconds=max(1, int(ttl_s)))
        with self._lock:
            self._conn.execute(
                "INSERT INTO commands (command_id, nonce, tester_label, state, expires_at, account_binding_id, created_at) "
                "VALUES (?, ?, ?, 'pending', ?, ?, ?)",
                (command_id, nonce, tester_label, _iso_utc(exp), account_binding_id, _iso_utc(ref)),
            )
            self._conn.commit()
        return nonce

    def record_webhook_event(
        self,
        *,
        webhook_event_id: str,
        destination: str,
        sender_hash: str,
        event_type: str,
        postback_namespace: str = "",
        tester_label: str = "",
        reply_token: str = "",
        now: datetime | None = None,
    ) -> bool:
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        rt_hash = _sha256_hex(reply_token) if reply_token else ""
        rt_exp = _iso_utc(ref + timedelta(seconds=REPLY_TOKEN_TTL_S)) if reply_token else ""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO webhook_events "
                "(webhook_event_id, destination, sender_hash, event_type, postback_namespace, "
                "tester_label, reply_token_hash, reply_token_expires_at, received_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    webhook_event_id,
                    destination,
                    sender_hash,
                    event_type,
                    postback_namespace,
                    tester_label,
                    rt_hash,
                    rt_exp,
                    _iso_utc(ref),
                ),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def acknowledge_command(
        self,
        *,
        command_id: str,
        nonce: str,
        tester_label: str,
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ref_iso = _iso_utc(ref)
        with self._lock:
            row = self._conn.execute(
                "SELECT state, nonce, tester_label, expires_at FROM commands WHERE command_id = ?",
                (command_id,),
            ).fetchone()
            if row is None:
                return False, "unknown_command"
            if row["tester_label"] != tester_label:
                return False, "tester_mismatch"
            if not hmac.compare_digest(str(row["nonce"]), str(nonce)):
                return False, "invalid_nonce"
            if str(row["state"]) != "pending":
                return False, f"already_{row['state']}"
            exp = _parse_ts(str(row["expires_at"]))
            if exp is None or exp <= ref:
                self._conn.execute(
                    "UPDATE commands SET state = 'expired' WHERE command_id = ? AND state = 'pending'",
                    (command_id,),
                )
                self._conn.commit()
                return False, "expired_nonce"
            cur = self._conn.execute(
                "UPDATE commands SET state = 'acknowledged' "
                "WHERE command_id = ? AND nonce = ? AND state = 'pending' AND expires_at > ?",
                (command_id, nonce, ref_iso),
            )
            self._conn.commit()
            return (cur.rowcount == 1), ("acknowledged" if cur.rowcount == 1 else "race_rejected")

    def verify_tester_reply_token(self, reply_token: str, *, now: datetime | None = None) -> str | None:
        if not reply_token:
            return None
        rt_hash = _sha256_hex(reply_token)
        ref_iso = _iso_utc(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT tester_label FROM webhook_events "
                "WHERE reply_token_hash = ? AND tester_label != '' AND reply_token_expires_at > ? "
                "LIMIT 1",
                (rt_hash, ref_iso),
            ).fetchone()
        return str(row["tester_label"]) if row is not None else None

    def create_liff_session(self, tester_label: str, *, now: datetime | None = None) -> tuple[str, str]:
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        raw_tok = secrets.token_urlsafe(32)
        exp_iso = _iso_utc(ref + timedelta(seconds=LIFF_SESSION_TTL_S))
        with self._lock:
            self._conn.execute(
                "INSERT INTO liff_sessions (session_hash, tester_label, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (_sha256_hex(raw_tok), tester_label, exp_iso, _iso_utc(ref)),
            )
            self._conn.commit()
        return raw_tok, exp_iso

    def reset_mock_binding(self, tester_label: str, *, now: datetime | None = None) -> dict[str, Any]:
        ts = _iso_utc(now)
        state = {"tester_label": tester_label, "mode": "staging_mock", "reset_at": ts}
        with self._lock:
            self._conn.execute(
                "INSERT INTO mock_bindings (tester_label, account_binding_id, state_json, updated_at) "
                "VALUES (?, '', ?, ?) "
                "ON CONFLICT(tester_label) DO UPDATE SET account_binding_id = '', state_json = excluded.state_json, "
                "updated_at = excluded.updated_at",
                (tester_label, json.dumps(state), ts),
            )
            self._conn.commit()
        return state

    def counts(self) -> dict[str, int]:
        with self._lock:
            return {
                tbl: int(self._conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                for tbl in ("webhook_events", "commands", "mock_bindings", "liff_sessions", "redacted_audit_log")
            }


class StagingService:
    """Core logic for webhook ingestion, LIFF verification, and the 6 scoped proxy ops."""

    def __init__(
        self,
        config: StagingConfig,
        store: StagingStore,
        *,
        line_http: Callable[..., tuple[int, dict[str, Any]]] | None = None,
        id_token_verifier: Callable[[str, str], dict[str, Any]] | None = None,
    ) -> None:
        config.validate_boot(require_live_secrets=False)
        self.config = config
        self.store = store
        self._line_http = line_http or _default_line_http
        self._id_verifier = id_token_verifier or _default_id_token_verifier

    def _call_line(
        self, method: str, path: str, *, body: Any = None, content_type: str = "application/json"
    ) -> tuple[int, dict[str, Any]]:
        norm_path = assert_line_path_allowed(path)
        self.config.validate_live_outbound()
        return self._line_http(
            method,
            norm_path,
            access_token=self.config.channel_access_token,
            body=body,
            content_type=content_type,
        )

    def handle_webhook(
        self, raw_body: bytes, signature_header: str, *, now: datetime | None = None
    ) -> tuple[int, dict[str, Any]]:
        corr = secrets.token_hex(6)
        if not verify_line_signature(raw_body, signature_header, self.config.channel_secret):
            self.store.audit(
                correlation_id=corr, actor_pseudonym="webhook", action="webhook", state="rejected", reason="invalid_signature", now=now
            )
            return 401, {"error": "invalid_signature"}
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except ValueError:
            self.store.audit(
                correlation_id=corr, actor_pseudonym="webhook", action="webhook", state="rejected", reason="invalid_json", now=now
            )
            return 400, {"error": "invalid_json"}
        if not isinstance(payload, Mapping):
            return 400, {"error": "invalid_payload"}

        dest = str(payload.get("destination") or "")
        try:
            assert_not_forbidden_destination(dest, self.config.prod_destinations)
        except IsolationViolation:
            self.store.audit(
                correlation_id=corr, actor_pseudonym="webhook", action="webhook", state="blocked", reason="prod_collision", now=now
            )
            return 403, {"error": "forbidden_production_destination"}

        labels = self.config.tester_labels
        results: list[dict[str, str]] = []
        for ev in payload.get("events") or ():
            if not isinstance(ev, Mapping):
                continue
            ev_id = str(ev.get("webhookEventId") or "").strip()
            ev_type = str(ev.get("type") or "").strip().lower()
            src = ev.get("source") if isinstance(ev.get("source"), Mapping) else {}
            src_type = str(src.get("type") or "").strip().lower()
            uid = str(src.get("userId") or "").strip()
            actor = pseudonymize(uid)
            reply_token = str(ev.get("replyToken") or "").strip()

            if src_type != "user" or uid not in labels:
                self.store.audit(
                    correlation_id=corr, actor_pseudonym=actor, action="webhook_event", state="ignored_non_tester",
                    reason=f"source={src_type or 'unknown'}", now=now,
                )
                results.append({"event_id": ev_id, "outcome": "ignored_non_tester"})
                continue

            tester_label = labels[uid]
            ns = ""
            pb_fields: dict[str, str] = {}
            if ev_type == "postback":
                pb = ev.get("postback") if isinstance(ev.get("postback"), Mapping) else {}
                pb_fields = parse_postback_data(str(pb.get("data") or ""))
                ns = str(pb_fields.get("ns") or "").strip()

            if not ev_id:
                results.append({"event_id": "", "outcome": "missing_event_id"})
                continue
            inserted = self.store.record_webhook_event(
                webhook_event_id=ev_id,
                destination=dest,
                sender_hash=actor,
                event_type=ev_type,
                postback_namespace=ns,
                tester_label=tester_label,
                reply_token=reply_token,
                now=now,
            )
            if not inserted:
                self.store.audit(
                    correlation_id=corr, actor_pseudonym=actor, action="webhook_event", state="duplicate",
                    reason="duplicate_webhook_event_id", now=now,
                )
                results.append({"event_id": ev_id, "outcome": "duplicate"})
                continue

            if ev_type != "postback" or ns != POSTBACK_NAMESPACE:
                self.store.audit(
                    correlation_id=corr, actor_pseudonym=actor, action="webhook_event", state="ignored_non_postback",
                    reason=f"type={ev_type},ns={ns or 'none'}", now=now,
                )
                results.append({"event_id": ev_id, "outcome": "ignored_non_postback"})
                continue

            cmd_id = str(pb_fields.get("command_id") or pb_fields.get("cmd") or "").strip()
            nonce = str(pb_fields.get("nonce") or "").strip()
            ok, reason = self.store.acknowledge_command(
                command_id=cmd_id, nonce=nonce, tester_label=tester_label, now=now
            )
            self.store.audit(
                correlation_id=corr, actor_pseudonym=actor, action="command_postback",
                state="acknowledged" if ok else "rejected", reason=reason, now=now,
            )
            results.append({"event_id": ev_id, "outcome": reason})

        return 200, {"status": "ok", "results": results}

    def handle_liff_verify(
        self, id_token: str, expected_nonce: str, *, now: datetime | None = None
    ) -> tuple[int, dict[str, Any]]:
        corr = secrets.token_hex(6)
        if not self.config.liff_channel_id:
            return 503, {"error": "liff_channel_id_unconfigured"}
        if not id_token or not expected_nonce:
            return 400, {"error": "missing_id_token_or_nonce"}
        try:
            claims = self._id_verifier(id_token, self.config.liff_channel_id)
        except Exception as exc:  # noqa: BLE001
            self.store.audit(
                correlation_id=corr, actor_pseudonym="liff", action="liff_verify", state="rejected",
                reason=f"verify_failed:{type(exc).__name__}", now=now,
            )
            return 401, {"error": "invalid_id_token"}

        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if str(claims.get("iss") or "") != LINE_ISSUER:
            return 401, {"error": "invalid_issuer"}
        if str(claims.get("aud") or claims.get("client_id") or "") != self.config.liff_channel_id:
            return 401, {"error": "invalid_client_id"}
        exp_val = claims.get("exp")
        if not isinstance(exp_val, (int, float)) or float(exp_val) <= ref.timestamp():
            return 401, {"error": "expired_id_token"}
        if not hmac.compare_digest(str(claims.get("nonce") or ""), expected_nonce):
            return 401, {"error": "invalid_nonce"}
        sub = str(claims.get("sub") or "").strip()
        labels = self.config.tester_labels
        if sub not in labels:
            self.store.audit(
                correlation_id=corr, actor_pseudonym=pseudonymize(sub), action="liff_verify", state="rejected",
                reason="non_tester_sub", now=now,
            )
            return 403, {"error": "non_tester_forbidden"}
        tester_label = labels[sub]
        session_tok, expires_at = self.store.create_liff_session(tester_label, now=ref)
        self.store.audit(
            correlation_id=corr, actor_pseudonym=pseudonymize(sub), action="liff_verify", state="ok",
            reason=f"tester={tester_label}", now=ref,
        )
        return 200, {"tester": tester_label, "session_token": session_tok, "expires_at": expires_at}

    # --- Scoped PH Test Proxy operations (6 ops strictly) ---

    def op_status(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "isolation": "staging_only",
            "channel_basic_id": self.config.channel_basic_id or "(unset)",
            "tester_labels": sorted(self.config.label_to_user_id.keys()),
            "counts": self.store.counts(),
            "forbidden_endpoints_blocked": len(FORBIDDEN_LINE_PATHS),
        }

    def op_bot_info(self) -> dict[str, Any]:
        code, data = self._call_line("GET", "/v2/bot/info")
        if code != 200:
            return {"status": "error", "http_status": code}
        basic_id = str(data.get("basicId") or "")
        assert_not_forbidden_oa(basic_id, label="bot_info.basicId")
        return {
            "status": "ok",
            "basicId": basic_id,
            "displayName": str(data.get("displayName") or ""),
            "userId": str(data.get("userId") or ""),
            "chatMode": str(data.get("chatMode") or ""),
            "markAsReadMode": str(data.get("markAsReadMode") or ""),
        }

    def op_validate_flex(self, messages: list[dict[str, Any]], *, mode: str = "reply") -> dict[str, Any]:
        path = "/v2/bot/message/validate/reply" if mode == "reply" else "/v2/bot/message/validate/push"
        code, data = self._call_line("POST", path, body={"messages": messages})
        return {"status": "ok" if code == 200 else "invalid", "http_status": code, "detail": data}

    def op_reply_tester(
        self, reply_token: str, messages: list[dict[str, Any]], *, now: datetime | None = None
    ) -> dict[str, Any]:
        tester_label = self.store.verify_tester_reply_token(reply_token, now=now)
        if not tester_label:
            self.store.audit(
                correlation_id=secrets.token_hex(6), actor_pseudonym="proxy", action="reply_tester",
                state="blocked", reason="reply_token_not_from_tester", now=now,
            )
            raise IsolationViolation("replyToken does not belong to a recent allowlisted tester event")
        code, data = self._call_line(
            "POST", "/v2/bot/message/reply", body={"replyToken": reply_token, "messages": messages}
        )
        self.store.audit(
            correlation_id=secrets.token_hex(6), actor_pseudonym=f"tester_{tester_label}", action="reply_tester",
            state="ok" if code == 200 else "error", reason=f"http={code}", now=now,
        )
        return {"status": "ok" if code == 200 else "error", "http_status": code, "tester": tester_label, "detail": data}

    def op_richmenu_tester(
        self,
        action: str,
        *,
        user_id: str = "",
        richmenu_id: str = "",
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        act = (action or "").strip().lower()
        if act == "create":
            code, data = self._call_line("POST", "/v2/bot/richmenu", body=body or {})
            return {"status": "ok" if code == 200 else "error", "http_status": code, "detail": data}
        if act not in ("link", "unlink", "get"):
            raise ValueError(f"unsupported richmenu-tester action {action!r}")
        if not user_id or user_id.strip().lower() == "all":
            raise IsolationViolation("richmenu-tester refuses 'all' or empty userId")
        if user_id not in self.config.tester_labels:
            raise IsolationViolation("richmenu-tester userId is not in EA_LAB_TESTER_USER_IDS")
        if act == "link":
            if not richmenu_id:
                raise ValueError("richmenu_id required for link")
            code, data = self._call_line("POST", f"/v2/bot/user/{user_id}/richmenu/{richmenu_id}")
        elif act == "unlink":
            code, data = self._call_line("DELETE", f"/v2/bot/user/{user_id}/richmenu")
        else:
            code, data = self._call_line("GET", f"/v2/bot/user/{user_id}/richmenu")
        self.store.audit(
            correlation_id=secrets.token_hex(6),
            actor_pseudonym=pseudonymize(user_id),
            action=f"richmenu_{act}",
            state="ok" if code == 200 else "error",
            reason=f"http={code}",
        )
        return {"status": "ok" if code == 200 else "error", "http_status": code, "detail": data}

    def op_mock_reset(self, tester_label: str) -> dict[str, Any]:
        lbl = (tester_label or "").strip().upper()
        if lbl not in self.config.label_to_user_id:
            raise IsolationViolation(f"unknown tester label {tester_label!r}")
        state = self.store.reset_mock_binding(lbl)
        self.store.audit(
            correlation_id=secrets.token_hex(6),
            actor_pseudonym=f"tester_{lbl}",
            action="mock_reset",
            state="ok",
            reason="reset",
        )
        return {"status": "ok", "binding": state}

    def op_logs(self, limit: int = 50) -> dict[str, Any]:
        return {"status": "ok", "logs": self.store.recent_logs(limit=limit)}

    def raw_line_guard(self, method: str, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
        """Explicit guarded passthrough helper used by tests to verify hard-blocked paths."""
        return self._call_line(method, path, body=body)


def _check_proxy_bearer(auth_header: str, expected_token: str) -> bool:
    if not expected_token or not expected_token.strip():
        return False
    if not auth_header.startswith("Bearer "):
        return False
    given = auth_header[7:].strip()
    return bool(given) and hmac.compare_digest(given, expected_token.strip())


def make_http_server(service: StagingService) -> ThreadingHTTPServer:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- suppress raw HTTP logs
            return

        def _reply(self, status: int, payload: Mapping[str, Any], *, cookie: str = "") -> None:
            raw = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError("body_too_large")
            return self.rfile.read(length) if length > 0 else b""

        def do_POST(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            try:
                raw = self._read_body()
            except ValueError:
                self._reply(413, {"error": "body_too_large"})
                return
            if path == "/line/@ea-lab-staging/webhook":
                sig = str(self.headers.get("X-Line-Signature") or "")
                code, body = service.handle_webhook(raw, sig)
                self._reply(code, body)
                return
            if path == "/liff/ea-lab-staging/verify":
                try:
                    data = json.loads(raw.decode("utf-8"))
                except ValueError:
                    self._reply(400, {"error": "invalid_json"})
                    return
                code, body = service.handle_liff_verify(
                    str(data.get("id_token") or ""), str(data.get("nonce") or "")
                )
                cookie = ""
                if code == 200 and body.get("session_token"):
                    cookie = f"ea_lab_sess={body['session_token']}; Path=/liff/ea-lab-staging; HttpOnly; Secure; SameSite=Strict; Max-Age={LIFF_SESSION_TTL_S}"
                self._reply(code, body, cookie=cookie)
                return
            if path.startswith("/proxy/ea-lab-staging/"):
                if not _check_proxy_bearer(str(self.headers.get("Authorization") or ""), service.config.proxy_token):
                    self._reply(401, {"error": "unauthorized"})
                    return
                op = path.removeprefix("/proxy/ea-lab-staging/")
                try:
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                    if op == "bot-info":
                        self._reply(200, service.op_bot_info())
                    elif op == "validate-flex":
                        self._reply(200, service.op_validate_flex(list(data.get("messages") or ()), mode=str(data.get("mode") or "reply")))
                    elif op == "reply-tester":
                        self._reply(200, service.op_reply_tester(str(data.get("reply_token") or ""), list(data.get("messages") or ())))
                    elif op == "richmenu-tester":
                        self._reply(
                            200,
                            service.op_richmenu_tester(
                                str(data.get("action") or ""),
                                user_id=str(data.get("user_id") or ""),
                                richmenu_id=str(data.get("richmenu_id") or ""),
                                body=data.get("body") if isinstance(data.get("body"), dict) else None,
                            ),
                        )
                    elif op == "mock-reset":
                        self._reply(200, service.op_mock_reset(str(data.get("tester") or "")))
                    elif op == "logs":
                        self._reply(200, service.op_logs(int(data.get("limit") or 50)))
                    else:
                        self._reply(404, {"error": "unknown_proxy_op"})
                except IsolationViolation as exc:
                    self._reply(403, {"error": str(exc)})
                except (ValueError, KeyError) as exc:
                    self._reply(400, {"error": str(exc)})
                return
            self._reply(404, {"error": "not_found"})

        def do_GET(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health" or path == "/proxy/ea-lab-staging/status":
                self._reply(200, service.op_status())
                return
            self._reply(404, {"error": "not_found"})

    return ThreadingHTTPServer((service.config.bind_host, service.config.bind_port), _Handler)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="verb", required=True)
    sub.add_parser("serve", help="run loopback staging HTTP server on 127.0.0.1:18795")
    sub.add_parser("status", help="print isolation status and table counts")
    sub.add_parser("bot-info", help="call LINE /v2/bot/info with prod-collision check")

    p_vf = sub.add_parser("validate-flex", help="validate Flex message JSON with LINE validator")
    p_vf.add_argument("--file", type=Path, required=True)
    p_vf.add_argument("--mode", choices=("reply", "push"), default="reply")

    p_rm = sub.add_parser("richmenu-tester", help="per-tester Rich Menu create/link/unlink/get")
    p_rm.add_argument("--action", choices=("create", "link", "unlink", "get"), required=True)
    p_rm.add_argument("--user-id", default="")
    p_rm.add_argument("--richmenu-id", default="")
    p_rm.add_argument("--file", type=Path, default=None)

    p_mr = sub.add_parser("mock-reset", help="reset staging simulator binding for tester A or B")
    p_mr.add_argument("--tester", required=True)

    p_lg = sub.add_parser("logs", help="return last N redacted correlation log rows")
    p_lg.add_argument("--limit", type=int, default=50)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = StagingConfig.from_env()
    try:
        cfg.validate_boot(require_live_secrets=(args.verb == "serve"))
        store = StagingStore(cfg.db_path)
    except IsolationViolation as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}), file=sys.stderr)
        return 2
    svc = StagingService(cfg, store)
    try:
        if args.verb == "serve":
            srv = make_http_server(svc)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.server_close()
            return 0
        if args.verb == "status":
            print(json.dumps(svc.op_status(), ensure_ascii=False, indent=2))
        elif args.verb == "bot-info":
            print(json.dumps(svc.op_bot_info(), ensure_ascii=False, indent=2))
        elif args.verb == "validate-flex":
            msgs = json.loads(args.file.read_text(encoding="utf-8"))
            print(json.dumps(svc.op_validate_flex(msgs, mode=args.mode), ensure_ascii=False, indent=2))
        elif args.verb == "richmenu-tester":
            body = json.loads(args.file.read_text(encoding="utf-8")) if args.file else None
            print(json.dumps(svc.op_richmenu_tester(args.action, user_id=args.user_id, richmenu_id=args.richmenu_id, body=body), ensure_ascii=False, indent=2))
        elif args.verb == "mock-reset":
            print(json.dumps(svc.op_mock_reset(args.tester), ensure_ascii=False, indent=2))
        elif args.verb == "logs":
            print(json.dumps(svc.op_logs(args.limit), ensure_ascii=False, indent=2))
        return 0
    except IsolationViolation as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}), file=sys.stderr)
        return 3
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
