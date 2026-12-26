"""What a Gemini room on Contabo may run unasked (CEO, card Q-20261224-2138-dbf6)."""
import json
import re

import pytest

from tools import agy_contabo_rules as rules

O = "bash scripts/hub/org-python.sh"
WT = "worktrees/ctodesk-x"
CONFIG = rules.REPO / "config"


def allowed(cmd):
    return re.fullmatch(rules.RULE, cmd) is not None


@pytest.mark.parametrize("cmd", [
    f'git status -s && {O} -m tools.session_charter set "Close items 1-10" && echo "=== MAILBOX ===" && '
    f"{O} -m tools.letters list && ls -la /opt/MoonieXHQ/Work",
    f"{O} tools/portfolio.py show ctodesk 2>&1 | head -40",
    f"{O} -m tools.send_to_cxo --kind blocker --prio urgent --subject 'PR' cto 'PR 12 is ready'",
    f"cd {rules.ROOT}/{WT} && {rules.ROOT}/.venv/bin/python -m pytest tests/test_x.py::test_a | tail -5",
    f"git fetch -q origin && git worktree add -q --no-checkout -b ctodesk/x {WT} origin/main",
    f"git -C {WT} sparse-checkout set tools tests && git -C {WT} checkout -q",
    f'git -C {WT} add tools/x.py .claude/skills/A/SKILL.md && git -C {WT} commit -q -m "fix: x"',
    f"git -C {WT} push -q -u origin ctodesk/x",
    'gh pr create --base main --head ctodesk/x --title "fix: x" --body-file worktrees/ctodesk-x/PR.md',
    "gh pr checks 1107 | tail -5",
])
def test_routine_commands_run_unasked(cmd):
    assert allowed(cmd)


@pytest.mark.parametrize("cmd", [
    "rm -rf x", "git status && rm x", "git status; rm x", "git status & rm x", "ls | sh", "ls\nrm x",
    "echo $(id)", "echo `id`", 'echo "$HOME"', "echo a > /etc/x", "cat < /etc/shadow",
    "ssh winbox dir", "scp a b:", "curl https://x", "sudo ls", "systemctl restart x",
    "git push origin main", "git push origin HEAD", "git push origin ctodesk/x:main", "git push --force origin ctodesk/x",
    "git push origin +ctodesk/x", "git push origin --delete ctodesk/x", "git push",
    "git reset --hard", "git clean -fd", "git checkout main", f"git -C {WT} checkout main",
    "git commit --no-verify -m x", "git commit --amend", "git add -A", "git add .", "git add -f x",
    "git -c core.pager=x log", "git fetch --upload-pack=x origin", "git worktree remove worktrees/x",
    "git worktree add -b ctodesk/x worktrees/../../x origin/main", "cd /etc && ls",
    "cd worktrees/.. && ls", "gh pr merge 12 --merge", "gh pr close 12", "gh api x", "gh secret list", "gh run rerun 1",
    f"{O} -c 'import os'", f"{O} tools/ask_run.py create --risk red x", f"{O} tools/ask_run.py payout",
    f"{O} tools/portfolio.py go x", f"{O} tools/portfolio.py close x", f"{O} tools/portfolio.py order close x",
    f"{O} -m tools.send_to_cxo --spawn cto x", f"{O} -m tools.delegate task-1", f"{O} -m tools.paseo_ph configure",
    "python3 -c 'x'", ".venv/bin/python x.py", "bash x.sh", "bash scripts/spawn-ph.sh",
])
def test_every_other_command_still_asks(cmd):
    assert not allowed(cmd)


def test_the_file_is_the_base_list_plus_these_rules():
    base = json.loads((CONFIG / "agy-settings.json").read_text())["permissions"]
    raw = (CONFIG / "agy-settings-contabo.json").read_text()
    assert raw == rules.text()
    perms = json.loads(raw)["permissions"]
    assert perms["allow"][:len(base["allow"])] == base["allow"]
    assert set(base["deny"]) - set(perms["deny"]) == {"command(git push)"}
    assert not re.search(r"\(\?", rules.RULE)
