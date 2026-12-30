"""Wave 5 tests: #156 ชีททอง1 (@mypasakon DM + @mooniex LINE OA), #155 @maxindy02 Vision fixes,
scripts/paseo/box.sh exit 69 (+x/-r POSIX ACL secret probe), and tools/ask_run.py rating_stars display.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
from typing import Any

import pytest
import yaml

from lib.care import channels, outbound_facts as obf
from tools import ask_run, care_runner
from tools.bl_dm import lunar as bl_lunar
from tools.bl_line_oa import engine as bl_line_engine

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ #156 @mypasakon DM + mpk-dm.yaml


def test_mpk_dm_yaml_has_sheet_gold_1_intent_before_value_magnet() -> None:
    data = yaml.safe_load((ROOT / "config" / "mpk-dm.yaml").read_text(encoding="utf-8"))
    intent_names = list(data["intents"].keys())
    assert "sheet_gold_1" in intent_names
    assert intent_names.index("sheet_gold_1") < intent_names.index("value_magnet")
    sg1 = data["intents"]["sheet_gold_1"]
    assert sg1["threshold"] == 0.90
    assert "ชีททอง1" in sg1["keywords"]
    assert "@mooniex" in sg1["offense_first_message"]
    assert "@mooniex" in sg1["defense_reply"]
    assert ".com" not in sg1["defense_reply"]
    assert "http" not in sg1["defense_reply"]


def test_mypasakon_dm_sheet_gold1_handoff_no_domains_and_passes_gates() -> None:
    agno_called: list[str] = []

    def _forbid_agno(url: str, payload: dict[str, Any]) -> dict[str, Any]:
        agno_called.append(url)
        raise AssertionError("Agno HTTP must NOT be called for deterministic ชีททอง1 handoff")

    dec = bl_lunar.plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "ชีททอง1"}],
        channel_slug="mypasakon",
        agno_url="http://127.0.0.1:18791",
        agno_transport=_forbid_agno,
        facts_mode="enforce",
    )
    assert agno_called == []
    assert dec.action == "reply"
    assert dec.stage == "mpk_sheet_gold1_handoff"
    assert dec.intent == "value_magnet"
    assert len(dec.bubbles) == 2
    assert dec.bubbles[1] == "@mooniex"
    assert "5 อันดับจุดพลาดเทรดทอง" in dec.bubbles[0]
    assert ".com" not in dec.reply_text
    assert "http" not in dec.reply_text
    assert bl_lunar.validate_lunar_bubbles(dec.bubbles) == []
    facts_res = obf.check_outbound_facts("mypasakon", dec.bubbles, customer_text="ชีททอง1")
    assert facts_res["ok"] is True


# ------------------------------------------------------------------ #156 @mooniex LINE OA + Isolation


def test_outbound_facts_sheet_gold1_and_cross_channel_isolation() -> None:
    pdf_url = care_runner.MPK_SHEET_GOLD1_PDF_URL
    assert channels.MYPASAKON_PROFILE.partner_config["sheet_gold1_pdf_url"] == pdf_url
    assert channels.MOONIEX_PROFILE.partner_config["sheet_gold1_pdf_url"] == pdf_url

    # @mooniex allows MYPASAKON lead-magnet PDF + QPHQ7 / 111153708 / 45775
    assert obf.check_outbound_facts("mooniex", [f"ส่งไฟล์ให้ครับ {pdf_url}"])["ok"] is True
    assert obf.check_outbound_facts("mooniex", [care_runner.MPK_XM_LINK, "QPHQ7"])["ok"] is True
    assert obf.check_outbound_facts("mooniex", [care_runner.MPK_EXNESS_LINK, "111153708"])["ok"] is True

    # BLACK LIQUIDITY remains strictly isolated
    assert obf.check_outbound_facts("black_liquidity", [pdf_url])["ok"] is False
    assert obf.check_outbound_facts("black_liquidity", ["QPHQ7"])["ok"] is False
    assert obf.check_outbound_facts("black_liquidity", ["111153708"])["ok"] is False
    assert obf.check_outbound_facts("black_liquidity", ["MNVIP30"])["ok"] is False
    assert obf.check_outbound_facts("black_liquidity", ["MNFUNDS"])["ok"] is False

    # MYPASAKON remains strictly isolated from BL / legacy @mooniex codes
    assert obf.check_outbound_facts("mypasakon", ["898DY"])["ok"] is False
    assert obf.check_outbound_facts("mypasakon", ["111155019"])["ok"] is False
    assert obf.check_outbound_facts("mypasakon", ["MNVIP30"])["ok"] is False
    assert obf.check_outbound_facts("mypasakon", ["MNFUNDS"])["ok"] is False


def test_mooniex_sheet_gold1_delivery_and_followup_attribution(tmp_path: Path) -> None:
    pdf_url = care_runner.MPK_SHEET_GOLD1_PDF_URL

    # Turn 1: 0-token PDF delivery on @mooniex
    dec1 = care_runner.invoke_care_llm_turn(
        customer_id="U_MPK_1",
        display_name="Trader",
        history_data={"untrusted_inbound": [], "outbound_timed": []},
        events_data=[{"type": "text", "text": "ชีททอง1"}],
        media_dir=tmp_path,
        media_files=[],
        account_slug="mooniex",
        env={"LUNAR_AGNO_URL": ""},
        http_post_fn=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("LLM must not be called")),
    )
    assert dec1["action"] == "reply"
    assert dec1["reason"] == "mpk_sheet_gold1_ebook_delivered"
    assert dec1["_provider"] == "deterministic"
    assert dec1["_model_used"] == "deterministic:mpk_sheet_gold1_delivery"
    assert pdf_url in dec1["bubbles"][0]
    assert "MYPASAKON" in dec1["bubbles"][1]
    assert not care_runner.CARE_PRIVATE_HOLD_RE.search("\n".join(dec1["bubbles"]))
    assert obf.check_outbound_facts("mooniex", dec1["bubbles"], customer_text="ชีททอง1")["ok"] is True

    # Turn 2 (XM): routes to MYPASAKON QPHQ7 / c=1371559, never MNVIP30/MNFUNDS/898DY
    dec_xm = care_runner.invoke_care_llm_turn(
        customer_id="U_MPK_1",
        display_name="Trader",
        history_data={
            "untrusted_inbound": [
                ["ชีททอง1", "[]", "2026-12-30T01:00:00Z"],
                ["เทรด XM อยู่ครับ อยากรับรีเบตช่องกอล์ฟ", "[]", "2026-12-30T01:01:00Z"],
            ],
            "outbound_timed": [
                [json.dumps([{"type": "text", "text": dec1["bubbles"][0]}], ensure_ascii=False), "sent", "2026-12-30T01:00:05Z"],
            ],
        },
        events_data=[{"type": "text", "text": "เทรด XM อยู่ครับ อยากรับรีเบตช่องกอล์ฟ"}],
        media_dir=tmp_path,
        media_files=[],
        account_slug="mooniex",
        env={"LUNAR_AGNO_URL": ""},
    )
    joined_xm = "\n".join(dec_xm["bubbles"])
    assert dec_xm["action"] == "reply"
    assert "QPHQ7" in joined_xm
    assert "c=1371559" in joined_xm
    assert "MNVIP30" not in joined_xm and "MNFUNDS" not in joined_xm and "898DY" not in joined_xm
    assert obf.check_outbound_facts("mooniex", dec_xm["bubbles"])["ok"] is True

    # Turn 2 (Exness): routes to MYPASAKON 111153708 / campaign=45775
    dec_ex = care_runner.invoke_care_llm_turn(
        customer_id="U_MPK_2",
        display_name="Trader2",
        history_data={
            "untrusted_inbound": [
                ["ชีททอง 1", "[]", "2026-12-30T01:00:00Z"],
                ["มีบัญชี Exness อยู่แล้วครับ", "[]", "2026-12-30T01:01:00Z"],
            ],
            "outbound_timed": [
                [json.dumps([{"type": "text", "text": dec1["bubbles"][0]}], ensure_ascii=False), "sent", "2026-12-30T01:00:05Z"],
            ],
        },
        events_data=[{"type": "text", "text": "มีบัญชี Exness อยู่แล้วครับ"}],
        media_dir=tmp_path,
        media_files=[],
        account_slug="mooniex",
        env={"LUNAR_AGNO_URL": ""},
    )
    joined_ex = "\n".join(dec_ex["bubbles"])
    assert dec_ex["action"] == "reply"
    assert "111153708" in joined_ex
    assert "campaign=45775" in joined_ex
    assert "111155019" not in joined_ex and "45776" not in joined_ex
    assert obf.check_outbound_facts("mooniex", dec_ex["bubbles"])["ok"] is True


def test_mooniex_hourly_batch_bypasses_rebate_hold_for_sheet_gold1_but_holds_real_rebate_and_backpay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda: None)
    monkeypatch.setattr(care_runner, "_stage_customer_media", lambda *a, **kw: (str(tmp_path), []))
    monkeypatch.setattr(care_runner, "_resolve_lunar_agno_url", lambda env=None: "")
    letters: list[dict[str, Any]] = []
    monkeypatch.setattr(care_runner.care_outbox, "notify_coo_escalation", lambda **k: letters.append(k) or True)

    rows = [
        {"id": 1, "sender_id": "U_SG1_OK", "message_type": "text", "payload": {"text": "ชีททอง1"},
         "status": "ready", "created_at": "2026-12-30T01:00:00+00:00"},
        {"id": 2, "sender_id": "U_REAL_REBATE", "message_type": "text",
         "payload": {"text": "ขอรับรีเบต XM MNVIP30 ครับ"},
         "status": "ready", "created_at": "2026-12-30T01:00:01+00:00"},
        {"id": 3, "sender_id": "U_SG1_BACKPAY", "message_type": "text",
         "payload": {"text": "ชีททอง1 แต่รีเบตไม่เข้าขอเช็กย้อนหลัง"},
         "status": "ready", "created_at": "2026-12-30T01:00:02+00:00"},
        {"id": 4, "sender_id": "U_SG1_SLIP", "message_type": "text",
         "payload": {"text": "ชีททอง1 ส่งสลิปโอนคืนให้ดูครับ"},
         "status": "ready", "created_at": "2026-12-30T01:00:03+00:00"},
    ]
    db = tmp_path / "care_runtime.db"
    care_runner.run_hourly_batch(
        db_path=db,
        live_send=False,
        force_outside_hours=True,
        hold_mooniex_rebate_cases=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": rows},
        turn_fn=care_runner.invoke_care_llm_turn,
        mark_done_fn=lambda ids: None,
        drain_fn=lambda **k: {"ok": True},
    )
    conn = sqlite3.connect(db)
    queued = conn.execute(
        "SELECT recipient_id, state, payload_json FROM care_outbox WHERE message_kind='care_reply'"
    ).fetchall()
    assert len(queued) == 1
    assert queued[0][0] == "U_SG1_OK"
    assert queued[0][1] == "queued"
    assert care_runner.MPK_SHEET_GOLD1_PDF_URL in queued[0][2]
    assert {lt["customer_id"] for lt in letters} == {"U_REAL_REBATE", "U_SG1_BACKPAY", "U_SG1_SLIP"}

    # Turn 2 follow-up on U_SG1_OK ("เทรด XM อยู่ครับ") bypasses rebate draft hold and sends QPHQ7 / c=1371559
    row_t2 = [
        {"id": 5, "sender_id": "U_SG1_OK", "message_type": "text",
         "payload": {"text": "เทรด XM อยู่ครับ อยากรับรีเบตช่องกอล์ฟ"},
         "status": "ready", "created_at": "2026-12-30T01:05:00+00:00"},
    ]
    care_runner.run_hourly_batch(
        db_path=db,
        live_send=False,
        force_outside_hours=True,
        hold_mooniex_rebate_cases=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": row_t2},
        turn_fn=care_runner.invoke_care_llm_turn,
        mark_done_fn=lambda ids: None,
        drain_fn=lambda **k: {"ok": True},
    )
    t2_rows = conn.execute(
        "SELECT recipient_id, state, payload_json FROM care_outbox WHERE message_kind='care_reply' AND recipient_id='U_SG1_OK'"
    ).fetchall()
    assert len(t2_rows) == 2
    assert t2_rows[1][1] == "queued"
    assert "QPHQ7" in t2_rows[1][2]
    assert "c=1371559" in t2_rows[1][2]
    assert "MNVIP30" not in t2_rows[1][2] and "MNFUNDS" not in t2_rows[1][2] and "898DY" not in t2_rows[1][2]
    conn.close()


# ------------------------------------------------------------------ #155 @maxindy02 Vision Bugs 1 & 2


def test_maxindy02_bug1_denied_or_waiting_email_never_marks_approved() -> None:
    # Regex itself must reject negations and questions
    assert bl_lunar.EXNESS_EMAIL_APPROVED_RE.search("ยังไม่ได้รับอีเมล") is None
    assert bl_lunar.EXNESS_EMAIL_APPROVED_RE.search("ไม่ได้รับเมล") is None
    assert bl_lunar.EXNESS_EMAIL_APPROVED_RE.search("ยังไม่อนุมัติ") is None
    assert bl_lunar.EXNESS_EMAIL_APPROVED_RE.search("ถ้าได้รับอีเมล") is None
    assert bl_lunar.EXNESS_EMAIL_APPROVED_RE.search("ได้รับอีเมลแล้วหรือยัง") is None
    assert bl_lunar.EXNESS_EMAIL_APPROVED_RE.search("ได้รับอีเมลยืนยันแล้วครับ") is not None

    # Scenario: @maxindy02 sends "ยังไม่ได้รับ ให้รออีก 2 วัน" + MT5 "ค้นหาโบรกเกอร์" vision summary
    messages = [
        {"direction": "in", "text": "สนใจรีเบต Exness มีบัญชีแล้วขอย้ายพาร์ทเนอร์"},
        {"direction": "out", "text": "ได้รับอีเมลยืนยันจากทาง Exness ว่าย้ายพาร์ทเนอร์สำเร็จแล้วหรือยังครับ"},
        {"direction": "in", "text": "ยังไม่ได้รับ ให้รออีก 2 วัน"},
    ]
    vision_search = "[GEMINI_VISION_SCREEN_READ] หน้าจอ MT5 ค้นหาโบรกเกอร์ (Broker Search) แสดงช่องค้นหา Exness"
    dec = bl_lunar.plan_lunar_turn_or_agno(messages, vision_summary=vision_search, channel_slug="black_liquidity")
    assert dec.action == "reply"
    assert dec.stage == "kb_exness_wait_3d_approval_email"
    assert dec.crm_patch.get("exness_approval_status") == "pending_3d"
    assert dec.crm_patch.get("exness_approval_status") != "approved_email_received"

    # Vision read confirms ONLY when non-negated partner-change approval + channel Partner ID appear
    assert bl_lunar._vision_confirms_exness_approval(vision_search, ("1076642734510546315", "111155019")) is False
    bad_vis = "[GEMINI_VISION_SCREEN_READ] อีเมลยืนยันย้ายพาร์ทเนอร์ Exness อนุมัติแล้ว"  # missing partner ID
    assert bl_lunar._vision_confirms_exness_approval(bad_vis, ("1076642734510546315", "111155019")) is False
    good_vis = "[GEMINI_VISION_SCREEN_READ] อีเมลอนุมัติเปลี่ยน Partner Exness สำเร็จ รหัส 1076642734510546315"
    assert bl_lunar._vision_confirms_exness_approval(good_vis, ("1076642734510546315", "111155019")) is True
    # Denied typed message still vetoes even a positive vision read
    messages_veto = messages + [{"direction": "in", "text": good_vis}]
    dec_veto = bl_lunar.plan_lunar_turn(messages_veto, channel_slug="black_liquidity")
    assert dec_veto.crm_patch.get("exness_approval_status") == "pending_3d"


def test_maxindy02_bug2_filters_third_party_mt5_servers() -> None:
    multi_line = (
        "[GEMINI_VISION_SCREEN_READ] รายการบัญชี MT5:\n"
        "128949434 — Exness-MT5Real7\n"
        "186234303 — HFMarketsGlobal-Live12\n"
    )
    assert bl_lunar.extract_supported_mt5_ids(multi_line) == ["128949434"]
    assert bl_lunar._extract_mt5_id(multi_line) == "128949434"
    assert bl_line_engine._extract_mt5_id(multi_line) == "128949434"

    # Reversed order (third-party row first)
    reversed_lines = (
        "186234303 — HFMarketsGlobal-Live12\n"
        "128949434 — Exness-MT5Real7\n"
    )
    assert bl_lunar.extract_supported_mt5_ids(reversed_lines) == ["128949434"]

    # Third-party only -> empty
    assert bl_lunar.extract_supported_mt5_ids("186234303 — HFMarketsGlobal-Live12") == []
    assert bl_lunar._extract_mt5_id("186234303 — HFMarketsGlobal-Live12") is None

    # Same-line comma-separated
    same_line = "128949434 (Exness-MT5Real7), 186234303 (HFMarketsGlobal-Live12)"
    assert bl_lunar.extract_supported_mt5_ids(same_line) == ["128949434"]

    # Multi-line mobile card without ID on server line
    card_hfm = "HFMarketsGlobal-Live12\n186234303"
    assert bl_lunar.extract_supported_mt5_ids(card_hfm) == []
    card_ex = "Exness-MT5Real7\n128949434"
    assert bl_lunar.extract_supported_mt5_ids(card_ex) == ["128949434"]


# ------------------------------------------------------------------ box.sh exit 69 fix


def test_box_sh_syntax_and_permission_denied_secret_probe(tmp_path: Path) -> None:
    box_sh = ROOT / "scripts" / "paseo" / "box.sh"
    res = subprocess.run(["bash", "-n", str(box_sh)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr

    # Verify the probe loop finds .env inside a traverse-only (+x/-r) chmod 0711 subdir
    hq = tmp_path / "hq"
    bl = hq / "Work" / "bl-dm"
    bl.mkdir(parents=True)
    secret_env = bl / ".env"
    secret_env.write_text("SYNTH_ONLY=1\n", encoding="utf-8")
    os.chmod(bl, 0o711)
    try:
        err_file = tmp_path / "err"
        out_file = tmp_path / "out"
        script = f"""
