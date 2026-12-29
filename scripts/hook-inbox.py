#!/usr/bin/env python3
"""UserPromptSubmit hook: drain this session's mailbox and print it.

Task task-de2cdc15 (CEO directive 2026-08-14, option A). Read-side
counterpart to `lib/mailbox.py` -- modelled on `scripts/hook-recall.py`'s
shape: read the event JSON on stdin, print to stdout, fail silent with
`return 0` always. A hook that raises must never block a prompt.

Drains the CURRENT session's own box and prints the letters as context.
The box is resolved from env only -- `CXO_ROLE` + `CXO_SESSION_ID`
(`CTO_SESSION_ID` for a plain `cto-claude.sh` launch, which exports that
instead) for a C-level session, or `WORKER_TASK_ID`/`WORKER_ROLE` for a DEV
worktree -- the same resolution `tools/send_to_cxo.py`'s
`current_identity()` uses. Never from anything a caller passes: a prompt
cannot ask this hook to open somebody else's box.

Draining is exactly-once (`lib.mailbox.drain`), so the same letter is
never printed twice. Prints nothing when the box is empty -- this runs on
every prompt of every session, so silence (the common case) must cost
nothing.

Also, for a C-level session only, makes sure the host's live-sessions
publisher is running (`tools.live_sessions.ensure_publisher`, task-9c563bea).
A hook SCRIPT is read from disk on every prompt, unlike the hook CONFIG, which
Claude Code snapshots at startup -- so a `git pull` is the whole rollout: the
next prompt on that host starts the publisher. One open + flock when it is
already alive; nothing printed, nothing raised.

Envelope mode (`ORG_MAIL_ENVELOPE=1`, default off; org restructure P1): one
envelope line per letter (id, kind/prio, sender, time, subject), with the body
inline only when it is ENVELOPE_BODY_MAX characters or fewer; a longer one is
read with `read_letter("<id>")` (org MCP) or `python -m tools.letters read <id>`.
`lib.mailbox.drain` then marks the letters read instead of deleting them.
Off, the output is exactly as before.

CEO notes in full (wake chain W1, design C6, 2026-10-30), both modes: the
Console's body line cuts what the CEO typed on /run (notify.js firstLine: a
note to its first 120 characters, an "ask back" to its first line). The letter
carries the full text, so after the body of a letter from run-inbox the hook
prints each note in full, up to NOTE_MAX characters, as a quoted block:
answer.text of a question letter, each answer.text of a question batch, and
the question of an ask-back. A note the printed body already holds whole is
not printed twice. No other field is printed: not a result's output tail, not
the operator's name.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ENVELOPE_BODY_MAX = 400
NOTE_MAX = 2000          # the Console's own cap on a note (src/run/questions.js MAX_NOTE)
NOTE_SENDER = "run-inbox"


def _envelope_on() -> bool:
    return os.environ.get("ORG_MAIL_ENVELOPE", "").strip().lower() in ("1", "true", "yes", "on")


def _one_line(value, cap: int) -> str:
    """A field a sender wrote, as one bounded line: a newline in a subject or a
    sender name must not print a second envelope line."""
    return " ".join(str(value if value is not None else "").split())[:cap]


def _answer_text(record) -> str | None:
    answer = record.get("answer") if isinstance(record, dict) else None
    text = answer.get("text") if isinstance(answer, dict) else None
    return text if isinstance(text, str) else None


def _ceo_notes(letter: dict) -> list[tuple[str, str, str]]:
    """(what, card id, text) for each note the CEO typed on /run that a
    run-inbox letter carries: the answer note of a question letter, of each
    question in a batch, and the question of an ask-back on a pending command
    card. Nothing for any other sender or field.

    The letter's shape decides, not its kind: with the envelope flag on,
    lib.mailbox._fill rewrites a kind it does not know ("question",
    "question_batch") to "message" before this hook sees the letter."""
    frm = letter.get("from")
    if not isinstance(frm, dict) or frm.get("role") != NOTE_SENDER:
        return []
    found: list[tuple[str, object, str | None]] = []
    card_ref = letter.get("card_id") or letter.get("id")
    if isinstance(letter.get("answer"), dict):          # one question (Console kind "question")
        found.append(("note", card_ref, _answer_text(letter)))
        slip = letter["answer"].get("slip")
        if isinstance(slip, dict) and isinstance(slip.get("url"), str) and slip["url"].strip():
            found.append(("transfer slip", card_ref, slip["url"].strip()))
    questions = letter.get("questions")
    for q in questions if isinstance(questions, list) else []:   # "question_batch"
        found.append(("note", q.get("id") if isinstance(q, dict) else None, _answer_text(q)))
    if isinstance(letter.get("question"), str):         # an ask-back, the card still pending
        found.append(("question", letter.get("id"), letter.get("question")))
    if isinstance(letter.get("comment"), str):          # operator note on approved RUN-... card
        found.append(("note", letter.get("card_id") or letter.get("id"), letter.get("comment")))
    if isinstance(letter.get("cancel_reason"), str):    # silent cancel reason on RUN-... or Q-...
        found.append(("cancel reason", letter.get("card_id") or letter.get("id"), letter.get("cancel_reason")))
    return [(what, _one_line(card or "?", 96), text) for what, card, text in found
            if text and text.strip()]


def _note_lines(letter: dict, shown: str) -> list[str]:
    """The quoted block printed after a letter's body (see the module
    docstring). `shown` is the body text already printed in full, "" when it
    was not printed. Never raises: a malformed letter gives no lines."""
    try:
        out: list[str] = []
        for what, card, text in _ceo_notes(letter):
            if text in shown:
                continue                    # the body already holds it whole
            # a lone surrogate (a \ud800 escape in the JSON) would make print() raise
            # after the letter was drained: it becomes "?"
            full = text[:NOTE_MAX].encode("utf-8", "replace").decode("utf-8")
            out.append(f"    > CEO {what} in full ({card}):")
            out.extend(f"    > {ln}" for ln in full.splitlines())
            if len(text) > NOTE_MAX:
                out.append(f"    > ...[cut at {NOTE_MAX} of {len(text)} chars]")
        frm = letter.get("from")
        if isinstance(frm, dict) and frm.get("role") == NOTE_SENDER:
            has_imgs = bool(
                letter.get("comment_images")
                or letter.get("local_comment_images")
                or (isinstance(letter.get("answer"), dict) and letter["answer"].get("comment_images"))
                or (isinstance(letter.get("questions"), list) and any(
                    isinstance(q, dict) and (q.get("comment_images") or (isinstance(q.get("answer"), dict) and q["answer"].get("comment_images")))
                    for q in letter["questions"]
                ))
            )
            if has_imgs:
                from tools import ask_run
                paths = ask_run.ensure_record_comment_images(letter, best_effort=True)
                if paths:
                    out.append(f"    > {ask_run.format_attached_images_line(paths)}")
        return out
    except Exception:
        return []


def _print_envelopes(letters: list[dict]) -> None:
    print(f"## Mailbox — {len(letters)} letter(s), marked read "
          f"(a body over {ENVELOPE_BODY_MAX} chars: read_letter(\"<id>\") "
          f"or `python -m tools.letters read <id>`)")
    print()
    for letter in letters:
        frm = letter.get("from") if isinstance(letter.get("from"), dict) else {}
        who = (f"{_one_line(frm.get('role') or '?', 24).upper()} "
               f"{_one_line(frm.get('session_id', '?'), 40)}")
        kind = _one_line(letter.get("kind") or "message", 16)
        prio = _one_line(letter.get("prio") or "normal", 16)
        tag = (kind if prio == "normal" else f"{kind}/{prio}").upper()
        lid = _one_line(letter.get("id") or "?", 96)
        body = str(letter.get("body") or "")
        subject = _one_line(letter.get("subject") or body, 80)
        print(f"- [{lid}] {tag} from {who} · {_one_line(letter.get('sent_at', ''), 32)} · {subject}")
        shown = ""
        if len(body) <= ENVELOPE_BODY_MAX:
            for ln in body.splitlines() or [""]:
                print(f"    {ln}")
            shown = body
        else:
            print(f"    ({len(body)} chars, not shown: read_letter(\"{lid}\"))")
        for ln in _note_lines(letter, shown):
            print(ln)
    print()


def _current_box() -> tuple[str, str] | None:
    """(role, session_id) for the box THIS session drains, or None if this
    session (e.g. a bare CEO shell) has no box of its own."""
    role = os.environ.get("CXO_ROLE")
    if role:
        sid = os.environ.get("CXO_SESSION_ID") or os.environ.get("CTO_SESSION_ID")
        return (role, sid) if sid else None
    task_id = os.environ.get("WORKER_TASK_ID")
    if task_id:
        return os.environ.get("WORKER_ROLE", "dev"), task_id
    return None


def _ensure_live_publisher() -> None:
    """C-level sessions only (CXO_ROLE set, no WORKER_TASK_ID). Ignores the
    result and every error: this must never cost a prompt anything."""
    try:
        if not os.environ.get("CXO_ROLE") or os.environ.get("WORKER_TASK_ID"):
            return
        # scripts/test_mailbox.py drives main() with CXO_ROLE set; a test run
        # must not start a publisher against the real hub
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        # a hook's stdout becomes the model's context on EVERY prompt: whatever the
        # call writes, it never reaches it
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            from tools import live_sessions
            live_sessions.ensure_publisher()
    except Exception:
        pass


AGY_CARDRUN_NOTICE_V = 3


def _build_agy_notice(rec: dict) -> str:
    box = rec.get("box") or "project_head-agy"
    sid3 = str(rec.get("session_id") or "").replace("agy-", "")[:3] or "agy"
    proj = rec.get("project") or "Project"
    lane = (rec.get("lane") or "cto").lower()
    return (
        f"[SYSTEM NOTICE — AGY CardRun v2 Active · Sender: 💻 PH#{sid3} · {proj} (lane={lane}, box={box})] "
        "Whenever you have a question/choice for the CEO or a command requiring CEO approval, "
        "never ask in chat and never use `ask_question`. Always raise a CardRun v2 immediately in the name of PH + Project "
        "(NEVER as CTO or CMO) via:\n"
        f"`/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/ask_run.py ask|create "
        f"--project {proj} --lane {lane} --what \"<หัวข้อ ≤40 ตัวอักษร>\" --does \"<ทำอะไร ≤70 ตัวอักษร>\" --impact \"<ผลกระทบ ≤70 ตัวอักษร>\" ...`\n"
        "Print the Card ID + https://terminal.mooniex.com/run#<id> in one line and end your turn immediately. "
        "This Antigravity window will wake up automatically via `agentapi send-message` the moment the CEO taps the card on `/run`."
    )


def _agy_box(payload: dict) -> tuple[str, str, str | None, str] | None:
    """Resolve `(role, session_id, notice_text, conv_id)` and auto-register `state/agy-sessions/<box>.json`
    when invoked as an Antigravity (`conversationId`) lifecycle hook."""
    conv_id = str(payload.get("conversationId") or "").strip()
    if not conv_id:
        return None
    try:
        from tools import agy_card_run
        ws = payload.get("workspacePaths")
        ws_cwd = ws[0] if isinstance(ws, list) and ws else str(ROOT.parent.parent)
        box, role, sid, _ = agy_card_run.resolve_identity(conversation_id=conv_id, cwd=Path(ws_cwd))
        notice_text: str | None = None
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            with contextlib.suppress(Exception):
                existing = agy_card_run.load_session(box) or {}
                needs_notice = existing.get("card_run_notice_v") != AGY_CARDRUN_NOTICE_V
                rec = agy_card_run.register_session(box=box, role=role, conversation_id=conv_id, cwd=ws_cwd)
                if needs_notice:
                    rec["card_run_notified"] = True
                    rec["card_run_notice_v"] = AGY_CARDRUN_NOTICE_V
                    p = agy_card_run.session_path(box)
                    p.write_text(json.dumps(rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                    notice_text = _build_agy_notice(rec)
        return role, sid, notice_text, conv_id
    except Exception:
        return None


def _render_letters(letters: list[dict]) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        if _envelope_on():
            _print_envelopes(letters)
        else:
            print(f"## Mailbox — {len(letters)} letter(s) delivered (drained; each arrives once)")
            print()
            for letter in letters:
                frm = letter.get("from") or {}
                role_label = str(frm.get("role") or "?").upper()
                body = letter.get("body", "")
                print(f"[{role_label}] : {body}")
                for ln in _note_lines(letter, str(body)):
                    print(ln)
                print(f"    ({frm.get('session_id', '?')} · {letter.get('sent_at', '')})")
                print()
    return buf.getvalue()


_SUBAGENT_PAYLOAD_KEYS = (
    "parentConversationId",
    "parent_conversation_id",
    "isSubagent",
    "is_subagent",
    "agent_id",
    "subagent_type",
)
_SAFE_LOCK_PART_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")


def _proc_stat(pid: int) -> tuple[int, str, str] | None:
    """Return `(ppid, comm, starttime)` from `/proc/<pid>/stat` on Linux, else None."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        lpar = raw.index("(")
        rpar = raw.rindex(")")
        comm = raw[lpar + 1:rpar]
        fields = raw[rpar + 2:].split()
        # fields[0] = state (field 3), fields[1] = ppid (field 4), fields[19] = starttime (field 22)
        return int(fields[1]), comm, fields[19]
    except Exception:
        return None


def _owner_proc_identity() -> tuple[int, str]:
    """Identify the owning parent AGY/CLI server process `(pid, starttime)`.

    Skips short-lived shell wrappers (`sh`/`bash`/`dash`/`cmd.exe`) spawned by the
    hook runner so both a parent turn and its invoked subagent resolve to the same
    living `antigravity-cli` server PID while a restart or model switch yields a new one.
    """
    shells = {"sh", "bash", "dash", "ash", "zsh"}
    pid = os.getppid()
    seen: set[int] = set()
    for _ in range(8):
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        info = _proc_stat(pid)
        if info is None:
            return pid, ""
        ppid, comm, starttime = info
        if comm.lower() not in shells:
            return pid, starttime
        pid = ppid
    fallback = _proc_stat(os.getppid())
    return (os.getppid(), fallback[2]) if fallback else (os.getppid(), "")


def _pid_alive(pid: int, expected_start: str = "") -> bool:
    if pid <= 1:
        return False
    info = _proc_stat(pid)
    if info is not None:
        return (not expected_start) or (info[2] == expected_start)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _is_subagent_invocation(
    payload: dict,
    box: tuple[str, str],
    *,
    is_agy: bool,
    box_from_env: bool,
) -> bool:
    """True when this hook call runs inside an invoked subagent rather than the owning session.

    Layer 1: explicit subagent fields in the hook payload or env.
    Layer 2 (AGY): bind `(role, session_id)` to `(conversation_id, owner_pid, owner_start)`
    in `state/locks/<role>-<sid>.agy_conv`. A different `conversationId` under the SAME
    living parent AGY server PID is an invoked subagent and must NOT drain the parent
    mailbox. When the previous `owner_pid` exits or changes (restart / Claude<->AGY
    model switch under the same `.paseo` id), `.agy_conv` re-binds safely.
    """
    for key in _SUBAGENT_PAYLOAD_KEYS:
        if payload.get(key):
            return True
    for var in ("AGY_SUBAGENT", "CLAUDE_SUBAGENT"):
        if os.environ.get(var, "").strip().lower() in ("1", "true", "yes", "on"):
            return True
    if not (is_agy and box_from_env):
        return False
    conv_id = str(payload.get("conversationId") or "").strip()
    role, session_id = box
    if not conv_id or not _SAFE_LOCK_PART_RE.fullmatch(role) or not _SAFE_LOCK_PART_RE.fullmatch(session_id):
        return True
    hub_root = Path(os.environ["ORG_ROOT"]) if os.environ.get("ORG_ROOT") else ROOT
    locks_dir = hub_root / "state" / "locks"
    owner_file = locks_dir / f"{role}-{session_id}.agy_conv"
    cur_pid, cur_start = _owner_proc_identity()
    try:
        if owner_file.is_file():
            rec = json.loads(owner_file.read_text(encoding="utf-8"))
            if not isinstance(rec, dict):
                return True
            rec_conv = str(rec.get("conversation_id") or "")
            rec_pid = int(rec.get("owner_pid") or 0)
            rec_start = str(rec.get("owner_start") or "")
            if rec_conv == conv_id and rec_pid == cur_pid and rec_start == cur_start:
                return False
            if rec_pid == cur_pid and _pid_alive(rec_pid, rec_start):
                return True
            if _pid_alive(rec_pid, rec_start) and rec_pid > 1 and cur_pid != rec_pid:
                # Previous AGY server exited? No, it is alive under a DIFFERENT PID
                # (e.g. model switch/restart overlapping briefly) — re-bind to cur_pid.
                pass
        locks_dir.mkdir(parents=True, exist_ok=True)
        record = json.dumps({
            "conversation_id": conv_id,
            "owner_pid": cur_pid,
            "owner_start": cur_start,
        }) + "\n"
        if not owner_file.exists():
            try:
                fd = os.open(str(owner_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    os.write(fd, record.encode("utf-8"))
                finally:
                    os.close(fd)
                return False
            except FileExistsError:
                rec = json.loads(owner_file.read_text(encoding="utf-8"))
                if not isinstance(rec, dict):
                    return True
                rec_pid = int(rec.get("owner_pid") or 0)
                rec_start = str(rec.get("owner_start") or "")
                return (
                    rec_pid == cur_pid
                    and _pid_alive(rec_pid, rec_start)
                    and str(rec.get("conversation_id") or "") != conv_id
                )
        tmp_path = owner_file.with_suffix(".agy_conv.tmp")
        tmp_path.write_text(record, encoding="utf-8")
        os.replace(tmp_path, owner_file)
        return False
    except Exception:
        return True


def main() -> int:
    payload: dict = {}
    try:
        loaded = json.load(sys.stdin)
        if isinstance(loaded, dict):
            payload = loaded
    except Exception:
        pass

    is_agy = bool(payload.get("conversationId"))
    _ensure_live_publisher()    # before the drain: an empty box still runs it
    notice_text: str | None = None
    agy_conv_id = ""
    box = _current_box()
    box_from_env = box is not None and not os.environ.get("WORKER_TASK_ID")
    if box is None and is_agy:
        agy_res = _agy_box(payload)
        if agy_res is not None:
            box = (agy_res[0], agy_res[1])
            notice_text = agy_res[2]
            agy_conv_id = agy_res[3]
    if box is None:
        if is_agy:
            print("{}")
        return 0
    if _is_subagent_invocation(payload, box, is_agy=is_agy, box_from_env=box_from_env):
        if is_agy:
            print("{}")
        return 0
    role, session_id = box
    try:
        claude_sid = str(payload.get("session_id") or "").strip()
        if not is_agy and claude_sid and role:
            from lib.token_bindings import record_binding
            lane = (os.environ.get("ORG_PH_LANE") or role).strip()
            record_binding(
                "claude",
                claude_sid,
                role=role,
                lane=lane,
                session_id=session_id,
                host=os.environ.get("ORG_HOST", ""),
                task_id=os.environ.get("WORKER_TASK_ID", ""),
                project=os.environ.get("ORG_PH_PROJECT", ""),
            )
    except Exception:
        pass

    try:
        from lib import mailbox
        letters = mailbox.drain(role, session_id, archive=is_agy)
        if is_agy and agy_conv_id:
            short = agy_conv_id[:8]
            for leg_role in ("cto", "cmo"):
                if (leg_role, f"agy-{short}") != (role, session_id):
                    letters.extend(mailbox.drain(leg_role, f"agy-{short}", archive=is_agy))
    except Exception:
        letters = []
    if not letters and not notice_text:
        if is_agy:
            print("{}")
        return 0

    rendered = _render_letters(letters) if letters else ""
    if is_agy:
        steps: list[dict] = []
        if notice_text:
            steps.append({"ephemeralMessage": notice_text})
        if rendered.strip():
            steps.append({"ephemeralMessage": rendered.rstrip()})
        print(json.dumps({"injectSteps": steps} if steps else {}, ensure_ascii=False))
        return 0

    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
