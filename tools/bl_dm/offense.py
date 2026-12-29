"""Proactive Offense DM engine for BLACK LIQUIDITY (@black_liquidity) TikTok comments.

Implements CEO & COO Order (2026-12-18 20:39 TH, `COS_Standard_LunarChatClosing` §0):
1. Interest-Only Gate: Offense DM ONLY for genuine interest keywords / close typos (`tiktok-keywords.md`).
   NEVER DM general comments, casual viewers, critics, or debates.
2. 0 Follow: NEVER click Follow to unlock chat.
3. 1 Cold DM per User Lifetime: enforces BOTH `DMLedger` (`offense_attempts` + `messages` + `conversations`
   + `bl_comment_reply` `ledger.sqlite3`) AND live TikTok DM transcript empty check before typing.
4. 2-Speed 24/7 Anti-Ban Offense Pacing (CEO 2026-12-19 01:26 TH):
   - Day (`07:00-23:59` Asia/Bangkok): max `3-4` users/hour (default 3), `90-240s` inter-DM jitter.
   - Night (`00:00-06:59` Asia/Bangkok): max `1-2` users/hour (default 2), `120-300s` inter-DM jitter.
   - Rolling 24h cap: max `20` users/24h (default 20).
5. LuNar Phase 1 Turn-1 Opener: 1 short friendly bubble asking which broker they trade or offering help
   (ZERO links/domains, ZERO `%`, ZERO partner codes, ZERO emojis, <=1 question), Google Gemini API
   (`GEMINI_API_KEY`, `gemini-3-flash-preview`) primary -> OpenRouter (`OPENROUTER_WORKER_API_KEY` /
   `OPENROUTER_API_KEY`) fallback -> curated human template pool, with `< 0.85` similarity guard.
6. 24-Hour Offense Circuit Breaker: trips immediately on rate-limit toast, red `(!)` delivery failure,
   or any CAPTCHA / verification wall (NEVER solves or clicks any CAPTCHA), pausing Offense DM for 24h
   and alerting COS.
7. Step 2A / Step 2B Comment Replies (going forward) & Zero-Double-Comment Backfill for existing
   `kind='reply', status='sent'` keyword commenters.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
import json
import os
import random
import re
import sqlite3
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from tools.bl_dm.intent import load_config, match_intent
from tools.bl_dm.lunar import (
    BANNED_SOCIAL_GLYPHS,
    DOMAIN_OR_URL_RE,
    EMOJI_RE,
     validate_lunar_reply,
)
from tools.desktop_ops.ledger import fingerprint, similarity

TH_TZ = ZoneInfo("Asia/Bangkok")

OFFENSE_NIGHT_START = time(0, 0)
OFFENSE_NIGHT_END = time(7, 0)
OFFENSE_ACTIVE_START = time(0, 0)
OFFENSE_ACTIVE_END = time(23, 59, 59)
DEFAULT_OFFENSE_PER_HOUR = 3
DEFAULT_OFFENSE_NIGHT_PER_HOUR = 2
DEFAULT_OFFENSE_PER_DAY = 20
DEFAULT_OFFENSE_GAP_MIN_S = 90.0
DEFAULT_OFFENSE_GAP_MAX_S = 240.0
DEFAULT_OFFENSE_NIGHT_GAP_MIN_S = 120.0
DEFAULT_OFFENSE_NIGHT_GAP_MAX_S = 300.0
OFFENSE_SIMILARITY_MAX = 0.85

GEMINI_MODEL = "gemini-3-flash-preview"
GEMINI_URL_TMPL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_DEFAULT_MODEL = "google/gemini-3-flash-preview"

# ── Interest-Only Keyword & Anti-Debate Filters ────────────────────────────────────────────────

_URL_OR_SPAM_RE = re.compile(
    r"(?:https?://|www\.|line\.me|t\.me/|bit\.ly|แอดไลน์\s*@|ทักไลน์ผม|รับปั้นพอร์ต|การันตีกำไร)",
    re.IGNORECASE,
)

_ARGUMENTATIVE_COMMENT_RE = re.compile(
    r"(?:ไม่จริง|มั่ว|หลอก|โกง|หน้าม้า|ขายของ|จะเชื่อได้ไง|เชื่อได้เหรอ|โฆษณา|สปอนเซอร์|"
    r"ขี้โม้|ตอแหล|ไร้สาระ|อวยโบรก|กินรวบ|หลอกแมงเม่า|อย่าไปเชื่อ)",
    re.IGNORECASE,
)

# Replies written by GeminiWriter for argumentative comments even when an inbox phrase appeared
_ARGUMENTATIVE_BOT_REPLY_RE = re.compile(
    r"(?:เข้าใจในมุมมอง|เห็นต่างได้|แต่ละคนมีมุมมอง|พักผ่อนก่อนนะครับ)",
    re.IGNORECASE,
)

_INBOX_INVITE_REPLY_RE = re.compile(
    r"(?:inbox|อินบ็อกซ์|อินบอกซ์|อินบ๊อกซ์)",
    re.IGNORECASE,
)

_REBATE_INTEREST_TERMS: tuple[str, ...] = (
    "คืนสเปรด",
    "คืนเสปรด",
    "คืนสเปรต",
    "คืนสเปด",
    "คืนค่าสเปรด",
    "คืนค่าเสปรด",
    "ค่าสเปรดคืน",
    "รีเบต",
    "รีเบท",
    "rebate",
    "cashback",
    "เงินคืนสเปรด",
    "ขอคืนสเปรด",
    "เช็คต้นทุน",
    "เช็กต้นทุน",
    "ลดต้นทุนเทรด",
    "คืนค่าคอม",
)

_CHECKLIST_INTEREST_TERMS: tuple[str, ...] = (
    "เช็กลิสต์",
    "เช็คลิสต์",
    "เช็กลิส",
    "เช็คลิส",
    "ขอลิสต์",
    "เช็กโบรก",
    "เช็คโบรก",
    "วิธีเช็กโบรก",
    "วิธีเช็คโบรก",
    "checklist",
)

_EXPLAINER_INTEREST_TERMS: tuple[str, ...] = (
    "ควอนตัม",
    "quantum",
    "อธิบายเพิ่ม",
)

_ACCOUNT_OR_VIP_INTEREST_RE = re.compile(
    r"(?:เปิดพอร์ต|เปิดบัญชี|สมัครพอร์ต|สมัครเทรด|ย้ายพาร?์?ทเนอ(?:ร์?)?|ย้าย\s*partner|"
    r"เปลี่ยนพาร?์?ทเนอ(?:ร์?)?|เปลี่ยน\s*partner|ขอเข้ากลุ่ม|เข้ากลุ่ม\s*vip|กลุ่ม\s*vip|ห้อง\s*vip|"
    r"สนใจ(?:ครับ|ค่ะ|คับ|รับสิทธิ์|คืนสเปรด|รีเบต|รีเบท|สมัคร|เปิดพอร์ต)|"
    r"ขอรายละเอียด(?:ครับ|ค่ะ|หน่อย)?|สมัครยังไง(?:ครับ|ค่ะ)?|รับสิทธิ์ยังไง(?:ครับ|ค่ะ)?)",
    re.IGNORECASE,
)

_MATCHED_TERM_REASON_RE = re.compile(r"matched\s+'([^']+)'|\bkeyword:([^\s;]+)", re.IGNORECASE)

# Hard anti-leak checks on Offense Turn-1 Opener
_FORBIDDEN_OPENER_CONTENT_RE = re.compile(
    r"(?:%|เปอร์เซ็น|บาท|ดอลลาร์|usd|thb|\$|฿|898dy|1076642734510546315|484hmkqs|mnvip30|"
    r"mooniex|มูนนี่|น้องมูน|\bxm\b|exness|เอ็กซ์เนส|เอ็กเนส|เอ็กซ์เอ็ม|โค้ด|รหัสพาร์ทเนอร์|ลิงก์|ลิ้ง)",
    re.IGNORECASE,
)


def _norm_thai_compact(text: str) -> str:
    cleaned = re.sub(r"[^ก-๙a-z0-9]+", "", (text or "").lower())
    return cleaned


def _bounded_edit_distance_le1(a: str, b: str) -> bool:
    """True iff Levenshtein edit distance between `a` and `b` is <= 1."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = sum(1 for x, y in zip(a, b) if x != y)
        return diffs <= 1
    # Ensure `a` is shorter
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = diffs = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def _fuzzy_contains_term(compact_text: str, term: str) -> bool:
    norm_term = _norm_thai_compact(term)
    if not norm_term:
        return False
    if norm_term in compact_text:
        return True
    # Only allow 1-edit typo matching on multi-char Thai/ASCII keywords (len >= 5)
    if len(norm_term) < 5 or not compact_text:
        return False
    tlen = len(norm_term)
    for win_len in (tlen - 1, tlen, tlen + 1):
        if win_len < 4 or win_len > len(compact_text):
            continue
        for start in range(0, len(compact_text) - win_len + 1):
            if _bounded_edit_distance_le1(compact_text[start : start + win_len], norm_term):
                return True
    return False


