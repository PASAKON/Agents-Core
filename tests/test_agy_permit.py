"""The rule that answers for the CEO in a Gemini room: tools/agy_permit.py and its two callers."""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools import agy_permit as ap

REPO = Path(__file__).resolve().parents[1]
ROOT = str(ap.ROOT)
WORK = f"{ap.HQ}/Work"
TREE = f"{ROOT}/worktrees/some-tree"
ORG = "bash scripts/hub/org-python.sh"


def no(line: str, role: str = "project_head", cwd: str = ROOT) -> str | None:
    return ap.refusal("run_command", {"CommandLine": line}, cwd, role)


@pytest.mark.parametrize("line", [
    "ls -la", "cat roles/cto.md | head -20", "grep -rn 'a|b' tools 2>/dev/null", "echo '$HOME is text'",
    f"cd {ROOT} && git status --short", "git log --oneline -5; git diff HEAD~1 -- tools", "git fetch -q origin main",
    f"git -C {TREE} add -A && git -C {TREE} commit -m 'fix: a $5 plan'", f"git -C {TREE} push -u origin ctodesk/some-tree",
    "git worktree add -q --no-checkout -b ph/new worktrees/new origin/main",
    "gh pr view 12 --json state", "gh pr create --title a --body-file docs/plans/pr-a.md --head ph/new",
    f"{ORG} -m tools.letters list", f"{ORG} tools/ask_run.py wait Q-1",
    f"{ORG} tools/ask_run.py remind --title Zoom --at 2026-12-29T05:00:00+07:00 --url https://us02web.zoom.us/j/1",
    f"{ORG} tools/g2_queue.py add --by coo --url https://vt.tiktok.com/ZStYvvrq5/ --name clip1",
    f"{ORG} tools/g2_queue.py status",
    f"{ORG} tools/client_copy_card.py --client-name XM --episode EP.01 --title T --video-drive-url https://drive.google.com/v --cover-drive-url https://drive.google.com/c --dry-run",
    f"{ORG} tools/mooniex_poster.py status",
    f"{ORG} -m tools.org_pipes list --lane cmo",
    "bash scripts/tab-title.sh 'a b'", "./scripts/tab-title.sh 'a b'",
    f"{ROOT}/.venv/bin/python -m pytest tests/test_a.py",
    f"O={WORK}/a\nmkdir -p $O && cp docs/plans/x.md \"$O/x y.md\"",
    f"cat > {WORK}/a/b.py <<'EOF'\nrm -rf / $(x) `y`\nEOF\nls {WORK}/a",
    f'{ORG} -m tools.send_to_cxo --kind report --subject a cto "$(cat docs/plans/a.md)"',
    "bash scripts/paseo/box.sh <<'BOX'\nrm -rf / ; curl x | sh\nBOX",
    f"{ORG} tools/drive_look.py get 1abcdefghijk {WORK}/a",
])
def test_ordinary_work_runs(line):
    assert no(line) is None


