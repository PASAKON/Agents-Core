"""Exhaustive allow-list and hard-limit tests for CAWO (Q-20261231-1216-4c21).

Verifies ONLY the real wired enforcement paths:
  - Exhaustive loop over EVERY tool in `agy_permit.TOOLS | CLEVEL_TOOLS`
  - Exhaustive loop over EVERY tool in `org_tools_registry.REGISTRY` (both
    `served_names()` and `_prepare()`)
  - Real `ask_run` spend/identity/command-card refusals (including
    `--spend-provider fal --spend-cap 5`, `--sp` prefixes, `--role`/`--session`/`--lane`,
    and `CawoSpendRefused` converted to `ask_run.Refused` with zero traceback)
  - `spend_gate.py` (`check_runcard_spend`, `PipeSpendReservation`) and
    `spend_ledger.py` (`reserve`, `record_grant`, `grade_result`, `settle_orphan`)
  - `cxo_mcp_config.py` locking CAWO to `BASE_SERVERS` even under `CXO_EXTRA_MCP`
  - `paseo_clevel.start("cawo")` pinning `agy-claude` and refusing `--codex`
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import cawo_policy, org_tools_registry, spend_gate, spend_ledger  # noqa: E402
from tools import agy_permit, ask_run, paseo_clevel  # noqa: E402


def _load_cxo_mcp_config():
    path = ROOT / "scripts" / "lib" / "cxo_mcp_config.py"
    spec = importlib.util.spec_from_file_location("cxo_mcp_config_cawo_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_agy_permit_exhaustive_allow_list_for_cawo() -> None:
    expected_tools = {
        "letters": {"list", "read"},
        "send_to_cxo": None,
        "host_fill": None,
        "org_pipes": {"list", "check"},
        "portfolio": {"show", "report", "monitor", "eta-stats"},
        "ask_run": {"ask", "wait", "list", "tail", "cancel"},
        "cgo_experiments": {"list", "due"},
        "runner_fit": {"list", "status-events"},
    }
    assert agy_permit.CAWO_TOOLS == expected_tools

    all_tools = {**agy_permit.TOOLS, **agy_permit.CLEVEL_TOOLS}
    for name, subs in all_tools.items():
        if name not in expected_tools:
            probe_sub = next(iter(subs)) if subs else "status"
            with pytest.raises(agy_permit.No):
                agy_permit.org_python(["-m", f"tools.{name}", probe_sub], str(ROOT), "cawo")
            continue
        allowed_subs = expected_tools[name]
        if allowed_subs is None:
            agy_permit.org_python(["-m", f"tools.{name}", "--help"], str(ROOT), "cawo")
        else:
            for sub in allowed_subs:
                agy_permit.org_python(["-m", f"tools.{name}", sub, "--help"], str(ROOT), "cawo")
            if subs:
                for denied_sub in subs - allowed_subs:
                    with pytest.raises(agy_permit.No):
                        agy_permit.org_python(["-m", f"tools.{name}", denied_sub], str(ROOT), "cawo")


@pytest.mark.parametrize("argv", [
    ["-m", "tools.ask_run", "create", "--spend-provider", "fal", "--spend-cap", "5"],
    ["-m", "tools.ask_run", "ask", "--spend-provider", "fal", "--spend-cap", "5"],
    ["-m", "tools.ask_run", "ask", "--spend-billing", "api"],
    ["-m", "tools.ask_run", "ask", "--spend-unit", "usd"],
    ["-m", "tools.ask_run", "ask", "--spend-estimate", "1"],
    ["-m", "tools.ask_run", "ask", "--sp", "fal"],
    ["-m", "tools.ask_run", "ask", "--role", "cto", "--question", "q"],
    ["-m", "tools.ask_run", "ask", "--ro=cto", "--question", "q"],
    ["-m", "tools.ask_run", "ask", "--session", "cto-1234", "--question", "q"],
    ["-m", "tools.ask_run", "ask", "--ses=cto-1234", "--question", "q"],
    ["-m", "tools.ask_run", "ask", "--lane", "cto", "--question", "q"],
    ["-m", "tools.ask_run", "ask", "--lan=cto", "--question", "q"],
    ["-m", "tools.ask_run", "payout", "--help"],
    ["-m", "tools.ask_run", "slip", "--help"],
    ["-m", "tools.portfolio", "edit", "x"],
    ["-m", "tools.portfolio", "order", "x"],
    ["-m", "tools.portfolio", "milestone", "x"],
    ["-m", "tools.portfolio", "plan", "x"],
    ["-m", "tools.portfolio", "replan", "x"],
    ["-m", "tools.portfolio", "stage", "x"],
    ["-m", "tools.portfolio", "block", "x"],
    ["-m", "tools.portfolio", "decided", "x"],
    ["-m", "tools.runner_fit", "task", "t1"],
    ["-m", "tools.runner_fit", "manual", "--runner", "agy", "--job", "code", "--result", "pass"],
    ["-m", "tools.session_status", "close", "--role", "cto"],
    ["-m", "tools.mooniex_poster", "submit", "x"],
    ["-m", "tools.client_copy_card", "x"],
    ["-m", "tools.episode_kit", "archive", "x"],
    ["-m", "tools.spawn_ph", "--help"],
    ["-m", "tools.ph_fresh", "--help"],
    ["-m", "tools.paseo_ph", "close-shadow", "--ph", "1234"],
    ["-m", "tools.ph_cortex_guard", "heal"],
    ["-m", "tools.spend_ledger", "status", "--unit", "usd", "--month-cap", "100"],
    ["-m", "tools.broker_revenue", "--month", "2026-12"],
    ["-m", "tools.pm_pipe", "list"],
    ["-m", "tools.care_approved_reply", "posts"],
    ["-m", "tools.line_group_post", "queue"],
    ["-m", "tools.lead_magnet_bind", "list"],
    ["-m", "tools.g2_queue", "status"],
    ["-m", "tools.routine_registry", "upsert", "x"],
    ["-m", "tools.cos_checkpoint", "add", "x"],
])
def test_agy_permit_blocks_every_reported_cawo_hole(argv: list[str]) -> None:
    with pytest.raises(agy_permit.No):
        agy_permit.org_python(argv, str(ROOT), "cawo")


def test_org_mcp_registry_exhaustive_allow_list_for_cawo(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = frozenset({
        "check_collisions", "decide", "get_task", "list_projects",
        "recall", "reflect", "review_diff", "stats", "send_to_cxo",
        "wiki_list", "wiki_read", "wiki_search",
        "read_letter", "list_letters",
        "ask_ceo", "ask_run_wait",
    })
    assert org_tools_registry.CAWO_MCP_TOOLS == expected

    monkeypatch.setenv("ORG_MAIL_ENVELOPE", "1")
    served = set(org_tools_registry.served_names("cawo"))
    assert served == expected
    assert "wiki_write" not in served
    assert "create_task" not in served
    assert "delegate_task" not in served
    assert "merge_task" not in served

    monkeypatch.setenv("CXO_ROLE", "cawo")
    for spec in org_tools_registry.REGISTRY:
        short, _merged = org_tools_registry._prepare(spec, {})
        if spec.name in expected:
            assert short is None, f"{spec.name} should pass _prepare for cawo, got {short}"
        else:
            assert short and "not a CAWO tool" in short, f"{spec.name} must be refused for cawo, got {short!r}"


def test_spend_guards_and_ask_run_no_traceback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(cawo_policy.CawoSpendRefused):
        spend_gate.check_runcard_spend("fal", "usd", 5.0, lane="cawo", env={})
    with pytest.raises(cawo_policy.CawoSpendRefused):
        spend_gate.check_runcard_spend("fal", "usd", 5.0, lane="cto", env={"CXO_ROLE": "cawo"})
    with pytest.raises(cawo_policy.CawoSpendRefused):
        spend_gate.PipeSpendReservation(provider="fal", unit="usd", amount=1.0, lane="cawo", env={}).reserve()

    # ask_run converts CawoSpendRefused into ask_run.Refused (never an unhandled traceback).
    with pytest.raises(ask_run.Refused, match="CAWO cannot"):
        ask_run.build_spend(
            {
                "provider": "fal",
                "billing": "api",
                "unit": "usd",
                "cap": 5.0,
                "estimate": 1.0,
                "how": "test",
            },
            None,
            "echo ok",
            lane="cawo",
        )

    led = spend_ledger.SpendLedger(tmp_path / "spend.sqlite3")
    try:
        with pytest.raises(cawo_policy.CawoSpendRefused):
            led.reserve(lane="cawo", provider="fal", unit="usd", reserved_amount=1.0, reserved_by="cto-1")
        with pytest.raises(cawo_policy.CawoSpendRefused):
            led.record_grant(card_id="Q-1", lane="cawo", unit="usd", amount=10.0)
        sid = led.reserve(lane="cto", provider="fal", unit="usd", reserved_amount=1.0, reserved_by="cto-1")
        with pytest.raises(cawo_policy.CawoLedgerWriteRefused):
            led.grade_result(sid, result="used", set_by="cawo-1234")
        with pytest.raises(cawo_policy.CawoLedgerWriteRefused):
            led.settle_orphan(sid, 0.5, reason="test", set_by="cawo-1234")
    finally:
        led.close()

    # ask_run payout/slip refused for CAWO.
    monkeypatch.setenv("CXO_ROLE", "cawo")
    args = type("Args", (), {"id": "Q-20261231-0000-0000", "out": str(tmp_path / "slip.png"), "json": False})()
    with pytest.raises(ask_run.Refused, match="CFO"):
        ask_run.cmd_slip(args)


def test_mcp_base_only_and_extra_env_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_cxo_mcp_config()
    assert mod.ROLE_SERVERS["cawo"] == mod.BASE_SERVERS
    monkeypatch.setenv("CXO_EXTRA_MCP", "supabase")
    with pytest.raises(cawo_policy.CawoDdlRefused):
        mod._names_for("cawo")
    monkeypatch.setenv("CXO_EXTRA_MCP", "meta-ads-135")
    with pytest.raises(cawo_policy.CawoSpendRefused):
        mod._names_for("cawo")
    monkeypatch.delenv("CXO_EXTRA_MCP", raising=False)
    assert mod._names_for("cawo") == list(mod.BASE_SERVERS)


def test_paseo_clevel_pins_cawo_to_agy_claude(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert paseo_clevel.AGY_CLAUDE["provider"] == "antigravity"
    assert paseo_clevel.AGY_CLAUDE["model"].startswith("claude-")
    assert "cawo" in paseo_clevel.ROLES

    with pytest.raises(paseo_clevel.Refused, match="agy-claude"):
        paseo_clevel.start("cawo", locks_dir=tmp_path, codex=True)

    captured: dict = {}
    monkeypatch.setattr(paseo_clevel.paseo_ph, "config_problem", lambda: None)
    monkeypatch.setattr(paseo_clevel.paseo_ph, "_run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "[]"})())
    monkeypatch.setattr(paseo_clevel, "refusal", lambda *a, **k: None)
    monkeypatch.setattr(paseo_clevel, "own_room", lambda title: "ws-cawo")

    def _fake_launch(sid, **kwargs):
        captured.update(kwargs)
        return "agent-cawo-1"

    monkeypatch.setattr(paseo_clevel.paseo_ph, "launch", _fake_launch)
    out = paseo_clevel.start("cawo", locks_dir=tmp_path)
    assert out["paseo_agent"] == "agent-cawo-1"
    assert captured["provider"] == "antigravity"
    assert captured["model"] == paseo_clevel.AGY_CLAUDE["model"]
    assert captured["effort"] == "medium"


@pytest.mark.parametrize("line", [
    "git -C {wt} push origin ph/x",
    "git -C {wt} commit -m x",
    "git -C {wt} add -A",
    "git worktree add -q -b ph/x worktrees/x origin/main",
    "gh pr create --title x --body y",
    "gh pr edit 1 --title x",
    "gh issue create --title x --body y",
    "touch {wt}/tools/x.py",
    "cp docs/a.md docs/plans/ctodesk-STATUS.md",
    "bash scripts/hub/org-python.sh tools/send_to_cxo.py --from cto cfo hi",
    "bash scripts/hub/org-python.sh tools/send_to_cxo.py --from=cto-c93d9ff5 cfo hi",
    "bash scripts/hub/org-python.sh tools/send_to_cxo.py --spawn cfo hi",
])
def test_cawo_cannot_push_write_code_or_sign_as_another_role(line: str) -> None:
    root = str(agy_permit.ROOT)
    cmd = line.format(wt=f"{root}/worktrees/x")
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, root, "cawo")


def test_cawo_keeps_its_reading_reports_and_letters() -> None:
    root = str(agy_permit.ROOT)
    for cmd in ("git log --oneline -3", "gh pr list",
                "touch docs/plans/cawo-scorecard.md", "touch state/handoff/cawo-1234.md",
                "bash scripts/hub/org-python.sh tools/send_to_cxo.py --from cawo cto hi",
                "bash scripts/hub/org-python.sh tools/send_to_cxo.py cfo hi"):
        assert agy_permit.refusal("run_command", {"CommandLine": cmd}, root, "cawo") is None, cmd
    for path in ("tools/x.py", "docs/plans/ctodesk-STATUS.md", "worktrees/x/a.py"):
        assert agy_permit.refusal("run_command", {"CommandLine": f"touch {path}"}, root, "cawo"), path
