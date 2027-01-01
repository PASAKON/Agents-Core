"""The C-level roster: which roles can run a C-level session.

One source: the `c_level` list in policies/agents.yaml, minus ``ceo`` (the CEO
is C-level for authority but is a human at a terminal, never a spawned
session). The reading is `lib.config.live_c_level_roles()`; this module is its
front door for code that must stay import-light -- tools/session_name.py and
tools/itermtab.py are imported under the system `python3`, which may have no
PyYAML (spawn-cxo.sh's `python3 -m tools.session_gc`, cxo-claude.sh's
`python3 -m tools.maintab`) -- and for a box where the policy file is absent.
There it falls back to STATIC_C_LEVEL_ROLES.

Every tuple of C-level roles the code used to hardcode now comes from here, so
adding a C-level is one line in policies/agents.yaml. Wiring the COS (CEO
2026-09-27) took a grep across twenty files because it was not;
tests/test_c_level_roles.py fails if any collection misses a role again.
"""
from __future__ import annotations

import os
import re

# Only for when policies/agents.yaml cannot be read here (no PyYAML under a
# system python3, or no policy file on this box). tests/test_c_level_roles.py
# asserts it holds the same roles as the policy, so it cannot drift silently.
STATIC_C_LEVEL_ROLES: tuple[str, ...] = ("cto", "cmo", "cgo", "cfo", "coo", "cawo")


# C-levels that are ONE session ever, started only by their own command and never
# opened per request. coo = SomPong (CEO 2026-10-01): one always-on session on
# Contabo, tmux `sompong`, started by /spawn-coo (scripts/spawn-coo.sh).
# send_to_cxo --spawn and the relay's spawn_c_level refuse these; the launcher
# (scripts/cxo-claude.sh --role coo) refuses a second one itself.
SINGLETON_ROLES: tuple[str, ...] = ("coo",)


def singleton_refusal(role: str) -> str | None:
    """Why `role` cannot be spawned ad hoc, or None when it can."""
    if role not in SINGLETON_ROLES:
        return None
    from lib import org_identity

    return (
        f"{org_identity.role_display(role)} is ONE always-on session on Contabo and is never spawned "
        "per request. If it is down, run /spawn-coo (bash scripts/spawn-coo.sh); "
        "then send the letter with send_to_cxo, without --spawn."
    )


def c_level_roles() -> tuple[str, ...]:
    """C-level roles that can own a session, in policies/agents.yaml order."""
    try:
        from lib.config import live_c_level_roles

        return live_c_level_roles()
    except (ImportError, OSError):
        return STATIC_C_LEVEL_ROLES


def c_level_displays() -> tuple[str, ...]:
    """Display labels (CTO, CMO, ...) for c_level_roles(), same order: the
    prefix every C-level tab title and chat label starts with."""
    roles = c_level_roles()
    try:
        from lib.config import display_for

        return tuple(display_for(r) for r in roles)
    except (ImportError, OSError):
        return tuple(r.upper() for r in roles)


# --- Project Head (org restructure P2, plan §3.2) ------------------------------
# A Project Head is neither a C-level nor a worker: one session per project,
# owned by its lane's C-level. Its session carries CXO_ROLE=project_head plus
# ORG_PH_LANE (the owning C-level role) and ORG_PH_PROJECT (the project name);
# docs/design/org-restructure-p2.md is the contract. Nothing here is live
# unless the host flag ORG_PH_ROLES is on (lib/org_flags).
PH_ROLE = "project_head"
PM_ROLE = "project_manager"
# Anchored as well as used with fullmatch: a later .match() must not accept "Name;x".
PH_PROJECT_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z")


def ph_roles_on() -> bool:
    """True when this host runs the Project Head layer (host flag ORG_PH_ROLES)."""
    from lib import org_flags
    return org_flags.on("ORG_PH_ROLES")


def is_project_head(role: str | None) -> bool:
    return (role or "").strip().lower() == PH_ROLE


def ph_display(lane: str) -> str:
    """The label a Project Head shows everywhere: `Project Head (CTO)`."""
    return f"Project Head ({(lane or '').strip().upper()})"


def ph_lane_refusal(lane: str) -> str | None:
    """Why `lane` cannot own a Project Head, or None when it can."""
    if lane in c_level_roles():
        return None
    return f"lane must be one of {', '.join(c_level_roles())} (got {lane!r})"


def ph_project_refusal(project: str) -> str | None:
    """Why `project` is not a usable Project Head project name, or None."""
    if PH_PROJECT_RE.fullmatch(project or ""):
        return None
    return ("project must be 1-40 chars of letters, digits, _ or -, starting "
            f"with a letter or digit (got {project!r})")