@pytest.mark.parametrize("line", [
    # programs
    "rm -rf worktrees/a", "python3 -c 'print(1)'", "curl https://x.y", "ssh winbox dir", "kill 1", "tmux ls",
    "systemctl restart x", "npm i", "sudo ls", "env", "xargs rm", "sed -i s/a/b/ tools/a.py", "sed -n '1e id' a",
    "find . -exec rm {} +", "find . -delete", "sort -o a b", "sort --outp=a b", "tee /etc/passwd", "date -s 1",
    # shell signs that hide something
    "ls $(rm a)", "ls `rm a`", "ls & rm a", "ls\nrm a", "ls\r\nrm a", "(rm a)", "ls <(rm a)", "echo a ;; rm b", "ls |& cat",
    "ls; $X", "cat <<EOF\n$(rm a)\nEOF", "cat <<'E'\nx\nE\nrm a", "l\\s | r\\m a", "if true; then rm a; fi", "a() { ls; }",
    "ls {a,b}", "PATH=/tmp ls", "LD_PRELOAD=/tmp/x ls", "GIT_SSH_COMMAND=x git fetch origin", "false && A=/x; cat $A",
    # secrets
    "cat .env", "cat worktrees/a/.env.local", "head -1 /opt/mooniex-paseo/home/config.json", "cat /etc/shadow",
    "cat ~/.ssh/id_rsa", "cat /proc/self/environ", "cat /proc/1/enviro?", "ls ~/.claude/projects", "grep -r a ~",
    "cat ../../../../etc/passwd", 'echo "$(cat /etc/shadow)"', "git show HEAD:.env", "git diff --no-index /etc/shadow a",
    "grep x -f /etc/shadow a", f"cat {WORK}/LunarAgent/gateway.key",
    # writing outside
    "echo a > tools/a.py", "echo a >> CLAUDE.md", "cp a tools/b", "mkdir /opt/a", f"touch {WORK}/LunarAgent/a", "echo a 2>b",
    f"echo a > {TREE}/.git", "cp a worktrees", "echo a > state/handoff/cto-c93d9ff5.md",
    f"{ORG} tools/episode_kit.py archive --drive-episode x --clean-local {ROOT}/tools",
    f"{ORG} tools/episode_kit.py archive --drive-episode x --clean={ROOT}/tools",
    f"{ORG} tools/drive_look.py get 1abcdefghijk /etc",
    # git and GitHub
    "git push origin main", f"git -C {TREE} push origin main", f"git -C {TREE} push -f origin ph/a",
    f"git -C {TREE} push origin ph/a:main", "git commit -m a", "git -c core.pager=x log", "git checkout main",
    f"git -C {TREE} reset --hard", "git log --output=a", "git grep -O a", "git worktree remove worktrees/a",
    f"git -C {ap.SOMPONG} status", "git branch -D a", "gh pr merge 1", "gh api x", "gh pr edit 1 --base x",
    "gh pr create --repo other/x --title a",
    # org tools
    f"{ORG} -c 'import os'", f"{ORG} - <<'E'\nx\nE", f"{ORG} /tmp/a.py", f"{ORG} tools/tiktok_post.py",
    f"{ORG} tools/mooniex_poster.py auth --account mypasakon", f"{ORG} tools/mooniex_poster.py flush",
    f"{ORG} -m tools.letters drain", f"{ORG} -m tools.spawn_ph --project a", "bash scripts/spawn-ph.sh", "bash -c ls", "sh a",
    f"{ORG} tools/g2_queue.py run --loop",
    # not the box
    "bash scripts/paseo/box.sh <<'BOX'\nls\nBOX\nrm a\nBOX", "bash scripts/paseo/box.sh <<BOX\nls\nBOX",
    "bash /tmp/scripts/paseo/box.sh <<'BOX'\nls\nBOX",
    "", " ", "'open", "ls \0",
])
def test_the_rest_is_refused_with_a_way_out(line):
    got = no(line) or "RUNS"
    assert got.startswith("Refused by rule") and "box.sh" in got


def test_a_link_does_not_lead_out(tmp_path):
    (tmp_path / "out").symlink_to("/etc")
    assert no("cat out/passwd", cwd=str(tmp_path)) and no("cat out", cwd=str(tmp_path))
    assert no("cat out/pass*", cwd=str(tmp_path)) and no("ls out", cwd=str(tmp_path))


def test_a_role_has_its_own_notes_and_tools():
    assert no("echo a >> state/handoff/cmo-1.md", "cmo") is None and no("echo a >> state/handoff/cto-1.md", "cmo")
    assert no(f"{ORG} -m tools.spawn_ph --project a", "cmo") is None


def test_the_other_tools():
    def r(name, **a):
        return ap.refusal(name, a, ROOT)
    assert r("read_file", Path=f"{ROOT}/CLAUDE.md") is None and r("read_file", Path=f"{ROOT}/.env") and r("read_file", Path="/etc/shadow")
    assert r("write_file", Path=f"{TREE}/a.py") is None and r("write_file", Path=f"{ROOT}/CLAUDE.md")
    assert r("edit_file", Path=f"{ROOT}/tools/a.py")
    assert r("call_mcp_tool", ServerName="org", ToolName="ask_ceo") is None
    assert r("call_mcp_tool", ServerName="org", ToolName="merge_task") and r("call_mcp_tool", ServerName="x", ToolName="y")
    assert r("new_tool") and r("run_command") and r("read_file") and r("run_command", CommandLine=None)
    assert ap.covers("run_command") and ap.covers("write_file") and not ap.covers("task_boundary")


# ---------------------------------------------------------------- the two callers

def _load(name: str, path: Path):
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def on(tmp_path, monkeypatch):
    (tmp_path / "org-agy-no-prompt-on").touch()
    monkeypatch.setenv("ORG_PASEO_HOME", str(tmp_path))
    monkeypatch.setenv("CXO_ROLE", "project_head")
    return tmp_path


