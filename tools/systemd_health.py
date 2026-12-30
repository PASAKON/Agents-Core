#!/usr/bin/env python3
"""Zero-model health check for org systemd units + locked/unit-referenced worktree guards.

Detects:
  1. Missing absolute paths in ExecStart / WorkingDirectory of org systemd units (and drop-ins).
  2. Org systemd units currently in state `failed`.

Silent at 0 findings. Sends one blocker letter to the primary CTO per NEW finding, clearing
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
    for tok in tokens:
        cand = tok
        if "=" in tok and tok.startswith("-"):
            _, _, rhs = tok.partition("=")
            if rhs.startswith("/"):
                cand = rhs
            else:
                continue
        if _should_check_abs_path(cand) and cand not in out:
            out.append(cand)
    return out


def parse_unit_paths(unit_texts: list[str]) -> list[str]:
    """Return deduplicated absolute paths referenced by effective WorkingDirectory / ExecStart."""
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


def _failed_org_units(
    org_unit_names: set[str],
    known_names: set[str],
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[list[str], str]:
    try:
        cp = runner(
            ["systemctl", "list-units", "--state=failed", "--plain", "--no-legend", "--no-pager"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        return [], "systemctl_not_found"
    except subprocess.TimeoutExpired:
        return [], "systemctl_timeout"
    except OSError as exc:
        return [], f"systemctl_error:{type(exc).__name__}"
    if int(getattr(cp, "returncode", 1)) != 0:
        return [], f"systemctl_rc_{cp.returncode}"
    failed: list[str] = []
    for raw in str(getattr(cp, "stdout", "") or "").splitlines():
        parts = raw.strip().split()
        if not parts:
            continue
        name = parts[0]
        if name in org_unit_names or is_org_unit(name, "", known_names):
            failed.append(name)
    return sorted(set(failed)), ""


def check_systemd_health(
    *,
    unit_dir: Path = DEFAULT_UNIT_DIR,
    deploy_dir: Path = DEFAULT_DEPLOY_DIR,
    runner: Callable[..., Any] = subprocess.run,
    path_exists: Callable[[str], bool] = os.path.exists,
    check_failed: bool = True,
) -> dict[str, Any]:
    """Return all missing-path and failed-unit findings across org systemd units."""
    known = _known_deploy_units(deploy_dir)
    units = _collect_org_units(unit_dir, deploy_dir=deploy_dir)
    findings: list[dict[str, str]] = []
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
        failed, systemctl_error = _failed_org_units(set(units.keys()), known, runner=runner)
        for unit_name in failed:
            findings.append({
                "key": f"failed_unit:{unit_name}",
                "unit": unit_name,
                "kind": "failed_unit",
                "path": "",
            })
    return {
        "ok": len(findings) == 0,
        "checked_units": len(units),
        "findings": findings,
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


def notify_findings(
    findings: list[dict[str, str]],
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    sender_fn: Callable[[str, str], bool] | None = None,
    dry_run: bool = False,
) -> list[dict[str, str]]:
    """Send one blocker letter per NEW finding; clear resolved findings so future breaks re-alert."""
    active = _load_state(state_path)
    current_keys = {f["key"] for f in findings}
    next_active = {k: v for k, v in active.items() if k in current_keys}
    sent: list[dict[str, str]] = []
    sender = sender_fn or _default_send_cto
    for f in findings:
        key = f["key"]
        if key in active:
            continue
        if f["kind"] == "missing_path":
            subj = f"systemd missing path: {f['unit']}"
            body = f"Org systemd unit {f['unit']} references missing path: {f['path']}\nRestore the path or fix the unit before the next timer tick."
        else:
            subj = f"systemd unit failed: {f['unit']}"
            body = f"Org systemd unit {f['unit']} is in state failed.\nInspect systemctl status {f['unit']} and journalctl -u {f['unit']} -n 30."
        if dry_run:
            sent.append(f)
            continue
        ok = False
        try:
            ok = bool(sender(subj, body))
        except Exception:
            ok = False
        if ok:
            next_active[key] = _utc_now_iso()
            sent.append(f)
    if not dry_run and next_active != active:
        _save_state(state_path, next_active)
    return sent


def tick(
    *,
    unit_dir: Path = DEFAULT_UNIT_DIR,
    deploy_dir: Path = DEFAULT_DEPLOY_DIR,
    state_path: Path = DEFAULT_STATE_PATH,
    dry_run: bool = False,
    sender_fn: Callable[[str, str], bool] | None = None,
    runner: Callable[..., Any] = subprocess.run,
    path_exists: Callable[[str], bool] = os.path.exists,
) -> dict[str, Any]:
    """Run one zero-model org systemd check and alert CTO on new findings (never raises)."""
    try:
        res = check_systemd_health(
            unit_dir=unit_dir,
            deploy_dir=deploy_dir,
            runner=runner,
            path_exists=path_exists,
        )
        alerted = notify_findings(
            res["findings"],
            state_path=state_path,
            sender_fn=sender_fn,
            dry_run=dry_run,
        )
        return {**res, "alerted": len(alerted), "error": ""}
    except Exception as exc:  # noqa: BLE001 -- never crash pm_watch
        return {"ok": False, "checked_units": 0, "findings": [], "alerted": 0, "error": f"{type(exc).__name__}"}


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
    p = sub.add_parser("check", help="check org systemd units for missing paths and failed state")
    p.add_argument("--unit-dir", type=Path, default=DEFAULT_UNIT_DIR)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = tick(unit_dir=args.unit_dir, dry_run=bool(args.dry_run))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"ok={res['ok']} checked_units={res['checked_units']} findings={len(res['findings'])} alerted={res['alerted']}")
    return 0 if not res.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
