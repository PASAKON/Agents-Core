"""tools/ask_run.py and the org MCP tools ask_run / ask_run_wait
(lib/org_tools_registry.py -> runners/cto_mcp_server.py) (Run Inbox P1b,
docs/design/run-inbox/DESIGN.md §6 + §13, brief run-inbox-p1b-core.md).

Every networked test talks to a FAKE hub: a ThreadingHTTPServer on
127.0.0.1 with an OS-assigned port. Nothing here can reach
terminal.mooniex.com: an autouse fixture points RUN_INBOX_URL at the
loopback discard port and clears the token env, so a test that forgets its
hub fails with "unreachable" instead of going live.

Token-shaped fixtures are ASSEMBLED AT RUNTIME (_val / _shape): CI runs
gitleaks over the full history, and a literal token-shaped string in this
file would fail that job for good.

The MCP half calls the real FastMCP server object in-process
(srv.mcp.call_tool, the prod path of every C-level session) and feeds one
table of cases through it and the CLI, so a refusal cannot hold on one side
and not the other. The C-level role list comes from policies/agents.yaml
here too, never from a copy.

Run: .venv/bin/python -m pytest tests/test_ask_run.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tools.ask_run as ask_run  # noqa: E402

BLUEPRINT = ROOT / "scripts" / "contabo_blueprint.sh"
ASK_ID = "RUN-20260925-1612-ab12"
SCRIPT_SPEC = "Agents-Core@9df4e185:scripts/contabo_blueprint.sh"
CREATED = {"id": ASK_ID, "status": "pending", "risk": "amber", "expires_at": "2026-09-25T16:42:00Z"}


def _val(n: int = 24) -> str:
    """A literal-looking secret value, built at runtime."""
    return ("q7" * n)[:n]


def _shape(prefix_parts: tuple[str, ...], body: str) -> str:
    return "".join(prefix_parts) + body


# ------------------------------------------------------------------ fake hub
class FakeHub:
    """Routes are (METHOD, path) -> responses; each call takes the next one
    and the last one repeats. A response is (status, json), (status, bytes,
    content_type) or ("redirect", location)."""

    def __init__(self) -> None:
        self.token = "tok-" + "fake-hub"
        self.accepted = {self.token}
        self.requests: list[dict] = []
        self.routes: dict[tuple[str, str], list] = {}
        self.url = ""

    def on(self, method: str, path: str, *responses) -> None:
        self.routes[(method, path)] = list(responses)

    def answer(self, method: str, path: str):
        seq = self.routes.get((method, path))
        if not seq:
            return (404, {"error": "not_found"})
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def paths(self) -> list[str]:
        return [r["path"] for r in self.requests]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep pytest output clean
        pass

    def _reply(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, body) -> None:
        hub: FakeHub = self.server.hub  # type: ignore[attr-defined]
        u = urlsplit(self.path)
        auth = self.headers.get("Authorization")
        hub.requests.append({"method": self.command, "path": u.path, "query": parse_qs(u.query),
                             "auth": auth, "body": body})
        if auth not in {f"Bearer {t}" for t in hub.accepted}:
            self._reply(401, b'{"error":"unauthorized"}', "application/json")
            return
        resp = hub.answer(self.command, u.path)
        if resp[0] == "redirect":
            self._reply(302, b"", "text/plain", {"Location": resp[1]})
        elif len(resp) == 3:
            self._reply(resp[0], resp[1], resp[2])
        else:
            self._reply(resp[0], json.dumps(resp[1]).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        self._handle(None)

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        self._handle(json.loads(raw) if raw else None)


@pytest.fixture(autouse=True)
def _sealed(monkeypatch, tmp_path):
    """No test can reach the real hub or read the real token file."""
    for var in ("RUN_INBOX_TOKEN", "ORG_SESSION_ID", "WORKER_TASK_ID", "WORKER_ROLE",
                "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("RUN_INBOX_URL", "http://127.0.0.1:9")  # discard port: refused, never live
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(ask_run, "MIN_INTERVAL_S", 0.0)


@pytest.fixture
def hub(monkeypatch):
    fake = FakeHub()
    fake.on("GET", "/api/run/questions", (200, {"questions": []}))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.hub = fake  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("RUN_INBOX_URL", fake.url)
    monkeypatch.setenv("RUN_INBOX_TOKEN", fake.token)
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _create(*extra: str, script_args: tuple[str, ...] = ()) -> list[str]:
    argv = ["create", "--host", "contabo", "--script", SCRIPT_SPEC, "--why", "weekly capture",
            "--session", "cto-test", "--role", "cto", *extra]
    return argv + (["--", *script_args] if script_args else [])


def _token_file(mode: int, value: str) -> Path:
    path = ask_run.token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(mode)
    return path


# ------------------------------------------------------------------- create
def test_dry_run_prints_the_contract_body_and_calls_nothing(hub, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("--dry-run opened a connection")
    monkeypatch.setattr(ask_run._OPENER, "open", _no_network)
    rc = ask_run.main(_create("--dry-run", script_args=("--quick", "two words")))
    out, err = capsys.readouterr()
    assert rc == 0
    body = json.loads(out)
    assert body == {
        "host": "contabo", "kind": "script",
        "script": {"repo": "Agents-Core", "sha": "9df4e185", "path": "scripts/contabo_blueprint.sh",
                   "args": ["--quick", "two words"]},
        "why": "weekly capture", "risk": "amber", "timeout_s": 300, "expects_input": False,
        "requester": {"session": "cto-test", "role": "cto", "lane": "cto"},
    }
    assert list(body) == ["host", "kind", "script", "why", "risk", "timeout_s", "expects_input", "requester"]
    assert "nothing sent" in err
    assert hub.requests == []


def test_expires_h_sets_how_long_a_command_card_lives(hub, capsys):
    assert ask_run.main(_create("--dry-run", "--risk", "red", "--expires-h", "4")) == 0
    assert json.loads(capsys.readouterr().out)["expires_in_s"] == 14400
    assert ask_run.main(_create("--dry-run", "--expires-h", "0.05")) != 0
    assert hub.requests == []


def test_dry_run_needs_no_token():
    assert ask_run.main(_create("--dry-run")) == 0


def test_create_posts_the_body_and_prints_id_and_phone_url(hub, capsys):
    hub.on("POST", "/api/run/asks", (201, CREATED))
    rc = ask_run.main(_create(script_args=("--quick",)))
    out, err = capsys.readouterr()
    assert rc == 0
    assert out.splitlines() == [ASK_ID, f"{hub.url}/run#{ASK_ID}"]
    assert "risk amber" in err and "wait " + ASK_ID in err
    (req,) = hub.requests
    assert (req["method"], req["path"], req["auth"]) == ("POST", "/api/run/asks", f"Bearer {hub.token}")
    assert req["body"]["script"]["args"] == ["--quick"]
    assert hub.token not in out + err


def test_create_sends_every_optional_field_in_contract_order(hub, capsys):
    hub.on("POST", "/api/run/asks", (201, {**CREATED, "risk": "red"}))
    rc = ask_run.main(["create", "--host", "Contabo", "--command", "systemctl restart mooniex-console ",
                       "--why", "pick up the new key", "--expected", "active (running)",
                       "--risk", "red", "--timeout", "60", "--expects-input", "--shell", "bash",
                       "--cwd", "/opt/MoonieXHQ/Agents/Core", "--env-key", "GITHUB_TOKEN",
                       "--env-key", "GITHUB_TOKEN", "--task", "task-8669cf28",
                       "--session", "cto-6ebacd0e", "--role", "CTO"])
    assert rc == 0
    body = hub.requests[0]["body"]
    assert list(body) == ["host", "kind", "command", "shell", "cwd", "env_keys", "why", "expected",
                          "risk", "timeout_s", "expects_input", "requester", "sha256"]
    assert body["host"] == "contabo"
    assert body["command"] == "systemctl restart mooniex-console "  # byte-for-byte, trailing space kept
    assert body["env_keys"] == ["GITHUB_TOKEN"]
    assert (body["risk"], body["timeout_s"], body["expects_input"]) == ("red", 60, True)
    assert body["requester"] == {"session": "cto-6ebacd0e", "role": "cto", "lane": "cto", "task": "task-8669cf28"}
    assert "risk red" in capsys.readouterr().err


# ---------------------------------------------------------------- role gate
# The C-level list is the org's own: `c_level` in policies/agents.yaml, read
# here with PyYAML so the tool's stdlib reader is checked against a real parser.
POLICY = ROOT / "policies" / "agents.yaml"
POLICY_C_LEVEL = [str(r) for r in yaml.safe_load(POLICY.read_text(encoding="utf-8"))["c_level"]]
NOT_C_LEVEL = [r for r in ("dev", "designer", "browser_operator", "cxo") if r not in POLICY_C_LEVEL]


def test_c_level_roles_come_from_policies_agents_yaml():
    from lib import config as org_config

    assert ask_run.c_level_roles() == tuple(POLICY_C_LEVEL)
    assert ask_run.c_level_roles() == tuple(org_config.agents()["c_level"])
    assert "cxo" not in ask_run.c_level_roles()  # not a role key anywhere in the org


@pytest.mark.parametrize("text", [
    "roles: {}\nc_level: [ceo, cto, cmo, cgo, cfo]\nother: 1\n",
    "c_level: ['ceo', \"cto\"]   # trailing comment\n",
    "c_level:\n  - ceo\n  # a comment line\n  - cto   # why\n  - cfo\nnext_key: x\n",
])
def test_c_level_reader_agrees_with_yaml(tmp_path, text):
    path = tmp_path / "agents.yaml"
    path.write_text(text, encoding="utf-8")
    assert ask_run.c_level_roles(path) == tuple(yaml.safe_load(text)["c_level"])


@pytest.mark.parametrize("text", [None, "roles: {}\n", "c_level: []\n", "c_level: ceo\n"])
def test_role_gate_fails_closed_without_a_readable_list(tmp_path, monkeypatch, capsys, text):
    path = tmp_path / "agents.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(ask_run, "AGENTS_POLICY", path)
    rc = ask_run.main(["create", "--dry-run", "--host", "contabo", "--command", "uptime", "--why", "load",
                       "--session", "cto-x", "--role", "cto"])
    assert rc == 2
    assert "C-level" in capsys.readouterr().err
    assert ask_run.main(_create("--dry-run")) == 0  # a script ask never needs the list


@pytest.mark.parametrize("role", [r for r in POLICY_C_LEVEL if r != "cawo"])
def test_command_allowed_for_c_level(role, capsys):
    assert ask_run.main(["create", "--dry-run", "--host", "contabo", "--command", "uptime",
                         "--why", "load", "--session", f"{role}-x", "--role", role]) == 0


def test_command_refused_for_cawo(capsys):
    rc = ask_run.main(["create", "--dry-run", "--host", "contabo", "--command", "uptime",
                       "--why", "load", "--session", "cawo-x", "--role", "cawo"])
    assert rc == 2
    assert "question cards only" in capsys.readouterr().err


def test_a_project_head_raises_command_cards(capsys):
    # CEO 2026-10-14 ~17:35 TH: a PH sends Run cards like a C-level.
    assert ask_run.main(["create", "--dry-run", "--host", "contabo", "--command", "uptime",
                         "--why", "load", "--session", "project_head-7cf528f0",
                         "--role", "project_head"]) == 0


def test_a_worker_cannot_claim_the_project_head_role(monkeypatch):
    monkeypatch.setenv("WORKER_TASK_ID", "task-1")
    with pytest.raises(ask_run.Refused, match="cannot claim role 'project_head'"):
        ask_run.resolve_requester("project_head-x", "project_head", None)


@pytest.mark.parametrize("role", NOT_C_LEVEL)
def test_command_refused_for_other_roles_before_any_call(hub, role, capsys):
    rc = ask_run.main(["create", "--host", "contabo", "--command", "uptime", "--why", "load",
                       "--session", f"{role}-x", "--role", role])
    assert rc == 2
    assert "freeform_needs_c_level" in capsys.readouterr().err
    assert hub.requests == []


def test_worker_process_cannot_claim_a_c_level_role(hub, monkeypatch, capsys):
    monkeypatch.setenv("WORKER_TASK_ID", "task-8669cf28")
    rc = ask_run.main(["create", "--host", "contabo", "--command", "uptime", "--why", "load", "--role", "cto"])
    assert rc == 2
    assert "a worker cannot claim role 'cto'" in capsys.readouterr().err
    assert hub.requests == []


def test_worker_env_script_ask_goes_to_the_workers_own_mailbox(hub, monkeypatch):
    monkeypatch.setenv("WORKER_TASK_ID", "task-8669cf28")
    monkeypatch.setenv("WORKER_ROLE", "developer")
    hub.on("POST", "/api/run/asks", (201, CREATED))
    assert ask_run.main(["create", "--host", "contabo", "--script", SCRIPT_SPEC, "--why", "capture"]) == 0
    assert hub.requests[0]["body"]["requester"] == {
        "session": "developer-task-8669cf28", "role": "developer", "task": "task-8669cf28"}


@pytest.mark.parametrize("env, expected", [
    ({"CXO_ROLE": "cto", "CTO_SESSION_ID": "6ebacd0e"}, {"session": "cto-6ebacd0e", "role": "cto", "lane": "cto"}),
    ({"CXO_ROLE": "cfo", "CXO_SESSION_ID": "ab12cd34", "CTO_SESSION_ID": "ab12cd34"},
     {"session": "cfo-ab12cd34", "role": "cfo", "lane": "cfo"}),
    ({"CTO_SESSION_ID": "6ebacd0e"}, {"session": "cto-6ebacd0e", "role": "cto", "lane": "cto"}),
    ({"WORKER_TASK_ID": "task-1", "WORKER_ROLE": "dev"}, {"session": "dev-task-1", "role": "dev", "task": "task-1"}),
    ({"CXO_ROLE": "cto", "CTO_SESSION_ID": "6ebacd0e", "ORG_SESSION_ID": "cto-override"},
     {"session": "cto-override", "role": "cto", "lane": "cto"}),
    ({"CXO_ROLE": "cto", "ORG_SESSION_ID": "77aa88bb"}, {"session": "cto-77aa88bb", "role": "cto", "lane": "cto"}),
])
def test_requester_session_is_the_mailbox_box_name(env, expected):
    """hook-inbox.py drains state/inbox/<role>-<id>/, so that is what the hub must be told."""
    assert ask_run.resolve_requester(None, None, None, env) == expected


def test_requester_needs_a_role_and_a_mailbox():
    with pytest.raises(ask_run.Refused, match="role"):
        ask_run.resolve_requester(None, None, None, {})
    with pytest.raises(ask_run.Refused, match="mailbox"):
        ask_run.resolve_requester(None, "cto", None, {})
    with pytest.raises(ask_run.Refused, match="mailbox name"):
        ask_run.resolve_requester("../../etc", "cto", None, {})


# ------------------------------------------------------------ secret shapes
# Each case: the MCP-style arguments of one ask. _argv() turns it into CLI argv.
SECRET_CASES = [
    ("assign at line start", lambda: {"command": f"FOO_TOKEN={_val()} ./deploy.sh"}),
    ("assign mid-command", lambda: {"command": f"export GITHUB_TOKEN={_val()} && ./x.sh"}),
    ("flag assignment", lambda: {"command": f"./x.sh --password={_val()}"}),
    ("token in a URL query", lambda: {"command": f"curl -fsS https://api.example.com/cb?access_token={_val()}"}),
    ("quoted JSON key", lambda: {"command": "curl -d '{\"api_key\": \"" + _val() + "\"}' https://x"}),
    ("YAML line in why", lambda: {"why": f"client_secret: {_val()}"}),
    ("expected", lambda: {"expected": f"SECRET_KEY={_val()}"}),
    ("script arg", lambda: {"args": [f"--api-key={_val()}"]}),
    ("cwd", lambda: {"cwd": f"PASSWORD={_val()}"}),
    ("private key block", lambda: {"command": "printf '%s' '-----" + "BEGIN OPENSSH " + "PRIVATE KEY-----' > k"}),
    ("GitHub token", lambda: {"command": "git remote set-url origin https://" + _shape(("gh", "p_"), _val(36))
                              + "@github.com/o/r.git"}),
    ("sk key", lambda: {"command": "echo " + _shape(("s", "k-", "an", "t-"), _val(40))}),
    ("AWS key id", lambda: {"command": "aws configure set id " + _shape(("AK", "IA"), "Q" * 16)}),
    ("Slack token", lambda: {"why": "post with " + _shape(("xo", "xb-"), _val(20))}),
    ("Google key", lambda: {"command": "curl https://x?k=" + _shape(("AI", "za"), _val(35))}),
    ("JWT", lambda: {"command": "echo " + ".".join("ey" + "J" + _val(12) for _ in range(2)) + "." + _val(12)}),
    ("Bearer literal", lambda: {"command": "curl -H 'Authorization: " + "Bearer " + _val(32) + "' https://x"}),
]

CLEAN_CASES = [
    ("env reference", lambda: {"command": 'GITHUB_TOKEN="$GITHUB_TOKEN" ./deploy.sh'}),
    ("braced env reference", lambda: {"command": "./x.sh --token=${RUN_TOKEN}"}),
    ("Bearer from env", lambda: {"command": 'curl -H "Authorization: Bearer $RUN_INBOX_TOKEN" https://x'}),
    ("Windows env reference", lambda: {"command": "set GH_TOKEN=%GITHUB_TOKEN%", "shell": "cmd"}),
    ("PowerShell env reference", lambda: {"command": "$t = $env:GITHUB_TOKEN; ./x.ps1 -Token:$env:GITHUB_TOKEN"}),
    ("prose why", lambda: {"why": "rotate the token: it expired yesterday"}),
    # Thai prose, as card lines usually are: "check token: expired"
    ("Thai prose why", lambda: {"why": "ตรวจ token: หมดอายุ"}),
    ("empty value", lambda: {"command": "echo '{\"password\": \"\"}'"}),
    ("secretary service name", lambda: {"command": "systemctl restart mooniex-secretary"}),
    ("token file by path, space-separated", lambda: {"command": "python3 tools/x.py --token-file ~/.config/x.token"}),
    ("grep for a key name", lambda: {"command": 'grep -rn "api_key" config/'}),
    ("env key names", lambda: {"env_keys": ["GITHUB_TOKEN", "OPENROUTER_API_KEY"]}),
    ("script named secrets", lambda: {"script": "Agents-Core@9df4e185:scripts/rotate_secrets.sh", "args": ["--dry-run"]}),
]


def _argv(case: dict) -> list[str]:
    argv = ["create", "--dry-run", "--host", "contabo", "--role", "cto", "--session", "cto-t",
            "--why", case.get("why", "a reason")]
    if "expected" in case:
        argv += ["--expected", case["expected"]]
    if "command" in case:
        argv += ["--command", case["command"]]
    else:
        argv += ["--script", case.get("script", "Agents-Core@9df4e185:scripts/x.sh")]
    if "shell" in case:
        argv += ["--shell", case["shell"]]
    if "cwd" in case:
        argv += ["--cwd", case["cwd"]]
    for key in case.get("env_keys", []):
        argv += ["--env-key", key]
    if "args" in case:
        argv += ["--", *case["args"]]
    return argv


def _mcp_args(case: dict) -> dict:
    args = {"host": "contabo", "role": "cto", "session": "cto-t", "why": case.get("why", "a reason"),
            "dry_run": True}
    for key in ("expected", "command", "shell", "cwd", "env_keys", "args"):
        if key in case:
            args[key] = case[key]
    if "command" not in case:
        args["script"] = case.get("script", "Agents-Core@9df4e185:scripts/x.sh")
    return args


def _hits(stderr_text: str) -> list[str]:
    return [line.strip() for line in stderr_text.splitlines() if line.startswith("  ")]


@pytest.mark.parametrize("label, build", SECRET_CASES, ids=[c[0] for c in SECRET_CASES])
def test_secret_shape_refused_before_any_call(hub, capsys, label, build):
    case = build()
    argv = [a for a in _argv(case) if a != "--dry-run"]  # a live create: must still send nothing
    rc = ask_run.main(argv)
    out, err = capsys.readouterr()
    assert rc == 2, err
    assert "secret_shaped_value" in err
    assert hub.requests == []
    assert _val(12) not in out + err and "Q" * 16 not in out + err  # the value is never echoed


@pytest.mark.parametrize("label, build", CLEAN_CASES, ids=[c[0] for c in CLEAN_CASES])
def test_clean_values_pass(label, build, capsys):
    rc = ask_run.main(_argv(build()))
    assert rc == 0, capsys.readouterr().err


def test_secret_family_is_the_blueprints():
    """One family: the tool (CLI and MCP run the same code) and the
    blueprint's final pass carry the same key alternation and key marker."""
    blueprint = BLUEPRINT.read_text(encoding="utf-8")
    assert ask_run.SECRET_KEY_WORDS in blueprint
    assert ask_run.PRIVATE_KEY_MARKER in blueprint


