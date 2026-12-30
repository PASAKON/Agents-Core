"""Wave-1 WP-4A deterministic Partner IB activation classifier (`$0`, `0` LLM tokens, `0%` PII logs).

Reads existing Contabo Partner REST APIs (`http://127.0.0.1:3011/internal/sompong/partner/{lookup,volume}`)
and classifies an XM or Exness trading account into 3 sanitized states:
  - `unlinked`        (`found == False`)
  - `verified_0_lot`  (`found == True` and `lots_30d < 0.01`)
  - `active_traded`   (`found == True` and `lots_30d >= 0.01`)

Hard guarantees:
  - Strips ALL commission, IB reward, `%` share, partner balance, email/phone/name, and other clients' rows.
  - Emits idempotent `cgo_funnel_events` rows fail-closed (missing HMAC key never breaks lookup).
  - `48h` `verified_0_lot` check-ins remain draft-only (`pilot_n_enrolled = 0`, `send_allowed = False`)
    until CEO approves message templates & clips on `/run` (`Q-20261230-1958-db51`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import re
from typing import Any, Callable, Mapping, Sequence
import urllib.error
from urllib.parse import urlencode
import urllib.request

from lib import cgo_funnel_events as cfe

ACTIVATION_BROKERS = frozenset({"xm", "exness"})
ACCOUNT_ID_RE = re.compile(r"^[0-9]{5,14}$")
ACTIVE_LOT_THRESHOLD = 0.01
DORMANT_DAYS_THRESHOLD = 14

CAMPAIGN_BUCKETS: tuple[str, ...] = (
    "xm_QPHQ7_mypasakon",
    "exness_45775_mypasakon",
    "xm_898DY_blackliquidity",
    "exness_45776_blackliquidity",
    "direct_unsplit_legacy",
)

_FORBIDDEN_OUTPUT_KEYS = frozenset({
    "commission", "reward_usd", "processed_rebate_usd", "rebate_usd", "paid_rebate",
    "credited_rebate", "percent_plan", "pct", "split_pct", "balance", "email", "phone",
    "full_name", "name", "client_uid",
})

LookupFn = Callable[[str, str], Mapping[str, Any]]
VolumeFn = Callable[[str, str, str, str], Mapping[str, Any]]


def map_campaign_bucket(broker: str, campaign_raw: Any = "") -> tuple[str, str | None, str]:
    """Return `(campaign_bucket, campaign_code, channel_id)` deterministically."""
    b = str(broker or "").strip().lower()
    raw = str(campaign_raw or "").strip()
    up = raw.upper()
    low = raw.lower()
    if b == "xm":
        if "QPHQ7" in up or "mypasakon" in low:
            return "xm_QPHQ7_mypasakon", "QPHQ7", "mypasakon"
        if "898DY" in up or "blackliquidity" in low or "black_liquidity" in low:
            return "xm_898DY_blackliquidity", "898DY", "black_liquidity"
        return "direct_unsplit_legacy", None, "mooniex"
    if b == "exness":
        if "45775" in raw or "111153708" in raw or "mypasakon" in low:
            return "exness_45775_mypasakon", "45775", "mypasakon"
        if "45776" in raw or "111155019" in raw or "blackliquidity" in low or "black_liquidity" in low:
            return "exness_45776_blackliquidity", "45776", "black_liquidity"
        return "direct_unsplit_legacy", None, "mooniex"
    raise ValueError(f"unsupported broker: {broker!r}")


def lots_30d_bucket(lots: float) -> str:
    if lots < 1.0:
        return "0.01-0.99"
    if lots < 5.0:
        return "1.0-4.99"
    if lots < 20.0:
        return "5.0-19.99"
    return "20.0+"


def first_lot_bucket(lots: float) -> str:
    if lots < 0.10:
        return "0.01-0.09"
    if lots < 1.0:
        return "0.10-0.99"
    return "1.0+"


def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Mapping):
        # Handle sompongPartnerApi `unavailable()` -> `{"value": None, "note": ...}`
        raw = raw.get("value")
        if raw is None:
            return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if val >= 0 else None


def _safe_str(raw: Any) -> str:
    if raw is None or isinstance(raw, Mapping):
        return ""
    return str(raw).strip()


def _partner_get_json(
    route: str,
    params: Mapping[str, str],
    *,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    eff_env = os.environ if env is None else env
    key = (eff_env.get("SOMPONG_INTERNAL_KEY") or eff_env.get("SOMPONG_INTERNAL_BEARER") or "").strip()
    if not key:
        return {"ok": False, "error": "partner_api_key_missing"}
    base = (eff_env.get("LUNAR_PARTNER_API_URL") or "http://127.0.0.1:3011").strip().rstrip("/")
    req = urllib.request.Request(
        f"{base}/internal/sompong/partner/{route}?{urlencode(params)}",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return {"ok": False, "error": f"partner_http_{resp.status}"}
            body = json.loads(resp.read().decode("utf-8"))
            if isinstance(body, dict):
                return {"ok": True, **body}
            return {"ok": False, "error": "partner_invalid_payload"}
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return {"ok": False, "error": f"partner_request_failed:{type(exc).__name__}"}


def default_partner_lookup(
    broker: str,
    account_id: str,
    *,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    return _partner_get_json("lookup", {"broker": broker, "account": account_id}, env=env, timeout_s=timeout_s)


def default_partner_volume(
    broker: str,
    account_id: str,
    date_from: str,
    date_to: str,
    *,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    return _partner_get_json(
        "volume",
        {"broker": broker, "account": account_id, "from": date_from, "to": date_to},
        env=env,
        timeout_s=timeout_s,
    )


def _extract_lookup_match(broker: str, account_id: str, raw: Mapping[str, Any]) -> tuple[bool, bool, str, str, str]:
    """Return `(ok, found, account_type, campaign_raw, error)` stripping all other accounts & PII."""
    if raw.get("ok") is False:
        return False, False, "", "", str(raw.get("error") or "lookup_failed")
    if isinstance(raw.get("accounts"), list):
        acct_key_candidates = ("traderId", "loginId", "account_id") if broker == "xm" else ("client_account", "account_id")
        match: Mapping[str, Any] | None = None
        for row in raw["accounts"]:
            if not isinstance(row, Mapping):
                continue
            for k in acct_key_candidates:
                if _safe_str(row.get(k)) == account_id:
                    match = row
                    break
            if match is not None:
                break
        if match is None:
            return True, False, "", "", ""
        atype = _safe_str(match.get("account_type") or match.get("accountType") or match.get("client_account_type"))
        camp = _safe_str(match.get("campaign") or match.get("campaignName") or match.get("partner_code") or match.get("group_title"))
        return True, True, atype, camp, ""

    found = bool(raw.get("found", False))
    if not found:
        return True, False, "", "", ""
    atype = _safe_str(raw.get("account_type") or raw.get("accountType"))
    camp = _safe_str(raw.get("campaign") or raw.get("campaignName") or raw.get("partner_code"))
    return True, True, atype, camp, ""


def _assert_sanitized(payload: Mapping[str, Any]) -> None:
    for k in payload:
        if str(k).lower() in _FORBIDDEN_OUTPUT_KEYS:
            raise ValueError(f"unsanitized key leaked in activation result: {k!r}")


def classify_ib_activation(
    broker: str,
    account_id: str,
    *,
    lookup_fn: LookupFn | None = None,
    volume_fn: VolumeFn | None = None,
    funnel_sink: cfe.FunnelSink | None = None,
    lead_hash: str | None = None,
    video_id: str | None = None,
    ep_code: str | None = None,
    keyword_cta: str | None = None,
    days_since_bind: int | None = None,
    prior_first_lot: bool = False,
    days_silent: int | None = None,
    today_utc: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Classify an XM/Exness account into `unlinked | verified_0_lot | active_traded` (0 PII, 0 $)."""
    b = str(broker or "").strip().lower()
    if b not in ACTIVATION_BROKERS:
        return {"ok": False, "error": "broker must be 'xm' or 'exness'", "code": "invalid_broker"}
    acct = str(account_id or "").strip()
    if not ACCOUNT_ID_RE.fullmatch(acct):
        return {"ok": False, "error": "account_id must be 5-14 digits", "code": "invalid_account_id"}

    ref_now = (today_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    date_to = ref_now.strftime("%Y-%m-%d")
    date_from = (ref_now - timedelta(days=30)).strftime("%Y-%m-%d")

    eff_lookup = lookup_fn or (lambda br, ac: default_partner_lookup(br, ac, env=env))
    eff_volume = volume_fn or (lambda br, ac, df, dt: default_partner_volume(br, ac, df, dt, env=env))

    try:
        raw_lookup = eff_lookup(b, acct)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "broker": b, "error": f"lookup_error:{type(exc).__name__}", "code": "upstream_error"}

    lk_ok, found, account_type, campaign_raw, lk_err = _extract_lookup_match(b, acct, raw_lookup)
    if not lk_ok:
        return {"ok": False, "broker": b, "error": lk_err, "code": "upstream_error"}

    if not found:
        result: dict[str, Any] = {
            "ok": True,
            "broker": b,
            "found": False,
            "status": "unlinked",
            "lots_30d": None,
            "lots_30d_bucket": None,
            "campaign_bucket": "direct_unsplit_legacy",
            "campaign_code": None,
            "channel_id": "mooniex",
            "account_type": "",
            "source": "partner_api_read_only",
            "window_from": date_from,
            "window_to": date_to,
            "funnel_emitted": [],
        }
        _assert_sanitized(result)
        return result

    try:
        raw_vol = eff_volume(b, acct, date_from, date_to)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "broker": b, "error": f"volume_error:{type(exc).__name__}", "code": "upstream_error"}

    if raw_vol.get("ok") is False:
        return {"ok": False, "broker": b, "error": str(raw_vol.get("error") or "volume_failed"), "code": "upstream_error"}

    lots = _safe_float(raw_vol.get("lots"))
    if lots is None:
        return {"ok": False, "broker": b, "error": "volume_lots_unavailable", "code": "upstream_error"}

    if not campaign_raw:
        campaign_raw = _safe_str(raw_vol.get("campaign"))
    if not account_type:
        account_type = _safe_str(raw_vol.get("account_type"))

    camp_bucket, camp_code, channel_id = map_campaign_bucket(b, campaign_raw)
    is_active = lots >= ACTIVE_LOT_THRESHOLD
    state = "active_traded" if is_active else "verified_0_lot"
    bucket_30d = lots_30d_bucket(lots) if is_active else None

    emitted: list[dict[str, Any]] = []
    if funnel_sink is not None:
        occ_iso = ref_now.isoformat(timespec="seconds").replace("+00:00", "Z")
        ym = ref_now.strftime("%Y-%m")
        ymd = ref_now.strftime("%Y-%m-%d")
        link_method = "joined_via_account_submitted" if lead_hash else "campaign_code_only"

        def _base_event(et: str, idem: str, props: dict[str, Any]) -> dict[str, Any]:
            th = cfe.compute_trader_hash(b, acct, env=env)
            return {
                "idempotency_key": idem.format(th=th, ym=ym, ymd=ymd),
                "occurred_at_utc": occ_iso,
                "event_type": et,
                "channel_id": channel_id,
                "platform": "partner_api",
                "lead_hash": lead_hash,
                "trader_hash": th,
                "video_id": video_id,
                "ep_code": ep_code,
                "keyword_cta": keyword_cta,
                "broker": b,
                "campaign_code": camp_code,
                "link_method": link_method,
                "props_json": props,
            }

        if not is_active:
            emitted.append(
                cfe.emit_safe(
                    funnel_sink,
                    lambda: _base_event(
                        "broker_verified_0_lot",
                        "ver0:{th}",
                        {"account_type": account_type or "unknown"},
                    ),
                )
            )
            if prior_first_lot and days_silent is not None and int(days_silent) >= DORMANT_DAYS_THRESHOLD:
                emitted.append(
                    cfe.emit_safe(
                        funnel_sink,
                        lambda: _base_event(
                            "dormant_14d_flagged",
                            "dorm14:{th}:{ymd}",
                            {"days_silent": int(days_silent)},
                        ),
                    )
                )
        else:
            if not prior_first_lot:
                fl_props: dict[str, Any] = {"first_lot_bucket": first_lot_bucket(lots)}
                if days_since_bind is not None and int(days_since_bind) >= 0:
                    fl_props["days_since_bind"] = int(days_since_bind)
                emitted.append(
                    cfe.emit_safe(
                        funnel_sink,
                        lambda: _base_event("first_lot_traded", "lot1:{th}", fl_props),
                    )
                )
            emitted.append(
                cfe.emit_safe(
                    funnel_sink,
                    lambda: _base_event(
                        "active_30d_heartbeat",
                        "act30:{th}:{ym}",
                        {"lots_30d_bucket": bucket_30d},
                    ),
                )
            )

    result = {
        "ok": True,
        "broker": b,
        "found": True,
        "status": state,
        "lots_30d": round(lots, 4),
        "lots_30d_bucket": bucket_30d,
        "campaign_bucket": camp_bucket,
        "campaign_code": camp_code,
        "channel_id": channel_id,
        "account_type": account_type,
        "source": "partner_api_read_only",
        "window_from": date_from,
        "window_to": date_to,
        "funnel_emitted": emitted,
    }
    _assert_sanitized(result)
    return result


