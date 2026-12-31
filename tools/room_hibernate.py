#!/usr/bin/env python3
"""Room lifecycle policy map builder and read-only daemon-log reporter (#186 Part A).

Replaces the external closer: Paseo 0.22.4 already owns idle-runtime cleanup in
`idle-runtime-cleanup/index.js` (zero tokens, inside the daemon process).

This tool provides two non-destructive commands:
  - `build-policy`: reads `config/room-lifecycle.yaml`, Paseo room labels
    (`org.role`, `org.sid`, `org.project`), `state/locks/*.paseo`, and
    `<paseo_home>/org-coo.json` (`agent`), then atomically writes
    `<paseo_home>/room-lifecycle.json`:
        {"version": 1, "default_minutes": 60, "rooms": {"<aid>": {"minutes": 15}}, "never": ["<cos>"]}
  - `report`: read-only summary of `"Collected idle agent runtime"` lines across
    `<paseo_home>/daemon.log` and rotated `*-daemon.log` files (zero chat text).

Never sleeps, wakes, sends, reloads, archives, or kills any room or process.
Unread letters do NOT keep a room awake (hub mailbox is durable; Paseo's own
`isProtected` pending-message check stays untouched in `bootstrap.js`).
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import paseo_ph  # noqa: E402

TH = timezone(timedelta(hours=7))
DEFAULT_CONFIG_PATH = ROOT / "config" / "room-lifecycle.yaml"
DEFAULT_MINUTES = 60
MIN_MINUTES = 5
MAX_MINUTES = 1440
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SAFE_BOX_RE = re.compile(r"^[a-z][a-z0-9_]*-[A-Za-z0-9_-]{1,40}$")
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


def _default_paseo_agents() -> list[dict[str, Any]]:
    r = paseo_ph._run("agent", "ls", "--json")
    rows = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    if not isinstance(rows, list):
        raise RuntimeError("paseo agent ls --json failed")
    return [item for item in rows if isinstance(item, dict) and item.get("id")]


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


def build_policy_map(
    *,
    config_path: Path = DEFAULT_CONFIG_PATH,
    paseo_home: Path | None = None,
    locks_dir: Path | None = None,
    agents_fn: Callable[[], list[dict[str, Any]]] | None = None,
    claims_fn: Callable[[Path], list[dict[str, str]]] | None = None,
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

    if cfg is None:
        return {
            "version": 1,
            "default_minutes": DEFAULT_MINUTES,
            "rooms": {},
            "never": sorted(never),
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

    rooms_out: dict[str, dict[str, int]] = {}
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
        if role == "coo":
            never.add(aid)
            continue
        policy = resolve_policy(cfg, role=role, project=project)
        if policy is None:
            continue
        if policy.get("always_on") is True:
            never.add(aid)
            continue
        minutes = clamp_minutes(policy.get("idle_minutes"))
        if minutes is not None:
            rooms_out[aid] = {"minutes": minutes}

    return {
        "version": 1,
        "default_minutes": DEFAULT_MINUTES,
        "rooms": dict(sorted(rooms_out.items())),
        "never": sorted(never),
    }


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Room lifecycle map builder & daemon-log report (#186 Part A)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build-policy", help="Write <paseo_home>/room-lifecycle.json atomically")
    p_build.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    p_build.add_argument("--paseo-home", type=Path, default=None)
    p_build.add_argument("--state-dir", type=Path, default=_default_state_dir())
    p_build.add_argument("--out", type=Path, default=None)
    p_build.add_argument("--json", action="store_true")

    p_rep = sub.add_parser("report", help="Read-only report of Collected idle agent runtime lines")
    p_rep.add_argument("--paseo-home", type=Path, default=None)
    p_rep.add_argument("--since-hours", type=float, default=24.0)
    p_rep.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "build-policy":
        eff_home = (args.paseo_home or paseo_ph.home()).expanduser().resolve()
        out_path = (args.out or (eff_home / "room-lifecycle.json")).expanduser().resolve()
        payload = build_policy_map(
            config_path=args.config,
            paseo_home=eff_home,
            locks_dir=args.state_dir.expanduser().resolve() / "locks",
        )
        write_policy_atomic(out_path, payload)
        if args.json:
            print(json.dumps({"out": str(out_path), **payload}, ensure_ascii=False, indent=2))
        else:
            print(
                f"wrote {out_path} rooms={len(payload['rooms'])} never={len(payload['never'])} "
                f"default_minutes={payload['default_minutes']}"
            )
        return 0

    rep = build_daemon_report(paseo_home=args.paseo_home, since_hours=args.since_hours)
    _print_report(rep, as_json=args.json)
    return 1 if rep["critical_cos_alert"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
