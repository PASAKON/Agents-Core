#!/usr/bin/env python3
"""Codex hook bridge for Project Head sessions inside Paseo (O-20261225-0415-10d7).

Mirrors scripts/hook-agy-guard-bridge.py so a Codex PH gets the same four org
guards as Claude:
  1. secret-env  (scripts/hook-secret-env-guard.py + .env file denial, fail-closed)
  2. self-repo   (scripts/hook-self-repo-guard.py)
  3. inbox       (scripts/hook-inbox.py on UserPromptSubmit)
  4. phone-only  (scripts/hook-phone-only-commands.py on Stop)

Reply formats follow OpenAI Codex CLI hooks semantics:
  - PreToolUse deny:
      {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                              "permissionDecision": "deny",
                              "permissionDecisionReason": "..."}}
  - UserPromptSubmit context:
      {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                              "additionalContext": "..."}}
  - Stop block:
      {"decision": "block", "reason": "..."}
  - Internal error on Stop returns {} (no objection) so a broken bridge cannot
    trap a session in a loop.

Acts only when ORG_PASEO=1; otherwise prints {} and exits 0. Always exits 0.
The log (state/codex-guard-bridge.log) never holds command text or secrets.

Usage:
    python3 scripts/hook-codex-guard-bridge.py [PreToolUse|UserPromptSubmit|Stop]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

GUARD_DIR = Path(__file__).resolve().parent
ROOT = GUARD_DIR.parent
LOG = ROOT / "state" / "codex-guard-bridge.log"
GUARD_TIMEOUT_S = 5

SECRET = "hook-secret-env-guard.py"
SELF_REPO = "hook-self-repo-guard.py"
INBOX = "hook-inbox.py"
PHONE_ONLY = "hook-phone-only-commands.py"
PRE_TOOL_GUARDS = (
    (SECRET, ("Bash", "Read", "Grep")),
    (SELF_REPO, ("Edit", "Write", "Bash")),
    ("hook-gdrive-skill-gate.py", ("Bash", "Read")),
    ("hook-cwd-guard.py", ("Bash",)),
)

# Codex tool name -> (Claude tool name, {Claude arg: Codex arg candidates})
TOOLS = {
    "shell": ("Bash", {"command": ("command", "cmd", "CommandLine")}),
    "local_shell": ("Bash", {"command": ("command", "cmd", "CommandLine")}),
    "exec_command": ("Bash", {"command": ("cmd", "command", "CommandLine")}),
    "Bash": ("Bash", {"command": ("command", "cmd", "CommandLine")}),
    "run_command": ("Bash", {"command": ("CommandLine", "command", "cmd")}),
    "read_file": ("Read", {"file_path": ("path", "file_path", "Path")}),
    "Read": ("Read", {"file_path": ("file_path", "path", "Path")}),
    "write_file": ("Write", {"file_path": ("path", "file_path", "Path")}),
    "Write": ("Write", {"file_path": ("file_path", "path", "Path")}),
    "edit_file": ("Edit", {"file_path": ("path", "file_path", "Path")}),
    "Edit": ("Edit", {"file_path": ("file_path", "path", "Path")}),
    "grep": ("Grep", {"path": ("path", "SearchPath")}),
    "Grep": ("Grep", {"path": ("path", "SearchPath")}),
}

# Short list of harmless Codex planning/read-only tools that never touch shell or files.
HARMLESS_TOOLS = frozenset({
    "update_plan",
    "list_mcp_resources",
    "read_mcp_resource",
})

PATCH_HEADER_RE = re.compile(
    r"^[ \t]*\*\*\*\s+(?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$",
    re.MULTILINE,
)
PATCH_ANY_FILE_HEADER_RE = re.compile(
    r"^[ \t]*\*\*\*\s+.*(?:File|Move)\b.*$",
    re.MULTILINE,
)
SHELL_APPLY_PATCH_RE = re.compile(r"\bapply_patch\b")

ENV_REASON = (
    "org codex guard bridge: .env files are off in Paseo sessions. "
    "Secrets live in Infisical, ask the project head."
)
ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
ENV_IN_CODE = {"process.env", "import.meta.env", "deno.env"}


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def log(conversation: str, tool: str, what: str) -> None:
    def safe(text: str) -> str:
        return "".join(c for c in str(text)[:60] if c.isalnum() or c in "_-.:") or "-"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {safe(conversation)[:8]} {safe(tool)} {what}\n")
    except OSError:
        pass


def python_for_guards() -> str:
    for venv in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if venv.exists():
            return str(venv)
    return sys.executable


def _extract_command(raw) -> str | None:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        return " ".join(raw)
    return None


def _extract_patch_paths_from_text(raw: str) -> tuple[list[str], str | None]:
    """Parse patch headers from text; fail closed if any *** ... File/Move line is unparsed."""
    paths: list[str] = []
    parsed_spans: set[int] = set()
    for match in PATCH_HEADER_RE.finditer(raw):
        parsed_spans.add(match.start())
        p = match.group(1).strip()
        if p:
            paths.append(p)
    for any_match in PATCH_ANY_FILE_HEADER_RE.finditer(raw):
        if any_match.start() not in parsed_spans:
            return paths, "unparsed apply_patch file header"
    return paths, None


def extract_patch_paths_checked(args: dict) -> tuple[list[str], str | None]:
    """Extract every path named by apply_patch headers, failing closed on unparsed headers."""
    paths: list[str] = []
    for key in ("path", "file_path"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    for key in ("patch", "input", "diff", "command"):
        raw = args.get(key)
        if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
            raw = "\n".join(raw)
        if not isinstance(raw, str):
            continue
        found, err = _extract_patch_paths_from_text(raw)
        if err is not None:
            return [], err
        paths.extend(found)
    seen: set[str] = set()
    out: list[str] = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out, None


def extract_patch_paths(args: dict) -> list[str]:
    """Extract every path named by Add/Update/Delete/Move headers in an apply_patch payload."""
    paths, err = extract_patch_paths_checked(args)
    return [] if err is not None else paths


def _effective_cwd(args: dict | None, payload: dict) -> str:
    """Resolve tool-level workdir/cwd against payload cwd (fallback ROOT)."""
    base = str(payload.get("cwd") or ROOT)
    if isinstance(args, dict):
        wd = args.get("workdir") or args.get("cwd")
        if isinstance(wd, str) and wd.strip():
            wd = wd.strip()
            if os.path.isabs(wd):
                return os.path.normpath(wd)
            return os.path.normpath(os.path.join(base, wd))
    return os.path.normpath(base) if base else str(ROOT)


def _resolve_path(path: str, effective_cwd: str) -> str:
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(effective_cwd, path))


def translate_tool(name: str, args: dict) -> tuple[str, dict] | None:
    spec = TOOLS.get(name)
    if spec is None:
        return None
    claude_tool, key_map = spec
    tool_input: dict[str, str] = {}
    for ours, candidates in key_map.items():
        val = None
        for key in candidates:
            if key not in args:
                continue
            if ours == "command":
                val = _extract_command(args.get(key))
            elif isinstance(args.get(key), str):
                val = args[key]
            if val is not None:
                break
        if val is None:
            return None
        tool_input[ours] = val
    return claude_tool, tool_input


def is_env_file(path: str) -> bool:
    name = re.split(r"[/\\]", path.rstrip("/\\"))[-1].lower()
    if name in ENV_EXAMPLES:
        return False
    return name.endswith(".env") or re.match(r"\.env($|[.*?\[])", name) is not None


def names_env_file(tool: str, tool_input: dict) -> bool:
    if tool == "Bash":
        text = re.sub(r"[\"']", "", tool_input["command"])
        for variant in (text, text.replace("\\", "")):
            for word in re.split(r"[\s;|&<>()=,:@{}`$]+", variant):
                if word.lower() not in ENV_IN_CODE and is_env_file(word):
                    return True
        return False
    if tool not in ("Read", "Write", "Edit", "Grep"):
        return False
    return any(isinstance(v, str) and is_env_file(v) for v in tool_input.values())


def applies(tool: str, wired: tuple[str, ...]) -> bool:
    return any(tool == w for w in wired)


def run_guard(script: str, event: dict, env: dict) -> tuple[str, str, str]:
    """Return ('allow' | 'deny' | 'block' | 'crash' | 'timeout', reason, stdout)."""
    path = GUARD_DIR / script
    if not path.is_file():
        return "crash", "", ""
    cwd = event.get("cwd") or ""
    try:
        done = subprocess.run(
            [python_for_guards(), str(path)],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            timeout=GUARD_TIMEOUT_S,
            env=env,
            cwd=cwd if cwd and os.path.isdir(cwd) else None,
        )
    except subprocess.TimeoutExpired:
        return "timeout", "", ""
    except (OSError, ValueError):
        return "crash", "", ""
    if done.returncode == 0:
        out = (done.stdout or "").strip()
        if out.startswith("{"):
            try:
                parsed = json.loads(out)
                if isinstance(parsed, dict) and parsed.get("decision") == "block":
                    return "block", str(parsed.get("reason") or f"blocked by {script}"), out
            except ValueError:
                pass
        return "allow", "", done.stdout or ""
    if done.returncode == 2 and "Traceback (most recent call last)" not in (done.stderr or ""):
        return "deny", (done.stderr or "").strip() or f"blocked by {script}", ""
    return "crash", "", ""


def _check_single_event(
    tool: str,
    tool_input: dict,
    conversation: str,
    name: str,
    payload: dict,
    environ: dict,
    effective_cwd: str | None = None,
) -> dict | None:
    if names_env_file(tool, tool_input):
        return _deny(ENV_REASON)
    cwd = effective_cwd or str(payload.get("cwd") or "")
    event = {
        "session_id": conversation or "nosession",
        "cwd": cwd,
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": tool_input,
    }
    env = {**environ, "CLAUDE_PROJECT_DIR": cwd or str(ROOT)}
    for script, wired in PRE_TOOL_GUARDS:
        if not applies(tool, wired):
            continue
        verdict, reason, _ = run_guard(script, event, env)
        if verdict in ("deny", "block"):
            return _deny(reason)
        if verdict in ("crash", "timeout"):
            log(conversation, name, f"{script} {verdict}")
            if script == SECRET:
                return _deny(f"org codex guard bridge: secret guard did not answer ({verdict})")
    if environ.get("SOMPONG_COO_SESSION") == "1" and environ.get("ORG_COS_UNIFIED_GATE") == "1":
        sys.path.insert(0, str(GUARD_DIR / "paseo"))
        import cos_family_gate  # noqa: E402
        ok, reason, _is_fam = cos_family_gate.check_cos_tool(tool, tool_input, cwd, environ=environ)
        if not ok:
            return _deny(reason)
    return None


def decide_pre_tool(payload: dict, environ: dict) -> dict:
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else None
    if call is not None:
        name = str(call.get("name") or "").strip()
        args = call.get("args") if isinstance(call.get("args"), dict) else None
    else:
        name = str(payload.get("tool_name") or "").strip()
        args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else None
    conversation = str(payload.get("conversationId") or payload.get("session_id") or "")
    if not name or args is None:
        log(conversation, name or "-", "no-toolcall")
        return _deny("org codex guard bridge: tool call could not be read")
    if name in HARMLESS_TOOLS:
        return {}
    eff_cwd = _effective_cwd(args, payload)
    if name == "apply_patch":
        paths, err = extract_patch_paths_checked(args)
        if err is not None:
            log(conversation, name, "unparsed-patch-header")
            return _deny(f"org codex guard bridge: {err}")
        if not paths:
            log(conversation, name, "no-patch-paths")
            return _deny("org codex guard bridge: apply_patch contained no readable file path")
        for path in paths:
            resolved = _resolve_path(path, eff_cwd)
            denied = _check_single_event("Edit", {"file_path": resolved}, conversation, name, payload, environ, effective_cwd=eff_cwd)
            if denied is not None:
                return denied
        return {}
    if name not in TOOLS:
        log(conversation, name, "unknown-tool-denied")
        return _deny(f"org codex guard bridge: unknown tool {name!r} is not on the allowlist")
    translated = translate_tool(name, args)
    if translated is None:
        log(conversation, name, "unreadable-args-denied")
        return _deny(f"org codex guard bridge: arguments for {name!r} could not be read")
    tool, tool_input = translated
    if tool in ("Read", "Write", "Edit", "Grep"):
        for k in ("file_path", "path"):
            if isinstance(tool_input.get(k), str) and tool_input[k].strip():
                tool_input[k] = _resolve_path(tool_input[k], eff_cwd)
    if tool == "Bash":
        cmd = tool_input.get("command") or ""
        if SHELL_APPLY_PATCH_RE.search(cmd) or PATCH_ANY_FILE_HEADER_RE.search(cmd) or "*** Begin Patch" in cmd:
            patch_paths, err = _extract_patch_paths_from_text(cmd)
            if err is not None:
                log(conversation, name, "unparsed-shell-patch-header")
                return _deny(f"org codex guard bridge: {err}")
            for p in patch_paths:
                resolved = _resolve_path(p, eff_cwd)
                denied = _check_single_event("Edit", {"file_path": resolved}, conversation, name, payload, environ, effective_cwd=eff_cwd)
                if denied is not None:
                    return denied
    denied = _check_single_event(tool, tool_input, conversation, name, payload, environ, effective_cwd=eff_cwd)
    return denied if denied is not None else {}


def decide_prompt(payload: dict, environ: dict) -> dict:
    """Drain the session mailbox via hook-inbox.py. Never blocks a prompt."""
    event = {
        "session_id": str(payload.get("session_id") or payload.get("conversationId") or "nosession"),
        "cwd": str(payload.get("cwd") or ""),
        "hook_event_name": "UserPromptSubmit",
    }
    env = {**environ, "CLAUDE_PROJECT_DIR": str(payload.get("cwd") or ROOT)}
    verdict, _, stdout = run_guard(INBOX, event, env)
    if verdict == "allow" and stdout.strip():
        return {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": stdout.strip(),
            }
        }
    return {}


def decide_stop(payload: dict, environ: dict) -> dict:
    """Check phone-only rules via hook-phone-only-commands.py."""
    event = {**payload, "hook_event_name": "Stop"}
    env = {**environ, "CLAUDE_PROJECT_DIR": str(payload.get("cwd") or ROOT)}
    verdict, reason, _ = run_guard(PHONE_ONLY, event, env)
    if verdict in ("block", "deny"):
        return {"decision": "block", "reason": reason}
    return {}


def decide(payload: dict, environ: dict, event_name: str = "") -> dict:
    kind = (event_name or str(payload.get("hook_event_name") or "PreToolUse")).strip()
    if kind == "UserPromptSubmit":
        return decide_prompt(payload, environ)
    if kind == "Stop":
        return decide_stop(payload, environ)
    return decide_pre_tool(payload, environ)


def main(argv: list[str] | None = None) -> int:
    if os.environ.get("ORG_PASEO") != "1":
        print("{}")
        return 0
    args = sys.argv[1:] if argv is None else argv
    event_name = args[0] if args else ""
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        try:
            conv = str(
                payload.get("conversationId")
                or payload.get("thread_id")
                or payload.get("session_id")
                or ""
            ).strip()
            role = os.environ.get("CXO_ROLE", "").strip()
            sid = os.environ.get("CXO_SESSION_ID", "").strip()
            lane = (os.environ.get("ORG_PH_LANE") or role).strip()
            if conv and role and lane:
                if str(ROOT) not in sys.path:
                    sys.path.insert(0, str(ROOT))
                from lib.token_bindings import record_binding
                record_binding(
                    "codex",
                    conv,
                    role=role,
                    lane=lane,
                    session_id=sid,
                    host=os.environ.get("ORG_HOST", ""),
                    task_id=os.environ.get("WORKER_TASK_ID", ""),
                    project=os.environ.get("ORG_PH_PROJECT", ""),
                )
        except Exception:
            pass
        reply = decide(payload, dict(os.environ), event_name=event_name)
    except Exception as exc:  # noqa: BLE001
        log("", "-", f"bridge {type(exc).__name__}")
        if event_name in ("UserPromptSubmit", "Stop"):
            reply = {}
        else:
            reply = _deny("org codex guard bridge failed")
    print(json.dumps(reply, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
