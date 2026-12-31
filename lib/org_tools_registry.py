"""Single source of truth for the 17 CTO org tools' wiring.

Context: `runners/cto_mcp_server.py` (FastMCP, the real prod path via
`scripts/cto-claude.sh`) and `runners/cto.py` (claude_agent_sdk, used by
`main.py`'s one-shot mode and imported into `runners/cto_chat.py`'s REPL)
each hand-register the same 17 tools. The REAL business logic already lives
once, in shared modules (`lib/db.py`, `tools/delegate.py`, `tools/git_ops.py`,
`tools/wiki.py`, `lib/recall.py`, `lib/reflect.py`, `tools/revert_task.py`,
`lib/task_ownership.py`) — what was duplicated across the two runner files is
the TOOL REGISTRATION/WIRING boilerplate: arg parsing (JSON-array-or-CSV
decoding for `depends_on`/`touches`/`task_ids`), response formatting
(TOON vs plain-JSON vs prose), the cross-CTO ownership gate, and error
handling. That drift is audit finding W1
(`org:reference/2026-08-06-agents-system-audit.md`) — `cto_chat.py` fell
behind `cto_mcp_server.py` by 4 tools because there was no single place both
call-sites had to agree with.

This module is that single place: one `ToolSpec` per tool, holding enough
(name, description, arg schema, the core callable, the ownership-check flag,
the response-format rule) to drive BOTH a FastMCP `@mcp.tool()` registration
and a claude_agent_sdk `@tool(...)` registration, plus a `dispatch()` that
already runs the unified pipeline (ownership gate -> handler -> format ->
truncate -> uniform error wrapper) so the wiring can be exercised and proven
correct in isolation.

STEP 1 OF 2 (see wiki `org:reference/2026-08-06-agents-system-audit.md`,
Skill/Rule Recommendation #1). This module is NOT wired into
`runners/cto_mcp_server.py`, `runners/cto.py`, or `runners/cto_chat.py` yet —
that swap is a separate follow-up task once this registry is reviewed.

Descriptions are copied verbatim (content/wording, not incidental
docstring-indentation whitespace) from whichever of the two current files
had them; on the occasions the wording differs between the two files
(`create_task`, `check_collisions`, `get_task`, `merge_task`, `reopen_task`),
`runners/cto_mcp_server.py` wins, per the same "prod path is the correct
version" principle the task description applies to response formatting and
the `owner_cto` stamp. See the task's final report for the itemized list.
"""
from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from typing import Any, Callable

from lib import ceo_report
from lib import db
from lib import path_owners
from lib import recall as recall_lib
from lib import reflect as reflect_lib
from lib import roles as org_roles
from lib import router
from lib import telegram_out
from lib import toon
from lib.config import get_project, projects, self_host
from lib.notify import info, warn
from lib.task_ownership import is_mine, foreign_msg
from tools import ask_run as ask_run_tool
from tools import email_ceo as email_ceo_tool
from tools import start_clevel_remote as start_clevel_remote_tool
from tools import decide as decide_tool
from tools import mac_read as mac_read_tool
from tools import wiki as wiki_tools
from tools.inject_prompt import _build_task_md, _write_task_md
from pathlib import Path
from tools.delegate import delegate_task as do_delegate, delegate_parallel
from tools.worker_reap import close_dev as do_close_dev
from tools.git_ops import merge_task as do_merge, _run, _resolve_merge_ref, _repo_path_for_host
from tools.worktree import branch_name
from tools import send_to_cxo as send_to_cxo_mod

ROLE = "cto"

# Sentinel: a Param with this default has none — the caller must supply it.
_REQUIRED = object()


@dataclass(frozen=True)
class Param:
    name: str
    type: type
    default: Any = _REQUIRED

    @property
    def required(self) -> bool:
        return self.default is _REQUIRED


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    params: tuple[Param, ...]
    handler: Callable[..., Any]
    is_async: bool = False
    # task_id-keyed cross-CTO ownership gate (lib.task_ownership). Only
    # delegate_task/merge_task/reopen_task/revert_task_tool need it — the
    # rest are either read-only or don't mutate another CTO's task.
    needs_ownership_check: bool = False
    # reopen_task alone short-circuits on a missing task BEFORE the
    # ownership check (returns this literal, unformatted). The other three
    # ownership-gated tools have no such branch — a missing task falls
    # through to the handler, which raises/returns its own "not found"
    # shape (preserved faithfully, not homogenized).
    ownership_not_found_message: str | None = None
    # "toon" for list/dict-shaped data (matching cto_mcp_server.py's
    # existing pattern + the audit's token-efficiency recommendation,
    # ADR-0010); "text" for tools that already return human prose (wiki
    # page bodies, recall/reflect's pre-formatted digests, status strings).
    response_format: str = "toon"
    # Char cap applied to the FORMATTED string, matching cto_mcp_server.py's
    # current slicing exactly (None where cto_mcp_server.py doesn't slice).
    limit: int | None = None


def _parse_list_arg(raw: str) -> list:
    """JSON array string, or comma-separated string, -> list.

    Single shared implementation of the parsing that was previously
    hand-duplicated (identically) in both create_task and check_collisions,
    in both runner files.
    """
    if not raw:
        return []
    try:
        return json.loads(raw)
    except Exception:
        return [s.strip() for s in raw.split(",") if s.strip()]


# --- Handlers: arg-parsing + call into the shared business-logic modules ---
# (No business logic lives here — every handler is a thin call into
# lib.db / tools.* / lib.recall / lib.reflect, matching what each tool's
# body did in cto_mcp_server.py.)

def _h_wiki_read(*, path: str) -> str:
    return wiki_tools.wiki_read(path)


def _h_wiki_list(*, prefix: str = "") -> list[str]:
    return wiki_tools.wiki_list(prefix)[:200]


def _h_wiki_search(*, query: str) -> list[dict]:
    return wiki_tools.wiki_search(query)


def _h_wiki_write(*, path: str, content: str, message: str = "") -> str:
    return wiki_tools.wiki_write(path, content, role=ROLE, message=message or None)


def _h_create_task(*, project: str, role: str, title: str, description: str,
                    depends_on: str = "", touches: str = "",
                    host: str = "", needs: str = "") -> str:
    # `needs` has no column (lib/db.py is locked); lib.router.pick_host reads
    # it back from a `needs: a, b` line in the description's header (W2.11:
    # only the first block counts), which add_needs_line writes there. A full
    # header raises ValueError, which dispatch turns into an "ERROR: ..." reply
    # before any task row exists.
    description = router.add_needs_line(description, needs)
    deps = _parse_list_arg(depends_on)
    paths = _parse_list_arg(touches)
    # The regression this must not reintroduce (task-78ef13b0 point 1):
    # cto.py's t_create_task called db.create_task(...) WITHOUT owner_cto=,
    # unlike cto_mcp_server.py. lib.db.create_task does independently fall
    # back to CTO_SESSION_ID/CXO_SESSION_ID env when owner_cto is omitted
    # (see lib/db.py:267-268, the 2026-06-12 issue #15 fix) — so the two
    # runners currently produce the SAME stamped owner_cto today. Stamping
    # explicitly here, matching cto_mcp_server.py, does not rely on that
    # internal fallback staying in place and is the behavior the task
    # explicitly calls "correct".
    tid = db.create_task(
        project=project, role=role, title=title, description=description,
        depends_on=deps, touches=paths,
        host=(host.strip() or None),
        owner_cto=os.environ.get("CTO_SESSION_ID"),
    )
    info(f"task created {tid} → {role} on {project} touches={paths}")
    return tid


