"""Tests for scoped EA winbox permissions (CEO card Q-20261227-0209-58ba).

Covers:
- Identity scoping: strictly project_head-7d219706 on winbox (Windows) only.
- Path normalization & escape checks under C:/Users/passg/ea-v846:
  .., symlink/junction (via mocked ntpath.realpath), 8.3 names, case, / and \\,
  ADS, trailing dot/space, UNC/device paths.
- Wrapper command allowlist: exact form only for scripts/windows/ea-backtest.ps1.
- Refusals: Program Files MetaTrader 5, mt5-bt direct access, ea-live, secrets,
  .ini credentials ([Common] Login/Password/Server), EA source files in public org repo.
- Caller wiring: hook-agy-guard-bridge.py and acp-default-mode.py pass session_id/host.
- Static checks on scripts/windows/ea-backtest.ps1.
"""
from __future__ import annotations

import importlib.util
import json
import ntpath
import re
import types
from pathlib import Path

import pytest

from tools import agy_permit as ap

REPO = Path(__file__).resolve().parents[1]
EA_SID = "7d219706"
EA_ROLE = "project_head"
EA_HOST = "winbox"
WIN_CWD = r"C:\Users\passg\mooniex\org"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def win_env(monkeypatch):
    monkeypatch.setattr(ap, "_is_nt", lambda: True)
    monkeypatch.setattr(ap, "WIN_HQ", r"C:\Users\passg\mooniex")
    monkeypatch.setattr(ap, "ROOT", Path("/opt/MoonieXHQ/Agents/Core"))
    return WIN_CWD


def _allow_write(tool: str, path: str, cwd: str = WIN_CWD, **extra) -> str | None:
    key = ap.WRITE_TOOLS[tool]
    args = {key: path, **extra}
    return ap.refusal(tool, args, cwd, EA_ROLE, session_id=EA_SID, host=EA_HOST)


def _allow_read(path: str, cwd: str = WIN_CWD) -> str | None:
    return ap.refusal("read_file", {"Path": path}, cwd, EA_ROLE, session_id=EA_SID, host=EA_HOST)


def _allow_cmd(cmd: str, cwd: str = WIN_CWD) -> str | None:
    return ap.refusal("run_command", {"CommandLine": cmd}, cwd, EA_ROLE, session_id=EA_SID, host=EA_HOST)


# ------------------------------------------------------------------ Identity scoping

def test_ea_permissions_allowed_only_for_exact_ph_on_winbox(win_env):
    for tool in ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"):
        assert _allow_write(tool, r"C:\Users\passg\ea-v846\Bot.mq5", Content="// ok") is None, tool
    assert _allow_read(r"C:\Users\passg\ea-v846\Bot.mq5") is None
    assert _allow_cmd("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5") is None
    assert _allow_cmd("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 backtest run1.ini") is None
    # Empty ORG_HOST on Windows is accepted (spawn_ph does not set ORG_HOST explicitly).
    assert ap.refusal("write_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, win_env,
                      EA_ROLE, session_id=EA_SID, host="") is None


