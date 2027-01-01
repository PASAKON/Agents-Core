"""Single-source-of-truth reader & matcher for `unique_clip_keywords` in `config/tiktok-keywords.yaml`.

Shared fail-safe loader consumed by:
  - `tools/bl_comment_reply.py`
  - `tools/bl_dm/lunar.py`
  - `tools/care_runner.py`
  - `tools/lead_magnet_bind.py`
  (and `tools/rebate_leads_export.py` reads the same YAML section directly).

Bad, missing, or empty YAML returns `[]` so bots always fall back to their existing keywords.
A bad value inside a good file is never silent: `load_unique_clip_keywords` logs it as an error, and
`python -m lib.clip_keywords` (also run by the tests) lists every problem and exits 1.
"""
from __future__ import annotations

import logging
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence
import unicodedata

import yaml

from lib.thai_fuzzy import keyword_edits, normalize_th

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KEYWORDS_YAML = ROOT / "config" / "tiktok-keywords.yaml"

_STRIP_PUNCT_RE = re.compile(r"[\s!?.:,;\"'`()\[\]{}<>/\\|@#$%^&*+=~·…—–-]+")
_ALLOWED_ROUTES = frozenset({"", "rebate", "sheet_gold_1", "value_magnet", "mpk_wave1_stack"})
_ALLOWED_INTENTS = frozenset({"rebate", "value_magnet"})
_LINK_RE = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(?:com|net|co|th|me|io|ly|link)\b", re.IGNORECASE)
MAX_DM_BUBBLES = 4
MAX_DM_BUBBLE_CHARS = 220

log = logging.getLogger(__name__)


def normalize_whole_text(text: str) -> str:
    """NFKC + casefold + strip spaces and punctuation for deterministic whole-keyword checks."""
    s = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return _STRIP_PUNCT_RE.sub("", s)


def _norm_channel(channel: str | None) -> str:
    return str(channel or "").strip().lstrip("@").lower()


def _dm_reply_problem(raw: Any) -> str:
    """Why this `dm_reply` list cannot be sent in a TikTok DM ('' = it can)."""
    if not isinstance(raw, list) or not raw:
        return "must be a non-empty list of messages"
    if len(raw) > MAX_DM_BUBBLES:
        return f"has {len(raw)} messages, the most is {MAX_DM_BUBBLES}"
    for i, b in enumerate(raw, 1):
        if not isinstance(b, str) or not b.strip():
            return f"message {i} is empty or not text"
        if "\n" in b or "\r" in b:
            return f"message {i} has a line break (each line is sent as its own message)"
        if len(b) > MAX_DM_BUBBLE_CHARS:
            return f"message {i} is {len(b)} characters, the most is {MAX_DM_BUBBLE_CHARS}"
        if _LINK_RE.search(b):
            return f"message {i} has a link or a domain (TikTok blocks it)"
    return ""


def _entry_dm_reply(raw: Mapping[str, Any], route: str, route_replies: Mapping[str, Any]) -> tuple[str, ...]:
    """The entry's own `dm_reply`, else its route's text from `route_dm_replies`; () when there is none."""
    texts = raw.get("dm_reply") if raw.get("dm_reply") is not None else route_replies.get(route)
    if texts is None or _dm_reply_problem(texts):
        return ()
    keyword = str(raw.get("keyword") or "").strip()
    return tuple(t.strip().replace("{keyword}", keyword) for t in texts)


