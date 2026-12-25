"""CI tests for config/org-pipes.yaml and tools/org_pipes.py."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tools import org_pipes

ROOT = Path(__file__).resolve().parent.parent


def test_org_pipes_yaml_is_valid_and_has_cmo_rows():
    pipes = org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")
    assert len(pipes) >= 7
    ids = {p["id"] for p in pipes}
    for want in (
        "cmo-ilag-sync",
        "cmo-send-to-agy",
        "cmo-ask-run",
        "cmo-fal-lipsync",
        "cmo-winbox-line-send",
        "cmo-flow-edit-card",
        "cmo-telegram-cover-push",
    ):
        assert want in ids
    # Public repo safety: no URLs, emails, or IPv4 addresses in the YAML.
    text = (ROOT / "config" / "org-pipes.yaml").read_text(encoding="utf-8")
    assert "http://" not in text and "https://" not in text
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)


def test_invalid_owner_lane_rejected(tmp_path: Path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "pipes:\n  - id: x\n    name: X\n    owner_lane: invalid\n    tool: a.py\n    status: working\n",
        encoding="utf-8",
    )
    with pytest.raises(org_pipes.RegistryError, match="owner_lane"):
        org_pipes.load_registry(bad)


def test_check_pipes_writes_one_json_report(tmp_path: Path):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "present.py").write_text("", encoding="utf-8")
    pipes = [
        {"id": "p1", "name": "Present", "owner_lane": "coo", "tool": "tools/present.py", "status": "working", "known_faults": ""},
        {"id": "p2", "name": "Missing", "owner_lane": "cmo", "tool": "", "status": "missing", "known_faults": "not built"},
    ]
    report = org_pipes.check_pipes(pipes, root=tmp_path)
    assert report["total"] == 2 and report["ok_count"] == 1
    out = tmp_path / "report.json"
    out.write_text(json.dumps(report), encoding="utf-8")
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert [p["ok"] for p in loaded["pipes"]] == [True, False]