# browser_operator and Project Head (org restructure P2: a PH does short one-off
# browser jobs itself; CEO 2026-10-13 "เอาตามนี้" on the peer proposal, relayed by
# CTO #e106b78b). Still narrower than the full Chrome surface: no gif_creator, no
# shortcuts_execute. select_browser/switch_browser stay (see the note at the end
# of the list); which Chrome a PH may use (one browser home per PH) is its role
# doc's rule, roles/project_head.md, written by the COS.
#
# Upload was withheld at first on exfiltration grounds and granted 2026-08-10
# (CEO) because reference images are the job — the C-level names the path in
# the task. Two guardrails make that safe enough: file_upload is restricted by
# the harness itself to files shared with the session, and the role doc forbids
# uploading any path the task did not name.
#
# resize_window is load-bearing, not optional — an image costs
# ceil(w/28) * ceil(h/28) visual tokens with no client-side cap (measured
# 2026-08-10: neither MAX_MCP_OUTPUT_TOKENS nor
# CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS truncates an image result), so
# shrinking the window is the only lever that bounds screenshot cost. It works
# — a 1024x768 resize produced a 1024x591 screenshot — but it can silently
# no-op on a window the OS will not resize (a fullscreen one) while still
# returning success, so the skill requires verifying the result.
CHROME_TOOLS: tuple[str, ...] = tuple((
    "mcp__claude-in-chrome__tabs_context_mcp "
    "mcp__claude-in-chrome__tabs_create_mcp "
    "mcp__claude-in-chrome__tabs_close_mcp "
    "mcp__claude-in-chrome__navigate "
    "mcp__claude-in-chrome__read_page "
    "mcp__claude-in-chrome__get_page_text "
    "mcp__claude-in-chrome__find "
    "mcp__claude-in-chrome__resize_window "
    "mcp__claude-in-chrome__computer "
    "mcp__claude-in-chrome__form_input "
    "mcp__claude-in-chrome__file_upload "
    "mcp__claude-in-chrome__upload_image "
    "mcp__claude-in-chrome__javascript_tool "
    "mcp__claude-in-chrome__browser_batch "
    "mcp__claude-in-chrome__read_console_messages "
    "mcp__claude-in-chrome__read_network_requests "
    # Browser selection: with several Chromes paired to the account the CLI
    # refuses every browser action until one is chosen (2026-09-07, winbox).
    "mcp__claude-in-chrome__list_connected_browsers "
    "mcp__claude-in-chrome__select_browser "
    "mcp__claude-in-chrome__switch_browser"
).split())


def parse_spawned_by(raw: str) -> tuple[str, str] | None:
    """Parse `<prefix>:<lane>:<sid>` from a `.spawned_by` file -> (lane, sid), else None."""
    parts = (raw or "").strip().split(":")
    if len(parts) != 3 or parts[0] not in ("cxo", "clevel"):
        return None
    lane, sid = parts[1].strip().lower(), parts[2].strip()
    if lane not in c_level_roles() or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid):
        return None
    return lane, sid


def current_lane_clevel(lane: str, locks_dir=None) -> str | None:
    """Return the single active C-level session id for `lane`, or None.

    Checks `<locks_dir>/<lane>-active` first; otherwise inspects `<lane>-*.lock`
    and `<lane>-*.paseo`. Returns None when 0 or 2+ sessions of that lane are
    live. Never falls back to another lane.
    """
    from pathlib import Path
    lane_key = (lane or "").strip().lower()
    if lane_key not in c_level_roles():
        return None
    d = Path(locks_dir) if locks_dir is not None else (Path(__file__).resolve().parent.parent / "state" / "locks")
    if not d.is_dir():
        return None

    def _has_marker(sid: str) -> bool:
        return (d / f"{lane_key}-{sid}.lock").is_file() or (d / f"{lane_key}-{sid}.paseo").is_file()

    active_path = d / f"{lane_key}-active"
    if active_path.is_file():
        try:
            active_sid = active_path.read_text(encoding="utf-8").strip()
        except OSError:
            active_sid = ""
        if active_sid and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", active_sid) and _has_marker(active_sid):
            return active_sid

    live: set[str] = set()
    prefix = f"{lane_key}-"
    for suffix in (".lock", ".paseo"):
        for path in d.glob(f"{prefix}*{suffix}"):
            sid = path.name[len(prefix):-len(suffix)]
            if sid and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid):
                live.add(sid)
    return next(iter(live)) if len(live) == 1 else None


