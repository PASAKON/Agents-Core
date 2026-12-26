"""Tests for PR C: position names in lib/session_names.py (CEO 2026-12-25, O-20261225-1441-8411)."""
from __future__ import annotations

from lib import portfolio, session_names
from tools import live_sessions


def test_ph_session_name_uses_position_and_host_emoji():
    assert session_names.ph_session_name("42d94121", "cto", "CtoTools", "contabo") == "🌐 Dev#42d (CTO) - CtoTools"
    assert session_names.ph_session_name("19240a71", "cto", "CtoDesk", "contabo") == "🌐 Support#192 (CTO) - CtoDesk"
    assert session_names.ph_session_name("1ec08f78", "cmo", "BlackLiquidity", "mac") == "💻 Editor#1ec (CMO) - BlackLiquidity"
    assert session_names.ph_session_name("5e00df47", "cmo", "MyPasakon", "mac") == "💻 Editor#5e0 (CMO) - MyPasakon"
    assert session_names.ph_session_name("7cf12345", "cto", "OrgRestructure", "contabo") == "🌐 PH#7cf (CTO) - OrgRestructure"
    assert session_names.ph_session_name("abc12345", "cto", "Other", "winbox") == "🖥️ PH#abc (CTO) - Other"
    assert session_names.ph_session_name("abc12345", "cto", "Other", "contabo", position="Researcher") == "🌐 Researcher#abc (CTO) - Other"


def test_both_old_and_new_forms_parse_without_worker_collision():
    for name, want_id3 in (
        ("🌐 PH#7cf (CTO) - OrgRestructure", "7cf"),
        ("🌐 PH#7cf OrgRestructure", "7cf"),
        ("🌐 Dev#42d (CTO) - CtoTools", "42d"),
        ("💻 Editor#1ec (CMO) - BlackLiquidity", "1ec"),
        ("🌐 Support#192 (CTO) - CtoDesk — inbox", "192"),
        ("🖥️ Ops#abc (CTO) - Infra", "abc"),
    ):
        assert session_names.parse_short(name) == ("project_head", want_id3)
        assert live_sessions.parse_name(name, f"0000-{want_id3}12345") == ("project_head", f"{want_id3}12345")

    # Worker names must NEVER be misclassified as Project Heads
    assert session_names.parse_short("🌐 Dev#49b Org: sparse worktrees") == ("developer", "49b")
    assert session_names.parse_short("🌐 Dev·S#49b Org: sparse worktrees") == ("developer", "49b")
    assert session_names.parse_short("🌐 Ops#123 Infra: restart") == ("devops_engineer", "123")


def test_rule_problem_and_portfolio_accept_position_form():
    assert session_names.rule_problem("🌐 Dev#42d (CTO) - CtoTools", "project_head", "42d94121", "contabo") is None
    assert session_names.rule_problem("🌐 PH#42d (CTO) - CtoTools", "project_head", "42d94121", "contabo") is None
    assert session_names.rule_problem("💻 Editor#1ec (CMO) - BlackLiquidity", "project_head", "1ec08f78", "mac") is None
    assert session_names.rule_problem("🌐 Dev#999 (CTO) - CtoTools", "project_head", "42d94121", "contabo") is not None

    assert portfolio._ph_name_lane("🌐 Dev#42d (CTO) - CtoTools") == ("CtoTools", "cto")
    assert portfolio._ph_name_lane("💻 Editor#1ec (CMO) - BlackLiquidity") == ("BlackLiquidity", "cmo")
    assert portfolio._ph_name_lane("🌐 PH#7cf (CTO) - OrgRestructure") == ("OrgRestructure", "cto")