@dataclass(frozen=True)
class InterestClassification:
    eligible: bool
    intent: str = ""
    matched_term: str = ""
    reason: str = ""


def classify_offense_interest(
    comment_text: str = "",
    *,
    reply_text: str = "",
    reason: str = "",
    config: Mapping[str, Any] | None = None,
) -> InterestClassification:
    """Strict Interest-Only Gate for Offense DM.

    - If `comment_text` is provided: requires genuine interest keyword / <=1-edit typo or explicit
      service interest, and rejects spam, links, casual talk, and argumentative/debate comments.
    - If `comment_text` is empty (legacy `actions` backfill row): inspects `reason` + `reply_text`
      to accept ONLY clean keyword-matched inbox-invite rows while rejecting general comments and
      argumentative debate replies.
    """
    raw_comment = (comment_text or "").strip()
    raw_reason = (reason or "").strip()
    raw_reply = (reply_text or "").strip()

    if "argues:" in raw_reason or "no_dm_argumentative" in raw_reason:
        return InterestClassification(False, reason="argumentative_comment")

    if raw_comment:
        if _URL_OR_SPAM_RE.search(raw_comment):
            return InterestClassification(False, reason="spam_or_link")
        if _ARGUMENTATIVE_COMMENT_RE.search(raw_comment):
            return InterestClassification(False, reason="argumentative_comment")

        compact = _norm_thai_compact(raw_comment)
        if not compact:
            return InterestClassification(False, reason="empty_comment")

        for term in _REBATE_INTEREST_TERMS:
            if _fuzzy_contains_term(compact, term):
                return InterestClassification(True, intent="rebate", matched_term=term, reason=f"keyword:{term}")
        for term in _CHECKLIST_INTEREST_TERMS:
            if _fuzzy_contains_term(compact, term):
                return InterestClassification(True, intent="checklist", matched_term=term, reason=f"keyword:{term}")
        for term in _EXPLAINER_INTEREST_TERMS:
            if _fuzzy_contains_term(compact, term):
                return InterestClassification(True, intent="explainer", matched_term=term, reason=f"keyword:{term}")

        m_acc = _ACCOUNT_OR_VIP_INTEREST_RE.search(raw_comment)
        if m_acc:
            hit_str = m_acc.group(0).strip()
            low_hit = hit_str.lower()
            intent = "signal_vip" if ("กลุ่ม" in low_hit or "vip" in low_hit or "ห้อง" in low_hit) else "rebate"
            return InterestClassification(True, intent=intent, matched_term=hit_str, reason=f"interest:{hit_str}")

        if config:
            im = match_intent(raw_comment, dict(config))
            if im.matched and im.intent in ("rebate", "open_account", "signal_vip"):
                return InterestClassification(
                    True,
                    intent=im.intent,
                    matched_term=im.matched_term,
                    reason=f"config_intent:{im.intent}",
                )

        return InterestClassification(False, reason="general_or_casual_comment")

    # Legacy backfill path (`actions` table where original comment text was not stored):
    m_term = _MATCHED_TERM_REASON_RE.search(raw_reason)
    if m_term:
        term = (m_term.group(1) or m_term.group(2) or "").strip()
        sub = classify_offense_interest(term, config=config)
        if sub.eligible:
            return sub
        return InterestClassification(True, intent="rebate", matched_term=term, reason=f"recorded_keyword:{term}")

    if not raw_reply or not _INBOX_INVITE_REPLY_RE.search(raw_reply):
        return InterestClassification(False, reason="general_comment_reply")
    if _ARGUMENTATIVE_BOT_REPLY_RE.search(raw_reply):
        return InterestClassification(False, reason="argumentative_debate_reply")

    if "เช็กลิสต์" in raw_reply or "เช็คลิสต์" in raw_reply or "ส่งรายการให้" in raw_reply:
        return InterestClassification(True, intent="checklist", matched_term="checklist_reply", reason="backfill_keyword_reply")
    if "สรุปให้" in raw_reply or "อธิบายให้" in raw_reply or "เล่าให้ฟัง" in raw_reply:
        return InterestClassification(True, intent="explainer", matched_term="explainer_reply", reason="backfill_keyword_reply")
    return InterestClassification(True, intent="rebate", matched_term="rebate_reply", reason="backfill_keyword_reply")


