"""Hand a Mac AGY room resume from the ssh forced command to the GUI login session.

Why: on macOS `agy` keeps its Google login where only the logged-in GUI session
can read it. Started from sshd (the node_dispatch forced command) it prints
"Authentication required" and exits after 60 s, so `send_to_agy` to a Mac room
filed the letter but never ran a turn (3 Dec 2026, letter 162, BL room).

The forced command now writes one job file here; the LaunchAgent
`com.mooniex.agy-resume-queue` (deploy/launchd/, gui domain) watches the folder
and runs `drain`, which starts `agy` inside the login session.

A job holds only the keyword arguments of `send_to_agy._spawn_detached_local_agy`;
`drain` checks them against an allowlist and the same box/UUID shapes before use.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

QUEUE_DIR = ROOT / "state" / "agy-resume-queue"
LABEL = "com.mooniex.agy-resume-queue"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_BOX_RE = re.compile(r"^[a-z_]+-[A-Za-z0-9_-]{1,64}$")
_KEYS = {"prompt", "box", "to_role", "to_sid", "conversation_id", "model", "mode",
         "cwd", "add_dirs", "app_data_dir", "surface"}


def agent_installed(home: Path | None = None) -> bool:
    """True when the GUI LaunchAgent plist is installed for this user (macOS only)."""
    if sys.platform != "darwin":
        return False
    base = home or Path.home()
    return (base / "Library" / "LaunchAgents" / f"{LABEL}.plist").is_file()


def _check(job: dict) -> dict:
    if not isinstance(job, dict) or set(job) - _KEYS:
        raise ValueError(f"unexpected job keys: {sorted(set(job) - _KEYS) if isinstance(job, dict) else job!r}")
    for key in ("prompt", "box", "to_role", "to_sid", "conversation_id", "model", "mode", "cwd"):
        if not isinstance(job.get(key), str) or not job[key]:
            raise ValueError(f"job field {key} missing")
    if not _UUID_RE.fullmatch(job["conversation_id"]):
        raise ValueError("invalid conversation UUID")
    if not _BOX_RE.fullmatch(job["box"]) or job["box"] != f"{job['to_role']}-{job['to_sid']}":
        raise ValueError("invalid box")
    if job.get("surface") not in (None, "App", "CLI"):
        raise ValueError("invalid surface")
    return job


def enqueue(job: dict, *, queue_dir: Path | None = None) -> Path:
    """Write one job atomically (tmp + rename); the LaunchAgent sees the new name."""
    qdir = Path(queue_dir or QUEUE_DIR)
    qdir.mkdir(parents=True, exist_ok=True)
    if qdir.is_symlink():
        raise OSError(f"refusing symlinked queue dir {qdir}")
    job = _check(dict(job))
    name = f"{time.time_ns()}-{job['box']}"
    tmp = qdir / f".{name}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(job, fh, ensure_ascii=False)
    final = qdir / f"{name}.json"
    os.replace(tmp, final)
    return final


def drain(*, queue_dir: Path | None = None, spawn=None) -> list[dict]:
    """Start every queued job once. A bad job is moved aside as .bad, never retried."""
    if spawn is None:
        from tools.send_to_agy import _spawn_detached_local_agy as spawn
    qdir = Path(queue_dir or QUEUE_DIR)
    results: list[dict] = []
    if not qdir.is_dir() or qdir.is_symlink():
        return results
    for path in sorted(qdir.glob("*.json")):
        if path.is_symlink():
            continue
        claimed = path.with_suffix(".running")
        try:
            os.replace(path, claimed)
        except OSError:
            continue  # another drain took it
        try:
            job = _check(json.loads(claimed.read_text()))
            prompt = job.pop("prompt")
            # Mac App rooms run with the App's full rights (CEO Q-20261203-1758-c9f2).
            pid = spawn(prompt, **job, skip_permissions=True)
            results.append({"job": path.name, "box": job["box"], "pid": pid})
            claimed.unlink(missing_ok=True)
        except Exception as exc:  # keep the evidence, do not loop on it
            results.append({"job": path.name, "error": str(exc)[:200]})
            os.replace(claimed, path.with_suffix(".bad"))
    return results


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["drain"]:
        print("usage: agy_resume_queue.py drain", file=sys.stderr)
        return 2
    for row in drain():
        print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
