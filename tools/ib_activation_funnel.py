#!/usr/bin/env python3
"""Zero-model `ib_activation_funnel.json` exporter (`WP-5B`, `ib-activation-funnel.v1`).

Contract: `/opt/MoonieXHQ/Work/cgo-wp5b-ib-activation-funnel-contract-2026-12-31.md`
CEO GO: `Q-20261230-1958-db51` (0.00 USD extra cash, 0 LLM tokens, 0 unapproved sends).

Hard invariants enforced BEFORE any file write:
  1. Zero-Estimate / Null-Not-0: when `pilot_n_enrolled == 0` or maturity window (`7d`/`14d`/`30d`)
     has not elapsed, every percentage metric MUST be `None` (`null` in JSON) with an explicit
     `"reason"` string — NEVER `0.0`.
  2. Zero PII / Zero Dollars: asserts zero `lh_`, `th_`, `sh_`, raw 5-14 digit IDs, `@handles`,
     LINE `U[0-9a-f]{32}` IDs, emails, URLs, or commission/reward/split keys.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.ib_activation import CAMPAIGN_BUCKETS, map_campaign_bucket  # noqa: E402

SCHEMA_VERSION = "ib-activation-funnel.v1"
BKK = timezone(timedelta(hours=7))

_FORBIDDEN_KEYS = frozenset({
    "lead_hash", "trader_hash", "parent_sub_ib_hash", "account_id", "mt4", "mt5", "mt5_id",
    "user_handle", "handle", "author", "user_id", "line_user_id", "email", "phone",
    "commission", "commission_usd", "reward_usd", "rebate_usd", "processed_rebate_usd",
    "paid_rebate", "credited_rebate", "split_pct", "percent_plan", "payout_usd",
})
_FORBIDDEN_STR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("lead_hash", re.compile(r"\blh_[0-9a-f]{8,}\b")),
    ("trader_hash", re.compile(r"\bth_[0-9a-f]{8,}\b")),
    ("sub_ib_hash", re.compile(r"\bsh_[0-9a-f]{8,}\b")),
    ("line_user_id", re.compile(r"\bU[0-9a-f]{32}\b")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("handle", re.compile(r"(?<!\w)@[A-Za-z0-9_.]{3,}")),
    ("url", re.compile(r"https?://|www\.", re.IGNORECASE)),
    ("raw_account_id", re.compile(r"(?<!\d)\d{5,14}(?!\d)")),
)
# Allow known experiment IDs (`K-YYYYMMDD-NNN`) and public campaign tags inside dict keys/values.
_SAFE_TOKEN_RE = re.compile(r"K-\d{8}-\d{3}|45775|45776|111153708|111155019")


class FunnelArtifactError(ValueError):
    """Raised when an `ib_activation_funnel.json` artifact violates Null-Not-0 or 0%-PII."""


def _scan_zero_pii(obj: Any, path: str = "$") -> None:
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            ks = str(k)
            if ks.lower() in _FORBIDDEN_KEYS:
                raise FunnelArtifactError(f"forbidden key {ks!r} at {path}")
            _scan_zero_pii(v, f"{path}.{ks}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _scan_zero_pii(item, f"{path}[{i}]")
    elif isinstance(obj, str):
        scrubbed = _SAFE_TOKEN_RE.sub("", obj)
        for label, pat in _FORBIDDEN_STR_PATTERNS:
            if pat.search(scrubbed):
                raise FunnelArtifactError(f"forbidden {label} pattern in {path}: {obj!r}")


def validate_funnel_artifact(payload: Mapping[str, Any]) -> None:
    """Validate `ib-activation-funnel.v1` schema, Null-Not-0 invariants, and 0%-PII."""
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise FunnelArtifactError(f"expected schema_version {SCHEMA_VERSION!r}")
    if payload.get("pii_scrubbed") is not True:
        raise FunnelArtifactError("pii_scrubbed must be True")
    for req in ("date_th", "generated_at_utc", "sources", "totals", "by_campaign", "wave1_pilots"):
        if req not in payload:
            raise FunnelArtifactError(f"missing required key {req!r}")
    _scan_zero_pii(payload)

    pilots = payload["wave1_pilots"]
    if not isinstance(pilots, Mapping):
        raise FunnelArtifactError("wave1_pilots must be a mapping")

    k1 = pilots.get("K-20261230-001") or {}
    if int(k1.get("pilot_n_enrolled") or 0) == 0:
        for f in ("d7_activation_pct", "d14_week2_survival_pct"):
            if k1.get(f) is not None:
                raise FunnelArtifactError(f"K-20261230-001.{f} must be null when pilot_n_enrolled==0")
        if not str(k1.get("reason") or "").strip():
            raise FunnelArtifactError("K-20261230-001.reason required when percentages are null")

    k2 = pilots.get("K-20261230-002") or {}
    if int(k2.get("pilot_n_enrolled") or 0) == 0:
        for f in ("d30_survival_pct", "median_lots_rel_lift_pct", "d7_blowup_rate_delta_pct"):
            if k2.get(f) is not None:
                raise FunnelArtifactError(f"K-20261230-002.{f} must be null when pilot_n_enrolled==0")
        if not str(k2.get("reason") or "").strip():
            raise FunnelArtifactError("K-20261230-002.reason required when percentages are null")

    k3 = pilots.get("K-20261230-003") or {}
    if int(k3.get("pairs_published") or 0) == 0 and k3.get("line_claim_to_verified_ib_pct") is not None:
        raise FunnelArtifactError("K-20261230-003.line_claim_to_verified_ib_pct must be null when pairs_published==0")
    if k3.get("line_claim_to_verified_ib_pct") is None and not str(k3.get("reason") or "").strip():
        raise FunnelArtifactError("K-20261230-003.reason required when line_claim_to_verified_ib_pct is null")


def _parse_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _load_jsonl_events(path: Path | None) -> tuple[list[dict[str, Any]], str]:
    if path is None:
        return [], "not_configured"
    if not path.is_file():
        return [], "missing_file"
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except ValueError:
            continue
    return rows, "ok"


def build_ib_activation_funnel(
    *,
    date_str: str | None = None,
    events: Sequence[Mapping[str, Any]] | None = None,
    events_jsonl: Path | None = None,
    partner_exness_status: str = "not_wired",
    partner_xm_status: str = "not_wired",
    pilot_state: Mapping[str, Mapping[str, Any]] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate `ib-activation-funnel.v1` strictly from non-PII events (zero fabrication)."""
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    eff_date = date_str or ref_now.astimezone(BKK).strftime("%Y-%m-%d")
    if events is not None:
        ev_rows = [dict(e) for e in events]
        events_status = "ok"
    else:
        ev_rows, events_status = _load_jsonl_events(events_jsonl)

    seen_0lot: dict[str, str] = {}      # trader_hash -> campaign_bucket
    seen_active30: dict[str, str] = {}  # trader_hash -> campaign_bucket
    seen_first_today: set[str] = set()
    seen_first_7d: dict[str, str] = {}
    seen_dormant14: set[str] = set()
    seen_unfollow_7d: set[str] = set()
    keepalive_active: set[str] = set()

    cutoff_30d = ref_now - timedelta(days=30)
    cutoff_14d = ref_now - timedelta(days=14)
    cutoff_7d = ref_now - timedelta(days=7)

    for ev in ev_rows:
        et = str(ev.get("event_type") or "")
        occ = _parse_utc(ev.get("occurred_at_utc"))
        if occ is None:
            continue
        th = str(ev.get("trader_hash") or "").strip()
        lh = str(ev.get("lead_hash") or "").strip()
        broker = str(ev.get("broker") or "").strip().lower()
        camp_raw = str(ev.get("campaign_code") or ev.get("channel_id") or "")
        bucket = map_campaign_bucket(broker, camp_raw)[0] if broker in ("xm", "exness") else "direct_unsplit_legacy"

        if et == "broker_verified_0_lot" and th:
            seen_0lot[th] = bucket
        elif et == "active_30d_heartbeat" and th and occ >= cutoff_30d:
            seen_active30[th] = bucket
            keepalive_active.add(th)
        elif et == "first_lot_traded" and th:
            if occ.astimezone(BKK).strftime("%Y-%m-%d") == eff_date:
                seen_first_today.add(th)
            if occ >= cutoff_7d:
                seen_first_7d[th] = bucket
        elif et == "dormant_14d_flagged" and th and occ >= cutoff_14d:
            seen_dormant14.add(th)
        elif et == "chat_unfollowed" and lh and occ >= cutoff_7d:
            seen_unfollow_7d.add(lh)

    # An account that progressed to active_30d leaves the verified_0_lot pool.
    for th in seen_active30:
        seen_0lot.pop(th, None)

    by_campaign: dict[str, dict[str, int]] = {
        cb: {"verified_0_lot": 0, "active_traded_30d": 0, "new_first_lot_7d": 0}
        for cb in CAMPAIGN_BUCKETS
    }
    for cb in seen_0lot.values():
        by_campaign[cb]["verified_0_lot"] += 1
    for cb in seen_active30.values():
        by_campaign[cb]["active_traded_30d"] += 1
    for cb in seen_first_7d.values():
        by_campaign[cb]["new_first_lot_7d"] += 1

    ps = pilot_state or {}
    p1 = dict(ps.get("K-20261230-001") or {})
    p1_n = int(p1.get("pilot_n_enrolled") or 0)
    p1_days = int(p1.get("elapsed_days") or 0)
    p1_act = int(p1.get("d7_activated_count") or 0)
    p1_d7_pct = round(100.0 * p1_act / p1_n, 1) if (p1_n > 0 and p1_days >= 7) else None
    p1_d14_pct = (
        round(100.0 * int(p1.get("d14_survived_count") or 0) / p1_n, 1)
        if (p1_n > 0 and p1_days >= 14)
        else None
    )
    p1_reason = (
        str(p1.get("reason") or "awaiting_ceo_runcard_message_approval")
        if p1_n == 0
        else ("window_lt_7d" if p1_days < 7 else ("window_lt_14d" if p1_days < 14 else "matured"))
    )

    p2 = dict(ps.get("K-20261230-002") or {})
    p2_n = int(p2.get("pilot_n_enrolled") or 0)
    p2_days = int(p2.get("elapsed_days") or 0)
    p2_d30 = (
        round(100.0 * int(p2.get("d30_survived_count") or 0) / p2_n, 1)
        if (p2_n > 0 and p2_days >= 30)
        else None
    )
    p2_reason = (
        str(p2.get("reason") or "awaiting_ceo_runcard_message_approval")
        if p2_n == 0
        else ("window_lt_30d" if p2_days < 30 else "matured")
    )

    p3 = dict(ps.get("K-20261230-003") or {})
    p3_pairs = int(p3.get("pairs_published") or 0)
    p3_claims = int(p3.get("line_claims") or 0)
    p3_verified = int(p3.get("verified_ib") or 0)
    p3_pct = round(100.0 * p3_verified / p3_claims, 1) if (p3_pairs > 0 and p3_claims > 0) else None
    p3_reason = str(p3.get("reason") or "awaiting_pair1_posts") if p3_pairs == 0 else (
        "no_line_claims_yet" if p3_claims == 0 else "live"
    )

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "date_th": eff_date,
        "generated_at_utc": ref_now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "pii_scrubbed": True,
        "sources": {
            "partner_api_exness": partner_exness_status,
            "partner_api_xm": partner_xm_status,
            "cgo_funnel_events_db": events_status,
        },
        "totals": {
            "verified_0_lot_pool": len(seen_0lot),
            "active_traded_30d": len(seen_active30),
            "new_first_lot_today": len(seen_first_today),
            "indicator_keepalive_active": len(keepalive_active),
            "dormant_14d_flagged": len(seen_dormant14),
            "line_chat_unfollowed_7d": len(seen_unfollow_7d),
        },
        "by_campaign": by_campaign,
        "wave1_pilots": {
            "K-20261230-001": {
                "cohort": "verified_0_lot",
                "pilot_n_enrolled": p1_n,
                "d7_activated_count": p1_act,
                "d7_activation_pct": p1_d7_pct,
                "d14_week2_survival_pct": p1_d14_pct,
                "chat_unfollowed_count": len(seen_unfollow_7d) if p1_n > 0 else 0,
                "reason": p1_reason,
            },
            "K-20261230-002": {
                "cohort": "active_traded",
                "pilot_n_enrolled": p2_n,
                "matched_control_n": int(p2.get("matched_control_n") or 0),
                "d30_survival_pct": p2_d30,
                "median_lots_rel_lift_pct": p2.get("median_lots_rel_lift_pct") if (p2_n > 0 and p2_days >= 30) else None,
                "d7_blowup_rate_delta_pct": p2.get("d7_blowup_rate_delta_pct") if (p2_n > 0 and p2_days >= 30) else None,
                "reason": p2_reason,
            },
            "K-20261230-003": {
                "cohort": "mypasakon_mypasakoncta_ab",
                "pairs_published": p3_pairs,
                "arm_a_inquiries": int(p3.get("arm_a_inquiries") or 0),
                "arm_b_inquiries": int(p3.get("arm_b_inquiries") or 0),
                "line_claim_to_verified_ib_pct": p3_pct,
                "mpk_active_accounts_d14": int(p3.get("mpk_active_accounts_d14") or 0),
                "reason": p3_reason,
            },
        },
    }
    validate_funnel_artifact(payload)
    return payload


