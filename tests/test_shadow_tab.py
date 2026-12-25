"""Tests for shadow tab: config allow-list, node_dispatch Mac verbs, and zero-model shadow-acp.py."""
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


def _emitted_texts(events: list[dict]) -> list[str]:
    out = []
    for ev in events:
        if ev.get("method") == "session/update":
            content = (ev.get("params") or {}).get("update", {}).get("content", {})
            if content.get("type") == "text":
                out.append(content.get("text", ""))
    return out


class FakeMac:
    """In-memory fake Mac backend for node_dispatch shadow verbs."""

    def __init__(self, room_id: str = "578274eb"):
        self.room_id = room_id
        self.sent: list[dict] = []
        self.reads: list[int] = []
        self.read_steps: list[dict | Exception] = []
        self.send_error: Exception | None = None
        self.send_reply: dict | None = None
        self.initial_messages: list[dict] = []
        self.cursor = 0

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
            room, after_s = args
            assert room == self.room_id
            assert timeout <= 15.0
            after = int(after_s)
            self.reads.append(after)
            if after == 0 and not self.read_steps:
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


# ---------------------------------------------------------------------------
# Config & node_dispatch tests
# ---------------------------------------------------------------------------

def test_allow_list_has_only_bl_room():
    rooms = nd._shadow_allowed_rooms()
    assert rooms == frozenset({"578274eb"})
    assert "b912b709" not in rooms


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


def test_shadow_send_payload_validation():
    bad_hex = "not-hex"
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", bad_hex])
    missing_nonce = json.dumps({"text": "hi"}).encode().hex()
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", missing_nonce])
    empty_text = json.dumps({"text": "   ", "nonce": "nonce123456"}).encode().hex()
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", empty_text])
    too_long = json.dumps({"text": "a" * (nd.SHADOW_MAX_TEXT_CHARS + 1), "nonce": "nonce123456"}).encode().hex()
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_send", ["578274eb", too_long])


def test_shadow_send_wraps_notice_and_deduplicates(monkeypatch, tmp_path):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "SHADOW_STATE_DIR", tmp_path)
    sent_texts: list[str] = []

    def fake_send(room_id, wrapped):
        sent_texts.append(wrapped)
        return {"cursor": 5, "running": False}

    def fake_read(room_id, after_pos):
        return {"room_id": room_id, "cursor": 5, "running": False, "waiting_permission": False, "messages": []}

    monkeypatch.setattr(nd, "_shadow_send_to_room", fake_send)
    monkeypatch.setattr(nd, "_shadow_read_room", fake_read)

    payload_hex = shadow_acp.encode_payload("เช็คสถานะ", "abc123456789")
    first = nd.verb_shadow_send("578274eb", payload_hex)
    second = nd.verb_shadow_send("578274eb", payload_hex)

    assert first["sent"] is True and first["duplicate"] is False
    assert second["sent"] is False and second["duplicate"] is True
    assert len(sent_texts) == 1
    assert "[shadow-tab | nonce:abc123456789]" in sent_texts[0]
    assert "ไม่ถือเป็นการอนุมัติ" in sent_texts[0]
    assert "เช็คสถานะ" in sent_texts[0]


def test_shadow_read_redacts_and_tails(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "_shadow_resolve_agent_id", lambda rid: "578274eb-0000-0000-0000-000000000001")

    from tools import paseo_ph

    class FakeProc:
        def __init__(self, stdout):
            self.returncode = 0
            self.stdout = stdout

    msgs = [{"role": "assistant", "text": f"msg {i}", "ts": ""} for i in range(1, 25)]
    msgs.append({"role": "assistant", "text": "key sk-abcdefghijklmnopqrstuvwxyz123456", "ts": ""})

    def fake_run(*args, timeout=8):
        if args[1] == "inspect":
            return FakeProc(json.dumps({"status": "idle", "waitingForPermission": False}))
        if args[1] == "messages":
            return FakeProc(json.dumps(msgs))
        raise AssertionError(args)

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    tail = nd.verb_shadow_read("578274eb", "0")
    assert len(tail["messages"]) == nd.SHADOW_TAIL_MESSAGES
    assert tail["cursor"] == 25
    assert "sk-" not in tail["messages"][-1]["text"]

    inc = nd.verb_shadow_read("578274eb", "24")
    assert len(inc["messages"]) == 1
    assert inc["messages"][0]["pos"] == 25


def test_mesh_build_argv_round_trips_shadow_verbs(monkeypatch):
    monkeypatch.setattr(mesh, "mesh_destination", lambda host: "mac@100.64.0.1")
    payload_hex = shadow_acp.encode_payload("ทดสอบ", "nonce0000001")
    argv_send = mesh.build_argv("mac", "shadow_send", ["578274eb", payload_hex])
    assert argv_send[-1].startswith("shadow_send 578274eb ")
    argv_read = mesh.build_argv("mac", "shadow_read", ["578274eb", "12"])
    assert argv_read[-1] == "shadow_read 578274eb 12"


# ---------------------------------------------------------------------------
# ShadowACP tests (points 1–5 + offline + mode refusal)
# ---------------------------------------------------------------------------

