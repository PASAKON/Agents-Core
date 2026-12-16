"""Unit tests for tools/bl_dm (synthetic data only, zero live network calls)."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest
import yaml

from tools.bl_dm import cli
from tools.bl_dm.intent import detect_broker, load_config, match_intent, normalize_text, strip_thai_marks
from tools.bl_dm.ledger import (
    DMLedger,
    FUNNEL_STAGES,
    REPO_ROOT,
    format_utc_iso,
    load_private_vars,
    render_script,
    validate_state_dir,
)
from tools.bl_dm.sendpulse import (
    LiveGateBlocked,
    SendPulseClient,
    SendPulseError,
    check_live_gate,
)
from tools.bl_dm.webhook import handle_webhook_payload


@pytest.fixture(scope="module")
def bl_config() -> dict[str, Any]:
    return load_config()


def _create_synthetic_comment_ledger(db_path: Path) -> Path:
    """Create a synthetic bl_comment_reply SQLite ledger for testing offense mode."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE comments (
            comment_id TEXT PRIMARY KEY,
            user_handle TEXT NOT NULL,
            comment_text TEXT NOT NULL,
            intent TEXT,
            sendpulse_contact_id TEXT,
            replied_at TEXT
        )
        """
    )
    rows = [
        ("cmt_synth_001", "@synth_user_01", "สนใจรีเบทครับ ใช้ exness", None, "sp_contact_01", "2026-12-16T10:00:00Z"),
        ("cmt_synth_002", "synth_user_02", "อยากเปิดพอตกับ xm", "open_account", None, "2026-12-16T10:05:00Z"),
        ("cmt_synth_003", "synth_user_03", "ขอเข้ากลุ่มซิกแนวหน่อย", None, None, "2026-12-16T10:10:00Z"),
        ("cmt_synth_004", "synth_user_04", "คลิปสนุกมากครับ ขอบคุณ", None, None, "2026-12-16T10:15:00Z"),
    ]
    conn.executemany(
        "INSERT INTO comments VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()
    return db_path


# ── 1. Intent matching tests (exact, synonyms, typos, Thai tone/vowel marks) ──


def test_intent_exact_and_synonym_matches(bl_config: dict[str, Any]) -> None:
    m1 = match_intent("อยากได้รีเบตครับ", bl_config)
    assert m1.intent == "rebate"
    assert m1.score >= 0.95

    m2 = match_intent("ขอเงินคืนค่าสเปรดหน่อย", bl_config)
    assert m2.intent == "rebate"
    assert m2.score >= 0.78

    m3 = match_intent("อยากสมัครโบรกเริ่มต้นเทรด", bl_config)
    assert m3.intent == "open_account"

    m4 = match_intent("ขอเข้าห้องซิกครับ", bl_config)
    assert m4.intent == "signal_vip"

    m5 = match_intent("สนใจขอรายละเอียดหน่อยครับ", bl_config)
    assert m5.intent == "other"


def test_intent_thai_tone_vowel_and_typo_tolerance(bl_config: dict[str, Any]) -> None:
    # Thai vowel/tone-mark variants
    assert strip_thai_marks("รีเบต") == strip_thai_marks("ริเบต")
    m_tone = match_intent("ขอริเบตหน่อยครับ", bl_config)
    assert m_tone.intent == "rebate"
    assert m_tone.score >= 0.90

    # Common Thai misspellings in unspaced text
    m_typo_th = match_intent("อยากเปิดพอตครับ", bl_config)
    assert m_typo_th.intent == "open_account"

    m_sig_typo = match_intent("สนใจซิกแนวครับ", bl_config)
    assert m_sig_typo.intent == "signal_vip"

    # English fuzzy typo not verbatim in list
    m_typo_en = match_intent("how to get rebbate?", bl_config)
    assert m_typo_en.intent == "rebate"
    assert m_typo_en.score >= 0.78


def test_intent_below_threshold_returns_none(bl_config: dict[str, Any]) -> None:
    m_unrelated = match_intent("วันนี้อากาศดีมากครับ กินข้าวหรือยัง", bl_config)
    assert m_unrelated.intent == "none"
    assert not m_unrelated.matched

    m_empty = match_intent("   ", bl_config)
    assert m_empty.intent == "none"
    assert m_empty.score == 0.0


def test_broker_detection_and_short_ascii_boundaries(bl_config: dict[str, Any]) -> None:
    assert detect_broker("ใช้ exness อยู่ครับ", bl_config) == "exness"
    assert detect_broker("เทรดกับเอ็กเนส", bl_config) == "exness"
    assert detect_broker("เปิดบัญชี xm ครับ", bl_config) == "xm"
    # Short ASCII "xm" must not falsely match inside unrelated English words
    assert detect_broker("merry xmas everyone", bl_config) is None
    assert normalize_text("  EXNESS!! \u200b ") == "exness"


# ── 2. Ledger, funnel stages, idempotency, and private.yaml placeholders ──────


def test_ledger_refuses_repo_state_dir() -> None:
    with pytest.raises(ValueError, match="inside the repository"):
        validate_state_dir(REPO_ROOT / "state" / "bl-dm")


def test_ledger_idempotency_and_monotonic_funnel(tmp_path: Path) -> None:
    state_dir = tmp_path / "bl-dm-state"
    with DMLedger(state_dir) as ledger:
        conv = ledger.upsert_conversation(
            "synth_user_10",
            source_comment_id="cmt_010",
            intent="rebate",
            stage="commented",
        )
        assert conv["stage"] == "commented"

        # First offense message succeeds
        assert not ledger.has_offense_first_message("synth_user_10", "rebate")
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle="synth_user_10",
            source_comment_id="cmt_010",
            direction="out",
            mode="offense",
            first_message=True,
            intent="rebate",
            text="[DRAFT] hello",
            status="dry_run",
        )
        assert ledger.has_offense_first_message("synth_user_10", "rebate")

        # Duplicate offense first message for same (user, intent) is blocked by DB unique index
        with pytest.raises(sqlite3.IntegrityError):
            ledger.record_message(
                conversation_id=conv["id"],
                user_handle="synth_user_10",
                source_comment_id="cmt_011",
                direction="out",
                mode="offense",
                first_message=True,
                intent="rebate",
                text="[DRAFT] duplicate",
                status="dry_run",
            )

        # Monotonic stage progression
        for stage in FUNNEL_STAGES:
            conv = ledger.advance_stage("synth_user_10", stage)
            assert conv["stage"] == stage

        # Attempting to regress from done -> commented does not downgrade stage
        conv = ledger.upsert_conversation("synth_user_10", stage="commented")
        assert conv["stage"] == "done"


def test_private_vars_and_script_rendering(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    assert load_private_vars(state_dir) == {}

    tpl = "XM code={xm_code} EXNESS={exness_link} KEEP={unknown_key}"
    # Without private.yaml, placeholders stay intact without crashing
    assert render_script(tpl, {}) == tpl

    (state_dir / "private.yaml").write_text(
        yaml.safe_dump(
            {
                "xm_code": "SYNTH_XM_999",
                "exness_link": "https://example.invalid/partner-ib",
            }
        ),
        encoding="utf-8",
    )
    loaded = load_private_vars(state_dir)
    rendered = render_script(tpl, loaded)
    assert "SYNTH_XM_999" in rendered
    assert "https://example.invalid/partner-ib" in rendered
    assert "{unknown_key}" in rendered


def test_format_utc_iso_handles_epoch_and_iso() -> None:
    assert format_utc_iso(1718000000) == "2024-06-10T06:13:20Z"
    assert format_utc_iso("1718000000") == "2024-06-10T06:13:20Z"
    assert format_utc_iso("2026-12-16T10:00:00Z") == "2026-12-16T10:00:00Z"


# ── 3. SendPulse client & dual live safety gate ───────────────────────────────


def test_sendpulse_live_gate_and_dry_run(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    # Default dry-run never touches HTTP and never requires credentials
    calls: list[tuple[str, str]] = []

    def _mock_http(method: str, url: str, headers: dict[str, str], body: dict[str, Any] | None, timeout: float):
        calls.append((method, url))
        if url.endswith("/oauth/access_token"):
            return 200, {"token_type": "Bearer", "expires_in": 3600, "access_token": "tok_synth_123"}
        if url.endswith("/contacts/send"):
            return 200, {"success": True, "data": {"message_id": "sp_msg_001"}}
        if "/contacts/get" in url:
            return 200, {"data": {"id": "sp_contact_01", "username": "synth_user_01"}}
        return 404, {"error": "not_found"}

    client = SendPulseClient(
        state_dir=state_dir,
        client_id="synth_client_id",
        client_secret="synth_super_secret",
        http_request=_mock_http,
        env={},
    )
    # Secrets must never appear in repr
    assert "synth_super_secret" not in repr(client)
    assert "synth_client_id" not in repr(client)

    res_dry = client.send_text_message("sp_contact_01", "hello")
    assert res_dry.ok and res_dry.dry_run and res_dry.status == "dry_run"
    assert calls == []

    # Live send blocked when BL_DM_LIVE != 1
    ok, reason = check_live_gate(state_dir, env={})
    assert not ok and "BL_DM_LIVE" in reason
    with pytest.raises(LiveGateBlocked):
        client.send_text_message("sp_contact_01", "hello", dry_run=False)

    # Live send still blocked when BL_DM_LIVE=1 but LIVE_APPROVED missing
    client_env = SendPulseClient(
        state_dir=state_dir,
        client_id="synth_client_id",
        client_secret="synth_super_secret",
        http_request=_mock_http,
        env={"BL_DM_LIVE": "1"},
    )
    with pytest.raises(LiveGateBlocked):
        client_env.send_text_message("sp_contact_01", "hello", dry_run=False)

    # Live send still blocked when LIVE_APPROVED has invalid content
    (state_dir / "LIVE_APPROVED").write_text("NOT-A-Q-ID\n", encoding="utf-8")
    with pytest.raises(LiveGateBlocked):
        client_env.send_text_message("sp_contact_01", "hello", dry_run=False)

    # Live send succeeds when BOTH BL_DM_LIVE=1 AND valid Q- id in LIVE_APPROVED
    (state_dir / "LIVE_APPROVED").write_text("Q-20261216-9999-abcd\n", encoding="utf-8")
    res_live = client_env.send_text_message("sp_contact_01", "hello", dry_run=False)
    assert res_live.ok and not res_live.dry_run and res_live.status == "sent"
    assert res_live.message_id == "sp_msg_001"
    assert any(u.endswith("/oauth/access_token") for _, u in calls)
    assert any(u.endswith("/contacts/send") for _, u in calls)

    # Contact lookup reuses cached bearer token
    contact = client_env.get_contact("bot_01", "sp_contact_01")
    assert contact["id"] == "sp_contact_01"

    # Missing credentials fail cleanly without leaking anything
    no_cred_client = SendPulseClient(state_dir=state_dir, http_request=_mock_http, env={})
    with pytest.raises(SendPulseError, match="SENDPULSE_CLIENT_ID"):
        no_cred_client.get_bots()


# ── 4. Webhook handler tests (defense mode + closing stage) ───────────────────


def test_webhook_defense_and_closing_flow(tmp_path: Path, bl_config: dict[str, Any]) -> None:
    state_dir = tmp_path / "state"
    private_vars = {
        "xm_code": "SYNTH_XM_CODE",
        "exness_link": "https://example.invalid/exness-ib",
    }

    with DMLedger(state_dir) as ledger:
        # Turn 1: user DMs asking about rebate (no broker yet)
        ev1 = {
            "service": "tiktok",
            "title": "incoming_message",
            "bot": {"id": "bot_synth_1", "name": "BL Bot"},
            "contact": {"id": "sp_c_20", "username": "synth_user_20"},
            "info": {"message": {"id": "m_in_1", "type": "text", "text": "สนใจรีเบตครับ"}},
        }
        out1 = handle_webhook_payload(
            ev1,
            ledger=ledger,
            config=bl_config,
            private_vars=private_vars,
            dry_run=True,
        )
        assert out1["processed"] == 1
        r1 = out1["results"][0]
        assert r1["intent"] == "rebate"
        assert r1["stage"] == "intent_matched"
        assert r1["reply"]["is_closing"] is False

        # Verify 48h window was opened
        conv = ledger.get_conversation(user_handle="synth_user_20")
        assert conv is not None
        assert ledger.is_window_active(conv)

        # Turn 2: user names XM -> closing script with {xm_code} sent & stage -> closing_sent
        ev2 = [
            {
                "service": "tiktok",
                "title": "incoming_message",
                "bot": {"id": "bot_synth_1"},
                "contact": {"id": "sp_c_20", "username": "synth_user_20"},
                "info": {"message": {"id": "m_in_2", "type": "text", "text": "ใช้ xm ครับ"}},
            },
            {
                "service": "tiktok",
                "title": "outgoing_message",
                "bot": {"id": "bot_synth_1"},
                "contact": {"id": "sp_c_20", "username": "synth_user_20"},
                "info": {"message": {"id": "m_out_ext_1", "type": "text", "text": "manual follow-up"}},
            },
            {
                "service": "tiktok",
                "title": "failed_delivery",
                "bot": {"id": "bot_synth_1"},
                "contact": {"id": "sp_c_20", "username": "synth_user_20"},
                "info": {"error": "48h_window_expired", "message": {"text": "late msg"}},
            },
        ]
        out2 = handle_webhook_payload(
            ev2,
            ledger=ledger,
            config=bl_config,
            private_vars=private_vars,
            dry_run=True,
        )
        assert out2["processed"] == 3
        r2 = out2["results"][0]
        assert r2["broker"] == "xm"
        assert r2["stage"] == "closing_sent"
        assert r2["reply"]["is_closing"] is True
        assert "SYNTH_XM_CODE" in r2["reply"]["text"]


def test_webhook_flat_info_and_epoch_timestamp(tmp_path: Path, bl_config: dict[str, Any]) -> None:
    state_dir = tmp_path / "state"
    with DMLedger(state_dir) as ledger:
        ev = {
            "service": "tiktok",
            "title": "incoming_message",
            "bot": {"id": "bot_synth_1"},
            "contact": {"id": "sp_c_21", "username": "synth_user_21"},
            "info": {
                "message_id": "m_flat_1",
                "text": "ขอรายละเอียดรีเบตครับ",
                "timestamp": 1718000000,
            },
        }
        out = handle_webhook_payload(ev, ledger=ledger, config=bl_config, dry_run=True)
        assert out["processed"] == 1
        assert out["results"][0]["intent"] == "rebate"
        msgs = ledger.list_messages()
        assert msgs[0]["ts"] == "2024-06-10T06:13:20Z"


# ── 5. CLI end-to-end tests (offense, defense-test, report) ───────────────────


def test_cli_offense_defense_test_and_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state_dir = tmp_path / "bl-dm-state"
    state_dir.mkdir()
    (state_dir / "private.yaml").write_text(
        yaml.safe_dump(
            {
                "xm_code": "SYNTH_XM_777",
                "exness_link": "https://example.invalid/exness-change",
            }
        ),
        encoding="utf-8",
    )
    comment_db = _create_synthetic_comment_ledger(tmp_path / "comment_ledger.sqlite3")

    # 1) offense dry-run
    rc = cli.main(
        [
            "offense",
            "--from-comment-ledger",
            str(comment_db),
            "--state-dir",
            str(state_dir),
        ]
    )
    assert rc == 0
    offense_out = json.loads(capsys.readouterr().out)
    assert offense_out["dry_run"] is True
    assert offense_out["total_comments_read"] == 4
    assert offense_out["planned_count"] == 3
    assert offense_out["skipped_count"] == 1
    planned_handles = {p["user_handle"] for p in offense_out["planned"]}
    assert planned_handles == {"synth_user_01", "synth_user_02", "synth_user_03"}
    assert all("[DRAFT]" in p["first_message_text"] for p in offense_out["planned"])

    # 2) re-running offense is idempotent (all 3 previously planned are now skipped as duplicates)
    rc2 = cli.main(
        [
            "offense",
            "--from-comment-ledger",
            str(comment_db),
            "--state-dir",
            str(state_dir),
        ]
    )
    assert rc2 == 0
    offense_out2 = json.loads(capsys.readouterr().out)
    assert offense_out2["planned_count"] == 0
    assert offense_out2["skipped_count"] == 4

    # 3) defense-test with broker closing preview
    rc3 = cli.main(
        [
            "defense-test",
            "สนใจรีเบท exness ครับ",
            "--state-dir",
            str(state_dir),
        ]
    )
    assert rc3 == 0
    def_out = json.loads(capsys.readouterr().out)
    assert def_out["match"]["intent"] == "rebate"
    assert def_out["broker"] == "exness"
    assert def_out["is_closing"] is True
    assert "https://example.invalid/exness-change" in def_out["reply_text"]

    # 4) report JSON shows funnel stages, first messages, and open_no_reply list
    rc4 = cli.main(["report", "--state-dir", str(state_dir)])
    assert rc4 == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["summary"]["total_conversations"] == 3
    assert rep["summary"]["total_first_messages"] == 3
    assert rep["summary"]["open_no_reply_count"] == 3
    assert rep["summary"]["by_stage"]["commented"] == 3
    assert len(rep["first_messages"]) == 3
    assert len(rep["open_no_reply"]) == 3
