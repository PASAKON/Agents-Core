"""Issue #1022 (GHSA-h4mw-j7qp-8mwm): a `resume` value that starts with "-"
must never reach claude-agent-sdk, which passes it to the CLI as `--resume`."""
from __future__ import annotations

from pathlib import Path

import pytest

from runners import cto_chat


@pytest.mark.parametrize("value", ["-p", "--dangerously-skip-permissions", "  -x", "-"])
def test_check_resume_refuses_leading_dash(value):
    with pytest.raises(ValueError):
        cto_chat.check_resume(value)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_check_resume_empty_means_new_session(value):
    assert cto_chat.check_resume(value) is None


def test_check_resume_keeps_session_id():
    sid = "0b6f2c1e-5d7a-4c1b-9e3f-2a8d4c6b1f00"
    assert cto_chat.check_resume(f" {sid} ") == sid


def test_check_resume_refuses_non_string():
    with pytest.raises(ValueError):
        cto_chat.check_resume(123)  # type: ignore[arg-type]


def test_build_options_refuses_leading_dash():
    with pytest.raises(ValueError):
        cto_chat._build_options(resume="--help")


def test_requirements_floor_is_patched():
    req = Path(__file__).resolve().parent.parent / "requirements.txt"
    lines = [line.strip() for line in req.read_text().splitlines()]
    assert "claude-agent-sdk>=0.2.121" in lines
