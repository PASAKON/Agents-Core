"""Wake the org sessions in Paseo that stopped on Claude's usage limit, once the limit is over.

A claude that hits the 5-hour or weekly limit ends its turn with an error and then waits for a message.
In tmux a person sees that; in Paseo nobody does, and the job stays half done (CMO, 2026-12-23: from the
reset at 23:00 until somebody wrote to it). The host's watchdog calls `tick` in every pass.

The limit and its reset time come from the session's own transcript, not from the text on the screen.
Only the claude side: a chat that was switched to another AI is left alone.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from tools import paseo_ph

TAIL_BYTES = 1_000_000
AFTER_RESET_S = 60      # the reset is a full minute; do not ask in the same second
AGAIN_S = 15 * 60       # at most one message in this time, whatever the transcript says

RESET = ("Your turn was cut off by Claude's usage limit, and the limit is over now. Waits and background jobs may have "
         "ended in the meantime. Check what you were doing and what is really done, start again what is still needed, "
         "and finish it. If you were told to stop or to wait, keep to that; if nothing is open, stop here.")


def _projects() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def stopped_on_limit(transcript: Path) -> tuple[str, float] | None:
    """(id of the error, reset time) when claude's last word is a usage limit, else None.
    Messages that came in afterwards do not count: nobody has answered them."""
    with open(transcript, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, size - TAIL_BYTES))
        lines = fh.read().splitlines()
    for line in reversed(lines):
        if b'"assistant"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:      # the first line of the tail may be cut, the last half written
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain"):
            continue
        if not entry.get("isApiErrorMessage") or entry.get("error") != "rate_limit":
            return None
        reset = (entry.get("quotaLimits") or {}).get("resetsAt")
        if isinstance(reset, bool) or not isinstance(reset, (int, float)):
            return None         # a short throttle, or a form we do not know
        return str(entry.get("uuid") or entry.get("timestamp")), float(reset)
    return None


def _waits_on_claude(aid: str) -> bool:
    r = paseo_ph._run("agent", "inspect", aid, "--json")
    info = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    return (isinstance(info, dict) and info.get("Provider") == "claude" and info.get("Archived") is not True
            and info.get("Status") in ("idle", "closed", "error"))


def _due(claim: Path, now: float) -> str | None:
    """The id of the limit error this session should be woken from now."""
    told = claim.with_suffix(".limit-told")
    try:
        conversation = claim.with_suffix(".uuid").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not paseo_ph._ID_RE.fullmatch(conversation):
        return None
    for transcript in _projects().glob(f"*/{conversation}.jsonl"):
        stop = stopped_on_limit(transcript)
        if stop is None or now < stop[1] + AFTER_RESET_S:
            continue
        if told.is_file() and (told.read_text(encoding="utf-8").strip() == stop[0]
                               or now - told.stat().st_mtime < AGAIN_S):
            continue
        return stop[0]
    return None


def tick(locks_dir: Path | None = None, now: float | None = None) -> list[str]:
    """Wake at most one session per call: each one starts a claude. Returns the names woken."""
    now = time.time() if now is None else now
    locks = Path(locks_dir or paseo_ph.LOCKS_DIR)
    for claim in sorted(locks.glob("*.paseo")):
        role, _, sid = claim.stem.rpartition("-")
        if role == "coo":
            continue  # untagged text would run with the CEO's rights; its bridge sends the open messages again
        try:
            error = _due(claim, now)
            aid = paseo_ph.agent_id(sid, locks, role) if error else None
            if not aid or not _waits_on_claude(aid) or not paseo_ph.wake(sid, RESET, locks, role):
                continue
            claim.with_suffix(".limit-told").write_text(f"{error}\n", encoding="utf-8")
        except (OSError, UnicodeError) as e:    # one unreadable session must not hide the others
            print(f"[paseo_limit] {claim.stem}: {type(e).__name__}")
            continue
        return [claim.stem]
    return []
