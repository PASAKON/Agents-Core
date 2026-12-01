"""Unit tests for Universal 3-App Takeover (`tools/takeover.py`)."""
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


def test_parse_takeover_request_infers_from_self_title_and_extracts_subtask():
    self_ctx = {"app": "codex", "host": "mac", "session_id": "codex-1", "title": "CTO (Kavin)", "project": "", "lane": ""}

    # 1) Bare /takeover infers CTO from current session title "CTO (Kavin)" and targets the OTHER 2 apps (claude, agy)
    bare = takeover.parse_takeover_request("/takeover ทำต่อเลย", self_ctx)
    assert bare["inferred_from_self"] is True
    assert "cto" in bare["target_tokens"]
    assert bare["preferred_apps"] == ["claude", "agy"]
    assert bare["mode"] == "full"

    # 1b) Unspaced Thai "รับช่วงต่อCTOหน่อย" extracts "cto" cleanly
    unspaced = takeover.parse_takeover_request("/takeover รับช่วงต่อCTOหน่อย", self_ctx)
    assert unspaced["inferred_from_self"] is False
    assert unspaced["target_tokens"] == ["cto"]

    # 2) Sub-task slice + explicit source app
    sliced = takeover.parse_takeover_request(
        "/takeover งานจาก BlackLiquidity บน AGY เฉพาะส่วน CTA motion",
        self_ctx,
    )
    assert sliced["from_app"] == "agy"
    assert sliced["preferred_apps"] == ["agy"]
    assert sliced["mode"] == "subtask"
    assert sliced["subtask_focus"] == "CTA motion"
    assert "cta" in sliced["subtask_keywords"]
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
        # Self session (even with newest timestamp, MUST be excluded!)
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
        # Unrelated PH under CTO lane (must NOT masquerade as C-level CTO at tier 2!)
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
        # Claude CTO session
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
        # Codex CTO session (NEWER than Claude CTO in Scenario 1)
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

    # Scenario 1: Codex CTO (3000) is newer than Claude CTO (2000) -> Codex wins!
    ranked1 = takeover.rank_candidates(sessions, parsed, self_agy)
    assert ranked1[0]["app"] == "codex"
    assert ranked1[0]["short_id"] == "31ea4b02"
    assert ranked1[1]["app"] == "claude"
    assert ranked1[1]["short_id"] == "f69c4825"
    assert all(r["uuid"] != self_agy["session_id"] for r in ranked1)

    # Scenario 2: Claude CTO becomes newer (4000 > 3000) -> Claude wins!
    sessions[2]["last_epoch"] = 4000.0
    ranked2 = takeover.rank_candidates(sessions, parsed, self_agy)
    assert ranked2[0]["app"] == "claude"
    assert ranked2[0]["short_id"] == "f69c4825"
    assert ranked2[1]["app"] == "codex"


def test_fuzzy_typo_matching_and_secret_redaction_in_brief(tmp_path):
    # "Blackliquidty" (missing 'i') matches query "BlackLiquidity" at Tier 2
    cand = {
        "app": "agy",
        "host": "mac",
        "uuid": "1ec08f78-528c-484f-be60-038384d3be35",
        "short_id": "1ec08f78",
        "title": "Blackliquidty",
        "project": "Blackliquidty",
        "role_label": "agy-1ec08f78",
        "cwd": "/Users/gob/MoonieXHQ",
        "last_ts": "2026-12-01T14:10:00Z",
        "last_epoch": 1796134200.0,
        "quota_stopped": False,
        "subtask_turns": [
            {"role": "assistant", "text": "Prepared CTA motion with Bearer secret_token_1234567890abcdef12345", "ts": "2026-12-01T14:05:00Z"}
        ],
        "recent_turns": [
            {"role": "user", "text": "Check " + "sk-proj-" + ("a" * 28), "ts": "2026-12-01T14:09:00Z"}
        ],
    }
    tier, _ = takeover.score_session_match(cand, ["blackliquidity"])
    assert tier == 2

    parsed = {
        "mode": "subtask",
        "user_instruction": "BlackLiquidity เฉพาะส่วน CTA motion",
        "subtask_focus": "CTA motion",
    }
    brief = takeover.format_universal_brief(
        cand,
        self_ctx={"app": "codex", "host": "mac", "session_id": "codex-xyz", "title": "Black Liquidity"},
        parsed=parsed,
        chain=[cand],
    )
    saved = takeover.save_universal_bundle(brief, cand, takeover_dir=tmp_path)
    content = saved.read_text(encoding="utf-8")
    assert "SUBTASK SLICE" in content
    assert "CODEX_THREAD_ID" in content
    assert "sk-proj-" not in content
    assert "secret_token_1234567890abcdef12345" not in content
    assert "[REDACTED]" in content
