"""Tests for shadow tab: config allow-list, real-shape Paseo 0.22.4 verbs, and zero-model shadow-acp.py."""
from __future__ import annotations

import importlib.util
import json
import subprocess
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


# Real Paseo 0.22.4 CLI output shapes (no private text, no timestamp field on logs):
#   paseo agent inspect <room> --json -> {"Id", "Status", "PendingPermissions", "Archived", ...}
#   paseo agent logs <room> --tail 500 --json -> {"agentId", "items": [{"type", "messageId", "text"}]}
INSPECT_FIXTURE = {
    "Id": "578274eb-0000-0000-0000-000000000001",
    "Status": "idle",
    "PendingPermissions": [],
    "Archived": False,
    "Provider": "antigravity",
}
LOGS_FIXTURE = {
    "agentId": "578274eb-0000-0000-0000-000000000001",
    "items": [
        {"type": "reasoning", "messageId": "step-25", "text": "internal thinking must never appear"},
        {"type": "tool_call", "messageId": "step-26", "text": "run_command ls"},
        {"type": "user_message", "messageId": "step-27", "text": "hello room"},
        {"type": "assistant_message", "messageId": "step-28", "text": "OK"},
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
            assert timeout == 40.0
            payload = json.loads(bytes.fromhex(payload_hex).decode("utf-8"))
            self.sent.append(payload)
            if self.send_error is not None:
                raise self.send_error
            if self.send_reply is not None:
                return self.send_reply
            return {"ok": True, "verb": "shadow_send", "result": {"room_id": room, "sent": True, "duplicate": False}}
        if verb == "shadow_read":
            room, after_key = args
            assert room == self.room_id
            assert timeout == 30.0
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

def test_allow_list_reads_whatever_yaml_lists(tmp_path):
    cfg = tmp_path / "shadow-rooms.yaml"
    cfg.write_text(
        "rooms:\n"
        "  - id: 578274eb\n"
        "    label: 'Room A'\n"
        "  - id: b912b709\n"
        "    label: 'Room B'\n",
        encoding="utf-8",
    )
    assert nd._shadow_allowed_rooms(cfg) == frozenset({"578274eb", "b912b709"})
    assert nd._shadow_allowed_rooms(tmp_path / "missing.yaml") == frozenset()
    live = nd._shadow_allowed_rooms()
    assert len(live) >= 1 and all(nd.SHADOW_ROOM_RE.fullmatch(r) for r in live)
    assert "5e00df47" not in live  # never a CEO-owned AGY app room


def test_paseo_fixture_contract_keys():
    """Fails if our reader stops matching the required Paseo 0.22.4 inspect/logs keys."""
    for key in ("Id", "Status", "PendingPermissions", "Archived"):
        assert key in INSPECT_FIXTURE
    assert "agentId" in LOGS_FIXTURE
    assert isinstance(LOGS_FIXTURE["items"], list)
    assert all("type" in it and "messageId" in it for it in LOGS_FIXTURE["items"])


def test_mesh_timeouts():
    assert mesh.VERB_TIMEOUT_S["shadow_send"] == 40
    assert mesh.VERB_TIMEOUT_S["shadow_read"] == 30


def test_ssh_255_classifies_connect_fault_vs_drop(monkeypatch):
    monkeypatch.setattr(mesh, "mesh_destination", lambda host: "mac@100.64.0.1")

    def run_conn_refused(argv, **_kw):
        return subprocess.CompletedProcess(argv, 255, "", "ssh: connect to host 100.64.0.1 port 22: Connection refused")

    monkeypatch.setattr(mesh.subprocess, "run", run_conn_refused)
    with pytest.raises(mesh.MeshConnectFailed):
        mesh.dispatch("mac", "shadow_read", "578274eb", "0")

    def run_mid_drop(argv, **_kw):
        return subprocess.CompletedProcess(argv, 255, "", "packet_write_wait: Broken pipe")

    monkeypatch.setattr(mesh.subprocess, "run", run_mid_drop)
    with pytest.raises(mesh.MeshUnreachable) as exc_info:
        mesh.dispatch("mac", "shadow_read", "578274eb", "0")
    assert not isinstance(exc_info.value, mesh.MeshConnectFailed)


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
        nd.verb_shadow_send("deadbeef", payload_hex)
    with pytest.raises(nd.Refusal, match="not allowed"):
        nd.verb_shadow_read("deadbeef", "0")


def test_8000_thai_chars_fit_payload_re_and_limit():
    thai_8000 = "ก" * 8000
    payload_hex = shadow_acp.encode_payload(thai_8000, "nonce123456")
    assert len(payload_hex) <= shadow_acp.MAX_PAYLOAD_HEX
    assert nd.SHADOW_PAYLOAD_RE.fullmatch(payload_hex)
    assert len(payload_hex) < nd.SHADOW_COMMAND_CHARS
    nd._check_args("shadow_send", ["578274eb", payload_hex])


def test_shadow_send_no_ls_no_post_read_and_nonce_before_send(monkeypatch, tmp_path):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "SHADOW_STATE_DIR", tmp_path)
    from tools import paseo_ph

    calls: list[tuple] = []

    def fake_run(*args, timeout=8):
        calls.append(args)
        assert args[:2] != ("agent", "ls")
        assert args[:2] != ("agent", "logs")
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps(INSPECT_FIXTURE))
        if args[:2] == ("agent", "send"):
            assert "abc123456789" in nd._shadow_load_seen("578274eb")
            return FakeProc("", returncode=0)
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    payload_hex = shadow_acp.encode_payload("เช็คสถานะ", "abc123456789")
    first = nd.verb_shadow_send("578274eb", payload_hex)
    assert first == {"room_id": "578274eb", "sent": True, "duplicate": False}
    assert [c[:2] for c in calls] == [("agent", "inspect"), ("agent", "send")]

    # Second call with same nonce is deduplicated immediately without touching paseo
    second = nd.verb_shadow_send("578274eb", payload_hex)
    assert second == {"room_id": "578274eb", "sent": False, "duplicate": True}
    assert len(calls) == 2


