#!/usr/bin/env python3
"""Zero-model health check for org systemd units + locked/unit-referenced worktree guards.

Detects:
  1. Missing absolute paths in ExecStart / WorkingDirectory of org systemd units (and drop-ins).
     - Skips Infisical CLI folder flags (`--path /gmail-broker`, `-p /gate`, `--path=/org-join`, ...).
     - For docker/podman units, checks ONLY the docker binary, `--env-file` host paths, and host-side
       bind-mount sources (`-v /host:/ctr`, `--volume`, `--mount type=bind,source=/host,...`).
  2. Org systemd units currently in state `failed`.
     - Units exiting with code 5 whose journal says `LIVE_APPROVED` ... `is missing` (e.g.
       `org-mpk-dm`, `org-mpk-comment-delta`) are reported under `waiting_units`, NOT `findings`.
  3. Enabled org timers waiting with no next trigger (`infinity`/`n/a`/empty) while their target
     service is not currently running/activating. Checks twice (`recheck_delay_s`) to avoid transient
     false alarms while a job runs (e.g. `run-watch-driver`, `node-probe`).

Silent at 0 findings. Sends ONE blocker letter per run containing ALL new findings, clearing
resolved findings so a future regression alerts again.

CLI:
    python -m tools.systemd_health check [--unit-dir /etc/systemd/system] [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_UNIT_DIR = Path("/etc/systemd/system")
DEFAULT_DEPLOY_DIR = ROOT / "deploy" / "systemd"
DEFAULT_STATE_PATH = ROOT / "state" / "systemd-health-alerts.json"

ORG_UNIT_PREFIXES = ("org-", "mooniex-", "sompong-", "spend-guard", "tool-value")
UNIT_SUFFIXES = (".service", ".timer", ".path", ".socket")
_SKIP_PATH_PREFIXES = ("/proc/", "/dev/", "/sys/", "/run/")
_PATH_TOKEN_RE = re.compile(r"^/[A-Za-z0-9_./@-]+$")
_BOUNDARY_CHARS = frozenset(("/", " ", "\t", "\r", "\n", '"', "'", ":", "=", ";"))
_DOCKER_BINS = frozenset(("docker", "docker.io", "podman"))
_INFISICAL_BINS = frozenset(("infisical", "infisical_setup.py"))
_WRAPPER_FLAGS_WITH_VALUE = frozenset((
    "-u", "--user", "-g", "--group", "-C", "--chdir", "--reuid", "--regid",
    "--bounding-set", "--inh-caps", "--ambient-caps", "-w", "--wait",
    "--path", "-p", "--as", "--env", "--project", "--secret-path",
    "-k", "--kill-after", "-s", "--signal", "-n", "--adjustment", "-c",
))
_NO_NEXT_VALUES = frozenset(("", "infinity", "n/a", "-", "0", "none"))
DEFAULT_RECHECK_DELAY_S = 2.0


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _known_deploy_units(deploy_dir: Path = DEFAULT_DEPLOY_DIR) -> set[str]:
    if not deploy_dir.is_dir():
        return set()
    return {p.name for p in deploy_dir.iterdir() if p.is_file() and p.name.endswith(UNIT_SUFFIXES)}


def is_org_unit(name: str, text: str = "", known_names: set[str] | None = None) -> bool:
    """Return True if unit belongs to MoonieX org."""
    clean = str(name or "").strip()
    if not clean:
        return False
    if known_names and clean in known_names:
        return True
    if clean.startswith(ORG_UNIT_PREFIXES):
        return True
    if "/opt/MoonieXHQ" in (text or ""):
        return True
    return False


def _unfold_unit_lines(text: str) -> list[str]:
    lines: list[str] = []
    buf = ""
    for raw in (text or "").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", ";")):
            if buf:
                lines.append(buf)
                buf = ""
            continue
        if stripped.endswith("\\"):
            buf += stripped[:-1].rstrip() + " "
        else:
            lines.append((buf + stripped).strip())
            buf = ""
    if buf:
        lines.append(buf.strip())
    return lines


def _should_check_abs_path(candidate: str) -> bool:
    if not candidate.startswith("/") or candidate in ("/", "//"):
        return False
    if "://" in candidate or any(ch in candidate for ch in ("%", "*", "?", "$")):
        return False
    if any(candidate.startswith(pref) for pref in _SKIP_PATH_PREFIXES):
        return False
    return bool(_PATH_TOKEN_RE.fullmatch(candidate))


def _add_path(out: list[str], candidate: str) -> None:
    if _should_check_abs_path(candidate) and candidate not in out:
        out.append(candidate)


def _extract_docker_mount_host_path(spec: str) -> str | None:
    """Return host path from `--volume` / `-v` spec (ignores named volumes and container targets)."""
    if not spec or not spec.startswith("/"):
        return None
    host_side = spec.split(":", 1)[0].strip()
    return host_side if host_side.startswith("/") else None


def _extract_docker_mount_opt_source(spec: str) -> str | None:
    """Return host source from `--mount` spec when type is bind (or omitted with abs src)."""
    fields: dict[str, str] = {}
    for part in spec.split(","):
        if "=" in part:
            k, _, v = part.partition("=")
            fields[k.strip().lower()] = v.strip()
    mtype = fields.get("type", "volume").lower()
    src = fields.get("source") or fields.get("src") or ""
    if mtype == "bind" and src.startswith("/"):
        return src
    return None


def _extract_docker_paths(tokens: list[str], docker_idx: int) -> list[str]:
    """For a docker/podman command, check only the docker binary, --env-file, and host mount sources."""
    out: list[str] = []
    _add_path(out, tokens[docker_idx])
    i = docker_idx + 1
    n = len(tokens)
    seen_subcmd = False
    while i < n:
        tok = tokens[i]
        if not seen_subcmd:
            if tok in ("-H", "--host", "--config", "--context", "-l", "--log-level"):
                if tok == "--config" and i + 1 < n:
                    _add_path(out, tokens[i + 1])
                i += 2
                continue
            if tok.startswith("--config="):
                _add_path(out, tok.split("=", 1)[1])
                i += 1
                continue
            if tok.startswith("-"):
                i += 1
                continue
            seen_subcmd = True
            if tok not in ("run", "create"):
                # Non-run subcommands (e.g. start/restart/exec) carry container names/paths, not host paths.
                break
            i += 1
            continue
        # Inside `docker run` / `docker create` flags (stop at the first positional = image name).
        if tok == "--":
            break
        if tok in ("-v", "--volume") and i + 1 < n:
            if hp := _extract_docker_mount_host_path(tokens[i + 1]):
                _add_path(out, hp)
            i += 2
            continue
        if tok.startswith("--volume="):
            if hp := _extract_docker_mount_host_path(tok.split("=", 1)[1]):
                _add_path(out, hp)
            i += 1
            continue
        if tok.startswith("-v/") and ":" in tok:
            if hp := _extract_docker_mount_host_path(tok[2:]):
                _add_path(out, hp)
            i += 1
            continue
        if tok == "--mount" and i + 1 < n:
            if hp := _extract_docker_mount_opt_source(tokens[i + 1]):
                _add_path(out, hp)
            i += 2
            continue
        if tok.startswith("--mount="):
            if hp := _extract_docker_mount_opt_source(tok.split("=", 1)[1]):
                _add_path(out, hp)
            i += 1
            continue
        if tok == "--env-file" and i + 1 < n:
            _add_path(out, tokens[i + 1])
            i += 2
            continue
        if tok.startswith("--env-file="):
            _add_path(out, tok.split("=", 1)[1])
            i += 1
            continue
        if tok.startswith("-"):
            # Skip value-taking docker run flags so container paths (e.g. -w /app) are never checked on the host.
            if "=" not in tok and tok in (
                "-w", "--workdir", "-e", "--env", "-p", "--publish", "--name", "--network", "--net",
                "-u", "--user", "--entrypoint", "--memory", "-m", "--cpus", "--shm-size", "--restart",
                "--log-driver", "--log-opt", "--label", "-l", "--add-host", "--dns", "--hostname",
                "-h", "--volumes-from", "--pid", "--ipc", "--security-opt", "--cap-add", "--cap-drop",
                "--device", "--tmpfs", "--ulimit", "--health-cmd", "--health-interval",
            ):
                i += 2
            else:
                i += 1
            continue
        # First non-flag token is the image name; everything after runs inside the container.
        break
    return out


def _extract_exec_paths(exec_val: str) -> list[str]:
    val = exec_val.strip()
    while val and val[0] in "-@+!:":
        val = val[1:].lstrip()
    if not val:
        return []
    try:
        tokens = shlex.split(val, comments=False)
    except ValueError:
        tokens = val.split()
    out: list[str] = []
    i = 0
    n = len(tokens)
    in_infisical = False
    while i < n:
        tok = tokens[i]
        base = os.path.basename(tok)
        if base in _DOCKER_BINS:
            for p in _extract_docker_paths(tokens, i):
                if p not in out:
                    out.append(p)
            break
        if base in _INFISICAL_BINS:
            in_infisical = True
            _add_path(out, tok)
            i += 1
            continue
        if in_infisical:
            if tok == "--":
                in_infisical = False
                i += 1
                continue
            if tok in ("--path", "-p", "--secret-path"):
                # Infisical folder path (e.g. /gmail-broker, /drive-share, /gate, /org-join, /node-token).
                i += 2
                continue
            if tok.startswith(("--path=", "--secret-path=")):
                i += 1
                continue
            if tok in _WRAPPER_FLAGS_WITH_VALUE:
                i += 2
                continue
            if "=" in tok and tok.startswith("-"):
                i += 1
                continue
            _add_path(out, tok)
            i += 1
            continue
        if tok == "--path" or tok == "-p" or tok == "--secret-path":
            if i + 1 < n and any(os.path.basename(prev) in _INFISICAL_BINS for prev in tokens[:i]):
                i += 2
                continue
        if tok.startswith(("--path=", "--secret-path=")):
            i += 1
            continue
        cand = tok
        if "=" in tok and tok.startswith("-"):
            _, _, rhs = tok.partition("=")
            if rhs.startswith("/"):
                cand = rhs
            else:
                i += 1
                continue
        _add_path(out, cand)
        i += 1
    return out


def parse_unit_paths(unit_texts: list[str]) -> list[str]:
    """Return deduplicated host absolute paths referenced by effective WorkingDirectory / ExecStart."""
    workdir: str | None = None
    exec_starts: list[str] = []
    for text in unit_texts:
        section = ""
        for line in _unfold_unit_lines(text):
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip()
                continue
            if section != "Service" or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip()
            if key == "WorkingDirectory":
                if not val or val.startswith("-"):
                    workdir = None
                else:
                    workdir = val
            elif key == "ExecStart":
                if not val:
                    exec_starts.clear()
                else:
                    exec_starts.append(val)
    paths: list[str] = []
    if workdir and _should_check_abs_path(workdir):
        paths.append(workdir)
    for ex in exec_starts:
        for p in _extract_exec_paths(ex):
            if p not in paths:
                paths.append(p)
    return paths


def _collect_org_units(unit_dir: Path, deploy_dir: Path = DEFAULT_DEPLOY_DIR) -> dict[str, list[str]]:
    known = _known_deploy_units(deploy_dir)
    units: dict[str, list[str]] = {}
    if not unit_dir.is_dir():
        return units
    for entry in sorted(unit_dir.iterdir()):
        if not entry.name.endswith(UNIT_SUFFIXES):
            continue
        if not (entry.is_file() or entry.is_symlink()):
            continue
        try:
            text = entry.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        texts = [text]
        dropin_dir = unit_dir / f"{entry.name}.d"
        if dropin_dir.is_dir():
            for conf in sorted(dropin_dir.glob("*.conf")):
                try:
                    texts.append(conf.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
        if is_org_unit(entry.name, "\n".join(texts), known):
            units[entry.name] = texts
    return units


def _is_waiting_live_approved(unit_name: str, *, runner: Callable[..., Any]) -> bool:
    """Return True when a failed unit exited 5 specifically because LIVE_APPROVED is missing."""
    try:
        sp = runner(
            ["systemctl", "show", "-p", "ExecMainStatus", "--value", unit_name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if int(getattr(sp, "returncode", 1)) != 0:
        return False
    if str(getattr(sp, "stdout", "") or "").strip() != "5":
        return False
    try:
        jp = runner(
            ["journalctl", "-u", unit_name, "-n", "15", "--no-pager", "-o", "cat"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if int(getattr(jp, "returncode", 1)) != 0:
        return False
    jtext = str(getattr(jp, "stdout", "") or "")
    return "LIVE_APPROVED" in jtext and "is missing" in jtext


def _failed_org_units(
    org_unit_names: set[str],
    known_names: set[str],
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[list[str], list[str], str]:
    try:
        cp = runner(
            ["systemctl", "list-units", "--state=failed", "--plain", "--no-legend", "--no-pager"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        return [], [], "systemctl_not_found"
    except subprocess.TimeoutExpired:
        return [], [], "systemctl_timeout"
    except OSError as exc:
        return [], [], f"systemctl_error:{type(exc).__name__}"
    if int(getattr(cp, "returncode", 1)) != 0:
        return [], [], f"systemctl_rc_{cp.returncode}"
    failed: list[str] = []
    waiting: list[str] = []
    seen: set[str] = set()
    for raw in str(getattr(cp, "stdout", "") or "").splitlines():
        parts = raw.strip().split()
        if not parts:
            continue
        name = parts[0]
        if name in seen:
            continue
        if name in org_unit_names or is_org_unit(name, "", known_names):
            seen.add(name)
            if _is_waiting_live_approved(name, runner=runner):
                waiting.append(name)
            else:
                failed.append(name)
    return sorted(failed), sorted(waiting), ""


def _parse_systemctl_show_blocks(stdout: str) -> dict[str, dict[str, str]]:
    """Parse `systemctl show` output separated by blank lines into `{Id: {key: val}}`."""
    out: dict[str, dict[str, str]] = {}
    cur: dict[str, str] = {}
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line:
            if cur.get("Id"):
                out[cur["Id"]] = cur
            cur = {}
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            cur[k.strip()] = v.strip()
    if cur.get("Id"):
        out[cur["Id"]] = cur
    return out


def _timer_has_no_next_run(props: dict[str, str]) -> bool:
    rt = str(props.get("NextElapseUSecRealtime", "") or "").strip().lower()
    mono = str(props.get("NextElapseUSecMonotonic", "") or "").strip().lower()
    return rt in _NO_NEXT_VALUES and mono in _NO_NEXT_VALUES


def _query_unit_props(
    unit_names: list[str],
    properties: tuple[str, ...],
    *,
    runner: Callable[..., Any],
) -> tuple[dict[str, dict[str, str]], str]:
    if not unit_names:
        return {}, ""
    cmd = ["systemctl", "show", "--no-pager"]
    for p in properties:
        cmd.extend(["-p", p])
    cmd.extend(sorted(set(unit_names)))
    try:
        cp = runner(cmd, capture_output=True, text=True, timeout=10, check=False)
    except FileNotFoundError:
        return {}, "systemctl_not_found"
    except subprocess.TimeoutExpired:
        return {}, "systemctl_timeout"
    except OSError as exc:
        return {}, f"systemctl_error:{type(exc).__name__}"
    if int(getattr(cp, "returncode", 1)) != 0:
        return {}, f"systemctl_rc_{cp.returncode}"
    return _parse_systemctl_show_blocks(str(getattr(cp, "stdout", "") or "")), ""


def _find_stuck_timer_candidates(
    timer_names: list[str],
    *,
    runner: Callable[..., Any],
) -> tuple[list[tuple[str, str]], str]:
    if not timer_names:
        return [], ""
    timer_props, err = _query_unit_props(
        timer_names,
        ("Id", "UnitFileState", "ActiveState", "SubState", "NextElapseUSecRealtime", "NextElapseUSecMonotonic", "Triggers"),
        runner=runner,
    )
    if err:
        return [], err
    waiting_no_next: list[tuple[str, str]] = []
    for name in sorted(timer_names):
        p = timer_props.get(name)
        if not p:
            continue
        if p.get("UnitFileState") not in ("enabled", "enabled-runtime"):
            continue
        if p.get("ActiveState") != "active" or p.get("SubState") != "waiting":
            continue
        if not _timer_has_no_next_run(p):
            continue
        target = (p.get("Triggers") or "").split()[0] if p.get("Triggers") else f"{name[:-6]}.service"
        waiting_no_next.append((name, target))
    if not waiting_no_next:
        return [], ""
    targets = [t for _, t in waiting_no_next if t]
    svc_props, svc_err = _query_unit_props(targets, ("Id", "ActiveState"), runner=runner)
    if svc_err:
        return [], svc_err
    stuck: list[tuple[str, str]] = []
    for tname, sname in waiting_no_next:
        sstate = str((svc_props.get(sname) or {}).get("ActiveState", "") or "").lower()
        # A timer shows infinity while its own service is running/activating (e.g. run-watch-driver, node-probe).
        if sstate in ("active", "activating", "reloading"):
            continue
        stuck.append((tname, sname))
    return stuck, ""


def check_stuck_timers(
    timer_names: list[str],
    *,
    runner: Callable[..., Any] = subprocess.run,
    recheck_delay_s: float = DEFAULT_RECHECK_DELAY_S,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[list[dict[str, str]], str]:
    """Return enabled org timers stuck waiting with no next run on TWO reads."""
    first, err = _find_stuck_timer_candidates(timer_names, runner=runner)
    if err or not first:
        return [], err
    if recheck_delay_s > 0:
        sleep_fn(recheck_delay_s)
    second, err2 = _find_stuck_timer_candidates([t for t, _ in first], runner=runner)
    if err2:
        return [], err2
    still_stuck = dict(second)
    findings: list[dict[str, str]] = []
    for tname, sname in first:
        if tname in still_stuck:
            findings.append({
                "key": f"stuck_timer:{tname}",
                "unit": tname,
                "kind": "stuck_timer",
                "path": still_stuck[tname] or sname,
            })
    return findings, ""


def check_systemd_health(
    *,
    unit_dir: Path = DEFAULT_UNIT_DIR,
    deploy_dir: Path = DEFAULT_DEPLOY_DIR,
    runner: Callable[..., Any] = subprocess.run,
    path_exists: Callable[[str], bool] = os.path.exists,
    check_failed: bool = True,
    check_timers: bool = True,
    recheck_delay_s: float = DEFAULT_RECHECK_DELAY_S,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Return missing-path, failed-unit, and stuck-timer findings across org systemd units."""
    known = _known_deploy_units(deploy_dir)
    units = _collect_org_units(unit_dir, deploy_dir=deploy_dir)
    findings: list[dict[str, str]] = []
    waiting_units: list[str] = []
    for unit_name, texts in sorted(units.items()):
        for p in parse_unit_paths(texts):
            if not path_exists(p):
                findings.append({
                    "key": f"missing_path:{unit_name}:{p}",
                    "unit": unit_name,
                    "kind": "missing_path",
                    "path": p,
                })
    systemctl_error = ""
    if check_failed:
        failed, waiting_units, systemctl_error = _failed_org_units(set(units.keys()), known, runner=runner)
        for unit_name in failed:
            findings.append({
                "key": f"failed_unit:{unit_name}",
                "unit": unit_name,
                "kind": "failed_unit",
                "path": "",
            })
    if check_timers:
        timer_names = [name for name in sorted(units.keys()) if name.endswith(".timer")]
        stuck_findings, timer_err = check_stuck_timers(
            timer_names,
            runner=runner,
            recheck_delay_s=recheck_delay_s,
            sleep_fn=sleep_fn,
        )
        findings.extend(stuck_findings)
        if timer_err and not systemctl_error:
            systemctl_error = timer_err
    return {
        "ok": len(findings) == 0,
        "checked_units": len(units),
        "findings": findings,
        "waiting_units": waiting_units,
        "systemctl_error": systemctl_error,
    }