def build_zero_lot_48h_draft_queue(
    records: Sequence[Mapping[str, Any]],
    *,
    now_utc: datetime | None = None,
    message_approved: bool = False,
) -> dict[str, Any]:
    """Draft-only `48h` `verified_0_lot` cohort summary (`0` live sends, `0%` PII).

    Enforces `Q-20261230-1958-db51`: stays `pilot_n_enrolled = 0` and `send_allowed = False`
    until COS message templates and CMO Wave-1 clips pass CEO Human Verify on `/run`.
    """
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref_now - timedelta(hours=48)
    due_count = 0
    for rec in records:
        if rec.get("status") != "verified_0_lot":
            continue
        raw_ts = rec.get("verified_at_utc") or rec.get("occurred_at_utc")
        if not raw_ts:
            continue
        try:
            dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
            dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if dt <= cutoff:
            due_count += 1
    if not message_approved:
        return {
            "cohort": "verified_0_lot",
            "mode": "draft_only",
            "send_allowed": False,
            "due_48h_candidates": due_count,
            "pilot_n_enrolled": 0,
            "queued_drafts": due_count,
            "reason": "awaiting_ceo_runcard_message_approval",
        }
    return {
        "cohort": "verified_0_lot",
        "mode": "approved_ready",
        "send_allowed": True,
        "due_48h_candidates": due_count,
        "pilot_n_enrolled": due_count,
        "queued_drafts": 0,
        "reason": "ceo_approved",
    }