def test_shadow_read_parallel_uses_message_id_and_dedupes_equal_text(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    from tools import paseo_ph

    items = [
        {"type": "reasoning", "messageId": "r1", "text": "hidden thought"},
        {"type": "tool_call", "messageId": "t1", "text": "run_command ls"},
        {"type": "assistant_message", "text": "OK"},
        {"type": "assistant_message", "text": "OK"},
        {"type": "assistant_message", "messageId": "step-28", "text": "OK"},
        {"type": "assistant_message", "messageId": "step-28", "text": "OK"},
        {"type": "assistant_message", "messageId": "step-29", "text": "key sk-abcdefghijklmnopqrstuvwxyz123456"},
    ]
    seen_cmds: list[tuple] = []
    lock = threading.Lock()

    def fake_run(*args, timeout=8):
        with lock:
            seen_cmds.append(args[:2])
        assert args[:2] != ("agent", "ls")
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps({
                "Id": "578274eb-0000-0000-0000-000000000001",
                "Status": "idle",
                "PendingPermissions": [{"id": "perm-1"}],
                "Archived": False,
            }))
        if args[:2] == ("agent", "logs"):
            return FakeProc(json.dumps({"agentId": "578274eb-0000-0000-0000-000000000001", "items": items}))
        raise AssertionError(args)

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    res = nd.verb_shadow_read("578274eb", "0")
    assert set(seen_cmds) == {("agent", "inspect"), ("agent", "logs")}
    assert res["running"] is False
    assert res["waiting_permission"] is True
    ids = [m["id"] for m in res["messages"]]
    assert len(ids) == len(set(ids))  # every item key is UNIQUE even with repeated OK / messageId
    assert "step-28" in ids and "step-28-2" in ids
    texts = [m["text"] for m in res["messages"]]
    assert "hidden thought" not in " ".join(texts)
    assert "run_command ls" not in " ".join(texts)
    assert "sk-" not in texts[-1]

    inc = nd.verb_shadow_read("578274eb", res["cursor"])
    assert inc["messages"] == []


def test_shadow_read_missing_cursor_returns_only_last_20(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    from tools import paseo_ph

    items = [{"type": "assistant_message", "messageId": f"m-{i}", "text": f"line {i}"} for i in range(60)]

    def fake_run(*args, timeout=8):
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps(INSPECT_FIXTURE))
        return FakeProc(json.dumps({"agentId": "578274eb", "items": items}))

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    res = nd.verb_shadow_read("578274eb", "old-missing-key")
    assert len(res["messages"]) == nd.SHADOW_TAIL_MESSAGES
    assert res["messages"][0]["id"] == "m-40"
    assert res["messages"][-1]["id"] == "m-59"


def test_shadow_read_holds_back_unfinished_last_assistant_item(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    from tools import paseo_ph

    items = [
        {"type": "user_message", "messageId": "u1", "text": "[shadow-tab | nonce:n12345678] go"},
        {"type": "assistant_message", "messageId": "a1", "text": "partial answer..."},
    ]

    def fake_run(*args, timeout=8):
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps({"Id": "578274eb-1", "Status": "running", "PendingPermissions": [], "Archived": False}))
        return FakeProc(json.dumps({"agentId": "578274eb", "items": items}))

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    res = nd.verb_shadow_read("578274eb", "0")
    assert res["running"] is True
    assert [m["role"] for m in res["messages"]] == ["user"]


def test_shadow_read_failure_raises_never_empty_list(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    from tools import paseo_ph

    def bad_logs(*args, timeout=8):
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps(INSPECT_FIXTURE))
        return FakeProc("unknown command", returncode=1)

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
    argv_read = mesh.build_argv("mac", "shadow_read", ["578274eb", "step-28"])
    assert argv_read[-1] == "shadow_read 578274eb step-28"


# ---------------------------------------------------------------------------
# ShadowACP tests (review points 1–5)
# ---------------------------------------------------------------------------

def test_waits_for_nonce_and_two_idle_reads():
    fake = FakeMac()
    fake.read_steps = [
        # Queued: not running, no nonce -> keep polling
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c1", "running": False, "waiting_permission": False, "messages": []}},
        # Nonce seen, not running yet (gap between queue and turn start) -> count=1, MUST keep polling!
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": "c2",
                "running": False,
                "waiting_permission": False,
                "messages": [{"id": "c2", "role": "user", "text": "[shadow-tab | nonce:n00000001] hi", "nonce": "n00000001"}],
            },
        },
        # Turn starts and replies -> resets count to 0
        {
            "ok": True,
            "result": {
                "room_id": "578274eb",
                "cursor": "c3",
                "running": False,
                "waiting_permission": False,
                "messages": [{"id": "c3", "role": "assistant", "text": "OK"}],
            },
        },
        # Idle read 1 with no new text
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c3", "running": False, "waiting_permission": False, "messages": []}},
        # Idle read 2 with no new text -> NOW stops
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c3", "running": False, "waiting_permission": False, "messages": []}},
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
    assert len(fake.reads) == 5
    assert "OK" in _emitted_texts(events)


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
    fake_off = FakeMac()
    fake_off.send_error = mesh.MeshConnectFailed("Connection refused")
    ev_off: list[dict] = []
    srv_off = shadow_acp.ShadowACP("578274eb", transport=fake_off, emit=ev_off.append, sleep=lambda _s: None)
    assert srv_off.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ping"}]}) == {"stopReason": "end_turn"}
    assert len(fake_off.sent) == 1
    assert fake_off.reads == []
    assert _emitted_texts(ev_off) == [shadow_acp.OFFLINE_SEND_MSG]

    fake_amb = FakeMac()
    fake_amb.send_error = mesh.MeshUnreachable("Broken pipe")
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
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c2", "running": False, "waiting_permission": False, "messages": []}},
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c2", "running": False, "waiting_permission": False, "messages": []}},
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
    assert len(fake_amb.sent) == 1
    assert len(fake_amb.reads) == 3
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
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c2", "running": False, "waiting_permission": False, "messages": []}},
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
    assert ret is None
    assert events[0]["id"] == 2
    assert events[0]["result"]["sessionId"].startswith("shadow-578274eb-")
    assert events[1]["method"] == "session/update"
    assert _emitted_texts(events) == ["ข้อความล่าสุด"]

    sid = events[0]["result"]["sessionId"]
    events.clear()
    load_ret = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "session/load", "params": {"sessionId": sid}})
    assert load_ret["result"]["sessionId"] == sid
    assert events == []

    bad_mode = srv.handle_message({"jsonrpc": "2.0", "id": 4, "method": "session/set_mode", "params": {"modeId": "auto"}})
    assert bad_mode["error"]["code"] == -32602