def _h_check_collisions(*, project: str, touches: str) -> list[dict] | dict:
    paths = _parse_list_arg(touches)
    conflicts = db.find_conflicts(project, paths)
    # A Project Head session carries ORG_PH_PROJECT (lib/roles.py). Only then is the caller's
    # project known: it gets {"conflicts": <the bare list>, "path_owner": [...]} so it
    # sees, before merging, which paths another project or no PH owns (config/path-owners.yaml).
    # Every other caller keeps the bare list, byte for byte.
    ph_project = (os.environ.get("ORG_PH_PROJECT") or "").strip()
    if not ph_project:
        return conflicts
    out: dict = {"conflicts": conflicts, "path_owner": []}
    try:
        out["path_owner"] = [
            {"path": p, "owner": o}
            for p, o in path_owners.owners_for(paths).items()
            if o and o.casefold() != ph_project.casefold()
        ]
    except Exception as e:   # a bad owners file must not hide the conflicts above
        out["path_owner_error"] = f"{type(e).__name__}: {e}"
    return out


_SLIM_KEYS = (
    "id", "project", "role", "status", "title", "pid", "branch",
    "worktree", "iteration", "depends_on", "report", "review",
    "delegate_log",
)


def _slim_task(t: dict | None) -> dict | None:
    """Drop `description` from a task row before it crosses the MCP surface.

    The description is the brief the C-level wrote itself — often thousands of
    words — and every delegate/get call was echoing the whole thing straight
    back into its context. Measured on task-cda4f469 (2026-08-12): five
    delegate calls, five full copies. Internal callers keep using
    db.get_task() and still get the full row; only what the model sees is
    trimmed. Pass include_description=True on get_task when the text is
    genuinely needed.
    """
    if not t:
        return t
    return {k: t[k] for k in _SLIM_KEYS if k in t}


async def _h_delegate_task(*, task_id: str, host: str = "") -> dict:
    return _slim_task(await do_delegate(task_id, host=(host.strip() or None)))


async def _h_delegate_parallel_tasks(*, task_ids: str) -> list[dict]:
    ids = json.loads(task_ids)
    return await delegate_parallel(ids, max_concurrent=3)


def _h_get_task(*, task_id: str, include_description: bool = False) -> dict | None:
    t = db.get_task(task_id)
    return t if include_description else _slim_task(t)


def _h_review_diff(*, task_id: str, full: bool = False) -> str:
    """Diff a task's branch vs the project default branch (Org Mesh W0.2).

    Diffed from this host's runtime checkout (`_repo_path_for_host`), never
    the task's own `worktree` path — that path only exists on the worker's
    own host (winbox, Contabo), never on the hub. `_resolve_merge_ref`
    prefers the local branch ref and falls back to `origin/<branch>` when
    the worker pushed from elsewhere.
    """
    t = db.get_task(task_id)
    if not t or not t.get("worktree"):
        return "no worktree"
    proj = get_project(t["project"])
    base = proj["default_branch"]
    branch = t.get("branch") or branch_name(t["role"], task_id)
    host = self_host()
    repo = Path(_repo_path_for_host(proj, host))
    has_origin = bool(proj.get("remote"))
    if has_origin:
        _run(["git", "fetch", "origin", base], cwd=repo)
    base_ref = f"origin/{base}" if has_origin else base
    branch_ref = _resolve_merge_ref(repo, branch)
    args = ["git", "diff"] + ([] if full else ["--stat"]) + [f"{base_ref}...{branch_ref}"]
    out = _run(args, cwd=repo)
    if full:
        lines = out.splitlines()
        if len(lines) > 2000:
            out = "\n".join(lines[:2000]) + f"\n... ({len(lines) - 2000} more lines truncated)"
    return out


def _h_merge_task(*, task_id: str, override_touches_check: bool = False) -> dict:
    # Org restructure P2 (plan §1.2, T9): with ORG_PH_ROLES on, merge_task
    # judges the calling session's own role (its CXO_ROLE) against can_merge
    # in policies/agents.yaml. Off, every caller merges as "cto", as before.
    role = (caller_role() or ROLE) if org_roles.ph_roles_on() else ROLE
    return do_merge(task_id, role=role, override_touches_check=override_touches_check)


def _h_close_dev(*, task_id: str, reason: str = "cto: manual close") -> dict:
    return do_close_dev(task_id, reason=reason)


def _h_reopen_task(*, task_id: str, feedback: str) -> str:
    t = db.get_task(task_id)
    # Newest instruction first. Appending stacked contradictory versions:
    # task-cda4f469 (2026-08-12) reached iteration 3 with the original rule,
    # then two corrections to it, all live in one document, read top-down by
    # each respawned DEV — which acted on the stale rules twice before
    # reaching the current one.
    new_desc = (
        f"## CTO Feedback (iter {t['iteration']+1}) — supersedes everything below\n"
        f"{feedback}\n\n---\n\n{t['description']}"
    )
    db.update_status(
        task_id, "pending",
        description=new_desc,
        iteration=t["iteration"] + 1,
        assigned_agent=None,
        actor="cto",
        force=True,  # reopen is an intentional resurrection (may target done)
    )

    # GH #158 part 1: the worker reads TASK.md, not the DB — rebuild it from the
    # updated row so the feedback lands on top ("supersedes everything below"),
    # same order as the description. Only when the worktree still exists:
    # _write_task_md creates missing directories, and a phantom worktree dir
    # would make delegate believe a removed worktree is still there.
    wt = t.get("worktree")
    if wt and Path(wt).is_dir():
        _write_task_md(wt, _build_task_md(db.get_task(task_id)))

    warn(f"reopened {task_id} (iter {t['iteration']+1})")
    return "reopened"


def _h_list_projects() -> list[dict]:
    return list(projects().values())


def _h_stats() -> dict:
    return db.stats()


def _h_recall(*, query: str, project: str = "", limit: int = 5) -> str:
    return recall_lib.recall_text(query, project=project or None, limit=limit)


def _h_reflect(*, days: int = 7, project: str = "") -> str:
    return reflect_lib.reflect_text(days=days, project=project or None)


