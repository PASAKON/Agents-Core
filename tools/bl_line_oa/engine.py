"""BLACK LIQUIDITY LINE OA (@484hmkqs) multi-turn LuNar reply & brand-isolation engine.

Unlike TikTok DM (which blocks clickable domains), LINE OA allows clickable official
BLACK LIQUIDITY affiliate URLs (`CXO_Knowledge_ChannelPartnerLinks` §1B) while enforcing:
1. 100% BLACK LIQUIDITY brand isolation: ZERO mention of `MoonieX`, `@mooniex`, `น้องมูน`,
   `MNVIP30`, `MNFUNDS`, `QPHQ7`, `MYPASAKON`, or Golf Pasakon.
2. 1-3 short bubbles max per turn (`<= 3` bubbles, each `<= 400` chars), `<= 1` question
   total per turn, zero emojis, zero banned AI glyphs, zero `%` or currency/per-lot amounts.
3. Zero-guessing rule: any media/image attachment, MT4/MT5 account verification request,
   back-pay/missing-rebate inquiry, or untaught/ambiguous question returns `action='needs_human'`
   for deduplicated auto-escalation to COS (`project_head-164a50c1`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Mapping, Sequence

from tools.bl_dm.lunar import (
    ADMIN_ASKED_EXPERIENCE_RE,
    ADMIN_ASKED_EXNESS_PREF_RE,
    ADMIN_ASKED_HAS_ACCOUNT_RE,
    ADMIN_ASKED_OLD_PARTNER_REBATE_RE,
    ADMIN_ASKED_REBATE_HISTORY_RE,
    B2B_SALES_RE,
    BANNED_SOCIAL_GLYPHS,
    BARE_ACK_RE,
    BROKER_PLATFORM_PATTERNS,
    EA_RE,
    EMOJI_RE,
    EXPLICIT_HUMAN_RE,
    EXNESS_LOGIN_FORM_BUBBLES,
    EXNESS_MIGRATE_PREF_RE,
    EXNESS_NEW_PREF_RE,
    EXNESS_RE,
    EXPLICIT_LINK_REQUEST_OR_BROKEN_BIO_RE,
    FOREIGN_SCRIPT_RE,
    GOLD_SYMBOL_QUESTION_RE,
    HAS_ACCOUNT_EXPLICIT_RE,
    HAS_REBATE_HISTORY_EXPLICIT_RE,
    HUMAN_REQUEST_RE,
    KNOWN_NON_ACCOUNT_NUMBERS,
    MIGRATION_FAILED_RE,
    MT5_ID_RE,
    NO_ACCOUNT_EXPLICIT_RE,
    NO_REBATE_HISTORY_EXPLICIT_RE,
    OLD_PARTNER_NO_OR_PROCEED_MIGRATE_RE,
    OPEN_ACCOUNT_RE,
    OPEN_ORDERS_OBJECTION_RE,
    OTHER_BROKER_RE,
    PARTNER_CHANGE_IMPACT_QUESTION_RE,
    PAST_TRADES_BEFORE_PARTNER_RE,
    PAYOUT_CHANNEL_QUESTION_RE,
    PEER_QUESTION_RE,
    QUESTION_CLAUSE_RE,
    REBATE_RE,
    SELF_ID_RE,
    SHORT_NO_RE,
    SHORT_YES_RE,
    SPONSOR_INQUIRY_RE,
    SPONSOR_OR_HUMAN_RE,
    THANKS_CLOSURE_RE,
    UNTAUGHT_SPECIFIC_QUESTION_RE,
    VIP_RE,
    XM_RE,
    asks_exness_login_form,
    count_questions,
    exness_kb_applies,
    extract_supported_mt5_ids,
    is_about_own_team,
    is_money_missing,
    plan_sponsor_intake,
)

# Authoritative BLACK LIQUIDITY campaign URLs & codes (`CXO_Knowledge_ChannelPartnerLinks` §1B)
DEFAULT_BL_XM_CODE = "898DY"
DEFAULT_BL_XM_SIGNUP_URL = "https://clicks.pipaffiliates.com/c?c=1371560&l=th&p=1"
DEFAULT_BL_EXNESS_SIGNUP_URL = "https://one.exnessonelink.com/a/111155019/?campaign=45776"
DEFAULT_BL_EXNESS_PARTNER_URL = "https://one.exnessonelink.com/a/111155019"
DEFAULT_BL_EXNESS_PARTNER_ID = "1076642734510546315"
DEFAULT_BL_BIO_URL = "https://mooniex.com/c/@blackliquidity"
DEFAULT_BL_OPENCHAT_URL = "https://line.me/ti/g2/e_hX5E5ABIEvvEUbfrtxneiuyajxVTC_E1p9Ww"
DEFAULT_BL_XM_EXISTING_VIDEO_URL = "https://www.tiktok.com/@black_liquidity/video/7720336115638652181"
DEFAULT_BL_XM_PAYOUT_VIDEO_URL = "https://www.tiktok.com/@black_liquidity/video/7720301193716616468"

MAX_LINE_BUBBLES = 4
MAX_BUBBLE_CHARS = 400

# Hard brand-isolation blocklist: NEVER leak MoonieX, MYPASAKON, or cross-channel IB codes on BL LINE OA!
FORBIDDEN_BRAND_LEAK_RE = re.compile(
    r"(?:mooniex|@587kfqpt|587kfqpt|น้องมูน|mnvip30|mnfunds|qphq7|1371559|111153708|"
    r"campaign=45775|mypasakon|pasakon|คุณกอล์ฟ|พี่กอล์ฟ|เปียว)",
    re.IGNORECASE,
)

FORBIDDEN_PCT_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|เปอร์เซ็นต์)")
FORBIDDEN_MONEY_RE = re.compile(
    r"(?:\$\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*\$|(?<!\w)\d[\d,]*(?:\.\d+)?\s*(?:บาท|ดอลลาร์|เหรียญ|(?:usd|thb)\b)|(?<!\w)\d+(?:\.\d+)?\s*/\s*lot\b)",
    re.IGNORECASE,
)

# The automated care reply path sends text only (images are enqueued only by trusted operator CLI).
# Reject outbound promises to send a picture/screenshot/review image so no customer is left waiting.
IMAGE_PROMISE_RE = re.compile(
    r"(?:(?:เดี๋ยว|จะ|ขอ)\s*(?:ผม|แอดมิน|เรา|ทางเรา|ทางทีม|ทีมงาน|น้องมูน)?\s*(?:ส่ง|แนบ|แคป)\s*"
    r"(?:รูป|ภาพ|สกรีนช็อต|screenshot|รีวิว)[^\n]{0,20}(?:ให้ดู|ให้ชม|ให้ครับ|ให้ค่ะ|ให้นะ|ด้านล่าง|ข้างล่าง)"
    r"|(?:ผม|แอดมิน|เรา|ทางเรา|ทางทีม|ทีมงาน|น้องมูน)\s*(?:จะ|ขอ)?\s*(?:ส่ง|แนบ|แคป)\s*"
    r"(?:รูป|ภาพ|สกรีนช็อต|screenshot|รีวิว)[^\n]{0,20}(?:ให้ดู|ให้ชม|ให้ครับ|ให้ค่ะ|ให้นะ|ด้านล่าง|ข้างล่าง)"
    r"|(?:ส่ง|แนบ)\s*(?:รูป|ภาพ)\s*(?:รีวิว|ตัวอย่าง|ขั้นตอน|ประกอบ)\s*(?:ให้ดู|ให้ชม|ด้านล่าง|ข้างล่าง)"
    r"|(?<!มา)(?:ส่ง|แนบ)\s*(?:รูป|ภาพ)\s*(?:ให้ดู|ให้ชม)"
    r"|แคป\s*(?:รูป|ภาพ|หน้าจอ|จอ)\s*(?:รีวิว|ตัวอย่าง|ขั้นตอน)?\s*ให้ดู"
    r"|(?:รูป|ภาพ)\s*(?:รีวิว|ตัวอย่าง|ขั้นตอน)\s*(?:ด้านล่าง|ข้างล่าง|ตามนี้)"
    r"|\b(?:i(?:'ll|\s+will)|we(?:'ll|\s+will)|let\s+me)\s+(?:send|share|attach)\s+(?:you\s+)?(?:a|an|the|some)?\s*(?:review\s+)?(?:image|picture|photo|screenshot)\b)",
    re.IGNORECASE,
)


def promises_image_send(text: str) -> bool:
    return bool(IMAGE_PROMISE_RE.search(text or ""))

BACKPAY_OR_MISSING_REBATE_RE = re.compile(
    r"(?:(?:รีเบต|รีเบท|เงินคืน)ไม่เข้า|ยอด(?:รีเบต|รีเบท|เงินคืน)ไม่เข้า|"
    r"เช็คย้อนหลัง|เช็กย้อนหลัง|ขอ(?:รีเบต|รีเบท|เงินคืน)ย้อนหลัง|back[\s-]?pay|"
    r"ทำไม(?:รีเบต|รีเบท|เงินคืน)ไม่เข้า|ไม่ได้เงินคืนเดือนที่แล้ว)",
    re.IGNORECASE,
)

LINK_HANDOFF_OPEN_RE = re.compile(
    r"(?:มาขอลิงก์|มาขอลิ้งค์|มาขอลิ้ง|ขอลิงก์|ขอลิ้งค์|ขอลิ้ง|ขอรับลิงก์|ขอรับลิ้งค์|ขอรับลิ้ง|"
    r"ส่งลิงก์|ส่งลิ้งค์|ส่งลิ้ง|รับลิงก์สมัคร|รับลิ้งสมัคร|จาก\s*tiktok.*ลิงก์|จาก\s*tiktok.*ลิ้ง)",
    re.IGNORECASE,
)

ADMIN_ASKED_LINK_BROKER_RE = re.compile(
    r"รับลิงก์สมัครของโบรกไหนดีครับ",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LineOaMessage:
    direction: str          # "in" | "out"
    text: str = ""
    kind: str = "text"      # "text" | "image" | "video" | "sticker" | "audio" | "file" | "unknown"
    msg_id: str = ""
    time: str = ""

    @property
    def has_media(self) -> bool:
        return self.kind not in ("text", "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "direction": self.direction,
            "text": self.text,
            "kind": self.kind,
            "msg_id": self.msg_id,
            "time": self.time,
            "has_media": self.has_media,
        }


@dataclass(frozen=True)
class LineOaTurn:
    direction: str
    messages: tuple[LineOaMessage, ...]
    text: str


@dataclass
class LineOaFacts:
    intent: str | None = None
    colliding_intents: bool = False
    broker: str | None = None
    has_received_rebate_before: bool | None = None
    admin_already_passed_rebate_q: bool = False
    admin_asked_link_broker: bool = False
    explicit_link_handoff: bool = False
    has_existing_account: bool | None = None
    has_trading_experience: bool | None = None
    exness_route_preference: str | None = None
    mt5_id: str | None = None


@dataclass(frozen=True)
class LineOaDecision:
    action: str                                  # "reply" | "skip" | "needs_human"
    stage: str
    bubbles: tuple[str, ...] = ()
    reason: str = ""
    broker: str = ""
    intent: str = ""
    mt5_id: str = ""
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def reply_text(self) -> str:
        return "\n".join(self.bubbles)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "stage": self.stage,
            "bubbles": list(self.bubbles),
            "reply_text": self.reply_text,
            "reason": self.reason,
            "broker": self.broker,
            "intent": self.intent,
            "mt5_id": self.mt5_id,
            "facts": dict(self.facts),
        }


def resolve_bl_line_vars(private_vars: Mapping[str, str] | None = None) -> dict[str, str]:
    raw = dict(private_vars or {})

    def _pick(key: str, default: str) -> str:
        val = str(raw.get(key) or "").strip()
        if not val or (val.startswith("{") and val.endswith("}")) or FORBIDDEN_BRAND_LEAK_RE.search(val):
            return default
        return val

    return {
        "xm_code": _pick("xm_rebate_code", _pick("xm_code", DEFAULT_BL_XM_CODE)),
        "xm_link": _pick("xm_link", DEFAULT_BL_XM_SIGNUP_URL),
        "exness_link": _pick("exness_link", DEFAULT_BL_EXNESS_SIGNUP_URL),
        "exness_partner_link": _pick("exness_partner_link", DEFAULT_BL_EXNESS_PARTNER_URL),
        "exness_partner_id": _pick("exness_partner_id", DEFAULT_BL_EXNESS_PARTNER_ID),
        "bio_link": str(raw.get("bio_link") or DEFAULT_BL_BIO_URL).strip() or DEFAULT_BL_BIO_URL,
        "openchat_link": _pick("openchat_link", DEFAULT_BL_OPENCHAT_URL),
        "xm_existing_video_url": _pick("xm_existing_video_url", DEFAULT_BL_XM_EXISTING_VIDEO_URL),
        "xm_payout_video_url": _pick("xm_payout_video_url", DEFAULT_BL_XM_PAYOUT_VIDEO_URL),
    }


def normalize_line_messages(messages: Sequence[Any]) -> list[LineOaMessage]:
    out: list[LineOaMessage] = []
    for item in messages:
        if isinstance(item, LineOaMessage):
            out.append(item)
            continue
        if isinstance(item, Mapping):
            raw_dir = str(item.get("direction") or item.get("side") or item.get("role") or "in").lower()
            direction = "out" if raw_dir in ("out", "self", "admin", "assistant") else "in"
            kind = str(item.get("kind") or ("image" if item.get("has_image") else "text") or "text").lower()
            text = re.sub(r"[ \t]+", " ", str(item.get("text") or "")).strip()
            msg_id = str(item.get("msg_id") or item.get("id") or "")
            ts = str(item.get("time") or "")
            out.append(LineOaMessage(direction=direction, text=text, kind=kind, msg_id=msg_id, time=ts))
            continue
        raw_dir = str(getattr(item, "direction", "in")).lower()
        direction = "out" if raw_dir in ("out", "self") else "in"
        kind = str(getattr(item, "kind", "text") or "text").lower()
        text = re.sub(r"[ \t]+", " ", str(getattr(item, "text", "") or "")).strip()
        msg_id = str(getattr(item, "msg_id", "") or "")
        ts = str(getattr(item, "time", "") or "")
        out.append(LineOaMessage(direction=direction, text=text, kind=kind, msg_id=msg_id, time=ts))
    return out


def group_line_turns(messages: Sequence[LineOaMessage]) -> list[LineOaTurn]:
    turns: list[LineOaTurn] = []
    for msg in messages:
        if turns and turns[-1].direction == msg.direction:
            prev = turns[-1]
            combined = prev.messages + (msg,)
            txt = "\n".join(m.text for m in combined if m.text).strip()
            turns[-1] = LineOaTurn(direction=msg.direction, messages=combined, text=txt)
        else:
            turns.append(LineOaTurn(direction=msg.direction, messages=(msg,), text=msg.text.strip()))
    return turns


def _detect_broker(text: str) -> str | None:
    has_ex = bool(EXNESS_RE.search(text))
    has_xm = bool(XM_RE.search(text))
    if has_ex and not has_xm:
        return "exness"
    if has_xm and not has_ex:
        return "xm"
    if has_ex and has_xm:
        ex_pos = max(m.start() for m in EXNESS_RE.finditer(text))
        xm_pos = max(m.start() for m in XM_RE.finditer(text))
        return "exness" if ex_pos > xm_pos else "xm"
    if OTHER_BROKER_RE.search(text):
        return "other"
    return None


def _extract_mt5_id(text: str) -> str | None:
    # Strip URLs & filter third-party broker servers (e.g. HFMarketsGlobal-Live12).
    ids = extract_supported_mt5_ids(text, extra_skip=("1371560", "111155019"))
    return ids[0] if ids else None


def validate_bl_line_oa_bubbles(bubbles: Sequence[str]) -> list[str]:
    """Hard post-generation validator for BLACK LIQUIDITY LINE OA outbound bubbles."""
    clean = [str(b or "").strip() for b in bubbles if str(b or "").strip()]
    if not clean:
        return ["empty_reply"]
    violations: list[str] = []
    if len(clean) > MAX_LINE_BUBBLES:
        violations.append(f"too_many_bubbles:{len(clean)}")

    joined = "\n".join(clean)
    # Allow ONLY the channel's own bio hub URL (`https://mooniex.com/c/@blackliquidity`) while blocking
    # every other `MoonieX` / `@mooniex` / `น้องมูน` / `MNVIP30` brand leak.
    joined_for_brand_scan = re.sub(
        r"https?://mooniex\.com/c/@black_?liquidity/?",
        "<BL_BIO_URL>",
        joined,
        flags=re.IGNORECASE,
    )
    if FORBIDDEN_BRAND_LEAK_RE.search(joined_for_brand_scan):
        violations.append("forbidden_brand_leak")
    if EMOJI_RE.search(joined):
        violations.append("contains_emoji")
    for g in BANNED_SOCIAL_GLYPHS:
        if g in joined:
            violations.append(f"banned_glyph:U+{ord(g):04X}")
    if FOREIGN_SCRIPT_RE.search(joined):
        violations.append("foreign_script_leak")
    for rx in BROKER_PLATFORM_PATTERNS:
        if rx.search(joined):
            violations.append("broker_platform_confusion")
    if FORBIDDEN_PCT_RE.search(joined):
        violations.append("forbidden_rebate_pct")
    if FORBIDDEN_MONEY_RE.search(joined):
        violations.append("forbidden_money_amount")
    if promises_image_send(joined):
        violations.append("forbidden_image_promise")
    if re.search(r"\{\s*[a-zA-Z0-9_]+\s*\}", joined):
        violations.append("unresolved_placeholder")

    total_q = sum(count_questions(b) for b in clean)
    if total_q > 1:
        violations.append(f"too_many_questions:{total_q}")

    for idx, b in enumerate(clean, 1):
        if len(b) > MAX_BUBBLE_CHARS:
            violations.append(f"bubble_{idx}_exceeds_{MAX_BUBBLE_CHARS}_chars:{len(b)}")
    return violations


def extract_line_oa_facts(turns: Sequence[LineOaTurn]) -> LineOaFacts:
    facts = LineOaFacts()
    prev_admin_text = ""

    for idx, turn in enumerate(turns):
        t = turn.text.strip()
        if turn.direction == "out":
            prev_admin_text = t
            facts.admin_asked_link_broker = bool(ADMIN_ASKED_LINK_BROKER_RE.search(t))
            if facts.broker is None:
                # Only infer broker from admin turn if admin named a single specific broker
                has_ex = bool(EXNESS_RE.search(t))
                has_xm = bool(XM_RE.search(t))
                if has_ex and not has_xm:
                    facts.broker = "exness"
                elif has_xm and not has_ex:
                    facts.broker = "xm"
            if ADMIN_ASKED_HAS_ACCOUNT_RE.search(t) or ADMIN_ASKED_EXNESS_PREF_RE.search(t):
                facts.admin_already_passed_rebate_q = True
            continue

        if not t:
            continue

        is_peer_question = bool(
            QUESTION_CLAUSE_RE.search(t)
            or PEER_QUESTION_RE.search(t)
            or PARTNER_CHANGE_IMPACT_QUESTION_RE.search(t)
            or PAST_TRADES_BEFORE_PARTNER_RE.search(t)
        )

        if LINK_HANDOFF_OPEN_RE.search(t) or EXPLICIT_LINK_REQUEST_OR_BROKEN_BIO_RE.search(t):
            facts.explicit_link_handoff = True

        has_rebate = bool(REBATE_RE.search(t))
        has_vip = bool(VIP_RE.search(t))
        has_ea = bool(EA_RE.search(t))
        has_open = bool(OPEN_ACCOUNT_RE.search(t))

        if idx == 0 and has_rebate and has_vip:
            facts.colliding_intents = True
        else:
            if has_rebate:
                facts.intent = "rebate"
                facts.colliding_intents = False
            elif has_vip:
                facts.intent = "vip"
                facts.colliding_intents = False
            elif has_ea:
                facts.intent = "ea"
                facts.colliding_intents = False
            elif (has_open or facts.explicit_link_handoff) and facts.intent is None:
                facts.intent = "rebate"

        both_brokers = bool(EXNESS_RE.search(t) and XM_RE.search(t))
        b = None if (both_brokers and is_peer_question) else _detect_broker(t)
        if b is not None:
            facts.broker = b
            if b in ("xm", "exness"):
                facts.has_trading_experience = True

        if NO_REBATE_HISTORY_EXPLICIT_RE.search(t):
            facts.has_received_rebate_before = False
        elif HAS_REBATE_HISTORY_EXPLICIT_RE.search(t):
            facts.has_received_rebate_before = True
        elif not is_peer_question and prev_admin_text and ADMIN_ASKED_REBATE_HISTORY_RE.search(prev_admin_text):
            if SHORT_NO_RE.match(t) or "ไม่เคย" in t or "ยัง" in t:
                facts.has_received_rebate_before = False
            elif SHORT_YES_RE.match(t) or "เคย" in t:
                facts.has_received_rebate_before = True

        if (
            not is_peer_question
            and prev_admin_text
            and ADMIN_ASKED_OLD_PARTNER_REBATE_RE.search(prev_admin_text)
            and (
                SHORT_NO_RE.match(t)
                or OLD_PARTNER_NO_OR_PROCEED_MIGRATE_RE.search(t)
                or EXNESS_MIGRATE_PREF_RE.search(t)
            )
        ):
            if facts.has_existing_account is None:
                facts.has_existing_account = True
            if facts.has_received_rebate_before is None:
                facts.has_received_rebate_before = False
            if facts.intent is None:
                facts.intent = "rebate"
            if facts.broker == "exness":
                facts.exness_route_preference = "migrate"

        if NO_ACCOUNT_EXPLICIT_RE.search(t):
            facts.has_existing_account = False
        elif HAS_ACCOUNT_EXPLICIT_RE.search(t):
            facts.has_existing_account = True
            facts.has_trading_experience = True
        elif not is_peer_question and prev_admin_text and ADMIN_ASKED_HAS_ACCOUNT_RE.search(prev_admin_text):
            if SHORT_NO_RE.match(t) or "ยังไม่มี" in t or "ไม่มี" in t:
                facts.has_existing_account = False
            elif SHORT_YES_RE.match(t) or t.startswith("มี"):
                facts.has_existing_account = True
                facts.has_trading_experience = True
        elif not is_peer_question and prev_admin_text and ADMIN_ASKED_EXPERIENCE_RE.search(prev_admin_text):
            if SHORT_NO_RE.match(t) or "ไม่เคย" in t or "มือใหม่" in t:
                facts.has_trading_experience = False
                if facts.has_existing_account is None:
                    facts.has_existing_account = False
            elif SHORT_YES_RE.match(t) or "เคย" in t:
                facts.has_trading_experience = True

        if not is_peer_question:
            if EXNESS_MIGRATE_PREF_RE.search(t):
                facts.exness_route_preference = "migrate"
                if facts.has_existing_account is None:
                    facts.has_existing_account = True
            elif EXNESS_NEW_PREF_RE.search(t):
                if facts.broker == "exness" and (
                    facts.has_existing_account is True
                    or (prev_admin_text and ADMIN_ASKED_EXNESS_PREF_RE.search(prev_admin_text))
                ):
                    facts.exness_route_preference = "new_account"
                elif facts.has_existing_account is None:
                    facts.has_existing_account = False

        if facts.intent is None and facts.broker in ("xm", "exness"):
            facts.intent = "rebate"

        acct = _extract_mt5_id(t)
        if acct:
            facts.mt5_id = acct

    return facts


def _exness_new_link_bubbles(v: Mapping[str, str]) -> tuple[str, ...]:
    return (
        "ส่งลิงก์สมัคร Exness สำหรับรับรีเบตของช่องให้ด้านล่างนี้เลยครับ",
        v["exness_link"],
        "กดสมัครด้วยอีเมลใหม่ (ใช้ชื่อ เบอร์ และบัตรเดิมได้ พอร์ตเก่าไม่ต้องปิด) เปิดพอร์ตจริง MT5 Standard เสร็จแล้วส่งเลข MT5 มาในแชทนี้ให้ผมเช็กสิทธิ์ได้เลยครับ",
    )


def _exness_migrate_link_bubbles(v: Mapping[str, str]) -> tuple[str, ...]:
    # The channel's short link only (CEO Q-20261224-1534-3378): the account-wide number files the
    # port in the default rebate group. The number is for a customer whose form refuses the link.
    return (
        "ได้เลยครับ 1. เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ต พิมพ์คำว่า เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ",
        v["exness_partner_link"],
        "2. คัดลอกลิงก์ด้านบนไปวางในช่องพาร์ทเนอร์ใหม่ พออนุมัติเปิดพอร์ต MT5 เพิ่มแล้วส่งเลข MT5 มาให้ผมเช็กได้เลยครับ",
    )


# Cushion 2: Exness's own form refused the link we already sent. Only then does the number go out;
# the daily rebate-group check (tools/exness_group_bind.py) picks that port up afterwards.
LINK_REFUSED_RE = re.compile(
    r"(?:(?:ลิงก์|ลิงค์|ลิ้งก์|ลิ้งค์|ลิ้ง|link).{0,20}(?:ไม่ได้|ไม่ผ่าน|ไม่รับ|ไม่ถูกต้อง|error)"
    r"|(?:ใส่|กรอก|วาง)(?:ได้)?(?:แค่|แต่|เป็น)?(?:ตัว)?เลข|ขอ(?:เป็น)?(?:ตัว)?เลข\s*(?:พาร์ท|พาท|พาส|partner))",
    re.IGNORECASE,
)


def _exness_number_fallback_bubbles(v: Mapping[str, str]) -> tuple[str, ...]:
    return ("ถ้าช่องนั้นไม่รับลิงก์ คัดลอกเลขด้านล่างไปวางแทนได้เลยครับ", v["exness_partner_id"])


def _xm_new_link_bubbles(v: Mapping[str, str]) -> tuple[str, ...]:
    return (
        "ส่งลิงก์สมัคร XM ของช่องให้ครับ เลือกเปิดบัญชีจริง MT5 Standard แล้วช่องรหัสพันธมิตรคัดลอกโค้ดในบับเบิลล่างสุดไปวาง เปิดเสร็จส่งเลข MT5 มาเช็กได้เลยครับ",
        v["xm_link"],
        v["xm_code"],
    )


def _xm_existing_bubbles(v: Mapping[str, str]) -> tuple[str, ...]:
    return (
        v["xm_existing_video_url"],
        "ทำตามคลิปนี้ได้เลยครับ ล็อกอิน XM เดิมกดเปิดบัญชีจริงเพิ่ม MT5 Standard ช่องรหัสพันธมิตรคัดลอกโค้ดด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ",
        v["xm_code"],
    )


def _apply_line_oa_facts_gate(
    decision: LineOaDecision,
    messages: Sequence[Any],
    *,
    channel_slug: str = "black_liquidity",
    author: str | None = None,
    facts_mode: str | None = None,
    row_id: int | str | None = None,
) -> LineOaDecision:
    if not decision.bubbles or (decision.action != "reply" and not decision.bubbles):
        return decision
    from lib.care.outbound_facts import evaluate_outbound_facts

    customer_text = "\n".join(
        m.text for m in normalize_line_messages(messages) if m.direction == "in" and m.text
    )
    gate = evaluate_outbound_facts(
        channel_slug,
        decision.bubbles,
        customer_text=customer_text,
        row_id=row_id,
        author=author,
        mode=facts_mode,
    )
    if not gate["blocked"]:
        return decision
    reason = f"outbound_facts_blocked:{','.join(gate['safe_reasons'])}"
    if decision.action == "reply":
        return LineOaDecision(
            action="needs_human",
            stage="escalate_outbound_facts",
            bubbles=(),
            reason=reason,
            broker=decision.broker,
            intent=decision.intent,
            mt5_id=decision.mt5_id,
            facts=decision.facts,
        )
    return LineOaDecision(
        action="needs_human",
        stage=decision.stage,
        bubbles=(),
        reason=f"{decision.reason}|{reason}" if decision.reason else reason,
        broker=decision.broker,
        intent=decision.intent,
        mt5_id=decision.mt5_id,
        facts=decision.facts,
    )


def plan_bl_line_oa_turn(
    messages: Sequence[Any],
    *,
    private_vars: Mapping[str, str] | None = None,
    channel_slug: str = "black_liquidity",
    author: str | None = None,
    facts_mode: str | None = None,
    row_id: int | str | None = None,
    funnel_sink: Any = None,
    peer_id: str = "",
    occurred_at_utc: Any = None,
    prior_funnel_events: Sequence[Mapping[str, Any]] = (),
) -> LineOaDecision:
    """Plan the next BLACK LIQUIDITY LINE OA LuNar reply or COS escalation (gated by outbound_facts)."""
    dec = _plan_bl_line_oa_turn_inner(messages, private_vars=private_vars)
    out = _apply_line_oa_facts_gate(
        dec,
        messages,
        channel_slug=channel_slug,
        author=author,
        facts_mode=facts_mode,
        row_id=row_id,
    )
    if funnel_sink is not None and peer_id and out.mt5_id and out.broker in ("xm", "exness"):
        try:
            from datetime import datetime, timezone
            from lib import cgo_funnel_events as cfe

            cfe.record_account_submission(
                platform="line",
                channel_id=channel_slug,
                peer_id=peer_id,
                broker=out.broker,
                account_id=out.mt5_id,
                occurred_at_utc=occurred_at_utc or datetime.now(timezone.utc),
                submit_surface="line_chat",
                sink=funnel_sink,
                prior_events=prior_funnel_events,
            )
        except Exception:  # noqa: BLE001 -- fail-closed telemetry must never alter chat delivery
            pass
    return out


def _plan_bl_line_oa_turn_inner(
    messages: Sequence[Any],
    *,
    private_vars: Mapping[str, str] | None = None,
) -> LineOaDecision:
    """Plan the next BLACK LIQUIDITY LINE OA LuNar reply or COS escalation."""
    norm = normalize_line_messages(messages)
    turns = group_line_turns(norm)
    if not turns:
        return LineOaDecision(action="skip", stage="empty_thread", reason="no_messages")

    last_turn = turns[-1]
    if last_turn.direction == "out":
        return LineOaDecision(action="skip", stage="awaiting_peer", reason="already_replied")

    peer_text = last_turn.text.strip()
    latest_media_kinds = [m.kind for m in last_turn.messages if m.has_media]

    v = resolve_bl_line_vars(private_vars)
    facts = extract_line_oa_facts(turns)
    had_admin_turn = any(t.direction == "out" for t in turns)
    greet = "" if had_admin_turn else "สวัสดีครับ "

    # Brand-new friend (0 prior outbound admin messages) sending a welcome sticker or empty greeting -> open Turn 1!
    if not had_admin_turn and (latest_media_kinds == ["sticker"] or (not peer_text and not latest_media_kinds)):
        return LineOaDecision(
            action="reply",
            stage="stage1_identify_broker",
            bubbles=("สวัสดีครับ ตอนนี้เทรดอยู่กับโบรกเกอร์ไหนครับ XM หรือ Exness ครับ",),
            broker="",
            intent="rebate",
            facts={"had_admin_turn": False},
        )

    # 1. Bare follow-up sticker (e.g. thank-you sticker after admin replied, 0 text, 0 other media) -> stay read-silent!
    non_sticker_media = [k for k in latest_media_kinds if k != "sticker"]
    if not non_sticker_media and "sticker" in latest_media_kinds and not peer_text:
        return LineOaDecision(
            action="skip",
            stage="bare_sticker_silent",
            reason="bare_sticker",
        )

    # 1b. Any image / video / audio / file attachment in the latest peer turn -> escalate to COS (unless Vision handles image)!
    if non_sticker_media:
        media_kind = "image" if "image" in non_sticker_media else non_sticker_media[-1]
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_media",
            reason=f"media_attachment:{media_kind}",
        )

    if not peer_text:
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_media",
            reason="empty_or_unsupported_message",
        )

    if FOREIGN_SCRIPT_RE.search(peer_text) and not re.search(r"[ก-๙a-zA-Z]", peer_text):
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_ambiguous",
            reason="foreign_script",
        )

    facts_summary = {
        "intent": facts.intent,
        "broker": facts.broker,
        "has_received_rebate_before": facts.has_received_rebate_before,
        "has_existing_account": facts.has_existing_account,
        "exness_route_preference": facts.exness_route_preference,
        "explicit_link_handoff": facts.explicit_link_handoff,
        "mt5_id": facts.mt5_id,
        "had_admin_turn": had_admin_turn,
    }

    # 2. Explicit request for real human ALWAYS wins (even if it mentions sponsor)
    if EXPLICIT_HUMAN_RE.search(peer_text) or (B2B_SALES_RE.search(peer_text) and not SPONSOR_INQUIRY_RE.search(peer_text)):
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_human_requested",
            reason="human_requested",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 2b. Sponsor / agency intake (CEO Q-20261225-0505-f48d): ask missing items once, then hand over to COS
    sponsor = plan_sponsor_intake(turns)
    if sponsor is not None:
        mode, bubbles, meta = sponsor
        if mode == "ask":
            return LineOaDecision(
                action="reply",
                stage="sponsor_intake_ask",
                bubbles=bubbles,
                reason="sponsor_intake_ask",
                broker=facts.broker or "",
                intent="sponsor",
                facts={**facts_summary, "sponsor": meta},
            )
        return LineOaDecision(
            action="needs_human",
            stage="escalate_sponsor_handoff",
            bubbles=bubbles,
            reason=f"sponsor_handoff:company={meta['has_company']},review={meta['has_review_type']}|{meta['summary'][:140]}",
            broker=facts.broker or "",
            intent="sponsor",
            facts={**facts_summary, "sponsor": meta},
        )

    if is_about_own_team(peer_text):
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_unknown_question",
            reason="own_team_income",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 3. Self-identity question ("คุณคือใคร / ชื่ออะไร") — strictly BLACK LIQUIDITY persona!
    if SELF_ID_RE.search(peer_text):
        return LineOaDecision(
            action="reply",
            stage="self_identity",
            bubbles=("ผมเป็นแอดมินช่อง Black Liquidity ครับ ดูแลเรื่องสิทธิ์คืนค่าสเปรด การตั้งค่าพอร์ต และห้องวงในของช่องครับ",),
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 4. Bare acknowledgement / gratitude closure:
    #    - If `not had_admin_turn` (0 prior outbound admin messages), a new friend replying "ครับ"/"ค่ะ"/"ขอบคุณครับ"
    #      to LINE OA's welcome message MUST open Turn 1 broker discovery instead of being skipped!
    if not had_admin_turn and (BARE_ACK_RE.match(peer_text) or THANKS_CLOSURE_RE.match(peer_text)):
        return LineOaDecision(
            action="reply",
            stage="stage1_identify_broker",
            bubbles=("สวัสดีครับ ตอนนี้เทรดอยู่กับโบรกเกอร์ไหนครับ XM หรือ Exness ครับ",),
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )
    if had_admin_turn and BARE_ACK_RE.match(peer_text):
        return LineOaDecision(
            action="skip",
            stage="bare_ack",
            reason="bare_acknowledgement",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )
    if had_admin_turn and THANKS_CLOSURE_RE.match(peer_text):
        return LineOaDecision(
            action="reply",
            stage="gratitude_close",
            bubbles=("ยินดีครับ ถ้าติดขั้นตอนไหนหรือเปิดพอร์ตเสร็จแล้ว ส่งเลข MT5 มาในแชทนี้ให้ผมเช็กสิทธิ์ได้ตลอดเลยครับ",),
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 5. Account-check (`MT4/MT5 ID` sent) -> NEVER fake verification; escalate to COS for Partner check!
    latest_mt5 = _extract_mt5_id(peer_text)
    if latest_mt5:
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_account_check",
            reason=f"account_check:{facts.broker or 'unknown'}:{latest_mt5}",
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            mt5_id=latest_mt5,
            facts=facts_summary,
        )

    # 6. Taught KB handlers (checked BEFORE back-pay / untaught-question escalation)
    peer_broker = next(
        (b for t in reversed(turns) if t.direction == "in" and (b := _detect_broker(t.text or ""))), None
    )
    context_broker = peer_broker or facts.broker
    if asks_exness_login_form(peer_text) and context_broker == "exness" and exness_kb_applies(peer_text, context_broker):
        return LineOaDecision(
            action="reply",
            stage="kb_exness_login_form",
            bubbles=EXNESS_LOGIN_FORM_BUBBLES,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if PARTNER_CHANGE_IMPACT_QUESTION_RE.search(peer_text):
        return LineOaDecision(
            action="reply",
            stage="kb_partner_change_impact",
            bubbles=(
                "ไม่มีผลกระทบกับเงินในพอร์ต ออเดอร์ที่ถืออยู่ หรือค่าสเปรดเลยครับ เงื่อนไขบัญชีเดิมทุกอย่าง",
                "ปกติแล้วพาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้างไหมครับ ถ้าไม่ได้ให้คืน การย้ายมาให้ทีมเราดูแล เราช่วยดูแลส่วนเงินคืนตรงนี้ให้ได้ และติดปัญหาอะไรทักสอบถามทีมงานได้ตลอด 24 ชั่วโมงเลย",
            ),
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if PAST_TRADES_BEFORE_PARTNER_RE.search(peer_text):
        return LineOaDecision(
            action="reply",
            stage="kb_past_trades_before_partner",
            bubbles=(
                "ไม้เก่าก่อนผูกพาร์ทเนอร์จะไม่ได้ย้อนหลังครับ รีบส่งเรื่องย้ายไว้ก่อนได้เลย พอพอร์ตใหม่เปิดเทรดก็ได้คืนทุกไม้เลย",
            ),
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # Post-partner back-pay / missing-rebate dispute -> escalate immediately to COS
    if BACKPAY_OR_MISSING_REBATE_RE.search(peer_text):
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_backpay",
            reason="backpay_or_missing_rebate",
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if is_money_missing(peer_text):
        return LineOaDecision(
            action="needs_human",
            stage="escalate_money_missing",
            reason="money_missing",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 7. Direct Link-Handoff Buffer from TikTok DM (`@484hmkqs` -> "มาขอลิ้งค์ครับ" / "ขอลิงก์ Exness ครับ")
    is_link_ask_now = bool(
        LINK_HANDOFF_OPEN_RE.search(peer_text) or EXPLICIT_LINK_REQUEST_OR_BROKEN_BIO_RE.search(peer_text)
    )
    is_answer_to_link_broker_q = bool(
        facts.admin_asked_link_broker
        and facts.broker in ("exness", "xm")
        and not (QUESTION_CLAUSE_RE.search(peer_text) or PEER_QUESTION_RE.search(peer_text))
    )
    if is_link_ask_now or is_answer_to_link_broker_q:
        req_broker = _detect_broker(peer_text) or facts.broker
        if req_broker == "exness":
            wants_migrate = (
                facts.exness_route_preference == "migrate"
                or bool(EXNESS_MIGRATE_PREF_RE.search(peer_text))
            )
            bubbles = _exness_migrate_link_bubbles(v) if wants_migrate else _exness_new_link_bubbles(v)
            stage_name = "line_handoff_exness_migrate_link" if wants_migrate else "line_handoff_exness_signup_link"
            return LineOaDecision(
                action="reply",
                stage=stage_name,
                bubbles=bubbles,
                broker="exness",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        if req_broker == "xm":
            bubbles = _xm_existing_bubbles(v) if facts.has_existing_account is True else _xm_new_link_bubbles(v)
            stage_name = "line_handoff_xm_existing_link" if facts.has_existing_account is True else "line_handoff_xm_signup_link"
            return LineOaDecision(
                action="reply",
                stage=stage_name,
                bubbles=bubbles,
                broker="xm",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        return LineOaDecision(
            action="reply",
            stage="line_handoff_ask_broker",
            bubbles=(f"{greet}รับลิงก์สมัครของโบรกไหนดีครับ Exness หรือ XM พิมพ์บอกผมได้เลยครับ",),
            intent="rebate",
            facts=facts_summary,
        )

    if GOLD_SYMBOL_QUESTION_RE.search(peer_text):
        return LineOaDecision(
            action="reply",
            stage="kb_gold_symbol",
            bubbles=("ใน XM ทองคำจะใช้ชื่อสัญลักษณ์ GOLD ครับ ส่วนใน Exness จะใช้ชื่อ XAUUSD ครับ",),
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    if PAYOUT_CHANNEL_QUESTION_RE.search(peer_text):
        if facts.broker == "xm":
            bubbles: tuple[str, ...] = (
                v["xm_payout_video_url"],
                "ของ XM ยอดรีเบตเข้ากระเป๋า MyWallet ทุกเช้า ดูวิธีโอนเข้าพอร์ต MT5 ตามคลิปด้านบนได้เลยครับ",
            )
        elif facts.broker == "exness":
            bubbles = ("ของ Exness ยอดรีเบตจะโอนเข้าบัญชีเทรดอัตโนมัติในช่วงเช้าของทุกวันครับ",)
        else:
            bubbles = ("ของ Exness รีเบตเข้าพอร์ตเทรดอัตโนมัติทุกเช้า ส่วนของ XM จะเข้ากระเป๋า MyWallet ในหน้าสมาชิกครับ",)
        return LineOaDecision(
            action="reply",
            stage="kb_payout_channel",
            bubbles=bubbles,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    if OPEN_ORDERS_OBJECTION_RE.search(peer_text):
        return LineOaDecision(
            action="reply",
            stage="kb_open_orders_reassurance",
            bubbles=(
                "บัญชีเก่าที่มีออเดอร์หรือเงินค้างอยู่ไม่ต้องปิดและไม่ต้องถอนก่อนครับ เปิดบัญชีใหม่เพิ่มแล้วเทรดในบัญชีใหม่ที่ผูกพาร์ทเนอร์ได้เลย บัญชีเดิมไม่กระทบครับ",
            ),
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    partner_link_sent = any(t.direction == "out" and v["exness_partner_link"] in t.text for t in turns)
    if partner_link_sent and LINK_REFUSED_RE.search(peer_text):
        return LineOaDecision(
            action="reply",
            stage="exness_link_refused_number",
            bubbles=_exness_number_fallback_bubbles(v),
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if MIGRATION_FAILED_RE.search(peer_text):
        if facts.broker == "exness":
            return LineOaDecision(
                action="reply",
                stage="kb_migration_failed_fallback",
                bubbles=_exness_new_link_bubbles(v),
                broker="exness",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        return LineOaDecision(
            action="reply",
            stage="kb_migration_failed_fallback",
            bubbles=("ถ้าย้ายบัญชีเดิมไม่ได้ แนะนำเปิดบัญชีใหม่เพิ่มอีก 1 บัญชีแล้วส่งเลข MT5 มาในแชทนี้ให้ผมเช็กสิทธิ์ได้เลยครับ",),
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 8. Untaught-question escalation guard (zero guessing!)
    is_latest_question = bool(QUESTION_CLAUSE_RE.search(peer_text) or PEER_QUESTION_RE.search(peer_text))
    if is_latest_question:
        is_clean_turn1_entry = (
            not had_admin_turn
            and (facts.intent in ("rebate", "vip", "ea", "open_account") or facts.colliding_intents)
            and not UNTAUGHT_SPECIFIC_QUESTION_RE.search(peer_text)
        )
        if not is_clean_turn1_entry:
            return LineOaDecision(
                action="needs_human",
                stage="escalate_coo_unknown_question",
                reason="untaught_question",
                broker=facts.broker or "",
                intent=facts.intent or "",
                facts=facts_summary,
            )

    # 9. Stage 0 — Intent Disambiguation / Greeting
    if facts.colliding_intents:
        return LineOaDecision(
            action="reply",
            stage="stage0_intent_disambig",
            bubbles=(f"{greet}สนใจทำเรื่องรับรีเบตเงินคืนต่อล็อตก่อน หรือเข้าห้องวงในของช่องก่อนครับ",),
            broker=facts.broker or "",
            facts=facts_summary,
        )

    if facts.intent is None and facts.broker is None:
        if re.search(r"(?:สวัสดี|ทัก|สนใจ|สอบถาม|แอดมิน|ขอข้อมูล|ช่วยแนะนำ|เทรด|forex|ทอง)", peer_text, re.IGNORECASE):
            return LineOaDecision(
                action="reply",
                stage="stage0_qualify_topic",
                bubbles=(f"{greet}สนใจสอบถามเรื่องรับรีเบตคืนค่าสเปรด หรือเข้าห้องวงในของช่องครับ",),
                facts=facts_summary,
            )
        return LineOaDecision(
            action="needs_human",
            stage="escalate_coo_ambiguous",
            reason="no_lunar_intent",
            facts=facts_summary,
        )

    # 10. Out-of-network broker check
    if facts.broker == "other":
        return LineOaDecision(
            action="reply",
            stage="stage1_other_broker_check",
            bubbles=(f"{greet}ตอนนี้ระบบรีเบตของช่องดูแลเฉพาะ XM กับ Exness ครับ มีบัญชี XM หรือ Exness อยู่บ้างไหมครับ",),
            broker="other",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 11. Stage 1 — Identify Broker
    if facts.broker is None:
        if facts.intent == "vip" and facts.has_trading_experience is None:
            return LineOaDecision(
                action="reply",
                stage="stage1_vip_qualify_experience",
                bubbles=(f"{greet}เคยเทรด Forex มาก่อนไหมครับ",),
                intent="vip",
                facts=facts_summary,
            )
        if facts.has_existing_account is False or facts.has_trading_experience is False:
            return LineOaDecision(
                action="reply",
                stage="stage1_recommend_xm_beginner",
                bubbles=("ถ้ายังไม่มีพอร์ต แนะนำเริ่มกับ XM ก่อนครับ เปิดง่ายและรับรีเบตคืนทุกออเดอร์ ให้ส่งลิงก์กับวิธีสมัครเลยไหมครับ",),
                broker="xm",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        return LineOaDecision(
            action="reply",
            stage="stage1_identify_broker",
            bubbles=(f"{greet}ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ",),
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 12. Stage 1B — Rebate History Rapport Question
    if (
        (facts.intent or "rebate") == "rebate"
        and facts.has_received_rebate_before is None
        and not facts.admin_already_passed_rebate_q
        and facts.has_existing_account is not False
    ):
        return LineOaDecision(
            action="reply",
            stage="stage1b_qualify_rebate_history",
            bubbles=(f"{greet}เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ",),
            broker=facts.broker,
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 13. Stage 2 — Existing vs New Account
    if facts.has_existing_account is None:
        broker_label = "XM" if facts.broker == "xm" else "Exness"
        warm = "ได้ครับ เดี๋ยวผมช่วยดูให้ครับ " if had_admin_turn else greet
        return LineOaDecision(
            action="reply",
            stage="stage2_qualify_existing_account",
            bubbles=(f"{warm}ตอนนี้มีบัญชี {broker_label} อยู่แล้ว หรือยังไม่มีบัญชีครับ",),
            broker=facts.broker,
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 14. Stage 3A — Exness + Existing Account
    if facts.broker == "exness" and facts.has_existing_account is True:
        if facts.exness_route_preference is None:
            return LineOaDecision(
                action="reply",
                stage="stage3a_exness_ask_migrate_vs_new",
                bubbles=(
                    f"{greet}ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ",
                ),
                broker="exness",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        if facts.exness_route_preference == "migrate":
            return LineOaDecision(
                action="reply",
                stage="stage3a_exness_migrate_steps",
                bubbles=_exness_migrate_link_bubbles(v),
                broker="exness",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        return LineOaDecision(
            action="reply",
            stage="stage3a_exness_new_email_steps",
            bubbles=_exness_new_link_bubbles(v),
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 15. Stage 3B — XM + Existing Account (Video + minimal step + standalone 898DY bubble)
    if facts.broker == "xm" and facts.has_existing_account is True:
        return LineOaDecision(
            action="reply",
            stage="stage3b_xm_existing_additional_account",
            bubbles=_xm_existing_bubbles(v),
            broker="xm",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 16. Stage 3C — New Registration (Exness or XM with clickable BL affiliate links)
    if facts.broker == "exness":
        return LineOaDecision(
            action="reply",
            stage="stage3c_exness_new_registration",
            bubbles=_exness_new_link_bubbles(v),
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    return LineOaDecision(
        action="reply",
        stage="stage3c_xm_new_registration",
        bubbles=_xm_new_link_bubbles(v),
        broker="xm",
        intent=facts.intent or "rebate",
        facts=facts_summary,
    )