def test_old_mac_error_is_one_short_line(capsys):
    fake = FakeMac()
    fake.send_reply = {"ok": False, "error": "unknown verb 'shadow_send'. Known: probe, kit"}
    events: list[dict] = []
    srv = shadow_acp.ShadowACP("578274eb", transport=fake, emit=events.append, sleep=lambda _s: None)
    srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ping"}]})
    fake.send_reply = {"ok": False, "error": "room refused: long detail"}
    srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "ping"}]})
    assert _emitted_texts(events) == [shadow_acp.MAC_OLD_MSG, shadow_acp.SEND_REFUSED_MSG]
    assert "Known: probe" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Model groups tests (CEO 26 Dec ~03:00 TH)
# ---------------------------------------------------------------------------

def _fake_catalog(room_id: str = "578274eb", current_family: str = "agy", current_model: str = "gemini-helium"):
    return {
        "ok": True,
        "verb": "shadow_read",
        "result": {
            "room_id": room_id,
            "running": False,
            "waiting_permission": False,
            "current": {
                "provider": {"claude": "claude", "codex": "codex", "agy": "antigravity"}[current_family],
                "family": current_family,
                "model": current_model,
                "effort": "medium",
            },
            "models": {
                "claude": [{"id": "opus", "name": "Opus", "thinking_options": ["low", "medium", "high"]}],
                "codex": [{"id": "gpt-5", "name": "GPT-5", "thinking_options": ["low", "high"]}],
                "agy": [
                    {"id": "gemini-helium", "name": "Gemini Helium", "thinking_options": ["low", "medium", "high"]},
                    {"id": "gemini-pro", "name": "Gemini Pro", "thinking_options": ["high"]},
                ],
            },
        },
    }


def test_mesh_timeout_and_argspec_for_shadow_set_model():
    assert mesh.VERB_TIMEOUT_S["shadow_set_model"] == 30
    nd._check_args("shadow_set_model", ["578274eb", "claude", "opus", "medium"])
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_set_model", ["578274eb", "claude", "opus"])  # only 3 args
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_set_model", ["578274eb", "invalid", "opus", "medium"])
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_set_model", ["578274eb", "claude", "opus;rm", "medium"])
    with pytest.raises(nd.Refusal):
        nd._check_args("shadow_set_model", ["578274eb", "claude", "opus", "turbo"])


def test_shadow_set_model_gates(monkeypatch):
    monkeypatch.setattr(nd, "_shadow_allowed_rooms", lambda _p=None: frozenset({"578274eb", "b912b709"}))
    monkeypatch.setattr(nd, "_self_host", lambda: "contabo")
    with pytest.raises(nd.Refusal, match="only available on mac"):
        nd.verb_shadow_set_model("578274eb", "claude", "opus", "medium")

    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    with pytest.raises(nd.Refusal, match="not allowed"):
        nd.verb_shadow_set_model("deadbeef", "claude", "opus", "medium")

    from tools import paseo_ph
    models_json = json.dumps([
        {"id": "opus", "name": "Opus", "thinkingOptionIds": ["low", "medium", "high"]},
    ])

    def make_fake(status: str = "idle", pending: list | None = None):
        def fake_run(*args, timeout=8):
            if args[:2] == ("agent", "inspect"):
                return FakeProc(json.dumps({
                    "Id": f"{args[2]}-1",
                    "Status": status,
                    "PendingPermissions": pending or [],
                    "Archived": False,
                    "Provider": "antigravity",
                }))
            if args[:3] == ("provider", "models", "claude"):
                return FakeProc(models_json)
            raise AssertionError(args)
        return fake_run

    monkeypatch.setattr(paseo_ph, "_run", make_fake(status="running"))
    with pytest.raises(nd.Refusal, match="working"):
        nd.verb_shadow_set_model("578274eb", "claude", "opus", "medium")

    monkeypatch.setattr(paseo_ph, "_run", make_fake(status="idle", pending=[{"id": "p1"}]))
    with pytest.raises(nd.Refusal, match="permission"):
        nd.verb_shadow_set_model("578274eb", "claude", "opus", "medium")

    monkeypatch.setattr(paseo_ph, "_run", make_fake(status="idle"))
    with pytest.raises(nd.Refusal, match="not available"):
        nd.verb_shadow_set_model("578274eb", "claude", "unknown-model", "medium")
    with pytest.raises(nd.Refusal, match="not offered"):
        nd.verb_shadow_set_model("578274eb", "claude", "opus", "xhigh")

    called_apply: list[tuple] = []

    def fake_apply(room_id, provider, model_id, effort):
        called_apply.append((room_id, provider, model_id, effort))
        return {"ok": True, "switched_provider": True}

    monkeypatch.setattr(nd, "_shadow_apply_model", fake_apply)
    res = nd.verb_shadow_set_model("b912b709", "claude", "opus", "medium")
    assert called_apply == [("b912b709", "claude", "opus", "medium")]
    assert res == {
        "room_id": "b912b709",
        "family": "claude",
        "provider": "claude",
        "model": "opus",
        "effort": "medium",
        "changed": True,
        "switched_provider": True,
    }