async def _h_revert_task_tool(*, task_id: str, force: bool = False) -> dict:
    from tools.revert_task import revert_task
    return revert_task(task_id, force=force)


def _h_send_to_cxo(*, role: str, message: str, spawn: bool = False, subject: str = "",
                   kind: str = "", prio: str = "") -> str:
    # A Project Head talks only to the C-level of its own lane and never
    # starts a session (plan §3.2).
    if org_roles.is_project_head(caller_role()):
        lane = (os.environ.get("ORG_PH_LANE") or "").strip().lower()
        if spawn:
            raise PermissionError("a Project Head cannot start a C-level session (plan §3.2)")
        if (role or "").strip().lower() != lane:
            raise PermissionError(
                f"a Project Head writes only to its own C-level ({lane or 'ORG_PH_LANE unset'}), "
                f"not {role!r}; ask your C-level to pass it on (plan §3.2)")
    # an empty field is left out, so a call without them is exactly the old call
    kw = {k: v for k, v in (("subject", subject), ("kind", kind), ("prio", prio)) if v}
    if spawn:
        return send_to_cxo_mod.spawn(role, message, **kw)
    return send_to_cxo_mod.send(role, message, **kw)


def _h_read_letter(*, id: str) -> str:
    from tools import letters
    return letters.read_text(id)


def _h_list_letters(*, unread_only: bool = False, limit: int = 20) -> str:
    from tools import letters
    return letters.list_text(unread_only=unread_only, limit=limit)


def _h_report_to_ceo(*, order_id: int, status: str, detail: str) -> str:
    return ceo_report.report_to_ceo(order_id, status, detail)


def _h_send_media_to_ceo(*, path: str, caption: str = "") -> dict:
    return telegram_out.send_media_to_ceo(path, caption=caption)


def _h_send_media_batch_to_ceo(*, paths: str, caption: str = "") -> dict:
    return telegram_out.send_media_batch_to_ceo(_parse_list_arg(paths), caption=caption)


def _h_decide(*, site: str, state: str, provider: str = "") -> dict:
    d = decide_tool.decide(site, state, provider=(provider.strip() or None))
    return d.to_dict()


# Run Inbox (docs/design/run-inbox/DESIGN.md §6, §13). The checks, the token
# and the HTTP calls all live in tools/ask_run.py, the same code the CLI runs;
# these handlers only move the blocking call off the server's event loop.
async def _h_ask_run(*, host: str, why: str, script: str = "", args: list[str] | None = None,
                     command: str = "", expected: str = "", risk: str = "amber",
                     timeout_s: int = 300, expects_input: bool = False, shell: str = "",
                     cwd: str = "", env_keys: list[str] | None = None, session: str = "",
                     role: str = "", task: str = "", dry_run: bool = False,
                     spend: dict | None = None, no_spend: str = "",
                     what: str = "", does: str = "", impact: str = "",
                     template: str = "", fields: dict | None = None) -> str:
    arguments = {
        "host": host, "why": why, "script": script, "args": args, "command": command,
        "expected": expected, "risk": risk, "timeout_s": timeout_s,
        "expects_input": expects_input, "shell": shell, "cwd": cwd, "env_keys": env_keys,
        "session": session, "role": role, "task": task, "dry_run": dry_run,
        "spend": spend, "no_spend": no_spend,
        "what": what, "does": does, "impact": impact,
        "template": template, "fields": fields,
    }
    result = await asyncio.to_thread(ask_run_tool.mcp_ask, arguments)
    return json.dumps(result, indent=2, ensure_ascii=False)


async def _h_ask_ceo(*, question: str = "", options: list[str] | None = None, why: str = "",
                     recommended: int = 0, free_text: bool = True, expires_h: float = 24.0,
                     session: str = "", role: str = "", host: str = "", task: str = "",
                     dry_run: bool = False, questions: list[dict] | None = None,
                     media: list[dict] | None = None, pick: str = "", job: str = "",
                     what: str = "", does: str = "", impact: str = "",
                     template: str = "", fields: dict | None = None) -> str:
    arguments = {
        "question": question, "options": options, "why": why, "recommended": recommended,
        "free_text": free_text, "expires_h": expires_h, "session": session, "role": role,
        "host": host, "task": task, "dry_run": dry_run, "questions": questions,
        "media": media, "pick": pick, "job": job,
        "what": what, "does": does, "impact": impact,
        "template": template, "fields": fields,
    }
    result = await asyncio.to_thread(ask_run_tool.mcp_ask_ceo, arguments)
    return json.dumps(result, indent=2, ensure_ascii=False)


async def _h_ask_run_wait(*, id: str, max_wait_s: float = 600.0, interval_s: float = 5.0,
                          tail_lines: int = 40) -> str:
    result = await asyncio.to_thread(
        ask_run_tool.wait_result, id, max_wait_s=max_wait_s, interval_s=interval_s,
        tail_lines_n=tail_lines)
    return json.dumps(result, indent=2, ensure_ascii=False)


# Mac read-only window (docs/design/mac-read.md): the call, the lane scope and the redaction are in
# tools/mac_read.py and the Console; this only moves the blocking HTTP call off the event loop.
async def _h_mac_read(*, verb: str, args: dict | None = None) -> str:
    result = await asyncio.to_thread(mac_read_tool.mac_read, verb, args or {})
    return json.dumps(result, indent=2, ensure_ascii=False)


async def _h_email_ceo(*, kind: str, title: str, need: str = "", why: str = "", if_not: str = "",
                      link: str = "", ref: str = "", due: str = "", session: str = "", role: str = "",
                      dry_run: bool = False) -> str:
    arguments = {"kind": kind, "title": title, "need": need, "why": why, "if_not": if_not, "link": link,
                 "ref": ref, "due": due, "session": session, "role": role, "dry_run": dry_run}
    result = await asyncio.to_thread(email_ceo_tool.mcp_send, arguments)
    return json.dumps(result, indent=2, ensure_ascii=False)


async def _h_start_clevel_remote(*, host: str, role: str, resume_session_id: str = "") -> str:
    return await asyncio.to_thread(
        start_clevel_remote_tool.start_clevel_remote, host, role, resume_session_id)