def test_point1_waits_for_nonce_even_when_running_false():
    fake = FakeMac()
    fake.read_steps = [
        # Queued: running is still False, nonce NOT seen yet -> MUST keep polling
        {
            "ok": True,
            "result": {"room_id": "578274eb", "cursor": 1, "running": False, "waiting_permission": False, "messages": []},
        },
        # Now nonce appears and turn is running
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": 2,
                "running": True,
                "waiting_permission": False,
                "messages": [{"pos": 2, "role": "user", "text": "[shadow-tab | nonce:n00000001] hi", "nonce": "n00000001"}],
            },
        },
        # Reply streams and turn finishes
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": 3,
                "running": False,
                "waiting_permission": False,
                "messages": [{"pos": 3, "role": "assistant", "text": "ตอบกลับแล้ว"}],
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

    def fake_clock():
        return now[0]

    def fake_sleep(s: float):
        sleeps.append(s)
        now[0] += s

    fake = FakeMac()
    fake.read_steps = [
        # First read drops -> safe read MUST be retried, send MUST NOT
        mesh.MeshUnreachable("temp drop"),
        # Normal read at 2s
        {"ok": True, "result": {"room_id": "578274eb", "cursor": 0, "running": True, "messages": []}},
    ]
    events: list[dict] = []
    srv = shadow_acp.ShadowACP(
        "578274eb",
        transport=fake,
        emit=events.append,
        clock=fake_clock,
        sleep=fake_sleep,
        nonce_fn=lambda: "n00000002",
    )
    res = srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "long job"}]})
    assert res == {"stopReason": "end_turn"}
    assert len(fake.sent) == 1  # NEVER resent
    assert 2.0 in sleeps
    assert 5.0 in sleeps
    assert sleeps[0] == 2.0
    assert sleeps[-1] == 5.0
    texts = _emitted_texts(events)
    assert any("ลองอ่านคำตอบต่อ" in t for t in texts)
    assert any("30 นาที" in t for t in texts)


def test_mac_offline_on_send_never_retries():
    fake = FakeMac()
    fake.send_error = mesh.MeshUnreachable("ssh failed")
    events: list[dict] = []
    srv = shadow_acp.ShadowACP(
        "578274eb",
        transport=fake,
        emit=events.append,
        sleep=lambda _s: None,
    )
    res = srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ping"}]})
    assert res == {"stopReason": "end_turn"}
    assert len(fake.sent) == 1  # NEVER retried
    assert _emitted_texts(events) == [shadow_acp.OFFLINE_SEND_MSG]


def test_point3_permission_wait_notice_once_no_answer():
    fake = FakeMac()
    fake.read_steps = [
        {"ok": True, "result": {"room_id": "578274eb", "cursor": 1, "running": True, "waiting_permission": True, "messages": []}},
        {"ok": True, "result": {"room_id": "578274eb", "cursor": 1, "running": True, "waiting_permission": True, "messages": []}},
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": 2,
                "running": False,
                "waiting_permission": False,
                "messages": [{"pos": 2, "role": "user", "text": "[shadow-tab | nonce:n00000003] ok", "nonce": "n00000003"}],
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
    res = srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ok"}]})
    assert res == {"stopReason": "end_turn"}
    perm_lines = [t for t in _emitted_texts(events) if t == shadow_acp.PERMISSION_WAIT_MSG]
    assert len(perm_lines) == 1
    assert len(fake.sent) == 1  # never answered permission


def test_point4_refuses_image_or_file_without_sending_text():
    fake = FakeMac()
    events: list[dict] = []
    srv = shadow_acp.ShadowACP("578274eb", transport=fake, emit=events.append)

    for bad_block in ({"type": "image", "data": "abc"}, {"type": "resource", "uri": "file:///tmp/x"}):
        events.clear()
        res = srv.handle_prompt(
            "s1",
            {"prompt": [{"type": "text", "text": "ดูรูปนี้หน่อย"}, bad_block]},
        )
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
        {"ok": True, "result": {"room_id": "578274eb", "cursor": 0, "running": True, "messages": []}},
    ]
    result_box: list[dict] = []

    def worker():
        result_box.append(srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "wait"}]}))

    t = threading.Thread(target=worker)
    t.start()
    # Wait briefly until the polling loop enters wait(), then cancel locally.
    while not fake.reads:
        pass
    srv.handle_cancel("s1")
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert result_box == [{"stopReason": "cancelled"}]
    assert len(fake.sent) == 1  # never sent a cancel to Mac
    assert shadow_acp.CANCEL_MSG in _emitted_texts(events)


def test_mode_switch_rejected_and_history_loaded_on_new():
    fake = FakeMac()
    fake.initial_messages = [{"pos": 1, "role": "assistant", "text": "ข้อความล่าสุด"}]
    fake.cursor = 1
    events: list[dict] = []
    srv = shadow_acp.ShadowACP("578274eb", transport=fake, emit=events.append)

    init = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["protocolVersion"] == 1

    opened = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {}})
    assert opened["result"]["sessionId"].startswith("shadow-578274eb-")
    assert "ข้อความล่าสุด" in _emitted_texts(events)

    bad_mode = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "session/set_mode", "params": {"modeId": "auto"}})
    assert bad_mode["error"]["code"] == -32602
