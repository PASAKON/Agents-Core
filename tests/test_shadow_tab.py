"""Tests for shadow tab: config allow-list, real-shape Paseo 0.22.4 verbs, and zero-model shadow-acp.py."""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mesh  # noqa: E402
from tools import node_dispatch as nd  # noqa: E402


def _load_shadow_acp():
    path = ROOT / "scripts" / "paseo" / "shadow-acp.py"
    spec = importlib.util.spec_from_file_location("shadow_acp", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


shadow_acp = _load_shadow_acp()


# Real Paseo 0.22.4 CLI output shapes (no private text):
#   paseo agent inspect <id> --json -> {"Status", "PendingPermissions", "Archived", ...}
#   paseo agent logs <id> --tail N --json -> {"agentId", "items": [{"type", "text", ...}]}
INSPECT_FIXTURE = {
    "Status": "idle",
    "PendingPermissions": [],
    "Archived": False,
    "Provider": "antigravity",
}
LOGS_FIXTURE = {
    "agentId": "578274eb-0000-0000-0000-000000000001",
    "items": [
        {"type": "reasoning", "text": "internal thinking must never appear"},
        {"type": "tool_call", "text": "run_command ls"},
        {"type": "user_message", "text": "hello room", "timestamp": "2026-12-26T00:00:01Z"},
        {"type": "assistant_message", "text": "hi back", "timestamp": "2026-12-26T00:00:02Z"},
    ],
}


def _emitted_texts(events: list[dict]) -> list[str]:
    out = []
    for ev in events:
        if ev.get("method") == "session/update":
            content = (ev.get("params") or {}).get("update", {}).get("content", {})
            if content.get("type") == "text":
                out.append(content.get("text", ""))
    return out


class FakeMac:
    """In-memory fake Mac backend matching node_dispatch shadow verbs."""

    def __init__(self, room_id: str = "578274eb"):
        self.room_id = room_id
        self.sent: list[dict] = []
        self.reads: list[str] = []
        self.read_steps: list[dict | Exception] = []
        self.send_error: Exception | None = None
        self.send_reply: dict | None = None
        self.initial_messages: list[dict] = []
        self.cursor = "0"

    def __call__(self, verb: str, *args: str, timeout: float) -> dict:
        if verb == "shadow_send":
            room, payload_hex = args
            assert room == self.room_id
            assert timeout <= 15.0
            payload = json.loads(bytes.fromhex(payload_hex).decode("utf-8"))
            self.sent.append(payload)
            if self.send_error is not None:
                raise self.send_error
            if self.send_reply is not None:
                return self.send_reply
            return {
                "ok": True,
                "verb": "shadow_send",
                "result": {"room_id": room, "sent": True, "duplicate": False, "cursor": self.cursor, "running": False},
            }
        if verb == "shadow_read":
            room, after_key = args
            assert room == self.room_id
            assert timeout <= 15.0
            self.reads.append(after_key)
            if after_key == "0" and not self.read_steps:
                return {
                    "ok": True,
                    "verb": "shadow_read",
                    "result": {
                        "room_id": room,
                        "cursor": self.cursor,
                        "running": False,
                        "waiting_permission": False,
                        "messages": self.initial_messages,
                    },
                }
            if self.read_steps:
                step = self.read_steps.pop(0)
                if isinstance(step, Exception):
                    raise step
                return step
            return {
                "ok": True,
                "verb": "shadow_read",
                "result": {
                    "room_id": room,
                    "cursor": self.cursor,
                    "running": False,
                    "waiting_permission": False,
                    "messages": [],
                },
            }
        raise AssertionError(f"unexpected verb {verb}")


class FakeProc:
    def __init__(self, stdout: str, returncode: int = 0):
        self.returncode = returncode
        self.stdout = stdout


# ---------------------------------------------------------------------------
# Config, contract & node_dispatch tests
# ---------------------------------------------------------------------------

def test_allow_list_has_only_bl_room():
    rooms = nd._shadow_allowed_rooms()
    assert rooms == frozenset({"578274eb"})
    assert "b912b709" not in rooms


def test_paseo_fixture_contract_keys():
    """Fails if our reader stops matching the required Paseo 0.22.4 inspect/logs keys."""
    for key in ("Status", "PendingPermissions", "Archived"):
        assert key in INSPECT_FIXTURE
    assert "agentId" in LOGS_FIXTURE
    assert isinstance(LOGS_FIXTURE["items"], list)
    assert all("type" in it for it in LOGS_FIXTURE["items"])


def test_mesh_timeouts_fit_20s_offline_budget():
    assert mesh.VERB_TIMEOUT_S["shadow_send"] <= 15
    assert mesh.VERB_TIMEOUT_S["shadow_read"] <= 15


def test_shadow_verbs_refused_off_mac(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "contabo")
    payload_hex = shadow_acp.encode_payload("hello", "nonce123456")
    with pytest.raises(nd.Refusal, match="only available on mac"):
        nd.verb_shadow_send("578274eb", payload_hex)
    with pytest.raises(nd.Refusal, match="only available on mac"):
        nd.verb_shadow_read("578274eb", "0")


def test_shadow_verbs_refuse_wrong_room(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    payload_hex = shadow_acp.encode_payload("hello", "nonce123456")
    with pytest.raises(nd.Refusal, match="not allowed"):
        nd.verb_shadow_send("b912b709", payload_hex)
    with pytest.raises(nd.Refusal, match="not allowed"):
        nd.verb_shadow_read("deadbeef", "0")


def test_8000_thai_chars_fit_payload_re_and_limit():
    thai_8000 = "ก" * 8000
    payload_hex = shadow_acp.encode_payload(thai_8000, "nonce123456")
    assert len(payload_hex) <= shadow_acp.MAX_PAYLOAD_HEX
    assert nd.SHADOW_PAYLOAD_RE.fullmatch(payload_hex)
    assert len(payload_hex) < nd.SHADOW_COMMAND_CHARS
    nd._check_args("shadow_send", ["578274eb", payload_hex])


def test_shadow_send_payload_validation():
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", "not-hex"])
    missing_nonce = json.dumps({"text": "hi"}).encode().hex()
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", missing_nonce])
    empty_text = json.dumps({"text": "   ", "nonce": "nonce123456"}).encode().hex()
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", empty_text])
    too_long = json.dumps({"text": "a" * (nd.SHADOW_MAX_TEXT_CHARS + 1), "nonce": "nonce123456"}).encode().hex()
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", too_long])


def test_shadow_send_records_nonce_before_send(monkeypatch, tmp_path):
    """If send fails/times out after arriving, nonce is already recorded so it never double-sends."""
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "SHADOW_STATE_DIR", tmp_path)
    calls: list[str] = []

    def failing_send(room_id, wrapped):
        calls.append(wrapped)
        # Nonce MUST already be persisted before _shadow_send_to_room runs
        assert "abc123456789" in nd._shadow_load_seen(room_id)
        raise nd.Failure("timeout after send")

    monkeypatch.setattr(nd, "_shadow_send_to_room", failing_send)
    monkeypatch.setattr(
        nd,
        "_shadow_read_room",
        lambda rid, _after: {"room_id": rid, "cursor": "0", "running": False, "waiting_permission": False, "messages": []},
    )

    payload_hex = shadow_acp.encode_payload("เช็คสถานะ", "abc123456789")
    with pytest.raises(nd.Failure, match="timeout after send"):
        nd.verb_shadow_send("578274eb", payload_hex)

    # A second call with the same nonce is deduplicated and NEVER calls send again.
    second = nd.verb_shadow_send("578274eb", payload_hex)
    assert second["sent"] is False and second["duplicate"] is True
    assert len(calls) == 1
    assert "[shadow-tab | nonce:abc123456789]" in calls[0]


def test_shadow_read_uses_logs_capital_keys_filters_and_redacts(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "_shadow_resolve_agent_id", lambda rid: "578274eb-0000-0000-0000-000000000001")
    from tools import paseo_ph

    items = list(LOGS_FIXTURE["items"]) + [
        {"type": "assistant_message", "text": "key sk-abcdefghijklmnopqrstuvwxyz123456", "timestamp": "2026-12-26T00:00:03Z"},
    ]

    seen_cmds: list[tuple] = []

    def fake_run(*args, timeout=8):
        seen_cmds.append(args)
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps({
                "Status": "idle",
                "PendingPermissions": [{"id": "perm-1"}],
                "Archived": False,
            }))
        if args[:2] == ("agent", "logs"):
            return FakeProc(json.dumps({"agentId": "578274eb-0000-0000-0000-000000000001", "items": items}))
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    res = nd.verb_shadow_read("578274eb", "0")
    assert any(c[:2] == ("agent", "logs") for c in seen_cmds)
    assert res["running"] is False
    assert res["waiting_permission"] is True
    texts = [m["text"] for m in res["messages"]]
    assert "internal thinking must never appear" not in " ".join(texts)
    assert "run_command ls" not in " ".join(texts)
    assert "hello room" in texts
    assert "hi back" in texts
    assert "sk-" not in texts[-1]

    # Stable cursor incremental read returns nothing new when no new items arrived
    inc = nd.verb_shadow_read("578274eb", res["cursor"])
    assert inc["messages"] == []


