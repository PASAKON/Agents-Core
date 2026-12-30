"""A request that agy never answers must still get an answer: Paseo waits for it without a limit, and one such
`session/set_model` locked the COS room until a restart of the daemon (30 Dec 2026)."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "scripts" / "paseo" / "acp-default-mode.py"
TIMEOUT_S = 1.0

# Answers a request the way its params say: {"after": s}, {"never": true} or {"exit": true}.
SERVER = '''
import json, sys, threading, time
lock = threading.Lock()
def answer(rid, after):
    time.sleep(after)
    with lock:
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"from": "agy"}}), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    p = msg.get("params") or {}
    if p.get("exit"):
        sys.exit(0)
    if not p.get("never"):
        threading.Thread(target=answer, args=(msg["id"], p.get("after", 0)), daemon=True).start()
'''


class Client:
    def __init__(self, tmp_path: Path) -> None:
        server = tmp_path / "server.py"
        server.write_text(SERVER, encoding="utf-8")
        env = {**os.environ, "ORG_ACP_CONTROL_TIMEOUT_S": str(TIMEOUT_S), "ORG_ACP_INIT_CACHE": str(tmp_path / "init")}
        self.p = subprocess.Popen([sys.executable, str(WRAPPER), sys.executable, str(server)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.p.stdout:
            self.lines.put(json.loads(line))

    def ask(self, rid, method: str, **params) -> None:
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).encode() + b"\n")
        self.p.stdin.flush()

    def get(self, within: float = 15) -> dict:
        return self.lines.get(timeout=within)

    def nothing_for(self, seconds: float) -> bool:
        time.sleep(seconds)
        return self.lines.empty()


@pytest.fixture
def client(tmp_path):
    c = Client(tmp_path)
    c.ask("up", "session/list")          # the wrapper and the server run
    assert c.get()["id"] == "up"
    yield c
    c.p.kill()
    c.p.wait()


@pytest.mark.parametrize("method,params", [
    ("session/set_model", {"modelId": "m"}), ("session/set_mode", {"modeId": "default"}),
    ("session/set_config_option", {"configId": "model", "value": "m"})])
def test_a_control_request_without_an_answer_gets_an_error(client, method, params):
    client.ask(7, method, never=True, **params)
    got = client.get()
    assert got["id"] == 7 and got["error"]["code"] == -32000 and "timed out" in got["error"]["message"]


def test_the_late_answer_is_dropped_and_the_chat_goes_on(client):
    client.ask(1, "session/set_model", after=TIMEOUT_S * 2)
    assert "error" in client.get()
    assert client.nothing_for(TIMEOUT_S * 2)
    client.ask(2, "session/set_model")
    assert client.get() == {"jsonrpc": "2.0", "id": 2, "result": {"from": "agy"}}


def test_an_answer_in_time_comes_once(client):
    client.ask(1, "session/set_model")
    assert client.get()["result"] == {"from": "agy"}
    assert client.nothing_for(TIMEOUT_S * 1.5)


@pytest.mark.parametrize("method", ["session/prompt", "session/load", "session/new"])
def test_a_long_request_has_no_time_limit(client, method):
    client.ask(1, method, after=TIMEOUT_S * 2)
    assert client.get()["result"] == {"from": "agy"}


def test_each_open_request_gets_an_error_when_the_server_ends(client):
    client.ask(1, "session/prompt", never=True)
    client.ask("b", "session/set_model", never=True)
    client.ask(3, "session/load", exit=True)
    got = [client.get(TIMEOUT_S * 10) for _ in range(3)]
    assert {g["id"] for g in got} == {1, "b", 3} and all(g["error"]["code"] == -32000 for g in got)
    client.p.wait(timeout=10)            # it does not stay behind
    assert client.nothing_for(TIMEOUT_S * 0.2)


def test_an_initialize_answered_from_the_kept_copy_gets_no_second_answer(tmp_path):
    first = Client(tmp_path)
    first.ask(0, "initialize")
    first.get()
    first.p.kill()
    kept_dir = tmp_path / "init"
    kept_dir.mkdir(exist_ok=True)
    import importlib.util
    sys.path.insert(0, str(WRAPPER.parent))
    spec = importlib.util.spec_from_file_location("acp_open_requests", WRAPPER)
    acp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acp)
    os.environ["ORG_ACP_INIT_CACHE"], before = str(kept_dir), os.environ.get("ORG_ACP_INIT_CACHE")
    try:
        path, _ = acp._init_cache([sys.executable, str(tmp_path / "server.py")], b'{"id": 0, "method": "initialize"}')
    finally:
        if before is None:
            del os.environ["ORG_ACP_INIT_CACHE"]
        else:
            os.environ["ORG_ACP_INIT_CACHE"] = before
    acp._keep(path, {"protocolVersion": 1})
    c = Client(tmp_path)
    c.ask(0, "initialize", exit=True)
    assert c.get()["result"] == {"protocolVersion": 1}
    c.p.wait(timeout=10)
    assert c.nothing_for(0.3)
