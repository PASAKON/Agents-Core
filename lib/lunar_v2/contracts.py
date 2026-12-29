"""Core immutable data contracts for LuNar v2 (#141)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CanonicalTurn:
    plug_id: str
    platform: str
    thread_id: str
    text: str
    user_handle: str = ""
    has_media: bool = False
    message_count: int = 1
    reply_token: str | None = None
    reply_token_age_s: float | None = None
    active_playbook: str | None = None
    stage: str = ""
    timestamp_s: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PlatformPolicy:
    platform: str
    max_chars_per_bubble: int
    max_bubbles: int
    strip_urls: bool = False
    strip_url_scheme_only: bool = False
    strip_pct_and_dollar: bool = False
    strip_code_words: bool = False
    strip_emojis_and_glyphs: bool = False
    append_line_oa_buffer_on_url_strip: bool = False
    prepend_mention: bool = False
    prefer_free_reply_token: bool = False
    free_reply_token_max_age_s: float = 55.0
    default_transport: str = "cdp"
    fallback_transport: str = ""


@dataclass(frozen=True)
class DeliveryReceipt:
    transport: str
    formatted_bubbles: tuple[str, ...]
    url_stripped: bool = False
    holding_ack_sent: bool = False


@dataclass(frozen=True)
class RouteRule:
    id: str
    playbook: str
    priority: int = 1
    default: bool = False
    match_keywords: tuple[str, ...] = ()
    match_any_regex: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlaybookSpec:
    id: str
    version: str
    description: str
    pattern: str
    tool_pack: tuple[str, ...] = ()
    requires_private_vars: tuple[str, ...] = ()
    triggers: tuple[str, ...] = ()
    forbidden_terms: tuple[str, ...] = ()
    default_escalate_lane: str = "cos"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PlugSpec:
    plug_id: str
    channel_slug: str
    platform: str
    active: bool
    routes: tuple[RouteRule, ...]
    cdp_port: int | None = None
    home_lock_key: str = ""
    self_handle: str = ""
    typing_settle_s: float = 75.0
    prefer_free_reply_token: bool = False
    fallback_driver: str = ""
    state_dir: str = ""
    ledger_db: str = ""
    private_vars_file: str = "private.yaml"
    fact_channel: str = ""
    line_oa_buffer: str = ""
    forbid_handles: tuple[str, ...] = ()
    banned_codes: tuple[str, ...] = ()
    forbid_pct_promises: bool = True
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def ledger_path(self) -> str:
        if not self.state_dir or not self.ledger_db:
            return ""
        return f"{self.state_dir.rstrip('/')}/{self.ledger_db}"


@dataclass(frozen=True)
class KernelOutcome:
    plug_id: str
    platform: str
    playbook_id: str
    route_id: str
    action: str  # "reply" | "needs_human" | "holding_ack"
    transport: str
    bubbles: tuple[str, ...]
    firewall_ok: bool
    firewall_reasons: tuple[str, ...] = ()
    escalate_lane: str = ""
    stage: str = ""
    url_stripped: bool = False
    tool_calls: tuple[str, ...] = ()
    reason: str = ""
