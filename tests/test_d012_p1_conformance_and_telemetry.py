"""B4 Golden Conformance & Telemetry tests for D012 P1 (Q-20270102-1022-7b80)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import context_contract_v1 as cc  # noqa: E402
from lib import org_identity  # noqa: E402
from tools import cawo_harness_telemetry as tel  # noqa: E402


def _golden_envelope(role: str, *, optional_extensions: dict | None = None, lessons: str = "Lesson A\nLesson B") -> dict:
    return cc.build_context_envelope_v1(
        role=role,
        session_id="abcd1234",
        checkpoint_ref={
            "checkpoint_id": "ckpt-001",
            "from_harness": "claude",
            "head_sha": "1f19f72b0",
            "pending_run_cards": ["RUN-0001-aa11"],
            "completed_card_ids_do_not_replay": ["RUN-0000-zz00"],
        },
        memory_knowledge_refs=["mem:org-core", "wiki:org/IRON-RULES.md"],
        task_approval_state={
            "task_id": "task-212",
            "state": "approved_p1",
            "pending_approvals": [],
        },
        tool_permission_contract={
            "harness_mode": "by_rule",
            "allowed_tools_or_cli_replacements": ["read_file", "box.sh"],
            "box_rule": "scripts_in_box_only",
        },
        lifecycle_contract={
            "compaction_survivors": ["role_identity_card_v2", "lessons_top20"],
            "wake_delivery_rules": ["drain_mailbox_once"],
        },
        lessons_top20=lessons,
        optional_extensions=optional_extensions,
    )


def test_deterministic_envelope_and_sha256_for_all_six_c_levels() -> None:
    schema = json.loads((ROOT / "schemas" / "context_envelope_v1.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["envelope_version"]["const"] == "1.0"
    assert set(schema["required"]) == set(cc.REQUIRED_ENVELOPE_FIELDS)

    for role in ("cto", "coo", "cmo", "cgo", "cfo", "cawo"):
        e1 = _golden_envelope(role)
        e2 = _golden_envelope(role)
        assert cc.canonical_json(e1) == cc.canonical_json(e2), role
        assert cc.envelope_sha256(e1) == cc.envelope_sha256(e2), role
        assert e1["role_identity"]["card_text"] == org_identity.format_identity_card(role, "abcd1234")
        assert len(e1["lessons_top20"]) <= cc.LESSONS_MAX_CHARS


def test_golden_envelope_passes_all_three_harness_mock_adapters() -> None:
    adapters = (cc.ClaudeMockAdapter(), cc.CodexMockAdapter(), cc.AgyAcpMockAdapter())
    assert adapters[0].compact_reinjects_hook is True
    assert adapters[1].project_doc_max_bytes == 32768
    assert adapters[2].user_rules_cap_bytes == 16500

    env = _golden_envelope("cto")
    for adapter in adapters:
        rendered = adapter.render(env)
        payload = rendered["payload"]
        assert rendered["byte_length"] <= adapter.max_bytes
        assert payload["role_identity"]["persona"] == "Kavin"
        assert payload["role_identity"]["reports_to"] == "ceo"
        assert payload["checkpoint_ref"]["completed_card_ids_do_not_replay"] == ["RUN-0000-zz00"]
        assert "[Role Identity v2] key=cto" in payload["role_identity"]["card_text"]
        assert rendered["unsupported_fields"] == []


def test_optional_unsupported_marked_and_required_or_size_fails_closed() -> None:
    env = _golden_envelope("cto", optional_extensions={"claude_mcp_servers": ["org"], "exotic_flag": True})
    res_claude = cc.ClaudeMockAdapter().render(env)
    assert res_claude["payload"]["carried_optional"] == {"claude_mcp_servers": ["org"]}
    assert res_claude["unsupported_fields"] == ["unsupported_here:exotic_flag"]

    res_agy = cc.AgyAcpMockAdapter().render(env)
    assert res_agy["unsupported_fields"] == ["unsupported_here:claude_mcp_servers", "unsupported_here:exotic_flag"]

    # Missing required field -> fail closed with missing_required_field
    missing = _golden_envelope("cto")
    del missing["checkpoint_ref"]
    with pytest.raises(cc.ContextContractFailClosedError) as exc_missing:
        cc.ClaudeMockAdapter().render(missing)
    assert exc_missing.value.reason_code == "missing_required_field"

    # Oversized payload (> max_bytes) -> fail closed with carrier_size_exceeded
    huge = _golden_envelope("cto", optional_extensions={"agy_cli_replacements": "x" * 17000})
    with pytest.raises(cc.ContextContractFailClosedError) as exc_size:
        cc.AgyAcpMockAdapter().render(huge)
    assert exc_size.value.reason_code == "carrier_size_exceeded"

    # ExternalWebSurfaceMockAdapter requires explicit_brief_mode and refuses hook/ACP modes
    web = cc.ExternalWebSurfaceMockAdapter()
    assert web.supports_hooks is False
    with pytest.raises(cc.ContextContractFailClosedError) as exc_web:
        web.render(_golden_envelope("cto"), explicit_brief_mode=False)
    assert exc_web.value.reason_code == "unsupported_required_capability"

    acp_env = _golden_envelope("cto")
    acp_env["tool_permission_contract"]["harness_mode"] = "acp_live"
    with pytest.raises(cc.ContextContractFailClosedError) as exc_cap:
        web.render(acp_env, explicit_brief_mode=True)
    assert exc_cap.value.reason_code == "unsupported_required_capability"

    ok_web = web.render(_golden_envelope("cto"), explicit_brief_mode=True)
    assert ok_web["harness"] == "external_web"


def test_provenance_record_contains_zero_prompt_prose() -> None:
    secret_prose = "UNIQUE_SENTINEL_LESSON_TEXT_DO_NOT_LEAK"
    env = _golden_envelope("cmo", lessons=secret_prose)
    rendered = cc.ClaudeMockAdapter().render(env)
    prov = cc.build_provenance_record(rendered, model="claude-opus-4")

    assert set(prov.keys()) == {
        "envelope_version",
        "adapter_version",
        "harness",
        "model",
        "byte_length",
        "sha256",
        "field_names_included",
    }
    assert prov["byte_length"] == rendered["byte_length"]
    assert prov["sha256"] == rendered["sha256"]
    assert secret_prose not in json.dumps(prov, ensure_ascii=False)
    assert "Role Identity v2" not in json.dumps(prov, ensure_ascii=False)


def test_telemetry_normalizes_rates_flags_low_sample_classifies_and_strips_pii(tmp_path: Path) -> None:
    agy_dir = tmp_path / "agy"
    claude_dir = tmp_path / "claude"
    agy_dir.mkdir()
    claude_dir.mkdir()

    fake_token = "sk" + "-proj-supersecret123456"
    # 10 calls, 3 errors (permission, quota, chat_truncation) -> 300.0 per 1000, low_sample=True
    agy_rows = [
        {"ts": "2027-01-02T05:00:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": ["read_file"] * 7},
        {"ts": "2027-01-02T05:01:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": 1, "status": "ERROR", "error": f"permission denied for {fake_token} user@example.invalid"},
        {"ts": "2027-01-02T05:02:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": 1, "status": "ERROR", "error": "429 quota resource_exhausted"},
        {"ts": "2027-01-02T05:03:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": 1, "status": "ERROR", "error": "context length truncated @cust_999 089-123-4567"},
        {"ts": "2027-01-01T05:00:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": 50},  # filtered out by --date
    ]
    (agy_dir / "transcript_full.jsonl").write_text(
        "\n".join(json.dumps(r) for r in agy_rows) + "\n{bad json line\n",
        encoding="utf-8",
    )

    # 40 calls, 1 unclassified error -> 25.0 per 1000, low_sample=False, NOT blamed on model_behavior
    claude_rows = [
        {"ts": "2027-01-02T06:00:00Z", "model": "claude-opus", "job_type": "review", "tool_calls": 40, "error_calls": 1, "error": "mysterious upstream glitch"},
    ]
    (claude_dir / "session.jsonl").write_text("\n".join(json.dumps(r) for r in claude_rows) + "\n", encoding="utf-8")

    out_file = tmp_path / "telemetry_out.json"
    rc = tel.main([
        "--agy-dir", str(agy_dir),
        "--claude-dir", str(claude_dir),
        "--date", "2027-01-02",
        "--out", str(out_file),
    ])
    assert rc == 0
    raw_out = out_file.read_text(encoding="utf-8")
    data = json.loads(raw_out)
    assert data["date_timezone"] == "UTC"
    assert data["skipped_bad_lines"] == 1
    assert "error_counting_rules" in data
    assert fake_token not in raw_out
    assert "user@example.invalid" not in raw_out
    assert "@cust_999" not in raw_out
    assert "089-123-4567" not in raw_out

    by_harness = {r["harness"]: r for r in data["rows"]}
    agy_row = by_harness["agy"]
    assert agy_row["tool_calls"] == 10
    assert agy_row["error_calls"] == 3
    assert agy_row["errors_per_1000_calls"] == 300.0
    assert agy_row["rate_reason"] == "measured"
    assert agy_row["low_sample"] is True
    assert agy_row["sample_note"] == "low_sample_under_30_calls"
    assert agy_row["errors_by_cause_class"] == {"chat_truncation": 1, "permission": 1, "quota": 1}
    assert agy_row["other_error_signals"] == 0
    assert "model_behavior" not in agy_row["errors_by_cause_class"]

    cl_row = by_harness["claude"]
    assert cl_row["tool_calls"] == 40
    assert cl_row["error_calls"] == 1
    assert cl_row["errors_per_1000_calls"] == 25.0
    assert cl_row["rate_reason"] == "measured"
    assert cl_row["low_sample"] is False
    assert cl_row["sample_note"] is None
    assert cl_row["errors_by_cause_class"] == {"unclassified": 1}
    assert "model_behavior" not in cl_row["errors_by_cause_class"]

    # Refuse writing outside /tmp or /opt/MoonieXHQ/Work/
    assert tel.main(["--out", "/opt/MoonieXHQ/Agents/Core/state/bad_tel.json"]) == 2


def test_agy_multifile_canonical_dedup_no_error_call_inflation_and_not_measured(tmp_path: Path) -> None:
    logs_dir = tmp_path / "conv1" / ".system_generated" / "logs"
    chunks_dir = logs_dir / "chunks" / "transcript_full"
    chunks_dir.mkdir(parents=True)

    # 87 tool calls across PLANNER_RESPONSE steps (model present), 3 ERROR GENERIC steps (no model),
    # 2 non-ERROR refusal/non-zero signals (tracked separately in other_error_signals),
    # plus 1 previous-day UTC step that flips to 2027-01-02 in Asia/Bangkok.
    lines = [
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2027-01-02T01:00:00Z",
            "model": "gemini-helium-xhigh",
            "tool_calls": [{"name": "read_file", "args": {"Path": "/x"}}] * 50,
        },
        {
            "step_index": 2,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2027-01-02T02:00:00Z",
            "model": "gemini-helium-xhigh",
            "tool_calls": [{"name": "grep", "args": {}}] * 37,
        },
        {
            "step_index": 3,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "ERROR",
            "created_at": "2027-01-02T02:01:00Z",
            "error": "permission denied SECRET_PROSE_SHOULD_NOT_APPEAR",
            "content": "PROMPT_LEAK_GUARD",
        },
        {
            "step_index": 4,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "ERROR",
            "created_at": "2027-01-02T02:02:00Z",
            "error": "429 quota exceeded",
        },
        {
            "step_index": 5,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "ERROR",
            "created_at": "2027-01-02T02:03:00Z",
            "error": "transient failure",
        },
        {
            "step_index": 6,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2027-01-02T02:04:00Z",
            "content": "REFUSED: command outside allow-list",
        },
        {
            "step_index": 7,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2027-01-02T02:05:00Z",
            "exit_code": 2,
            "content": "Showing lines 1-2",
        },
        {
            "step_index": 8,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2027-01-02T02:06:00Z",
            "exit_code": 0,
            "content": "Showing lines 1-20 permission denied text inside source file",
        },
        {
            "step_index": 9,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2027-01-01T20:00:00Z",
            "model": "gemini-helium-xhigh",
            "tool_calls": [{"name": "read_file", "args": {}}] * 5,
        },
    ]
    payload = "\n".join(json.dumps(r) for r in lines) + "\n"
    (logs_dir / "transcript_full.jsonl").write_text(payload, encoding="utf-8")
    # Duplicate summary and chunk copies that MUST be ignored.
    (logs_dir / "transcript.jsonl").write_text(payload, encoding="utf-8")
    (chunks_dir / "00000000.jsonl").write_text(payload, encoding="utf-8")

    # Symlink duplicate must also be ignored.
    sym_dir = tmp_path / "conv_sym"
    sym_dir.symlink_to(tmp_path / "conv1")

    report_utc = tel.collect_telemetry(agy_dir=tmp_path, date_filter="2027-01-02", tz_name="UTC")
    raw_utc = json.dumps(report_utc, ensure_ascii=False)
    assert "SECRET_PROSE_SHOULD_NOT_APPEAR" not in raw_utc
    assert "PROMPT_LEAK_GUARD" not in raw_utc
    assert report_utc["date_timezone"] == "UTC"
    assert report_utc["files_read"] == 1

    by_model = {r["model"]: r for r in report_utc["rows"]}
    assert set(by_model.keys()) == {"gemini-helium-xhigh", "unknown"}

    main_row = by_model["gemini-helium-xhigh"]
    assert main_row["tool_calls"] == 87
    assert main_row["error_calls"] == 0
    assert main_row["errors_per_1000_calls"] is None
    assert main_row["rate_reason"] == "not_measured"
    assert main_row["low_sample"] is False

    unk_row = by_model["unknown"]
    assert unk_row["tool_calls"] == 0
    assert unk_row["error_calls"] == 3
    assert unk_row["errors_per_1000_calls"] is None
    assert unk_row["rate_reason"] == "not_measured"
    assert unk_row["errors_by_cause_class"] == {"permission": 1, "quota": 1, "unclassified": 1}
    assert unk_row["other_error_signals"] == 2
    assert unk_row["other_errors_by_cause_class"] == {"permission": 1, "unclassified": 1}

    assert len(report_utc["harness_summaries"]) == 1
    hs = report_utc["harness_summaries"][0]
    assert hs["harness"] == "agy"
    assert hs["tool_calls"] == 87
    assert hs["error_calls"] == 3
    assert hs["errors_per_1000_calls"] == 34.48
    assert hs["rate_reason"] == "measured"
    assert hs["other_error_signals"] == 2
    assert hs["models_seen"] == ["gemini-helium-xhigh", "unknown"]

    # Confirm --tz Asia/Bangkok includes 2027-01-01T20:00:00Z (= 2027-01-02 03:00 +07:00)
    report_bkk = tel.collect_telemetry(agy_dir=tmp_path, date_filter="2027-01-02", tz_name="Asia/Bangkok")
    assert report_bkk["date_timezone"] == "Asia/Bangkok"
    assert report_bkk["harness_summaries"][0]["tool_calls"] == 92


def test_claude_real_shape_jsonl_counts_tool_use_and_tool_result_errors(tmp_path: Path) -> None:
    proj = tmp_path / "claude" / "proj-a"
    sub = proj / "subagents"
    sub.mkdir(parents=True)

    rows = [
        {
            "type": "assistant",
            "timestamp": "2027-01-02T09:00:00Z",
            "message": {
                "model": "claude-opus-4-20260101",
                "content": [
                    {"type": "text", "text": "CLAUDE_PROSE_NEVER_EMIT"},
                    {"type": "tool_use", "id": "tu_1", "name": "Read", "input": {}},
                    {"type": "tool_use", "id": "tu_2", "name": "Bash", "input": {}},
                ],
            },
        },
        {
            "type": "user",
            "timestamp": "2027-01-02T09:00:05Z",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_2",
                        "is_error": True,
                        "content": "permission denied for CLAUDE_USER_SECRET_EMAIL user@secret.invalid",
                    },
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "is_error": False,
                        "content": "ok",
                    },
                ],
            },
        },
    ]
    payload = "\n".join(json.dumps(r) for r in rows) + "\n"
    (proj / "session-1.jsonl").write_text(payload, encoding="utf-8")
    (sub / "agent-dup.jsonl").write_text(payload, encoding="utf-8")

    rep = tel.collect_telemetry(claude_dir=tmp_path / "claude", date_filter="2027-01-02")
    raw = json.dumps(rep, ensure_ascii=False)
    assert "CLAUDE_PROSE_NEVER_EMIT" not in raw
    assert "CLAUDE_USER_SECRET_EMAIL" not in raw
    assert "user@secret.invalid" not in raw
    assert rep["files_read"] == 1

    by_model = {r["model"]: r for r in rep["rows"]}
    assert by_model["claude-opus-4-20260101"]["tool_calls"] == 2
    assert by_model["claude-opus-4-20260101"]["error_calls"] == 0
    assert by_model["claude-opus-4-20260101"]["errors_per_1000_calls"] is None
    assert by_model["claude-opus-4-20260101"]["rate_reason"] == "not_measured"

    assert by_model["unknown"]["tool_calls"] == 0
    assert by_model["unknown"]["error_calls"] == 1
    assert by_model["unknown"]["errors_per_1000_calls"] is None
    assert by_model["unknown"]["rate_reason"] == "not_measured"
    assert by_model["unknown"]["errors_by_cause_class"] == {"permission": 1}

    hs = rep["harness_summaries"][0]
    assert hs["tool_calls"] == 2
    assert hs["error_calls"] == 1
    assert hs["errors_per_1000_calls"] == 500.0
    assert hs["rate_reason"] == "measured"


def test_codex_real_shape_jsonl_counts_calls_and_failures_without_inflation(tmp_path: Path) -> None:
    sess = tmp_path / "codex" / "2027" / "01" / "02"
    chunks = sess / "chunks"
    chunks.mkdir(parents=True)

    rows = [
        {
            "type": "response_item",
            "timestamp": "2027-01-02T10:00:00Z",
            "payload": {"type": "function_call", "model": "gpt-5-codex", "name": "shell"},
        },
        {
            "type": "item.completed",
            "timestamp": "2027-01-02T10:00:05Z",
            "model": "gpt-5-codex",
            "item": {"type": "command_execution", "status": "completed", "exit_code": 0},
        },
        {
            "type": "item.completed",
            "timestamp": "2027-01-02T10:00:10Z",
            "item": {"type": "command_execution", "status": "failed", "exit_code": 1, "error": "CODEX_SECRET_CMD denied"},
        },
        {
            "type": "turn.failed",
            "timestamp": "2027-01-02T10:00:15Z",
            "error": {"message": "429 rate_limit reached CODEX_TOKEN_PROSE"},
        },
    ]
    payload = "\n".join(json.dumps(r) for r in rows) + "\n"
    (sess / "rollout-001.jsonl").write_text(payload, encoding="utf-8")
    (chunks / "chunk_00.jsonl").write_text(payload, encoding="utf-8")

    rep = tel.collect_telemetry(codex_dir=tmp_path / "codex", date_filter="2027-01-02")
    raw = json.dumps(rep, ensure_ascii=False)
    assert "CODEX_SECRET_CMD" not in raw
    assert "CODEX_TOKEN_PROSE" not in raw
    assert rep["files_read"] == 1

    by_model = {r["model"]: r for r in rep["rows"]}
    assert by_model["gpt-5-codex"]["tool_calls"] == 2
    assert by_model["gpt-5-codex"]["error_calls"] == 0
    assert by_model["gpt-5-codex"]["errors_per_1000_calls"] is None
    assert by_model["gpt-5-codex"]["rate_reason"] == "not_measured"

    # item.completed command_execution failed counts 1 call + 1 error; turn.failed adds 0 calls + 1 error!
    assert by_model["unknown"]["tool_calls"] == 1
    assert by_model["unknown"]["error_calls"] == 2
    assert by_model["unknown"]["errors_per_1000_calls"] == 2000.0
    assert by_model["unknown"]["rate_reason"] == "measured"
    assert by_model["unknown"]["errors_by_cause_class"] == {"permission": 1, "quota": 1}

    hs = rep["harness_summaries"][0]
    assert hs["tool_calls"] == 3
    assert hs["error_calls"] == 2
    assert hs["errors_per_1000_calls"] == 666.67
    assert hs["rate_reason"] == "measured"
