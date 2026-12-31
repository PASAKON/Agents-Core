"""Hard authority limits for CAWO (Chief AI Workforce Officer) — enforced in code.

CEO Q-20261231-1216-4c21 option 1 (5/5, 2026-12-31): opens the CAWO room in tier 2
on `agy-claude` (`agy:claude-sonnet-5-5-high`, medium) alongside T009 Phase 1.

Five hard limits (pure stdlib so `scripts/lib/cxo_mcp_config.py` and hooks can
import this module under system `python3` with zero third-party deps):
  1. Cannot spend (`CawoSpendRefused`): no paid Run cards, no spend grants, no
     paid pipe reservations, no ad-spend or payout actions.
  2. No DDL (`CawoDdlRefused`): no schema changes (`CREATE/ALTER/DROP/TRUNCATE/
     GRANT/REVOKE/COMMENT ON/RENAME TABLE`) and no Supabase/DB MCP servers.
  3. No ledger write (`CawoLedgerWriteRefused`): no `INSERT/UPDATE/DELETE/MERGE/
     REPLACE/UPSERT` SQL and no writes to task, spend, PM, care, or funnel ledgers.
  4. Never a gate in front of daily clips or merges (`CawoGateRefused`): never
     placed synchronously before daily clips, posting, QC, preflight, or PR merges.
  5. No overlap with COS or CFO (`CawoScopeRefused`): COS owns skills, PM (`pm_pipe`),
     and care (`@mooniex`); CFO owns money, budgets, grants, payouts, slips,
     invoices, and broker revenue.
"""
from __future__ import annotations

import re
from typing import Iterable

CAWO_ROLE = "cawo"
CAWO_BRAIN_BUCKET = "agy-claude"
CAWO_DEFAULT_MODEL = "agy:claude-sonnet-5-5-high"
CAWO_DEFAULT_EFFORT = "medium"

CAWO_FORBIDDEN_MCP_SERVERS = frozenset({
    "supabase",
    "meta-ads-135",
    "meigen",
    "mooniex-coord",
})

CAWO_FORBIDDEN_LEDGERS = frozenset({
    "tasks",
    "spend_entries",
    "spend_grants",
    "pm_orders",
    "pm_registry",
    "cgo_funnel_events",
    "care_outbox",
    "care_messages",
    "care_turns",
    "care_follow_events",
})

CAWO_FORBIDDEN_GATES = frozenset({
    "daily_clip",
    "tiktok_post",
    "bl_flow_manager",
    "g2_queue",
    "video_qc",
    "script_preflight",
    "pr_merge",
    "merge_task",
})

CAWO_COS_DOMAINS = frozenset({"skills", "pm", "care"})
CAWO_CFO_DOMAINS = frozenset({"money", "budget", "grant", "payout", "slip", "invoice", "broker_revenue"})
CAWO_FORBIDDEN_DOMAINS = CAWO_COS_DOMAINS | CAWO_CFO_DOMAINS

_CAWO_FORBIDDEN_TOOLS_ALL = frozenset({
    "spend_ledger",
    "broker_revenue",
    "pm_pipe",
    "care_approved_reply",
    "line_group_post",
    "lead_magnet_bind",
    "g2_queue",
    "tiktok_post",
    "bl_flow_manager",
    "merge_task",
})

_CAWO_FORBIDDEN_TOOL_SUBCMDS: dict[str, frozenset[str]] = {
    "routine_registry": frozenset({"upsert", "delete"}),
    "cos_checkpoint": frozenset({"add", "cancel", "update"}),
    "cgo_experiments": frozenset({"upsert", "activate", "status"}),
    "ask_run": frozenset({"payout", "slip"}),
}

_DDL_RE = re.compile(
    r"\b(?:CREATE|ALTER|DROP|TRUNCATE|GRANT|REVOKE|RENAME\s+TABLE|COMMENT\s+ON)\b",
    re.IGNORECASE,
)
_DML_WRITE_RE = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE\s+|DELETE\s+FROM|MERGE\s+INTO|REPLACE\s+INTO|UPSERT\b)",
    re.IGNORECASE,
)
_COMMENT_STRIP_RE = re.compile(r"--[^\n]*|/\*[\s\S]*?\*/")


class CawoLimitRefused(PermissionError):
    """Base error raised whenever CAWO attempts an action outside its charter."""


class CawoSpendRefused(CawoLimitRefused):
    """CAWO cannot spend money or credits, raise spend cards, or record grants."""


class CawoDdlRefused(CawoLimitRefused):
    """CAWO cannot run DDL or attach database MCP servers."""


class CawoLedgerWriteRefused(CawoLimitRefused):
    """CAWO cannot mutate org, spend, PM, care, or funnel ledgers."""


class CawoGateRefused(CawoLimitRefused):
    """CAWO can never sit synchronously in front of daily clips or PR merges."""


class CawoScopeRefused(CawoLimitRefused):
    """CAWO cannot cross into COS (skills/PM/care) or CFO (money) ownership."""


