"""Black Liquidity TikTok DM bot — browser-only, because BL is a personal account.

Modules: ``intent`` (Thai/English matching), ``ledger`` (conversations, messages, funnel),
``browser`` (the Playwright-over-CDP driver), ``cli`` (offense / defense / defense-test / report /
probe). Documentation and the sourced facts: ``docs/ops/bl-dm.md``.
"""
from __future__ import annotations

__all__ = [
    "channel",
    "intent",
    "ledger",
    "browser",
    "cli",
]
