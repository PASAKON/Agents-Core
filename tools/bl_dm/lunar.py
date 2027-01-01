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

from tools.lunar_transcript import fit_transcript


def _peer_inbound_text(messages: Sequence[Any]) -> str:
    lines: list[str] = []
    for m in normalize_messages(messages):
        if m.direction == "in" and m.text:
            lines.append(m.text)
    return "\n".join(lines)


def _apply_outbound_facts_gate(
    decision: "LunarDecision",
    messages: Sequence[Any],
    *,
    channel_slug: str = "black_liquidity",
    author: str | None = None,
    facts_mode: str | None = None,
    row_id: int | str | None = None,
) -> "LunarDecision":
    out_bubbles = tuple(decision.bubbles) if decision.bubbles else ((decision.reply_text,) if decision.reply_text else ())
    if not out_bubbles or (decision.action != "reply" and not decision.bubbles):
        return decision
    from lib.care.outbound_facts import evaluate_outbound_facts

    gate = evaluate_outbound_facts(
        channel_slug,
        out_bubbles,
        customer_text=_peer_inbound_text(messages),
        row_id=row_id,
        author=author,
        mode=facts_mode,
    )
    if not gate["blocked"]:
        return decision
    reason = f"outbound_facts_blocked:{','.join(gate['safe_reasons'])}"
    if decision.action == "reply":
        return LunarDecision(
            action="needs_human",
            stage="escalate_outbound_facts",
            reply_text="",
            bubbles=(),
            reason=reason,
            broker=decision.broker,
            intent=decision.intent,
            mt5_id=decision.mt5_id,
            facts=decision.facts,
            tool_calls=decision.tool_calls,
            model_used=decision.model_used,
            crm_patch=decision.crm_patch,
        )
    return LunarDecision(
        action="needs_human",
        stage=decision.stage,
        reply_text="",
        bubbles=(),
        reason=f"{decision.reason}|{reason}" if decision.reason else reason,
        broker=decision.broker,
        intent=decision.intent,
        mt5_id=decision.mt5_id,
        facts=decision.facts,
        tool_calls=decision.tool_calls,
        model_used=decision.model_used,
        crm_patch=decision.crm_patch,
    )

# ── Sanitizers & Guards (ported from lunar-behavior-checks.js + check-post-text.sh) ──────────

UNSUPPORTED_TIKTOK_MSG_RE = re.compile(
    r"\[?\s*This message type isn['\u2019]t supported\.[^\]]*\]?"
    r"|We care about your safety\.\s*Media files can sometimes contain sensitive content\.",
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
    r"(?:\?|？|ไหม(?:ครับ|คะ|คับ)?|มั้ย(?:ครับ|คะ|คับ)?|มั๊ย(?:ครับ|คะ|คับ)?|"
    r"หรือยัง(?:ครับ|คะ)?|หรือเปล่า(?:ครับ|คะ)?|รึเปล่า(?:ครับ|คะ)?|"
    r"โบรกไหน(?:ครับ|คะ)?|โบรคไหน(?:ครับ|คะ)?|แบบไหน(?:ครับ|คะ)?|เรื่องไหน(?:ครับ|คะ)?|"
    r"หรือเปิดบัญชีใหม่[^\n]*ครับ|หรือยังไม่มีบัญชีครับ|หรือเข้ากลุ่ม\s*VIP(?:\s*ก่อน)?\s*ครับ)"
)

# Peer question / hesitation / concern detector (used to prevent locking affirmative choices on
# question turns and to escalate untaught questions instead of guessing or loop-repeating stages).
PEER_QUESTION_RE = re.compile(
    r"(?:\?|？|ไหม|มั้ย|มั๊ย|ไรมั้ย|ไรไหม|หรือเปล่า|รึเปล่า|หรือยัง|"
    r"ยังไง|อย่างไร|ทำไม|มีผล|ผลกระทบ|เสียอะไร|ต่างกัน|ดีไหม|ดีมั้ย|ดีมั๊ย|"
    r"เท่าไหร่|เท่าไร|กี่เปอร์เซ็น|กี่\s*%|ขั้นต่ำเท่าไหร่|ขั้นต่ำกี่|"
    r"ที่ไหน|ช่องทางไหน|เชนไหน|ตัวไหนดี|อันไหนดี|"
    r"(?:รีเบต|รีเบท|เงินคืน)ไม่เข้า|เช็คย้อนหลัง|เช็กย้อนหลัง)",
    re.IGNORECASE,
)

# Specific domain / concern / comparison / fee / rate questions that must NEVER enter a generic
# Turn-1 welcome prompt unless explicitly handled by a taught KB rule above.
UNTAUGHT_SPECIFIC_QUESTION_RE = re.compile(
    r"(?:ต่างกัน|มีผล|ผลกระทบ|กระทบ|เสียอะไร|เสียค่าธรรมเนียม|ค่าธรรมเนียม|"
    r"ถอนเงิน|ฝากเงิน|usdt|คริปโต|crypto|เชนไหน|ล็อตละ|ต่อ\s*lot\s*เท่าไหร่|"
    r"กี่ดอล|กี่บาท|กี่เปอร์เซ็น|กี่\s*%|ได้เท่าไหร่|คืนเท่าไหร่|"
    r"raw\s*spread|\bzero\b|\bpro\b|\bcent\b|leverage|เลเวอเรจ|สวอป|swap|"
    r"ทำไม|ดีไหม|ดีมั้ย|ดีมั๊ย|อันไหนดี|ตัวไหนดี|โบรกไหนดี|โบรคไหนดี|"
    r"(?:รีเบต|รีเบท|เงินคืน)ไม่เข้า|เช็คย้อนหลัง|เช็กย้อนหลัง)",
    re.IGNORECASE,
)

# Hard TikTok DM anti-ban guard (measured live 2026-12-18 14:54 TH): TikTok Web/App DM rejects
# delivery of ANY message containing a URL or bare domain (even without https://) with a
# Community Guidelines violation banner. Every stage must contain ZERO domains/URLs.
DOMAIN_OR_URL_RE = re.compile(
    r"(?:https?://|www\.|\b[a-z0-9-]+\.(?:com|net|org|io|co|ee|me|link|app|ly|gg|invalid)\b)",
    re.IGNORECASE,
)

DEFAULT_BL_XM_CODE = "898DY"
DEFAULT_BL_EXNESS_PARTNER_ID = "1076642734510546315"
DEFAULT_BL_LINE_OA_ID = "@484hmkqs"

_CHANNEL_DEFAULTS: dict[str, dict[str, str]] = {
    "black_liquidity": {
        "xm_code": DEFAULT_BL_XM_CODE,
        "exness_partner_id": DEFAULT_BL_EXNESS_PARTNER_ID,
        "line_oa_basic_id": DEFAULT_BL_LINE_OA_ID,
        "self_handle": "black_liquidity",
        "brand_name": "Black Liquidity",
        "agno_channel": "bl_tiktok_dm",
    },
    "mypasakon": {
        "xm_code": "",
        "exness_partner_id": "",
        "line_oa_basic_id": "@mooniex",
        "self_handle": "mypasakon",
        "brand_name": "MYPASAKON",
        "agno_channel": "mpk_tiktok_dm",
    },
}


def _channel_defaults(channel_slug: str | None = None) -> dict[str, str]:
    slug = str(channel_slug or "black_liquidity").strip().lower() or "black_liquidity"
    if slug in ("bl_tiktok_dm", "bl_dm", "bl"):
        slug = "black_liquidity"
    elif slug in ("mpk_tiktok_dm", "mpk_dm", "mpk"):
        slug = "mypasakon"
    found = _CHANNEL_DEFAULTS.get(slug)
    if found is not None:
        return dict(found)
    return {
        "xm_code": "",
        "exness_partner_id": "",
        "line_oa_basic_id": "",
        "self_handle": slug,
        "brand_name": slug,
        "agno_channel": f"{slug}_tiktok_dm",
    }

BARE_ACK_RE = re.compile(
    r"^(?:ครับ|คับ|ครับผม|ค่ะ|คะ|ค่า|จ้า|โอเค|โอเคร|ok|okay|เค|รับทราบ|เข้าใจแล้ว|ได้ครับ|ได้เลย)(?:ครับ|ค่ะ|นะ|นะครับ)?$",
    re.IGNORECASE,
)

THANKS_CLOSURE_RE = re.compile(
    r"^(?:ขอบคุณ(?:มาก)?|แต้งกิ้ว|thank\s*you|thanks|งั้นลองดูก่อน|เดี๋ยวกลับมาถามใหม่)(?:ครับ|ค่ะ|นะครับ|มากๆ)?$",
    re.IGNORECASE,
)

# 31 Dec 2026 CEO Coaching (#162 QG-20261231-0516-a4d9)
WARM_CLOSING_DM = "เยี่ยมครับ ติดตรงไหน ทักหาผมได้ตลอดนะครับ"
WARM_CLOSING_OA = "เยี่ยมครับ ติดตรงไหน ทักหาแอดมินได้ตลอดนะครับ"
_RESOLVED_CONFIRM_RE = re.compile(
    r"(?:ยอดเข้าเรียบร้อย|เข้าเรียบร้อยแล้ว|เข้าแล้ว|ได้แล้ว|เรียบร้อยแล้ว|สำเร็จแล้ว|แก้ไขได้แล้ว|ผ่านแล้ว|ขอบคุณ(?:มาก|ครับ|คับ|ค่ะ)?|thank\s*you|thanks)",
    re.IGNORECASE,
)
_UNRESOLVED_ISSUE_RE = re.compile(
    r"(?:\?|ไหม|มั้ย|หรือยัง|แต่|ยังไม่ได้|ยังไม่เข้า|ไม่เข้า|ไม่ขึ้น|ผิด|ปัญหา|error|ติด(?:ขัด|ตรง))",
    re.IGNORECASE,
)
MISSING_CONFIRM_EMAIL_RE = re.compile(
    r"(?:ยังไม่ได้(?:รับ)?(?:อีเมล|เมล)|ไม่ได้(?:รับ)?(?:อีเมล|เมล)|(?:อีเมล|เมล)ไม่เข้า|(?:อีเมล|เมล)ยังไม่(?:มา|เข้า)|ไม่มีอีเมล(?:จาก)?\s*exness)",
    re.IGNORECASE,
)
_BROKER_SUPPORT_WAIT_RE = re.compile(
    r"(?:ทัก\s*support|รอ\s*support|ติดต่อเจ้าหน้าที่|รอ\s*3\s*วัน|รออีก\s*\d+\s*วัน|ยังไม่อนุมัติ|รออนุมัติ)",
    re.IGNORECASE,
)
COPILOT_MISSING_EMAIL_BUBBLES = (
    "เดี๋ยวผมช่วยไล่ดูไปพร้อมกันนะครับ ลองเช็กในกล่องจดหมายขยะหรือ Spam ดูก่อนว่ามีเมลจาก Exness ตกค้างไหมครับ",
    "ถ้ายังไม่มี ลองแคปหน้าจอในแอป Exness ตอนกดส่งคำขอมาให้ผมช่วยดูได้เลยครับ",
)
COPILOT_FOLLOWUP_LAST_BLOCKER = (
    "เป็นไงบ้างครับ เช็กใน Spam หรือทัก support แล้วเขาตอบกลับว่าอะไรบ้าง ส่งภาพมาให้ผมช่วยดูต่อได้เลยนะครับ"
)


def is_resolved_thank_you_turn(text: str) -> bool:
    """True when customer confirms resolution and/or thanks us with NO open question or error."""
    clean = " ".join(str(text or "").split()).strip()
    if not clean or len(clean) > 120:
        return False
    if _UNRESOLVED_ISSUE_RE.search(clean):
        return False
    return bool(THANKS_CLOSURE_RE.match(clean) or _RESOLVED_CONFIRM_RE.search(clean))


def is_warm_closing_reply(text: str) -> bool:
    clean = " ".join(str(text or "").split()).strip()
    return bool(clean and ("เยี่ยมครับ ติดตรงไหน" in clean or clean in (WARM_CLOSING_DM, WARM_CLOSING_OA)))


def detect_last_blocker(turns: Sequence[Turn]) -> str | None:
    """Return specific co-pilot sub-goal blocker from the latest substantive peer message."""
    for t in reversed(turns):
        if t.direction != "in" or not t.text.strip():
            continue
        txt = t.text.strip()
        if MISSING_CONFIRM_EMAIL_RE.search(txt):
            return "exness_missing_confirmation_email"
        if _BROKER_SUPPORT_WAIT_RE.search(txt):
            return "broker_support_pending"
        break
    return None


def split_into_short_phone_bubbles(
    text_or_bubbles: str | Sequence[str],
    *,
    max_bubbles: int = 3,
    max_chars: int = 120,
) -> list[str]:
    """Split multi-line or dense 2-3 sentence verification replies into short phone-readable bubbles."""
    raw_items = [text_or_bubbles] if isinstance(text_or_bubbles, str) else list(text_or_bubbles)
    parts: list[str] = []
    for item in raw_items:
        for line in str(item or "").splitlines():
            clean = line.strip()
            if not clean:
                continue
            if "http://" in clean or "https://" in clean or re.fullmatch(r"[A-Za-z0-9@._-]{3,20}", clean):
                parts.append(clean)
                continue
            sentences = [s.strip() for s in re.split(r"(?:(?<=นะครับ)|(?<=ครับ)|(?<=ค่ะ))\s+", clean) if s.strip()]
            if len(sentences) >= 2 and (len(clean) > max_chars or len(raw_items) == 1):
                parts.extend(sentences)
            else:
                parts.append(clean)
    if len(parts) > max_bubbles:
        head = parts[: max_bubbles - 1]
        tail = " ".join(parts[max_bubbles - 1 :])
        return [*head, tail]
    return parts


def apply_polite_cadence(bubbles: Sequence[str]) -> list[str]:
    """Lead multi-bubble replies softly with นะครับ on bubble 1, then normal ครับ on later bubbles."""
    clean = [str(b or "").strip() for b in bubbles if str(b or "").strip()]
    if len(clean) < 2:
        return clean
    out = list(clean)
    first = out[0]
    is_plain_thai_stmt = (
        "http://" not in first
        and "https://" not in first
        and "?" not in first
        and "ไหม" not in first
        and "มั้ย" not in first
        and not re.fullmatch(r"[A-Za-z0-9@._-]{3,20}", first)
    )
    if is_plain_thai_stmt and first.endswith("ครับ") and not first.endswith("นะครับ"):
        out[0] = first[:-4] + "นะครับ"
    if "นะครับ" in out[0]:
        for i in range(1, len(out)):
            if out[i].endswith("นะครับ") and "ได้ตลอดนะครับ" not in out[i] and "ได้เลยนะครับ" not in out[i]:
                out[i] = out[i][:-6] + "ครับ"
    return out

# ── Intent, Broker, Account-Status & Follow-up Patterns ──────────────────────────────────────

_PARTNER_WORD_PAT = (
    r"(?:พาร?์?[ทสม](?:เน|เม)อ(?:ร์?)?|พา[ทสม](?:เน|เม)อ(?:ร์?)?|พาสเน๊อะ|พาสเนอะ|พาร?์?(?:เน|เม)อ(?:ร์?)?|พา(?:เน|เม)อ(?:ร์?)?|partner)"
)

