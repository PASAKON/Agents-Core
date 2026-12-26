"""Unit tests for Universal 3-App Takeover & Safety Hardenings (`tools/takeover.py`)."""
from __future__ import annotations

from tools import takeover


def test_detect_self_context_identifies_all_three_apps():
    codex_ctx = takeover.detect_self_context(
        env={"CODEX_THREAD_ID": "01a226c6-3b27-7621-bf53-bb2c31ea4b02", "ORG_HOST": "mac", "PYTEST_CURRENT_TEST": "1"},
        cwd="/Users/gob/MoonieXHQ",
    )
    assert codex_ctx["app"] == "codex"
    assert codex_ctx["host"] == "mac"
    assert codex_ctx["session_id"] == "01a226c6-3b27-7621-bf53-bb2c31ea4b02"

    agy_ctx = takeover.detect_self_context(
        env={"ANTIGRAVITY_CONVERSATION_ID": "0ac2294e-63a9-466e-a6e0-bb1d3cc28aae", "ORG_HOST": "mac", "PYTEST_CURRENT_TEST": "1"},
        cwd="/Users/gob/MoonieXHQ",
    )
    assert agy_ctx["app"] == "agy"
    assert agy_ctx["session_id"] == "0ac2294e-63a9-466e-a6e0-bb1d3cc28aae"

    claude_ctx = takeover.detect_self_context(
        env={"CLAUDECODE": "1", "CLAUDE_SESSION_ID": "d405e3e2-5e46-406d-b9ae-a6f2f69c4825", "CXO_SESSION_ID": "cto-fresh", "ORG_HOST": "contabo"},
        cwd="/opt/MoonieXHQ/Agents/Core",
    )
    assert claude_ctx["app"] == "claude"
    assert claude_ctx["host"] == "contabo"
    assert claude_ctx["session_id"] == "d405e3e2-5e46-406d-b9ae-a6f2f69c4825"


def test_parse_takeover_request_handles_codex_prefixes_synonyms_and_untitled_guard():
    named_ctx = {"app": "codex", "host": "mac", "session_id": "codex-1", "title": "CTO (Kavin)", "project": "", "lane": ""}

    # 1) Bare /takeover or $takeover infers CTO from current session title "CTO (Kavin)"
    bare = takeover.parse_takeover_request("$takeover ทำต่อเลย", named_ctx)
    assert bare["inferred_from_self"] is True
    assert bare["ambiguous_empty_target"] is False
    assert "cto" in bare["target_tokens"]
    assert bare["preferred_apps"] == ["claude", "agy"]

    # 2) Brand-new untitled tab + bare `/prompts:takeover` refuses blind hijack!
    untitled_ctx = {"app": "codex", "host": "mac", "session_id": "codex-new", "title": "New Chat", "project": "", "lane": ""}
    untitled = takeover.parse_takeover_request("/prompts:takeover", untitled_ctx)
    assert untitled["ambiguous_empty_target"] is True
    assert untitled["target_tokens"] == []

    # 3) Unspaced Thai "รับช่วงต่อCTOหน่อย" extracts "cto" cleanly
    unspaced = takeover.parse_takeover_request("/takeover รับช่วงต่อCTOหน่อย", untitled_ctx)
    assert unspaced["ambiguous_empty_target"] is False
    assert unspaced["target_tokens"] == ["cto"]

    # 4) Sub-task slice in Thai expands bilingual English technical synonyms (`อัดหน้าจอ` -> `screencast`, `capture`)
    sliced = takeover.parse_takeover_request(
        "$takeover งานจาก BlackLiquidity บน AGY เฉพาะส่วนอัดหน้าจอ",
        named_ctx,
    )
    assert sliced["from_app"] == "agy"
    assert sliced["mode"] == "subtask"
    assert "screencast" in sliced["subtask_keywords"]
    assert "capture" in sliced["subtask_keywords"]
    assert "blackliquidity" in sliced["target_tokens"]


