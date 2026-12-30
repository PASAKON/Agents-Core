"""Shared validation, HMAC-SHA256 hashing, idempotency, and fail-closed emitters for T003 Phase 1.

Spec: `/opt/MoonieXHQ/Work/cgo-t003-phase1-funnel-events-spec-2026-12-31.md`
Schema: `schemas/cgo_funnel_events_t003.sql` (NOT applied automatically).

Hard guarantees:
  - Measurement ONLY: zero outbound customer messages, zero chat A/B branching,
    zero proactive 0-lot/dormant outreach (`Q-20261230-1831-6b3c`, `Q-20261230-1854-a1df`).
  - Uses stdlib keyed `hmac` + `hashlib.sha256` with Infisical secret `CGO_FUNNEL_HMAC_KEY`.
    Never invents, hardcodes, logs, or fetches a secret value; missing/short key fails closed
    for telemetry without interrupting chat delivery.
  - `lead_hash` and `trader_hash` are pseudonymous personal data (NOT truly anonymous while
    the key or source DBs exist). Web cookie identities (`platform='web'`) stay in a separate
    hash domain from chat identities (`tiktok`, `line`); never infer a join by time proximity.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Protocol, Sequence

HMAC_ENV_VAR = "CGO_FUNNEL_HMAC_KEY"
MIN_HMAC_KEY_BYTES = 16
ATTRIBUTION_WINDOW_DAYS = 28
COMMENT_HANDLE_WINDOW_DAYS = 7

EVENT_TYPES: tuple[str, ...] = (
    "cta_comment_matched",
    "chat_opened",
    "linkhub_outbound_clicked",
    "value_magnet_delivered",
    "broker_bind_step_sent",
    "account_number_submitted",
    "broker_verified_0_lot",
    "first_lot_traded",
    "active_30d_heartbeat",
    "dormant_14d_flagged",
    "chat_unfollowed",
)
EVENT_TYPE_SET = frozenset(EVENT_TYPES)

PLATFORMS = frozenset({"tiktok", "line", "web", "partner_api"})
BROKERS = frozenset({"xm", "exness"})
LINK_METHODS = frozenset({
    "comment_bridge_exact",
    "comment_handle_7d",
    "comment_context_exact",
    "unique_keyword_exact",
    "shared_magnet_keyword",
    "explicit_url_or_ref_token",
    "unattributed_generic",
    "chat_account_submitted",
    "webapp_broker_connect",
    "webapp_direct",
    "joined_via_account_submitted",
    "campaign_code_only",
    "line_webhook_unfollow",
})

_CHANNEL_ALIASES: dict[str, str] = {
    "mooniex": "mooniex",
    "@mooniex": "mooniex",
    "@587kfqpt": "mooniex",
    "587kfqpt": "mooniex",
    "line_mooniex": "mooniex",
    "mypasakon": "mypasakon",
    "@mypasakon": "mypasakon",
    "mpk": "mypasakon",
    "black_liquidity": "black_liquidity",
    "blackliquidity": "black_liquidity",
    "bl": "black_liquidity",
    "@black_liquidity": "black_liquidity",
    "@484hmkqs": "black_liquidity",
    "484hmkqs": "black_liquidity",
    "jadetally": "jadetally",
    "@jadetally": "jadetally",
}
_MYPASAKON_TAG_RE = re.compile(r"(?:QPHQ7|\b45775\b|ทองตรุษจีน|ชีททอง1)", re.IGNORECASE)
_CHANNEL_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_LEAD_HASH_RE = re.compile(r"^lh_[0-9a-f]{24}$")
_TRADER_HASH_RE = re.compile(r"^th_[0-9a-f]{24}$")
_SUB_IB_HASH_RE = re.compile(r"^sh_[0-9a-f]{16}$")
_LINE_USER_ID_RE = re.compile(r"^U[0-9a-f]{32}$")
_MT_ACCOUNT_RE = re.compile(r"^[0-9]{5,14}$")
_TIKTOK_VID_RE = re.compile(r"^\d{18,20}$")
_YT_VID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TIKTOK_URL_RE = re.compile(r"tiktok\.com/.*?/video/(\d{18,20})", re.IGNORECASE)
_YT_URL_RE = re.compile(r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)([A-Za-z0-9_-]{11})", re.IGNORECASE)
_REF_TOKEN_RE = re.compile(r"\[#REF:([A-Za-z0-9_-]{4,32})\]")

# Strict non-PII categorical/bucketed allowlist per event_type (Spec §3).
ALLOWED_PROPS_KEYS: dict[str, frozenset[str]] = {
    "cta_comment_matched": frozenset({"attribution_tier"}),
    "chat_opened": frozenset({"entry_surface"}),
    "linkhub_outbound_clicked": frozenset({"block_id", "position_rank", "sponsor_id", "is_unique_24h", "copied_code"}),
    "value_magnet_delivered": frozenset({"asset_id"}),
    "broker_bind_step_sent": frozenset({"route"}),
    "account_number_submitted": frozenset({"submit_surface", "first_video_id", "first_keyword_cta"}),
    "broker_verified_0_lot": frozenset({"account_type"}),
    "first_lot_traded": frozenset({"days_since_bind", "first_lot_bucket"}),
    "active_30d_heartbeat": frozenset({"lots_30d_bucket"}),
    "dormant_14d_flagged": frozenset({"days_silent"}),
    "chat_unfollowed": frozenset({"hours_since_last_bot_msg", "last_funnel_stage", "outbound_msgs_24h"}),
}

_FORBIDDEN_PROP_KEYS = frozenset({
    "user_handle", "handle", "author", "username", "display_name", "user_id", "line_user_id",
    "email", "phone", "text", "message", "raw_text", "account_id", "mt4", "mt5", "mt5_id",
    "commission_usd", "rebate_usd", "revenue_usd", "split_pct", "payout_usd",
})
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("line_user_id", re.compile(r"\bU[0-9a-f]{32}\b")),
    ("url", re.compile(r"https?://|www\.", re.IGNORECASE)),
    ("handle", re.compile(r"(?<!\w)@[A-Za-z0-9_.]{3,}")),
    ("phone", re.compile(r"(?<!\d)0[689]\d{8}(?!\d)")),
)
# Allow 18-20 digit TikTok video_ids while rejecting raw 5-14 digit MT4/MT5 account IDs inside free strings.
_RAW_ACCOUNT_STR_RE = re.compile(r"(?<!\d)\d{5,14}(?!\d)")


class FunnelValidationError(ValueError):
    """Raised when a funnel event violates schema or non-PII guardrails."""


class MissingHmacKeyError(RuntimeError):
    """Raised when `CGO_FUNNEL_HMAC_KEY` is absent, empty, or too short."""


def load_hmac_key(env: Mapping[str, str] | None = None) -> bytes:
    """Read managed HMAC secret from env (never fetches, invents, or logs the value)."""
    src = os.environ if env is None else env
    raw = str(src.get(HMAC_ENV_VAR) or "")
    key = raw.encode("utf-8")
    if len(key) < MIN_HMAC_KEY_BYTES:
        raise MissingHmacKeyError(f"{HMAC_ENV_VAR} missing or shorter than {MIN_HMAC_KEY_BYTES} bytes")
    return key


def canonicalize_channel(raw: str | None, *, tags_text: str = "") -> str:
    """Resolve channel alias consistently (CTO confirmed).

    - `@mooniex` / `@587kfqpt` -> `mooniex`
    - `@mypasakon` -> `mypasakon`
    - `@484hmkqs` / `bl` / `blackliquidity` -> `black_liquidity`
    - `@mooniex` rows switch to `mypasakon` ONLY when `tags_text` explicitly names
      `QPHQ7`, `45775`, `ทองตรุษจีน`, or `ชีททอง1`. Unattributed `@mooniex` rows stay `mooniex`.
    """
    cleaned = str(raw or "").strip().lower()
    base = _CHANNEL_ALIASES.get(cleaned, cleaned.lstrip("@"))
    if not _CHANNEL_SLUG_RE.fullmatch(base):
        raise FunnelValidationError(f"invalid channel_id: {raw!r}")
    if base == "mooniex" and tags_text and _MYPASAKON_TAG_RE.search(tags_text):
        return "mypasakon"
    return base


def _hmac_hex(key: bytes, message: str) -> str:
    if not key or len(key) < MIN_HMAC_KEY_BYTES:
        raise MissingHmacKeyError(f"{HMAC_ENV_VAR} missing or shorter than {MIN_HMAC_KEY_BYTES} bytes")
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).hexdigest()


def compute_lead_hash(
    platform: str,
    channel_id: str,
    peer_id: str,
    *,
    key: bytes | None = None,
    env: Mapping[str, str] | None = None,
    tags_text: str = "",
) -> str:
    """Compute `lh_<24hex>` using identical `@handle` normalization for TikTok comment & DM."""
    plat = str(platform or "").strip().lower()
    if plat not in ("tiktok", "line", "web"):
        raise FunnelValidationError(f"invalid lead_hash platform: {platform!r}")
    ch = canonicalize_channel(channel_id, tags_text=tags_text)
    raw_peer = str(peer_id or "").strip()
    if plat == "tiktok":
        canonical = raw_peer.lstrip("@").casefold()
        if not canonical:
            raise FunnelValidationError("empty tiktok peer_id")
    elif plat == "line":
        if not _LINE_USER_ID_RE.fullmatch(raw_peer):
            raise FunnelValidationError("invalid LINE userId format")
        canonical = raw_peer
    else:
        # Web cookie / Supabase user id stays isolated in the 'web' hash domain.
        if not raw_peer or len(raw_peer) > 128:
            raise FunnelValidationError("invalid web visitor id")
        canonical = raw_peer
    eff_key = key if key is not None else load_hmac_key(env)
    return "lh_" + _hmac_hex(eff_key, f"{plat}:{ch}:{canonical}")[:24]


def compute_trader_hash(
    broker: str,
    account_id: str,
    *,
    key: bytes | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Compute `th_<24hex>` from broker (`xm`|`exness`) and digits-only MT4/MT5 ID."""
    b = str(broker or "").strip().lower()
    if b not in BROKERS:
        raise FunnelValidationError(f"invalid broker: {broker!r}")
    digits = re.sub(r"[^0-9]", "", str(account_id or ""))
    if not _MT_ACCOUNT_RE.fullmatch(digits):
        raise FunnelValidationError("invalid MT4/MT5 account id format")
    eff_key = key if key is not None else load_hmac_key(env)
    return "th_" + _hmac_hex(eff_key, f"{b}:{digits}")[:24]