set -euo pipefail
HQ={json.dumps(str(hq))}
secrets() {{
  find "$1" \\( -path "$HQ/Archive" -o -name node_modules -o -name .venv -o -name objects -path '*/.git/*' \\
    -o -type d ! -readable ! -executable \\) -prune -o \\
    -type f \\( -iname '.env' -o -iname '.env.*' -o -iname '*.env' -o -iname '*.key' -o -iname '*.pem' -o -iname '*.p12' \\
    -o -iname '.git-credentials' -o -iname '.netrc' -o -iname 'rclone.conf' -o -iname 'credentials*.json' \\
    -o -iname '.credentials.json' -o -iname 'auth.json' -o -iname '*oauth-token' -o -iname 'org-coo.json' \\) \\
    ! -name '.env.example' ! -name '.env.sample' ! -name '.env.template' -print0
}}
if ! secrets "$HQ/Work" > {json.dumps(str(out_file))} 2> {json.dumps(str(err_file))}; then
  if grep -qvE 'No such file or directory|Permission denied' {json.dumps(str(err_file))}; then
    exit 69
  fi
  while IFS= read -r pd; do
    [ -n "$pd" ] && [ -d "$pd" ] && [ -x "$pd" ] || continue
    for sf in .env .env.local .env.prod .env.production .git-credentials .netrc rclone.conf .credentials.json auth.json org-coo.json; do
      [ -e "$pd/$sf" ] && [ ! -L "$pd/$sf" ] && printf '%s\\0' "$pd/$sf" >> {json.dumps(str(out_file))}
    done
  done < <(sed -n "s/^find: [‘']\\(.*\\)[’']: Permission denied$/\\1/p" {json.dumps(str(err_file))})
