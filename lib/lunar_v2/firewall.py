"""Layer 2 — BrandFirewallFilter wrapping lib.care.outbound_facts (#141)."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence

from lib.care.channels import CARE_CHANNELS
from lib.care.outbound_facts import evaluate_outbound_facts
from lib.lunar_v2.contracts import PlaybookSpec, PlugSpec

_PCT_PROMISE_RE = re.compile(r"(?:\d+\s*%|เปอร์เซ็นต์|เปอร์เซ็น|percent|\$\s*\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class FirewallVerdict:
    ok: bool
    action: str  # "allow" | "needs_human"
    reasons: tuple[str, ...] = ()


class BrandFirewallFilter:
    """Fail-closed outbound safety filter across brand handles, codes, promises, and outbound_facts."""

    def check(
        self,
        plug: PlugSpec,
        playbook: PlaybookSpec,
        bubbles: Sequence[str],
        *,
        customer_text: str = "",
        banned_codes: Sequence[str] = (),
        use_outbound_facts: bool = True,
    ) -> FirewallVerdict:
        reasons: list[str] = []
        joined = "\n".join(str(b or "") for b in bubbles)
        joined_low = joined.lower()

        # 1. Cross-channel handle firewall (e.g. @mooniex forbidden on bl_tiktok, @484hmkqs on mypasakon_tiktok)
        for handle in plug.forbid_handles:
            h = handle.strip().lower()
            if h and h in joined_low:
                reasons.append(f"forbid_handle:{handle}")

        # 2. Cross-plug partner code firewall
        for code in (*plug.banned_codes, *banned_codes):
            c = str(code or "").strip()
            if c and re.search(rf"(?<![A-Za-z0-9]){re.escape(c)}(?![A-Za-z0-9])", joined, re.IGNORECASE):
                reasons.append("cross_plug_code")

        # 3. Rebate % / dollar promise guard
        if plug.forbid_pct_promises and _PCT_PROMISE_RE.search(joined):
            reasons.append("pct_or_dollar_promise")

        # 4. Playbook-level forbidden terms (e.g. entertainment_community_v1 forbids broker/rebate words)
        for term in playbook.forbidden_terms:
            t = term.strip().lower()
            if t and t in joined_low:
                reasons.append(f"forbidden_term:{t}")

        # 5. Shared org outbound_facts gate (enforce mode for known CARE_CHANNELS)
        if use_outbound_facts and plug.fact_channel in CARE_CHANNELS and bubbles:
            try:
                gate = evaluate_outbound_facts(
                    plug.fact_channel,
                    list(bubbles),
                    customer_text=customer_text,
                    mode="enforce",
                )
                if gate.get("blocked"):
                    for r in gate.get("safe_reasons") or ("outbound_facts_blocked",):
                        reasons.append(f"outbound_facts:{r}")
            except Exception as exc:  # noqa: BLE001 -- fail closed
                reasons.append(f"outbound_facts_error:{type(exc).__name__}")

        if reasons:
            return FirewallVerdict(ok=False, action="needs_human", reasons=tuple(dict.fromkeys(reasons)))
        return FirewallVerdict(ok=True, action="allow", reasons=())