def compute_sub_ib_hash(
    sub_campaign_slug: str,
    *,
    key: bytes | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    slug = str(sub_campaign_slug or "").strip().lower()
    if not slug:
        raise FunnelValidationError("empty sub_campaign_slug")
    eff_key = key if key is not None else load_hmac_key(env)
    return "sh_" + _hmac_hex(eff_key, slug)[:16]


def _parse_utc(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if val > 1e12:
            val /= 1000.0
        return datetime.fromtimestamp(val, tz=timezone.utc)
    s = str(raw or "").strip()
    if not s:
        raise FunnelValidationError("missing occurred_at_utc")
    if s.isdigit():
        return _parse_utc(int(s))
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_idempotency_key(event_type: str, **parts: Any) -> str:
    """Exact deterministic idempotency keys from Spec §3."""
    et = str(event_type or "").strip()
    if et == "cta_comment_matched":
        return f"cmt:{parts['channel_id']}:{parts['comment_id']}"
    if et == "chat_opened":
        return f"open:{parts['platform']}:{parts['channel_id']}:{parts['lead_hash']}:{parts['yyyy_mm']}"
    if et == "linkhub_outbound_clicked":
        return f"hub:{parts['lead_hash']}:{parts['block_id']}:{parts['yyyy_mm_dd_hh']}"
    if et == "value_magnet_delivered":
        return f"mag:{parts['platform']}:{parts['lead_hash']}:{parts['asset_id']}"
    if et == "broker_bind_step_sent":
        return f"bindstep:{parts['platform']}:{parts['lead_hash']}:{parts['broker']}:{parts['yyyy_mm']}"
    if et == "account_number_submitted":
        return f"uidsub:{parts['lead_hash']}:{parts['trader_hash']}"
    if et == "broker_verified_0_lot":
        return f"ver0:{parts['trader_hash']}"
    if et == "first_lot_traded":
        return f"lot1:{parts['trader_hash']}"
    if et == "active_30d_heartbeat":
        return f"act30:{parts['trader_hash']}:{parts['yyyy_mm']}"
    if et == "dormant_14d_flagged":
        return f"dorm14:{parts['trader_hash']}:{parts['yyyy_mm_dd_episode']}"
    if et == "chat_unfollowed":
        return f"unfol:{parts['channel_id']}:{parts['lead_hash']}:{parts['yyyy_mm_dd']}"
    raise FunnelValidationError(f"unknown event_type for idempotency_key: {et!r}")


def _check_string_no_pii(field_name: str, value: str, *, allow_raw_digits: bool = False) -> None:
    for label, pat in _PII_PATTERNS:
        if pat.search(value):
            raise FunnelValidationError(f"PII pattern ({label}) rejected in {field_name}")
    if not allow_raw_digits and _RAW_ACCOUNT_STR_RE.search(value):
        raise FunnelValidationError(f"raw numeric id rejected in {field_name}")


def validate_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize one `cgo_funnel_events` payload (fails loudly on PII or bad schema)."""
    et = str(event.get("event_type") or "").strip()
    if et not in EVENT_TYPE_SET:
        raise FunnelValidationError(f"invalid event_type: {et!r}")

    idem = str(event.get("idempotency_key") or "").strip()
    if not idem or len(idem) > 200:
        raise FunnelValidationError("invalid idempotency_key")
    for label, pat in _PII_PATTERNS:
        if pat.search(idem):
            raise FunnelValidationError(f"PII pattern ({label}) rejected in idempotency_key")

    occ_iso = _iso_utc(_parse_utc(event.get("occurred_at_utc")))
    ch = canonicalize_channel(event.get("channel_id"))
    plat = str(event.get("platform") or "").strip().lower()
    if plat not in PLATFORMS:
        raise FunnelValidationError(f"invalid platform: {plat!r}")

    lead_hash = event.get("lead_hash")
    lead_hash = str(lead_hash).strip() if lead_hash is not None and str(lead_hash).strip() else None
    if lead_hash is not None and not _LEAD_HASH_RE.fullmatch(lead_hash):
        raise FunnelValidationError("invalid lead_hash format")

    trader_hash = event.get("trader_hash")
    trader_hash = str(trader_hash).strip() if trader_hash is not None and str(trader_hash).strip() else None
    if trader_hash is not None and not _TRADER_HASH_RE.fullmatch(trader_hash):
        raise FunnelValidationError("invalid trader_hash format")

    if lead_hash is None and trader_hash is None:
        raise FunnelValidationError("at least one of lead_hash or trader_hash is required")
    if et == "account_number_submitted" and (lead_hash is None or trader_hash is None):
        raise FunnelValidationError("account_number_submitted requires both lead_hash and trader_hash")
    if et == "chat_unfollowed" and (plat != "line" or lead_hash is None):
        raise FunnelValidationError("chat_unfollowed requires platform='line' and lead_hash")

    sub_ib_hash = event.get("parent_sub_ib_hash")
    sub_ib_hash = str(sub_ib_hash).strip() if sub_ib_hash is not None and str(sub_ib_hash).strip() else None
    if sub_ib_hash is not None and not _SUB_IB_HASH_RE.fullmatch(sub_ib_hash):
        raise FunnelValidationError("invalid parent_sub_ib_hash format")

    video_id = event.get("video_id")
    video_id = str(video_id).strip() if video_id is not None and str(video_id).strip() else None
    if video_id is not None and not (_TIKTOK_VID_RE.fullmatch(video_id) or _YT_VID_RE.fullmatch(video_id)):
        raise FunnelValidationError(f"invalid video_id format: {video_id!r}")

    broker = event.get("broker")
    broker = str(broker).strip().lower() if broker is not None and str(broker).strip() else None
    if broker is not None and broker not in BROKERS:
        raise FunnelValidationError(f"invalid broker: {broker!r}")

    link_method = str(event.get("link_method") or "").strip()
    if link_method not in LINK_METHODS:
        raise FunnelValidationError(f"invalid link_method: {link_method!r}")

    ep_code = str(event.get("ep_code") or "").strip() or None
    keyword_cta = str(event.get("keyword_cta") or "").strip() or None
    campaign_code = str(event.get("campaign_code") or "").strip() or None
    for fname, fval in (("ep_code", ep_code), ("keyword_cta", keyword_cta), ("campaign_code", campaign_code)):
        if fval is not None:
            _check_string_no_pii(fname, fval, allow_raw_digits=(fname == "campaign_code"))

    raw_props = event.get("props_json")
    if raw_props is None:
        raw_props = {}
    if not isinstance(raw_props, Mapping):
        raise FunnelValidationError("props_json must be a mapping")
    allowed = ALLOWED_PROPS_KEYS[et]
    clean_props: dict[str, Any] = {}
    for k, v in raw_props.items():
        ks = str(k)
        if ks.lower() in _FORBIDDEN_PROP_KEYS or ks not in allowed:
            raise FunnelValidationError(f"disallowed props_json key {ks!r} for {et}")
        if isinstance(v, str):
            allow_digits = ks in ("first_video_id", "block_id", "sponsor_id")
            _check_string_no_pii(f"props_json.{ks}", v, allow_raw_digits=allow_digits)
        elif not isinstance(v, (int, float, bool)) and v is not None:
            raise FunnelValidationError(f"props_json.{ks} must be scalar")
        clean_props[ks] = v

    return {
        "idempotency_key": idem,
        "occurred_at_utc": occ_iso,
        "event_type": et,
        "channel_id": ch,
        "platform": plat,
        "lead_hash": lead_hash,
        "trader_hash": trader_hash,
        "parent_sub_ib_hash": sub_ib_hash,
        "video_id": video_id,
        "ep_code": ep_code,
        "keyword_cta": keyword_cta,
        "broker": broker,
        "campaign_code": campaign_code,
        "link_method": link_method,
        "props_json": clean_props,
    }


def resolve_chat_clip_link(
    *,
    platform: str,
    channel_id: str,
    occurred_at_utc: Any,
    lead_hash: str | None = None,
    source_comment_video_id: str | None = None,
    inbound_text: str = "",
    unique_clip_keywords: Sequence[Mapping[str, Any]] = (),
    prior_events: Sequence[Mapping[str, Any]] = (),
    ref_token_map: Mapping[str, str] | None = None,
    known_yt_ids: frozenset[str] = frozenset(),
) -> dict[str, str | None]:
    """Deterministic Rule Set A (Spec §4.1) — ZERO time-proximity guessing."""
    ch = canonicalize_channel(channel_id)
    plat = str(platform or "").strip().lower()
    now_dt = _parse_utc(occurred_at_utc)

    # 1a. Direct FK `conversations.source_comment_id` -> `actions.context`
    src_vid = str(source_comment_video_id or "").strip()
    if _TIKTOK_VID_RE.fullmatch(src_vid):
        return {"video_id": src_vid, "ep_code": None, "keyword_cta": None, "link_method": "comment_bridge_exact"}

    # 1b. Same-handle hash bridge (<= 7d, same platform='tiktok' & channel_id & lead_hash)
    if plat == "tiktok" and lead_hash:
        cutoff = now_dt - timedelta(days=COMMENT_HANDLE_WINDOW_DAYS)
        best: tuple[datetime, Mapping[str, Any]] | None = None
        for ev in prior_events:
            if (
                ev.get("event_type") == "cta_comment_matched"
                and ev.get("platform") == "tiktok"
                and ev.get("channel_id") == ch
                and ev.get("lead_hash") == lead_hash
                and ev.get("video_id")
            ):
                ev_dt = _parse_utc(ev["occurred_at_utc"])
                if cutoff <= ev_dt <= now_dt and (best is None or ev_dt > best[0]):
                    best = (ev_dt, ev)
        if best is not None:
            ev = best[1]
            return {
                "video_id": str(ev["video_id"]),
                "ep_code": str(ev["ep_code"]) if ev.get("ep_code") else None,
                "keyword_cta": str(ev["keyword_cta"]) if ev.get("keyword_cta") else None,
                "link_method": "comment_handle_7d",
            }

    # 2. Unique clip keyword (exact or fuzzy_aliases) or honest shared magnet keyword (video_id=None)
    text = str(inbound_text or "")
    text_low = text.casefold()
    if text_low:
        for entry in unique_clip_keywords:
            if not isinstance(entry, Mapping) or entry.get("enabled") is False:
                continue
            entry_ch = canonicalize_channel(entry.get("channel") or ch)
            if entry_ch != ch and not (ch == "mooniex" and entry_ch == "mypasakon"):
                continue
            terms = (entry.get("keyword"), *(entry.get("fuzzy_aliases") or ()))
            for term in terms:
                ts = str(term or "").strip()
                if ts and ts.casefold() in text_low:
                    vid_raw = str(entry.get("video_id") or "").strip()
                    vid = vid_raw if (_TIKTOK_VID_RE.fullmatch(vid_raw) or _YT_VID_RE.fullmatch(vid_raw)) else None
                    ep = str(entry.get("ep_code") or entry.get("clip_id") or "").strip() or None
                    return {
                        "video_id": vid,
                        "ep_code": ep if vid else None,
                        "keyword_cta": str(entry.get("keyword") or ts),
                        "link_method": "unique_keyword_exact" if vid else "shared_magnet_keyword",
                    }

    # 3. Explicit TikTok/YouTube clip URL or signed `[#REF:<token>]`
    m_tt = _TIKTOK_URL_RE.search(text)
    if m_tt:
        return {"video_id": m_tt.group(1), "ep_code": None, "keyword_cta": None, "link_method": "explicit_url_or_ref_token"}
    m_yt = _YT_URL_RE.search(text)
    if m_yt and (not known_yt_ids or m_yt.group(1) in known_yt_ids):
        return {"video_id": m_yt.group(1), "ep_code": None, "keyword_cta": None, "link_method": "explicit_url_or_ref_token"}
    m_ref = _REF_TOKEN_RE.search(text)
    if m_ref and ref_token_map:
        mapped = str(ref_token_map.get(m_ref.group(1)) or "").strip()
        if _TIKTOK_VID_RE.fullmatch(mapped) or _YT_VID_RE.fullmatch(mapped):
            return {"video_id": mapped, "ep_code": None, "keyword_cta": None, "link_method": "explicit_url_or_ref_token"}

    # 4. Honest NULL — never guess by recency.
    return {"video_id": None, "ep_code": None, "keyword_cta": None, "link_method": "unattributed_generic"}


class FunnelSink(Protocol):
    def write_event(self, event: Mapping[str, Any]) -> bool:
        """Persist validated event idempotently. Returns True if newly inserted, False if duplicate."""


class JsonlFunnelSink:
    """Append-only idempotent JSONL sink for offline tests, dry runs, and staging replay."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _existing_keys(self) -> set[str]:
        if not self.path.is_file():
            return set()
        keys: set[str] = set()
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                k = obj.get("idempotency_key")
                if k:
                    keys.add(str(k))
            except ValueError:
                continue
        return keys

    def write_event(self, event: Mapping[str, Any]) -> bool:
        clean = validate_event(event)
        existing = self._existing_keys()
        if clean["idempotency_key"] in existing:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(clean, ensure_ascii=False, sort_keys=True) + "\n")
        return True


class PostgresFunnelSink:
    """Parameterized `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING` writer."""

    def __init__(self, db_url: str, *, connect_fn: Callable[..., Any] | None = None) -> None:
        self.db_url = str(db_url or "").strip()
        self._connect_fn = connect_fn

    def write_event(self, event: Mapping[str, Any]) -> bool:
        if not self.db_url:
            raise RuntimeError("empty Postgres db_url")
        clean = validate_event(event)
        if self._connect_fn is not None:
            conn = self._connect_fn(self.db_url)
        else:
            import psycopg  # type: ignore[import-not-found]
            conn = psycopg.connect(self.db_url)
        sql = (
            "INSERT INTO public.cgo_funnel_events ("
            "idempotency_key, occurred_at_utc, event_type, channel_id, platform, "
            "lead_hash, trader_hash, parent_sub_ib_hash, video_id, ep_code, "
            "keyword_cta, broker, campaign_code, link_method, props_json"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb) "
            "ON CONFLICT (idempotency_key) DO NOTHING"
        )
        params = (
            clean["idempotency_key"],
            clean["occurred_at_utc"],
            clean["event_type"],
            clean["channel_id"],
            clean["platform"],
            clean["lead_hash"],
            clean["trader_hash"],
            clean["parent_sub_ib_hash"],
            clean["video_id"],
            clean["ep_code"],
            clean["keyword_cta"],
            clean["broker"],
            clean["campaign_code"],
            clean["link_method"],
            json.dumps(clean["props_json"], ensure_ascii=False),
        )
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    return bool(cur.rowcount and cur.rowcount > 0)
        finally:
            conn.close()


