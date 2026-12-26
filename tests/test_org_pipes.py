"""CI tests for config/org-pipes.yaml and tools/org_pipes.py."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from tools import org_pipes

ROOT = Path(__file__).resolve().parent.parent


def test_org_pipes_yaml_is_valid_and_all_local_files_exist():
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
        "cto-ph-fresh",
    ):
        assert want in ids
    # Every non-missing, non-external row MUST name a file that exists in this repo.
    for row in pipes:
        if row["status"] == "missing" or row.get("external"):
            continue
        assert row["tool"], f"{row['id']} missing tool path"
        assert (ROOT / row["tool"]).is_file(), f"{row['id']} tool file does not exist: {row['tool']}"
    # Public repo safety: no URLs, emails, or IPv4 addresses in the YAML.
    text = (ROOT / "config" / "org-pipes.yaml").read_text(encoding="utf-8")
    assert "http://" not in text and "https://" not in text
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)


def test_invalid_owner_lane_and_string_probe_rejected(tmp_path: Path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "pipes:\n  - id: x\n    name: X\n    owner_lane: invalid\n    tool: a.py\n    status: working\n",
        encoding="utf-8",
    )
    with pytest.raises(org_pipes.RegistryError, match="owner_lane"):
        org_pipes.load_registry(bad)

    bad_probe = tmp_path / "bad_probe.yaml"
    bad_probe.write_text(
        'pipes:\n  - id: x\n    name: X\n    owner_lane: cto\n    tool: a.py\n    status: working\n    probe: "a.py --help"\n',
        encoding="utf-8",
    )
    with pytest.raises(org_pipes.RegistryError, match="probe"):
        org_pipes.load_registry(bad_probe)


def test_check_pipes_states_and_probe_exit(tmp_path: Path):
    (tmp_path / "tools").mkdir()
    ok_script = tmp_path / "tools" / "ok.py"
    ok_script.write_text("print('ready sk-secret1234567890')\n", encoding="utf-8")
    fail_script = tmp_path / "tools" / "fail.py"
    fail_script.write_text("import sys\nprint('broken', file=sys.stderr)\nsys.exit(3)\n", encoding="utf-8")
    plain_script = tmp_path / "tools" / "plain.py"
    plain_script.write_text("", encoding="utf-8")
    pipes = [
        {"id": "p1", "name": "OK", "owner_lane": "coo", "tool": "tools/ok.py", "external": False, "status": "working", "probe": [sys.executable, "tools/ok.py"], "known_faults": ""},
        {"id": "p2", "name": "Fail", "owner_lane": "cto", "tool": "tools/fail.py", "external": False, "status": "working", "probe": [sys.executable, "tools/fail.py"], "known_faults": ""},
        {"id": "p3", "name": "Plain", "owner_lane": "cfo", "tool": "tools/plain.py", "external": False, "status": "working", "probe": None, "known_faults": ""},
        {"id": "p4", "name": "Ext", "owner_lane": "coo", "tool": "other_repo", "external": True, "status": "working", "probe": None, "known_faults": ""},
        {"id": "p5", "name": "Missing", "owner_lane": "cmo", "tool": "", "external": False, "status": "missing", "probe": None, "known_faults": "not built"},
    ]
    report = org_pipes.check_pipes(pipes, root=tmp_path)
    assert report["total"] == 5 and report["probe_ok"] == 1
    by_id = {p["id"]: p for p in report["pipes"]}
    assert "ok" not in by_id["p1"]
    assert by_id["p1"]["state"] == "probe_ok" and by_id["p1"]["probe_exit"] == 0
    assert "sk-secret" not in by_id["p1"]["detail"] and "[REDACTED]" in by_id["p1"]["detail"]
    assert by_id["p2"]["state"] == "probe_failed" and by_id["p2"]["probe_exit"] == 3
    assert by_id["p3"]["state"] == "present_not_probed"
    assert by_id["p4"]["state"] == "not_checked"
    assert by_id["p5"]["state"] == "missing"

    out = tmp_path / "report.json"
    out.write_text(json.dumps(report), encoding="utf-8")
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["probe_ok"] == 1