REBATE_RE = re.compile(
    rf"(?:รีเบต|รีเบท|ริเบต|รีเบ็ต|rebate|cash\s*back|คืนสเปรด|คืนค่าสเปรด|คืนค่าเสปรด|ค่าสเปรด|ค่าเสปรด|เงินคืน|คืนค่าคอม|"
    rf"{_PARTNER_WORD_PAT}|"
    rf"(?:ขอ|ส่ง)\s*(?:เลข|เลก|รหัส|โค้ด|ลิงก์|ลิ้งค์|ลิ้ง)\s*(?:พาส|พาท|พาร์ท|กระเป๋า|ที|ด้วย|หน่อย|ครับ|ค่ะ)|"
    rf"(?:เลข|เลก|รหัส)(?:พาส|พาท|พาร์ท|กระเป๋า))",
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
SPONSOR_ASK_COMPANY = "ขอบคุณที่ทักมานะครับ มาจากบริษัทไหนครับ"
SPONSOR_ASK_REVIEW_TYPE = "สนใจให้รีวิวแนวไหนครับ"
SPONSOR_HANDOFF_BUBBLES = (
    "ขอบคุณครับ แจ้งคุณกอล์ฟเรียบร้อยแล้วครับ",
    "เดี๋ยวส่งช่องทางติดต่อคุณกอล์ฟให้นะครับ",
)
SPONSOR_INQUIRY_RE = re.compile(
    r"(?:sponsor|สปอนเซอร์|collab|ร่วมงาน|rate\s*card|เรทการ์ด|ลงโฆษณา|จ้างรีวิว|ติดต่อรีวิว|รีวิวโบรค|"
    r"เอเจนซี่|agency|ติดต่องาน)",
    re.IGNORECASE,
)
EXPLICIT_HUMAN_RE = re.compile(
    r"(?:คุยกับคน|คุยกับแอดมิน|คุยกับแอดมินคนจริง|ติดต่อคุณกอล์ฟ|ขอคุยกับคุณกอล์ฟ)",
    re.IGNORECASE,
)
B2B_SALES_RE = re.compile(
    r"(?:เซลจากโบรค|เซลล์จากโบรค|เป็นเซล|อยากนำเสนอ|ตัวแทนจากโบรค|ฝ่ายการตลาด|ติดต่อเรื่องโบรก)",
    re.IGNORECASE,
)
HUMAN_REQUEST_RE = re.compile(
    f"(?:{EXPLICIT_HUMAN_RE.pattern}|{B2B_SALES_RE.pattern})",
    re.IGNORECASE,
)
# Require an actual name token after the keyword; bare words like "เอเจนซี่", "บริษัท", "agency",
# "โบรคเกอร์", or "จำกัด" alone do NOT count as a company name.
_COMPANY_NAME_STOP = r"(?:สนใจ|ครับ|ค่ะ|นะ|นะครับ|นะคะ|อยาก|ติดต่อ|จะ|ขอ|เรา|ผม|ฉัน|ที่|ไหน|ที่ไหน|เรื่อง|มา|กับ|ของ|ให้|จ้าง|ได้|ไหม|มั้ย|เป็น|คือ|มี|ไม่|ช่วย)"
SPONSOR_COMPANY_RE = re.compile(
    r"(?:(?:บริษัท|เอเจนซี่|agency|แบรนด์|brand|สังกัด|โบรคเกอร์|โบรกเกอร์|broker)"
    r"\s+(?!จำกัด\b)(?!" + _COMPANY_NAME_STOP + r"(?:\s|$|[ก-๙]))[A-Za-z0-9ก-๙][A-Za-z0-9ก-๙._-]{1,}"
    r"|บริษัท(?!จำกัด|ไหน|อะไร|หนึ่ง|เล็ก|ใหญ่|โฆษณา|การตลาด|เอเจน|โบรค|โบรก|ของ|ต่าง|" + _COMPANY_NAME_STOP + r")[A-Za-z0-9ก-๙][A-Za-z0-9ก-๙._-]{1,}"
    r"|(?<![A-Za-z])จาก\s*(?!tiktok|youtube|facebook|line\b|agency|broker|brand)[A-Za-z][A-Za-z0-9._-]{1,}"
    r"|มาจาก\s+(?!บริษัท(?:\s|$)|เอเจนซี่(?:\s|$)|agency(?:\s|$)|ที่ไหน|ไหน|" + _COMPANY_NAME_STOP + r"(?:\s|$))[A-Za-z0-9ก-๙][A-Za-z0-9ก-๙._-]{1,}"
    r"|จากทีม\s+(?!" + _COMPANY_NAME_STOP + r"(?:\s|$))[A-Za-z0-9ก-๙][A-Za-z0-9ก-๙._-]{1,}"
    r"|จากแบรนด์\s+(?!" + _COMPANY_NAME_STOP + r"(?:\s|$))[A-Za-z0-9ก-๙][A-Za-z0-9ก-๙._-]{1,})",
    re.IGNORECASE,
)
SPONSOR_REVIEW_TYPE_RE = re.compile(
    r"(?:รีวิว(?:คลิป|สั้น|ยาว|โบรค|แอป|ระบบ|แพลตฟอร์ม|ผลิตภัณฑ์|สินค้า|บริการ|โพสต์|บทความ|ไลฟ์|วิดีโอ)|"
    r"คลิป(?:สั้น|ยาว|รีวิว|tiktok|youtube)?|reels?|shorts?|tiktok|youtube|โพสต์|ลงเพจ|แบนเนอร์|banner|ไลฟ์|live|บทความ|โปรโมท|โฆษณา|วิดีโอ|video)",
    re.IGNORECASE,
)
SPONSOR_OR_HUMAN_RE = re.compile(
    f"(?:{SPONSOR_INQUIRY_RE.pattern}|{HUMAN_REQUEST_RE.pattern})",
    re.IGNORECASE,
)


def plan_sponsor_intake(turns: Sequence[Any]) -> tuple[str, tuple[str, ...], dict[str, Any]] | None:
    """Return ('ask'|'handoff', bubbles, summary) for sponsor/agency inquiries, or None.

    Never sends personal contact details (LINE ID, phone, email, or price). Asks at most once
    for whichever of (a) company/source and (b) review type is missing, then hands over to COS.
    Once a handoff bubble has been sent in this room, returns None so later messages are not stuck.
    """
    peer_lines = [t.text.strip() for t in turns if getattr(t, "direction", "") == "in" and str(getattr(t, "text", "") or "").strip()]
    if not peer_lines:
        return None
    out_texts = [str(getattr(t, "text", "") or "") for t in turns if getattr(t, "direction", "") == "out"]
    # Point 4: once handoff was already sent in this room, never re-trigger sponsor intake.
    if any(any(hb in ot for hb in SPONSOR_HANDOFF_BUBBLES) for ot in out_texts):
        return None
    peer_all = "\n".join(peer_lines)
    latest = peer_lines[-1]
    # Point 6: explicit ask to speak to a person ALWAYS wins (even if it mentions sponsor).
    if EXPLICIT_HUMAN_RE.search(latest):
        return None
    already_asked = any(
        "มาจากบริษัทไหน" in ot or "สนใจให้รีวิวแนวไหน" in ot
        for ot in out_texts
    )
    if not already_asked and B2B_SALES_RE.search(latest) and not SPONSOR_INQUIRY_RE.search(peer_all):
        return None
    if not already_asked and not SPONSOR_INQUIRY_RE.search(peer_all):
        return None
    has_company = bool(SPONSOR_COMPANY_RE.search(peer_all))
    has_review = bool(SPONSOR_REVIEW_TYPE_RE.search(peer_all))
    meta = {
        "has_company": has_company,
        "has_review_type": has_review,
        "summary": peer_all[:240],
        "already_asked": already_asked,
    }
    if not already_asked and (not has_company or not has_review):
        bubbles: list[str] = []
        if not has_company:
            bubbles.append(SPONSOR_ASK_COMPANY)
        if not has_review:
            bubbles.append(SPONSOR_ASK_REVIEW_TYPE)
        return ("ask", tuple(bubbles), meta)
    return ("handoff", SPONSOR_HANDOFF_BUBBLES, meta)
SELF_ID_RE = re.compile(
    r"(?:คุณชื่ออะไร|ชื่ออะไรครับ|คุณเป็นใคร|คุณคือใคร|เป็นบอทไหม|เป็น\s*ai\s*ไหม|who\s+are\s+you)",
    re.IGNORECASE,
)

# Explicit existing-account statements in a peer message
HAS_ACCOUNT_EXPLICIT_RE = re.compile(
    r"(?:มีบัญชี(?:อยู่แล้ว)?|มีพอร์ต(?:อยู่แล้ว)?|มีอยู่แล้ว|"
    r"เปิด(?:ใหม่|เพิ่ม)?แล้ว[^\n]*(?:พอร์ต|พอท|บัญชี)|เทรด(?:อยู่)?(?:พอร์ต|พอท|บัญชี)(?:เดิม|เก่า)|"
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
    r"^(?:มี|มีครับ|มีค่ะ|มีอยู่แล้ว|มีอยู่แล้วครับ|ใช่|ใช่ครับ|ใช่คับ|ใช่ค้าบ|ใช่ค่ะ|ใช้|ใช้ครับ|ใช้คับ|ใช้ค้าบ|ใช้ค่ะ|เคย|เคยครับ|เทรดอยู่ครับ|ใช้อยู่ครับ)(?:\s*ครับ|\s*คับ|\s*ค้าบ|\s*ค่ะ)?$",
    re.IGNORECASE,
)
SHORT_NO_RE = re.compile(
    r"^(?:ยัง|ยังครับ|ยังไม่มี|ยังไม่มีครับ|ไม่มี|ไม่มีครับ|ไม่เคย|ไม่เคยครับ|มือใหม่|ยังไม่เคยเทรดครับ)(?:\s*ครับ|\s*ค่ะ)?$",
    re.IGNORECASE,
)

EXNESS_MIGRATE_PREF_RE = re.compile(
    rf"(?:^ย้าย(?:\s*(?:ก็|ก้)?ได้|\s*ครับ|\s*ค่ะ|\s*คับ|\s*เลย|\s*ดี|\s*นะ)*\s*$|"
    rf"ย้าย\s*{_PARTNER_WORD_PAT}|เปลี่ยน\s*{_PARTNER_WORD_PAT}|"
    r"ย้าย\s*ib|เปลี่ยน\s*ib|ย้ายบัญชีเดิม|ย้ายในโปรไฟล์เดิม|โปรไฟล์เดิม|บัญชีเดิม|"
    r"ย้ายครับ|ย้ายเลย|ย้ายก็ได้|ย้ายก้ได้|ขอย้าย|งั้นย้าย|เอาแบบย้าย|สนใจย้าย|แบบแรก)",
    re.IGNORECASE,
)
EXNESS_NEW_PREF_RE = re.compile(
    r"(?:เปิดบัญชีใหม่|เปิดใหม่|สมัครใหม่|ใช้อีเมลใหม่|อีเมลใหม่|เมลใหม่|เปิดพอร์ตใหม่|แบบสอง|แบบที่\s*2)",
    re.IGNORECASE,
)

# Taught KB: Partner-change impact reassurance + warm old-partner rebate question (CEO Q-20261218-0739-b42a)
_PARTNER_CHANGE_TERM_PAT = (
    rf"(?:ย้าย\s*{_PARTNER_WORD_PAT}|เปลี่ยน\s*{_PARTNER_WORD_PAT}|ย้าย\s*ib|เปลี่ยน\s*ib)"
)
_PARTNER_IMPACT_TERM_PAT = (
    r"(?:มีผล|ผลกระทบ|กระทบ|เสียอะไร|ต่างกันยังไง|ต่างกันอย่างไร|"
    r"(?:ออเดอร?์?|เงิน|พอร์ต|สเปรด|เสปรด)[^\n]*(?:ไหม|มั้ย|มั๊ย|ไรมั้ย|ไรไหม|หรือเปล่า|รึเปล่า|\?|？))"
)
PARTNER_CHANGE_IMPACT_QUESTION_RE = re.compile(
    rf"(?:{_PARTNER_CHANGE_TERM_PAT}[^\n]*{_PARTNER_IMPACT_TERM_PAT}|"
    rf"{_PARTNER_IMPACT_TERM_PAT}[^\n]*{_PARTNER_CHANGE_TERM_PAT})",
    re.IGNORECASE,
)
_PARTNER_HOWTO_TERM_PAT = (
    r"(?:ขั้นตอน|วิธี|ยังไง|อย่างไร|ทำไง|ต้องทำ(?:ยังไง|อย่างไร|ไง|อะไรบ้าง)?)"
)
PARTNER_CHANGE_HOWTO_QUESTION_RE = re.compile(
    rf"(?:{_PARTNER_CHANGE_TERM_PAT}[^\n]*{_PARTNER_HOWTO_TERM_PAT}|"
    rf"{_PARTNER_HOWTO_TERM_PAT}[^\n]*{_PARTNER_CHANGE_TERM_PAT})",
    re.IGNORECASE,
)
_PARTNER_COMPARE_OR_CONCERN_GUARD_RE = re.compile(
    r"(?:มีผล|ผลกระทบ|กระทบ|เสียอะไร|ต่างกัน|ดีไหม|ดีมั้ย|ดีมั๊ย|ทำไม)",
    re.IGNORECASE,
)

# Taught KB (CEO 2026-12-24): three questions about moving an Exness partner. CEO's words, verbatim.
EXNESS_KB_ANSWERS = {
    "spread": (
        "ไม่มีผล สเปรดเท่าเดิมเลยครับ ปกติแล้ว Exness กักเงินส่วนนี้ไว้คืนให้ลูกค้าอยู่แล้ว "
        "ขึ้นอยู่กับว่า partner ท่านนั้นๆ จะให้คืนไหม"
    ),
    "own_link": "ไม่ได้ครับ",
    "commission": "ไม่มีผล 100% ครับ มันคนละส่วนกัน",
}
# CEO 2026-12-24 (Q-20261224-0243-cd6e): "what do I put in these two boxes?" on Exness's email + password page.
EXNESS_LOGIN_FORM_BUBBLES = (
    "สองช่องนี้คืออีเมลกับรหัสผ่านสำหรับเข้าใช้งาน Exness ครับ ช่องบนใส่อีเมล ช่องล่างใส่รหัสผ่านครับ",
    "ถ้ายังไม่มีบัญชี ให้สมัครก่อนผ่านลิงก์หน้าโปรไฟล์ช่องผม เลือก Exness แล้วใส่อีเมลใหม่ และตั้งรหัสผ่านเองได้เลยครับ",
    "รหัสผ่านต้องยาว 8-15 ตัว มีตัวพิมพ์ใหญ่ ตัวพิมพ์เล็ก ตัวเลข และอักขระพิเศษครับ เก็บไว้เอง ไม่ต้องส่งให้ใครนะครับ",
)
_KB_FORM_ASK_RE = re.compile(
    r"(?:ช่อง|กล่อง|ตรงนี้|หน้านี้|อันนี้)[^\n]{0,25}(?:ใส่|กรอก|พิมพ์)|(?:ใส่|กรอก)\s*(?:อะไร|ยังไง|อย่างไร|ไง|แบบไหน)")
_KB_EMAIL_RE = re.compile(r"(?:อีเมล|อีเมล์|e-?mail)", re.IGNORECASE)
_KB_PASSWORD_RE = re.compile(r"(?:รหัสผ่าน|พาสเวิร์ด|password)", re.IGNORECASE)
# "it depends on whether the partner gives it back" is a statement, not a question to the customer.
_KB_STATEMENT_MAI_RE = re.compile(r"(ขึ้นอยู่กับ[^\n?？]{0,60}?ให้คืน)ไหม")

_KB_ASK_PAT = (
    r"(?:ไหม|มั้ย|มั๊ย|หรือเปล่า|รึเปล่า|หรือป่าว|ป่าว|ปะ(?![ก-๙])|หรอ(?![ก-๙])|เหรอ|หรือไม่|\?|？|"
    r"\b(?:does|will|can|is|would)\b)"
)
_KB_ASK_RE = re.compile(_KB_ASK_PAT, re.IGNORECASE)
_KB_PARTNER_RE = re.compile(rf"(?:{_PARTNER_WORD_PAT}|(?<![a-z])ib(?![a-z]))", re.IGNORECASE)
_KB_MOVE_RE = re.compile(r"(?:ย้าย|เปลี่ยน|\b(?:mov|chang|switch)(?:e|es|ed|ing)?\b)", re.IGNORECASE)
_KB_SPREAD_RE = re.compile(r"(?<!คืน)(?<!คืนค่า)(?:สเปรด|เสปรด|สเปรต|สเปด|spread)", re.IGNORECASE)
_KB_EFFECT_RE = re.compile(
    r"(?:มีผล|ผลกระทบ|กระทบ|เท่าเดิม|เหมือนเดิม|ต่างจากเดิม|เปลี่ยน(?:ไป)?\s*(?:ไหม|มั้ย|มั๊ย|หรือ|รึ)|"
    r"เพิ่ม(?:ขึ้น)?\s*(?:ไหม|มั้ย|มั๊ย|หรือ|รึ)|แพงขึ้น|กว้างขึ้น|ถ่างขึ้น|ลดลง|น้อยลง|โดน|\baffect|\bchange[sd]?\b|"
    r"\bsame\b)",
    re.IGNORECASE,
)
_KB_COMMISSION_RE = re.compile(r"(?:คอมมิ[ชส]ชั[่]?น|ค่าคอม|คอม(?=ผม|ฉัน|ของ|จะ)|commission)", re.IGNORECASE)
# Commission of an account type is a different (untaught) subject.
_KB_ACCOUNT_TYPE_RE = re.compile(
    r"(?<![a-z])(?:zero|raw|pro|standard|cent)(?![a-z])|บัญชีโปร|บัญชีซีโร่", re.IGNORECASE
)
_KB_OWN_PAT = r"(?:ตัวเอง|ตนเอง|ผมเอง|ฉันเอง|หนูเอง)"
_KB_OWN_LINK_TARGET_RE = re.compile(
    rf"(?:(?:ลิงก์|ลิงค์|ลิ้งก์|ลิ้งค์|ลิ้ง|ลิง|รหัส|โค้ด|link|{_PARTNER_WORD_PAT}|ใต้)"
    rf"\s*(?:ของ|ให้)?\s*{_KB_OWN_PAT}|\b(?:under\s+)?my\s+own\s+(?:partner|ib|affiliate|referral|link)\b)",
    re.IGNORECASE,
)
_KB_SIGNUP_RE = re.compile(
    r"(?:สมัคร|ใต้|ย้าย|เปลี่ยน|ผูก|เปิด(?:บัญชี|พอร์ต)|ใช้|เป็น|sign\s*up|regist|\buse\b|\bopen\b|under)",
    re.IGNORECASE,
)
_KB_CAN_RE = re.compile(r"(?:ได้(?:ไหม|มั้ย|มั๊ย|หรือ|รึ|ป่าว|ปะ|บ่|\s*\?|\s*？)|\bcan\b|\?|？)", re.IGNORECASE)
# Anything else asked in the same message: never answer only half by rule.
_KB_OTHER_TOPIC_RE = re.compile(
    r"(?:ถอน|ฝาก|usdt|คริปโต|crypto|ล็อตละ|ต่อ\s*ล็อต|เท่าไหร่|เท่าไร|กี่|leverage|เลเวอเรจ|สวอป|swap|โบนัส|ขั้นต่ำ|"
    r"ยังไง|อย่างไร|ทำไง|ทำไม|รีเบต|รีเบท|เงินคืน|ได้คืน|\bvip\b)",
    re.IGNORECASE,
)

# A deposit or money that disappeared goes to a person, never to LuNar (CEO 2026-12-24).
MONEY_MISSING_RE = re.compile(
    r"(?:(?:เงิน|ยอด|ฝาก|โอน|ถอน|รีเบต|รีเบท)[^\n]{0,30}?(?<!จะ)(?<!จะไม่)"
    r"(?:ไม่เข้า|ไม่ขึ้น|ยังไม่(?:ได้รับ|มา|เข้า|ขึ้น)|หาย(?!(?:ไป)?\s*(?:ไหม|มั้ย|มั๊ย|หรือ|รึ|ป่าว))(?!ใจ|ห่วง|สงสัย))|"
    r"(?:ฝาก|โอน)[^\n]{0,30}?ไม่ได้รับ|"
    r"(?:deposit|money|funds?|withdrawal)[^\n]{0,30}?(?:missing|disappear|not\s+(?:arriv|receiv|show|credit)|lost))",
    re.IGNORECASE,
)



def is_money_missing(text: str) -> bool:
    return bool(MONEY_MISSING_RE.search(text or ""))


# A customer who runs a team of their own asks what moving does to that team or its income. The taught
# answer covers the commission alone; on 24 Dec 2026 LuNar stretched it into a promise about the team.
OWN_TEAM_RE = re.compile(
    r"(?:ล[ูุ]ก\s*(?:ทีม|ข่าย)|ดาวน์\s*ไลน์|ดาวไลน์|สายงาน(?:ของ)?(?:ผม|ฉัน|หนู|เรา)|"
    r"(?:ลูกค้า|คน)\s*(?:ใต้สาย|ในทีม|ของ(?:ผม|ฉัน|หนู))|ทีมของ(?:ผม|ฉัน|หนู)|"
    r"\bdown\s*lines?\b|\bsub[\s-]?(?:ib|affiliate|partner)s?\b|\bmy\s+(?:team|clients|referrals)\b)",
    re.IGNORECASE,
)


def is_about_own_team(text: str) -> bool:
    return bool(OWN_TEAM_RE.search(text or ""))


def match_exness_kb(text: str, context: str = "") -> tuple[str, ...]:
    """Which of the three taught questions `text` asks; `context` is the thread or clip title."""
    t = text or ""
    if not _KB_ASK_RE.search(t) and not _KB_CAN_RE.search(t):
        return ()
    partner_talk = bool(_KB_PARTNER_RE.search(t))
    partner_ctx = bool(_KB_PARTNER_RE.search(context or ""))
    moved = partner_talk or bool(_KB_MOVE_RE.search(t) and partner_ctx)
    topics: list[str] = []
    if _KB_SPREAD_RE.search(t) and _KB_EFFECT_RE.search(t) and moved:
        topics.append("spread")
    if _KB_OWN_LINK_TARGET_RE.search(t) and _KB_SIGNUP_RE.search(t) and _KB_CAN_RE.search(t):
        topics.append("own_link")
    if (
        _KB_COMMISSION_RE.search(t)
        and _KB_EFFECT_RE.search(t)
        and (partner_talk or partner_ctx)
        and not _KB_ACCOUNT_TYPE_RE.search(t)
    ):
        topics.append("commission")
    return tuple(topics)


def asks_exness_login_form(text: str) -> bool:
    """The customer asks what to type into an email + password form. `text` holds the picture's description too,
    so the form may be named there while the question itself only says "these two boxes"."""
    t = text or ""
    if not (_KB_EMAIL_RE.search(t) and _KB_PASSWORD_RE.search(t)) or "ลืม" in t:
        return False
    return any(_KB_FORM_ASK_RE.search(line) and not _KB_PARTNER_RE.search(line) for line in t.splitlines())


def exness_kb_applies(text: str, context_broker: str | None = None) -> bool:
    """True when the talk is about Exness or names no broker."""
    t = text or ""
    if XM_RE.search(t) or OTHER_BROKER_RE.search(t):
        return False
    return bool(EXNESS_RE.search(t)) or context_broker not in ("xm", "other")


def kb_asks_something_else(text: str, topics: Sequence[str]) -> bool:
    # Own-link questions often say "สมัคร...ยังไง" only as "can I"; any other topic word still counts.
    return bool(_KB_OTHER_TOPIC_RE.search(text or "")) or count_questions(text or "") > len(topics)


# Taught KB: Direct Partner ID / Link / Wallet Number 1-Round Delivery (CEO Q-20261219-1012-be1e superseding Q-20261218-1614-6191)
PARTNER_WALLET_NUMBER_QUESTION_RE = re.compile(
    rf"(?:เลขกระเป๋า|รหัสกระเป๋า|หมายเลขกระเป๋า|กระเป๋า(?:ของ)?{_PARTNER_WORD_PAT}|partner\s*wallet)",
    re.IGNORECASE,
)
DIRECT_PARTNER_ID_OR_LINK_REQUEST_RE = re.compile(
    rf"(?:(?:ขอ|ส่ง|เอา)?\s*(?:เลข|เลก|รหัส|ลิงก์|ลิ้งค์|ลิ้ง|ไอดี|id)\s*{_PARTNER_WORD_PAT}|"
    r"(?:ขอ|ส่ง)\s*(?:เลข|เลก|รหัส)\s*(?:พาส|พาท|พาร์ท|ทีครับ|ทีค่ะ|ด้วยครับ|หน่อยครับ)|"
    r"(?:เลข|เลก|รหัส)(?:พาส|พาท|พาร์ท)(?:เนอ(?:ร์?)?|เมอ(?:ร์?)?|เน๊อะ|เนอะ)?|"
    r"link\s*partner|partner\s*link)",
    re.IGNORECASE,
)
CHECK_EXISTING_PARTNER_HOWTO_RE = re.compile(
    rf"(?:(?:เคยมี|มี)\s*{_PARTNER_WORD_PAT}[^\n]*(?:ไหม|มั้ย|หรือยัง|ดูยังไง|เช็คยังไง|เช็กยังไง)|"
    rf"(?:ดู|เช็ค|เช็ก)[^\n]*{_PARTNER_WORD_PAT}[^\n]*(?:ยังไง|อย่างไร|ตรงไหน))",
    re.IGNORECASE,
)
ADMIN_ASKED_EXNESS_WALLET_CONFIRM_RE = re.compile(
    r"หมายถึงโบรกเกอร์\s*Exness\s*ใช่ไหมครับ.*เลขกระเป๋า",
    re.IGNORECASE,
)
ADMIN_ASKED_TURN1_PARTNER_CONFIRM_RE = re.compile(
    r"(?:สนใจย้าย(?:พาร์ทเนอร์|\s*partner).*?(?:รีเบต|rebate)|สนใจขอรับเงินคืนรีเบต\s*(?:Exness|XM))",
    re.IGNORECASE | re.DOTALL,
)
ADMIN_SHARED_VIDEO_CONFIRM_AND_BROKER_RE = re.compile(
    r"ตามคลิป(?:นี้)?ใช่(?:ไหม|มั้ย)ครับ.*(?:โบรกไหน|โบรคไหน)",
    re.IGNORECASE | re.DOTALL,
)
ADMIN_TURN1_BROKER_CHOICE_RE = re.compile(
    r"(?:โบรกไหน|โบรคไหน).*(?:XM\s*หรือ\s*Exness|Exness\s*หรือ\s*XM)",
    re.IGNORECASE | re.DOTALL,
)
WALLET_CONFIRM_YES_RE = re.compile(
    r"(?:^ใช่|^ถูกต้อง|^แม่น|^ครับ(?:\s|$)|^ใช้(?:\s*(?:ครับ|คับ|ค้าบ|ค่ะ|เลย))?\s*$|ใช่ครับ|ใช่คับ|ใช่ค้าบ|ใช่ค่ะ|ใช่เลย|ใช้ครับ|ใช้คับ|ใช้ค้าบ|ใช้ค่ะ|ถูกต้องครับ|เอาไปกรอก|ย้ายพาร?์?ทเนอ|สมัครพาร?์?ทเนอ)",
    re.IGNORECASE,
)
WALLET_CONFIRM_NO_RE = re.compile(
    r"(?:ไม่ใช่|ผิดโบรก|คนละโบรก)",
    re.IGNORECASE,
)
ADMIN_ASKED_OLD_PARTNER_REBATE_RE = re.compile(
    r"พาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้าง",
    re.IGNORECASE,
)
RATE_OR_PCT_QUESTION_RE = re.compile(
    r"(?:(?:คืน|ได้|ให้|เรท|อัตรา)\s*(?:กี่|เท่าไหร่|เท่าไร)\s*(?:%|เปอร์เซ็นต์)?|"
    r"กี่\s*(?:%|เปอร์เซ็นต์)|(?:รีเบต|รีเบท|เงินคืน|ส่วนลด)\s*(?:กี่|เท่าไหร่|เท่าไร|ล็อตละเท่าไหร่))",
    re.IGNORECASE,
)
ADMIN_ASKED_EXISTING_RATE_FIRST_RE = re.compile(
    r"ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ",
    re.IGNORECASE,
)
PEER_HIGHER_EXISTING_RATE_RE = re.compile(
    r"(?:(?:ได้|รับ)(?:อยู่)?\s*(?:8\d|9\d|100)\s*(?:%|เปอร์เซ็นต์)|ได้เยอะอยู่แล้ว|ได้สูงอยู่แล้ว|ได้เต็มอยู่แล้ว)",
    re.IGNORECASE,
)
PEER_NEVER_RECEIVED_RATE_RE = re.compile(
    r"(?:ไม่เคย|ยัง(?:ไม่เคย|เลย|ไม่ได้|ครับ|ค่ะ)|เพิ่งเริ่ม)",
    re.IGNORECASE,
)
REBATE_LOSS_MISCONCEPTION_RE = re.compile(
    r"(?:(?:เสีย|ขาดทุน|ล้างพอร์ต)[^\n]*(?:ได้คืน|คืนเงิน)|ต่อให้เสีย[^\n]*ได้คืน)",
    re.IGNORECASE,
)
OLD_PARTNER_NO_OR_PROCEED_MIGRATE_RE = re.compile(
    r"(?:ไม่ได้ให้|ไม่เคยได้|ไม่ได้เลย|ไม่ได้รับ|ยังไม่ได้|ไม่ให้|"
    r"ไม่มี(?:เลย|ครับ|ค่ะ|คับ)?|ย้ายเลย|สนใจย้าย|งั้นย้าย|ขอย้าย|เอาแบบย้าย)",
    re.IGNORECASE,
)

# Taught KB: Force-majeure copyable link fallback ("กันชน", CEO Q-20261218-0739-9f95)
EXPLICIT_LINK_REQUEST_OR_BROKEN_BIO_RE = re.compile(
    r"(?:ขอลิงก์|ขอลิ้งค์|ขอลิ้ง|ส่งลิงก์|ส่งลิ้งค์|ส่งลิ้ง|"
    r"หาลิงก์ไม่เจอ|หาลิ้งค์ไม่เจอ|หาลิ้งไม่เจอ|ไม่เจอลิงก์|ไม่เจอลิ้ง|"
    r"ลิงก์อยู่ไหน|ลิ้งค์อยู่ไหน|ลิ้งอยู่ไหน|"
    r"กดลิงก์ไม่ได้|กดลิ้งค์ไม่ได้|กดลิ้งไม่ได้|คลิกลิงก์ไม่ได้|คลิกลิ้งไม่ได้|"
    r"เข้าเว็บไม่ได้|เข้าลิงก์ไม่ได้|เข้าลิ้งค์ไม่ได้|เข้าลิ้งไม่ได้|"
    r"เว็บล่ม|เว็บเข้าไม่ได้|เปิดลิงก์ไม่ได้|เปิดลิ้งค์ไม่ได้|เปิดลิ้งไม่ได้)",
    re.IGNORECASE,
)

# Taught KB: Pre-partner past trades / open orders before linking partner (CEO Q-20261218-0811-b562)
_GET_REBATE_ASK_PAT = (
    r"(?:ได้(?:รับ)?(?:เงินคืน|คืน|รีเบต|รีเบท|ย้อนหลัง|ด้วย)?\s*"
    r"(?:ไหม|มั้ย|มั๊ย|ไรมั้ย|ไรไหม|หรือเปล่า|รึเปล่า|\?|？)|"
    r"นับ(?:รวม|ย้อนหลัง)?(?:ให้)?\s*(?:ไหม|มั้ย|มั๊ย|หรือเปล่า|รึเปล่า|\?|？))"
)
PAST_TRADES_BEFORE_PARTNER_RE = re.compile(
    rf"(?:"
    rf"(?:ไม้เก่า|ออเดอร?์?เก่า|ไม้ก่อนหน้า(?:นี้)?|ออเดอร?์?ก่อนหน้า(?:นี้)?)[\s\S]*{_GET_REBATE_ASK_PAT}|"
    rf"(?:ก่อนหน้านี้|ที่เทรดก่อนหน้า(?:นี้)?|เทรดไป(?:แล้ว|ก่อนหน้า(?:นี้)?)|เปิดไปแล้ว)[\s\S]*{_GET_REBATE_ASK_PAT}|"
    rf"ก่อน(?:ย้าย|ผูก|เปลี่ยน(?:\s*partner|พาร?์?ทเนอ)?)[\s\S]*{_GET_REBATE_ASK_PAT}|"
    rf"ย้อนหลัง[\s\S]*(?:ก่อน(?:ผูก|ย้าย|เปลี่ยน)|ไม้เก่า|ออเดอร?์?เก่า)|"
    rf"(?:ก่อน(?:ผูก|ย้าย|เปลี่ยน)|ไม้เก่า|ออเดอร?์?เก่า)[\s\S]*ย้อนหลัง"
    rf")",
    re.IGNORECASE,
)

# Taught KB: Customer opened new partner account OR migrated partner, and asks if trading on the OLD port/account gets rebate
OLD_PORT_STILL_TRADING_QUESTION_RE = re.compile(
    r"(?:เปิด(?:ใหม่|เพิ่ม)?แล้ว[^\n]*เทรด(?:อยู่)?(?:พอร์ต|พอท|บัญชี)(?:เดิม|เก่า)|"
    r"เทรด(?:อยู่)?(?:พอร์ต|พอท|บัญชี)(?:เดิม|เก่า)[^\n]*(?:ได้|เข้า|มี)(?:รับ)?(?:เงินคืน|รีเบต|รีเบท))",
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
    rf"(?:ย้ายไม่ได้|เปลี่ยนไม่ได้|ระบบบอกว่าย้ายไม่ได้|ไม่ผ่านการย้าย|not\s+eligible|"
    rf"(?:เปลี่ยน|ย้าย|กดเปลี่ยน|กด)\s*{_PARTNER_WORD_PAT}\s*ไม่ได้|"
    rf"ทำไม\s*(?:เปลี่ยน|ย้าย)\s*{_PARTNER_WORD_PAT}?\s*ไม่ได้|"
    r"ไม่ขึ้นเหตุผล(?:รีเบต|รีเบท)?|ไม่มีเหตุผล(?:รีเบต|รีเบท)|ใส่เลขไม่ได้|กรอกเลขไม่ได้)",
    re.IGNORECASE,
)

MT5_ID_RE = re.compile(r"(?<!\d)(\d{6,10})(?!\d)")
KNOWN_NON_ACCOUNT_NUMBERS = {"769658"}
UNKNOWN_LONG_NUMBER_RE = re.compile(r"\s*\d{11,}\s*")      # longer than any MT4/MT5 account: a clip id, a slip ref, ...
SHEET_GOLD_1_RE = re.compile(r"ชีททอง\s*1", re.IGNORECASE)
VISION_READ_PREFIX_RE = re.compile(r"^\s*\[GEMINI_VISION_SCREEN_READ\]", re.IGNORECASE)
THIRD_PARTY_MT5_SERVER_RE = re.compile(
    r"\b(?:HFMarkets[A-Za-z0-9_-]*|HFM(?:arkets)?[-A-Za-z0-9_]*|ICMarkets[A-Za-z0-9_-]*|"
    r"FBS[-A-Za-z0-9_]*|OctaFX[A-Za-z0-9_-]*|Pepperstone[A-Za-z0-9_-]*|Vantage[A-Za-z0-9_-]*|"
    r"Tickmill[A-Za-z0-9_-]*|FXTM[-A-Za-z0-9_]*|OANDA[-A-Za-z0-9_]*|Eightcap[A-Za-z0-9_-]*|"
    r"ThinkMarkets[A-Za-z0-9_-]*|IUX(?:Markets)?[A-Za-z0-9_-]*|GMI(?:Markets)?[A-Za-z0-9_-]*|"
    r"RoboForex[A-Za-z0-9_-]*|JustMarkets[A-Za-z0-9_-]*|LiteFinance[A-Za-z0-9_-]*|"
    r"Weltrade[A-Za-z0-9_-]*|Connext(?:FX)?[A-Za-z0-9_-]*)\b",
    re.IGNORECASE,
)
SUPPORTED_MT5_SERVER_RE = re.compile(
    r"\b(?:Exness(?:-MT[45][A-Za-z0-9_-]*)?|XM(?:Global(?:-MT[45][A-Za-z0-9_-]*)?)?)\b",
    re.IGNORECASE,
)

EXNESS_PENDING_3D_RE = re.compile(
    r"(?:เพิ่ง(?:กด|ส่ง|แจ้ง)?ย้าย|ย้ายเมื่อกี้|รออนุมัติ|รอ\s*3\s*วัน|ภายใน\s*3\s*วัน|1-3\s*วันทำการ|ส่งคำขอย้ายแล้ว|กำลังรออนุมัติ)",
    re.IGNORECASE,
)
EXNESS_EMAIL_DENIED_OR_WAITING_RE = re.compile(
    r"(?:ยังไม่ได้รับ|ไม่ได้รับ(?:อีเมล|เมล)?|ยังไม่มา|ยังไม่อนุมัติ|ให้รออีก|รออีก\s*\d+\s*วัน|ยังต้องรอ|กำลังรออนุมัติ)",
    re.IGNORECASE,
)
EXNESS_EMAIL_APPROVED_RE = re.compile(
    r"(?<!ยังไม่)(?<!ยังมิได้)(?<!ไม่ได้)(?<!ไม่)(?<!ถ้า)(?<!หาก)(?<!เมื่อ)(?<!พอ)(?<!รอให้)"
    r"(?:ได้รับอีเมล|ได้รับเมล|เมลยืนยันมาแล้ว|อีเมลอนุมัติ|อนุมัติแล้ว|ย้ายสำเร็จแล้ว|ย้ายผ่านแล้ว)"
    r"(?!\s*(?:แล้ว)?\s*(?:หรือยัง|ไหม|มั้ย|มั๊ย))",
    re.IGNORECASE,
)
_EXNESS_COND_OR_NEG_PREFIX_RE = re.compile(
    r"(?:ยังไม่|ไม่ได้|ยังมิได้|ไม่เคย|ถ้า|หาก|เมื่อ|พอ|รอให้|รอก่อน|ต้องรอ|เผื่อ)\s*$",
    re.IGNORECASE,
)
_EXNESS_QUESTION_SUFFIX_RE = re.compile(
    r"^\s*(?:แล้ว)?\s*(?:หรือยัง|ไหม|มั้ย|มั๊ย|หรือเปล่า|รึเปล่า|\?|？)",
    re.IGNORECASE,
)
_EXNESS_PARTNER_CHANGE_APPROVAL_RE = re.compile(
    r"(?:เปลี่ยน\s*partner|ย้าย\s*partner|ย้ายพาร์ทเนอร์|เปลี่ยนพาร์ทเนอร์|partner\s*change|เปลี่ยน\s*ib|ย้าย\s*ib)",
    re.IGNORECASE,
)
ADMIN_ASKED_EXNESS_EMAIL_CONFIRM_RE = re.compile(
    r"ได้รับอีเมลยืนยันจากทาง\s*Exness\s*ว่าย้ายพาร์ทเนอร์สำเร็จแล้วหรือยัง",
    re.IGNORECASE,
)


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
    bubbles: tuple[str, ...] = ()
    tool_calls: tuple[dict[str, Any], ...] = ()
    model_used: str = ""
    crm_patch: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "action": self.action,
            "stage": self.stage,
            "reply_text": self.reply_text,
            "reason": self.reason,
            "broker": self.broker,
            "intent": self.intent,
            "mt5_id": self.mt5_id,
            "facts": dict(self.facts),
        }
        if self.bubbles:
            out["bubbles"] = list(self.bubbles)
        if self.tool_calls:
            out["tool_calls"] = list(self.tool_calls)
        if self.model_used:
            out["model_used"] = self.model_used
        if self.crm_patch:
            out["crm_patch"] = dict(self.crm_patch)
        return out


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


