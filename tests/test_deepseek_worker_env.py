"""DeepSeek worker trial (CEO 2026-12-16): runner_model deepseek/ points the claude CLI at OpenRouter."""
import pytest

from runners.worker_init import DEEPSEEK_KEY_ENV, deepseek_env
from tools.delegate import _model_fits_runner


def test_non_deepseek_model_leaves_env_alone():
    env = {"ANTHROPIC_API_KEY": "x"}
    assert deepseek_env(env, "claude-sonnet-5-5", "claude-opus-5-5") == "claude-opus-5-5"
    assert deepseek_env(env, None, "claude-opus-5-5") == "claude-opus-5-5"
    assert env == {"ANTHROPIC_API_KEY": "x"}


def test_deepseek_pin_sets_openrouter_env():
    env = {DEEPSEEK_KEY_ENV: "k-test", "ANTHROPIC_API_KEY": "x"}
    m = deepseek_env(env, "deepseek/deepseek-v4.1-flash", "claude-opus-5-5")
    assert m == "deepseek/deepseek-v4.1-flash"
    assert env["ANTHROPIC_BASE_URL"] == "https://openrouter.ai/api"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "k-test"
    assert env["ANTHROPIC_API_KEY"] == ""
    assert env["CLAUDE_CODE_SUBAGENT_MODEL"] == m
    assert env["ANTHROPIC_SMALL_FAST_MODEL"] == m


def test_deepseek_pin_without_key_refuses(monkeypatch):
    monkeypatch.delenv(DEEPSEEK_KEY_ENV, raising=False)
    with pytest.raises(SystemExit):
        deepseek_env({}, "deepseek/deepseek-v4.1-flash", "claude-opus-5-5")


def test_claude_runner_accepts_deepseek_model():
    assert _model_fits_runner("claude", "deepseek/deepseek-v4.1-flash")
    assert not _model_fits_runner("codex", "deepseek/deepseek-v4.1-flash")


def test_reexec_skips_non_deepseek_and_keyed(monkeypatch):
    import runners.worker_init as wi
    called = []
    monkeypatch.setattr(wi.os, "execvp", lambda *a: called.append(a))
    wi.reexec_for_deepseek_key({"runner_model": "claude-opus-5-5"}, "developer", "task-x")
    monkeypatch.setenv(DEEPSEEK_KEY_ENV, "k")
    wi.reexec_for_deepseek_key({"runner_model": "deepseek/deepseek-v4.1-flash"}, "developer", "task-x")
    assert called == []


def test_reexec_once_when_key_missing(monkeypatch):
    import runners.worker_init as wi
    called = []
    monkeypatch.delenv(DEEPSEEK_KEY_ENV, raising=False)
    monkeypatch.delenv("ORG_DEEPSEEK_WRAPPED", raising=False)
    monkeypatch.setattr(wi.os, "execvp", lambda *a: called.append(a))
    import lib.worker_mcp_config as wmc
    monkeypatch.setattr(wmc, "_load_cxo", lambda: type("C", (), {"org_db_wrapper": staticmethod(lambda root: "/x/wrap.sh")})())
    wi.reexec_for_deepseek_key({"runner_model": "deepseek/deepseek-v4.1-flash"}, "developer", "task-x")
    assert len(called) == 1 and called[0][1][-2:] == ["developer", "task-x"]
    wi.reexec_for_deepseek_key({"runner_model": "deepseek/deepseek-v4.1-flash"}, "developer", "task-x")
    assert len(called) == 1


def test_key_read_from_process_env_when_worker_env_stripped(monkeypatch):
    monkeypatch.setenv(DEEPSEEK_KEY_ENV, "k-proc")
    env = {}
    deepseek_env(env, "deepseek/deepseek-v4.1-flash", "claude-opus-5-5")
    assert env["ANTHROPIC_AUTH_TOKEN"] == "k-proc"