# --------------------------------------------------------------------- token
def test_token_env_wins_over_file_then_file_is_used(hub, monkeypatch, capsys):
    file_token = "file-" + "token-value"
    hub.accepted.add(file_token)
    _token_file(0o600, file_token)
    hub.on("POST", "/api/run/asks", (201, CREATED))
    assert ask_run.main(_create()) == 0
    assert hub.requests[-1]["auth"] == f"Bearer {hub.token}"
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    assert ask_run.main(_create()) == 0
    assert hub.requests[-1]["auth"] == f"Bearer {file_token}"
    out, err = capsys.readouterr()
    assert file_token not in out + err and hub.token not in out + err


# Org restructure P2: with ORG_WORKER_TOKEN_ONLY on, a worker never falls back to
# the C-level's token file (security review of Console task-fabda3b9).
def _worker_script_create() -> list[str]:
    return ["create", "--host", "contabo", "--script", SCRIPT_SPEC, "--why", "capture",
            "--role", "developer", "--session", "developer-task-8669cf28"]


@pytest.mark.parametrize("worker_env", [
    {"WORKER_TASK_ID": "task-8669cf28", "WORKER_ROLE": "developer"},
    {"WORKER_TASK_ID": "task-8669cf28"},
    {"WORKER_ROLE": ""},
])
def test_flag_on_a_worker_never_uses_the_token_file(hub, monkeypatch, capsys, worker_env):
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    file_token = "clevel-" + "token-value"
    hub.accepted.add(file_token)
    _token_file(0o600, file_token)
    monkeypatch.setenv("ORG_WORKER_TOKEN_ONLY", "1")
    for k, v in worker_env.items():
        monkeypatch.setenv(k, v)
    rc = ask_run.main(_worker_script_create())
    out, err = capsys.readouterr()
    assert rc == 3
    assert "the token file is the C-level's" in err and file_token not in out + err
    assert hub.requests == []


