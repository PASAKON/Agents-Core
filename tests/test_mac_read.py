"""tools/mac_read.py: lane scope, deny list, redaction, paging, and the client call.

Every fixture lives under tmp_path (HOME is pointed at it), so nothing here reads a real session.
The risky branches each have a case that fails when the branch is taken out:
  - line-aligned file.read pages  -> test_secret_cut_by_page_boundary_*  (with a control that leaks)
  - lane scope                    -> test_*_lane_*  (a session outside the lane answers as a missing one)
  - realpath / symlink            -> test_file_read_symlink_*
"""
from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import mac_read  # noqa: E402

SID = {  # fixed session ids, one per fixture session
    "cmo": "aaaaaaaa-1111-4111-8111-111111111111",
    "coo": "bbbbbbbb-2222-4222-8222-222222222222",
    "cto": "cccccccc-3333-4333-8333-333333333333",
    "unk": "dddddddd-4444-4444-8444-444444444444",
    "amb": "eeeeeeee-5555-4555-8555-555555555555",
    "agy": "ffffffff-6666-4666-8666-666666666666",
    "cdx": "99999999-7777-4777-8777-777777777777",
}


def ts(i: int, hour: int = 1) -> str:
    return f"2026-12-15T{hour:02d}:{i // 60:02d}:{i % 60:02d}.000Z"


# ------------------------------------------------------------------ fixtures
@pytest.fixture
def mac(tmp_path, monkeypatch):
    home = tmp_path / "home"
    hq = tmp_path / "hq"
    home.mkdir()
    hq.mkdir()
    monkeypatch.setenv("HOME", str(home))
    mac_read.reset_probe()
    policy = dataclasses.replace(mac_read.load_policy(), hq_root=str(hq))
    yield SimpleNamespace(home=home, hq=hq, policy=policy, tmp=tmp_path)
    mac_read.reset_probe()


def claude_session(home: Path, sid: str, title: str, turns: list, cwd: str = "/work/x", hour: int = 1) -> Path:
    d = home / ".claude" / "projects" / "-work-x"
    d.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "custom-title", "customTitle": title}]
    for i, (role, content) in enumerate(turns):
        rows.append({"type": role, "timestamp": ts(i, hour), "cwd": cwd,
                     "message": {"role": role, "content": content}})
    f = d / f"{sid}.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return f


def agy_session(home: Path, cid: str, title: str, turns: list) -> Path:
    base = home / ".gemini" / "antigravity"
    logs = base / "brain" / cid / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    rows = []
    for i, (kind, content, calls) in enumerate(turns):
        row = {"type": kind, "created_at": ts(i, 2), "content": content, "step_index": i}
        if calls:
            row["tool_calls"] = calls
        rows.append(row)
    f = logs / "transcript.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    con = sqlite3.connect(base / "conversation_summaries.db")
    con.execute("create table if not exists conversation_summaries (conversation_id, title, last_modified_time,"
                " workspace_uris, step_count, nesting_depth, killed)")
    con.execute("create table if not exists conversations_fts (conversation_id, title, chunk_index)")
    con.execute("insert into conversation_summaries values (?,?,?,?,?,0,0)",
                (cid, title, 1797300000, json.dumps(["file:///work/agy"]), len(rows)))
    con.commit()
    con.close()
    return f


