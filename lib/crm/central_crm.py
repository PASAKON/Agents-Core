"""MoonieX Central CRM v1 + Proactive Care & Goal Engine (PostgreSQL `ORG_DB_URL` + SQLite test parity).

Implements CEO-approved specs (`mooniex_central_crm_v1_spec.md` + `lunar_proactive_goal_engine_spec.md`):
  1. `crm_customers`  — 1 canonical UUID per human trader across platforms/channels
  2. `crm_identities` — cross-platform identity bindings (`tiktok_dm`, `line_oa`, `fb_messenger`, `telegram`)
  3. `crm_cases`      — funnel stage (`lead_in` -> ... -> `verified_active` -> `first_trade_detected` ->
                        `rebate_cycle_complete`), outcome, closed-enum `blocker_code` (incl. `traded_but_no_rebate`),
                        MT5 ID, `skill_version`, Exness 3-day gate, and Goal Engine columns (`waiting_for`,
                        `next_action_type`, `next_action_at`, `first_trade_at`, `first_rebate_confirmed_at`)
  4. `crm_events`     — immutable timeline (`inbound_msg`, `outbound_msg`, `video_shared`,
                        `stage_changed`, `blocker_detected`, `mt5_verified`, `first_trade_detected`,
                        `rebate_cycle_complete`, `followup_sent`, `escalated`)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping, Sequence
import uuid

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

VALID_CASE_TYPES: tuple[str, ...] = ("onboarding", "rebate_support", "general")
VALID_BROKERS: tuple[str, ...] = ("exness", "xm", "other", "unknown")
VALID_ROUTES: tuple[str, ...] = (
    "change_partner",
    "new_email",
    "additional_account",
    "new_register",
    "unknown",
)
VALID_STAGES: tuple[str, ...] = (
    "lead_in",
    "qualifying",
    "steps_sent",
    "mt5_submitted",
    "verified_active",
    "first_trade_detected",
    "rebate_cycle_complete",
    "closed_lost",
)
_STAGE_PROGRESS_RANK: dict[str, int] = {
    "lead_in": 0,
    "qualifying": 1,
    "steps_sent": 2,
    "mt5_submitted": 3,
    "verified_active": 4,
    "first_trade_detected": 5,
    "rebate_cycle_complete": 6,
}
VALID_OUTCOMES: tuple[str, ...] = (
    "in_progress",
    "success",
    "blocked",
    "ghosted",
    "declined",
    "spam_or_sales",
)
VALID_BLOCKER_CODES: tuple[str, ...] = (
    "none",
    "exness_cooldown",
    "exness_bot_no_reason",
    "exness_partner_rejected",
    "exness_pending_3d_approval",
    "login_or_apple_id",
    "mt5_not_under_partner",
    "wrong_account_type",
    "traded_but_no_rebate",
    "image_unreadable",
    "no_reply_qualifying",
    "no_reply_after_steps",
    "no_reply_after_2_followups",
    "competitor_or_sales",
    "other",
)
VALID_EXNESS_APPROVAL_STATUS: tuple[str, ...] = (
    "none",
    "pending_3d",
    "approved_email_received",
)
VALID_WAITING_FOR: tuple[str, ...] = (
    "customer_reply",
    "exness_3d_approval",
    "blocker_resolution",
    "mt5_id",
    "first_trade",
    "first_rebate_payout",
    "coo_action",
    "none",
)
VALID_NEXT_ACTION_TYPES: tuple[str, ...] = (
    "dm_followup",
    "exness_72h_checkin",
    "silent_api_trade_check",
    "silent_api_rebate_check",
    "escalate_coo",
    "none",
)
VALID_ACTORS: tuple[str, ...] = ("customer", "lunar_agno", "coo", "ceo", "system")

_PROBLEM_BLOCKER_CODES: frozenset[str] = frozenset(
    {
        "exness_cooldown",
        "exness_bot_no_reason",
        "exness_partner_rejected",
        "login_or_apple_id",
        "mt5_not_under_partner",
        "wrong_account_type",
        "image_unreadable",
        "other",
    }
)

PG_CRM_DDL = """
CREATE TABLE IF NOT EXISTS crm_customers (
    customer_id UUID PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    real_name TEXT NOT NULL DEFAULT '',
    first_channel TEXT NOT NULL DEFAULT '',
    first_platform TEXT NOT NULL DEFAULT '',
    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_identities (
    identity_id BIGSERIAL PRIMARY KEY,
    customer_id UUID NOT NULL REFERENCES crm_customers(customer_id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    channel_slug TEXT NOT NULL,
    platform_user_id TEXT NOT NULL,
    conv_id TEXT NOT NULL DEFAULT '',
    linked_by TEXT NOT NULL DEFAULT 'auto_first',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(platform, channel_slug, platform_user_id)
);
CREATE INDEX IF NOT EXISTS idx_crm_identities_customer ON crm_identities(customer_id);
CREATE INDEX IF NOT EXISTS idx_crm_identities_conv ON crm_identities(platform, channel_slug, conv_id);

CREATE TABLE IF NOT EXISTS crm_cases (
    case_id BIGSERIAL PRIMARY KEY,
    customer_id UUID NOT NULL REFERENCES crm_customers(customer_id) ON DELETE CASCADE,
    channel_slug TEXT NOT NULL,
    platform TEXT NOT NULL,
    case_type TEXT NOT NULL DEFAULT 'onboarding',
    broker TEXT NOT NULL DEFAULT 'unknown',
    route TEXT NOT NULL DEFAULT 'unknown',
    stage TEXT NOT NULL DEFAULT 'lead_in',
    outcome_status TEXT NOT NULL DEFAULT 'in_progress',
    blocker_code TEXT NOT NULL DEFAULT 'none',
    blocker_detail TEXT NOT NULL DEFAULT '',
    mt5_account_id TEXT,
    partner_code_used TEXT,
    skill_version TEXT NOT NULL DEFAULT '',
    partner_change_requested_at TIMESTAMPTZ,
    exness_approval_status TEXT NOT NULL DEFAULT 'none',
    waiting_for TEXT NOT NULL DEFAULT 'none',
    next_action_type TEXT NOT NULL DEFAULT 'none',
    next_action_at TIMESTAMPTZ,
    first_trade_at TIMESTAMPTZ,
    first_rebate_confirmed_at TIMESTAMPTZ,
    tutorial_video_shared_at TIMESTAMPTZ,
    verified_at TIMESTAMPTZ,
    latest_context_summary TEXT NOT NULL DEFAULT '',
    followup_count INTEGER NOT NULL DEFAULT 0,
    next_followup_at TIMESTAMPTZ,
    standby_until TIMESTAMPTZ,
    assigned_to TEXT NOT NULL DEFAULT 'lunar_agno',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(customer_id, channel_slug, platform, case_type)
);
CREATE INDEX IF NOT EXISTS idx_crm_cases_funnel ON crm_cases(channel_slug, platform, stage, outcome_status);
CREATE INDEX IF NOT EXISTS idx_crm_cases_blocker ON crm_cases(blocker_code) WHERE blocker_code <> 'none';
CREATE INDEX IF NOT EXISTS idx_crm_cases_mt5 ON crm_cases(mt5_account_id) WHERE mt5_account_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_cases_skill_ver ON crm_cases(channel_slug, skill_version);
CREATE INDEX IF NOT EXISTS idx_crm_cases_next_action ON crm_cases(next_action_at)
    WHERE next_action_at IS NOT NULL AND next_action_type <> 'none';

CREATE TABLE IF NOT EXISTS crm_events (
    event_id BIGSERIAL PRIMARY KEY,
    case_id BIGINT NOT NULL REFERENCES crm_cases(case_id) ON DELETE CASCADE,
    ts TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor TEXT NOT NULL DEFAULT 'lunar_agno',
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    meta_json JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_crm_events_case_ts ON crm_events(case_id, ts DESC);
"""

SQLITE_CRM_DDL = """
CREATE TABLE IF NOT EXISTS crm_customers (
    customer_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    real_name TEXT NOT NULL DEFAULT '',
    first_channel TEXT NOT NULL DEFAULT '',
    first_platform TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crm_identities (
    identity_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id TEXT NOT NULL REFERENCES crm_customers(customer_id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    channel_slug TEXT NOT NULL,
    platform_user_id TEXT NOT NULL,
    conv_id TEXT NOT NULL DEFAULT '',
    linked_by TEXT NOT NULL DEFAULT 'auto_first',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(platform, channel_slug, platform_user_id)
);
CREATE INDEX IF NOT EXISTS idx_crm_identities_customer ON crm_identities(customer_id);

CREATE TABLE IF NOT EXISTS crm_cases (
    case_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id TEXT NOT NULL REFERENCES crm_customers(customer_id) ON DELETE CASCADE,
    channel_slug TEXT NOT NULL,
    platform TEXT NOT NULL,
    case_type TEXT NOT NULL DEFAULT 'onboarding',
    broker TEXT NOT NULL DEFAULT 'unknown',
    route TEXT NOT NULL DEFAULT 'unknown',
    stage TEXT NOT NULL DEFAULT 'lead_in',
    outcome_status TEXT NOT NULL DEFAULT 'in_progress',
    blocker_code TEXT NOT NULL DEFAULT 'none',
    blocker_detail TEXT NOT NULL DEFAULT '',
    mt5_account_id TEXT,
    partner_code_used TEXT,
    skill_version TEXT NOT NULL DEFAULT '',
    partner_change_requested_at TEXT,
    exness_approval_status TEXT NOT NULL DEFAULT 'none',
    waiting_for TEXT NOT NULL DEFAULT 'none',
    next_action_type TEXT NOT NULL DEFAULT 'none',
    next_action_at TEXT,
    first_trade_at TEXT,
    first_rebate_confirmed_at TEXT,
    tutorial_video_shared_at TEXT,
    verified_at TEXT,
    latest_context_summary TEXT NOT NULL DEFAULT '',
    followup_count INTEGER NOT NULL DEFAULT 0,
    next_followup_at TEXT,
    standby_until TEXT,
    assigned_to TEXT NOT NULL DEFAULT 'lunar_agno',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(customer_id, channel_slug, platform, case_type)
);
CREATE INDEX IF NOT EXISTS idx_crm_cases_next_action_sqlite ON crm_cases(next_action_at);

CREATE TABLE IF NOT EXISTS crm_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES crm_cases(case_id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'lunar_agno',
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);
"""

_FRONTMATTER_VER_RE = re.compile(
    r"(?m)^(?:skill_version|ab_variant|version)\s*:\s*['\"]?([A-Za-z0-9._-]+)['\"]?\s*$"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso_utc(ts_iso: str) -> datetime | None:
    s = str(ts_iso or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _add_hours_iso(ts_iso: str, hours: float) -> str | None:
    dt = _parse_iso_utc(ts_iso)
    if dt is None:
        return None
    return (dt + timedelta(hours=hours)).isoformat(timespec="seconds").replace("+00:00", "Z")


def _next_d1_11th_iso(ts_iso: str) -> str | None:
    """Schedule D+1 at 11:00 TH (04:00 UTC) so overnight broker settlement has completed."""
    dt = _parse_iso_utc(ts_iso)
    if dt is None:
        return None
    target_day = (dt + timedelta(days=1)).date()
    candidate = datetime(target_day.year, target_day.month, target_day.day, 4, 0, 0, tzinfo=timezone.utc)
    if (candidate - dt).total_seconds() < 6 * 3600:
        candidate = candidate + timedelta(days=1)
    return candidate.isoformat(timespec="seconds").replace("+00:00", "Z")


def _coerce_enum(value: Any, allowed: Sequence[str], default: str) -> str:
    clean = str(value or "").strip().lower()
    return clean if clean in allowed else default


def resolve_active_skill_version(
    skills_root: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    now_utc: datetime | None = None,
) -> str:
    """Determine the active A/B `skill_version` tag for `COS_Standard_LunarChatClosing`."""
    eff_env = os.environ if env is None else env
    explicit = (eff_env.get("LUNAR_SKILL_VERSION") or "").strip()
    if explicit:
        return explicit[:64]

    ref = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    iso_y, iso_w, _ = ref.isocalendar()
    if skills_root is not None:
        sp = Path(skills_root) / "COS_Standard_LunarChatClosing" / "SKILL.md"
        if not sp.is_file():
            sp = Path(skills_root) / "COO_Standard_LunarChatClosing" / "SKILL.md"
        if sp.is_file():
            raw = sp.read_text(encoding="utf-8", errors="replace")
            m = _FRONTMATTER_VER_RE.search(raw[:1200])
            if m:
                return m.group(1)[:64]
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
            return f"closing_{iso_y}w{iso_w:02d}_{digest}"
    return f"closing_{iso_y}w{iso_w:02d}_default"


def _advance_stage(prev_stage: str, next_stage: str) -> str:
    if next_stage == "closed_lost":
        return "closed_lost"
    if prev_stage == "closed_lost":
        return next_stage
    p_rank = _STAGE_PROGRESS_RANK.get(prev_stage, 0)
    n_rank = _STAGE_PROGRESS_RANK.get(next_stage, 0)
    return next_stage if n_rank >= p_rank else prev_stage


def derive_goal_schedule(
    *,
    ts: str,
    stage: str,
    outcome: str,
    blocker_code: str,
    exness_app_status: str,
    assigned_to: str,
    action: str,
    explicit_waiting_for: str | None = None,
    explicit_next_action_type: str | None = None,
    explicit_next_action_at: str | None = None,
) -> tuple[str, str, str | None]:
    """Derive (`waiting_for`, `next_action_type`, `next_action_at`) per Proactive Goal Engine spec."""
    w_exp = _coerce_enum(explicit_waiting_for, VALID_WAITING_FOR, "") if explicit_waiting_for else ""
    a_exp = _coerce_enum(explicit_next_action_type, VALID_NEXT_ACTION_TYPES, "") if explicit_next_action_type else ""
    at_exp = str(explicit_next_action_at or "").strip() or None

    if w_exp and a_exp:
        return w_exp, a_exp, (None if a_exp == "none" else at_exp)

    if outcome in ("spam_or_sales", "declined", "ghosted") or stage in ("rebate_cycle_complete", "closed_lost"):
        return (w_exp or "none"), (a_exp or "none"), None

    if blocker_code == "traded_but_no_rebate" or action == "escalate" or assigned_to == "coo":
        return (w_exp or "coo_action"), (a_exp or "none"), None

    if stage == "first_trade_detected":
        return (
            w_exp or "first_rebate_payout",
            a_exp or "silent_api_rebate_check",
            at_exp or _next_d1_11th_iso(ts),
        )

    if stage == "verified_active":
        return (
            w_exp or "first_trade",
            a_exp or "silent_api_trade_check",
            at_exp or _add_hours_iso(ts, 24),
        )

    if exness_app_status == "pending_3d" or blocker_code == "exness_pending_3d_approval":
        return (
            w_exp or "exness_3d_approval",
            a_exp or "exness_72h_checkin",
            at_exp or _add_hours_iso(ts, 72),
        )

    if blocker_code in _PROBLEM_BLOCKER_CODES:
        return (
            w_exp or "blocker_resolution",
            a_exp or "dm_followup",
            at_exp or _add_hours_iso(ts, 24),
        )

    if stage in ("steps_sent", "mt5_submitted"):
        return (
            w_exp or "mt5_id",
            a_exp or "dm_followup",
            at_exp or _add_hours_iso(ts, 24),
        )

    return (
        w_exp or "customer_reply",
        a_exp or "dm_followup",
        at_exp or _add_hours_iso(ts, 24),
    )


class CentralCrmStore:
    """Unified Central CRM v1 + Proactive Goal Engine repository (PostgreSQL `ORG_DB_URL` + SQLite)."""

    def __init__(
        self,
        *,
        pg_url: str | None = None,
        sqlite_path: Path | None = None,
        skills_root: Path | None = None,
    ) -> None:
        env_pg = (os.environ.get("ORG_DB_URL") or "").strip()
        self.pg_url = (pg_url if pg_url is not None else ("" if sqlite_path is not None else env_pg)).strip()
        self.sqlite_path = sqlite_path
        self.skills_root = skills_root
        self._is_pg = bool(self.pg_url)
        if not self._is_pg and self.sqlite_path is None:
            self.sqlite_path = Path("/tmp/mooniex_central_crm_fallback.sqlite3")
        self._schema_ready = False

    @property
    def backend(self) -> str:
        return "postgres" if self._is_pg else "sqlite"

    def _connect_pg(self) -> Any:
        if psycopg is None:
            raise RuntimeError("psycopg is required when ORG_DB_URL is set")
        return psycopg.connect(self.pg_url, connect_timeout=8)

    def _connect_sqlite(self) -> sqlite3.Connection:
        assert self.sqlite_path is not None
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.sqlite_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        if self._is_pg:
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(PG_CRM_DDL)
                    for ddl in (
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS skill_version TEXT NOT NULL DEFAULT ''",
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS partner_change_requested_at TIMESTAMPTZ",
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS exness_approval_status TEXT NOT NULL DEFAULT 'none'",
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS waiting_for TEXT NOT NULL DEFAULT 'none'",
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS next_action_type TEXT NOT NULL DEFAULT 'none'",
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS next_action_at TIMESTAMPTZ",
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS first_trade_at TIMESTAMPTZ",
                        "ALTER TABLE crm_cases ADD COLUMN IF NOT EXISTS first_rebate_confirmed_at TIMESTAMPTZ",
                        "CREATE INDEX IF NOT EXISTS idx_crm_cases_next_action ON crm_cases(next_action_at) WHERE next_action_at IS NOT NULL AND next_action_type <> 'none'",
                    ):
                        cur.execute(ddl)
                conn.commit()
        else:
            conn = self._connect_sqlite()
            try:
                conn.executescript(SQLITE_CRM_DDL)
                cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(crm_cases)").fetchall()}
                sqlite_migrations = (
                    ("skill_version", "TEXT NOT NULL DEFAULT ''"),
                    ("partner_change_requested_at", "TEXT"),
                    ("exness_approval_status", "TEXT NOT NULL DEFAULT 'none'"),
                    ("waiting_for", "TEXT NOT NULL DEFAULT 'none'"),
                    ("next_action_type", "TEXT NOT NULL DEFAULT 'none'"),
                    ("next_action_at", "TEXT"),
                    ("first_trade_at", "TEXT"),
                    ("first_rebate_confirmed_at", "TEXT"),
                )
                for cname, cdef in sqlite_migrations:
                    if cname not in cols:
                        conn.execute(f"ALTER TABLE crm_cases ADD COLUMN {cname} {cdef}")
                conn.commit()
            finally:
                conn.close()
        self._schema_ready = True

    def upsert_turn(
        self,
        payload: Mapping[str, Any],
        *,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Idempotently upsert customer + identity + case + Goal Engine timer + delta events."""
        self.ensure_schema()
        ts = str(payload.get("ts") or now_iso or _utc_now_iso()).strip()
        platform = str(payload.get("platform") or "tiktok_dm").strip().lower()[:40]
        channel_slug = str(payload.get("channel_slug") or "black_liquidity").strip().lower()[:40]
        platform_user_id = str(payload.get("platform_user_id") or "").strip()[:160]
        if not platform_user_id:
            raise ValueError("platform_user_id is required")
        conv_id = str(payload.get("conv_id") or platform_user_id).strip()[:160]
        display_name = str(payload.get("display_name") or platform_user_id).strip()[:160]
        real_name = str(payload.get("real_name") or "").strip()[:160]

        patch = dict(payload.get("crm_patch") or {})
        case_type = _coerce_enum(patch.get("case_type") or payload.get("case_type"), VALID_CASE_TYPES, "onboarding")
        broker = _coerce_enum(patch.get("broker") or payload.get("broker"), VALID_BROKERS, "unknown")
        route = _coerce_enum(patch.get("route") or payload.get("route"), VALID_ROUTES, "unknown")
        stage = _coerce_enum(patch.get("stage") or payload.get("stage"), VALID_STAGES, "lead_in")
        outcome = _coerce_enum(patch.get("outcome_status") or payload.get("outcome_status"), VALID_OUTCOMES, "in_progress")
        blocker_code = _coerce_enum(patch.get("blocker_code") or payload.get("blocker_code"), VALID_BLOCKER_CODES, "none")
        blocker_detail = str(patch.get("blocker_detail") or payload.get("blocker_detail") or "").strip()[:500]
        if blocker_code == "other" and not blocker_detail:
            blocker_detail = "unspecified_other_blocker"

        raw_mt5 = patch.get("mt5_account_id") or payload.get("mt5_account_id")
        mt5_id = str(raw_mt5).strip()[:32] if raw_mt5 and str(raw_mt5).strip().isdigit() else None
        raw_pcode = patch.get("partner_code_used") or payload.get("partner_code_used")
        pcode = str(raw_pcode).strip()[:40] if raw_pcode and str(raw_pcode).strip() else None
        ctx_summary = str(patch.get("latest_context_summary") or payload.get("latest_context_summary") or "").strip()[:500]
        skill_ver = (
            str(payload.get("skill_version") or patch.get("skill_version") or "").strip()[:64]
            or resolve_active_skill_version(self.skills_root)
        )
        video_shared_at = str(payload.get("tutorial_video_shared_at") or patch.get("tutorial_video_shared_at") or "").strip() or None
        verified_at = str(payload.get("verified_at") or patch.get("verified_at") or "").strip() or None
        first_trade_at = str(payload.get("first_trade_at") or patch.get("first_trade_at") or "").strip() or None
        first_rebate_at = (
            str(payload.get("first_rebate_confirmed_at") or patch.get("first_rebate_confirmed_at") or "").strip()
            or None
        )

        if stage in ("verified_active", "first_trade_detected", "rebate_cycle_complete") and not verified_at:
            verified_at = ts
        if stage in ("first_trade_detected", "rebate_cycle_complete") and not first_trade_at:
            first_trade_at = ts
        if stage == "rebate_cycle_complete" and not first_rebate_at:
            first_rebate_at = ts
        if stage in ("verified_active", "first_trade_detected", "rebate_cycle_complete") and blocker_code == "none":
            outcome = "success"
        if blocker_code == "traded_but_no_rebate":
            outcome = "blocked"
        if blocker_code == "competitor_or_sales":
            outcome = "spam_or_sales"

        inbound_sum = str(payload.get("inbound_summary") or "").strip()[:300]
        outbound_sum = str(payload.get("outbound_summary") or "").strip()[:300]
        actor = _coerce_enum(payload.get("actor"), VALID_ACTORS, "lunar_agno")
        action = str(payload.get("action") or "reply").strip().lower()

        followup_count = payload.get("followup_count")
        if followup_count is not None:
            fu_int: int | None = int(followup_count)
        elif inbound_sum or actor == "customer":
            # Anti-spam: customer messaged in, so reset prior unanswered follow-up counter to 0
            fu_int = 0
        else:
            fu_int = None

        next_fu_at = str(payload.get("next_followup_at") or "").strip() or None
        exness_app_status = _coerce_enum(
            patch.get("exness_approval_status") or payload.get("exness_approval_status"),
            VALID_EXNESS_APPROVAL_STATUS,
            "pending_3d" if blocker_code == "exness_pending_3d_approval" else "none",
        )
        partner_req_at = (
            str(patch.get("partner_change_requested_at") or payload.get("partner_change_requested_at") or "").strip()
            or (ts if exness_app_status == "pending_3d" else None)
        )
        if exness_app_status == "pending_3d" and not next_fu_at:
            next_fu_at = _add_hours_iso(ts, 72)

        standby_until = str(payload.get("standby_until") or "").strip() or None
        default_assignee = "coo" if (action == "escalate" or blocker_code == "traded_but_no_rebate") else "lunar_agno"
        assigned_to = str(payload.get("assigned_to") or default_assignee).strip()[:40]

        exp_waiting = str(payload.get("waiting_for") or patch.get("waiting_for") or "").strip() or None
        exp_next_type = str(payload.get("next_action_type") or patch.get("next_action_type") or "").strip() or None
        exp_next_at = str(payload.get("next_action_at") or patch.get("next_action_at") or "").strip() or None

        waiting_for, next_action_type, next_action_at = derive_goal_schedule(
            ts=ts,
            stage=stage,
            outcome=outcome,
            blocker_code=blocker_code,
            exness_app_status=exness_app_status,
            assigned_to=assigned_to,
            action=action,
            explicit_waiting_for=exp_waiting,
            explicit_next_action_type=exp_next_type,
            explicit_next_action_at=exp_next_at,
        )
        if next_fu_at is None and next_action_at is not None and next_action_type in ("dm_followup", "exness_72h_checkin"):
            next_fu_at = next_action_at

        tags = list(payload.get("tags") or (["sales_spam"] if outcome == "spam_or_sales" else []))

        common_kw: dict[str, Any] = {
            "ts": ts,
            "platform": platform,
            "channel_slug": channel_slug,
            "platform_user_id": platform_user_id,
            "conv_id": conv_id,
            "display_name": display_name,
            "real_name": real_name,
            "tags": tags,
            "case_type": case_type,
            "broker": broker,
            "route": route,
            "stage": stage,
            "outcome": outcome,
            "blocker_code": blocker_code,
            "blocker_detail": blocker_detail,
            "mt5_id": mt5_id,
            "pcode": pcode,
            "skill_ver": skill_ver,
            "partner_req_at": partner_req_at,
            "exness_app_status": exness_app_status,
            "waiting_for": waiting_for,
            "next_action_type": next_action_type,
            "next_action_at": next_action_at,
            "first_trade_at": first_trade_at,
            "first_rebate_at": first_rebate_at,
            "exp_waiting": exp_waiting,
            "exp_next_type": exp_next_type,
            "exp_next_at": exp_next_at,
            "video_shared_at": video_shared_at,
            "verified_at": verified_at,
            "ctx_summary": ctx_summary,
            "fu_int": fu_int,
            "next_fu_at": next_fu_at,
            "standby_until": standby_until,
            "assigned_to": assigned_to,
            "actor": actor,
            "action": action,
            "inbound_sum": inbound_sum,
            "outbound_sum": outbound_sum,
        }
        if self._is_pg:
            return self._upsert_pg(**common_kw)
        return self._upsert_sqlite(**common_kw)

    def _upsert_sqlite(self, **kw: Any) -> dict[str, Any]:
        conn = self._connect_sqlite()
        try:
            with conn:
                id_row = conn.execute(
                    "SELECT identity_id, customer_id, linked_by FROM crm_identities WHERE platform=? AND channel_slug=? AND platform_user_id=?",
                    (kw["platform"], kw["channel_slug"], kw["platform_user_id"]),
                ).fetchone()
                linked_by = "auto_first"
                if id_row is not None:
                    cust_id = str(id_row["customer_id"])
                    linked_by = str(id_row["linked_by"])
                    conn.execute(
                        """
                        UPDATE crm_customers
                        SET display_name = CASE WHEN ? != '' THEN ? ELSE display_name END,
                            real_name = CASE WHEN ? != '' THEN ? ELSE real_name END,
                            last_seen_at = ?
                        WHERE customer_id = ?
                        """,
                        (kw["display_name"], kw["display_name"], kw["real_name"], kw["real_name"], kw["ts"], cust_id),
                    )
                    conn.execute(
                        "UPDATE crm_identities SET conv_id = CASE WHEN ? != '' THEN ? ELSE conv_id END, updated_at = ? WHERE identity_id = ?",
                        (kw["conv_id"], kw["conv_id"], kw["ts"], id_row["identity_id"]),
                    )
                else:
                    matched_cust = None
                    if kw["mt5_id"]:
                        m_row = conn.execute(
                            "SELECT customer_id FROM crm_cases WHERE mt5_account_id = ? LIMIT 1",
                            (kw["mt5_id"],),
                        ).fetchone()
                        if m_row is not None:
                            matched_cust = str(m_row["customer_id"])
                            linked_by = "same_mt5"
                    cust_id = matched_cust or str(uuid.uuid4())
                    if matched_cust is None:
                        conn.execute(
                            """
                            INSERT INTO crm_customers(customer_id, display_name, real_name, first_channel, first_platform, tags, created_at, last_seen_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                cust_id,
                                kw["display_name"],
                                kw["real_name"],
                                kw["channel_slug"],
                                kw["platform"],
                                json.dumps(kw["tags"], ensure_ascii=False),
                                kw["ts"],
                                kw["ts"],
                            ),
                        )
                    conn.execute(
                        """
                        INSERT INTO crm_identities(customer_id, platform, channel_slug, platform_user_id, conv_id, linked_by, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (cust_id, kw["platform"], kw["channel_slug"], kw["platform_user_id"], kw["conv_id"], linked_by, kw["ts"], kw["ts"]),
                    )

                prev_case = conn.execute(
                    "SELECT * FROM crm_cases WHERE customer_id=? AND channel_slug=? AND platform=? AND case_type=?",
                    (cust_id, kw["channel_slug"], kw["platform"], kw["case_type"]),
                ).fetchone()

                events_to_write: list[tuple[str, str, str, dict[str, Any]]] = []
                if prev_case is None:
                    eff_stage = kw["stage"]
                    eff_waiting = kw["waiting_for"]
                    eff_next_type = kw["next_action_type"]
                    eff_next_at = kw["next_action_at"]
                    cur = conn.execute(
                        """
                        INSERT INTO crm_cases(
                            customer_id, channel_slug, platform, case_type, broker, route, stage,
                            outcome_status, blocker_code, blocker_detail, mt5_account_id, partner_code_used,
                            skill_version, partner_change_requested_at, exness_approval_status,
                            waiting_for, next_action_type, next_action_at, first_trade_at, first_rebate_confirmed_at,
                            tutorial_video_shared_at, verified_at, latest_context_summary,
                            followup_count, next_followup_at, standby_until, assigned_to, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            cust_id,
                            kw["channel_slug"],
                            kw["platform"],
                            kw["case_type"],
                            kw["broker"],
                            kw["route"],
                            eff_stage,
                            kw["outcome"],
                            kw["blocker_code"],
                            kw["blocker_detail"],
                            kw["mt5_id"],
                            kw["pcode"],
                            kw["skill_ver"],
                            kw["partner_req_at"],
                            kw["exness_app_status"],
                            eff_waiting,
                            eff_next_type,
                            eff_next_at,
                            kw["first_trade_at"],
                            kw["first_rebate_at"],
                            kw["video_shared_at"],
                            kw["verified_at"],
                            kw["ctx_summary"],
                            kw["fu_int"] or 0,
                            kw["next_fu_at"],
                            kw["standby_until"],
                            kw["assigned_to"],
                            kw["ts"],
                            kw["ts"],
                        ),
                    )
                    case_id = int(cur.lastrowid or 0)
                    events_to_write.append(("system", "stage_changed", f"opened:{eff_stage}", {"from_stage": None, "to_stage": eff_stage}))
                    if kw["blocker_code"] != "none":
                        events_to_write.append(
                            (kw["actor"], "blocker_detected", f"{kw['blocker_code']}: {kw['blocker_detail']}"[:200], {"blocker_code": kw["blocker_code"]})
                        )
                    if kw["video_shared_at"]:
                        events_to_write.append((kw["actor"], "video_shared", "tutorial_video_shared", {}))
                    if kw["verified_at"]:
                        events_to_write.append((kw["actor"], "mt5_verified", f"mt5={kw['mt5_id']}", {"mt5": kw["mt5_id"]}))
                    if kw["first_trade_at"]:
                        events_to_write.append((kw["actor"], "first_trade_detected", f"mt5={kw['mt5_id']}", {"mt5": kw["mt5_id"]}))
                    if kw["first_rebate_at"]:
                        events_to_write.append((kw["actor"], "rebate_cycle_complete", f"mt5={kw['mt5_id']}", {"mt5": kw["mt5_id"]}))
                else:
                    case_id = int(prev_case["case_id"])
                    old_stage = str(prev_case["stage"])
                    eff_stage = _advance_stage(old_stage, kw["stage"])
                    eff_broker = kw["broker"] if kw["broker"] != "unknown" else str(prev_case["broker"])
                    eff_route = kw["route"] if kw["route"] != "unknown" else str(prev_case["route"])
                    eff_mt5 = kw["mt5_id"] or prev_case["mt5_account_id"]
                    eff_pcode = kw["pcode"] or prev_case["partner_code_used"]
                    eff_vid = prev_case["tutorial_video_shared_at"] or kw["video_shared_at"]
                    eff_ver = prev_case["verified_at"] or kw["verified_at"]
                    eff_ftrade = prev_case["first_trade_at"] or kw["first_trade_at"]
                    eff_frebate = prev_case["first_rebate_confirmed_at"] or kw["first_rebate_at"]
                    eff_ctx = kw["ctx_summary"] or str(prev_case["latest_context_summary"])
                    eff_skill = str(prev_case["skill_version"] or "") or kw["skill_ver"]
                    eff_preq = prev_case["partner_change_requested_at"] or kw["partner_req_at"]
                    prev_app = str(prev_case["exness_approval_status"] or "none")
                    eff_app = kw["exness_app_status"] if kw["exness_app_status"] != "none" else prev_app
                    eff_fu = kw["fu_int"] if kw["fu_int"] is not None else int(prev_case["followup_count"] or 0)

                    # Re-derive Goal Engine schedule using effective advanced stage & approval status!
                    eff_waiting, eff_next_type, eff_next_at = derive_goal_schedule(
                        ts=kw["ts"],
                        stage=eff_stage,
                        outcome=kw["outcome"],
                        blocker_code=kw["blocker_code"],
                        exness_app_status=eff_app,
                        assigned_to=kw["assigned_to"],
                        action=kw["action"],
                        explicit_waiting_for=kw["exp_waiting"],
                        explicit_next_action_type=kw["exp_next_type"],
                        explicit_next_action_at=kw["exp_next_at"],
                    )
                    eff_next_fu = kw["next_fu_at"] if eff_next_type != "none" else None

                    conn.execute(
                        """
                        UPDATE crm_cases
                        SET broker=?, route=?, stage=?, outcome_status=?, blocker_code=?, blocker_detail=?,
                            mt5_account_id=?, partner_code_used=?, skill_version=?,
                            partner_change_requested_at=?, exness_approval_status=?,
                            waiting_for=?, next_action_type=?, next_action_at=?,
                            first_trade_at=?, first_rebate_confirmed_at=?,
                            tutorial_video_shared_at=?,
                            verified_at=?, latest_context_summary=?, followup_count=?,
                            next_followup_at=?,
                            standby_until=COALESCE(?, standby_until),
                            assigned_to=?, updated_at=?
                        WHERE case_id=?
                        """,
                        (
                            eff_broker,
                            eff_route,
                            eff_stage,
                            kw["outcome"],
                            kw["blocker_code"],
                            kw["blocker_detail"],
                            eff_mt5,
                            eff_pcode,
                            eff_skill,
                            eff_preq,
                            eff_app,
                            eff_waiting,
                            eff_next_type,
                            eff_next_at,
                            eff_ftrade,
                            eff_frebate,
                            eff_vid,
                            eff_ver,
                            eff_ctx,
                            eff_fu,
                            eff_next_fu,
                            kw["standby_until"],
                            kw["assigned_to"],
                            kw["ts"],
                            case_id,
                        ),
                    )
                    if eff_stage != old_stage:
                        events_to_write.append(
                            (kw["actor"], "stage_changed", f"{old_stage} -> {eff_stage}", {"from_stage": old_stage, "to_stage": eff_stage})
                        )
                    if kw["blocker_code"] != "none" and kw["blocker_code"] != str(prev_case["blocker_code"]):
                        events_to_write.append(
                            (kw["actor"], "blocker_detected", f"{kw['blocker_code']}: {kw['blocker_detail']}"[:200], {"blocker_code": kw["blocker_code"]})
                        )
                    if kw["video_shared_at"] and not prev_case["tutorial_video_shared_at"]:
                        events_to_write.append((kw["actor"], "video_shared", "tutorial_video_shared", {}))
                    if kw["verified_at"] and not prev_case["verified_at"]:
                        events_to_write.append((kw["actor"], "mt5_verified", f"mt5={eff_mt5}", {"mt5": eff_mt5}))
                    if kw["first_trade_at"] and not prev_case["first_trade_at"]:
                        events_to_write.append((kw["actor"], "first_trade_detected", f"mt5={eff_mt5}", {"mt5": eff_mt5}))
                    if kw["first_rebate_at"] and not prev_case["first_rebate_confirmed_at"]:
                        events_to_write.append((kw["actor"], "rebate_cycle_complete", f"mt5={eff_mt5}", {"mt5": eff_mt5}))

                if kw["inbound_sum"]:
                    events_to_write.append(("customer", "inbound_msg", kw["inbound_sum"], {}))
                if kw["outbound_sum"]:
                    ev_t = "followup_sent" if kw["action"] == "followup" else "outbound_msg"
                    events_to_write.append((kw["actor"], ev_t, kw["outbound_sum"], {"skill_version": kw["skill_ver"]}))
                if kw["action"] == "escalate" or kw["blocker_code"] == "traded_but_no_rebate":
                    events_to_write.append(
                        (kw["actor"], "escalated", kw["blocker_detail"] or kw["ctx_summary"] or "escalated_to_coo", {"blocker_code": kw["blocker_code"]})
                    )

                for ev_actor, ev_type, ev_sum, ev_meta in events_to_write:
                    conn.execute(
                        "INSERT INTO crm_events(case_id, ts, actor, event_type, summary, meta_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (case_id, kw["ts"], ev_actor, ev_type, ev_sum[:300], json.dumps(ev_meta, ensure_ascii=False)),
                    )

            return {
                "ok": True,
                "backend": "sqlite",
                "customer_id": cust_id,
                "case_id": case_id,
                "stage": eff_stage,
                "outcome_status": kw["outcome"],
                "blocker_code": kw["blocker_code"],
                "waiting_for": eff_waiting,
                "next_action_type": eff_next_type,
                "next_action_at": eff_next_at,
                "skill_version": kw["skill_ver"],
                "linked_by": linked_by,
                "events_recorded": len(events_to_write),
            }
        finally:
            conn.close()

    def _upsert_pg(self, **kw: Any) -> dict[str, Any]:
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT identity_id, customer_id, linked_by FROM crm_identities WHERE platform=%s AND channel_slug=%s AND platform_user_id=%s",
                    (kw["platform"], kw["channel_slug"], kw["platform_user_id"]),
                )
                id_row = cur.fetchone()
                linked_by = "auto_first"
                if id_row is not None:
                    ident_id, cust_uuid, linked_by = id_row[0], str(id_row[1]), str(id_row[2])
                    cur.execute(
                        """
                        UPDATE crm_customers
                        SET display_name = CASE WHEN %s <> '' THEN %s ELSE display_name END,
                            real_name = CASE WHEN %s <> '' THEN %s ELSE real_name END,
                            last_seen_at = %s::timestamptz
                        WHERE customer_id = %s::uuid
                        """,
                        (kw["display_name"], kw["display_name"], kw["real_name"], kw["real_name"], kw["ts"], cust_uuid),
                    )
                    cur.execute(
                        "UPDATE crm_identities SET conv_id = CASE WHEN %s <> '' THEN %s ELSE conv_id END, updated_at = %s::timestamptz WHERE identity_id = %s",
                        (kw["conv_id"], kw["conv_id"], kw["ts"], ident_id),
                    )
                else:
                    matched_cust = None
                    if kw["mt5_id"]:
                        cur.execute(
                            "SELECT customer_id FROM crm_cases WHERE mt5_account_id = %s LIMIT 1",
                            (kw["mt5_id"],),
                        )
                        m_row = cur.fetchone()
                        if m_row is not None:
                            matched_cust = str(m_row[0])
                            linked_by = "same_mt5"
                    cust_uuid = matched_cust or str(uuid.uuid4())
                    if matched_cust is None:
                        cur.execute(
                            """
                            INSERT INTO crm_customers(customer_id, display_name, real_name, first_channel, first_platform, tags, created_at, last_seen_at)
                            VALUES (%s::uuid, %s, %s, %s, %s, %s::jsonb, %s::timestamptz, %s::timestamptz)
                            """,
                            (
                                cust_uuid,
                                kw["display_name"],
                                kw["real_name"],
                                kw["channel_slug"],
                                kw["platform"],
                                json.dumps(kw["tags"], ensure_ascii=False),
                                kw["ts"],
                                kw["ts"],
                            ),
                        )
                    cur.execute(
                        """
                        INSERT INTO crm_identities(customer_id, platform, channel_slug, platform_user_id, conv_id, linked_by, created_at, updated_at)
                        VALUES (%s::uuid, %s, %s, %s, %s, %s, %s::timestamptz, %s::timestamptz)
                        """,
                        (cust_uuid, kw["platform"], kw["channel_slug"], kw["platform_user_id"], kw["conv_id"], linked_by, kw["ts"], kw["ts"]),
                    )

                cur.execute(
                    """
                    SELECT case_id, stage, broker, route, blocker_code, mt5_account_id, partner_code_used,
                           skill_version, partner_change_requested_at, exness_approval_status,
                           tutorial_video_shared_at, verified_at, first_trade_at, first_rebate_confirmed_at,
                           latest_context_summary, followup_count
                    FROM crm_cases
                    WHERE customer_id=%s::uuid AND channel_slug=%s AND platform=%s AND case_type=%s
                    """,
                    (cust_uuid, kw["channel_slug"], kw["platform"], kw["case_type"]),
                )
                prev_case = cur.fetchone()
                events_to_write: list[tuple[str, str, str, dict[str, Any]]] = []

                if prev_case is None:
                    eff_stage = kw["stage"]
                    eff_waiting = kw["waiting_for"]
                    eff_next_type = kw["next_action_type"]
                    eff_next_at = kw["next_action_at"]
                    cur.execute(
                        """
                        INSERT INTO crm_cases(
                            customer_id, channel_slug, platform, case_type, broker, route, stage,
                            outcome_status, blocker_code, blocker_detail, mt5_account_id, partner_code_used,
                            skill_version, partner_change_requested_at, exness_approval_status,
                            waiting_for, next_action_type, next_action_at, first_trade_at, first_rebate_confirmed_at,
                            tutorial_video_shared_at, verified_at, latest_context_summary,
                            followup_count, next_followup_at, standby_until, assigned_to, created_at, updated_at
                        ) VALUES (
                            %s::uuid, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s::timestamptz, %s,
                            %s, %s, %s::timestamptz, %s::timestamptz, %s::timestamptz,
                            %s::timestamptz, %s::timestamptz, %s,
                            %s, %s::timestamptz, %s::timestamptz, %s, %s::timestamptz, %s::timestamptz
                        ) RETURNING case_id
                        """,
                        (
                            cust_uuid,
                            kw["channel_slug"],
                            kw["platform"],
                            kw["case_type"],
                            kw["broker"],
                            kw["route"],
                            eff_stage,
                            kw["outcome"],
                            kw["blocker_code"],
                            kw["blocker_detail"],
                            kw["mt5_id"],
                            kw["pcode"],
                            kw["skill_ver"],
                            kw["partner_req_at"],
                            kw["exness_app_status"],
                            eff_waiting,
                            eff_next_type,
                            eff_next_at,
                            kw["first_trade_at"],
                            kw["first_rebate_at"],
                            kw["video_shared_at"],
                            kw["verified_at"],
                            kw["ctx_summary"],
                            kw["fu_int"] or 0,
                            kw["next_fu_at"],
                            kw["standby_until"],
                            kw["assigned_to"],
                            kw["ts"],
                            kw["ts"],
                        ),
                    )
                    case_id = int(cur.fetchone()[0])
                    events_to_write.append(("system", "stage_changed", f"opened:{eff_stage}", {"from_stage": None, "to_stage": eff_stage}))
                    if kw["blocker_code"] != "none":
                        events_to_write.append(
                            (kw["actor"], "blocker_detected", f"{kw['blocker_code']}: {kw['blocker_detail']}"[:200], {"blocker_code": kw["blocker_code"]})
                        )
                    if kw["video_shared_at"]:
                        events_to_write.append((kw["actor"], "video_shared", "tutorial_video_shared", {}))
                    if kw["verified_at"]:
                        events_to_write.append((kw["actor"], "mt5_verified", f"mt5={kw['mt5_id']}", {"mt5": kw["mt5_id"]}))
                    if kw["first_trade_at"]:
                        events_to_write.append((kw["actor"], "first_trade_detected", f"mt5={kw['mt5_id']}", {"mt5": kw["mt5_id"]}))
                    if kw["first_rebate_at"]:
                        events_to_write.append((kw["actor"], "rebate_cycle_complete", f"mt5={kw['mt5_id']}", {"mt5": kw["mt5_id"]}))
                else:
                    (
                        p_cid,
                        old_stage,
                        p_broker,
                        p_route,
                        p_blocker,
                        p_mt5,
                        p_pcode,
                        p_skill,
                        p_preq,
                        p_app,
                        p_vid,
                        p_ver,
                        p_ftrade,
                        p_frebate,
                        p_ctx,
                        p_fu,
                    ) = prev_case
                    case_id = int(p_cid)
                    eff_stage = _advance_stage(str(old_stage), kw["stage"])
                    eff_broker = kw["broker"] if kw["broker"] != "unknown" else str(p_broker)
                    eff_route = kw["route"] if kw["route"] != "unknown" else str(p_route)
                    eff_mt5 = kw["mt5_id"] or p_mt5
                    eff_pcode = kw["pcode"] or p_pcode
                    eff_preq = (p_preq.isoformat() if hasattr(p_preq, "isoformat") else p_preq) or kw["partner_req_at"]
                    eff_app = kw["exness_app_status"] if kw["exness_app_status"] != "none" else str(p_app or "none")
                    eff_vid = (p_vid.isoformat() if hasattr(p_vid, "isoformat") else p_vid) or kw["video_shared_at"]
                    eff_ver = (p_ver.isoformat() if hasattr(p_ver, "isoformat") else p_ver) or kw["verified_at"]
                    eff_ftrade = (p_ftrade.isoformat() if hasattr(p_ftrade, "isoformat") else p_ftrade) or kw["first_trade_at"]
                    eff_frebate = (p_frebate.isoformat() if hasattr(p_frebate, "isoformat") else p_frebate) or kw["first_rebate_at"]
                    eff_ctx = kw["ctx_summary"] or str(p_ctx or "")
                    eff_skill = str(p_skill or "") or kw["skill_ver"]
                    eff_fu = kw["fu_int"] if kw["fu_int"] is not None else int(p_fu or 0)

                    eff_waiting, eff_next_type, eff_next_at = derive_goal_schedule(
                        ts=kw["ts"],
                        stage=eff_stage,
                        outcome=kw["outcome"],
                        blocker_code=kw["blocker_code"],
                        exness_app_status=eff_app,
                        assigned_to=kw["assigned_to"],
                        action=kw["action"],
                        explicit_waiting_for=kw["exp_waiting"],
                        explicit_next_action_type=kw["exp_next_type"],
                        explicit_next_action_at=kw["exp_next_at"],
                    )
                    eff_next_fu = kw["next_fu_at"] if eff_next_type != "none" else None

                    cur.execute(
                        """
                        UPDATE crm_cases
                        SET broker=%s, route=%s, stage=%s, outcome_status=%s, blocker_code=%s, blocker_detail=%s,
                            mt5_account_id=%s, partner_code_used=%s, skill_version=%s,
                            partner_change_requested_at=%s::timestamptz, exness_approval_status=%s,
                            waiting_for=%s, next_action_type=%s, next_action_at=%s::timestamptz,
                            first_trade_at=%s::timestamptz, first_rebate_confirmed_at=%s::timestamptz,
                            tutorial_video_shared_at=%s::timestamptz, verified_at=%s::timestamptz,
                            latest_context_summary=%s, followup_count=%s,
                            next_followup_at=%s::timestamptz,
                            standby_until=COALESCE(%s::timestamptz, standby_until),
                            assigned_to=%s, updated_at=%s::timestamptz
                        WHERE case_id=%s
                        """,
                        (
                            eff_broker,
                            eff_route,
                            eff_stage,
                            kw["outcome"],
                            kw["blocker_code"],
                            kw["blocker_detail"],
                            eff_mt5,
                            eff_pcode,
                            eff_skill,
                            eff_preq,
                            eff_app,
                            eff_waiting,
                            eff_next_type,
                            eff_next_at,
                            eff_ftrade,
                            eff_frebate,
                            eff_vid,
                            eff_ver,
                            eff_ctx,
                            eff_fu,
                            eff_next_fu,
                            kw["standby_until"],
                            kw["assigned_to"],
                            kw["ts"],
                            case_id,
                        ),
                    )
                    if eff_stage != str(old_stage):
                        events_to_write.append(
                            (kw["actor"], "stage_changed", f"{old_stage} -> {eff_stage}", {"from_stage": str(old_stage), "to_stage": eff_stage})
                        )
                    if kw["blocker_code"] != "none" and kw["blocker_code"] != str(p_blocker):
                        events_to_write.append(
                            (kw["actor"], "blocker_detected", f"{kw['blocker_code']}: {kw['blocker_detail']}"[:200], {"blocker_code": kw["blocker_code"]})
                        )
                    if kw["video_shared_at"] and not p_vid:
                        events_to_write.append((kw["actor"], "video_shared", "tutorial_video_shared", {}))
                    if kw["verified_at"] and not p_ver:
                        events_to_write.append((kw["actor"], "mt5_verified", f"mt5={eff_mt5}", {"mt5": eff_mt5}))
                    if kw["first_trade_at"] and not p_ftrade:
                        events_to_write.append((kw["actor"], "first_trade_detected", f"mt5={eff_mt5}", {"mt5": eff_mt5}))
                    if kw["first_rebate_at"] and not p_frebate:
                        events_to_write.append((kw["actor"], "rebate_cycle_complete", f"mt5={eff_mt5}", {"mt5": eff_mt5}))

                if kw["inbound_sum"]:
                    events_to_write.append(("customer", "inbound_msg", kw["inbound_sum"], {}))
                if kw["outbound_sum"]:
                    ev_t = "followup_sent" if kw["action"] == "followup" else "outbound_msg"
                    events_to_write.append((kw["actor"], ev_t, kw["outbound_sum"], {"skill_version": kw["skill_ver"]}))
                if kw["action"] == "escalate" or kw["blocker_code"] == "traded_but_no_rebate":
                    events_to_write.append(
                        (kw["actor"], "escalated", kw["blocker_detail"] or kw["ctx_summary"] or "escalated_to_coo", {"blocker_code": kw["blocker_code"]})
                    )

                for ev_actor, ev_type, ev_sum, ev_meta in events_to_write:
                    cur.execute(
                        "INSERT INTO crm_events(case_id, ts, actor, event_type, summary, meta_json) VALUES (%s, %s::timestamptz, %s, %s, %s, %s::jsonb)",
                        (case_id, kw["ts"], ev_actor, ev_type, ev_sum[:300], json.dumps(ev_meta, ensure_ascii=False)),
                    )
            conn.commit()
            return {
                "ok": True,
                "backend": "postgres",
                "customer_id": cust_uuid,
                "case_id": case_id,
                "stage": eff_stage,
                "outcome_status": kw["outcome"],
                "blocker_code": kw["blocker_code"],
                "waiting_for": eff_waiting,
                "next_action_type": eff_next_type,
                "next_action_at": eff_next_at,
                "skill_version": kw["skill_ver"],
                "linked_by": linked_by,
                "events_recorded": len(events_to_write),
            }

    def list_due_goal_cases(
        self,
        *,
        now_iso: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Return active Goal Engine cases whose `next_action_at <= now` and `next_action_type != 'none'`."""
        self.ensure_schema()
        ref_iso = str(now_iso or _utc_now_iso()).strip()
        ref_dt = _parse_iso_utc(ref_iso) or datetime.now(timezone.utc)
        cols = (
            "c.case_id",
            "c.customer_id",
            "cu.display_name",
            "i.platform_user_id",
            "i.conv_id",
            "c.channel_slug",
            "c.platform",
            "c.case_type",
            "c.broker",
            "c.route",
            "c.stage",
            "c.outcome_status",
            "c.blocker_code",
            "c.blocker_detail",
            "c.mt5_account_id",
            "c.partner_code_used",
            "c.skill_version",
            "c.partner_change_requested_at",
            "c.exness_approval_status",
            "c.waiting_for",
            "c.next_action_type",
            "c.next_action_at",
            "c.verified_at",
            "c.first_trade_at",
            "c.first_rebate_confirmed_at",
            "c.followup_count",
            "c.assigned_to",
            "c.updated_at",
        )
        col_names = [x.split(".")[1] for x in cols]
        base_sql = f"""
            SELECT {', '.join(cols)}
            FROM crm_cases c
            JOIN crm_customers cu ON cu.customer_id = c.customer_id
            LEFT JOIN crm_identities i
              ON i.customer_id = c.customer_id
             AND i.platform = c.platform
             AND i.channel_slug = c.channel_slug
            WHERE c.next_action_at IS NOT NULL
              AND c.next_action_type <> 'none'
              AND c.assigned_to = 'lunar_agno'
              AND c.outcome_status NOT IN ('spam_or_sales', 'declined', 'ghosted')
        """
        if self._is_pg:
            sql_pg = base_sql + " AND c.next_action_at <= %s::timestamptz ORDER BY c.next_action_at ASC LIMIT %s"
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql_pg, (ref_iso, int(limit)))
                    return [
                        {
                            col_names[idx]: (
                                v.isoformat()
                                if hasattr(v, "isoformat")
                                else (str(v) if isinstance(v, uuid.UUID) else v)
                            )
                            for idx, v in enumerate(row)
                        }
                        for row in cur.fetchall()
                    ]

        conn_s = self._connect_sqlite()
        try:
            rows = [dict(r) for r in conn_s.execute(base_sql + " ORDER BY c.next_action_at ASC").fetchall()]
            due: list[dict[str, Any]] = []
            for r in rows:
                nat_dt = _parse_iso_utc(str(r.get("next_action_at") or ""))
                if nat_dt is not None and nat_dt <= ref_dt:
                    due.append(r)
                    if len(due) >= int(limit):
                        break
            return due
        finally:
            conn_s.close()

    def get_linked_identities(self, customer_id: str) -> list[dict[str, Any]]:
        """Return all platform identities bound to `customer_id` (enables TikTok 48h -> LINE OA fallback)."""
        self.ensure_schema()
        cid = str(customer_id or "").strip()
        if not cid:
            return []
        if self._is_pg:
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT platform, channel_slug, platform_user_id, conv_id, linked_by
                        FROM crm_identities
                        WHERE customer_id = %s::uuid
                        ORDER BY updated_at DESC
                        """,
                        (cid,),
                    )
                    return [
                        {
                            "platform": str(r[0]),
                            "channel_slug": str(r[1]),
                            "platform_user_id": str(r[2]),
                            "conv_id": str(r[3]),
                            "linked_by": str(r[4]),
                        }
                        for r in cur.fetchall()
                    ]
        conn_s = self._connect_sqlite()
        try:
            rows = conn_s.execute(
                """
                SELECT platform, channel_slug, platform_user_id, conv_id, linked_by
                FROM crm_identities
                WHERE customer_id = ?
                ORDER BY updated_at DESC
                """,
                (cid,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn_s.close()

    def _fetch_all_cases_and_identities(
        self,
        *,
        channel_slug: str = "",
        platform: str = "",
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self.ensure_schema()
        cols = (
            "c.case_id",
            "c.customer_id",
            "cu.display_name",
            "c.channel_slug",
            "c.platform",
            "c.case_type",
            "c.broker",
            "c.route",
            "c.stage",
            "c.outcome_status",
            "c.blocker_code",
            "c.blocker_detail",
            "c.mt5_account_id",
            "c.partner_code_used",
            "c.skill_version",
            "c.waiting_for",
            "c.next_action_type",
            "c.next_action_at",
            "c.first_trade_at",
            "c.first_rebate_confirmed_at",
            "c.tutorial_video_shared_at",
            "c.verified_at",
            "c.latest_context_summary",
            "c.followup_count",
            "c.assigned_to",
            "c.updated_at",
        )
        col_names = [x.split(".")[1] for x in cols]
        sql = f"""
            SELECT {', '.join(cols)}
            FROM crm_cases c
            JOIN crm_customers cu ON cu.customer_id = c.customer_id
        """
        id_sql = "SELECT customer_id, platform, channel_slug, platform_user_id, linked_by FROM crm_identities"
        if self._is_pg:
            clauses: list[str] = []
            params: list[Any] = []
            if channel_slug:
                clauses.append("c.channel_slug = %s")
                params.append(channel_slug)
            if platform:
                clauses.append("c.platform = %s")
                params.append(platform)
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            sql += " ORDER BY c.updated_at DESC"
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    cases = [
                        {
                            col_names[i]: (
                                v.isoformat()
                                if hasattr(v, "isoformat")
                                else (str(v) if isinstance(v, uuid.UUID) else v)
                            )
                            for i, v in enumerate(row)
                        }
                        for row in cur.fetchall()
                    ]
                    cur.execute(id_sql)
                    idents = [
                        {
                            "customer_id": str(r[0]),
                            "platform": str(r[1]),
                            "channel_slug": str(r[2]),
                            "platform_user_id": str(r[3]),
                            "linked_by": str(r[4]),
                        }
                        for r in cur.fetchall()
                    ]
            return cases, idents

        conn_s = self._connect_sqlite()
        try:
            clauses_s: list[str] = []
            params_s: list[Any] = []
            if channel_slug:
                clauses_s.append("c.channel_slug = ?")
                params_s.append(channel_slug)
            if platform:
                clauses_s.append("c.platform = ?")
                params_s.append(platform)
            if clauses_s:
                sql += " WHERE " + " AND ".join(clauses_s)
            sql += " ORDER BY c.updated_at DESC"
            cases_s = [dict(r) for r in conn_s.execute(sql, params_s).fetchall()]
            idents_s = [dict(r) for r in conn_s.execute(id_sql).fetchall()]
            return cases_s, idents_s
        finally:
            conn_s.close()

    def summary(
        self,
        *,
        channel_slug: str = "",
        platform: str = "",
    ) -> dict[str, Any]:
        """Compute Central CRM v1 + Proactive Goal Engine analytics + Weekly A/B True Revenue Rate."""
        cases, idents = self._fetch_all_cases_and_identities(channel_slug=channel_slug, platform=platform)
        real_cases = [c for c in cases if c.get("outcome_status") != "spam_or_sales"]
        spam_count = len(cases) - len(real_cases)

        # 1. Funnel Conversion by (platform, channel_slug)
        funnel_groups: dict[tuple[str, str], dict[str, Any]] = {}
        for c in real_cases:
            key = (str(c["platform"]), str(c["channel_slug"]))
            grp = funnel_groups.setdefault(
                key,
                {
                    "platform": key[0],
                    "channel_slug": key[1],
                    "total_cases": 0,
                    "stages": {st: 0 for st in VALID_STAGES},
                    "steps_or_higher": 0,
                    "mt5_or_higher": 0,
                    "verified_active": 0,
                    "first_trade_or_higher": 0,
                    "rebate_cycle_complete": 0,
                },
            )
            st = str(c["stage"])
            grp["total_cases"] += 1
            grp["stages"][st] = grp["stages"].get(st, 0) + 1
            rank = _STAGE_PROGRESS_RANK.get(st, -1)
            if rank >= 2:
                grp["steps_or_higher"] += 1
            if rank >= 3:
                grp["mt5_or_higher"] += 1
            if rank >= 4:
                grp["verified_active"] += 1
            if rank >= 5:
                grp["first_trade_or_higher"] += 1
            if rank >= 6:
                grp["rebate_cycle_complete"] += 1

        funnel_by_channel: list[dict[str, Any]] = []
        for grp in funnel_groups.values():
            tot = max(1, grp["total_cases"])
            funnel_by_channel.append(
                {
                    **grp,
                    "steps_rate_pct": round(100.0 * grp["steps_or_higher"] / tot, 1),
                    "mt5_submit_rate_pct": round(100.0 * grp["mt5_or_higher"] / tot, 1),
                    "verified_rate_pct": round(100.0 * grp["verified_active"] / tot, 1),
                    "true_revenue_rate_pct": round(100.0 * grp["rebate_cycle_complete"] / tot, 1),
                }
            )

        # 2. Weekly A/B Skill Version Leaderboard (Verification Rate + True Revenue Rate)
        ab_groups: dict[tuple[str, str], dict[str, Any]] = {}
        for c in real_cases:
            sv = str(c.get("skill_version") or "untagged")
            key = (str(c["channel_slug"]), sv)
            ab = ab_groups.setdefault(
                key,
                {
                    "channel_slug": key[0],
                    "skill_version": key[1],
                    "total_cases": 0,
                    "steps_sent_or_higher": 0,
                    "mt5_submitted_or_higher": 0,
                    "verified_active": 0,
                    "first_trade_or_higher": 0,
                    "rebate_cycle_complete": 0,
                    "blocked": 0,
                },
            )
            st = str(c["stage"])
            rank = _STAGE_PROGRESS_RANK.get(st, -1)
            ab["total_cases"] += 1
            if rank >= 2:
                ab["steps_sent_or_higher"] += 1
            if rank >= 3:
                ab["mt5_submitted_or_higher"] += 1
            if rank >= 4:
                ab["verified_active"] += 1
            if rank >= 5:
                ab["first_trade_or_higher"] += 1
            if rank >= 6:
                ab["rebate_cycle_complete"] += 1
            if c.get("outcome_status") == "blocked":
                ab["blocked"] += 1

        ab_skill_versions = [
            {
                **ab,
                "steps_conversion_pct": round(100.0 * ab["steps_sent_or_higher"] / max(1, ab["total_cases"]), 1),
                "verified_conversion_pct": round(100.0 * ab["verified_active"] / max(1, ab["total_cases"]), 1),
                "true_revenue_conversion_pct": round(100.0 * ab["rebate_cycle_complete"] / max(1, ab["total_cases"]), 1),
            }
            for ab in sorted(ab_groups.values(), key=lambda x: (-x["total_cases"], x["skill_version"]))
        ]

        # 3. Top Blockers Leaderboard
        blocker_counts: dict[str, int] = {}
        for c in cases:
            bc = str(c.get("blocker_code") or "none")
            if bc != "none":
                blocker_counts[bc] = blocker_counts.get(bc, 0) + 1
        total_blocked = sum(blocker_counts.values())
        top_blockers = [
            {
                "blocker_code": bc,
                "count": cnt,
                "share_of_blockers_pct": round(100.0 * cnt / max(1, total_blocked), 1),
            }
            for bc, cnt in sorted(blocker_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        # 4. Video-Share Impact & Follow-Up Recovery
        with_video = [c for c in real_cases if c.get("tutorial_video_shared_at")]
        without_video = [c for c in real_cases if not c.get("tutorial_video_shared_at")]
        with_fu = [c for c in real_cases if int(c.get("followup_count") or 0) > 0]
        video_impact = {
            "video_shared_cases": len(with_video),
            "video_shared_mt5_or_verified": sum(
                1 for c in with_video if _STAGE_PROGRESS_RANK.get(str(c["stage"]), -1) >= 3
            ),
            "no_video_cases": len(without_video),
            "no_video_mt5_or_verified": sum(
                1 for c in without_video if _STAGE_PROGRESS_RANK.get(str(c["stage"]), -1) >= 3
            ),
            "followed_up_cases": len(with_fu),
            "followup_active_or_verified": sum(
                1 for c in with_fu if c.get("outcome_status") in ("in_progress", "success") and c.get("blocker_code") == "none"
            ),
        }

        # 5. Active Stuck Queue
        active_stuck_queue = [
            {
                "case_id": c["case_id"],
                "display_name": c["display_name"],
                "platform": c["platform"],
                "channel_slug": c["channel_slug"],
                "broker": c["broker"],
                "stage": c["stage"],
                "outcome_status": c["outcome_status"],
                "blocker_code": c["blocker_code"],
                "blocker_detail": c["blocker_detail"],
                "waiting_for": c.get("waiting_for", "none"),
                "next_action_type": c.get("next_action_type", "none"),
                "next_action_at": c.get("next_action_at"),
                "assigned_to": c["assigned_to"],
                "latest_context_summary": c["latest_context_summary"],
                "updated_at": c["updated_at"],
            }
            for c in real_cases
            if c.get("outcome_status") == "blocked" or str(c.get("assigned_to") or "lunar_agno") != "lunar_agno"
        ][:40]

        # 6. Cross-Platform Journey (customers present on >= 2 platforms)
        platforms_by_cust: dict[str, set[str]] = {}
        for ident in idents:
            platforms_by_cust.setdefault(str(ident["customer_id"]), set()).add(str(ident["platform"]))
        multi_plat_custs = [cid for cid, plats in platforms_by_cust.items() if len(plats) >= 2]

        # 7. Goal Engine Active Watch Queue Summary
        waiting_counts: dict[str, int] = {}
        for c in real_cases:
            wf = str(c.get("waiting_for") or "none")
            if wf != "none":
                waiting_counts[wf] = waiting_counts.get(wf, 0) + 1

        return {
            "ok": True,
            "backend": self.backend,
            "total_cases": len(real_cases),
            "spam_or_sales_excluded": spam_count,
            "funnel_by_channel": funnel_by_channel,
            "ab_skill_versions": ab_skill_versions,
            "top_blockers": top_blockers,
            "goal_engine_waiting_counts": waiting_counts,
            "video_share_and_followup_impact": video_impact,
            "active_stuck_queue_count": len(active_stuck_queue),
            "active_stuck_queue": active_stuck_queue,
            "cross_platform_customer_count": len(multi_plat_custs),
        }

    def record_line_follow_crm_event(
        self,
        *,
        channel_slug: str,
        line_user_id: str,
        event_type: str,
        event_at_iso: str,
        event_key: str,
    ) -> dict[str, Any]:
        """Record `line_unfollow` / `line_follow` on an open `line_oa` case only (no fake case, no user id)."""
        slug = str(channel_slug or "").strip().lower()[:40]
        uid = str(line_user_id or "").strip()
        et = str(event_type or "").strip().lower()
        if not slug or not uid or et not in ("unfollow", "follow"):
            return {"recorded": False, "reason": "invalid_input"}
        self.ensure_schema()
        crm_et = "line_unfollow" if et == "unfollow" else "line_follow"
        summary = "LINE unfollow received" if et == "unfollow" else "LINE follow received"
        meta = {"event_key": str(event_key or "")[:64], "channel_slug": slug}
        meta_str = json.dumps(meta, ensure_ascii=False)
        ts = str(event_at_iso or _utc_now_iso()).strip()

        if self._is_pg:
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT customer_id FROM crm_identities "
                        "WHERE platform = 'line_oa' AND channel_slug = %s AND platform_user_id = %s LIMIT 1",
                        (slug, uid),
                    )
                    id_row = cur.fetchone()
                    if id_row is None:
                        return {"recorded": False, "reason": "identity_not_found"}
                    cur.execute(
                        "SELECT case_id FROM crm_cases "
                        "WHERE customer_id = %s::uuid AND platform = 'line_oa' AND channel_slug = %s "
                        "AND outcome_status NOT IN ('spam_or_sales', 'declined', 'ghosted') "
                        "AND stage NOT IN ('rebate_cycle_complete', 'closed_lost') "
                        "ORDER BY updated_at DESC LIMIT 1",
                        (str(id_row[0]), slug),
                    )
                    case_row = cur.fetchone()
                    if case_row is None:
                        return {"recorded": False, "reason": "no_open_case"}
                    case_id = int(case_row[0])
                    if meta["event_key"]:
                        cur.execute(
                            "SELECT 1 FROM crm_events WHERE case_id = %s AND event_type = %s "
                            "AND meta_json->>'event_key' = %s LIMIT 1",
                            (case_id, crm_et, meta["event_key"]),
                        )
                        if cur.fetchone() is not None:
                            return {"recorded": False, "reason": "already_recorded", "case_id": case_id}
                    cur.execute(
                        "INSERT INTO crm_events(case_id, ts, actor, event_type, summary, meta_json) "
                        "VALUES (%s, %s::timestamptz, 'customer', %s, %s, %s::jsonb)",
                        (case_id, ts, crm_et, summary, meta_str),
                    )
                conn.commit()
            return {"recorded": True, "case_id": case_id, "event_type": crm_et}

        conn_s = self._connect_sqlite()
        try:
            with conn_s:
                id_row = conn_s.execute(
                    "SELECT customer_id FROM crm_identities "
                    "WHERE platform = 'line_oa' AND channel_slug = ? AND platform_user_id = ? LIMIT 1",
                    (slug, uid),
                ).fetchone()
                if id_row is None:
                    return {"recorded": False, "reason": "identity_not_found"}
                case_row = conn_s.execute(
                    "SELECT case_id FROM crm_cases "
                    "WHERE customer_id = ? AND platform = 'line_oa' AND channel_slug = ? "
                    "AND outcome_status NOT IN ('spam_or_sales', 'declined', 'ghosted') "
                    "AND stage NOT IN ('rebate_cycle_complete', 'closed_lost') "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (str(id_row["customer_id"]), slug),
                ).fetchone()
                if case_row is None:
                    return {"recorded": False, "reason": "no_open_case"}
                case_id = int(case_row["case_id"])
                if meta["event_key"]:
                    existing = conn_s.execute(
                        "SELECT meta_json FROM crm_events WHERE case_id = ? AND event_type = ?",
                        (case_id, crm_et),
                    ).fetchall()
                    for ex in existing:
                        try:
                            if json.loads(ex["meta_json"] or "{}").get("event_key") == meta["event_key"]:
                                return {"recorded": False, "reason": "already_recorded", "case_id": case_id}
                        except ValueError:
                            continue
                conn_s.execute(
                    "INSERT INTO crm_events(case_id, ts, actor, event_type, summary, meta_json) "
                    "VALUES (?, ?, 'customer', ?, ?, ?)",
                    (case_id, ts, crm_et, summary, meta_str),
                )
            return {"recorded": True, "case_id": case_id, "event_type": crm_et}
        finally:
            conn_s.close()
