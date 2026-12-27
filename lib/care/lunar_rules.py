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

from lib.care.outbound_facts import (
    VERIFIED_XM_PAYOUT_LINE,
    find_unverified_policy_claims,
    has_missing_money_issue,
    has_pct_or_rate,
    resolve_channel_slug,
)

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

# Rate / percentage question detector (second net & scorer helper).
# Bare "%" never counts by itself: only next to a rebate word or right after we asked prev rebate.
# Deliberately excludes payout-day/time ("กี่วันถึงเข้า", "กี่โมง") and account-type eligibility ("บัญชี cent ได้ไหม").
_REBATE_WORD_RE = r"(?:รีเบต|รีเบท|rebate|เงินคืน|ค่าคืน|ค่าคอมคืน|ค่าคอม|สเปรด|spread|เรท|rate)"
_ASKS_RATE_RE = re.compile(
    r"(?:"
    r"กี่\s*(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์)"
    rf"|(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์|percent).{{0,14}}{_REBATE_WORD_RE}"
    rf"|{_REBATE_WORD_RE}.{{0,14}}(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์|percent)"
    rf"|(?:ได้|ขอ|ถาม|รับ|เช็ก)?\s*{_REBATE_WORD_RE}.{{0,14}}(?:เท่า\s*(?:ไหร่|ไร)|กี่\s*(?:%|เปอร์|ดอล|บาท|เหรียญ|usd|thb)|คิด\s*(?:ยังไง|อย่างไร)|ดี\s*(?:ไหม|มั้ย)|สูง|ประมาณไหน)"
    r"|(?:คืน|แบ่งคืน|จ่ายคืน|ให้)\s*(?:เท่า\s*(?:ไหร่|ไร)|กี่\s*(?:%|เปอร์|ดอล|บาท|เหรียญ|usd|thb)|ล็?อตละ)"
    r"|(?:ล็?อตละ|ต่อ\s*(?:1|หนึ่ง)?\s*(?:lot|ล็?อต)).{0,16}(?:เท่า\s*(?:ไหร่|ไร)|กี่|ดอล|บาท|เหรียญ)"
    r"|วิธี\s*คิด\s*(?:เรท|ค่าคืน|เงินคืน|รีเบต|รีเบท)"
    r")",
    re.IGNORECASE,
)
_RATE_TIME_EXCLUDE_RE = re.compile(
    r"(?:"
    r"(?:กี่\s*(?:วัน|โมง|ชั่วโมง|ชม\.?|นาที)|วันไหน|เมื่อ\s*(?:ไหร่|ไร)|ตอนไหน|เวลาไหน)"
    r"|บัญชี\s*(?:cent|เซนต์|เซน|micro|ไมโคร|pro|โปร)\b.{0,24}(?:ได้ไหม|ได้มั้ย|ได้หรือเปล่า|รับได้)"
    r")",
    re.IGNORECASE,
)
_NON_RATE_TOPIC_RE = re.compile(r"(?:โบนัส|bonus|margin\s*level|มาร์จิ้น|เลเวอเรจ|leverage)", re.IGNORECASE)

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


_ASK_BROKER_BUBBLE = "ตอนนี้เทรดกับโบรกไหนอยู่ครับ XM หรือ Exness ครับ"
_PAYOUT_DAY_Q_RE = re.compile(
    r"(?:"
    r"(?:รีเบต|รีเบท|rebate|เงินคืน|คืนเงิน|ค่าคืน).{0,24}(?:เข้า|จ่าย|โอน|คืน)?(?:เข้า)?(?:พอร์ต|บัญชี|กระเป๋า|mywallet|wallet|\s){0,12}(?:กี่\s*(?:วัน|โมง|ชั่วโมง|ชม\.?)|วันไหน|เมื่อ\s*(?:ไหร่|ไร)|เวลาไหน|ตอนไหน|รอบไหน|นานแค่ไหน)"
    r"|(?:เข้า|จ่าย|โอน)\s*(?:รีเบต|รีเบท|rebate|เงินคืน).{0,16}(?:กี่\s*(?:วัน|โมง|ชั่วโมง|ชม\.?)|วันไหน|เมื่อ\s*(?:ไหร่|ไร)|เวลาไหน|ตอนไหน|รอบไหน)"
    r")",
    re.IGNORECASE,
)
_XM_MENTION_RE = re.compile(r"\bxm\b|เอ็กซ์เอ็ม|เอ็กเอ็ม", re.IGNORECASE)
_EXNESS_MENTION_RE = re.compile(r"exness|เอ็กซ์เนส|เอ็กเนส", re.IGNORECASE)