def export_ib_activation_funnel(
    *,
    date_str: str | None = None,
    out_path: Path | None = None,
    root: Path = ROOT,
    events: Sequence[Mapping[str, Any]] | None = None,
    events_jsonl: Path | None = None,
    partner_exness_status: str = "not_wired",
    partner_xm_status: str = "not_wired",
    pilot_state: Mapping[str, Mapping[str, Any]] | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any], Path]:
    payload = build_ib_activation_funnel(
        date_str=date_str,
        events=events,
        events_jsonl=events_jsonl,
        partner_exness_status=partner_exness_status,
        partner_xm_status=partner_xm_status,
        pilot_state=pilot_state,
        now_utc=now_utc,
    )
    target = out_path or (root / "state" / "cgo" / "daily" / payload["date_th"] / "ib_activation_funnel.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return payload, target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-model ib_activation_funnel.json exporter (WP-5B)")
    ap.add_argument("--date", default=None, help="Bangkok date YYYY-MM-DD (default: today BKK)")
    ap.add_argument("--events-jsonl", type=Path, default=None, help="read-only cgo_funnel_events JSONL path")
    ap.add_argument("--out", type=Path, default=None, help="output JSON path")
    ap.add_argument("--dry-run", action="store_true", help="print validated JSON without writing")
    args = ap.parse_args(argv)
    if args.dry_run:
        payload = build_ib_activation_funnel(date_str=args.date, events_jsonl=args.events_jsonl)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    payload, target = export_ib_activation_funnel(
        date_str=args.date, out_path=args.out, events_jsonl=args.events_jsonl
    )
    print(f"Wrote {target} (schema={payload['schema_version']}, pii_scrubbed={payload['pii_scrubbed']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