REGISTRY: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="start_clevel_remote",
        description="Start or resume a non-singleton C-level on another mesh host. C-level callers only; "
                    "requires ORG_MESH_DISPATCH and the dispatch key. Limited to one start per "
                    "host/role per 10 minutes and six per hour; every call is audited.",
        params=(Param("host", str), Param("role", str), Param("resume_session_id", str, "")),
        handler=_h_start_clevel_remote,
        is_async=True,
        response_format="text",
    ),
    ToolSpec(
        name="wiki_read",
        description=(
            'Read a wiki page. Namespaced ("org:x.md") or unprefixed '
            "(default namespace)."
        ),
        params=(Param("path", str),),
        handler=_h_wiki_read,
        response_format="text",
        limit=8000,
    ),
    ToolSpec(
        name="wiki_list",
        description="List wiki pages under an optional prefix.",
        params=(Param("prefix", str, ""),),
        handler=_h_wiki_list,
        response_format="toon",
    ),
    ToolSpec(
        name="wiki_search",
        description="Grep wiki for a query string.",
        params=(Param("query", str),),
        handler=_h_wiki_search,
        response_format="toon",
    ),
    ToolSpec(
        name="wiki_write",
        description=(
            "Create or update a wiki page. CTO only. Auto-commits to wiki "
            "git repo."
        ),
        params=(Param("path", str), Param("content", str), Param("message", str, "")),
        handler=_h_wiki_write,
        response_format="text",
    ),
    ToolSpec(
        name="create_task",
        description=(
            "Create a task in the queue. Returns task_id.\n\n"
            "depends_on accepts JSON array string or comma-separated task_ids.\n"
            "touches accepts JSON array string or comma-separated repo-relative "
            "paths that this task is expected to modify. Used for collision "
            "detection: a delegate_task call with overlapping touches against "
            "an in-flight task is blocked and the task is marked "
            "status='conflict'.\n"
            "needs (optional) accepts JSON array string or comma-separated host "
            "capabilities the job requires (e.g. 'win_gui, chrome'); it is added "
            "to the end of the description's first block (the lines before the "
            "first blank line, max 5) as a `needs: a, b` line, which the host "
            "router reads when ORG_HOST_ROUTER is on and no host is named. A "
            "`needs:` or `override:` line written anywhere after that block is "
            "ignored, so put your own directive lines first."
        ),
        params=(
            Param("project", str), Param("role", str), Param("title", str),
            Param("description", str), Param("depends_on", str, ""),
            Param("touches", str, ""), Param("host", str, ""),
            Param("needs", str, ""),
        ),
        handler=_h_create_task,
        response_format="text",
    ),
    ToolSpec(
        name="check_collisions",
        description=(
            "Preview path collisions before creating a task.\n\n"
            "touches accepts JSON array string or comma-separated paths. "
            "Returns JSON list of in-flight tasks (status "
            "pending/in_progress/rate_limited/conflict) whose touches "
            "intersect the supplied paths. Empty list = safe to delegate.\n\n"
            "A Project Head (ORG_PH_PROJECT set) gets an object instead: "
            "{conflicts: <that list>, path_owner: [{path, owner}]}, where owner is "
            "another project that owns the path or \"shared\" (config/path-owners.yaml); "
            "its own and unowned paths are left out. Any owner entry = tell CTO Main "
            "before merging."
        ),
        params=(Param("project", str), Param("touches", str)),
        handler=_h_check_collisions,
        response_format="toon",
    ),
    ToolSpec(
        name="delegate_task",
        description=(
            "Spawn a DEV subprocess to execute a task. Blocks until DEV "
            "reports back."
        ),
        params=(Param("task_id", str), Param("host", str, "")),
        handler=_h_delegate_task,
        is_async=True,
        needs_ownership_check=True,
        response_format="toon",
        limit=6000,
    ),
    ToolSpec(
        name="delegate_parallel_tasks",
        description=(
            "Delegate multiple tasks concurrently (max 3 at once). task_ids "
            "is JSON array."
        ),
        params=(Param("task_ids", str),),
        handler=_h_delegate_parallel_tasks,
        is_async=True,
        response_format="toon",
        limit=8000,
    ),
    ToolSpec(
        name="get_task",
        description=(
            "Read a task row. Includes both `report` (DEV completion "
            "summary) and `delegate_log` (runner-level collision/spawn "
            "errors). The task `description` is omitted by default — it is "
            "the brief you wrote yourself and is often thousands of words; "
            "pass include_description=True only when you actually need it."
        ),
        params=(Param("task_id", str), Param("include_description", bool, False)),
        handler=_h_get_task,
        response_format="toon",
        limit=6000,
    ),
    ToolSpec(
        name="review_diff",
        description=(
            "Get the diff of a task's worktree branch vs project default "
            "branch."
        ),
        params=(Param("task_id", str), Param("full", bool, False)),
        handler=_h_review_diff,
        response_format="text",
        limit=8000,
    ),
    ToolSpec(
        name="merge_task",
        description=(
            "Merge a task's branch into project default branch + push. "
            "CTO only.\n\n"
            "If the task declared `touches`, files changed outside that "
            "declaration block the merge (result.touches_violation=true, "
            "branch/worktree kept, status set back to review) — inspect "
            "with review_diff, then retry with override_touches_check=True "
            "once you've confirmed the extra files are legitimate."
        ),
        params=(Param("task_id", str), Param("override_touches_check", bool, False)),
        handler=_h_merge_task,
        needs_ownership_check=True,
        response_format="toon",
    ),
    ToolSpec(
        name="close_dev",
        description=(
            "End a DEV whose task has reached review/done: terminate its "
            "process and close its iTerm tab. CTO only.\n\n"
            "This is the layer-1 decision path — normally merge_task calls "
            "this for you; call it directly when you're closing a task out "
            "without merging (e.g. rejected work). Refuses (without "
            "raising) unless status is review/done and a pid is recorded — "
            "never touches an in-progress or blocked task. Verifies the "
            "pid still belongs to this task before signalling it (a "
            "recycled pid is never signalled, only its tab is closed). "
            "Idempotent — safe to call twice on the same task."
        ),
        params=(Param("task_id", str), Param("reason", str, "cto: manual close")),
        handler=_h_close_dev,
        needs_ownership_check=True,
        response_format="toon",
    ),
    ToolSpec(
        name="reopen_task",
        description=(
            "Mark a task pending again with feedback. Increments iteration "
            "counter."
        ),
        params=(Param("task_id", str), Param("feedback", str)),
        handler=_h_reopen_task,
        needs_ownership_check=True,
        ownership_not_found_message="not found",
        response_format="text",
    ),
    ToolSpec(
        name="list_projects",
        description="List all known projects from config.",
        params=(),
        handler=_h_list_projects,
        response_format="toon",
    ),
    ToolSpec(
        name="stats",
        description="Get task counts by status.",
        params=(),
        handler=_h_stats,
        response_format="toon",
    ),
    ToolSpec(
        name="recall",
        description=(
            "Recall relevant PAST org work for a free-text query.\n\n"
            "Ranks prior tasks by term overlap and returns a compact digest "
            "of each match — final status, merge sha, branch, and a gist of "
            "the DEV report — read back from the task/event log (which is "
            "otherwise write-only). Call this BEFORE planning or creating "
            "tasks to avoid relighting work already done. Read-only. "
            "Optionally scope to one project key."
        ),
        params=(Param("query", str), Param("project", str, ""), Param("limit", int, 5)),
        handler=_h_recall,
        response_format="text",
    ),
    ToolSpec(
        name="reflect",
        description=(
            "Reflect on recent org state — what merged, what's open/stuck, "
            "and any recurring failure signal over the last `days`. "
            "Read-side companion to recall(): recall answers 'what did we "
            "do about X', reflect answers 'where do things stand now'. Call "
            "at session start for situational awareness. Read-only; "
            "surfaces patterns for you to judge, never auto-acts."
        ),
        params=(Param("days", int, 7), Param("project", str, "")),
        handler=_h_reflect,
        response_format="text",
    ),
    ToolSpec(
        name="revert_task_tool",
        description=(
            "Revert a previously merged task. CTO only.\n\n"
            "Refuses if task status is not merged/done. Refuses if merge "
            "SHA is >RVR_DEPTH_LIMIT commits behind HEAD unless force=True.\n\n"
            "Re-fires auto_deploy on success if the project has it enabled "
            "and not requires_ceo_ack."
        ),
        params=(Param("task_id", str), Param("force", bool, False)),
        handler=_h_revert_task_tool,
        is_async=True,
        needs_ownership_check=True,
        response_format="toon",
    ),
    ToolSpec(
        name="send_to_cxo",
        description=(
            "Send a message into another C-level's (cto/cmo/cgo/cfo/coo) live "
            "chat tab -- e.g. CTO asking CFO for a budget approval, or CMO "
            "asking CGO for an attribution check. Sender is auto-detected "
            "from this session's role; a role-mismatched call is rejected. "
            "spawn=True opens a new ephemeral tab for that role instead of "
            "typing into its primary tab, when no session is running.\n\n"
            "Routing is ownership-gated, not free-form broadcast: you may "
            "message only the session that spawned you, or a session you "
            "spawned yourself (max 3 delegation hops counting the "
            "originator as level 1) -- refused otherwise, loudly, naming "
            "the whole chain. A primary (non-spawned) C-level session may "
            "always reach another primary C-level as a peer -- that is the "
            "routine cross-role request this tool exists for.\n\n"
            "role='project_head-<id>' writes to a live Project Head on this "
            "host (the name bash scripts/live-sessions.sh prints). A Project "
            "Head itself writes only to its own C-level.\n\n"
            "You OWN the outcome of what you delegate here: if the C-level "
            "you ask gets it wrong, that is on you, not them -- asking "
            "someone else to do it never transfers accountability for it.\n\n"
            "subject: one line, at most 80 characters, saying what the letter "
            "is about; the recipient sees it in the envelope line before the "
            "body. Leave it out and, in envelope mail, the first 80 characters "
            "of the message stand in and the result carries a warning.\n\n"
            "kind: ask, blocker, report, fyi, answer or message (default). "
            "'order' is refused: an order is the CEO's, made only by "
            "relay_to_session. prio: normal or urgent; leave it out and an ask "
            "or blocker is urgent (wakes the reader at once), anything else "
            "normal (the wake may wait for the next batch). Both are stored "
            "only in envelope mail (ORG_MAIL_ENVELOPE); otherwise they are "
            "checked and ignored. A fyi or report (the kind, else a message "
            "that opens 'fyi · …' or 'report · …') never wakes a C-level "
            "reader, urgent or not: it waits for that session's next prompt."
        ),
        params=(
            Param("role", str),
            Param("message", str),
            Param("spawn", bool, False),
            Param("subject", str, ""),
            Param("kind", str, ""),
            Param("prio", str, ""),
        ),
        handler=_h_send_to_cxo,
        response_format="text",
    ),
    ToolSpec(
        name="report_to_ceo",
        description=(
            "Close out a CEO order relayed via SomPong (task-df6de4d4). Call "
            "this the moment a `[CEO via SomPong ... order #N]` letter's work "
            "is done, has failed, or is genuinely blocked -- and ALWAYS "
            "before leaving it unanswered. `order_id` is the number from "
            "that letter's own footer. `status` must be exactly one of "
            "done/failed/blocked -- anything else writes nothing at all, "
            "not even a partial update.\n\n"
            "Writes a reply letter into SomPong's mailbox (so the CEO's own "
            "wording survives, not just a status enum) and then closes the "
            "obligation ledger row. Closing an unknown or already-closed "
            "order_id is reported honestly as a failure, never silently "
            "treated as success -- if this tool doesn't say 'closed', the "
            "CEO has not been told."
        ),
        params=(
            Param("order_id", int),
            Param("status", str),
            Param("detail", str),
        ),
        handler=_h_report_to_ceo,
        response_format="text",
    ),
    ToolSpec(
        name="send_media_to_ceo",
        description=(
            "Upload the file at `path` to the CEO's real Telegram chat via "
            "SomPong as an actual file -- never a link. Picks "
            "sendPhoto/sendVideo/sendDocument by probing the file's real "
            "content, not its extension.\n\n"
            "Refuses outright, naming the size in the error, for anything "
            "over Telegram's 50 MB cap -- it never silently downgrades an "
            "oversized file to a link instead. Also refuses to send unless "
            "the configured bot's identity verifies as @SSomPongBot, since "
            "a wrong token can still come back \"ok\": true from Telegram "
            "while landing in the wrong chat.\n\n"
            "Returns the same {\"ok\": bool, \"reason\": str|None} shape as "
            "report_to_ceo/send_to_cxo's underlying transport. Never raises."
        ),
        params=(Param("path", str), Param("caption", str, "")),
        handler=_h_send_media_to_ceo,
    ),
    ToolSpec(
        name="send_media_batch_to_ceo",
        description=(
            "Upload multiple files to the CEO's real Telegram chat via "
            "SomPong in one call (CEO orders #42/#43). `paths` accepts a "
            "JSON array string or comma-separated list of local file "
            "paths.\n\n"
            "Each file is routed independently by its own size: a file "
            "that fits under Telegram's 50 MB cap always goes out as a "
            "real file, never a link -- photos/videos are grouped into "
            "Telegram album(s) (up to 10 per album, more files sent as "
            "further albums), documents can't share an album with "
            "photos/videos so each goes out on its own. A file over 50 MB "
            "is uploaded instead to the CEO's Google Drive `Desktop "
            "Cloud` folder -- verified by a fresh folder listing, never "
            "assumed from the upload response -- and reported to the CEO "
            "as a text message naming the file, its real size, and the "
            "link, and why it wasn't sent as a file. This is the ONLY "
            "case that ever produces a link; anything that fits still "
            "uploads as a real file.\n\n"
            "Returns {\"ok\": bool, \"results\": [{\"path\", \"status\", "
            "\"reason\", \"link\"}]} in the same order as `paths` -- "
            "`status` is exactly one of uploaded/linked/failed per file, "
            "so a partial batch is never reported as a flat success. "
            "Never raises."
        ),
        params=(Param("paths", str), Param("caption", str, "")),
        handler=_h_send_media_batch_to_ceo,
    ),
    ToolSpec(
        name="decide",
        description=(
            "Answer a fixed-schema typed question from unstructured text — "
            "'what state is this page in', 'which skill fires', 'route this "
            "message' — via config/decisions/<site>.yaml's declared options, "
            "instead of an agent reasoning it out in context. See "
            "docs/design/decision-layer.md for the full spec.\n\n"
            "`site` must be a declared decision site (python tools/decide.py "
            "sites lists them). `state` is the smallest sufficient text state "
            "— never a screenshot; Jev/System One models take no images. "
            "`provider` optionally forces one rung of the site's provider "
            "ladder (rules|openrouter|jev) instead of running it in order.\n\n"
            "Tries `rules` (free, regex, always on) first; the paid rungs "
            "(openrouter, jev) are OFF by default and only run when their own "
            "env gates are explicitly set (DECIDE_PROVIDER=openrouter + "
            "OPENROUTER_API_KEY + DECIDE_BUDGET_USD>0 for openrouter; "
            "JEV_API_KEY + JEV_API_URL for jev, which is early-access and "
            "unverified) — a bare call never spends money.\n\n"
            "Every call writes one row to the decision ledger "
            "(state/decisions/<month>.jsonl), whatever the outcome, tagged "
            "with this session's CTO_SESSION_ID and any WORKER_TASK_ID."
        ),
        params=(
            Param("site", str), Param("state", str), Param("provider", str, ""),
        ),
        handler=_h_decide,
        response_format="toon",
    ),
    ToolSpec(
        name="ask_run",
        description=(
            "Ask the CEO to run one command on a host via the Run Inbox (a card on "
            "his phone). The CEO's tap is the only authority; the tool never "
            "approves.\n\n"
            "Raise it AT ONCE when a blocker needs his tap — never ask in chat "
            "whether you may send a card first (CEO 2026-10-02): the card is the "
            "question, he approves or cancels it there. Then tell him in one line "
            "(id + url + why).\n\n"
            "Workers send script='repo@sha:path' at a pushed commit (+ args); "
            "command='...' is for C-level roles only (policies/agents.yaml "
            "c_level). A secret-shaped value anywhere in the ask is refused before "
            "anything is sent; name an env var instead ($NAME, env_keys). "
            "session/role/task default to this session's env. Returns {id, url, "
            "risk, expires_at} at once; dry_run=True returns the JSON body and "
            "sends nothing. Same code as tools/ask_run.py "
            "(docs/design/run-inbox/DESIGN.md §13).\n\n"
            "A command that SPENDS credit carries spend={provider, billing: api|account, "
            "unit: usd|credits, estimate, cap, how, balance_after?, budget?} and the "
            "command itself carries the cap as --max-usd N / --max-credits N (CEO "
            "2026-10-14). balance_after defaults to the spend guard's balance for "
            "openrouter/fal. A command that only looks like spend (a balance read) "
            "sends no_spend='<reason>'. A spend-shaped command with neither is posted "
            "with a warning on the card (RUN_INBOX_SPEND_LABEL=warn, the default); "
            "under enforce the hub refuses it, and a label runs only on a script "
            "card with no cwd, for a .py listed in config/spend-tools.txt, pinned to main's tip."
        ),
        params=(
            Param("host", str), Param("why", str), Param("script", str, ""),
            Param("args", list[str], None), Param("command", str, ""),
            Param("expected", str, ""), Param("risk", str, "amber"),
            Param("timeout_s", int, 300), Param("expects_input", bool, False),
            Param("shell", str, ""), Param("cwd", str, ""),
            Param("env_keys", list[str], None), Param("session", str, ""),
            Param("role", str, ""), Param("task", str, ""), Param("dry_run", bool, False),
            Param("spend", dict, None), Param("no_spend", str, ""),
            Param("what", str, ""), Param("does", str, ""), Param("impact", str, ""),
            Param("template", str, ""), Param("fields", dict, None),
        ),
        handler=_h_ask_run,
        is_async=True,
        response_format="text",
    ),
    ToolSpec(
        name="ask_ceo",
        description=(
            "Ask the CEO a question with 2-4 answers he taps on his phone "
            "(Run Inbox question card, /run). Use it for ANY question to the CEO "
            "instead of asking in chat: the card is the question, with your why "
            "and your options. The CEO's tap is the only authority; the tool "
            "never answers. NEVER use it to run a command, spend money or touch "
            "a secret: those go on a command card (ask_run, Face ID), and a "
            "command-shaped or money-naming question or option is refused.\n\n"
            "options: 2-4 labels, one line each, 1-120 chars, unique; "
            "recommended: 1-based option number, 0 = none; free_text: false "
            "means an option is required and the CEO gets no text box; "
            "expires_h: 24 by default, from 10 minutes to 7 days. C-level "
            "sessions only. A secret-shaped value anywhere is refused before "
            "anything is sent. session/role/host/task default to this session's "
            "env (host: ORG_HOST, else the machine's own name). Returns {id, url, "
            "expires_at} at once; read the answer with ask_run_wait on the id "
            "(it returns the hub's record, which is what you cite as the CEO's "
            "decision; the mailbox letter is only a wake-up). dry_run=True "
            "returns the JSON body and sends nothing. Same code as "
            "tools/ask_run.py ask (docs/design/run-inbox/QUESTIONS.md §9). "
            "job: optional stable key for one question; cancels this requester's pending "
            "cards for that job before posting a replacement. "
            "Several questions at once: pass questions=[{question, why, options, "
            "recommended, free_text}, ...] (1-6) instead of question/options/why; "
            "they show together on /run, the CEO answers and sends once, and you "
            "get one letter (one wake) for everything he sent you. Returns "
            "{group_id, url, expires_at, questions: [{id, url}]}; ask_run_wait "
            "on the QG- id returns when all of them have ended "
            "(QUESTIONS.md §10). "
            "Pictures, video or audio to choose from: pass media=[{path, "
            "caption?}, ...] (1-12 local files, shrunk to a preview before upload) "
            "with one question; 2+ items need pick='one' or 'many', 1 item gets "
            "ใช้ได้/แก้/ไม่เอา by default; ask_run_wait prints 'picked: B (name) · "
            "note: ...' (QUESTIONS.md §11). "
            "Not the same tool as mcp__sompong__ask_ceo (SomPong's Telegram/LINE "
            "question in the COS session)."
        ),
        params=(
            Param("question", str, ""), Param("options", list[str], None), Param("why", str, ""),
            Param("recommended", int, 0), Param("free_text", bool, True),
            Param("expires_h", float, 24.0), Param("session", str, ""),
            Param("role", str, ""), Param("host", str, ""), Param("task", str, ""),
            Param("dry_run", bool, False), Param("questions", list[dict], None),
            Param("media", list[dict], None), Param("pick", str, ""), Param("job", str, ""),
            Param("what", str, ""), Param("does", str, ""), Param("impact", str, ""),
            Param("template", str, ""), Param("fields", dict, None),
        ),
        handler=_h_ask_ceo,
        is_async=True,
        response_format="text",
    ),
    ToolSpec(
        name="ask_run_wait",
        description=(
            "Wait for a Run Inbox ask or question to end (polls every 5 s) and "
            "return its record: terminal=true once a command card (RUN-...) is "
            "done/failed/denied/expired/cancelled, a question (Q-..., from "
            "ask_ceo) is answered/expired/cancelled, or a group (QG-..., from "
            "ask_ceo with questions) has no question still pending, with every "
            "question's record under questions; terminal=false if "
            "max_wait_s (default 600, max 3600) ran out first; then call "
            "again. A question's record carries status and answer "
            "{choice, label, text, answered_by, answered_at}: that hub record, "
            "not a mailbox letter, is the CEO's decision. The CEO's tap is the "
            "only authority; the tool never approves or answers."
        ),
        params=(
            Param("id", str), Param("max_wait_s", float, 600.0),
            Param("interval_s", float, 5.0), Param("tail_lines", int, 40),
        ),
        handler=_h_ask_run_wait,
        is_async=True,
        response_format="text",
    ),
    ToolSpec(
        name="mac_read",
        description=(
            "Read the Mac's Claude, Antigravity (AGY) and Codex sessions and files, READ-ONLY and with no "
            "CEO tap (CEO Q-20261215-1010-3496). C-level only; you see only your own lane's sessions and "
            "its Project Head sessions (an unlabelled session is the CTO's). Output is redacted: secrets "
            "become [REDACTED], customer phone numbers and account ids are masked. verb + args:\n"
            "- sessions.list {since?: '6h'|'3d'|ISO, app?: claude|agy|codex, limit?<=300} -> "
            "[{app, id, title, lane, cwd, first_ts, last_ts, bytes}]\n"
            "- session.digest {id, since?} -> what it was asked, its last answers, files touched, "
            "RUN-/Q- cards, commits and PRs; use it to catch up after a limit-reach\n"
            "- session.read {id, offset?, limit?<=200, cursor?} -> normalised turns [{ts, role, text}], "
            "next_offset and (while more) next_cursor; pass both back for the next page, no total cap\n"
            "- file.read {path, offset?, limit?<=262144} -> text; only under the HQ folder and AGY brain "
            "folders your lane may read; keys, .env, tokens and browser data are refused\n"
            "- status {} -> uptime, load, RAM, disk, counts of claude/agy/codex processes\n"
            "Every call is audited and rate-limited by the Console; an answer {ok:false, error} says why."
        ),
        params=(Param("verb", str), Param("args", dict, None)),
        handler=_h_mac_read,
        is_async=True,
        response_format="text",
    ),
    ToolSpec(
        name="email_ceo",
        description=(
            "Email the CEO (skill ALL_Protocol_EmailCEO, CEO 2026-10-02). C-level "
            "only; four kinds, nothing else:\n"
            "- action: a decision only he can make that blocks work. need + why + "
            "link required, if_not recommended. Buzzes his phone.\n"
            "- alert: money, a customer or security is being hurt now. why + link. "
            "Buzzes.\n"
            "- done: an order he gave is finished. why = the result, link = the "
            "result. Silent.\n"
            "- deadline: one of his to-dos is due within 24 h. due required. No "
            "mail; the 08:00 digest carries it.\n"
            "Never for progress, FYI, anything he can see in this chat now, or a "
            "Run card / relay request (those mail by themselves). title is one line "
            "of 90 chars or fewer. Caps: 3 mails per session per Thai day (an alert "
            "is exempt) and 20 for the org; the same kind + ref within 6 h is a "
            "duplicate. A secret-shaped value is refused. Returns {id, mailed, "
            "buzz, quota}; dry_run=True shows the mail and sends nothing. Same code "
            "as tools/email_ceo.py."
        ),
        params=(
            Param("kind", str), Param("title", str), Param("need", str, ""),
            Param("why", str, ""), Param("if_not", str, ""), Param("link", str, ""),
            Param("ref", str, ""), Param("due", str, ""), Param("session", str, ""),
            Param("role", str, ""), Param("dry_run", bool, False),
        ),
        handler=_h_email_ceo,
        is_async=True,
        response_format="text",
    ),
    ToolSpec(
        name="read_letter",
        description=(
            "Read one letter from THIS session's own mailbox in full, by the id "
            "its envelope line shows (`[m-...]`). Envelope mail prints a body "
            "over 400 characters as an envelope line only; this is how you read "
            "it. Read letters are kept 7 days. The box is this session's own, "
            "from its env; no argument can open another session's box. Same as "
            "`python -m tools.letters read <id>`."
        ),
        params=(Param("id", str),),
        handler=_h_read_letter,
        response_format="text",
    ),
    ToolSpec(
        name="list_letters",
        description=(
            "List THIS session's own mailbox, newest first: one line per letter "
            "with id, kind/prio, sender, time, size, unread or when read, and "
            "subject; no bodies (read_letter reads one). unread_only=True skips "
            "the read ones; read letters are kept 7 days. Same as "
            "`python -m tools.letters list`."
        ),
        params=(Param("unread_only", bool, False), Param("limit", int, 20)),
        handler=_h_list_letters,
        response_format="text",
    ),
)

