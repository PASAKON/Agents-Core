#!/usr/bin/env python3
"""AGY PreToolUse hook: apply the org's Claude guards to AGY sessions inside Paseo.

Wired in scripts/paseo/agy-hooks/.agents/hooks.json, NOT in the shared .agents/hooks.json:
a Paseo session gets it with `agy acp --add-dir <repo>/scripts/paseo/agy-hooks`, so it also
covers sessions whose workspace is another repo, and no other AGY room runs it. A second
lock: it acts only when ORG_PASEO=1, otherwise it prints {} and exits.

Versions: tested live on agy 1.6.2 (agy acp --add-dir). Not tested on 1.5.26 (winbox).
Open there: the changelog says a {} reply once DENIED the tool call, fixed in 1.5.30.
Also open on Windows: whether the `python3 ... || python ...` command finds a Python.

run_workflow is denied outright: it runs a script no guard sees.

.env files are denied here, not in the secret guard (Claude uses that one too): AGY's own
permission rules let cat, head, grep and read_file run without a prompt. A file tool or a
shell command that names .env, .env.<anything> or <name>.env is denied; .env.example,
.env.sample and .env.template are not. A command that only mentions the name (a commit
message, a .gitignore line) is denied too.
Known gaps: a recursive content search (grep -r, grep_search, rg with hidden files on) can
print lines of a .env file it never names, and denying those would stop normal work. A name
built at run time (a variable, a glob such as .e*, a script) is not seen either.

The AGY toolCall is rewritten as a Claude hook event and fed to the existing guard
scripts, unchanged. A guard blocks with exit 2 and a message on stderr; that becomes
{"decision": "deny"}. Anything else prints {}, and AGY's own permission prompt decides.
Only toolCall is judged, never lastUserInput.

AGY fails open when a hook exits non-zero or times out, so this script always exits 0
and keeps its own per-guard timeout below the one in hooks.json. A guard that crashes
or times out denies for the secret guard and allows for the others. The log
(state/agy-guard-bridge.log) never holds command text.

Tool names and argument keys: `toolCall` records in local AGY transcripts and the
step types in the agy 1.6.2 binary.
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
sys.path.insert(0, str(ROOT / "tools"))
import agy_permit  # noqa: E402
LOG = ROOT / "state" / "agy-guard-bridge.log"
GUARD_TIMEOUT_S = 5  # five guards at most; hooks.json allows 40

SECRET = "hook-secret-env-guard.py"
# (script, Claude tool names it is wired to in .claude/settings.json)
GUARDS = (
    (SECRET, ("Bash", "Read", "Grep")),
    ("hook-self-repo-guard.py", ("Edit", "Write", "Bash")),
    ("hook-gdrive-skill-gate.py", ("Bash", "Read", "mcp__claude_ai_Google_Drive__")),
    ("hook-cwd-guard.py", ("Bash",)),
    ("hook-browser-guard.py", ("mcp__claude-in-chrome__",)),
)

# AGY tool -> (Claude tool, {Claude argument: AGY argument names, first one present wins})
TOOLS = {
    "run_command": ("Bash", {"command": ("CommandLine",)}),
    "send_command_input": ("Bash", {"command": ("Input",)}),
    "read_file": ("Read", {"file_path": ("Path",)}),
    "view_file": ("Read", {"file_path": ("AbsolutePath",)}),
    "write_file": ("Write", {"file_path": ("Path",)}),
    "write_to_file": ("Write", {"file_path": ("TargetFile",)}),
    "edit_file": ("Edit", {"file_path": ("Path",)}),
    "replace_file_content": ("Edit", {"file_path": ("TargetFile",)}),
    "multi_replace_file_content": ("Edit", {"file_path": ("TargetFile",)}),
    "grep_search": ("Grep", {"path": ("SearchPath",)}),
}

# Denied without asking a guard.
DENIED = {"run_workflow": "org guard bridge: run_workflow is off in Paseo sessions, its script "
                          "would bypass the org guards. Run the steps as single commands."}

ENV_REASON = ("org guard bridge: .env files are off in Paseo sessions. Secrets live in Infisical, "
              "ask the project head.")
ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
# In a command these are code, not files: grep -n process.env src/app.ts
ENV_IN_CODE = {"process.env", "import.meta.env", "deno.env"}

# Known tools that none of the guards covers: no log line.
UNGUARDED = {
    "ask_question", "browser_subagent", "command_status", "finish", "generate_image",
    "invoke_subagent", "list_dir", "list_directory", "list_plugin_accounts",
    "list_resources", "manage_subagents", "notify_user", "read_resource",
    "read_url_content", "schedule", "search_marketplace", "search_web", "send_message",
    "update_focus", "update_steps", "wait",
    # sub-agents: what they run goes through this hook too (tested with swarm, invoke_subagent)
    "define_subagent", "post_message", "read_board", "swarm", "swarm_wait",
}

# AGY's own browser tools count against the browser guard like Claude in Chrome.
BROWSER_PREFIXES = ("browser_", "capture_browser_", "click_browser_", "open_browser_",
                    "read_browser_", "list_browser_", "execute_browser_", "webview_browser")


def log(conversation: str, tool: str, what: str) -> None:
    """One line, no command text: ids and names are cut to safe characters."""
    def safe(text: str) -> str:
        return "".join(c for c in str(text)[:60] if c.isalnum() or c in "_-.:") or "-"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {safe(conversation)[:8]} {safe(tool)} {what}\n")
    except OSError:
        pass


def translate(name: str, args: dict) -> tuple[str, dict] | None:
    """(Claude tool name, tool_input), ("", {}) for a tool no guard covers, None if unknown."""
    if name == "manage_task" and not args.get("Input"):
        return "", {}
    if name == "manage_task":
        name = "send_command_input"
    if name in TOOLS:
        claude, keys = TOOLS[name]
        tool_input = {}
        for ours, theirs in keys.items():
            found = next((args[k] for k in theirs if isinstance(args.get(k), str)), None)
            if found is None:
                return None  # the argument names changed: say so in the log
            tool_input[ours] = found
        return claude, tool_input
    if name == "call_mcp_tool":
        server, tool = str(args.get("ServerName") or ""), str(args.get("ToolName") or "")
        inner = args.get("Arguments")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except ValueError:
                inner = {}
        if "drive" in server.lower():
            server = "claude_ai_Google_Drive"
        return f"mcp__{server}__{tool}", inner if isinstance(inner, dict) else {}
    if name.startswith(BROWSER_PREFIXES):
        shot = name.startswith("capture_browser_screenshot")
        return "mcp__claude-in-chrome__computer", {"action": "screenshot" if shot else "other"}
    if name in UNGUARDED:
        return "", {}
    return None


def is_env_file(path: str) -> bool:
    name = re.split(r"[/\\]", path.rstrip("/\\"))[-1].lower()  # the Mac/Windows ignore case
    if name in ENV_EXAMPLES:
        return False
    # Windows alternate data streams (a.env::$DATA) and trailing dots/spaces resolve to the base name.
    base = name.split(":", 1)[0].rstrip(". ")
    if base in ENV_EXAMPLES and ":" not in name:
        return False
    return base.endswith(".env") or re.match(r"\.env($|[.*?\[])", base) is not None


def names_env_file(tool: str, tool_input: dict, args: dict) -> bool:
    if tool == "Bash":
        text = re.sub(r"[\"']", "", tool_input["command"])  # ".e""nv" is .env to the shell
        for variant in (text, text.replace("\\", "")):
            for word in re.split(r"[\s;|&<>()=,:@{}`$]+", variant):
                if word.lower() not in ENV_IN_CODE and is_env_file(word):
                    return True
        return False
    if tool not in ("Read", "Write", "Edit", "Grep"):
        return False
    paths = [*tool_input.values()]
    if tool == "Grep":
        includes = args.get("Includes")
        paths += includes if isinstance(includes, list) else [includes]
    return any(isinstance(path, str) and is_env_file(path) for path in paths)


def applies(tool: str, wired: tuple) -> bool:
    return any(tool == w or (w.endswith("__") and tool.startswith(w)) for w in wired)


def python_for_guards() -> str:
    for venv in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if venv.exists():  # lib.db needs it (self-repo guard)
            return str(venv)
    return sys.executable


def run_guard(script: str, event: dict, env: dict) -> tuple[str, str]:
    """("allow" | "deny" | "crash" | "timeout", reason)."""
    path = GUARD_DIR / script
    if not path.is_file():  # python would exit 2 here, which looks like a block
        return "crash", ""
    try:
        done = subprocess.run([python_for_guards(), str(path)], input=json.dumps(event),
                              capture_output=True, text=True, timeout=GUARD_TIMEOUT_S,
                              env=env, cwd=event["cwd"] if os.path.isdir(event["cwd"]) else None)
    except subprocess.TimeoutExpired:
        return "timeout", ""
    except (OSError, ValueError):
        return "crash", ""
    if done.returncode == 0:
        return "allow", ""
    if done.returncode == 2 and "Traceback (most recent call last)" not in done.stderr:
        return "deny", done.stderr.strip() or f"blocked by {script}"
    return "crash", ""


def decide(payload: dict, environ: dict) -> dict:
    """The hook reply for one PreToolUse payload."""
    call = payload.get("toolCall")
    conversation = str(payload.get("conversationId") or "")
    if not isinstance(call, dict) or not isinstance(call.get("args"), dict):
        log(conversation, "-", "no-toolcall")
        return {"decision": "deny", "reason": "org guard bridge: this tool call could not be read"}
    name, args = str(call.get("name") or "").strip(), call["args"]
    if name in DENIED:
        return {"decision": "deny", "reason": DENIED[name]}
    translated = translate(name, args)
    if translated is None:
        log(conversation, name, "unknown-tool")
        return no_prompt(name, args, str(payload.get("cwd") or ""), environ)
    tool, tool_input = translated
    if names_env_file(tool, tool_input, args):
        return {"decision": "deny", "reason": ENV_REASON}
    workspaces = payload.get("workspacePaths")
    home = str(payload.get("cwd") or (workspaces[0] if isinstance(workspaces, list) and workspaces else ""))
    cwd = str(args.get("Cwd") or home)
    event = {"session_id": conversation or "nosession", "cwd": cwd, "hook_event_name": "PreToolUse",
             "tool_name": tool, "tool_input": tool_input}
    env = {**environ, "CLAUDE_PROJECT_DIR": home}
    for script, wired in GUARDS:
        if not applies(tool, wired):
            continue
        verdict, reason = run_guard(script, event, env)
        if verdict == "deny":
            return {"decision": "deny", "reason": reason}
        if verdict in ("crash", "timeout"):
            log(conversation, name, f"{script} {verdict}")
            if script == SECRET:
                return {"decision": "deny",
                        "reason": f"org guard bridge: the secret guard did not answer ({verdict})"}
    if environ.get("SOMPONG_COO_SESSION") == "1" and environ.get("ORG_COS_UNIFIED_GATE") == "1":
        sys.path.insert(0, str(GUARD_DIR / "paseo"))
        import cos_family_gate  # noqa: E402
        eff_tool = tool or name
        ok, reason, _is_fam = cos_family_gate.check_cos_tool(eff_tool, tool_input, cwd, environ=environ)
        if not ok:
            return {"decision": "deny", "reason": reason}
    if "data_analyst" in {
        environ.get("WORKER_ROLE", "").strip().lower(),
        environ.get("CXO_ROLE", "").strip().lower(),
    }:
        try:
            da_reason = agy_permit._check_data_analyst_readonly(name, args)
        except Exception as exc:  # noqa: BLE001 -- fail closed
            da_reason = f"data_analyst guard failed closed ({type(exc).__name__})"
        if da_reason:
            return {"decision": "deny", "reason": f"Refused by rule: {da_reason}."}
    return no_prompt(name, args, cwd, environ)


def no_prompt(name: str, args: dict, cwd: str, environ: dict) -> dict:
    """Refuses here what AGY would otherwise ask the CEO about (O-20261225-1640-a464). After a refusal by the ACP
    client the turn of the agent ends without a word; after one by this hook it reads the reason and goes on."""
    if not agy_permit.switched_on(environ) or not agy_permit.covers(name):
        return {}
    reason = agy_permit.refusal(
        name, args, cwd, environ.get("CXO_ROLE", ""),
        session_id=agy_permit.session_id_from_env(environ),
        host=environ.get("ORG_HOST", ""),
    )
    return {"decision": "deny", "reason": reason} if reason else {}


def main() -> int:
    if os.environ.get("ORG_PASEO") != "1":
        print("{}")
        return 0
    try:
        payload = json.load(sys.stdin)
        try:
            conv = str(payload.get("conversationId") or "").strip() if isinstance(payload, dict) else ""
            role = os.environ.get("CXO_ROLE", "").strip()
            sid = os.environ.get("CXO_SESSION_ID", "").strip()
            lane = (os.environ.get("ORG_PH_LANE") or role).strip()
            if conv and role and lane:
                if str(ROOT) not in sys.path:
                    sys.path.insert(0, str(ROOT))
                from lib.token_bindings import record_binding
                record_binding(
                    "agy",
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
        reply = decide(payload, dict(os.environ))
    except Exception as exc:  # noqa: BLE001 -- the secret guard may not have run
        log("", "-", f"bridge {type(exc).__name__}")
        reply = {"decision": "deny", "reason": "org guard bridge failed, so the secret guard did not run"}
    print(json.dumps(reply, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