_BROKER_WORD_PAT = r"(?:exness(?![a-z0-9])|xm(?![a-z0-9])|เอ็กซ์เนส|เอ็กเนส|เอ็กซ์เอ็ม)"
_ADMIN_CUSTOMER_BROKER_RE = re.compile(
    rf"(?:มี\s*(?:บัญชี|พอร์ต)\s*(?:ของ)?\s*{_BROKER_WORD_PAT}[^\n]{{0,24}}อยู่แล้ว|"
    rf"(?:ใช้|เทรด)\s*{_BROKER_WORD_PAT}\s*อยู่|"
    rf"(?:บัญชี|พอร์ต)\s*(?:ของ)?\s*{_BROKER_WORD_PAT}\s*(?:ของคุณ|ที่ใช้อยู่|นี้))",
    re.IGNORECASE,
)


def _detect_broker_in_text(text: str) -> str | None:
    has_exness = bool(EXNESS_RE.search(text))
    has_xm = bool(XM_RE.search(text))
    if has_exness and not has_xm:
        return "exness"
    if has_xm and not has_exness:
        return "xm"
    if has_exness and has_xm:
        return None
    if OTHER_BROKER_RE.search(text):
        return "other"
    return None


def _has_positive_exness_email_approval(text: str) -> bool:
    """True only when `text` contains a non-negated, non-conditional, non-question Exness approval phrase."""
    if not text:
        return False
    for m in EXNESS_EMAIL_APPROVED_RE.finditer(text):
        prefix = text[max(0, m.start() - 24):m.start()]
        suffix = text[m.end():m.end() + 20]
        if _EXNESS_COND_OR_NEG_PREFIX_RE.search(prefix):
            continue
        if _EXNESS_QUESTION_SUFFIX_RE.search(suffix):
            continue
        return True
    return False


def _vision_confirms_exness_approval(vision_text: str, channel_partner_ids: Sequence[str]) -> bool:
    """A `[GEMINI_VISION_SCREEN_READ]` confirms Exness approval ONLY with explicit approval phrasing,
    zero denial/waiting text, AND this channel's Exness Partner ID/code present."""
    if not vision_text or EXNESS_EMAIL_DENIED_OR_WAITING_RE.search(vision_text):
        return False
    if not _has_positive_exness_email_approval(vision_text):
        return False
    if not _EXNESS_PARTNER_CHANGE_APPROVAL_RE.search(vision_text):
        return False
    ids = [str(pid).strip() for pid in channel_partner_ids if str(pid or "").strip()]
    return bool(ids) and any(pid in vision_text for pid in ids)