BY_NAME: dict[str, ToolSpec] = {s.name: s for s in REGISTRY}

# Envelope mail (org restructure P1): tools a session is served, and allowed,
# only while ORG_MAIL_ENVELOPE is on in its env. Off, the served set is what it
# was before them.
ENVELOPE_TOOLS = frozenset({"read_letter", "list_letters"})

# Org restructure P2 (plan §3.2, §4.1): a Project Head does not ask or write to
# the CEO, raise Run cards, merge, revert, write the wiki or start a C-level.
# An ALLOWLIST, so a tool added to the registry later is withheld from a PH
# until someone adds it here on purpose (security review of f73fa02f: local
# main's email_ceo would have reached a PH through the old denylist). A session
# whose CXO_ROLE is project_head is served only these, and a call that reaches
# dispatch anyway is refused. No session has that role today, so no existing
# session's tool set changes; ORG_PH_ROLES gates launching one.
PH_TOOLS = frozenset({
    "check_collisions", "close_dev", "create_task", "decide",
    "delegate_parallel_tasks", "delegate_task", "get_task", "list_projects",
    "recall", "reflect", "reopen_task", "review_diff", "send_to_cxo", "stats",
    "wiki_list", "wiki_read", "wiki_search",
    "read_letter", "list_letters",  # envelope mail: still only under ORG_MAIL_ENVELOPE
    # CEO 2026-10-14 ~13:20 TH: a PH posts its CEO-only question on /run itself (no PH → C-level →
    # CEO relay). CEO 2026-10-14 ~17:35 TH: "ส่ง RUN ได้ทำได้เหมือน CXO ทุกอย่าง" — command cards too
    # (ask_run; the CEO's Face-ID tap stays the authority). email_ceo stays a C-level tool, and
    # merge_task stays withheld: a PH merges by PR (gh pr merge), never by pushing a local main.
    "ask_ceo", "ask_run", "ask_run_wait",
})

