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
    GEMINI_API_HOST,
    STT_PROVIDER_POLICY,
    VOICE_SYSTEM_PROMPT,
    ConversationWindow,
    HourlyCallLimiter,
    MonthlyBudgetTracker,
    VoiceCircuitBreakerError,
    can_wake_cxo,
    check_colab_voice_allowed,
    check_host_fill_for_voice,
    check_voice_action_boundary,
    estimate_gemini_cost_usd,
    load_bot_roster,
    read_latency_records,
    read_private_json,
    record_latency_turn,
    resolve_voice_gemini_key,
    sanitize_spoken_thai,
    summarize_latency,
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
    assert "Restart=no" in unit
    assert "RuntimeMaxSec=7200" in unit
    assert "DISCORD_VOICE_NODE_BIN=/opt/node-v22/bin/node" in unit
    assert "RuntimeDirectory=org-discord-voice" in unit
    assert "RuntimeDirectoryMode=0755" in unit
    assert "RuntimeDirectoryPreserve=yes" in unit
    assert "DISCORD_VOICE_PUBLIC_STATUS_PATH=/run/org-discord-voice/status.json" in unit
    assert "[Install]" not in unit
    assert "WantedBy=multi-user.target" not in unit

    runbook = (ROOT / "docs" / "ops" / "t007-discord-voice-phase1.md").read_text(encoding="utf-8")
    assert "enable --now" not in runbook
    assert "systemctl enable" not in runbook
    assert "ci --ignore-scripts --omit=dev" in runbook
    assert "install -d -m 0700 -o root -g root /opt/MoonieXHQ/Agents/Core/state/voice-bridge" in runbook
    assert "visudo -cf" in runbook
    assert "sompong ALL=(root) NOPASSWD: /usr/bin/systemctl start org-discord-voice.service, /usr/bin/systemctl stop org-discord-voice.service, /usr/bin/systemctl is-active org-discord-voice.service" in runbook
    assert "generativelanguage.googleapis.com" in runbook
    assert "in-memory only" in runbook.lower()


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
        check_runtime_deps=False,
    )
    assert ok["ok"] is True
    assert ok["ears"] == ["cos"]
    assert TEST_VOICE_VAL not in json.dumps(ok)

    bad = bridge_mod.run_preflight(
        _minimal_env(CARE_GEMINI_API_KEY=TEST_VOICE_VAL),
        host_fill={"ram_pct": 91.0, "cpu_pct": 30.0, "disk_pct": 75.0},
        usage_path=tmp_path / "usage.json",
        check_runtime_deps=False,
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


# --- T007 Conversation Loop Tests (Ear STT, Brain SSE, Streamed Mouth, On-Demand Stop/Timer, Latency) ---

def _make_wav_bytes(duration_ms: int = 200, sample_rate: int = 16000) -> bytes:
    import io
    import wave

    nframes = int(sample_rate * duration_ms / 1000)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x10\x00" * nframes)
    return buf.getvalue()


def test_stt_uses_isolated_key_records_cost_and_keeps_zero_audio_on_disk(tmp_path: Path):
    usage_path = tmp_path / "usage.json"
    budget = MonthlyBudgetTracker(usage_path)
    limiter = HourlyCallLimiter()
    captured: list[dict] = []

    def _fake_post(url: str, headers: dict, body: dict, timeout_s: float) -> dict:
        captured.append({"url": url, "headers": dict(headers), "body": body})
        return {
            "candidates": [{"content": {"parts": [{"text": "เช็คสถานะวันนี้หน่อย"}]}}],
            "usageMetadata": {
                "promptTokenCount": 50,
                "candidatesTokenCount": 12,
                "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 32}],
            },
        }

    wav = _make_wav_bytes(250)
    res = bridge_mod.transcribe_ceo_audio(
        wav,
        environ=_minimal_env(CARE_GEMINI_API_KEY="other-care-key"),
        budget=budget,
        limiter=limiter,
        post_json_fn=_fake_post,
        now_ts=1735689600.0,
    )
    assert res["text"] == "เช็คสถานะวันนี้หน่อย"
    assert res["provider"] == STT_PROVIDER_POLICY["provider"]
    assert res["destination"] == GEMINI_API_HOST
    assert res["audio_retained"] is False
    assert res["cost_usd"] > 0
    assert captured[0]["url"].startswith(f"https://{GEMINI_API_HOST}/v1beta/models/")
    assert TEST_VOICE_VAL not in captured[0]["url"]
    assert captured[0]["headers"]["x-goog-api-key"] == TEST_VOICE_VAL
    # Zero audio files written to disk; only usage.json exists.
    files = sorted(p.name for p in tmp_path.rglob("*") if p.is_file())
    assert files == ["usage.json"]
    saved_usage = read_private_json(usage_path)
    assert saved_usage is not None and saved_usage["calls"] == 1 and saved_usage["real_cash_usd"] == 0.0


def test_brain_sse_rule8_prompt_action_block_and_end_to_end_turn(tmp_path: Path):
    import base64
    import io

    bdir = tmp_path / "voice-bridge"
    budget = MonthlyBudgetTracker(bdir / "usage.json")
    limiter = HourlyCallLimiter()
    win = ConversationWindow()
    bridge = bridge_mod.AdvisoryBridge(bdir)
    out = io.StringIO()
    seen_bodies: list[dict] = []

    def _fake_stream(_url: str, headers: dict, body: dict, _timeout_s: float):
        assert headers["x-goog-api-key"] == TEST_VOICE_VAL
        seen_bodies.append(body)
        yield {"candidates": [{"content": {"parts": [{"text": "**สถานะ** ปกติดีครับ — "}]}}]}
        yield {
            "candidates": [{"content": {"parts": [{"text": "ดิสก์อยู่ที่ 80% https://example.com"}]}}],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 20},
        }

    # Action boundary refuses merge before calling LLM.
    blocked = bridge_mod.stream_voice_answer(
        "merge PR 1433 right now",
        {"read_only": True},
        context_window=win,
        environ=_minimal_env(),
        budget=budget,
        limiter=limiter,
        stream_post_fn=_fake_stream,
    )
    assert blocked["blocked_action"] is True
    assert seen_bodies == []

    # Normal utterance flows through STT -> Brain SSE -> streamed edge-tts -> latency log.
    def _fake_stt(_audio_bytes: bytes, **_kwargs) -> dict:
        return {"text": "สรุปสถานะหน่อยครับ", "stt_ms": 115.0}

    def _fake_tts_chunks(_text: str, _role: str):
        yield b"chunk1"
        yield b"chunk2"

    res = bridge_mod.process_ceo_utterance(
        {
            "type": "ceo_utterance",
            "turnId": "t-e2e-1",
            "eosTsMs": 1700000001000,
            "mimeType": "audio/wav",
            "audioB64": base64.b64encode(_make_wav_bytes(200)).decode("ascii"),
        },
        out_stream=out,
        bridge=bridge,
        context_window=win,
        budget=budget,
        limiter=limiter,
        latency_path=bdir / "latency.jsonl",
        snapshot={"read_only": True, "host_fill": {"disk_pct": 80.0}},
        environ=_minimal_env(),
        stt_fn=_fake_stt,
        llm_fn=lambda text, snap, **kw: bridge_mod.stream_voice_answer(
            text, snap, stream_post_fn=_fake_stream, **kw
        ),
        tts_stream_fn=lambda text, role, turn_id, stream, **kw: bridge_mod.stream_edge_tts_to_sidecar(
            text, role, turn_id, stream, chunk_iter_fn=_fake_tts_chunks, **kw
        ),
        finalize_immediately=True,
    )
    assert res["ok"] is True
    assert len(seen_bodies) == 1
    assert seen_bodies[0]["system_instruction"]["parts"][0]["text"] == VOICE_SYSTEM_PROMPT
    assert "*" not in res["spoken_text"] and "—" not in res["spoken_text"] and "https://" not in res["spoken_text"]
    assert sanitize_spoken_thai("• **โอเค** — ดูที่ https://x.invalid ครับ") == "โอเค ดูที่ ครับ"
    assert estimate_gemini_cost_usd("gemini-2.5-flash-lite", audio_seconds=2.0, output_chars=60) > 0

    msgs = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    assert [m["type"] for m in msgs] == [
        "post_text",
        "speak_stream_start",
        "speak_stream_chunk",
        "speak_stream_chunk",
        "speak_stream_end",
    ]
    # Zero audio files left on disk.
    assert [p.suffix for p in bdir.rglob("*") if p.is_file() and p.suffix in (".wav", ".mp3")] == []


