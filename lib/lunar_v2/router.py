"""Layer 2 — YAML Loader, Static Validator & Multi-Playbook IntentRouter (#141)."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Mapping, Sequence

import yaml

from lib.lunar_v2.connectors import PLATFORM_POLICIES
from lib.lunar_v2.contracts import PlaybookSpec, PlugSpec, RouteRule

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PLAYBOOKS_DIR = REPO_ROOT / "config" / "lunar-playbooks"
DEFAULT_PLUGS_DIR = REPO_ROOT / "config" / "lunar-plugs"

# Guard against committing live affiliate URLs or partner codes into YAML configs.
_RAW_AFFILIATE_URL_RE = re.compile(r"https?://|linktr\.ee/|exness\.com/|xm\.com/", re.IGNORECASE)
_MIXED_PARTNER_CODE_RE = re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{5,12}(?![A-Za-z0-9_-])")
_SAFE_CODE_ALLOWLIST = frozenset({"MYPASAKON", "V1", "V2", "MT4", "MT5"})


def _iter_strings(obj: object) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            # Skip known technical fields that contain versions, paths, or lock keys
            if k in ("id", "plug_id", "playbook", "version", "home_lock_key", "state_dir", "ledger_db", "private_vars", "platform", "channel_slug", "fact_channel", "self_handle", "fallback_driver", "tool_pack", "requires_private_vars", "triggers", "match_keywords"):
                continue
            found.extend(_iter_strings(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            found.extend(_iter_strings(item))
    return found


def load_playbooks(playbooks_dir: Path | None = None) -> dict[str, PlaybookSpec]:
    directory = playbooks_dir or DEFAULT_PLAYBOOKS_DIR
    out: dict[str, PlaybookSpec] = {}
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid playbook YAML: {path}")
        pb_id = str(raw.get("id") or "").strip()
        if not pb_id:
            raise ValueError(f"Missing playbook id in {path}")
        out[pb_id] = PlaybookSpec(
            id=pb_id,
            version=str(raw.get("version") or "1.0"),
            description=str(raw.get("description") or ""),
            pattern=str(raw.get("pattern") or ""),
            tool_pack=tuple(str(t) for t in (raw.get("tool_pack") or ())),
            requires_private_vars=tuple(str(v) for v in (raw.get("requires_private_vars") or ())),
            triggers=tuple(str(t) for t in (raw.get("triggers") or ())),
            forbidden_terms=tuple(str(t) for t in (raw.get("forbidden_terms") or ())),
            default_escalate_lane=str(raw.get("default_escalate_lane") or "cos"),
            raw=raw,
        )
    return out


def load_plugs(plugs_dir: Path | None = None) -> dict[str, PlugSpec]:
    directory = plugs_dir or DEFAULT_PLUGS_DIR
    out: dict[str, PlugSpec] = {}
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid plug YAML: {path}")
        plug_id = str(raw.get("plug_id") or "").strip()
        if not plug_id:
            raise ValueError(f"Missing plug_id in {path}")
        conn = raw.get("connector") or {}
        stor = raw.get("storage") or {}
        fw = raw.get("firewall") or {}
        routes: list[RouteRule] = []
        for idx, r in enumerate(raw.get("routes") or ()):
            routes.append(
                RouteRule(
                    id=str(r.get("id") or f"route_{idx}"),
                    playbook=str(r.get("playbook") or "").strip(),
                    priority=int(r.get("priority", 99 if r.get("default") else 1)),
                    default=bool(r.get("default", False)),
                    match_keywords=tuple(str(k) for k in (r.get("match_keywords") or ())),
                    match_any_regex=tuple(str(p) for p in (r.get("match_any_regex") or ())),
                )
            )
        out[plug_id] = PlugSpec(
            plug_id=plug_id,
            channel_slug=str(raw.get("channel_slug") or "").strip(),
            platform=str(raw.get("platform") or "").strip(),
            active=bool(raw.get("active", True)),
            routes=tuple(routes),
            cdp_port=int(conn["cdp_port"]) if conn.get("cdp_port") is not None else None,
            home_lock_key=str(conn.get("home_lock_key") or "").strip(),
            self_handle=str(conn.get("self_handle") or "").strip(),
            typing_settle_s=float(conn.get("typing_settle_s", 75.0)),
            prefer_free_reply_token=bool(conn.get("prefer_free_reply_token", False)),
            fallback_driver=str(conn.get("fallback_driver") or "").strip(),
            state_dir=str(stor.get("state_dir") or "").strip(),
            ledger_db=str(stor.get("ledger_db") or "").strip(),
            private_vars_file=str(stor.get("private_vars") or "private.yaml").strip(),
            fact_channel=str(fw.get("fact_channel") or "").strip(),
            line_oa_buffer=str(fw.get("line_oa_buffer") or "").strip(),
            forbid_handles=tuple(str(h) for h in (fw.get("forbid_handles") or ())),
            banned_codes=tuple(str(c) for c in (fw.get("banned_codes") or ())),
            forbid_pct_promises=bool(fw.get("forbid_pct_promises", True)),
            raw=raw,
        )
    return out


def validate_plug_and_playbooks(
    plugs: Mapping[str, PlugSpec],
    playbooks: Mapping[str, PlaybookSpec],
) -> list[str]:
    """Return list of validation errors (empty list == valid)."""
    errors: list[str] = []
    seen_ports: dict[int, str] = {}
    seen_locks: dict[str, str] = {}
    seen_ledgers: dict[str, str] = {}

    if "entertainment_community_v1" in playbooks:
        ent = playbooks["entertainment_community_v1"]
        if ent.tool_pack:
            errors.append("playbook entertainment_community_v1 must have empty tool_pack")

    for pb in playbooks.values():
        for txt in _iter_strings(pb.raw):
            if _RAW_AFFILIATE_URL_RE.search(txt):
                errors.append(f"playbook {pb.id} contains raw URL in YAML")
                break
            for m in _MIXED_PARTNER_CODE_RE.findall(txt):
                if m not in _SAFE_CODE_ALLOWLIST:
                    errors.append(f"playbook {pb.id} contains code-like token {m!r} in YAML")

    for plug in plugs.values():
        if plug.platform not in PLATFORM_POLICIES:
            errors.append(f"plug {plug.plug_id}: unknown platform {plug.platform!r}")
        if not plug.routes:
            errors.append(f"plug {plug.plug_id}: no routes defined")
        if not any(r.default for r in plug.routes):
            errors.append(f"plug {plug.plug_id}: missing default route")
        for r in plug.routes:
            if r.playbook not in playbooks:
                errors.append(f"plug {plug.plug_id}: route {r.id} references unknown playbook {r.playbook!r}")
            for pat in r.match_any_regex:
                try:
                    re.compile(pat, re.IGNORECASE)
                except re.error as exc:
                    errors.append(f"plug {plug.plug_id}: invalid regex in route {r.id}: {exc}")
        if plug.active:
            if plug.cdp_port is not None:
                if plug.cdp_port in seen_ports:
                    errors.append(
                        f"duplicate active cdp_port {plug.cdp_port}: {seen_ports[plug.cdp_port]} and {plug.plug_id}"
                    )
                seen_ports[plug.cdp_port] = plug.plug_id
            if plug.home_lock_key:
                if plug.home_lock_key in seen_locks:
                    errors.append(
                        f"duplicate active home_lock_key {plug.home_lock_key}: {seen_locks[plug.home_lock_key]} and {plug.plug_id}"
                    )
                seen_locks[plug.home_lock_key] = plug.plug_id
            if plug.ledger_path:
                if plug.ledger_path in seen_ledgers:
                    errors.append(
                        f"duplicate active ledger_path {plug.ledger_path}: {seen_ledgers[plug.ledger_path]} and {plug.plug_id}"
                    )
                seen_ledgers[plug.ledger_path] = plug.plug_id
        for txt in _iter_strings(plug.raw):
            if _RAW_AFFILIATE_URL_RE.search(txt):
                errors.append(f"plug {plug.plug_id} contains raw URL in YAML")
                break
            for m in _MIXED_PARTNER_CODE_RE.findall(txt):
                if m not in _SAFE_CODE_ALLOWLIST:
                    errors.append(f"plug {plug.plug_id} contains code-like token {m!r} in YAML")

    return errors


class IntentRouter:
    """Deterministic multi-playbook router: safety preemption > keyword/regex > sticky > default."""

    def __init__(self, playbooks: Mapping[str, PlaybookSpec]):
        self.playbooks = dict(playbooks)

    def route(
        self,
        plug: PlugSpec,
        text: str,
        *,
        active_playbook: str | None = None,
    ) -> tuple[str, str]:
        """Return `(route_id, playbook_id)`."""
        msg = str(text or "").strip()
        msg_low = msg.lower()
        non_default = sorted((r for r in plug.routes if not r.default), key=lambda r: r.priority)

        # Priority 0 (safety preemption) always runs before sticky playbook.
        for rule in non_default:
            if rule.priority != 0:
                continue
            if self._matches(rule, msg, msg_low):
                return rule.id, rule.playbook

        # Priority 1+ keyword/regex routes.
        for rule in non_default:
            if rule.priority == 0:
                continue
            if self._matches(rule, msg, msg_low):
                return rule.id, rule.playbook

        # Sticky active playbook for ongoing multi-turn flows (if still allowed on plug).
        if active_playbook and any(r.playbook == active_playbook for r in plug.routes):
            return "sticky_active_playbook", active_playbook

        for rule in plug.routes:
            if rule.default:
                return rule.id, rule.playbook
        return plug.routes[0].id, plug.routes[0].playbook

    @staticmethod
    def _matches(rule: RouteRule, msg: str, msg_low: str) -> bool:
        for kw in rule.match_keywords:
            if kw and kw.lower() in msg_low:
                return True
        for pat in rule.match_any_regex:
            if pat and re.search(pat, msg, re.IGNORECASE):
                return True
        return False