def _segment_nearest_server_is_third_party(segment: str, start: int, end: int) -> bool | None:
    """Return True if a third-party server binds closest to `[start, end]`, False if supported, else None."""
    third_hits = list(THIRD_PARTY_MT5_SERVER_RE.finditer(segment))
    sup_hits = list(SUPPORTED_MT5_SERVER_RE.finditer(segment))
    if not third_hits and not sup_hits:
        return None
    if third_hits and not sup_hits:
        return True
    if sup_hits and not third_hits:
        return False

    def _dist(m: re.Match[str]) -> int:
        if m.end() <= start:
            return start - m.end()
        if m.start() >= end:
            return m.start() - end
        return 0

    best_third = min(_dist(m) for m in third_hits)
    best_sup = min(_dist(m) for m in sup_hits)
    return best_third <= best_sup


def extract_supported_mt5_ids(text: str, *, extra_skip: Sequence[str] = ()) -> list[str]:
    """Extract candidate 6-10 digit MT5 account IDs, filtering out third-party broker servers
    (e.g. `186234303 — HFMarketsGlobal-Live12`) while preserving Exness/XM IDs."""
    scrubbed = re.sub(r"https?://\S+", " ", text or "")
    skip = KNOWN_NON_ACCOUNT_NUMBERS | {str(x) for x in extra_skip if x}
    lines = scrubbed.splitlines()
    found: list[str] = []
    seen: set[str] = set()
    for idx, line in enumerate(lines):
        if not line.strip():
            continue
        for match in MT5_ID_RE.finditer(line):
            cand = match.group(1)
            if cand in skip or cand in seen:
                continue
            # Segment strictly around this ID on the same line (bounded by `;`, `|`, `•`, or non-numeric `,`)
            left_bound = 0
            right_bound = len(line)
            for sep in re.finditer(r"[;|•]|,(?!\d)", line):
                if sep.end() <= match.start():
                    left_bound = sep.end()
                elif sep.start() >= match.end() and sep.start() < right_bound:
                    right_bound = sep.start()
                    break
            seg = line[left_bound:right_bound]
            rel_start = match.start() - left_bound
            rel_end = match.end() - left_bound
            # Narrow to +/-60 chars around the ID inside the segment.
            win_lo = max(0, rel_start - 60)
            win_hi = min(len(seg), rel_end + 60)
            win = seg[win_lo:win_hi]
            verdict = _segment_nearest_server_is_third_party(win, rel_start - win_lo, rel_end - win_lo)
            if verdict is None:
                # Handle multi-line mobile cards where server label sits on an adjacent line without its own ID.
                adj_parts: list[str] = []
                for step in (-1, 1):
                    j = idx + step
                    while 0 <= j < len(lines) and not lines[j].strip():
                        j += step
                    if 0 <= j < len(lines) and not MT5_ID_RE.search(lines[j]):
                        adj_parts.append(lines[j])
                if adj_parts:
                    adj_joined = " ".join(adj_parts)
                    if THIRD_PARTY_MT5_SERVER_RE.search(adj_joined) and not SUPPORTED_MT5_SERVER_RE.search(adj_joined):
                        verdict = True
            if verdict is True:
                continue
            seen.add(cand)
            found.append(cand)
    return found


def _extract_mt5_id(text: str) -> str | None:
    ids = extract_supported_mt5_ids(text)
    return ids[0] if ids else None


_EBOOK_WORD_RE = re.compile(r"อี\s*-?\s*บุ[๊๋]?[กค]|e-?\s*book", re.IGNORECASE)
_GENERIC_CTA_CORE = (
    r"(?:สนใจ|ขอรายละเอียด|รายละเอียด|อินดี้|ขออินดี้|สเปรด|ขอรับ|รับสิทธิ์|อยากได้|ขอหน่อย|ขอข้อมูล|ข้อมูล)"
)
_GENERIC_CTA_POLITE = r"(?:\s*(?:ครับ|คับ|ค้าบ|ค่ะ|คะ|นะครับ|นะค่ะ|ด้วย|หน่อย|ด้วยครับ|ด้วยค่ะ|จ้า|จ๊ะ))*"
_RULE2_GENERIC_WORD_RE = re.compile(rf"^\s*{_GENERIC_CTA_CORE}{_GENERIC_CTA_POLITE}\s*$", re.IGNORECASE)
_RULE3_GENERIC_ONLY_RE = _RULE2_GENERIC_WORD_RE
_ADMIN_ASKED_ACCOUNT_NUMBER_RE = re.compile(
    r"(?:mt\s?[45]|เลขบัญชี|เลขพอร์ต|ส่งเลข|account\s*(?:id|number))",
    re.IGNORECASE,
)
_RULE3_ASK_TEXT = "สนใจเรื่องจากคลิปไหนครับ พิมพ์ชื่อเรื่องหรือคำท้ายคลิปสั้นๆ มาได้เลย เดี๋ยวส่งให้ตรงเรื่องครับ"


def _clip_keyword_decision(
    channel_slug: str,
    typed_peer_text: str,
    turns: Sequence[Turn],
    *,
    facts_summary: dict[str, Any] | None = None,
    clip_video_id: str = "",
    clip_video_ids_path: Any = None,
    clip_keywords_path: Any = None,
) -> LunarDecision | None:
    """Apply #1464 Rules 1-4 in order:
    1. Full keyword match gets that keyword's dm_reply under any clip (once per chat).
    2. General/similar/misspelt word under a known same-channel clip gets that clip's dm_reply.
    3. Bare number with no MT5/account-number prompt gets no reply (skip).
    4. General word with no known clip gets ONE short question (never a guess, never loops).
    """
    entry = None
    if typed_peer_text:
        try:
            from lib import clip_keywords

            entry = clip_keywords.match_clip_dm_reply(
                typed_peer_text, channel=channel_slug, config_path=clip_keywords_path
            )
        except Exception:  # noqa: BLE001 -- a bad keyword file keeps the normal planner running
            entry = None
    if entry is not None:
        bubbles = tuple(entry["dm_reply"])
        sent_before = any(t.direction == "out" and bubbles[0] in t.text for t in turns)
        if not sent_before:
            return LunarDecision(
                action="reply",
                stage="clip_keyword_value_first",
                reply_text="\n".join(bubbles),
                bubbles=bubbles,
                reason=f"clip_keyword:{entry['clip_id']}",
                intent=entry["intent"],
                facts=dict(facts_summary or {}),
            )
    # The value text offers the E-Book: asking for it then must not start the broker questions.
    if (
        typed_peer_text
        and len(typed_peer_text) <= 40
        and _EBOOK_WORD_RE.search(typed_peer_text)
        and any(t.direction == "out" and "อีบุ๊กอ่านกราฟทอง" in t.text for t in turns)
    ):
        typed_peer_text = "ชีททอง1"
    sg1 = _mpk_sheet_gold1_decision(
        channel_slug, typed_peer_text, facts_summary=facts_summary, clip_keywords_path=clip_keywords_path
    )
    if sg1 is not None:
        return sg1

    if not typed_peer_text:
        return None

    clip_row: dict[str, Any] | None = None
    vid = str(clip_video_id or "").strip()
    if vid:
        try:
            from lib import clip_keywords

            clip_row = clip_keywords.lookup_clip_row_by_video_id(
                vid,
                channel=channel_slug,
                store_path=clip_video_ids_path,
                config_path=clip_keywords_path,
            )
        except Exception:  # noqa: BLE001 -- fail-safe: missing/corrupt map falls back cleanly
            clip_row = None

    # Rule 2: known same-channel clip + generic/similar/misspelt word -> send that clip's dm_reply.
    if clip_row is not None and clip_row.get("dm_reply"):
        from lib import clip_keywords
        from lib.brand_isolation import brand_leaks

        generic_hit = clip_keywords.matches_clip_generic_or_similar(typed_peer_text, clip_row)
        if generic_hit or _RULE2_GENERIC_WORD_RE.fullmatch(typed_peer_text):
            bubbles = tuple(clip_row["dm_reply"])
            if not brand_leaks(channel_slug, list(bubbles)):
                sent_before = any(t.direction == "out" and bubbles[0] in t.text for t in turns)
                if not sent_before:
                    return LunarDecision(
                        action="reply",
                        stage="clip_context_cta_reply",
                        reply_text="\n".join(bubbles),
                        bubbles=bubbles,
                        reason=f"clip_context_rule2:{clip_row['clip_id']}",
                        intent=str(clip_row.get("intent") or "rebate"),
                        facts={
                            **dict(facts_summary or {}),
                            "clip_video_id": vid,
                            "clip_id": str(clip_row.get("clip_id") or ""),
                            "rule": 2,
                        },
                    )

    # Rule 4: bare number with no account-number prompt -> skip (never guess).
    try:
        from lib import clip_keywords

        if clip_keywords.is_bare_number(typed_peer_text):
            expected_inputs = set(clip_row.get("expected_inputs") or ()) if clip_row else set()
            asked_acct = any(
                t.direction == "out" and _ADMIN_ASKED_ACCOUNT_NUMBER_RE.search(t.text or "")
                for t in turns
            )
            if (
                not asked_acct
                and "account_number" not in expected_inputs
                and not _extract_mt5_id(typed_peer_text)
                and not UNKNOWN_LONG_NUMBER_RE.fullmatch(typed_peer_text)
            ):
                return LunarDecision(
                    action="skip",
                    stage="bare_number_skip",
                    reason="bare_number",
                    facts={**dict(facts_summary or {}), "rule": 4},
                )
    except Exception:  # noqa: BLE001
        pass

    # Rule 3: generic word with NO known clip row -> ask ONCE (never guess, never loop).
    if clip_row is None and _RULE3_GENERIC_ONLY_RE.fullmatch(typed_peer_text):
        already_asked = any(t.direction == "out" and _RULE3_ASK_TEXT in t.text for t in turns)
        if already_asked:
            return LunarDecision(
                action="skip",
                stage="clip_context_already_asked",
                reason="rule3_already_asked",
                facts={**dict(facts_summary or {}), "rule": 3},
            )
        return LunarDecision(
            action="reply",
            stage="clip_context_ask_once",
            reply_text=_RULE3_ASK_TEXT,
            bubbles=(_RULE3_ASK_TEXT,),
            reason="clip_context_rule3_ask_once",
            intent="rebate",
            facts={**dict(facts_summary or {}), "rule": 3},
        )
    return None


def _mpk_sheet_gold1_decision(
    channel_slug: str,
    typed_peer_text: str,
    *,
    facts_summary: dict[str, Any] | None = None,
    clip_keywords_path: Any = None,
) -> LunarDecision | None:
    """Deterministic `#156` keyword `ชีททอง1` (or CMO-confirmed clip keyword) handoff for `@mypasakon` TikTok DM."""
    ch = _channel_defaults(channel_slug)
    if ch.get("self_handle") != "mypasakon" or not typed_peer_text:
        return None
    matched_kw = ""
    if SHEET_GOLD_1_RE.search(typed_peer_text):
        matched_kw = "ชีททอง1"
    else:
        try:
            from lib import clip_keywords

            hit = clip_keywords.match_unique_clip_keyword(
                typed_peer_text,
                channel="mypasakon",
                config_path=clip_keywords_path,
                whole_only=True,
            )
            if hit and clip_keywords.is_confirmed_ebook_entry(hit):
                matched_kw = str(hit["keyword"])
        except Exception:  # noqa: BLE001 -- bad/missing YAML falls back cleanly to SHEET_GOLD_1_RE
            matched_kw = ""
    if not matched_kw:
        return None
    bubbles = (
        f"รับอีบุ๊ก 5 อันดับจุดพลาดเทรดทอง กดลิงก์หน้าโปรไฟล์ช่อง หรือทักไลน์ไอดีด้านล่างแล้วพิมพ์ {matched_kw} ระบบส่งไฟล์ PDF ให้ทันทีครับ",
        "@mooniex",
    )
    return LunarDecision(
        action="reply",
        stage="mpk_sheet_gold1_handoff",
        reply_text="\n".join(bubbles),
        bubbles=bubbles,
        intent="value_magnet",
        facts=dict(facts_summary or {}),
    )


def extract_conversation_facts(
    turns: Sequence[Turn],
    *,
    channel_slug: str = "black_liquidity",
    clip_keywords_path: Any = None,
) -> ConversationFacts:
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
            # Set broker from an admin turn only when it names exactly one broker as the customer's own
            # (e.g. "มีบัญชี XM อยู่แล้วไหมครับ"), never from a multi-broker prompt ("Exness หรือ XM"),
            # wallet-confirmation prompt, or generic broker/KB copy.
            if (
                facts.broker is None
                and not ADMIN_ASKED_EXNESS_WALLET_CONFIRM_RE.search(t)
            ):
                cleaned_admin = t.replace(EXNESS_KB_ANSWERS["spread"], "")
                if _ADMIN_CUSTOMER_BROKER_RE.search(cleaned_admin):
                    b = _detect_broker_in_text(cleaned_admin)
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

        is_peer_question = bool(
            QUESTION_CLAUSE_RE.search(t)
            or PEER_QUESTION_RE.search(t)
            or PARTNER_CHANGE_IMPACT_QUESTION_RE.search(t)
            or PAST_TRADES_BEFORE_PARTNER_RE.search(t)
        )

        clip_hit = None
        try:
            from lib import clip_keywords

            clip_hit = clip_keywords.match_unique_clip_keyword(
                t,
                channel=channel_slug,
                config_path=clip_keywords_path,
                whole_only=False,
            )
        except Exception:  # noqa: BLE001 -- bad/missing YAML falls back cleanly to built-in regexes
            clip_hit = None

        has_rebate = bool(REBATE_RE.search(t)) or bool(clip_hit and clip_hit.get("intent") == "rebate")
        has_vip = bool(VIP_RE.search(t))
        has_ea = bool(EA_RE.search(t))
        has_open = bool(OPEN_ACCOUNT_RE.search(t))

        if idx == 0 and has_rebate and has_vip:
            facts.colliding_intents = True
        else:
            if has_rebate:
                facts.intent = "rebate"
                facts.colliding_intents = False
            elif clip_hit and clip_hit.get("intent") == "value_magnet" and facts.intent is None:
                facts.intent = "value_magnet"
            elif has_vip:
                facts.intent = "vip"
                facts.colliding_intents = False
            elif has_ea:
                facts.intent = "ea"
                facts.colliding_intents = False
            elif has_open and facts.intent is None:
                facts.intent = "open_account"

        # Do not lock in a broker choice from a multi-broker comparison question (e.g. "XM กับ Exness ต่างกันยังไง").
        both_brokers_mentioned = bool(EXNESS_RE.search(t) and XM_RE.search(t))
        b = None if (both_brokers_mentioned and is_peer_question) else _detect_broker_in_text(t)
        if b is not None:
            facts.broker = b
            if b in ("xm", "exness"):
                facts.has_trading_experience = True

        # Rebate history detection (explicit OR contextual answer to Q2)
        if NO_REBATE_HISTORY_EXPLICIT_RE.search(t):
            facts.has_received_rebate_before = False
        elif HAS_REBATE_HISTORY_EXPLICIT_RE.search(t):
            facts.has_received_rebate_before = True
        elif not is_peer_question and prev_admin_text and ADMIN_ASKED_REBATE_HISTORY_RE.search(prev_admin_text):
            if SHORT_NO_RE.match(t) or "ไม่เคย" in t or "ยัง" in t:
                facts.has_received_rebate_before = False
            elif SHORT_YES_RE.match(t) or "เคย" in t:
                facts.has_received_rebate_before = True

        # Smooth follow-up after Turn-1 Friend-First confirmation (`#160`) or `kb_exness_wallet_confirm`
        # (including CEO recovery phrasing "สนใจย้าย partner เพื่อขอ rebate คืนใช่ไหมครับ" + "ใช้ครับ").
        if (
            not is_peer_question
            and prev_admin_text
            and (
                ADMIN_ASKED_EXNESS_WALLET_CONFIRM_RE.search(prev_admin_text)
                or ADMIN_ASKED_TURN1_PARTNER_CONFIRM_RE.search(prev_admin_text)
            )
            and not WALLET_CONFIRM_NO_RE.search(t)
            and (
                SHORT_YES_RE.match(t)
                or WALLET_CONFIRM_YES_RE.search(t)
                or EXNESS_RE.search(t)
                or XM_RE.search(t)
                or EXNESS_MIGRATE_PREF_RE.search(t)
            )
        ):
            confirmed_b = _detect_broker_in_text(t) or _detect_broker_in_text(prev_admin_text) or "exness"
            facts.broker = confirmed_b
            facts.has_existing_account = True
            facts.has_trading_experience = True
            if facts.has_received_rebate_before is None:
                facts.has_received_rebate_before = False
            if facts.intent is None:
                facts.intent = "rebate"
            if confirmed_b == "exness":
                facts.exness_route_preference = "migrate"

        # Smooth follow-up after taught `kb_partner_change_impact` ("พาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้างไหมครับ")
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

        # Existing account detection (explicit OR contextual answer to admin's prior question)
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

        # Exness migration vs new-account preference:
        #   - Never lock in a route from an impact/concern/comparison question ("ย้ายพาร์ทเนอมีผลไรมั้ยครับ").
        #   - DO switch to `migrate` (`change_partner`) when an Exness customer explicitly asks HOW / what steps
        #     to change or migrate partner (e.g. "ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้างครับ"), even if they
        #     previously picked `new_account`!
        is_partner_howto_switch = bool(
            PARTNER_CHANGE_HOWTO_QUESTION_RE.search(t)
            and not PARTNER_CHANGE_IMPACT_QUESTION_RE.search(t)
            and not _PARTNER_COMPARE_OR_CONCERN_GUARD_RE.search(t)
            and not PAST_TRADES_BEFORE_PARTNER_RE.search(t)
            and not MIGRATION_FAILED_RE.search(t)
        )
        if is_partner_howto_switch and (facts.broker == "exness" or b == "exness"):
            facts.exness_route_preference = "migrate"
            if facts.has_existing_account is None:
                facts.has_existing_account = True
        elif not is_peer_question:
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


_SINGLE_CLAUSE_TRAILING_QMARK_RE = re.compile(
    r"((?:ไหม|มั้ย|มั๊ย|หรือยัง|หรือเปล่า|รึเปล่า|โบรกไหน|โบรคไหน|แบบไหน|เรื่องไหน)(?:ครับ|คะ|คับ)?[^\n?？]{0,48})[?？]+"
)
_BROKER_CHOICE_SAME_QUESTION_RE = re.compile(
    r"((?:โบรกไหน|โบรคไหน)(?:อยู่)?(?:ครับ|คะ|คับ)?)[\s\n]{0,12}(?:ใช้\s*)?(?:XM\s*หรือ\s*Exness|Exness\s*หรือ\s*XM)[^\n]{0,28}?(?:ไหม|มั้ย|มั๊ย|หรือเปล่า|รึเปล่า|\?|？)(?:ครับ|คะ|คับ)?",
    re.IGNORECASE,
)


def count_questions(text: str) -> int:
    if not text:
        return 0
    normalized = _KB_STATEMENT_MAI_RE.sub(r"\1", text)
    normalized = _BROKER_CHOICE_SAME_QUESTION_RE.sub(r"\1", normalized)
    normalized = _SINGLE_CLAUSE_TRAILING_QMARK_RE.sub(r"\1", normalized)
    return len(QUESTION_CLAUSE_RE.findall(normalized))