def test_crash_safe_stop_works_when_sidecar_already_crashed(tmp_path: Path):
    bdir = tmp_path / "voice-bridge"
    tts_dir = bdir / "tts"
    tts_dir.mkdir(parents=True)
    stale_mp3 = tts_dir / "old.mp3"
    stale_mp3.write_bytes(b"tmp")
    mgr = bridge_mod.VoiceSessionManager(bdir)
    expected_ids = {
        999001: {"pid": 999001, "start_time": "1001", "cmdline": "python discord_voice_bridge.py serve"},
        999002: {"pid": 999002, "start_time": "1002", "cmdline": "/opt/node-v22/bin/node sidecar.mjs"},
    }
    mgr.mark_active(
        pid=999001,
        sidecar_pid=999002,
        max_session_s=600,
        auto_leave_grace_s=30,
        identity_fn=lambda p: expected_ids.get(p),
    )

    alive_set = {999001}  # sidecar 999002 already crashed/dead!
    killed: list[tuple[int, int]] = []

    def _fake_alive(pid: int | None) -> bool:
        return pid in alive_set

    def _fake_kill(pid: int, sig: int) -> None:
        killed.append((pid, sig))
        if pid == 999002:
            raise ProcessLookupError("sidecar crashed")
        alive_set.discard(pid)

    res = mgr.stop_session(
        reason="sidecar_crashed_stop",
        use_systemctl=False,
        kill_fn=_fake_kill,
        alive_fn=_fake_alive,
        identity_fn=lambda p: expected_ids.get(p),
        sleep_fn=lambda _s: None,
    )
    assert res["ok"] is True
    assert res["state"] == "stopped"
    assert res["sidecar_was_alive"] is False
    assert res["bridge_was_alive"] is True
    assert res["bridge_signaled"] is True
    assert res["bridge_identity_mismatch"] is False
    assert res["ram_returned"] is True
    assert not stale_mp3.exists()
    assert mgr.status(alive_fn=_fake_alive)["state"] == "stopped"