# --- Role lifecycle types (ORG-283133 S5 PR 1, requirement A) -----------------
# Every role in policies/agents.yaml declares one `type`.
# `human` is reserved strictly for the `ceo` entry (a person, never a spawned room).
ROLE_TYPES: tuple[str, ...] = ("executive", "manager", "worker", "service")
HUMAN_ROLE = "ceo"
HUMAN_TYPE = "human"
ALL_ROLE_TYPES: tuple[str, ...] = (*ROLE_TYPES, HUMAN_TYPE)


def validate_role_types(roles_map: dict | None) -> None:
    """Validate every role entry declares a valid `type`, naming any bad role in ValueError."""
    if not isinstance(roles_map, dict):
        raise ValueError("policies/agents.yaml: missing or invalid 'roles' mapping")
    for role_name, entry in roles_map.items():
        if not isinstance(entry, dict):
            raise ValueError(f"role {role_name!r} entry must be a mapping")
        rtype = entry.get("type")
        if rtype is None or not str(rtype).strip():
            raise ValueError(
                f"role {role_name!r} is missing required field 'type' "
                f"(expected one of {', '.join(ROLE_TYPES)})"
            )
        rtype_s = str(rtype).strip().lower()
        if rtype_s == HUMAN_TYPE:
            if role_name != HUMAN_ROLE:
                raise ValueError(
                    f"role {role_name!r} has invalid type {rtype!r}: "
                    f"'{HUMAN_TYPE}' is reserved for '{HUMAN_ROLE}' "
                    f"(expected one of {', '.join(ROLE_TYPES)})"
                )
        elif rtype_s not in ROLE_TYPES:
            raise ValueError(
                f"role {role_name!r} has unknown type {rtype!r} "
                f"(expected one of {', '.join(ROLE_TYPES)})"
            )


def role_type(role_name: str) -> str:
    """Return the validated lifecycle `type` for `role_name` from policies/agents.yaml."""
    from lib.config import role

    key = (role_name or "").strip().lower()
    entry = role(key)
    rtype = str(entry.get("type") or "").strip().lower()
    if rtype not in ALL_ROLE_TYPES:
        raise ValueError(
            f"role {key!r} has missing or unknown type {entry.get('type')!r} "
            f"(expected one of {', '.join(ROLE_TYPES)})"
        )
    return rtype


def may_close_room(role_name: str, *, accepted: bool = False) -> tuple[bool, str]:
    """Single answer to 'may this room close?' by role type (ORG-283133 S5 PR 1).

    - executive / manager: rest when idle (never closed automatically).
    - worker: closes only after acceptance.
    - service: plain program, no AI room.
    - human (ceo): a person, not a room.
    """
    rtype = role_type(role_name)
    if rtype == "executive":
        return False, "executive_rests_when_idle"
    if rtype == "manager":
        return False, "manager_rests_when_idle"
    if rtype == "worker":
        return (True, "worker_accepted") if accepted else (False, "worker_not_accepted")
    if rtype == "service":
        return False, "service_has_no_ai_room"
    return False, "human_not_a_room"


def safe_close_by_role(
    role_name: str,
    ph_sid: str,
    *,
    accepted: bool = False,
    **kwargs,
) -> dict:
    """Close a Paseo room only if `may_close_room()` allows it, reusing S3 `close_shadow_ph`."""
    allowed, reason = may_close_room(role_name, accepted=accepted)
    if not allowed:
        return {
            "closed": False,
            "verified": False,
            "refused_by_role_type": True,
            "role": (role_name or "").strip().lower(),
            "reason": reason,
            "ph_sid": ph_sid,
        }
    from tools import paseo_ph

    return paseo_ph.close_shadow_ph(ph_sid, **kwargs)


def count_sessions_by_type(rows: list[dict] | tuple[dict, ...]) -> dict[str, int]:
    """Count sessions/tasks separately by role type — workers NEVER merged with Project Heads."""
    counts = {
        "workers": 0,
        "project_heads": 0,
        "managers": 0,
        "executives": 0,
        "services": 0,
        "human": 0,
        "unknown": 0,
    }
    for row in rows or ():
        rname = str((row or {}).get("role") or "").strip().lower()
        if not rname:
            counts["unknown"] += 1
            continue
        if rname == PH_ROLE:
            counts["project_heads"] += 1
            counts["managers"] += 1
            continue
        try:
            rtype = role_type(rname)
        except ValueError:
            counts["unknown"] += 1
            continue
        if rtype == "worker":
            counts["workers"] += 1
        elif rtype == "manager":
            counts["managers"] += 1
        elif rtype == "executive":
            counts["executives"] += 1
        elif rtype == "service":
            counts["services"] += 1
        elif rtype == HUMAN_TYPE:
            counts["human"] += 1
        else:
            counts["unknown"] += 1
    return counts