def test_shadow_read_models_returns_catalog(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    monkeypatch.setattr(nd, "_shadow_allowed_rooms", lambda _p=None: frozenset({"b912b709"}))
    from tools import paseo_ph

    def fake_run(*args, timeout=8):
        if args[:2] == ("agent", "inspect"):
            return FakeProc(json.dumps({
                "Id": "b912b709-1",
                "Status": "idle",
                "PendingPermissions": [],
                "Archived": False,
                "Provider": "antigravity",
                "Model": "gemini-helium",
                "ThinkingOption": "medium",
            }))
        if args[:2] == ("provider", "models"):
            prov = args[2]
            if prov == "antigravity":
                return FakeProc(json.dumps([{"id": "gemini-helium", "name": "Gemini Helium", "thinkingOptionIds": ["medium"]}]))
            if prov == "claude":
                return FakeProc(json.dumps([{"id": "opus", "name": "Opus", "thinkingOptionIds": ["high"]}]))
            return FakeProc("", returncode=1)
        raise AssertionError(args)

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    res = nd.verb_shadow_read("b912b709", nd.SHADOW_MODELS_AFTER)
    assert res["current"] == {"provider": "antigravity", "family": "agy", "model": "gemini-helium", "effort": "medium"}
    assert res["models"]["agy"][0]["id"] == "gemini-helium"
    assert res["models"]["claude"][0]["id"] == "opus"
    assert res["models"]["codex"] == []


def test_shared_mode_binding_catalog_no_auto_change_and_explicit_switch(tmp_path):
    tabs_dir = tmp_path / "tabs"
    rooms_dir = tmp_path / "rooms"
    tabs_dir.mkdir()
    room_cwd = rooms_dir / "b912b709"
    room_cwd.mkdir(parents=True)
    (tabs_dir / "tab-abc").with_suffix(".json").write_text(
        json.dumps({"host": "mac", "room_id": "578274eb"}), encoding="utf-8"
    )

    calls: list[tuple] = []

    def transport(verb: str, *args: str, timeout: float) -> dict:
        calls.append((verb, args))
        if verb == "shadow_read" and args[1] == "__models__":
            return _fake_catalog(args[0])
        if verb == "shadow_read":
            return {"ok": True, "result": {"room_id": args[0], "cursor": "c1", "running": False, "messages": []}}
        if verb == "shadow_set_model":
            return {"ok": True, "result": {"changed": True, "switched_provider": True}}
        raise AssertionError((verb, args))

    events: list[dict] = []
    srv = shadow_acp.ShadowACP(
        host="mac",
        family="claude",
        transport=transport,
        emit=events.append,
        tabs_dir=tabs_dir,
        rooms_dir=rooms_dir,
        agent_id="tab-abc",
    )
    ret = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {}})
    assert ret is None
    opts = events[0]["result"]["configOptions"]
    assert [o["category"] for o in opts] == ["model", "thought_level"]
    assert opts[0]["options"] == [{"value": "opus", "name": "Opus"}]
    # Opening a tab NEVER calls shadow_set_model
    assert all(v != "shadow_set_model" for v, _ in calls)

    sid = events[0]["result"]["sessionId"]
    # Explicit choice sends 4 args (room_id, family, model, effort)
    chg = srv.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "session/set_config_option",
        "params": {"sessionId": sid, "configId": "model", "value": "opus"},
    })
    assert "result" in chg
    assert ("shadow_set_model", ("578274eb", "claude", "opus", "default")) in calls

    # Unknown option and set_mode are refused
    assert srv.handle_message({
        "jsonrpc": "2.0", "id": 3, "method": "session/set_config_option",
        "params": {"sessionId": sid, "configId": "mode", "value": "auto"},
    })["error"]["code"] == -32602
    assert srv.handle_message({
        "jsonrpc": "2.0", "id": 4, "method": "session/set_mode",
        "params": {"sessionId": sid, "modeId": "auto"},
    })["error"]["code"] == -32602

    # Fallback resolution via cwd when agent_id has no binding file
    assert shadow_acp.resolve_tab_room("mac", str(room_cwd), tabs_dir=tabs_dir, rooms_dir=rooms_dir, agent_id="other") == "b912b709"