STANDALONE_COPYABLE_BUBBLE_RE = re.compile(
    r"^(?:@[A-Za-z0-9._-]{3,32}|[A-Za-z0-9]{4,24})$"
)


def _format_exness_migrate_4_bubbles(partner_id: str) -> str:
    """CEO-approved 4-bubble Exness Partner Migration sequence (COS_Standard_LunarChatClosing §2)."""
    return "\n".join(
        [
            "ย้ายพาร์ทเนอร์ Exness ครับ",
            '1. หน้าสมาชิก > แชทซัพพอร์ต > พิมพ์ "เปลี่ยน Partner" เหตุผล รีเบท',
            "2. วางเลขด้านล่างในช่องพาร์ทเนอร์ใหม่ อนุมัติ 1-3 วัน แล้วเปิดพอร์ต MT5 ใหม่ ส่งเลขมาให้เช็กครับ",
            partner_id,
        ]
    )


def trim_to_one_question(bubbles: Sequence[str]) -> list[str]:
    """Drop every sentence that asks again after the first question. Only ever removes text."""
    asked = False
    out: list[str] = []
    for bubble in bubbles:
        pieces = re.split(r"(\n+|(?<=[?？])\s*|(?<=ครับ)\s+|(?<=ค่ะ)\s+|(?<=คะ)\s+)", str(bubble or ""))
        kept = ""
        for part, sep in zip(pieces[::2], pieces[1::2] + [""]):
            n = count_questions(part)
            if not part.strip() or (n and asked):
                continue
            asked = asked or bool(n)
            kept += part + sep
        if kept.strip():
            out.append(kept.strip())
    return out


_DM_PCT_RE = re.compile(r"\d\s*(?:%|％|เปอร์เซ็น)")


def _states_a_percentage(text: str) -> bool:
    """A rate is never quoted; the CEO's own "no effect 100%" sentence is not a rate."""
    return bool(_DM_PCT_RE.search(text.replace(EXNESS_KB_ANSWERS["commission"], "")))


def validate_lunar_bubbles(bubbles: Sequence[str]) -> list[str]:
    """Validate 1-4 multi-bubble LuNar Agno replies on TikTok DM (`<=300` chars per bubble, 0 domains, 0 emoji)."""
    clean = [str(b or "").strip() for b in bubbles if str(b or "").strip()]
    if not clean:
        return ["empty_reply"]
    violations: list[str] = []
    if len(clean) > 4:
        violations.append(f"too_many_bubbles:{len(clean)}")
    for idx, b in enumerate(clean, 1):
        if len(b) > 300:
            violations.append(f"bubble_{idx}_exceeds_300_chars:{len(b)}")
    joined = "\n".join(clean)
    if _states_a_percentage(joined):
        violations.append("states_percentage")
    if EMOJI_RE.search(joined):
        violations.append("contains_emoji")
    if DOMAIN_OR_URL_RE.search(joined):
        violations.append("contains_url_or_domain")
    for g in BANNED_SOCIAL_GLYPHS:
        if g in joined:
            violations.append(f"banned_glyph:U+{ord(g):04X}")
    if FOREIGN_SCRIPT_RE.search(joined):
        violations.append("foreign_script_leak")
    for nick in LEAKED_NICKNAMES:
        if nick in joined:
            violations.append(f"leaked_nickname:{nick}")
    for rx in BROKER_PLATFORM_PATTERNS:
        if rx.search(joined):
            violations.append("broker_platform_confusion")
    q_count = count_questions(joined)
    max_q = (
        2
        if (
            ADMIN_ASKED_EXNESS_WALLET_CONFIRM_RE.search(joined)
            or ADMIN_SHARED_VIDEO_CONFIRM_AND_BROKER_RE.search(joined)
            or (ADMIN_TURN1_BROKER_CHOICE_RE.search(joined) and "เคยเทรด" not in joined)
        )
        else 1
    )
    if q_count > max_q:
        violations.append(f"too_many_questions:{q_count}")
    if re.search(r"\{\s*[a-zA-Z0-9_]+\s*\}", joined):
        violations.append("unresolved_placeholder")
    return violations


def validate_lunar_reply(text: str) -> list[str]:
    """Hard post-generation validator enforcing all MoonieX LuNar + HumanVoice rules."""
    violations: list[str] = []
    if not text or not text.strip():
        return ["empty_reply"]
    if len(text) > 300:
        violations.append(f"exceeds_300_chars:{len(text)}")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    max_lines = 4 if (len(lines) == 4 and STANDALONE_COPYABLE_BUBBLE_RE.fullmatch(lines[-1].strip())) else 3
    if len(lines) > max_lines:
        violations.append(f"exceeds_3_lines:{len(lines)}")
    if _states_a_percentage(text):
        violations.append("states_percentage")
    if EMOJI_RE.search(text):
        violations.append("contains_emoji")
    if DOMAIN_OR_URL_RE.search(text):
        violations.append("contains_url_or_domain")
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
    max_q = (
        2
        if (
            ADMIN_ASKED_EXNESS_WALLET_CONFIRM_RE.search(text)
            or ADMIN_SHARED_VIDEO_CONFIRM_AND_BROKER_RE.search(text)
            or (ADMIN_TURN1_BROKER_CHOICE_RE.search(text) and "เคยเทรด" not in text)
        )
        else 1
    )
    if q_count > max_q:
        violations.append(f"too_many_questions:{q_count}")
    if re.search(r"\{\s*[a-zA-Z0-9_]+\s*\}", text):
        violations.append("unresolved_placeholder")
    return violations


def _resolve_vars(
    private_vars: Mapping[str, str] | None,
    *,
    channel_slug: str = "black_liquidity",
) -> dict[str, str]:
    defaults = _channel_defaults(channel_slug)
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
    raw_line_id = (raw.get("line_oa_basic_id") or raw.get("line_oa_id") or defaults["line_oa_basic_id"]).strip()
    if raw_line_id and not raw_line_id.startswith("@"):
        raw_line_id = f"@{raw_line_id}"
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
        "line_oa_basic_id": raw_line_id or defaults["line_oa_basic_id"],
        "vip_link": vip_link,
        "line_oa_link": line_oa_link,
        "xm_existing_video_url": xm_existing_video_url,
        "xm_new_video_url": xm_new_video_url,
        "xm_payout_video_url": xm_payout_video_url,
        "exness_migrate_video_url": exness_migrate_video_url,
        "exness_new_video_url": exness_new_video_url,
    }


