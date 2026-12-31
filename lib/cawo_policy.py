"""Hard authority limits for CAWO (Chief AI Workforce Officer) — enforced in code.

CEO Q-20261231-1216-4c21 option 1 (5/5, 2026-12-31): CAWO is the one named
exception to the opus[1m]/medium C-level standard, pinned to `agy-claude`
(`agy:claude-sonnet-5-5-high`, medium).

Primary enforcement is default-deny ALLOW-LISTS:
  - `tools/agy_permit.py` (`CAWO_TOOLS`): `org-python.sh` allows only read/mail/
    question-card verbs; every other tool and subcommand (including spend, DDL,
    ledger writes, PH/room control, COS care/PM, and clip/merge tools) is refused.
  - `lib/org_tools_registry.py` (`CAWO_MCP_TOOLS`): applied in both
    `served_names()` and `_prepare()` identically to `PH_TOOLS`; `can_write_wiki`
    is `false`.

Secondary wired guards in this module (pure stdlib so `scripts/lib/cxo_mcp_config.py`
imports cleanly under system `python3`):
  - `check_spend`: called by `lib/spend_gate.py` and `lib/spend_ledger.py`.
  - `check_ledger_write`: called by `lib/spend_ledger.py`.
  - `check_domain_write`: called by `tools/ask_run.py` (`cmd_payout`, `cmd_slip`).
  - `check_mcp_servers`: called by `scripts/lib/cxo_mcp_config.py`.
  - `check_ask_run_args`: called by `tools/agy_permit.py` (blocks `--sp*` spend
    prefixes and `--role`/`--session`/`--lane` identity overrides).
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

CAWO_COS_DOMAINS = frozenset({"skills", "pm", "care"})
CAWO_CFO_DOMAINS = frozenset({"money", "budget", "grant", "payout", "slip", "invoice", "broker_revenue"})
CAWO_FORBIDDEN_DOMAINS = CAWO_COS_DOMAINS | CAWO_CFO_DOMAINS

_IDENTITY_FLAGS = ("--role", "--session", "--lane")
_IDENTITY_PREFIXES = ("--ro", "--ses", "--lan")
_SPEND_OPT_RE = re.compile(r"^--sp", re.IGNORECASE)


class CawoLimitRefused(PermissionError):
    """Base error raised whenever CAWO attempts an action outside its charter."""


class CawoSpendRefused(CawoLimitRefused):
    """CAWO cannot spend money or credits, raise spend cards, or record grants."""


class CawoDdlRefused(CawoLimitRefused):
    """CAWO cannot attach database/DDL MCP servers."""


class CawoLedgerWriteRefused(CawoLimitRefused):
    """CAWO cannot write to spend or org ledgers."""


class CawoScopeRefused(CawoLimitRefused):
    """CAWO cannot cross into COS (skills/PM/care) or CFO (money) domains."""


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


def check_ledger_write(identity: str | None, ledger: str) -> None:
    """Refuse writes to any spend/org ledger by CAWO."""
    if not is_cawo(identity):
        return
    target = str(ledger or "").strip().lower() or "ledger"
    raise CawoLedgerWriteRefused(
        f"CAWO cannot write ledger {target!r} (Q-20261231-1216-4c21: read-only telemetry)"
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


def check_ask_run_args(rest: Iterable[str]) -> None:
    """Refuse spend option prefixes (`--sp*`) and identity overrides on `ask_run` for CAWO."""
    for word in rest:
        if word == "--":
            break
        opt = word.split("=", 1)[0].strip().lower()
        if not opt.startswith("--"):
            continue
        if _SPEND_OPT_RE.match(opt):
            raise CawoSpendRefused(
                f"CAWO cannot pass spend option {opt!r} to ask_run (can_spend=false)"
            )
        if opt in _IDENTITY_FLAGS or any(
            opt.startswith(pref) and any(fl.startswith(opt) for fl in _IDENTITY_FLAGS)
            for pref in _IDENTITY_PREFIXES
        ):
            raise CawoScopeRefused(
                f"CAWO cannot override ask_run identity with {opt!r}"
            )