def test_flag_on_from_the_host_file_too(hub, monkeypatch, capsys, tmp_path):
    from lib import org_flags
    flags = tmp_path / "org-flags"
    flags.mkdir()
    (flags / "ORG_WORKER_TOKEN_ONLY").touch()
    monkeypatch.setattr(org_flags, "FLAGS_DIR", flags)
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    _token_file(0o600, "clevel-" + "token-value")
    monkeypatch.setenv("WORKER_TASK_ID", "task-8669cf28")
    monkeypatch.setenv("ORG_WORKER_TOKEN_ONLY", "0")  # the env can never turn a host flag off
    assert ask_run.main(_worker_script_create()) == 3
    assert hub.requests == []


def test_flag_on_a_worker_with_its_own_token_still_asks(hub, monkeypatch):
    monkeypatch.setenv("ORG_WORKER_TOKEN_ONLY", "1")
    monkeypatch.setenv("WORKER_TASK_ID", "task-8669cf28")
    hub.on("POST", "/api/run/asks", (201, CREATED))
    assert ask_run.main(_worker_script_create()) == 0
    assert hub.requests[-1]["auth"] == f"Bearer {hub.token}"


def test_flag_on_a_c_level_still_reads_the_file_and_flag_off_a_worker_does_too(hub, monkeypatch):
    # regression guards: the flag changes only a worker's fallback
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    file_token = "clevel-" + "token-value"
    hub.accepted.add(file_token)
    _token_file(0o600, file_token)
    hub.on("POST", "/api/run/asks", (201, CREATED))
    monkeypatch.setenv("ORG_WORKER_TOKEN_ONLY", "1")
    assert ask_run.main(_create()) == 0
    assert hub.requests[-1]["auth"] == f"Bearer {file_token}"
    monkeypatch.delenv("ORG_WORKER_TOKEN_ONLY")
    monkeypatch.setenv("WORKER_TASK_ID", "task-8669cf28")
    assert ask_run.main(_worker_script_create()) == 0
    assert hub.requests[-1]["auth"] == f"Bearer {file_token}"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_token_file_readable_by_others_is_refused(hub, monkeypatch, capsys):
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    secret = "loose-" + "token-value"
    _token_file(0o644, secret)
    rc = ask_run.main(_create())
    out, err = capsys.readouterr()
    assert rc == 3
    assert "chmod 600" in err and secret not in out + err
    assert hub.requests == []


