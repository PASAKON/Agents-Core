"""Canonical hashtag parser and typo-alias map for #knowledge intake (#124 / #133)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TAGS_CONFIG = Path(
    os.environ.get("KNOWLEDGE_INTAKE_TAGS_CONFIG", str(REPO_ROOT / "config" / "knowledge-intake-tags.yaml"))
)
FALLBACK_ALIASES: dict[str, str] = {
    "#knowledge": "#knowledge",
    "#knowlegde": "#knowledge",
}


def load_alias_map(config_path: Path | None = None) -> dict[str, str]:
    """Return lowercase `{tag_or_alias: canonical_tag}` from YAML config."""
    path = config_path or DEFAULT_TAGS_CONFIG
    if not path.is_file():
        return dict(FALLBACK_ALIASES)
    try:
        import yaml  # noqa: PLC0415
    except ImportError:
        return dict(FALLBACK_ALIASES)
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    tags_block = raw.get("tags") if isinstance(raw, dict) else None
    if not isinstance(tags_block, dict):
        return dict(FALLBACK_ALIASES)
    out: dict[str, str] = {}
    for canonical, aliases in tags_block.items():
        if not isinstance(canonical, str):
            continue
        canon = canonical.strip().lower()
        if not canon.startswith("#"):
            continue
        out[canon] = canon
        if isinstance(aliases, list):
            for alias in aliases:
                if isinstance(alias, str) and alias.strip().startswith("#"):
                    out[alias.strip().lower()] = canon
    return out or dict(FALLBACK_ALIASES)


def normalize_intake_tag(tag: str, *, config_path: Path | None = None) -> str | None:
    """Map `#knowledge` or any configured typo alias (e.g. `#knowlegde`) to `#knowledge`."""
    cleaned = (tag or "").strip().lower()
    if not cleaned:
        return None
    return load_alias_map(config_path).get(cleaned)


def parse_intake_tag(text: str, *, config_path: Path | None = None) -> str | None:
    """Return canonical intake tag when `text` starts with a known tag/alias (word-boundary safe)."""
    stripped = (text or "").lstrip()
    low = stripped.lower()
    aliases = load_alias_map(config_path)
    # Match longest alias first to avoid prefix shadowing.
    for candidate in sorted(aliases, key=len, reverse=True):
        if low.startswith(candidate) and (len(stripped) == len(candidate) or not stripped[len(candidate)].isalnum()):
            return aliases[candidate]
    return None