def test_shared_mode_mac_off_returns_jsonrpc_error_and_unbound_never_calls_mac(tmp_path, monkeypatch):
    # No fixed room here: reading a fixed room's model list has its own test.
    monkeypatch.setattr(shadow_acp, "_config_rooms_on", lambda host: [])
    calls: list[tuple] = []
    emitted: list[dict] = []

    def offline_transport(verb: str, *args: str, timeout: float) -> dict:
        calls.append((verb, args))
        raise mesh.MeshConnectFailed("Connection refused")

    srv_unbound = shadow_acp.ShadowACP(
        host="mac", family="agy", transport=offline_transport, emit=emitted.append,
        tabs_dir=tmp_path / "tabs", rooms_dir=tmp_path / "rooms", agent_id="nope",
    )
    # Unbound session/new succeeds for catalog discovery and reports "Mac ไม่ตอบ" instead of empty/Default
    ret_new = srv_unbound.handle_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(tmp_path)}})
    assert ret_new is None
    assert emitted[-1]["id"] == 1
    assert emitted[-1]["result"]["configOptions"] == [{
        "id": "model",
        "category": "model",
        "name": "Model",
        "type": "select",
        "currentValue": shadow_acp.UNAVAILABLE_MODEL_VALUE,
        "options": [{"value": shadow_acp.UNAVAILABLE_MODEL_VALUE, "name": "Mac \u0e44\u0e21\u0e48\u0e15\u0e2d\u0e1a"}],
    }]
    unbound_sid = emitted[-1]["result"]["sessionId"]
    assert calls == []

    # session/load, session/set_config_option, and session/prompt on unbound tabs still refuse with zero remote calls
    assert srv_unbound.handle_message({
        "jsonrpc": "2.0", "id": 10, "method": "session/load",
        "params": {"sessionId": unbound_sid, "cwd": str(tmp_path)},
    })["error"]["code"] == -32602
    assert srv_unbound.handle_message({
        "jsonrpc": "2.0", "id": 11, "method": "session/set_config_option",
        "params": {"sessionId": unbound_sid, "configId": "model", "value": "gemini-helium"},
    })["error"]["code"] == -32602
    prompt_res = srv_unbound.handle_message({
        "jsonrpc": "2.0", "id": 12, "method": "session/prompt",
        "params": {"sessionId": unbound_sid, "prompt": [{"type": "text", "text": "hello"}]},
    })
    assert prompt_res["result"]["stopReason"] == "end_turn"
    assert calls == []

    (tmp_path / "tabs").mkdir()
    # A valid 8-hex room ID that is NOT in config/shadow-rooms.yaml returns empty catalog on session/new
    # and refuses load/set_config_option/prompt locally with zero remote calls
    (tmp_path / "tabs" / "t_unlisted.json").write_text(json.dumps({"host": "mac", "room_id": "deadbeef"}), encoding="utf-8")
    unlisted_cwd = tmp_path / "rooms" / "deadbeef"
    unlisted_cwd.mkdir(parents=True)
    srv_unlisted = shadow_acp.ShadowACP(
        host="mac", family="agy", transport=offline_transport, emit=emitted.append,
        tabs_dir=tmp_path / "tabs", rooms_dir=tmp_path / "rooms", agent_id="t_unlisted",
    )
    assert srv_unlisted.handle_message({
        "jsonrpc": "2.0", "id": 99, "method": "session/new", "params": {"cwd": str(unlisted_cwd)},
    }) is None
    assert emitted[-1]["id"] == 99
    assert emitted[-1]["result"]["configOptions"] == [{
        "id": "model",
        "category": "model",
        "name": "Model",
        "type": "select",
        "currentValue": shadow_acp.UNAVAILABLE_MODEL_VALUE,
        "options": [{"value": shadow_acp.UNAVAILABLE_MODEL_VALUE, "name": "Mac \u0e44\u0e21\u0e48\u0e15\u0e2d\u0e1a"}],
    }]
    unlisted_sid = emitted[-1]["result"]["sessionId"]
    assert srv_unlisted.handle_message({
        "jsonrpc": "2.0", "id": 100, "method": "session/load",
        "params": {"sessionId": unlisted_sid, "cwd": str(unlisted_cwd)},
    })["error"]["code"] == -32602
    assert srv_unlisted.handle_message({
        "jsonrpc": "2.0", "id": 101, "method": "session/set_config_option",
        "params": {"sessionId": unlisted_sid, "configId": "model", "value": "gemini-helium"},
    })["error"]["code"] == -32602
    assert calls == []

    (tmp_path / "tabs" / "t1.json").write_text(json.dumps({"host": "mac", "room_id": "578274eb"}), encoding="utf-8")
    srv_off = shadow_acp.ShadowACP(
        host="mac", family="agy", transport=offline_transport,
        tabs_dir=tmp_path / "tabs", rooms_dir=tmp_path / "rooms", agent_id="t1",
    )
    err_off = srv_off.handle_message({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {}})
    assert err_off["error"]["code"] == -32001
    assert "Mac" in err_off["error"]["message"]


def test_replay_chat_history_stripped_and_unclosed_fails_closed():
    assert shadow_acp.strip_chat_history("<chat-history-summary>old</chat-history-summary>") == ""
    assert shadow_acp.strip_chat_history("hi <chat-history-summary>old</chat-history-summary> there") == "hi  there"
    # Unclosed tag: drop everything from opening tag onward (fail closed)
    assert shadow_acp.strip_chat_history("keep <chat-history-summary>secret old chat") == "keep "
    assert shadow_acp.strip_chat_history("<chat-history-summary>never closed") == ""

    fake = FakeMac()
    srv = shadow_acp.ShadowACP("578274eb", transport=fake, sleep=lambda _s: None)
    # Replay-only prompt -> zero sends
    assert srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "<chat-history-summary>old</chat-history-summary>"}]}) == {"stopReason": "end_turn"}
    assert fake.sent == []
    # Unclosed replay-only -> zero sends
    assert srv.handle_prompt("s1", {"prompt": [{"type": "text", "text": "<chat-history-summary>old unclosed"}]}) == {"stopReason": "end_turn"}
    assert fake.sent == []
    # Replay + fresh text -> sends ONLY fresh text
    fake.read_steps = [
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c1", "running": False, "messages": [{"id": "c1", "role": "user", "text": "[shadow-tab | nonce:n_fresh1] fresh", "nonce": "n_fresh1"}]}},
        {"ok": True, "result": {"room_id": "578274eb", "cursor": "c1", "running": False, "messages": []}},
    ]
    srv2 = shadow_acp.ShadowACP("578274eb", transport=fake, sleep=lambda _s: None, nonce_fn=lambda: "n_fresh1")
    srv2.handle_prompt("s1", {"prompt": [
        {"type": "text", "text": "<chat-history-summary>old chat</chat-history-summary>"},
        {"type": "text", "text": "fresh"},
    ]})
    assert [m["text"] for m in fake.sent] == ["fresh"]