def test_no_token_fails_before_any_call(hub, monkeypatch, capsys):
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    rc = ask_run.main(_create())
    assert rc == 3
    assert "no token" in capsys.readouterr().err
    assert hub.requests == []


def test_wait_without_a_token_fails_at_once_instead_of_retrying(hub, monkeypatch, capsys):
    """A missing token is not transient: no retry loop, no request."""
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    assert ask_run.main(["wait", ASK_ID]) == 3
    err = capsys.readouterr().err
    assert "no token" in err and "retry" not in err
    assert hub.requests == []


def test_default_hub_url_without_calling_it(monkeypatch):
    monkeypatch.delenv("RUN_INBOX_URL")
    assert ask_run.base_url() == ask_run.DEFAULT_URL == "https://terminal.mooniex.com"
    assert ask_run.card_url(ASK_ID) == f"https://terminal.mooniex.com/run#{ASK_ID}"


def test_redirect_is_refused_so_the_token_goes_nowhere_else(hub, capsys):
    hub.on("POST", "/api/run/asks", ("redirect", "/steal"))
    hub.on("GET", "/steal", (200, {}))
    rc = ask_run.main(_create())
    assert rc == 3
    assert "not followed" in capsys.readouterr().err
    assert hub.paths() == ["/api/run/asks"]


