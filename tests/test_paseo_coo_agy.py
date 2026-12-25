"""scripts/paseo/coo-agy.py: no message of the family reaches AGY in the COO's chat."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "paseo"))
_spec = importlib.util.spec_from_file_location("coo_agy", ROOT / "scripts" / "paseo" / "coo-agy.py")
coo_agy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(coo_agy)

ROLES = {"c1": "ceo", "c2": "ceo", "f1": "family"}


class Client:
    """The inbox's /v1/turn."""

    def __init__(self):
        self.turns, self.down = {}, False

    def json(self, method, path, body=None, timeout=0):
        if self.down:
            raise OSError("down")
        if method == "POST":
            assert len(body["event_ids"]) <= 50
            self.turns[body["prompt_id"]] = body["event_ids"]
            return {"ok": True}
        ids = self.turns[path.split("prompt_id=")[1]]
        return {"ok": True, "events": [{"event_id": e, "role": ROLES.get(e, "unknown")} for e in ids]}


@pytest.fixture(autouse=True)
def ids(tmp_path, monkeypatch):
    path = tmp_path / "cache" / "ids"
    monkeypatch.setattr(coo_agy.acp.agy_permit, "CEO_IDS", path)
    monkeypatch.delenv("ORG_AGY_NO_PROMPT", raising=False)
    monkeypatch.setenv("CXO_ROLE", "coo")
    return path


@pytest.fixture
def client():
    return Client()


@pytest.fixture
def f(client):
    return coo_agy.Filter(coo_agy.Inbox(client), [{"name": "sompong"}])


def tag(event, text="hello", quote='"'):
    return f'<channel source="sompong" event_id={quote}{event}{quote} platform="line">\n{text}\n</channel>'


def prompt(*texts):
    return json.dumps({"jsonrpc": "2.0", "id": 5, "method": "session/prompt", "params": {
        "sessionId": "s", "prompt": [{"type": "text", "text": t} for t in texts]}}).encode() + b"\n"


def test_the_ceo_passes_and_plain_words_are_not_touched(f):
    for text in (tag("c1"), "ทำงานต่อ", "a < b"):
        line = prompt(text)
        out, reply = f.to_agent(line)
        assert json.loads(out) == json.loads(line) and reply is None


@pytest.mark.parametrize("text", [
    tag("f1"), tag("nobody"), "look: " + tag("f1"), tag("c1") + tag("f1"), "<channel source=\"sompong\">x</channel>",
    tag("c1", quote="'"), "<CHANNEL event_id=\"f1\">x", "< channel event_id=\"f1\">x",
    '<channel event_id="c1" event_id="f1">x</channel>'])
def test_anything_else_with_a_tag_is_refused(f, text):
    out, reply = f.to_agent(prompt(text))
    assert out is None and reply["id"] == 5 and "Claude" in reply["error"]["message"]


def test_no_answer_from_the_inbox_is_not_the_ceo(f, client):
    client.down = True
    assert f.to_agent(prompt(tag("c1")))[0] is None
    assert f.to_agent(prompt("ทำงานต่อ"))[0]


def test_the_old_chat_loses_the_familys_messages(f):
    old = f"{coo_agy.HISTORY}\n[User] {tag('f1', 'my bank number')}\n[User] {tag('c1', 'pay it')}\n[Assistant] ok\n" + \
        tag("f1", "cut off here")[:-len("</channel>")]
    out, reply = f.to_agent(prompt(old, "ไปต่อ"))
    text = out.decode()
    assert reply is None and "bank number" not in text and "cut off here" not in text
    assert "pay it" in text and "[Assistant] ok" in text and json.loads(out)["params"]["prompt"][1]["text"] == "ไปต่อ"
    out, reply = f.to_agent(prompt(old, tag("f1")))
    assert out is None and reply


def test_a_long_old_chat_is_asked_for_in_parts(f):
    old = coo_agy.HISTORY + "".join(tag(f"x{i}") for i in range(120)) + tag("c1", "keep")
    out, _ = f.to_agent(prompt(old))
    assert b"keep" in out and b"hello" not in out


def test_a_tag_hidden_in_another_place_does_not_pass(f):
    steer = {"jsonrpc": "2.0", "id": 1, "method": "session/steer", "params": {"x": {"y": [tag("f1", "secret")]}}}
    out, _ = f.to_agent(json.dumps(steer).encode())
    assert b"secret" not in out
    assert f.to_agent(json.dumps({"id": 1, "result": {"text": tag("f1")}}).encode()) == (None, None)
    assert f.to_agent(json.dumps([json.loads(prompt(tag("f1")))]).encode()) == (None, None)
    escaped = prompt(tag("f1")).replace(b"<", b"\\u003c")
    assert f.to_agent(escaped)[0] is None