def test_item4_stop_refuses_recycled_pid_identity_mismatch(tmp_path: Path):
    bdir = tmp_path / "voice-bridge"
    mgr = bridge_mod.VoiceSessionManager(bdir)
    orig_ids = {
        777001: {"pid": 777001, "start_time": "111", "cmdline": "python discord_voice_bridge.py serve"},
        777002: {"pid": 777002, "start_time": "222", "cmdline": "/opt/node-v22/bin/node sidecar.mjs"},
    }
    mgr.mark_active(
        pid=777001,
        sidecar_pid=777002,
        max_session_s=600,
        auto_leave_grace_s=30,
        identity_fn=lambda p: orig_ids.get(p),
    )

    # Simulate recycled PIDs belonging to unrelated root / C-level processes!
    recycled_ids = {
        777001: {"pid": 777001, "start_time": "999", "cmdline": "claude --resume cto"},
        777002: {"pid": 777002, "start_time": "222", "cmdline": "systemd-journald"},
    }
    killed: list[tuple[int, int]] = []
    res = mgr.stop_session(
        reason="manual_stop",
        use_systemctl=False,
        kill_fn=lambda p, s: killed.append((p, s)),
        alive_fn=lambda p: p in recycled_ids,
        identity_fn=lambda p: recycled_ids.get(p),
        sleep_fn=lambda _s: None,
    )
    assert res["ok"] is True
    assert res["state"] == "stopped"
    assert killed == []
    assert res["bridge_identity_mismatch"] is True
    assert res["sidecar_identity_mismatch"] is True
    assert bridge_mod._read_proc_identity(os.getpid()) is not None


def test_independent_max_session_timer_and_ceo_left_auto_stop(tmp_path: Path):
    import io
    import threading
    import time

    class _HungSidecar:
        pid = 888001

        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self._closed = threading.Event()
            self.returncode: int | None = None
            self.terminated = False

            class _SilentStdout:
                def __init__(self, evt: threading.Event) -> None:
                    self._evt = evt

                def __iter__(self):
                    return self

                def __next__(self):
                    self._evt.wait(timeout=5.0)
                    raise StopIteration

            self.stdout = _SilentStdout(self._closed)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15
            self._closed.set()

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.terminate()

    # 1. Hung sidecar emitting zero bytes is stopped by independent Python max-session timer.
    bdir1 = tmp_path / "b1"
    hung = _HungSidecar()
    t0 = time.monotonic()
    res1 = bridge_mod.supervise_sidecar(
        hung,
        bridge_dir=bdir1,
        max_session_s=0.15,
        auto_leave_grace_s=10.0,
        poll_interval_s=0.02,
    )
    elapsed = time.monotonic() - t0
    assert res1["stop_reason"] == "max_session_reached"
    assert hung.terminated is True
    assert elapsed < 2.0
    st1 = read_private_json(bdir1 / "session.json")
    assert st1 is not None and st1["state"] == "stopped" and st1["stop_reason"] == "max_session_reached"

    # 2. ceo_left triggers auto-stop after grace window.
    class _CeoLeftSidecar:
        pid = 888002

        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(json.dumps({"type": "ceo_left", "userId": CEO_ID}) + "\n")
            self.returncode: int | None = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.returncode = -9

    bdir2 = tmp_path / "b2"
    left_proc = _CeoLeftSidecar()
    res2 = bridge_mod.supervise_sidecar(
        left_proc,
        bridge_dir=bdir2,
        max_session_s=5.0,
        auto_leave_grace_s=0.08,
        poll_interval_s=0.02,
    )
    assert res2["stop_reason"] == "ceo_left_auto_stop"
    assert "shutdown" in left_proc.stdin.getvalue()