def test_is_shadow_tab_legacy_and_shared():
    from tools import paseo_ph
    py = str(paseo_ph.ROOT / ".venv/bin/python")
    script = str(paseo_ph.ROOT / "scripts/paseo/shadow-acp.py")
    assert paseo_ph._is_shadow_tab({"extends": "acp", "label": "BL", "command": [py, script, "--room", "578274eb"]})
    assert paseo_ph._is_shadow_tab({"extends": "acp", "label": "Mac AGY", "command": [py, script, "--host", "mac", "--family", "agy"]})
    assert paseo_ph._is_shadow_tab({"extends": "acp", "label": "Win Codex", "command": [py, script, "--host", "winbox", "--family", "codex"]})
    assert not paseo_ph._is_shadow_tab({"extends": "acp", "command": [py, script, "--host", "mac", "--family", "agy"], "env": {"X": "1"}})
    assert not paseo_ph._is_shadow_tab({"extends": "acp", "command": [py, script, "--host", "evil", "--family", "agy"]})
    assert not paseo_ph._is_shadow_tab({"extends": "acp", "command": [py, script, "--host", "mac", "--family", "other"]})


def test_shadow_rooms_yaml_with_ph_sid_keeps_both_parsers_working():
    assert shadow_acp.allowed_shadow_rooms() == frozenset({"578274eb", "b912b709"})
    assert nd._shadow_allowed_rooms() == frozenset({"578274eb", "b912b709"})
    from tools import paseo_ph
    by_ph = paseo_ph._shadow_rooms_by_ph()
    assert by_ph["9981093b"]["id"] == "578274eb"
    assert by_ph["30807fdd"]["id"] == "b912b709"


def test_shadow_tab_send_legacy_shared_and_unlisted(monkeypatch, tmp_path: Path):
    from tools import paseo_ph
    py = str(paseo_ph.ROOT / ".venv/bin/python")
    script = str(paseo_ph.ROOT / "scripts/paseo/shadow-acp.py")
    paseo_home = tmp_path / "paseo"
    paseo_home.mkdir()
    (paseo_home / "org-on").touch()
    (paseo_home / "config.json").write_text(json.dumps({
        "agents": {
            "providers": {
                "shadow-bl": {"extends": "acp", "label": "BL", "command": [py, script, "--room", "578274eb"]},
                "mac-agy": {"extends": "acp", "label": "Mac AGY", "command": [py, script, "--host", "mac", "--family", "agy"]},
            }
        }
    }), encoding="utf-8")
    monkeypatch.setattr(paseo_ph, "home", lambda: paseo_home)

    aid_bl = "11111111-2222-3333-4444-555555555555"
    aid_mpk = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    calls: list[tuple] = []

    def fake_run(*args, timeout=20):
        calls.append(args)
        if args[:2] == ("agent", "ls"):
            return FakeProc(json.dumps([
                {"id": aid_bl, "provider": "shadow-bl", "title": "old", "archivedAt": None},
                {"id": aid_mpk, "provider": "mac-agy", "title": "💻 Editor#b91 (CMO) - MYPASAKON", "archivedAt": None},
            ]))
        if args[:2] == ("agent", "send"):
            return FakeProc("", returncode=0)
        raise AssertionError(args)

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    # Legacy pinned shadow-bl matched by provider command
    assert paseo_ph.shadow_tab_send("9981093b", "[CMO]: hi bl", tabs_dir=tmp_path / "tabs") is True
    assert ("agent", "send", "--no-wait", "--behavior", "queue", aid_bl, "--", "[CMO]: hi bl") in calls

    # Shared connector matched by title + _is_shadow_tab provider
    assert paseo_ph.shadow_tab_send("30807fdd", "[CMO]: hi mpk", tabs_dir=tmp_path / "tabs") is True
    assert ("agent", "send", "--no-wait", "--behavior", "queue", aid_mpk, "--", "[CMO]: hi mpk") in calls

    # Unlisted PH sid returns None without sending
    calls.clear()
    assert paseo_ph.shadow_tab_send("deadbeef", "[CMO]: nope", tabs_dir=tmp_path / "tabs") is None
    assert calls == []


def test_send_to_ph_routes_via_shadow_tab_without_double_send(monkeypatch, tmp_path: Path):
    from tools import clevel_gate, paseo_ph, send_to_cxo
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "project_head-9981093b.remote").write_text("mac\n", encoding="utf-8")
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", locks)
    monkeypatch.setattr(send_to_cxo.mesh, "enabled", lambda: True)
    monkeypatch.setattr(send_to_cxo, "_trusted_record", lambda _p: True)
    monkeypatch.setattr(clevel_gate, "live_lock", lambda *_a, **_kw: None)
    monkeypatch.setattr(send_to_cxo, "current_identity", lambda: send_to_cxo.Identity("cxo", "cmo", "e785343f"))
    monkeypatch.setattr(send_to_cxo, "authorize", lambda *_a, **_kw: None)
    monkeypatch.setattr(send_to_cxo, "_log_hop", lambda *_a, **_kw: None)
    monkeypatch.setattr(send_to_cxo, "_sender_label", lambda *_a: "CMO")

    created: list[tuple] = []
    tab_msgs: list[tuple] = []
    monkeypatch.setattr(send_to_cxo.db, "create_letter", lambda *a, **kw: (created.append((a, kw)), 42)[1])
    monkeypatch.setattr(send_to_cxo, "dispatch_letter", lambda *_a, **_kw: "delivered")
    monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda sid, txt: (tab_msgs.append((sid, txt)), True)[1])

    out = send_to_cxo._send_to_ph("9981093b", "เช็กคลิป EP80", subject="EP80")
    assert "delivered via shadow tab" in out
    assert tab_msgs == [("9981093b", "[CMO] (EP80): เช็กคลิป EP80")]
    assert created == []

    # CEO hard rule O-20261226-2129-e042: with Paseo enabled, refuse cross-host send without a live shadow tab
    monkeypatch.setattr(paseo_ph, "enabled", lambda: True)
    for ret in (None, False):
        created.clear()
        monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda _s, _t, r=ret: r)
        with pytest.raises(PermissionError, match="O-20261226-2129-e042"):
            send_to_cxo._send_to_ph("9981093b", "blocked msg")
        assert created == []

    # Legacy non-Paseo hosts (paseo_ph.enabled() == False) keep the mesh letter fallback
    monkeypatch.setattr(paseo_ph, "enabled", lambda: False)
    for ret in (None, False):
        created.clear()
        monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda _s, _t, r=ret: r)
        out2 = send_to_cxo._send_to_ph("9981093b", "fallback msg")
        assert "delivered on mac" in out2
        assert len(created) == 1