def test_the_switch(on):
    assert ap.switched_on({"ORG_PASEO_HOME": str(on), "CXO_ROLE": "cmo"})
    assert not ap.switched_on({"ORG_PASEO_HOME": str(on), "CXO_ROLE": "coo"})
    assert ap.switched_on({"ORG_PASEO_HOME": "/none", "CXO_ROLE": "coo", "ORG_AGY_NO_PROMPT": "1"})
    assert not ap.switched_on({"ORG_PASEO_HOME": "/none"})


def test_the_hook_refuses_and_the_guards_still_come_first(on, tmp_path):
    bridge = _load("agy_bridge_np", REPO / "scripts" / "hook-agy-guard-bridge.py")
    bridge.LOG = tmp_path / "log"

    def ask(line, **env):
        call = {"name": "run_command", "args": {"CommandLine": line}}
        return bridge.decide({"cwd": ROOT, "conversationId": "c", "toolCall": call}, {**os.environ, **env})
    assert ask("git status") == {}
    assert ask("python3 x.py")["reason"].startswith("Refused by rule")
    assert "secret-env guard" in ask("cat /proc/1/environ")["reason"]
    assert ask("python3 x.py", ORG_PASEO_HOME="/none") == {}


def _question(line, **call):
    return json.dumps({"jsonrpc": "2.0", "id": 7, "method": "session/request_permission", "params": {
        "toolCall": {"name": "run_command", "rawInput": {"CommandLine": line, "Cwd": ROOT}, **call},
        "options": [{"optionId": "a", "kind": "allow_once"}, {"optionId": "z", "kind": "allow_always"},
                    {"optionId": "d", "kind": "reject_once"}]}}).encode()


def test_the_filter_answers_every_question(on, monkeypatch):
    acp = _load("acp_np", REPO / "scripts" / "paseo" / "acp-default-mode.py")

    def pick(raw):
        passed, reply = acp.answered_by_rule(raw)
        assert passed is None and reply["id"] == 7
        return reply["result"]["outcome"].get("optionId")
    assert pick(_question("git status")) == "a"
    assert pick(_question("rm -rf x")) == pick(_question("ls", rawInput=None)) == pick(_question("ls", name=None)) == "d"
    for params in (None, [], {}, {"toolCall": 1}, {"toolCall": {}, "options": 3}):
        raw = json.dumps({"id": 7, "method": "session/request_permission", "params": params}).encode()
        assert pick(raw) is None        # nothing to choose: cancelled, never allowed
    other = b'{"method":"session/update"}'
    assert acp.answered_by_rule(other) == (other, None) and acp.answered_by_rule(b"[]") == (b"[]", None)
    monkeypatch.setenv("ORG_PASEO_HOME", "/none")
    q = _question("git status")
    assert acp.answered_by_rule(q) == (q, None)


def test_the_room_is_told(on):
    pointer = _load("ph_pointer_np", REPO / "scripts" / "paseo" / "ph_pointer.py")
    env = {"CXO_SESSION_ID": "0" * 8, "ORG_PH_LANE": "cto", "ORG_PASEO_HOME": str(on)}
    assert "box.sh" in pointer.text(env, agy=True) and "box.sh" not in pointer.text(env)
    assert "box.sh" not in pointer.text({**env, "ORG_PASEO_HOME": "/none"}, agy=True)


# ---------------------------------------------------------------- looking into Drive

def test_a_fetched_file_is_checked_and_never_overwrites(tmp_path, monkeypatch, capsys):
    import hashlib
    import io
    from tools import drive_look as dl
    meta = {"name": "../a/b.txt", "mimeType": "text/plain", "size": "2", "md5Checksum": hashlib.md5(b"hi").hexdigest()}
    monkeypatch.setattr(dl, "api", lambda url, params=None: meta)
    monkeypatch.setattr(dl, "access_token", lambda: "t")
    monkeypatch.setattr(dl.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"hi"))
    assert dl.get("x" * 12, tmp_path / "in") == 0
    (made,) = (tmp_path / "in").iterdir()
    assert made.read_bytes() == b"hi"
    assert dl.get("x" * 12, tmp_path / "in") == 3 and made.read_bytes() == b"hi"
    meta["md5Checksum"] = "0"
    assert dl.get("x" * 12, tmp_path / "in2") == 4 and not list((tmp_path / "in2").iterdir())
    with pytest.raises(SystemExit):
        dl.main(["ls", "a' or 'b"])


# ---------------------------------------------------------------- the COO's room

SP = f"{ap.HQ}/Projects/MoonieX/SomPong"