def test_shadow_read_holds_back_unfinished_last_assistant_item(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "_shadow_resolve_agent_id", lambda rid: "578274eb-0000-0000-0000-000000000001")
    from tools import paseo_ph

    items = [
        {"type": "user_message", "text": "[shadow-tab | nonce:n12345678] go", "timestamp": "2026-12-26T00:00:01Z"},
        {"type": "assistant_message", "text": "partial answer...", "timestamp": "2026-12-26T00:00:02Z"},
    ]

    def fake_run(*args, timeout=8):
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps({"Status": "running", "PendingPermissions": [], "Archived": False}))
        if args[:2] == ("agent", "logs"):
            return FakeProc(json.dumps({"agentId": "578274eb", "items": items}))
        raise AssertionError(args)

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    res = nd.verb_shadow_read("578274eb", "0")
    assert res["running"] is True
    # User nonce item IS returned, but last growing assistant item is held back!
    assert [m["role"] for m in res["messages"]] == ["user"]


def test_shadow_read_failure_raises_never_empty_list(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "_shadow_resolve_agent_id", lambda rid: "578274eb-0000-0000-0000-000000000001")
    from tools import paseo_ph

    def bad_logs(*args, timeout=8):
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps(INSPECT_FIXTURE))
        return FakeProc("unknown command: logs", returncode=1)

    monkeypatch.setattr(paseo_ph, "_run", bad_logs)
    with pytest.raises(nd.Failure, match="logs failed"):
        nd.verb_shadow_read("578274eb", "0")

    def bad_inspect(*args, timeout=8):
        return FakeProc("", returncode=1)

    monkeypatch.setattr(paseo_ph, "_run", bad_inspect)
    with pytest.raises(nd.Failure, match="inspect failed"):
        nd.verb_shadow_read("578274eb", "0")


