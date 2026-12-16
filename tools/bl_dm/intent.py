"""Thai/English intent matching for Black Liquidity TikTok DM automation.

Supports:
- Exact and substring matching against configured keywords, synonyms, and misspellings.
- Fuzzy matching using ``rapidfuzz`` when installed, falling back to ``difflib.SequenceMatcher``.
- Thai tone-mark and combining vowel-mark tolerance (e.g. รีเบต / ริเบต / รีเบท, เปิดพอร์ต / เปิดพอต).
- Sliding character-window fuzzy matching so unspaced Thai text matches cleanly.
- Optional broker hint detection (``exness`` / ``xm``) for closing-stage scripts.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
from pathlib import Path
import re
import unicodedata
from typing import Any

import yaml

try:  # Optional acceleration; stdlib difflib fallback is always available.
    from rapidfuzz import fuzz as _rapidfuzz_fuzz  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    _rapidfuzz_fuzz = None


DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "bl-dm.yaml"

# Zero-width and invisible formatting characters common in pasted mobile text.
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")

# Keep letters, digits, Thai block (\u0e00-\u0e7f), and whitespace; replace punctuation with space.
_PUNCT_RE = re.compile(r"[^\w\s\u0e00-\u0e7f]+", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")

# Thai combining vowels, tone marks, thanthakhat (์), mai tai khu (็), etc.
# Stripping these allows tone/vowel-tolerant comparison without merging base consonants.
_THAI_COMBINING_MARKS_RE = re.compile(r"[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]")

# Short ASCII tokens (<= 3 chars, e.g. "xm", "ib", "vip") must match on word boundaries
# to prevent false positives inside unrelated English words.
_ASCII_ONLY_RE = re.compile(r"^[a-z0-9]+$")


@dataclass(frozen=True)
class IntentMatch:
    """Result of matching a text snippet against configured intents."""

    intent: str  # Intent name, or "none" when below threshold
    score: float  # Best similarity score in [0.0, 1.0]
    matched_term: str | None = None
    method: str = "none"
    broker_hint: str | None = None

    @property
    def matched(self) -> bool:
        return self.intent != "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "score": round(self.score, 4),
            "matched_term": self.matched_term,
            "method": self.method,
            "broker_hint": self.broker_hint,
        }


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate config/bl-dm.yaml."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Invalid BL DM config (expected mapping): {path}")
    return data


def normalize_text(text: str) -> str:
    """Normalize Thai/English text for matching (NFKC, lowercase, strip invisibles & punctuation)."""
    if not text:
        return ""
    cleaned = unicodedata.normalize("NFKC", str(text))
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    cleaned = cleaned.lower()
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    cleaned = _SPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def strip_thai_marks(text: str) -> str:
    """Remove Thai combining vowel and tone marks for typo-tolerant comparison."""
    return _THAI_COMBINING_MARKS_RE.sub("", text)


def _similarity(a: str, b: str) -> float:
    """Normalized similarity ratio in [0.0, 1.0] using rapidfuzz if available else difflib."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if _rapidfuzz_fuzz is not None:
        return float(_rapidfuzz_fuzz.ratio(a, b)) / 100.0
    return float(difflib.SequenceMatcher(None, a, b).ratio())


def _is_short_ascii(term: str) -> bool:
    return len(term) <= 3 and bool(_ASCII_ONLY_RE.match(term))


def _contains_term(haystack: str, needle: str) -> bool:
    """Check exact presence; short ASCII terms require ASCII word boundaries."""
    if not haystack or not needle:
        return False
    if _is_short_ascii(needle):
        pattern = rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])"
        return bool(re.search(pattern, haystack))
    return needle in haystack


def _best_window_similarity(haystack: str, needle: str) -> float:
    """Compute best fuzzy similarity of ``needle`` against tokens and sliding windows of ``haystack``."""
    if not haystack or not needle:
        return 0.0
    if _is_short_ascii(needle):
        # Do not fuzzy-match 2-3 char ASCII codes like "xm" or "vip" against random strings.
        return 1.0 if _contains_term(haystack, needle) else 0.0

    best = _similarity(haystack, needle)
    if best >= 0.99:
        return best

    # Token-level comparison (handles multi-word English/Thai phrases)
    tokens = haystack.split()
    needle_word_count = max(1, len(needle.split()))
    if len(tokens) >= needle_word_count:
        for i in range(len(tokens) - needle_word_count + 1):
            chunk = " ".join(tokens[i : i + needle_word_count])
            score = _similarity(chunk, needle)
            if score > best:
                best = score

    # Character-window comparison (critical for unspaced Thai text)
    compact_hay = haystack.replace(" ", "")
    compact_needle = needle.replace(" ", "")
    n_len = len(compact_needle)
    h_len = len(compact_hay)
    if n_len >= 3 and h_len >= n_len:
        # Check exact length and +-1 length windows for insertions/deletions
        win_lengths = {n_len}
        if n_len > 3:
            win_lengths.add(n_len - 1)
        if n_len + 1 <= h_len:
            win_lengths.add(n_len + 1)
        for wlen in win_lengths:
            for start in range(0, h_len - wlen + 1):
                sub = compact_hay[start : start + wlen]
                score = _similarity(sub, compact_needle)
                if score > best:
                    best = score
                    if best >= 0.99:
                        return best

    return best


