"""Server-side LIFF ID token verification and CSRF no-store session manager."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
from dataclasses import dataclass
from typing import Any

from .time_utils import ClockFn

DEFAULT_ISSUER = "https://access.line.me"

NO_STORE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-store, no-cache, must-revalidate, private",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class LIFFAuthError(PermissionError):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + padding).encode("ascii"))


def sign_test_id_token(claims: dict[str, Any], signing_key: str) -> str:
    if not signing_key or not signing_key.strip():
        raise ValueError("signing_key must be non-empty")
    header = {"alg": "HS256", "typ": "JWT"}
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(signing_key.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


@dataclass(frozen=True)
class LIFFSession:
    session_id: str
    csrf_token: str
    user_id: str
    issued_at: float
    expires_at: float
    headers: dict[str, str]


class LIFFAuthService:
    def __init__(
        self,
        *,
        expected_aud: str,
        signing_key: str,
        expected_iss: str = DEFAULT_ISSUER,
        session_ttl_s: int = 900,
        clock_fn: ClockFn | None = None,
    ) -> None:
        if not expected_aud or not expected_aud.strip():
            raise ValueError("expected_aud must be non-empty")
        if not signing_key or not signing_key.strip():
            raise ValueError("signing_key must be non-empty (fail closed)")
        self.expected_aud = expected_aud.strip()
        self._signing_key = signing_key
        self.expected_iss = expected_iss
        self.session_ttl_s = int(session_ttl_s)
        self._clock = clock_fn
        self._lock = threading.RLock()
        self._issued_nonces: dict[str, float] = {}
        self._consumed_nonces: set[str] = set()
        self._sessions: dict[str, LIFFSession] = {}

    def _now(self) -> float:
        if self._clock is not None:
            return float(self._clock())
        import time

        return time.time()

    def issue_login_nonce(self, *, ttl_s: int = 300) -> str:
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            self._issued_nonces[nonce] = self._now() + ttl_s
        return nonce

    def verify_id_token(self, token: str, *, expected_nonce: str) -> dict[str, Any]:
        if not token or not isinstance(token, str):
            raise LIFFAuthError("missing_token", "ID token required")
        if not expected_nonce:
            raise LIFFAuthError("missing_nonce", "Expected nonce required")
        parts = token.split(".")
        if len(parts) != 3:
            raise LIFFAuthError("malformed_token", "Expected 3 JWT segments")
        h_b64, p_b64, s_b64 = parts
        try:
            header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
            claims = json.loads(_b64url_decode(p_b64).decode("utf-8"))
            provided_sig = _b64url_decode(s_b64)
        except Exception as exc:
            raise LIFFAuthError("decode_error", "Malformed JWT encoding") from exc

        if not isinstance(header, dict) or header.get("alg") != "HS256":
            raise LIFFAuthError("invalid_alg", "Only HS256 is accepted by offline verifier")
        if not isinstance(claims, dict):
            raise LIFFAuthError("invalid_claims", "Claims must be JSON object")

        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        expected_sig = hmac.new(self._signing_key.encode("utf-8"), signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(provided_sig, expected_sig):
            raise LIFFAuthError("invalid_signature", "Token signature mismatch")

        now_ts = self._now()
        if claims.get("iss") != self.expected_iss:
            raise LIFFAuthError("invalid_iss", "Unexpected issuer")
        if claims.get("aud") != self.expected_aud:
            raise LIFFAuthError("invalid_aud", "Unexpected audience")
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or float(exp) <= now_ts:
            raise LIFFAuthError("token_expired", "ID token expired")
        iat = claims.get("iat")
        if isinstance(iat, (int, float)) and float(iat) > now_ts + 60:
            raise LIFFAuthError("token_future_iat", "ID token issued in future")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise LIFFAuthError("missing_sub", "Token missing subject")

        token_nonce = claims.get("nonce")
        with self._lock:
            if token_nonce != expected_nonce:
                raise LIFFAuthError("nonce_mismatch", "Nonce mismatch")
            if expected_nonce in self._consumed_nonces:
                raise LIFFAuthError("nonce_replayed", "Nonce already consumed")
            nonce_exp = self._issued_nonces.get(expected_nonce)
            if nonce_exp is None or nonce_exp <= now_ts:
                raise LIFFAuthError("nonce_invalid_or_expired", "Nonce unknown or expired")
            self._consumed_nonces.add(expected_nonce)
            self._issued_nonces.pop(expected_nonce, None)

        return claims

    def create_session_from_token(self, token: str, *, expected_nonce: str) -> LIFFSession:
        claims = self.verify_id_token(token, expected_nonce=expected_nonce)
        now_ts = self._now()
        session = LIFFSession(
            session_id=secrets.token_urlsafe(32),
            csrf_token=secrets.token_urlsafe(24),
            user_id=claims["sub"],
            issued_at=now_ts,
            expires_at=now_ts + self.session_ttl_s,
            headers=dict(NO_STORE_HEADERS),
        )
        with self._lock:
            self._sessions[session.session_id] = session
        return session

    def verify_request(
        self,
        *,
        session_id: str,
        csrf_token: str | None = None,
        mutating: bool = False,
    ) -> LIFFSession:
        now_ts = self._now()
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise LIFFAuthError("session_not_found", "Invalid session")
            if session.expires_at <= now_ts:
                self._sessions.pop(session_id, None)
                raise LIFFAuthError("session_expired", "Session expired")
        if mutating:
            if not csrf_token or not hmac.compare_digest(csrf_token, session.csrf_token):
                raise LIFFAuthError("invalid_csrf", "Missing or invalid CSRF token")
        return session

    def revoke_user_sessions(self, user_id: str) -> int:
        """Revoke all active LIFF sessions for a user (required on account switch/unlink/kill-switch)."""
        with self._lock:
            to_drop = [sid for sid, sess in self._sessions.items() if sess.user_id == user_id]
            for sid in to_drop:
                self._sessions.pop(sid, None)
            return len(to_drop)
