"""mac-paseo-ph-setup.sh apply: local edits survive the pull, a real clash is refused."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LEDGER = "docs/ops/credit-ledger.jsonl"


def git(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null",
                           *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def clone(tmp_path):
    src, mac = tmp_path / "src", tmp_path / "mac"
    for d in ("scripts", "docs/ops", "tools", "claude-home"):
        (src / d).mkdir(parents=True)
    shutil.copy(ROOT / "scripts/mac-paseo-ph-setup.sh", src / "scripts")
    (src / "tools/__init__.py").write_text("")
    (src / "tools/paseo_ph.py").write_text("def config_problem():\n    return None\n")
    (src / LEDGER).write_text('{"a":1}\n')
    (src / "claude-home/settings.json").write_text("{}\n")
    (src / "other.md").write_text("one\n")
    git(tmp_path, "init", "-q", "-b", "main", str(src))
    git(src, "add", "-A")
    git(src, "commit", "-qm", "1")
    git(tmp_path, "clone", "-q", str(src), str(mac))
    (src / LEDGER).write_text('{"a":1}\n{"b":2}\n')
    (src / "other.md").write_text("two\n")
    git(src, "commit", "-qam", "2")
    cli = tmp_path / "paseo"
    cli.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/calls\necho "[]"\n')
    cli.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "ORG_PASEO_HOME": str(tmp_path / "home"),
           "ORG_PASEO_CLI": str(cli), "ORG_AGY_BIN": str(cli)}

    def apply():
        return subprocess.run(["bash", str(mac / "scripts/mac-paseo-ph-setup.sh"), "apply"],
                              env=env, capture_output=True, text=True, timeout=60)
    return mac, apply, tmp_path


def test_local_edits_and_ledger_lines_survive(clone):
    mac, apply, tmp = clone
    (mac / "claude-home/settings.json").write_text('{"mine": true}\n')
    with (mac / LEDGER).open("a") as f:
        f.write('{"mac":9}\n')
    r = apply()
    assert r.returncode == 0, r.stderr
    assert (mac / LEDGER).read_text() == '{"a":1}\n{"b":2}\n{"mac":9}\n'
    assert (mac / "claude-home/settings.json").read_text() == '{"mine": true}\n'
    assert (mac / "other.md").read_text() == "two\n"
    assert (tmp / "home/org-agy-ph-on").exists() and "daemon reload" in (tmp / "calls").read_text()


@pytest.mark.parametrize("name,text", [("other.md", "local\n"), (LEDGER, '{"changed":1}\n')])
def test_a_real_clash_is_refused_untouched(clone, name, text):
    mac, apply, tmp = clone
    (mac / name).write_text(text)
    r = apply()
    assert r.returncode == 1 and name in r.stderr
    assert (mac / name).read_text() == text
    assert not (tmp / "home/org-agy-ph-on").exists()
