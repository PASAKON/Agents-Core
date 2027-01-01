"""Single source of truth for human-visible org and role display identity (#197).

Reads ``config/org-identity.yaml`` (stdlib-safe when PyYAML or the file is absent).
``policies/agents.yaml`` stays authoritative for role keys, the ``c_level`` roster,
models, and permissions; ``persona`` and ``persona_emoji`` are edited only here.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ORG_IDENTITY_CONFIG = ROOT / "config" / "org-identity.yaml"

_DEFAULT_ORG: dict[str, Any] = {
    "display_name": "Org",
    "short_name": "Org",
    "console_name": "Console",
    "email_from_prefix": "",
    "relay_prefix": "[CEO via COS]",
    "legacy_relay_prefixes": [],
    "wake_label": "COS",
    "use_personas": False,
}


def _normalize_role(role_name: str | None) -> str:
    return str(role_name or "").strip().lower()


def _fallback_ui_label(role_name: str | None) -> str:
    key = _normalize_role(role_name)
    if key == "coo":
        return "COS"
    if key == "project_head":
        return "PH"
    return key.upper() if key else ""


def _read_yaml(path: Path) -> dict[str, Any] | None:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    return raw if isinstance(raw, dict) else None


@lru_cache(maxsize=1)
def _load_cached(config_path: str) -> dict[str, Any]:
    data = _read_yaml(Path(config_path))
    if not data:
        return {"schema_version": 1, "org": dict(_DEFAULT_ORG), "roles": {}}
    org_in = data.get("org") if isinstance(data.get("org"), dict) else {}
    roles_in = data.get("roles") if isinstance(data.get("roles"), dict) else {}
    org = dict(_DEFAULT_ORG)
    org.update(org_in)
    roles: dict[str, dict[str, Any]] = {}
    for k, v in roles_in.items():
        if isinstance(v, dict):
            roles[_normalize_role(str(k))] = dict(v)
    return {
        "schema_version": data.get("schema_version", 1),
        "org": org,
        "roles": roles,
    }


def load_identity() -> dict[str, Any]:
    """Return the parsed identity config merged with neutral defaults."""
    return _load_cached(str(ORG_IDENTITY_CONFIG))


def clear_cache() -> None:
    """Clear the cached identity config (for tests after config changes)."""
    _load_cached.cache_clear()


def _org() -> dict[str, Any]:
    return load_identity()["org"]


def _role_entry(role_name: str | None) -> dict[str, Any]:
    return load_identity()["roles"].get(_normalize_role(role_name)) or {}


def use_personas() -> bool:
    """True while internal display labels include persona names."""
    return bool(_org().get("use_personas", False))


def org_name() -> str:
    val = str(_org().get("display_name") or "").strip()
    return val or "Org"


def org_short_name() -> str:
    val = str(_org().get("short_name") or "").strip()
    return val or org_name()


def console_name() -> str:
    val = str(_org().get("console_name") or "").strip()
    return val or "Console"


def email_from_prefix() -> str:
    return str(_org().get("email_from_prefix") or "").strip()


def email_from_name(suffix: str) -> str:
    """Join ``email_from_prefix()`` and ``suffix`` without extra spaces when blank."""
    prefix = email_from_prefix()
    tail = str(suffix or "").strip()
    if prefix and tail:
        return f"{prefix} {tail}"
    return prefix or tail


def relay_prefix() -> str:
    val = str(_org().get("relay_prefix") or "").strip()
    return val or "[CEO via COS]"


def legacy_relay_prefixes() -> tuple[str, ...]:
    raw = _org().get("legacy_relay_prefixes") or []
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        return ()
    out: list[str] = []
    for item in items:
        s = item.strip()
        if s and s not in out:
            out.append(s)
    return tuple(out)


def accepted_relay_prefixes() -> tuple[str, ...]:
    """Return active and legacy relay prefixes (deduplicated, active first)."""
    out: list[str] = []
    for s in (relay_prefix(), *legacy_relay_prefixes()):
        if s and s not in out:
            out.append(s)
    return tuple(out)


def wake_label() -> str:
    val = str(_org().get("wake_label") or "").strip()
    return val or "COS"


def role_ui_label(role_name: str | None) -> str:
    """Human-visible English label for ``role_name`` (``coo`` renders as ``COS``)."""
    entry = _role_entry(role_name)
    label = str(entry.get("ui_label") or "").strip()
    return label or _fallback_ui_label(role_name)


def raw_persona_for(role_name: str | None) -> str:
    """Configured persona name ignoring ``use_personas`` (voice/drift checks)."""
    return str(_role_entry(role_name).get("persona") or "")


def raw_persona_emoji_for(role_name: str | None) -> str:
    """Configured persona emoji ignoring ``use_personas`` (drift checks)."""
    return str(_role_entry(role_name).get("emoji") or "")


def _personas_visible_for(entry: dict[str, Any]) -> bool:
    return use_personas() or bool(entry.get("customer_facing", False))


def persona_for(role_name: str | None) -> str:
    """Persona name for display labels, or empty when hidden or unset."""
    entry = _role_entry(role_name)
    if not _personas_visible_for(entry):
        return ""
    return str(entry.get("persona") or "")


def persona_emoji_for(role_name: str | None) -> str:
    """Persona emoji for display labels, or empty when hidden or unset."""
    entry = _role_entry(role_name)
    if not _personas_visible_for(entry):
        return ""
    return str(entry.get("emoji") or "")


def role_display(role_name: str | None) -> str:
    """Human-visible label: ``Persona (ROLE)`` when active and distinct, else ``ROLE``."""
    label = role_ui_label(role_name)
    persona = persona_for(role_name).strip()
    if persona and persona.casefold() != label.casefold():
        return f"{persona} ({label})" if label else persona
    return label