def _configured_or_default(value: str, default: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or (cleaned.startswith("{") and cleaned.endswith("}")):
        return default
    return cleaned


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


# The CEO's 2026-12-19 line for a shared video, without its "thanks for the video" opening.
UNREADABLE_SHARE_REPLY = "สวัสดีครับ อยากให้แอดมินช่วยอะไรสอบถามได้เลยนะครับ"


def _media_only_decision(*, has_image: bool, has_video: bool, had_admin_turn: bool) -> LunarDecision:
    """A turn with no typed text. A share TikTok web cannot show (a shared comment) gets one
    opening line; an image, a video or a chat we already answered goes to a person."""
    reason = "image" if has_image else ("video" if has_video else "unsupported_media")
    if reason != "unsupported_media" or had_admin_turn:
        return LunarDecision(action="needs_human", stage="media_only", reason=reason)
    return LunarDecision(action="reply", stage="unreadable_share_opener", reply_text=UNREADABLE_SHARE_REPLY,
                         bubbles=(UNREADABLE_SHARE_REPLY,), reason=reason)


def _build_shared_video_decision(
    shared_video_match: Mapping[str, Any],
    *,
    had_admin_turn: bool,
) -> LunarDecision:
    from lib.channel_video_catalog import (
        SAFETY_BUFFER_VIDEO_REPLY,
        build_shared_video_opening_reply,
    )

    matched = bool(shared_video_match.get("matched_our_video"))
    brk_raw = str(shared_video_match.get("broker") or "").strip().lower()
    brk = brk_raw if brk_raw in ("exness", "xm") else ""
    cta_intent = str(shared_video_match.get("cta_intent") or "").strip()
    cta_kw = str(shared_video_match.get("cta_keyword") or "").strip()
    reply = str(shared_video_match.get("opening_reply") or "").strip()
    if not reply:
        reply = build_shared_video_opening_reply(
            matched_our_video=matched,
            broker=brk or "general",
            cta_intent=cta_intent,
            cta_keyword=cta_kw,
            had_admin_turn=had_admin_turn,
        )
    if not matched:
        reply = SAFETY_BUFFER_VIDEO_REPLY
    stage = "shared_video_intent_opener" if matched else "shared_video_safety_buffer"
    return LunarDecision(
        action="reply",
        stage=stage,
        reply_text=reply,
        bubbles=(reply,),
        reason=str(shared_video_match.get("reason") or shared_video_match.get("tier") or stage),
        broker=brk,
        intent="rebate" if matched else "",
        facts={
            "shared_video_matched": matched,
            "shared_video_id": str(shared_video_match.get("video_id") or ""),
            "shared_video_tier": str(shared_video_match.get("tier") or ""),
            "broker": brk or None,
            "had_admin_turn": had_admin_turn,
        },
    )


def _money_missing_decision(facts: ConversationFacts | None = None) -> LunarDecision:
    return LunarDecision(
        action="needs_human",
        stage="escalate_money_missing",
        reason="money_missing",
        broker=(facts.broker if facts else "") or "",
        intent=(facts.intent if facts else "") or "",
    )


# CEO Q-20261226-1644-9e5a (2026-12-26): when our partner verification API is down/unavailable,
# never blame the broker; send one non-blaming holding ack and hand off.
PARTNER_API_OUTAGE_HOLDING_ACK_BUBBLES = (
    "ระบบเช็กพาร์ทเนอร์ของเราขัดข้องชั่วคราวครับ",
    "เดี๋ยวแอดมินเช็กให้แล้วแจ้งกลับครับ",
)
PARTNER_API_OUTAGE_HOLDING_ACK = " ".join(PARTNER_API_OUTAGE_HOLDING_ACK_BUBBLES)

# CEO Q-20261226-1644-9e5a (2026-12-26): usage / MT5 connection help & official broker support channels.
XM_OFFICIAL_SUPPORT_LINE = "@xmsupport"
EXNESS_OFFICIAL_SUPPORT_KEYWORD = "ติดต่อแอดมิน"

MT5_USAGE_SUPPORT_BUBBLES = (
    "เดี๋ยวแอดมินช่วยดูให้ทีละขั้นตอนครับ",
    "แคปหน้าจอส่งมาได้ทุกขั้นตอนครับ ปิดรหัสผ่านไว้ก่อนนะครับ",
)

USAGE_OR_MT5_ISSUE_RE = re.compile(
    r"(?:(?:เชื่อม|เชื่อมต่อ|ล็อกอิน|ล็อคอิน|เข้า|ติดตั้ง|ใช้|ใช้งาน)\s*mt\s?[45]\s*"
    r"(?:ไม่ได้|ไม่เป็น|ไม่ติด|ล่ม|หลุด|ยังไง|อย่างไร)?|"
    r"mt\s?[45]\s*(?:เชื่อมไม่ได้|เข้าไม่ได้|ล็อกอินไม่ได้|ล็อคอินไม่ได้|ไม่เชื่อม|"
    r"invalid\s*account|no\s*connection|connection\s*fail(?:ed)?|authorization\s*fail(?:ed)?)|"
    r"เชื่อมต่อเซิร์ฟเวอร์ไม่ได้|ล็อกอินแอปไม่ได้|ล็อคอินแอปไม่ได้|เข้าแอปเทรดไม่ได้|"
    r"ใช้งานแอปไม่เป็น|กดเปิดออเดอร์ไม่ได้)",
    re.IGNORECASE,
)

DEPOSIT_WITHDRAWAL_SUPPORT_ASK_RE = re.compile(
    r"(?:(?:ฝาก|ถอน)(?:เงิน)?[^\n]{0,20}(?:ติดต่อ|ทัก|แจ้ง|ซัพพอร์ต|แอดมิน)(?:ใคร|ที่ไหน|ช่องทางไหน|ยังไง|อย่างไร)?|"
    r"(?:ติดต่อ|ทัก|แจ้ง|ซัพพอร์ต|แอดมิน)[^\n]{0,20}(?:ฝาก|ถอน)(?:เงิน)?|"
    r"(?:ปัญหา|ติดปัญหา)(?:เรื่อง)?(?:ฝาก|ถอน)(?:เงิน)?)",
    re.IGNORECASE,
)

_DEPOSIT_WITHDRAW_NON_SUPPORT_GUARD_RE = re.compile(
    r"(?:ขั้นต่ำ|ค่าธรรมเนียม|usdt|คริปโต|crypto|เชนไหน|กี่วัน|กี่ชั่วโมง|กี่นาที|เท่าไหร่|เท่าไร|ลิงก์ตัวเอง)",
    re.IGNORECASE,
)


def build_usage_mt5_support_bubbles() -> tuple[str, ...]:
    """Step-by-step usage / MT5 connection help (CEO Q-20261226-1644-9e5a)."""
    return MT5_USAGE_SUPPORT_BUBBLES


def build_deposit_withdrawal_support_bubbles(broker: str | None = None) -> tuple[str, ...]:
    """Official broker support guidance for deposit/withdrawal issues (CEO Q-20261226-1644-9e5a).

    Directs customers to official support, offers a copy-pasteable draft asking only strictly
    necessary info, and commits to following up on the outcome.
    """
    b = str(broker or "").strip().lower()
    if b == "xm":
        return (
            f"เรื่องฝากถอนติดต่อแอดมิน XM ที่ LINE {XM_OFFICIAL_SUPPORT_LINE} ได้โดยตรงครับ",
            "เดี๋ยวผมร่างข้อความให้คัดลอกส่ง ใช้เฉพาะข้อมูลที่จำเป็นครับ",
            "ส่งแล้วติดตรงไหนหรือได้ผลยังไง แจ้งผมได้เลยครับ เดี๋ยวตามให้",
        )
    if b == "exness":
        return (
            f"เรื่องฝากถอนเปิดแชทในแอป Exness พิมพ์ {EXNESS_OFFICIAL_SUPPORT_KEYWORD} ได้เลยครับ",
            "เดี๋ยวผมร่างข้อความให้คัดลอกส่ง ใช้เฉพาะข้อมูลที่จำเป็นครับ",
            "ส่งแล้วติดตรงไหนหรือได้ผลยังไง แจ้งผมได้เลยครับ เดี๋ยวตามให้",
        )
    return (
        f"เรื่องฝากถอน XM ทัก LINE {XM_OFFICIAL_SUPPORT_LINE} ครับ",
        f"ถ้า Exness เปิดแชทในแอปแล้วพิมพ์ {EXNESS_OFFICIAL_SUPPORT_KEYWORD} ได้เลยครับ",
        "บอกโบรกมาได้ครับ ผมร่างข้อความให้ส่งและตามผลให้ครับ",
    )


def _support_guidance_decision(
    peer_text: str,
    facts: ConversationFacts,
    facts_summary: dict[str, Any],
) -> LunarDecision | None:
    """Deterministic support rules under CEO Q-20261226-1644-9e5a (never overrides missing-money escalation)."""
    if (
        is_money_missing(peer_text)
        or _extract_mt5_id(peer_text)
        or SPONSOR_OR_HUMAN_RE.search(peer_text)
        or MIGRATION_FAILED_RE.search(peer_text)
    ):
        return None
    if USAGE_OR_MT5_ISSUE_RE.search(peer_text):
        bubbles = build_usage_mt5_support_bubbles()
        return LunarDecision(
            action="reply",
            stage="kb_mt5_usage_support",
            reply_text="\n".join(bubbles),
            bubbles=bubbles,
            broker=_detect_broker_in_text(peer_text) or (facts.broker or ""),
            intent=facts.intent or "support",
            facts=facts_summary,
        )
    if (
        DEPOSIT_WITHDRAWAL_SUPPORT_ASK_RE.search(peer_text)
        and not _DEPOSIT_WITHDRAW_NON_SUPPORT_GUARD_RE.search(peer_text)
    ):
        brk = _detect_broker_in_text(peer_text) or (facts.broker or "")
        bubbles = build_deposit_withdrawal_support_bubbles(brk or None)
        return LunarDecision(
            action="reply",
            stage="kb_deposit_withdrawal_support",
            reply_text="\n".join(bubbles),
            bubbles=bubbles,
            broker=brk,
            intent=facts.intent or "support",
            facts=facts_summary,
        )
    return None


def _own_team_decision(facts: ConversationFacts | None = None) -> LunarDecision:
    return LunarDecision(
        action="needs_human",
        stage="escalate_coo_unknown_question",
        reason="own_team_income",
        broker=(facts.broker if facts else "") or "",
        intent=(facts.intent if facts else "") or "",
    )


def _exness_kb_decision(
    turns: Sequence[Turn], facts: ConversationFacts, facts_summary: dict[str, Any]
) -> LunarDecision | None:
    """The taught answers. None when the latest message is not one of them."""
    peer_text = turns[-1].text.strip()
    if _extract_mt5_id(peer_text) or SPONSOR_OR_HUMAN_RE.search(peer_text) or MIGRATION_FAILED_RE.search(peer_text):
        return None
    # The broker the customer talks about; a broker LuNar only listed in a question does not count.
    peer_broker = next(
        (b for t in reversed(turns) if t.direction == "in" and (b := _detect_broker_in_text(t.text or ""))), None
    )
    context_broker = peer_broker or facts.broker
    if asks_exness_login_form(peer_text) and context_broker == "exness" and exness_kb_applies(peer_text, context_broker):
        return LunarDecision(
            action="reply",
            stage="kb_exness_login_form",
            reply_text="\n".join(EXNESS_LOGIN_FORM_BUBBLES),
            bubbles=EXNESS_LOGIN_FORM_BUBBLES,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )
    context = "\n".join(t.text for t in turns[:-1] if t.text)
    topics = list(match_exness_kb(peer_text, context))
    impact = bool(PARTNER_CHANGE_IMPACT_QUESTION_RE.search(peer_text))
    if impact and not topics:
        topics = ["spread"]
    if not topics:
        return None
    applies = exness_kb_applies(peer_text, context_broker)
    if not applies and topics == ["spread"]:
        return None  # the older partner-impact rule still covers XM
    half = topics != ["spread"] and kb_asks_something_else(peer_text, topics)
    if not applies or half:
        return LunarDecision(
            action="needs_human",
            stage="escalate_coo_unknown_question",
            reason="untaught_question",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )
    bubbles: list[str] = []
    for topic in topics:
        bubbles.append(EXNESS_KB_ANSWERS[topic])
    if "spread" in topics:
        if impact:
            bubbles.append("เงินและออเดอร์ในพอร์ตไม่กระทบครับ เงื่อนไขบัญชีเดิม")
        bubbles.append(
            "พาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้างไหมครับ ถ้าไม่ได้ ย้ายมาทีมเราช่วยดูแลเงินคืนให้ ทักได้ตลอด 24 ชั่วโมงครับ"
        )
    stage = {"spread": "kb_partner_change_impact", "own_link": "kb_exness_own_partner_link",
             "commission": "kb_exness_commission_unaffected"}[topics[0]]
    return LunarDecision(
        action="reply",
        stage=stage,
        reply_text="\n".join(bubbles),
        bubbles=tuple(bubbles),
        broker=facts.broker or "",
        intent=facts.intent or "rebate",
        facts=facts_summary,
    )


def _build_turn1_friend_first_bubble(broker: str | None) -> str:
    """Single-bubble Friend-First greeting + intent confirm for Turn 1 / TikTok `requests` (#160)."""
    b = str(broker or "").strip().lower()
    if b == "exness":
        return "สวัสดีครับ สนใจย้ายพาร์ทเนอร์เพื่อขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"
    if b == "xm":
        return "สวัสดีครับ สนใจขอรับเงินคืนรีเบต XM ตามคลิปนี้ใช่ไหมครับ"
    return "สวัสดีครับ สนใจย้ายพาร์ทเนอร์เพื่อขอรับเงินคืนรีเบตใช่ไหมครับ"


def plan_lunar_turn(
    messages: Sequence[Any],
    *,
    private_vars: Mapping[str, str] | None = None,
    mt5_verifier: Callable[[str, str], bool | None] | None = None,
    shared_video_match: Mapping[str, Any] | None = None,
    clip_video_id: str = "",
    clip_video_ids_path: Any = None,
    clip_keywords_path: Any = None,
    channel_slug: str = "black_liquidity",
    folder: str = "",
    author: str | None = None,
    facts_mode: str | None = None,
    funnel_sink: Any = None,
    peer_id: str = "",
    occurred_at_utc: Any = None,
    prior_funnel_events: Sequence[Mapping[str, Any]] = (),
) -> LunarDecision:
    """Plan the next MoonieX LuNar Agent action for a TikTok DM conversation."""
    dec = _plan_lunar_turn_inner(
        messages,
        private_vars=private_vars,
        mt5_verifier=mt5_verifier,
        shared_video_match=shared_video_match,
        clip_video_id=clip_video_id,
        clip_video_ids_path=clip_video_ids_path,
        clip_keywords_path=clip_keywords_path,
        channel_slug=channel_slug,
        folder=folder,
    )
    out = _apply_outbound_facts_gate(
        dec,
        messages,
        channel_slug=channel_slug,
        author=author,
        facts_mode=facts_mode,
    )
    if funnel_sink is not None and peer_id and out.mt5_id and out.broker in ("xm", "exness"):
        try:
            from datetime import datetime, timezone
            from lib import cgo_funnel_events as cfe

            cfe.record_account_submission(
                platform="tiktok",
                channel_id=channel_slug,
                peer_id=peer_id,
                broker=out.broker,
                account_id=out.mt5_id,
                occurred_at_utc=occurred_at_utc or datetime.now(timezone.utc),
                submit_surface="tiktok_dm",
                sink=funnel_sink,
                prior_events=prior_funnel_events,
            )
        except Exception:  # noqa: BLE001 -- fail-closed telemetry must never alter chat delivery
            pass
    return out


def _plan_lunar_turn_inner(
    messages: Sequence[Any],
    *,
    private_vars: Mapping[str, str] | None = None,
    mt5_verifier: Callable[[str, str], bool | None] | None = None,
    shared_video_match: Mapping[str, Any] | None = None,
    clip_video_id: str = "",
    clip_video_ids_path: Any = None,
    clip_keywords_path: Any = None,
    channel_slug: str = "black_liquidity",
    folder: str = "",
) -> LunarDecision:
    """Deterministic MoonieX LuNar Agent planner (gated by plan_lunar_turn)."""
    ch_defaults = _channel_defaults(channel_slug)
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
    had_admin_turn = any(t.direction == "out" for t in turns)

    if not peer_text and latest_has_video and shared_video_match is not None:
        return _build_shared_video_decision(shared_video_match, had_admin_turn=had_admin_turn)

    # Media-only turn with no typed text (e.g. shared idol clip without matcher or bare photo) -> never guess
    if not peer_text:
        return _media_only_decision(has_image=latest_has_image, has_video=latest_has_video,
                                    had_admin_turn=had_admin_turn)

    # Foreign-only text with zero Thai/English intent (e.g. accidental foreign caption)
    if FOREIGN_SCRIPT_RE.search(peer_text) and not re.search(r"[ก-๙a-zA-Z]", peer_text):
        return LunarDecision(action="needs_human", stage="foreign_unmatched", reason="foreign_script")

    if is_money_missing(peer_text):
        return _money_missing_decision()
    if is_about_own_team(peer_text):
        return _own_team_decision()
    if EXPLICIT_HUMAN_RE.search(peer_text) or (B2B_SALES_RE.search(peer_text) and not SPONSOR_INQUIRY_RE.search(peer_text)):
        return LunarDecision(action="needs_human", stage="escalate_human", reason="human_requested")
    typed_latest_peer = "\n".join(
        m.text.strip() for m in last_turn.messages if m.text.strip() and not VISION_READ_PREFIX_RE.match(m.text)
    ).strip()
    mpk_sg1 = _clip_keyword_decision(
        channel_slug,
        typed_latest_peer,
        turns,
        facts_summary={"had_admin_turn": had_admin_turn},
        clip_video_id=clip_video_id,
        clip_video_ids_path=clip_video_ids_path,
        clip_keywords_path=clip_keywords_path,
    )
    if mpk_sg1 is not None:
        return mpk_sg1
    sponsor = plan_sponsor_intake(turns)
    if sponsor is not None:
        mode, bubbles, meta = sponsor
        if mode == "ask":
            return LunarDecision(
                action="reply",
                stage="sponsor_intake_ask",
                reply_text="\n".join(bubbles),
                bubbles=bubbles,
                reason="sponsor_intake_ask",
                intent="sponsor",
                facts={"sponsor": meta},
            )
        return LunarDecision(
            action="needs_human",
            stage="escalate_sponsor_handoff",
            reply_text="\n".join(bubbles),
            bubbles=bubbles,
            reason=f"sponsor_handoff:company={meta['has_company']},review={meta['has_review_type']}|{meta['summary'][:140]}",
            intent="sponsor",
            facts={"sponsor": meta},
        )

    v = _resolve_vars(private_vars, channel_slug=channel_slug)
    facts = extract_conversation_facts(turns, channel_slug=channel_slug)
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

    # 1. Explicit request for real human ALWAYS wins (even if it mentions sponsor)
    if EXPLICIT_HUMAN_RE.search(peer_text) or (B2B_SALES_RE.search(peer_text) and not SPONSOR_INQUIRY_RE.search(peer_text)):
        return LunarDecision(
            action="needs_human",
            stage="escalate_human",
            reason="human_requested",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 1b. Sponsor / agency intake (CEO Q-20261225-0505-f48d): ask missing items once, then hand over to COS
    sponsor = plan_sponsor_intake(turns)
    if sponsor is not None:
        mode, bubbles, meta = sponsor
        if mode == "ask":
            return LunarDecision(
                action="reply",
                stage="sponsor_intake_ask",
                reply_text="\n".join(bubbles),
                bubbles=bubbles,
                reason="sponsor_intake_ask",
                broker=facts.broker or "",
                intent="sponsor",
                facts={**facts_summary, "sponsor": meta},
            )
        return LunarDecision(
            action="needs_human",
            stage="escalate_sponsor_handoff",
            reply_text="\n".join(bubbles),
            bubbles=bubbles,
            reason=f"sponsor_handoff:company={meta['has_company']},review={meta['has_review_type']}|{meta['summary'][:140]}",
            broker=facts.broker or "",
            intent="sponsor",
            facts={**facts_summary, "sponsor": meta},
        )

    # 1b. `#156` MYPASAKON `ชีททอง1` deterministic handoff (0 domains, standalone `@mooniex` bubble)
    typed_latest_peer = "\n".join(
        m.text.strip() for m in last_turn.messages if m.text.strip() and not VISION_READ_PREFIX_RE.match(m.text)
    ).strip()
    mpk_sg1 = _clip_keyword_decision(
        channel_slug,
        typed_latest_peer,
        turns,
        facts_summary=facts_summary,
        clip_video_id=clip_video_id,
        clip_video_ids_path=clip_video_ids_path,
        clip_keywords_path=clip_keywords_path,
    )
    if mpk_sg1 is not None:
        return mpk_sg1

    # 2. Image / Screenshot fallback rule on TikTok DM -> zero-domain typed MT5 / this channel's own LINE ID
    if SCREENSHOT_INTENT_RE.search(peer_text) or (latest_has_image and not facts.intent and not facts.broker):
        line_id = v["line_oa_basic_id"]
        reply = (
            "ในแชท TikTok ส่งรูปไม่ได้ครับ รบกวนพิมพ์เลขบัญชี MT5 หรือข้อความบนหน้าจอแจ้งมาในแชทนี้ได้เลยครับ\n"
            f"หรือแอดไลน์ไอดี {line_id} ส่งรูปให้แอดมินช่อง {ch_defaults['brand_name']} เช็กต่อได้ทันทีครับ"
        )
        return LunarDecision(
            action="reply",
            stage="tiktok_image_fallback",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 3. Self-identity question ("คุณคือใคร / ชื่ออะไร") — this channel's own admin persona
    if SELF_ID_RE.search(peer_text):
        reply = f"ผมเป็นแอดมินช่อง {ch_defaults['brand_name']} ครับ ดูแลเรื่องสิทธิ์คืนค่าสเปรด การตั้งค่าพอร์ต และห้องวงในของช่องครับ"
        return LunarDecision(
            action="reply",
            stage="self_identity",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 4. Bare ack / Thanks / Resolved closing with anti-loop guard (31 Dec CEO coaching)
    prev_out_turns = [t.text for t in turns[:-1] if t.direction == "out"]
    last_admin_text = prev_out_turns[-1] if prev_out_turns else ""
    admin_awaited_yes_confirm = bool(
        last_admin_text
        and (
            ADMIN_ASKED_EXNESS_WALLET_CONFIRM_RE.search(last_admin_text)
            or ADMIN_ASKED_HAS_ACCOUNT_RE.search(last_admin_text)
        )
    )
    if is_warm_closing_reply(last_admin_text) and (
        BARE_ACK_RE.match(peer_text)
        or THANKS_CLOSURE_RE.match(peer_text)
        or (len(peer_text) <= 24 and is_resolved_thank_you_turn(peer_text))
    ):
        return LunarDecision(
            action="skip",
            stage="already_closed_ack",
            reason="already_sent_warm_closing",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )
    if BARE_ACK_RE.match(peer_text) and not admin_awaited_yes_confirm:
        return LunarDecision(
            action="skip",
            stage="bare_ack",
            reason="bare_acknowledgement",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )
    if THANKS_CLOSURE_RE.match(peer_text) or is_resolved_thank_you_turn(peer_text):
        return LunarDecision(
            action="reply",
            stage="gratitude_close",
            reply_text=WARM_CLOSING_DM,
            bubbles=(WARM_CLOSING_DM,),
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

    # 4b. The three taught Exness partner-move answers (CEO 2026-12-24)
    kb_decision = _exness_kb_decision(turns, facts, facts_summary)
    if kb_decision is not None:
        return kb_decision

    # 5. Stage 4 — Customer sent an MT4/MT5 Account ID -> VERIFY_MT5_ACCOUNT flow
    typed_peer_msgs = [
        m.text.strip()
        for m in norm
        if m.direction == "in" and m.text.strip() and not VISION_READ_PREFIX_RE.match(m.text)
    ]
    vision_peer_msgs = [
        m.text.strip()
        for m in norm
        if m.direction == "in" and m.text.strip() and VISION_READ_PREFIX_RE.match(m.text)
    ]
    all_peer_joined = "\n".join(typed_peer_msgs)
    all_admin_joined = "\n".join(t.text for t in turns if t.direction == "out" and t.text)
    latest_typed_peer = typed_peer_msgs[-1] if typed_peer_msgs else ""
    latest_typed_denied = bool(
        latest_typed_peer and EXNESS_EMAIL_DENIED_OR_WAITING_RE.search(latest_typed_peer)
    )
    channel_exness_ids = tuple(
        x
        for x in (
            ch_defaults.get("exness_partner_id"),
            "111155019" if ch_defaults.get("self_handle") == "black_liquidity" else "",
            "111153708" if ch_defaults.get("self_handle") == "mypasakon" else "",
        )
        if x
    )
    typed_email_confirmed = any(_has_positive_exness_email_approval(t) for t in typed_peer_msgs)
    vision_email_confirmed = any(
        _vision_confirms_exness_approval(vt, channel_exness_ids) for vt in vision_peer_msgs
    )
    exness_email_confirmed = (not latest_typed_denied) and (typed_email_confirmed or vision_email_confirmed)
    exness_pending_3d_mentioned = bool(
        EXNESS_PENDING_3D_RE.search(all_peer_joined) or latest_typed_denied
    )
    last_admin_asked_email = bool(
        len(turns) >= 2
        and turns[-2].direction == "out"
        and ADMIN_ASKED_EXNESS_EMAIL_CONFIRM_RE.search(turns[-2].text or "")
    )

    if not exness_email_confirmed and MISSING_CONFIRM_EMAIL_RE.search(peer_text):
        copilot_facts = {
            **facts_summary,
            "sub_goal": "exness_missing_confirmation_email",
            "last_blocker": "exness_missing_confirmation_email",
        }
        return LunarDecision(
            action="reply",
            stage="kb_exness_missing_email_copilot",
            reply_text="\n".join(COPILOT_MISSING_EMAIL_BUBBLES),
            bubbles=COPILOT_MISSING_EMAIL_BUBBLES,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=copilot_facts,
            crm_patch={
                "broker": "exness",
                "route": "change_partner",
                "stage": "steps_sent",
                "outcome_status": "in_progress",
                "blocker_code": "exness_missing_confirmation_email",
                "sub_goal": "exness_missing_confirmation_email",
                "last_blocker": "exness_missing_confirmation_email",
                "exness_approval_status": "pending_3d",
            },
        )

    if not exness_email_confirmed and (
        (last_admin_asked_email and NO_ACCOUNT_EXPLICIT_RE.search(peer_text))
        or (facts.broker == "exness" and latest_typed_denied)
    ):
        reply = (
            "พอร์ตที่เปิดก่อนอีเมลอนุมัติ ยังไม่ผูกพาร์ทเนอร์ใหม่ครับ\n"
            "รออีเมลจาก Exness ไม่เกิน 3 วัน แล้วเปิดพอร์ต MT5 Standard ใหม่ ส่งเลขมาครับ"
        )
        return LunarDecision(
            action="reply",
            stage="kb_exness_wait_3d_approval_email",
            reply_text=reply,
            bubbles=tuple(reply.splitlines()),
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
            crm_patch={
                "broker": "exness",
                "route": "change_partner",
                "stage": "steps_sent",
                "outcome_status": "in_progress",
                "blocker_code": "exness_pending_3d_approval",
                "exness_approval_status": "pending_3d",
            },
        )

    if UNKNOWN_LONG_NUMBER_RE.fullmatch(peer_text) and peer_text.strip() not in {
        *channel_exness_ids, *KNOWN_NON_ACCOUNT_NUMBERS
    }:
        # CEO 2027-01-01 (Q-20270101-0135-9e7d): a number we cannot identify is never guessed at; a person looks.
        return LunarDecision(
            action="needs_human",
            stage="escalate_unknown_number",
            reason="unknown_long_number",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )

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
            if facts.intent == "vip":
                reply_bubbles = (
                    f"ยืนยันบัญชี {latest_mt5} ภายใต้พาร์ทเนอร์เรียบร้อยนะครับ",
                    f"แอดไลน์ไอดี {v['line_oa_basic_id']} แล้วแจ้งเลข MT5 นี้เพื่อรับทางเข้าห้องวงในของช่อง {ch_defaults['brand_name']} ได้เลยครับ",
                    "ติดตรงไหนทักหาผมได้ตลอดครับ",
                )
            else:
                reply_bubbles = (
                    f"ยืนยันบัญชี {latest_mt5} เรียบร้อยนะครับ",
                    "บัญชีนี้อยู่ในระบบรับรีเบตแล้ว เริ่มเทรดได้เลยครับ",
                )
            return LunarDecision(
                action="reply",
                stage="stage5_verified_confirmed",
                reply_text="\n".join(reply_bubbles),
                bubbles=reply_bubbles,
                broker=facts.broker,
                intent=facts.intent or "rebate",
                mt5_id=latest_mt5,
                facts=facts_summary,
                crm_patch={
                    "broker": facts.broker,
                    "stage": "verified_active",
                    "outcome_status": "success",
                    "blocker_code": "none",
                    "exness_approval_status": "approved_email_received" if facts.broker == "exness" else "none",
                    "mt5_account_id": latest_mt5,
                },
            )
        # CEO Ruling (2026-12-19 17:58 TH): Exness 3-Day Partner-Migration Timer Gate — if trader chose
        # Exness `change_partner` (`migrate`), account is not yet verified under our partner, and trader
        # has not confirmed receiving Exness's approval email yet, ask softly first instead of failing!
        if (
            facts.broker == "exness"
            and facts.exness_route_preference == "migrate"
            and not exness_email_confirmed
            and not ADMIN_ASKED_EXNESS_EMAIL_CONFIRM_RE.search(all_admin_joined)
        ):
            reply = (
                "ได้รับอีเมลยืนยันจากทาง Exness ว่าย้ายพาร์ทเนอร์สำเร็จแล้วหรือยังครับ\n"
                f"ถ้ายังไม่ได้ พอร์ต {latest_mt5} ที่เปิดก่อนอนุมัติจะยังไม่ผูกพาร์ทเนอร์ใหม่ครับ รออีเมลไม่เกิน 3 วัน แล้วเปิดพอร์ต MT5 Standard ใหม่ ส่งเลขมาครับ"
            )
            return LunarDecision(
                action="reply",
                stage="stage4_exness_ask_approval_email_first",
                reply_text=reply,
                bubbles=tuple(reply.splitlines()),
                broker="exness",
                intent=facts.intent or "rebate",
                mt5_id=latest_mt5,
                facts=facts_summary,
                crm_patch={
                    "broker": "exness",
                    "route": "change_partner",
                    "stage": "steps_sent",
                    "outcome_status": "in_progress",
                    "blocker_code": "exness_pending_3d_approval",
                    "exness_approval_status": "pending_3d",
                    "mt5_account_id": latest_mt5,
                },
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
                bubbles=tuple(reply.splitlines()),
                broker=facts.broker,
                intent=facts.intent or "rebate",
                mt5_id=latest_mt5,
                facts=facts_summary,
            )
        # Partner API unavailable / dry-run -> hand off with our-side holding ack (CEO Q-20261226-1644-9e5a)
        return LunarDecision(
            action="needs_human",
            stage="stage4_verify_pending_api",
            reply_text="\n".join(PARTNER_API_OUTAGE_HOLDING_ACK_BUBBLES),
            bubbles=PARTNER_API_OUTAGE_HOLDING_ACK_BUBBLES,
            reason=f"verify_mt5:{facts.broker}:{latest_mt5}",
            broker=facts.broker,
            intent=facts.intent or "rebate",
            mt5_id=latest_mt5,
            facts=facts_summary,
        )

    # A bare broker name that answers our "which broker" question carries the earlier request with it.

    # 6. Specific LuNar KB follow-up questions mid-conversation
    # Taught KB: How to check if trader already has a partner ("เคยมีพาร์ทเนอร์ไหม ดูยังไง" — CEO Q-20261219-0952-c021)
    if CHECK_EXISTING_PARTNER_HOWTO_RE.search(peer_text):
        chk_broker = _detect_broker_in_text(peer_text) or facts.broker
        if chk_broker in ("xm", "exness"):
            b_name = "XM" if chk_broker == "xm" else "Exness"
            reply = (
                f"เข้าแชทซัพพอร์ตในหน้าสมาชิก {b_name} แล้วพิมพ์ว่า ตรวจสอบพาร์ทเนอร์ปัจจุบันของบัญชี ได้เลยครับ\n"
                f"ต่อให้เคยมีพาร์ทเนอร์เดิมอยู่แล้ว ก็สามารถย้ายหรือเปิดพอร์ตเพิ่มเพื่อรับเงินคืนสเปรดกับทีมเราได้ปกติครับ"
            )
            return LunarDecision(
                action="reply",
                stage="kb_check_existing_partner_known_broker",
                reply_text=reply,
                broker=chk_broker,
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        reply = (
            f"{greet}ตอนนี้ใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ พอจำได้ไหมว่าสมัครผ่านช่องทางไหนมาก่อน\n"
            "เดี๋ยวผมบอกวิธีเช็กพาร์ทเนอร์ผ่านแชทซัพพอร์ตของโบรกนั้นให้ครับ"
        )
        return LunarDecision(
            action="reply",
            stage="kb_check_existing_partner_ask_broker",
            reply_text=reply,
            broker="",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # Taught KB: Direct Partner ID / Link / Wallet Delivery
    # `#160` Turn-1 & TikTok `requests` 1-Bubble Friend-First Gate: NEVER fire multi-bubble
    # closing templates on the very first admin turn (`had_admin_turn == False`) or inside
    # `folder == "requests"` (1-bubble non-mutual hard limit). Send 1 Friend-First confirm first!
    is_single_bubble_gate = (not had_admin_turn) or (str(folder or "").strip().lower() == "requests")
    if (
        (PARTNER_WALLET_NUMBER_QUESTION_RE.search(peer_text) or DIRECT_PARTNER_ID_OR_LINK_REQUEST_RE.search(peer_text))
        and not MIGRATION_FAILED_RE.search(peer_text)
        and not PARTNER_CHANGE_IMPACT_QUESTION_RE.search(peer_text)
    ):
        req_b = _detect_broker_in_text(peer_text) or facts.broker
        if is_single_bubble_gate:
            confirm_b = req_b if req_b in ("xm", "exness") else ("exness" if re.search(r"(?:link\s*partner|partner\s*link|เลขกระเป๋า)", peer_text, re.IGNORECASE) else "")
            confirm_text = _build_turn1_friend_first_bubble(confirm_b)
            return LunarDecision(
                action="reply",
                stage="turn1_friend_first_confirm",
                reply_text=confirm_text,
                bubbles=(confirm_text,),
                broker=confirm_b,
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        if req_b == "xm":
            xm_code = _configured_or_default(v["xm_rebate_code"], ch_defaults["xm_code"])
            reply = (
                "ของ XM ล็อกอินหน้าสมาชิกกดเปิดบัญชีจริงเพิ่ม MT5 Standard ช่องรหัสพันธมิตรคัดลอกโค้ดด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาเช็กได้เลยครับ\n"
                f"{xm_code}"
            )
            return LunarDecision(
                action="reply",
                stage="stage3b_xm_existing_additional_account",
                reply_text=reply,
                broker="xm",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        partner_id = _configured_or_default(v["exness_partner_id"], ch_defaults["exness_partner_id"])
        facts.broker = "exness"
        facts.has_existing_account = True
        facts.exness_route_preference = "migrate"
        facts_summary["broker"] = "exness"
        facts_summary["has_existing_account"] = True
        facts_summary["exness_route_preference"] = "migrate"
        reply = _format_exness_migrate_4_bubbles(partner_id)
        return LunarDecision(
            action="reply",
            stage="stage3a_exness_migrate_steps",
            reply_text=reply,
            bubbles=tuple(reply.splitlines()),
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # Only XM reaches here: the taught Exness answers are handled in step 4b.
    if PARTNER_CHANGE_IMPACT_QUESTION_RE.search(peer_text):
        reply = (
            "ไม่มีผลกระทบกับเงินในพอร์ต ออเดอร์ที่ถืออยู่ หรือค่าสเปรดเลยครับ เงื่อนไขบัญชีเดิมทุกอย่าง\n"
            "ปกติแล้วพาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้างไหมครับ ถ้าไม่ได้ให้คืน การย้ายมาให้ทีมเราดูแล "
            "เราช่วยดูแลส่วนเงินคืนตรงนี้ให้ได้ และติดปัญหาอะไรทักสอบถามทีมงานได้ตลอด 24 ชั่วโมงเลย"
        )
        return LunarDecision(
            action="reply",
            stage="kb_partner_change_impact",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # Taught KB: Exness trader asks HOW / what steps to change/migrate partner (even after picking `new_account`,
    # e.g. @namjatakolo "ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้างครับ") -> switch route to `migrate` (`change_partner`)
    # and send the 4-bubble Exness Partner Migration steps + standalone Partner ID immediately without escalating.
    if (
        PARTNER_CHANGE_HOWTO_QUESTION_RE.search(peer_text)
        and not _PARTNER_COMPARE_OR_CONCERN_GUARD_RE.search(peer_text)
        and not PAST_TRADES_BEFORE_PARTNER_RE.search(peer_text)
        and not MIGRATION_FAILED_RE.search(peer_text)
        and ((_detect_broker_in_text(peer_text) or facts.broker) == "exness")
    ):
        partner_id = _configured_or_default(v["exness_partner_id"], ch_defaults["exness_partner_id"])
        facts.broker = "exness"
        facts.has_existing_account = True
        facts.exness_route_preference = "migrate"
        facts_summary["broker"] = "exness"
        facts_summary["has_existing_account"] = True
        facts_summary["exness_route_preference"] = "migrate"
        reply = _format_exness_migrate_4_bubbles(partner_id)
        return LunarDecision(
            action="reply",
            stage="stage3a_exness_migrate_steps",
            reply_text=reply,
            bubbles=tuple(reply.splitlines()),
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if OLD_PORT_STILL_TRADING_QUESTION_RE.search(peer_text):
        reply = (
            "พอร์ตเก่าที่เปิดก่อนผูกพาร์ทเนอร์ รีเบตยังไม่เข้าครับ "
            "โอนภายในมาเทรดพอร์ต MT5 ใหม่ที่เปิดหลังผูก แล้วส่งเลข MT5 ใหม่มาเช็กครับ"
        )
        return LunarDecision(
            action="reply",
            stage="kb_old_port_no_rebate_use_new_mt5",
            reply_text=reply,
            broker=(_detect_broker_in_text(peer_text) or facts.broker or ""),
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if PAST_TRADES_BEFORE_PARTNER_RE.search(peer_text):
        reply = (
            "ออเดอร์ก่อนผูกพาร์ทเนอร์ โบรกยังนับย้อนหลังไม่ได้ครับ "
            "พอผูกและเปิดพอร์ตใหม่แล้ว ออเดอร์ใหม่ทุกไม้เริ่มสะสมเงินคืนครับ"
        )
        return LunarDecision(
            action="reply",
            stage="kb_past_trades_before_partner",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if REBATE_LOSS_MISCONCEPTION_RE.search(peer_text):
        bubbles_loss = (
            "รีเบตคืนจากค่าสเปรดหรือค่าธรรมเนียมตาม Lot ที่เทรด ไม่ใช่คืนยอดขาดทุนครับ",
            "กำไรหรือขาดทุนก็มีค่าสเปรด รีเบตคืนส่วนนั้นให้ทุกออเดอร์ที่ปิดครับ",
        )
        return LunarDecision(
            action="reply",
            stage="kb_rebate_spread_not_loss_refund",
            reply_text="\n".join(bubbles_loss),
            bubbles=bubbles_loss,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    admin_just_asked_rate = bool(last_admin_text and ADMIN_ASKED_EXISTING_RATE_FIRST_RE.search(last_admin_text))
    if admin_just_asked_rate and PEER_HIGHER_EXISTING_RATE_RE.search(peer_text):
        reply = (
            "ถ้าเรทเดิมที่ได้รับอยู่สูงและคุ้มค่าดีอยู่แล้ว ใช้ที่เดิมต่อได้เลยนะครับ "
            "เดี๋ยวถ้าย้ายมาแล้วได้น้อยกว่าเดิมจะไม่คุ้มครับ แต่ถ้ามีพอร์ตสำรองหรือติดปัญหาอะไร ทักปรึกษาแอดมินได้ตลอดครับ"
        )
        return LunarDecision(
            action="reply",
            stage="kb_rate_pct_keep_higher_existing",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )
    if admin_just_asked_rate and (
        NO_REBATE_HISTORY_EXPLICIT_RE.search(peer_text)
        or SHORT_NO_RE.match(peer_text)
        or PEER_NEVER_RECEIVED_RATE_RE.search(peer_text)
    ):
        ask_b = "" if facts.broker else " ตอนนี้เทรดโบรกไหนอยู่ครับ XM หรือ Exness ครับ"
        reply = (
            "ถ้ายังไม่เคยรับมาก่อน แนะนำผูกไว้เลยครับ ของเราคืนกลับให้เป็นสัดส่วนที่สูงมากของค่าสเปรดทั้งหมด "
            f"ช่วยลดต้นทุนการเทรดกลับมาในทุกออเดอร์เลยครับ{ask_b}"
        )
        return LunarDecision(
            action="reply",
            stage="kb_rate_pct_explain_high_spread_share",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )
    if RATE_OR_PCT_QUESTION_RE.search(peer_text) and not admin_just_asked_rate:
        reply = f"{greet}ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ หรือยังไม่เคยรับมาก่อนครับ"
        return LunarDecision(
            action="reply",
            stage="kb_rate_pct_ask_first",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if EXPLICIT_LINK_REQUEST_OR_BROKEN_BIO_RE.search(peer_text):
        req_broker = _detect_broker_in_text(peer_text) or facts.broker
        line_id = v["line_oa_basic_id"]
        wants_migrate = (
            facts.exness_route_preference == "migrate"
            or bool(EXNESS_MIGRATE_PREF_RE.search(peer_text))
        )
        if req_broker == "xm":
            raw_code = (
                v["xm_vip_existing_code"]
                if (facts.intent == "vip" and facts.has_existing_account)
                else (v["xm_vip_new_code"] if facts.intent == "vip" else v["xm_rebate_code"])
            )
            xm_code = _configured_or_default(raw_code, ch_defaults["xm_code"])
            reply = (
                f"พับหน้าแชทกดลิงก์หน้าโปรไฟล์ช่อง หรือนำโค้ดพาร์ทเนอร์ด้านล่างไปกรอกตอนเปิดพอร์ต XM ได้เลยครับ "
                f"(ถ้าติดปัญหาแอดไลน์ไอดี {line_id} ทักรับลิงก์ตรงได้ครับ)\n"
                f"{xm_code}"
            )
        elif req_broker == "exness" and wants_migrate:
            partner_id = _configured_or_default(v["exness_partner_id"], ch_defaults["exness_partner_id"])
            reply = (
                f"แจ้งเลขด้านล่างในแชทซัพพอร์ต Exness เพื่อย้ายพาร์ทเนอร์ครับ "
                f"หรือแอดไลน์ {line_id} รับลิงก์ตรงได้ครับ\n"
                f"{partner_id}"
            )
        else:
            reply = (
                "ในแชท TikTok ระบบจำกัดการส่งลิงก์เว็บครับ แอดไลน์ไอดีด้านล่างแล้วทักมารับลิงก์สมัครตรงจากทีมงานได้เลยครับ\n"
                f"{line_id}"
            )
        return LunarDecision(
            action="reply",
            stage="kb_copyable_link_fallback",
            reply_text=reply,
            broker=req_broker if req_broker in ("xm", "exness") else "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    if GOLD_SYMBOL_QUESTION_RE.search(peer_text):
        gold_broker = _detect_broker_in_text(peer_text) or facts.broker
        if gold_broker == "xm":
            reply = "ใน XM ทองคำจะใช้ชื่อสัญลักษณ์ GOLD ครับ"
        elif gold_broker == "exness":
            reply = "ใน Exness ทองคำจะใช้ชื่อสัญลักษณ์ XAUUSD ครับ"
        else:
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
            reply = (
                "ของ XM ยอดรีเบตเข้ากระเป๋า MyWallet ทุกเช้า "
                "ดูวิธีโอนเข้าพอร์ต MT5 ได้ที่คลิปหน้าช่องเรื่อง วิธีโอนเงินคืน เข้าพอร์ต MT5 เลยครับ"
            )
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
        mig_broker = _detect_broker_in_text(peer_text) or facts.broker
        if mig_broker == "xm":
            reply = "ถ้าย้ายบัญชีเดิมไม่ได้ แนะนำเปิดบัญชีใหม่เพิ่มอีก 1 บัญชีแล้วส่งเลข MT5 ID มาให้แอดมินตรวจครับ"
            return LunarDecision(
                action="reply",
                stage="kb_migration_failed_fallback",
                reply_text=reply,
                broker="xm",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        bubbles_mig = (
            'บอท Exness ไม่ขึ้นเมนูเปลี่ยนพาร์ทเนอร์ พิมพ์ "ขอคุยกับเจ้าหน้าที่" ในแชทซัพพอร์ต แจ้งย้ายได้เลยครับ',
            "ถ้ายังติดตรงไหน แคปหน้าจอแชทในแอป Exness ส่งมาให้ผมช่วยไล่ดูไปพร้อมกันได้เลยครับ",
        )
        return LunarDecision(
            action="reply",
            stage="kb_migration_failed_fallback",
            reply_text="\n".join(bubbles_mig),
            bubbles=bubbles_mig,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    support_decision = _support_guidance_decision(peer_text, facts, facts_summary)
    if support_decision is not None:
        return support_decision

    # 6b. Untaught-question escalation guard (CEO 2026-12-18):
    # Never guess and never loop-repeat a funnel stage when the peer asks a question or raises a
    # concern that did not match any explicitly taught KB rule above. Simple Turn-1 funnel-entry
    # openers ("ขอคืนค่าเสปรดจาก exness ยังไงครับ", "คืนสเปรดยังไงครับ Xm") enter Stage 0/1/1B normally.
    is_latest_question = bool(QUESTION_CLAUSE_RE.search(peer_text) or PEER_QUESTION_RE.search(peer_text))
    if is_latest_question:
        is_clean_turn1_entry = (
            not had_admin_turn
            and (facts.intent in ("rebate", "vip", "ea", "open_account") or facts.colliding_intents)
            and not UNTAUGHT_SPECIFIC_QUESTION_RE.search(peer_text)
        )
        if not is_clean_turn1_entry:
            return LunarDecision(
                action="needs_human",
                stage="escalate_coo_unknown_question",
                reason="untaught_question",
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
            # Beginner with no broker yet -> LuNar rule #5: recommend XM first (zero domains in TikTok DM)
            xm_code = _configured_or_default(
                v["xm_vip_new_code"] if facts.intent == "vip" else v["xm_rebate_code"],
                ch_defaults["xm_code"],
            )
            if facts.consecutive_admin_questions >= 3:
                step_line = "สำหรับมือใหม่แนะนำเริ่มกับ XM เปิดบัญชี MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง แล้วส่งเลข MT5 มาเช็กครับ"
                reply = "\n".join([step_line, xm_code])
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

    # 11. Stage 3A — Exness + Existing Account (MIGRATION-V2 CASE A — 4-bubble zero-domain format w/ standalone Partner ID)
    if facts.broker == "exness" and facts.has_existing_account is True:
        partner_id = _configured_or_default(v["exness_partner_id"], ch_defaults["exness_partner_id"])
        migrate_4_bubbles = _format_exness_migrate_4_bubbles(partner_id)
        if facts.exness_route_preference is None:
            if facts.consecutive_admin_questions >= 4:
                return LunarDecision(
                    action="reply",
                    stage="stage3a_exness_migrate_after_q_cap",
                    reply_text=migrate_4_bubbles,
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
            return LunarDecision(
                action="reply",
                stage="stage3a_exness_migrate_steps",
                reply_text=migrate_4_bubbles,
                bubbles=tuple(migrate_4_bubbles.splitlines()),
                broker="exness",
                intent=facts.intent or "rebate",
                facts=facts_summary,
            )
        # facts.exness_route_preference == "new_account"
        reply = (
            "เปิด Exness บัญชีใหม่ครับ\n"
            "1. ลิงก์หน้าโปรไฟล์ช่อง > Exness > สมัครด้วยอีเมลใหม่ (ชื่อ เบอร์ บัตรเดิมได้ ไม่ต้องปิดพอร์ตเก่า)\n"
            "2. เปิดพอร์ตจริง MT5 Standard แล้วส่งเลข MT5 มาให้เช็กครับ"
        )
        return LunarDecision(
            action="reply",
            stage="stage3a_exness_new_email_steps",
            reply_text=reply,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 12. Stage 3B — XM + Existing Account (MINIMAL step + pinned clip title + 100% standalone code bubble, zero URLs)
    if facts.broker == "xm" and facts.has_existing_account is True:
        xm_code = _configured_or_default(
            v["xm_vip_existing_code"] if facts.intent == "vip" else v["xm_rebate_code"],
            ch_defaults["xm_code"],
        )
        if v["link_delivery_mode"] == "bio_link":
            step_line = (
                "ดูคลิปปักหมุดหน้าช่องเรื่อง เปิดพอร์ตเพิ่ม รับเงินคืนรีเบต ได้เลยครับ "
                "ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"
            )
        else:
            step_line = "ล็อกอิน XM เดิม กดเปิดบัญชีจริงเพิ่ม MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"
        reply = "\n".join([step_line, xm_code])
        return LunarDecision(
            action="reply",
            stage="stage3b_xm_existing_additional_account",
            reply_text=reply,
            broker="xm",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # 13. Stage 3C — New User Registration (has_existing_account is False — zero domains in TikTok DM)
    if facts.broker == "exness":
        reply = f"ลิงก์หน้าโปรไฟล์ช่อง @{ch_defaults['self_handle']} เปิด Exness MT5 Standard แล้วส่งเลข MT5 มาครับ"
        return LunarDecision(
            action="reply",
            stage="stage3c_exness_new_registration",
            reply_text=reply,
            broker="exness",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    xm_code = _configured_or_default(
        v["xm_vip_new_code"] if facts.intent == "vip" else v["xm_rebate_code"],
        ch_defaults["xm_code"],
    )
    step_line = "เข้าแอป XM เปิดบัญชีจริง MT5 Standard ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"
    reply = "\n".join([step_line, xm_code])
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
    second_window_hours: float = 47.0,
) -> LunarDecision:
    """Plan a +24h (Follow-up #1) or +47h before-window-close (Follow-up #2, MAX 2) check-in.

    Hard rules (CEO 2026-12-18):
    - Never fires if the peer replied last (`direction != 'out'`) — caller also resets `followup_count = 0`.
    - Maximum 2 follow-ups total (`followup_count >= 2` -> permanent stop).
    - Follow-up #1 requires `elapsed_hours >= 24.0`; Follow-up #2 requires `elapsed_hours >= 47.0`
      (just before TikTok's 48-hour DM window locks).
    - Zero `https://` URLs, zero emojis, <= 1 question, admin voice of THIS channel only.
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
        if (
            SPONSOR_OR_HUMAN_RE.search(last_peer_text)
            or THANKS_CLOSURE_RE.match(last_peer_text)
            or is_resolved_thank_you_turn(last_peer_text)
            or is_warm_closing_reply(turns[-1].text)
            or is_money_missing(last_peer_text)
            or is_about_own_team(last_peer_text)
        ):
            return LunarDecision(
                action="skip",
                stage="closed_or_escalated",
                reason="no_followup_needed",
                broker=facts.broker or "",
                intent=facts.intent or "",
                facts=facts_summary,
            )

    last_blocker = detect_last_blocker(turns)
    if last_blocker:
        facts_summary["last_blocker"] = last_blocker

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
        if last_blocker in ("exness_missing_confirmation_email", "broker_support_pending"):
            reply = COPILOT_FOLLOWUP_LAST_BLOCKER
        elif facts.steps_already_sent:
            reply = "เป็นไงบ้างครับ ติดขั้นตอนไหนหรือทำไม่เป็น แจ้งได้เลยนะครับ"
        else:
            reply = "สะดวกเทรดโบรกไหน หรือมีพอร์ตอยู่แล้วแจ้งผมทิ้งไว้ได้เลยนะครับ เดี๋ยวช่วยเช็กสิทธิ์ให้ครับ"
        return LunarDecision(
            action="reply",
            stage="followup_24h",
            reply_text=reply,
            broker=facts.broker or "",
            intent=facts.intent or "rebate",
            facts=facts_summary,
        )

    # followup_count == 1 -> final follow-up (+47h on TikTok DM before 48h window locks; +48h on LINE OA)
    if elapsed_hours < float(second_window_hours):
        return LunarDecision(
            action="skip",
            stage="followup_wait_47h",
            reason="under_47h",
            broker=facts.broker or "",
            intent=facts.intent or "",
            facts=facts_summary,
        )
    reply = "ยังสนใจอยู่ไหมครับ ถ้าติดตรงไหนให้แอดมินช่วยดูให้ได้นะครับ"
    return LunarDecision(
        action="reply",
        stage="followup_48h",
        reply_text=reply,
        broker=facts.broker or "",
        intent=facts.intent or "rebate",
        facts=facts_summary,
    )


DEFAULT_LUNAR_AGNO_URL = "http://127.0.0.1:18791"


def _default_post_lunar_agno(url: str, payload: dict[str, Any], timeout: float = 55.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    return data if isinstance(data, dict) else {"ok": False, "error": "non_dict_response"}


def plan_lunar_turn_or_agno(
    messages: Sequence[Any],
    *,
    customer_id: str = "",
    display_name: str = "",
    user_handle: str = "",
    vision_summary: str = "",
    shared_video_match: Mapping[str, Any] | None = None,
    clip_video_id: str = "",
    clip_video_ids_path: Any = None,
    clip_keywords_path: Any = None,
    private_vars: Mapping[str, str] | None = None,
    mt5_verifier: Callable[[str, str], bool | None] | None = None,
    agno_url: str | None = None,
    agno_transport: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    channel_slug: str = "black_liquidity",
    folder: str = "",
    author: str | None = None,
    facts_mode: str | None = None,
) -> LunarDecision:
    """Primary LuNar Agno planner with outbound_facts pre-send gate on every outgoing reply."""
    dec = _plan_lunar_turn_or_agno_inner(
        messages,
        customer_id=customer_id,
        display_name=display_name,
        user_handle=user_handle,
        vision_summary=vision_summary,
        shared_video_match=shared_video_match,
        clip_video_id=clip_video_id,
        clip_video_ids_path=clip_video_ids_path,
        clip_keywords_path=clip_keywords_path,
        private_vars=private_vars,
        mt5_verifier=mt5_verifier,
        agno_url=agno_url,
        agno_transport=agno_transport,
        channel_slug=channel_slug,
        folder=folder,
    )
    gated = _apply_outbound_facts_gate(
        dec,
        messages,
        channel_slug=channel_slug,
        author=author,
        facts_mode=facts_mode,
        row_id=None,
    )
    if dec.model_used:
        try:
            from lib.care.lunar_shadow import try_schedule_shadow_turn

            def _build_dm_shadow_ctx() -> dict[str, Any]:
                _sh_norm = normalize_messages(messages)
                _sh_turns = group_turns(_sh_norm)
                return {
                    "history": [
                        {"direction": m.direction, "text": m.text}
                        for m in _sh_norm[:-1]
                        if (m.text or "").strip()
                    ],
                    "inbound": _sh_turns[-1].text.strip() if _sh_turns else "",
                    "tool_calls": list(dec.tool_calls or ()),
                    "mt5_id_hint": str(dec.mt5_id or (dec.facts or {}).get("mt5_id") or ""),
                    "customer_ref": str(customer_id or ""),
                    "customer_name": str(display_name or ""),
                    "customer_handle": str(user_handle or ""),
                }

            try_schedule_shadow_turn(
                channel_slug=_channel_defaults(channel_slug)["agno_channel"],
                agno_action=str(dec.action or "escalate"),
                agno_bubbles=list(dec.bubbles or ()),
                agno_model=str(dec.model_used or ""),
                context_builder=_build_dm_shadow_ctx,
            )
        except Exception:  # noqa: BLE001 -- shadow must never break live reply
            pass
    return gated


def _plan_lunar_turn_or_agno_inner(
    messages: Sequence[Any],
    *,
    customer_id: str = "",
    display_name: str = "",
    user_handle: str = "",
    vision_summary: str = "",
    shared_video_match: Mapping[str, Any] | None = None,
    clip_video_id: str = "",
    clip_video_ids_path: Any = None,
    clip_keywords_path: Any = None,
    private_vars: Mapping[str, str] | None = None,
    mt5_verifier: Callable[[str, str], bool | None] | None = None,
    agno_url: str | None = None,
    agno_transport: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    channel_slug: str = "black_liquidity",
    folder: str = "",
) -> LunarDecision:
    """Primary LuNar Agno (`POST /v1/chat/turn`, channel-isolated) planner with seamless fallback
    to deterministic `plan_lunar_turn` when `127.0.0.1:18791` is offline or disabled in offline unit tests."""
    ch_defaults = _channel_defaults(channel_slug)
    clean_vision = (vision_summary or "").strip()
    eff_messages: list[Any] = list(messages)
    if clean_vision:
        eff_messages = list(messages) + [{"direction": "in", "text": clean_vision, "is_text": True}]
    norm = normalize_messages(eff_messages)
    turns = group_turns(norm)
    if not turns:
        return LunarDecision(action="skip", stage="empty_thread", reason="no_messages")
    last_turn = turns[-1]
    if last_turn.direction == "out":
        return LunarDecision(action="skip", stage="awaiting_peer", reason="last_turn_is_admin")

    peer_text = last_turn.text.strip()
    latest_has_image = any(m.has_image for m in last_turn.messages)
    latest_has_video = any(m.has_video for m in last_turn.messages)
    had_admin_turn = any(t.direction == "out" for t in turns)

    if not peer_text and not (latest_has_video and shared_video_match is not None):
        return _media_only_decision(has_image=latest_has_image, has_video=latest_has_video,
                                    had_admin_turn=had_admin_turn)
    if peer_text and FOREIGN_SCRIPT_RE.search(peer_text) and not re.search(r"[ก-๙a-zA-Z]", peer_text):
        return LunarDecision(action="needs_human", stage="foreign_unmatched", reason="foreign_script")
    if is_money_missing(peer_text):
        return _money_missing_decision()
    if is_about_own_team(peer_text):
        return _own_team_decision()
    if EXPLICIT_HUMAN_RE.search(peer_text) or (B2B_SALES_RE.search(peer_text) and not SPONSOR_INQUIRY_RE.search(peer_text)):
        return LunarDecision(action="needs_human", stage="escalate_human", reason="human_requested")
    typed_latest_peer = "\n".join(
        m.text.strip() for m in last_turn.messages if m.text.strip() and not VISION_READ_PREFIX_RE.match(m.text)
    ).strip()
    mpk_sg1 = _clip_keyword_decision(
        channel_slug,
        typed_latest_peer,
        turns,
        facts_summary={"had_admin_turn": had_admin_turn},
        clip_video_id=clip_video_id,
        clip_video_ids_path=clip_video_ids_path,
        clip_keywords_path=clip_keywords_path,
    )
    if mpk_sg1 is not None:
        return mpk_sg1
    sponsor = plan_sponsor_intake(turns)
    if sponsor is not None:
        mode, bubbles, meta = sponsor
        if mode == "ask":
            return LunarDecision(
                action="reply",
                stage="sponsor_intake_ask",
                reply_text="\n".join(bubbles),
                bubbles=bubbles,
                reason="sponsor_intake_ask",
                intent="sponsor",
                facts={"sponsor": meta},
            )
        return LunarDecision(
            action="needs_human",
            stage="escalate_sponsor_handoff",
            reply_text="\n".join(bubbles),
            bubbles=bubbles,
            reason=f"sponsor_handoff:company={meta['has_company']},review={meta['has_review_type']}|{meta['summary'][:140]}",
            intent="sponsor",
            facts={"sponsor": meta},
        )
    kb_facts = extract_conversation_facts(turns)
    kb_decision = _exness_kb_decision(
        turns, kb_facts, {"intent": kb_facts.intent, "broker": kb_facts.broker, "had_admin_turn": had_admin_turn}
    )
    if kb_decision is not None:
        return kb_decision
    support_decision = _support_guidance_decision(
        peer_text, kb_facts, {"intent": kb_facts.intent, "broker": kb_facts.broker, "had_admin_turn": had_admin_turn}
    )
    if support_decision is not None:
        return support_decision

    eff_url = (
        agno_url
        if agno_url is not None
        else (
            os.environ.get("LUNAR_AGNO_URL", "").strip()
            or (
                ""
                if (os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("LUNAR_AGNO_DISABLED") == "1")
                else DEFAULT_LUNAR_AGNO_URL
            )
        )
    )
    if not eff_url and agno_transport is None:
        return _plan_lunar_turn_inner(
            eff_messages,
            private_vars=private_vars,
            mt5_verifier=mt5_verifier,
            shared_video_match=shared_video_match,
            clip_video_id=clip_video_id,
            clip_video_ids_path=clip_video_ids_path,
            clip_keywords_path=clip_keywords_path,
            channel_slug=channel_slug,
            folder=folder,
        )

    facts = extract_conversation_facts(turns)
    earlier_user_questions = [
        t.text.strip()
        for t in turns[:-1]
        if t.direction == "in" and PEER_QUESTION_RE.search(t.text or "")
    ]
    facts_summary = {
        "intent": facts.intent,
        "broker": facts.broker,
        "has_received_rebate_before": facts.has_received_rebate_before,
        "has_existing_account": facts.has_existing_account,
        "exness_route_preference": facts.exness_route_preference,
        "mt5_id": facts.mt5_id,
        "had_admin_turn": any(t.direction == "out" for t in turns),
        "earlier_user_questions": earlier_user_questions[-4:],
    }

    transcript_lines: list[str] = []
    for m in norm[-40:]:
        b_txt = (m.text or "").strip()
        if not b_txt:
            b_txt = "[IMAGE]" if m.has_image else ("[VIDEO]" if m.has_video else "")
        if not b_txt:
            continue
        role_tag = "[USER]" if m.direction == "in" else "[ADMIN]"
        transcript_lines.append(f"{role_tag}: {b_txt}")

    latest_user_prompt = peer_text
    if not latest_user_prompt and shared_video_match is not None:
        latest_user_prompt = (
            "[USER_SHARED_VIDEO_CARD_WITHOUT_TYPED_TEXT]: "
            + json.dumps(dict(shared_video_match), ensure_ascii=False)
        )

    full_message_for_agno = fit_transcript(
        "[FULL_THREAD_TRANSCRIPT]",
        transcript_lines,
        f"[LATEST_USER_MESSAGE_TO_ANSWER_NOW]\n{latest_user_prompt}",
    )

    meta_payload: dict[str, Any] = {
        "conversation_history": "\n".join(transcript_lines),
        "extracted_facts": facts_summary,
        "broker_hint": facts.broker or str((shared_video_match or {}).get("broker") or ""),
        "intent_hint": facts.intent or ("rebate" if (shared_video_match or {}).get("matched_our_video") else ""),
        "mt5_id_hint": facts.mt5_id or "",
        "conv_id": customer_id,
        "platform_user_id": (f"@{user_handle.lstrip('@')}" if user_handle else customer_id),
        "latest_inbound": (peer_text or "[SHARED_VIDEO_CARD]")[:280],
        "folder": str(folder or ""),
        "had_admin_turn": had_admin_turn,
    }
    if clean_vision:
        meta_payload["vision_summary"] = clean_vision
    if shared_video_match is not None:
        meta_payload["shared_video_match"] = dict(shared_video_match)
    if clip_video_id:
        meta_payload["clip_video_id"] = str(clip_video_id)

    payload: dict[str, Any] = {
        "channel": ch_defaults["agno_channel"],
        "customer_id": (customer_id or display_name or "tiktok_dm_peer")[:120],
        "display_name": (display_name or customer_id or "Trader")[:120],
        "message": full_message_for_agno,
        "deliver_via_winbox": False,
        "dry_run_escalation": True,
        "metadata": meta_payload,
    }
    post_fn = agno_transport or (lambda u, p: _default_post_lunar_agno(u, p))
    target_endpoint = f"{(eff_url or DEFAULT_LUNAR_AGNO_URL).rstrip('/')}/v1/chat/turn"
    try:
        resp = post_fn(target_endpoint, payload)
    except Exception:
        return _plan_lunar_turn_inner(
            eff_messages,
            private_vars=private_vars,
            mt5_verifier=mt5_verifier,
            shared_video_match=shared_video_match,
            clip_video_id=clip_video_id,
            clip_video_ids_path=clip_video_ids_path,
            clip_keywords_path=clip_keywords_path,
            channel_slug=channel_slug,
            folder=folder,
        )

    if not isinstance(resp, dict) or not resp.get("ok"):
        return _plan_lunar_turn_inner(
            eff_messages,
            private_vars=private_vars,
            mt5_verifier=mt5_verifier,
            shared_video_match=shared_video_match,
            clip_video_id=clip_video_id,
            clip_video_ids_path=clip_video_ids_path,
            clip_keywords_path=clip_keywords_path,
            channel_slug=channel_slug,
            folder=folder,
        )

    raw_action = str(resp.get("action") or "escalate").lower()
    model_used = str(resp.get("model_used") or "gemini-3-flash-preview")
    raw_tools = resp.get("tool_calls") if isinstance(resp.get("tool_calls"), list) else []
    tool_calls = tuple(tc for tc in raw_tools if isinstance(tc, dict))
    reason = str(resp.get("reason") or "").strip()
    crm_patch = dict(resp["crm_patch"]) if isinstance(resp.get("crm_patch"), dict) else {}

    if raw_action == "skip":
        return LunarDecision(
            action="skip",
            stage="lunar_agno_skip",
            reason=reason or "lunar_agno_skip",
            broker=facts.broker or "",
            intent=facts.intent or "",
            mt5_id=facts.mt5_id or "",
            facts=facts_summary,
            tool_calls=tool_calls,
            model_used=model_used,
            crm_patch=crm_patch,
        )

    if raw_action == "reply":
        bubbles = tuple(
            clean_bubble_text(str(b))
            for b in (resp.get("bubbles") or [])
            if clean_bubble_text(str(b))
        )
        errs = validate_lunar_bubbles(bubbles)
        if bubbles and errs and all(e.startswith("too_many_questions:") for e in errs):
            trimmed = tuple(trim_to_one_question(bubbles))
            if not validate_lunar_bubbles(trimmed):  # the full gate, again
                bubbles = trimmed
        if bubbles and not validate_lunar_bubbles(bubbles):
            is_single_bubble_gate = (not had_admin_turn) or (str(folder or "").strip().lower() == "requests")
            if is_single_bubble_gate and len(bubbles) > 1:
                confirm_b = (
                    facts.broker
                    or str((shared_video_match or {}).get("broker") or "")
                    or (_detect_broker_in_text(peer_text) or "")
                    or ("exness" if re.search(r"(?:link\s*partner|partner\s*link|เลขกระเป๋า)", peer_text, re.IGNORECASE) else "")
                )
                confirm_text = _build_turn1_friend_first_bubble(confirm_b)
                return LunarDecision(
                    action="reply",
                    stage="turn1_friend_first_confirm",
                    reply_text=confirm_text,
                    bubbles=(confirm_text,),
                    reason=f"turn1_single_bubble_gate:{reason or 'clamped'}",
                    broker=confirm_b,
                    intent=facts.intent or "rebate",
                    mt5_id=facts.mt5_id or "",
                    facts=facts_summary,
                    tool_calls=tool_calls,
                    model_used=model_used,
                    crm_patch=crm_patch,
                )
            stage_name = (
                "stage3_lunar_agno_closing"
                if any(STANDALONE_COPYABLE_BUBBLE_RE.fullmatch(b.strip()) for b in bubbles)
                else "lunar_agno_reply"
            )
            return LunarDecision(
                action="reply",
                stage=stage_name,
                reply_text="\n".join(bubbles),
                reason=reason,
                broker=facts.broker or (_detect_broker_in_text("\n".join(bubbles)) or ""),
                intent=facts.intent or "rebate",
                mt5_id=facts.mt5_id or "",
                facts=facts_summary,
                bubbles=bubbles,
                tool_calls=tool_calls,
                model_used=model_used,
                crm_patch=crm_patch,
            )
        bad_errs = validate_lunar_bubbles(bubbles) if bubbles else ["empty_bubbles"]
        reason = f"lunar_agno_policy_rejected({','.join(bad_errs)}):{reason}".strip(":")

    # When customer shared a bare video card with 0 typed text, NEVER freeze as `needs_human='video'`
    # or spam COO if Agno declined/escalated — fall back to the deterministic CEO 19:17 TH video reply!
    if not peer_text and latest_has_video and shared_video_match is not None:
        fallback_dec = _build_shared_video_decision(shared_video_match, had_admin_turn=had_admin_turn)
        return LunarDecision(
            action=fallback_dec.action,
            stage=fallback_dec.stage,
            reply_text=fallback_dec.reply_text,
            reason=fallback_dec.reason,
            broker=fallback_dec.broker,
            intent=fallback_dec.intent,
            facts=fallback_dec.facts,
            bubbles=fallback_dec.bubbles,
            tool_calls=tool_calls,
            model_used=model_used,
            crm_patch=crm_patch,
        )

    esc_bubbles_cand = tuple(
        clean_bubble_text(str(b))
        for b in (resp.get("bubbles") or [])
        if clean_bubble_text(str(b))
    )
    esc_bubbles = esc_bubbles_cand if (esc_bubbles_cand and not validate_lunar_bubbles(esc_bubbles_cand)) else ()
    return LunarDecision(
        action="needs_human",
        stage="escalate_coo_unknown_question",
        reply_text="\n".join(esc_bubbles),
        reason=reason or "lunar_agno_escalated",
        broker=facts.broker or "",
        intent=facts.intent or "",
        mt5_id=facts.mt5_id or "",
        facts=facts_summary,
        bubbles=esc_bubbles,
        tool_calls=tool_calls,
        model_used=model_used,
        crm_patch=crm_patch,
    )