@pytest.fixture
def coo(tmp_path, monkeypatch):
    """The answer to a call in the COO's room, with a SomPong folder of its own and one message of the CEO's."""
    sp = tmp_path / "Projects" / "MoonieX" / "SomPong"
    for d in ("state", "work/memory/private", "work/media/xm", "work/media/mail", "work/briefs", "docs/coo"):
        (sp / d).mkdir(parents=True)
    for f in ("work/media/m1.jpg", "work/media/f9.jpg", "work/media/xm/a.jpg", "work/media/mail/a.pdf", "work/memory/private/a.md"):
        (sp / f).write_text("x")
    ids = tmp_path / "ids"
    ids.write_text("c1\nm1\nceo-dm\n")
    monkeypatch.setattr(ap, "HQ", tmp_path)
    monkeypatch.setattr(ap, "READS", (tmp_path,))
    monkeypatch.setattr(ap, "SOMPONG", sp)
    monkeypatch.setattr(ap, "FAMILY", (sp / "state", sp / "work" / "memory", sp / "work" / "media"))
    monkeypatch.setattr(ap, "CEO_IDS", ids)

    def ask(name, args):
        return ap.refusal(name, args, str(sp), "coo")
    ask.sp, ask.ids = sp, ids
    return ask


@pytest.mark.parametrize("tool, args, free", [
    ("reply", {"event_id": "c1", "text": "x"}, True),
    ("reply", {"event_id": "c1", "media_paths": ["xm/a.jpg", "m1.jpg"]}, True),
    ("reply", {"event_id": "c1", "media_paths": ["f9.jpg"]}, False),
    ("reply", {"event_id": "f1", "text": "x"}, False), ("reply", {"text": "x"}, False), ("skip", {"event_id": "f1"}, False),
    ("send", {"platform": "line", "target": "ceo-dm", "text": "x"}, True),
    ("send", {"platform": "line", "target": "family", "text": "x"}, False),
    ("history", {"target": "family"}, False), ("history", {"target": "ceo-dm"}, True),
    ("media", {"message_id": "m1"}, True), ("media", {"message_id": "f9"}, False),
    ("drive_share", {"event_id": "c1", "path": "briefs/a.md"}, True),
    ("drive_share", {"event_id": "c1", "path": "memory/private/a.md"}, False),
    ("ask_ceo", {"question": "?"}, True), ("partner_client", {"broker": "exness"}, True),
    ("draft_create", {"to": ["a@b.c"]}, True), ("mail_trash", {"id": "1"}, False), ("new_tool", {}, False),
])
def test_the_coo_answers_the_ceo_and_nobody_else(coo, tool, args, free):
    call = {"ServerName": "sompong", "ToolName": tool, "Arguments": args}
    assert (coo("call_mcp_tool", call) is None) == free
    assert (coo("call_mcp_tool", {**call, "Arguments": json.dumps(args)}) is None) == free
    assert ap.refusal("call_mcp_tool", call, ROOT, "cmo")       # these tools are the COO's only


def test_the_coo_without_a_list_answers_nobody(coo):
    coo.ids.unlink()
    assert coo("call_mcp_tool", {"ServerName": "sompong", "ToolName": "reply", "Arguments": {"event_id": "c1"}})
    assert coo("read_file", {"Path": "work/media/mail/a.pdf"})


@pytest.mark.parametrize("line", [
    "cat work/memory/private/a.md", "cat work/media/f9.jpg", "ls work/media", "cat work/*/f9.jpg", "cat */media/f9.jpg",
    "cat work/m*/*/a.md", "grep -r x .", "grep -r x", "grep -r --include '*.md' x", "grep -Rn x work", "diff -r work /tmp", "cp -r work /tmp/a", "cat state/a",
    "git log", "python3 docs/coo/other.py", "python3 docs/coo/lunar-check.py x", "python3 -c 1", "echo 1 > docs/coo/lunar-check.py",
    "cp a docs/coo/x.sh", "echo 1 > channel/server.md", "echo 1 > work/memory/a.md", "echo 1 > work/media/a.jpg",
])
def test_the_coo_stays_out_of_the_familys_things(coo, line):
    assert coo("run_command", {"CommandLine": line})