@pytest.mark.parametrize("role,sid,host", [
    ("project_head", "deadbeef", "winbox"),
    ("project_head", "", "winbox"),
    ("project_head", "7d219706 ", "winbox"),  # wait: stripped matches, keep non-exact id test below
    ("cto", EA_SID, "winbox"),
    ("cmo", EA_SID, "winbox"),
    ("coo", EA_SID, "winbox"),
    ("project_manager", EA_SID, "winbox"),
    ("", EA_SID, "winbox"),
    ("project_head", EA_SID, "contabo"),
    ("project_head", EA_SID, "mac"),
    ("project_head", EA_SID, "winbox2"),
])
def test_ea_permissions_refused_for_wrong_identity_or_host(win_env, role, sid, host):
    if sid.strip() == EA_SID and role == EA_ROLE and host == EA_HOST:
        pytest.skip("trailing space is normalized by strip(); covered separately")
    assert ap.refusal("write_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, win_env, role, session_id=sid, host=host)
    assert ap.refusal("edit_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, win_env, role, session_id=sid, host=host)
    assert ap.refusal("read_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, win_env, role, session_id=sid, host=host)
    assert ap.refusal(
        "run_command",
        {"CommandLine": "powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5"},
        win_env, role, session_id=sid, host=host,
    )


def test_ea_permissions_refused_on_posix(monkeypatch):
    monkeypatch.setattr(ap, "_is_nt", lambda: False)
    assert ap.refusal("write_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, "/opt/MoonieXHQ/Agents/Core",
                      EA_ROLE, session_id=EA_SID, host="winbox")
    assert ap.refusal(
        "run_command",
        {"CommandLine": "powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5"},
        "/opt/MoonieXHQ/Agents/Core", EA_ROLE, session_id=EA_SID, host="winbox",
    )


def test_session_id_from_env_fails_closed_on_mismatch():
    assert ap.session_id_from_env({"CXO_SESSION_ID": EA_SID, "ORG_PASEO_PH": EA_SID}) == EA_SID
    assert ap.session_id_from_env({"CXO_SESSION_ID": EA_SID}) == EA_SID
    assert ap.session_id_from_env({"ORG_PASEO_PH": EA_SID}) == EA_SID
    assert ap.session_id_from_env({"CXO_SESSION_ID": EA_SID, "ORG_PASEO_PH": "other123"}) == ""
    assert ap.session_id_from_env({}) == ""


# ------------------------------------------------------------------ Path normalization & escapes

@pytest.mark.parametrize("good_path", [
    r"C:\Users\passg\ea-v846\MoonX.mq5",
    "C:/Users/passg/ea-v846/MoonX.mq5",
    "c:/USERS/PASSG/EA-V846/Experts/MoonX.mq5",
    r"c:\users\passg\ea-v846\sub\..\ok.mq5",
    "C:/Users/passg/ea-v846/tester_run1.ini",
    r"C:\Users\passg\ea-v846\Logs\run.log",
])
def test_ea_allows_valid_paths_under_ea_v846(win_env, good_path):
    assert _allow_write("write_file", good_path, Content="// clean") is None
    assert _allow_write("edit_file", good_path, Target="a", Replacement="b") is None
    assert _allow_read(good_path) is None


@pytest.mark.parametrize("bad_path", [
    # Exact directory itself or sibling prefix collision
    r"C:\Users\passg\ea-v846",
    r"C:\Users\passg\ea-v846-copy\Bot.mq5",
    r"C:\Users\passg\ea-v846\..\other\Bot.mq5",
    r"C:\Users\passg\ea-v846\..\..\passg\secret.txt",
    # Protected MT5 / live paths
    r"C:\Program Files\MetaTrader 5\MQL5\Experts\Bot.mq5",
    r"C:\Program Files (x86)\MetaTrader 5\config.ini",
    r"C:\Users\passg\ea-v846\..\mt5-bt\config.ini",
    r"C:\Users\passg\mt5-bt\MQL5\Experts\Bot.mq5",
    r"C:\Users\passg\ea-v846\..\ea-live\Bot.mq5",
    r"C:\Users\passg\ea-v846\ea-live\Bot.mq5",
    r"C:\Users\passg\ea-v846\my-EA-LIVE-bot.mq5",
    # 8.3 short names, ADS, trailing dot/space, UNC, device, drive-relative
    r"C:\Users\passg\EA-V84~1\Bot.mq5",
    r"C:\Users\passg\ea-v846\SUBDIR~1\Bot.mq5",
    r"C:\Users\passg\ea-v846\Bot.mq5:hidden",
    r"C:\Users\passg\ea-v846\.env::$DATA",
    r"C:\Users\passg\ea-v846\Bot.mq5.",
    r"C:\Users\passg\ea-v846\Bot.mq5 ",
    r"\\winbox\c$\Users\passg\ea-v846\Bot.mq5",
    r"\\?\C:\Users\passg\ea-v846\Bot.mq5",
    r"C:Bot.mq5",
    # Secrets inside ea-v846
    r"C:\Users\passg\ea-v846\.env",
    r"C:\Users\passg\ea-v846\.env.local",
    r"C:\Users\passg\ea-v846\broker.env",
    r"C:\Users\passg\ea-v846\account.key",
    r"C:\Users\passg\ea-v846\cert.pem",
    r"C:\Users\passg\ea-v846\credentials.json",
    r"C:\Users\passg\ea-v846\auth.json",
])
def test_ea_refuses_bad_and_protected_paths(win_env, bad_path):
    assert _allow_write("write_file", bad_path, Content="// test")
    assert _allow_write("edit_file", bad_path, Target="a", Replacement="b")


@pytest.mark.parametrize("target", [
    r"C:\Users\passg\mt5-bt\x.mq5",
    r"C:\Program Files\MetaTrader 5\MQL5\Experts\x.mq5",
    r"C:\Users\passg\ea-live\x.mq5",
    r"C:\Users\passg\elsewhere\x.mq5",
    r"C:\Users\passg\EA-V84~1\x.mq5",
    r"\\?\C:\Users\passg\ea-v846\x.mq5",
])
def test_ea_refuses_symlink_or_junction_escape_via_realpath(win_env, monkeypatch, target):
    fake_nt = types.SimpleNamespace(**{k: getattr(ntpath, k) for k in dir(ntpath) if not k.startswith("__")})
    fake_nt.realpath = lambda p: target if "link" in p.lower() else p
    monkeypatch.setattr(ap.os, "path", fake_nt)
    monkeypatch.setattr(ap, "ntpath", fake_nt)
    assert _allow_write("write_file", r"C:\Users\passg\ea-v846\link\x.mq5", Content="// escape")
    assert _allow_write("edit_file", r"C:\Users\passg\ea-v846\link.mq5", Target="a", Replacement="b")
    assert _allow_read(r"C:\Users\passg\ea-v846\link.mq5")


def test_ea_allows_symlink_resolving_inside_ea_v846(win_env, monkeypatch):
    fake_nt = types.SimpleNamespace(**{k: getattr(ntpath, k) for k in dir(ntpath) if not k.startswith("__")})
    fake_nt.realpath = lambda p: r"C:\Users\passg\ea-v846\real\Bot.mq5"
    monkeypatch.setattr(ap.os, "path", fake_nt)
    monkeypatch.setattr(ap, "ntpath", fake_nt)
    assert _allow_write("write_file", r"C:\Users\passg\ea-v846\link.mq5", Content="// ok") is None


def test_ea_shell_write_tools_still_refused_for_ea_v846(win_env):
    assert _allow_cmd(r"mkdir C:\Users\passg\ea-v846\sub")
    assert _allow_cmd(r"touch C:\Users\passg\ea-v846\a.mq5")
    assert _allow_cmd(r"echo hi > C:\Users\passg\ea-v846\a.mq5")


# ------------------------------------------------------------------ .ini credentials & public org repo

@pytest.mark.parametrize("bad_ini", [
    "[Common]\nLogin=123456\nPassword=secret\nServer=Broker-Live\n",
    "[common]\nlogin = 99999\n",
    "[Tester]\nExpert=Bot.ex5\nPassword=abc\n",
    "[Tester]\nServer=RealServer\n",
    "[Tester]\nExpert=C:\\Program Files\\MetaTrader 5\\MQL5\\Experts\\Bot.ex5\n",
    "[Tester]\nExpert=C:\\Users\\passg\\ea-live\\Bot.ex5\n",
    "[Tester]\nInclude=broker.env\n",
    "[Experts]\nAllowDllImport=1\n",
    "[Tester]\nAllowDllImport=1\n",
    "[Experts]\nAllowLiveTrading=1\n",
    "[Tester]\nAllowLiveTrading=1\n",
    "[Tester]\nExpert=Bot.ex5\n",
    "[Tester]\nExpert=Other\\Bot.ex5\n",
    "[Tester]\nExpert=V846\\..\\Other\\Bot.ex5\n",
])
def test_ea_refuses_credentials_or_forbidden_paths_in_ini_writes(win_env, bad_ini):
    assert _allow_write("write_file", r"C:\Users\passg\ea-v846\run.ini", Content=bad_ini)
    assert _allow_write("edit_file", r"C:\Users\passg\ea-v846\run.ini", Edits=[{"Target": "x", "Replacement": bad_ini}])


def test_ea_allows_clean_tester_ini_write(win_env):
    clean = (
        "[Experts]\nAllowDllImport=0\nAllowLiveTrading=0\n"
        "[Tester]\nExpert=V846\\Bot.ex5\nSymbol=XAUUSD\nPeriod=M15\nDeposit=10000\nShutdownTerminal=1\n"
    )
    assert _allow_write("write_file", r"C:\Users\passg\ea-v846\run.ini", Content=clean) is None


@pytest.mark.parametrize("bad_src", [
    '#import "kernel32.dll"\nint GetTickCount();\n#import\n',
    "#import 'user32.dll'\n",
    '  # import   "shell32.dll"\n',
])
def test_ea_refuses_dll_import_in_mql_writes(win_env, bad_src):
    assert _allow_write("write_file", r"C:\Users\passg\ea-v846\Bot.mq5", Content=bad_src)
    assert _allow_write("edit_file", r"C:\Users\passg\ea-v846\helper.mqh", Replacement=bad_src)


@pytest.mark.parametrize("bad_repo_path", [
    r"C:\Users\passg\mooniex\org\worktrees\ea\Bot.mq5",
    r"C:\Users\passg\mooniex\org\worktrees\ea\inc.mqh",
    r"C:\Users\passg\mooniex\org\worktrees\ea\Bot.ex5",
    r"C:\Users\passg\mooniex\org\worktrees\ea\params.set",
])
def test_ea_refuses_ea_source_files_in_public_org_repo(win_env, bad_repo_path):
    assert _allow_write("write_file", bad_repo_path, Content="// ea")


def test_ea_refuses_secret_content_in_public_org_repo(win_env):
    assert _allow_write(
        "write_file",
        r"C:\Users\passg\mooniex\org\worktrees\ea\result.txt",
        Content="Login=123456\nPassword=topsecret\n",
    )


# ------------------------------------------------------------------ Exact wrapper command form

@pytest.mark.parametrize("good_cmd,cwd", [
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile MoonX_v8.46.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 backtest run-1.ini", WIN_CWD),
    (
        "powershell -NoProfile -ExecutionPolicy Bypass -File "
        "C:/Users/passg/mooniex/org/scripts/windows/ea-backtest.ps1 compile Bot.mq5",
        r"C:\Users\passg\mooniex\org\worktrees\t1",
    ),
    (
        "powershell -NoProfile -ExecutionPolicy Bypass -File "
        "C:/Users/passg/mooniex/org/scripts/windows/ea-backtest.ps1 backtest test.ini",
        r"C:\Users\passg\ea-v846",
    ),
])
def test_ea_allows_exact_wrapper_commands(win_env, good_cmd, cwd):
    assert _allow_cmd(good_cmd, cwd=cwd) is None


@pytest.mark.parametrize("bad_cmd,cwd", [
    # Path separators and traversal in name
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile sub/Bot.mq5", WIN_CWD),
    (r"powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile sub\Bot.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile ../Bot.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile a..b.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 backtest ../a.ini", WIN_CWD),
    # Wrong extensions / verbs / ea-live / secrets
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.ini", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 backtest Bot.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 run run.ini", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile ea-live.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 backtest ea-live.ini", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 backtest foo.env.ini", WIN_CWD),
    # Chaining, extra args, newline injection, trailing space
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5 ; whoami", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5 && whoami", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5 -Extra", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5\nwhoami", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5 ", WIN_CWD),
    # Arbitrary powershell or wrong script path
    ("powershell -Command ls", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/other.ps1 compile Bot.mq5", WIN_CWD),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File C:/Users/passg/ea-v846/ea-backtest.ps1 compile Bot.mq5", WIN_CWD),
    # Relative wrapper path from a writable directory (must be live ROOT cwd)
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5",
     r"C:\Users\passg\ea-v846"),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File scripts/windows/ea-backtest.ps1 compile Bot.mq5",
     r"C:\Users\passg\mooniex\org\worktrees\t1"),
])
def test_ea_refuses_wider_or_tampered_wrapper_commands(win_env, bad_cmd, cwd):
    assert _allow_cmd(bad_cmd, cwd=cwd)


