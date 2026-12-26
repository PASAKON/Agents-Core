"""Tests for Project Manager Worker Phase 1 (CEO Q-20261226-1700-e065 + QG-20261226-1651-f189).

Covers:
1. Role policy (`policies/agents.yaml`, `roles/project_manager.md`) and `config/org-pipes.yaml` (`coo-pm-pipe`).
2. `deploy/hub/pm_tasks.sql` idempotent Postgres DDL presence and constraints.
3. Priority scoring tiers (`P0..P3`), deadline proximity, impact tags, staleness, not_started >2h, inactive states.
4. `add / update / done / list` lifecycle, mandatory `--order-sample`, mandatory `--result` + `--proof` on `done`.
5. `nudge_count` reset on owner `update` (and preserved when `project_manager` updates), hard block after 2 nudges -> `stale_escalated` + COO escalation.
6. `tools/agy_permit.py` permission matrix proving `project_manager` CANNOT call `ask_run`, `ask_ceo`, `gh pr create`, mutating `git`, `box.sh`, or edit code files, while all roles can run `tools/pm_pipe.py`.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from lib.pm_registry import MAX_NUDGES, PMRegistry, compute_priority, parse_due_at
from tools import agy_permit as ap
from tools import pm_pipe

ROOT = Path(__file__).resolve().parents[1]
ORG = "bash scripts/hub/org-python.sh"


def test_role_policy_sql_and_pipe_registered() -> None:
    role_md = ROOT / "roles" / "project_manager.md"
    assert role_md.is_file()
    md_text = role_md.read_text(encoding="utf-8")
    assert "Q-20261226-1700-e065" in md_text
    assert "gemini-helium" in md_text

    agents = yaml.safe_load((ROOT / "policies" / "agents.yaml").read_text(encoding="utf-8"))
    pm = agents["roles"]["project_manager"]
    assert pm["level"] == "w"
    assert pm["model"] == "gemini-helium"
    assert pm["effort"] == "medium"
    assert pm["can_merge"] is False
    assert pm["can_push"] is False
    assert pm["can_ask_ceo"] is False
    assert pm["can_spend"] is False
    assert pm["can_edit_code"] is False
    assert pm["can_message_customers"] is False
    assert pm["max_nudges_per_task"] == 2
    assert "ask_run" in pm["forbidden_tools"]

    sql_text = (ROOT / "deploy" / "hub" / "pm_tasks.sql").read_text(encoding="utf-8")
    for table in ("pm_tasks", "pm_events", "pm_watch_state"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql_text
    assert "'stale_escalated'" in sql_text
    assert "nudge_count BETWEEN 0 AND 2" in sql_text

    pipes = yaml.safe_load((ROOT / "config" / "org-pipes.yaml").read_text(encoding="utf-8"))["pipes"]
    row = next(p for p in pipes if p["id"] == "coo-pm-pipe")
    assert row["owner_lane"] == "coo"
    assert row["tool"] == "tools/pm_pipe.py"
    assert row["status"] == "working"
    assert row["probe"] == ["python3", "tools/pm_pipe.py", "--help"]


def test_compute_priority_tiers() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)

    # Overdue / <=6h -> P0 (+100)
    assert compute_priority(now - timedelta(hours=1), [], "in_progress", now, now, now=now) == ("P0", 100)
    assert compute_priority(now + timedelta(hours=6), [], "in_progress", now, now, now=now) == ("P0", 100)

    # <=24h -> P1 (+70)
    assert compute_priority(now + timedelta(hours=20), [], "in_progress", now, now, now=now) == ("P1", 70)

    # <=72h -> P2 (+40)
    assert compute_priority(now + timedelta(hours=60), [], "in_progress", now, now, now=now) == ("P2", 40)

    # Customer/revenue/care/rebate tag (+50) -> P2 alone, P0 with <=24h deadline (+120)
    assert compute_priority(None, ["customer"], "in_progress", now, now, now=now) == ("P2", 50)
    assert compute_priority(now + timedelta(hours=12), ["rebate"], "in_progress", now, now, now=now) == ("P0", 120)

    # Staleness: >=24h (+30 -> P3), >=72h (+45 -> P2)
    assert compute_priority(None, [], "in_progress", now - timedelta(hours=30), now - timedelta(hours=30), now=now) == ("P3", 30)
    assert compute_priority(None, [], "in_progress", now - timedelta(hours=80), now - timedelta(hours=80), now=now) == ("P2", 45)

    # not_started >2h (+25)
    assert compute_priority(None, [], "not_started", now - timedelta(hours=3), now - timedelta(hours=3), now=now) == ("P3", 25)
    assert compute_priority(None, [], "not_started", now - timedelta(hours=25), now - timedelta(hours=25), now=now) == ("P2", 55)

    # Inactive states always P3 / 0
    assert compute_priority(now - timedelta(hours=5), ["customer"], "done", now - timedelta(days=5), now - timedelta(days=5), now=now) == ("P3", 0)
    assert compute_priority(now - timedelta(hours=5), ["customer"], "parked", now - timedelta(days=5), now - timedelta(days=5), now=now) == ("P3", 0)

    # Naive Thai datetime converts from UTC+7 to UTC
    parsed = parse_due_at("2026-12-27 18:00")
    assert parsed == datetime(2026, 12, 27, 11, 0, tzinfo=timezone.utc)


def test_lifecycle_add_update_done_list_and_nudge_guard(tmp_path: Path, capsys) -> None:
    db_file = tmp_path / "pm.sqlite3"

    # Missing order_example rejected
    with PMRegistry(db_file) as reg:
        with pytest.raises(ValueError, match="order_example"):
            reg.add_task(lane="cto", owner_session="cto", title="No source", order_example="")
        with pytest.raises(ValueError, match="60 chars"):
            reg.add_task(lane="cto", owner_session="cto", title="x" * 61, order_example="CEO said x")

    # CLI add
    assert pm_pipe.main([
        "--db", str(db_file),
        "add",
        "--lane", "cto",
        "--owner", "cto-c93d9ff5",
        "--title", "Fix hub cleanup",
        "--tags", "infra,customer",
        "--due", "2026-12-27 18:00",
        "--order-sample", "CEO ordered cleanup in Paseo",
        "--source", "Q-20261226-1700-e065",
        "--json",
    ]) == 0
    added = json.loads(capsys.readouterr().out)
    pm_id = added["pm_id"]
    assert pm_id.startswith("PM-")
    assert added["lane"] == "cto"
    assert added["state"] == "not_started"
    assert added["tags"] == ["infra", "customer"]
    assert added["nudge_count"] == 0

    # CLI list filter by tag
    assert pm_pipe.main(["--db", str(db_file), "list", "--lane", "cto", "--tag", "customer", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1 and listed[0]["pm_id"] == pm_id

    sent: list[tuple[str, str, int]] = []
    escalated: list[tuple[str, str]] = []

    def _fake_send(task: dict, msg: str, num: int) -> str:
        sent.append((task["owner_session"], msg, num))
        return f"sent:{num}"

    def _fake_escalate(task: dict, reason: str) -> str:
        escalated.append((task["pm_id"], reason))
        return "escalated:coo"

    # Nudge 1 & 2 succeed
    assert pm_pipe.main(["--db", str(db_file), "nudge", pm_id, "--message", "check 1"], sender=_fake_send, escalator=_fake_escalate) == 0
    r1 = json.loads(capsys.readouterr().out)
    assert r1["action"] == "nudged" and r1["nudge_count"] == 1

    assert pm_pipe.main(["--db", str(db_file), "nudge", pm_id, "--message", "check 2"], sender=_fake_send, escalator=_fake_escalate) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["action"] == "nudged" and r2["nudge_count"] == 2
    assert len(sent) == 2 and len(escalated) == 0

    # Owner update resets nudge_count to 0
    assert pm_pipe.main(["--db", str(db_file), "update", pm_id, "--state", "in_progress", "--pct", "40", "--note", "PR open", "--json"]) == 0
    upd = json.loads(capsys.readouterr().out)
    assert upd["state"] == "in_progress" and upd["pct"] == 40 and upd["nudge_count"] == 0

    # Nudge twice again, then 3rd MUST refuse C-level send and escalate to COO
    for msg in ("again 1", "again 2"):
        assert pm_pipe.main(["--db", str(db_file), "nudge", pm_id, "--message", msg], sender=_fake_send, escalator=_fake_escalate) == 0
        capsys.readouterr()

    sent_before_block = len(sent)
    assert pm_pipe.main(["--db", str(db_file), "nudge", pm_id, "--message", "too many"], sender=_fake_send, escalator=_fake_escalate) == 0
    r3 = json.loads(capsys.readouterr().out)
    assert r3["action"] == "escalated_to_coo"
    assert r3["state"] == "stale_escalated"
    assert r3["nudge_count"] == MAX_NUDGES
    assert len(sent) == sent_before_block
    assert len(escalated) == 1 and escalated[0][0] == pm_id

    # done requires non-empty --result and --proof
    assert pm_pipe.main(["--db", str(db_file), "done", pm_id, "--result", "", "--proof", "PR #1"]) == 2
    capsys.readouterr()
    assert pm_pipe.main(["--db", str(db_file), "done", pm_id, "--result", "Merged", "--proof", ""]) == 2
    capsys.readouterr()

    assert pm_pipe.main(["--db", str(db_file), "done", pm_id, "--result", "Merged cleanly", "--proof", "PR #1186", "--json"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert done["state"] == "done" and done["pct"] == 100 and done["nudge_count"] == 0
    assert "PR #1186" in done["done_example"]
    assert done["priority_rank"] == "P3" and done["priority_score"] == 0


def test_pm_update_does_not_reset_nudges(tmp_path: Path, monkeypatch, capsys) -> None:
    db_file = tmp_path / "pm.sqlite3"
    assert pm_pipe.main([
        "--db", str(db_file), "add",
        "--lane", "cmo", "--owner", "cmo", "--title", "Clip check",
        "--order-sample", "CEO asked for clip status", "--json",
    ]) == 0
    pm_id = json.loads(capsys.readouterr().out)["pm_id"]
    assert pm_pipe.main(["--db", str(db_file), "nudge", pm_id, "--message", "status?"], sender=lambda *_: "ok") == 0
    capsys.readouterr()

    monkeypatch.setenv("CXO_ROLE", "project_manager")
    assert pm_pipe.main(["--db", str(db_file), "update", pm_id, "--tags", "video,content", "--json"]) == 0
    upd = json.loads(capsys.readouterr().out)
    assert upd["nudge_count"] == 1


def test_agy_permit_matrix_for_project_manager() -> None:
    root = str(ap.ROOT)
    tree = f"{root}/worktrees/some-tree"
    pm = "project_manager"

    # Allowed for project_manager
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} tools/pm_pipe.py list --json"}, root, pm) is None
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} -m tools.pm_pipe add --lane cto --owner cto --title a --order-sample x"}, root, pm) is None
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} -m tools.letters list"}, root, pm) is None
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} -m tools.send_to_cxo --kind report coo hi"}, root, pm) is None
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} -m tools.portfolio show"}, root, pm) is None
    assert ap.refusal("write_file", {"Path": f"{root}/state/handoff/project_manager-1.md"}, root, pm) is None
    assert ap.refusal("read_file", {"Path": f"{root}/roles/project_manager.md"}, root, pm) is None
    assert ap.refusal("run_command", {"CommandLine": "git status --short"}, root, pm) is None
    assert ap.refusal("run_command", {"CommandLine": "gh pr view 12"}, root, pm) is None
    assert ap.refusal("call_mcp_tool", {"ServerName": "org", "ToolName": "get_task"}, root, pm) is None

    # Forbidden for project_manager
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} tools/ask_run.py ask --help"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} tools/ask_run.py create --help"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} -m tools.spawn_ph --project a"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": f"{ORG} -m tools.portfolio edit x"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": "gh pr create --title a --head ph/x"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": f"git -C {tree} add a"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": f"git -C {tree} commit -m a"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": f"git -C {tree} push -u origin ph/a"}, root, pm)
    assert ap.refusal("run_command", {"CommandLine": "bash scripts/paseo/box.sh <<'BOX'\necho hi\nBOX"}, root, pm)
    assert ap.refusal("write_file", {"Path": f"{tree}/a.py"}, root, pm)
    assert ap.refusal("edit_file", {"Path": f"{root}/tools/pm_pipe.py"}, root, pm)
    assert ap.refusal("call_mcp_tool", {"ServerName": "org", "ToolName": "ask_ceo"}, root, pm)
    assert ap.refusal("call_mcp_tool", {"ServerName": "org", "ToolName": "ask_run"}, root, pm)
    assert ap.refusal("call_mcp_tool", {"ServerName": "org", "ToolName": "merge_task"}, root, pm)

    # C-levels and PHs can also run pm_pipe
    for other_role in ("project_head", "cto", "cmo", "coo", "cfo", "cgo"):
        assert ap.refusal("run_command", {"CommandLine": f"{ORG} tools/pm_pipe.py list"}, root, other_role) is None