# CAWO (CEO Q-20261231-1216-4c21): strict read-only/advisory allow-list applied in
# both served_names() and _prepare() identically to PH_TOOLS. No task creation,
# delegation, close/reopen/revert/merge, wiki_write, start_clevel_remote, or report_to_ceo.
CAWO_MCP_TOOLS = frozenset({
    "check_collisions", "decide", "get_task", "list_projects",
    "recall", "reflect", "review_diff", "stats", "send_to_cxo",
    "wiki_list", "wiki_read", "wiki_search",
    "read_letter", "list_letters",
    "ask_ceo", "ask_run_wait",
})


def caller_role() -> str:
    """CXO_ROLE of the session this process serves, lower-cased; "" if unset."""
    return (os.environ.get("CXO_ROLE") or "").strip().lower()


def served_names(role: str | None = None) -> tuple[str, ...]:
    """The org tool names a session gets under this process's env: the
    registry, less ENVELOPE_TOOLS while the flag is off, less
    every tool outside PH_TOOLS for a Project Head (`role`, default this
    process's CXO_ROLE). Every surface follows it: the C-level allowlist
    (scripts/lib/cxo_mcp_config.py), runners/cto_mcp_server.py,
    runners/cto.py and runners/cto_chat.py."""
    from lib import mailbox
    on = mailbox.envelope_on()
    eff_role = caller_role() if role is None else role
    ph = org_roles.is_project_head(eff_role)
    cawo = (eff_role or "").strip().lower() == "cawo"
    return tuple(
        s.name for s in REGISTRY
        if (on or s.name not in ENVELOPE_TOOLS)
        and not (ph and s.name not in PH_TOOLS)
        and not (cawo and s.name not in CAWO_MCP_TOOLS)
    )