def read_backfill_comment_ledger(
    comment_ledger_path: str | Path,
    *,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read `state/bl-comment-reply/ledger.sqlite3` (`kind='reply', status='sent'`) and select
    unique genuine keyword-interest authors eligible for 1-time backfill Offense DM (0 comment reply!)."""
    path = Path(comment_ledger_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Comment ledger not found: {path}")

    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }
        if "actions" not in tables:
            return {
                "total_sent_replies": 0,
                "already_in_comment_dm_ledger": [],
                "eligible_candidates": [],
                "rejected_rows": [],
            }
        columns = {str(r[1]) for r in conn.execute('PRAGMA table_info("actions")')}
        dm_authors = {
            str(r["author"] or "").strip().lstrip("@").casefold()
            for r in conn.execute(
                "SELECT author FROM actions WHERE kind = 'dm' AND status IN ('sending', 'sent', 'skipped', 'unsure')"
            )
            if str(r["author"] or "").strip()
        }
        reply_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM actions WHERE kind = 'reply' AND status = 'sent' ORDER BY id ASC"
            ).fetchall()
        ]
    finally:
        conn.close()

    eligible: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    already_dm_in_comment_ledger: list[str] = []
    seen_handles: set[str] = set()

    for row in reply_rows:
        handle = str(row.get("author") or "").strip().lstrip("@").strip()
        if not handle:
            continue
        norm_h = handle.casefold()
        comment_text = str(row.get("comment_text") or "") if "comment_text" in columns else ""
        explicit_intent = str(row.get("intent") or "").strip() if "intent" in columns else ""
        cls = classify_offense_interest(
            comment_text,
            reply_text=str(row.get("text") or ""),
            reason=str(row.get("reason") or ""),
            config=config,
        )
        if not cls.eligible:
            rejected.append(
                {
                    "user_handle": handle,
                    "source_comment_id": str(row.get("subject") or ""),
                    "context": str(row.get("context") or ""),
                    "reason": cls.reason,
                }
            )
            continue
        if norm_h in seen_handles:
            rejected.append(
                {
                    "user_handle": handle,
                    "source_comment_id": str(row.get("subject") or ""),
                    "context": str(row.get("context") or ""),
                    "reason": "duplicate_author_in_comment_ledger",
                }
            )
            continue
        seen_handles.add(norm_h)
        if norm_h in dm_authors:
            already_dm_in_comment_ledger.append(handle)
            rejected.append(
                {
                    "user_handle": handle,
                    "source_comment_id": str(row.get("subject") or ""),
                    "context": str(row.get("context") or ""),
                    "reason": "already_in_comment_dm_ledger",
                }
            )
            continue
        eligible.append(
            {
                "user_handle": handle,
                "source_comment_id": str(row.get("subject") or ""),
                "context": str(row.get("context") or ""),
                "intent": explicit_intent or cls.intent or "rebate",
                "matched_term": cls.matched_term,
                "classification_reason": cls.reason,
                "comment_text": comment_text,
                "replied_at": str(row.get("created_at") or ""),
            }
        )

    return {
        "total_sent_replies": len(reply_rows),
        "already_in_comment_dm_ledger": already_dm_in_comment_ledger,
        "eligible_candidates": eligible,
        "rejected_rows": rejected,
    }


# ── Similarity Guard (< 0.85) ──────────────────────────────────────────────────────────────────

def max_text_similarity(candidate: str, recent_texts: Sequence[str]) -> float:
    cand_norm, cand_sha = fingerprint(candidate)
    if not cand_norm:
        return 1.0
    worst = 0.0
    for prev in recent_texts:
        prev_norm, prev_sha = fingerprint(prev)
        if not prev_norm:
            continue
        if cand_sha == prev_sha:
            return 1.0
        worst = max(worst, similarity(cand_norm, prev_norm))
    return worst


# ── LuNar Phase 1 Turn-1 Opener (1 Short Friendly Bubble, Gemini -> OpenRouter -> Pool) ────────

OFFENSE_OPENER_POOL_BY_INTENT: dict[str, tuple[str, ...]] = {
    "rebate": (
        "สวัสดีครับ เห็นคอมเมนต์ที่สนใจเรื่องคืนค่าสเปรด ตอนนี้เทรดอยู่กับโบรกเกอร์ไหนครับ",
        "ทักมาจากคอมเมนต์ใต้คลิปนะครับ ปกติใช้พอร์ตของโบรกเกอร์ค่ายไหนเทรดอยู่ครับ",
        "แอดมินทักมาดูแลจากคอมเมนต์ครับ ตอนนี้เปิดพอร์ตออกออเดอร์กับโบรกไหนอยู่แจ้งผมได้เลยครับ",
        "สวัสดีครับ เห็นถามเรื่องลดต้นทุนเทรดไว้ใต้คลิป ปัจจุบันใช้บัญชีของโบรกไหนอยู่ครับ",
        "ยินดีช่วยเช็กสิทธิ์เงินคืนสเปรดให้นะครับ ตอนนี้เทรดทองหรือคู่เงินกับโบรกเกอร์ไหนครับ",
        "แอดมินแวะมาทักจากใต้คลิปนะครับ มีพอร์ตเทรดที่ใช้อยู่แล้วเป็นของโบรกเกอร์ไหนครับ",
        "สวัสดีครับ ทักมาจากช่อง Black Liquidity นะครับ ปกติเทรดอยู่ค่ายไหนบอกให้ผมช่วยดูได้เลยครับ",
        "เห็นข้อความที่คอมเมนต์ไว้เลยทักมาดูแลครับ ตอนนี้ใช้โบรกเกอร์เจ้าไหนเทรดเป็นหลักครับ",
        "สวัสดีครับ อยากให้ทีมงานช่วยดูวิธีผูกสิทธิ์คืนสเปรดของโบรกเกอร์ไหนที่ใช้อยู่ครับ",
        "ยินดีให้ข้อมูลเรื่องลดต้นทุนต่อไม้นะครับ ปัจจุบันเปิดบัญชีเทรดไว้กับโบรกไหนครับ",
        "แอดมินเห็นคอมเมนต์สนใจแล้วนะครับ ตอนนี้มีพอร์ตอยู่แล้วหรือกำลังดูโบรกเกอร์ค่ายไหนไว้ครับ",
        "ทักมาสอบถามจากคอมเมนต์ใต้คลิปครับ ปกติออกไม้เทรดอยู่กับโบรกเกอร์ไหนแจ้งชื่อทิ้งไว้ได้เลยครับ",
        "สวัสดีครับ เดี๋ยวผมช่วยดูขั้นตอนรับเงินคืนสเปรดให้นะครับ ตอนนี้ใช้โบรกไหนเทรดอยู่ครับ",
        "แอดมินช่อง Black Liquidity ทักมาครับ ปัจจุบันเทรดพอร์ตจริงอยู่กับค่ายไหนบอกผมได้เลยนะครับ",
    ),
    "checklist": (
        "สวัสดีครับ เห็นขอเช็กลิสต์ตรวจโบรกเกอร์ไว้ใต้คลิป ตอนนี้กำลังดูหรือใช้โบรกไหนอยู่ครับ",
        "แอดมินทักมาจากคอมเมนต์เรื่องเช็กลิสต์นะครับ มีโบรกเกอร์ค่ายไหนที่อยากให้ช่วยเช็กความเสี่ยงก่อนไหมครับ",
        "ทักมาดูแลจากใต้คลิปนะครับ ปกติเทรดอยู่กับโบรกไหน หรืออยากได้แนวทางเช็กโบรกเกอร์เจ้าไหนเป็นพิเศษครับ",
        "สวัสดีครับ เห็นสนใจวิธีตรวจความน่าเชื่อถือโบรกเกอร์ ตอนนี้เปิดพอร์ตใช้ค่ายไหนอยู่ครับ",
    ),
    "explainer": (
        "สวัสดีครับ เห็นคอมเมนต์สนใจเนื้อหาใต้คลิป มีจุดไหนอยากให้สรุปเพิ่มหรือเทรดโบรกไหนอยู่ถามได้เลยครับ",
        "แอดมินทักมาจากคอมเมนต์ในคลิปนะครับ ปกติเทรดอยู่ค่ายไหนหรือติดตรงไหนพิมพ์คุยกันได้เลยครับ",
        "ทักมาดูแลจากช่อง Black Liquidity ครับ สนใจให้ช่วยอธิบายส่วนไหนเพิ่มหรือใช้โบรกไหนเทรดอยู่ครับ",
    ),
    "signal_vip": (
        "สวัสดีครับ เห็นคอมเมนต์สนใจเข้ากลุ่มเทรด ตอนนี้มีพอร์ตเทรดอยู่กับโบรกเกอร์ไหนครับ",
        "แอดมินทักมาจากคอมเมนต์ใต้คลิปนะครับ ปกติเทรดอยู่ค่ายไหน แจ้งชื่อโบรกเกอร์ให้ผมเช็กสิทธิ์เข้ากลุ่มได้เลยครับ",
        "ยินดีดูแลเรื่องสิทธิ์เข้ากลุ่มให้นะครับ ปัจจุบันใช้บัญชีเทรดของโบรกเกอร์เจ้าไหนอยู่ครับ",
    ),
}

_OPENER_SYSTEM_PROMPT = (
    "คุณคือแอดมินผู้ชายของช่อง TikTok BLACK LIQUIDITY ทักแชทส่วนตัว (Turn 1 Cold DM Opener) "
    "หาคนที่เพิ่งคอมเมนต์สนใจใต้คลิปตามระบบ LuNar Phase 1 (Friend First)\n"
    "กฎเหล็ก:\n"
    "1. เขียนแค่ 1 บับเบิลสั้นๆ บรรทัดเดียว ความยาว 45-120 ตัวอักษร น้ำเสียงสุภาพ เป็นกันเอง มีคำว่า ครับ\n"
    "2. ถามคำถามสั้นๆ เพียง 1 ข้อว่าตอนนี้เทรดอยู่กับโบรกเกอร์ไหน (หรือมีโบรกไหนอยากให้ช่วยเช็ก)\n"
    "3. ห้ามมีลิงก์ ห้ามมีโดเมนเว็บ ห้ามมีตัวเลข % หรือจำนวนเงิน ห้ามมีโค้ดพาร์ทเนอร์ ห้ามมีอีโมจิ\n"
    "4. ห้ามเอ่ยชื่อ MoonieX และห้ามระบุชื่อโบรกเกอร์ XM หรือ Exness ก่อนที่ลูกค้าจะตอบ\n"
    "5. ห้ามใช้คำซ้ำหรือรูปประโยคใกล้เคียงกับรายการ avoid เด็ดขาด\n"
    'ตอบเป็น JSON บรรทัดเดียว: {"opener":"ข้อความทักทาย 1 บรรทัด"}'
)


def validate_offense_opener(text: str) -> list[str]:
    """Return list of rule violations for a LuNar Phase 1 Turn-1 cold DM opener ([] = valid)."""
    cleaned = " ".join(str(text or "").splitlines()).strip()
    if not cleaned:
        return ["empty"]
    if "\n" in str(text or "").strip():
        return ["multi_line_not_single_bubble"]
    if len(cleaned) < 20:
        return [f"too_short:{len(cleaned)}"]
    if len(cleaned) > 200:
        return [f"too_long:{len(cleaned)}"]
    if "ครับ" not in cleaned:
        return ["missing_khrap"]
    if _FORBIDDEN_OPENER_CONTENT_RE.search(cleaned):
        return ["forbidden_opener_content"]
    lunar_probs = validate_lunar_reply(cleaned)
    if lunar_probs:
        return list(lunar_probs)
    return []


def _parse_json_opener(raw_content: str) -> str:
    s = (raw_content or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s).strip()
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and obj.get("opener"):
                return " ".join(str(obj["opener"]).split()).strip()
        except ValueError:
            pass
    first_line = next((ln.strip().strip('"') for ln in s.splitlines() if ln.strip()), "")
    return first_line


def _opener_system_prompt(channel_slug: str = "black_liquidity") -> str:
    brand = "MYPASAKON" if str(channel_slug or "").strip().lower() == "mypasakon" else "BLACK LIQUIDITY"
    return _OPENER_SYSTEM_PROMPT.replace("BLACK LIQUIDITY", brand)


def _call_gemini_opener(
    api_key: str,
    *,
    intent: str,
    comment_text: str,
    avoid_texts: Sequence[str],
    model: str = GEMINI_MODEL,
    timeout_s: float = 15.0,
    channel_slug: str = "black_liquidity",
    http_post: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
) -> str:
    user_payload = {
        "intent": intent or "rebate",
        "comment_hint": (comment_text or "")[:120],
        "avoid_recent_openers": list(avoid_texts)[:12],
    }
    body: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": _opener_system_prompt(channel_slug)}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(user_payload, ensure_ascii=False)}]}],
        "generationConfig": {
            "temperature": 0.85,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 128},
        },
    }
    url = GEMINI_URL_TMPL.format(model=model)
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    post_fn = http_post or _default_http_post_json
    resp = post_fn(url, headers, body, timeout_s)
    parts = (((resp.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
    txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought"))
    return _parse_json_opener(txt)


def _call_openrouter_opener(
    api_key: str,
    *,
    intent: str,
    comment_text: str,
    avoid_texts: Sequence[str],
    model: str = OPENROUTER_DEFAULT_MODEL,
    timeout_s: float = 15.0,
    channel_slug: str = "black_liquidity",
    http_post: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
) -> str:
    user_payload = {
        "intent": intent or "rebate",
        "comment_hint": (comment_text or "")[:120],
        "avoid_recent_openers": list(avoid_texts)[:12],
    }
    body: dict[str, Any] = {
        "model": model,
        "temperature": 0.85,
        "max_tokens": 180,
        "messages": [
            {"role": "system", "content": _opener_system_prompt(channel_slug)},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    post_fn = http_post or _default_http_post_json
    resp = post_fn(OPENROUTER_URL, headers, body, timeout_s)
    choices = resp.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
    return _parse_json_opener(str(msg.get("content") or ""))


def _default_http_post_json(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def generate_offense_opener(
    *,
    intent: str = "rebate",
    comment_text: str = "",
    avoid_texts: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    use_llm: bool = True,
    rng: random.Random | None = None,
    http_post: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
    similarity_threshold: float = OFFENSE_SIMILARITY_MAX,
    channel_slug: str = "black_liquidity",
) -> tuple[str, str]:
    """Generate 1 validated LuNar Phase 1 opener bubble `< similarity_threshold` vs `avoid_texts`.

    Order:
      1. Google Gemini API (`GEMINI_API_KEY`, `gemini-3-flash-preview`) when `use_llm=True` and key present
      2. OpenRouter API (`OPENROUTER_WORKER_API_KEY` or `OPENROUTER_API_KEY`) fallback
      3. Wide curated human-voice template pool (0 tokens, deterministic fallback)
    Returns `(opener_text, writer_source)`.
    """
    eff_env = os.environ if env is None else env
    r = rng or random.Random()
    avoid_list = [str(x).strip() for x in avoid_texts if str(x or "").strip()]
    brand_label = "MYPASAKON" if str(channel_slug or "").strip().lower() == "mypasakon" else "Black Liquidity"

    if use_llm:
        gemini_key = (eff_env.get("GEMINI_API_KEY") or "").strip()
        if gemini_key:
            local_avoid = list(avoid_list)
            for _ in range(2):
                try:
                    cand = _call_gemini_opener(
                        gemini_key,
                        intent=intent,
                        comment_text=comment_text,
                        avoid_texts=local_avoid,
                        channel_slug=channel_slug,
                        http_post=http_post,
                    )
                except Exception:
                    break
                if not validate_offense_opener(cand) and max_text_similarity(cand, local_avoid) < similarity_threshold:
                    return cand, f"gemini/{GEMINI_MODEL}"
                if cand:
                    local_avoid.append(cand)

        or_key = (eff_env.get("OPENROUTER_WORKER_API_KEY") or eff_env.get("OPENROUTER_API_KEY") or "").strip()
        if or_key:
            local_avoid = list(avoid_list)
            for _ in range(2):
                try:
                    cand = _call_openrouter_opener(
                        or_key,
                        intent=intent,
                        comment_text=comment_text,
                        avoid_texts=local_avoid,
                        channel_slug=channel_slug,
                        http_post=http_post,
                    )
                except Exception:
                    break
                if not validate_offense_opener(cand) and max_text_similarity(cand, local_avoid) < similarity_threshold:
                    return cand, f"openrouter/{OPENROUTER_DEFAULT_MODEL}"
                if cand:
                    local_avoid.append(cand)

    # Curated template pool fallback: shuffle intent pool + general rebate pool
    primary_pool = [
        x.replace("Black Liquidity", brand_label)
        for x in OFFENSE_OPENER_POOL_BY_INTENT.get(intent, OFFENSE_OPENER_POOL_BY_INTENT["rebate"])
    ]
    backup_pool = [
        x.replace("Black Liquidity", brand_label)
        for x in OFFENSE_OPENER_POOL_BY_INTENT["rebate"]
        if x.replace("Black Liquidity", brand_label) not in primary_pool
    ]
    r.shuffle(primary_pool)
    r.shuffle(backup_pool)
    candidates = primary_pool + backup_pool

    best_text = candidates[0]
    best_sim = 2.0
    for cand in candidates:
        if validate_offense_opener(cand):
            continue
        sim = max_text_similarity(cand, avoid_list)
        if sim < similarity_threshold:
            return cand, "template"
        if sim < best_sim:
            best_text, best_sim = cand, sim
    return best_text, "template"


# ── Step 2A & Step 2B Varied Public Comment Replies (< 0.85 similarity guard) ──────────────────

STEP_2A_DM_SENT_COMMENT_REPLIES: tuple[str, ...] = (
    "แอดมินติดต่อไปแล้วนะครับ",
    "แอดมินติดต่อไปนะครับ",
    "ส่งข้อความไปหาแล้วครับ",
    "ทักแชทไปหาแล้วนะครับ",
    "แอดมินทักข้อความส่วนตัวไปดูแลให้แล้วนะครับ",
    "เช็กช่องข้อความได้เลยครับ แอดมินทักไปหาแล้วครับ",
    "ส่งแชทส่วนตัวไปสอบถามรายละเอียดให้แล้วนะครับ",
    "แอดมินแวะไปทักในกล่องข้อความไว้ให้แล้วครับ",
    "ทักไปในแชทเรียบร้อยแล้วนะครับ ลองเปิดดูได้เลยครับ",
    "ทีมงานส่งข้อความทักไปดูแลให้แล้วนะครับ",
)

STEP_2B_DM_BLOCKED_COMMENT_REPLIES: tuple[str, ...] = (
    "แอดมินส่งข้อความไม่ได้ รบกวนทักกลับมาด้วยนะครับ",
    "ทักกลับมาด้วยนะครับ แอดมินส่งข้อความหาไม่ได้ครับ",
    "รบกวนทัก inbox นะครับ แอดมินทักไปไม่ได้ครับ",
    "ทักหาผมส่วนตัวได้เลยนะครับ",
    "ระบบปิดรับข้อความไว้ รบกวนทักแชทมาหาแอดมินหน่อยนะครับ",
    "แอดมินทักแชทไปไม่เข้า รบกวนกดส่งข้อความทักมาก่อนนะครับ",
    "ฝั่งคุณตั้งค่าปิดรับแชทไว้ รบกวนทัก inbox หาทีมงานได้เลยครับ",
    "กดส่งข้อความหาไม่ผ่านครับ รบกวนทักแชทช่องเข้ามาได้เลยนะครับ",
    "รบกวนส่งข้อความทักมาก่อนนะครับ แอดมินเริ่มแชทไปหาไม่ได้ครับ",
    "ทักข้อความส่วนตัวเข้ามาได้เลยนะครับ ระบบล็อกไม่ให้แอดมินทักก่อนครับ",
)


def _pick_least_similar_reply(
    pool: Sequence[str],
    *,
    avoid_texts: Sequence[str] = (),
    rng: random.Random | None = None,
    similarity_threshold: float = OFFENSE_SIMILARITY_MAX,
) -> str:
    r = rng or random.Random()
    items = list(pool)
    r.shuffle(items)
    best = items[0]
    best_sim = 2.0
    for cand in items:
        sim = max_text_similarity(cand, avoid_texts)
        if sim < similarity_threshold:
            return cand
        if sim < best_sim:
            best, best_sim = cand, sim
    return best


def pick_dm_sent_comment_reply(
    *,
    avoid_texts: Sequence[str] = (),
    rng: random.Random | None = None,
    similarity_threshold: float = OFFENSE_SIMILARITY_MAX,
) -> str:
    """Step 2A: short varied comment reply confirming we already sent them a proactive DM."""
    return _pick_least_similar_reply(
        STEP_2A_DM_SENT_COMMENT_REPLIES,
        avoid_texts=avoid_texts,
        rng=rng,
        similarity_threshold=similarity_threshold,
    )


def pick_dm_blocked_comment_reply(
    *,
    avoid_texts: Sequence[str] = (),
    rng: random.Random | None = None,
    similarity_threshold: float = OFFENSE_SIMILARITY_MAX,
) -> str:
    """Step 2B: short varied comment reply asking the user to DM us when their privacy blocks DMs."""
    return _pick_least_similar_reply(
        STEP_2B_DM_BLOCKED_COMMENT_REPLIES,
        avoid_texts=avoid_texts,
        rng=rng,
        similarity_threshold=similarity_threshold,
    )


# ── 2-Speed 24/7 Anti-Ban Offense Pacing (Day 07-24 <=3-4/hr 90-240s; Night 00-07 <=1-2/hr 120-300s; <=20/24h) ─

@dataclass(frozen=True)
class OffensePaceDecision:
    allowed: bool
    reason: str = ""
    wait_s: float = 0.0
    detail: str = ""


def is_offense_night_window(
    now: datetime,
    *,
    night_start: time = OFFENSE_NIGHT_START,
    night_end: time = OFFENSE_NIGHT_END,
) -> bool:
    """True iff `now` in `Asia/Bangkok` falls within late-night slow-gear `[00:00, 07:00)`."""
    local_t = now.astimezone(TH_TZ).time()
    return night_start <= local_t < night_end


def in_offense_active_window(
    now: datetime,
    *,
    active_start: time = OFFENSE_ACTIVE_START,
    active_end: time = OFFENSE_ACTIVE_END,
) -> bool:
    """24/7 Always-On (CEO 2026-12-19): True across all 24h unless caller passes a custom sub-window."""
    if active_start == time(0, 0) and active_end >= time(23, 59):
        return True
    local_t = now.astimezone(TH_TZ).time()
    return active_start <= local_t < active_end


def seconds_until_offense_window(
    now: datetime,
    *,
    active_start: time = OFFENSE_ACTIVE_START,
    active_end: time = OFFENSE_ACTIVE_END,
) -> float:
    if in_offense_active_window(now, active_start=active_start, active_end=active_end):
        return 0.0
    local = now.astimezone(TH_TZ)
    target = datetime.combine(local.date(), active_start, tzinfo=TH_TZ)
    if local.time() >= active_end:
        target += timedelta(days=1)
    return max(0.0, (target - local).total_seconds())


def check_offense_pace(
    *,
    ledger: Any,
    now: datetime | None = None,
    per_hour: int = DEFAULT_OFFENSE_PER_HOUR,
    night_per_hour: int = DEFAULT_OFFENSE_NIGHT_PER_HOUR,
    per_day: int = DEFAULT_OFFENSE_PER_DAY,
    min_gap_s: float = DEFAULT_OFFENSE_GAP_MIN_S,
    night_min_gap_s: float = DEFAULT_OFFENSE_NIGHT_GAP_MIN_S,
    active_start: time = OFFENSE_ACTIVE_START,
    active_end: time = OFFENSE_ACTIVE_END,
) -> OffensePaceDecision:
    """Enforce 24h circuit breaker and 2-speed 24/7 anti-ban pacing:
    - Day (`07:00-23:59 TH`): `<= 3-4/hr`, `>= 90s` gap
    - Night (`00:00-06:59 TH`): `<= 1-2/hr`, `>= 120s` gap
    - Rolling 24h cap: `<= 20/24h`
    """
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    breaker = ledger.get_offense_circuit_breaker(now=ref) if hasattr(ledger, "get_offense_circuit_breaker") else None
    if breaker:
        return OffensePaceDecision(
            False,
            reason="circuit_breaker_active",
            wait_s=float(breaker.get("remaining_s") or 0.0),
            detail=f"paused_until={breaker.get('paused_until')} ({breaker.get('reason')})",
        )

    if not in_offense_active_window(ref, active_start=active_start, active_end=active_end):
        wait_s = seconds_until_offense_window(ref, active_start=active_start, active_end=active_end)
        local_str = ref.astimezone(TH_TZ).strftime("%H:%M TH")
        return OffensePaceDecision(
            False,
            reason="outside_active_hours",
            wait_s=round(wait_s, 1),
            detail=f"current={local_str}",
        )

    is_night = is_offense_night_window(ref)
    if is_night:
        eff_hour_cap = max(1, min(2, int(night_per_hour), int(per_hour)))
        eff_min_gap = max(float(min_gap_s), float(night_min_gap_s)) if min_gap_s > 0 else 0.0
    else:
        eff_hour_cap = max(1, min(4, int(per_hour)))
        eff_min_gap = float(min_gap_s)
    eff_day_cap = max(1, min(20, int(per_day)))

    since_1h = (ref - timedelta(hours=1)).isoformat(timespec="seconds").replace("+00:00", "Z")
    since_24h = (ref - timedelta(hours=24)).isoformat(timespec="seconds").replace("+00:00", "Z")
    day_count = ledger.count_outbound_since(since_24h, mode="offense")
    if day_count >= eff_day_cap:
        return OffensePaceDecision(
            False,
            reason="offense_day_cap",
            wait_s=0.0,
            detail=f"sent_24h={day_count}/{eff_day_cap}",
        )

    hour_count = ledger.count_outbound_since(since_1h, mode="offense")
    if hour_count >= eff_hour_cap:
        gear_lbl = "night" if is_night else "day"
        return OffensePaceDecision(
            False,
            reason="offense_hour_cap",
            wait_s=0.0,
            detail=f"sent_1h={hour_count}/{eff_hour_cap} ({gear_lbl})",
        )

    last_iso = ledger.last_outbound_at(mode="offense")
    if last_iso and eff_min_gap > 0:
        from tools.bl_dm.ledger import parse_utc_iso

        last_dt = parse_utc_iso(last_iso)
        if last_dt is not None:
            elapsed = (ref - last_dt).total_seconds()
            if elapsed < eff_min_gap:
                rem = round(eff_min_gap - elapsed, 1)
                return OffensePaceDecision(
                    False,
                    reason="gap_not_elapsed",
                    wait_s=rem,
                    detail=f"elapsed={round(elapsed, 1)}s < min_gap={eff_min_gap}s",
                )

    return OffensePaceDecision(True)


def next_offense_gap_sec(
    *,
    rng: random.Random | None = None,
    min_s: float = DEFAULT_OFFENSE_GAP_MIN_S,
    max_s: float = DEFAULT_OFFENSE_GAP_MAX_S,
    prev_gap_s: float | None = None,
    now: datetime | None = None,
) -> float:
    """Randomized inter-DM delay: `90-240s` during day (`07:00-23:59 TH`), `120-300s` late night (`00:00-06:59 TH`)."""
    r = rng or random.Random()
    if now is not None and is_offense_night_window(now):
        lo = max(DEFAULT_OFFENSE_NIGHT_GAP_MIN_S, float(min_s))
        hi = max(lo + 20.0, min(DEFAULT_OFFENSE_NIGHT_GAP_MAX_S, max(float(max_s), DEFAULT_OFFENSE_NIGHT_GAP_MAX_S)))
    else:
        lo = max(90.0, float(min_s))
        hi = max(lo + 10.0, min(240.0, float(max_s)))
    for _ in range(6):
        val = round(r.uniform(lo, hi), 2)
        if prev_gap_s is None or abs(val - prev_gap_s) >= 12.0 or (hi - lo) < 25.0:
            return val
    return round(r.uniform(lo, hi), 2)