def config_problems(data: Any) -> list[str]:
    """Every bad value in a parsed keyword config, one plain line each. [] = the file is good."""
    if not isinstance(data, Mapping):
        return ["the file is not a YAML mapping"]
    rows = data.get("unique_clip_keywords")
    if not isinstance(rows, list):
        return ["unique_clip_keywords is not a list"]
    problems: list[str] = []
    replies = data.get("route_dm_replies") or {}
    if not isinstance(replies, Mapping):
        problems.append("route_dm_replies is not a mapping")
        replies = {}
    for route, texts in replies.items():
        if str(route) not in _ALLOWED_ROUTES or not route:
            problems.append(f"route_dm_replies: unknown route {route!r}")
        why = _dm_reply_problem(texts)
        if why:
            problems.append(f"route_dm_replies[{route}] {why}")
    seen: set[tuple[str, str]] = set()
    for i, raw in enumerate(rows, 1):
        if not isinstance(raw, Mapping):
            problems.append(f"row {i} is not a mapping")
            continue
        keyword = str(raw.get("keyword") or "").strip()
        name = f"row {i} ({keyword or 'no keyword'})"
        if not keyword or "\n" in keyword or "\r" in keyword:
            problems.append(f"{name}: keyword is empty or has a line break")
        route = str(raw.get("route") or "").strip().lower()
        if route not in _ALLOWED_ROUTES:
            problems.append(f"{name}: unknown route {route!r}, use one of {sorted(r for r in _ALLOWED_ROUTES if r)}")
        intent = str(raw.get("intent") or "rebate").strip().lower()
        if intent not in _ALLOWED_INTENTS:
            problems.append(f"{name}: unknown intent {intent!r}, use one of {sorted(_ALLOWED_INTENTS)}")
        if raw.get("dm_reply") is not None:
            why = _dm_reply_problem(raw["dm_reply"])
            if why:
                problems.append(f"{name}: dm_reply {why}")
        key = (_norm_channel(str(raw.get("channel") or "")), normalize_whole_text(keyword))
        if key in seen:
            problems.append(f"{name}: the same keyword is listed twice for {key[0] or 'every channel'}")
        seen.add(key)
    return problems


