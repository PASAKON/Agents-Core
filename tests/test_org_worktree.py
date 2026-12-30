"""Tests for scripts/org-worktree.sh sparse worktree creation and 88% disk gate."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "org-worktree.sh"


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    files = {
        "README.md": "root\n",
        "scripts/org-worktree.sh": SCRIPT.read_text(encoding="utf-8"),
        "tools/tool.py": "x = 1\n",
        "roles/role.md": "role\n",
        "docs/ops/op.md": "ops\n",
        "docs/design/des.md": "design\n",
        "docs/media/huge.txt": "skip me\n",
        "knowledge/k.md": "skip me\n",
        "prototypes/p.md": "skip me\n",
        "output/o.txt": "skip me\n",
    }
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    (repo / "scripts" / "org-worktree.sh").chmod(
        (repo / "scripts" / "org-worktree.sh").stat().st_mode | stat.S_IXUSR
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _fake_df_env(tmp_path: Path, pct: int) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    df = bindir / "df"
    df.write_text(
        f"#!/usr/bin/env bash\n"
        f"echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
        f"echo '/dev/sda1 100 88 12 {pct}% /'\n",
        encoding="utf-8",
    )
    df.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}:{env.get('PATH', '')}"
    return env


def test_syntax_and_role_reference() -> None:
    res = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    role_text = (ROOT / "roles" / "project_head.md").read_text(encoding="utf-8")
    assert "scripts/org-worktree.sh" in role_text


def test_refuses_at_88_percent_disk_or_more(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    for pct in (88, 95):
        res = subprocess.run(
            ["bash", str(repo / "scripts" / "org-worktree.sh"), f"ph/disk-{pct}"],
            cwd=repo,
            env=_fake_df_env(tmp_path, pct),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode != 0
        assert f"{pct}%" in res.stderr
        assert not (repo / "worktrees" / f"ph-disk-{pct}").exists()


def test_creates_sparse_worktree_and_supports_extra_folders(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    env = _fake_df_env(tmp_path, 87)

    res = subprocess.run(
        ["bash", str(repo / "scripts" / "org-worktree.sh"), "ph/sample"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    wt = repo / "worktrees" / "ph-sample"
    assert (wt / "README.md").exists()
    assert (wt / "tools" / "tool.py").exists()
    assert (wt / "roles" / "role.md").exists()
    assert (wt / "docs" / "ops" / "op.md").exists()
    assert (wt / "docs" / "design" / "des.md").exists()
    assert not (wt / "docs" / "media").exists()
    assert not (wt / "knowledge").exists()
    assert not (wt / "prototypes").exists()
    assert not (wt / "output").exists()
    # Main checkout stays untouched (full).
    assert (repo / "knowledge" / "k.md").exists()

    res2 = subprocess.run(
        ["bash", str(repo / "scripts" / "org-worktree.sh"), "ph/with-extra", "knowledge", "output/"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res2.returncode == 0, res2.stderr
    wt2 = repo / "worktrees" / "ph-with-extra"
    assert (wt2 / "knowledge" / "k.md").exists()
    assert (wt2 / "output" / "o.txt").exists()
    assert not (wt2 / "prototypes").exists()
    assert not (wt2 / "docs" / "media").exists()


def test_rejects_bad_extra_folder_and_existing_target(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    env = _fake_df_env(tmp_path, 50)
    bad = subprocess.run(
        ["bash", str(repo / "scripts" / "org-worktree.sh"), "ph/bad", "../escape"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert not (repo / "worktrees" / "ph-bad").exists()

    (repo / "worktrees" / "ph-dup").mkdir(parents=True)
    dup = subprocess.run(
        ["bash", str(repo / "scripts" / "org-worktree.sh"), "ph/dup"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dup.returncode != 0
