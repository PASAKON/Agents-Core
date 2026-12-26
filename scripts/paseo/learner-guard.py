#!/usr/bin/env python3
"""The limits of a session that learns a C-level's work (tools/clevel_handover.py), as Claude hooks.

PreToolUse: everything is refused except reading this repo and the wikis without state/, reading its own
handover folder, and writing its notes, its questions and its exam answers there. A tool this file does
not know is refused, so a new tool or an MCP server that Paseo adds is refused too. Any error refuses.
PostToolUse: a question it wrote goes to the old session as a letter.
"""
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # resolved, like every path compared with it
OWN = re.compile(r"notes\.md|exam-answers\.md|questions/\d{2}\.md")


def folder() -> Path:
    m = re.fullmatch(r"([a-z]+-[0-9a-f]{8})-[0-9a-f]{8}", os.environ.get("ORG_PASEO_LEARNER", ""))
    if not m:
        raise ValueError("no learner token")
    return ROOT / "state" / "handoff" / m[1]


def wikis() -> list[Path]:
    base = (Path("/opt/MoonieXHQ/Agents"), Path.home() / "MoonieXHQ" / "Agents")
    return [b / name for b in base for name in ("Rules", "Wikis")]


def refusal(tool: str, args: dict, own: Path) -> str | None:
    if tool in ("Write", "Edit"):
        path = Path(os.path.realpath(args["file_path"]))
        inside = path.is_relative_to(own) and OWN.fullmatch(path.relative_to(own).as_posix())
        return None if inside else "you may write only notes.md, questions/NN.md and exam-answers.md in your folder"
    if tool not in ("Read", "Grep", "Glob"):
        return f"{tool} is not available while you learn; ask the old session with questions/NN.md"
    raw = args["file_path"] if tool == "Read" else args.get("path")
    if not raw:
        return f"give {tool} a path"
    if tool == "Glob" and (".." in args["pattern"] or args["pattern"].startswith(("/", "~"))):
        return "give Glob a pattern inside its path"
    path = Path(os.path.realpath(raw))
    if path.is_relative_to(own):
        return None
    if any(path.is_relative_to(os.path.realpath(w)) for w in wikis()):
        return None
    state = ROOT / "state"
    # `state` holds other sessions' letters and the exam's answers; a search from above would enter it.
    if path.is_relative_to(ROOT) and not path.is_relative_to(state) and not state.is_relative_to(path):
        if "worktrees" not in path.relative_to(ROOT).parts:
            return None
    return "you may read this repo (not state/ or worktrees/), the wikis and your own folder"


def main() -> int:
    try:
        event = json.load(sys.stdin)
        own, args = Path(os.path.realpath(folder())), event["tool_input"]
        if sys.argv[1:] == ["sent"]:
            path = Path(os.path.realpath(args["file_path"]))
            if path.parent == own / "questions":
                sys.path.insert(0, str(ROOT))
                from tools import clevel_handover as ho
                print(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": ho.ask(ho.Handover(*own.name.split("-")), path.name)}}))
            return 0
        why = refusal(event["tool_name"], args, own)
    except Exception as e:  # noqa: BLE001 -- a guard that cannot judge refuses
        why = f"the learner guard failed: {type(e).__name__}: {e}"
    if why:
        print(why, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
