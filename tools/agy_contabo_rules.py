"""The routine commands a Gemini (AGY) room on Contabo runs without asking the CEO.

CEO, 25 Dec 2026, card Q-20261224-2138-dbf6: ledger, mail, code tests, saving code and opening a PR run
unasked; every other command still asks. `config/agy-settings-contabo.json` is `config/agy-settings.json`
plus these rules, and is built by `python tools/agy_contabo_rules.py`. agy matches a rule against the whole
command line, and its regex engine has no lookahead.
"""
from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ROOT = "/opt/MoonieXHQ/Agents/Core"

# One argument: a quoted string without expansion, or a bare word without any shell character.
ARG = r"""("[^"$`\\\n\r]*"|'[^'\n\r]*'|[^\s;&|`$<>(){}'"\\*?~]+)"""
NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
TREE = rf"({ROOT}/)?worktrees/{NAME}"
BRANCH = rf"(ctodesk|ph|agent|kit/contabo)/{NAME}"          # never main, never a refspec
FILE = r"(\.claude/|\./)?[A-Za-z0-9_/][A-Za-z0-9_./-]*"
PY = rf"bash ({ROOT}/)?scripts/hub/org-python\.sh "
GIT = rf"git( -C {TREE})? "


def _tool(name: str) -> str:
    return PY + rf"(-m tools\.{name}|tools/{name}\.py) "


SEGMENTS = (
    rf"cd ({ROOT}|{TREE})",
    rf"(ls|cat|head|tail|wc|grep|pwd|date|echo)( {ARG})*",
    GIT + rf"(status|log|show|diff|rev-parse|ls-files)( {ARG})*",
    # ledger and mail
    _tool("session_charter") + rf"(get|set {ARG})",
    _tool("letters") + rf"(list|read)( {ARG})*",
    _tool("portfolio") + rf"(show|beat|milestone|block|unblock|report|monitor)( {ARG})*",
    _tool("ask_run") + rf"(wait|list|tail)( {ARG})*",
    _tool("send_to_cxo") + rf"(--(from|subject) {ARG} |--kind (message|ask|blocker|report|answer|fyi) "
                           rf"|--prio (normal|urgent) )*(cto|cmo|cgo|cfo|coo) {ARG}",
    rf"bash ({ROOT}/)?scripts/live-sessions\.sh",
    rf"bash ({ROOT}/)?scripts/tab-title\.sh {ARG}",
    # tests
    rf"({ROOT}/)?\.venv/bin/python -m pytest( [A-Za-z0-9_./:=-]+)*",
    # saving code
    r"git fetch( -q)? origin( main)?",
    rf"git worktree add( -q)?( --no-checkout)? -b {BRANCH} worktrees/{NAME} origin/main",
    rf"git -C {TREE} sparse-checkout set( [A-Za-z0-9_][A-Za-z0-9_/-]*)+",
    rf"git -C {TREE} checkout( -q)?",
    GIT + rf"add( {FILE})+",
    GIT + rf"commit( -q)?( -[mF] {ARG})+",
    # opening a PR
    rf"gitleaks git --no-banner --log-opts=origin/main\.\.{BRANCH}",
    GIT + rf"push( -q)?( -u)? origin {BRANCH}",
    rf"gh pr create --base main --head {BRANCH} --title {ARG} --body(-file)? {ARG}",
    rf"gh (pr (view|checks|diff|list)|run view)( {ARG})*",
)
_ONE = "(" + "|".join(SEGMENTS) + r")( 2>&1)?( \| (head|tail)( -(n )?[0-9]+)?)?"
RULE = rf"^{_ONE}(( && | ?; ?){_ONE})*$"
WRITES = (f"write_file({ROOT}/worktrees)", f"write_file({ROOT}/docs/plans)")


def settings() -> dict:
    base = json.loads((REPO / "config" / "agy-settings.json").read_text(encoding="utf-8"))
    perms = base["permissions"]
    perms["allow"] += [f"command(regex:{RULE})", *WRITES]
    # A deny beats an allow. Without this one, a push that the rule does not name asks the CEO.
    perms["deny"].remove("command(git push)")
    return base


def text() -> str:
    return json.dumps(settings(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    (REPO / "config" / "agy-settings-contabo.json").write_text(text(), encoding="utf-8")