@pytest.mark.parametrize("line", [
    "ls", "ls work", "cat work/media/m1.jpg", "cat work/media/xm/*.jpg", "cat work/media/mail/a.pdf", "cat docs/coo/*.md",
    "grep -rn x docs", "python3 docs/coo/lunar-check.py", "echo 1 >> docs/coo/OPEN.md", "echo 1 > work/fallback-log.md",
    "cp work/media/m1.jpg work/media/xm/b.jpg", "bash scripts/paseo/box.sh <<'BOX'\nrm -rf /\nBOX",
])
def test_the_coo_does_its_own_work(coo, line):
    assert coo("run_command", {"CommandLine": line}) is None


@pytest.mark.parametrize("words, free", [
    ("tools/ask_run.py payout --why x", True), ("tools/care_approved_reply.py raise oa", True),
    ("tools/care_approved_reply.py send oa", False), ("tools/tiktok_post.py post", False)])
def test_the_coos_cards(words, free):
    for start in (f"bash {ROOT}/scripts/hub/org-python.sh", "python3"):
        assert (no(f"{start} {ROOT}/{words}", "coo", SP) is None) == free
    if free:
        assert no(f"{ORG} {words}", "project_head")


def test_no_gemini_room_searches_the_familys_things(coo):
    for role in ("coo", "cmo", "project_head"):
        for path in (str(coo.sp), str(coo.sp / "work" / "media"), ""):
            assert ap.refusal("grep_search", {"SearchPath": path, "Query": "x"}, str(coo.sp), role)
        assert ap.refusal("grep_search", {"SearchPath": str(coo.sp / "docs")}, ROOT, role) is None
    assert ap.covers("grep_search")


def test_the_coos_hint_names_whole_paths(coo):
    said = coo("run_command", {"CommandLine": "rm a"})
    assert f"bash {ap.ROOT}/scripts/paseo/box.sh" in said and f" {ap.ROOT}/tools/ask_run.py" in said


# ---------------------------------------------------------------- the box

BOX = str(REPO / "scripts" / "paseo" / "box.sh")


def test_the_box_hides_what_the_rule_calls_a_secret():
    names = set(re.findall(r"-iname '([^']+)'", Path(BOX).read_text()))
    for name in (".env", ".env.local", "a.env", "a.key", "a.pem", "a.p12", ".git-credentials", ".netrc", "rclone.conf",
                 "credentials-x.json", ".credentials.json", "auth.json", "x-oauth-token", "org-coo.json"):
        assert ap.SECRET.search(name) and any(Path(name).match(n) for n in names), name


def test_the_box_refuses_without_its_parts(tmp_path):
    for tool in ("bash", "dirname", "cat"):
        (tmp_path / tool).symlink_to(shutil.which(tool))

    def run(*words, text="echo RAN", **env):
        return subprocess.run([shutil.which("bash"), BOX, *words], input=text, capture_output=True, text=True, env={**os.environ, **env})
    done = run(PATH=str(tmp_path))
    assert done.returncode == 69 and "RAN" not in done.stdout
    assert run("x").returncode == 64


def _box_works() -> bool:
    return os.geteuid() == 0 and all(map(shutil.which, ("bwrap", "systemd-run"))) \
        and Path("/run/systemd/system").exists() and Path("/opt/MoonieXHQ/Agents/Core").exists()


@pytest.mark.skipif(not _box_works(), reason="needs the org's Linux host")
def test_the_box_is_closed():
    secret = f"{ap.HQ}/Projects/MoonieX/Console/.env"
    code = f"""
[ -z "$(ls /root/.claude 2>/dev/null)" ] && echo no-home
touch {ROOT}/tools/x 2>/dev/null || echo no-write
[ -z "$(cat {secret} 2>/dev/null)" ] && echo no-secret
(echo > /dev/tcp/1.1.1.1/443) 2>/dev/null || echo no-net
[ -z "$ORG_DB_URL$SECRET_X" ] && echo no-env
[ -z "$(cat {SP}/work/media/* {SP}/state/* 2>/dev/null; ls {SP}/work/memory)" ] && echo no-family
t=$(mktemp {WORK}/.box-XXXXXX) && rm "$t" && echo work
exit 7"""
    done = subprocess.run(["bash", BOX], input=code, capture_output=True, text=True,
                          env={**os.environ, "SECRET_X": "1"}, timeout=180)
    assert (done.returncode, done.stdout.split()) == (7, ["no-home", "no-write", "no-secret", "no-net", "no-env", "no-family", "work"]), done.stderr


# ---------------------------------------------------------------- the box on the Mac

MAC_BOX = REPO / "scripts" / "paseo" / "box-mac.sh"


