"""Domain models, strict state machine, masking, and pseudonymization."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .time_utils import format_thai_time

EMPTY_DATA_TEXT = "ยังไม่มีข้อมูล"
PAIRING_EXPIRY_SECONDS = 300  # 5 minutes
CONFIRM_EXPIRY_SECONDS = 60   # 60 seconds
HEARTBEAT_STALE_SECONDS = 180 # >180 seconds marks EA offline/stale


class AccountEnv(str, Enum):
    DEMO = "DEMO"
    LIVE = "LIVE"


class IBStatus(str, Enum):
    PENDING = "pending"
    VERIFIED = "verified"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"


class CommandType(str, Enum):
    PAUSE_NEW_ENTRIES = "pause_new_entries"
    RESUME_EA = "resume_ea"
    SWITCH_ACCOUNT = "switch_account"
    UNLINK_ACCOUNT = "unlink_account"


class CommandState(str, Enum):
    PENDING = "pending"
    ACKNOWLEDGED = "acknowledged"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


TERMINAL_STATES: frozenset[CommandState] = frozenset(
    {
        CommandState.ACKNOWLEDGED,
        CommandState.REJECTED,
        CommandState.EXPIRED,
        CommandState.CANCELLED,
    }
)

ALLOWED_TRANSITIONS: dict[CommandState, frozenset[CommandState]] = {
    CommandState.PENDING: frozenset(
        {
            CommandState.ACKNOWLEDGED,
            CommandState.REJECTED,
            CommandState.EXPIRED,
            CommandState.CANCELLED,
        }
    ),
    CommandState.ACKNOWLEDGED: frozenset(),
    CommandState.REJECTED: frozenset(),
    CommandState.EXPIRED: frozenset(),
    CommandState.CANCELLED: frozenset(),
}


class InvalidStateTransition(ValueError):
    """Raised when attempting an illegal command state transition."""


def mask_account(account_number: str | None) -> str:
    """Return masked account string (****1234). Never exposes full account number."""
    if not account_number:
        return EMPTY_DATA_TEXT
    cleaned = str(account_number).strip()
    if not cleaned:
        return EMPTY_DATA_TEXT
    tail = cleaned[-4:] if len(cleaned) >= 4 else cleaned
    return f"****{tail}"


def pseudonymize_user(user_id: str | None, hmac_key: str) -> str:
    """Keyed HMAC pseudonym for structured logs (never reversible without key)."""
    if not user_id:
        return "u_unknown"
    if not hmac_key or not hmac_key.strip():
        raise ValueError("pseudonymize_user requires a non-empty HMAC key")
    digest = hmac.new(
        hmac_key.encode("utf-8"),
        str(user_id).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"u_{digest[:12]}"


def make_opaque_token(nbytes: int = 24) -> str:
    """Generate a URL-safe opaque single-use token."""
    return secrets.token_urlsafe(nbytes)


def make_pairing_code() -> str:
    """Generate a short human-readable single-use 5-minute pairing code."""
    raw = secrets.token_hex(4).upper()
    return f"MX-{raw[:4]}-{raw[4:]}"


@dataclass(frozen=True)
class AccountKey:
    """Canonical trading account identity: broker_server + account_number + env."""

    broker_server: str
    account_number: str
    env: AccountEnv

    def __post_init__(self) -> None:
        if not self.broker_server or not self.broker_server.strip():
            raise ValueError("broker_server must be non-empty")
        if not self.account_number or not self.account_number.strip():
            raise ValueError("account_number must be non-empty")
        if not isinstance(self.env, AccountEnv):
            raise ValueError("env must be AccountEnv.DEMO or AccountEnv.LIVE")

    @property
    def masked(self) -> str:
        return mask_account(self.account_number)

    @property
    def canonical_id(self) -> str:
        return f"{self.env.value}|{self.broker_server.strip()}|{self.account_number.strip()}"


@dataclass
class AccountSnapshot:
    """Telemetry snapshot separating EA vs VPS state and Estimated vs Confirmed rebate."""

    ea_state: str | None = None
    vps_state: str | None = None
    vps_owner_mode: str | None = None  # "own" | "team" (never includes passwords or permanent remote links)
    last_heartbeat_ts: float | None = None
    vps_uptime_pct: float | None = None
    vps_latency_ms: int | None = None
    period_label: str | None = None
    currency: str | None = None
    data_source: str | None = None
    equity: float | None = None
    floating_pnl: float | None = None
    drawdown_pct: float | None = None
    open_orders: int | None = None
    closed_lots: float | None = None
    net_pnl: float | None = None
    estimated_rebate_usd: float | None = None
    confirmed_rebate_usd: float | None = None

    def is_stale(self, now_ts: float, threshold_s: float = HEARTBEAT_STALE_SECONDS) -> bool:
        if self.last_heartbeat_ts is None:
            return True
        return (float(now_ts) - float(self.last_heartbeat_ts)) > float(threshold_s)

    def to_dashboard_dict(self, *, now_ts: float) -> dict[str, Any]:
        """Serialize strictly separating EA vs VPS and Estimated vs Confirmed rebate."""
        stale = self.is_stale(now_ts)
        heartbeat_age = None if self.last_heartbeat_ts is None else max(0, int(now_ts - self.last_heartbeat_ts))
        return {
            "ea_status": (
                EMPTY_DATA_TEXT
                if self.ea_state is None
                else ("offline_stale" if stale else self.ea_state)
            ),
            "vps_status": EMPTY_DATA_TEXT if self.vps_state is None else self.vps_state,
            "vps_owner_mode": EMPTY_DATA_TEXT if self.vps_owner_mode is None else self.vps_owner_mode,
            "vps_contains_password_or_remote_link": False,
            "is_stale": stale,
            "heartbeat_age_s": heartbeat_age,
            "last_heartbeat_th": format_thai_time(self.last_heartbeat_ts),
            "vps_uptime_pct": self.vps_uptime_pct,
            "vps_latency_ms": self.vps_latency_ms,
            "metadata": {
                "period": EMPTY_DATA_TEXT if self.period_label is None else self.period_label,
                "currency": EMPTY_DATA_TEXT if self.currency is None else self.currency,
                "source": EMPTY_DATA_TEXT if self.data_source is None else self.data_source,
            },
            "metrics": {
                "equity": self.equity,
                "floating_pnl": self.floating_pnl,
                "drawdown_pct": self.drawdown_pct,
                "open_orders": self.open_orders,
                "closed_lots": self.closed_lots,
                "net_pnl": self.net_pnl,
            },
            "rebates": {
                "estimated_rebate_usd": self.estimated_rebate_usd,
                "confirmed_rebate_usd": self.confirmed_rebate_usd,
                "currency": "USD",
                "period": EMPTY_DATA_TEXT if self.period_label is None else self.period_label,
                "source": EMPTY_DATA_TEXT if self.data_source is None else self.data_source,
                "do_not_sum": True,
                "note_th": "รีเบตประมาณการและรีเบตยืนยันแล้วแยกแสดงชัดเจน ห้ามนำมาบวกซ้ำ",
            },
            "pricing_disclaimer_th": "ไม่แสดงข้อมูล VIP 18 หรือราคา VPS ที่ยังไม่ยืนยัน",
            "risk_notice_th": "พักเปิดไม้ใหม่/IB หมดอายุ/LINE ล่ม ยังต้องจัดการความเสี่ยงไม้เดิม",
            "empty_text": EMPTY_DATA_TEXT,
        }


@dataclass
class AccountRecord:
    """User-owned trading account binding with opaque server-issued reference."""

    account_ref: str
    owner_user_id: str
    key: AccountKey
    ib_status: IBStatus = IBStatus.PENDING
    ownership_verified: bool = False  # Strictly separate from ib_status!
    label: str = "DEMO Account"
    snapshot: AccountSnapshot = field(default_factory=AccountSnapshot)
    active: bool = True

    def public_summary(self, *, now_ts: float) -> dict[str, Any]:
        return {
            "account_ref": self.account_ref,
            "masked_account": self.key.masked,
            "broker_server": self.key.broker_server,
            "env": self.key.env.value,
            "badge": self.key.env.value,
            "ib_status": self.ib_status.value,
            "ownership_verified": self.ownership_verified,
            "label": self.label,
            "active": self.active,
            "dashboard": self.snapshot.to_dashboard_dict(now_ts=now_ts),
        }


@dataclass
class PairingSession:
    """Single-use 5-minute pairing code session (never collects MT5 password)."""

    code: str
    user_id: str
    key: AccountKey
    created_at: float
    expires_at: float
    consumed: bool = False

    def is_expired(self, now_ts: float) -> bool:
        return float(now_ts) >= float(self.expires_at)


@dataclass
class CommandRecord:
    """Stateful command record obeying pending -> acknowledged|rejected|expired|cancelled."""

    command_id: str
    nonce: str
    user_id: str
    account_ref: str
    account_key: AccountKey
    command_type: CommandType
    created_at: float
    expires_at: float
    state: CommandState = CommandState.PENDING
    confirmed: bool = False
    executed_count: int = 0
    reason: str | None = None
    updated_at: float = 0.0
    acked_at: float | None = None

    def is_expired(self, now_ts: float) -> bool:
        return float(now_ts) >= float(self.expires_at)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    def transition(
        self,
        new_state: CommandState,
        *,
        now_ts: float,
        reason: str | None = None,
    ) -> bool:
        if self.state == new_state and new_state in TERMINAL_STATES:
            return False
        allowed = ALLOWED_TRANSITIONS.get(self.state, frozenset())
        if new_state not in allowed:
            raise InvalidStateTransition(
                f"Illegal transition {self.state.value} -> {new_state.value} for {self.command_id}"
            )
        self.state = new_state
        self.updated_at = float(now_ts)
        if reason is not None:
            self.reason = reason
        if new_state == CommandState.ACKNOWLEDGED:
            self.acked_at = float(now_ts)
        return True

    def can_report_success(self) -> bool:
        return self.state == CommandState.ACKNOWLEDGED and self.acked_at is not None

    def to_history_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "account_ref": self.account_ref,
            "masked_account": self.account_key.masked,
            "broker_server": self.account_key.broker_server,
            "env": self.account_key.env.value,
            "command_type": self.command_type.value,
            "state": self.state.value,
            "reason": self.reason,
            "created_at_th": format_thai_time(self.created_at),
            "expires_at_th": format_thai_time(self.expires_at),
            "updated_at_th": format_thai_time(self.updated_at or self.created_at),
            "acked_at_th": format_thai_time(self.acked_at),
            "executed_count": self.executed_count,
        }
