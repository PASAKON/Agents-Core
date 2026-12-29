"""Layer 3 — Bounded ToolPackGuard & Deterministic 0-Token PlaybookRunner (#141)."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping

from lib.lunar_v2.contracts import CanonicalTurn, PlaybookSpec, PlugSpec

_XM_MYWALLET_WINDOW_LINE = "รีเบตจะเข้า MyWallet อัตโนมัติทุกวัน ประมาณ 8-11 โมง ของการเทรดวันก่อนครับ"
_MISSING_MONEY_RE = re.compile(
    r"(?:เงินหาย|ฝากเงิน.*ไม่เข้า|ถอนเงิน.*ไม่เข้า|ยอดเงิน.*ไม่เข้า|back[- ]?pay|ย้อนหลัง)",
    re.IGNORECASE,
)
_MT5_ID_RE = re.compile(r"\b\d{6,10}\b")


class ToolPackGuard:
    """Least-privilege tool allowlist guard bound to a PlaybookSpec."""

    def __init__(self, playbook: PlaybookSpec):
        self.playbook = playbook
        self._allowed = frozenset(playbook.tool_pack)
        self.called: list[str] = []

    def invoke(self, tool_name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if tool_name not in self._allowed:
            raise PermissionError(
                f"Playbook {self.playbook.id!r} is not allowed to invoke tool {tool_name!r} "
                f"(allowed: {sorted(self._allowed)})"
            )
        self.called.append(tool_name)
        return {"tool": tool_name, "status": "ok", "args": len(args), "kwargs": sorted(kwargs.keys())}


@dataclass(frozen=True)
class PlaybookResult:
    action: str  # "reply" | "needs_human"
    stage: str
    bubbles: tuple[str, ...]
    escalate_lane: str = ""
    tool_calls: tuple[str, ...] = ()
    reason: str = ""


class PlaybookRunner:
    """Deterministic 0-token runner for the 5 core LuNar v2 playbooks."""

    def run(
        self,
        plug: PlugSpec,
        playbook: PlaybookSpec,
        turn: CanonicalTurn,
        *,
        private_vars: Mapping[str, str] | None = None,
        tools: ToolPackGuard | None = None,
    ) -> PlaybookResult:
        pvars = dict(private_vars or {})
        guard = tools or ToolPackGuard(playbook)
        pid = playbook.id

        if pid == "lunar_ib_closing_v1":
            return self._run_ib_closing(plug, turn, pvars, guard)
        if pid == "value_magnet_academy_v1":
            return self._run_value_magnet(plug, turn, pvars, guard)
        if pid == "care_backpay_support_v1":
            return self._run_care_support(playbook, turn, guard)
        if pid == "entertainment_community_v1":
            return self._run_entertainment(playbook, turn)
        if pid == "b2b_sponsor_concierge_v1":
            return self._run_b2b_sponsor(playbook, turn, guard)
        return PlaybookResult(
            action="needs_human",
            stage="unknown_playbook",
            bubbles=(),
            escalate_lane=playbook.default_escalate_lane,
            tool_calls=tuple(guard.called),
            reason=f"unknown_playbook:{pid}",
        )

    @staticmethod
    def _run_ib_closing(
        plug: PlugSpec,
        turn: CanonicalTurn,
        pvars: Mapping[str, str],
        guard: ToolPackGuard,
    ) -> PlaybookResult:
        text = (turn.text or "").strip()
        text_low = text.lower()
        xm_code = str(pvars.get("xm_code") or "").strip()
        exness_link = str(pvars.get("exness_link") or "").strip()
        line_oa_id = str(pvars.get("line_oa_id") or plug.line_oa_buffer or "").strip()

        mt5_match = _MT5_ID_RE.search(text)
        if mt5_match:
            guard.invoke("partner_lookup_ro", mt5_id=mt5_match.group(0))
            return PlaybookResult(
                action="reply",
                stage="verify_mt5",
                bubbles=("ได้รับเลขพอร์ตแล้วครับ แอดมินตรวจสอบสถานะให้สักครู่ครับ",),
                tool_calls=tuple(guard.called),
            )

        if "xm" in text_low:
            guard.invoke("tutorial_video_picker", broker="xm")
            bubbles = ["เปิดบัญชี MT5 Standard ในโปรไฟล์ XM เดิมได้เลยครับ ไม่ต้องสมัครใหม่"]
            if xm_code:
                bubbles.append(xm_code)
            if line_oa_id and plug.platform == "tiktok_dm":
                bubbles.append(line_oa_id)
            return PlaybookResult(
                action="reply",
                stage="deliver_step_xm",
                bubbles=tuple(bubbles),
                tool_calls=tuple(guard.called),
            )

        if "exness" in text_low:
            guard.invoke("tutorial_video_picker", broker="exness")
            if exness_link:
                bubbles = [f"เข้าลิงก์นี้แล้วเลือกเปลี่ยน Partner ได้เลยครับ {exness_link}"]
            else:
                bubbles = ["แจ้งอีเมลหรือทักไลน์แอดมินเพื่อรับขั้นตอน Exness ได้เลยครับ"]
            if line_oa_id and plug.platform == "tiktok_dm" and not exness_link:
                bubbles.append(line_oa_id)
            return PlaybookResult(
                action="reply",
                stage="deliver_step_exness",
                bubbles=tuple(bubbles),
                tool_calls=tuple(guard.called),
            )

        return PlaybookResult(
            action="reply",
            stage="qualify_broker",
            bubbles=("ตอนนี้เทรดกับโบรกไหนอยู่ครับ XM หรือ Exness ครับ",),
            tool_calls=tuple(guard.called),
        )

    @staticmethod
    def _run_value_magnet(
        plug: PlugSpec,
        turn: CanonicalTurn,
        pvars: Mapping[str, str],
        guard: ToolPackGuard,
    ) -> PlaybookResult:
        text = (turn.text or "").strip()
        line_oa_id = str(pvars.get("line_oa_id") or plug.line_oa_buffer or "@mooniex").strip()
        mt5_match = _MT5_ID_RE.search(text)
        if mt5_match:
            guard.invoke("partner_lookup_ro", mt5_id=mt5_match.group(0))
            guard.invoke("academy_grant_ro", mt5_id=mt5_match.group(0))
            return PlaybookResult(
                action="reply",
                stage="verify_mt5_unlock",
                bubbles=("ได้รับเลข MT5 แล้วครับ แอดมินเช็กสิทธิ์ MoonRush V2 และ MoonFlow SMC ให้สักครู่ครับ",),
                tool_calls=tuple(guard.called),
            )

        if plug.platform == "tiktok_dm":
            bubbles = (
                "รับอีบุ๊กและมินิคอร์สฟรีได้ทางไลน์เลยครับ ทักไปแล้วแจ้งเลข MT5 เพื่อปลดล็อก MoonRush V2 และ MoonFlow SMC ครับ",
                line_oa_id,
            )
        else:
            bubbles = (
                "รับอีบุ๊กและมินิคอร์สฟรีได้ที่ https://mooniex.com/dashboard/academy ครับ และส่งเลข MT5 เพื่อปลดล็อก MoonRush V2 กับ MoonFlow SMC ได้เลยครับ",
            )
        return PlaybookResult(
            action="reply",
            stage="deliver_academy_entry",
            bubbles=bubbles,
            tool_calls=tuple(guard.called),
        )

    @staticmethod
    def _run_care_support(
        playbook: PlaybookSpec,
        turn: CanonicalTurn,
        guard: ToolPackGuard,
    ) -> PlaybookResult:
        text = (turn.text or "").strip()
        if _MISSING_MONEY_RE.search(text):
            guard.invoke("run_card_escalate", reason="missing_money_or_backpay")
            return PlaybookResult(
                action="needs_human",
                stage="escalate_missing_money",
                bubbles=(),
                escalate_lane=playbook.default_escalate_lane,
                tool_calls=tuple(guard.called),
                reason="missing_money_or_backpay",
            )
        if "xm" in text.lower() or "mywallet" in text.lower() or "กี่โมง" in text:
            guard.invoke("rebate_audit_ro", broker="xm")
            return PlaybookResult(
                action="reply",
                stage="care_xm_window",
                bubbles=(_XM_MYWALLET_WINDOW_LINE,),
                tool_calls=tuple(guard.called),
            )
        return PlaybookResult(
            action="reply",
            stage="care_triage",
            bubbles=("แจ้งเลขพอร์ตและโบรกที่ใช้ เพื่อให้แอดมินเช็กประวัติให้ได้เลยครับ",),
            tool_calls=tuple(guard.called),
        )

    @staticmethod
    def _run_entertainment(playbook: PlaybookSpec, turn: CanonicalTurn) -> PlaybookResult:
        assert not playbook.tool_pack, "entertainment_community_v1 must have strictly zero IB/broker tools"
        _ = turn
        return PlaybookResult(
            action="reply",
            stage="community_reply",
            bubbles=("ขอบคุณที่แวะมาชมตอนนี้นะครับ รอติดตามตอนต่อไปได้เลยครับ",),
            tool_calls=(),
        )

    @staticmethod
    def _run_b2b_sponsor(
        playbook: PlaybookSpec,
        turn: CanonicalTurn,
        guard: ToolPackGuard,
    ) -> PlaybookResult:
        _ = turn
        guard.invoke("run_card_escalate", reason="b2b_sponsor_intake")
        return PlaybookResult(
            action="needs_human",
            stage="b2b_intake_escalate",
            bubbles=("ได้รับรายละเอียดเบื้องต้นแล้วครับ แอดมินส่งต่อให้ทีมดูแลงานสปอนเซอร์ติดต่อกลับนะครับ",),
            escalate_lane=playbook.default_escalate_lane,
            tool_calls=tuple(guard.called),
            reason="b2b_sponsor_intake",
        )
