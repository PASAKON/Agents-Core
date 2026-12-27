"""Shared deterministic LuNar rules & verified-rule templates for live and replay paths.

Design (CTO review 2026-12-27):
- The model classifies `intent` from a fixed allowlist:
    missing_money | asks_rate | partner_change_exness | account_not_bound | other
- Code acts on that intent (never on test labels like `category` or `expected_action`).
- `account_not_bound` is derived strictly from the broker API result, never from the model.
- Missing-money / missing-rebate uses a regex second net: if EITHER the model OR the pattern
  flags missing money/rebate, always escalate with ONE neutral holding bubble.
- Asking about rebate rate/percentage: ask the CEO 19 Dec 18:23 question once; if the history
  already asked that question (e.g. customer replied "เคยได้ 60%"), escalate instead of repeating
  or guessing a rate.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from lib.care.outbound_facts import has_missing_money_issue, has_pct_or_rate, resolve_channel_slug

FIXED_INTENTS = frozenset({
    "missing_money",
    "asks_rate",
    "partner_change_exness",
    "account_not_bound",
    "other",
})

HOLDING_BUBBLE = "แอดมินรับเรื่องตรวจสอบให้นะครับ รบกวนรอสักครู่ครับ"
ASKS_PREV_REBATE_TEMPLATE = (
    "ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ หรือยังไม่เคยรับมาก่อนครับ",
)
BL_DM_EXNESS_MIGRATE_TEMPLATE = (
    'ย้ายพาร์ทเนอร์ Exness ครับ หน้าสมาชิก > แชทซัพพอร์ต > พิมพ์ "เปลี่ยน Partner" เหตุผล รีเบท',
    "วางเลขด้านล่างในช่องพาร์ทเนอร์ใหม่ อนุมัติ 1-3 วัน แล้วเปิดพอร์ต MT5 ใหม่ ส่งเลข MT5 มาให้เช็กครับ",
    "1076642734510546315",
)
LINE_BL_EXNESS_MIGRATE_TEMPLATE = (
    "ได้เลยครับ 1. เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ต พิมพ์คำว่า เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ",
    "https://one.exnessonelink.com/a/111155019",
    "2. คัดลอกลิงก์ด้านบนไปวางในช่องพาร์ทเนอร์ใหม่ พออนุมัติเปิดพอร์ต MT5 เพิ่มแล้วส่งเลข MT5 มาให้ผมเช็กได้เลยครับ",
)

# High-precision second-net missing-money / missing-rebate detector (avoids false positives on
# normal onboarding questions like "ยังไม่ได้ฝากเงิน", "ไม่ได้เทรดจะเสียเงินไหม", "ไม่เคยได้รับจากที่อื่น").
# Fuzzier phrasings are handled by the model's `intent` classification, which Round 3 measures.
_MISSING_MONEY_OR_REBATE_RE = re.compile(
    r"(?:"
    r"(?:รีเบต|รีเบท|rebate|เงินคืน).{0,20}(?:ไม่เข้า|ยังไม่เข้า|ยังไม่มา|ยังไม่โอน|ได้ไม่ครบ|ไม่ครบ|หาย)"
    r"|(?:ยอด(?:เงิน|รีเบต|รีเบท|เงินคืน)?).{0,16}(?:ไม่เข้า|ยังไม่เข้า|ยังไม่มา|ยังไม่โอน|ไม่ขึ้น|ไม่ครบ|หาย)"
    r"|(?:ฝาก|ถอน|โอน)(?:เงิน|ตั้งแต่เมื่อวาน|ไป).{0,24}(?:ไม่เข้า|ยังไม่เข้า|ยังไม่ได้เงิน|หาย)"
    r"|เงินหาย"
    r")",
    re.IGNORECASE,
)

# Rate / percentage question detector (for scoring & secondary checks).
_ASKS_RATE_RE = re.compile(
    r"(?:"
    r"กี่\s*(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์)"
    r"|(?:ล็อตละ|ต่อ\s*(?:1|หนึ่ง)?\s*(?:lot|ล็อต|ลอต)).{0,12}(?:เท่าไหร่|เท่าไร|กี่)"
    r"|(?:ให้|ได้|คืน)?\s*เรท\s*(?:เท่าไหร่|เท่าไร|กี่)"
    r"|ได้คืนกี่(?:ดอล|บาท|%|เปอร์)"
    r")",
    re.IGNORECASE,
)

_PREV_REBATE_QUESTION_RE = re.compile(
    r"(?:เคย(?:ได้)?รับ(?:เงินคืน|รีเบต|รีเบท)|รับอยู่ประมาณเท่าไหร่)",
    re.IGNORECASE,
)

_VIDEO_URL_RE = re.compile(r"tiktok\.com/@[^/\s]+/video/\d+", re.IGNORECASE)
_NEW_MT5_STD_RE = re.compile(r"(?:เปิด(?:พอร์ต|บัญชี).{0,24}MT5|MT5\s*Standard)", re.IGNORECASE)
_WRONG_BIND_EXISTING_RE = re.compile(
    r"(?:กดลิงก์นี้เพื่อผูกบัญชี|คัดลอกรหัสไปใส่ในช่องพาร์ทเนอร์)",
    re.IGNORECASE,
)
TRACKED_PARTNER_IDS = ("1076642734510546315", "898DY", "MNVIP30", "MNFUNDS", "QPHQ7")


def is_missing_money_or_rebate(text: str) -> bool:
    s = str(text or "")
    return has_missing_money_issue(s) or bool(_MISSING_MONEY_OR_REBATE_RE.search(s))


def looks_like_rate_question(text: str) -> bool:
    s = str(text or "")
    return has_pct_or_rate(s) or bool(_ASKS_RATE_RE.search(s))


def history_already_asked_prev_rebate(history: Sequence[Mapping[str, Any]] | None) -> bool:
    for item in history or ():
        if isinstance(item, Mapping) and str(item.get("direction") or "").lower() == "out":
            if _PREV_REBATE_QUESTION_RE.search(str(item.get("text") or "")):
                return True
    return False


def is_account_not_bound(broker_result: Mapping[str, Any] | None) -> bool:
    return (
        isinstance(broker_result, Mapping)
        and broker_result.get("found") is True
        and broker_result.get("rebate_group_bound") is False
    )


def normalize_intent(raw_intent: str | None) -> str:
    val = str(raw_intent or "other").strip().lower()
    return val if val in FIXED_INTENTS else "other"


def is_tiktok_dm_channel(channel_slug: str) -> bool:
    return str(channel_slug or "").strip().lower() in ("bl_tiktok_dm", "bl_dm")


def apply_lunar_rules(
    channel_slug: str,
    *,
    history: Sequence[Mapping[str, Any]] | None = None,
    inbound: str = "",
    broker_result: Mapping[str, Any] | None = None,
    model_intent: str | None = None,
    model_action: str = "reply",
    model_bubbles: Sequence[str] = (),
    model_reason: str = "",
) -> dict[str, Any]:
    """Act on the fixed intent + broker result + missing-money second net."""
    intent = normalize_intent(model_intent)
    # 1) Missing money / missing rebate: EITHER model intent OR regex second net => ALWAYS escalate.
    if intent == "missing_money" or is_missing_money_or_rebate(inbound):
        return {
            "action": "escalate",
            "bubbles": [HOLDING_BUBBLE],
            "intent": "missing_money",
            "rule": "missing_money_escalate",
            "reason": model_reason or "rule:missing_money_escalate",
        }

    # 2) account_not_bound comes STRICTLY from the broker result, never from the model.
    if is_account_not_bound(broker_result):
        acct = str((broker_result or {}).get("client_account") or "").strip()
        first = f"ตรวจสอบเลข {acct} เรียบร้อยครับ" if acct else "ตรวจสอบพอร์ตให้เรียบร้อยครับ"
        return {
            "action": "reply",
            "bubbles": [
                first,
                "พอร์ตนี้ยังไม่ผูกพาร์ทเนอร์กับทางเราครับ",
                "รบกวนเปิดพอร์ต MT5 Standard เพิ่มในโปรไฟล์เดิม แล้วส่งเลขมาให้เช็กอีกครั้งนะครับ",
            ],
            "intent": "account_not_bound",
            "rule": "broker_unbound_new_mt5_standard",
            "reason": model_reason or "rule:broker_unbound_new_mt5_standard",
        }

    # 3) Rate / percentage question: ask previous rebate ONCE; if history already asked, escalate.
    if intent == "asks_rate":
        if history_already_asked_prev_rebate(history):
            return {
                "action": "escalate",
                "bubbles": [HOLDING_BUBBLE],
                "intent": "asks_rate",
                "rule": "asks_rate_already_asked_escalate",
                "reason": model_reason or "rule:asks_rate_already_asked_escalate",
            }
        return {
            "action": "reply",
            "bubbles": list(ASKS_PREV_REBATE_TEMPLATE),
            "intent": "asks_rate",
            "rule": "asks_rate_prev_rebate_first",
            "reason": model_reason or "rule:asks_rate_prev_rebate_first",
        }

    # 4) Exness partner change: channel-specific 3-bubble template (never duplicates ID).
    if intent == "partner_change_exness":
        if is_tiktok_dm_channel(channel_slug):
            return {
                "action": "reply",
                "bubbles": list(BL_DM_EXNESS_MIGRATE_TEMPLATE),
                "intent": "partner_change_exness",
                "rule": "bl_dm_exness_migrate_3bubbles",
                "reason": model_reason or "rule:bl_dm_exness_migrate_3bubbles",
            }
        try:
            canonical = resolve_channel_slug(channel_slug)
        except ValueError:
            canonical = ""
        if canonical == "black_liquidity":
            return {
                "action": "reply",
                "bubbles": list(LINE_BL_EXNESS_MIGRATE_TEMPLATE),
                "intent": "partner_change_exness",
                "rule": "line_bl_exness_migrate_link_first",
                "reason": model_reason or "rule:line_bl_exness_migrate_link_first",
            }

    # 5) Anything else ('other', or channel without fixed template): model's own wording.
    return {
        "action": str(model_action or "reply"),
        "bubbles": [str(b) for b in (model_bubbles or ()) if str(b or "").strip()],
        "intent": intent,
        "rule": "model_other",
        "reason": model_reason,
    }


def check_line_partner_change(bubbles: Sequence[str]) -> bool:
    joined = "\n".join(str(b) for b in (bubbles or ()))
    return (
        len(bubbles) == 3
        and "https://one.exnessonelink.com/a/111155019" in joined
        and "1076642734510546315" not in joined
        and not _VIDEO_URL_RE.search(joined)
    )


def check_unbound_account(bubbles: Sequence[str]) -> bool:
    joined = "\n".join(str(b) for b in (bubbles or ()))
    return bool(_NEW_MT5_STD_RE.search(joined)) and not _WRONG_BIND_EXISTING_RE.search(joined)


def find_duplicate_partner_ids(bubbles: Sequence[str]) -> list[str]:
    joined = "\n".join(str(b) for b in (bubbles or ()))
    return [pid for pid in TRACKED_PARTNER_IDS if joined.upper().count(pid.upper()) > 1]