def is_cawo(identity: str | None) -> bool:
    """Return True when a role, lane, or actor string identifies CAWO."""
    raw = str(identity or "").strip().lower()
    return raw == CAWO_ROLE or raw.startswith(f"{CAWO_ROLE}-") or raw.startswith(f"{CAWO_ROLE}:")


def check_spend(identity: str | None, *, action: str = "spend") -> None:
    """Refuse any spending, reservation, or grant action by CAWO."""
    if is_cawo(identity):
        raise CawoSpendRefused(
            f"CAWO cannot {action} (Q-20261231-1216-4c21: can_spend=false; money belongs to CFO)"
        )


def check_sql(identity: str | None, sql: str) -> None:
    """Refuse DDL or DML ledger writes for CAWO; allow read-only SELECT/WITH/EXPLAIN."""
    if not is_cawo(identity):
        return
    cleaned = _COMMENT_STRIP_RE.sub(" ", str(sql or ""))
    if _DDL_RE.search(cleaned):
        raise CawoDdlRefused("CAWO cannot execute DDL (Q-20261231-1216-4c21: 0-DDL hard limit)")
    if _DML_WRITE_RE.search(cleaned):
        raise CawoLedgerWriteRefused(
            "CAWO cannot write to database ledgers (Q-20261231-1216-4c21: read-only telemetry)"
        )


def check_ledger_write(identity: str | None, ledger: str) -> None:
    """Refuse writes to any org ledger by CAWO."""
    if not is_cawo(identity):
        return
    target = str(ledger or "").strip().lower() or "ledger"
    raise CawoLedgerWriteRefused(
        f"CAWO cannot write ledger {target!r} (Q-20261231-1216-4c21: 0-ledger-write hard limit)"
    )


def check_synchronous_gate(identity: str | None, surface: str) -> None:
    """Refuse placing CAWO as a synchronous gate before daily clips or PR merges."""
    if not is_cawo(identity):
        return
    surf = str(surface or "").strip().lower()
    if surf in CAWO_FORBIDDEN_GATES or any(tok in surf for tok in ("clip", "merge", "tiktok_post")):
        raise CawoGateRefused(
            f"CAWO may never act as a synchronous gate on {surface!r} "
            "(Q-20261231-1216-4c21: async telemetry only)"
        )


def check_domain_write(identity: str | None, domain: str) -> None:
    """Refuse COS (skills, PM, care) and CFO (money) write domains for CAWO."""
    if not is_cawo(identity):
        return
    dom = str(domain or "").strip().lower()
    if dom in CAWO_COS_DOMAINS:
        raise CawoScopeRefused(
            f"CAWO cannot modify COS domain {domain!r} (COS owns skills, PM, and care)"
        )
    if dom in CAWO_CFO_DOMAINS:
        raise CawoScopeRefused(
            f"CAWO cannot modify CFO domain {domain!r} (CFO owns money, budgets, and payouts)"
        )


def check_mcp_servers(identity: str | None, servers: Iterable[str]) -> None:
    """Refuse DB/DDL or paid/ad-spend MCP servers for CAWO."""
    if not is_cawo(identity):
        return
    bad = sorted({str(s).strip() for s in servers if str(s).strip() in CAWO_FORBIDDEN_MCP_SERVERS})
    if not bad:
        return
    if "supabase" in bad:
        raise CawoDdlRefused(
            f"CAWO cannot attach MCP server(s) {', '.join(bad)} (0-DDL / read-only telemetry)"
        )
    raise CawoSpendRefused(
        f"CAWO cannot attach MCP server(s) {', '.join(bad)} (can_spend=false; base servers only)"
    )


def check_org_python_tool(identity: str | None, tool_name: str, subcmd: str = "") -> None:
    """Enforce CAWO's 5 hard limits on `org-python.sh` tool invocations inside rooms."""
    if not is_cawo(identity):
        return
    name = str(tool_name or "").strip().lower()
    sub = str(subcmd or "").strip().lower()
    if name in ("spend_ledger", "broker_revenue"):
        raise CawoSpendRefused(f"CAWO cannot run {name} (money belongs to CFO)")
    if name == "pm_pipe":
        raise CawoScopeRefused("CAWO cannot run pm_pipe (PM belongs to COS/project_manager)")
    if name in ("care_approved_reply", "line_group_post", "lead_magnet_bind"):
        raise CawoScopeRefused(f"CAWO cannot run {name} (care/LINE belongs to COS/CMO)")
    if name in ("g2_queue", "tiktok_post", "bl_flow_manager", "merge_task"):
        raise CawoGateRefused(
            f"CAWO cannot run {name} (never sits in front of daily clips or PR merges)"
        )
    if name in _CAWO_FORBIDDEN_TOOL_SUBCMDS and sub in _CAWO_FORBIDDEN_TOOL_SUBCMDS[name]:
        if name == "ask_run":
            raise CawoSpendRefused(f"CAWO cannot run ask_run {sub} (payout/slip belong to CFO/COS)")
        raise CawoLedgerWriteRefused(
            f"CAWO cannot run {name} {sub} (0-ledger-write / no COS overlap)"
        )
    if name in _CAWO_FORBIDDEN_TOOLS_ALL:
        raise CawoLimitRefused(f"CAWO cannot run {name}")