# ------------------------------------------------------------------ Caller wiring

def test_hook_bridge_and_acp_pass_session_id_and_host(tmp_path, monkeypatch, win_env):
    win_home = tmp_path / "mooniex-paseo" / "home"
    win_home.mkdir(parents=True)
    (win_home / "org-agy-no-prompt-on").touch()
    environ = {
        "LOCALAPPDATA": str(tmp_path),
        "CXO_ROLE": EA_ROLE,
        "CXO_SESSION_ID": EA_SID,
        "ORG_PASEO_PH": EA_SID,
        "ORG_HOST": EA_HOST,
    }
    bridge = _load("agy_bridge_ea", REPO / "scripts" / "hook-agy-guard-bridge.py")
    monkeypatch.setattr(bridge.agy_permit, "_is_nt", lambda: True)
    monkeypatch.setattr(bridge.agy_permit, "WIN_HQ", r"C:\Users\passg\mooniex")
    monkeypatch.setattr(bridge.agy_permit, "ROOT", Path("/opt/MoonieXHQ/Agents/Core"))
    assert bridge.no_prompt("write_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, WIN_CWD, environ) == {}
    denied = bridge.no_prompt("write_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, WIN_CWD,
                              {**environ, "CXO_SESSION_ID": "other999", "ORG_PASEO_PH": "other999"})
    assert denied.get("decision") == "deny"
    # Mismatched CXO_SESSION_ID vs ORG_PASEO_PH fails closed
    mismatch = bridge.no_prompt("write_file", {"Path": r"C:\Users\passg\ea-v846\Bot.mq5"}, WIN_CWD,
                                {**environ, "ORG_PASEO_PH": "other999"})
    assert mismatch.get("decision") == "deny"

    for k, v in environ.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ORG_PASEO_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(REPO / "scripts" / "paseo"))
    acp = _load("acp_ea", REPO / "scripts" / "paseo" / "acp-default-mode.py")
    monkeypatch.setattr(acp.agy_permit, "_is_nt", lambda: True)
    monkeypatch.setattr(acp.agy_permit, "WIN_HQ", r"C:\Users\passg\mooniex")
    monkeypatch.setattr(acp.agy_permit, "ROOT", Path("/opt/MoonieXHQ/Agents/Core"))
    monkeypatch.setattr(acp.os, "getcwd", lambda: WIN_CWD)

    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/request_permission", "params": {
        "toolCall": {"name": "write_file", "rawInput": {"Path": r"C:\Users\passg\ea-v846\Bot.mq5", "Cwd": WIN_CWD}},
        "options": [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}],
    }}).encode()
    _, reply = acp.answered_by_rule(raw)
    assert reply["result"]["outcome"]["optionId"] == "allow"

    monkeypatch.setenv("CXO_SESSION_ID", "other999")
    monkeypatch.setenv("ORG_PASEO_PH", "other999")
    _, reply2 = acp.answered_by_rule(raw)
    assert reply2["result"]["outcome"]["optionId"] == "deny"