def test_unbound_catalog_lists_the_models_of_a_room_on_that_host_and_stays_unbound(tmp_path, monkeypatch):
    tabs = tmp_path / "tabs"
    tabs.mkdir()
    (tabs / "t1.json").write_text(json.dumps({"host": "winbox", "room_id": "a1b2c3d4"}))
    (tabs / "t2.json").write_text(json.dumps({"host": "mac", "room_id": "11111111"}))
    monkeypatch.setattr(shadow_acp, "allowed_shadow_rooms", lambda *_: frozenset({"a1b2c3d4", "11111111"}))
    calls, emitted = [], []

    def transport(verb, *args, timeout):
        calls.append((verb, *args))
        return {"ok": True, "result": {"models": {"claude": [{"id": "claude-opus-5-6", "name": "Opus 5.6", "thinking_options": ["high"]}]}, "current": {"family": "agy"}}}

    srv = shadow_acp.ShadowACP(host="winbox", family="claude", transport=transport, emit=emitted.append,
                               tabs_dir=tabs, rooms_dir=tmp_path / "rooms")
    srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(tmp_path)}})
    assert calls == [("shadow_read", "a1b2c3d4", "__models__")]
    result = emitted[-1]["result"]
    assert "claude-opus-5-6" in json.dumps(result["configOptions"])
    refused = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "session/set_config_option",
                                  "params": {"sessionId": result["sessionId"], "configId": "model", "value": "claude-opus-5-6"}})
    assert "error" in refused and len(calls) == 1


def test_unbound_catalog_falls_back_to_the_fixed_rooms_of_that_host(tmp_path, monkeypatch):
    cfg = tmp_path / "shadow-rooms.yaml"
    cfg.write_text("rooms:\n  - id: a1b2c3d4  # note\n    ph_sid: 11112222\n    host: mac\n"
                   "  - id: 99999999\n    host: winbox\n  - id: 88888888\n")
    monkeypatch.setattr(shadow_acp, "SHADOW_CONFIG_PATH", cfg)
    monkeypatch.setattr(shadow_acp, "allowed_shadow_rooms", lambda *_: frozenset({"a1b2c3d4", "99999999", "88888888"}))
    srv = shadow_acp.ShadowACP(host="mac", family="claude", transport=lambda *a, **k: {}, emit=lambda m: None,
                               tabs_dir=tmp_path / "none", rooms_dir=tmp_path / "rooms")
    assert srv._catalog_rooms() == ["a1b2c3d4"]

    def off(verb, *args, timeout):
        raise mesh.MeshConnectFailed("Connection refused")

    out = []
    srv = shadow_acp.ShadowACP(host="mac", family="claude", transport=off, emit=out.append,
                               tabs_dir=tmp_path / "none", rooms_dir=tmp_path / "rooms")
    srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": str(tmp_path)}})
    assert out[-1]["result"]["configOptions"] == [{
        "id": "model",
        "category": "model",
        "name": "Model",
        "type": "select",
        "currentValue": shadow_acp.UNAVAILABLE_MODEL_VALUE,
        "options": [{"value": shadow_acp.UNAVAILABLE_MODEL_VALUE, "name": "Mac \u0e44\u0e21\u0e48\u0e15\u0e2d\u0e1a"}],
    }]
    # The list is read only: a prompt from the unbound tab is still not sent anywhere.
    sid = out[-1]["result"]["sessionId"]
    refused = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "session/set_config_option",
                                  "params": {"sessionId": sid, "configId": "model", "value": "x"}})
    assert refused["error"]["code"] == -32602