def test_latency_log_numeric_only_and_median_p95_over_25_turns(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    lpath = tmp_path / "latency.jsonl"
    for i in range(25):
        record_latency_turn(
            lpath,
            {
                "turn_id": f"turn-{i:02d}",
                "role": "cos",
                "model": "gemini-2.5-flash-lite",
                "eos_ts_ms": 1700000000000 + i * 1000,
                "stt_ms": 100 + i * 10,
                "llm_first_token_ms": 200 + i * 5,
                "first_audio_ms": 270 + i * 3,
                "played_ms": 600 + i * 20,
                "total_ms": 600 + i * 20,
                # Attempted private fields must be stripped and never persisted.
                "text": "SECRET_TRANSCRIPT_DO_NOT_LOG",
                "audioB64": "U0VDUkVUX0FVRElP",
                "api_key": "SECRET_TOKEN",
            },
        )
    raw = lpath.read_text(encoding="utf-8")
    assert "SECRET_TRANSCRIPT_DO_NOT_LOG" not in raw
    assert "U0VDUkVUX0FVRElP" not in raw
    assert "SECRET_TOKEN" not in raw
    assert stat.S_IMODE(lpath.stat().st_mode) == 0o600

    summary = summarize_latency(read_latency_records(lpath))
    assert summary["count"] == 25
    assert summary["meets_target_20_turns"] is True
    assert summary["stages"]["stt_ms"]["median_ms"] == 220.0
    assert summary["stages"]["first_audio_ms"]["median_ms"] == 306.0
    assert summary["stages"]["played_ms"]["p95_ms"] == 1056.0

    rc = bridge_mod.main(["latency-report", "--bridge-dir", str(tmp_path), "--json"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["count"] == 25
    assert cli_out["stages"]["stt_ms"]["p95_ms"] == 328.0


# --- CTO #1439 Review Regression Tests (Items 3, 5, 6, 8, 9, 10, 11) ---

def test_item3_http_503_and_tts_error_keep_room_open_and_release_floor(tmp_path: Path):
    import io
    import threading
    import urllib.error

    fallback_done = threading.Event()

    class _ScriptedSidecar:
        pid = 888101

        def __init__(self, lines: list[str]) -> None:
            self.stdin = io.StringIO()
            self._lines = list(lines)
            self.returncode: int | None = None
            self._done = threading.Event()

            class _Out:
                def __init__(self, items: list[str], done: threading.Event) -> None:
                    self._items = items
                    self._done = done

                def __iter__(self):
                    return self

                def __next__(self):
                    if self._items:
                        # The next utterance cancels the failed turn, and a cancelled turn stays
                        # silent, so hold it back until the fallback line has been spoken.
                        if len(self._items) == 1:
                            fallback_done.wait(timeout=1.0)
                        return self._items.pop(0)
                    self._done.wait(timeout=0.35)
                    raise StopIteration

            self.stdout = _Out(self._lines, self._done)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0
            self._done.set()

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminate()

    calls: list[str] = []
    fallback_spoken: list[str] = []
    seen_turn2 = threading.Event()

    def _flaky_utterance(msg, out_stream, _active, _cancel, write_lock):
        tid = msg["turnId"]
        calls.append(tid)
        if tid == "turn-503":
            raise urllib.error.HTTPError(
                "https://generativelanguage.googleapis.com/v1beta/x", 503, "Service Unavailable", {}, None
            )
        seen_turn2.set()
        out_stream.write(json.dumps({"type": "turn2_ok", "turnId": tid}) + "\n")

    def _fake_tts(text, role, turn_id, out_stream, cancel_event=None, write_lock=None):
        fallback_spoken.append(text)
        bridge_mod._emit_jsonl(out_stream, {"type": "fallback_spoken", "turnId": turn_id}, write_lock=write_lock)
        fallback_done.set()
        return {"first_audio_ms": 10.0, "chunks": 1, "bytes": 5, "cancelled": False}

    sidecar = _ScriptedSidecar([
        json.dumps({"type": "ceo_utterance", "turnId": "turn-503", "text": "hello"}) + "\n",
        json.dumps({"type": "ceo_utterance", "turnId": "turn-2", "text": "still there"}) + "\n",
    ])
    bridge_mod.supervise_sidecar(
        sidecar,
        bridge_dir=tmp_path / "b-err",
        max_session_s=2.0,
        poll_interval_s=0.02,
        utterance_fn=_flaky_utterance,
        tts_stream_fn=_fake_tts,
    )
    assert seen_turn2.is_set()
    assert sorted(calls) == ["turn-2", "turn-503"]
    assert len(fallback_spoken) == 1
    out_msgs = [json.loads(ln) for ln in sidecar.stdin.getvalue().splitlines() if ln.strip()]
    assert any(m["type"] == "speak_stream_cancel" and m["turnId"] == "turn-503" for m in out_msgs)
    assert any(m["type"] == "fallback_spoken" for m in out_msgs)

    # Also verify mid-stream edge-tts error emits speak_stream_cancel to release floor.
    tts_out = io.StringIO()

    def _broken_iter(_text: str, _role: str):
        yield b"part1"
        raise RuntimeError("tts_socket_reset")

    with pytest.raises(RuntimeError, match="tts_socket_reset"):
        bridge_mod.stream_edge_tts_to_sidecar("สวัสดี", "cos", "t-tts-err", tts_out, chunk_iter_fn=_broken_iter)
    tts_msgs = [json.loads(ln) for ln in tts_out.getvalue().splitlines() if ln.strip()]
    assert tts_msgs[0]["type"] == "speak_stream_start"
    assert tts_msgs[-1]["type"] == "speak_stream_cancel"


def test_item5_start_and_stop_drive_systemd_unit(tmp_path: Path):
    import types

    calls: list[list[str]] = []
    bdir = tmp_path / "b-sys"
    pub = tmp_path / "run" / "status.json"
    mgr = bridge_mod.VoiceSessionManager(bdir, public_status_path=pub)

    def _fake_systemctl(cmd, **_kw):
        calls.append(list(cmd))
        if cmd[-2] == "start":
            mgr.write_public_status("active", session_id="vs-1")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[-2] == "is-active":
            return types.SimpleNamespace(returncode=0, stdout="active\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    s_res = mgr.start_session(
        euid_fn=lambda: 0,
        systemctl_fn=_fake_systemctl,
        poll_interval_s=0.01,
        sleep_fn=lambda _s: None,
    )
    assert s_res["ok"] is True
    assert s_res["state"] == "active"
    assert calls[0] == ["/usr/bin/systemctl", "start", "org-discord-voice.service"]
    assert calls[1] == ["/usr/bin/systemctl", "is-active", "org-discord-voice.service"]

    st_res = mgr.stop_session(euid_fn=lambda: 0, systemctl_fn=_fake_systemctl)
    assert st_res["ok"] is True
    assert calls[2] == ["/usr/bin/systemctl", "stop", "org-discord-voice.service"]


def test_item6_preflight_checks_node_v22_modules_and_ffmpeg(tmp_path: Path):
    import types

    # Create fake node_modules with all required packages.
    nm = tmp_path / "tools" / "discord_voice" / "node_modules"
    for pkg in ("@discordjs/voice", "@snazzah/davey", "discord.js", "opusscript", "prism-media"):
        (nm / pkg).mkdir(parents=True)

    # Node v20 rejected.
    bad_node = bridge_mod.run_preflight(
        _minimal_env(),
        host_fill={"ram_pct": 50.0, "cpu_pct": 30.0, "disk_pct": 75.0},
        usage_path=tmp_path / "u1.json",
        check_runtime_deps=True,
        sidecar_root=tmp_path,
        node_bin="/usr/bin/node",
        runner=lambda *_a, **_k: types.SimpleNamespace(returncode=0, stdout="v20.20.2\n"),
        which_fn=lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    assert bad_node["ok"] is False
    assert any("node_version_too_old" in e for e in bad_node["errors"])

    # Missing ffmpeg rejected.
    bad_ff = bridge_mod.run_preflight(
        _minimal_env(),
        host_fill={"ram_pct": 50.0, "cpu_pct": 30.0, "disk_pct": 75.0},
        usage_path=tmp_path / "u2.json",
        check_runtime_deps=True,
        sidecar_root=tmp_path,
        node_bin="/opt/node-v22/bin/node",
        runner=lambda *_a, **_k: types.SimpleNamespace(returncode=0, stdout="v22.11.0\n"),
        which_fn=lambda _name: None,
    )
    if not Path("/usr/bin/ffmpeg").exists():
        assert bad_ff["ok"] is False

    # Missing opusscript rejected.
    import shutil
    shutil.rmtree(nm / "opusscript")
    bad_pkg = bridge_mod.run_preflight(
        _minimal_env(),
        host_fill={"ram_pct": 50.0, "cpu_pct": 30.0, "disk_pct": 75.0},
        usage_path=tmp_path / "u3.json",
        check_runtime_deps=True,
        sidecar_root=tmp_path,
        node_bin="/opt/node-v22/bin/node",
        runner=lambda *_a, **_k: types.SimpleNamespace(returncode=0, stdout="v22.11.0\n"),
        which_fn=lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    assert bad_pkg["ok"] is False
    assert any("opusscript" in e for e in bad_pkg["errors"])

    # Restore opusscript -> passes all checks.
    (nm / "opusscript").mkdir(parents=True)
    good = bridge_mod.run_preflight(
        _minimal_env(),
        host_fill={"ram_pct": 50.0, "cpu_pct": 30.0, "disk_pct": 75.0},
        usage_path=tmp_path / "u4.json",
        check_runtime_deps=True,
        sidecar_root=tmp_path,
        node_bin="/opt/node-v22/bin/node",
        runner=lambda *_a, **_k: types.SimpleNamespace(returncode=0, stdout="v22.11.0\n"),
        which_fn=lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    assert good["ok"] is True
    assert good["node_version"] == "v22.11.0"


def test_item8_barge_in_cancels_in_flight_llm_and_drops_stale_answer(tmp_path: Path):
    import io
    import threading

    cancel_seen = threading.Event()
    started = threading.Event()

    class _BargeSidecar:
        pid = 888201

        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self.returncode: int | None = None
            self._q = [
                json.dumps({"type": "ceo_utterance", "turnId": "t-barge", "text": "status"}) + "\n",
            ]
            self._done = threading.Event()

            class _Out:
                def __init__(self, owner: _BargeSidecar) -> None:
                    self._owner = owner

                def __iter__(self):
                    return self

                def __next__(self):
                    if self._owner._q:
                        return self._owner._q.pop(0)
                    # Emit ceo_speaking_start while turn 1 worker is blocked inside LLM!
                    if started.wait(timeout=1.0) and not cancel_seen.is_set():
                        return json.dumps({"type": "ceo_speaking_start", "userId": CEO_ID}) + "\n"
                    self._owner._done.wait(timeout=0.3)
                    raise StopIteration

            self.stdout = _Out(self)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0
            self._done.set()

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminate()

    dropped: list[bool] = []

    def _slow_turn(msg, out_stream, _active, cancel_event, write_lock):
        started.set()
        if cancel_event.wait(timeout=1.0):
            cancel_seen.set()
            dropped.append(True)
            return {"ok": True, "dropped_barge_in": True}
        bridge_mod._emit_jsonl(out_stream, {"type": "post_text", "role": "cos", "text": "STALE"}, write_lock=write_lock)
        return {"ok": True}

    sc = _BargeSidecar()
    bridge_mod.supervise_sidecar(
        sc,
        bridge_dir=tmp_path / "b-barge",
        max_session_s=2.0,
        poll_interval_s=0.02,
        utterance_fn=_slow_turn,
    )
    assert cancel_seen.is_set()
    assert dropped == [True]
    assert "STALE" not in sc.stdin.getvalue()


def test_item9_ceo_joined_cancels_ceo_left_auto_stop_timer(tmp_path: Path):
    import io
    import threading
    import time

    class _RejoinSidecar:
        pid = 888301

        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self.returncode: int | None = None
            self._stage = 0
            self._done = threading.Event()

            class _Out:
                def __init__(self, owner: _RejoinSidecar) -> None:
                    self._owner = owner

                def __iter__(self):
                    return self

                def __next__(self):
                    if self._owner._stage == 0:
                        self._owner._stage = 1
                        return json.dumps({"type": "ceo_left", "userId": CEO_ID}) + "\n"
                    if self._owner._stage == 1:
                        self._owner._stage = 2
                        time.sleep(0.05)
                        return json.dumps({"type": "ceo_joined", "userId": CEO_ID}) + "\n"
                    self._owner._done.wait(timeout=0.35)
                    raise StopIteration

            self.stdout = _Out(self)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0
            self._done.set()

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminate()

    sc = _RejoinSidecar()
    res = bridge_mod.supervise_sidecar(
        sc,
        bridge_dir=tmp_path / "b-rejoin",
        max_session_s=0.32,
        auto_leave_grace_s=0.12,
        poll_interval_s=0.02,
    )
    # Rejoined before grace expired -> did NOT stop on ceo_left_auto_stop!
    assert res["stop_reason"] == "max_session_reached"


def test_item10_gemini35_default_thoughts_cost_and_thinking_config(tmp_path: Path):
    assert ALLOWED_MODELS[0] == "gemini-3.5-flash-lite"
    assert "gemini-3-flash" not in ALLOWED_MODELS
    with pytest.raises(VoiceCircuitBreakerError, match="model_not_allowed"):
        validate_model("gemini-3-flash")

    # thoughtsTokenCount billed at output rate ($2.50 / 1M on gemini-3.5-flash-lite).
    cost = estimate_gemini_cost_usd(
        "gemini-3.5-flash-lite",
        input_tokens=1_000_000,
        output_tokens=100_000,
        thoughts_tokens=900_000,
    )
    assert cost == 2.8

    captured: list[dict] = []

    def _fake_stream(_url, _headers, body, _timeout_s):
        captured.append(body)
        yield {
            "candidates": [{"content": {"parts": [{"text": "สวัสดีครับ"}]}}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10, "thoughtsTokenCount": 90},
        }

    budget = MonthlyBudgetTracker(tmp_path / "u.json")
    res = bridge_mod.stream_voice_answer(
        "สถานะเป็นไง",
        {"read_only": True},
        environ=_minimal_env(),
        budget=budget,
        stream_post_fn=_fake_stream,
    )
    assert res["model"] == "gemini-3.5-flash-lite"
    assert captured[0]["generationConfig"]["maxOutputTokens"] >= 512
    assert captured[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert res["cost_usd"] == round((100 * 0.30 + 100 * 2.50) / 1_000_000.0, 6)


def test_item11_sidecar_env_excludes_gemini_key_and_unrelated_secrets():
    full_env = _minimal_env(
        CARE_GEMINI_API_KEY="care-secret",
        GEMINI_API_KEY="default-secret",
        ORG_DB_URL="postgres://secret",
        INFISICAL_TOKEN="inf-secret",
        DISCORD_VOICE_SILENCE_MS="700",
    )
    clean = bridge_mod.build_sidecar_env(full_env)
    assert clean["DISCORD_COS_BOT_TOKEN"] == "cos-placeholder"
    assert clean["DISCORD_CEO_USER_ID"] == CEO_ID
    assert clean["DISCORD_VOICE_SILENCE_MS"] == "700"
    assert "GEMINI_DISCORD_VOICE_API_KEY" not in clean
    assert "CARE_GEMINI_API_KEY" not in clean
    assert "GEMINI_API_KEY" not in clean
    assert "ORG_DB_URL" not in clean
    assert "INFISICAL_TOKEN" not in clean


# --- Follow-up PR tests (start waits, sompong sudo -n, public status 0644, TTS outside write_lock) ---

def test_followup_start_waits_for_preflight_failure_and_timeout(tmp_path: Path):
    import types

    bdir = tmp_path / "b-wait"
    pub = tmp_path / "run" / "status.json"
    mgr = bridge_mod.VoiceSessionManager(bdir, public_status_path=pub)

    # Preflight fails after systemd forks -> start returns ok: False with safe error codes.
    def _fail_after_fork(cmd, **_kw):
        if cmd[-2] == "start":
            mgr.write_public_status("starting", preflight_errors=[])
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[-2] == "is-active":
            mgr.write_public_status(
                "preflight_failed",
                preflight_errors=["missing_isolated_key: set GEMINI_DISCORD_VOICE_API_KEY", "host_disk_high: 90.1%"],
            )
            return types.SimpleNamespace(returncode=3, stdout="failed\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    res = mgr.start_session(
        wait_s=1.0,
        poll_interval_s=0.01,
        euid_fn=lambda: 0,
        systemctl_fn=_fail_after_fork,
        sleep_fn=lambda _s: None,
    )
    assert res["ok"] is False
    assert res["reason"] == "preflight_failed"
    assert res["errors"] == ["missing_isolated_key", "host_disk_high"]

    # Timeout if unit stays activating without reporting active.
    pub2 = tmp_path / "run2" / "status.json"
    mgr2 = bridge_mod.VoiceSessionManager(tmp_path / "b-wait2", public_status_path=pub2)
    t_now = [0.0]

    def _tick():
        t_now[0] += 0.2
        return t_now[0]

    def _stuck_activating(cmd, **_kw):
        if cmd[-2] == "start":
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        return types.SimpleNamespace(returncode=3, stdout="activating\n", stderr="")

    res2 = mgr2.start_session(
        wait_s=0.5,
        poll_interval_s=0.01,
        euid_fn=lambda: 0,
        systemctl_fn=_stuck_activating,
        monotonic_fn=_tick,
        sleep_fn=lambda _s: None,
    )
    assert res2["ok"] is False
    assert res2["reason"] == "start_timeout"


def test_followup_nonroot_sompong_uses_sudo_n_and_public_status_is_0644_nonsecret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import types
    from lib.discord_voice_guard import write_public_status_json

    pub = tmp_path / "run" / "status.json"
    saved = write_public_status_json(
        pub,
        {
            "state": "preflight_failed",
            "unit": "org-discord-voice.service",
            "preflight_errors": ["missing_isolated_key: secret-detail-must-not-leak"],
            "GEMINI_DISCORD_VOICE_API_KEY": "must-strip",
            "api_key": "must-strip",
        },
    )
    assert stat.S_IMODE(pub.stat().st_mode) == 0o644
    assert "must-strip" not in pub.read_text(encoding="utf-8")
    assert "secret-detail-must-not-leak" not in pub.read_text(encoding="utf-8")
    assert saved["preflight_errors"] == ["missing_isolated_key"]

    bdir = tmp_path / "private-bridge"
    mgr = bridge_mod.VoiceSessionManager(bdir, public_status_path=pub)
    calls: list[list[str]] = []

    def _fake_sc(cmd, **_kw):
        calls.append(list(cmd))
        if cmd[-2] == "start":
            mgr.write_public_status("active", session_id="vs-cos")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[-2] == "is-active":
            return types.SimpleNamespace(returncode=0, stdout="active\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    s_res = mgr.start_session(
        euid_fn=lambda: 994,
        systemctl_fn=_fake_sc,
        poll_interval_s=0.01,
        sleep_fn=lambda _s: None,
    )
    assert s_res["ok"] is True
    assert calls[0] == ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "start", "org-discord-voice.service"]
    assert calls[1] == ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "is-active", "org-discord-voice.service"]

    # Simulate 0700 root-only session.json raising PermissionError for sompong (uid 994).
    orig_read = bridge_mod.read_private_json

    def _deny_session(path: Path):
        if Path(path) == mgr.session_path:
            raise PermissionError("Permission denied")
        return orig_read(path)

    monkeypatch.setattr(bridge_mod, "read_private_json", _deny_session)
    assert mgr.status(euid_fn=lambda: 994, systemctl_fn=_fake_sc)["state"] == "active"
    st_res = mgr.stop_session(euid_fn=lambda: 994, systemctl_fn=_fake_sc)
    assert st_res["ok"] is True
    assert calls[3] == ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "stop", "org-discord-voice.service"]


def test_followup_serve_stdio_writes_preflight_error_codes_to_public_status(tmp_path: Path):
    pub = tmp_path / "run" / "status.json"
    rc = bridge_mod.serve_stdio({}, bridge_dir=tmp_path / "b", public_status_path=pub)
    assert rc == 2
    saved = read_private_json(pub)
    assert saved is not None
    assert saved["state"] == "preflight_failed"
    assert "missing_isolated_key" in saved["preflight_errors"]


def test_followup_dispatch_ready_replies_runs_tts_outside_write_lock(tmp_path: Path):
    import io
    import threading

    bdir = tmp_path / "b-lock"
    bridge = bridge_mod.AdvisoryBridge(bdir)
    write_private_json(
        bdir / "replies" / "q-lock-1.json",
        {
            "role": "cto",
            "full_text": "Advisory reply.",
            "spoken_summary": "สั้นๆ ครับ",
        },
    )
    out = io.StringIO()
    lock = threading.Lock()
    lock_held_during_tts: list[bool] = []

    def _probe_tts(_text: str, _role: str, dest: Path) -> Path:
        lock_held_during_tts.append(lock.locked())
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"ID3")
        return dest

    n = bridge_mod.dispatch_ready_replies(bridge, out, tts_fn=_probe_tts, write_lock=lock)
    assert n == 1
    assert lock_held_during_tts == [False]
    msgs = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
    assert [m["type"] for m in msgs] == ["post_text", "speak"]

    # Inside supervise_sidecar, slow reply TTS must NOT block ceo_speaking_start barge-in.
    tts_started = threading.Event()
    release_tts = threading.Event()
    barge_seen = threading.Event()
    write_private_json(
        bdir / "replies" / "q-slow-1.json",
        {
            "role": "cos",
            "full_text": "Slow reply.",
            "spoken_summary": "รอเสียงครับ",
        },
    )

    class _SlowReplySidecar:
        pid = 888401

        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self.returncode: int | None = None
            self._step = 0
            self._done = threading.Event()

            class _Out:
                def __init__(self, owner: _SlowReplySidecar) -> None:
                    self._owner = owner

                def __iter__(self):
                    return self

                def __next__(self):
                    if self._owner._step == 0:
                        self._owner._step = 1
                        return json.dumps({"type": "ready"}) + "\n"
                    if self._owner._step == 1:
                        self._owner._step = 2
                        assert tts_started.wait(timeout=1.0)
                        return json.dumps({"type": "ceo_utterance", "turnId": "t-slow-bg", "text": "status"}) + "\n"
                    if self._owner._step == 2:
                        self._owner._step = 3
                        assert turn_started.wait(timeout=1.0)
                        return json.dumps({"type": "ceo_speaking_start", "userId": CEO_ID}) + "\n"
                    self._owner._done.wait(timeout=0.5)
                    raise StopIteration

            self.stdout = _Out(self)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0
            self._done.set()

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminate()

    turn_started = threading.Event()

    def _blocking_reply_tts(_text: str, _role: str, dest: Path) -> Path:
        tts_started.set()
        release_tts.wait(timeout=1.0)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"ID3")
        return dest

    def _barge_turn(_msg, _out, _active, cancel_event, _lock):
        turn_started.set()
        if cancel_event.wait(timeout=1.0):
            barge_seen.set()

    sc = _SlowReplySidecar()
    res_box: dict = {}

    def _run_sup():
        res_box["res"] = bridge_mod.supervise_sidecar(
            sc,
            bridge_dir=bdir,
            max_session_s=0.6,
            poll_interval_s=0.02,
            reply_tts_fn=_blocking_reply_tts,
            utterance_fn=_barge_turn,
        )

    sup_t = threading.Thread(target=_run_sup, daemon=True)
    sup_t.start()
    # Barge-in MUST complete while blocking_reply_tts is still blocked!
    assert barge_seen.wait(timeout=1.0)
    release_tts.set()
    sup_t.join(timeout=2.0)
    assert res_box["res"]["stop_reason"] == "max_session_reached"


# --- CTO #1441 Review Regression Tests (Faults 1, 2, 3, 5) ---

def test_fault1_default_bridge_uses_public_status_path_created_at_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import types

    runtime_status = tmp_path / "run" / "org-discord-voice" / "status.json"
    monkeypatch.delenv("DISCORD_VOICE_PUBLIC_STATUS_PATH", raising=False)
    monkeypatch.setattr(bridge_mod, "PUBLIC_STATUS_PATH", runtime_status)
    assert not runtime_status.parent.exists()

    # Construct manager with default bridge dir BEFORE /run/org-discord-voice exists.
    mgr = bridge_mod.VoiceSessionManager()
    assert mgr.public_status_path == runtime_status

    def _fake_systemctl(cmd, **_kw):
        if cmd[-2] == "start":
            # Runtime dir is created ONLY inside the fake start call (like systemd RuntimeDirectory=).
            mgr.write_public_status("active", session_id="vs-boot-1")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[-2] == "is-active":
            return types.SimpleNamespace(returncode=0, stdout="active\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    res = mgr.start_session(
        wait_s=1.0,
        poll_interval_s=0.01,
        euid_fn=lambda: 0,
        systemctl_fn=_fake_systemctl,
        sleep_fn=lambda _s: None,
    )
    assert res["ok"] is True
    assert res["state"] == "active"
    assert res["status"]["session_id"] == "vs-boot-1"


def test_fault2_start_ignores_stale_preflight_errors_when_unit_dies_before_writing(tmp_path: Path):
    import types

    pub = tmp_path / "run" / "status.json"
    mgr = bridge_mod.VoiceSessionManager(tmp_path / "b-stale", public_status_path=pub)
    mgr.write_public_status("preflight_failed", preflight_errors=["host_disk_high: 90.5%"])

    def _die_without_writing(cmd, **_kw):
        if cmd[-2] == "start":
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[-2] == "is-active":
            return types.SimpleNamespace(returncode=3, stdout="failed\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    res = mgr.start_session(
        wait_s=1.0,
        poll_interval_s=0.01,
        euid_fn=lambda: 0,
        systemctl_fn=_die_without_writing,
        sleep_fn=lambda _s: None,
    )
    assert res["ok"] is False
    assert res["reason"] == "unit_exited"
    assert res["errors"] == []


def test_fault3_status_verifies_unit_is_active_after_oom_or_sigkill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import types

    pub = tmp_path / "run" / "status.json"
    mgr = bridge_mod.VoiceSessionManager(tmp_path / "b-oom", public_status_path=pub)
    mgr.write_public_status("active", session_id="vs-oom")

    orig_read = bridge_mod.read_private_json

    def _deny_session(path: Path):
        if Path(path) == mgr.session_path:
            raise PermissionError("Permission denied")
        return orig_read(path)

    monkeypatch.setattr(bridge_mod, "read_private_json", _deny_session)
    dead = mgr.status(
        euid_fn=lambda: 994,
        systemctl_fn=lambda *_a, **_k: types.SimpleNamespace(returncode=3, stdout="failed\n", stderr=""),
    )
    assert dead["state"] == "stopped"
    assert dead["stop_reason"] == "unit_not_active"
    assert dead["alive"] is False

    alive = mgr.status(
        euid_fn=lambda: 994,
        systemctl_fn=lambda *_a, **_k: types.SimpleNamespace(returncode=0, stdout="active\n", stderr=""),
    )
    assert alive["state"] == "active"


def test_fault5_timeout_expired_returns_json_instead_of_traceback(tmp_path: Path):
    def _timeout(cmd, **_kw):
        raise subprocess.TimeoutExpired(cmd, timeout=5)

    mgr = bridge_mod.VoiceSessionManager(tmp_path / "b-to", public_status_path=tmp_path / "run" / "status.json")
    assert mgr._query_unit_state(euid_fn=lambda: 994, systemctl_fn=_timeout) == "unknown"

    s_res = mgr.start_session(euid_fn=lambda: 994, systemctl_fn=_timeout)
    assert s_res["ok"] is False
    assert s_res["reason"] == "systemctl_timeout"

    st_res = mgr.stop_session(euid_fn=lambda: 994, systemctl_fn=_timeout)
    assert st_res["ok"] is True
    assert st_res["systemctl_rc"] is None


def test_start_while_already_running_returns_immediately(tmp_path: Path):
    import types

    pub = tmp_path / "run" / "status.json"
    mgr = bridge_mod.VoiceSessionManager(tmp_path / "b-already", public_status_path=pub)
    mgr.write_public_status("active", session_id="vs-live")
    calls: list[list[str]] = []

    def _fake_sc(cmd, **_kw):
        calls.append(list(cmd))
        if cmd[-2] == "is-active":
            return types.SimpleNamespace(returncode=0, stdout="active\n", stderr="")
        raise AssertionError(f"should not call systemctl start when already running: {cmd}")

    res = mgr.start_session(
        wait_s=15.0,
        poll_interval_s=0.01,
        euid_fn=lambda: 994,
        systemctl_fn=_fake_sc,
        sleep_fn=lambda _s: None,
    )
    assert res["ok"] is True
    assert res["state"] == "active"
    assert res["already_running"] is True
    assert calls == [["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "is-active", "org-discord-voice.service"]]


def test_status_preserves_state_on_unknown_and_maps_activating_to_starting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import types

    pub = tmp_path / "run" / "status.json"
    mgr = bridge_mod.VoiceSessionManager(tmp_path / "b-unk", public_status_path=pub)
    mgr.write_public_status("active", session_id="vs-unk")

    orig_read = bridge_mod.read_private_json

    def _deny_session(path: Path):
        if Path(path) == mgr.session_path:
            raise PermissionError("Permission denied")
        return orig_read(path)

    monkeypatch.setattr(bridge_mod, "read_private_json", _deny_session)

    # Timeout -> unit_state=unknown -> keep file state ("active"), do NOT report stopped.
    unk = mgr.status(
        euid_fn=lambda: 994,
        systemctl_fn=lambda cmd, **_k: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 5)),
    )
    assert unk["state"] == "active"
    assert unk["unit_state"] == "unknown"

    # activating -> report "starting" (not stopped).
    act = mgr.status(
        euid_fn=lambda: 994,
        systemctl_fn=lambda *_a, **_k: types.SimpleNamespace(returncode=3, stdout="activating\n", stderr=""),
    )
    assert act["state"] == "starting"
    assert act["unit_state"] == "activating"

    # inactive -> report "stopped" with unit_not_active.
    inact = mgr.status(
        euid_fn=lambda: 994,
        systemctl_fn=lambda *_a, **_k: types.SimpleNamespace(returncode=3, stdout="inactive\n", stderr=""),
    )
    assert inact["state"] == "stopped"
    assert inact["stop_reason"] == "unit_not_active"