def test_rank_candidates_picks_most_recent_across_claude_and_codex_and_excludes_self():
    self_agy = {
        "app": "agy",
        "host": "mac",
        "session_id": "0ac2294e-63a9-466e-a6e0-bb1d3cc28aae",
        "title": "CTO (Kavin)",
        "project": "",
        "lane": "",
    }
    parsed = takeover.parse_takeover_request("Takeover CTO หน่อย", self_agy)

    sessions = [
        {
            "app": "agy",
            "host": "mac",
            "uuid": "0ac2294e-63a9-466e-a6e0-bb1d3cc28aae",
            "short_id": "0ac2294e",
            "title": "CTO (Kavin)",
            "project": "CTO (Kavin)",
            "role_label": "cto-agy-0ac2294e",
            "last_epoch": 9999.0,
            "last_ts": "2026-12-01T15:00:00Z",
        },
        {
            "app": "claude",
            "host": "winbox",
            "uuid": "11111111-2222-3333-4444-5555164a50c1",
            "short_id": "164a50c1",
            "title": "🖥️ PH#164 (CTO) - CookieRun",
            "project": "CookieRun",
            "role_label": "project_head-164a50c1",
            "owner": "cto-fresh",
            "last_epoch": 5000.0,
            "last_ts": "2026-12-01T14:30:00Z",
        },
        {
            "app": "claude",
            "host": "contabo",
            "uuid": "d405e3e2-5e46-406d-b9ae-a6f2f69c4825",
            "short_id": "f69c4825",
            "title": "🌐 CTO (👨 💻: Kavin)",
            "project": "CTO Main",
            "role_label": "cto-fresh",
            "last_epoch": 2000.0,
            "last_ts": "2026-11-30T10:00:00Z",
        },
        {
            "app": "codex",
            "host": "mac",
            "uuid": "01a226c6-3b27-7621-bf53-bb2c31ea4b02",
            "short_id": "31ea4b02",
            "title": "CTO (Kavin)",
            "project": "CTO (Kavin)",
            "role_label": "codex-31ea4b02",
            "last_epoch": 3000.0,
            "last_ts": "2026-11-30T18:00:00Z",
        },
    ]

    ranked1 = takeover.rank_candidates(sessions, parsed, self_agy)
    assert ranked1[0]["app"] == "codex"
    assert ranked1[0]["short_id"] == "31ea4b02"
    assert ranked1[1]["app"] == "claude"
    assert ranked1[1]["short_id"] == "f69c4825"
    assert all(r["uuid"] != self_agy["session_id"] for r in ranked1)

    sessions[2]["last_epoch"] = 4000.0
    ranked2 = takeover.rank_candidates(sessions, parsed, self_agy)
    assert ranked2[0]["app"] == "claude"
    assert ranked2[0]["short_id"] == "f69c4825"


def test_split_brain_claim_detector_flags_different_app_within_window(tmp_path):
    claims_file = tmp_path / "active-claims.json"
    src_info = {
        "app": "claude",
        "host": "contabo",
        "uuid": "d405e3e2-5e46-406d-b9ae-a6f2f69c4825",
        "title": "CTO Main",
    }
    # 1st claim by Codex -> no conflict
    c1 = takeover.record_and_check_takeover_claim(
        src_info,
        {"app": "codex", "host": "mac", "session_id": "codex-1", "title": "CTO (Kavin)"},
        {"mode": "full"},
        claims_file=claims_file,
        now_epoch=10000.0,
    )
    assert c1 is None

    # Re-run by SAME Codex session 60s later -> no conflict
    c_same = takeover.record_and_check_takeover_claim(
        src_info,
        {"app": "codex", "host": "mac", "session_id": "codex-1", "title": "CTO (Kavin)"},
        {"mode": "full"},
        claims_file=claims_file,
        now_epoch=10060.0,
    )
    assert c_same is None

    # Concurrent full takeover by AGY 5 minutes later -> SPLIT-BRAIN WARNING!
    c_conflict = takeover.record_and_check_takeover_claim(
        src_info,
        {"app": "agy", "host": "mac", "session_id": "agy-2", "title": "CTO AGY"},
        {"mode": "full"},
        claims_file=claims_file,
        now_epoch=10300.0,
    )
    assert c_conflict is not None
    assert c_conflict["previous_app"] == "codex"
    assert c_conflict["age_seconds"] == 240