def _score_term(norm_text: str, stripped_text: str, raw_term: str) -> tuple[float, str]:
    """Score one candidate term against normalized and Thai-mark-stripped text."""
    norm_term = normalize_text(raw_term)
    if not norm_term:
        return 0.0, "none"

    if _contains_term(norm_text, norm_term):
        return 1.0, "exact"

    stripped_term = strip_thai_marks(norm_term)
    if stripped_term and stripped_term != norm_term and _contains_term(stripped_text, stripped_term):
        # High confidence when only Thai tone/vowel marks differ (e.g. ริเบต vs รีเบต).
        return 0.95, "thai_mark_tolerant"

    fuzzy_norm = _best_window_similarity(norm_text, norm_term)
    fuzzy_stripped = 0.0
    if stripped_term and not _is_short_ascii(norm_term):
        # Slight penalty (0.97x) so an exact-mark match always beats a stripped-mark fuzzy match.
        fuzzy_stripped = _best_window_similarity(stripped_text, stripped_term) * 0.97

    if fuzzy_norm >= fuzzy_stripped:
        return fuzzy_norm, "fuzzy"
    return fuzzy_stripped, "fuzzy_thai_mark"


def detect_broker(text: str, config: dict[str, Any] | None = None) -> str | None:
    """Detect whether text mentions a supported broker (e.g. ``exness`` or ``xm``)."""
    cfg = config if config is not None else load_config()
    brokers = cfg.get("brokers") or {}
    norm_text = normalize_text(text)
    if not norm_text:
        return None
    stripped_text = strip_thai_marks(norm_text)

    best_broker: str | None = None
    best_score = 0.0
    for broker_name, broker_cfg in brokers.items():
        terms = (broker_cfg or {}).get("keywords") or []
        for term in terms:
            score, _ = _score_term(norm_text, stripped_text, str(term))
            if score > best_score:
                best_score = score
                best_broker = str(broker_name).lower()

    if best_score >= 0.85:
        return best_broker
    return None


def match_intent(
    text: str,
    config: dict[str, Any] | None = None,
    *,
    threshold_override: float | None = None,
) -> IntentMatch:
    """Match Thai/English text against intents in ``config/bl-dm.yaml``.

    Returns an ``IntentMatch`` with ``intent="none"`` if the best candidate falls
    below its configured threshold.
    """
    cfg = config if config is not None else load_config()
    norm_text = normalize_text(text)
    broker_hint = detect_broker(text, cfg)
    if not norm_text:
        return IntentMatch(intent="none", score=0.0, matched_term=None, method="empty", broker_hint=broker_hint)

    stripped_text = strip_thai_marks(norm_text)
    default_threshold = float(cfg.get("default_threshold", 0.78))
    intents_cfg = cfg.get("intents") or {}

    # Priority order: specific intents before generic "other" on score ties.
    ordered_names = [k for k in intents_cfg.keys() if k != "other"]
    if "other" in intents_cfg:
        ordered_names.append("other")

    best_intent = "none"
    best_score = 0.0
    best_term: str | None = None
    best_method = "none"
    best_threshold = default_threshold

    for intent_name in ordered_names:
        spec = intents_cfg.get(intent_name) or {}
        intent_threshold = (
            float(threshold_override)
            if threshold_override is not None
            else float(spec.get("threshold", default_threshold))
        )
        candidate_terms: list[str] = []
        for bucket in ("keywords", "synonyms", "misspellings"):
            vals = spec.get(bucket) or []
            candidate_terms.extend(str(v) for v in vals)

        intent_best_score = 0.0
        intent_best_term: str | None = None
        intent_best_method = "none"
        for term in candidate_terms:
            score, method = _score_term(norm_text, stripped_text, term)
            if score > intent_best_score:
                intent_best_score = score
                intent_best_term = term
                intent_best_method = method

        # Prefer specific intents over "other" when both clear threshold with equal score.
        if intent_best_score >= intent_threshold:
            if intent_best_score > best_score or (
                intent_best_score == best_score and best_intent == "other" and intent_name != "other"
            ):
                best_intent = str(intent_name)
                best_score = intent_best_score
                best_term = intent_best_term
                best_method = intent_best_method
                best_threshold = intent_threshold
        elif best_intent == "none" and intent_best_score > best_score:
            # Track highest sub-threshold score for diagnostic visibility.
            best_score = intent_best_score
            best_term = intent_best_term
            best_method = intent_best_method
            best_threshold = intent_threshold

    if best_intent == "none" or best_score < best_threshold:
        return IntentMatch(
            intent="none",
            score=best_score,
            matched_term=None,
            method="below_threshold",
            broker_hint=broker_hint,
        )

    return IntentMatch(
        intent=best_intent,
        score=best_score,
        matched_term=best_term,
        method=best_method,
        broker_hint=broker_hint,
    )