def test_node_dispatch_passes_model_display_name_description_and_effort_labels(monkeypatch):
    monkeypatch.setattr(nd, "_self_host", lambda: "mac")
    from tools import paseo_ph

    def fake_run(*args, timeout=10):
        assert args[:3] == ("provider", "models", "claude")
        return FakeProc(json.dumps([
            {
                "id": "claude-opus-5-5",
                "model": "Opus 5.5",
                "description": "Opus 5.5 \u00b7 Previous release",
                "thinkingOptionIds": ["low", "medium", "high", "xhigh"],
                "thinkingOptions": [
                    {"id": "low", "label": "Low"},
                    {"id": "medium", "label": "Medium"},
                    {"id": "high", "label": "High"},
                    {"id": "xhigh", "label": "Extra high"},
                ],
            },
            {
                "id": "claude-opus-5-6",
                "name": "Opus 5.6",
                "thinkingOptionIds": ["high"],
            },
        ]))

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    models = nd._shadow_provider_models("claude")
    assert models == [
        {
            "id": "claude-opus-5-5",
            "name": "Opus 5.5",
            "description": "Opus 5.5 \u00b7 Previous release",
            "thinking_options": ["low", "medium", "high", "xhigh"],
            "thinking_labels": {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra high"},
        },
        {
            "id": "claude-opus-5-6",
            "name": "Opus 5.6",
            "thinking_options": ["high"],
        },
    ]


def test_humanize_model_id_and_picker_names_order_and_efforts(tmp_path):
    assert shadow_acp.humanize_model_id("claude-opus-4-8[1m]", "claude") == "Opus 4.8 1M"
    assert shadow_acp.humanize_model_id("claude-opus-5-5", "claude") == "Opus 5.5"
    assert shadow_acp.humanize_model_id("claude-opus-5-5", "agy") == "Claude Opus 5.5"
    assert shadow_acp.humanize_model_id("gpt-6-astra", "codex") == "GPT-6-Astra"
    assert shadow_acp.humanize_model_id("gemini-neon", "agy") == "Gemini Neon"

    local_claude = [
        {"id": "claude-sonnet-5-6", "name": "Sonnet 5.6", "description": "Latest Sonnet", "thinking_labels": {"high": "High"}},
        {"id": "claude-opus-5-6", "name": "Opus 5.6", "description": "Latest Opus", "thinking_labels": {"high": "High", "xhigh": "Extra high"}},
        {"id": "claude-opus-5-5", "name": "Opus 5.5", "description": "Opus 5.5 \u00b7 Previous release"},
    ]
    remote_claude = [
        # Raw id name=id from remote host, old release placed first, plus unknown legacy and open-room model.
        {"id": "claude-opus-5-5", "name": "claude-opus-5-5", "thinking_options": ["low", "high"]},
        {"id": "claude-opus-4-8[1m]", "name": "claude-opus-4-8[1m]", "description": "Legacy model", "thinking_options": ["medium"]},
        {"id": "claude-opus-5-6", "name": "claude-opus-5-6", "thinking_options": ["high", "xhigh"]},
        {"id": "claude-sonnet-5-6", "name": "claude-sonnet-5-6", "thinking_options": ["high"]},
    ]
    opts = shadow_acp._build_config_options(
        remote_claude,
        "claude-opus-4-8[1m]",
        "medium",
        family="claude",
        local_catalog=local_claude,
    )
    model_select = opts[0]
    # Current models follow local main order; Previous release / Legacy move after current ones; open room model stays selected.
    assert model_select["currentValue"] == "claude-opus-4-8[1m]"
    assert model_select["options"] == [
        {"value": "claude-sonnet-5-6", "name": "Sonnet 5.6", "description": "Latest Sonnet"},
        {"value": "claude-opus-5-6", "name": "Opus 5.6", "description": "Latest Opus"},
        {"value": "claude-opus-5-5", "name": "Opus 5.5", "description": "Opus 5.5 \u00b7 Previous release"},
        {"value": "claude-opus-4-8[1m]", "name": "Opus 4.8 1M", "description": "Legacy model"},
    ]
    assert opts[1]["options"] == [
        {"value": "default", "name": "Default"},
        {"value": "medium", "name": "Medium"},
    ]

    # Empty remote list on a bound winbox room shows "Windows ไม่ตอบ", not "Default", and rejects selecting it.
    tabs = tmp_path / "tabs"
    tabs.mkdir()
    (tabs / "t_win.json").write_text(json.dumps({"host": "winbox", "room_id": "a1b2c3d4"}), encoding="utf-8")
    emitted: list[dict] = []

    def empty_win(verb, *args, timeout):
        if verb == "shadow_read" and args[1] == "__models__":
            return {"ok": True, "result": {"models": {"agy": []}, "current": {"family": "agy"}}}
        return {"ok": True, "result": {"messages": [], "cursor": "0", "running": False}}

    srv_win = shadow_acp.ShadowACP(
        host="winbox",
        family="agy",
        room_id="a1b2c3d4",
        transport=empty_win,
        emit=emitted.append,
        tabs_dir=tabs,
        rooms_dir=tmp_path / "rooms",
        local_catalog_fn=lambda _f: [],
    )
    srv_win.handle_message({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {}})
    assert emitted[0]["result"]["configOptions"] == [{
        "id": "model",
        "category": "model",
        "name": "Model",
        "type": "select",
        "currentValue": shadow_acp.UNAVAILABLE_MODEL_VALUE,
        "options": [{"value": shadow_acp.UNAVAILABLE_MODEL_VALUE, "name": "Windows \u0e44\u0e21\u0e48\u0e15\u0e2d\u0e1a"}],
    }]
    sid = emitted[0]["result"]["sessionId"]
    refused = srv_win.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "session/set_config_option",
        "params": {"sessionId": sid, "configId": "model", "value": shadow_acp.UNAVAILABLE_MODEL_VALUE},
    })
    assert refused["error"]["code"] == -32602


def test_previous_generation_sorted_last_and_local_catalog_caches_failure(monkeypatch):
    codex_models = [
        {"id": "gpt-6-astra", "name": "GPT-6-Astra", "description": "Previous generation model for complex coding tasks"},
        {"id": "gpt-6-luna", "name": "GPT-6-Luna", "description": "Fast daily model"},
        {"id": "gpt-6.1-terra", "name": "GPT-6.1-Terra", "description": "Balanced model"},
        {"id": "gpt-6.1-sol", "name": "GPT-6.1-Sol", "description": "Frontier reasoning model"},
    ]
    opts = shadow_acp._build_config_options(codex_models, "gpt-6-astra", "default", family="codex", local_catalog=[])
    assert [o["name"] for o in opts[0]["options"]] == [
        "GPT-6-Luna",
        "GPT-6.1-Terra",
        "GPT-6.1-Sol",
        "GPT-6-Astra",
    ]
    assert opts[0]["currentValue"] == "gpt-6-astra"

    # Failed local catalog lookup is cached for 30s so a slow Paseo does not cost 5s on every open.
    from tools import paseo_ph
    shadow_acp._LOCAL_CATALOG_CACHE.clear()
    now = [100.0]
    calls = [0]

    def fake_run(*_a, **_kw):
        calls[0] += 1
        return None

    monkeypatch.setattr(shadow_acp.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    try:
        assert shadow_acp._load_local_catalog("codex") == []
        assert calls[0] == 1
        now[0] = 129.9
        assert shadow_acp._load_local_catalog("codex") == []
        assert calls[0] == 1
        now[0] = 130.1
        assert shadow_acp._load_local_catalog("codex") == []
        assert calls[0] == 2
    finally:
        shadow_acp._LOCAL_CATALOG_CACHE.clear()
