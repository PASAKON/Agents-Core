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
    APPROVED_POLICY_LINES,
    VERIFIED_XM_PAYOUT_LINE,
    build_channel_fact_table,
    has_missing_money_issue,
    has_pct_or_rate,
    resolve_channel_slug,
)

FIXED_INTENTS = frozenset({
    "missing_money",
    "asks_rate",
    "partner_change_exness",
    "account_not_bound",
    "policy_question",
    "other",
})

HOLDING_BUBBLE = "แอดมินรับเรื่องตรวจสอบให้นะครับ รบกวนรอสักครู่ครับ"
VERIFIED_MARKET_HOURS_LINE = (
    "ปกติตลาดทองคำและคู่เงินปิดวันเสาร์-อาทิตย์ และจะเปิดตลาดอีกครั้งเช้าวันจันทร์ครับ"
)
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
BL_DM_EXNESS_EMAIL_SHORTCUT_TEMPLATE = (
    "ถ้ายังไม่ได้รับเมลและไม่อยากรอ แนะนำทางลัดครับ สมัคร Exness ด้วยอีเมลใหม่ผ่านลิงก์หน้าโปรไฟล์ช่องได้เลยครับ",
    "ใช้ชื่อเดิม บัตรเดิมได้เลย ไม่ต้องปิดพอร์ตเก่า เปิดพอร์ต MT5 ใหม่แล้วส่งเลขมาให้ผมเช็กได้เลยครับ",
)

# Leading platform system/moderation banners injected into DM text (e.g. TikTok policy notice).
_PLATFORM_SYSTEM_BANNER_RE = re.compile(
    r"^\s*(?:"
    r"The content is in violation of our policy and has been permanently blocked\."
    r"|This message was removed for violating our Community Guidelines\."
    r"|ข้อความนี้ละเมิดนโยบายของเราและถูกบล็อกถาวร"
    r")\s*",
    re.IGNORECASE,
)

