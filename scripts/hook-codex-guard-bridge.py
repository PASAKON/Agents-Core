#!/usr/bin/env python3
"""Codex hook bridge for Project Head sessions inside Paseo (O-20261225-0415-10d7).

Mirrors scripts/hook-agy-guard-bridge.py so a Codex PH gets the same four org
guards as Claude:
  1. secret-env  (scripts/hook-secret-env-guard.py + .env file denial, fail-closed)
  2. self-repo   (scripts/hook-self-repo-guard.py)
  3. inbox       (scripts/hook-inbox.py on UserPromptSubmit)
  4. phone-only  (scripts/hook-phone-only-commands.py on Stop)

Acts only when ORG_PASEO=1; otherwise prints {} and exits 0.
Always exits 0 and emits JSON so a Codex runner fails closed on our reply, never
silently skips a guard. The log (state/codex-guard-bridge.log) never holds
command text or secrets.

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
INBOX = "hook-inbox.py"
PHONE_ONLY = "hook-phone-only-commands.py"
PRE_TOOL_GUARDS = (
    (SECRET, ("Bash", "Read", "Grep")),
    ("hook-self-repo-guard.py", ("Edit", "Write", "Bash")),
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
    "apply_patch": ("Edit", {"file_path": ("path", "file_path", "patch")}),
    "grep": ("Grep", {"path": ("path", "SearchPath")}),
    "Grep": ("Grep", {"path": ("path", "SearchPath")}),
}

ENV_REASON = (
    "org codex guard bridge: .env files are off in Paseo sessions. "
    "Secrets live in Infisical, ask the project head."
)
ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
ENV_IN_CODE = {"process.env", "import.meta.env", "deno.env"}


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
        return {"decision": "deny", "reason": "org codex guard bridge: tool call could not be read"}
    translated = translate_tool(name, args)
    if translated is None:
        log(conversation, name, "unknown-tool")
        return {}
    tool, tool_input = translated
    if names_env_file(tool, tool_input):
        return {"decision": "deny", "reason": ENV_REASON}
    cwd = str(args.get("Cwd") or payload.get("cwd") or "")
    event = {
        "session_id": conversation or "nosession",
        "cwd": cwd,
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": tool_input,
    }
    env = {**environ, "CLAUDE_PROJECT_DIR": str(payload.get("cwd") or ROOT)}
    for script, wired in PRE_TOOL_GUARDS:
        if not applies(tool, wired):
            continue
        verdict, reason, _ = run_guard(script, event, env)
        if verdict in ("deny", "block"):
            return {"decision": "deny", "reason": reason}
        if verdict in ("crash", "timeout"):
            log(conversation, name, f"{script} {verdict}")
            if script == SECRET:
                return {
                    "decision": "deny",
                    "reason": f"org codex guard bridge: secret guard did not answer ({verdict})",
                }
    return {}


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
        return {"additionalContext": stdout.strip()}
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
        reply = decide(payload, dict(os.environ), event_name=event_name)
    except Exception as exc:  # noqa: BLE001 -- fail closed on PreToolUse
        log("", "-", f"bridge {type(exc).__name__}")
        if event_name == "UserPromptSubmit":
            reply = {}
        else:
            reply = {"decision": "deny", "reason": "org codex guard bridge failed"}
    print(json.dumps(reply, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