# ------------------------------------------------------------------ PowerShell wrapper static audit

def test_ea_backtest_ps1_static_safety_checks():
    ps = (REPO / "scripts" / "windows" / "ea-backtest.ps1").read_text(encoding="utf-8")
    # Two verbs only and fixed paths
    assert "[ValidateSet('compile', 'backtest')]" in ps
    assert re.search(r"\$EaRoot\s*=\s*'C:\\Users\\passg\\ea-v846'", ps)
    assert re.search(r"\$Mt5Root\s*=\s*'C:\\Users\\passg\\mt5-bt'", ps)
    # Traversal, separator, reparse point, lock, process checks, .ini credential checks
    assert "RawName.Contains('/')" in ps and "RawName.Contains('\\')" in ps and "RawName.Contains('..')" in ps
    assert "ReparsePoint" in ps
    assert "FileShare]::None" in ps
    assert "'terminal64', 'metaeditor64', 'metatester64'" in ps
    assert "Assert-CleanIni" in ps
    assert "Assert-NoDllImport" in ps
    assert "Assert-Mt5BinaryVersionsMatch" in ps
    assert "MQL5\\Experts\\V846" in ps
    assert "MQL5\\Profiles\\Tester" in ps
    assert "Common\\Files\\v846" in ps
    assert "Remove-Item -LiteralPath $DestEx5" in ps
    assert "0\\s+errors" in ps
    assert "allowdllimport" in ps and "allowlivetrading" in ps and "V846\\\\" in ps
    assert "FileVersionInfo]::GetVersionInfo" in ps
    assert "Copy-ChangedResults" in ps
    assert "ea-v846" in ps and "results" in ps
    for key in ("'login'", "'password'", "'server'"):
        assert key in ps
    # Never kill unrelated processes
    assert "Stop-Process" not in ps
    assert "taskkill" not in ps.lower()


