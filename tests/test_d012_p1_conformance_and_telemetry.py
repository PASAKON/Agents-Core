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
        {"ts": "2027-01-02T05:01:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": 1, "is_error": True, "error": f"permission denied for {fake_token} user@example.invalid"},
        {"ts": "2027-01-02T05:02:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": 1, "is_error": True, "error": "429 quota resource_exhausted"},
        {"ts": "2027-01-02T05:03:00Z", "model": "gemini-helium", "job_type": "code", "tool_calls": 1, "is_error": True, "error": "context length truncated @cust_999 089-123-4567"},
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
    assert data["skipped_bad_lines"] == 1
    assert fake_token not in raw_out
    assert "user@example.invalid" not in raw_out
    assert "@cust_999" not in raw_out
    assert "089-123-4567" not in raw_out

    by_harness = {r["harness"]: r for r in data["rows"]}
    agy_row = by_harness["agy"]
    assert agy_row["tool_calls"] == 10
    assert agy_row["error_calls"] == 3
    assert agy_row["errors_per_1000_calls"] == 300.0
    assert agy_row["low_sample"] is True
    assert agy_row["sample_note"] == "low_sample_under_30_calls"
    assert agy_row["errors_by_cause_class"] == {"chat_truncation": 1, "permission": 1, "quota": 1}
    assert "model_behavior" not in agy_row["errors_by_cause_class"]

    cl_row = by_harness["claude"]
    assert cl_row["tool_calls"] == 40
    assert cl_row["error_calls"] == 1
    assert cl_row["errors_per_1000_calls"] == 25.0
    assert cl_row["low_sample"] is False
    assert cl_row["sample_note"] is None
    assert cl_row["errors_by_cause_class"] == {"unclassified": 1}
    assert "model_behavior" not in cl_row["errors_by_cause_class"]

    # Refuse writing outside /tmp or /opt/MoonieXHQ/Work/
    assert tel.main(["--out", "/opt/MoonieXHQ/Agents/Core/state/bad_tel.json"]) == 2
