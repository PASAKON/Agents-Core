"""Direction-agnostic transport primitives shared by tools/send_to_worker.py,
tools/send_to_cto.py, and tools/send_to_cxo.py.

Task task-eb0d9863 (CEO asked why the 3 send_to_*.py files aren't one file).
Real answer: they already shared code, but wrongly -- send_to_worker.py and
send_to_cto.py both imported underscore-prefixed private names
(`current_identity`, `_resolve_sender_role`, `_active_session_id`,
`_wake_tmux_send`, `_WAKE_MARKER_TEMPLATE`) straight out of send_to_cxo.py,
which only became "the shared library" by being written first -- its own
module docstring/purpose (C-level peer-to-peer send + `--spawn`
ephemeral-tab cold-start) has nothing to do with being a dependency of the
other two. A full merge into one file/one CLI was explicitly out of scope
(19 files reference the 3 modules by name; renaming call sites for a
cosmetic win isn't worth the risk). This module holds only the genuinely
shared, direction-agnostic pieces; each send_to_*.py file keeps its own
logic for RESOLVING which session name/id to act on -- see each file's own
`attempt_wake`/`_attempt_wake` wrapper.

No external caller's import path changes: `tools.send_to_worker` /
`tools.send_to_cto` / `tools.send_to_cxo` still expose every name they did
before this task, either by defining it locally (unchanged) or re-exporting
it from here.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from lib import notify
from lib.config import display_for, is_c_level
from lib.pane_screen import _squash, box_empty, pane_waiting, typed_text
from lib.roles import PM_ROLE
from tools import session_name, tmux_session

ROOT = Path(__file__).resolve().parent.parent
LOCKS_DIR = ROOT / "state" / "locks"


def _active_session_id(role: str, locks_dir: Path | None = None) -> str | None:
    """Return the most-recent C-level session id for `role`, or None.

    Looks first at the `<role>-active` pointer that cxo-claude.sh writes
    on boot. Falls back to the newest matching `.winid` file so we still
    work for sessions started before this helper existed.

    `locks_dir` defaults to this module's own `LOCKS_DIR`. `send_to_cxo.py`
    passes its own `LOCKS_DIR` explicitly instead (its own thin wrapper of
    this function) so tests that isolate `tools.send_to_cxo.LOCKS_DIR`
    (several do -- e.g. `runners/mac_agent.py`'s relay tests) keep working
    unchanged: a bare-name global lookup only sees a monkeypatch on the
    module it's actually looked up in.
    """
    base = locks_dir if locks_dir is not None else LOCKS_DIR
    pointer = base / f"{role}-active"
    if pointer.exists():
        sid = pointer.read_text().strip()
        if sid:
            return sid
    candidates = sorted(
        [*base.glob(f"{role}-*.winid"), *base.glob(f"{role}-*.paseo")],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for p in candidates:
        sid = p.stem.split("-", 1)[1]
        if sid != "active":
            return sid
    return None


# A Project Head (org restructure P2) is neither a C-level nor the CEO. Its
# launcher unsets CTO_SESSION_ID, so without these branches it fell through to
# "CEO" here and to CEO_IDENTITY in current_identity(): its letters went out as
# the CEO's and passed authorize() as root.
PH_ROLE = "project_head"  # lib/roles.PH_ROLE
_PM_SID_RE = re.compile(r"\A[0-9a-f]{8}\Z")


def _is_ph_env() -> bool:
    return (os.environ.get("CXO_ROLE") or "").strip().lower() == PH_ROLE


def _is_pm_env() -> bool:
    return (os.environ.get("CXO_ROLE") or "").strip().lower() == PM_ROLE


def _pm_claim_status(sid: str, locks_dir: Path | None = None) -> str:
    """Return 'valid' | 'missing' | 'invalid_sid' | 'symlink' | 'untrusted' | 'empty' | 'unreadable'."""
    if not _PM_SID_RE.fullmatch(sid or ""):
        return "invalid_sid"
    base = locks_dir if locks_dir is not None else LOCKS_DIR
    claim = base / f"{PM_ROLE}-{sid}.paseo"
    try:
        if claim.is_symlink():
            return "symlink"
        if not claim.exists():
            return "missing"
        if not claim.is_file():
            return "unreadable"
        geteuid = getattr(os, "geteuid", None)
        if geteuid is not None and claim.stat().st_uid not in (0, geteuid()):
            return "untrusted"
        return "valid" if claim.read_text(encoding="utf-8").strip() else "empty"
    except PermissionError:
        return "unreadable"
    except OSError:
        return "unreadable"


def _trusted_pm_claim(sid: str, locks_dir: Path | None = None) -> bool:
    """True only when `project_manager-<sid>.paseo` is a non-symlink, trusted, non-empty claim."""
    return _pm_claim_status(sid, locks_dir) == "valid"


# The CEO is never the default. A process whose env named no session used to
# resolve to CEO_IDENTITY here and to "CEO" in _resolve_sender_role(), so a cron
# job, a hook or any bare shell sent as the CEO and passed authorize() as root
# (docs/design/org-restructure-p2.md, "Next security item"). Such a process is
# refused now. The CEO's own command names itself with CEO_MARKER=1, written into
# the command line he approves on a Run Inbox card. The mark counts only in an
# env that holds none of _SESSION_ENV_KEYS, whatever their value: every key a
# launcher gives a C-level, a Project Head or a worker, plus CLAUDECODE, which
# Claude Code sets in every command it runs. So no session, and nothing a session
# starts, carries it by accident.
CEO_MARKER = "ORG_AS_CEO"
_SESSION_ENV_KEYS = (
    "CXO_ROLE", "CXO_SESSION_ID", "CXO_SESSION", "CTO_SESSION_ID", "CTO_SESSION",
    "ORG_SESSION_ID", "ORG_PH_LANE", "ORG_PH_PROJECT", "ORG_PH_OWNER",
    "WORKER_TASK_ID", "WORKER_ROLE", "WORKER_CTO_ID", "WORKER_CTO_ROLE",
    "CLAUDECODE",
)


def _is_ceo_env(env=None) -> bool:
    """True only for the CEO's own marked command (see CEO_MARKER above)."""
    env = os.environ if env is None else env
    if (env.get(CEO_MARKER) or "").strip() != "1":
        return False
    return not any(k in env for k in _SESSION_ENV_KEYS)


def _no_identity() -> PermissionError:
    r = (os.environ.get("CXO_ROLE") or "").strip()
    if r and is_c_level(r):
        return PermissionError(
            f"refused: CXO_ROLE={r} but this process has no CXO_SESSION_ID or "
            f"CTO_SESSION_ID, so it has no identity and cannot send")
    return PermissionError(
        "refused: this process has no org identity (no CXO_ROLE with a session id, "
        "no WORKER_TASK_ID, no CTO_SESSION_ID), so it cannot send. A session gets "
        "these from its launcher; a bare process is not the CEO "
        "(tools/agent_transport.py, CEO_MARKER)")


def _resolve_sender_role() -> str:
    """Sender label. "CEO" only for the CEO's marked command (_is_ceo_env);
    a process with no identity is refused, as in current_identity()."""
    r = os.environ.get("CXO_ROLE")
    if r and is_c_level(r):
        return display_for(r)
    if _is_ph_env():
        lane = (os.environ.get("ORG_PH_LANE") or "").strip().upper()
        sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
        return f"Project Head ({lane or '?'}) #{sid or '?'}"
    if _is_pm_env():
        sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
        if not sid or not _trusted_pm_claim(sid):
            raise PermissionError(
                f"refused: {PM_ROLE} session {sid!r} has no valid claim in state/locks; cannot send"
            )
        return f"{PM_ROLE}#{sid}"
    if os.environ.get("CTO_SESSION_ID"):
        return display_for("cto")
    task_id = os.environ.get("WORKER_TASK_ID")
    if task_id:  # a worker's letter used to read "CEO" too
        return Identity("dev", os.environ.get("WORKER_ROLE", "dev"), task_id).label()
    if _is_ceo_env():
        return "CEO"
    raise _no_identity()


@dataclass(frozen=True)
class Identity:
    """A node in the ownership graph: a C-level session or a DEV task."""

    kind: str  # "cxo" | "dev" | "ceo" | "secretary"
    role: str  # cto/cmo/cgo/cfo/coo for "cxo"; the DEV role key for "dev"
    session_id: str | None  # session id ("cxo") or task_id ("dev"); None for "ceo"

    def label(self) -> str:
        if self.kind == "ceo":
            return "CEO"
        if self.role == PM_ROLE:
            disp = PM_ROLE
        elif self.kind == "cxo" and self.role == PH_ROLE:
            disp = "Project Head"
        else:
            disp = display_for(self.role) if self.kind == "cxo" else self.role
        return f"{disp}#{self.session_id}" if self.session_id else disp


CEO_IDENTITY = Identity("ceo", "CEO", None)


def current_identity() -> Identity:
    """Who is calling send_to_cxo/send_to_worker/send_to_cto right now,
    resolved from process env -- never from anything the caller passes in.
    Raises PermissionError for a process with no identity: CEO_IDENTITY only
    for the CEO's marked command (_is_ceo_env)."""
    r = os.environ.get("CXO_ROLE")
    if r and is_c_level(r):
        sid = os.environ.get("CXO_SESSION_ID") or os.environ.get("CTO_SESSION_ID")
        if sid:
            return Identity("cxo", r, sid)
    if _is_ph_env():
        sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
        if not sid:
            raise PermissionError("a Project Head session with no CXO_SESSION_ID cannot "
                                  "send: it would have no identity (org restructure P2)")
        return Identity("cxo", PH_ROLE, sid)
    if _is_pm_env():
        sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
        if not sid or not _trusted_pm_claim(sid):
            raise PermissionError(
                f"refused: {PM_ROLE} session {sid!r} has no valid claim in state/locks; cannot send"
            )
        return Identity("pm", PM_ROLE, sid)
    task_id = os.environ.get("WORKER_TASK_ID")
    if task_id:
        return Identity("dev", os.environ.get("WORKER_ROLE", "dev"), task_id)
    cto_sid = os.environ.get("CTO_SESSION_ID")
    if cto_sid:
        return Identity("cxo", "cto", cto_sid)
    if _is_ceo_env():
        return CEO_IDENTITY
    raise _no_identity()


# ---------------------------------------------------------------------------
# Wake nudge -- the org's ONE low-level tmux-send-keys primitive
# (`_wake_tmux_send`) plus the ONE generic wrap/log/never-raise wrapper
# (`attempt_wake`), replacing the 3 near-identical copy-pasted versions that
# used to live one in each of send_to_cxo.py, send_to_worker.py, send_to_cto.py.
# Each direction file keeps its OWN logic for resolving which session name
# to wake -- it just passes the resolved name in here.
# ---------------------------------------------------------------------------

_WAKE_MARKER_TEMPLATE = "[New message from {label}]"
_LABEL_PUNCT = frozenset(" _.#()-:/@+")


def _safe_label(label: str) -> str:
    """The label as it may be typed into a pane: letters, marks, digits, spaces
    and a little punctuation, at most 80 characters. No control character (a
    CR would submit the line early and type the rest as a new prompt) and no
    bracket (a label cannot close the marker and start text of its own)."""
    import unicodedata
    out = "".join(c for c in (label or "")
                  if c in _LABEL_PUNCT or unicodedata.category(c)[0] in "LMN")
    return " ".join(out.split())[:80] or "?"


class WakeHeld(RuntimeError):
    """`_wake_tmux_send` typed nothing, or pressed no Enter, because of what the
    target pane shows or because it could not read the pane. `attempt_wake`
    catches it like any other wake failure: one "wake failed: <session>: <why>"
    log line, False, never raised to the sender. The letter is already in the
    mailbox; the target's UserPromptSubmit hook (scripts/hook-inbox.py) drains
    it on that session's next prompt."""


_WAKE_CAPTURE_TIMEOUT_S = 5


_STACKED_WAKE_MARKERS_RE = re.compile(r"(?:\[Newmessagefrom[^\[\]]{1,80}\])+")


def _only_wake_markers(shown: str | None) -> bool:
    """True when `shown` consists solely of one or more unsubmitted `[New message from ...]`
    wake markers (e.g. when two concurrent wakes both typed before either pressed Enter)."""
    return bool(shown and _STACKED_WAKE_MARKERS_RE.fullmatch(shown))


def _why_not_type(screen: str) -> str | None:
    """None when the wake may type: no choice prompt is up and the whole input
    box is empty (or holds only stranded wake markers). A busy pane passes."""
    if pane_waiting(screen):
        return "choice prompt on screen"
    shown = typed_text(screen)
    if shown is None:
        return "no input box on screen"
    if not box_empty(screen) and not _only_wake_markers(shown):
        return "draft in the input box"
    return None


def _why_not_enter(screen: str, typed: str) -> str | None:
    """None when Enter may be pressed: no choice prompt is up and the input box
    holds nothing but (the start of) what this wake typed, stacked wake markers,
    or nothing at all. Anything else in the box is somebody's keys."""
    if pane_waiting(screen):
        return "choice prompt on screen"
    shown = typed_text(screen)
    if shown is None:
        return "no input box on screen"
    if not box_empty(screen) and not _squash(typed).startswith(shown) and not _only_wake_markers(shown):
        return "draft in the input box"
    return None


def _look(tmux: str, session: str, typed: str | None, held: str) -> None:
    """Capture the pane (`capture-pane -p -e`, on the same target the keys go to)
    and raise WakeHeld(held.format(why=...)) unless the next key may go: before
    the typing (`typed` None) `_why_not_type`, before an Enter `_why_not_enter`.
    `-e` keeps the attributes: without them Claude Code's dim ghost suggestion
    reads as a draft, and an idle pane that shows one is never woken (Contabo,
    22 Oct 2026: two Project Heads, one with its workers waiting in review).
    Fails closed: a capture that exits non-zero or times out is a reason too."""
    try:
        r = subprocess.run(
            [tmux, "capture-pane", "-p", "-e", "-t", session],
            capture_output=True, text=True, timeout=_WAKE_CAPTURE_TIMEOUT_S,
        )
        if r.returncode != 0:
            why = f"could not read the pane (tmux exit {r.returncode})"
        elif typed is None:
            why = _why_not_type(r.stdout or "")
        else:
            why = _why_not_enter(r.stdout or "", typed)
    except (OSError, subprocess.SubprocessError) as e:
        why = f"could not read the pane ({type(e).__name__})"
    if why:
        raise WakeHeld(held.format(why=why))


def _wake_tmux_send(session: str, text: str) -> None:
    """Type `text` into tmux `session` and submit it with a settle-delay +
    rescue Enter -- NOT via `tools.tmux_session.send_keys()`.

    GH #70: `send_keys()` sends typed text then `C-m` back-to-back with
    zero settle delay, suspected of hitting the same bracketed-paste
    Enter-swallow `lib.iterm_type` already documents and fixed for iTerm --
    found live when a message typed via that exact function sat unsubmitted
    in a CMO composer, and a later bare `Enter` (tmux keyname, not `C-m`),
    sent as its own separate command after the composer had settled,
    worked. This is that settle-delay+rescue sequence, mirroring
    `lib.iterm_type.type_submit_fragment`'s pattern (type, delay 0.4, key,
    delay 0.3, key again as rescue) rather than the unproven zero-delay path
    GH #70 flagged. `tools.tmux_session.send_keys()` is untouched -- fixing
    it is GH #70's job, out of scope here.

    It looks first (2026-10-14). Enter on a pane showing a Claude Code choice
    prompt picks the highlighted option, usually "1. Yes", so a peer's letter
    could approve a permission prompt meant for the CEO; text typed onto his
    draft would be submitted with it. So the pane is captured (lib.pane_screen,
    the predicates tools/rename_service.py uses) right before the typing and
    again right before EACH Enter:
      * a choice prompt up, a draft in the box, no input box, or a capture
        that fails or times out before typing -> no key at all;
      * the same after typing -> no Enter (the marker stays in the box).
    Either way it raises WakeHeld with the reason. A busy pane (a turn
    running) with an empty box is woken exactly as before: the typed marker
    queues as a mid-turn message.
    """
    tmux = tmux_session.tmux_bin()
    _look(tmux, session, None, "not woken: {why}; nothing typed")
    subprocess.run(
        [tmux, "send-keys", "-t", session, "-l", text],
        capture_output=True, text=True, check=True, timeout=5,
    )
    time.sleep(0.4)
    _look(tmux, session, text, "not woken: {why} after typing; no Enter")
    subprocess.run(
        [tmux, "send-keys", "-t", session, "Enter"],
        capture_output=True, text=True, check=True, timeout=5,
    )
    time.sleep(0.3)
    _look(tmux, session, text, "not confirmed: {why} before the rescue Enter; no second Enter")
    subprocess.run(
        [tmux, "send-keys", "-t", session, "Enter"],
        capture_output=True, text=True, check=True, timeout=5,
    )


# ---------------------------------------------------------------------------
# Windows wake (W3.5) -- the tmux path above has no Windows equivalent, and ssh
# lands in session 0, which has no desktop. So the sender only WRITES A REQUEST
# FILE and runs `schtasks /run /tn MooniexOrgWake`; that task (registered once
# by the CEO, windows/register-org-tasks.ps1) runs in the console session, and
# windows/wake-request.ps1 -> windows/wake.ps1 types the marker into the target
# Windows Terminal tab -- and refuses to send a key unless that tab is verifiably
# in front with keyboard focus in it. docs/ops/windows-wake.md has the numbers.
# ---------------------------------------------------------------------------

WAKE_TASK_NAME = "MooniexOrgWake"
WAKE_DIR = ROOT / "state" / "wake"
_WAKE_WAIT_S = 15.0
_WAKE_RUN_TIMEOUT_S = 15  # the `schtasks /run` call
# The longest wake_windows_tab can block: the schtasks call, then the wait for
# the result. lib/mesh.py sizes the deliver_letter timeout from it.
WAKE_WORST_CASE_S = _WAKE_RUN_TIMEOUT_S + _WAKE_WAIT_S
_WAKE_LABEL_RE = re.compile(r"[A-Za-z0-9_.#-]{1,40}")
_WAKE_SID_RE = re.compile(r"[A-Za-z0-9_-]{6,40}")


def _is_windows() -> bool:
    return sys.platform == "win32"


def wake_windows_tab(session: str, label: str, *, wait_s: float = _WAKE_WAIT_S,
                     wake_dir: Path | None = None, run=subprocess.run,
                     sleep=time.sleep) -> dict:
    """Ask the Windows box to type the wake marker into C-level `session`'s tab.

    `session` is `<role>-<sid>` (the same name the tmux path uses). A live
    session's tab is titled `<Role> #<sid> (<topic>)`, and the topic changes,
    so the request names the stable token `#<sid>` and wake.ps1 runs in
    -Contains mode. Returns {"woke": bool, "why": str}; True only when
    wake.ps1 reported that the keys went to the verified tab. Ordinary failures
    (no task registered, tab not found, tab not in front) come back as
    woke=False, they do not raise."""
    m = session_name.ROLE_RE.match(session or "")
    if not m or not _WAKE_SID_RE.fullmatch(m.group(2)):
        return {"woke": False, "why": f"session name is not <role>-<sid>: {session!r}"}
    if not _WAKE_LABEL_RE.fullmatch(label or ""):
        return {"woke": False, "why": f"label outside the wake marker alphabet: {label!r}"}
    base = wake_dir if wake_dir is not None else WAKE_DIR
    req_dir, res_dir = base / "requests", base / "results"
    req_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    req_id = f"{int(time.time() * 1000)}-{secrets.token_hex(4)}"
    req_path = req_dir / f"{req_id}.json"
    tmp = req_dir / f"{req_id}.tmp"
    tmp.write_text(json.dumps({
        "title": f"#{m.group(2)}",
        "marker": _WAKE_MARKER_TEMPLATE.format(label=label),
        "contains": True,
    }), encoding="ascii")
    os.replace(tmp, req_path)  # the runner only ever sees a complete *.json

    def _withdraw() -> None:
        try:
            req_path.unlink()
        except OSError:
            pass

    try:
        r = run(["schtasks", "/run", "/tn", WAKE_TASK_NAME],
                capture_output=True, text=True, timeout=_WAKE_RUN_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        _withdraw()
        return {"woke": False, "why": f"schtasks /run failed: {e}"}
    if r.returncode != 0:
        _withdraw()  # never leave a request that fires whenever the task appears
        detail = ((r.stderr or r.stdout or "").strip().replace("\n", " "))[:120]
        return {"woke": False, "why": (f"task {WAKE_TASK_NAME} did not start (rc {r.returncode}: "
                                       f"{detail}); has the CEO run windows/register-org-tasks.ps1?")}

    res_path = res_dir / f"{req_id}.json"
    deadline = time.monotonic() + wait_s
    while True:
        if res_path.is_file():
            try:
                res = json.loads(res_path.read_text(encoding="ascii", errors="replace"))
            except ValueError:
                res = None
            if res is not None:
                try:
                    res_path.unlink()
                except OSError:
                    pass
                if res.get("exit") == 0:
                    return {"woke": True, "why": "keys sent to the verified tab"}
                return {"woke": False, "why": f"wake.ps1 exit {res.get('exit')}: {str(res.get('output', ''))[:120]}"}
        if time.monotonic() >= deadline:
            _withdraw()
            return {"woke": False, "why": f"no result from {WAKE_TASK_NAME} within {wait_s:g}s"}
        sleep(0.25)


def _attempt_wake_windows(session: str, label: str, log_prefix: str) -> bool:
    """attempt_wake's Windows body: same never-raise, same log lines. True only
    when wake_windows_tab reported that the keys went to the verified tab."""
    woke = False
    try:
        try:
            notify.info(f"[{log_prefix}] wake attempted: {session}")
        except Exception:
            pass
        r = wake_windows_tab(session, label)
        woke = r["woke"] is True
        try:
            notify.info(f"[{log_prefix}] wake {'succeeded' if r['woke'] else 'failed'}: {session}: {r['why']}")
        except Exception:
            pass
    except Exception as e:
        try:
            notify.info(f"[{log_prefix}] wake failed: {session}: {e}")
        except Exception:
            pass
    return woke


def _stuck_alert_path(role: str, session_id: str, locks_dir: Path | None = None) -> Path:
    base = locks_dir if locks_dir is not None else LOCKS_DIR
    return base / f".stuck-alert-{role}-{session_id}.json"


def _clear_stuck_room_alert(role: str, session_id: str, *, locks_dir: Path | None = None) -> None:
    try:
        _stuck_alert_path(role, session_id, locks_dir).unlink(missing_ok=True)
    except OSError:
        pass


def _notify_cto_stuck_room_once(
    role: str,
    session_id: str,
    aid: str | None,
    stuck_since: str,
    *,
    locks_dir: Path | None = None,
    sender_fn=None,
) -> bool:
    """Send ONE quiet fyi letter to CTO per (room, updatedAt) stall episode.

    Claims the episode marker BEFORE sending and never calls mail_wake.wake()
    so a busy/stuck recipient (including cto itself) can never self-wake in a loop.
    """
    target_room = f"{role}-{session_id}"
    marker = _stuck_alert_path(role, session_id, locks_dir)
    key = {"room": target_room, "since": stuck_since, "agent_id": aid or ""}
    try:
        if marker.is_file():
            existing = json.loads(marker.read_text(encoding="utf-8"))
            if (
                isinstance(existing, dict)
                and existing.get("since") == stuck_since
                and (existing.get("room") is None or existing.get("room") == target_room)
            ):
                return False
    except (OSError, ValueError):
        pass

    wrote_marker = False
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        tmp = marker.with_name(f"{marker.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(key), encoding="utf-8")
        os.replace(tmp, marker)
        wrote_marker = True
    except OSError:
        pass

    sent = False
    subj = f"Paseo room looks stuck: {target_room}"
    body = (
        f"[SYSTEM] Room {target_room} (agent {aid or 'unknown'}) was already 'running' "
        f"with updatedAt={stuck_since} (>20 min old) when a wake was queued.\n"
        "The wake message was queued only; the room was NOT reloaded automatically "
        "(a long tool call can look the same). Please inspect manually."
    )
    if sender_fn is not None:
        sent = bool(sender_fn("cto", subj, body))
    else:
        try:
            from lib import mailbox
            cto_sid = _active_session_id("cto", locks_dir)
            if cto_sid:
                mailbox.send(
                    "cto",
                    cto_sid,
                    body,
                    "system",
                    "paseo-wake",
                    kind="fyi",
                    subject=subj,
                    quiet=True,
                )
                sent = True
        except Exception as exc:  # noqa: BLE001
            try:
                notify.info(f"[paseo_wake] stuck-room alert failed: {type(exc).__name__}")
            except Exception:
                pass
    if not sent and wrote_marker:
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
    return sent


WAKE_RETRY_BACKOFF_S = (30, 90, 270)
WAKE_RETRY_REALERT_COOLDOWN_S = 3600
WAKE_RETRY_MAX_PER_TICK = 2
_WAKE_LOCAL = threading.local()
_SAFE_TARGET_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def last_wake_error() -> str:
    return str(getattr(_WAKE_LOCAL, "last_error", "") or "")


def _set_last_wake_error(msg: str | None) -> None:
    _WAKE_LOCAL.last_error = " ".join(str(msg or "").split())[:200]


def _wake_retry_path(role: str, session_id: str, locks_dir: Path | None = None) -> Path | None:
    r = str(role or "").strip()
    s = str(session_id or "").strip()
    if not _SAFE_TARGET_TOKEN_RE.fullmatch(r) or not _SAFE_TARGET_TOKEN_RE.fullmatch(s):
        return None
    base = locks_dir if locks_dir is not None else LOCKS_DIR
    return base / f".wake-retry-{r}-{s}.json"


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(path)


def clear_wake_retry(role: str, session_id: str, *, locks_dir: Path | None = None) -> None:
    path = _wake_retry_path(role, session_id, locks_dir)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def record_wake_failure(
    role: str,
    session_id: str,
    label: str,
    *,
    error: str = "",
    locks_dir: Path | None = None,
    now: float | None = None,
) -> dict | None:
    """Queue a bounded-backoff wake retry without ever re-depositing a letter."""
    if getattr(_WAKE_LOCAL, "in_retry", False):
        return None
    path = _wake_retry_path(role, session_id, locks_dir)
    if path is None:
        return None
    now_ts = time.time() if now is None else float(now)
    clean_err = " ".join(str(error or "").split())[:200] or "wake failed"
    clean_label = _safe_label(label)
    try:
        if path.is_file():
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                if existing.get("alerted_cto") is True:
                    alerted_at = float(existing.get("alerted_at") or existing.get("first_failed_at") or 0.0)
                    if (now_ts - alerted_at) < WAKE_RETRY_REALERT_COOLDOWN_S:
                        existing["last_error"] = clean_err
                        existing["label"] = clean_label
                        _write_json_atomic(path, existing)
                        return existing
                    # After 1h cooldown, a new failed wake starts a fresh retry round.
                else:
                    existing["last_error"] = clean_err
                    existing["label"] = clean_label
                    _write_json_atomic(path, existing)
                    return existing
    except (OSError, ValueError):
        pass
    rec = {
        "role": role,
        "sid": session_id,
        "label": clean_label,
        "attempts": 0,
        "max_attempts": len(WAKE_RETRY_BACKOFF_S),
        "first_failed_at": now_ts,
        "next_retry_at": now_ts + WAKE_RETRY_BACKOFF_S[0],
        "last_error": clean_err,
        "alerted_cto": False,
        "alerted_at": None,
    }
    try:
        _write_json_atomic(path, rec)
    except OSError:
        return None
    return rec


def _notify_cto_wake_failed_once(
    role: str,
    session_id: str,
    attempts: int,
    last_error: str,
    *,
    locks_dir: Path | None = None,
    sender_fn=None,
) -> bool:
    """Send ONE blocker letter to CTO after bounded wake retries are exhausted."""
    subj = f"Wake failed after {attempts} retries: {role}-{session_id}"
    body = (
        f"Automatic wake retries for {role}-{session_id} failed {attempts} time(s) "
        f"(last error: {last_error or 'unknown'}).\n"
        "The original letter is already safely in the recipient mailbox (not duplicated). "
        "Please check the target session and host load."
    )
    if sender_fn is not None:
        return bool(sender_fn("cto", subj, body))
    try:
        from lib import mailbox
        from tools import mail_wake
        cto_sid = _active_session_id("cto", locks_dir)
        if not cto_sid:
            return False
        mailbox.send("cto", cto_sid, body, "system", "wake-retry", kind="blocker", subject=subj)
        try:
            mail_wake.wake(f"cto-{cto_sid}", "WAKE-RETRY")
        except Exception:
            pass
        return True
    except Exception as exc:  # noqa: BLE001
        try:
            notify.info(f"[wake_retry] blocker alert failed: {type(exc).__name__}")
        except Exception:
            pass
        return False


def _has_unread_letters(role: str, sid: str, *, inbox_root: Path | None = None) -> bool | None:
    """Return True if unread letters exist, False if empty (already read), None if unreadable."""
    try:
        from lib import mailbox
        letters = mailbox.peek(role, sid, root=inbox_root) if inbox_root is not None else mailbox.peek(role, sid)
        return bool(letters)
    except Exception:  # noqa: BLE001 -- unreadable mailbox retries normally
        return None


def process_wake_retries(
    *,
    locks_dir: Path | None = None,
    inbox_root: Path | None = None,
    now: float | None = None,
    max_per_tick: int = WAKE_RETRY_MAX_PER_TICK,
    wake_fn=None,
    alert_fn=None,
    has_unread_fn=None,
) -> list[dict]:
    """Retry due failed wakes with bounded backoff (oldest next_retry_at first, capped per tick);
    skip and clear if recipient inbox is already empty; send ONE CTO blocker on exhaustion."""
    base = locks_dir if locks_dir is not None else LOCKS_DIR
    if not base.is_dir():
        return []
    now_ts = time.time() if now is None else float(now)
    due: list[tuple[float, Path, dict]] = []
    for path in sorted(base.glob(".wake-retry-*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or rec.get("alerted_cto") is True:
            continue
        role = str(rec.get("role") or "")
        sid = str(rec.get("sid") or "")
        if not role or not sid:
            continue
        next_at = float(rec.get("next_retry_at") or 0.0)
        if now_ts < next_at:
            continue
        due.append((next_at, path, rec))
    due.sort(key=lambda item: (item[0], str(item[1])))

    outcomes: list[dict] = []
    wakes_attempted = 0
    cap = max(1, int(max_per_tick))
    for _next_at, path, rec in due:
        role = str(rec.get("role") or "")
        sid = str(rec.get("sid") or "")
        label = str(rec.get("label") or "MAIL")

        # Skip retry if the recipient already read the letter (e.g., timed-out send actually queued).
        unread = (
            has_unread_fn(role, sid)
            if has_unread_fn is not None
            else _has_unread_letters(role, sid, inbox_root=inbox_root)
        )
        if unread is False:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                notify.info(f"[wake_retry] cleared (inbox empty): {role}-{sid}")
            except Exception:
                pass
            outcomes.append({"target": f"{role}-{sid}", "outcome": "cleared_empty", "attempts": int(rec.get("attempts") or 0), "error": "", "alerted_cto": False})
            continue

        if wakes_attempted >= cap:
            break
        wakes_attempted += 1

        _WAKE_LOCAL.in_retry = True
        _set_last_wake_error("")
        try:
            if wake_fn is not None:
                ok = bool(wake_fn(role, sid, label))
            elif role == PM_ROLE:
                ok = bool(paseo_wake(role, sid, label, "wake_retry"))
            else:
                from tools import send_to_cxo
                ok = bool(send_to_cxo.attempt_wake(role, sid, label))
        except Exception as exc:  # noqa: BLE001
            _set_last_wake_error(f"{type(exc).__name__}: {str(exc)[:120]}")
            ok = False
        finally:
            _WAKE_LOCAL.in_retry = False

        attempts = int(rec.get("attempts") or 0) + 1
        max_attempts = max(1, int(rec.get("max_attempts") or len(WAKE_RETRY_BACKOFF_S)))
        if ok:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                notify.info(f"[wake_retry] recovered: {role}-{sid} after {attempts} retry(ies)")
            except Exception:
                pass
            outcomes.append({"target": f"{role}-{sid}", "outcome": "recovered", "attempts": attempts, "error": "", "alerted_cto": False})
            continue

        err = last_wake_error() or str(rec.get("last_error") or "wake failed")
        rec["attempts"] = attempts
        rec["last_error"] = err
        if attempts >= max_attempts:
            alerted = _notify_cto_wake_failed_once(
                role, sid, attempts, err, locks_dir=base, sender_fn=alert_fn
            )
            rec["alerted_cto"] = alerted
            rec["alerted_at"] = now_ts if alerted else None
            rec["next_retry_at"] = now_ts + WAKE_RETRY_BACKOFF_S[-1]
            try:
                _write_json_atomic(path, rec)
            except OSError:
                pass
            try:
                notify.info(f"[wake_retry] exhausted ({attempts}/{max_attempts}): {role}-{sid}: {err}; alerted_cto={alerted}")
            except Exception:
                pass
            outcomes.append({"target": f"{role}-{sid}", "outcome": "exhausted", "attempts": attempts, "error": err, "alerted_cto": alerted})
        else:
            delay = WAKE_RETRY_BACKOFF_S[min(attempts, len(WAKE_RETRY_BACKOFF_S) - 1)]
            rec["next_retry_at"] = now_ts + delay
            try:
                _write_json_atomic(path, rec)
            except OSError:
                pass
            try:
                notify.info(f"[wake_retry] retry {attempts}/{max_attempts} failed: {role}-{sid}: {err} (next in {delay}s)")
            except Exception:
                pass
            outcomes.append({"target": f"{role}-{sid}", "outcome": "retrying", "attempts": attempts, "error": err, "alerted_cto": False})
    return outcomes


def paseo_wake(role: str, session_id: str, label: str, log_prefix: str) -> bool | None:
    """The wake of a session that runs inside Paseo: it has no pane, so the marker
    is queued in its chat. None for every other session (no claim file, nothing is
    asked): wake it as before. Every wake path asks this first. Never raises.

    If the room was already 'running' with updatedAt older than 20 min, logs
    `queued, room looks stuck since <time>` instead of `wake succeeded` and sends
    ONE blocker letter to CTO per room per stall (never reloads automatically).
    """
    msg = _WAKE_MARKER_TEMPLATE.format(label=_safe_label(label))
    stuck_since: str | None = None
    aid: str | None = None
    wake_err: str | None = None
    try:
        from tools import paseo_ph  # noqa: PLC0415
        # Respect tests that monkeypatch paseo_ph.wake directly.
        if hasattr(paseo_ph, "wake_detail") and getattr(paseo_ph, "wake", None) is getattr(paseo_ph, "_DEFAULT_WAKE", None):
            detail = paseo_ph.wake_detail(session_id, msg, role=role)
            if detail is None:
                return None
            woke = bool(detail.get("woke"))
            stuck_since = detail.get("stuck_since")
            aid = detail.get("agent_id")
            wake_err = detail.get("error")
        else:
            woke = paseo_ph.wake(session_id, msg, role=role)
            if woke is False:
                wake_err = "paseo wake returned False"
    except Exception:  # noqa: BLE001
        return None
    if woke is not None:
        try:
            if woke and stuck_since:
                _set_last_wake_error("")
                clear_wake_retry(role, session_id)
                notify.info(
                    f"[{log_prefix}] queued, room looks stuck since {stuck_since}: {role}-{session_id}"
                )
                _notify_cto_stuck_room_once(role, session_id, aid, stuck_since)
            elif woke:
                _set_last_wake_error("")
                clear_wake_retry(role, session_id)
                _clear_stuck_room_alert(role, session_id)
                notify.info(f"[{log_prefix}] wake succeeded (paseo): {role}-{session_id}")
            else:
                err_txt = " ".join(str(wake_err or "paseo send failed").split())[:200]
                _set_last_wake_error(err_txt)
                notify.info(f"[{log_prefix}] wake failed (paseo): {role}-{session_id}: {err_txt}")
                record_wake_failure(role, session_id, label, error=err_txt)
        except Exception:
            pass
    return woke


def attempt_wake(session: str | None, label: str, log_prefix: str, *,
                  send_fn=_wake_tmux_send) -> bool:
    """Best-effort attention nudge for a just-delivered letter's recipient.
    The one hard rule (task-cf325742): NOTHING from this step may
    propagate or change the caller's notion of success -- no tmux session,
    a tmux error, a timeout, anything. The mailbox write already succeeded
    before this is ever called; this is strictly on top of it.

    Returns True only when the nudge reached a live session (every tmux call
    exited 0; on Windows, wake.ps1 reported keys sent to the verified tab).
    False for everything else: no session, not live, a tmux error, a timeout.
    The value is information for a caller that wants to report the wake
    (tools/node_dispatch.py does); a caller that ignores it behaves exactly as
    before, and False never means the letter was not delivered.

    `session` is already resolved by the caller -- each send_to_*.py file
    has its own logic for that (task row lookup for DEVs,
    `tools.session_name.lock_basename()` for C-level sessions). Does
    nothing (silently) if `session` is falsy or not live -- the letter is
    already queued; there's just no live process to poke right now.

    `log_prefix` names the caller in `state/logs/*.log` lines (e.g.
    "send_to_cxo") so a human watching the log can still tell which
    direction a wake came from.

    `send_fn` defaults to this module's own `_wake_tmux_send`, but every
    current caller passes its OWN imported reference explicitly
    (`send_fn=_wake_tmux_send`, resolved in the CALLER's own module
    globals) -- Python resolves a bare name via the *defining* module's
    globals, never the caller's, so without this indirection a test that
    monkeypatches e.g. `tools.send_to_worker._wake_tmux_send` would silently
    have no effect on what actually runs.
    """
    if not session:
        return False
    # W3.5 win32 branch -- additive; everything after the end marker is unchanged.
    if _is_windows():
        return _attempt_wake_windows(session, _safe_label(label), log_prefix)
    # end W3.5 win32 branch
    try:
        if not tmux_session.has_session(session):
            try:
                notify.info(f"[{log_prefix}] wake skipped (no live session): {session}")
            except Exception:
                pass
            return False
        try:
            notify.info(f"[{log_prefix}] wake attempted: {session}")
        except Exception:
            pass
        marker = _WAKE_MARKER_TEMPLATE.format(label=_safe_label(label))
        send_fn(session, marker)
        try:
            notify.info(f"[{log_prefix}] wake succeeded: {session}")
        except Exception:
            pass
        return True
    except Exception as e:
        try:
            notify.info(f"[{log_prefix}] wake failed: {session}: {e}")
        except Exception:
            pass
        return False
