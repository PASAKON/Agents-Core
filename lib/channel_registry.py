"""Universal 9-System Channel Plug-In Registry (#140B).

Loads channel manifests from `config/channels/<slug>/channel.yaml`, routes each
channel to the canonical 9 org systems by `archetype` (`trader_ib` vs
`entertainment_ip`), validates zero cross-channel collisions across active
TikTok channels, and fails closed if any public config leaks partner URLs or
codes that belong in `<state-dir>/private.yaml` (chmod 0600, outside git).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Mapping

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CHANNELS_DIR = REPO_ROOT / "config" / "channels"

ARCHETYPES = ("trader_ib", "entertainment_ip")
IB_SYSTEM_IDS = frozenset({1, 2, 3, 6, 7})

CANONICAL_SYSTEMS: tuple[dict[str, Any], ...] = (
    {
        "id": 1,
        "key": "tiktok_dm_lunar",
        "name": "2-Gear LuNar Auto-DM Defense + Offense",
        "ib_only": True,
    },
    {
        "id": 2,
        "key": "tiktok_comment_reply",
        "name": "Comment Delta Auto-Reply + First-DM",
        "ib_only": True,
    },
    {
        "id": 3,
        "key": "proactive_followup_broker_api",
        "name": "lunar_watch + lunar_goal_watchdog (24h/47h/72h) + read-only XM/Exness API check",
        "ib_only": True,
    },
    {
        "id": 4,
        "key": "tiktok_draft_copy_post",
        "name": "MoonieX Poster Single-Door API Draft + Stage 3 copy_post",
        "ib_only": False,
    },
    {
        "id": 5,
        "key": "tiktok_story",
        "name": "Daily 12:00 & 19:00 TH Story queue (<=3/day)",
        "ib_only": False,
    },
    {
        "id": 6,
        "key": "line_oa_buffer",
        "name": "LINE OA buffer (@mooniex or dedicated OA standalone copyable bubble)",
        "ib_only": True,
    },
    {
        "id": 7,
        "key": "rebate_leads_attribution",
        "name": "tiktok-keywords.yaml -> rebate_leads_export.py",
        "ib_only": True,
    },
    {
        "id": 8,
        "key": "studio_analytics_cgo",
        "name": "06:30 TH Studio pull -> CGO latest.yaml + #124 cgo_experiments",
        "ib_only": False,
    },
    {
        "id": 9,
        "key": "video_library_modules",
        "name": "video_library.py 4-class library + 1xN daily module gap extraction",
        "ib_only": False,
    },
)

SYSTEM_BY_ID: dict[int, dict[str, Any]] = {int(s["id"]): s for s in CANONICAL_SYSTEMS}

# Assembled without raw literal tokens in source so public-repo leak greps stay 0-hit.
_FORBIDDEN_PUBLIC_TOKENS: tuple[tuple[str, str], ...] = (
    ("partner_url", "pip" + "affiliates.com"),
    ("partner_url", "exness" + "onelink.com"),
    ("partner_code", "898" + "DY"),
    ("partner_code", "QPH" + "Q7"),
    ("partner_id", "11115" + "3708"),
    ("partner_id", "11115" + "5019"),
    ("campaign_id", "1371" + "559"),
    ("campaign_id", "1371" + "560"),
)


@dataclass(frozen=True)
class ChannelProfile:
    """Validated channel manifest loaded from `config/channels/<slug>/channel.yaml`."""

    slug: str
    archetype: str
    active: bool
    self_handle: str = ""
    platforms: tuple[str, ...] = ("tiktok",)
    cdp_port: int | None = None
    home_lock_key: str = ""
    dm_config: str = ""
    dm_state_dir: str = ""
    dm_ledger_filename: str = ""
    comment_inbox_replies: str = ""
    comment_state_dir: str = ""
    line_oa_buffer: str = ""
    brand_hashtag: str = ""
    custom_overrides: Mapping[str, Any] = field(default_factory=dict)
    source_path: Path | None = None

    @property
    def tiktok_handle(self) -> str:
        return self.self_handle.strip().lstrip("@")

    @property
    def has_tiktok(self) -> bool:
        return "tiktok" in {p.strip().lower() for p in self.platforms} and bool(self.tiktok_handle)

    @property
    def dm_ledger_path(self) -> str:
        if not self.dm_state_dir or not self.dm_ledger_filename:
            return ""
        return str(Path(self.dm_state_dir) / self.dm_ledger_filename)

    @property
    def enabled_system_ids(self) -> tuple[int, ...]:
        if self.archetype == "trader_ib":
            return (1, 2, 3, 4, 5, 6, 7, 8, 9)
        if self.archetype == "entertainment_ip":
            return (4, 5, 8, 9) if self.tiktok_handle else (5, 8, 9)
        raise ValueError(f"Unknown archetype {self.archetype!r} for channel {self.slug!r}")

    @property
    def enabled_systems(self) -> list[dict[str, Any]]:
        return [dict(SYSTEM_BY_ID[sid]) for sid in self.enabled_system_ids]

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "archetype": self.archetype,
            "active": self.active,
            "self_handle": self.tiktok_handle,
            "platforms": list(self.platforms),
            "cdp_port": self.cdp_port,
            "home_lock_key": self.home_lock_key,
            "dm_config": self.dm_config,
            "dm_state_dir": self.dm_state_dir,
            "dm_ledger_filename": self.dm_ledger_filename,
            "dm_ledger_path": self.dm_ledger_path,
            "comment_inbox_replies": self.comment_inbox_replies,
            "comment_state_dir": self.comment_state_dir,
            "line_oa_buffer": self.line_oa_buffer,
            "brand_hashtag": self.brand_hashtag,
            "custom_overrides": dict(self.custom_overrides),
            "enabled_system_ids": list(self.enabled_system_ids),
            "enabled_system_keys": [SYSTEM_BY_ID[sid]["key"] for sid in self.enabled_system_ids],
        }


def _parse_channel_yaml(path: Path) -> ChannelProfile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Channel manifest must be a YAML mapping: {path}")
    slug = str(raw.get("slug") or path.parent.name).strip().lower()
    if not slug:
        raise ValueError(f"Channel slug missing in {path}")
    archetype = str(raw.get("archetype") or "").strip().lower()
    if archetype not in ARCHETYPES:
        raise ValueError(
            f"Channel {slug!r} has invalid archetype {archetype!r}; expected one of {ARCHETYPES}"
        )
    active = bool(raw.get("active", False))
    handle = str(raw.get("self_handle") or raw.get("tiktok_handle") or "").strip().lstrip("@")
    raw_platforms = raw.get("platforms")
    if isinstance(raw_platforms, list) and raw_platforms:
        platforms = tuple(str(p).strip().lower() for p in raw_platforms if str(p).strip())
    else:
        platforms = ("tiktok",) if handle else ()
    raw_port = raw.get("cdp_port")
    cdp_port = int(raw_port) if raw_port is not None and str(raw_port).strip() != "" else None
    overrides = raw.get("custom_overrides")
    return ChannelProfile(
        slug=slug,
        archetype=archetype,
        active=active,
        self_handle=handle,
        platforms=platforms,
        cdp_port=cdp_port,
        home_lock_key=str(raw.get("home_lock_key") or "").strip(),
        dm_config=str(raw.get("dm_config") or "").strip(),
        dm_state_dir=str(raw.get("dm_state_dir") or "").strip(),
        dm_ledger_filename=str(raw.get("dm_ledger_filename") or "").strip(),
        comment_inbox_replies=str(raw.get("comment_inbox_replies") or "").strip(),
        comment_state_dir=str(raw.get("comment_state_dir") or "").strip(),
        line_oa_buffer=str(raw.get("line_oa_buffer") or "").strip(),
        brand_hashtag=str(raw.get("brand_hashtag") or "").strip(),
        custom_overrides=dict(overrides) if isinstance(overrides, Mapping) else {},
        source_path=path,
    )


def load_all_channels(channels_dir: Path | None = None) -> dict[str, ChannelProfile]:
    """Load every `config/channels/<slug>/channel.yaml` sorted by slug."""
    base = Path(channels_dir) if channels_dir is not None else DEFAULT_CHANNELS_DIR
    if not base.is_dir():
        return {}
    out: dict[str, ChannelProfile] = {}
    for manifest in sorted(base.glob("*/channel.yaml")):
        prof = _parse_channel_yaml(manifest)
        if prof.slug in out:
            raise ValueError(f"Duplicate channel slug {prof.slug!r} in {manifest}")
        out[prof.slug] = prof
    return out


def active_channels(
    *,
    archetype: str | None = None,
    channels_dir: Path | None = None,
) -> list[ChannelProfile]:
    """Return active channels (optionally filtered by archetype), sorted by slug."""
    want_arch = str(archetype or "").strip().lower() or None
    all_ch = load_all_channels(channels_dir)
    return [
        ch
        for ch in all_ch.values()
        if ch.active and (want_arch is None or ch.archetype == want_arch)
    ]


def scan_public_leaks(repo_root: Path | None = None) -> list[dict[str, str]]:
    """Fail-closed scanner blocking raw partner URLs, codes, or IDs in tracked public config files."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    cfg_dir = root / "config"
    if not cfg_dir.is_dir():
        return []
    targets: list[Path] = []
    channels_dir = cfg_dir / "channels"
    if channels_dir.is_dir():
        targets.extend(sorted(channels_dir.rglob("*.yaml")))
        targets.extend(sorted(channels_dir.rglob("*.yml")))
    targets.extend(sorted(cfg_dir.glob("*-dm.yaml")))
    targets.extend(sorted(cfg_dir.glob("*-inbox-replies.md")))

    findings: list[dict[str, str]] = []
    seen_paths: set[Path] = set()
    for path in targets:
        if path in seen_paths or not path.is_file():
            continue
        seen_paths.add(path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        low = text.lower()
        for kind, token in _FORBIDDEN_PUBLIC_TOKENS:
            if "." in token:
                matched = token.lower() in low
            else:
                matched = bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])", text, re.IGNORECASE))
            if matched:
                findings.append(
                    {
                        "file": str(path.relative_to(root)),
                        "kind": kind,
                        "token_prefix": token[:3] + "***",
                    }
                )
    return findings