def test_gitignore_keeps_token_files_out():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "*.token" in lines


# ---------------------------------------------------------------------- wait
def _card(status: str, **extra) -> tuple[int, dict]:
    return (200, {"id": ASK_ID, "host": "contabo", "status": status, **extra})


def test_wait_polls_until_done_and_prints_the_tail(hub, capsys):
    tail = "\n".join(f"line {i}" for i in range(1, 51))
    hub.on("GET", f"/api/run/asks/{ASK_ID}", _card("pending"), _card("approved"), _card("running"),
           _card("done", exit_code=0, duration_ms=12300, output_tail=tail))
    rc = ask_run.main(["wait", ASK_ID, "--interval", "0.01"])
    out, err = capsys.readouterr()
    assert rc == 0
    assert out.splitlines()[0] == f"{ASK_ID}  done  exit 0  12.3s  host contabo"
    assert "output tail (40 of 50 lines)" in out and "line 50" in out and "line 10\n" not in out
    assert [p for p in hub.paths()] == [f"/api/run/asks/{ASK_ID}"] * 4
    for status in ("pending", "approved", "running", "done"):
        assert status in err


@pytest.mark.parametrize("status", ["failed", "denied", "expired", "cancelled"])
def test_wait_exits_1_when_the_ask_ends_without_success(hub, capsys, status):
    extra = {"error_id": ASK_ID, "exit_code": 2} if status == "failed" else {}
    if status == "denied":
        extra["deny_reason"] = "not today"
    hub.on("GET", f"/api/run/asks/{ASK_ID}", _card(status, **extra))
    assert ask_run.main(["wait", ASK_ID]) == 1
    out = capsys.readouterr().out
    assert status in out
    if status == "failed":
        assert f"Error ID {ASK_ID}" in out
    if status == "denied":
        assert "not today" in out


def test_wait_gives_up_after_max_wait(hub, capsys):
    hub.on("GET", f"/api/run/asks/{ASK_ID}", _card("pending"))
    assert ask_run.main(["wait", ASK_ID, "--interval", "0.01", "--max-wait", "0.05"]) == 4
    assert "still pending" in capsys.readouterr().err


def test_wait_timeout_is_an_alias_of_max_wait(hub, capsys):
    """A PH's backup wait ran `wait --timeout`; argparse exited 2 and a `| grep` hid it."""
    parsed = ask_run._parser().parse_args(["wait", ASK_ID, "--timeout", "7"])
    assert parsed.max_wait == 7.0
    hub.on("GET", f"/api/run/asks/{ASK_ID}", _card("pending"))
    assert ask_run.main(["wait", ASK_ID, "--interval", "0.01", "--timeout", "0.05"]) == 4
    assert "still pending" in capsys.readouterr().err


def test_wait_rides_out_a_transient_5xx(hub):
    hub.on("GET", f"/api/run/asks/{ASK_ID}", (503, {"error": "busy"}), _card("done", exit_code=0))
    assert ask_run.main(["wait", ASK_ID, "--interval", "0.01"]) == 0


def test_wait_stops_on_a_4xx(hub, capsys):
    hub.on("GET", f"/api/run/asks/{ASK_ID}", (404, {"error": "not_found"}))
    assert ask_run.main(["wait", ASK_ID]) == 3
    assert "not yours" in capsys.readouterr().err
    assert len(hub.requests) == 1


def test_wait_accepts_the_phone_url_and_rejects_junk(hub, capsys):
    hub.on("GET", f"/api/run/asks/{ASK_ID}", _card("done", exit_code=0))
    assert ask_run.main(["wait", f"https://terminal.mooniex.com/run#{ASK_ID}"]) == 0
    assert ask_run.main(["wait", "../../etc/passwd"]) == 2
    assert hub.paths() == [f"/api/run/asks/{ASK_ID}"]


