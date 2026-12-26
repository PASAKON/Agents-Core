"""Offline tests for BL DM broker-label backfill (pre-PR #1109) and escalation case screenshot export."""
from __future__ import annotations

import json
from pathlib import Path

from tools.bl_dm import cli
from tools.bl_dm.ledger import DMLedger


def _seed_conv(
    ledger: DMLedger,
    handle: str,
    *,
    broker: str | None,
    messages: list[tuple[str, str]],
) -> dict:
    conv = ledger.upsert_conversation(handle, broker=broker, stage="replied")
    for direction, text in messages:
        ledger.record_message(
            conversation_id=conv["id"],
            user_handle=handle,
            direction=direction,
            mode="defense",
            text=text,
            status="sent" if direction == "out" else "received",
        )
    return conv


def test_backfill_broker_labels_dry_run_apply_and_idempotent(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    with DMLedger(state_dir) as ledger:
        # 1. Mislabel: customer actually named Exness, stored as xm
        _seed_conv(
            ledger,
            "user_exness_mislabel",
            broker="xm",
            messages=[
                ("in", "สนใจรีเบตครับ"),
                ("in", "บัญชี Exness ครับ"),
            ],
        )
        # 2. Mislabel: admin asked "Exness หรือ XM", pre-PR #1109 guessed xm -> should clear to None
        _seed_conv(
            ledger,
            "user_ambiguous",
            broker="xm",
            messages=[
                ("in", "เช็กพอร์ต 99001122 ให้หน่อยครับ"),
                ("out", "เป็นบัญชีของโบรกไหนครับ Exness หรือ XM ครับ"),
            ],
        )
        # 3. Valid xm label -> untouched
        _seed_conv(
            ledger,
            "user_valid_xm",
            broker="xm",
            messages=[("in", "ผมใช้ XM อยู่ครับ")],
        )
        # 4. No messages -> skipped (never erase without evidence)
        ledger.upsert_conversation("user_no_msgs", broker="xm", stage="replied")

        dry = cli.backfill_broker_labels(ledger, apply=False)
        assert dry["mode"] == "dry_run"
        assert dry["scanned"] == 4
        assert dry["skipped_no_messages"] == 1
        assert dry["unchanged"] == 1
        assert dry["changed_count"] == 2
        assert ledger.get_conversation(user_handle="user_exness_mislabel")["broker"] == "xm"
        assert ledger.get_conversation(user_handle="user_ambiguous")["broker"] == "xm"

        applied = cli.backfill_broker_labels(ledger, apply=True)
        assert applied["mode"] == "apply"
        assert applied["changed_count"] == 2
        assert ledger.get_conversation(user_handle="user_exness_mislabel")["broker"] == "exness"
        assert ledger.get_conversation(user_handle="user_ambiguous")["broker"] is None
        assert ledger.get_conversation(user_handle="user_valid_xm")["broker"] == "xm"
        assert ledger.get_conversation(user_handle="user_no_msgs")["broker"] == "xm"

        rerun = cli.backfill_broker_labels(ledger, apply=True)
        assert rerun["changed_count"] == 0
        assert rerun["unchanged"] == 2
        assert rerun["skipped_no_messages"] == 1


def test_export_escalation_cases_exports_screenshots_idempotently(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    case_root = tmp_path / "org-care-cases"
    shot = tmp_path / "esc_shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\nfake-escalation-png")

    with DMLedger(state_dir) as ledger:
        _seed_conv(
            ledger,
            "esc_user_with_shot",
            broker="exness",
            messages=[
                ("in", "คำถามพิเศษครับ"),
                ("out", "ขอตรวจสอบให้นะครับ"),
            ],
        )
        ledger.record_escalation(
            conv_key="conv-1",
            user_handle="esc_user_with_shot",
            inbound_key="in-1",
            stage="escalate_coo_unknown_question",
            reason="untaught_question",
            mode="live",
            screenshot_path=str(shot),
            delivered=True,
        )
        ledger.record_escalation(
            conv_key="conv-2",
            user_handle="esc_user_missing_shot",
            inbound_key="in-2",
            stage="escalate_coo_unknown_question",
            reason="untaught_question",
            mode="live",
            screenshot_path=str(tmp_path / "does_not_exist.png"),
            delivered=True,
        )

        dry = cli.export_escalation_cases(ledger, case_root=case_root, apply=False)
        assert dry["mode"] == "dry_run"
        assert dry["scanned"] == 2
        assert dry["with_screenshot"] == 1
        assert dry["missing_screenshot"] == 1
        assert not case_root.exists()

        applied = cli.export_escalation_cases(ledger, case_root=case_root, apply=True)
        assert applied["mode"] == "apply"
        assert applied["exported_count"] == 2
        assert applied["failed_count"] == 0
        first_case = Path(applied["exported"][0]["case_file_path"])
        assert first_case.is_file()
        payload = json.loads(first_case.read_text(encoding="utf-8"))
        assert len(payload["media"]) == 1
        assert (first_case.parent / payload["media"][0]).is_file()
        assert len(payload["messages"]) == 2

        rerun = cli.export_escalation_cases(ledger, case_root=case_root, apply=True)
        assert rerun["exported_count"] == 2
        assert rerun["failed_count"] == 0
        payload_after = json.loads(first_case.read_text(encoding="utf-8"))
        assert payload_after["media"] == payload["media"]


def test_cli_backfill_broker_and_export_cases_smoke(tmp_path: Path, capsys) -> None:
    state_dir = tmp_path / "state"
    case_root = tmp_path / "cases"
    with DMLedger(state_dir) as ledger:
        _seed_conv(
            ledger,
            "cli_user",
            broker="xm",
            messages=[("in", "ใช้ Exness ครับ")],
        )
    rc1 = cli.main(["backfill-broker", "--state-dir", str(state_dir), "--apply"])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["changed_count"] == 1
    assert out1["changes"][0]["new_broker"] == "exness"

    rc2 = cli.main(["export-cases", "--state-dir", str(state_dir), "--case-root", str(case_root)])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["mode"] == "dry_run"
    assert out2["scanned"] == 0