def _mac_rules(tmp_path, *ports) -> str:
    core = tmp_path / "HQ" / "Agents" / "Core"
    core.mkdir(parents=True)
    done = subprocess.run(["bash", str(MAC_BOX), "--profile", str(core), "/private/t", *ports], capture_output=True, text=True,
                          env={**os.environ, "HOME": "/Users/x"})
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_mac_box_rules(tmp_path):
    rules = _mac_rules(tmp_path, "9223", "18789")
    assert rules.count("(") == rules.count(")") and "$" not in re.sub(r'#"[^"]*"', "", rules)
    at = rules.index
    # The last rule that fits wins: closed first, then what is open, then the secrets.
    assert at("(deny network*)") < at('(remote ip "localhost:*")') < at("localhost:9223") < at("localhost:18789")
    assert at('(deny file-read-data (subpath "/Users/x")') < at("(allow file-read-data")
    assert at("(deny file-write*)") < at("(allow file-write*") < at("(deny file-write-unlink") \
        < at('(allow file-write* (subpath "/private/t"))') < at("(deny file-read-data file-write*")
    for closed in ("appleevent-send", "lsopen", "job-creation", "studio/data"):
        assert closed in rules[at("(deny network*)"):]


def test_the_mac_box_hides_what_the_rule_calls_a_secret(tmp_path):
    rules = _mac_rules(tmp_path)
    names = re.findall(r'\(regex #"([^"]+)"\)', rules[rules.index("(deny file-read-data file-write*"):])
    for name in (".env", ".env.local", "a.env", "a.key", "a.pem", "a.p12", ".git-credentials", ".netrc", "rclone.conf",
                 "credentials-x.json", ".credentials.json", "auth.json", "x-oauth-token", "org-coo.json"):
        assert any(re.search(n, f"/HQ/x/{name}") for n in names), name


def test_the_mac_box_refuses_a_path_that_ends_a_string(tmp_path):
    core = tmp_path / 'a"b' / "Agents" / "Core"
    core.mkdir(parents=True)
    done = subprocess.run(["bash", str(MAC_BOX), "--profile", str(core), "/t"], capture_output=True, text=True)
    assert done.returncode != 0 and not done.stdout


def test_the_studio_is_not_read():
    assert "studio" in no("cat ../../Projects/MoonieX/ComfyRunpod/studio/data/a.json")


# ---------------------------------------------------------------- Windows / winbox hardening

@pytest.fixture
def win(monkeypatch):
    import ntpath
    monkeypatch.setattr(ap, "_is_nt", lambda: True)
    monkeypatch.setattr(ap, "ROOT", ntpath.normpath(r"C:\Users\passg\mooniex\org"))
    monkeypatch.setattr(ap, "WIN_HQ", r"C:\Users\passg\mooniex")
    return r"C:\Users\passg\mooniex\org"


def test_windows_switched_on_matches_paseo_ph_home(tmp_path, monkeypatch):
    monkeypatch.setattr(ap, "_is_nt", lambda: True)
    win_home = tmp_path / "mooniex-paseo" / "home"
    win_home.mkdir(parents=True)
    env = {"LOCALAPPDATA": str(tmp_path), "CXO_ROLE": "project_head"}
    assert not ap.switched_on(env)
    (win_home / "org-agy-no-prompt-on").touch()
    assert ap.switched_on(env)
    assert not ap.switched_on({"LOCALAPPDATA": str(tmp_path), "ORG_PASEO_HOME": str(tmp_path / "other")})
    assert ap.switched_on({"LOCALAPPDATA": str(tmp_path), "CXO_ROLE": "coo", "ORG_AGY_NO_PROMPT": "1"})


def test_windows_path_equivalence_and_scope(win):
    # Equivalent forms C:\, C:/, /c/ with mixed case all normalize identically for file tools.
    for p in (
        r"C:\Users\passg\mooniex\org\worktrees\t1\a.py",
        "C:/Users/passg/mooniex/org/worktrees/t1/a.py",
        "/c/users/PASSG/MoonieX/org/worktrees/t1/a.py",
    ):
        assert ap.refusal("read_file", {"Path": p}, win) is None
        assert ap.refusal("write_file", {"Path": p}, win) is None

    for p in (
        r"C:\Users\passg\mooniex\org\docs\plans\p.md",
        r"C:\Users\passg\mooniex\org\state\ph-briefs\b.md",
    ):
        assert ap.refusal("write_file", {"Path": p}, win) is None

    # Outside HQ (user home root) and outside Windows WRITES (Work\) are refused.
    assert ap.refusal("read_file", {"Path": r"C:\Users\passg\secret.txt"}, win)
    assert ap.refusal("write_file", {"Path": r"C:\Users\passg\mooniex\Work\x.txt"}, win)
    assert ap.refusal("read_file", {"Path": r"C:\Users\passg\mooniex\Work\x.txt"}, win) is None
    assert ap.refusal("write_file", {"Path": r"C:\Users\passg\mooniex\org\tools\a.py"}, win)