# PH tools that act on a task but carry no needs_ownership_check of their own.
PH_OWN_TASK_TOOLS = frozenset({"close_dev"})

# The registry tools a Project Head is not served (derived; PH_TOOLS decides).
PH_WITHHELD_TOOLS = frozenset(BY_NAME) - PH_TOOLS

assert len(REGISTRY) == len(BY_NAME), (
    f"duplicate tool name in REGISTRY: {len(REGISTRY)} entries, "
    f"{len(BY_NAME)} unique names"
)


def _format(spec: ToolSpec, result: Any) -> str:
    if spec.response_format == "toon":
        out = toon.encode(result)
    else:
        out = "" if result is None else str(result)
    if spec.limit is not None:
        out = out[: spec.limit]
    return out


def _prepare(spec: ToolSpec, kwargs: dict) -> tuple[str | None, dict]:
    """Arg-merge + ownership gate, shared by dispatch() and dispatch_sync().

    Returns (short_circuit, merged). If the ownership gate fires,
    short_circuit is the final string the caller must return immediately
    (handler never runs); otherwise it's None and `merged` is the resolved
    handler kwargs.
    """
    merged = {
        p.name: kwargs[p.name] if p.name in kwargs else p.default
        for p in spec.params
        if p.name in kwargs or not p.required
    }

    if spec.name not in PH_TOOLS and org_roles.is_project_head(caller_role()):
        return (f"ERROR: {spec.name} is not a Project Head tool (plan §3.2) — "
                f"send it to your C-level as an ask letter"), merged
    if spec.name not in CAWO_MCP_TOOLS and caller_role() == "cawo":
        return (f"ERROR: {spec.name} is not a CAWO tool (Q-20261231-1216-4c21) — "
                f"send it to the owning C-level as a letter"), merged
    # close_dev checks no owner for anyone; a Project Head may close only its
    # own workers (delegate/reopen get the same rule through is_mine below).
    if spec.name in PH_OWN_TASK_TOOLS and org_roles.is_project_head(caller_role()):
        t = db.get_task(merged.get("task_id") or kwargs.get("task_id"))
        if t and not is_mine(t):
            return foreign_msg(t), merged

    if spec.needs_ownership_check:
        task_id = merged.get("task_id") or kwargs.get("task_id")
        t = db.get_task(task_id)
        if spec.ownership_not_found_message is not None and not t:
            return spec.ownership_not_found_message, merged
        if t and not is_mine(t):
            return foreign_msg(t), merged

    return None, merged