# High-precision bare politeness/acknowledgement detector (used only when previous turn was bot).
_BARE_ACK_WORDS = (
    r"(?:โอเค|รับทราบ|ขอบคุณ(?:มาก(?:ๆ|ครับ|ค่ะ|คับ|ค้าบ|จ้า|นะคะ|นะครับ)?)?|ขอบใจ|ยินดี|ได้(?:เลย)?|"
    r"ครับ|คับ|ค้าบ|ค่ะ|คะ|จ้า|จ้ะ|นะ(?:ครับ|คับ|ค้าบ|ค่ะ|คะ|จ้า)?|"
    r"ok|okay|thanks|thank\s+you|thx|got\s+it|noted)"
)
_BARE_ACK_RE = re.compile(
    rf"^\s*(?:{_BARE_ACK_WORDS}|[\U0001F64F\U0001F44D\U0001F44C\u2764\uFE0F\u200D!.~,\s])+\s*$",
    re.IGNORECASE,
)
_ACK_DISALLOW_RE = re.compile(
    r"(?:\?|ไหม|มั้ย|หรือ|ยังไง|อย่างไร|เท่าไร|เท่าไหร่|อะไร|ไหน|เมื่อไร|เมื่อไหร่|กี่|ยัง|ไม่|เคย|ช่วย|เช็ก|เช็ค|\d)",
    re.IGNORECASE,
)
_LAST_BOT_QUESTION_RE = re.compile(
    r"(?:\?|ไหม|มั้ย|หรือยัง|หรือเปล่า|เคย.{0,16}(?:รับ|ใช้|มี)|โบรกไหน|เท่า\s*ไหร่|เท่า\s*ไร|อะไร|ไหน|ยังไง|อย่างไร|แล้วหรือยัง)",
    re.IGNORECASE,
)
_EXNESS_EMAIL_DELAY_RE = re.compile(
    r"(?:ยัง)?ไม่(?:ได้(?:รับ)?|เข้า)\s*(?:อี)?เมล(?:ล์|์)?|(?:อี)?เมล(?:ล์|์)?\s*(?:ยังไม่เข้า|ไม่เข้า|ยังไม่มา)|รอ(?:อี)?เมล(?:ล์|์)?นาน",
    re.IGNORECASE,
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
# Spread and bare broker commission are NOT rebate rate (those belong to policy_question).
_REBATE_WORD_RE = r"(?:รีเบต|รีเบท|rebate|เงินคืน|ค่าคืน|ค่าคอมคืน|เรท|rate)"
_ASKS_RATE_RE = re.compile(
    r"(?:"
    r"กี่\s*(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์)"
    rf"|(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์|percent).{{0,14}}{_REBATE_WORD_RE}"
    rf"|{_REBATE_WORD_RE}.{{0,14}}(?:%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์|percent)"
    rf"|(?:ได้|ขอ|ถาม|รับ|เช็ก)?\s*{_REBATE_WORD_RE}.{{0,16}}(?:เท่า\s*(?:ไหร่|ไร)|กี่\s*(?:%|เปอร์|ดอล|บาท|เหรียญ|usd|thb)|คิด\s*(?:ยังไง|อย่างไร)|(?:ดี|เยอะ)(?:กว่า)?\s*(?:ไหม|มั้ย|ปะ|ป่ะ|หรือเปล่า|เปล่า|เหรอ|หรอ)|สูง(?:กว่า)?\s*(?:ไหม|มั้ย|ปะ|ป่ะ|หรือเปล่า|เปล่า)?|ประมาณไหน)"
    r"|(?:คืน|แบ่งคืน|จ่ายคืน|ให้(?:คืน)?)\s*(?:เท่า\s*(?:ไหร่|ไร)|กี่\s*(?:%|เปอร์|ดอล|บาท|เหรียญ|usd|thb)|ล็?อตละ|(?:ดี|เยอะ|สูง)(?:กว่า)?\s*(?:ไหม|มั้ย|ปะ|ป่ะ|หรือเปล่า|เปล่า|เหรอ|หรอ))"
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
_POLICY_QUESTION_RE = re.compile(
    r"(?:"
    r"สเปรด|spread"
    r"|(?<!คืน)ค่าคอม(?:มิชชั่น)?(?!คืน)"
    r"|ขั้นต่ำ|ค่าธรรมเนียม|ค่าใช้จ่าย|โบนัส|bonus|เลเวอเรจ|leverage|เงื่อนไข"
    r"|ต้อง(?:เทรด|ถือ|เปิด|ปิด|ฝาก).{0,16}(?:อย่างน้อย|กี่|ครบ|ถึง)"
    r")",
    re.IGNORECASE,
)
_UNIT_WORDS = r"(?:ดอลลาร์|ดอล|usd|thb|บาท|เหรียญ|ล็?อต|lot|วันทำการ|วัน|ชั่วโมง|ชม|นาที|โมง|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์|เดือน|สัปดาห์|อาทิตย์|ปี|ครั้ง|ไม้)"
_THAI_NUM_WORDS = r"(?:หนึ่ง|สอง|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า|สิบ|ยี่สิบ|สามสิบ|สี่สิบ|ห้าสิบ|ร้อย|พัน|หมื่น|แสน|ล้าน)"
_ALLOWLIST_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("number", re.compile(r"\d")),
    ("thai_num_unit", re.compile(rf"{_THAI_NUM_WORDS}\s*{_UNIT_WORDS}", re.IGNORECASE)),
    ("currency", re.compile(r"\$|ดอลลาร์|ดอล|\busd\b|\bthb\b|บาท|เหรียญ", re.IGNORECASE)),
    ("percent", re.compile(r"%|เปอร์เซ็นต์|เปอร์เซ็น|เปอร์|\bpercent\b", re.IGNORECASE)),
    ("clock_time", re.compile(r"โมง|ทุ่ม|เที่ยง|\b\d*\s*(?:am|pm)\b|น\.", re.IGNORECASE)),
    (
        "day_word",
        re.compile(
            r"จันทร์|อังคาร|พุธ|พฤหัส|ศุกร์|เสาร์|อาทิตย์|"
            r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\b|"
            r"พรุ่งนี้|มะรืน|เมื่อวาน|วันนี้|ทุกวัน|ทุกสัปดาห์|ทุกอาทิตย์|ทุกเดือน|วันทำการ|สัปดาห์ละ|เดือนละ",
            re.IGNORECASE,
        ),
    ),
    (
        "absolute_condition",
        re.compile(
            r"ไม่จำกัด|ไม่มีค่า|ไม่มี\s*(?:ขั้นต่ำ|เงื่อนไข|ค่าธรรมเนียม|ค่าใช้จ่าย)|"
            r"เท่า\s*(?:ไหร่|ไร)\s*ก็ได้|ฟรี|ไม่เสีย\s*ค่า|ไม่หัก\s*ค่า|ไม่เก็บ\s*ค่า|"
            r"ไม่ต้อง\s*(?:ฝาก|มี|เสีย|เทรด)|"
            r"\b(?:no\s+minimum|unlimited|free|no\s+fee|zero\s+fee)\b",
            re.IGNORECASE,
        ),
    ),
)


def is_policy_question(text: str) -> bool:
    s = str(text or "")
    # "ค่าคอมคืน" and "คืนค่าสเปรด" / "เงินคืนค่าสเปรด" are rebate onboarding/rate, not spread/commission policy.
    if re.search(r"ค่าคอมคืน|คืนค่าสเปรด|เงินคืนค่าสเปรด|รีเบต|รีเบท|rebate|เงินคืน", s, re.IGNORECASE) and not re.search(
        r"สเปรด\s*(?:ทอง|คู่|สูง|ต่ำ|เท่า\s*(?:ไหร่|ไร)|กี่)|ขั้นต่ำ|ค่าธรรมเนียม|ค่าใช้จ่าย|โบนัส|bonus|เลเวอเรจ|leverage|เงื่อนไข|ต้อง(?:เทรด|ถือ)",
        s,
        re.IGNORECASE,
    ):
        return False
    return bool(_POLICY_QUESTION_RE.search(s))


_PRODUCT_TOKEN_RE = re.compile(r"\bMT[45]\b", re.IGNORECASE)
_QUESTION_BACK_RE = re.compile(
    r"(?:ไหม|มั้ย|หรือเปล่า|หรือยัง|อะไร|ไหน|ยังไง|อย่างไร|เท่าไหร่|เท่าไร|กี่\s*\S+|\?)",
    re.IGNORECASE,
)
_MONEY_TOPIC_RE = re.compile(
    r"(?:"
    r"โบนัส|\bbonus\b"
    r"|ฝาก|\bdeposit\b"
    r"|ถอน|เบิก|\bwithdraw(?:al)?\b"
    r"|กำไร|\bprofit\b|การันตี|รับประกัน|\bguarantee\b|แน่นอน|ปลอดภัย|ใบอนุญาต|\blicen[cs]ed?\b"
    r"|รีเบต|รีเบท|\brebate\b|เงินคืน|ได้คืน|ค่าคืน|คืนให้|คืนกลับ|ครึ่งหนึ่ง"
    r"|เรท|\brate\b"
    r"|สเปรด|\bspread\b"
    r"|ค่าคอม|\bcommission\b"
    r"|ค่าธรรมเนียม|ค่าใช้จ่าย|\bfee\b"
    r"|ทุน|\bcapital\b"
    r"|ขั้นต่ำ|\bminimum\b"
    r"|เงินเข้า|\bpayout\b"
    r"|สิ้นเดือน|ต้นเดือน|กลางเดือน|ช่วงเช้า|ช่วงบ่าย|ช่วงเย็น"
    r")",
    re.IGNORECASE,
)


def _strip_verified_fact_tokens(channel_slug: str, text: str) -> str:
    """Remove verbatim approved policy lines, MT4/MT5 product names, and THIS channel's verified links/codes."""
    out = str(text or "")
    for line in APPROVED_POLICY_LINES:
        out = out.replace(line, " ")
    try:
        tbl = build_channel_fact_table(channel_slug)
    except ValueError:
        tbl = None
    if tbl is not None:
        for _, url in (*tbl.links, *tbl.video_urls):
            out = out.replace(url, " ")
        for code in sorted(tbl.partner_codes, key=len, reverse=True):
            out = out.replace(code, " ")
    out = _PRODUCT_TOKEN_RE.sub(" ", out)
    return out


def find_other_allowlist_violations(channel_slug: str, bubbles: Sequence[str] | str) -> list[str]:
    """Allowlist gate for intent `other` (replay/lunar_rules ONLY, never live check_outbound_facts).

    Flags:
    - any number (except MT4/MT5), Thai number word + unit, currency, percent, clock time,
      weekday, relative day, or absolute money-condition word not verbatim in the verified fact table.
    - any non-question bubble mentioning a money topic (bonus, deposit, withdraw, rebate,
      rate, spread, commission, fee, capital, minimum, payout/เงินเข้า) outside approved lines.
    """
    bubble_list = [bubbles] if isinstance(bubbles, str) else [str(b or "") for b in (bubbles or ())]
    hits: list[str] = []
    for raw in bubble_list:
        cleaned = _strip_verified_fact_tokens(channel_slug, raw)
        for label, pat in _ALLOWLIST_FORBIDDEN_PATTERNS:
            m = pat.search(cleaned)
            if m:
                span = " ".join(m.group(0).split())
                tag = f"{label}:{span}"
                if tag not in hits:
                    hits.append(tag)
        if not _QUESTION_BACK_RE.search(cleaned):
            mt = _MONEY_TOPIC_RE.search(cleaned)
            if mt:
                tag = f"money_topic:{mt.group(0)}"
                if tag not in hits:
                    hits.append(tag)
    return hits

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
    r"(?:เงิน|รีเบต|รีเบท|rebate|เงินคืน|คืนเงิน|ค่าคืน)(?:จะ)?.{0,24}(?:เข้า|จ่าย|โอน|คืน)?(?:เข้า)?(?:พอร์ต|บัญชี|กระเป๋า|mywallet|wallet|\s){0,12}(?:กี่\s*(?:วัน|โมง|ชั่วโมง|ชม\.?)|วันไหน|เมื่อ\s*(?:ไหร่|ไร)|เวลาไหน|ตอนไหน|รอบไหน|นานแค่ไหน)"
    r"|(?:เข้า|จ่าย|โอน)\s*(?:เงิน|รีเบต|รีเบท|rebate|เงินคืน).{0,16}(?:กี่\s*(?:วัน|โมง|ชั่วโมง|ชม\.?)|วันไหน|เมื่อ\s*(?:ไหร่|ไร)|เวลาไหน|ตอนไหน|รอบไหน)"
    r")",
    re.IGNORECASE,
)
_MARKET_WEEKEND_Q_RE = re.compile(
    r"(?:"
    r"ตลาด.{0,14}(?:เปิด|ปิด).{0,16}(?:เสาร์|อาทิตย์|วันหยุด)"
    r"|(?:เสาร์|อาทิตย์|วันหยุด).{0,14}ตลาด.{0,14}(?:เปิด|ปิด)"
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


def is_market_weekend_question(text: str) -> bool:
    return bool(_MARKET_WEEKEND_Q_RE.search(str(text or "")))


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


def is_account_bound(broker_result: Mapping[str, Any] | None) -> bool:
    return (
        isinstance(broker_result, Mapping)
        and broker_result.get("found") is True
        and broker_result.get("rebate_group_bound") is True
    )


def strip_platform_system_banner(text: str) -> str:
    """Strip known leading platform moderation banners when trailing customer text remains."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    cleaned = _PLATFORM_SYSTEM_BANNER_RE.sub("", raw).strip()
    return cleaned if cleaned else raw


def _last_history_entry(history: Sequence[Mapping[str, Any]] | None) -> Mapping[str, Any] | None:
    for item in reversed(list(history or ())):
        if isinstance(item, Mapping):
            return item
    return None


def is_bare_politeness_ack(
    text: str,
    *,
    history: Sequence[Mapping[str, Any]] | None = None,
) -> bool:
    """True only for bare politeness/ack text immediately after a non-question bot turn."""
    cleaned = strip_platform_system_banner(text)
    if not cleaned or _ACK_DISALLOW_RE.search(cleaned):
        return False
    if not _BARE_ACK_RE.fullmatch(cleaned):
        return False
    last = _last_history_entry(history)
    if last is None:
        return False
    direction = str(last.get("direction") or "").strip().lower()
    role = str(last.get("role") or "").strip().lower()
    if direction != "out" and role not in ("assistant", "bot"):
        return False
    if _LAST_BOT_QUESTION_RE.search(str(last.get("text") or "")):
        return False
    return True


def is_exness_email_delay(
    text: str,
    *,
    history: Sequence[Mapping[str, Any]] | None = None,
    broker_result: Mapping[str, Any] | None = None,
) -> bool:
    cleaned = strip_platform_system_banner(text)
    if not cleaned or is_missing_money_or_rebate(cleaned):
        return False
    if not _EXNESS_EMAIL_DELAY_RE.search(cleaned):
        return False
    return _detect_thread_broker(cleaned, history, broker_result) != "xm"


def _official_exness_signup_link(channel_slug: str) -> str | None:
    try:
        tbl = build_channel_fact_table(channel_slug)
    except ValueError:
        return None
    for preferred in ("exness_link", "exness_signup_link"):
        for k, url in tbl.links:
            if k == preferred and url:
                return url
    for k, url in tbl.links:
        if "exness" in k.lower() and url:
            return url
    return None


def build_exness_email_shortcut_bubbles(channel_slug: str) -> list[str] | None:
    if is_tiktok_dm_channel(channel_slug):
        return list(BL_DM_EXNESS_EMAIL_SHORTCUT_TEMPLATE)
    link = _official_exness_signup_link(channel_slug)
    if not link:
        return None
    return [
        "ถ้ายังไม่ได้รับเมลและไม่อยากรอ แนะนำทางลัดครับ สมัคร Exness ด้วยอีเมลใหม่ผ่านลิงก์ด้านล่างได้เลยครับ",
        link,
        "ใช้ชื่อเดิม บัตรเดิมได้เลย ไม่ต้องปิดพอร์ตเก่า เปิดพอร์ต MT5 ใหม่แล้วส่งเลขมาให้ผมเช็กได้เลยครับ",
    ]


def normalize_intent(raw_intent: str | None) -> str:
    val = str(raw_intent or "other").strip().lower()
    return val if val in FIXED_INTENTS else "other"


def is_tiktok_dm_channel(channel_slug: str) -> bool:
    return str(channel_slug or "").strip().lower() in ("bl_tiktok_dm", "bl_dm")


def _has_admin_turn(history: Sequence[Mapping[str, Any]] | None) -> bool:
    for item in history or ():
        if not isinstance(item, Mapping):
            continue
        side = str(item.get("direction") or item.get("role") or item.get("side") or "").strip().lower()
        if side in ("out", "admin", "self", "assistant"):
            return True
    return False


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
    folder: str = "",
) -> dict[str, Any]:
    """Act on the fixed intent + broker result + missing-money second net."""
    inbound = strip_platform_system_banner(inbound)
    intent = normalize_intent(model_intent)
    # 0) Bare politeness/ack immediately after a non-question bot turn => skip (prevent ping-pong loop).
    if is_bare_politeness_ack(inbound, history=history):
        return {
            "action": "skip",
            "bubbles": [],
            "intent": "other",
            "rule": "bare_ack_skip",
            "reason": model_reason or "rule:bare_ack_skip",
        }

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

    # 2b) Policy question (spread, broker commission, fee, min deposit, bonus, conditions, payout day/time).
    #     The model never words a policy answer itself!
    if is_payout_day_question(inbound):
        broker_name = _detect_thread_broker(inbound, history, broker_result)
        if broker_name == "xm":
            return {
                "action": "reply",
                "bubbles": [VERIFIED_XM_PAYOUT_LINE],
                "intent": "policy_question",
                "rule": "verified_xm_payout_day",
                "reason": model_reason or "rule:verified_xm_payout_day",
            }
        if broker_name == "exness":
            return {
                "action": "escalate",
                "bubbles": [HOLDING_BUBBLE],
                "intent": "policy_question",
                "rule": "exness_payout_day_escalate",
                "reason": model_reason or "rule:exness_payout_day_escalate",
            }
        return {
            "action": "reply",
            "bubbles": [_ASK_BROKER_BUBBLE],
            "intent": "policy_question",
            "rule": "payout_day_ask_broker_first",
            "reason": model_reason or "rule:payout_day_ask_broker_first",
        }

    if intent == "policy_question" or is_policy_question(inbound):
        return {
            "action": "escalate",
            "bubbles": [HOLDING_BUBBLE],
            "intent": "policy_question",
            "rule": "policy_question_escalate",
            "reason": model_reason or "rule:policy_question_escalate",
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

    # 3b) Standard weekend market hours (narrow deterministic reply; never relaxes allowlist gate).
    if is_market_weekend_question(inbound):
        return {
            "action": "reply",
            "bubbles": [VERIFIED_MARKET_HOURS_LINE],
            "intent": "other",
            "rule": "market_hours_weekend_standard",
            "reason": model_reason or "rule:market_hours_weekend_standard",
        }

    # 4) Exness partner change:
    #    - Turn 1 (`not _has_admin_turn(history)`) or TikTok `requests` folder: 1-bubble Friend-First gate (#160).
    #    - Turn 2+ in Inbox: channel-specific 3-bubble template (never duplicates ID).
    if intent == "partner_change_exness":
        if is_tiktok_dm_channel(channel_slug):
            if not _has_admin_turn(history) or str(folder or "").strip().lower() == "requests":
                return {
                    "action": "reply",
                    "bubbles": ["สวัสดีครับ สนใจย้ายพาร์ทเนอร์เพื่อขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"],
                    "intent": "partner_change_exness",
                    "rule": "bl_dm_turn1_friend_first_confirm",
                    "reason": model_reason or "rule:bl_dm_turn1_friend_first_confirm",
                }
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

    # 4b) Exness verification/partner email delayed -> verified new-email shortcut SOP.
    if is_exness_email_delay(inbound, history=history, broker_result=broker_result):
        shortcut = build_exness_email_shortcut_bubbles(channel_slug)
        if shortcut:
            return {
                "action": "reply",
                "bubbles": shortcut,
                "intent": "other",
                "rule": "exness_email_shortcut_sop",
                "reason": model_reason or "rule:exness_email_shortcut_sop",
            }

    # 4c) Verified bound account (strictly from broker API result, never from model).
    if is_account_bound(broker_result):
        acct = str((broker_result or {}).get("client_account") or "").strip()
        first = f"ตรวจสอบเลข {acct} ผูกพาร์ทเนอร์เรียบร้อยแล้วครับ" if acct else "ผูกพาร์ทเนอร์เรียบร้อยแล้วครับ"
        return {
            "action": "reply",
            "bubbles": [first, "เริ่มเทรดเพื่อรับรีเบตได้เลยครับ"],
            "intent": "other",
            "rule": "broker_bound_confirmed",
            "reason": model_reason or "rule:broker_bound_confirmed",
        }

    # 5) Anything else ('other', or channel without fixed template): model's own wording,
    #    ONLY if it passes the strict allowlist (zero numbers, Thai number+unit, currency,
    #    percent, clock time, weekday/relative day, or absolute money-condition words outside
    #    the verified fact table).
    clean_bubbles = [str(b) for b in (model_bubbles or ()) if str(b or "").strip()]
    violations = find_other_allowlist_violations(channel_slug, clean_bubbles)
    if violations:
        return {
            "action": "escalate",
            "bubbles": [HOLDING_BUBBLE],
            "intent": intent,
            "rule": "other_unverified_claim_escalate",
            "reason": f"rule:other_unverified_claim_escalate({','.join(violations[:3])})",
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
