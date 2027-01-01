#!/usr/bin/env python3
"""Room lifecycle policy map builder, live switch, probe harness, and report (#186 Parts A & B).

Paseo 0.22.4 owns idle-runtime cleanup in `idle-runtime-cleanup/index.js` (zero tokens,
inside the daemon process), reading `<paseo_home>/room-lifecycle.json`.

Part B safety invariants (off by default):
  - Default OFF: when `<paseo_home>/hibernate-live.json` is missing, invalid, or has
    `enabled: false`, OR when `<paseo_home>/hibernate-off` exists, `build-policy` emits
    Paseo-as-shipped defaults: `rooms: {}`, `default_minutes: 60`, and `never` = COS only.
    Rooms with no policy or whose stage is not enabled yet are omitted from `rooms` (60m default).
  - Staged rollout follows `config/room-lifecycle.yaml` `hibernate_order`:
    `CtoTools`, `CtoDesk`, `project_head`, `cfo`, `cgo`, `cmo`, `cto` (plus optional
    `cawo` / `probe`). `coo` (COS) is NEVER allowed to hibernate.
  - Emergency kill switch: `switch off` writes `<paseo_home>/hibernate-off`, sets
    `enabled: false`, and atomically rebuilds `room-lifecycle.json` immediately.
  - Never uses `paseo agent send` for join/leave notices (zero-token Phase 2 UI spec:
    `docs/ops/hibernate-ui-notice-phase2.md`).
  - `probe`: tests a throwaway `probe` (or `Probe*`) room only (refuses real CXO/COS/PH
    rooms): waits for `closed`, sends one nonce letter, wakes the room, verifies same
    `agent_id`, same conversation/session id, letter read once, and measures
    `ram_freed_mb`, `wake_seconds`, and `tokens_per_wake` (None when unmeasurable, never 0).
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import roles as org_roles  # noqa: E402
from tools import paseo_ph  # noqa: E402

TH = timezone(timedelta(hours=7))
DEFAULT_CONFIG_PATH = ROOT / "config" / "room-lifecycle.yaml"
DEFAULT_MINUTES = 60
MIN_MINUTES = 5
MAX_MINUTES = 1440
DEFAULT_STALE_POLICY_MAX_AGE_S = 1800.0
DEFAULT_LIVE_STATE_FILE = "hibernate-live.json"
DEFAULT_KILL_SWITCH_FILE = "hibernate-off"
NEVER_ALLOW_STAGES = frozenset(org_roles.SINGLETON_ROLES) | {"cos"}
PROTECTED_ROLES_FROM_PROBE = frozenset(org_roles.c_level_roles()) | {"cos"}


def _non_cos_c_level_roles() -> tuple[str, ...]:
    return tuple(r for r in org_roles.c_level_roles() if r not in NEVER_ALLOW_STAGES)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SAFE_BOX_RE = re.compile(r"^[a-z][a-z0-9_]*-[A-Za-z0-9_-]{1,40}$")
_SAFE_BASENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_COLLECTED_MSG = "Collected idle agent runtime"
_POLICY_MSGS = (
    "Loaded room lifecycle policy",
    "Room lifecycle policy unavailable; using fallback",
)


def _default_state_dir(repo_root: Path = ROOT) -> Path:
    if repo_root.parent.name == "worktrees" and not (repo_root / "state" / "locks").is_dir():
        main_state = repo_root.parent.parent / "state"
        if main_state.is_dir():
            return main_state
    return paseo_ph.LOCKS_DIR.parent


def clamp_minutes(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(MIN_MINUTES, min(MAX_MINUTES, int(round(value))))


def load_lifecycle_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("room-lifecycle.yaml must be a mapping")
    if not isinstance(raw.get("roles"), dict) or not isinstance(raw.get("rooms"), dict):
        raise ValueError("room-lifecycle.yaml must define 'roles' and 'rooms' mappings")
    return raw


def resolve_policy(cfg: Mapping[str, Any], *, role: str, project: str = "") -> dict[str, Any] | None:
    proj = str(project or "").strip()
    rooms = cfg.get("rooms") or {}
    if proj and isinstance(rooms.get(proj), dict):
        return dict(rooms[proj])
    roles = cfg.get("roles") or {}
    rkey = str(role or "").strip().lower()
    if rkey and isinstance(roles.get(rkey), dict):
        return dict(roles[rkey])
    return None


def kill_switch_path(paseo_home: Path, cfg: Mapping[str, Any] | None = None) -> Path:
    raw = str((cfg or {}).get("kill_switch_file") or DEFAULT_KILL_SWITCH_FILE).strip()
    name = raw if _SAFE_BASENAME_RE.fullmatch(raw) else DEFAULT_KILL_SWITCH_FILE
    return Path(paseo_home) / name


def live_state_path(paseo_home: Path) -> Path:
    return Path(paseo_home) / DEFAULT_LIVE_STATE_FILE


def allowed_stages(cfg: Mapping[str, Any] | None = None) -> tuple[str, ...]:
    out: list[str] = []
    raw = (cfg or {}).get("hibernate_order")
    non_cos = _non_cos_c_level_roles()
    src = raw if isinstance(raw, list) else ["CtoTools", "CtoDesk", "project_head", *non_cos]
    for item in [*src, *non_cos, "probe"]:
        s = str(item or "").strip()
        if not s or s.lower() in NEVER_ALLOW_STAGES:
            continue
        if s not in out:
            out.append(s)
    return tuple(out)


def stage_for_room(*, role: str, project: str = "") -> str | None:
    r = str(role or "").strip().lower()
    p = str(project or "").strip()
    if r in NEVER_ALLOW_STAGES:
        return None
    if p in ("CtoTools", "CtoDesk"):
        return p
    if r == "probe" or (p.startswith("Probe") and r not in PROTECTED_ROLES_FROM_PROBE):
        return "probe"
    if r == "project_head":
        return "project_head"
    if r in _non_cos_c_level_roles():
        return r
    return None


def _read_saved_stages_best_effort(spath: Path, valid: set[str]) -> list[str]:
    if not spath.exists() or spath.is_symlink():
        return []
    try:
        raw = json.loads(spath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, dict) or raw.get("version") != 1:
        return []
    raw_stages = raw.get("enabled_stages")
    if not isinstance(raw_stages, list):
        return []
    stages: list[str] = []
    for item in raw_stages:
        s = str(item or "").strip()
        if s in valid and s.lower() not in NEVER_ALLOW_STAGES and s not in stages:
            stages.append(s)
    return stages


def read_live_state(paseo_home: Path, cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Fail-closed reader for kill switch and staged live hibernate state (default OFF).

    `saved_stages` preserves the configured stage list while `enabled` is False or the kill
    switch is active; `enabled_stages` holds only the currently active stages.
    """
    eff_home = Path(paseo_home)
    kpath = kill_switch_path(eff_home, cfg)
    spath = live_state_path(eff_home)
    valid = set(allowed_stages(cfg))
    saved_stages = _read_saved_stages_best_effort(spath, valid)
    if kpath.exists() or kpath.is_symlink():
        return {
            "kill_switch_active": True,
            "enabled": False,
            "saved_stages": saved_stages,
            "enabled_stages": [],
            "state_file": str(spath),
            "kill_switch_file": str(kpath),
            "reason": "kill_switch_active",
        }
    if not spath.exists():
        return {
            "kill_switch_active": False,
            "enabled": False,
            "saved_stages": [],
            "enabled_stages": [],
            "state_file": str(spath),
            "kill_switch_file": str(kpath),
            "reason": "state_file_missing_default_off",
        }
    if spath.is_symlink():
        return {
            "kill_switch_active": False,
            "enabled": False,
            "saved_stages": [],
            "enabled_stages": [],
            "state_file": str(spath),
            "kill_switch_file": str(kpath),
            "reason": "state_file_symlink_refused",
        }
    try:
        raw = json.loads(spath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {
            "kill_switch_active": False,
            "enabled": False,
            "saved_stages": [],
            "enabled_stages": [],
            "state_file": str(spath),
            "kill_switch_file": str(kpath),
            "reason": "state_file_unreadable",
        }
    if not isinstance(raw, dict) or raw.get("version") != 1:
        return {
            "kill_switch_active": False,
            "enabled": False,
            "saved_stages": [],
            "enabled_stages": [],
            "state_file": str(spath),
            "kill_switch_file": str(kpath),
            "reason": "state_file_invalid",
        }
    enabled = raw.get("enabled") is True
    return {
        "kill_switch_active": False,
        "enabled": enabled,
        "saved_stages": saved_stages,
        "enabled_stages": saved_stages if enabled else [],
        "state_file": str(spath),
        "kill_switch_file": str(kpath),
        "reason": "live" if enabled else "disabled",
    }


def write_live_state_atomic(
    paseo_home: Path,
    *,
    enabled: bool,
    enabled_stages: list[str],
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    valid = allowed_stages(cfg)
    cleaned: list[str] = []
    for item in enabled_stages:
        s = str(item or "").strip()
        if s.lower() in NEVER_ALLOW_STAGES:
            raise ValueError(f"refused: stage {s!r} (COS) stays always on")
        if s not in valid:
            raise ValueError(f"unknown stage {s!r}; allowed: {', '.join(valid)}")
        if s not in cleaned:
            cleaned.append(s)
    payload = {"version": 1, "enabled": bool(enabled), "enabled_stages": cleaned}
    out = live_state_path(paseo_home)
    write_policy_atomic(out, payload)
    return payload


def read_cos_agent_id(paseo_home: Path) -> str | None:
    coo_file = paseo_home / "org-coo.json"
    try:
        parsed = json.loads(coo_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    aid = parsed.get("agent") if isinstance(parsed, dict) else None
    if isinstance(aid, str) and aid.strip():
        return aid.strip()
    return None


def _read_project_label(locks_dir: Path, role: str, sid: str) -> str:
    if role != "project_head":
        return ""
    try:
        return (locks_dir / f"{role}-{sid}.project").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _read_lock_claims(locks_dir: Path) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not locks_dir.is_dir():
        return out
    for p in sorted(locks_dir.glob("*.paseo")):
        role, sep, sid = p.stem.rpartition("-")
        if not sep or not role or not sid:
            continue
        box = f"{role}-{sid}"
        if not _SAFE_BOX_RE.fullmatch(box):
            continue
        claim = paseo_ph.read_claim(sid, locks_dir, role) or ""
        out.append({
            "role": role,
            "sid": sid,
            "claim": claim,
            "project": _read_project_label(locks_dir, role, sid),
        })
    return out


class PaseoUnavailableError(RuntimeError):
    """Raised when Paseo agent listing fails or times out across retries."""


def _default_paseo_agents() -> list[dict[str, Any]]:
    rows = paseo_ph._retry_agent_ls(attempts=2, timeout=30)
    if not isinstance(rows, list):
        raise PaseoUnavailableError("paseo agent ls --json failed")
    return [item for item in rows if isinstance(item, dict) and item.get("id")]


def _valid_last_good_policy_age_s(
    path: Path,
    *,
    max_age_s: float = DEFAULT_STALE_POLICY_MAX_AGE_S,
    now: float | None = None,
) -> float | None:
    """Return file age in seconds if `path` is a valid non-symlink policy younger than `max_age_s`."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    age_s = (time.time() if now is None else now) - st.st_mtime
    if age_s >= max_age_s:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    if not isinstance(data.get("rooms"), dict) or not isinstance(data.get("never"), list):
        return None
    return max(0.0, age_s)


def _index_claims(
    claims: list[dict[str, str]],
    agents: list[dict[str, Any]],
) -> dict[str, dict[str, str]]:
    by_sid_label: dict[str, str] = {}
    for a in agents:
        aid = str(a.get("id") or "").strip()
        labels = a.get("labels") if isinstance(a.get("labels"), dict) else {}
        lsid = str(labels.get("org.sid") or "").strip()
        if aid and lsid:
            by_sid_label[lsid] = aid

    meta: dict[str, dict[str, str]] = {}
    for entry in claims:
        claim = entry.get("claim") or ""
        aid = ""
        if _UUID_RE.fullmatch(claim):
            aid = claim
        elif claim.startswith("label:"):
            aid = by_sid_label.get(claim.removeprefix("label:").strip(), "")
        if not aid:
            aid = by_sid_label.get(entry.get("sid") or "", "")
        if aid:
            meta[aid] = {
                "role": entry.get("role") or "",
                "sid": entry.get("sid") or "",
                "project": entry.get("project") or "",
            }
    return meta


def build_policy_bundle(
    *,
    config_path: Path = DEFAULT_CONFIG_PATH,
    paseo_home: Path | None = None,
    locks_dir: Path | None = None,
    agents_fn: Callable[[], list[dict[str, Any]]] | None = None,
    claims_fn: Callable[[Path], list[dict[str, str]]] | None = None,
    enforce_live_switch: bool = True,
    live_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    eff_home = Path(paseo_home) if paseo_home is not None else paseo_ph.home()
    eff_locks = Path(locks_dir) if locks_dir is not None else (_default_state_dir() / "locks")

    cfg: dict[str, Any] | None
    try:
        cfg = load_lifecycle_config(config_path)
    except (OSError, ValueError, yaml.YAMLError):
        cfg = None

    never: set[str] = set()
    cos_aid = read_cos_agent_id(eff_home)
    if cos_aid:
        never.add(cos_aid)

    state = dict(live_state) if live_state is not None else read_live_state(eff_home, cfg)
    if cfg is None:
        return {
            "policy": {
                "version": 1,
                "default_minutes": DEFAULT_MINUTES,
                "rooms": {},
                "never": sorted(never),
            },
            "state": state,
            "pending_by_stage": {},
            "active_by_stage": {},
        }

    agents = (agents_fn or _default_paseo_agents)()
    claims = (claims_fn or _read_lock_claims)(eff_locks)
    claim_meta = _index_claims(claims, agents)
    project_by_sid = {
        str(c.get("sid") or "").strip(): str(c.get("project") or "").strip()
        for c in claims
        if str(c.get("sid") or "").strip() and str(c.get("project") or "").strip()
    }
    role_by_sid = {
        str(c.get("sid") or "").strip(): str(c.get("role") or "").strip().lower()
        for c in claims
        if str(c.get("sid") or "").strip() and str(c.get("role") or "").strip()
    }

    live_active = (not enforce_live_switch) or (
        not state["kill_switch_active"] and state["enabled"] is True
    )
    enabled_stages = set(state.get("enabled_stages") or ())
    rooms_out: dict[str, dict[str, int]] = {}
    pending_by_stage: Counter[str] = Counter()
    active_by_stage: Counter[str] = Counter()

    for agent in agents:
        if agent.get("archivedAt"):
            continue
        aid = str(agent.get("id") or "").strip()
        if not aid:
            continue
        labels = agent.get("labels") if isinstance(agent.get("labels"), dict) else {}
        lsid = str(labels.get("org.sid") or "").strip()
        cm = claim_meta.get(aid, {})
        role = str(labels.get("org.role") or cm.get("role") or role_by_sid.get(lsid) or "").strip().lower()
        project = str(labels.get("org.project") or cm.get("project") or project_by_sid.get(lsid) or "").strip()
        if not project and role and lsid:
            project = _read_project_label(eff_locks, role, lsid)
        if role in NEVER_ALLOW_STAGES:
            never.add(aid)
            continue
        policy = resolve_policy(cfg, role=role, project=project)
        if policy is None:
            # No policy: leave Paseo default 60m behavior untouched (do not add to `never`).
            continue
        if policy.get("always_on") is True:
            never.add(aid)
            continue
        minutes = clamp_minutes(policy.get("idle_minutes"))
        if minutes is None:
            continue
        stage = stage_for_room(role=role, project=project)
        stage_allowed = (not enforce_live_switch) or (live_active and stage is not None and stage in enabled_stages)
        if stage_allowed:
            rooms_out[aid] = {"minutes": minutes}
            if stage:
                active_by_stage[stage] += 1
        elif stage:
            # OFF / stage not enabled yet: omit from `rooms` so Paseo keeps shipped 60m default.
            pending_by_stage[stage] += 1

    policy_map = {
        "version": 1,
        "default_minutes": DEFAULT_MINUTES,
        "rooms": dict(sorted(rooms_out.items())),
        "never": sorted(never),
    }
    return {
        "policy": policy_map,
        "state": state,
        "pending_by_stage": dict(sorted(pending_by_stage.items())),
        "active_by_stage": dict(sorted(active_by_stage.items())),
    }


def build_policy_map(
    *,
    config_path: Path = DEFAULT_CONFIG_PATH,
    paseo_home: Path | None = None,
    locks_dir: Path | None = None,
    agents_fn: Callable[[], list[dict[str, Any]]] | None = None,
    claims_fn: Callable[[Path], list[dict[str, str]]] | None = None,
    enforce_live_switch: bool = True,
    live_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return build_policy_bundle(
        config_path=config_path,
        paseo_home=paseo_home,
        locks_dir=locks_dir,
        agents_fn=agents_fn,
        claims_fn=claims_fn,
        enforce_live_switch=enforce_live_switch,
        live_state=live_state,
    )["policy"]


def write_policy_atomic(out_path: Path, payload: Mapping[str, Any]) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".room-lifecycle.", suffix=".tmp", dir=str(out_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, out_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return out_path


def refresh_policy_map_quiet(
    *,
    config_path: Path = DEFAULT_CONFIG_PATH,
    paseo_home: Path | None = None,
    locks_dir: Path | None = None,
    timeout_s: float = 2.0,
) -> bool:
    """Best-effort bounded refresh called when a room opens. Never raises or hangs launch()."""
    outcome: list[bool] = []

    def _run() -> None:
        try:
            eff_home = Path(paseo_home) if paseo_home is not None else paseo_ph.home()
            payload = build_policy_map(config_path=config_path, paseo_home=eff_home, locks_dir=locks_dir)
            write_policy_atomic(eff_home / "room-lifecycle.json", payload)
            outcome.append(True)
        except Exception:
            outcome.append(False)

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    worker.join(timeout=max(0.0, float(timeout_s)))
    return bool(outcome and outcome[0])


def _pid_tree_rss_mb(root_pid: int) -> float | None:
    """Read total VmRSS (MB) for `root_pid` and descendants from /proc (None if unreadable)."""
    if root_pid <= 0:
        return None
    seen: set[int] = set()
    stack = [int(root_pid)]
    total_kb = 0
    read_any = False
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        try:
            status_txt = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for line in status_txt.splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    total_kb += int(parts[1])
                    read_any = True
                break
        task_dir = Path(f"/proc/{pid}/task")
        if task_dir.is_dir():
            for child_file in task_dir.glob("*/children"):
                try:
                    for tok in child_file.read_text(encoding="utf-8", errors="ignore").split():
                        if tok.isdigit():
                            stack.append(int(tok))
                except OSError:
                    continue
    return round(total_kb / 1024.0, 2) if read_any else None


def _default_inspect_agent(aid: str) -> dict[str, Any] | None:
    r = paseo_ph._run("agent", "inspect", aid, "--json")
    if r is None or r.returncode != 0:
        return None
    parsed = paseo_ph._json(r.stdout)
    return parsed if isinstance(parsed, dict) else None


def _default_send_probe_letter(role: str, sid: str, nonce: str, inbox_root: Path) -> Path:
    from lib import mailbox
    return mailbox.send(
        role,
        sid,
        f"hibernate-probe nonce={nonce}",
        "probe",
        "probe000",
        root=inbox_root,
        subject=f"probe {nonce}",
        kind="message",
        prio="urgent",
    )


def _default_drain_count(role: str, sid: str, nonce: str, inbox_root: Path) -> int:
    read_dir = inbox_root / f"{role}-{sid}" / "read"
    if not read_dir.is_dir():
        return 0
    hits = 0
    for p in read_dir.glob("*.json"):
        if p.is_symlink():
            continue
        try:
            if f"nonce={nonce}" in p.read_text(encoding="utf-8", errors="ignore"):
                hits += 1
        except OSError:
            continue
    return hits


def run_hibernate_probe(
    *,
    probe_sid: str,
    probe_role: str = "probe",
    probe_project: str = "",
    locks_dir: Path | None = None,
    sleep_timeout_s: float = 900.0,
    wake_timeout_s: float = 120.0,
    poll_interval_s: float = 2.0,
    inspect_fn: Callable[[str], dict[str, Any] | None] | None = None,
    rss_mb_fn: Callable[[dict[str, Any]], float | None] | None = None,
    send_letter_fn: Callable[[str, str, str], Any] | None = None,
    wake_fn: Callable[[str, str, str], dict[str, Any] | None] | None = None,
    drain_count_fn: Callable[[str, str, str], int] | None = None,
    tokens_fn: Callable[[dict[str, Any]], int | None] | None = None,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run one throwaway probe cycle: sleep -> letter -> wake -> verify -> measure."""
    role = str(probe_role or "").strip().lower()
    proj = str(probe_project or "").strip()
    if role in PROTECTED_ROLES_FROM_PROBE:
        raise ValueError(f"refused: role {role!r} cannot be probed; use a throwaway probe room")
    if role != "probe" and not proj.startswith("Probe"):
        raise ValueError("refused: probe accepts only role='probe' or project starting with 'Probe'")

    eff_locks = Path(locks_dir) if locks_dir is not None else (_default_state_dir() / "locks")
    inbox_root = eff_locks.parent / "inbox"
    aid = paseo_ph.agent_id(probe_sid, eff_locks, role)
    if not aid:
        raise RuntimeError(f"probe agent not found for {role}-{probe_sid}")

    do_inspect = inspect_fn or _default_inspect_agent
    do_rss = rss_mb_fn or (lambda info: _pid_tree_rss_mb(int(info["Pid"])) if isinstance(info.get("Pid"), int) else None)
    do_send = send_letter_fn or (lambda r, s, n: _default_send_probe_letter(r, s, n, inbox_root))
    do_wake = wake_fn or (lambda s, text, r: paseo_ph.wake_detail(s, text, locks_dir=eff_locks, role=r))
    do_drain = drain_count_fn or (lambda r, s, n: _default_drain_count(r, s, n, inbox_root))
    do_tokens = tokens_fn or (lambda _info: None)

    before_info = do_inspect(aid) or {}
    before_sess = before_info.get("SessionId") or before_info.get("sessionId")
    ram_before = do_rss(before_info)
    tokens_before = do_tokens(before_info)

    # 1. Wait for Paseo's idle runtime cleanup to mark the probe `closed` (never archive/kill).
    slept = False
    after_sleep_info = before_info
    sleep_deadline = clock_fn() + max(0.0, float(sleep_timeout_s))
    while True:
        cur = do_inspect(aid) or {}
        st = str(cur.get("Status") or cur.get("status") or "").strip().lower()
        if st == "closed":
            slept = True
            after_sleep_info = cur
            break
        if clock_fn() >= sleep_deadline:
            break
        sleep_fn(max(0.01, float(poll_interval_s)))

    ram_after_sleep = do_rss(after_sleep_info) if slept else None
    ram_freed_mb = (
        round(ram_before - ram_after_sleep, 2)
        if (ram_before is not None and ram_after_sleep is not None)
        else None
    )

    if not slept:
        return {
            "verdict": "fail",
            "reasons": ["did_not_reach_closed"],
            "agent_id": aid,
            "slept": False,
            "woke": False,
            "same_agent_id": True,
            "same_conversation": None,
            "letter_read_once": False,
            "ram_before_mb": ram_before,
            "ram_after_sleep_mb": ram_after_sleep,
            "ram_freed_mb": ram_freed_mb,
            "wake_seconds": None,
            "tokens_per_wake": None,
        }

    # 2. Deliver one unique nonce letter into the probe mailbox and wake via normal queue nudge.
    nonce = secrets.token_hex(6)
    do_send(role, probe_sid, nonce)
    t_wake0 = clock_fn()
    wake_res = do_wake(probe_sid, "[New message from probe]", role) or {}

    woke = False
    wake_seconds: float | None = None
    after_wake_info: dict[str, Any] = {}
    drain_count = 0
    wake_deadline = t_wake0 + max(0.0, float(wake_timeout_s))
    while True:
        cur = do_inspect(aid) or {}
        st = str(cur.get("Status") or cur.get("status") or "").strip().lower()
        if st in ("running", "idle"):
            if not woke:
                woke = True
                wake_seconds = round(clock_fn() - t_wake0, 3)
            after_wake_info = cur
            drain_count = int(do_drain(role, probe_sid, nonce))
            if drain_count >= 1:
                break
        if clock_fn() >= wake_deadline:
            break
        sleep_fn(max(0.01, float(poll_interval_s)))

    after_aid = str(after_wake_info.get("Id") or after_wake_info.get("id") or aid)
    same_agent_id = (after_aid == aid)
    after_sess = after_wake_info.get("SessionId") or after_wake_info.get("sessionId")
    same_conversation: bool | None = (
        (str(before_sess) == str(after_sess))
        if (before_sess is not None and after_sess is not None)
        else None
    )
    letter_read_once = (drain_count == 1)
    tokens_after = do_tokens(after_wake_info) if woke else None
    tokens_per_wake = (
        int(tokens_after) - int(tokens_before)
        if (tokens_before is not None and tokens_after is not None)
        else None
    )

    reasons: list[str] = []
    if not wake_res.get("woke", False):
        reasons.append(f"wake_failed:{wake_res.get('error') or 'unknown'}")
    if not woke:
        reasons.append("did_not_wake")
    if not same_agent_id:
        reasons.append("agent_id_changed")
    if same_conversation is False:
        reasons.append("conversation_changed")
    if not letter_read_once:
        reasons.append(f"letter_read_count={drain_count}")

    return {
        "verdict": "pass" if not reasons else "fail",
        "reasons": reasons,
        "agent_id": aid,
        "slept": slept,
        "woke": woke,
        "reloaded": bool(wake_res.get("reloaded")),
        "same_agent_id": same_agent_id,
        "same_conversation": same_conversation,
        "letter_read_once": letter_read_once,
        "letter_read_count": drain_count,
        "ram_before_mb": ram_before,
        "ram_after_sleep_mb": ram_after_sleep,
        "ram_freed_mb": ram_freed_mb,
        "wake_seconds": wake_seconds,
        "tokens_per_wake": tokens_per_wake,
    }


def _daemon_log_files(paseo_home: Path) -> list[Path]:
    files: list[Path] = []
    if not paseo_home.is_dir():
        return files
    for p in sorted(paseo_home.iterdir()):
        if not p.is_file():
            continue
        if p.name == "daemon.log" or p.name.endswith("-daemon.log"):
            files.append(p)
    return files


def build_daemon_report(
    *,
    paseo_home: Path | None = None,
    since_hours: float = 24.0,
    now: float | None = None,
) -> dict[str, Any]:
    eff_home = Path(paseo_home) if paseo_home is not None else paseo_ph.home()
    eff_now = float(time.time() if now is None else now)
    cutoff_ms = (eff_now - float(since_hours) * 3600.0) * 1000.0
    cos_aid = read_cos_agent_id(eff_home)

    files = _daemon_log_files(eff_home)
    seen: set[tuple[Any, str, str]] = set()
    events: list[dict[str, Any]] = []
    by_agent: Counter[str] = Counter()
    by_provider: Counter[str] = Counter()
    by_hour_th: Counter[str] = Counter()
    cos_events: list[dict[str, Any]] = []
    last_policy_ts: float = -1.0
    last_policy_event: dict[str, Any] | None = None

    for fpath in files:
        try:
            lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            has_collected = _COLLECTED_MSG in line
            has_policy = any(pm in line for pm in _POLICY_MSGS)
            if not has_collected and not has_policy:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            ts_ms = rec.get("time")
            if not isinstance(ts_ms, (int, float)) or isinstance(ts_ms, bool):
                continue
            msg = rec.get("msg")
            if has_policy and msg in _POLICY_MSGS:
                if float(ts_ms) >= last_policy_ts:
                    last_policy_ts = float(ts_ms)
                    dt_p = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=TH)
                    last_policy_event = {
                        "time_th": dt_p.isoformat(timespec="seconds"),
                        "msg": msg,
                        "policy_path": rec.get("policyPath"),
                        "rooms": rec.get("rooms"),
                        "never": rec.get("never"),
                        "default_minutes": rec.get("defaultMinutes"),
                        "reason": rec.get("reason"),
                        "fallback": rec.get("fallback"),
                        "cos_fallback_count": rec.get("cosFallbackCount"),
                        "log_file": fpath.name,
                    }
                continue
            if not has_collected or msg != _COLLECTED_MSG:
                continue
            if float(ts_ms) < cutoff_ms:
                continue
            aid = str(rec.get("agentId") or "").strip()
            provider = str(rec.get("provider") or "unknown").strip()
            sess_id = str(rec.get("sessionId") or "").strip()
            key = (int(ts_ms), aid, sess_id)
            if key in seen:
                continue
            seen.add(key)
            dt_th = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=TH)
            ev = {
                "time_th": dt_th.isoformat(timespec="seconds"),
                "agent_id": aid,
                "provider": provider,
                "log_file": fpath.name,
            }
            events.append(ev)
            by_agent[aid] += 1
            by_provider[provider] += 1
            by_hour_th[dt_th.strftime("%Y-%m-%d %H:00")] += 1
            if cos_aid and aid == cos_aid:
                cos_events.append(ev)

    return {
        "schema_version": "room-lifecycle-report.v1",
        "mode": "read_only_daemon_log",
        "paseo_home": str(eff_home),
        "since_hours": float(since_hours),
        "log_files": [p.name for p in files],
        "cos_agent_id": cos_aid,
        "total_collected": len(events),
        "cos_collected_count": len(cos_events),
        "critical_cos_alert": bool(cos_events),
        "by_provider": dict(sorted(by_provider.items())),
        "by_agent": dict(by_agent.most_common()),
        "by_hour_th": dict(sorted(by_hour_th.items())),
        "last_policy_event": last_policy_event,
    }


def _print_report(rep: Mapping[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2), flush=True)
        return
    print(
        f"daemon_log_report since={rep['since_hours']:.1f}h files={len(rep['log_files'])} "
        f"total_collected={rep['total_collected']} cos_collected={rep['cos_collected_count']}",
        flush=True,
    )
    if rep["critical_cos_alert"]:
        print(f"CRITICAL: COS agent {rep['cos_agent_id']} was collected", flush=True)
    lp = rep.get("last_policy_event")
    if isinstance(lp, dict):
        if lp.get("msg") == "Loaded room lifecycle policy":
            print(
                f"  last_policy={lp['time_th']} LOADED path={lp.get('policy_path')} "
                f"rooms={lp.get('rooms')} never={lp.get('never')} default={lp.get('default_minutes')}m",
                flush=True,
            )
        else:
            print(
                f"  last_policy={lp['time_th']} FALLBACK path={lp.get('policy_path')} "
                f"reason={lp.get('reason')} fallback={lp.get('fallback')} cos_fallback={lp.get('cos_fallback_count')}",
                flush=True,
            )
    else:
        print("  last_policy=none", flush=True)
    for prov, cnt in rep["by_provider"].items():
        print(f"  provider={prov:<14} count={cnt}", flush=True)
    for aid, cnt in rep["by_agent"].items():
        tag = " (COS)" if rep.get("cos_agent_id") and aid == rep["cos_agent_id"] else ""
        print(f"  agent={aid}{tag} count={cnt}", flush=True)


def _rebuild_and_write(config_path: Path, eff_home: Path, state_dir: Path, out_path: Path | None = None) -> dict[str, Any]:
    target = (out_path or (eff_home / "room-lifecycle.json")).expanduser().resolve()
    bundle = build_policy_bundle(
        config_path=config_path,
        paseo_home=eff_home,
        locks_dir=state_dir.expanduser().resolve() / "locks",
    )
    write_policy_atomic(target, bundle["policy"])
    return {"out": str(target), **bundle}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Room lifecycle map builder, live switch, probe & report (#186 Parts A & B)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build-policy", help="Write <paseo_home>/room-lifecycle.json atomically (default off)")
    p_build.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    p_build.add_argument("--paseo-home", type=Path, default=None)
    p_build.add_argument("--state-dir", type=Path, default=_default_state_dir())
    p_build.add_argument("--out", type=Path, default=None)
    p_build.add_argument("--json", action="store_true")

    p_sw = sub.add_parser("switch", help="Control default-off live switch, kill switch, and rollout stages")
    p_sw.add_argument("action", choices=("status", "off", "on", "enable-stage", "disable-stage"))
    p_sw.add_argument("stage", nargs="?", default="")
    p_sw.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    p_sw.add_argument("--paseo-home", type=Path, default=None)
    p_sw.add_argument("--state-dir", type=Path, default=_default_state_dir())
    p_sw.add_argument("--clear-kill-switch", action="store_true")
    p_sw.add_argument("--json", action="store_true")

    p_probe = sub.add_parser("probe", help="Run sleep->letter->wake verification on a throwaway probe room")
    p_probe.add_argument("--probe-sid", required=True)
    p_probe.add_argument("--probe-role", default="probe")
    p_probe.add_argument("--probe-project", default="")
    p_probe.add_argument("--state-dir", type=Path, default=_default_state_dir())
    p_probe.add_argument("--sleep-timeout-s", type=float, default=900.0)
    p_probe.add_argument("--wake-timeout-s", type=float, default=120.0)
    p_probe.add_argument("--poll-interval-s", type=float, default=2.0)
    p_probe.add_argument("--json", action="store_true")

    p_rep = sub.add_parser("report", help="Read-only report of Collected idle agent runtime lines")
    p_rep.add_argument("--paseo-home", type=Path, default=None)
    p_rep.add_argument("--since-hours", type=float, default=24.0)
    p_rep.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "build-policy":
        eff_home = (args.paseo_home or paseo_ph.home()).expanduser().resolve()
        raw_target = (args.out or (eff_home / "room-lifecycle.json")).expanduser()
        try:
            res = _rebuild_and_write(args.config, eff_home, args.state_dir, args.out)
        except PaseoUnavailableError as exc:
            age_s = _valid_last_good_policy_age_s(raw_target)
            if age_s is not None:
                print(
                    f"WARN: {exc}; keeping last known good {raw_target} (age={int(age_s)}s < {int(DEFAULT_STALE_POLICY_MAX_AGE_S)}s)",
                    file=sys.stderr,
                    flush=True,
                )
                return 0
            print(f"ERROR: {exc}; no valid fresh {raw_target} available", file=sys.stderr, flush=True)
            return 1
        if args.json:
            print(json.dumps({"out": res["out"], "state": res["state"], "pending_by_stage": res["pending_by_stage"], "active_by_stage": res["active_by_stage"], **res["policy"]}, ensure_ascii=False, indent=2))
        else:
            st = res["state"]
            print(
                f"wrote {res['out']} enabled={st['enabled']} kill_switch={st['kill_switch_active']} "
                f"stages={st['enabled_stages']} rooms={len(res['policy']['rooms'])} "
                f"never={len(res['policy']['never'])} default_minutes={res['policy']['default_minutes']}"
            )
        return 0

    if args.cmd == "switch":
        eff_home = (args.paseo_home or paseo_ph.home()).expanduser().resolve()
        cfg = load_lifecycle_config(args.config)
        st = read_live_state(eff_home, cfg)
        kpath = kill_switch_path(eff_home, cfg)
        try:
            if args.action == "status":
                print(json.dumps(st, ensure_ascii=False, indent=2))
                return 0
            if args.action == "off":
                eff_home.mkdir(parents=True, exist_ok=True)
                kpath.write_text("hibernate-off\n", encoding="utf-8")
                write_live_state_atomic(eff_home, enabled=False, enabled_stages=st["saved_stages"], cfg=cfg)
            elif args.action == "on":
                if st["kill_switch_active"] and not args.clear_kill_switch:
                    raise ValueError("kill switch file exists; pass --clear-kill-switch to turn hibernate on")
                if args.clear_kill_switch and kpath.exists():
                    kpath.unlink()
                write_live_state_atomic(eff_home, enabled=True, enabled_stages=st["saved_stages"], cfg=cfg)
            elif args.action == "enable-stage":
                if not args.stage:
                    raise ValueError("stage is required for enable-stage")
                if st["kill_switch_active"]:
                    raise ValueError("kill switch file exists; clear it before enabling a stage")
                stages = [*st["saved_stages"], args.stage]
                write_live_state_atomic(eff_home, enabled=st["enabled"], enabled_stages=stages, cfg=cfg)
            elif args.action == "disable-stage":
                if not args.stage:
                    raise ValueError("stage is required for disable-stage")
                stages = [s for s in st["saved_stages"] if s != args.stage]
                write_live_state_atomic(eff_home, enabled=st["enabled"], enabled_stages=stages, cfg=cfg)
            res = _rebuild_and_write(args.config, eff_home, args.state_dir)
            print(json.dumps({"state": res["state"], "rooms": len(res["policy"]["rooms"]), "never": len(res["policy"]["never"])}, ensure_ascii=False, indent=2))
            return 0
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2

    if args.cmd == "probe":
        try:
            rep = run_hibernate_probe(
                probe_sid=args.probe_sid,
                probe_role=args.probe_role,
                probe_project=args.probe_project,
                locks_dir=args.state_dir.expanduser().resolve() / "locks",
                sleep_timeout_s=args.sleep_timeout_s,
                wake_timeout_s=args.wake_timeout_s,
                poll_interval_s=args.poll_interval_s,
            )
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["verdict"] == "pass" else 1

    rep = build_daemon_report(paseo_home=args.paseo_home, since_hours=args.since_hours)
    _print_report(rep, as_json=args.json)
    return 1 if rep["critical_cos_alert"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
