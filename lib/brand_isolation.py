"""Each channel speaks only as itself: a zero-model check on every outbound message.

CEO ruling 2027-01-01 (card Q-20270101-0135-8467): one channel's name never appears in another
channel's messages. On 31 Dec a @mypasakon DM told a customer to write to the "Black Liquidity"
admin. Prompts and templates can drift, so the senders call this right before they type.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

# What identifies each channel: its name, its handles, its LINE OA and its partner codes.
_IDENTITY: dict[str, tuple[str, ...]] = {
    "black_liquidity": (
        r"black[\s_\-.]*liquidity", r"แบล็?ค\s*ลิควิด", r"484hmkqs", r"898dy", r"1076642734510546315",
    ),
    "mypasakon": (
        r"my[\s_\-.]*pasakon", r"golf[\s_\-.]*pasakon", r"@\s*mooniex", r"mnvip30", r"qphq7", r"111153708",
    ),
}
_ALIASES = {
    "bl": "black_liquidity", "bl_dm": "black_liquidity", "bl_tiktok_dm": "black_liquidity",
    "blackliquidity": "black_liquidity",
    "mpk": "mypasakon", "mpk_dm": "mypasakon", "mpk_tiktok_dm": "mypasakon", "mooniex": "mypasakon",
}
_PATTERNS = {k: re.compile("|".join(v), re.IGNORECASE) for k, v in _IDENTITY.items()}


def _normalize(text: str) -> str:
    """Fold full-width letters and drop invisible characters, so neither hides a name."""
    folded = unicodedata.normalize("NFKC", str(text or ""))
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")


def brand_leaks(channel_slug: str | None, texts: str | Iterable[str]) -> list[str]:
    """Names of OTHER channels found in `texts` ([] = clean).

    An unknown or empty slug owns no name, so it may not use any channel's (fail closed).
    """
    slug = str(channel_slug or "").strip().lower().lstrip("@")
    own = _ALIASES.get(slug, slug)
    joined = _normalize("\n".join([texts] if isinstance(texts, str) else [str(t or "") for t in texts]))
    return [other for other, rx in _PATTERNS.items() if other != own and rx.search(joined)]
