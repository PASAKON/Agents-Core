"""Wave 6 regression tests: #160 Turn-1 & `requests` 1-bubble Friend-First Gate,
partial-send detection (`partial_send_blocked`), Thai typo `ใช้`/`ใช้ครับ`/`ใช้คับ`,
and #158 zero-0700 sompong group permissions across Care & BL DM.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lib.care import case_file, lunar_rules
from tools import care_runner
from tools.bl_dm import browser as dm_browser, cli as dm_cli, ledger as dm_ledger, lunar as bl_lunar


# ------------------------------------------------------------------ #160 §3.1 Turn-1 & requests 1-Bubble Gate


def test_boy_turn1_link_partner_returns_single_friend_first_bubble() -> None:
    # Deterministic planner: Turn 1 (`had_admin_turn=False`)
    dec_t1 = bl_lunar.plan_lunar_turn(
        [{"direction": "in", "text": "link partner เอามาจากไหนครับ"}],
        channel_slug="black_liquidity",
    )
    assert dec_t1.action == "reply"
    assert dec_t1.stage == "turn1_friend_first_confirm"
    assert len(dec_t1.bubbles) == 1
    assert "สวัสดีครับ" in dec_t1.bubbles[0]
    assert "Exness" in dec_t1.bubbles[0]
    assert "1076642734510546315" not in dec_t1.reply_text
    assert bl_lunar.validate_lunar_bubbles(dec_t1.bubbles) == []

    # Even with prior admin turn, `folder="requests"` enforces 1-bubble Friend-First hard limit
    dec_req = bl_lunar.plan_lunar_turn(
        [
            {"direction": "in", "text": "สวัสดีครับ"},
            {"direction": "out", "text": "สวัสดีครับ"},
            {"direction": "in", "text": "link partner เอามาจากไหนครับ"},
        ],
        channel_slug="black_liquidity",
        folder="requests",
    )
    assert dec_req.action == "reply"
    assert dec_req.stage == "turn1_friend_first_confirm"
    assert len(dec_req.bubbles) == 1
    assert "1076642734510546315" not in dec_req.reply_text

    # Agno returning 3 bubbles on Turn 1 is clamped to 1 single Friend-First bubble
    dec_agno_clamped = bl_lunar.plan_lunar_turn_or_agno(
        [{"direction": "in", "text": "link partner เอามาจากไหนครับ"}],
        channel_slug="black_liquidity",
        agno_url="http://127.0.0.1:18791",
        agno_transport=lambda url, payload: {
            "ok": True,
            "action": "reply",
            "bubbles": list(lunar_rules.BL_DM_EXNESS_MIGRATE_TEMPLATE),
            "reason": "direct_shortcut",
        },
    )
    assert dec_agno_clamped.action == "reply"
    assert dec_agno_clamped.stage == "turn1_friend_first_confirm"
    assert len(dec_agno_clamped.bubbles) == 1
    assert "1076642734510546315" not in dec_agno_clamped.reply_text

    # lunar_rules.apply_lunar_rules enforces 1-bubble gate on Turn 1 / `requests`, 3 bubbles on Turn 2+ Inbox
    r_t1 = lunar_rules.apply_lunar_rules(
        "bl_tiktok_dm",
        history=[],
        inbound="link partner เอามาจากไหนครับ",
        model_intent="partner_change_exness",
    )
    assert r_t1["rule"] == "bl_dm_turn1_friend_first_confirm"
    assert len(r_t1["bubbles"]) == 1

    r_req = lunar_rules.apply_lunar_rules(
        "bl_tiktok_dm",
        history=[{"direction": "out", "text": "สวัสดีครับ"}],
        inbound="link partner เอามาจากไหนครับ",
        model_intent="partner_change_exness",
        folder="requests",
    )
    assert r_req["rule"] == "bl_dm_turn1_friend_first_confirm"
    assert len(r_req["bubbles"]) == 1

    r_t2 = lunar_rules.apply_lunar_rules(
        "bl_tiktok_dm",
        history=[
            {"direction": "in", "text": "link partner เอามาจากไหนครับ"},
            {"direction": "out", "text": r_t1["bubbles"][0]},
        ],
        inbound="ใช้ครับ",
        model_intent="partner_change_exness",
        folder="inbox",
    )
    assert r_t2["rule"] == "bl_dm_exness_migrate_3bubbles"
    assert len(r_t2["bubbles"]) == 3


# ------------------------------------------------------------------ #160 §3.3 Thai Typo "ใช้ครับ"


def test_thai_typo_chai_mai_tho_matches_yes_regexes_and_advances_to_partner_id() -> None:
    for word in ("ใช้", "ใช้ครับ", "ใช้คับ", "ใช้ค้าบ", "ใช้ค่ะ", "ใช่คับ", "ใช่ค้าบ", "ใช่ค่ะ"):
        assert bl_lunar.SHORT_YES_RE.match(word), f"SHORT_YES_RE missed {word!r}"
        assert bl_lunar.WALLET_CONFIRM_YES_RE.search(word), f"WALLET_CONFIRM_YES_RE missed {word!r}"

    # Must NOT falsely trigger WALLET_CONFIRM_YES_RE on broker usage sentences
    assert bl_lunar.WALLET_CONFIRM_YES_RE.search("ใช้ XM อยู่ครับ") is None
    assert bl_lunar.WALLET_CONFIRM_YES_RE.search("ใช้โบรกไหนดี") is None

    # Turn-2 "ใช้ครับ" after Turn-1 Exness confirm unlocks full migration steps + standalone partner ID
    dec_t2 = bl_lunar.plan_lunar_turn(
        [
            {"direction": "in", "text": "link partner เอามาจากไหนครับ"},
            {"direction": "out", "text": "สวัสดีครับ สนใจย้ายพาร์ทเนอร์เพื่อขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"},
            {"direction": "in", "text": "ใช้ครับ"},
        ],
        channel_slug="black_liquidity",
        folder="inbox",
    )
    assert dec_t2.action == "reply"
    assert dec_t2.stage == "stage3a_exness_migrate_steps"
    assert len(dec_t2.bubbles) >= 3
    assert "1076642734510546315" in dec_t2.bubbles[-1]


# ------------------------------------------------------------------ #160 §3.2 Partial-Send Detection


def test_browser_partial_send_returns_partial_send_blocked_and_blocks_closing_sent(tmp_path: Path) -> None:
    b = object.__new__(dm_browser.BlDmBrowser)
    b.channel = dm_browser.DEFAULT_CHANNEL
    b.dry_run = False
    b.state_dir = tmp_path
    b.env = {"BL_DM_LIVE": "1"}
    b.send_clicked = False
    b._did_live_send = False
    b._last_blocked_bubbles = ["วางเลขด้านล่างครับ", "1076642734510546315"]
    (tmp_path / "LIVE_APPROVED").write_text("Q-20261230-0001-abcd\n", encoding="utf-8")

    b._open_conversation_by_id = lambda *a, **kw: SimpleNamespace(  # type: ignore[method-assign]
        exists=True,
        handle="boy_trader",
        detail="",
        messages=[],
        click_rung=None,
    )
    b._chat_scope = lambda **kw: (None, True)  # type: ignore[method-assign]
    b._type_and_send_parts = lambda root, parts: 1  # type: ignore[method-assign]

    res = b.reply_conversation(
        "conv_1",
        ["ย้ายพาร์ทเนอร์ Exness ครับ", "วางเลขด้านล่างครับ", "1076642734510546315"],
        folder="requests",
    )
    assert res["status"] == "partial_send_blocked"
    assert res["sent_parts"] == 1
    assert res["total_parts"] == 3
    assert res["unsent_parts"] == ["วางเลขด้านล่างครับ", "1076642734510546315"]

    # Defense CLI must NOT advance stage to closing_sent when partial_send_blocked
    led = dm_ledger.DMLedger(tmp_path / "dm.sqlite3")
    led.upsert_conversation("boy_trader", external_id="conv_1", stage="replied")

    class _PartialBrowser:
        dry_run = False

        def read_conversation(self, cid, **kw):
            msgs = (dm_browser.DmMessage(direction="in", text="link partner เอามาจากไหนครับ", kind="text"),)
            return dm_browser.ThreadState(
                handle="boy_trader",
                exists=True,
                messages=msgs,
                display_name="B.O.¥",
                folder="requests",
            )

        def reply_conversation(self, cid, parts, **kw):
            return {
                "conv_id": cid,
                "handle": "boy_trader",
                "parts": list(parts),
                "sent_parts": 1,
                "total_parts": len(parts),
                "unsent_parts": list(parts[1:]),
                "status": "partial_send_blocked",
            }

        def unblur_and_capture_latest_peer_images(self, *a, **kw):
            return []

    out = dm_cli.run_defense(
        [],
        conv_targets=[{"conv_id": "conv_1", "folder": "requests", "handle": "boy_trader"}],
        ledger=led,
        config={"intents": {}, "brokers": {}},
        browser=_PartialBrowser(),  # type: ignore[arg-type]
        private_vars={},
        live=True,
        engine="lunar",
    )
    assert out is not None

    # Turn-2 Inbox thread sends 4 bubbles; simulated 1/4 partial send must return partial_send_blocked
    # and MUST NOT advance stage to closing_sent or clear needs_human.
    led.upsert_conversation("boy_t2", external_id="conv_2", stage="replied")

    class _PartialT2Browser:
        dry_run = False

        def reply_conversation(self, cid, parts, **kw):
            return {
                "conv_id": cid,
                "handle": "boy_t2",
                "parts": list(parts),
                "sent_parts": 1,
                "total_parts": len(parts),
                "unsent_parts": list(parts[1:]),
                "status": "partial_send_blocked",
            }

    t2_msgs = (
        dm_browser.DmMessage(direction="in", text="link partner เอามาจากไหนครับ", kind="text"),
        dm_browser.DmMessage(
            direction="out",
            text="สวัสดีครับ สนใจย้ายพาร์ทเนอร์เพื่อขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ",
            kind="text",
        ),
        dm_browser.DmMessage(direction="in", text="ใช้ครับ", kind="text"),
    )
    t2_state = dm_browser.ThreadState(
        handle="boy_t2",
        exists=True,
        messages=t2_msgs,
        display_name="B.O.¥",
        folder="inbox",
    )
    t2_out = dm_cli._handle_opened_defense_thread(
        t2_state,
        fallback_handle="boy_t2",
        conv_id="conv_2",
        folder="inbox",
        ledger=led,
        config={"intents": {}, "brokers": {}},
        browser=_PartialT2Browser(),  # type: ignore[arg-type]
        private_vars={},
        live=True,
        engine="lunar",
        standby_seconds=0,
    )
    assert t2_out["action"] == "partial_send_blocked"
    assert t2_out["sent_parts"] == 1
    assert t2_out["total_parts"] >= 3
    assert len(t2_out["unsent_parts"]) >= 2
    row2 = led.get_conversation(user_handle="boy_t2")
    assert row2 is not None and row2["stage"] != "closing_sent"
    assert row2["needs_human"] == 1
    assert "partial_send_blocked:1/" in str(row2["needs_human_reason"])


# ------------------------------------------------------------------ #158 Zero-0700 sompong Group Perms


def test_care_runner_and_case_file_and_bl_dm_never_reset_to_0700(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. care_runner._stage_customer_media keeps 0o750 (never 0o700)
    monkeypatch.setattr(care_runner, "grp", SimpleNamespace(getgrnam=lambda n: SimpleNamespace(gr_gid=1500)))
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda _p: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda **kw: None)
    mdir, _ = care_runner._stage_customer_media(
        [],
        round_slug="r1",
        customer_id="cust1",
        staged_root=tmp_path / "round-media",
    )
    assert (mdir.stat().st_mode & 0o777) == 0o750
    assert (mdir.parent.stat().st_mode & 0o777) == 0o750

    # 2. case_file._own uses fd-safe fstat/fchown/fchmod and skips symlinks
    fchowned: list[tuple[int, int, int]] = []
    monkeypatch.setattr(case_file, "grp", SimpleNamespace(getgrnam=lambda n: SimpleNamespace(gr_gid=1500)))
    monkeypatch.setattr(case_file.os, "geteuid", lambda: 0)
    monkeypatch.setattr(case_file.os, "fchown", lambda fd, uid, gid: fchowned.append((os.fstat(fd).st_ino, uid, gid)))
    target_dir = tmp_path / "cases"
    target_dir.mkdir()
    case_file._own(target_dir, 0o750)
    assert (target_dir.stat().st_mode & 0o777) == 0o750
    assert (target_dir.stat().st_ino, -1, 1500) in fchowned

    victim = tmp_path / "victim.json"
    victim.write_text("{}", encoding="utf-8")
    sym = tmp_path / "sym.json"
    sym.symlink_to(victim)
    fchowned.clear()
    case_file._own(sym, 0o640)
    assert fchowned == []

    # 3. browser._apply_escalation_perms keeps vision_media & subdirs at 0o750/0o710/0o640 (never 0o700)
    monkeypatch.setattr(dm_browser, "grp", SimpleNamespace(getgrnam=lambda n: SimpleNamespace(gr_gid=1500)))
    monkeypatch.setattr(dm_browser.os, "geteuid", lambda: 0)
    monkeypatch.setattr(dm_browser.os, "fchown", lambda *a: None)
    vm_sub = tmp_path / "bl-dm" / "state" / "vision_media" / "conv1"
    vm_sub.mkdir(parents=True)
    img = vm_sub / "dm_peer_img_01.png"
    img.write_bytes(b"png")
    fd = os.open(str(img), os.O_WRONLY)
    try:
        dm_browser._apply_escalation_perms(vm_sub, fd=fd)
    finally:
        os.close(fd)
    assert (vm_sub.stat().st_mode & 0o777) == 0o750
    assert (vm_sub.parent.stat().st_mode & 0o777) == 0o750
    assert (vm_sub.parent.parent.stat().st_mode & 0o777) == 0o710
    assert (img.stat().st_mode & 0o777) == 0o640

    # 4. claim_approved_reply creates 0o750 (never 0o700)
    claim_dir = dm_cli.claim_approved_reply("k1234", tmp_path / "dm_state")
    assert (claim_dir.stat().st_mode & 0o777) == 0o750
    assert (claim_dir.parent.stat().st_mode & 0o777) == 0o750
