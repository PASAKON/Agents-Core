"""Start a C-level inside this host's Paseo daemon (scripts/paseo/ORG-ADAPTER.md).

    bash scripts/hub/org-python.sh -m tools.paseo_clevel start --role cmo [--agy] [--note "..."]

Off by default. The switch is the file <paseo home>/org-clevel-on, apart from the Project Head
one. It lists the roles that may run there, one per line, so CMO can be tried alone.

One session per C-level: a start is refused while any session of that role is live on this host,
in tmux or in Paseo. The check and the claim happen under the lock scripts/cxo-claude.sh takes,
and scripts/paseo/org-claude.sh runs `check` again each time Paseo starts or reopens the chat:
a chat left over from before a way back to tmux must not come alive as a second C-level.
"""
from __future__ import annotations

import argparse
import contextlib
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.config import live_c_level_roles  # noqa: E402
from tools import clevel_gate, paseo_names, paseo_ph  # noqa: E402

LOCKS_DIR = ROOT / "state" / "locks"
PROJECTS_DIR = Path("/opt/MoonieXHQ/Agents/Projects")
# Three Paseo home-screen folders (CEO Q-20261226-1513-4331 and Q-20261226-1537-3c9c, 2026-12-26):
#   [C] Core     - /opt/MoonieXHQ/Agents/Core (C-levels except COS)
#   [S] Support  - /opt/MoonieXHQ/Projects/MoonieX/Support -> SomPong (COS / SomPong)
#   [P] Projects - /opt/MoonieXHQ/Agents/Projects (Home-Screen PHs; falls back to ROOT when absent)
HOME_FOLDERS = {
    "core": ROOT,
    "support": Path("/opt/MoonieXHQ/Projects/MoonieX/Support"),
    "projects": PROJECTS_DIR,
}
# Not coo: SomPong runs as its own unix user with its own environment and channel server.
ROLES = tuple(r for r in live_c_level_roles() if r != "coo")
SID_RE = re.compile(r"[0-9a-f]{8}")


def projects_dir() -> Path:
    """Return PROJECTS_DIR for Home-Screen PH workspaces ('[P] Projects'), falling back to ROOT when absent."""
    return PROJECTS_DIR if PROJECTS_DIR.exists() else ROOT


class Refused(Exception):
    """No session was started."""


def switched_on(role: str) -> bool:
    try:
        text = (paseo_ph.home() / "org-clevel-on").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return role in text.lower().split()


