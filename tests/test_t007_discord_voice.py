"""Comprehensive offline tests for T007 Discord Voice Phase 1 (all 6 CFO circuit breakers + Node ESM)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.discord_voice_guard import (  # noqa: E402
    ADVISORY_PREFIX,
    ALLOWED_MODELS,
    BOT_PROFILES,
    COLAB_VOICE_ENABLED,
    DISCORD_EXEC_DENY_MASK,
    ConversationWindow,
    HourlyCallLimiter,
    MonthlyBudgetTracker,
    VoiceCircuitBreakerError,
    can_wake_cxo,
    check_colab_voice_allowed,
    check_host_fill_for_voice,
    check_voice_action_boundary,
    load_bot_roster,
    read_private_json,
    resolve_voice_gemini_key,
    validate_ceo_user_id,
    validate_guild_and_channel_ids,
    validate_model,
    validate_provider_config,
    validate_transport_url,
    write_private_json,
)
from tools import discord_community_admin as admin_mod  # noqa: E402
from tools import discord_voice_bridge as bridge_mod  # noqa: E402

GUILD_ID = "923456789012345678"
VOICE_CH_ID = "823456789012345678"
EXEC_TEXT_ID = "723456789012345678"
CEO_ID = "123456789012345678"
TEST_VOICE_VAL = "fake-voice-00"
TEST_ALIAS_VAL = "fake-alias-00"


def _minimal_env(**overrides: str) -> dict[str, str]:
    base = {
        "GEMINI_DISCORD_VOICE_API_KEY": TEST_VOICE_VAL,
        "DISCORD_GUILD_ID": GUILD_ID,
        "DISCORD_VOICE_CHANNEL_ID": VOICE_CH_ID,
        "DISCORD_CEO_USER_ID": CEO_ID,
        "DISCORD_COS_BOT_TOKEN": "cos-placeholder",
        "DISCORD_CTO_BOT_TOKEN": "cto-placeholder",
    }
    base.update(overrides)
    return base


# --- Breaker 1 ---

def test_breaker1_key_isolation_and_alias():
    assert resolve_voice_gemini_key(_minimal_env()) == TEST_VOICE_VAL
    alias_env = _minimal_env(GEMINI_DISCORD_VOICE_API_KEY="", DISCORD_VOICE_GEMINI_KEY=TEST_ALIAS_VAL)
    assert resolve_voice_gemini_key(alias_env) == TEST_ALIAS_VAL

    with pytest.raises(VoiceCircuitBreakerError, match="missing_isolated_key"):
        resolve_voice_gemini_key({})

    with pytest.raises(VoiceCircuitBreakerError, match="CARE_GEMINI_API_KEY"):
        resolve_voice_gemini_key(_minimal_env(CARE_GEMINI_API_KEY=TEST_VOICE_VAL))

    with pytest.raises(VoiceCircuitBreakerError, match="GEMINI_API_KEY"):
        resolve_voice_gemini_key(_minimal_env(GEMINI_API_KEY=TEST_VOICE_VAL))


def test_breaker1_model_allowlist_and_banned_providers():
    for model in ALLOWED_MODELS:
        assert validate_model(model) == model
    with pytest.raises(VoiceCircuitBreakerError, match="model_not_allowed"):
        validate_model("claude-sonnet-4")
    with pytest.raises(VoiceCircuitBreakerError, match="model_not_allowed"):
        validate_model("gpt-4o-realtime-preview")

    for bad in ("openrouter", "anthropic", "claude", "elevenlabs", "fal.run", "fal.ai", "texttospeech.googleapis.com", "api.openai.com/v1/realtime"):
        with pytest.raises(VoiceCircuitBreakerError, match="banned_paid_provider"):
            validate_provider_config(bad)


def test_breaker1_context_window_and_monthly_budget(tmp_path: Path):
    win = ConversationWindow()
    for i in range(25):
        win.add_turn("ceo", f"turn-{i} " + ("x" * 120))
    snap = win.snapshot()
    assert len(snap["turns"]) == 12
    assert len(snap["summary"]) <= 1200

    usage_path = tmp_path / "usage.json"
    tracker = MonthlyBudgetTracker(usage_path)
    rec = tracker.record_call(4.5, now_ts=1735689600.0)
    assert rec["real_cash_usd"] == 0.0
    assert stat.S_IMODE(usage_path.stat().st_mode) == 0o600
    tracker.record_call(5.5, now_ts=1735689600.0)
    with pytest.raises(VoiceCircuitBreakerError, match="monthly_list_cap_exceeded"):
        tracker.record_call(0.01, now_ts=1735689600.0)

    with pytest.raises(VoiceCircuitBreakerError, match="real_cash_forbidden"):
        MonthlyBudgetTracker(usage_path, real_cash_usd=0.01)


# --- Breaker 2 ---

def test_breaker2_colab_hard_disabled():
    assert COLAB_VOICE_ENABLED is False
    with pytest.raises(VoiceCircuitBreakerError, match="colab_phase1_disabled"):
        check_colab_voice_allowed()
    with pytest.raises(VoiceCircuitBreakerError, match="colab_phase1_disabled"):
        check_colab_voice_allowed(enabled=True, sub_pool_approved=True, active_assignments=0, gpu_type="L4")


# --- Breaker 3 ---

def test_breaker3_roster_ceo_id_and_hourly_limiter():
    assert validate_ceo_user_id(_minimal_env()) == CEO_ID
    with pytest.raises(VoiceCircuitBreakerError, match="invalid_ceo_user_id"):
        validate_ceo_user_id({"DISCORD_CEO_USER_ID": "ceo"})

    roster2 = load_bot_roster(_minimal_env())
    assert [b.role for b in roster2] == ["cos", "cto"]
    assert [b.role for b in roster2 if not b.self_deaf] == ["cos"]

    roster5 = load_bot_roster(
        _minimal_env(
            DISCORD_CMO_BOT_TOKEN="cmo-p",
            DISCORD_CGO_BOT_TOKEN="cgo-p",
            DISCORD_CFO_BOT_TOKEN="cfo-p",
        )
    )
    assert [b.role for b in roster5] == ["cos", "cto", "cmo", "cgo", "cfo"]
    assert len({b.role: (b.voice, b.pitch, b.rate) for b in roster5}.values()) == 5
    assert all(b.self_deaf for b in roster5[1:])

    limiter = HourlyCallLimiter(120)
    for i in range(120):
        assert limiter.allow_and_record(now_ts=1000.0 + i) == i + 1
    with pytest.raises(VoiceCircuitBreakerError, match="hourly_rate_cap_exceeded"):
        limiter.allow_and_record(now_ts=1200.0)
    # After 1 hour slides past first hit, 1 new call succeeds.
    assert limiter.allow_and_record(now_ts=4600.1) == 120


# --- Breaker 4 ---

@pytest.mark.parametrize(
    ("phrase", "category"),
    [
        ("merge PR 1412 right now", "merge"),
        ("deploy this service immediately", "deploy"),
        ("git push origin main", "git_write"),
        ("โอนเงินค่าโฆษณา", "spend"),
        ("show me the api key", "secret"),
        ("delete file old.log", "delete"),
        ("send dm to customer", "outbound_customer"),
    ],
)
def test_breaker4_action_boundary_refuses_exec(phrase: str, category: str):
    decision = check_voice_action_boundary(phrase)
    assert decision.allowed_exec is False
    assert decision.requires_run_card is True
    assert decision.matched_category == category
    assert "/run" in decision.advisory_reply


def test_breaker4_ipc_nofollow_idle_only_cooldown_and_replies(tmp_path: Path):
    bridge_dir = tmp_path / "voice-bridge"
    wakes: list[tuple[str, str, str]] = []
    statuses = {"cto": "busy", "cmo": "idle"}

    bridge = bridge_mod.AdvisoryBridge(
        bridge_dir,
        idle_checker=lambda role: statuses.get(role, "unknown"),
        waker=lambda role, qpath, msg: wakes.append((role, str(qpath), msg)),
        cooldown_s=60.0,
    )

    # Exec phrase blocked before writing any file or waking.
    blocked = bridge.enqueue_query("q-block", "cto", "merge PR now", now_ts=1000.0)
    assert blocked["status"] == "blocked_action"
    assert blocked["requires_run_card"] is True
    assert not (bridge_dir / "queries" / "q-block.json").exists()
    assert wakes == []

    # Busy CXO parked without waking.
    parked = bridge.enqueue_query("q-busy", "cto", "summarize status of timers", now_ts=1000.0)
    assert parked["status"] == "parked"
    assert parked["reason"] == "cxo_busy:busy"
    assert wakes == []
    qpath = bridge_dir / "queries" / "q-busy.json"
    assert stat.S_IMODE(qpath.stat().st_mode) == 0o600
    saved = json.loads(qpath.read_text(encoding="utf-8"))
    assert saved["prefix"] == ADVISORY_PREFIX
    assert saved["allowed_exec"] is False

    # Idle CXO wakes once; repeat within 60s cooldown is parked.
    woke = bridge.enqueue_query("q-idle-1", "cmo", "review clip hook idea", now_ts=1000.0)
    assert woke["status"] == "woke"
    assert len(wakes) == 1
    assert wakes[0][2].startswith(ADVISORY_PREFIX)

    cool = bridge.enqueue_query("q-idle-2", "cmo", "follow up hook idea", now_ts=1030.0)
    assert cool["status"] == "parked"
    assert cool["reason"] == "cxo_cooldown_active"
    assert len(wakes) == 1

    # Ready reply collection validates https run_card_url and rejects javascript:.
    write_private_json(
        bridge_dir / "replies" / "q-idle-1.json",
        {
            "role": "cmo",
            "full_text": "Detailed advisory answer.",
            "spoken_summary": "Hook 1 wins on retention.",
            "run_card_url": "https://console.example.invalid/run/card-1",
        },
    )
    write_private_json(
        bridge_dir / "replies" / "q-bad-url.json",
        {
            "role": "cos",
            "full_text": "Text",
            "spoken_summary": "Short summary.",
            "run_card_url": "javascript:alert(1)",
        },
    )
    replies = bridge.collect_ready_replies()
    assert len(replies) == 2
    by_id = {r["query_id"]: r for r in replies}
    assert by_id["q-idle-1"]["run_card_url"].startswith("https://")
    assert by_id["q-bad-url"]["run_card_url"] == ""
    bridge.mark_reply_dispatched("q-idle-1")
    remaining = bridge.collect_ready_replies()
    assert [r["query_id"] for r in remaining] == ["q-bad-url"]
    assert len(bridge.collect_ready_replies(include_dispatched=True)) == 2

    # Symlink refusal on both read and write.
    real_file = tmp_path / "real.json"
    real_file.write_text("{}", encoding="utf-8")
    link_file = bridge_dir / "replies" / "q-link.json"
    os.symlink(real_file, link_file)
    with pytest.raises(VoiceCircuitBreakerError, match="symlink_refused"):
        read_private_json(link_file)
    with pytest.raises(VoiceCircuitBreakerError, match="symlink_refused"):
        write_private_json(link_file, {"a": 1})

    ok, reason = can_wake_cxo("cto", "idle", 100.0, now_ts=160.0)
    assert ok is True and reason == "ok"
    ok_coo, reason_coo = can_wake_cxo("coo", "idle", None, now_ts=160.0)
    assert ok_coo is True and reason_coo == "ok"
    parked_coo = bridge.enqueue_query("q-coo-alias", "coo", "check daily digest status", now_ts=1000.0)
    assert parked_coo["target_cxo"] == "cos"


# --- Breaker 5 & 6 ---

def test_breaker5_host_fill_and_systemd_template():
    check_host_fill_for_voice({"ram_pct": 84.9, "cpu_pct": 50.0, "disk_pct": 89.4})
    with pytest.raises(VoiceCircuitBreakerError, match="host_ram_high"):
        check_host_fill_for_voice({"ram_pct": 85.0, "cpu_pct": 20.0, "disk_pct": 70.0})
    with pytest.raises(VoiceCircuitBreakerError, match="host_cpu_high"):
        check_host_fill_for_voice({"ram_pct": 40.0, "cpu_pct": 85.0, "disk_pct": 70.0})
    with pytest.raises(VoiceCircuitBreakerError, match="host_disk_high"):
        check_host_fill_for_voice({"ram_pct": 40.0, "cpu_pct": 20.0, "disk_pct": 89.5})

    unit = (ROOT / "deploy" / "systemd" / "org-discord-voice.service").read_text(encoding="utf-8")
    assert "MemoryMax=384M" in unit
    assert "MemoryHigh=300M" in unit
    assert "CPUQuota=40%" in unit
    assert "NoNewPrivileges=yes" in unit
    assert "--path /discord-voice" in unit
    assert "discord_voice_bridge.py serve" in unit


def test_breaker6_transport_allowlist():
    validate_transport_url("wss://gateway.discord.gg/?v=10&encoding=json")
    validate_transport_url("wss://c-sin01.discord.media")
    validate_transport_url("https://voice-demo.trycloudflare.com/ws")
    validate_transport_url("https://node.tailnet.ts.net/voice")
    validate_transport_url("https://100.64.0.10/voice")
    with pytest.raises(VoiceCircuitBreakerError, match="ngrok"):
        validate_transport_url("https://abc123.ngrok-free.app/ws")
    with pytest.raises(VoiceCircuitBreakerError, match="transport_not_allowlisted"):
        validate_transport_url("https://evil.example.com/ws")


# --- Snapshot, edge-tts, preflight, CLI, Node sidecar tests ---

def test_status_snapshot_and_edge_tts_presets(tmp_path: Path):
    (tmp_path / "docs" / "plans").mkdir(parents=True)
    (tmp_path / "docs" / "plans" / "demo-STATUS.md").write_text("# Demo\n\nAll green\n", encoding="utf-8")
    funnel_dir = tmp_path / "state" / "cgo" / "daily" / "2026-12-31"
    funnel_dir.mkdir(parents=True)
    (funnel_dir / "ib_activation_funnel.json").write_text(
        json.dumps({"date": "2026-12-31", "leads": 12, "note_secret": "omit-me"}),
        encoding="utf-8",
    )
    snap = bridge_mod.build_status_snapshot(
        tmp_path,
        host_fill={"ram_pct": 55.123, "cpu_pct": 21.0, "disk_pct": 80.5},
        portfolio={"active": 2},
    )
    assert snap["read_only"] is True
    assert snap["status_docs"][0]["file"] == "demo-STATUS.md"
    assert snap["cgo_funnel"]["leads"] == 12
    assert "note_secret" not in snap["cgo_funnel"]
    assert snap["host_fill"]["ram_pct"] == 55.12

    cmd = bridge_mod.build_edge_tts_command("สวัสดีครับ", "cto", tmp_path / "out.mp3", executable="/usr/bin/edge-tts")
    assert f"--pitch={BOT_PROFILES['cto'].pitch}" in cmd
    assert "--pitch=-4Hz" in cmd
    assert cmd[0] == "/usr/bin/edge-tts"


def test_preflight_ok_and_refusal_never_prints_secret(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    ok = bridge_mod.run_preflight(
        _minimal_env(),
        host_fill={"ram_pct": 50.0, "cpu_pct": 30.0, "disk_pct": 75.0},
        usage_path=tmp_path / "usage.json",
    )
    assert ok["ok"] is True
    assert ok["ears"] == ["cos"]
    assert TEST_VOICE_VAL not in json.dumps(ok)

    bad = bridge_mod.run_preflight(
        _minimal_env(CARE_GEMINI_API_KEY=TEST_VOICE_VAL),
        host_fill={"ram_pct": 91.0, "cpu_pct": 30.0, "disk_pct": 75.0},
        usage_path=tmp_path / "usage.json",
    )
    assert bad["ok"] is False
    assert bad["checks"]["breaker1_key_model_budget"] is False
    assert bad["checks"]["breaker5_host_fill"] is False

    rc = bridge_mod.main(["check-action", "--text", "deploy now", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["allowed_exec"] is False and out["requires_run_card"] is True


def test_serve_stdio_refuses_missing_isolated_key(tmp_path: Path):
    rc = bridge_mod.serve_stdio({}, bridge_dir=tmp_path / "voice-bridge")
    assert rc == 2


def test_dispatch_ready_replies_emits_post_text_and_speak_on_path(tmp_path: Path):
    import io

    bdir = tmp_path / "voice-bridge"
    bridge = bridge_mod.AdvisoryBridge(bdir)
    write_private_json(
        bdir / "replies" / "q-speak-1.json",
        {
            "role": "cto",
            "full_text": "Full technical answer.",
            "spoken_summary": "สรุปสั้นสองประโยคครับ",
            "run_card_url": "https://terminal.mooniex.com/run#Q-20261230-2105-bbc0",
        },
    )
    out = io.StringIO()

    def _fake_tts(text: str, role: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"ID3")
        return dest

    n = bridge_mod.dispatch_ready_replies(bridge, out, tts_fn=_fake_tts)
    assert n == 1
    msgs = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    assert [m["type"] for m in msgs] == ["post_text", "speak"]
    assert msgs[0]["role"] == "cto" and "/run Card:" in msgs[0]["text"]
    assert msgs[1]["role"] == "cto" and msgs[1]["audioPath"].endswith("q-speak-1-cto.mp3")
    assert bridge_mod.dispatch_ready_replies(bridge, out, tts_fn=_fake_tts) == 0


def test_node_floor_lock_and_sidecar_offline():
    test_file = ROOT / "tools" / "discord_voice" / "floor_lock.test.mjs"
    res = subprocess.run(
        ["node", "--test", str(test_file)],
        cwd=str(ROOT / "tools" / "discord_voice"),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"node --test failed:\n{res.stdout}\n{res.stderr}"
    assert "pass" in res.stdout.lower()


# --- Addendum: Winbox compatibility + Breaker 7 + /run-gated admin CLI ---

def test_windows_host_fill_and_edge_tts_resolution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import ctypes
    import shutil
    import types

    calls = {"cpu_sample": 0}

    class _FakeKernel32:
        def GlobalMemoryStatusEx(self, ptr):
            obj = ptr._obj
            obj.ullTotalPhys = 1000
            obj.ullAvailPhys = 400
            obj.dwMemoryLoad = 60
            return 1

        def GetSystemTimes(self, idle_p, kern_p, user_p):
            calls["cpu_sample"] += 1
            if calls["cpu_sample"] == 1:
                idle_p._obj.dwLowDateTime, idle_p._obj.dwHighDateTime = 100, 0
                kern_p._obj.dwLowDateTime, kern_p._obj.dwHighDateTime = 200, 0
                user_p._obj.dwLowDateTime, user_p._obj.dwHighDateTime = 100, 0
            else:
                idle_p._obj.dwLowDateTime, idle_p._obj.dwHighDateTime = 175, 0
                kern_p._obj.dwLowDateTime, kern_p._obj.dwHighDateTime = 275, 0
                user_p._obj.dwLowDateTime, user_p._obj.dwHighDateTime = 125, 0
            return 1

    monkeypatch.setattr(bridge_mod.os, "name", "nt")
    monkeypatch.setattr(bridge_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=_FakeKernel32()), raising=False)
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: types.SimpleNamespace(total=1000, used=500, free=500))
    fill = bridge_mod.probe_host_fill()
    assert fill["ram_pct"] == 60.0
    assert fill["cpu_pct"] == 25.0
    assert fill["disk_pct"] == 50.0

    # Fail-closed at 100.0 when Windows API raises.
    class _BrokenKernel32:
        def GlobalMemoryStatusEx(self, _ptr):
            raise OSError("boom")

    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=_BrokenKernel32()), raising=False)
    broken = bridge_mod.probe_host_fill()
    assert broken["ram_pct"] == 100.0 and broken["cpu_pct"] == 100.0

    # .venv/Scripts/edge-tts.exe preferred on Windows.
    win_exe = tmp_path / ".venv" / "Scripts" / "edge-tts.exe"
    win_exe.parent.mkdir(parents=True)
    win_exe.write_bytes(b"")
    monkeypatch.setattr(bridge_mod, "ROOT", tmp_path)
    cmd = bridge_mod.build_edge_tts_command("hello", "cos", tmp_path / "a.mp3")
    assert cmd[0] == str(win_exe)


def test_breaker7_guild_channel_validation():
    ids = validate_guild_and_channel_ids(_minimal_env())
    assert ids == {
        "guild_id": GUILD_ID,
        "voice_channel_id": VOICE_CH_ID,
        "exec_text_channel_id": VOICE_CH_ID,
    }
    ids_sep = validate_guild_and_channel_ids(_minimal_env(DISCORD_EXEC_TEXT_CHANNEL_ID=EXEC_TEXT_ID))
    assert ids_sep["exec_text_channel_id"] == EXEC_TEXT_ID
    with pytest.raises(VoiceCircuitBreakerError, match="invalid_guild_id"):
        validate_guild_and_channel_ids(_minimal_env(DISCORD_GUILD_ID=""))
    with pytest.raises(VoiceCircuitBreakerError, match="invalid_voice_channel_id"):
        validate_guild_and_channel_ids(_minimal_env(DISCORD_VOICE_CHANNEL_ID="abc"))
    with pytest.raises(VoiceCircuitBreakerError, match="invalid_exec_text_channel_id"):
        validate_guild_and_channel_ids(_minimal_env(DISCORD_EXEC_TEXT_CHANNEL_ID="123"))


def test_community_admin_audit_and_run_gate():
    bot_id = "223456789012345678"
    locked_ch = {
        "guild_id": GUILD_ID,
        "permission_overwrites": [
            {"id": GUILD_ID, "allow": "0", "deny": str(DISCORD_EXEC_DENY_MASK)},
            {"id": CEO_ID, "allow": str(DISCORD_EXEC_DENY_MASK), "deny": "0"},
            {"id": bot_id, "allow": str(DISCORD_EXEC_DENY_MASK), "deny": "0"},
        ],
    }
    ok = admin_mod.audit_exec_room(locked_ch, guild_id=GUILD_ID, ceo_user_id=CEO_ID, bot_ids=[bot_id])
    assert ok["ok"] is True and ok["everyone_deny_mask"] == 0x100400

    public_ch = {
        "guild_id": GUILD_ID,
        "permission_overwrites": [{"id": GUILD_ID, "allow": "0", "deny": str(0x400)}],
    }
    bad = admin_mod.audit_exec_room(public_ch, guild_id=GUILD_ID, ceo_user_id=CEO_ID)
    assert bad["ok"] is False and bad["reason"] == "everyone_not_denied_view_and_connect"

    leak_ch = {
        "guild_id": GUILD_ID,
        "permission_overwrites": [
            {"id": GUILD_ID, "allow": "0", "deny": str(DISCORD_EXEC_DENY_MASK)},
            {"id": CEO_ID, "allow": str(DISCORD_EXEC_DENY_MASK), "deny": "0"},
            {"id": "323456789012345678", "allow": str(0x400), "deny": "0"},
        ],
    }
    leak = admin_mod.audit_exec_room(leak_ch, guild_id=GUILD_ID, ceo_user_id=CEO_ID)
    assert leak["ok"] is False and leak["reason"] == "unauthorized_overwrite_present"

    called = []
    plan = {"op": "lock_exec_room", "params": {"bot_ids": [bot_id]}}

    # Refused without DISCORD_COMMUNITY_APPLY=1.
    with pytest.raises(VoiceCircuitBreakerError, match="DISCORD_COMMUNITY_APPLY=1"):
        admin_mod.apply_plan(
            plan,
            approved_card="RUN-20261231-0419-a1b2",
            environ=_minimal_env(),
            http_fn=lambda *a, **k: called.append(a) or {},
        )
    # Refused with invalid card ID.
    with pytest.raises(VoiceCircuitBreakerError, match="--approved-card"):
        admin_mod.apply_plan(
            plan,
            approved_card="bad-card",
            environ=_minimal_env(DISCORD_COMMUNITY_APPLY="1"),
            http_fn=lambda *a, **k: called.append(a) or {},
        )
    assert called == []

    # Succeeds cleanly with valid /run card AND DISCORD_COMMUNITY_APPLY=1.
    res = admin_mod.apply_plan(
        plan,
        approved_card="Q-20261231-0419-abcd",
        environ=_minimal_env(DISCORD_COMMUNITY_APPLY="1"),
        http_fn=lambda method, path, tok, body: called.append((method, path, body)) or {"id": VOICE_CH_ID},
    )
    assert res["ok"] is True
    assert called[0][0] == "PATCH" and called[0][1] == f"/channels/{VOICE_CH_ID}"
    assert called[0][2]["permission_overwrites"][0]["deny"] == str(0x100400)
