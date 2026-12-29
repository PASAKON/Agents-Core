"""Layer 1 — Platform Connector Policies & Edge Formatters for LuNar v2 (#141)."""
from __future__ import annotations

import re
from typing import Sequence

from lib.lunar_v2.contracts import CanonicalTurn, DeliveryReceipt, PlatformPolicy

_URL_SCHEME_RE = re.compile(r"https?://", re.IGNORECASE)
_ANY_URL_RE = re.compile(
    r"(?:https?://[^\s<>()\"'\]]+|(?<![/@\w.-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:com|ee|io|co|net|org|me|ly|link|th)(?:/[^\s<>()\"'\]]*)?)",
    re.IGNORECASE,
)
_PCT_DOLLAR_RE = re.compile(r"(?:\d+\s*%|\$\s*\d+(?:\.\d+)?|%|เปอร์เซ็นต์|เปอร์เซ็น|percent)", re.IGNORECASE)
_CODE_WORDS_RE = re.compile(r"(?:\bcode\b|โค้ด)", re.IGNORECASE)
_BANNED_GLYPHS_RE = re.compile(r"[—–…·→←«»×\u201c\u201d\u2018\u2019]")
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")

PLATFORM_POLICIES: dict[str, PlatformPolicy] = {
    "tiktok_dm": PlatformPolicy(
        platform="tiktok_dm",
        max_chars_per_bubble=300,
        max_bubbles=3,
        strip_urls=True,
        strip_emojis_and_glyphs=True,
        append_line_oa_buffer_on_url_strip=True,
        default_transport="tiktok_dm_cdp",
    ),
    "tiktok_comments": PlatformPolicy(
        platform="tiktok_comments",
        max_chars_per_bubble=140,
        max_bubbles=1,
        strip_urls=True,
        strip_pct_and_dollar=True,
        strip_code_words=True,
        strip_emojis_and_glyphs=True,
        default_transport="tiktok_comments_cdp",
    ),
    "line_oa": PlatformPolicy(
        platform="line_oa",
        max_chars_per_bubble=1000,
        max_bubbles=5,
        prefer_free_reply_token=True,
        free_reply_token_max_age_s=55.0,
        default_transport="line_reply_api_free",
        fallback_transport="chat_line_biz_fallback",
    ),
    "line_openchat": PlatformPolicy(
        platform="line_openchat",
        max_chars_per_bubble=400,
        max_bubbles=3,
        strip_url_scheme_only=True,
        strip_emojis_and_glyphs=True,
        prepend_mention=True,
        default_transport="line_openchat_driver",
    ),
    "fb_messenger": PlatformPolicy(
        platform="fb_messenger",
        max_chars_per_bubble=600,
        max_bubbles=3,
        default_transport="sompong_gateway_webhook",
    ),
    "ig_dm": PlatformPolicy(
        platform="ig_dm",
        max_chars_per_bubble=500,
        max_bubbles=3,
        strip_urls=False,
        default_transport="sompong_gateway_webhook",
    ),
    "youtube_comments": PlatformPolicy(
        platform="youtube_comments",
        max_chars_per_bubble=300,
        max_bubbles=1,
        strip_urls=True,
        default_transport="sompong_gateway_webhook",
    ),
}


def select_transport(
    platform: str,
    *,
    reply_token: str | None = None,
    reply_token_age_s: float | None = None,
    prefer_free_reply_token: bool | None = None,
) -> str:
    """Pick the transport driver for a turn (`line_oa` spends free replyToken <55s first)."""
    policy = PLATFORM_POLICIES[platform]
    if platform == "line_oa":
        use_free = policy.prefer_free_reply_token if prefer_free_reply_token is None else prefer_free_reply_token
        if (
            use_free
            and reply_token
            and reply_token_age_s is not None
            and 0 <= reply_token_age_s < policy.free_reply_token_max_age_s
        ):
            return "line_reply_api_free"
        return policy.fallback_transport or "chat_line_biz_fallback"
    return policy.default_transport


def _clean_text(text: str) -> str:
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in str(text or "").splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def apply_platform_policy(
    platform: str,
    bubbles: Sequence[str],
    *,
    line_oa_buffer: str = "",
    user_handle: str = "",
    reply_token: str | None = None,
    reply_token_age_s: float | None = None,
    prefer_free_reply_token: bool | None = None,
) -> DeliveryReceipt:
    """Apply Layer-1 edge policy formatting deterministically to outbound bubbles."""
    if platform not in PLATFORM_POLICIES:
        raise ValueError(f"unknown platform: {platform!r}")
    policy = PLATFORM_POLICIES[platform]
    transport = select_transport(
        platform,
        reply_token=reply_token,
        reply_token_age_s=reply_token_age_s,
        prefer_free_reply_token=prefer_free_reply_token,
    )

    out: list[str] = []
    url_stripped = False
    for raw in bubbles:
        txt = str(raw or "").strip()
        if not txt:
            continue
        if policy.strip_emojis_and_glyphs:
            txt = _EMOJI_RE.sub("", txt)
            txt = _BANNED_GLYPHS_RE.sub(" ", txt)
        if policy.strip_urls:
            if _ANY_URL_RE.search(txt):
                url_stripped = True
                replacement = "ลิงก์อยู่หน้าไบโอ" if platform == "tiktok_dm" else ""
                txt = _ANY_URL_RE.sub(replacement, txt)
        elif policy.strip_url_scheme_only:
            if _URL_SCHEME_RE.search(txt):
                txt = _URL_SCHEME_RE.sub("", txt)
        if policy.strip_pct_and_dollar:
            txt = _PCT_DOLLAR_RE.sub("", txt)
        if policy.strip_code_words:
            txt = _CODE_WORDS_RE.sub("", txt)
        txt = _clean_text(txt)
        if not txt:
            continue
        if len(txt) > policy.max_chars_per_bubble:
            txt = txt[: policy.max_chars_per_bubble].rstrip()
        out.append(txt)

    if policy.prepend_mention and user_handle and out:
        mention = user_handle if user_handle.startswith("@") else f"@{user_handle}"
        if not out[0].startswith(mention):
            candidate = f"{mention} {out[0]}"
            out[0] = candidate[: policy.max_chars_per_bubble].rstrip()

    if (
        policy.append_line_oa_buffer_on_url_strip
        and url_stripped
        and line_oa_buffer
        and not any(b.strip() == line_oa_buffer.strip() for b in out)
    ):
        if len(out) >= policy.max_bubbles:
            out = out[: policy.max_bubbles - 1]
        out.append(line_oa_buffer.strip())

    out = out[: policy.max_bubbles]
    return DeliveryReceipt(
        transport=transport,
        formatted_bubbles=tuple(out),
        url_stripped=url_stripped,
    )


def format_turn_receipt(turn: CanonicalTurn, bubbles: Sequence[str], *, line_oa_buffer: str = "") -> DeliveryReceipt:
    return apply_platform_policy(
        turn.platform,
        bubbles,
        line_oa_buffer=line_oa_buffer,
        user_handle=turn.user_handle,
        reply_token=turn.reply_token,
        reply_token_age_s=turn.reply_token_age_s,
    )