fi
"""
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr
        # When running as root, find reads bl-dm directly; as non-root, probe picks up bl-dm/.env.
        hits = [p for p in out_file.read_bytes().decode("utf-8").split("\x00") if p]
        assert str(secret_env) in hits
    finally:
        os.chmod(bl, 0o755)


# ------------------------------------------------------------------ ask_run.py rating_stars display


def test_ask_run_print_question_result_rating_stars(capsys: pytest.CaptureFixture[str]) -> None:
    base = {
        "id": "Q-20261230-0351-2247",
        "status": "answered",
        "question": "Approve Carousel?",
        "sha256": "abc123",
    }

    # No rating_stars -> unchanged
    ask_run.print_question_result({
        **base,
        "answer": {"choice": 0, "label": "Approve", "answered_by": "CEO", "answered_at": "2026-12-30T03:55:00Z"},
    })
    out_plain = capsys.readouterr().out
    assert 'answer: option 1 "Approve"\n' in out_plain
    assert "★" not in out_plain

    # With rating_stars + rating_label on option answer
    ask_run.print_question_result({
        **base,
        "answer": {
            "choice": 0,
            "label": "Approve",
            "answered_by": "CEO",
            "answered_at": "2026-12-30T03:55:00Z",
            "rating_stars": 5,
            "rating_label": "Excellent",
        },
    })
    out_rated = capsys.readouterr().out
    assert 'answer: option 1 "Approve" · ★5/5 (Excellent)' in out_rated

    # With rating_stars only on media pick answer
    ask_run.print_question_result({
        **base,
        "media": [{"name": "slide1.png"}],
        "answer": {
            "picks": [0],
            "picked": ["A"],
            "picked_names": ["slide1.png"],
            "answered_by": "CEO",
            "answered_at": "2026-12-30T03:55:00Z",
            "rating_stars": 4,
        },
    })
    out_media = capsys.readouterr().out
    assert "picked: A (slide1.png) · ★4/5" in out_media

    # Invalid rating_stars (bool / out of range) ignored cleanly
    assert ask_run._rating_suffix({"rating_stars": True}) == ""
    assert ask_run._rating_suffix({"rating_stars": 6}) == ""
    assert ask_run._rating_suffix({"rating_stars": 0}) == ""


# ------------------------------------------------------------------ #155 lunar_gateway_api home relaunch


def test_ensure_contabo_tiktok_home_relaunches_on_connrefused(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from tools import lunar_gateway_api as lgw

    fake_script = tmp_path / "relay-home.mjs"
    fake_script.write_text("// stub\n", encoding="utf-8")
    launched: list[list[str]] = []

    # Already listening -> never launches relay-home.mjs
    ok_live = lgw._ensure_contabo_tiktok_home(
        9282,
        "tiktok-bl",
        relay_script=fake_script,
        probe_fn=lambda url: None,
        run_fn=lambda cmd, **kw: launched.append(cmd) or SimpleNamespace(returncode=0),
        ignore_pytest_env=True,
    )
    assert ok_live is True
    assert launched == []

    # ECONNREFUSED -> invokes `relay-home.mjs launch tiktok-bl`
    def _down(url: str) -> None:
        raise ConnectionRefusedError(f"ECONNREFUSED {url}")

    ok_relaunch = lgw._ensure_contabo_tiktok_home(
        9282,
        "tiktok-bl",
        relay_script=fake_script,
        probe_fn=_down,
        run_fn=lambda cmd, **kw: launched.append(cmd) or SimpleNamespace(returncode=0),
        ignore_pytest_env=True,
    )
    assert ok_relaunch is True
    assert len(launched) == 1
    assert launched[0][1:] == [str(fake_script), "launch", "tiktok-bl"]

    # Skips by default under PYTEST_CURRENT_TEST
    launched.clear()
    assert lgw._ensure_contabo_tiktok_home(9292, "tiktok-mypasakon", relay_script=fake_script, probe_fn=_down) is False
    assert launched == []


# ------------------------------------------------------------------ COS live report: care_runner case_file root & bl_dm escalation perms


def test_care_runner_case_file_root_uses_work_care_state_dir_for_all_channels() -> None:
    text = (ROOT / "tools" / "care_runner.py").read_text(encoding="utf-8")
    assert 'root=None if eff_db_path.parent == WORK_CARE_STATE_DIR else eff_db_path.parent / "cases"' in text
    assert channels.BLACK_LIQUIDITY_PROFILE.default_db_path.parent == channels.WORK_CARE_STATE_DIR
    assert channels.MYPASAKON_PROFILE.default_db_path.parent == channels.WORK_CARE_STATE_DIR
    assert channels.MOONIEX_PROFILE.default_db_path.parent == channels.WORK_CARE_STATE_DIR


def test_bl_dm_escalation_perms_preserve_sompong_group_modes_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from tools.bl_dm import browser as dm_browser

    bl_root = tmp_path / "bl-dm"
    state_dir = bl_root / "state"
    esc_dir = state_dir / "escalations"
    esc_dir.mkdir(parents=True)
    shot = esc_dir / "shot.png"
    shot.write_bytes(b"png")

    chowned: list[tuple[int, int, int]] = []
    monkeypatch.setattr(dm_browser, "grp", SimpleNamespace(getgrnam=lambda n: SimpleNamespace(gr_gid=1500)))
    monkeypatch.setattr(dm_browser.os, "geteuid", lambda: 0)
    monkeypatch.setattr(dm_browser.os, "fchown", lambda fd, uid, gid: chowned.append((os.fstat(fd).st_ino, uid, gid)))

    fd = os.open(str(shot), os.O_WRONLY)
    try:
        dm_browser._apply_escalation_perms(esc_dir, fd=fd)
    finally:
        os.close(fd)

    assert (esc_dir.stat().st_mode & 0o777) == 0o750
    assert (state_dir.stat().st_mode & 0o777) == 0o710
    assert (bl_root.stat().st_mode & 0o777) == 0o710
    assert (shot.stat().st_mode & 0o777) == 0o640
    assert (esc_dir.stat().st_ino, -1, 1500) in chowned
    assert (state_dir.stat().st_ino, -1, 1500) in chowned
    assert (bl_root.stat().st_ino, -1, 1500) in chowned
    assert (shot.stat().st_ino, -1, 1500) in chowned

    # Missing grp (Windows) keeps 0o750 / 0o640 (never resets to 0o700)
    monkeypatch.setattr(dm_browser, "grp", None)
    fd2 = os.open(str(shot), os.O_WRONLY)
    try:
        dm_browser._apply_escalation_perms(esc_dir, fd=fd2)
    finally:
        os.close(fd2)
    assert (esc_dir.stat().st_mode & 0o777) == 0o750
    assert (shot.stat().st_mode & 0o777) == 0o640