async def dispatch(name: str, **kwargs: Any) -> str:
    """Registry-driven dispatch: resolve args -> ownership gate -> call the
    handler -> format -> truncate, all behind ONE error-handling wrapper.

    This is the net-safety fix for Do-item #3: in the current code, only
    wiki_read/wiki_list/wiki_search/wiki_write/recall/reflect/
    revert_task_tool catch exceptions; create_task/delegate_task/get_task/
    stats/list_projects/check_collisions/review_diff/merge_task/reopen_task/
    delegate_parallel_tasks do not, so an unhandled exception in any of
    those currently propagates uncaught. Applying the wrapper uniformly
    here means every one of the 17 tools now returns a clean "ERROR: ..."
    string instead of raising into the client's response loop.

    `name` lookup itself is NOT inside the try — an unknown tool name is a
    wiring bug in the CALLER (dead tool name in allowed_tools, typo), not a
    runtime failure of a real tool call, and should fail loudly.
    """
    spec = BY_NAME[name]
    try:
        short_circuit, merged = _prepare(spec, kwargs)
        if short_circuit is not None:
            return short_circuit
        result = await spec.handler(**merged) if spec.is_async else spec.handler(**merged)
        return _format(spec, result)
    except Exception as e:  # noqa: BLE001 - intentional catch-all, see docstring
        return f"ERROR: {e}"


def dispatch_sync(name: str, **kwargs: Any) -> str:
    """Synchronous sibling of dispatch(), for tools whose handler is never
    async. Same pipeline (arg-merge -> ownership gate -> handler -> format
    -> truncate -> error wrap) minus the `await`.

    Exists because runners/cto_mcp_server.py's FastMCP tool stubs for the
    14 sync tools run inside FastMCP's OWN already-running asyncio event
    loop — `asyncio.run(dispatch(...))` there would raise "cannot run
    event loop while another loop is running". A plain sync call has no
    such constraint.
    """
    spec = BY_NAME[name]
    assert not spec.is_async, f"{name} handler is async — use dispatch() instead"
    try:
        short_circuit, merged = _prepare(spec, kwargs)
        if short_circuit is not None:
            return short_circuit
        result = spec.handler(**merged)
        return _format(spec, result)
    except Exception as e:  # noqa: BLE001 - intentional catch-all, see docstring
        return f"ERROR: {e}"
