"""Layer 2 — DebounceBuffer (75-90s typing-settle) & LunarV2Kernel (#141)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from lib.lunar_v2.connectors import apply_platform_policy
from lib.lunar_v2.contracts import CanonicalTurn, KernelOutcome, PlaybookSpec, PlugSpec
from lib.lunar_v2.firewall import BrandFirewallFilter
from lib.lunar_v2.playbooks import PlaybookRunner, ToolPackGuard
from lib.lunar_v2.router import IntentRouter


@dataclass
class _PendingBurst:
    plug_id: str
    platform: str
    thread_id: str
    user_handle: str
    texts: list[str] = field(default_factory=list)
    has_media: bool = False
    reply_token: str | None = None
    reply_token_age_s: float | None = None
    active_playbook: str | None = None
    stage: str = ""
    first_ts_s: float = 0.0
    last_ts_s: float = 0.0
    holding_ack_sent: bool = False


class DebounceBuffer:
    """Coalesce rapid multi-bubble bursts per (plug_id, thread_id) over a 75-90s settle window."""

    def __init__(self, settle_s: float = 75.0, max_settle_s: float = 90.0):
        self.settle_s = float(settle_s)
        self.max_settle_s = float(max_settle_s)
        self._pending: dict[tuple[str, str], _PendingBurst] = {}

    def ingest_event(self, event: CanonicalTurn) -> str | None:
        """Buffer one inbound event; emits at most 1 holding ack on media or multi-bubble burst."""
        key = (event.plug_id, event.thread_id)
        burst = self._pending.get(key)
        if burst is None:
            burst = _PendingBurst(
                plug_id=event.plug_id,
                platform=event.platform,
                thread_id=event.thread_id,
                user_handle=event.user_handle,
                first_ts_s=event.timestamp_s,
                last_ts_s=event.timestamp_s,
                active_playbook=event.active_playbook,
                stage=event.stage,
            )
            self._pending[key] = burst

        if event.text:
            burst.texts.append(event.text.strip())
        if event.has_media:
            burst.has_media = True
        if event.reply_token is not None:
            burst.reply_token = event.reply_token
            burst.reply_token_age_s = event.reply_token_age_s
        if event.active_playbook is not None:
            burst.active_playbook = event.active_playbook
        if event.stage:
            burst.stage = event.stage
        burst.last_ts_s = max(burst.last_ts_s, event.timestamp_s)

        if not burst.holding_ack_sent and (burst.has_media or len(burst.texts) >= 2):
            burst.holding_ack_sent = True
            return "ได้รับข้อความแล้วครับ แอดมินขอเช็กสักครู่ครับ"
        return None

    def flush_ready(self, now_s: float) -> list[CanonicalTurn]:
        """Flush every burst that has settled (>= settle_s quiet or >= max_settle_s total)."""
        ready: list[CanonicalTurn] = []
        for key in list(self._pending.keys()):
            b = self._pending[key]
            quiet_for = now_s - b.last_ts_s
            total_for = now_s - b.first_ts_s
            if quiet_for >= self.settle_s or total_for >= self.max_settle_s:
                del self._pending[key]
                ready.append(
                    CanonicalTurn(
                        plug_id=b.plug_id,
                        platform=b.platform,
                        thread_id=b.thread_id,
                        text="\n".join(b.texts),
                        user_handle=b.user_handle,
                        has_media=b.has_media,
                        message_count=max(1, len(b.texts)),
                        reply_token=b.reply_token,
                        reply_token_age_s=b.reply_token_age_s,
                        active_playbook=b.active_playbook,
                        stage=b.stage,
                        timestamp_s=b.last_ts_s,
                    )
                )
        return ready


class LunarV2Kernel:
    """End-to-end LuNar v2 pipeline: Router -> Playbook -> Edge Formatter -> BrandFirewallFilter."""

    def __init__(
        self,
        plugs: Mapping[str, PlugSpec],
        playbooks: Mapping[str, PlaybookSpec],
        *,
        router: IntentRouter | None = None,
        runner: PlaybookRunner | None = None,
        firewall: BrandFirewallFilter | None = None,
    ):
        self.plugs = dict(plugs)
        self.playbooks = dict(playbooks)
        self.router = router or IntentRouter(self.playbooks)
        self.runner = runner or PlaybookRunner()
        self.firewall = firewall or BrandFirewallFilter()

    def handle_turn(
        self,
        plug_id: str,
        turn: CanonicalTurn,
        *,
        private_vars: Mapping[str, str] | None = None,
        banned_codes: Sequence[str] = (),
        use_outbound_facts: bool = True,
    ) -> KernelOutcome:
        if plug_id not in self.plugs:
            raise KeyError(f"unknown plug_id: {plug_id!r}")
        plug = self.plugs[plug_id]
        route_id, playbook_id = self.router.route(
            plug,
            turn.text,
            active_playbook=turn.active_playbook,
        )
        playbook = self.playbooks[playbook_id]
        guard = ToolPackGuard(playbook)
        pb_res = self.runner.run(plug, playbook, turn, private_vars=private_vars, tools=guard)

        receipt = apply_platform_policy(
            plug.platform,
            pb_res.bubbles,
            line_oa_buffer=plug.line_oa_buffer,
            user_handle=turn.user_handle,
            reply_token=turn.reply_token,
            reply_token_age_s=turn.reply_token_age_s,
            prefer_free_reply_token=plug.prefer_free_reply_token if plug.platform == "line_oa" else None,
        )

        if pb_res.action == "needs_human" and not receipt.formatted_bubbles:
            return KernelOutcome(
                plug_id=plug.plug_id,
                platform=plug.platform,
                playbook_id=playbook_id,
                route_id=route_id,
                action="needs_human",
                transport=receipt.transport,
                bubbles=(),
                firewall_ok=True,
                escalate_lane=pb_res.escalate_lane or playbook.default_escalate_lane,
                stage=pb_res.stage,
                url_stripped=receipt.url_stripped,
                tool_calls=pb_res.tool_calls,
                reason=pb_res.reason,
            )

        verdict = self.firewall.check(
            plug,
            playbook,
            receipt.formatted_bubbles,
            customer_text=turn.text,
            banned_codes=banned_codes,
            use_outbound_facts=use_outbound_facts,
        )
        if not verdict.ok:
            return KernelOutcome(
                plug_id=plug.plug_id,
                platform=plug.platform,
                playbook_id=playbook_id,
                route_id=route_id,
                action="needs_human",
                transport=receipt.transport,
                bubbles=(),
                firewall_ok=False,
                firewall_reasons=verdict.reasons,
                escalate_lane=pb_res.escalate_lane or playbook.default_escalate_lane,
                stage=f"{pb_res.stage}_firewall_blocked",
                url_stripped=receipt.url_stripped,
                tool_calls=pb_res.tool_calls,
                reason="firewall_blocked",
            )

        return KernelOutcome(
            plug_id=plug.plug_id,
            platform=plug.platform,
            playbook_id=playbook_id,
            route_id=route_id,
            action=pb_res.action,
            transport=receipt.transport,
            bubbles=receipt.formatted_bubbles,
            firewall_ok=True,
            escalate_lane=pb_res.escalate_lane,
            stage=pb_res.stage,
            url_stripped=receipt.url_stripped,
            tool_calls=pb_res.tool_calls,
            reason=pb_res.reason,
        )
