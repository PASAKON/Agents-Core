"""The CI shards together run every test file exactly once."""
import importlib.util
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())


_spec = importlib.util.spec_from_file_location("root_conftest", ROOT / "conftest.py")
root_conftest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(root_conftest)


def _split(monkeypatch, shard, ids):
    """The ids the real collection hook keeps, and the ids it reports as deselected."""
    monkeypatch.setenv("PYTEST_SHARD", shard)
    items, dropped = [SimpleNamespace(nodeid=i) for i in ids], []
    hook = SimpleNamespace(pytest_deselected=lambda items: dropped.extend(items))
    root_conftest.pytest_collection_modifyitems(SimpleNamespace(hook=hook), items)
    return [i.nodeid for i in items], [i.nodeid for i in dropped]


def test_matrix_covers_every_index():
    job = CI["jobs"]["pytest-shard"]
    step = next(s for s in job["steps"] if s.get("name") == "Run pytest")
    total = int(step["env"]["PYTEST_SHARD"].rsplit("/", 1)[1])
    assert job["strategy"]["matrix"]["shard"] == list(range(total))


def test_pytest_job_fails_when_a_shard_does_not_pass():
    job = CI["jobs"]["pytest"]
    assert job["needs"] == "pytest-shard" and job["if"] == "always()"
    script = job["steps"][0]["run"]
    for result, code in (("success", 0), ("failure", 1), ("cancelled", 1), ("skipped", 1)):
        done = subprocess.run(["bash", "-ec", script], env={**os.environ, "RESULT": result},
                              capture_output=True)
        assert done.returncode == code, result


def test_shards_split_every_file_without_loss(monkeypatch):
    files = [p.relative_to(ROOT).as_posix() for d in ("scripts", "lib", "tests")
             for p in sorted((ROOT / d).rglob("test_*.py"))]
    ids = [f"{f}::test_{n}[a::b]" for f in files for n in "xy"]
    kept = []
    for index in range(8):
        mine, other = _split(monkeypatch, f"{index}/8", ids)
        assert mine and sorted(mine + other) == sorted(ids)
        kept += mine
    assert len(files) > 100 and sorted(kept) == sorted(ids)


def test_no_shard_keeps_the_whole_suite(monkeypatch):
    assert _split(monkeypatch, "", ["tests/a.py::t", "tests/b.py::t"])[0] == ["tests/a.py::t", "tests/b.py::t"]


def test_a_bad_index_is_refused(monkeypatch):
    with pytest.raises(pytest.UsageError, match="must be 0..7"):
        _split(monkeypatch, "8/8", ["tests/a.py::t"])