def test_brief_renders_all_hardened_guards_and_redacts_secrets(tmp_path):
    cand = {
        "app": "agy",
        "host": "mac",
        "uuid": "1ec08f78-528c-484f-be60-038384d3be35",
        "short_id": "1ec08f78",
        "title": "Blackliquidty",
        "project": "Blackliquidty",
        "role_label": "agy-1ec08f78",
        "cwd": "/Users/gob/MoonieXHQ/Agents/Core",
        "last_ts": "2026-12-01T14:10:00Z",
        "last_epoch": 1796134200.0,
        "quota_stopped": False,
        "git_state": {
            "branch_line": "## main...origin/main",
            "modified_count": 5,
            "own_dirty_count": 1,
            "foreign_dirty_count": 4,
            "is_shared_checkout": True,
            "shared_dirty_risk": True,
            "status_sample": [" M tools/other_project.py"],
            "recent_commits": ["f243d4b8 feat(takeover): universal"],
        },
        "unread_inbox": [
            {"box": "project_head-1ec08f78", "name": "msg1.json", "mtime": "2026-12-01T14:08:00Z", "preview": "Worker task-1234 finished"}
        ],
        "referenced_media": ["/Users/gob/MoonieXHQ/Assets/ref_cover.png"],
        "subtask_turns": [
            {"role": "assistant", "text": "Prepared CTA motion with Bearer secret_token_1234567890abcdef12345", "ts": "2026-12-01T14:05:00Z"}
        ],
        "recent_turns": [
            {"role": "user", "text": "Check " + "sk-proj-" + ("a" * 28), "ts": "2026-12-01T14:09:00Z"}
        ],
    }
    runner_up = {
        "app": "codex",
        "host": "mac",
        "title": "Black Liquidity",
        "last_ts": "2026-11-30T10:24:14Z",
        "recent_turns": [{"role": "assistant", "text": "Saved MP4 master on Drive", "ts": "2026-11-30T10:24:14Z"}],
    }
    live_cards = [
        {"id": "RUN-20261201-1409-64ab", "status": "pending", "requester_session": "project_head-1ec08f78", "summary": "Deploy BL queue", "expires_at": "2026-12-01T22:09:00Z"}
    ]
    split_warn = {
        "previous_app": "claude",
        "previous_host": "contabo",
        "previous_session": "ph-1ec",
        "previous_title": "BL Claude",
        "claimed_at": "2026-12-01T14:00:00Z",
        "age_seconds": 600,
    }
    brief = takeover.format_universal_brief(
        cand,
        self_ctx={"app": "codex", "host": "mac", "session_id": "codex-xyz", "title": "Black Liquidity"},
        parsed={"mode": "subtask", "user_instruction": "BlackLiquidity เฉพาะส่วน CTA", "subtask_focus": "CTA", "subtask_keywords": ["cta"]},
        chain=[cand],
        runner_up_detail=runner_up,
        live_pending_cards=live_cards,
        split_brain_warning=split_warn,
        offline_hosts={"winbox": "Connection timed out"},
    )
    saved = takeover.save_universal_bundle(brief, cand, takeover_dir=tmp_path)
    content = saved.read_text(encoding="utf-8")

    assert "UNREACHABLE HOSTS DURING SCAN" in content
    assert "SPLIT-BRAIN WARNING" in content
    assert "Live Pending / Running Cards on `/run`" in content
    assert "RUN-20261201-1409-64ab" in content
    assert "Unread Letters Waiting in Source Mailbox" in content
    assert "Secondary Recent Session Across Apps" in content
    assert "Saved MP4 master on Drive" in content
    assert "SHARED CHECKOUT SAFETY GUARD" in content
    assert "Referenced Media & Visual Assets" in content
    assert "/Users/gob/MoonieXHQ/Assets/ref_cover.png" in content
    assert "sk-proj-" not in content
    assert "[REDACTED]" in content
