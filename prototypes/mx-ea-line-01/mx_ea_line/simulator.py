"""End-to-end offline simulator wiring WebhookRouter, IBVerifier, RichMenu, and FakeClock."""

from __future__ import annotations

import json
from typing import Any

from .ib_verifier import IBVerifier
from .rich_menu import PerUserRichMenuManager
from .router import RouterConfig, RoutingDecision, WebhookRouter, compute_line_signature
from .time_utils import FakeClock


class OfflineSimulator:
    def __init__(
        self,
        *,
        channel_secret: str | None = None,
        tenant_destination: str = "U_TENANT_MXEA_STAGE_A",
        log_hmac_key: str | None = None,
        tester_allowlist: set[str] | None = None,
        ib_verifier: IBVerifier | None = None,
        start_ts: float = 1798623600.0,
    ) -> None:
        self.clock = FakeClock(start_ts)
        self.ib_verifier = ib_verifier if ib_verifier is not None else IBVerifier.from_xm_fixture()
        self.rich_menu = PerUserRichMenuManager()
        self.channel_secret = "offline-test-" + "webhook-key" if channel_secret is None else channel_secret
        self.log_hmac_key = "offline-test-" + "pseudonym-key" if log_hmac_key is None else log_hmac_key
        self.config = RouterConfig(
            channel_secret=self.channel_secret,
            tenant_destination=tenant_destination,
            log_hmac_key=self.log_hmac_key,
            ea_enabled=True,
            allowlist_mode=True,
            tester_allowlist=set(tester_allowlist or {"U_TESTER_A", "U_TESTER_B"}),
        )
        self.router = WebhookRouter(
            self.config,
            ib_verifier=self.ib_verifier,
            rich_menu=self.rich_menu,
            clock_fn=self.clock.now,
        )

    def send_webhook(
        self,
        events: list[dict[str, Any]],
        *,
        destination: str | None = None,
        signature: str | None = None,
        raw_override: bytes | None = None,
    ) -> RoutingDecision:
        body = (
            raw_override
            if raw_override is not None
            else json.dumps(
                {
                    "destination": self.config.tenant_destination if destination is None else destination,
                    "events": events,
                },
                ensure_ascii=False,
            ).encode("utf-8")
        )
        sig = (
            compute_line_signature(body, self.config.channel_secret)
            if signature is None and self.config.channel_secret
            else signature
        )
        return self.router.handle_webhook(body, sig)
