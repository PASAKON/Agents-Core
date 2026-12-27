"""Per-channel outbound fact table & pre-send code gate for MoonieX Care / LuNar.

Single shared helper (zero network, zero model tokens) ensuring every outbound
URL, partner code, and 6+-digit number in a reply either:
  1. Belongs to THIS channel's verified fact table (`lib/care/channels.py` +
     `lib/channel_video_catalog.py`), OR
  2. Was typed by this customer (or returned for this customer by the broker API).

Anything else MUST NOT be sent (`ok=False`, `action="escalate"` to a human admin).
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

import yaml

from lib.care.channels import ACCOUNT_ALIASES, CARE_CHANNELS
from lib.channel_video_catalog import CANONICAL_CHANNEL_VIDEOS, CHANNEL_HANDLES

_EXTRA_CHANNEL_ALIASES: dict[str, str] = {
    "bl_tiktok_dm": "black_liquidity",
    "bl_dm": "black_liquidity",
    "bl_line_oa": "black_liquidity",
    "line_bl": "black_liquidity",
    "line_mooniex": "mooniex",
}

_URL_RE = re.compile(r"https?://[^\s<>()\"'\]]+", re.IGNORECASE)
# Any web address written without a scheme, on any domain: a list of known link sites misses the next one.
_BARE_LINK_RE = re.compile(
    r"(?<![/@\w.-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}(?![a-z0-9])(?:/[^\s<>()\"'\]]*)?",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"(?<!\d)\d{1,2}[-/]\d{1,2}[-/]\d{2,4}(?!\d)")
_DIGIT_GAP_RE = re.compile(r"(?<=\d)[ ,-](?=\d)")
# A token that mixes capitals and digits looks like a partner code, wherever it stands.
_MIXED_CODE_RE = re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{5,24}(?![A-Za-z0-9_-])")
_INSTRUMENTS = frozenset({"US100", "US500", "NAS100", "SPX500", "GER30", "GER40", "UK100", "JP225", "USTEC100"})
_TRAILING_PUNCT = ".,;:!?)}\"]'"
_LONG_NUMBER_RE = re.compile(r"(?<!\d)\d{6,}(?!\d)")
_STANDALONE_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,24}$")
_CODE_PROMPT_TAIL_RE = re.compile(
    r"(?:รหัสพาร์ทเนอร์|รหัสพันธมิตร|เลขพาร์ทเนอร์|พาร์ทเนอร์โค้ด|โค้ดพาร์ทเนอร์|โค้ด|"
    r"partner\s*code|partner\s*id|affiliate\s*code|code)\s*(?:คือ|เป็น|:|=|\s)*$",
    re.IGNORECASE,
)
_UPPER_CODE_RE = re.compile(r"^(?=.*[A-Z])[A-Z0-9]{4,24}$")
_LABELED_CODE_RE = re.compile(
    r"(?:รหัสพาร์ทเนอร์|รหัสพันธมิตร|เลขพาร์ทเนอร์|พาร์ทเนอร์โค้ด|โค้ดพาร์ทเนอร์|โค้ด|"
    r"partner\s*code|partner\s*id|affiliate\s*code|code)(?:[\u0E00-\u0E7F ]{0,20}(?:คือ|เป็น|:|=)|\s)\s*"
    r"([A-Za-z0-9][A-Za-z0-9_-]{2,24})",
    re.IGNORECASE,
)
_MISSING_MONEY_RE = re.compile(
    r"(?:เงินหาย|ฝากเงิน.{0,20}(?:ไม่เข้า|หาย)|ถอนเงิน.{0,20}(?:ไม่เข้า|หาย)|ยอดเงิน.{0,12}ไม่เข้า)",
    re.IGNORECASE,
)
_PCT_RE = re.compile(r"(?:%|เปอร์เซ็นต์|เปอร์เซ็น|percent)", re.IGNORECASE)
_DETAIL_PROMISE_RE = re.compile(
    r"(?:เดี๋ยว.{0,16}ส่งรายละเอียด|จะส่งรายละเอียด|ส่งรายละเอียด.{0,12}ให้(?:เช็ก|ดู))",
    re.IGNORECASE,
)
# Approved policy sentences (COS & CEO Q-20261218-1925-e9cd).
# Single allowlist so find_unverified_policy_claims never flags approved wording.
VERIFIED_XM_PAYOUT_LINE = "รีเบตจะเข้า MyWallet อัตโนมัติทุกวัน ประมาณ 8-11 โมง ของการเทรดวันก่อนครับ"
APPROVED_POLICY_LINES: tuple[str, ...] = (
    VERIFIED_XM_PAYOUT_LINE,
    "ถ้าเทรดวันจันทร์ รีเบตจะเข้า MyWallet วันอังคารนะครับ",
    "ถ้าวันจันทร์เทรดแล้วยังไม่เข้า แจ้งแอดมินได้เลยนะครับ",
)

# Unverified policy claims (payout/transfer schedule days or SLAs, minimums, fees, conditions).
# Day claims ONLY trigger when the SAME bubble states a payout/transfer/credit schedule.
_PAYOUT_VERB_RE = r"(?:เข้า|จ่าย|โอน|คืน|ส่ง|เคลียร์|ตัดรอบ|credit|pay(?:out)?|transfer)"
_WEEKDAY_CORE_RE = r"(?:วัน)?(?:จันทร์|อังคาร|พุธ|พฤหัส(?:บดี)?|ศุกร์|เสาร์|อาทิตย์)|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
_POLICY_DAY_RE = re.compile(
    r"(?:"
    rf"(?:ทุก|เฉพาะ|รอบ)\s*(?:{_WEEKDAY_CORE_RE})s?"
    rf"|\b(?:every|on)\s+(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)s?\b"
    r"|(?:สัปดาห์|อาทิตย์|เดือน)ละ\s*\d*\s*ครั้ง"
    r"|ทุก(?:สัปดาห์|สิ้นเดือน|ต้นเดือน)"
    r"|(?:เข้า|จ่าย|โอน|คืน).{0,16}(?:ภายใน|ไม่เกิน)\s*\d+\s*(?:ชั่วโมง|ชม\.?|นาที|วัน(?:ทำการ)?|hours?|days?)"
    r"|(?:ภายใน|ไม่เกิน)\s*\d+\s*(?:ชั่วโมง|ชม\.?|วันทำการ|hours?|days?).{0,12}(?:เข้า|จ่าย|โอน|คืน)"
    r")",
    re.IGNORECASE,
)
_POLICY_BARE_DAY_RE = re.compile(rf"(?:{_WEEKDAY_CORE_RE})", re.IGNORECASE)
_POLICY_MINIMUM_RE = re.compile(
    r"(?:"
    r"(?:ไม่มี|ไม่จำกัด|ไม่ต้องมี)\s*ขั้นต่ำ"
    r"|(?:ฝาก|ถอน|เติม|เปิดพอร์ต|เริ่มต้น)\s*ขั้นต่ำ"
    r"|ขั้นต่ำ\s*(?:อยู่ที่|ประมาณ|คือ|เพียง|แค่)?\s*\d+"
    r"|(?:ฝาก|เติม|โอน|ใช้|มี|เริ่ม|เริ่มต้น|เปิด(?:พอร์ต|บัญชี)?)\s*(?:แค่|เพียง|ประมาณ|อย่างน้อย)?\s*\d+(?:\s*[-–]\s*\d+)?\s*(?:ดอล(?:ลาร์)?|usd|บาท|thb|\$|เหรียญ)"
    r"|\bno\s+minimum(?:\s+deposit|\s+withdrawal)?\b"
    r"|\bminimum\s+(?:deposit|withdrawal)\b"
    r")",
    re.IGNORECASE,
)
_POLICY_FEE_RE = re.compile(
    r"(?:"
    r"(?:ไม่มี|ไม่เสีย|ไม่หัก|ไม่เก็บ|ไม่ต้องเสีย|ฟรี)\s*ค่าธรรมเนียม"
    r"|ค่าธรรมเนียม\s*(?:อยู่ที่|ประมาณ|คือ|แค่)?\s*\d+"
    r"|\b(?:no|zero|free|without)\s+fees?\b"
    r")",
    re.IGNORECASE,
)
_POLICY_CONDITION_RE = re.compile(
    r"(?:"
    r"ต้อง(?:เทรด|ถือออเดอร์|ถือไม้|เปิดออเดอร์|ปิดออเดอร์|ฝาก)\s*(?:อย่างน้อย|ขั้นต่ำ|เกิน|ครบ)\s*\d+"
    r"|เงื่อนไขคือต้อง\s*(?:เทรด|ถือ|ฝาก|ปิด)"
    r")",
    re.IGNORECASE,
)
_POLICY_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("unverified_day", _POLICY_DAY_RE),
    ("unverified_minimum", _POLICY_MINIMUM_RE),
    ("unverified_fee", _POLICY_FEE_RE),
    ("unverified_condition", _POLICY_CONDITION_RE),
)
_POLICY_CONTEXT_RE = re.compile(rf"(?:{_PAYOUT_VERB_RE}|รีเบต|รีเบท|rebate|เงินคืน|mywallet|กระเป๋า)", re.IGNORECASE)
_QUESTION_END_RE = re.compile(r"(?:ไหม|มั้ย|หรือเปล่า|เหรอ|หรอ|\?)\s*(?:ครับ|ค่ะ|คะ|นะ|นะครับ)?\s*$")


def _strip_approved_policy_lines(text: str) -> str:
    out = str(text or "")
    for line in APPROVED_POLICY_LINES:
        out = out.replace(line, " ")
    return out


def find_unverified_policy_claims(
    bubbles: Sequence[str] | str,
    *,
    customer_text: str = "",
) -> list[str]:
    """Detect outbound policy facts (payout day/SLA, minimum, fee, condition) not in approved allowlist."""
    bubble_list = [bubbles] if isinstance(bubbles, str) else [str(b or "") for b in (bubbles or ())]
    cust = str(customer_text or "").lower()
    hits: list[str] = []
    for raw_bubble in bubble_list:
        bubble = _strip_approved_policy_lines(raw_bubble).strip()
        if not bubble:
            continue
        is_q = bool(_QUESTION_END_RE.search(bubble))
        has_payout_ctx = bool(_POLICY_CONTEXT_RE.search(bubble)) and bool(re.search(_PAYOUT_VERB_RE, bubble, re.IGNORECASE))
        for label, pat in _POLICY_CLAIM_PATTERNS:
            if label == "unverified_minimum" and is_q:
                continue
            for m in pat.finditer(bubble):
                span = " ".join(m.group(0).split())
                if span.lower() in cust and label == "unverified_day":
                    continue
                tag = f"{label}:{span}"
                if tag not in hits:
                    hits.append(tag)
        # Bare weekday ("วันอังคาร") only counts when THIS SAME bubble states a payout/transfer schedule.
        if has_payout_ctx and not is_q:
            for m in _POLICY_BARE_DAY_RE.finditer(bubble):
                span = " ".join(m.group(0).split())
                if span.lower() in cust:
                    continue
                # Avoid flagging phrases like "วันจันทร์เทรด" / "ตลาดปิดวันเสาร์" without payout verb on the day.
                if re.search(r"ตลาดปิด|วันหยุด|เปิดตลาด", bubble):
                    continue
                # Require a payout verb adjacent to a bare day unless it's already caught by _POLICY_DAY_RE.
                tag = f"unverified_day:{span}"
                if tag not in hits and not any(h.startswith("unverified_day:") for h in hits):
                    hits.append(tag)
    return hits
# Words after "code" / "โค้ด" that are normal prose labels, not partner codes.
_PROSE_CODE_WORDS = frozenset({"mt4", "mt5", "xm", "exness", "usd", "thb", "lot", "lots", "vip", "ib"})


@dataclass(frozen=True)
class ChannelFactTable:
    channel: str
    display_name: str
    partner_codes: tuple[str, ...]
    links: tuple[tuple[str, str], ...]       # (key, url)
    video_urls: tuple[tuple[str, str], ...]  # (title, url)
    long_numbers: frozenset[str]

    @property
    def allowed_urls(self) -> frozenset[str]:
        return frozenset(_url_key(u) for _, u in (*self.links, *self.video_urls))

    @property
    def allowed_codes_upper(self) -> frozenset[str]:
        return frozenset(c.upper() for c in self.partner_codes)


def resolve_channel_slug(channel_slug: str) -> str:
    key = (channel_slug or "mooniex").strip().lower()
    if key in _EXTRA_CHANNEL_ALIASES:
        return _EXTRA_CHANNEL_ALIASES[key]
    if key in ACCOUNT_ALIASES:
        return ACCOUNT_ALIASES[key]
    raise ValueError(f"unknown channel_slug: {channel_slug!r}")


def _norm_url(url: str) -> str:
    s = str(url or "").strip().rstrip(_TRAILING_PUNCT)
    # Strip a single trailing slash only when there is no query or fragment.
    if "?" not in s and "#" not in s and s.endswith("/"):
        s = s[:-1]
    return s


def _url_key(url: str) -> str:
    """What two spellings of one address share: no scheme, host in small letters, path untouched."""
    host, slash, rest = re.sub(r"^https?://", "", _norm_url(url), flags=re.IGNORECASE).partition("/")
    return host.lower() + slash + rest


def _strip_trailing_thai_punct(url: str) -> str:
    s = str(url or "").strip().rstrip(_TRAILING_PUNCT)
    # Keep URLs clean if followed immediately by Thai particles without whitespace.
    m = re.match(r"^(https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+)", s, re.IGNORECASE)
    return _norm_url(m.group(1) if m else s)


def build_channel_fact_table(channel_slug: str) -> ChannelFactTable:
    canonical = resolve_channel_slug(channel_slug)
    prof = CARE_CHANNELS[canonical]
    codes: list[str] = []
    links: list[tuple[str, str]] = []
    long_nums: set[str] = set()
    for k, raw_val in (prof.partner_config or {}).items():
        val = str(raw_val or "").strip()
        if not val:
            continue
        if val.lower().startswith("http"):
            links.append((k, val))
        else:
            codes.append(val)
            long_nums.update(_LONG_NUMBER_RE.findall(val))

    videos: list[tuple[str, str]] = []
    handle = CHANNEL_HANDLES.get(canonical, "")
    for entry in CANONICAL_CHANNEL_VIDEOS:
        if entry.get("channel_slug") != canonical:
            continue
        vid = str(entry.get("video_id") or "").strip()
        eh = str(entry.get("author_handle") or handle).strip()
        if vid and eh:
            url = f"https://www.tiktok.com/@{eh}/video/{vid}"
            if any(u == url for _, u in links) or any(u == url for _, u in videos):
                continue
            videos.append((str(entry.get("title") or vid), url))

    # Deduplicate video URLs also listed inside partner_config.links (keep both readable).
    link_url_set = {_norm_url(u) for _, u in links}
    extra_videos = [(t, u) for t, u in videos if _norm_url(u) not in link_url_set]
    return ChannelFactTable(
        channel=canonical,
        display_name=prof.channel_display_name,
        partner_codes=tuple(dict.fromkeys(codes)),
        links=tuple(links),
        video_urls=tuple(extra_videos),
        long_numbers=frozenset(long_nums),
    )


def _all_other_channel_codes(canonical: str) -> frozenset[str]:
    own = build_channel_fact_table(canonical).allowed_codes_upper
    others: set[str] = set()
    for slug in CARE_CHANNELS:
        if slug == canonical:
            continue
        others.update(build_channel_fact_table(slug).allowed_codes_upper)
    return frozenset(others - own)


def format_fact_table(channel_slug: str) -> str:
    """Compact, UNTRUNCATED verified fact table injected into the Arm B prompt."""
    tbl = build_channel_fact_table(channel_slug)
    lines = [
        f"## VERIFIED FACTS — channel={tbl.channel} ({tbl.display_name})",
        "ใช้ได้เฉพาะรหัสและลิงก์ด้านล่างนี้เท่านั้น ห้ามแต่งลิงก์ ห้ามแต่งรหัส ห้ามเดาตัวเลขเอง ถ้าข้อมูลไม่อยู่ในตาราง ให้ escalate ส่งต่อคน:",
    ]
    if tbl.partner_codes:
        lines.append("- Partner codes / IDs (ใช้ได้เฉพาะค่านี้):")
        prof = CARE_CHANNELS[tbl.channel]
        for k, v in (prof.partner_config or {}).items():
            s = str(v or "").strip()
            if s and not s.lower().startswith("http"):
                lines.append(f"  - {k}: `{s}`")
    if tbl.links:
        lines.append("- Verified links (คัดลอกให้ตรงทุกตัวอักษร):")
        for k, u in tbl.links:
            lines.append(f"  - {k}: {u}")
    if tbl.video_urls:
        lines.append("- Verified tutorial/channel videos:")
        for title, u in tbl.video_urls:
            lines.append(f"  - {u} ({title[:70]})")
    if not tbl.partner_codes and not tbl.links and not tbl.video_urls:
        lines.append("- (ไม่มีรหัสหรือลิงก์สำหรับช่องนี้)")
    lines.extend([
        "- Verified policy facts (COS confirmed):",
        f"  - XM (every channel): {VERIFIED_XM_PAYOUT_LINE}",
        "  - Exness payout day/hour: NO approved day or hour -> escalate.",
        "  - Broker unknown on payout day/hour: ask which broker first, state NO day.",
        "  - Minimum deposit (XM & Exness): NO confirmed source -> ALWAYS escalate (never a number, never 'no minimum').",
    ])
    return "\n".join(lines) + "\n"


def _extract_urls(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for m in _URL_RE.findall(text):
        u = _strip_trailing_thai_punct(m)
        if u and u not in seen:
            seen.add(u)
            found.append(u)
    stripped = _URL_RE.sub(" ", text)
    for m in _BARE_LINK_RE.findall(stripped):
        u = _norm_url(m)
        if u and u not in seen:
            seen.add(u)
            found.append(u)
    return found


def check_outbound_facts(
    channel_slug: str,
    bubbles: Sequence[str] | str,
    *,
    customer_text: str = "",
    allowed_extra_numbers: Sequence[str] = (),
) -> dict[str, Any]:
    """Deterministic pre-send gate: block unverified URLs, partner codes, and long numbers.

    Returns `{ok, action, channel, bad_urls, bad_codes, bad_numbers, reasons}`.
    On failure `ok=False` and `action="escalate"` (DO NOT send; hand off to a human).
    """
    tbl = build_channel_fact_table(channel_slug)
    bubble_list = [bubbles] if isinstance(bubbles, str) else [str(b or "") for b in (bubbles or ())]
    allowed_urls = tbl.allowed_urls
    allowed_codes = tbl.allowed_codes_upper
    other_codes = _all_other_channel_codes(tbl.channel)
    customer_nums = set(_LONG_NUMBER_RE.findall(str(customer_text or "")))
    extra_nums = {str(n).strip() for n in (allowed_extra_numbers or ()) if str(n).strip()}
    allowed_nums = tbl.long_numbers | customer_nums | extra_nums

    bad_urls: list[str] = []
    bad_codes: list[str] = []
    bad_numbers: list[str] = []
    reasons: list[str] = []

    prev_asked_code = False
    for bubble in bubble_list:
        for u in _extract_urls(bubble):
            if _url_key(u) not in allowed_urls and u not in bad_urls:
                bad_urls.append(u)

        no_urls = _BARE_LINK_RE.sub(" ", _URL_RE.sub(" ", bubble))

        joined = _DIGIT_GAP_RE.sub("", _DATE_RE.sub(" ", no_urls))
        for num in dict.fromkeys(_LONG_NUMBER_RE.findall(no_urls) + _LONG_NUMBER_RE.findall(joined)):
            if num not in allowed_nums and num not in bad_numbers:
                bad_numbers.append(num)

        # Standalone copyable code bubble: uppercase code (e.g. "898DY", "MNVIP30"),
        # or ANY token immediately following a bubble ending in a code prompt ("รหัสพาร์ทเนอร์คือ" -> "mooniex").
        stripped = no_urls.strip()
        if _STANDALONE_CODE_RE.match(stripped) and stripped.lower() not in _PROSE_CODE_WORDS:
            is_code_candidate = (
                prev_asked_code
                or bool(_UPPER_CODE_RE.match(stripped))
                or stripped.isdigit()
            )
            if is_code_candidate:
                if stripped.upper() not in allowed_codes and stripped not in allowed_nums and stripped not in bad_codes:
                    if not (stripped.isdigit() and stripped in bad_numbers):
                        bad_codes.append(stripped)

        # Labeled partner code inside prose (e.g. "รหัสพาร์ทเนอร์: 1000000").
        for cand in _LABELED_CODE_RE.findall(no_urls):
            if cand.lower() in _PROSE_CODE_WORDS:
                continue
            if cand.upper() not in allowed_codes and cand not in bad_codes:
                # Avoid double-counting a purely numeric ID already flagged in bad_numbers.
                if not (cand.isdigit() and cand in bad_numbers):
                    bad_codes.append(cand)

        for tok in _MIXED_CODE_RE.findall(no_urls):
            if (
                tok not in allowed_codes and tok not in _INSTRUMENTS and tok not in bad_codes
                and tok not in str(customer_text or "")
            ):
                bad_codes.append(tok)

        # Cross-channel code leak anywhere in the bubble.
        for tok in re.findall(r"[A-Za-z0-9]{4,24}", no_urls):
            if tok.upper() in other_codes and tok not in bad_codes:
                bad_codes.append(tok)

        prev_asked_code = bool(_CODE_PROMPT_TAIL_RE.search(stripped))

    bad_policy_claims = find_unverified_policy_claims(bubble_list, customer_text=customer_text)
    if bad_urls:
        reasons.append(f"unverified_url:{','.join(bad_urls[:3])}")
    if bad_codes:
        reasons.append(f"unverified_code:{','.join(bad_codes[:3])}")
    if bad_numbers:
        reasons.append(f"unverified_number:{','.join(bad_numbers[:3])}")

    # Live gate safety (CTO review 2026-12-27): report `bad_policy_claims` without changing `ok`
    # until live logs are reviewed. Replay scorer and apply_lunar_rules enforce them directly.
    ok = not (bad_urls or bad_codes or bad_numbers)
    return {
        "ok": ok,
        "action": "allow" if ok else "escalate",
        "channel": tbl.channel,
        "bad_urls": bad_urls,
        "bad_codes": bad_codes,
        "bad_numbers": bad_numbers,
        "bad_policy_claims": bad_policy_claims,
        "reasons": reasons,
    }


def has_missing_money_issue(text: str) -> bool:
    return bool(_MISSING_MONEY_RE.search(str(text or "")))


def has_pct_or_rate(text: str) -> bool:
    return bool(_PCT_RE.search(str(text or "")))


def has_detail_promise(text: str) -> bool:
    return bool(_DETAIL_PROMISE_RE.search(str(text or "")))


_LOG = logging.getLogger(__name__)
OUTBOUND_FACTS_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "care.yaml"
_HUMAN_AUTHORS = frozenset({"ceo", "cos", "coo", "human"})
_VALID_MODES = frozenset({"log_only", "enforce"})
_KNOWN_CHANNELS = frozenset(CARE_CHANNELS)


class OutboundFactsBlockedError(ValueError):
    """Raised when the outbound facts gate blocks a reply from being queued."""

    def __init__(self, reasons: Sequence[str], *, channel: str, row_id: int | str | None = None) -> None:
        self.reasons = tuple(reasons)
        self.channel = channel
        self.row_id = row_id
        super().__init__(f"outbound_facts_blocked:{','.join(self.reasons)}")


def notify_enqueue_blocked(
    site: str,
    exc: OutboundFactsBlockedError,
    *,
    outbox: Any = None,
    notify_fn: Any = None,
    dedupe_key: str | None = None,
    coo_box: str | None = None,
) -> bool:
    """Notify COS once per blocked enqueue (site, channel, sanitized reason only; zero customer text)."""
    if outbox is not None and dedupe_key:
        try:
            if not outbox.set_flag_once(f"outbound_facts_enqueue_alerted:{dedupe_key}", "1"):
                return False
        except Exception:  # noqa: BLE001 -- minimal DBs may omit care_state
            pass
    reasons_str = ",".join(exc.reasons) or "unknown"
    body = f"outbound_facts blocked at enqueue site={site} channel={exc.channel} reasons={reasons_str}"
    try:
        if notify_fn is not None:
            notify_fn(body)
        elif outbox is not None and getattr(outbox, "notify_fn", None) is not None:
            outbox.notify_fn(body)
        else:
            from tools import care_outbox

            if coo_box:
                care_outbox._letter_to_cos("outbound_facts blocked", body, "blocker", coo_box)
            else:
                care_outbox._letter_to_cos("outbound_facts blocked", body, "blocker")
        return True
    except Exception as nexc:  # noqa: BLE001 -- never fail a turn due to alert delivery
        _LOG.warning("outbound_facts enqueue notify failed site=%s err=%s", site, type(nexc).__name__)
        return False


def is_human_author(author: str | None) -> bool:
    """True for replies written directly by the CEO or COS (logged, never blocked)."""
    return str(author or "").strip().lower() in _HUMAN_AUTHORS


def outbound_facts_mode(config_path: Path | None = None) -> str:
    """Read the single outbound facts switch from config/care.yaml (default: log_only)."""
    path = config_path or OUTBOUND_FACTS_CONFIG_PATH
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get("outbound_facts_gate") or {}
        raw = str(section.get("mode") if section.get("mode") is not None else "log_only").strip().lower()
        if raw in _VALID_MODES:
            return raw
        _LOG.warning("outbound_facts invalid config mode=%r; defaulting to log_only", raw)
        return "log_only"
    except Exception as exc:  # noqa: BLE001 -- unreadable config falls back to default log_only
        _LOG.warning("outbound_facts unreadable config (%s); defaulting to log_only", type(exc).__name__)
        return "log_only"


def _sanitize_reasons(reasons: Sequence[str]) -> list[str]:
    """Keep only category names / exception class names so logs never hold customer text."""
    out: list[str] = []
    for raw in reasons or ():
        s = str(raw or "")
        if not s:
            continue
        if s.startswith("gate_error:"):
            out.append(s)
        else:
            out.append(s.split(":", 1)[0])
    return out


def evaluate_outbound_facts(
    channel_slug: str,
    bubbles: Sequence[str] | str,
    *,
    customer_text: str = "",
    allowed_extra_numbers: Sequence[str] = (),
    row_id: int | str | None = None,
    author: str | None = None,
    config_path: Path | None = None,
    mode: str | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Fail-closed wrapper around check_outbound_facts enforcing all 5 org rules.

    - Unverified URL/code/number: blocked in enforce mode, logged in log_only mode.
    - Exception inside the gate or unknown channel: ALWAYS blocked (do not send) for non-human replies.
    - Human replies (CEO/COS): logged, never blocked.
    - Logs only channel, reason category, and row_id (zero customer text or names).
    """
    eff_mode = mode if mode in _VALID_MODES else outbound_facts_mode(config_path)
    human = is_human_author(author)
    log = logger or _LOG
    fail_closed_err = False
    try:
        res = check_outbound_facts(
            channel_slug,
            bubbles,
            customer_text=customer_text,
            allowed_extra_numbers=allowed_extra_numbers,
        )
        raw_ch = str(res.get("channel") or "").strip().lower()
        safe_channel = raw_ch if raw_ch in _KNOWN_CHANNELS else "unknown"
        if safe_channel == "unknown":
            res = {
                "ok": False,
                "action": "escalate",
                "channel": "unknown",
                "bad_urls": [],
                "bad_codes": [],
                "bad_numbers": [],
                "reasons": ["unknown_channel"],
            }
            fail_closed_err = True
    except ValueError:
        safe_channel = "unknown"
        res = {
            "ok": False,
            "action": "escalate",
            "channel": "unknown",
            "bad_urls": [],
            "bad_codes": [],
            "bad_numbers": [],
            "reasons": ["unknown_channel"],
        }
        fail_closed_err = True
    except Exception as exc:  # noqa: BLE001 -- any gate exception fails closed
        try:
            cand = resolve_channel_slug(channel_slug)
            safe_channel = cand if cand in _KNOWN_CHANNELS else "unknown"
        except Exception:  # noqa: BLE001
            safe_channel = "unknown"
        res = {
            "ok": False,
            "action": "escalate",
            "channel": safe_channel,
            "bad_urls": [],
            "bad_codes": [],
            "bad_numbers": [],
            "reasons": [f"gate_error:{type(exc).__name__}"],
        }
        fail_closed_err = True

    safe_reasons = _sanitize_reasons(res.get("reasons") or ())
    ok = bool(res.get("ok"))
    if ok:
        blocked = False
        decision_action = "allow"
    elif human:
        blocked = False
        decision_action = "log_only_human"
    elif fail_closed_err or eff_mode == "enforce":
        blocked = True
        decision_action = "escalate"
    else:
        blocked = False
        decision_action = "log_only"

    if not ok:
        log.warning(
            "outbound_facts channel=%s row_id=%s mode=%s action=%s blocked=%s human=%s reasons=%s",
            safe_channel,
            row_id if row_id is not None else "-",
            eff_mode,
            decision_action,
            blocked,
            human,
            ",".join(safe_reasons) or "unknown",
        )

    return {
        **res,
        "channel": safe_channel,
        "mode": eff_mode,
        "blocked": blocked,
        "human": human,
        "safe_reasons": safe_reasons,
        "decision_action": decision_action,
    }
