"""Single-source-of-truth reader & matcher for `unique_clip_keywords` in `config/tiktok-keywords.yaml`.

Shared fail-safe loader consumed by:
  - `tools/bl_comment_reply.py`
  - `tools/bl_dm/lunar.py`
  - `tools/care_runner.py`
  - `tools/lead_magnet_bind.py`
  (and `tools/rebate_leads_export.py` reads the same YAML section directly).

Bad, missing, or empty YAML returns `[]` so bots always fall back to their existing keywords.
"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KEYWORDS_YAML = ROOT / "config" / "tiktok-keywords.yaml"

_STRIP_PUNCT_RE = re.compile(r"[\s!?.:,;\"'`()\[\]{}<>/\\|@#$%^&*+=~·…—–-]+")
_ALLOWED_ROUTES = frozenset({"", "rebate", "sheet_gold_1", "value_magnet"})


def normalize_whole_text(text: str) -> str:
    """NFKC + casefold + strip spaces and punctuation for deterministic whole-keyword checks."""
    s = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return _STRIP_PUNCT_RE.sub("", s)


def _norm_channel(channel: str | None) -> str:
    return str(channel or "").strip().lstrip("@").lower()


def _normalize_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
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
    want_ch = _norm_channel(channel)
    out: list[dict[str, Any]] = []
    for raw in raw_list:
        entry = _normalize_entry(raw)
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