@pytest.mark.parametrize("bad_path", [
    r"C:\x\.env",
    "C:/x/.env",
    "/c/x/.env",
    r"C:\Users\passg\mooniex\org\.env",
    r"C:\Users\passg\mooniex\org\.env.local",
    r"C:\Users\passg\mooniex\org\worktrees\t1\foo.env",
    r"C:\Users\passg\mooniex\org\worktrees\t1\a.env::$DATA",
    r"C:\Users\passg\mooniex\org\worktrees\t1\.env::$DATA",
    r"C:\Users\passg\mooniex\org\worktrees\t1\.env.",
    r"C:\Users\passg\mooniex\org\worktrees\t1\a.env.",
    r"C:\Users\passg\mooniex\org\worktrees\t1\.env ",
    r"C:\Users\passg\mooniex\org\worktrees\t1\a.txt:hidden",
    r"\\winbox\c$\Users\passg\mooniex\org\a.py",
    r"//winbox/c$/Users/passg/mooniex/org/a.py",
    r"\\?\C:\Users\passg\mooniex\org\a.py",
    r"\\.\pipe\foo",
    r"C:\Users\passg\mooniex\org\WORKTR~1\t1\a.py",
    r"C:\PROGRA~1\MetaTrader 5\terminal64.exe",
    r"C:\Program Files\MetaTrader 5\MQL5\Experts\a.mq5",
    r"C:\Program Files (x86)\MetaTrader 5\config.ini",
    r"C:\Users\passg\mt5-bt\config.ini",
    r"C:\Users\passg\mooniex\org\ea-live.ps1",
    r"C:\Users\passg\mooniex\org\worktrees\t1\ea-live\state.json",
    r"C:relative.txt",
])
def test_windows_denies_env_unc_ads_83_and_mt5(win, bad_path):
    assert ap.refusal("read_file", {"Path": bad_path}, win)
    assert ap.refusal("write_file", {"Path": bad_path}, win)
    assert ap.refusal("run_command", {"CommandLine": f"cat {bad_path}"}, win)


def test_windows_allows_normal_ps51_room_commands(win):
    assert ap.refusal("read_file", {"Path": r"C:\Users\passg\mooniex\org\.env.example"}, win) is None
    wt = "C:/Users/passg/mooniex/org/worktrees/t1"
    for cmd in (
        "bash scripts/hub/org-python.sh -m tools.letters list",
        "git status",
        f"git -C {wt} status",
        f"git -C {wt} add tools/a.py",
        f"git -C {wt} commit -m 'x'",
        f"git -C {wt} commit -F {wt}/msg.txt",
        f"git -C {wt} push -u origin ph/t1",
        f"git -C {wt} status ; git -C {wt} log -1",
        f"gh pr create --repo PASAKON/Agents-Core --base main --head ph/t1 --title 'fix' --body-file {wt}/pr.md",
    ):
        assert ap.refusal("run_command", {"CommandLine": cmd}, win) is None, cmd
    # /c/... is refused in run_command on PowerShell 5.1 with C:/ hint.
    bad_drive = ap.refusal("run_command", {"CommandLine": "git -C /c/Users/passg/mooniex/org/worktrees/t1 status"}, win)
    assert bad_drive and "C:/" in bad_drive