def emit_safe(sink: FunnelSink | None, builder: Callable[[], Mapping[str, Any]]) -> dict[str, Any]:
    """Fail-closed telemetry wrapper: NEVER raises into chat delivery."""
    if sink is None:
        return {"emitted": False, "inserted": False, "reason": "no_sink"}
    try:
        event = validate_event(builder())
        inserted = bool(sink.write_event(event))
        return {"emitted": True, "inserted": inserted, "idempotency_key": event["idempotency_key"]}
    except MissingHmacKeyError as exc:
        return {"emitted": False, "inserted": False, "reason": f"hmac_unavailable:{exc}"}
    except FunnelValidationError as exc:
        return {"emitted": False, "inserted": False, "reason": f"validation_failed:{exc}"}
    except Exception as exc:  # noqa: BLE001 -- telemetry must never disrupt customer chat
        return {"emitted": False, "inserted": False, "reason": f"sink_error:{type(exc).__name__}"}


def ingest_line_unfollow_event(
    event: Mapping[str, Any],
    *,
    channel_id: str,
    sink: FunnelSink | None,
    tags_text: str = "",
    key: bytes | None = None,
    env: Mapping[str, str] | None = None,
    meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Capture LINE OA `events[].type == 'unfollow'` idempotently (zero outbound messages)."""
    if str(event.get("type") or "").strip().lower() != "unfollow":
        return {"emitted": False, "inserted": False, "reason": "not_unfollow"}

    def _build() -> dict[str, Any]:
        src = event.get("source") if isinstance(event.get("source"), Mapping) else {}
        uid = str(src.get("userId") or "")
        occ = _parse_utc(event.get("timestamp"))
        ch = canonicalize_channel(channel_id, tags_text=tags_text)
        lh = compute_lead_hash("line", ch, uid, key=key, env=env)
        day_str = occ.strftime("%Y-%m-%d")
        props: dict[str, Any] = {}
        if isinstance(meta, Mapping):
            for k in ("hours_since_last_bot_msg", "last_funnel_stage", "outbound_msgs_24h"):
                if k in meta and meta[k] is not None:
                    props[k] = meta[k]
        return {
            "idempotency_key": build_idempotency_key("chat_unfollowed", channel_id=ch, lead_hash=lh, yyyy_mm_dd=day_str),
            "occurred_at_utc": _iso_utc(occ),
            "event_type": "chat_unfollowed",
            "channel_id": ch,
            "platform": "line",
            "lead_hash": lh,
            "trader_hash": None,
            "video_id": None,
            "ep_code": None,
            "keyword_cta": None,
            "broker": None,
            "campaign_code": None,
            "link_method": "line_webhook_unfollow",
            "props_json": props,
        }

    return emit_safe(sink, _build)


def record_account_submission(
    *,
    platform: str,
    channel_id: str,
    peer_id: str,
    broker: str,
    account_id: str,
    occurred_at_utc: Any,
    submit_surface: str,
    sink: FunnelSink | None,
    tags_text: str = "",
    prior_events: Sequence[Mapping[str, Any]] = (),
    key: bytes | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Emit bridge row `account_number_submitted` (both `lead_hash` and `trader_hash` non-null).

    Attribution uses a 28-day window within the SAME `(platform, lead_hash)` identity domain only.
    Never bridges browser-cookie (`web`) rows to chat rows by time proximity.
    """
    def _build() -> dict[str, Any]:
        plat = str(platform or "").strip().lower()
        ch = canonicalize_channel(channel_id, tags_text=tags_text)
        occ = _parse_utc(occurred_at_utc)
        eff_key = key if key is not None else load_hmac_key(env)
        lh = compute_lead_hash(plat, ch, peer_id, key=eff_key)
        th = compute_trader_hash(broker, account_id, key=eff_key)
        cutoff = occ - timedelta(days=ATTRIBUTION_WINDOW_DAYS)

        touched: list[tuple[datetime, Mapping[str, Any]]] = []
        for ev in prior_events:
            if (
                ev.get("platform") == plat
                and ev.get("lead_hash") == lh
                and (ev.get("video_id") or ev.get("keyword_cta"))
            ):
                ev_dt = _parse_utc(ev["occurred_at_utc"])
                if cutoff <= ev_dt <= occ:
                    touched.append((ev_dt, ev))
        touched.sort(key=lambda pair: pair[0])

        props: dict[str, Any] = {"submit_surface": submit_surface}
        video_id: str | None = None
        ep_code: str | None = None
        keyword_cta: str | None = None
        if touched:
            first_ev = touched[0][1]
            last_ev = touched[-1][1]
            if first_ev.get("video_id"):
                props["first_video_id"] = str(first_ev["video_id"])
            if first_ev.get("keyword_cta"):
                props["first_keyword_cta"] = str(first_ev["keyword_cta"])
            video_id = str(last_ev["video_id"]) if last_ev.get("video_id") else None
            ep_code = str(last_ev["ep_code"]) if last_ev.get("ep_code") else None
            keyword_cta = str(last_ev["keyword_cta"]) if last_ev.get("keyword_cta") else None

        return {
            "idempotency_key": build_idempotency_key("account_number_submitted", lead_hash=lh, trader_hash=th),
            "occurred_at_utc": _iso_utc(occ),
            "event_type": "account_number_submitted",
            "channel_id": ch,
            "platform": plat,
            "lead_hash": lh,
            "trader_hash": th,
            "video_id": video_id,
            "ep_code": ep_code,
            "keyword_cta": keyword_cta,
            "broker": str(broker).strip().lower(),
            "campaign_code": None,
            "link_method": "webapp_broker_connect" if plat == "web" else "chat_account_submitted",
            "props_json": props,
        }

    return emit_safe(sink, _build)


def default_funnel_sink_from_env(env: Mapping[str, str] | None = None) -> FunnelSink | None:
    """Opt-in sink factory (`CGO_FUNNEL_EVENTS_OUT` JSONL path). Returns None when unconfigured."""
    src = os.environ if env is None else env
    out = str(src.get("CGO_FUNNEL_EVENTS_OUT") or "").strip()
    if out:
        return JsonlFunnelSink(Path(out))
    return None