def _normalize_entry(
    raw: Mapping[str, Any], route_replies: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    keyword = str(raw.get("keyword") or "").strip()
    if not keyword or "\n" in keyword or "\r" in keyword:
        return None
    raw_aliases = raw.get("fuzzy_aliases") or ()
    aliases: list[str] = []
    if isinstance(raw_aliases, (list, tuple)):
        for a in raw_aliases:
            s = str(a or "").strip()
            if s and "\n" not in s and "\r" not in s and s not in aliases:
                aliases.append(s)
    route = str(raw.get("route") or "").strip().lower()
    if route not in _ALLOWED_ROUTES:
        route = ""
    return {
        "channel": _norm_channel(str(raw.get("channel") or "")),
        "clip_id": str(raw.get("clip_id") or "").strip(),
        "video_id": str(raw["video_id"]).strip() if raw.get("video_id") else None,
        "arm": str(raw.get("arm") or "").strip(),
        "keyword": keyword,
        "intent": str(raw.get("intent") or "rebate").strip().lower(),
        "fuzzy_aliases": tuple(aliases),
        "route": route,
        "dm_reply": _entry_dm_reply(raw, route, route_replies or {}),
        "lead_magnet_keyword": str(raw.get("lead_magnet_keyword") or "").strip(),
        "ebook_confirmed": raw.get("ebook_confirmed") is True,
        "enabled": raw.get("enabled", True) is not False,
    }


def load_unique_clip_keywords(
    config_path: Path | None = None,
    *,
    channel: str | None = None,
    enabled_only: bool = True,
) -> list[dict[str, Any]]:
    """Fail-safe reader for `unique_clip_keywords`. Never raises on missing/empty/bad YAML."""
    path = Path(config_path) if config_path is not None else DEFAULT_KEYWORDS_YAML
    if not path.is_file():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- bad YAML must keep bots on existing keywords
        return []
    if not isinstance(data, Mapping):
        return []
    raw_list = data.get("unique_clip_keywords")
    if not isinstance(raw_list, list):
        return []
    for problem in config_problems(data):
        log.error("tiktok-keywords config %s: %s", path.name, problem)
    route_replies = data.get("route_dm_replies")
    if not isinstance(route_replies, Mapping):
        route_replies = {}
    want_ch = _norm_channel(channel)
    out: list[dict[str, Any]] = []
    for raw in raw_list:
        entry = _normalize_entry(raw, route_replies)
        if entry is None:
            continue
        if enabled_only and not entry["enabled"]:
            continue
        if want_ch and entry["channel"] and entry["channel"] != want_ch:
            continue
        out.append(entry)
    return out


def is_confirmed_ebook_entry(entry: Mapping[str, Any]) -> bool:
    """True only when CMO confirmed this clip promises the E-Book route."""
    return (
        entry.get("ebook_confirmed") is True
        and (
            str(entry.get("route") or "").strip().lower() == "sheet_gold_1"
            or bool(str(entry.get("lead_magnet_keyword") or "").strip())
        )
    )


def match_unique_clip_keyword(
    text: str,
    *,
    channel: str | None = None,
    config_path: Path | None = None,
    whole_only: bool = False,
    entries: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Match text against `unique_clip_keywords` (exact keyword before fuzzy_aliases, longest first)."""
    norm_text = normalize_whole_text(text)
    if not norm_text:
        return None
    pool = (
        list(entries)
        if entries is not None
        else load_unique_clip_keywords(config_path, channel=channel, enabled_only=True)
    )
    if not pool:
        return None

    # Pass 1: exact keywords (longest first)
    exact_pairs: list[tuple[str, str, Mapping[str, Any]]] = []
    alias_pairs: list[tuple[str, str, Mapping[str, Any]]] = []
    for e in pool:
        kw = str(e.get("keyword") or "").strip()
        nkw = normalize_whole_text(kw)
        if nkw:
            exact_pairs.append((nkw, kw, e))
        for al in e.get("fuzzy_aliases") or ():
            als = str(al or "").strip()
            nal = normalize_whole_text(als)
            if nal:
                alias_pairs.append((nal, als, e))

    exact_pairs.sort(key=lambda x: len(x[0]), reverse=True)
    alias_pairs.sort(key=lambda x: len(x[0]), reverse=True)

    for pass_kind, pairs in (("exact", exact_pairs), ("fuzzy", alias_pairs)):
        for nterm, raw_term, entry in pairs:
            hit = (norm_text == nterm) if whole_only else (nterm in norm_text)
            if hit:
                return {**dict(entry), "matched_term": raw_term, "match_kind": pass_kind}
    return None


def match_clip_dm_reply(
    text: str,
    *,
    channel: str,
    config_path: Path | None = None,
    max_extra_chars: int = 20,
) -> dict[str, Any] | None:
    """The clip keyword a short message carries, when that keyword has a ready DM reply.

    First the keyword as typed (only spaces are ignored). Then the comment bot's own matcher: a typing mistake in
    the letters is fine, another number is another keyword, and "สเปรด 0.1" is not สเปรด01. Last the entry's
    `fuzzy_aliases`, tone marks ignored. Two keywords that fit equally well = None: nobody guesses which clip it was.
    A longer message is a real question and goes to the normal planner.
    """
    typed = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")).casefold())
    entries = [e for e in load_unique_clip_keywords(config_path, channel=channel, enabled_only=True) if e["dm_reply"]]
    fits = [e for e in entries if len(typed) <= len(re.sub(r"\s+", "", e["keyword"])) + max_extra_chars]
    for entry in fits:
        kw = re.sub(r"\s+", "", unicodedata.normalize("NFKC", entry["keyword"]).casefold())
        if re.search(re.escape(kw) + r"(?!\d)", typed):
            return entry

    def only_best(scored: list[tuple[int, dict[str, Any]]]) -> dict[str, Any] | None:
        if not scored:
            return None
        low = min(d for d, _ in scored)
        best = [e for d, e in scored if d == low]
        return best[0] if len({e["keyword"] for e in best}) == 1 else None

    near = [(d, e) for e in fits if (d := keyword_edits(text, e["keyword"])) is not None]
    if near:
        return only_best(near)
    norm = normalize_th(text)

    def says(alias: str) -> bool:
        if len(typed) > len(re.sub(r"\s+", "", alias)) + max_extra_chars:
            return False
        if alias[-1:].isdigit():
            return keyword_edits(text, alias) is not None
        return bool(normalize_th(alias)) and normalize_th(alias) in norm

    return only_best([(0, e) for e in entries if any(says(a) for a in e["fuzzy_aliases"])])


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    path = Path(args[0]) if args else DEFAULT_KEYWORDS_YAML
    try:
        problems = config_problems(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError) as exc:
        problems = [f"cannot read the file: {type(exc).__name__}"]
    for problem in problems:
        print(f"ERROR {path.name}: {problem}")
    if not problems:
        print(f"OK {path.name}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
