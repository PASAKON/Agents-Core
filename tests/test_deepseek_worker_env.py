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


def test_deepseek_pin_without_key_refuses():
    with pytest.raises(SystemExit):
        deepseek_env({}, "deepseek/deepseek-v4.1-flash", "claude-opus-5-5")


def test_claude_runner_accepts_deepseek_model():
    assert _model_fits_runner("claude", "deepseek/deepseek-v4.1-flash")
    assert not _model_fits_runner("codex", "deepseek/deepseek-v4.1-flash")
