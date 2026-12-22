"""scripts/kit/unify-skills.sh: one org skill set for Claude Code, AGY and Codex.

Every run uses tmp_path for HOME, the kit folder, the origin repo and the checkout.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "kit" / "unify-skills.sh"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def _skill(folder: Path, name: str, body: str) -> None:
    (folder / name).mkdir(parents=True, exist_ok=True)
    (folder / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n{body}\n")


class World:
    def __init__(self, tmp: Path) -> None:
        self.home, self.kit = tmp / "home", tmp / "kit"
        self.origin, self.checkout = tmp / "origin", tmp / "Agents" / "Core"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.origin)], check=True)
        _skill(self.origin / ".claude/skills", "ORG_A", "new")
        _skill(self.origin / ".claude/skills", "ORG_B", "new")
        _skill(self.origin / ".agents/skills", "takeover", "new")
        (self.origin / ".agents/skills.json").write_text(json.dumps(
            {"entries": [{"path": ".agents/skills"}, {"path": ".claude/skills"}]}))
        _git(self.origin, "add", "-A")
        _git(self.origin, "commit", "-qm", "one")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.checkout)], check=True)
        # a stale checkout, a stale own copy and a local-only skill, like the Mac has
        _skill(self.checkout / ".claude/skills", "ORG_A", "old")
        _skill(self.checkout / ".claude/skills", "LOCAL_ONLY", "mine")
        for d in (".claude/skills", ".agents/skills", ".codex/skills", ".gemini/config"):
            (self.home / d).mkdir(parents=True)
        os.symlink(self.checkout / ".claude/skills/ORG_A", self.home / ".claude/skills/ORG_A")
        os.symlink(self.checkout / ".claude/skills/LOCAL_ONLY", self.home / ".claude/skills/LOCAL_ONLY")
        _skill(self.home / ".agents/skills", "ORG_B", "hand-made real folder")
        os.symlink(self.checkout / ".agents/skills/takeover", self.home / ".codex/skills/takeover")
        self.agy = self.home / ".gemini/config/skills.json"
        self.agy.write_text(json.dumps({"entries": [
            {"path": str(self.checkout / ".agents/skills")},
            {"path": "/somewhere/else"},
            {"path": str(self.checkout / ".claude/skills"), "exclude": ["x"]}]}))
        (self.home / ".claude/settings.json").write_text('{"keep": 1}')
        (self.home / ".codex/auth.json").write_text("keep")

    def run(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": str(self.home), "MOONIE_KIT_DIR": str(self.kit),
               "MOONIE_KIT_URL": self.origin.as_uri(), "MOONIE_KIT_SOURCE": str(self.checkout),
               "MOONIE_KIT_CHECKOUT": str(self.checkout)}
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True)

    def snapshot(self) -> dict:
        out = {}
        for p in sorted(self.home.rglob("*")):
            rel = p.relative_to(self.home).as_posix()
            out[rel] = ("link", os.readlink(p)) if p.is_symlink() else (
                ("file", p.read_bytes()) if p.is_file() else ("dir",))
        return out


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_check_and_plan_change_nothing_and_check_reports_drift(world: World) -> None:
    before = world.snapshot()
    check = world.run("check")
    assert check.returncode == 1, check.stdout + check.stderr
    assert "claude, any folder: sees 1/1, same as origin/main 0, differ 1, missing 0" in check.stdout
    plan = world.run("plan")
    assert plan.returncode == 0, plan.stderr
    assert "repoint ORG_A" in plan.stdout
    assert "LOCAL_ONLY still reads the org checkout" in plan.stdout
    assert world.snapshot() == before
    assert not world.kit.exists()


def test_apply_points_every_app_at_the_clone_and_is_safe_twice(world: World) -> None:
    first = world.run("apply", "--accept-loss")
    assert first.returncode == 0, first.stdout + first.stderr
    clone = world.kit / "Agents-Core"
    for name in ("ORG_A", "ORG_B"):
        assert os.readlink(world.home / ".agents/skills" / name) == str(clone / ".claude/skills" / name)
    assert os.readlink(world.home / ".agents/skills/takeover") == str(clone / ".agents/skills/takeover")
    assert os.readlink(world.home / ".claude/skills/ORG_A") == str(clone / ".claude/skills/ORG_A")
    assert not os.path.lexists(world.home / ".claude/skills/ORG_B")
    assert not os.path.lexists(world.home / ".claude/skills/takeover")
    assert os.readlink(world.home / ".codex/skills/takeover") == str(clone / ".agents/skills/takeover")
    assert "LOCAL_ONLY" in os.readlink(world.home / ".claude/skills/LOCAL_ONLY")
    assert str(world.checkout) in os.readlink(world.home / ".claude/skills/LOCAL_ONLY")
    assert json.loads(world.agy.read_text())["entries"] == [
        {"path": str(clone / ".agents/skills")},
        {"path": "/somewhere/else"},
        {"path": str(clone / ".claude/skills"), "exclude": ["x"]}]
    assert (world.home / ".claude/settings.json").read_text() == '{"keep": 1}'
    assert (world.home / ".codex/auth.json").read_text() == "keep"

    state = (world.kit / "state.json").read_text()
    second = world.run("apply")  # nothing reads the checkout any more: no gate
    assert "applied: 0 change(s)" in second.stdout, second.stdout + second.stderr
    assert (world.kit / "state.json").read_text() == state

    out = world.run("check").stdout
    assert "claude, any folder: sees 1/1, same as origin/main 1" in out, out
    for label in ("codex", "agy, any folder"):
        assert f"{label}: sees 3/3, same as origin/main 3" in out, out
    # AGY ranks the open checkout above the global list, so a stale checkout still shows
    assert "agy, in the org repo: sees 3/3, same as origin/main 2, differ 1" in out, out


def test_undo_restores_the_saved_originals(world: World) -> None:
    before = world.snapshot()
    assert world.run("apply", "--accept-loss").returncode == 0
    assert world.run("apply", "--accept-loss").returncode == 0
    undo = world.run("undo")
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert world.snapshot() == before


def test_apply_follows_main_and_drops_a_removed_skill(world: World) -> None:
    os.symlink(world.checkout / ".claude/skills/ORG_B", world.home / ".claude/skills/ORG_B")
    assert world.run("apply", "--accept-loss").returncode == 0
    _skill(world.origin / ".claude/skills", "ORG_C", "added")
    shutil.rmtree(world.origin / ".claude/skills/ORG_B")
    _git(world.origin, "add", "-A")
    _git(world.origin, "commit", "-qm", "two")
    r = world.run("apply", "--accept-loss")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (world.home / ".agents/skills/ORG_C/SKILL.md").is_file()
    assert not os.path.lexists(world.home / ".claude/skills/ORG_C")
    assert not os.path.lexists(world.home / ".claude/skills/ORG_B")
    assert not os.path.lexists(world.home / ".agents/skills/ORG_B")
    assert world.run("undo").returncode == 0
    assert (world.home / ".agents/skills/ORG_B/SKILL.md").read_text().endswith("hand-made real folder\n")


def test_apply_refuses_a_hand_edited_clone_and_undo_keeps_later_changes(world: World) -> None:
    assert world.run("apply", "--accept-loss").returncode == 0
    (world.home / ".claude/skills/ORG_A/SKILL.md").write_text("edited through the link\n")
    refused = world.run("apply", "--accept-loss")
    assert refused.returncode == 2 and "edited by hand" in refused.stderr
    world.agy.write_text('{"entries": []}')
    undo = world.run("undo")
    assert undo.returncode == 1 and "changed since apply" in undo.stdout
    assert world.agy.read_text() == '{"entries": []}'


def test_claude_repoints_org_links_by_target_and_adds_none(world: World) -> None:
    links = world.home / ".claude/skills"
    os.symlink("/nowhere/Projects/Agents/.claude/skills/ORG_B", links / "alias")  # old path, dangling
    os.symlink("/nowhere/External/takeover", links / "takeover")  # not the org repo
    assert world.run("apply", "--accept-loss").returncode == 0
    assert os.readlink(links / "alias") == str(world.kit / "Agents-Core/.claude/skills/ORG_B")
    assert os.readlink(links / "takeover") == "/nowhere/External/takeover"
    assert sorted(p.name for p in links.iterdir()) == ["LOCAL_ONLY", "ORG_A", "alias", "takeover"]
    out = world.run("check").stdout
    assert "claude, any folder: sees 2/2, same as origin/main 2" in out, out


def test_codex_gets_no_new_redirect_stub_but_keeps_a_linked_one(world: World) -> None:
    for name in ("OLD_NAME", "OLD_LINKED"):
        folder = world.origin / ".claude/skills" / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndisable-model-invocation: true\n"
            "description: MOVED to ORG_A; removed after 2099-01-01.\n---\n")
    _git(world.origin, "add", "-A")
    _git(world.origin, "commit", "-qm", "stubs")
    _git(world.checkout, "fetch", "-q")
    os.symlink(world.checkout / ".claude/skills/OLD_LINKED", world.home / ".agents/skills/OLD_LINKED")
    plan = world.run("plan")
    assert "codex: 1 redirect stub(s) not linked" in plan.stdout, plan.stdout + plan.stderr
    assert world.run("apply", "--accept-loss").returncode == 0
    assert not os.path.lexists(world.home / ".agents/skills/OLD_NAME")
    assert os.readlink(world.home / ".agents/skills/OLD_LINKED") == str(
        world.kit / "Agents-Core/.claude/skills/OLD_LINKED")
    out = world.run("check").stdout
    assert "codex: sees 4/4, same as origin/main 4" in out, out


def test_apply_refuses_while_the_checkout_holds_content_that_is_not_on_main(world: World) -> None:
    before = world.snapshot()
    refused = world.run("apply")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "ORG_A: 1 file(s)" in refused.stderr and "LOCAL_ONLY: 1 file(s)" in refused.stderr
    assert world.snapshot() == before and not world.kit.exists()
    plan = world.run("plan")
    assert "ORG_A: 1 file(s)" in plan.stdout and "apply will refuse" in plan.stdout
    assert world.run("check", "--accept-loss").returncode == 2  # only apply takes it


def test_gate_counts_local_commits_and_ignores_ignored_files(world: World) -> None:
    skills = world.checkout / ".claude/skills"
    shutil.rmtree(skills / "LOCAL_ONLY")
    _git(world.checkout, "checkout", "-q", "--", ".claude/skills/ORG_A")
    (world.checkout / ".git/info/exclude").write_text("*.secret\n")
    (skills / "ORG_A/x.secret").write_text("ignored\n")
    (skills / "ORG_A/copy.md").write_bytes((skills / "ORG_B/SKILL.md").read_bytes())  # on main already
    assert "apply will refuse" not in world.run("plan").stdout
    (skills / "ORG_B/committed.md").write_text("only in a local commit\n")
    _git(world.checkout, "add", ".claude/skills/ORG_B/committed.md")
    _git(world.checkout, "commit", "-qm", "local")
    refused = world.run("apply")
    assert refused.returncode == 2 and "ORG_B: 1 file(s)" in refused.stderr, refused.stderr
    _git(world.checkout, "reset", "-q", "--hard", "origin/main")
    applied = world.run("apply")
    assert applied.returncode == 0, applied.stdout + applied.stderr


def _publish(world: World, name: str, body: str) -> None:
    _skill(world.origin / ".claude/skills", name, body)
    _git(world.origin, "add", "-A")
    _git(world.origin, "commit", "-qm", body)


def test_gate_does_not_list_content_from_main_history(world: World) -> None:
    skills = world.checkout / ".claude/skills"
    shutil.rmtree(skills / "LOCAL_ONLY")
    _publish(world, "ORG_A", "newer")
    _git(world.checkout, "fetch", "-q")
    _git(world.checkout, "reset", "-q", "--hard", "origin/main~1")
    _skill(skills, "ORG_B", "new")  # unchanged
    (skills / "ORG_B/old-copy.md").write_text("---\nname: ORG_A\n---\nnew\n")  # ORG_A before "newer"
    assert "apply will refuse" not in world.run("plan").stdout


def test_gate_fetches_the_source_first(world: World) -> None:
    shutil.rmtree(world.checkout / ".claude/skills/LOCAL_ONLY")
    _publish(world, "ORG_A", "old")  # merged upstream, the source has not fetched it
    assert "ORG_A: 1 file(s)" in world.run("plan").stdout
    applied = world.run("apply")
    assert applied.returncode == 0, applied.stdout + applied.stderr


def test_gate_is_off_once_nothing_is_moved_off_the_checkout(world: World) -> None:
    assert world.run("apply", "--accept-loss").returncode == 0
    # the checkout is still edited and LOCAL_ONLY still links into it
    again = world.run("apply")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "apply will refuse" not in world.run("plan").stdout

    link = world.home / ".claude/skills/ORG_B"
    os.symlink(world.checkout / ".claude/skills/ORG_B", link)  # one link reads it again
    assert world.run("apply").returncode == 2
    link.unlink()
    assert world.run("apply").returncode == 0
    world.agy.write_text(json.dumps({"entries": [{"path": str(world.checkout / ".claude/skills")}]}))
    assert world.run("apply").returncode == 2  # AGY names it again