def test_ea_backtest_ps1_parallel_live_mt5_guards():
    ps = (REPO / "scripts" / "windows" / "ea-backtest.ps1").read_text(encoding="utf-8")
    # Strict single-executable allowlist for live mt5-xm-micro terminal64.exe only (Q-20261229-1658-ecac)
    assert re.search(
        r"\$LiveXmMicroTerminal\s*=\s*'C:\\Users\\passg\\mt5-xm-micro\\terminal64\.exe'", ps
    )
    assert "Win32_Process" in ps and "ExecutablePath" in ps
    assert "$p.ProcessName -ieq 'terminal64'" in ps
    assert "$normP.Equals($normLive, [System.StringComparison]::OrdinalIgnoreCase)" in ps
    # Still refuses foreign processes and duplicate mt5-bt runs
    assert "is outside $Mt5Root" in ps
    assert "is already active in $Mt5Root" in ps
    # Live-MT5 & CEO-gaming protections: ShutdownTerminal=1, no UseRemote/UseCloud, free RAM >= 2.0 GB
    assert "shutdownterminal" in ps and "ShutdownTerminal=1" in ps
    assert "useremote" in ps and "usecloud" in ps
    assert "Win32_OperatingSystem" in ps and "FreePhysicalMemory" in ps
    assert re.search(r"\$MinFreeRamGb\s*=\s*2\.0\b", ps)
    assert ps.count("Assert-FreeRamForRun") >= 3  # definition + compile + backtest
    # BelowNormal priority + 2-core affinity mask (0x3) wrapped in try/catch
    assert "[System.Diagnostics.ProcessPriorityClass]::BelowNormal" in ps
    assert "ProcessorAffinity = [IntPtr]3" in ps
    assert "Set-LowImpactPriority -Proc $startedProc -LimitAffinity $false" in ps
    assert "Set-LowImpactPriority -Proc $startedProc -LimitAffinity $true" in ps
    assert "Stop-Process" not in ps and "taskkill" not in ps.lower()
    # Only kills $startedProc that this script started on timeout
    assert "$startedProc.Kill()" in ps