# ---------------------------------------------------------- list / cancel
def test_list_passes_the_filter_and_prints_rows(hub, capsys):
    hub.on("GET", "/api/run/asks", (200, {"asks": [
        {"id": ASK_ID, "status": "pending", "host": "contabo", "risk": "amber",
         "command": "bash scripts/contabo_blueprint.sh", "expires_at": "2026-09-25T16:42:00Z"},
        {"id": "RUN-20260925-0912-4f2a", "status": "done", "host": "contabo", "risk": "green",
         "script": {"repo": "Agents-Core", "sha": "9df4e185aa", "path": "scripts/x.sh", "args": ["-q"]}},
    ]}))
    assert ask_run.main(["list", "--status", "pending", "--limit", "5"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert hub.requests[0]["query"] == {"status": ["pending"], "limit": ["5"]}
    assert out[0].startswith(ASK_ID) and "bash scripts/contabo_blueprint.sh" in out[0] and "expires" in out[0]
    assert "Agents-Core@9df4e185:scripts/x.sh -q" in out[1]


def test_cancel_posts_to_the_asks_cancel_route(hub, capsys):
    hub.on("POST", f"/api/run/asks/{ASK_ID}/cancel", (200, {"id": ASK_ID, "status": "cancelled"}))
    assert ask_run.main(["cancel", ASK_ID]) == 0
    assert capsys.readouterr().out.strip() == f"{ASK_ID} cancelled"
    assert hub.requests[0]["method"] == "POST"


def test_cancel_of_a_running_ask_reports_the_hubs_409(hub, capsys):
    hub.on("POST", f"/api/run/asks/{ASK_ID}/cancel", (409, {"error": "not_pending"}))
    assert ask_run.main(["cancel", ASK_ID]) == 3
    assert "409" in capsys.readouterr().err


@pytest.mark.parametrize("status, code", [
    (403, "freeform_needs_c_level"), (501, "peer_exec_not_yet"), (400, "secret_shaped_value")])
def test_hub_refusals_are_reported_with_their_code(hub, capsys, status, code):
    hub.on("POST", "/api/run/asks", (status, {"error": code}))
    assert ask_run.main(_create()) == 3
    assert code in capsys.readouterr().err


# ---------------------------------------------------------------------- tail
def _sse(*events: tuple[str, str]) -> bytes:
    chunks = [": connected\n\n"]
    for name, data in events:
        chunks.append(f"event: {name}\n" + "".join(f"data: {d}\n" for d in data.split("\n")) + "\n")
    return "".join(chunks).encode()


def test_tail_streams_output_and_exits_by_the_end_event(hub, capsys):
    hub.on("GET", f"/api/run/asks/{ASK_ID}/events", (200, _sse(
        ("state", '{"status": "running"}'),
        ("output", json.dumps("hello\n")),
        ("output", '{"chunk": "world\\n"}'),
        ("output", "raw line one\nraw line two"),
        ("end", '{"exit_code": 0, "duration_ms": 1500}'),
    ), "text/event-stream"))
    assert ask_run.main(["tail", ASK_ID]) == 0
    out, err = capsys.readouterr()
    assert out == "hello\nworld\nraw line one\nraw line two\n"
    assert "[state] running" in err and "[end] exit 0 in 1.5s" in err


def test_tail_nonzero_exit_and_denied(hub):
    path = f"/api/run/asks/{ASK_ID}/events"
    hub.on("GET", path, (200, _sse(("end", '{"exit_code": 3}')), "text/event-stream"))
    assert ask_run.main(["tail", ASK_ID]) == 1
    hub.on("GET", path, (200, _sse(("state", '{"status": "denied"}')), "text/event-stream"))
    assert ask_run.main(["tail", ASK_ID]) == 1
    hub.on("GET", path, (200, _sse(("state", '{"status": "running"}')), "text/event-stream"))
    assert ask_run.main(["tail", ASK_ID]) == 3  # closed with no end event


# ----------------------------------------------------------- argument checks
@pytest.mark.parametrize("spec", [
    "Agents-Core:scripts/x.sh", "Agents-Core@main:scripts/x.sh", "Agents-Core@9df4e185:/etc/passwd",
    "Agents-Core@9df4e185:../x.sh", "Agents-Core@9df4e185:a/../../x.sh", "Agents-Core@9df4e185:",
    "@9df4e185:x.sh", "Agents-Core@9df4e185:scripts\\x.ps1", "Agents-Core@9df4:x.sh",
])
def test_bad_script_specs_are_refused(spec):
    with pytest.raises(ask_run.Refused):
        ask_run.parse_script_spec(spec)


def test_script_spec_lowercases_the_sha():
    assert ask_run.parse_script_spec("Agents-Core@9DF4E185:windows/x.ps1") == ("Agents-Core", "9df4e185", "windows/x.ps1")


@pytest.mark.parametrize("argv", [
    ["create", "--dry-run", "--host", "contabo", "--command", "uptime", "--why", "x", "--role", "cto",
     "--session", "cto-t", "--", "extra"],
    ["create", "--dry-run", "--host", "contabo", "--command", "uptime", "--why", "two\nlines", "--role", "cto",
     "--session", "cto-t"],
    ["create", "--dry-run", "--host", "contabo", "--script", SCRIPT_SPEC, "--why", "x", "--role", "cto",
     "--session", "cto-t", "--env-key", "A=b"],
    ["create", "--dry-run", "--host", "Not A Host", "--script", SCRIPT_SPEC, "--why", "x", "--role", "cto",
     "--session", "cto-t"],
    ["create", "--dry-run", "--host", "contabo", "--script", SCRIPT_SPEC, "--why", "x", "--role", "cto",
     "--session", "cto-t", "--timeout", "0"],
])
def test_bad_arguments_are_refused(argv, capsys):
    assert ask_run.main(argv) == 2


# ================================= the org MCP tools (FastMCP, in-process)
@pytest.fixture(scope="module")
def srv():
    """runners/cto_mcp_server.py: the `org` server every C-level session loads."""
    from runners import cto_mcp_server
    return cto_mcp_server


def _org(srv, name: str, arguments: dict) -> str:
    """Call a tool through FastMCP's own call_tool (schema validation included)."""
    result = asyncio.run(srv.mcp.call_tool(name, arguments))
    content = result[0] if isinstance(result, tuple) else result
    return content[0].text


def test_org_server_exposes_both_tools_with_the_one_rule(srv):
    tools = {t.name: t for t in asyncio.run(srv.mcp.list_tools())}
    for name in ("ask_run", "ask_run_wait"):
        assert "the ceo's tap is the only authority; the tool never approves" in tools[name].description.lower()
    assert tools["ask_run"].inputSchema["required"] == ["host", "why"]
    assert tools["ask_run_wait"].inputSchema["required"] == ["id"]
    args_schema = json.dumps(tools["ask_run"].inputSchema["properties"]["args"])
    assert '"array"' in args_schema and '"string"' in args_schema


def test_the_org_tools_are_on_the_c_level_allowlist():
    """scripts/lib/cxo_mcp_config.py fills org's --allowed-tools from the
    registry, so registering the tools is what keeps them from prompting."""
    sys.path.insert(0, str(ROOT / "scripts" / "lib"))
    import cxo_mcp_config

    allowed = cxo_mcp_config._allowed_for(["org"], str(ROOT), builtins=False)
    assert {"mcp__org__ask_run", "mcp__org__ask_run_wait"} <= set(allowed)


def test_org_dry_run_body_equals_the_cli_body(srv, capsys):
    case = {"script": SCRIPT_SPEC, "args": ["--quick", "two words"], "expected": "a dir path",
            "cwd": "/opt/MoonieXHQ/Agents/Core", "env_keys": ["GITHUB_TOKEN"], "shell": "bash"}
    assert ask_run.main(_argv(case)) == 0
    cli_body = json.loads(capsys.readouterr().out)
    text = _org(srv, "ask_run", _mcp_args(case))
    assert not text.startswith("ERROR"), text
    assert json.loads(text)["payload"] == cli_body


def test_org_refusals_match_the_cli_case_for_case(srv, capsys):
    for label, build in SECRET_CASES + CLEAN_CASES:
        case = build()
        rc = ask_run.main(_argv(case))
        cli_hits = _hits(capsys.readouterr().err)
        text = _org(srv, "ask_run", _mcp_args(case))
        assert text.startswith("ERROR: refused:") == (rc == 2), label
        if rc == 2:
            assert _hits(text) == cli_hits and cli_hits, label


def test_org_role_gate_follows_the_policy_and_guards_workers(srv, monkeypatch):
    for role in POLICY_C_LEVEL:
        text = _org(srv, "ask_run", {"host": "contabo", "command": "uptime", "why": "x", "role": role,
                                     "session": f"{role}-x", "dry_run": True})
        assert not text.startswith("ERROR"), (role, text)
    for role in NOT_C_LEVEL:
        text = _org(srv, "ask_run", {"host": "contabo", "command": "uptime", "why": "x", "role": role,
                                     "session": f"{role}-x", "dry_run": True})
        assert "freeform_needs_c_level" in text, role
    monkeypatch.setenv("WORKER_TASK_ID", "task-1")
    text = _org(srv, "ask_run", {"host": "contabo", "command": "uptime", "why": "x", "role": "cto",
                                 "dry_run": True})
    assert "a worker cannot claim role 'cto'" in text


def test_org_ask_run_takes_requester_from_the_session_env(srv, monkeypatch):
    monkeypatch.setenv("CXO_ROLE", "cto")
    monkeypatch.setenv("CTO_SESSION_ID", "6ebacd0e")
    text = _org(srv, "ask_run", {"host": "contabo", "command": "uptime", "why": "x", "dry_run": True})
    assert json.loads(text)["payload"]["requester"] == {"session": "cto-6ebacd0e", "role": "cto", "lane": "cto"}


def test_org_ask_run_posts_and_returns_id_url_risk_expiry(srv, hub, capsys):
    hub.on("POST", "/api/run/asks", (201, CREATED))
    text = _org(srv, "ask_run", {**_mcp_args({"script": SCRIPT_SPEC}), "dry_run": False})
    assert json.loads(text) == {"id": ASK_ID, "url": f"{hub.url}/run#{ASK_ID}", "risk": "amber",
                                "expires_at": "2026-09-25T16:42:00Z"}
    assert hub.requests[0]["auth"] == f"Bearer {hub.token}"
    assert ask_run.main(_argv({"script": SCRIPT_SPEC})) == 0
    assert hub.requests[0]["body"] == json.loads(capsys.readouterr().out)
    assert hub.token not in text


def test_org_ask_run_reads_the_token_file_and_refuses_a_loose_one(srv, hub, monkeypatch):
    monkeypatch.delenv("RUN_INBOX_TOKEN")
    file_token = "org-file-" + "token"
    hub.accepted = {file_token}
    path = _token_file(0o600, file_token)
    hub.on("POST", "/api/run/asks", (201, CREATED))
    args = {**_mcp_args({"script": SCRIPT_SPEC}), "dry_run": False}
    assert not _org(srv, "ask_run", args).startswith("ERROR")
    assert hub.requests[-1]["auth"] == f"Bearer {file_token}"
    if os.name == "posix":
        path.chmod(0o644)
        text = _org(srv, "ask_run", args)
        assert text.startswith("ERROR") and "chmod 600" in text and file_token not in text
        assert len(hub.requests) == 1


def test_org_hub_refusal_is_reported_not_raised(srv, hub):
    hub.on("POST", "/api/run/asks", (403, {"error": "freeform_needs_c_level"}))
    text = _org(srv, "ask_run", {**_mcp_args({"script": SCRIPT_SPEC}), "dry_run": False})
    assert text.startswith("ERROR: hub refused (403: freeform_needs_c_level)")


def test_org_ask_run_wait_returns_the_terminal_record(srv, hub):
    tail = "\n".join(f"line {i}" for i in range(1, 51))
    hub.on("GET", f"/api/run/asks/{ASK_ID}", _card("running"),
           _card("done", exit_code=0, output_tail=tail))
    text = _org(srv, "ask_run_wait", {"id": f"{hub.url}/run#{ASK_ID}", "interval_s": 0.01})
    rec = json.loads(text)
    assert (rec["terminal"], rec["status"], rec["exit_code"]) == (True, "done", 0)
    assert rec["output_tail"].splitlines()[0] == "line 11" and rec["output_tail_shown"] == "last 40 of 50 lines"
    hub.on("GET", f"/api/run/asks/{ASK_ID}", _card("pending"))
    # max_wait_s has a 1 s floor in the tool; poll every 0.2 s so it takes ~5 GETs
    rec = json.loads(_org(srv, "ask_run_wait", {"id": ASK_ID, "interval_s": 0.2, "max_wait_s": 0.01}))
    assert rec["terminal"] is False and rec["status"] == "pending" and "call ask_run_wait again" in rec["note"]
    hub.on("GET", f"/api/run/asks/{ASK_ID}", (404, {"error": "not_found"}))
    text = _org(srv, "ask_run_wait", {"id": ASK_ID})
    assert text.startswith("ERROR: hub refused (404")
    assert _org(srv, "ask_run_wait", {"id": "../etc"}).startswith("ERROR: refused: not a Run Inbox id")


# -------------------------------------------- comment-images fallback tests
def test_comment_images_falls_back_to_uid_tmp_on_mkdir_permission_error(hub, monkeypatch, tmp_path):
    import hashlib

    qid = "Q-20261228-0827-2937"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    sha = hashlib.sha256(png_bytes).hexdigest()
    hub.on("GET", f"/api/run/questions/{qid}/comment-images/0", (200, png_bytes, "image/png"))

    blocked_root = tmp_path / "blocked-attachments"
    monkeypatch.setattr(ask_run, "CARD_ATTACHMENTS_DIR", blocked_root)
    real_mkdir = Path.mkdir

    def _deny_default_mkdir(self, *args, **kwargs):
        if self == blocked_root / qid:
            raise PermissionError("Permission denied: default card-attachments")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _deny_default_mkdir)
    monkeypatch.setattr(ask_run.os, "getuid", lambda: 99991)
    fallback_base = Path(f"/tmp/mooniex-card-attachments-99991")
    try:
        items = [{"index": 0, "mime": "image/png", "sha256": sha, "display_name": "img_1.png"}]
        res = ask_run.download_card_comment_images(qid, items)
        assert len(res) == 1
        out_path = Path(res[0]["path"])
        assert out_path == (fallback_base / qid / "img_1.png").resolve()
        assert out_path.read_bytes() == png_bytes
        if os.name == "posix":
            assert (fallback_base.stat().st_mode & 0o777) == 0o700
            assert (out_path.parent.stat().st_mode & 0o777) == 0o700
            assert (out_path.stat().st_mode & 0o777) == 0o600
    finally:
        import shutil
        shutil.rmtree(fallback_base, ignore_errors=True)


def test_comment_images_falls_back_to_uid_tmp_on_unreadable_existing_candidate(hub, monkeypatch, tmp_path):
    import hashlib

    qid = "Q-20261228-0827-2938"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"1" * 64
    sha = hashlib.sha256(png_bytes).hexdigest()
    hub.on("GET", f"/api/run/questions/{qid}/comment-images/0", (200, png_bytes, "image/png"))

    default_root = tmp_path / "card-attachments"
    card_dir = default_root / qid
    card_dir.mkdir(parents=True)
    candidate = card_dir / "img_1.png"
    candidate.write_bytes(b"root-owned-bytes")
    monkeypatch.setattr(ask_run, "CARD_ATTACHMENTS_DIR", default_root)

    real_read_bytes = Path.read_bytes

    def _deny_candidate_read(self):
        if self == candidate:
            raise PermissionError("Permission denied: unreadable root-owned candidate")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _deny_candidate_read)
    monkeypatch.setattr(ask_run.os, "getuid", lambda: 99992)
    fallback_base = Path("/tmp/mooniex-card-attachments-99992")
    try:
        items = [{"index": 0, "mime": "image/png", "sha256": sha, "display_name": "img_1.png"}]
        res = ask_run.download_card_comment_images(qid, items)
        assert len(res) == 1
        out_path = Path(res[0]["path"])
        assert out_path == (fallback_base / qid / "img_1.png").resolve()
        assert out_path.read_bytes() == png_bytes
    finally:
        import shutil
        shutil.rmtree(fallback_base, ignore_errors=True)