def _load_state(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        active = raw.get("active_keys") if isinstance(raw, dict) else None
        if isinstance(active, dict):
            return {str(k): str(v) for k, v in active.items()}
    except (OSError, ValueError):
        pass
    return {}


def _save_state(path: Path, active_keys: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"active_keys": dict(sorted(active_keys.items()))}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _default_send_cto(subject: str, body: str) -> bool:
    from lib import mailbox
    from tools import agent_transport, mail_wake

    active_file = ROOT / "state" / "locks" / "cto-active"
    if not active_file.is_file():
        return False
    sid = active_file.read_text(encoding="utf-8", errors="ignore").strip()
    if not sid:
        return False
    mailbox.send("cto", sid, body, "system", "systemd-health", kind="blocker", subject=subject)
    woke = agent_transport.paseo_wake("cto", sid, "SYSTEMD-HEALTH", "systemd_health")
    if woke is None:
        try:
            mail_wake.wake(f"cto-{sid}", "SYSTEMD-HEALTH")
        except Exception:
            pass
    return True


def _format_finding_line(f: dict[str, str]) -> str:
    kind = f["kind"]
    unit = f["unit"]
    path = f.get("path", "")
    if kind == "missing_path":
        return f"- [missing_path] {unit}: missing {path} (restore path or fix unit)"
    if kind == "stuck_timer":
        return f"- [stuck_timer] {unit}: enabled+waiting with no next run (target {path} not running on two checks)"
    return f"- [failed_unit] {unit}: state failed (check systemctl status {unit} and journalctl -u {unit} -n 30)"


def notify_findings(
    findings: list[dict[str, str]],
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    sender_fn: Callable[[str, str], bool] | None = None,
    dry_run: bool = False,
) -> list[dict[str, str]]:
    """Send ONE blocker letter per run bundling all NEW findings; clear resolved findings."""
    active = _load_state(state_path)
    current_keys = {f["key"] for f in findings}
    next_active = {k: v for k, v in active.items() if k in current_keys}
    new_findings = [f for f in findings if f["key"] not in active]
    if not new_findings:
        if not dry_run and next_active != active:
            _save_state(state_path, next_active)
        return []
    if len(new_findings) == 1:
        f0 = new_findings[0]
        if f0["kind"] == "missing_path":
            subj = f"systemd missing path: {f0['unit']}"
        elif f0["kind"] == "stuck_timer":
            subj = f"systemd stuck timer: {f0['unit']}"
        else:
            subj = f"systemd unit failed: {f0['unit']}"
    else:
        subj = f"systemd health: {len(new_findings)} new findings"
    body = "Org systemd health check found new issue(s):\n" + "\n".join(_format_finding_line(f) for f in new_findings)
    if dry_run:
        return new_findings
    sender = sender_fn or _default_send_cto
    ok = False
    try:
        ok = bool(sender(subj, body))
    except Exception:
        ok = False
    if ok:
        ts = _utc_now_iso()
        for f in new_findings:
            next_active[f["key"]] = ts
        if next_active != active:
            _save_state(state_path, next_active)
        return new_findings
    if next_active != active:
        _save_state(state_path, next_active)
    return []


def tick(
    *,
    unit_dir: Path = DEFAULT_UNIT_DIR,
    deploy_dir: Path = DEFAULT_DEPLOY_DIR,
    state_path: Path = DEFAULT_STATE_PATH,
    dry_run: bool = False,
    sender_fn: Callable[[str, str], bool] | None = None,
    runner: Callable[..., Any] = subprocess.run,
    path_exists: Callable[[str], bool] = os.path.exists,
    recheck_delay_s: float = DEFAULT_RECHECK_DELAY_S,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run one zero-model org systemd check and alert CTO on new findings (never raises)."""
    try:
        res = check_systemd_health(
            unit_dir=unit_dir,
            deploy_dir=deploy_dir,
            runner=runner,
            path_exists=path_exists,
            recheck_delay_s=recheck_delay_s,
            sleep_fn=sleep_fn,
        )
        alerted = notify_findings(
            res["findings"],
            state_path=state_path,
            sender_fn=sender_fn,
            dry_run=dry_run,
        )
        return {**res, "alerted": len(alerted), "error": ""}
    except Exception as exc:  # noqa: BLE001 -- never crash pm_watch
        return {
            "ok": False,
            "checked_units": 0,
            "findings": [],
            "waiting_units": [],
            "alerted": 0,
            "error": f"{type(exc).__name__}",
        }


def is_worktree_locked(wt: Path) -> str | None:
    """Return lock reason if `wt` is a locked git worktree, else None."""
    git_entry = wt / ".git"
    if not git_entry.is_file():
        return None
    try:
        raw = git_entry.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "unreadable .git pointer"
    gitdir_str = ""
    for line in raw.splitlines():
        if line.startswith("gitdir:"):
            gitdir_str = line.split(":", 1)[1].strip()
            break
    if not gitdir_str:
        return None
    gitdir = Path(gitdir_str)
    if not gitdir.is_absolute():
        gitdir = (wt / gitdir).resolve()
    lock_file = gitdir / "locked"
    if lock_file.exists() or lock_file.is_symlink():
        try:
            reason = lock_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            reason = ""
        return reason or "locked"
    return None


def _text_mentions_path_boundary(text: str, needle: str) -> bool:
    if not needle:
        return False
    start = 0
    nlen = len(needle)
    while True:
        idx = text.find(needle, start)
        if idx < 0:
            return False
        after = idx + nlen
        if after >= len(text) or text[after] in _BOUNDARY_CHARS:
            return True
        start = idx + 1


def systemd_unit_mentions_path(path: Path, unit_dir: Path | None = None) -> list[str]:
    """Return sorted org/systemd unit names in `unit_dir` referencing `path` at a path boundary."""
    eff_dir = DEFAULT_UNIT_DIR if unit_dir is None else Path(unit_dir)
    if not eff_dir.is_dir():
        return []
    raw_str = str(path).rstrip("/")
    try:
        res_str = str(path.resolve()).rstrip("/")
    except OSError:
        res_str = raw_str
    needles = sorted({n for n in (raw_str, res_str) if n and n != "/"})
    if not needles:
        return []
    matched: set[str] = set()
    for entry in eff_dir.iterdir():
        if entry.name.endswith(UNIT_SUFFIXES) and (entry.is_file() or entry.is_symlink()):
            try:
                text = entry.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if any(_text_mentions_path_boundary(text, n) for n in needles):
                matched.add(entry.name)
        elif entry.is_dir() and entry.name.endswith(".d"):
            unit_name = entry.name[:-2]
            for conf in entry.glob("*.conf"):
                try:
                    text = conf.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if any(_text_mentions_path_boundary(text, n) for n in needles):
                    matched.add(unit_name)
    return sorted(matched)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.systemd_health")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="check org systemd units for missing paths, failed units, and stuck timers")
    p.add_argument("--unit-dir", type=Path, default=DEFAULT_UNIT_DIR)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = tick(unit_dir=args.unit_dir, dry_run=bool(args.dry_run))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"ok={res['ok']} checked_units={res['checked_units']} "
            f"findings={len(res['findings'])} waiting={len(res.get('waiting_units') or [])} "
            f"alerted={res['alerted']}"
        )
    return 0 if not res.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
