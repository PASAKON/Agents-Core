"""Thai-aware fuzzy text matching shared by the comment bot and the DM bot.

One matcher for both, so a spelling the comment bot understands is never lost in the DM (CMO letter 2027-01-01).
"""
from __future__ import annotations

import re
import unicodedata

_STRIP_MARKS = {"่", "้", "๊", "๋",   # tone marks  ่ ้ ๊ ๋
                "็", "์", "ํ"}              # ็ (maitaikhu) ์ (thanthakhat) ํ
_KEEP_RE = re.compile(r"[a-z0-9ก-ฺเ-ๆ]")
_REPEAT_RE = re.compile(r"(.)\1+")


def normalize_th(text: str) -> str:
    """Strip tone marks, punctuation, emoji, spaces and repeated characters, lower-case Latin.
    "คืนสเปรดดดด" and ":คืน สเปรด" and "คืนส่เปรด" all become "คืนสเปรด"."""
    t = unicodedata.normalize("NFKC", text or "").casefold()
    t = "".join(ch for ch in t if ch not in _STRIP_MARKS)
    t = "".join(ch for ch in t if _KEEP_RE.match(ch))
    return _REPEAT_RE.sub(r"\1", t)


def osa_distance(a: str, b: str) -> int:
    """Damerau-Levenshtein (optimal string alignment): a swap of two neighbours costs 1, so
    "เสปรด" vs "สเปรด" is one edit."""
    la, lb = len(a), len(b)
    if not la:
        return lb
    if not lb:
        return la
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


def allowed_edits(kw_len: int) -> int:
    """How many edits a keyword of this normalised length tolerates."""
    if kw_len <= 3:
        return 0
    if kw_len <= 6:
        return 1
    return 2


def fuzzy_contains(text_norm: str, kw_norm: str) -> int | None:
    """Smallest edit distance of `kw_norm` to any window of `text_norm`, or None if over the
    tolerance. Windows run from len-1 to len+1, so a dropped or doubled letter still matches."""
    if not kw_norm or not text_norm:
        return None
    if kw_norm in text_norm:
        return 0
    tol = allowed_edits(len(kw_norm))
    if tol == 0:
        return None
    best: int | None = None
    n = len(kw_norm)
    for size in (n - 1, n, n + 1):
        if size <= 0 or size > len(text_norm):
            continue
        for i in range(0, len(text_norm) - size + 1):
            dist = osa_distance(kw_norm, text_norm[i:i + size])
            if dist <= tol and (best is None or dist < best):
                best = dist
                if best == 1:
                    break
        if best == 1:
            break
    return best


_NUMBER_RE = re.compile(r"\d+(?:[.,:/]\d+)*")
_NUMBERED_KEYWORD_RE = re.compile(r"(.*\D)(\d+)", re.S)
_POLITE_END_RE = re.compile(r"[\s.!?]*(?:(?:นะ|หน่อย|ด้วย)?\s*(?:ครับผม|ครับ|คับ|ค่ะ|คะ|จ้า|จ้ะ|หน่อย|ด้วย|ๆ)[\s.!?]*)*")


def keyword_edits(text: str, keyword: str) -> int | None:
    """Edits between `keyword` and the closest part of `text`; None = not this keyword.

    A keyword that ends in a number (อินดี้01) tolerates typing mistakes in its LETTERS only: another number is
    another clip's keyword, so อินดี้02 never matches. A dropped leading zero (อินดี้1) counts only when the message
    ends there, because "สเปรด 1 จุด" is a real question, not สเปรด01.
    """
    m = _NUMBERED_KEYWORD_RE.fullmatch(unicodedata.normalize("NFKC", keyword or "").strip())
    if not m:
        return fuzzy_contains(normalize_th(text), normalize_th(keyword))
    stem, number = normalize_th(m.group(1)), m.group(2)
    if not stem:
        return None
    t = unicodedata.normalize("NFKC", text or "")
    best: int | None = None
    for num in _NUMBER_RE.finditer(t):
        run = num.group(0)
        if run != number:
            if not run.isdigit() or int(run) != int(number) or not _POLITE_END_RE.fullmatch(t[num.end():]):
                continue
        before = normalize_th(t[:num.start()])
        tol = allowed_edits(len(stem))
        for size in (len(stem), len(stem) - 1, len(stem) + 1):
            if 0 < size <= len(before):
                dist = osa_distance(stem, before[-size:])
                if dist <= tol and (best is None or dist < best):
                    best = dist
    return best