def test_copy_post_pinned_comment_validation_and_numbered_wrapper_gate():
    base = {
        "title": "MYPASAKON EP.15",
        "channel": "@mypasakon",
        "episode": "EP.15",
        "timing_post": "ลง 19:00 น.",
        "caption_text": "ข้อความโพสต์\n#mypasakon #fx #gold #trade",
    }
    tpl, out = ask_run.validate_card_template("copy_post", base)
    assert tpl == "copy_post" and out == base

    _, with_empty = ask_run.validate_card_template("copy_post", {**base, "pinned_comment_text": ""})
    assert with_empty["pinned_comment_text"] == ""

    _, with_pinned = ask_run.validate_card_template(
        "copy_post",
        {**base, "pinned_comment_text": "ก" * 1000},
    )
    assert len(with_pinned["pinned_comment_text"]) == 1000

    with pytest.raises(ask_run.Refused, match="invalid_template_field: pinned_comment_text"):
        ask_run.validate_card_template("copy_post", {**base, "pinned_comment_text": "ก" * 1001})

    with pytest.raises(ask_run.Refused, match="invalid_template_field: pinned_comment_text"):
        ask_run.validate_card_template("copy_post", {**base, "pinned_comment_text": "   "})

    for bad in ("[1] ข้อความโพสต์", "บรรทัดแรก\n[2] คอมเมนต์ปักหมุด", "  [1] มีช่องว่าง"):
        with pytest.raises(ask_run.Refused, match="numbered_wrapper_not_allowed"):
            ask_run.validate_card_template("copy_post", {**base, "caption_text": bad})
        with pytest.raises(ask_run.Refused, match="numbered_wrapper_not_allowed"):
            ask_run.validate_card_template("copy_post", {**base, "pinned_comment_text": bad})


