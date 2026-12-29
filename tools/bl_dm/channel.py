"""Per-channel settings for the TikTok DM driver (`tools/bl_dm`).

Every TikTok account runs against its own settings object:
- slug (e.g. ``black_liquidity``)
- self_handle (own TikTok handle without leading ``@``)
- cdp_url / cdp_port (dedicated Browser Home endpoint)
- home_lock_key (dedicated ``home:<host>:<port>`` lock)
- config_path (YAML intent/script config)
- state_dir + ledger_filename (SQLite ledger path, kept outside the repo)
- account_slug (case-file / escalation label)
- tutorial_links (per-channel map of key -> TutorialLink; never inherited across channels)

Default is ``black_liquidity`` with today's exact values.
No other real channel's links or credentials live in this repository.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHANNEL_SLUG = "black_liquidity"
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "bl-dm.yaml"
DEFAULT_STATE_DIR = Path("/opt/MoonieXHQ/Work/bl-dm/state")
DEFAULT_LEDGER_FILENAME = "bl_dm.sqlite3"
DEFAULT_CDP_PORT = 9282
DEFAULT_CDP_URL = f"http://127.0.0.1:{DEFAULT_CDP_PORT}"
DEFAULT_HOME_LOCK_KEY = f"home:contabo:{DEFAULT_CDP_PORT}"

BL_TUTORIAL_VIDEO_EXNESS = "https://www.tiktok.com/@black_liquidity/video/7720543953698786581"
BL_TUTORIAL_VIDEO_XM = "https://www.tiktok.com/@black_liquidity/video/7720336115638652181"
BL_TUTORIAL_VIDEO_XM_PAYOUT = "https://www.tiktok.com/@black_liquidity/video/7720301193716616468"
BL_CLIP_TITLE_EXNESS = "วิธีย้ายพาร์ทเนอร์ Exness เพื่อรับเงินคืนสเปรด"
BL_CLIP_TITLE_XM = "วิธีเปิดบัญชีเทรดเพิ่มเพื่อรับเงินคืนสเปรด"
BL_CLIP_TITLE_XM_PAYOUT = "วิธีโอนเงินคืน เข้าพอร์ต MT5"


class UnknownChannelError(ValueError):
    """Raised when a caller requests a channel slug that is not registered."""


@dataclass(frozen=True)
class TutorialLink:
    """One tutorial video URL and title owned by a single channel."""

    url: str
    title: str


@dataclass(frozen=True)
class ChannelSettings:
    """Isolated runtime settings for one TikTok account."""

    slug: str
    self_handle: str
    cdp_url: str
    cdp_port: int
    home_lock_key: str
    config_path: Path
    state_dir: Path
    ledger_filename: str = DEFAULT_LEDGER_FILENAME
    account_slug: str = "bl-dm"
    tutorial_links: Mapping[str, TutorialLink] = field(default_factory=dict)

    def __post_init__(self) -> None:
        slug = str(self.slug or "").strip().lower()
        if not slug:
            raise ValueError("Channel slug must be non-empty")
        handle = str(self.self_handle or "").strip().lstrip("@")
        if not handle:
            raise ValueError(f"Channel {slug!r} self_handle must be non-empty")
        lock_key = str(self.home_lock_key or "").strip()
        if not lock_key:
            raise ValueError(f"Channel {slug!r} home_lock_key must be non-empty")
        cdp_url = str(self.cdp_url or "").strip()
        if not cdp_url:
            raise ValueError(f"Channel {slug!r} cdp_url must be non-empty")
        port = int(self.cdp_port)
        parsed = urlsplit(cdp_url)
        if parsed.port is not None and parsed.port != port:
            raise ValueError(
                f"Channel {slug!r} cdp_url port ({parsed.port}) does not match cdp_port ({port})"
            )
        ledger_name = str(self.ledger_filename or "").strip()
        if not ledger_name:
            raise ValueError(f"Channel {slug!r} ledger_filename must be non-empty")
        object.__setattr__(self, "slug", slug)
        object.__setattr__(self, "self_handle", handle)
        object.__setattr__(self, "home_lock_key", lock_key)
        object.__setattr__(self, "cdp_url", cdp_url)
        object.__setattr__(self, "cdp_port", port)
        object.__setattr__(self, "config_path", Path(self.config_path))
        object.__setattr__(self, "state_dir", Path(self.state_dir))
        object.__setattr__(self, "ledger_filename", ledger_name)
        object.__setattr__(self, "tutorial_links", dict(self.tutorial_links or {}))

    @property
    def ledger_path(self) -> Path:
        return self.state_dir / self.ledger_filename

    @property
    def lock_purpose_prefix(self) -> str:
        """Preserve exact `bl_dm` prefix for the default channel; isolate others by slug."""
        return "bl_dm" if self.slug == DEFAULT_CHANNEL_SLUG else f"{self.slug}_dm"

    def tutorial_link(self, key: str) -> tuple[str, str]:
        """Return `(url, title)` for `key` from THIS channel only, or `('', '')`."""
        item = self.tutorial_links.get(str(key or "").strip().lower())
        if item is None:
            return "", ""
        return item.url, item.title

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "self_handle": self.self_handle,
            "cdp_url": self.cdp_url,
            "cdp_port": self.cdp_port,
            "home_lock_key": self.home_lock_key,
            "config_path": str(self.config_path),
            "state_dir": str(self.state_dir),
            "ledger_filename": self.ledger_filename,
            "ledger_path": str(self.ledger_path),
            "account_slug": self.account_slug,
            "tutorial_links": {
                k: {"url": v.url, "title": v.title}
                for k, v in self.tutorial_links.items()
            },
        }


BLACK_LIQUIDITY_CHANNEL = ChannelSettings(
    slug=DEFAULT_CHANNEL_SLUG,
    self_handle="black_liquidity",
    cdp_url=DEFAULT_CDP_URL,
    cdp_port=DEFAULT_CDP_PORT,
    home_lock_key=DEFAULT_HOME_LOCK_KEY,
    config_path=DEFAULT_CONFIG_PATH,
    state_dir=DEFAULT_STATE_DIR,
    ledger_filename=DEFAULT_LEDGER_FILENAME,
    account_slug="bl-dm",
    tutorial_links={
        "exness": TutorialLink(url=BL_TUTORIAL_VIDEO_EXNESS, title=BL_CLIP_TITLE_EXNESS),
        "xm": TutorialLink(url=BL_TUTORIAL_VIDEO_XM, title=BL_CLIP_TITLE_XM),
        "xm_payout": TutorialLink(url=BL_TUTORIAL_VIDEO_XM_PAYOUT, title=BL_CLIP_TITLE_XM_PAYOUT),
    },
)

DEFAULT_CHANNEL = BLACK_LIQUIDITY_CHANNEL

# MYPASAKON (#140A): isolated port/lock/config/ledger; NEVER inherits BL tutorial links or codes.
# Optional channel tutorial links or partner vars load from /opt/MoonieXHQ/Work/mpk-dm/state/private.yaml (0600).
MYPASAKON_CHANNEL = ChannelSettings(
    slug="mypasakon",
    self_handle="mypasakon",
    cdp_url="http://127.0.0.1:9292",
    cdp_port=9292,
    home_lock_key="home:contabo:9292",
    config_path=REPO_ROOT / "config" / "mpk-dm.yaml",
    state_dir=Path("/opt/MoonieXHQ/Work/mpk-dm/state"),
    ledger_filename="mpk_dm.sqlite3",
    account_slug="mpk-dm",
    tutorial_links={},
)

CHANNELS: dict[str, ChannelSettings] = {
    DEFAULT_CHANNEL_SLUG: BLACK_LIQUIDITY_CHANNEL,
    "mypasakon": MYPASAKON_CHANNEL,
}


def resolve_channel(
    slug: str | None = None,
    *,
    registry: Mapping[str, ChannelSettings] | None = None,
) -> ChannelSettings:
    """Resolve a channel slug to its `ChannelSettings`.

    - ``None`` or empty string returns ``black_liquidity`` with today's exact values.
    - Any unknown slug raises ``UnknownChannelError`` and never falls back to another channel.
    """
    reg = CHANNELS if registry is None else registry
    raw = str(slug or "").strip().lower()
    key = raw or DEFAULT_CHANNEL_SLUG
    if key not in reg:
        known = ", ".join(sorted(reg)) or "(none)"
        raise UnknownChannelError(f"Unknown channel {key!r}. Known channels: {known}")
    return reg[key]