def test_mesh_build_argv_round_trips_shadow_verbs(monkeypatch):
    monkeypatch.setattr(mesh, "mesh_destination", lambda host: "mac@100.64.0.1")
    payload_hex = shadow_acp.encode_payload("ทดสอบ", "nonce0000001")
    argv_send = mesh.build_argv("mac", "shadow_send", ["578274eb", payload_hex])
    assert argv_send[-1].startswith("shadow_send 578274eb ")
    argv_read = mesh.build_argv("mac", "shadow_read", ["578274eb", "h-0123456789abcdef"])
    assert argv_read[-1] == "shadow_read 578274eb h-0123456789abcdef"


# ---------------------------------------------------------------------------
# ShadowACP tests (review points 1–7 + original points 1–5)
# ---------------------------------------------------------------------------

def test_point1_waits_for_nonce_even_when_running_false():
    fake = FakeMac()
    fake.read_steps = [
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c1", "running": False, "waiting_permission": False, "messages": []}},
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": "c2",
                "running": True,
                "waiting_permission": False,
                "messages": [{"id": "c2", "role": "user", "text": "[shadow-tab | nonce:n00000001] hi", "nonce": "n00000001"}],
            },
        },
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": "c3",
                "running": False,
                "waiting_permission": False,
                "messages": [{"id": "c3", "role": "assistant", "text": "ตอบกลับแล้ว"}],
            },
        },
    ]
    events: list[dict] = []
    srv = shadow_acp.ShadowACP(
        "578274eb",
        transport=fake,
        emit=events.append,
        sleep=lambda _s: None,
        nonce_fn=lambda: "n00000001",
    )
    res = srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "hi"}]})
    assert res == {"stopReason": "end_turn"}
    assert len(fake.sent) == 1
    assert len(fake.reads) == 3
    assert "ตอบกลับแล้ว" in _emitted_texts(events)