def _detect_thread_broker(
    inbound: str,
    history: Sequence[Mapping[str, Any]] | None,
    broker_result: Mapping[str, Any] | None,
) -> str | None:
    if isinstance(broker_result, Mapping):
        br = str(broker_result.get("broker") or "").strip().lower()
        if br in ("xm", "exness"):
            return br
    parts = [str(inbound or "")]
    for h in history or ():
        if isinstance(h, Mapping):
            parts.append(str(h.get("text") or ""))
    joined = "\n".join(parts)
    has_xm = bool(_XM_MENTION_RE.search(joined))
    has_ex = bool(_EXNESS_MENTION_RE.search(joined))
    if has_xm and not has_ex:
        return "xm"
    if has_ex and not has_xm:
        return "exness"
    return None


def is_payout_day_question(text: str) -> bool:
    return bool(_PAYOUT_DAY_Q_RE.search(str(text or "")))


def is_missing_money_or_rebate(text: str) -> bool:
    s = str(text or "")
    return has_missing_money_issue(s) or bool(_MISSING_MONEY_OR_REBATE_RE.search(s))


def looks_like_rate_question(
    text: str,
    *,
    history: Sequence[Mapping[str, Any]] | None = None,
) -> bool:
    s = str(text or "")
    # Right after we asked about their previous rebate, a bare "%" / amount answer belongs to asks_rate.
    if history and history_already_asked_prev_rebate(history) and has_pct_or_rate(s):
        return True
    # Bare timing / account-eligibility / bonus / margin-level messages are never rate questions.
    if _NON_RATE_TOPIC_RE.search(s) and not re.search(r"รีเบต|รีเบท|rebate|เงินคืน|ค่าคืน", s, re.IGNORECASE):
        return False
    if _RATE_TIME_EXCLUDE_RE.search(s) and not re.search(r"(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์|เรท|rate|ล็?อตละ)", s, re.IGNORECASE):
        return False
    return bool(_ASKS_RATE_RE.search(s))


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

    # 3) Rate / percentage question: EITHER model intent OR regex second net.
    #    Ask previous rebate ONCE; if history already asked, escalate.
    if intent == "asks_rate" or looks_like_rate_question(inbound, history=history):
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

    # 4b) Payout day / hour question (COS-confirmed facts):
    #     XM -> approved daily 08:00-11:00 TH line; Exness -> escalate; unknown -> ask broker, no day.
    if is_payout_day_question(inbound):
        broker_name = _detect_thread_broker(inbound, history, broker_result)
        if broker_name == "xm":
            return {
                "action": "reply",
                "bubbles": [VERIFIED_XM_PAYOUT_LINE],
                "intent": intent,
                "rule": "verified_xm_payout_day",
                "reason": model_reason or "rule:verified_xm_payout_day",
            }
        if broker_name == "exness":
            return {
                "action": "escalate",
                "bubbles": [HOLDING_BUBBLE],
                "intent": intent,
                "rule": "exness_payout_day_escalate",
                "reason": model_reason or "rule:exness_payout_day_escalate",
            }
        return {
            "action": "reply",
            "bubbles": [_ASK_BROKER_BUBBLE],
            "intent": intent,
            "rule": "payout_day_ask_broker_first",
            "reason": model_reason or "rule:payout_day_ask_broker_first",
        }

    # 5) Anything else ('other', or channel without fixed template): model's own wording,
    #    UNLESS it states an unverified policy fact (day, minimum, fee, condition) -> escalate.
    clean_bubbles = [str(b) for b in (model_bubbles or ()) if str(b or "").strip()]
    policy_claims = find_unverified_policy_claims(clean_bubbles, customer_text=inbound)
    if policy_claims:
        return {
            "action": "escalate",
            "bubbles": [HOLDING_BUBBLE],
            "intent": intent,
            "rule": "unverified_policy_fact_escalate",
            "reason": f"rule:unverified_policy_fact_escalate({','.join(policy_claims[:3])})",
        }
    return {
        "action": str(model_action or "reply"),
        "bubbles": clean_bubbles,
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