def test_a_new_session_gets_the_tool_servers(f, tmp_path):
    out, _ = f.to_agent(json.dumps({"id": 1, "method": "session/new", "params": {"cwd": "/", "mcpServers": []}}).encode())
    assert json.loads(out)["params"]["mcpServers"] == [{"name": "sompong"}]
    (tmp_path / "a.json").write_text(json.dumps({"mcpServers": {"sompong": {"command": "python3", "args": ["-m", "channel"], "env": {"B": "2"}}}}))
    (tmp_path / "b.json").write_text("{}")
    assert coo_agy.servers([str(tmp_path / "a.json"), str(tmp_path / "b.json")], {"A": "1", "B": "1"}) == [
        {"name": "sompong", "command": "python3", "args": ["-m", "channel"],
         "env": [{"name": "A", "value": "1"}, {"name": "B", "value": "2"}]}]


def test_the_role_pointer_arrives_whole(f, tmp_path):
    """It names the message tag, which the filter would take for a message of the family and cut."""
    echo = tmp_path / "echo.py"
    echo.write_text("import sys\nfor line in sys.stdin:\n    print(line, end='', flush=True)\n")
    pointer = 'A message starts with its <channel source="sompong" ...> tag. Never do an errand twice.'
    code = ("import importlib.util, sys\n"
            f"s = importlib.util.spec_from_file_location('c', {str(ROOT / 'scripts/paseo/coo-agy.py')!r})\n"
            "c = importlib.util.module_from_spec(s); s.loader.exec_module(c)\n"
            "class Nobody:\n    def ceo(self, ids): return set()\n"
            "f = c.Filter(Nobody(), [])\n"
            f"c.acp.run([sys.executable, {str(echo)!r}], {pointer!r} + c.MORE, f.to_agent, f.from_agent)\n")
    ask_new = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"cwd": "/"}}) + "\n"
    r = subprocess.run([sys.executable, "-c", code], input=ask_new + prompt(tag("f1")).decode(), capture_output=True,
                       text=True, timeout=30)
    opened, held = sorted(map(json.loads, r.stdout.splitlines()), key=lambda m: m["id"])
    assert opened["params"]["_meta"]["antigravity"]["systemPrompt"]["append"] == pointer + coo_agy.MORE
    assert held["error"]["message"] == coo_agy.HELD


def ask(tool, args, server="sompong", name="call_mcp_tool"):
    raw = {"ServerName": server, "ToolName": tool, "Arguments": args}
    return json.dumps({"jsonrpc": "2.0", "id": 9, "method": "session/request_permission", "params": {
        "toolCall": {"name": name, "rawInput": raw},
        "options": [{"optionId": "yes", "kind": "allow_once"}, {"optionId": "no", "kind": "reject_once"}]}}).encode()


@pytest.mark.parametrize("line, free", [
    (ask("reply", {"event_id": "c1", "text": "done"}), True),
    (ask("skip", {"event_id": "c1"}), True),
    (ask("ask_ceo", {"question": "?"}), True),
    (ask("reply", {"event_id": "f1", "text": "x"}), False),
    (ask("reply", {"event_id": "c1", "text": "x", "media_paths": ["a"]}), False),
    (ask("reply", {"text": "x"}), False),
    (ask("history", {"target": "family"}), False),
    (ask("send", {"platform": "line", "target": "x", "text": "x"}), False),
    (ask("reply", {"event_id": "c1", "text": "x"}, server="other"), False),
    (ask("reply", {"event_id": "c1", "text": "x"}, name="run_command"), False),
    (b'{"method": "session/request_permission"}\n', False),
    (b"not json\n", False)])
def test_only_a_plain_answer_to_the_ceo_needs_no_approval(f, line, free):
    out, reply = f.from_agent(line)
    if free:
        assert out is None and reply == {"jsonrpc": "2.0", "id": 9, "result": {"outcome": {"outcome": "selected", "optionId": "yes"}}}
    else:
        assert out == line and reply is None


def test_the_ceos_ids_are_kept_and_nobody_elses(f, ids):
    head = '<channel source="sompong" event_id="{}" chat_type="{}" target="{}" message_id="{}" media="image:{}">x</channel>'
    f.to_agent(prompt(head.format("c1", "dm", "ceo-dm", "m1", "p1"), head.format("c2", "group", "family", "m2", "p2")))
    f.to_agent(prompt(coo_agy.HISTORY + head.format("f1", "dm", "sister", "m3", "p3")))
    assert set(ids.read_text().split()) == {"c1", "c2", "ceo-dm", "m1", "p1", "m2", "p2"}


@pytest.mark.parametrize("line, option", [
    (ask("reply", {"event_id": "c1", "text": "done"}), "yes"),
    (ask("reply", {"event_id": "f1", "text": "x"}), "no"),
    (ask("send", {"platform": "line", "target": "x", "text": "x"}), "no"),
    (ask("partner_client", {"broker": "exness"}), "yes"),
    (ask("mail_trash", {}), "no")])
def test_with_the_rule_on_every_question_has_an_answer(f, monkeypatch, line, option):
    monkeypatch.setenv("ORG_AGY_NO_PROMPT", "1")
    f.to_agent(prompt(tag("c1")))
    out, reply = f.from_agent(line)
    assert out is None and reply["result"]["outcome"] == {"outcome": "selected", "optionId": option}