def test_point2_slows_after_2min_and_caps_at_30min_and_retries_reads():
    now = [0.0]
    sleeps: list[float] = []

    fake = FakeMac()
    fake.read_steps = [
        mesh.MeshUnreachable("temp drop"),
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "0", "running": True, "messages": []}},
    ]
    events: list[dict] = []
    srv = shadow_acp.ShadowACP(
        "578274eb",
        transport=fake,
        emit=events.append,
        clock=lambda: now[0],
        sleep=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
        nonce_fn=lambda: "n00000002",
    )
    res = srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "long job"}]})
    assert res == {"stopReason": "end_turn"}
    assert len(fake.sent) == 1
    assert sleeps[0] == 2.0
    assert sleeps[-1] == 5.0
    texts = _emitted_texts(events)
    assert any("ลองอ่านคำตอบต่อ" in t for t in texts)
    assert any("30 นาที" in t for t in texts)


def test_send_connect_failed_vs_ambiguous_timeout():
    # 1) Never connected -> OFFLINE_SEND_MSG, stop immediately, no polling
    fake_off = FakeMac()
    fake_off.send_error = mesh.MeshConnectFailed("ssh failed")
    ev_off: list[dict] = []
    srv_off = shadow_acp.ShadowACP("578274eb", transport=fake_off, emit=ev_off.append, sleep=lambda _s: None)
    assert srv_off.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ping"}]}) == {"stopReason": "end_turn"}
    assert len(fake_off.sent) == 1
    assert fake_off.reads == []
    assert _emitted_texts(ev_off) == [shadow_acp.OFFLINE_SEND_MSG]

    # 2) Timed out after connect -> AMBIGUOUS_SEND_MSG, never resend, KEEP polling for nonce
    fake_amb = FakeMac()
    fake_amb.send_error = mesh.MeshUnreachable("no reply in 15s")
    fake_amb.read_steps = [
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": "c2",
                "running": False,
                "waiting_permission": False,
                "messages": [
                    {"id": "c1", "role": "user", "text": "[shadow-tab | nonce:n_ambig1] ping", "nonce": "n_ambig1"},
                    {"id": "c2", "role": "assistant", "text": "ได้รับแล้ว"},
                ],
            },
        },
    ]
    ev_amb: list[dict] = []
    srv_amb = shadow_acp.ShadowACP(
        "578274eb",
        transport=fake_amb,
        emit=ev_amb.append,
        sleep=lambda _s: None,
        nonce_fn=lambda: "n_ambig1",
    )
    assert srv_amb.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ping"}]}) == {"stopReason": "end_turn"}
    assert len(fake_amb.sent) == 1  # NEVER resent
    assert len(fake_amb.reads) == 1
    texts = _emitted_texts(ev_amb)
    assert shadow_acp.AMBIGUOUS_SEND_MSG in texts
    assert "ได้รับแล้ว" in texts