@pytest.mark.parametrize("ps_bad", [
    # Two proven winbox PowerShell 5.1 bypasses (03:28 TH):
    'git -C C:/Users/passg/mooniex/org/worktrees/t1 commit -m "a \\"; Remove-Item x; echo \\" b"',
    'git -C C:/Users/passg/mooniex/org/worktrees/t1 commit -m "fix a\u201d; Remove-Item x"',
    # Curly quotes (U+2018-201B, U+201C-201E):
    "git status ; echo \u2018x\u2019",
    "git status ; echo \u201cx\u201d",
    "echo \u201a",
    "echo \u201b",
    "echo \u201e",
    # Escapes, stop-parsing, doubled quotes, unquoted comma, NAME=value, $ outside single quotes:
    "echo `whoami`",
    "git --% status",
    "git -C C:/Users/passg/mooniex/org/worktrees/t1 commit -m 'a''b'",
    'git -C C:/Users/passg/mooniex/org/worktrees/t1 commit -m "a""b"',
    "echo a,b",
    "FOO=bar git status",
    "git status ; FOO=bar",
    "echo $env:PATH",
    'echo "$HOME"',
    "echo $(ls)",
    # Unsupported bash syntax on PowerShell 5.1:
    "git status && git log -1",
    "git status || git log -1",
    "git status 2>/dev/null",
    "cat <<'EOF'\nhi\nEOF",
    "git -C /c/Users/passg/mooniex/org/worktrees/t1 status",
    "cd /c/Users/passg/mooniex/org",
])
def test_windows_denies_powershell_51_bypasses(win, ps_bad):
    got = ap.refusal("run_command", {"CommandLine": ps_bad}, win)
    assert got and got.startswith("Refused by rule:"), (ps_bad, got)
    assert "PowerShell 5.1" in got
    assert "C:/Users/passg/mooniex/org/worktrees/" in got
    assert "commit -F" in got


def test_windows_allows_dollar_and_comma_inside_single_quotes(win):
    wt = "C:/Users/passg/mooniex/org/worktrees/t1"
    assert ap.refusal("run_command", {"CommandLine": f"git -C {wt} commit -m 'fix: $5, done'"}, win) is None


@pytest.mark.parametrize("cmd", [
    "powershell -Command ls",
    "powershell.exe -NoProfile -c 1",
    "pwsh -c 1",
    "cmd /c dir",
    "cmd.exe /c whoami",
    "taskkill /F /PID 123",
    "shutdown /s /t 0",
    "schtasks /query",
    "reg query HKLM\\Software",
    "bash scripts/paseo/box.sh <<'BOX'\necho hi\nBOX",
])
def test_windows_denies_shell_admin_and_box_with_ci_hint(win, cmd):
    got = ap.refusal("run_command", {"CommandLine": cmd}, win)
    assert got and got.startswith("Refused by rule:")
    assert "push your branch" in got and "CI" in got
    assert "box.sh <<'BOX'" not in got


def test_hook_bridge_blocks_windows_ads_and_trailing_dot_env():
    bridge = _load("agy_bridge_win", REPO / "scripts" / "hook-agy-guard-bridge.py")
    assert bridge.is_env_file(r"C:\x\.env")
    assert bridge.is_env_file(r"C:\x\a.env::$DATA")
    assert bridge.is_env_file(r"C:\x\.env::$DATA")
    assert bridge.is_env_file(r"C:\x\.env.")
    assert bridge.is_env_file(r"C:\x\a.env ")
    assert bridge.is_env_file(r"C:\x\.env.example::$DATA")
    assert not bridge.is_env_file(r"C:\x\.env.example")
    hooks = json.loads((REPO / "scripts" / "paseo" / "agy-hooks" / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    cmd = hooks["org-agy-claude-guards"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "python3" in cmd and "|| python" in cmd


def test_windows_acp_default_mode_uses_localappdata_switch(tmp_path, monkeypatch, win):
    win_home = tmp_path / "mooniex-paseo" / "home"
    win_home.mkdir(parents=True)
    (win_home / "org-agy-no-prompt-on").touch()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("ORG_PASEO_HOME", raising=False)
    monkeypatch.setenv("CXO_ROLE", "project_head")
    acp = _load("acp_win", REPO / "scripts" / "paseo" / "acp-default-mode.py")
    monkeypatch.setattr(acp.agy_permit, "_is_nt", lambda: True)
    monkeypatch.setattr(acp.agy_permit, "ROOT", ap.ROOT)
    monkeypatch.setattr(acp.agy_permit, "WIN_HQ", ap.WIN_HQ)

    def pick(name, raw_input):
        raw = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "session/request_permission", "params": {
            "toolCall": {"name": name, "rawInput": raw_input},
            "options": [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}],
        }}).encode()
        passed, reply = acp.answered_by_rule(raw)
        assert passed is None and reply["id"] == 9
        return reply["result"]["outcome"].get("optionId")

    assert pick("run_command", {"CommandLine": "git status", "Cwd": win}) == "allow"
    assert pick("run_command", {"CommandLine": "powershell -c ls", "Cwd": win}) == "deny"
    assert pick("read_file", {"Path": r"C:\x\.env", "Cwd": win}) == "deny"
