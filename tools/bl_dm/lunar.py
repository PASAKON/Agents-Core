"""MoonieX LuNar Agent multi-turn reply engine for Black Liquidity TikTok DMs.

Implements the established MoonieX LuNar Agent step-by-step protocol
(claudeflow_webhook_accounts tiktok/black_liquidity + line/mooniex MIGRATION-V2 +
lunar-cta-policy.js + lunar-behavior-checks.js + CMO_Standard_HumanVoice_TH):

1. Persona & Format Rules:
   - Male Admin ("แอดมิน"; self-id when asked: "ผมชื่อ Lunar ครับ เป็น AI admin ของทีม MoonieX ...").
   - Polite particles ("ครับ" / "นะครับ" / "ครับผม").
   - STRICTLY NO EMOJIS.
   - DEFAULT SHORT MODE: 1-2 sentences, max 3 lines, single bubble (<= 300 chars).
   - MAXIMUM 1 question per reply (never 2+ questions in one reply).
   - NEVER dump full KB guides/links upfront — qualify step-by-step and send only the current step.
   - Zero banned AI glyphs (—, –, …, ·, →, ←, «, », ×, curly quotes) and zero foreign script leaks.

2. Step-by-Step LuNar Funnel:
   - Stage 0 (Intent Disambiguation): ambiguous greeting or colliding intents -> ask 1 short choice.
   - Stage 1 (Qualify Broker / Experience): VIP -> ask trading experience; Rebate -> ask current broker.
   - Stage 2 (Qualify Existing vs New Account): once XM or Exness is known -> ask 1 short question
     whether they already have an account with that broker.
   - Stage 3A (Exness + Existing Account):
       * 3A.1: Ask preference first ("ย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ").
       * 3A.2a (Migrate): Exness link -> yellow chat -> "เปลี่ยน Partner" -> Reason รีเบท + Partner ID
         -> wait 1-3 days -> open new MT5 account in same profile -> send MT5 ID.
       * 3A.2b (New Email): same name/phone/ID card + new email via Exness link -> MT5 Standard -> send MT5 ID.
   - Stage 3B (XM + Existing Account):
       * Reassure NO new registration and NO new email needed -> login existing XM -> Open Real Account
         -> MT5 Standard 1:1000 -> enter Affiliate Code by intent (MNFUNDS for Rebate, MNVIP30 for VIP-only)
         -> send MT5 ID (rebate applies to trades on that new verified account).
   - Stage 3C (No Existing Account / New Registration):
       * Exness new signup via affiliate link -> MT5 Standard -> send MT5 ID.
       * XM new signup via affiliate link -> MT5 Standard 1:1000 -> Affiliate Code by intent
         (MNFUNDS for Rebate, MOONIEX for VIP-only) -> send MT5 ID.
   - Stage 4 (VERIFY_MT5_ACCOUNT):
       * Bare 6-10 digit MT4/MT5 ID with unknown broker -> ask "เป็นบัญชีของโบรกไหนครับ XM หรือ Exness ครับ".
       * Known broker + MT4/MT5 ID -> verify via ClaudeFlow Partner Lookup HTTP API
         (/internal/sompong/partner/lookup); never claim verified without API confirmation.
   - Stage 5 (Post-Verify Confirmation + VIP Link / Image Fallback to LINE OA @mooniex when screenshot needed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import re
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request

# ── Sanitizers & Guards (ported from lunar-behavior-checks.js + check-post-text.sh) ──────────

UNSUPPORTED_TIKTOK_MSG_RE = re.compile(
    r"\[?\s*This message type isn['\u2019]t supported\.[^\]]*\]?",
    re.IGNORECASE,
)
REPLY_QUOTE_PREFIX_RE = re.compile(r"^You replied\b.*?\n", re.IGNORECASE)

EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "\U0000200D"
    "]+"
)

BANNED_SOCIAL_GLYPHS = (
    "\u2014",  # —
    "\u2013",  # –
    "\u2026",  # …
    "\u201c",  # “
    "\u201d",  # ”
    "\u2018",  # ‘
    "\u2019",  # ’
    "\u00ab",  # «
    "\u00bb",  # »
    "\u00b7",  # ·
    "\u2192",  # →
    "\u2190",  # ←
    "\u00d7",  # ×
)

# P0 language-scope guard: block Hangul, Han, Hiragana/Katakana, Arabic, Cyrillic leaks
FOREIGN_SCRIPT_RE = re.compile(
    r"[\uAC00-\uD7AF\u1100-\u11FF\u4E00-\u9FFF\u3040-\u30FF\u0600-\u06FF\u0400-\u04FF]"
)

LEAKED_NICKNAMES = ("เปียว",)

BROKER_PLATFORM_PATTERNS = (
    re.compile(r"MT\s?[45]\s*(?:เป็น|คือ|ก็คือ|=)\s*(?:โบรกเกอร์|โบรก|broker)", re.IGNORECASE),
    re.compile(r"(?:โบรกเกอร์|โบรก|broker)\s*(?:คือ|ชื่อ|:|=)?\s*MT\s?[45]\b", re.IGNORECASE),
    re.compile(r"MT\s?[45]\s+broker\b", re.IGNORECASE),
)

QUESTION_CLAUSE_RE = re.compile(
    r"(?:\?|？|ไหม(?:ครับ|คะ|คับ)?|มั้ย(?:ครับ|คะ|คับ)?|หรือยัง(?:ครับ|คะ)?|หรือเปล่า(?:ครับ|คะ)?|"
    r"โบรกไหน(?:ครับ|คะ)?|โบรคไหน(?:ครับ|คะ)?|แบบไหน(?:ครับ|คะ)?|เรื่องไหน(?:ครับ|คะ)?|"
    r"หรือเปิดบัญชีใหม่[^\n]*ครับ|หรือยังไม่มีบัญชีครับ|หรือเข้ากลุ่ม\s*VIP(?:\s*ก่อน)?\s*ครับ)"
)

BARE_ACK_RE = re.compile(
    r"^(?:ครับ|คับ|ครับผม|ค่ะ|คะ|ค่า|จ้า|โอเค|โอเคร|ok|okay|เค|รับทราบ|เข้าใจแล้ว|ได้ครับ|ได้เลย)(?:ครับ|ค่ะ|นะ|นะครับ)?$",
    re.IGNORECASE,
)

THANKS_CLOSURE_RE = re.compile(
    r"^(?:ขอบคุณ(?:มาก)?|แต้งกิ้ว|thank\s*you|thanks|งั้นลองดูก่อน|เดี๋ยวกลับมาถามใหม่)(?:ครับ|ค่ะ|นะครับ|มากๆ)?$",
    re.IGNORECASE,
)

# ── Intent, Broker, Account-Status & Follow-up Patterns ──────────────────────────────────────

REBATE_RE = re.compile(
    r"(?:รีเบต|รีเบท|rebate|cash\s*back|คืนสเปรด|คืนค่าสเปรด|คืนค่าเสปรด|ค่าสเปรด|ค่าเสปรด|เงินคืน|คืนค่าคอม)",
    re.IGNORECASE,
)
VIP_RE = re.compile(
    r"(?:เข้ากลุ่ม|ขอเข้ากลุ่ม|กลุ่ม\s*vip|ห้อง\s*vip|\bvip\b|กลุ่มเทรด|ห้องซิก|ห้อง\s*signal|สัญญาณเทรด)",
    re.IGNORECASE,
)
EA_RE = re.compile(
    r"(?:ea\s*moonx|moonx\s*ai|ติดตั้ง\s*ea|ใช้\s*ea|สมัคร\s*ea|\bea\b\s*เทรด|บอทเทรด)",
    re.IGNORECASE,
)
OPEN_ACCOUNT_RE = re.compile(
    r"(?:เปิดพอร์ต|เปิดบัญชี|สมัครเทรด|สมัครพอร์ต|เริ่มเทรด|วิธีสมัคร)",
    re.IGNORECASE,
)

EXNESS_RE = re.compile(r"(?:exness|เอ็กซ์เนส|เอ็กเนส|เอ๊กเนส|เอกเนส)", re.IGNORECASE)
XM_RE = re.compile(r"(?:(?<![a-z0-9])xm(?![a-z0-9])|เอ็กซ์เอ็ม|เอ็กเอ็ม)", re.IGNORECASE)
OTHER_BROKER_RE = re.compile(
    r"(?:\bic\s*markets?\b|\bfbs\b|\boctafx\b|\bocta\b|\bpepperstone\b|\baxi\b|\biux\b|\bvantage\b|\bhfm\b|\btickmill\b)",
    re.IGNORECASE,
)

SCREENSHOT_INTENT_RE = re.compile(
    r"(?:ส่งรูป|ส่งภาพ|แคปหน้าจอ|แคปจอ|screenshot|ขอส่งสลิป|ส่งหลักฐานรูป)",
    re.IGNORECASE,
)
SPONSOR_OR_HUMAN_RE = re.compile(
    r"(?:sponsor|สปอนเซอร์|collab|ร่วมงาน|rate\s*card|เรทการ์ด|ลงโฆษณา|รีวิวโบรค|"
    r"เซลจากโบรค|เซลล์จากโบรค|เป็นเซล|อยากนำเสนอ|ตัวแทนจากโบรค|ฝ่ายการตลาด|ติดต่อเรื่องโบรก|ติดต่องาน|"
    r"คุยกับคน|คุยกับแอดมินคนจริง|ติดต่อคุณกอล์ฟ|ขอคุยกับคุณกอล์ฟ)",
    re.IGNORECASE,
)
SELF_ID_RE = re.compile(
    r"(?:คุณชื่ออะไร|ชื่ออะไรครับ|คุณเป็นใคร|คุณคือใคร|เป็นบอทไหม|เป็น\s*ai\s*ไหม|who\s+are\s+you)",
    re.IGNORECASE,
)

# Explicit existing-account statements in a peer message
HAS_ACCOUNT_EXPLICIT_RE = re.compile(
    r"(?:มีบัญชี(?:อยู่แล้ว)?|มีพอร์ต(?:อยู่แล้ว)?|มีอยู่แล้ว|"
    r"เทรด\s*(?:exness|xm|เอ็กซ์เนส|เอ็กเนส|เอ็กซ์เอ็ม)|"
    r"ใช้\s*(?:exness|xm|เอ็กซ์เนส|เอ็กเนส|เอ็กซ์เอ็ม)\s*อยู่|"
    r"เปิด(?:บัญชี|พอร์ต)ไว้แล้ว|ลูกค้าเก่า)",
    re.IGNORECASE,
)
NO_ACCOUNT_EXPLICIT_RE = re.compile(
    r"(?:ยังไม่มี(?:บัญชี|พอร์ต)?|ไม่มีบัญชี|ไม่มีพอร์ต|ยังไม่เคย(?:เปิด|สมัคร|เทรด)|มือใหม่ครับ|เพิ่งเริ่ม)",
    re.IGNORECASE,
)

# Explicit rebate-history statements & admin rebate-history question
NO_REBATE_HISTORY_EXPLICIT_RE = re.compile(
    r"(?:ไม่เคย(?:ได้)?รับ(?:เงินคืน|รีเบต|รีเบท)|ยังไม่เคย(?:ได้)?รับ(?:เงินคืน|รีเบต|รีเบท)|ไม่เคยได้(?:รีเบต|รีเบท))",
    re.IGNORECASE,
)
HAS_REBATE_HISTORY_EXPLICIT_RE = re.compile(
    r"(?:เคย(?:ได้)?รับ(?:เงินคืน|รีเบต|รีเบท)(?:อยู่|มา)?|รับ(?:รีเบต|รีเบท)อยู่)",
    re.IGNORECASE,
)
ADMIN_ASKED_REBATE_HISTORY_RE = re.compile(
    r"(?:เคย(?:ขอ)?รับ(?:เงินคืน)?(?:รีเบต|รีเบท)|เคยได้(?:รับ)?(?:รีเบต|รีเบท))",
    re.IGNORECASE,
)

# Short contextual yes/no answers when previous admin turn asked "มีบัญชี ... อยู่แล้วไหมครับ"
ADMIN_ASKED_HAS_ACCOUNT_RE = re.compile(
    r"(?:มีบัญชี.*อยู่แล้ว|หรือยังไม่มีบัญชี|มีพอร์ต.*อยู่แล้ว)",
    re.IGNORECASE,
)
ADMIN_ASKED_EXPERIENCE_RE = re.compile(
    r"(?:เคยเทรด\s*Forex\s*มาก่อนไหม|เคยใช้งาน\s*EA.*มาก่อนไหม)",
    re.IGNORECASE,
)
ADMIN_ASKED_EXNESS_PREF_RE = re.compile(
    r"(?:สะดวกย้ายพาร์ทเนอร์|ย้าย\s*Partner.*หรือเปิดบัญชีใหม่)",
    re.IGNORECASE,
)

SHORT_YES_RE = re.compile(
    r"^(?:มี|มีครับ|มีค่ะ|มีอยู่แล้ว|มีอยู่แล้วครับ|ใช่|ใช่ครับ|เคย|เคยครับ|เทรดอยู่ครับ|ใช้อยู่ครับ)(?:\s*ครับ|\s*ค่ะ)?$",
    re.IGNORECASE,
)
SHORT_NO_RE = re.compile(
    r"^(?:ยัง|ยังครับ|ยังไม่มี|ยังไม่มีครับ|ไม่มี|ไม่มีครับ|ไม่เคย|ไม่เคยครับ|มือใหม่|ยังไม่เคยเทรดครับ)(?:\s*ครับ|\s*ค่ะ)?$",
    re.IGNORECASE,
)

EXNESS_MIGRATE_PREF_RE = re.compile(
    r"(?:ย้ายพาร์ทเนอร์|ย้าย\s*partner|เปลี่ยน\s*partner|เปลี่ยนพาร์ทเนอร์|ย้ายบัญชีเดิม|โปรไฟล์เดิม|บัญชีเดิม|ย้ายครับ|แบบแรก)",
    re.IGNORECASE,
)
EXNESS_NEW_PREF_RE = re.compile(
    r"(?:เปิดบัญชีใหม่|เปิดใหม่|สมัครใหม่|ใช้อีเมลใหม่|อีเมลใหม่|เมลใหม่|เปิดพอร์ตใหม่|แบบสอง|แบบที่\s*2)",
    re.IGNORECASE,
)

# Common LuNar KB follow-up questions
GOLD_SYMBOL_QUESTION_RE = re.compile(r"(?:หาทอง|xauusd.*ไม่เจอ|ทอง.*ชื่ออะไร)", re.IGNORECASE)
PAYOUT_CHANNEL_QUESTION_RE = re.compile(
    r"(?:รีเบตเข้าที่ไหน|รีเบทเข้าที่ไหน|เงินคืนเข้ายังไง|จ่ายรีเบตยังไง|เช็คยอดรีเบตยังไง)",
    re.IGNORECASE,
)
OPEN_ORDERS_OBJECTION_RE = re.compile(
    r"(?:ติดออเดอร์|ออเดอร์ค้าง|มีเงินค้าง|ต้องปิดบัญชีเก่าไหม|ต้องถอนเงินก่อนไหม)",
    re.IGNORECASE,
)
MIGRATION_FAILED_RE = re.compile(
    r"(?:ย้ายไม่ได้|ระบบบอกว่าย้ายไม่ได้|ไม่ผ่านการย้าย|not\s+eligible)",
    re.IGNORECASE,
)

MT5_ID_RE = re.compile(r"(?<!\d)(\d{6,10})(?!\d)")
KNOWN_NON_ACCOUNT_NUMBERS = {"769658"}


@dataclass(frozen=True)
class NormalizedMessage:
    direction: str  # "in" | "out"
    text: str
    is_text: bool = True
    has_image: bool = False
    has_video: bool = False


@dataclass(frozen=True)
class Turn:
    direction: str  # "in" | "out"
    messages: tuple[NormalizedMessage, ...]
    text: str


@dataclass
class ConversationFacts:
    intent: str | None = None          # "rebate" | "vip" | "ea" | "open_account"
    colliding_intents: bool = False
    broker: str | None = None          # "xm" | "exness" | "other"
    has_received_rebate_before: bool | None = None
    admin_already_passed_rebate_q: bool = False
    has_existing_account: bool | None = None
    has_trading_experience: bool | None = None
    exness_route_preference: str | None = None  # "migrate" | "new_account"
    mt5_id: str | None = None
    steps_already_sent: bool = False
    verified_already: bool = False
    consecutive_admin_questions: int = 0


@dataclass(frozen=True)
class LunarDecision:
    action: str                        # "reply" | "skip" | "needs_human"
    stage: str
    reply_text: str = ""
    reason: str = ""
    broker: str = ""
    intent: str = ""
    mt5_id: str = ""
    facts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "stage": self.stage,
            "reply_text": self.reply_text,
            "reason": self.reason,
            "broker": self.broker,
            "intent": self.intent,
            "mt5_id": self.mt5_id,
            "facts": dict(self.facts),
        }


def clean_bubble_text(raw: str) -> str:
    """Strip TikTok unsupported-message placeholders and reply-quote prefixes."""
    if not raw:
        return ""
    text = UNSUPPORTED_TIKTOK_MSG_RE.sub("", str(raw))
    text = REPLY_QUOTE_PREFIX_RE.sub("", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def normalize_messages(messages: Sequence[Any]) -> list[NormalizedMessage]:
    """Accept ThreadMessage objects or dicts from live probes / tests."""
    out: list[NormalizedMessage] = []
    for item in messages:
        if isinstance(item, NormalizedMessage):
            out.append(item)
            continue
        if isinstance(item, Mapping):
            raw_dir = str(item.get("direction") or item.get("side") or item.get("role") or "in").lower()
            direction = "out" if raw_dir in ("out", "self", "assistant", "admin") else "in"
            has_img = bool(item.get("has_image") or item.get("hasImg"))
            has_vid = bool(item.get("has_video") or item.get("hasVid"))
            # Prefer explicit chat text field when present; never mistake a shared video author
            # (when text == "" and hasVid == True) for typed customer text.
            if "text" in item and (item.get("text") or has_vid or has_img or "rawText" in item):
                raw_txt = "" if (has_vid and not item.get("text")) else str(item.get("text") or "")
            else:
                raw_txt = str(item.get("text") or item.get("content") or "")
            cleaned = clean_bubble_text(raw_txt)
            is_txt = bool(item.get("is_text", bool(cleaned) and not has_img and not has_vid))
            out.append(
                NormalizedMessage(
                    direction=direction,
                    text=cleaned,
                    is_text=is_txt,
                    has_image=has_img,
                    has_video=has_vid,
                )
            )
            continue
        # ThreadMessage dataclass from tools.bl_dm.browser
        raw_dir = str(getattr(item, "direction", "in")).lower()
        direction = "out" if raw_dir in ("out", "self") else "in"
        has_img = bool(getattr(item, "has_image", False))
        has_vid = bool(getattr(item, "has_video", False))
        is_txt = bool(getattr(item, "is_text", True))
        raw_txt = str(getattr(item, "text", "") or "")
        cleaned = clean_bubble_text(raw_txt)
        out.append(
            NormalizedMessage(
                direction=direction,
                text=cleaned,
                is_text=is_txt and bool(cleaned),
                has_image=has_img,
                has_video=has_vid,
            )
        )
    return out


def group_turns(messages: Sequence[NormalizedMessage]) -> list[Turn]:
    turns: list[Turn] = []
    for msg in messages:
        if turns and turns[-1].direction == msg.direction:
            prev = turns[-1]
            combined_msgs = prev.messages + (msg,)
            combined_txt = "\n".join(m.text for m in combined_msgs if m.text).strip()
            turns[-1] = Turn(direction=msg.direction, messages=combined_msgs, text=combined_txt)
        else:
            turns.append(Turn(direction=msg.direction, messages=(msg,), text=msg.text.strip()))
    return turns


def _detect_broker_in_text(text: str) -> str | None:
    has_exness = bool(EXNESS_RE.search(text))
    has_xm = bool(XM_RE.search(text))
    if has_exness and not has_xm:
        return "exness"
    if has_xm and not has_exness:
        return "xm"
    if has_exness and has_xm:
        # Take whichever broker was named most recently in the text
        ex_pos = max(m.start() for m in EXNESS_RE.finditer(text))
        xm_pos = max(m.start() for m in XM_RE.finditer(text))
        return "exness" if ex_pos > xm_pos else "xm"
    if OTHER_BROKER_RE.search(text):
        return "other"
    return None


def _extract_mt5_id(text: str) -> str | None:
    for match in MT5_ID_RE.finditer(text):
        candidate = match.group(1)
        if candidate in KNOWN_NON_ACCOUNT_NUMBERS:
            continue
        return candidate
    return None


def extract_conversation_facts(turns: Sequence[Turn]) -> ConversationFacts:
    """Derive cumulative conversation state across all turns (never re-ask answered facts)."""
    facts = ConversationFacts()
    prev_admin_text = ""

    for idx, turn in enumerate(turns):
        t = turn.text.strip()
        if turn.direction == "out":
            prev_admin_text = t
            if QUESTION_CLAUSE_RE.search(t):
                facts.consecutive_admin_questions += 1
            else:
                facts.consecutive_admin_questions = 0
            # Detect if admin already asked about a specific broker (e.g. "มีบัญชี XM อยู่แล้วไหมครับ")
            if facts.broker is None:
                b = _detect_broker_in_text(t)
                if b in ("xm", "exness"):
                    facts.broker = b
            if ADMIN_ASKED_HAS_ACCOUNT_RE.search(t) or ADMIN_ASKED_EXNESS_PREF_RE.search(t):
                facts.admin_already_passed_rebate_q = True
            if any(
                kw in t
                for kw in (
                    "ส่งเลข MT5",
                    "ช่องรหัสพันธมิตร",
                    "เปลี่ยน Partner",
                    "สมัครเปิดบัญชี",
                )
            ):
                facts.steps_already_sent = True
            if "อยู่ในระบบรับรีเบตแล้ว" in t or "ยืนยันบัญชี" in t:
                facts.verified_already = True
            continue

        # Peer ("in") turn
        if not t:
            continue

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
            elif has_open and facts.intent is None:
                facts.intent = "open_account"

        b = _detect_broker_in_text(t)
        if b is not None:
            facts.broker = b
            if b in ("xm", "exness"):
                facts.has_trading_experience = True

        # Rebate history detection (explicit OR contextual answer to Q2)
        if NO_REBATE_HISTORY_EXPLICIT_RE.search(t):
            facts.has_received_rebate_before = False
        elif HAS_REBATE_HISTORY_EXPLICIT_RE.search(t):
            facts.has_received_rebate_before = True
        elif prev_admin_text and ADMIN_ASKED_REBATE_HISTORY_RE.search(prev_admin_text):
            if SHORT_NO_RE.match(t) or "ไม่เคย" in t or "ยัง" in t:
                facts.has_received_rebate_before = False
            elif SHORT_YES_RE.match(t) or "เคย" in t:
                facts.has_received_rebate_before = True

        # Existing account detection (explicit OR contextual answer to admin's prior question)
        if NO_ACCOUNT_EXPLICIT_RE.search(t):
            facts.has_existing_account = False
        elif HAS_ACCOUNT_EXPLICIT_RE.search(t):
            facts.has_existing_account = True
            facts.has_trading_experience = True
        elif prev_admin_text and ADMIN_ASKED_HAS_ACCOUNT_RE.search(prev_admin_text):
            if SHORT_NO_RE.match(t) or "ยังไม่มี" in t or "ไม่มี" in t:
                facts.has_existing_account = False
            elif SHORT_YES_RE.match(t) or t.startswith("มี"):
                facts.has_existing_account = True
                facts.has_trading_experience = True
        elif prev_admin_text and ADMIN_ASKED_EXPERIENCE_RE.search(prev_admin_text):
            if SHORT_NO_RE.match(t) or "ไม่เคย" in t or "มือใหม่" in t:
                facts.has_trading_experience = False
                if facts.has_existing_account is None:
                    facts.has_existing_account = False
            elif SHORT_YES_RE.match(t) or "เคย" in t:
                facts.has_trading_experience = True

        # Exness migration vs new-account preference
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

        # Default intent on Black Liquidity TikTok when customer names XM/Exness directly
        if facts.intent is None and facts.broker in ("xm", "exness"):
            facts.intent = "rebate"

        acct = _extract_mt5_id(t)
        if acct:
            facts.mt5_id = acct

    return facts


def count_questions(text: str) -> int:
    if not text:
        return 0
    return len(QUESTION_CLAUSE_RE.findall(text))


def validate_lunar_reply(text: str) -> list[str]:
    """Hard post-generation validator enforcing all MoonieX LuNar + HumanVoice rules."""
    violations: list[str] = []
    if not text or not text.strip():
        return ["empty_reply"]
    if len(text) > 300:
        violations.append(f"exceeds_300_chars:{len(text)}")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) > 3:
        violations.append(f"exceeds_3_lines:{len(lines)}")
    if EMOJI_RE.search(text):
        violations.append("contains_emoji")
    for g in BANNED_SOCIAL_GLYPHS:
        if g in text:
            violations.append(f"banned_glyph:U+{ord(g):04X}")
    if FOREIGN_SCRIPT_RE.search(text):
        violations.append("foreign_script_leak")
    for nick in LEAKED_NICKNAMES:
        if nick in text:
            violations.append(f"leaked_nickname:{nick}")
    for rx in BROKER_PLATFORM_PATTERNS:
        if rx.search(text):
            violations.append("broker_platform_confusion")
    q_count = count_questions(text)
    if q_count > 1:
        violations.append(f"too_many_questions:{q_count}")
    if re.search(r"\{\s*[a-zA-Z0-9_]+\s*\}", text):
        violations.append("unresolved_placeholder")
    return violations


def _resolve_vars(private_vars: Mapping[str, str] | None) -> dict[str, str]:
    raw = dict(private_vars or {})
    xm_rebate = (raw.get("xm_rebate_code") or raw.get("xm_code") or "{xm_rebate_code}").strip()
    xm_vip_new = (raw.get("xm_vip_new_code") or xm_rebate).strip()
    xm_vip_existing = (raw.get("xm_vip_existing_code") or xm_rebate).strip()
    xm_link = (raw.get("xm_link") or "{xm_link}").strip()
    exness_link = (raw.get("exness_link") or "{exness_link}").strip()
    exness_partner_link = (raw.get("exness_partner_link") or "").strip()
    exness_partner_id = (raw.get("exness_partner_id") or "{exness_partner_id}").strip()
    exness_partner_code = (
        raw.get("exness_partner_code")
        or (exness_partner_link.rstrip("/").rsplit("/", 1)[-1].split("?")[0] if "/a/" in exness_partner_link else "")
        or exness_partner_id
    ).strip()
    link_delivery_mode = (raw.get("link_delivery_mode") or "direct_link").strip().lower()
    vip_link = (raw.get("vip_link") or "").strip()
    line_oa_link = (raw.get("line_oa_link") or "").strip()
    xm_existing_video_url = (raw.get("xm_existing_video_url") or "").strip()
    xm_new_video_url = (raw.get("xm_new_video_url") or "").strip()
    xm_payout_video_url = (raw.get("xm_payout_video_url") or "").strip()
    exness_migrate_video_url = (raw.get("exness_migrate_video_url") or "").strip()
    exness_new_video_url = (raw.get("exness_new_video_url") or "").strip()
    return {
        "xm_rebate_code": xm_rebate,
        "xm_code": xm_rebate,
        "xm_vip_new_code": xm_vip_new,
        "xm_vip_existing_code": xm_vip_existing,
        "xm_link": xm_link,
        "exness_link": exness_link,
        "exness_partner_link": exness_partner_link,
        "exness_partner_id": exness_partner_id,
        "exness_partner_code": exness_partner_code,
        "link_delivery_mode": link_delivery_mode,
        "vip_link": vip_link,
        "line_oa_link": line_oa_link,
        "xm_existing_video_url": xm_existing_video_url,
        "xm_new_video_url": xm_new_video_url,
        "xm_payout_video_url": xm_payout_video_url,
        "exness_migrate_video_url": exness_migrate_video_url,
        "exness_new_video_url": exness_new_video_url,
    }


def verify_mt5_via_partner_api(
    broker: str,
    account_id: str,
    *,
    base_url: str | None = None,
    bearer_token: str | None = None,
    timeout_s: float = 8.0,
) -> bool | None:
    """Call ClaudeFlow's internal Partner Lookup HTTP API (GET /internal/sompong/partner/lookup).

    Returns True if the account is found under MoonieX's partner network, False if the lookup
    succeeded and returned 0 matching rows, or None if the API is not configured or unreachable.
    Never fabricates a verification result.
    """
    url_root = (base_url or os.environ.get("LUNAR_PARTNER_API_URL") or "").strip().rstrip("/")
    token = (bearer_token or os.environ.get("SOMPONG_INTERNAL_BEARER") or "").strip()
    if not url_root or not token or broker not in ("xm", "exness"):
        return None
    qs = urllib.parse.urlencode({"broker": broker, "account": account_id})
    req = urllib.request.Request(
        f"{url_root}/internal/sompong/partner/lookup?{qs}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    accounts = payload.get("accounts")
    if not isinstance(accounts, list):
        return None
    return len(accounts) > 0


def plan_lunar_turn(
    messages: Sequence[Any],
    *,
    private_vars: Mapping[str, str] | None = None,
    mt5_verifier: Callable[[str, str], bool | None] | None = None,
) -> LunarDecision:
    """Plan the next MoonieX LuNar Agent action for a TikTok DM conversation."""
    norm = normalize_messages(messages)
    turns = group_turns(norm)
    if not turns:
        return LunarDecision(action="skip", stage="empty_thread", reason="no_messages")

    last_turn = turns[-1]
    if last_turn.direction == "out":
        return LunarDecision(action="skip", stage="awaiting_peer", reason="last_turn_is_admin")

    peer_text = last_turn.text.strip()
    latest_has_image = any(m.has_image for m in last_turn.messages)
    latest_has_video = any(m.has_video for m in last_turn.messages)

    # Media-only turn with no typed text (e.g. shared idol clip or bare photo) -> never guess
    if not peer_text:
        reason = "image" if latest_has_image else ("video" if latest_has_video else "unsupported_media")
        return LunarDecision(action="needs_human", stage="media_only", reason=reason)

    # Foreign-only text with zero Thai/English intent (e.g. accidental foreign caption)
    if FOREIGN_SCRIPT_RE.search(peer_text) and not re.search(r"[ก-๙a-zA-Z]", peer_text):
        return LunarDecision(action="needs_human", stage="foreign_unmatched", reason="foreign_script")

    v = _resolve_vars(private_vars)
    facts = extract_conversation_facts(turns)
    had_admin_turn = any(t.direction == "out" for t in turns)
    greet = "" if had_admin_turn else "สวัสดีครับ "

    facts_summary = {
        "intent": facts.intent,
        "broker": facts.broker,
        "has_received_rebate_before": facts.has_received_rebate_before,
        "has_existing_account": facts.has_existing_account,
        "exness_route_preference": facts.exness_route_preference,
        "mt5_id": facts.mt5_id,
        "had_admin_turn": had_admin_turn,
    }

    # 1. Business / Sponsor / Request for real human -> escalate cleanly
    if SPONSOR_OR_HUMAN_RE.search(peer_text):
        return LunarDecision(
            action="needs_human",
            stage="escalate_human",
            reason="sponsor_or_human_requested",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 2. Image / Screenshot fallback rule on TikTok DM -> ask for typed MT5 / details (or optional line_oa_link)
    if SCREENSHOT_INTENT_RE.search(peer_text) or (latest_has_image and not facts.intent and not facts.broker):
        if v["line_oa_link"] and v["link_delivery_mode"] != "bio_link":
            reply = (
                f"ในแชท TikTok ส่งรูปไม่ได้ครับ รบกวนทักมาที่ {v['line_oa_link']} ได้เลยครับ\n"
                f"แจ้งว่ามาจาก TikTok เดี๋ยวแอดมินดูต่อให้ทันทีครับ"
            )
        else:
            reply = (
                "ในแชท TikTok ส่งรูปไม่ได้ครับ รบกวนพิมพ์เลขบัญชี MT5 หรือข้อความบนหน้าจอแจ้งมาในแชทนี้ได้เลยครับ\n"
                "เดี๋ยวแอดมินช่อง Black Liquidity เช็คต่อให้ทันทีครับ"
            )
        return LunarDecision(
            action="reply",
            stage="tiktok_image_fallback",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 3. Self-identity question ("คุณคือใคร / ชื่ออะไร") — isolated Black Liquidity admin persona
    if SELF_ID_RE.search(peer_text):
        reply = "ผมเป็นแอดมินช่อง Black Liquidity ครับ ดูแลเรื่องสิทธิ์คืนค่าสเปรด การตั้งค่าพอร์ต และห้องวงในของช่องครับ"
        return LunarDecision(
            action="reply",
            stage="self_identity",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 4. Bare ack / Thanks handling (lunar-behavior-checks.js + CTA_POLICY_TH Step 2/5)
    if BARE_ACK_RE.match(peer_text):
        return LunarDecision(
            action="skip",
            stage="bare_ack",
            reason="bare_acknowledgement",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )
    if THANKS_CLOSURE_RE.match(peer_text):
        if facts.verified_already:
            reply = "ยินดีครับ ถ้าติดตรงไหนในกลุ่มหรือเรื่องรีเบต ทักแจ้งแอดมินได้ตลอดเลยครับ"
        else:
            reply = "ยินดีครับ ถ้าติดขั้นตอนไหนหรือเปิดบัญชีเสร็จแล้ว ส่งเลข MT5 ID มาให้แอดมินตรวจได้ตลอดครับ"
        return LunarDecision(
            action="reply",
            stage="gratitude_close",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 5. Stage 4 — Customer sent an MT4/MT5 Account ID -> VERIFY_MT5_ACCOUNT flow
    latest_mt5 = _extract_mt5_id(peer_text) or (facts.mt5_id if facts.broker and not facts.verified_already else None)
    if latest_mt5:
        if facts.broker not in ("xm", "exness"):
            reply = f"เลขบัญชี {latest_mt5} เป็นของโบรกไหนครับ XM หรือ Exness ครับ"
            return LunarDecision(
                action="reply",
                stage="stage4_ask_broker_for_mt5",
                reply_text=reply,
                mt5_id=latest_mt5,
                intent=facts.intent or "",
                facts=facts_summary,
            )
        verifier = mt5_verifier or verify_mt5_via_partner_api
        verified = verifier(facts.broker, latest_mt5)
        if verified is True:
            if facts.intent == "vip" and v["vip_link"] and v["link_delivery_mode"] != "bio_link":
                reply = (
                    f"ยืนยันบัญชี {latest_mt5} เรียบร้อยครับ กดเข้ากลุ่ม VIP ได้ที่ {v['vip_link']} เลยครับ\n"
                    f"เข้าแล้วตั้งชื่อเป็น {facts.broker.upper()}/{latest_mt5}/ชื่อเล่น นะครับ"
                )
            elif facts.intent == "vip":
                reply = (
                    f"ยืนยันบัญชี {latest_mt5} ภายใต้พาร์ทเนอร์เรียบร้อยครับ\n"
                    f"เดี๋ยวแอดมินช่อง Black Liquidity ส่งทางเข้าห้องวงในให้ในแชทนี้ครับ"
                )
            else:
                reply = f"ยืนยันบัญชี {latest_mt5} เรียบร้อยครับ บัญชีนี้อยู่ในระบบรับรีเบตแล้ว ใช้เทรดได้เลยครับ"
            return LunarDecision(
                action="reply",
                stage="stage5_verified_confirmed",
                reply_text=reply,
                broker=facts.broker,
                intent=facts.intent or "rebate",
                mt5_id=latest_mt5,
                facts=facts_summary,
            )
        if verified is False:
            reply = (
                f"ตรวจเลขบัญชี {latest_mt5} แล้วยังไม่พบในระบบพาร์ทเนอร์ครับ\n"
                f"รบกวนเช็คอีกครั้งว่าเปิดบัญชี MT5 ใหม่หลังผูกพาร์ทเนอร์หรือใส่รหัสครบถ้วนไหมครับ"
            )
            return LunarDecision(
                action="reply",
                stage="stage4_verify_not_found",
                reply_text=reply,
                broker=facts.broker,
                intent=facts.intent or "rebate",
                mt5_id=latest_mt5,
                facts=facts_summary,
            )
        # Partner API unavailable / dry-run -> hand off for verification without faking confirmation
        return LunarDecision(
            action="needs_human",
            stage="stage4_verify_pending_api",
            reason=f"verify_mt5:{facts.broker}:{latest_mt5}",
            broker=facts.broker,
            intent=facts.intent or "rebate",
            mt5_id=latest_mt5,
            facts=facts_summary,
        )

    # 6. Specific LuNar KB follow-up questions mid-conversation
    if GOLD_SYMBOL_QUESTION_RE.search(peer_text):
        reply = "ใน XM ทองคำจะใช้ชื่อสัญลักษณ์ GOLD ครับ ส่วนใน Exness จะใช้ชื่อ XAUUSD ครับ"
        return LunarDecision(
            action="reply",
            stage="kb_gold_symbol",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    if PAYOUT_CHANNEL_QUESTION_RE.search(peer_text):
        if facts.broker == "xm":
            if v["link_delivery_mode"] == "bio_link":
                reply = (
                    "ของ XM ยอดรีเบตเข้ากระเป๋า MyWallet ทุกเช้า "
                    "ดูวิธีโอนเข้าพอร์ต MT5 ได้ที่คลิปหน้าช่องเรื่อง วิธีโอนเงินคืน เข้าพอร์ต MT5 เลยครับ"
                )
            else:
                base_line = "ของ XM ยอดรีเบตเข้ากระเป๋า MyWallet ทุกเช้า โอนเข้าพอร์ต MT5 หรือถอนออกได้เลยครับ"
                reply = f"{v['xm_payout_video_url']}\n{base_line}" if v["xm_payout_video_url"] else base_line
        elif facts.broker == "exness":
            reply = "ของ Exness ยอดรีเบตจะโอนเข้าบัญชีเทรดอัตโนมัติในช่วงเช้าของทุกวันครับ"
        else:
            reply = "ของ Exness รีเบตเข้าพอร์ตเทรดอัตโนมัติทุกเช้า ส่วนของ XM จะเข้ากระเป๋า MyWallet ในหน้าสมาชิกครับ"
        return LunarDecision(
            action="reply",
            stage="kb_payout_channel",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    if OPEN_ORDERS_OBJECTION_RE.search(peer_text):
        reply = (
            "บัญชีเก่าที่มีออเดอร์หรือเงินค้างอยู่ไม่ต้องปิดและไม่ต้องถอนก่อนครับ\n"
            "เปิดบัญชีใหม่เพิ่มแล้วเทรดในบัญชีใหม่ที่ผูกพาร์ทเนอร์ได้เลย บัญชีเดิมไม่กระทบครับ"
        )
        return LunarDecision(
            action="reply",
            stage="kb_open_orders_reassurance",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    if MIGRATION_FAILED_RE.search(peer_text):
        if facts.broker == "exness":
            if v["link_delivery_mode"] == "bio_link":
                reply = (
                    "ถ้าระบบแจ้งว่าย้ายไม่ได้ แนะนำใช้อีเมลใหม่กดสมัคร Exness ผ่านลิงก์หน้าโปรไฟล์ช่องเราแทนได้เลยครับ\n"
                    "ใช้ชื่อ เบอร์ และบัตรประชาชนเดิมได้ปกติ เปิด MT5 Standard เสร็จแล้วส่งเลขบัญชีมาตรวจครับ"
                )
            else:
                reply = (
                    f"ถ้าระบบแจ้งว่าย้ายไม่ได้ แนะนำใช้อีเมลใหม่สมัครผ่าน {v['exness_link']} แทนได้เลยครับ\n"
                    f"ใช้ชื่อ เบอร์ และบัตรประชาชนเดิมได้ปกติ เปิด MT5 Standard เสร็จแล้วส่งเลขบัญชีมาตรวจครับ"
                )
        else:
            reply = "ถ้าย้ายบัญชีเดิมไม่ได้ แนะนำเปิดบัญชีใหม่เพิ่มอีก 1 บัญชีแล้วส่งเลข MT5 ID มาให้แอดมินตรวจครับ"
        return LunarDecision(
            action="reply",
            stage="kb_migration_failed_fallback",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 7. Stage 0 — Intent Disambiguation when ambiguous or multiple intents collide
    if facts.colliding_intents:
        reply = f"{greet}สนใจทำเรื่องรับรีเบตเงินคืนต่อล็อตก่อน หรือเข้ากลุ่ม VIP ก่อนครับ"
        return LunarDecision(
            action="reply",
            stage="stage0_intent_disambig",
            reply_text=reply,
            broker=facts.broker or "",
            facts=facts_summary,
        )

    if facts.intent is None and facts.broker is None:
        # Only respond to greetings / clear trading interest; otherwise flag needs_human instead of guessing
        if re.search(r"(?:สวัสดี|ทัก|สนใจ|สอบถาม|แอดมิน|ขอข้อมูล|ช่วยแนะนำ|เทรด|forex|ทอง)", peer_text, re.IGNORECASE):
            reply = f"{greet}สนใจสอบถามเรื่องรับรีเบตเงินคืนต่อล็อต หรือเข้ากลุ่ม VIP ครับ"
            return LunarDecision(
                action="reply",
                stage="stage0_qualify_topic",
                reply_text=reply,
                facts=facts_summary,
            )
        return LunarDecision(
            action="needs_human",
            stage="unmatched_intent",
            reason="no_lunar_intent",
            facts=facts_summary,
        )

    # 8. Out-of-network broker -> ask if they also have XM or Exness (LuNar rule #8)
    if facts.broker == "other":
        reply = f"{greet}ตอนนี้ระบบรีเบตของเราดูแลเฉพาะ XM กับ Exness ครับ มีบัญชี XM หรือ Exness อยู่บ้างไหมครับ"
        return LunarDecision(
            action="reply",
            stage="stage1_other_broker_check",
            reply_text=reply,
            broker="other",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 9. Stage 1 — Intent known, Broker NOT yet known -> ask 1 qualifying question
    if facts.broker is None:
        if facts.intent == "vip" and facts.has_trading_experience is None:
            reply = f"{greet}เคยเทรด Forex มาก่อนไหมครับ"
            return LunarDecision(
                action="reply",
                stage="stage1_vip_qualify_experience",
                reply_text=reply,
                intent="vip",
                facts=facts_summary,
            )
        if facts.intent == "ea" and facts.has_trading_experience is None:
            reply = f"{greet}เคยใช้งาน EA เทรดอัตโนมัติมาก่อนไหมครับ"
            return LunarDecision(
                action="reply",
                stage="stage1_ea_qualify_experience",
                reply_text=reply,
                intent="ea",
                facts=facts_summary,
            )
        if facts.has_existing_account is False or facts.has_trading_experience is False:
            # Beginner with no broker yet -> LuNar rule #5: recommend XM first (1 broker only, ask before link)
            xm_code = v["xm_vip_new_code"] if facts.intent == "vip" else v["xm_rebate_code"]
            if facts.consecutive_admin_questions >= 3:
                if v["link_delivery_mode"] == "bio_link":
                    step_line = "สำหรับมือใหม่แนะนำเริ่มกับ XM เปิดบัญชี MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง แล้วส่งเลข MT5 มาเช็กครับ"
                    bubbles = [step_line, xm_code]
                else:
                    step_line = f"สำหรับมือใหม่แนะนำเริ่มกับ XM สมัครที่ {v['xm_link']} เลือก MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง แล้วส่งเลข MT5 มาเช็กครับ"
                    bubbles = [b for b in (v["xm_new_video_url"], step_line, xm_code) if b]
                reply = "\n".join(bubbles)
                return LunarDecision(
                    action="reply",
                    stage="stage3c_xm_new_beginner_direct",
                    reply_text=reply,
                    broker="xm",
                    intent=facts.intent or "rebate",
                    facts=facts_summary,
                )
            reply = "ถ้ายังไม่มีพอร์ต แนะนำเริ่มกับ XM ก่อนครับ เปิดง่ายและรับรีเบตคืนทุกออเดอร์ ให้ส่งวิธีสมัครเลยไหมครับ"
            return LunarDecision(
                action="reply",
                stage="stage1_recommend_xm_beginner",
                reply_text=reply,
                broker="xm",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        reply = f"{greet}ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"
        return LunarDecision(
            action="reply",
            stage="stage1_identify_broker",
            reply_text=reply,
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 9b. Stage 1B — Rebate History Rapport Question (Q2 of CEO's 3-5 turn conversational flow)
    if (
        (facts.intent or "rebate") == "rebate"
        and facts.has_received_rebate_before is None
        and not facts.admin_already_passed_rebate_q
        and facts.has_existing_account is not False
    ):
        reply = f"{greet}เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ"
        return LunarDecision(
            action="reply",
            stage="stage1b_qualify_rebate_history",
            reply_text=reply,
            broker=facts.broker,
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 10. Stage 2 — Broker & Rebate History known, Existing-Account status unknown -> warm reassurance + Q3
    if facts.has_existing_account is None:
        broker_label = "XM" if facts.broker == "xm" else "Exness"
        warm = "ได้ครับ เดี๋ยวผมช่วยดูให้ครับ " if had_admin_turn else greet
        reply = f"{warm}ตอนนี้มีบัญชี {broker_label} อยู่แล้ว หรือยังไม่มีบัญชีครับ"
        return LunarDecision(
            action="reply",
            stage="stage2_qualify_existing_account",
            reply_text=reply,
            broker=facts.broker,
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 11. Stage 3A — Exness + Existing Account (MIGRATION-V2 CASE A)
    if facts.broker == "exness" and facts.has_existing_account is True:
        partner_target = (
            f"ลิงก์พาร์ทเนอร์ {v['exness_partner_link']}"
            if v["exness_partner_link"]
            else f"Partner ID {v['exness_partner_id']}"
        )
        if facts.exness_route_preference is None:
            if facts.consecutive_admin_questions >= 4:
                if v["link_delivery_mode"] == "bio_link":
                    reply = (
                        "เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ตพิมพ์ เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ\n"
                        "คัดลอกลิงก์พาร์ทเนอร์ Exness จากหน้าโปรไฟล์ช่องเราไปวาง พออนุมัติเปิด MT5 ใหม่ส่งเลขมาตรวจครับ"
                    )
                else:
                    reply = (
                        f"ของ Exness ย้ายพาร์ทเนอร์ได้โดยเข้าหน้าสมาชิก กดแชทสีเหลืองพิมพ์ เปลี่ยน Partner\n"
                        f"กรอกเหตุผล รีเบท และใส่{partner_target} พออนุมัติเปิด MT5 ใหม่แล้วส่งเลขมาตรวจครับ"
                    )
                return LunarDecision(
                    action="reply",
                    stage="stage3a_exness_migrate_after_q_cap",
                    reply_text=reply,
                    broker="exness",
                    intent=facts.intent or "rebate",
                    facts=facts_summary,
                )
            reply = (
                f"{greet}ของ Exness ทำรับรีเบตได้ 2 แบบครับ "
                f"สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"
            )
            return LunarDecision(
                action="reply",
                stage="stage3a_exness_ask_migrate_vs_new",
                reply_text=reply,
                broker="exness",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        if facts.exness_route_preference == "migrate":
            if v["link_delivery_mode"] == "bio_link":
                reply = (
                    "เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ตพิมพ์ เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ\n"
                    "คัดลอกลิงก์พาร์ทเนอร์ Exness จากลิงก์หน้าโปรไฟล์ช่องเราไปวาง อนุมัติแล้วเปิด MT5 ใหม่ส่งเลขมาตรวจครับ"
                )
            elif v["exness_partner_link"]:
                reply = (
                    f"เข้าหน้าสมาชิก Exness กดแชทสีเหลืองมุมขวาล่าง พิมพ์ เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ\n"
                    f"ช่องพาร์ทเนอร์ใหม่ใส่ {v['exness_partner_link']} พออนุมัติ 1 ถึง 3 วัน เปิด MT5 ใหม่ส่งเลขมาตรวจครับ"
                )
            else:
                reply = (
                    f"เข้าลิงก์ {v['exness_link']} กดแชทสีเหลืองมุมขวาล่าง พิมพ์ เปลี่ยน Partner ครับ\n"
                    f"กรอกเหตุผล รีเบท กับ Partner ID {v['exness_partner_id']} พออนุมัติ 1 ถึง 3 วัน เปิด MT5 ใหม่ส่งเลขมาตรวจครับ"
                )
            return LunarDecision(
                action="reply",
                stage="stage3a_exness_migrate_steps",
                reply_text=reply,
                broker="exness",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        # facts.exness_route_preference == "new_account"
        if v["link_delivery_mode"] == "bio_link":
            reply = (
                "ใช้ชื่อ เบอร์ และบัตรเดิมได้เลยครับ แค่ใช้อีเมลใหม่กดสมัคร Exness ผ่านลิงก์หน้าโปรไฟล์ช่องเรา\n"
                "เปิดบัญชี MT5 Standard ได้เลย บัญชีเก่าไม่ต้องปิดครับ เสร็จแล้วส่งเลข MT5 ID มาให้แอดมินตรวจครับ"
            )
        else:
            reply = (
                f"ใช้ชื่อ เบอร์ และบัตรเดิมได้เลยครับ แค่ใช้อีเมลใหม่สมัครผ่าน {v['exness_link']}\n"
                f"เปิดบัญชี MT5 Standard ได้เลย บัญชีเก่าไม่ต้องปิดครับ เสร็จแล้วส่งเลข MT5 ID มาให้แอดมินตรวจครับ"
            )
        return LunarDecision(
            action="reply",
            stage="stage3a_exness_new_email_steps",
            reply_text=reply,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 12. Stage 3B — XM + Existing Account (MINIMAL step + pinned clip ref or URL + 100% standalone code bubble)
    if facts.broker == "xm" and facts.has_existing_account is True:
        xm_code = v["xm_vip_existing_code"] if facts.intent == "vip" else v["xm_rebate_code"]
        if v["link_delivery_mode"] == "bio_link":
            # Non-mutual TikTok DM blocks any https:// URL (even internal tiktok.com/video/... links).
            # Reference the pinned tutorial clip title on @black_liquidity's profile + standalone code bubble.
            step_line = (
                "ดูคลิปปักหมุดหน้าช่องเรื่อง เปิดพอร์ตเพิ่ม รับเงินคืนรีเบต ได้เลยครับ "
                "ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"
            )
            bubbles = [step_line, xm_code]
        elif v["xm_existing_video_url"]:
            step_line = "ทำตามคลิปนี้ได้เลยครับ ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"
            bubbles = [v["xm_existing_video_url"], step_line, xm_code]
        else:
            step_line = "ล็อกอิน XM เดิม กดเปิดบัญชีจริงเพิ่ม MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"
            bubbles = [step_line, xm_code]
        reply = "\n".join(bubbles)
        return LunarDecision(
            action="reply",
            stage="stage3b_xm_existing_additional_account",
            reply_text=reply,
            broker="xm",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 13. Stage 3C — New User Registration (has_existing_account is False)
    if facts.broker == "exness":
        if v["link_delivery_mode"] == "bio_link":
            step_line = "กดลิงก์หน้าโปรไฟล์ช่อง @black_liquidity เลือกเปิดบัญชี Exness MT5 Standard เสร็จแล้วส่งเลข MT5 มาให้ผมเช็กครับ"
            bubbles = [step_line]
        else:
            step_line = f"สมัคร Exness ผ่านลิงก์ {v['exness_link']} เปิดบัญชีจริง MT5 Standard เสร็จแล้วส่งเลข MT5 มาให้ผมเช็กครับ"
            bubbles = [b for b in (v["exness_new_video_url"], step_line) if b]
        reply = "\n".join(bubbles)
        return LunarDecision(
            action="reply",
            stage="stage3c_exness_new_registration",
            reply_text=reply,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    xm_code = v["xm_vip_new_code"] if facts.intent == "vip" else v["xm_rebate_code"]
    if v["link_delivery_mode"] == "bio_link":
        step_line = "เข้าแอป XM เปิดบัญชีจริง MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"
        bubbles = [step_line, xm_code]
    else:
        step_line = f"สมัคร XM ที่ {v['xm_link']} เลือก MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาเช็กครับ"
        bubbles = [b for b in (v["xm_new_video_url"], step_line, xm_code) if b]
    reply = "\n".join(bubbles)
    return LunarDecision(
        action="reply",
        stage="stage3c_xm_new_registration",
        reply_text=reply,
        broker="xm",
        intent=facts.intent or "rebate",
        facts=facts_summary,
    )


def plan_lunar_followup(
    messages: Sequence[Any],
    *,
    followup_count: int = 0,
    elapsed_hours: float = 0.0,
) -> LunarDecision:
    """Plan a +24h (Follow-up #1) or +47h before-window-close (Follow-up #2, MAX 2) check-in.

    Hard rules (CEO 2026-12-18):
    - Never fires if the peer replied last (`direction != 'out'`) — caller also resets `followup_count = 0`.
    - Maximum 2 follow-ups total (`followup_count >= 2` -> permanent stop).
    - Follow-up #1 requires `elapsed_hours >= 24.0`; Follow-up #2 requires `elapsed_hours >= 47.0`
      (just before TikTok's 48-hour DM window locks).
    - Zero `https://` URLs, zero emojis, <= 1 question, isolated Black Liquidity admin voice.
    """
    norm = normalize_messages(messages)
    turns = group_turns(norm)
    if not turns:
        return LunarDecision(action="skip", stage="empty_thread", reason="no_messages")

    if turns[-1].direction != "out":
        return LunarDecision(action="skip", stage="peer_replied", reason="last_turn_is_peer")

    if followup_count >= 2:
        return LunarDecision(action="skip", stage="followup_cap_reached", reason="max_2_followups")

    facts = extract_conversation_facts(turns)
    facts_summary = {
        "intent": facts.intent,
        "broker": facts.broker,
        "steps_already_sent": facts.steps_already_sent,
        "verified_already": facts.verified_already,
        "followup_count": followup_count,
        "elapsed_hours": round(float(elapsed_hours), 2),
    }

    if facts.verified_already:
        return LunarDecision(
            action="skip",
            stage="already_verified",
            reason="verified_done",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    last_peer_turns = [t for t in turns if t.direction == "in" and t.text.strip()]
    if last_peer_turns:
        last_peer_text = last_peer_turns[-1].text.strip()
        if SPONSOR_OR_HUMAN_RE.search(last_peer_text) or THANKS_CLOSURE_RE.match(last_peer_text):
            return LunarDecision(
                action="skip",
                stage="closed_or_escalated",
                reason="no_followup_needed",
                broker=facts.broker or "",
                intent=facts.intent or "",
                facts=facts_summary,
            )

    if followup_count == 0:
        if elapsed_hours < 24.0:
            return LunarDecision(
                action="skip",
                stage="followup_wait_24h",
                reason="under_24h",
                broker=facts.broker or "",
                intent=facts.intent or "",
                facts=facts_summary,
            )
        if facts.steps_already_sent:
            reply = "สวัสดีครับ ลองทำตามขั้นตอนเปิดพอร์ตหรือผูกพาร์ทเนอร์ดูหรือยังครับ ติดตรงไหนทักให้ผมช่วยดูได้ครับ"
        elif facts.broker in ("xm", "exness"):
            reply = "สวัสดีครับ เรื่องรับเงินคืนสเปรดที่คุยค้างไว้ สะดวกให้ผมช่วยดูขั้นตอนต่อเลยไหมครับ"
        else:
            reply = "สวัสดีครับ เรื่องสิทธิ์คืนค่าสเปรดของช่อง ตอนนี้เทรดโบรกไหนอยู่ แจ้งให้ผมเช็กให้ได้นะครับ"
        return LunarDecision(
            action="reply",
            stage="followup_24h",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # followup_count == 1 -> final follow-up before TikTok 48h DM window closes (>= 47.0h)
    if elapsed_hours < 47.0:
        return LunarDecision(
            action="skip",
            stage="followup_wait_47h",
            reason="under_47h",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )
    if facts.steps_already_sent:
        reply = "ทักมาเช็กอีกรอบก่อนแชทปิดหน้าต่างครับ ถ้าเปิดพอร์ตเสร็จเมื่อไหร่ ส่งเลข MT5 มาให้ผมผูกสิทธิ์ได้ตลอดครับ"
    else:
        reply = "ทักมาเผื่อไว้รอบสุดท้ายครับ ถ้าพร้อมเช็กสิทธิ์คืนค่าสเปรดเมื่อไหร่ พิมพ์โบรกที่ใช้ทักมาได้ตลอดเลยครับ"
    return LunarDecision(
        action="reply",
        stage="followup_48h",
        reply_text=reply,
        broker=facts.broker or "",
        intent=facts.intent or "rebate",
        facts=facts_summary,
    )