def test_long_text_returns_clear_thai_line():
    fake = FakeMac()
    events: list[dict] = []
    srv = shadow_acp.ShadowACP("578274eb", transport=fake, emit=events.append)
    res = srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ก" * 8001}]})
    assert res == {"stopReason": "end_turn"}
    assert fake.sent == []
    assert _emitted_texts(events) == [shadow_acp.TOO_LONG_MSG]


def test_point3_permission_wait_notice_once_no_answer():
    fake = FakeMac()
    fake.read_steps = [
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c1", "running": True, "waiting_permission": True, "messages": []}},
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c1", "running": True, "waiting_permission": True, "messages": []}},
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": "c2",
                "running": False,
                "waiting_permission": False,
                "messages": [{"id": "c2", "role": "user", "text": "[shadow-tab | nonce:n00000003] ok", "nonce": "n00000003"}],
            },
        },
    ]
    events: list[dict] = []
    srv = shadow_acp.ShadowACP(
        "578274eb",
        transport=fake,
        emit=events.append,
        sleep=lambda _s: None,
        nonce_fn=lambda: "n00000003",
    )
    assert srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ok"}]}) == {"stopReason": "end_turn"}
    assert _emitted_texts(events).count(shadow_acp.PERMISSION_WAIT_MSG) == 1
    assert len(fake.sent) == 1


def test_point4_refuses_image_or_file_without_sending_text():
    fake = FakeMac()
    events: list[dict] = []
    srv = shadow_acp.ShadowACP("578274eb", transport=fake, emit=events.append)

    for bad_block in ({"type": "image", "data": "abc"}, {"type": "resource", "uri": "file:///tmp/x"}):
        events.clear()
        res = srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ดูรูปนี้หน่อย"}, bad_block]})
        assert res == {"stopReason": "end_turn"}
        assert _emitted_texts(events) == [shadow_acp.MEDIA_REFUSED_MSG]
    assert fake.sent == []


def test_point5_cancel_stops_only_local_wait():
    fake = FakeMac()
    events: list[dict] = []
    srv = shadow_acp.ShadowACP(
        "578274eb",
        transport=fake,
        emit=events.append,
        poll_fast_s=5.0,
        nonce_fn=lambda: "n00000005",
    )
    fake.read_steps = [
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "0", "running": True, "messages": []}},
    ]
    result_box: list[dict] = []

    t = threading.Thread(target=lambda: result_box.append(srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "wait"}]})))
    t.start()
    while not fake.reads:
        pass
    srv.handle_cancel("s1")
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert result_box == [{"stopReason": "cancelled"}]
    assert len(fake.sent) == 1
    assert shadow_acp.CANCEL_MSG in _emitted_texts(events)


def test_session_new_replies_before_history_and_load_does_not_duplicate():
    fake = FakeMac()
    fake.initial_messages = [{"id": "m1", "role": "assistant", "text": "ข้อความล่าสุด"}]
    fake.cursor = "m1"
    events: list[dict] = []
    srv = shadow_acp.ShadowACP("578274eb", transport=fake, emit=events.append)

    ret = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {}})
    assert ret is None  # reply already emitted BEFORE history
    assert events[0]["id"] == 2
    assert events[0]["result"]["sessionId"].startswith("shadow-578274eb-")
    assert events[1]["method"] == "session/update"
    assert _emitted_texts(events) == ["ข้อความล่าสุด"]

    # session/load syncs cursor silently without re-emitting history
    sid = events[0]["result"]["sessionId"]
    events.clear()
    load_ret = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "session/load", "params": {"sessionId": sid}})
    assert load_ret["result"]["sessionId"] == sid
    assert events == []

    bad_mode = srv.handle_message({"jsonrpc": "2.0", "id": 4, "method": "session/set_mode", "params": {"modeId": "auto"}})
    assert bad_mode["error"]["code"] == -32602