def test_review_lunar_audit_validation_and_batch_file_max():
    assert ask_run.BATCH_FILE_MAX == 256 * 1024
    la = {
        "v": 2,
        "style": "A",
        "channel": "@black_liquidity",
        "item_kind": "uncertain",
        "confidence_score": 42,
        "turns": [{"role": "customer", "text": "hello", "target": True, "is_code": False, "attachments": []}],
    }
    base = {"title": "BL Uncertain", "duration": "1 item", "checks": ["uncertain"]}
    tpl, out = ask_run.validate_card_template("review", {**base, "lunar_audit": la})
    assert tpl == "review" and out["lunar_audit"] == la

    # None is allowed (optional field omitted/null)
    _, out_none = ask_run.validate_card_template("review", {**base, "lunar_audit": None})
    assert out_none["lunar_audit"] is None

    # Non-dict rejected
    with pytest.raises(ask_run.Refused, match="invalid_template_field: lunar_audit"):
        ask_run.validate_card_template("review", {**base, "lunar_audit": ["not", "a", "dict"]})

    # Oversized (> 12288 UTF-8 bytes) rejected
    with pytest.raises(ask_run.Refused, match="invalid_template_field: lunar_audit"):
        ask_run.validate_card_template("review", {**base, "lunar_audit": {"blob": "ก" * 4200}})


# ------------------------------------------------------------- a slow hub (31 Dec 2026)
def _slow_post(hub, monkeypatch, seconds: float) -> None:
    """The hub makes the card, but answers only after `seconds`: git fetch on a loaded box."""
    real = FakeHub.answer

    def answer(self, method, path):
        if method == "POST" and path == "/api/run/asks":
            time.sleep(seconds)
        return real(self, method, path)
    monkeypatch.setattr(FakeHub, "answer", answer)
    hub.on("POST", "/api/run/asks", (201, {"id": "RUN-20261231-0200-abcd", "status": "pending"}))


def test_a_script_card_waits_longer_than_the_ordinary_timeout(hub, monkeypatch, capsys):
    monkeypatch.setattr(ask_run, "HTTP_TIMEOUT_S", 0.2)
    _slow_post(hub, monkeypatch, 0.8)
    assert ask_run.main(_create()) == 0
    assert "RUN-20261231-0200-abcd" in capsys.readouterr().out


def test_no_answer_to_a_create_says_the_card_may_exist(hub, monkeypatch, capsys):
    monkeypatch.setattr(ask_run, "SCRIPT_CREATE_TIMEOUT_S", 0.2)
    _slow_post(hub, monkeypatch, 0.8)
    assert ask_run.main(_create()) == 3
    err = capsys.readouterr().err
    assert "The card may exist all the same" in err and "list --status pending" in err


def test_a_refused_create_does_not_say_the_card_may_exist(hub, capsys):
    hub.on("POST", "/api/run/asks", (400, {"error": "invalid_spend"}))
    assert ask_run.main(_create()) == 3
    assert "may exist" not in capsys.readouterr().err