def tmux_rooms(role: str) -> list[str]:
    """tmux sessions named <role>-…: a room counts even when its lock file is gone. A tmux that
    cannot be asked raises: unknown is not free."""
    try:
        r = subprocess.run(["tmux", "list-sessions", "-F", "#S"], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        return []
    except (OSError, subprocess.SubprocessError) as e:
        raise Refused(f"cannot ask tmux for a live {role.upper()}: {type(e).__name__}") from e
    if r.returncode != 0:
        if "no server running" in r.stderr or "error connecting" in r.stderr:
            return []
        raise Refused(f"cannot ask tmux for a live {role.upper()} (exit {r.returncode})")
    return [name for name in r.stdout.split() if name.startswith(f"{role}-")]


def refusal(role: str, sid: str | None = None, locks_dir: Path | None = None) -> str | None:
    """None when `role` may run in Paseo here, as session `sid` when that one is starting."""
    if role not in ROLES:
        return f"{role or 'no role'} does not run in Paseo (only {', '.join(ROLES)})"
    if not switched_on(role):
        return f"{role.upper()} under Paseo is switched off ({paseo_ph.home() / 'org-clevel-on'} does not list it)"
    # Both asked here too: the gate skips them on a host without ORG_SINGLE_CLEVEL.
    host = clevel_gate._self_host()
    if host != clevel_gate.HOME_HOST and not clevel_gate.emergency():
        return f"{role.upper()} runs on Contabo only; this host is {host or 'unresolved'}"
    locks = Path(locks_dir or LOCKS_DIR)
    live = clevel_gate.live_sessions(role, locks, exclude=sid)
    if live:
        return f"{role.upper()} is already live on this host as #{live[0][0]}; one session per C-level"
    if sid and clevel_gate.live_launcher(role, sid, locks):
        return f"{role.upper()} #{sid} is live in tmux; one session per C-level"
    try:
        rooms = tmux_rooms(role)
    except Refused as e:
        return str(e)
    if rooms:
        return f"tmux session {rooms[0]} exists; one session per C-level"
    return clevel_gate.refusal(role, sid, locks_dir=locks)


@contextlib.contextmanager
def start_lock(role: str, locks: Path, wait_s: float = 20):
    """The flock of scripts/cxo-claude.sh, so a tmux start and a Paseo start cannot both pass."""
    import fcntl
    with open(locks / f".single-{role}.flock", "w", encoding="ascii") as fh:
        end = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if time.monotonic() >= end:
                    raise Refused(f"another {role.upper()} launcher holds the start lock") from e
                time.sleep(0.2)
        yield


def engine(role: str) -> tuple[str | None, str | None]:
    from lib.config import role as get_role
    r = get_role(role)
    return r.get("model"), r.get("effort") or "medium"


def first_prompt(role: str, sid: str) -> str:
    base = (f"You are {role.upper()} #{sid}, started inside Paseo. Read roles/{role}.md in full, "
            "run /session-open, then wait for the CEO.")
    try:
        from lib.lessons import safe_lessons_prompt
        block = safe_lessons_prompt(role)
    except Exception:  # noqa: BLE001 — missing/unreadable lessons must never block startup
        block = ""
    return f"{base}\n\n{block}" if block else base


def own_room(title: str, path: Path | None = None, *, home_screen_ph: bool = False) -> str:
    """The id of an empty workspace called `title`, made when there is none. Started without one, a chat opens
    as a tab in the workspace of whoever ran the command (CFO and CGO did, 26 Dec 2026); the CEO wants each
    C-level on its own row under [C] Core (COS under [S] Support), and Home-Screen PHs under [P] Projects
    (Q-20261226-1537-3c9c)."""
    chats, rooms = paseo_names._rows("agent"), paseo_names._rows("workspace")
    if chats is None or rooms is None:
        raise Refused(f"the Paseo daemon at {paseo_ph.home()} does not answer")
    used = {c.get("workspaceId") for c in chats}
    for w in rooms:
        if w.get("name") == title and w.get("workspaceId") and w["workspaceId"] not in used:
            return w["workspaceId"]
    ws_path = path if path is not None else (projects_dir() if home_screen_ph else ROOT)
    r = paseo_ph._run("workspace", "create", "--isolation", "local", "--path", str(ws_path), "--title", title,
                      "--no-background", "--json", timeout=60)
    made = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    if not isinstance(made, dict) or not made.get("workspaceId"):
        raise Refused(f"no room of its own for {title}")
    return made["workspaceId"]


# The general-work engine of the CEO's order of 25 Dec 2026 (O-20261225-1457-c13f), as Paseo names it.
AGY = {"provider": "antigravity", "mode": "default", "model": "gemini-helium", "effort": "medium"}
# CEO Q-20261231-1216-4c21: CAWO is pinned to the agy-claude bucket inside AGY (never $20 Claude Pro / Codex).
AGY_CLAUDE = {"provider": "antigravity", "mode": "default", "model": "claude-sonnet-5-5-high", "effort": "medium"}
CODEX = {"provider": "codex", "mode": "default"}


def start(role: str, locks_dir: Path | None = None, agy: bool = False, codex: bool = False, note: str = "") -> dict:
    if agy and codex:
        raise Refused("pick either --agy or --codex, not both")
    if role == "cawo" and codex:
        raise Refused("CAWO is pinned to agy-claude (Q-20261231-1216-4c21); --codex is refused")
    if codex and not (paseo_ph.home() / "org-codex-clevel-on").exists():
        raise Refused(f"Codex is switched off for C-level sessions ({paseo_ph.home() / 'org-codex-clevel-on'} missing)")
    locks = Path(locks_dir or LOCKS_DIR)
    locks.mkdir(parents=True, exist_ok=True)
    why = paseo_ph.config_problem()
    if why:
        raise Refused(why)
    # Before the claim: a claim Paseo cannot answer for counts as alive and holds the role.
    r = paseo_ph._run("agent", "ls", "--json")
    if r is None or r.returncode != 0:
        raise Refused(f"the Paseo daemon at {paseo_ph.home()} does not answer")
    model, effort = engine(role) if role in ROLES else (None, None)
    with start_lock(role, locks):
        why = refusal(role, None, locks)
        if why:
            raise Refused(why)
        sid = uuid.uuid4().hex[:8]
        title = paseo_names.clevel(role)
        room = own_room(title)
        if role == "cawo":
            brain = AGY_CLAUDE
        elif agy:
            brain = AGY
        elif codex:
            brain = CODEX
        else:
            brain = {"model": model, "effort": paseo_ph.thinking(model, effort)}
        env = {"ORG_PASEO_CLEVEL": sid, "CXO_ROLE": role, "CXO_SESSION": "1", "CXO_SESSION_ID": sid}
        try:
            aid = paseo_ph.launch(sid, env=env, title=title, prompt=f"{first_prompt(role, sid)} {note}".strip(),
                                  locks_dir=locks, role=role, workspace=room, **brain)
        except paseo_ph.LaunchUnknown as e:
            raise Refused(f"start not confirmed: {e}. The claim of {role}-{sid} is kept until Paseo "
                          "answers that no such agent exists") from e
        except Exception as e:
            paseo_ph.claim_path(sid, locks, role).unlink(missing_ok=True)
            raise Refused(f"start failed: {e}") from e
        (locks / f"{role}-active").write_text(f"{sid}\n", encoding="utf-8")
    return {"role": role, "session_id": sid, "paseo_agent": aid}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.paseo_clevel")
    ap.add_argument("verb", choices=("start", "check"))
    ap.add_argument("--role", required=True)
    ap.add_argument("--session", help="check: the session that is starting")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--agy", action="store_true", help="start: on Gemini Helium medium, not on Claude")
    group.add_argument("--codex", action="store_true", help="start: on Codex (requires org-codex-clevel-on)")
    ap.add_argument("--note", default="", help="start: one more line for the first message")
    args = ap.parse_args(argv)
    role = args.role.strip().lower()
    if args.verb == "check":
        sid = args.session or ""
        why = "no session id" if not SID_RE.fullmatch(sid) else refusal(role, sid)
        if not why and paseo_ph.read_claim(sid, LOCKS_DIR, role) is None:
            why = f"no claim for {role}-{sid}; start a C-level with tools.paseo_clevel"
        if why:
            print(why, file=sys.stderr)
        return 1 if why else 0
    try:
        got = start(role, agy=args.agy, codex=args.codex, note=args.note)
    except Refused as e:
        print(f"paseo_clevel: {e}", file=sys.stderr)
        return 1
    print(f"{got['role']}-{got['session_id']} started in Paseo (agent {got['paseo_agent']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
