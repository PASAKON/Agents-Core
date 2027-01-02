"""C-level cross-talk: queue a message into another C-level's mailbox.

The sender (typically CTO/CMO/CGO/CFO/COO acting on a request from CEO)
needs to ask a sibling C-level to do something (e.g. CTO → CFO for a
budget approval, CMO → CGO for an attribution check). This mirrors
`tools/send_to_worker.py` but targets C-level boxes identified by role +
session id (recorded by `scripts/cxo-claude.sh` in
`state/locks/<role>-active`).

Task task-de2cdc15 (CEO directive 2026-08-14, option A: queue only, no
wake attempt). `send()` used to type the message into a live terminal --
tmux-first, iTerm-fallback (GH #69) -- and that typing path is exactly
what failed silently three different ways in one day: GH #69 itself
(bytes landed in the *sender's own* session, `didSend` still true), a
swallowed Enter that left messages sitting unsubmitted in the composer,
and key-encoding differences that did nothing without raising. "Text is
on screen" was being read as "the message arrived" -- it is not the same
claim, and no fallback chain fixes that, because a fallback that can
silently misdeliver is worse than no fallback. `send()` now writes the
message into the recipient's `lib.mailbox` box and returns success on
that write alone; it no longer depends on tmux or iTerm succeeding.

Task task-cf325742 (CEO directive 2026-08-14, "Option B" layered on top
of the queue-only mailbox that same day) adds a best-effort wake nudge
after the mailbox write: if the target has a live tmux session, `send()`
sends a short content-free marker + Enter so its `UserPromptSubmit` hook
fires and drains the letter on its own, instead of the sender polling or
retyping the message. The nudge never carries the message body, never
raises, and never changes `send()`'s return value -- see `_attempt_wake()`
below. `spawn()` is untouched; it already types into a brand-new tab by
necessity and is a separate code path this task did not touch.

The message is prefixed with `[<SENDER-ROLE>]:` so the receiving
C-level (and any onlooking human) can tell who is talking.

Usage:
    python -m tools.send_to_cxo <role> "<message>"
    python -m tools.send_to_cxo cfo "ขอ budget $500 สำหรับ FB ads campaign X"
    python -m tools.send_to_cxo --from cgo cfo "ROAS hit 4.2 — request +$1k uplift"
    python -m tools.send_to_cxo --spawn cfo "budget review needed"

`<role>` = target C-level (cto|cmo|cgo|cfo|coo|cawo -- the `c_level` roster in
policies/agents.yaml, via lib/roles.py).
Sender role auto-detected from $CXO_ROLE env when invoked from within a
C-level chat tab. A process with no identity is refused (exit 4); "CEO" only
for the CEO's marked command (tools/agent_transport.py, CEO_MARKER).

--spawn (default OFF for Phase 2): open a new ephemeral iTerm tab for
the request instead of typing into the primary tab. Dedupe-checked:
reuses an alive tab with same topic-slug if created within 10 minutes.

Routing guard (CEO 2026-08-14):
  a) Max 3 delegation hops, originator counted as level 1.
  b) A session may reply ONLY to whoever spawned it -- "ตัวที่ Spawn
     อะไรมา เป็นเจ้าของคนๆ นั้น Reply ได้เฉพาะเจ้าของ". Stated once: a
     session may send only to its OWNER, or to a session it spawned
     ITSELF. Everything else is refused.
  c) The ORIGINATOR of a chain owns the outcome. If you ask another
     C-level to do something and it goes wrong, YOU are accountable --
     delegating a request never transfers responsibility for it.
  d) Every hop is logged (lib.notify -> state/logs/cto*.log) so the CEO
     can see the whole chain. No approval gate, but never invisible.

Ownership is RECORDED at spawn time and resolved from that record, never
from the message envelope -- a lost or edited envelope must not be able
to unlock a direct reply. See `authorize()` below for the two stores this
reuses (tasks.owner_cto/owner_role for DEVs, a state/locks/ sidecar file
for ephemeral C-level sessions) and why neither needed a new DB column.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import db
from lib import delegation_audit
from lib import mailbox
from lib import mesh
from lib import notify
from lib.config import display_for, is_c_level, self_host
from lib.roles import PH_ROLE, PM_ROLE, SINGLETON_ROLES, c_level_roles, singleton_refusal
from tools import agent_transport, session_name, tmux_session
from tools.agent_transport import (
    CEO_IDENTITY,
    Identity,
    _resolve_sender_role,
    _wake_tmux_send,
    current_identity,
)

ROOT = Path(__file__).resolve().parent.parent
LOCKS_DIR = ROOT / "state" / "locks"


def _active_session_id(role: str) -> str | None:
    """Return the most-recent C-level session id for `role`, or None.

    Thin wrapper around `tools.agent_transport._active_session_id` --
    passes this module's own `LOCKS_DIR` explicitly (rather than letting
    the shared function fall back to its own) so tests that isolate this
    module's `LOCKS_DIR` (several do -- e.g. `runners/mac_agent.py`'s
    relay tests) keep working unchanged.
    """
    return agent_transport._active_session_id(role, LOCKS_DIR)


# ---------------------------------------------------------------------------
# Ownership + routing guard (Gap 3)
# ---------------------------------------------------------------------------
#
# Two independent, already-existing stores are reused -- neither needed a
# new DB column (IRON §30 / ADR 0008 "extend before create"):
#
#   * DEV ownership: `tasks.owner_role` / `tasks.owner_cto` (lib/db.py).
#     Stamped by create_task for every DEV task regardless of which
#     C-level created it. Untouched here, just read.
#
#   * C-level session ownership: `c_level_sessions` has no spawner-of
#     column and may not gain one, so an ephemeral C-level tab's spawner
#     is recorded as a plain sidecar file next to that session's existing
#     .lock/.winid/.tty/.uuid/.topic files in state/locks/ --
#     `<role>-<session_id>.spawned_by`, written once, at spawn time, by
#     the spawning call itself (`record_spawn`, called from `spawn()`).
#
# A PRIMARY session -- one launched directly (cto-claude.sh / cxo-claude.sh
# with no --session override), never reached through `spawn()` -- has no
# such file. That absence IS the root case: "no recorded owner" means
# "reports directly to the CEO", and any two root C-levels may message
# each other freely as peers -- the routine "CTO asks CFO for budget
# approval" case `send()` exists for. The 3-hop cap and reply-to-owner-only
# rule bite once a hop has actually gone through `spawn()`.
#
# Depth is NEVER trusted from an inbound envelope's own hop counter --
# `authorize()` takes no envelope/message argument at all. It recomputes
# depth by walking the recorded-ownership chain each time, so a forged or
# stripped envelope cannot buy a deeper reach than the real chain allows.
# The chain string in a refusal/log line exists purely for a human to read.

MAX_HOPS = 3

# Identity, CEO_IDENTITY -- moved to tools/agent_transport.py (task
# task-eb0d9863), imported above. Kept accessible as `tools.send_to_cxo.
# Identity` / `.CEO_IDENTITY` via that import for external callers
# (runners/relay_mcp_server.py imports `Identity` from here).


def _spawn_record_path(role: str, session_id: str) -> Path:
    return LOCKS_DIR / f"{role}-{session_id}.spawned_by"


def record_spawn(spawner: Identity, target_role: str, target_session_id: str) -> None:
    """Persist that `spawner` spawned the ephemeral C-level session
    (target_role, target_session_id). Called exactly once, at spawn time,
    by `spawn()` -- never inferred later from a message."""
    LOCKS_DIR.mkdir(parents=True, exist_ok=True)
    _spawn_record_path(target_role, target_session_id).write_text(
        f"{spawner.kind}:{spawner.role}:{spawner.session_id or ''}"
    )


def _owner_of(identity: Identity) -> Identity | None:
    """Recorded owner of `identity`, or None if it is a root (CEO-owned)
    identity: a primary C-level session never reached through `spawn()`,
    or a DEV task with no owner_cto on record. The secretary is root-tier
    by definition (task-18241f1d): it is the CEO's proxy, so it must never
    fall through to the C-level `.spawned_by` lookup below -- an identity
    that merely *behaves like* a root C-level is exactly the impersonation
    shape this guard exists to prevent."""
    if identity.kind in ("ceo", "secretary"):
        return None
    if identity.kind == "dev":
        t = db.get_task(identity.session_id) if identity.session_id else None
        if not t or not t.get("owner_cto"):
            return None
        return Identity("cxo", t.get("owner_role") or "cto", t["owner_cto"])
    # kind == "cxo"
    if not identity.session_id:
        return None
    p = _spawn_record_path(identity.role, identity.session_id)
    if not p.exists():
        return None
    if identity.role == PH_ROLE and not _trusted_record(p):
        return None  # fails closed: a Project Head with no owner can send nothing
    parts = p.read_text().strip().split(":", 2)
    if len(parts) != 3:
        return None
    kind, role, sid = parts
    return Identity(kind, role, sid or None)


def _trusted_record(path: Path) -> bool:
    """A Project Head's owner record counts only when root or this process's
    own user wrote it. state/locks is group-writable (the secretary's group),
    and the record decides who a Project Head reports to. No euid (Windows):
    no such group, trusted."""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return True
    try:
        return path.stat().st_uid in (0, geteuid())
    except OSError:
        return False


def _chain(identity: Identity) -> list[Identity]:
    """[root, ..., identity] by walking recorded ownership upward. Always
    terminates: spawning mints a fresh session/task id every time, so the
    ownership graph is a DAG -- the cycle guard is defensive only."""
    chain = [identity]
    seen = {(identity.kind, identity.role, identity.session_id)}
    cur = identity
    while True:
        owner = _owner_of(cur)
        if owner is None:
            break
        key = (owner.kind, owner.role, owner.session_id)
        if key in seen:
            break
        seen.add(key)
        chain.append(owner)
        cur = owner
    chain.reverse()
    return chain


def _chain_str(identity: Identity) -> str:
    return " -> ".join(i.label() for i in _chain(identity))


# current_identity() -- moved to tools/agent_transport.py (task
# task-eb0d9863), imported above.


def authorize(sender: Identity, target_role: str, target_session_id: str | None,
              *, spawning: bool) -> None:
    """Raise PermissionError if `sender` may not reach (target_role,
    target_session_id). Silent return means allowed.

    Rule, stated once: a session may send only to its OWNER, or to a
    session it spawned ITSELF. A root sender (no recorded owner -- a
    primary session, never reached through `spawn()`) additionally gets
    the peer exception: any primary C-level may reach any other C-level's
    primary session -- level 1 talking to level 1, not a delegation chain.

    The secretary (SomPong) is NOT a C-level and has its own explicit
    entry here (task-18241f1d): it is the CEO's designated proxy -- the
    Telegram channel that relays orders the CEO typed, via
    runners/relay_mcp_server.py. It may reach any C-level primary session,
    and every such send is attributed secretary/sompong in the letter's
    structured `from` plus "[CEO via SomPong] " in the body. Deliberately
    its own branch, never a dressed-up C-level identity: impersonation is
    the one thing this guard exists to prevent.
    """
    if sender.kind == "pm" and sender.role == PM_ROLE:
        if spawning:
            raise PermissionError(f"refused: {sender.label()} cannot start a session")
        if is_c_level(target_role) and target_role != "ceo":
            return
        raise PermissionError(
            f"refused: {sender.label()} may message C-level sessions only, not {target_role}"
        )
    if sender.kind == "cxo" and sender.role == PH_ROLE:
        # CEO Q-20261226-1513-4331: a Project Head never starts a session, and
        # may send to ANY live C-level (cto, cmo, coo/cos, cfo, cgo; never ceo),
        # never to another lane's PH or worker.
        owner = _owner_of(sender)
        if owner is None:
            raise PermissionError(
                f"refused: {sender.label()} has no recorded owner "
                f"({_spawn_record_path(PH_ROLE, sender.session_id or '?').name}); a Project "
                f"Head reports only to the C-level that started it (scripts/spawn-ph.sh)")
        if spawning:
            raise PermissionError(f"refused: {sender.label()} cannot start a session (plan §3.2)")
        if (is_c_level(target_role) and target_role != "ceo") or target_role == PM_ROLE:
            if target_role == PM_ROLE:
                return
            if target_session_id is None:
                return
            if target_role == owner.role and (owner.session_id is None or target_session_id == owner.session_id):
                return
            active_sid = _active_session_id(target_role)
            if active_sid is None or target_session_id == active_sid:
                return
            raise PermissionError(
                f"refused: {sender.label()} may message only the active {display_for(target_role)} "
                f"session (#{active_sid}), not #{target_session_id}. Chain: {_chain_str(sender)}")
        raise PermissionError(
            f"refused: {sender.label()} may message C-level sessions only, "
            f"not {target_role}. Chain: {_chain_str(sender)}")
    if sender.kind == "secretary":
        # Enforce exactly what the docstring above promises: the CEO's
        # proxy may reach a C-level target, and nothing else — not a DEV
        # task, not a level-2 child, no target at all. The only current
        # constructor of a secretary Identity (relay_to_session, on either
        # host) validates target_role first, but "the only caller checks"
        # is one refactor away from false, and this is the authorization
        # function, reachable from Telegram.
        if not is_c_level(target_role):
            raise PermissionError(
                f"refused: the secretary (CEO proxy) may reach C-level "
                f"sessions only, not {target_role!r}"
            )
        return
    if target_role == PH_ROLE and sender.kind == "cxo" and not spawning:
        # A Project Head takes briefs from its own lane (and the CEO); another
        # lane's C-level would get no answer, because the PH replies only to
        # its owner's lane. A PH with no owner record takes none.
        ph_owner = (_owner_of(Identity("cxo", PH_ROLE, target_session_id))
                    if target_session_id else None)
        if ph_owner is None or ph_owner.role != sender.role:
            raise PermissionError(
                f"refused: {sender.label()} may brief only a Project Head of its own lane; "
                f"Project Head #{target_session_id or '?'} belongs to "
                f"{display_for(ph_owner.role) if ph_owner else 'no lane on record'}")
    owner = _owner_of(sender)
    if owner is None:
        return  # root: free peer messaging, and free to spawn a level-2 child
    if spawning:
        chain = _chain(sender)
        if any(i.kind == "cxo" and i.role == PH_ROLE for i in chain):
            # A Project Head's worker is two hops down, so the hop cap alone
            # would let it start a C-level session (plan §3.2: a PH and
            # everything under it starts no session).
            raise PermissionError(
                f"refused: {sender.label()} works under a Project Head; nothing under a "
                f"Project Head starts a session (plan §3.2). Chain: {_chain_str(sender)}")
        depth = len(chain) + 1
        if depth > MAX_HOPS:
            raise PermissionError(
                f"refused: hop {depth} exceeds max {MAX_HOPS} delegation "
                f"levels. Chain: {_chain_str(sender)} -> <new {target_role}>"
            )
        return
    target_label = (
        f"{display_for(target_role) if is_c_level(target_role) else target_role}"
        + (f"#{target_session_id}" if target_session_id else "")
    )
    if not (owner.role == target_role
            and (target_session_id is None or owner.session_id == target_session_id)):
        raise PermissionError(
            f"refused: {sender.label()} may reply only to its owner "
            f"{owner.label()}, not {target_label}. Chain: {_chain_str(sender)}"
        )


def _log_hop(sender: Identity, target_role: str, target_session_id: str | None) -> None:
    """One line per hop so the CEO can see the whole chain (rule d).
    Best-effort: a logging failure must never block a delivered message."""
    target_label = (
        f"{display_for(target_role) if is_c_level(target_role) else target_role}"
        + (f"#{target_session_id}" if target_session_id else "")
    )
    try:
        notify.info(f"[send_to_cxo] {_chain_str(sender)} -> {target_label}")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Wake nudge (task-cf325742, CEO 2026-08-14, "Option B" layered on the
# queue-only mailbox task-de2cdc15 shipped earlier the same day)
# ---------------------------------------------------------------------------
#
# The letter is already durable the instant mailbox.send() returns -- that
# happens before any of this runs. Everything below is strictly an
# attention-getter for a live recipient process; its only job is to make
# that process take its next turn on its own instead of the sender sitting
# there polling/nudging. `send()`'s success is unconditional on any of this
# working -- see `_attempt_wake()`.
#
# `_WAKE_MARKER_TEMPLATE`, `_wake_tmux_send()`, and the generic wrap/log/
# never-raise logic all moved to tools/agent_transport.py's `attempt_wake()`
# (task task-eb0d9863) -- it's the ONE shared implementation now, used by
# all 3 send_to_*.py files. `attempt_wake()` below just resolves (role,
# session_id) to a tmux session name (this direction's own logic) and
# delegates the nudge itself.


def attempt_wake(role: str, session_id: str, label: str) -> bool:
    """Best-effort attention nudge for the just-delivered letter's
    recipient. The one hard rule (task-cf325742): NOTHING from this step
    may propagate or change the caller's notion of success -- no tmux
    session, a tmux error, a timeout, anything. The mailbox write already
    succeeded before this is ever called; this is strictly on top of it.

    Public since task-18241f1d: this is the org's ONE wake implementation
    (settle delay + rescue Enter, the GH #70 workaround).
    runners/relay_mcp_server.py imports it instead of copying the
    sequence -- a second copy would drift the moment GH #70 gets a real
    resolution.

    Resolves (role, session_id) to its tmux session name via
    `tools.session_name.tmux_name()` (SomPong's is `sompong`, not `coo-<id>`)
    and delegates the actual nudge to
    `tools.agent_transport.attempt_wake()`. `send_fn=_wake_tmux_send` is
    passed explicitly -- this module's own imported reference, resolved in
    THIS module's globals -- so a test that monkeypatches
    `tools.send_to_cxo._wake_tmux_send` is still honored (see
    `agent_transport.attempt_wake`'s docstring for why that indirection is
    needed).

    Returns `agent_transport.attempt_wake`'s bool (True only when the nudge
    reached a live tmux session). tools/node_dispatch.py reports it as
    `woke`; every other caller ignores it, and False never means the letter
    was not delivered.
    """
    woke = agent_transport.paseo_wake(role, session_id, label, "send_to_cxo")
    if woke is not None:
        return woke
    session = session_name.tmux_name(role, session_id)
    return agent_transport.attempt_wake(session, label, "send_to_cxo", send_fn=_wake_tmux_send)


# Back-compat alias (task-18241f1d): existing callers and tests reference
# the old private name; both names must stay the SAME function object so a
# monkeypatch on either is observed by every caller.
_attempt_wake = attempt_wake


def _report_wakes_immediately(sender: Identity, kind: str | None) -> bool:
    """Workers (Identity kind 'dev'/'worker') and Project Heads reporting back must wake their recipient at once (O-20261226-2230-765f)."""
    return kind == "report" and (sender.role == PH_ROLE or sender.kind in ("dev", "worker"))


_LAST_WAKE_LOCAL = threading.local()


def _set_last_wake_status(status: str | None, error: str = "") -> None:
    _LAST_WAKE_LOCAL.status = status
    _LAST_WAKE_LOCAL.error = " ".join(str(error or "").split())[:160]


def last_wake_status() -> tuple[str | None, str]:
    """Return `(status, error)` from this thread's last `wake_for_letter()` call.
    `status` is `'ok'`, `'held'`, `'failed'`, or `None` when no local wake ran."""
    return getattr(_LAST_WAKE_LOCAL, "status", None), str(getattr(_LAST_WAKE_LOCAL, "error", "") or "")


def wake_for_letter(role: str, session_id: str, label: str, prio: str = "normal",
                    kind: str | None = None, *, force_wake: bool = False) -> bool | None:
    """The wake for a just-written letter. `kind` is `mailbox.letter_kind` of it:
    fyi and report never wake a C-level box (flag on or off), the letter waits
    for its next prompt, unless `force_wake=True` (PH/worker `report` senders).
    Flag off, anything else is `_attempt_wake()`, every time. On,
    `lib.mailbox.wake_due()` decides: an urgent letter wakes at once, a normal
    one waits until 3 are waiting or the oldest has waited ORG_WAKE_DEBOUNCE_S,
    and tools/mail_wake_sweep.py fires that late wake.
    Returns None when the wake was held back; otherwise what `_attempt_wake()`
    returned. Never raises."""
    if not force_wake:
        try:
            if not mailbox.wake_due(role, session_id, prio, kind=kind):
                _set_last_wake_status("held", "debounce or fyi/report")
                try:
                    notify.info(f"[send_to_cxo] wake held (debounce or fyi/report): {role}-{session_id}")
                except Exception:
                    pass
                return None
        except Exception:
            pass
    agent_transport._set_last_wake_error("")
    woke = _attempt_wake(role, session_id, label)
    if woke:
        _set_last_wake_status("ok", "")
    else:
        _set_last_wake_status("failed", agent_transport.last_wake_error() or "wake failed")
    if mailbox.envelope_on():
        mailbox.note_wake(role, session_id)
    return woke


def _envelope_kw(subject: str | None, **extra) -> dict:
    """Keyword args for mailbox.send: the envelope fields when the flag is on,
    none when it is off, so a flag-off call is exactly the call it was."""
    return {"subject": subject, **extra} if mailbox.envelope_on() else {}


# The kinds a session may put on a letter: every envelope kind but "order".
# An order is the CEO's, made only by relay_to_session, whose sender is pinned
# server-side (lib/mailbox.py, org restructure P1 security pass 83d0b315).
SENDER_KINDS = tuple(k for k in mailbox.KINDS if k != "order")


def check_kind_prio(kind: str | None, prio: str | None) -> None:
    """Refuse a kind or prio the letter cannot carry, before anything is
    written, flag on or off (off, a valid pair is accepted and ignored)."""
    if kind == "order":
        raise ValueError("kind 'order' is the CEO's: only relay_to_session makes one. "
                         f"Use one of {', '.join(SENDER_KINDS)}")
    if kind and kind not in SENDER_KINDS:
        raise ValueError(f"unknown letter kind {kind!r}; one of {', '.join(SENDER_KINDS)}")
    if prio and prio not in mailbox.PRIOS:
        raise ValueError(f"unknown letter prio {prio!r}; one of {', '.join(mailbox.PRIOS)}")


def _remote_kind_note(kind: str | None, prio: str | None) -> str:
    """The warning a sender sees when a kind or prio cannot travel: the hub's
    `letters` table has no kind and prio columns yet (lib/db._LETTERS_MIGRATION),
    so the far side files it as message/normal (node_dispatch._write_clevel_letter)."""
    if not mailbox.envelope_on() or not (kind or prio) or db.letters_carry_kind():
        return ""
    return "\nwarning: kind and prio do not reach another host; it is filed as message/normal"


def _subject_note(subject: str | None, message: str) -> str:
    """The warning a sender sees when envelope mail stood the message's first
    80 characters in for a missing subject; empty otherwise."""
    if not mailbox.envelope_on():
        return ""
    warning = mailbox.resolve_subject(subject, message)[1]
    return f"\nwarning: {warning}" if warning else ""


# ---------------------------------------------------------------------------
# Spawn-path helpers (--spawn flag, Phase 2)
# ---------------------------------------------------------------------------

def _make_topic_slug(message: str) -> str:
    """First 30 chars of message lowercased → kebab slug, ≤30 chars.

    Non-Latin messages (Thai is the org's working language) strip to an
    empty slug — every such request would then dedupe-collide with every
    other one for the same role within 10 minutes and get typed into the
    wrong tab. Fall back to a content hash so distinct topics stay distinct."""
    raw = message[:30].lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")[:30]
    if not slug:
        digest = hashlib.sha1(message.strip().encode("utf-8")).hexdigest()[:8]
        slug = f"t-{digest}"
    return slug


def _get_live_winids() -> set[str]:
    """Return the set of live iTerm2 window ids as strings."""
    r = subprocess.run(
        ["osascript", "-e", 'tell application "iTerm2" to return id of windows'],
        capture_output=True, text=True,
    )
    if r.returncode != 0 or not r.stdout.strip():
        return set()
    return set(r.stdout.strip().replace(" ", "").split(","))


def _spawn_new_ephemeral(
    role: str, session_id: str, tab_title: str, initial_text: str
) -> None:
    """Open a new iTerm window running a REAL tmux-backed cxo-claude.sh
    session for role/session -- mirrors scripts/spawn-cxo.sh's own spawn
    shape (`tmux new-session -A` run directly as the fresh tab's foreground
    command, so the pty is tmux-attached from the first second, exactly
    like every other C-level session) instead of the old bare, iTerm-only,
    phone-unreachable process this replaces (task-093a3939). Running
    `tmux new-session -A` as the tab's own command -- not a separate
    detached-create-then-attach step -- also avoids reintroducing a race:
    cxo-claude.sh's own winid capture (~line 191) polls `#{client_tty}`
    expecting a client already attached, which only holds true if the pty
    the launcher script is running is itself the attached client.

    `initial_text` reaches the new session via `--initial-prompt`, which
    scripts/cxo-claude.sh now passes straight through to `claude` as its
    final positional argv -- auto-submitted the instant the process
    starts, zero keypresses (task-093a3939), the same mechanism
    runners/worker_init.py's kickoff already uses. It travels as a literal
    line in the temp RUN_FILE below, never as an AppleScript string, so
    Unicode / special chars in it need no AppleScript escaping -- only the
    one shell-quoting layer `_sh_sq` protects.
    """
    def _sh_sq(s: str) -> str:
        return "'" + s.replace("'", "'\"'\"'") + "'"

    cxo_sh = str(ROOT / "scripts" / "cxo-claude.sh")
    tmux_name = session_name.lock_basename(role, session_id)
    run_cmd = " ".join([
        f"export CXO_SESSION_ID={_sh_sq(session_id)}",
        "&&",
        "exec", "bash", _sh_sq(cxo_sh),
        "--role", role,
        "--session", _sh_sq(session_id),
        "--tab-title", _sh_sq(tab_title),
        "--initial-prompt", _sh_sq(initial_text),
    ])

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".sh", delete=False, dir="/tmp"
    ) as tmp:
        tmp.write("#!/usr/bin/env bash\n")
        tmp.write(run_cmd + "\n")
        run_file = tmp.name
    os.chmod(run_file, 0o755)

    chat_cmd = (
        f"{tmux_session.tmux_bin()} new-session -A -s {_sh_sq(tmux_name)} "
        f"-c {_sh_sq(str(ROOT))} bash {_sh_sq(run_file)}"
    )

    title_as = tab_title.replace("\\", "\\\\").replace('"', '\\"')
    script = f'''
tell application "iTerm"
  set newWindow to (create window with default profile)
  tell newWindow
    tell current session of current tab
      set name to "{title_as}"
      write text "{chat_cmd}"
    end tell
  end tell
end tell
'''
    try:
        subprocess.run(["osascript", "-e", script], check=True)
    except Exception:
        try:
            os.unlink(run_file)
        except OSError:
            pass
        raise


def _audit_wake_outcome() -> tuple[str, str]:
    status, detail = last_wake_status()
    if status == "ok":
        return "ok", "wake_succeeded"
    if status == "held":
        return "wake_held", "wake_held_debounce_or_fyi"
    if status == "failed":
        low = (detail or "").lower()
        if "timeout" in low or "timed out" in low:
            return "wake_failed", "wake_reload_timeout"
        return "wake_failed", "wake_failed_other"
    return "ok", "none"


def _audit_actor(identity: Identity | None) -> str | None:
    if identity is None:
        return None
    from_role, from_sid = _mailbox_identity(identity)
    return f"{from_role}-{from_sid}"


def _audit_send_error(
    action: str,
    exc: BaseException,
    *,
    sender_identity: Identity | None,
    target: str | None,
    host: str | None,
    task_id: str | None,
    subject: str | None,
) -> None:
    outcome = "refused" if isinstance(exc, (PermissionError, ValueError)) else "error"
    delegation_audit.record_attempt(
        action=action,
        outcome=outcome,
        reason_code=delegation_audit.classify_exception_reason(exc),
        actor=_audit_actor(sender_identity),
        target=target,
        host=host or self_host(),
        task_id=delegation_audit.extract_safe_task_id(task_id, subject),
    )


def spawn(role: str, message: str, sender: str | None = None, *,
          subject: str | None = None, kind: str | None = None,
          prio: str | None = None, task_id: str | None = None) -> str:
    """Ephemeral-spawn path: open a new tab for this request.

    Dedupe-checked: if an alive ephemeral tab with the same topic-slug
    was created within the last 10 minutes, reuse it instead of opening
    a second tab. Does NOT write the `<role>-active` pointer.

    `kind` / `prio` go on the letter a reused tab gets (envelope mail, as in
    `send()`); a new tab takes the message as its first prompt, with no letter.
    """
    sender_identity: Identity | None = None
    target_label = role
    try:
        check_kind_prio(kind, prio)
        role = resolve_target_role(role)
        target_label = role
        if not is_c_level(role):
            raise ValueError(
                f"{role} is not a C-level role. Known C-level: {', '.join(c_level_roles())}"
            )
        refusal = singleton_refusal(role)
        if refusal:
            raise ValueError(refusal)
        from tools import clevel_gate  # noqa: PLC0415
        refusal = clevel_gate.refusal(role, locks_dir=LOCKS_DIR)  # ORG_SINGLE_CLEVEL; the launcher re-checks
        if refusal:
            raise ValueError(refusal)
        sender_identity = current_identity()
        authorize(sender_identity, role, None, spawning=True)
    except Exception as exc:
        _audit_send_error(
            "send_to_cxo_spawn",
            exc,
            sender_identity=sender_identity,
            target=target_label,
            host=self_host(),
            task_id=task_id,
            subject=subject,
        )
        raise
    label = _sender_label(sender_identity, sender)
    display = display_for(role)
    topic_slug = _make_topic_slug(message)
    # Attribute the actual sender — a CMO→CFO request must not read "<- CTO".
    tab_title = f"{display.upper()} <- {label}: {topic_slug}"
    full_text = f"[{label}]: {message}"

    # Dedupe: scan existing ephemeral lock files for this role
    live_winids = _get_live_winids()
    ten_min_ago = time.time() - 600

    for lock_file in sorted(
        LOCKS_DIR.glob(f"{role}-req-*.winid"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    ):
        try:
            winid = lock_file.read_text().strip()
            if winid not in live_winids:
                continue  # stale — cleanup-zombies.sh handles removal
            if lock_file.stat().st_mtime < ten_min_ago:
                continue
            topic_file = lock_file.with_suffix(".topic")
            if not topic_file.exists():
                continue
            if topic_file.read_text().strip() != topic_slug:
                continue
            reused_sid = lock_file.stem[len(role) + 1:]
            from_role, from_sid = _mailbox_identity(sender_identity)
            chain = _chain_ids(sender_identity) + [f"{role}:{reused_sid}"]
            letter = mailbox.send(role, reused_sid, message, from_role, from_sid, chain=chain,
                                  **_envelope_kw(subject, kind=kind, prio=prio))
            _set_last_wake_status(None, "")
            wake_for_letter(role, reused_sid, label, mailbox.letter_prio(kind, prio),
                            mailbox.letter_kind(kind, message))
            _log_hop(sender_identity, role, reused_sid)
            out_status, reason = _audit_wake_outcome()
            delegation_audit.record_attempt(
                action="send_to_cxo_spawn",
                outcome=out_status,
                reason_code=reason,
                actor=_audit_actor(sender_identity),
                target=f"{role}-{reused_sid}",
                host=self_host(),
                task_id=delegation_audit.extract_safe_task_id(task_id, subject),
                letter_id=letter.stem if isinstance(letter, Path) else None,
            )
            return (f"reused {display} ephemeral tab {lock_file.stem}: {full_text}"
                    + _subject_note(subject, message))
        except OSError:
            continue

    # No alive matching tab — spawn new
    session_id = f"req-{secrets.token_hex(4)}"
    LOCKS_DIR.mkdir(parents=True, exist_ok=True)
    topic_path = LOCKS_DIR / f"{role}-{session_id}.topic"
    topic_path.write_text(topic_slug)

    try:
        _spawn_new_ephemeral(role, session_id, tab_title, full_text)
    except Exception as exc:
        topic_path.unlink(missing_ok=True)
        _audit_send_error(
            "send_to_cxo_spawn",
            exc,
            sender_identity=sender_identity,
            target=f"{role}-{session_id}",
            host=self_host(),
            task_id=task_id,
            subject=subject,
        )
        raise

    record_spawn(sender_identity, role, session_id)
    _log_hop(sender_identity, role, session_id)
    delegation_audit.record_attempt(
        action="send_to_cxo_spawn",
        outcome="ok",
        reason_code="none",
        actor=_audit_actor(sender_identity),
        target=f"{role}-{session_id}",
        host=self_host(),
        task_id=delegation_audit.extract_safe_task_id(task_id, subject),
    )
    return f"spawned new {display} tab [{session_id}]: {full_text}"


def _mailbox_identity(identity: Identity) -> tuple[str, str]:
    """(role, session_id) pair for a letter's `from` field / filename.

    CEO has no session id of its own -- fall back to the literal "ceo"
    placeholder, which can never collide with a real hex session id."""
    role = identity.role.lower()
    return (role, identity.session_id) if identity.session_id else (role, "ceo")


def _chain_ids(identity: Identity) -> list[str]:
    """The recorded-ownership chain as `role:session_id` strings, oldest
    (root) first -- for the letter's `chain` audit field only. Built from
    `_chain()`, the same recorded-ownership walk `authorize()` uses, never
    from anything a caller passes."""
    return [f"{i.role.lower()}:{i.session_id}" if i.session_id else i.role.lower()
            for i in _chain(identity)]


# ---------------------------------------------------------------------------
# Cross-host letters (Org Mesh W2.4, behind ORG_MESH_DISPATCH, default off)
# ---------------------------------------------------------------------------
#
# `send()` reaches a session on THIS host through lib.mailbox. When this host
# has no such session and the ledger shows exactly one other host running one,
# the message becomes a `letters` row and a `deliver_letter` verb is sent to
# that host (lib.mesh; the far side writes the box and wakes the pane). A host
# that cannot be reached leaves the row pending and the watchdog retries it
# (runners/watchdog.py `_retry_letters`). Flag off, a target on this host, or a
# target the ledger cannot place: today's path, unchanged.

def _remote_target(role: str) -> tuple[str, str] | None:
    """(host, session_id) of the open `role` session on another host, or None.

    Read from the ledger: `c_level_sessions.host` (config/hosts.yaml key, set
    by db.register_cxo_session at spawn) on rows with `status='open'`, newest
    `spawned_at` first -- the same "most recent session" the local
    `_active_session_id` picks. None when the flag is off, when no other host
    has one, or when more than one other host does: with the answer unknown the
    caller keeps today's path (no session found) rather than guess a host."""
    if not mesh.enabled():
        return None
    try:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT session_id, host FROM c_level_sessions "
                "WHERE role=? AND status='open' AND host IS NOT NULL AND host<>? "
                "ORDER BY spawned_at DESC",
                (role, self_host()),
            ).fetchall()
    except Exception as e:
        try:
            notify.warn(f"[send_to_cxo] cannot look up {role} sessions on other hosts: {e}")
        except Exception:
            pass
        return None
    if not rows or len({r["host"] for r in rows}) != 1:
        return None
    return rows[0]["host"], rows[0]["session_id"]


def _probe_letter_at_target(letter: dict) -> str | None:
    """Best-effort check whether a retried letter already landed at its target box.
    Returns `'read'`, `'received'`, `'unread'`, or `None` when unknown."""
    if letter.get("to_host") != self_host():
        return None
    role = letter.get("to_role") or ""
    sid = letter.get("to_session") or ""
    if not role or not sid:
        return None
    from lib import letter_delivery
    key = letter.get("letter_key") or letter_delivery.stable_hub_letter_key(int(letter["id"]))
    try:
        return mailbox.has_letter(role, sid, key)
    except Exception:
        return None


def _alert_letter_sender_owner(letter: dict, reason: str) -> bool:
    """Send ONE blocker alert to the sender's owner (or active CTO) when retries exhaust."""
    try:
        lid = letter.get("id")
        to_host = letter.get("to_host") or "?"
        to_role = letter.get("to_role") or "?"
        to_sid = letter.get("to_session") or "?"
        from_role = letter.get("from_role") or ""
        from_sid = letter.get("from_session") or None
        owner_role, owner_sid = None, None
        if from_role and from_sid:
            owner = _owner_of(Identity("cxo", from_role, from_sid))
            if owner is not None and owner.role:
                owner_role, owner_sid = owner.role, owner.session_id
        if not owner_role and from_role and is_c_level(from_role):
            owner_role, owner_sid = from_role, from_sid
        if not owner_role:
            owner_role = "cto"
        if not owner_sid:
            owner_sid = _active_session_id(owner_role)
        if not owner_sid:
            return False
        subj = f"Letter {lid} failed delivery to {to_role}-{to_sid} on {to_host}"
        body = (
            f"Letter {lid} from {from_role or 'unknown'}:{from_sid or '?'} to "
            f"{to_role}-{to_sid} on {to_host} exhausted retries and was marked failed.\n"
            f"Last error: {reason[:300]}"
        )
        # Review 2 #6: stable id so a crash between writing the alert and setting
        # `alerted_at` leaves strictly one alert copy in the owner's inbox.
        alert_id = None
        if lid is not None and str(lid).isdigit():
            alert_id = f"alert-hub-{int(lid)}"
        mailbox.send(
            owner_role, owner_sid, body, "system", "letter-retry",
            kind="blocker", subject=subj, letter_id=alert_id,
        )
        try:
            from tools import mail_wake
            mail_wake.wake(f"{owner_role}-{owner_sid}", "LETTER-FAIL")
        except Exception:
            pass
        return True
    except Exception as exc:  # noqa: BLE001
        try:
            notify.warn(f"[send_to_cxo] letter failure alert failed: {type(exc).__name__}")
        except Exception:
            pass
        return False


def dispatch_letter(
    letter_id: int,
    reply_out: dict | None = None,
    *,
    check_target_fn=None,
    alert_owner_fn=None,
) -> str:
    """One `deliver_letter` attempt for a `letters` row, and its bookkeeping.
    `reply_out`, when given, receives the host's reply.

    The one place a cross-host letter is sent, shared by `send()` and the
    watchdog retry so both count attempts the same way. Returns:

      "delivered"        the host wrote it (or already had); the row is marked delivered.
      "already_stored"   (ORG_LETTER_OUTBOX=1) target already had the unread letter id.
      "already_received" (ORG_LETTER_OUTBOX=1) target already showed receipt proof.
      "already_read"     (ORG_LETTER_OUTBOX=1) target already drained/read the letter id.
      "unreachable"      no reply (mesh.MeshUnreachable): an attempt is recorded.
      "refused"          the host answered ok=False, or its name is not in
                         config/hosts.yaml: an attempt is recorded.
      "skipped"          the row is not pending (already delivered, failed, expired, or
                         gone): nothing is sent, nothing is counted. This is what
                         keeps a delivered letter from being sent twice.

    On a shared ledger the far-side verb counts its own failed delivery
    (`record_letter_attempt` inside `verb_deliver_letter`); this side then adds
    no second one, so the limit of 5 stays 5 real attempts. On per-host ledgers
    the far side cannot see the row at all and this side is the only counter."""
    from datetime import datetime, timedelta, timezone
    from lib import letter_delivery

    outbox_on = letter_delivery.outbox_enabled()
    letter = db.get_letter(letter_id)
    if letter is None or letter["status"] != "pending":
        return "skipped"
    before = int(letter.get("attempts") or 0)

    # Review 1 P1: if the hub row itself already has proof of receipt or read,
    # mark delivered and NEVER dial/send again!
    if outbox_on:
        row_state = str(letter.get("delivery_state") or "").strip().lower()
        if row_state in ("received", "read"):
            db.mark_letter_delivered(letter_id)
            return f"already_{row_state}"

    # Part B: before retrying a letter that may have arrived (including after an
    # unreachable/lost reply where P7 kept attempts==0), look for its id at target first.
    is_retry = before > 0 or bool(letter.get("last_error")) or bool(letter.get("next_retry_at"))
    if outbox_on and is_retry:
        found = check_target_fn(letter) if check_target_fn is not None else _probe_letter_at_target(letter)
        if found in ("read", "received", "unread", "stored"):
            target_state = "stored" if found == "unread" else found
            db.advance_letter_state(letter_id, target_state)
            db.mark_letter_delivered(letter_id)
            return f"already_{target_state}"

    try:
        reply = mesh.dispatch(letter["to_host"], "deliver_letter", str(letter_id))
    except mesh.MeshUnreachable as e:
        outcome, reason = "unreachable", str(e)
    except ValueError as e:  # a to_host that is not in config/hosts.yaml
        outcome, reason = "refused", f"ValueError: {e}"
    else:
        if reply_out is not None:
            reply_out.update(reply)
        if reply.get("ok"):
            if outbox_on:
                res = reply.get("result") if isinstance(reply.get("result"), dict) else {}
                proven = letter_delivery.state_from_reply(res)
                nonce = res.get("nonce") if isinstance(res.get("nonce"), str) else None
                db.advance_letter_state(letter_id, proven, nonce=nonce)
            db.mark_letter_delivered(letter_id)
            return "delivered"
        outcome, reason = "refused", str(reply.get("error") or "refused")

    now = db.get_letter(letter_id)
    if now is not None and int(now.get("attempts") or 0) == before:
        if outbox_on:
            cfg = letter_delivery.load_config()
            max_att = letter_delivery.max_attempts(cfg)
            # Review 2 #5: unreachable/sleeping hosts do NOT consume max_attempts;
            # delay = age / 2, clamped to [30s, 30m]. Expire with one alert at TTL.
            is_unreachable = outcome == "unreachable"
            if is_unreachable:
                delay = letter_delivery.unreachable_backoff_s(letter, cfg=cfg)
            else:
                delay = letter_delivery.backoff_delay_s(before + 1, cfg)
            next_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).strftime("%Y-%m-%dT%H:%M:%SZ")
            sched = db.schedule_letter_retry(
                letter_id,
                error=reason[:500],
                next_retry_at=next_at,
                max_attempts=max_att,
                count_attempt=not is_unreachable,
            )
            # Review 1 P8: mark alerted_at ONLY after the alert actually succeeded!
            if sched["failed"] and not now.get("alerted_at"):
                sent_ok = bool(
                    alert_owner_fn(now, reason[:500])
                    if alert_owner_fn is not None
                    else _alert_letter_sender_owner(now, reason[:500])
                )
                if sent_ok:
                    db.mark_letter_alerted(letter_id)
        else:
            db.record_letter_attempt(letter_id, reason[:500])
    return outcome


def send(role: str, message: str, sender: str | None = None, *,
         subject: str | None = None, kind: str | None = None,
         prio: str | None = None, task_id: str | None = None) -> str:
    """Programmatic API (legacy path). Returns one-line summary string.

    Task task-de2cdc15 (CEO directive 2026-08-14, option A): queues the
    message into the recipient's `lib.mailbox` box and returns once that
    write succeeds -- it no longer types into a terminal, so it no longer
    depends on tmux or iTerm succeeding. See the module docstring for why
    the old typed-message path (GH #69, tmux-first/iTerm-fallback) was
    removed rather than kept as a fallback.

    Task task-cf325742 (same-day "Option B"): after the mailbox write
    succeeds, attempts a best-effort wake nudge via `_attempt_wake()`.
    That attempt can never raise and never changes the return value below
    -- the return string is byte-identical whether the wake succeeds,
    fails, or is skipped for lack of a live session.

    W2.4 (ORG_MESH_DISPATCH on): with no session for `role` on this host and
    exactly one other host running one (`_remote_target`), the message is a
    `letters` row plus a `deliver_letter` verb to that host, and the return
    string says "delivered to ... on <host>" or "queued for <host>" -- the
    latter is not an error, the watchdog retries the row. Flag off: this
    paragraph does not exist.

    Envelope mail (ORG_MAIL_ENVELOPE on): `subject` is stored on the letter
    (a missing one becomes the message's first 80 characters, and the return
    string ends with a warning line), and the wake is debounced
    (`wake_for_letter`). Off, `subject` is ignored. `kind` (any of
    SENDER_KINDS; "order" is refused, it is the CEO's) and `prio` (normal or
    urgent) are stored the same way, and the letter's prio drives the wake:
    an ask or blocker with no prio is urgent and wakes at once
    (`mailbox.letter_prio`). Off, they are checked and stored nowhere.

    A fyi or report letter (the `kind`, else the body's first word, as in
    `fyi · normal · …`) never wakes a C-level box, flag on or off, whatever its
    prio: it waits for the session's next prompt (`mailbox.quiet_for`).

    Contract: queued or raised, never "probably". Raises ValueError when
    the target role has no registered session (unchanged failure mode --
    see `_active_session_id()`). Raises PermissionError when the routing
    guard refuses the hop (see `authorize()`); a refusal writes nothing.
    """
    sender_identity: Identity | None = None
    target_label = role
    host_label = self_host()
    pm_dispatch: tuple[str | None] | None = None
    ph_dispatch: str | None = None
    try:
        check_kind_prio(kind, prio)
        role = resolve_target_role(role)
        target_label = role
        cleaned_target = (role or "").strip().lower()
        if cleaned_target == PM_ROLE:
            pm_dispatch = (None,)
        else:
            pm_target = PM_TARGET_RE.fullmatch(cleaned_target)
            if pm_target:
                pm_dispatch = (pm_target.group(1),)
            else:
                ph_target = PH_TARGET_RE.fullmatch(cleaned_target)
                if ph_target:
                    ph_dispatch = ph_target.group(1)
        if pm_dispatch is None and ph_dispatch is None:
            if not is_c_level(role):
                raise ValueError(
                    f"{role} is not a C-level role. Known C-level: {', '.join(c_level_roles())}"
                )
            sid = _ph_owner_session(role)
            remote = None if sid else _ph_remote_owner(role)
            waits = bool(remote) and not mesh.enabled()   # this host may not dial the owner's
            if remote:
                sid = remote[1]
                host_label = remote[0]
            ended = _ph_recorded_owner(role) if not sid else None
            sid = sid or _active_session_id(role)
            if not sid:
                remote = _remote_target(role)  # None unless ORG_MESH_DISPATCH names one other host
                if remote is None:
                    how = ("/spawn-coo (bash scripts/spawn-coo.sh)" if role in SINGLETON_ROLES
                           else f"bash scripts/spawn-cxo.sh --role {role}")
                    raise ValueError(
                        f"no active {display_for(role)} session found. Spawn one first: {how}"
                    )
                sid = remote[1]
                host_label = remote[0]
            target_label = f"{role}-{sid}"
            sender_identity = current_identity()
            authorize(sender_identity, role, sid, spawning=False)
    except Exception as exc:
        _audit_send_error(
            "send_to_cxo",
            exc,
            sender_identity=sender_identity,
            target=target_label,
            host=host_label,
            task_id=task_id,
            subject=subject,
        )
        raise
    if pm_dispatch is not None:
        return _send_to_pm(pm_dispatch[0], message, sender, subject=subject, kind=kind, prio=prio, task_id=task_id)
    if ph_dispatch is not None:
        return _send_to_ph(ph_dispatch, message, sender, subject=subject,
                           kind=kind, prio=prio, task_id=task_id)
    label = _sender_label(sender_identity, sender)
    _log_hop(sender_identity, role, sid)
    from_role, from_sid = _mailbox_identity(sender_identity)
    effective_kind = mailbox.letter_kind(kind, message)
    force_report_wake = _report_wakes_immediately(sender_identity, effective_kind)
    quiet_note = (
        f"\nnote: a {effective_kind} letter never wakes {display_for(role)}; "
        "it waits for the CEO's next prompt. If it must be acted on now, "
        "send it again as kind blocker (body starting `blocker · `)."
        if (not force_report_wake and mailbox.quiet_for(role, effective_kind)) else ""
    )
    if ended:
        quiet_note += (f"\nnote: your owner {role}-{ended} is not open on any host, so this went to "
                       f"{role}-{sid} instead.")
    if remote is not None:
        host = remote[0]
        lid = db.create_letter(host, role, message, to_session=sid,
                               from_role=from_role, from_session=from_sid,
                               from_host=self_host(), kind=kind, prio=prio)
        target = f"{display_for(role)} #{sid}"
        note = _subject_note(None, message) + _remote_kind_note(kind, prio) + quiet_note
        safe_task = delegation_audit.extract_safe_task_id(task_id, subject)
        if waits:
            delegation_audit.record_attempt(
                action="send_to_cxo",
                outcome="wake_held",
                reason_code="mesh_dispatch_disabled",
                actor=_audit_actor(sender_identity),
                target=f"{role}-{sid}",
                host=host,
                task_id=safe_task,
                letter_id=str(lid),
            )
            return (f"queued for {host}, whose watchdog collects it: {target} (letter {lid}): "
                    f"[{label}] : {message}") + note
        delivered = dispatch_letter(lid) == "delivered"
        delegation_audit.record_attempt(
            action="send_to_cxo",
            outcome="ok" if delivered else "wake_held",
            reason_code="wake_succeeded" if delivered else "wake_failed_other",
            actor=_audit_actor(sender_identity),
            target=f"{role}-{sid}",
            host=host,
            task_id=safe_task,
            letter_id=str(lid),
        )
        if delivered:
            return f"delivered to {target} on {host}: [{label}] : {message}" + note
        return f"queued for {host}: {target} (letter {lid}): [{label}] : {message}" + note
    chain = _chain_ids(sender_identity) + [f"{role}:{sid}"]
    letter = mailbox.send(role, sid, message, from_role, from_sid, chain=chain,
                          **_envelope_kw(subject, kind=kind, prio=prio))
    if role in SINGLETON_ROLES:
        _share_letter(letter)
    _set_last_wake_status(None, "")
    wake_for_letter(role, sid, label, mailbox.letter_prio(kind, prio),
                    effective_kind, force_wake=force_report_wake)
    out_status, reason = _audit_wake_outcome()
    delegation_audit.record_attempt(
        action="send_to_cxo",
        outcome=out_status,
        reason_code=reason,
        actor=_audit_actor(sender_identity),
        target=f"{role}-{sid}",
        host=self_host(),
        task_id=delegation_audit.extract_safe_task_id(task_id, subject),
        letter_id=letter.stem if isinstance(letter, Path) else None,
    )
    return (f"queued to {display_for(role)} #{sid}: [{label}] : {message}"
            + _subject_note(subject, message) + quiet_note)


# Org restructure P2: a C-level briefs a Project Head as role
# "project_head-<id>" (the name bash scripts/live-sessions.sh prints it under).
PH_TARGET_RE = re.compile(rf"{PH_ROLE}-([0-9a-f]{{8}})")
PM_TARGET_RE = re.compile(rf"{PM_ROLE}-([0-9a-f]{{8}})")


def resolve_target_role(target: str) -> str:
    """Accept either display-name generation, checking role plus configured persona.
    Maps display role "cos" (Chief of Staff, Q-20261226-1513-4331) to canonical "coo"."""
    from lib import config, session_names
    cleaned = (target or "").strip()
    if cleaned.lower() == "cos":
        return "coo"
    identity = session_names.clevel_identity(cleaned)
    if identity and config.persona_for(identity[0]).casefold() == identity[1]:
        return identity[0]
    return target


def _sender_label(identity: Identity, sender: str | None) -> str:
    """The name in the recipient's `[New message from …]` line. A Project Head
    cannot choose it: `--from` is free text, typed into the owner's pane, and
    a PH must not read as the CEO there (security review 2026-10-13)."""
    if (identity.kind == "cxo" and identity.role == PH_ROLE) or (identity.kind == "pm" and identity.role == PM_ROLE):
        return _resolve_sender_role()
    return sender or _resolve_sender_role()


def _ph_owner_session(role: str) -> str | None:
    """For a Project Head sender writing to its lane: the session that started
    it while that session is still live, else None (the lane's active one)."""
    owner_sid = _ph_recorded_owner(role)
    if owner_sid is None:
        return None
    from tools import clevel_gate  # noqa: PLC0415
    return owner_sid if clevel_gate.live_lock(role, owner_sid, LOCKS_DIR) else None


def _ph_recorded_owner(role: str) -> str | None:
    """The session that started this Project Head, when its lane is `role`; else None."""
    if not agent_transport._is_ph_env():
        return None
    owner = _owner_of(current_identity())
    return owner.session_id if owner and owner.role == role and owner.session_id else None


def _ph_remote_owner(role: str) -> tuple[str, str] | None:
    """(host, session_id) of a Project Head's owner when the ledger has it open on
    another host. Without this the letter went to whichever `role` session this host
    had last, which is not the owner (measured 2026-12-23, PaseoTest on the Mac).

    None when the sender is no Project Head, or its owner is not open elsewhere:
    then the lane's active session here takes it, as before. A ledger that cannot be
    read raises, because a guess would hand the letter to the wrong session."""
    owner_sid = _ph_recorded_owner(role)
    if owner_sid is None:
        return None
    try:
        with db.get_conn() as conn:
            row = conn.execute(
                "SELECT host FROM c_level_sessions WHERE role=? AND session_id=? AND status='open' "
                "AND host IS NOT NULL AND host<>?", (role, owner_sid, self_host())).fetchone()
    except Exception as e:
        raise ValueError(f"cannot look up where your owner {role}-{owner_sid} runs, "
                         f"so nothing was sent; try again ({type(e).__name__})") from e
    return (row["host"], owner_sid) if row else None


def _send_to_ph(sid: str, message: str, sender: str | None = None, *,
                subject: str | None = None, kind: str | None = None,
                prio: str | None = None, task_id: str | None = None) -> str:
    """Queue a letter in a live Project Head's box (org restructure P2).
    Same host, except a Paseo PH this host started over the mesh: its
    `.remote` record names where it runs (tools.spawn_ph._record_remote_ph)."""
    from tools import clevel_gate  # noqa: PLC0415
    host = None
    sender_identity: Identity | None = None
    target_label = f"{PH_ROLE}-{sid}"
    safe_task = delegation_audit.extract_safe_task_id(task_id, subject)
    try:
        if not clevel_gate.live_lock(PH_ROLE, sid, LOCKS_DIR):
            record = LOCKS_DIR / f"{PH_ROLE}-{sid}.remote"
            if record.is_file() and _trusted_record(record):
                remote_host = record.read_text(encoding="utf-8").strip()
                if not mesh.enabled():
                    raise ValueError(
                        f"Project Head #{sid} is remote on {remote_host}, "
                        "but ORG_MESH_DISPATCH is not set in this shell"
                    )
                host = remote_host
        if host is None and not clevel_gate.live_lock(PH_ROLE, sid, LOCKS_DIR):
            raise ValueError(f"no live Project Head #{sid} on this host "
                             f"(bash scripts/live-sessions.sh lists the live ones)")
        sender_identity = current_identity()
        authorize(sender_identity, PH_ROLE, sid, spawning=False)
    except Exception as exc:
        _audit_send_error(
            "send_to_cxo",
            exc,
            sender_identity=sender_identity,
            target=target_label,
            host=host or self_host(),
            task_id=task_id,
            subject=subject,
        )
        raise
    label = _sender_label(sender_identity, sender)
    _log_hop(sender_identity, PH_ROLE, sid)
    from_role, from_sid = _mailbox_identity(sender_identity)
    if host:
        from tools import paseo_ph  # noqa: PLC0415
        tab_prompt = f"[{label}] ({subject}): {message}" if subject else f"[{label}]: {message}"
        tab_sent = paseo_ph.shadow_tab_send(sid, tab_prompt)
        if tab_sent is True:
            delegation_audit.record_attempt(
                action="send_to_cxo",
                outcome="ok",
                reason_code="wake_succeeded",
                actor=_audit_actor(sender_identity),
                target=target_label,
                host=host,
                task_id=safe_task,
            )
            return (
                f"delivered via shadow tab to Project Head #{sid} on {host}: [{label}] : {message}"
                + _subject_note(subject, message)
            )
        if paseo_ph.enabled():
            if tab_sent is None:
                if paseo_ph._retry_agent_ls(attempts=2, timeout=25) is None:
                    exc = PermissionError(
                        f"refused (CEO hard rule 2026-12-26, O-20261226-2129-e042): "
                        f"Paseo did not answer, try again in a minute "
                        f"(could not verify Shadow Tab for Project Head #{sid} on {host}; "
                        f"invisible background letters are forbidden)."
                    )
                    _audit_send_error(
                        "send_to_cxo", exc, sender_identity=sender_identity,
                        target=target_label, host=host, task_id=task_id, subject=subject,
                    )
                    raise exc
                tab_sent = paseo_ph.shadow_tab_send(sid, tab_prompt)
                if tab_sent is True:
                    delegation_audit.record_attempt(
                        action="send_to_cxo",
                        outcome="ok",
                        reason_code="wake_succeeded",
                        actor=_audit_actor(sender_identity),
                        target=target_label,
                        host=host,
                        task_id=safe_task,
                    )
                    return (
                        f"delivered via shadow tab to Project Head #{sid} on {host}: [{label}] : {message}"
                        + _subject_note(subject, message)
                    )
            if tab_sent is False:
                exc = PermissionError(
                    f"refused (CEO hard rule 2026-12-26, O-20261226-2129-e042): "
                    f"Paseo send failed (daemon busy?), retry "
                    f"(Shadow Tab found for Project Head #{sid} on {host}; "
                    f"invisible background letters are forbidden)."
                )
                _audit_send_error(
                    "send_to_cxo", exc, sender_identity=sender_identity,
                    target=target_label, host=host, task_id=task_id, subject=subject,
                )
                raise exc
            exc = PermissionError(
                f"refused (CEO hard rule 2026-12-26, O-20261226-2129-e042): cross-host delegation to "
                f"Project Head #{sid} on {host} must go through a Shadow Tab hidden under your CXO "
                f"workspace tabs (top-right drawer), never invisible background letters. "
                f"Spawn with --runner paseo on {host} or bind its shadow tab first."
            )
            _audit_send_error(
                "send_to_cxo", exc, sender_identity=sender_identity,
                target=target_label, host=host, task_id=task_id, subject=subject,
            )
            raise exc
        lid = db.create_letter(host, PH_ROLE, message, to_session=sid, from_role=from_role,
                               from_session=from_sid, from_host=self_host(), kind=kind, prio=prio)
        note = _subject_note(None, message) + _remote_kind_note(kind, prio)
        reply: dict = {}
        outcome = dispatch_letter(lid, reply)
        tail = f"Project Head #{sid} (letter {lid}): [{label}] : {message}" + note
        if outcome == "refused":
            delegation_audit.record_attempt(
                action="send_to_cxo", outcome="refused", reason_code="transport_error",
                actor=_audit_actor(sender_identity), target=target_label, host=host,
                task_id=safe_task, letter_id=str(lid),
            )
            return f"refused by {host}, kept pending for retry: {reply.get('error') or 'no reason'}: {tail}"
        if outcome != "delivered":
            delegation_audit.record_attempt(
                action="send_to_cxo", outcome="wake_held", reason_code="wake_failed_other",
                actor=_audit_actor(sender_identity), target=target_label, host=host,
                task_id=safe_task, letter_id=str(lid),
            )
            return f"queued for {host}: {tail}"
        if (reply.get("result") or {}).get("woke") is False:
            delegation_audit.record_attempt(
                action="send_to_cxo", outcome="wake_failed", reason_code="wake_failed_other",
                actor=_audit_actor(sender_identity), target=target_label, host=host,
                task_id=safe_task, letter_id=str(lid),
            )
            return f"stored, not woken, on {host}: {tail}"
        delegation_audit.record_attempt(
            action="send_to_cxo", outcome="ok", reason_code="wake_succeeded",
            actor=_audit_actor(sender_identity), target=target_label, host=host,
            task_id=safe_task, letter_id=str(lid),
        )
        return f"delivered on {host}: {tail}"
    chain = _chain_ids(sender_identity) + [f"{PH_ROLE}:{sid}"]
    letter = mailbox.send(PH_ROLE, sid, message, from_role, from_sid, chain=chain,
                          **_envelope_kw(subject, kind=kind, prio=prio))
    ph_effective_kind = mailbox.letter_kind(kind, message)
    _set_last_wake_status(None, "")
    wake_for_letter(PH_ROLE, sid, label, mailbox.letter_prio(kind, prio),
                    ph_effective_kind, force_wake=_report_wakes_immediately(sender_identity, ph_effective_kind))
    out_status, reason = _audit_wake_outcome()
    delegation_audit.record_attempt(
        action="send_to_cxo",
        outcome=out_status,
        reason_code=reason,
        actor=_audit_actor(sender_identity),
        target=target_label,
        host=self_host(),
        task_id=safe_task,
        letter_id=letter.stem if isinstance(letter, Path) else None,
    )
    return (f"queued to Project Head #{sid}: [{label}] : {message}"
            + _subject_note(subject, message))


def _send_to_pm(sid: str | None, message: str, sender: str | None = None, *,
                subject: str | None = None, kind: str | None = None,
                prio: str | None = None, task_id: str | None = None) -> str:
    """Queue a letter in the live `project_manager` inbox and wake its Paseo room."""
    sender_identity: Identity | None = None
    target_sid = sid
    try:
        target_sid = sid or _active_session_id(PM_ROLE)
        if not target_sid:
            raise ValueError(f"no active {PM_ROLE} session found")
        claim_status = agent_transport._pm_claim_status(target_sid, LOCKS_DIR)
        if claim_status == "unreadable":
            raise ValueError(
                f"{PM_ROLE} claim {PM_ROLE}-{target_sid}.paseo is unreadable (check permissions)"
            )
        if claim_status != "valid":
            raise ValueError(f"no active {PM_ROLE} session found")
        sender_identity = current_identity()
        authorize(sender_identity, PM_ROLE, target_sid, spawning=False)
    except Exception as exc:
        _audit_send_error(
            "send_to_cxo",
            exc,
            sender_identity=sender_identity,
            target=f"{PM_ROLE}-{target_sid}" if target_sid else PM_ROLE,
            host=self_host(),
            task_id=task_id,
            subject=subject,
        )
        raise
    label = _sender_label(sender_identity, sender)
    _log_hop(sender_identity, PM_ROLE, target_sid)
    from_role, from_sid = _mailbox_identity(sender_identity)
    chain = _chain_ids(sender_identity) + [f"{PM_ROLE}:{target_sid}"]
    letter = mailbox.send(PM_ROLE, target_sid, message, from_role, from_sid, chain=chain,
                          **_envelope_kw(subject, kind=kind, prio=prio))
    pm_effective_kind = mailbox.letter_kind(kind, message)
    _set_last_wake_status(None, "")
    wake_for_letter(PM_ROLE, target_sid, label, mailbox.letter_prio(kind, prio),
                    pm_effective_kind, force_wake=True)
    out_status, reason = _audit_wake_outcome()
    delegation_audit.record_attempt(
        action="send_to_cxo",
        outcome=out_status,
        reason_code=reason,
        actor=_audit_actor(sender_identity),
        target=f"{PM_ROLE}-{target_sid}",
        host=self_host(),
        task_id=delegation_audit.extract_safe_task_id(task_id, subject),
        letter_id=letter.stem if isinstance(letter, Path) else None,
    )
    return (f"queued to {PM_ROLE} #{target_sid}: [{label}] : {message}"
            + _subject_note(subject, message))


def _share_letter(letter: Path | None) -> None:
    """Let SomPong's unprivileged unix user read and delete the letter just written.

    SomPong runs as its own user, not root (the inbox keys are root-only), but a
    C-level writes the letter as itself, and `mailbox.send` creates it 0600 (a
    mkstemp file) inside a 0755 box. The session's mailbox hook would then skip
    the letter it cannot open, on every prompt. Group read/write on the letter and
    group write on its box (state/ is group `secretary`, which SomPong's user
    joins) fixes it without touching lib/mailbox.py. Best effort and silent: the
    letter is already durable, and on a box where the session user is root
    nothing here is needed.
    """
    if letter is None:
        return
    try:
        os.chmod(letter, 0o664)
        os.chmod(Path(letter).parent, 0o2775)
    except OSError:
        pass


def _usage() -> str:
    return (
        'usage: python -m tools.send_to_cxo [--spawn] [--from <role>] [--subject "<one line>"] '
        '[--kind <kind>] [--prio normal|urgent] [--task-id <id>] <target_role> "<message>"\n'
        f"  <kind>: {'|'.join(SENDER_KINDS)} (stored with ORG_MAIL_ENVELOPE on)\n"
        f"  <target_role>: {'|'.join(c_level_roles())}"
    )


def main() -> int:
    argv = sys.argv[1:]
    sender_override = None
    do_spawn = False
    subject = None
    task_id = None
    envelope: dict[str, str] = {}

    remaining: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            print(_usage())
            return 0
        if a == "--spawn":
            do_spawn = True
        elif a == "--from":
            if i + 1 >= len(argv):
                print("--from requires a role argument", file=sys.stderr)
                return 1
            r = argv[i + 1]
            sender_override = display_for(r) if is_c_level(r) else r
            i += 1
        elif a == "--subject":
            if i + 1 >= len(argv):
                print("--subject requires a value", file=sys.stderr)
                return 1
            subject = argv[i + 1]
            i += 1
        elif a == "--task-id":
            if i + 1 >= len(argv):
                print("--task-id requires a value", file=sys.stderr)
                return 1
            try:
                task_id = delegation_audit.validate_task_id(argv[i + 1])
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 1
            i += 1
        elif a in ("--kind", "--prio"):
            if i + 1 >= len(argv):
                print(f"{a} requires a value", file=sys.stderr)
                return 1
            envelope[a[2:]] = argv[i + 1]
            i += 1
        else:
            remaining.append(a)
        i += 1
    argv = remaining

    if len(argv) < 2:
        print(_usage(), file=sys.stderr)
        return 1
    role, message = argv[0], argv[1]
    try:
        if do_spawn:
            result = spawn(role, message, sender_override, subject=subject, task_id=task_id, **envelope)
        else:
            result = send(role, message, sender_override, subject=subject, task_id=task_id, **envelope)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    except PermissionError as e:
        print(str(e), file=sys.stderr)
        return 4
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 3
    except subprocess.CalledProcessError as e:
        stderr = (e.stderr or b"").decode("utf-8", errors="replace") if hasattr(e, "stderr") else ""
        print(f"AppleScript failed: {stderr or e}", file=sys.stderr)
        return 3
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