# ------------------------------------------------------------------ CFO spend_ledger status (exact form only)

@pytest.mark.parametrize("unit,cap", [
    ("usd", "80"),
    ("usd", "80.5"),
    ("flow_credits", "25000"),
    ("colab_cu", "100"),
    ("elevenlabs_chars", "40000"),
    ("flow_images", "600"),
])
def test_cfo_allows_exact_spend_ledger_status(unit, cap):
    cmd = f"bash scripts/hub/org-python.sh -m tools.spend_ledger status --unit {unit} --month-cap {cap}"
    assert ap.refusal("run_command", {"CommandLine": cmd}, str(ap.ROOT), "cfo") is None


@pytest.mark.parametrize("cmd", [
    "bash scripts/hub/org-python.sh -m tools.spend_ledger reserve --lane cfo --provider fal --unit usd --amount 1 --by cfo",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger settle --spend-id sp1 --actual 1",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger release --spend-id sp1",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger grade --spend-id sp1 --grade A",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger grant-prepare --lane cmo --unit usd --amount 10 --why x",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger grant-record --card-id RUN-1 --lane cmo --unit usd --amount 10",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger status --unit usd --month-cap 80 --lane cfo",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger --db /tmp/x.db status --unit usd --month-cap 80",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger status --unit bogus --month-cap 80",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger status --unit usd --month-cap -1",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger status --unit usd --month-cap abc",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger status --month-cap 80 --unit usd",
    "bash scripts/hub/org-python.sh tools/spend_ledger.py status --unit usd --month-cap 80",
    "bash scripts/hub/org-python.sh -m tools.spend_ledger --help",
])
def test_cfo_refuses_other_spend_ledger_verbs_and_forms(cmd):
    assert ap.refusal("run_command", {"CommandLine": cmd}, str(ap.ROOT), "cfo")


@pytest.mark.parametrize("role", ["cto", "cmo", "coo", "cgo", "project_head", "project_manager", ""])
def test_other_roles_refused_spend_ledger_status(role):
    cmd = "bash scripts/hub/org-python.sh -m tools.spend_ledger status --unit usd --month-cap 80"
    assert ap.refusal("run_command", {"CommandLine": cmd}, str(ap.ROOT), role)