def codex_session(home: Path, tid: str, name: str, turns: list) -> Path:
    d = home / ".codex" / "sessions" / "2026" / "12" / "15"
    d.mkdir(parents=True)
    rows = [{"timestamp": ts(0, 3), "type": "session_meta", "payload": {"cwd": "/work/codex"}}]
    for i, (role, text) in enumerate(turns):
        kind = "input_text" if role == "user" else "output_text"
        rows.append({"timestamp": ts(i + 1, 3), "type": "response_item",
                     "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}})
    f = d / f"rollout-2026-12-15T03-00-00-{tid}.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    with open(home / ".codex" / "session_index.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": tid, "thread_name": name, "updated_at": ts(5, 3)}) + "\n")
    return f


@pytest.fixture
def world(mac):
    """One session per lane in each app, plus an ambiguous one and an unlabelled one."""
    h = mac.home
    claude_session(h, SID["cmo"], "PH#abcd1234 (CMO) - BlackLiquidity",
                   [("user", "make episode 7"), ("assistant", "cut done, see RUN-20261215-1010-3496")])
    claude_session(h, SID["coo"], "SomPong - care replies",
                   [("user", "reply to the customer"), ("assistant", "sent")], hour=2)
    claude_session(h, SID["cto"], "CTO Main", [("user", "merge the PR"), ("assistant", "merged")], hour=3)
    claude_session(h, SID["unk"], "scratch notes", [("user", "hello"), ("assistant", "hi")], hour=4)
    claude_session(h, SID["amb"], "CMO and CTO shared board", [("user", "x"), ("assistant", "y")], hour=5)
    agy_session(h, SID["agy"], "MYPASAKON cut room",
                [("USER_INPUT", "<USER_REQUEST>\ncut the opener\n</USER_REQUEST>", None),
                 ("PLANNER_RESPONSE", "opener is cut", [{"name": "write_file", "args": {"Path": "/work/agy/o.mp4"}}])])
    codex_session(h, SID["cdx"], "SomPong care ledger", [("user", "check the ledger"), ("assistant", "ledger ok")])
    return mac


def run(mac, verb, **args):
    return mac_read.run_local(verb, args, mac.policy)


# ------------------------------------------------------------------ config + policy
def test_real_config_parses_like_pyyaml():
    cfg = mac_read.CONFIG_PATH
    assert mac_read.parse_simple_yaml(cfg.read_text(encoding="utf-8")) == yaml.safe_load(cfg.read_text(encoding="utf-8"))
    pol = mac_read.load_policy()
    assert set(pol.can_see) == {"cmo", "coo", "cto", "cfo", "cgo"}
    assert "unknown" in pol.can_see["cto"]
    assert all("unknown" not in v for k, v in pol.can_see.items() if k != "cto")   # unknown = CTO only


@pytest.mark.parametrize("broken", [
    "",                                                     # nothing
    "hq_root: /x\nbrain_root: /y\n",                        # keys missing
    "hq_root: rel/path\nbrain_root: /y\nscan_cap: 50\nlanes:\n  cmo: [CMO]\ncan_see:\n  cmo: [cmo]\nfiles:\n  all: []\n",
    "hq_root: /x\nbrain_root: /y\nscan_cap: 50\nlanes:\n  cmo: [CMO]\ncan_see:\n  cmo: [nolane]\nfiles:\n  all: []\n",
    "hq_root: /x\nbrain_root: /y\nscan_cap: 5\nlanes:\n  cmo: [CMO]\ncan_see:\n  cmo: [cmo]\nfiles:\n  all: []\n",
])
def test_broken_config_fails_closed(tmp_path, broken):
    f = tmp_path / "bad.yaml"
    f.write_text(broken, encoding="utf-8")
    with pytest.raises(mac_read.MacReadError) as e:
        mac_read.load_policy(f)
    assert e.value.code == "config"


def test_missing_config_fails_closed(tmp_path):
    with pytest.raises(mac_read.MacReadError) as e:
        mac_read.load_policy(tmp_path / "nope.yaml")
    assert e.value.code == "config"


# ------------------------------------------------------------------ redaction
def _fake(prefix: str, n: int, alphabet: str = "aB3dE5gH7jK9mN1pQ") -> str:
    return prefix + (alphabet * 4)[:n]


PW = "Zq8vLm2X" + "r9TnWk4"   # built at runtime: the source holds no secret-shaped literal (gitleaks)

SECRETS = [  # (text, the part of it that must not survive)
    (_fake("sk-ant-api03-", 40), "aB3dE5gH7jK9mN1p"),
    (_fake("ghp_", 36), "aB3dE5gH7jK9mN1p"),
    (_fake("AKIA", 16, "ABCDEFGH23456789"), "ABCDEFGH2345"),
    (_fake("AIza", 35), "aB3dE5gH7jK9mN1p"),
    (_fake("sk_live_", 24), "aB3dE5gH7jK9mN1p"),
    ("123456789:" + "Ab3-" * 9, "Ab3-Ab3-Ab3-"),
    ("-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----", "MIIEvQIBADANBg"),
    ("postgres://app:Zq8vLm2Xr9TnW@db.internal:5432/main", "Zq8vLm2Xr9TnW"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==", "dXNlcjpwYXNzd29yZDEyMw"),
    ("export OPENAI_API_KEY=" + PW, PW),
    ('{"client_secret": "' + PW + '"}', PW),
    ("password=" + "hunter2" + "hunter2", "hunter2hunter2"),
]


@pytest.mark.parametrize("secret,needle", SECRETS)
def test_secret_shapes_are_redacted(secret, needle):
    assert needle in secret
    out = mac_read.redact(f"before {secret} after")
    assert "[REDACTED" in out and needle not in out
    assert out.startswith("before ") and out.endswith(" after")
    assert mac_read.redact(out) == out                      # idempotent


@pytest.mark.parametrize("raw,gone,mark", [
    ("โทร 081-234-5678 นะ", "234-5678", "[PHONE]"),
    ("tel 0812345678", "0812345678", "[PHONE]"),
    ("call +66 81 234 5678", "234 5678", "[PHONE]"),
    ("call +66812345678", "812345678", "[PHONE]"),
    ("line id U" + "0123456789abcdef" * 2, "0123456789abcdef", "[LINE-ID]"),
    ("MT5 account 12345678 is live", "12345678", "[ACCOUNT]"),
    ("account: 87654321", "87654321", "[ACCOUNT]"),
    ("พอร์ต 12345678 ของลูกค้า", "12345678", "[ACCOUNT]"),
    ("บัตร 1-2345-67890-12-3", "67890", "[ID-MASKED]"),
    ("โอนเข้า 123-4-56789-0", "56789", "[ACCOUNT]"),
])
def test_customer_numbers_are_masked(raw, gone, mark):
    out = mac_read.redact(raw)
    assert gone not in out and mark in out


@pytest.mark.parametrize("plain", [
    "merged b00ea621 as PR #908, commit e8a40c6769",
    "RUN-20261215-1010-3496 and Q-20261215-1010-3496 on task-d6bd3b93",
    "2026-12-15T10:10:00Z at tools/mac_read.py:42",
    "session 8f1f6ae1-2f6e-45d5-b975-dcdd0dbcb8f9",
    "api_key=$OPENAI_API_KEY and max_tokens=4096 and token_count=1234567890",
    "ค่าบริการ ฿1,548.80 ครบกำหนด 1 ธ.ค.",
    "the password is in Infisical, ask the CTO",
])
def test_ordinary_text_is_untouched(plain):
    assert mac_read.redact(plain) == plain


def test_redact_deep_keeps_structural_fields():
    out = mac_read.redact_deep({"id": SID["cmo"], "ts": "2026-12-15T01:00:00Z",
                                "turns": [{"role": "user", "text": "call 0812345678"}]})
    assert out["id"] == SID["cmo"] and out["ts"].startswith("2026")
    assert out["turns"][0]["text"] == "call [PHONE]"


# ------------------------------------------------------------------ deny list
@pytest.mark.parametrize("path", [
    "/Users/gob/MoonieXHQ/Projects/x/.env", "/a/.env.production", "/a/prod.env", "/a/server.pem", "/a/tls.key",
    "/a/token.json", "/a/my_token_store.json", "/a/.ssh/id_rsa", "/home/u/.ssh/config", "/Users/gob/Library/Keychains/x",
    "/a/Library/Application Support/Google/Chrome/Default/Login Data", "/a/Cookies", "/a/Cookies.binarycookies",
    "/a/Chrome/Default/Web Data", "/a/browser-home/9222/x.txt", "/a/chrome-user-data/Default/History",
    "/a/.aws/credentials", "/a/credentials.json", "/a/.npmrc", "/a/.netrc", "/a/.git-credentials",
    "/a/service-account-prod.json", "/a/client_secret.json", "/a/Agents/Core/.git/config", "/a/secret.yaml",
])
def test_deny_list_refuses_secret_shaped_paths(path):
    assert mac_read.deny_reason(path)


@pytest.mark.parametrize("path", [
    "/Users/gob/MoonieXHQ/Agents/Core/tools/mac_read.py", "/a/README.md", "/a/docs/design/mac-read.md",
    "/a/config/mac-read.yaml", "/a/env.md", "/a/tokenizer.py", "/a/keyboard.py", "/a/state/ph-briefs/x.md",
])
def test_deny_list_allows_ordinary_paths(path):
    assert mac_read.deny_reason(path) is None


# ------------------------------------------------------------------ file.read
def put(mac, rel: str, text: str = "hello\n") -> Path:
    p = mac.hq / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_file_read_allowed_by_lane(mac):
    f = put(mac, "Agents/Core/README.md", "line one\nline two\n")
    r = run(mac, "file.read", lane="cmo", path=str(f))
    assert r["ok"] and r["result"]["text"] == "line one\nline two\n" and r["result"]["eof"] is True
    assert run(mac, "file.read", lane="cfo", path=str(f))["ok"]                # "all" folders are every lane's


def test_file_read_other_lane_folder_refused(mac):
    f = put(mac, "Projects/MoonieX/Console/server.js", "x\n")
    assert run(mac, "file.read", lane="cto", path=str(f))["ok"]
    for lane in ("cmo", "coo", "cfo", "cgo"):
        r = run(mac, "file.read", lane=lane, path=str(f))
        assert r["ok"] is False and r["error"] == "denied"


def test_file_read_hide_beats_allowed_folder(mac):
    f = put(mac, "Agents/Core/state/inbox/letter.md", "private\n")
    for lane in ("cto", "cmo"):
        assert run(mac, "file.read", lane=lane, path=str(f))["error"] == "denied"


@pytest.mark.parametrize("rel", ["Projects/MoonieX/Console/.env", "Agents/Core/id_rsa", "Agents/Core/x.pem",
                                 "Agents/Core/my-token.json", "Agents/Core/.ssh/known"])
def test_file_read_secret_names_refused_even_in_allowed_folder(mac, rel):
    f = put(mac, rel, "SECRET=1\n")
    r = run(mac, "file.read", lane="cto", path=str(f))
    assert r["ok"] is False and r["error"] == "denied" and "SECRET" not in json.dumps(r)


def test_file_read_symlink_escape_refused(mac):
    outside = mac.tmp / "outside.txt"
    outside.write_text("not yours\n")
    link = mac.hq / "Agents" / "Core" / "innocent.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    r = run(mac, "file.read", lane="cto", path=str(link))
    assert r["ok"] is False and r["error"] == "denied" and "not yours" not in json.dumps(r)


def test_file_read_symlink_to_secret_inside_root_refused(mac):
    put(mac, "Agents/Core/.env", "KEY=" + PW + "\n")
    link = mac.hq / "Agents" / "Core" / "notes.md"
    link.symlink_to(mac.hq / "Agents" / "Core" / ".env")
    r = run(mac, "file.read", lane="cto", path=str(link))
    assert r["ok"] is False and r["error"] == "denied"


def test_file_read_symlinked_folder_escape_refused(mac):
    (mac.tmp / "elsewhere").mkdir()
    (mac.tmp / "elsewhere" / "a.md").write_text("elsewhere\n")
    (mac.hq / "Agents" / "Core").parent.mkdir(parents=True)
    (mac.hq / "Agents" / "Core").symlink_to(mac.tmp / "elsewhere")
    r = run(mac, "file.read", lane="cto", path=str(mac.hq / "Agents" / "Core" / "a.md"))
    assert r["ok"] is False and r["error"] == "denied"


def test_file_read_dotdot_and_sibling_prefix_refused(mac):
    put(mac, "Agents/Core/a.md")
    sibling = mac.tmp / "hq-evil"
    sibling.mkdir()
    (sibling / "a.md").write_text("evil\n")
    for p in (str(mac.hq / "Agents/Core/../../../hq-evil/a.md"), str(sibling / "a.md")):
        assert run(mac, "file.read", lane="cto", path=p)["error"] == "denied"


def test_file_read_case_insensitive_folder_name_is_still_scoped(mac):
    f = put(mac, "projects/MoonieX/Console/x.js", "x\n")         # APFS: same folder as "Projects"
    assert run(mac, "file.read", lane="cmo", path=str(f))["error"] == "denied"


def test_file_read_refuses_non_regular_binary_and_bad_args(mac):
    d = mac.hq / "Agents" / "Core"
    d.mkdir(parents=True)
    os.mkfifo(d / "pipe")
    assert run(mac, "file.read", lane="cto", path=str(d / "pipe"))["error"] == "denied"
    assert run(mac, "file.read", lane="cto", path=str(d))["ok"] is False             # a directory
    (d / "blob.bin").write_bytes(b"\x00\x01\x02binary")
    assert run(mac, "file.read", lane="cto", path=str(d / "blob.bin"))["error"] == "denied"
    ok = put(mac, "Agents/Core/ok.md")
    for bad in ({"path": "relative/x"}, {"path": ""}, {"path": 5}, {"path": str(ok), "limit": mac_read.FILE_MAX + 1},
                {"path": str(ok), "limit": 0}, {"path": str(ok), "offset": -1}, {"path": str(ok), "limit": True}):
        assert run(mac, "file.read", lane="cto", **bad)["error"] == "bad_args"
    assert run(mac, "file.read", lane="cto", path=str(d / "missing.md"))["error"] == "not_found"


def test_file_read_redacts_content(mac):
    f = put(mac, "Agents/Core/notes.md",
            "token: " + _fake("ghp_", 36) + "\ncall 081-234-5678\nplain line\n")
    t = run(mac, "file.read", lane="cto", path=str(f))["result"]["text"]
    assert "ghp_" not in t and "234-5678" not in t and "plain line" in t


def test_file_read_pages_cover_the_file_exactly(mac):
    body = "".join(f"line {i:04d} " + "x" * 40 + "\n" for i in range(400))
    f = put(mac, "Agents/Core/big.md", body)
    got, off, pages = "", 0, 0
    while True:
        r = run(mac, "file.read", lane="cto", path=str(f), offset=off, limit=1500)["result"]
        got += r["text"]
        pages += 1
        assert r["offset"] == off and r["text"].endswith("\n")
        if r["eof"]:
            break
        off = r["next_offset"]
    assert got == body and pages > 5


def _secret_file(mac):
    secret = "sk-" + "a1B2" * 10
    head, mid = "# header\n", "export OPENAI_API_KEY=" + secret + "\n"
    f = put(mac, "Agents/Core/env-notes.md", head + mid + "tail\n")
    cut = len(head) + len("export OPENAI_API_KEY=sk-") + 12            # a page that ends 12 chars into the secret
    return f, cut


def _all_text(mac, f, limit):
    got, off = "", 0
    while True:
        r = run(mac, "file.read", lane="cto", path=str(f), offset=off, limit=limit)["result"]
        got += r["text"]
        if r["eof"]:
            return got
        off = r["next_offset"]


def test_secret_cut_by_page_boundary_is_still_redacted(mac):
    f, cut = _secret_file(mac)
    text = _all_text(mac, f, cut)
    assert "a1B2a1B2" not in text and "[REDACTED]" in text and "tail" in text


def test_secret_cut_by_page_boundary_control_leaks_without_alignment(mac, monkeypatch):
    """The control: with line alignment off, the same request leaks. Proves the case above can fail."""
    f, cut = _secret_file(mac)
    monkeypatch.setattr(mac_read, "ALIGN_BYTES", 0)
    assert "a1B2a1B2" in _all_text(mac, f, cut)


def test_file_read_offset_inside_a_line_starts_at_the_line(mac):
    f = put(mac, "Agents/Core/o.md", "first line here\nsecond line here\n")
    r = run(mac, "file.read", lane="cto", path=str(f), offset=20, limit=100)["result"]
    assert r["offset"] == 16 and r["text"].startswith("second line")


def test_file_read_brain_folder_follows_session_lane(world):
    mac = world
    brain = mac.home / ".gemini" / "antigravity" / "brain" / SID["agy"]
    (brain / "plan.md").write_text("the plan\n")
    ok = run(mac, "file.read", lane="cmo", path=str(brain / "plan.md"))
    assert ok["ok"] and ok["result"]["text"] == "the plan\n"
    other = run(mac, "file.read", lane="coo", path=str(brain / "plan.md"))     # MYPASAKON room is CMO's
    assert other["ok"] is False and other["error"] == "not_found"
    assert run(mac, "file.read", lane="cmo", path=str(brain.parent / "stray.md"))["error"] == "denied"


# ------------------------------------------------------------------ lanes
def ids(r):
    return {s["id"] for s in r["result"]["sessions"]}


def test_sessions_list_is_scoped_to_the_callers_lane(world):
    assert ids(run(world, "sessions.list", lane="cmo")) == {SID["cmo"], SID["agy"]}
    assert ids(run(world, "sessions.list", lane="coo")) == {SID["coo"], SID["cdx"]}
    assert ids(run(world, "sessions.list", lane="cto")) == {SID["cto"], SID["unk"], SID["amb"]}
    assert ids(run(world, "sessions.list", lane="cfo")) == set()
    assert ids(run(world, "sessions.list", lane="cgo")) == set()


def test_unknown_and_ambiguous_sessions_are_cto_only(world):
    for lane in ("cmo", "coo", "cfo", "cgo"):
        assert not ids(run(world, "sessions.list", lane=lane)) & {SID["unk"], SID["amb"]}
    row = next(s for s in run(world, "sessions.list", lane="cto")["result"]["sessions"] if s["id"] == SID["amb"])
    assert row["lane"] == "unknown"


def test_session_outside_lane_answers_like_a_missing_one(world):
    other = run(world, "session.read", lane="coo", id=SID["cmo"])
    missing = run(world, "session.read", lane="coo", id="12345678-0000-4000-8000-000000000000")
    assert other == missing and other["error"] == "not_found"
    for verb in ("session.digest", "session.read"):
        assert run(world, verb, lane="cmo", id=SID["coo"])["error"] == "not_found"


def test_id_prefix_never_reveals_other_lanes(world):
    claude_session(world.home, "aaaaaaaa-9999-4999-8999-999999999999", "SomPong care b",
                   [("user", "x"), ("assistant", "y")], hour=6)
    # two sessions start "aaaaaaaa" (one CMO, one COO): a COO caller sees exactly one, so no "ambiguous"
    r = run(world, "session.read", lane="coo", id="aaaaaaaa")
    assert r["ok"] and r["result"]["id"] == "aaaaaaaa-9999-4999-8999-999999999999"
    assert run(world, "session.read", lane="cmo", id="aaaaaaaa")["result"]["id"] == SID["cmo"]
    both = run(world, "session.read", lane="cto", id="aaaaaaaa")                  # CTO sees neither: no oracle
    assert both["error"] == "not_found"


def test_unknown_caller_lane_and_missing_lane(world):
    assert run(world, "sessions.list", lane="ceo")["error"] == "lane_not_allowed"
    assert run(world, "sessions.list")["error"] == "bad_args"
    assert run(world, "sessions.list", lane="")["error"] == "bad_args"


def test_sessions_list_fields_apps_since_and_limit(world):
    r = run(world, "sessions.list", lane="cto")
    for s in r["result"]["sessions"]:
        assert set(s) == {"app", "id", "title", "lane", "cwd", "first_ts", "last_ts", "bytes"}
        assert s["app"] == "claude" and s["bytes"] > 0
    assert "path" not in json.dumps(r) and str(world.home) not in json.dumps(r)
    assert ids(run(world, "sessions.list", lane="cmo", app="agy")) == {SID["agy"]}
    assert ids(run(world, "sessions.list", lane="coo", app="codex")) == {SID["cdx"]}
    assert run(world, "sessions.list", lane="cto", limit=1)["result"]["count"] == 1
    assert run(world, "sessions.list", lane="cto", since="2026-12-15T03:30:00Z")["result"]["sessions"][0]["id"] in SID.values()
    assert ids(run(world, "sessions.list", lane="cto", since="2099-01-01")) == set()
    for bad in ({"app": "vim"}, {"limit": 0}, {"limit": 301}, {"since": "yesterday-ish"}):
        assert run(world, "sessions.list", lane="cto", **bad)["error"] == "bad_args"


def test_sessions_list_newest_first(world):
    rows = run(world, "sessions.list", lane="cto")["result"]["sessions"]
    assert [s["last_ts"] for s in rows] == sorted((s["last_ts"] for s in rows), reverse=True)


def test_agy_and_codex_titles_come_from_the_shared_parsers(world):
    rows = {s["id"]: s for s in run(world, "sessions.list", lane="cmo")["result"]["sessions"]}
    assert rows[SID["agy"]]["title"] == "MYPASAKON cut room" and rows[SID["agy"]]["app"] == "agy"
    rows = {s["id"]: s for s in run(world, "sessions.list", lane="coo")["result"]["sessions"]}
    assert rows[SID["cdx"]]["title"] == "SomPong care ledger" and rows[SID["cdx"]]["app"] == "codex"


# ------------------------------------------------------------------ session.read
def test_session_read_normalises_all_three_apps(world):
    for lane, sid, app in (("cmo", SID["cmo"], "claude"), ("cmo", SID["agy"], "agy"), ("coo", SID["cdx"], "codex")):
        r = run(world, "session.read", lane=lane, id=sid)["result"]
        assert r["app"] == app and r["done"] is True and r["turns"]
        for t in r["turns"]:
            assert set(t) == {"ts", "role", "text"} and t["role"] in ("user", "assistant") and t["text"]
    agy = run(world, "session.read", lane="cmo", id=SID["agy"])["result"]["turns"]
    assert [t["role"] for t in agy] == ["user", "assistant"] and agy[0]["text"] == "cut the opener"   # <USER_REQUEST> unwrapped


def test_session_read_strips_system_reminders_and_redacts(mac):
    claude_session(mac.home, SID["cmo"], "PH#abcd1234 (CMO) - BlackLiquidity", [
        ("user", "<system-reminder>internal notes</system-reminder>call 0812345678 " + _fake("ghp_", 36)),
        ("assistant", [{"type": "text", "text": "ok"}])])
    t = run(mac, "session.read", lane="cmo", id=SID["cmo"])["result"]["turns"]
    blob = json.dumps(t)
    assert "internal notes" not in blob and "0812345678" not in blob and "ghp_" not in blob
    assert t[0]["text"].startswith("call [PHONE]") and t[1]["text"] == "ok"


def _long_session(mac, n: int):
    turns = []
    for i in range(n):
        turns += [("user", f"request {i:04d}"), ("assistant", f"answer {i:04d} " + "y" * 150)]
    claude_session(mac.home, SID["cmo"], "PH#abcd1234 (CMO) - BlackLiquidity", turns)
    return [t[1] for t in turns]


def _walk(mac, limit, use_cursor):
    got, off, cursor = [], 0, None
    for _ in range(200):
        args = {"lane": "cmo", "id": SID["cmo"], "offset": off, "limit": limit}
        if use_cursor and cursor:
            args["cursor"] = cursor
        r = run(mac, "session.read", **args)["result"]
        got += [t["text"].split(" y")[0] for t in r["turns"]]
        assert r["next_offset"] == off + len(r["turns"])
        if r["done"]:
            return got
        off, cursor = r["next_offset"], r.get("next_cursor")
    raise AssertionError("never finished")


def test_session_read_pages_have_no_total_cap(mac, monkeypatch):
    texts = _long_session(mac, 300)                                   # 600 turns, more than the parsers' 400
    monkeypatch.setattr(mac_read, "BATCH_LINES", 40)                  # force many batches
    want = [t.split(" y")[0] for t in texts]
    assert _walk(mac, 200, use_cursor=False) == want
    assert _walk(mac, 200, use_cursor=True) == want
    assert _walk(mac, 37, use_cursor=True) == want


def test_session_read_cursor_matches_offset_only_paging(mac, monkeypatch):
    _long_session(mac, 120)
    monkeypatch.setattr(mac_read, "BATCH_LINES", 25)
    a = run(mac, "session.read", lane="cmo", id=SID["cmo"], offset=0, limit=60)["result"]
    b = run(mac, "session.read", lane="cmo", id=SID["cmo"], offset=a["next_offset"], limit=60)["result"]
    c = run(mac, "session.read", lane="cmo", id=SID["cmo"], offset=a["next_offset"], limit=60,
            cursor=a["next_cursor"])["result"]
    assert b["turns"] == c["turns"] and b["next_offset"] == c["next_offset"]
    stale = run(mac, "session.read", lane="cmo", id=SID["cmo"], offset=10, limit=5, cursor=a["next_cursor"])["result"]
    assert [t["text"][:12] for t in stale["turns"]] == [t["text"][:12] for t in
            run(mac, "session.read", lane="cmo", id=SID["cmo"], offset=10, limit=5)["result"]["turns"]]


def test_session_read_page_is_bounded_by_characters(mac, monkeypatch):
    _long_session(mac, 40)
    monkeypatch.setattr(mac_read, "PAGE_CHARS", 700)
    r = run(mac, "session.read", lane="cmo", id=SID["cmo"], limit=200)["result"]
    assert 0 < len(r["turns"]) < 10 and r["done"] is False and r["next_offset"] == len(r["turns"])


def test_session_read_arguments_are_checked(world):
    for bad in ({"limit": 201}, {"limit": 0}, {"offset": -1}, {"offset": "3"}, {"cursor": "../etc"}, {"id": "nothex!"},
                {"id": "ab"}):
        args = {"lane": "cmo", "id": SID["cmo"], **bad}
        assert run(world, "session.read", **args)["error"] == "bad_args"


# ------------------------------------------------------------------ session.digest
def test_session_digest_collects_requests_files_cards_commits_prs(mac):
    claude_session(mac.home, SID["cmo"], "PH#abcd1234 (CMO) - BlackLiquidity", [
        ("user", "please cut episode 9 then raise RUN-20261215-0900-abcd for the post"),
        ("assistant", [{"type": "tool_use", "name": "Write", "input": {"file_path": "/work/ep9/cut.json"}},
                       {"type": "tool_use", "name": "Write", "input": {"file_path": "/work/ep9/.env"}},
                       {"type": "text", "text": "wrote it. Merge pull request #912 from x, commit b00ea621 "
                                                "https://github.com/PASAKON/Agents-Core/pull/913 Q-20261215-1010-3496"}]),
        ("user", "now post it"),
        ("assistant", "done, token " + _fake("ghp_", 36)),
    ])
    d = run(mac, "session.digest", lane="cmo", id=SID["cmo"])["result"]
    assert d["id"] == SID["cmo"] and d["app"] == "claude" and d["lane"] == "cmo"
    assert [u["text"][:10] for u in d["user_requests"]] == ["please cut", "now post i"][:2]
    assert d["first_request"]["text"].startswith("please cut episode 9")
    assert d["files_touched"] == ["/work/ep9/cut.json"]                         # the .env path is dropped
    assert {"RUN-20261215-0900-abcd", "Q-20261215-1010-3496"} <= set(d["cards"])
    assert "b00ea621" in d["commits"]
    assert "#912" in d["prs"] and "PASAKON/Agents-Core#913" in d["prs"]
    assert "ghp_" not in json.dumps(d) and d["assistant_last"][-1]["text"].startswith("done, token [REDACTED]")


def test_session_digest_flags_a_quota_stop_and_since(mac):
    claude_session(mac.home, SID["cmo"], "PH#abcd1234 (CMO) - BlackLiquidity", [
        ("user", "old request"), ("assistant", "old answer"), ("user", "new request"),
        ("assistant", "You've hit your weekly limit")])
    d = run(mac, "session.digest", lane="cmo", id=SID["cmo"])["result"]
    assert d["quota_stopped"] is True
    later = run(mac, "session.digest", lane="cmo", id=SID["cmo"], since="2099-01-01")["result"]
    assert later["user_requests"] == [] and later["turns_in_window"] == 0


def test_session_digest_for_agy_and_codex(world):
    a = run(world, "session.digest", lane="cmo", id=SID["agy"])["result"]
    assert a["app"] == "agy" and a["user_requests"][0]["text"] == "cut the opener" and a["files_touched"] == ["/work/agy/o.mp4"]
    c = run(world, "session.digest", lane="coo", id=SID["cdx"])["result"]
    assert c["app"] == "codex" and c["assistant_last"][-1]["text"] == "ledger ok"


# ------------------------------------------------------------------ status
def test_status_has_names_and_counts_only(mac, monkeypatch):
    monkeypatch.setattr(mac_read, "_process_names", lambda: ["claude", "claude", "codex", "Antigravity", "zsh", "agy"])
    r = run(mac, "status", lane="cmo")
    assert r["ok"]
    res = r["result"]
    assert res["processes"] == {"claude": 2, "agy": 2, "codex": 1, "names": {"claude": 2, "codex": 1, "Antigravity": 1, "agy": 1}}
    assert set(res) == {"uptime_s", "load", "cpus", "memory", "disk", "processes"}
    assert 0 <= res["disk"]["used_pct"] <= 100


def test_process_names_never_carry_arguments(monkeypatch):
    seen = {}

    def fake_run(argv):
        seen["argv"] = argv
        return "/usr/bin/claude\n/Applications/Foo.app/Contents/MacOS/codex\n"

    monkeypatch.setattr(mac_read, "_run", fake_run)
    assert mac_read._process_names() == ["claude", "codex"]
    assert seen["argv"] == ["ps", "-A", "-o", "comm="]                         # comm only, never args (args hold secrets)


# ------------------------------------------------------------------ run_local + CLI
def test_run_local_never_raises_and_never_echoes_content(mac, monkeypatch):
    assert run(mac, "nope", lane="cto")["error"] == "bad_args"
    assert mac_read.run_local("status", ["not", "a", "dict"], mac.policy)["error"] == "bad_args"

    def boom(policy, args):
        raise RuntimeError("secret content sk-" + "z" * 30)

    monkeypatch.setitem(mac_read.HANDLERS, "status", boom)
    r = mac_read.run_local("status", {}, mac.policy)
    assert r == {"ok": False, "error": "internal", "message": "RuntimeError"}


def test_run_local_with_broken_config_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(mac_read, "CONFIG_PATH", tmp_path / "gone.yaml")
    r = mac_read.run_local("status", {})
    assert r["ok"] is False and r["error"] == "config"


def test_cli_local_prints_one_json_object(world, capsys, monkeypatch):
    monkeypatch.setattr(mac_read, "load_policy", lambda path=None: world.policy)
    code = mac_read.main(["local", "sessions.list", "--json", json.dumps({"lane": "cmo"})])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["ok"] and {s["id"] for s in out["result"]["sessions"]} == {SID["cmo"], SID["agy"]}
    assert mac_read.main(["local", "status", "--json", "[1]"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "bad_args"
    assert mac_read.main(["local", "status", "--json", "{not json"]) == 1


# ------------------------------------------------------------------ client (Contabo)
@pytest.fixture(autouse=True)
def _known_session(monkeypatch):
    """The client names its session in X-Run-Session; tests run outside any org session."""
    from tools import ask_run
    monkeypatch.setattr(ask_run, "resolve_requester", lambda *a, **k: {"session": "cto-test0001", "role": "cto"})


def test_client_posts_to_the_hub_without_a_lane(monkeypatch):
    from tools import ask_run
    calls = []

    def fake_call(method, path, *, body=None, query=None, timeout=None, **kw):
        calls.append((method, path, body, timeout, kw.get("headers")))
        return {"ok": True, "verb": body["verb"], "result": {"text": "call 0812345678 " + _fake("ghp_", 36)}}

    monkeypatch.setattr(ask_run, "_call", fake_call)
    out = mac_read.mac_read("file.read", {"path": "/Users/gob/MoonieXHQ/Agents/Core/README.md", "lane": "cto"})
    method, path, body, timeout, seen_headers = calls[0]
    assert (method, path) == ("POST", "/api/run/mac-read") and timeout == mac_read.HUB_TIMEOUT_S
    assert seen_headers == {"X-Run-Session": "cto-test0001"}
    assert body == {"verb": "file.read", "args": {"path": "/Users/gob/MoonieXHQ/Agents/Core/README.md"}}   # lane is dropped
    assert out["ok"] and "0812345678" not in json.dumps(out) and "ghp_" not in json.dumps(out)


def test_client_turns_refusals_into_answers(monkeypatch):
    from tools import ask_run

    def refuse(*a, **k):
        raise ask_run.Refused("this process is a worker")

    monkeypatch.setattr(ask_run, "_call", refuse)
    assert mac_read.mac_read("status") == {"ok": False, "error": "this process is a worker"}

    def hub_down(*a, **k):
        raise ask_run.HubError("hub unreachable", status=503, transient=True)

    monkeypatch.setattr(ask_run, "_call", hub_down)
    out = mac_read.mac_read("status")
    assert out["ok"] is False and out["status"] == 503 and out["transient"] is True

    monkeypatch.setattr(ask_run, "_call", lambda *a, **k: ["not", "a", "result"])
    assert mac_read.mac_read("status")["ok"] is False
    assert mac_read.mac_read("rm -rf")["ok"] is False


# ------------------------------------------------------------------ the registry (CTO MCP server)
def test_mac_read_is_a_registered_org_tool_but_not_a_ph_tool():
    from lib import org_tools_registry as reg
    assert "mac_read" in reg.BY_NAME
    assert "mac_read" not in reg.PH_TOOLS and "mac_read" in reg.PH_WITHHELD_TOOLS
    assert "mac_read" in reg.served_names("cto") and "mac_read" not in reg.served_names("project_head")
    assert [p.name for p in reg.BY_NAME["mac_read"].params] == ["verb", "args"]


# ------------------------------------------------------------------ the COO MCP server
def test_coo_server_serves_mac_read_and_calls_the_client(monkeypatch):
    from runners import coo_mcp_server
    from tools import ask_run
    assert "mac_read" in coo_mcp_server.TOOL_NAMES
    seen = []

    def fake_call(method, path, *, body=None, query=None, timeout=None, **kw):
        seen.append((method, path, body))
        return {"ok": True, "verb": body["verb"], "result": {"uptime_s": 5}}

    monkeypatch.setattr(ask_run, "_call", fake_call)
    out = coo_mcp_server.mac_read("status", {"lane": "cto"})                 # a lane the caller names is dropped
    assert out == {"ok": True, "verb": "status", "result": {"uptime_s": 5}}
    assert seen == [("POST", "/api/run/mac-read", {"verb": "status", "args": {}})]
    assert coo_mcp_server.mac_read("nope")["ok"] is False


def test_importing_the_coo_server_does_not_load_mac_read():
    """cxo_mcp_config reads TOOL_NAMES under the system python3: the heavy import stays lazy."""
    import subprocess
    code = ("import sys; sys.path.insert(0, '.'); import runners.coo_mcp_server as m; "
            "print('tools.mac_read' in sys.modules, 'mac_read' in m.TOOL_NAMES)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(Path(__file__).resolve().parent.parent))
    assert r.returncode == 0, r.stderr[-300:]
    assert r.stdout.strip() == "False True"