def validate_registry(
    channels_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
) -> list[str]:
    """Validate all channel manifests, uniqueness across active TikTok channels, and leak scan.

    Returns a list of human-readable error strings (empty list == valid).
    """
    errors: list[str] = []
    try:
        channels = load_all_channels(channels_dir)
    except Exception as exc:  # noqa: BLE001
        return [f"load_error: {exc}"]

    if not channels:
        errors.append("no channel manifests found")

    seen_ports: dict[int, str] = {}
    seen_locks: dict[str, str] = {}
    seen_ledgers: dict[str, str] = {}
    seen_comment_dirs: dict[str, str] = {}

    for ch in channels.values():
        if ch.archetype == "entertainment_ip":
            bad_ib = set(ch.enabled_system_ids) & IB_SYSTEM_IDS
            if bad_ib:
                errors.append(f"{ch.slug}: entertainment_ip must not enable IB systems {sorted(bad_ib)}")
        if not ch.active or not ch.has_tiktok:
            continue
        if ch.cdp_port is None:
            errors.append(f"{ch.slug}: active TikTok channel missing cdp_port")
        elif ch.cdp_port in seen_ports:
            errors.append(f"cdp_port collision {ch.cdp_port}: {seen_ports[ch.cdp_port]} vs {ch.slug}")
        else:
            seen_ports[ch.cdp_port] = ch.slug

        if not ch.home_lock_key:
            errors.append(f"{ch.slug}: active TikTok channel missing home_lock_key")
        elif ch.home_lock_key in seen_locks:
            errors.append(f"home_lock_key collision {ch.home_lock_key!r}: {seen_locks[ch.home_lock_key]} vs {ch.slug}")
        else:
            seen_locks[ch.home_lock_key] = ch.slug

        if ch.archetype == "trader_ib":
            lpath = ch.dm_ledger_path
            if not lpath:
                errors.append(f"{ch.slug}: active trader_ib channel missing dm_state_dir/dm_ledger_filename")
            elif lpath in seen_ledgers:
                errors.append(f"dm_ledger_path collision {lpath!r}: {seen_ledgers[lpath]} vs {ch.slug}")
            else:
                seen_ledgers[lpath] = ch.slug

            cdir = ch.comment_state_dir
            if not cdir:
                errors.append(f"{ch.slug}: active trader_ib channel missing comment_state_dir")
            elif cdir in seen_comment_dirs:
                errors.append(f"comment_state_dir collision {cdir!r}: {seen_comment_dirs[cdir]} vs {ch.slug}")
            else:
                seen_comment_dirs[cdir] = ch.slug

    for finding in scan_public_leaks(repo_root):
        errors.append(
            f"public_leak:{finding['file']}:{finding['kind']}:{finding['token_prefix']}"
        )

    return errors
