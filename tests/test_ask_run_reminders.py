"""Offline unit tests for tools/ask_run.py countdown reminder CLI (#112)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import ask_run  # noqa: E402


def _clevel_env(monkeypatch: pytest.MonkeyPatch, role: str = "cto", session: str = "c93d9ff5") -> None:
    monkeypatch.setenv("CXO_ROLE", role)
    monkeypatch.setenv("CXO_SESSION_ID", session)
    monkeypatch.setenv("CTO_SESSION_ID", session)
    monkeypatch.delenv("WORKER_TASK_ID", raising=False)
    monkeypatch.setenv("RUN_INBOX_URL", "https://terminal.mooniex.com")


def test_remind_dry_run_normalizes_bkk_timestamp_and_fields(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _clevel_env(monkeypatch, role="coo", session="4da7cfa6")
    rc = ask_run.main([
        "remind",
        "--title", "2027 IB & BUILDERS BLUE PRINT",
        "--at", "2026-12-29T05:00:00+07:00",
        "--context", "Zoom meeting, join 10 min early",
        "--url", "https://us02web.zoom.us/j/87403643707",
        "--url-label", "เปิด Zoom Meeting",
        "--dry-run",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["would_post"] == "https://terminal.mooniex.com/api/run/reminders"
    p = out["payload"]
    assert p["title"] == "2027 IB & BUILDERS BLUE PRINT"
    assert p["target_at"] == "2026-12-28T22:00:00Z"
    assert p["grace_minutes"] == 30
    assert p["url"] == "https://us02web.zoom.us/j/87403643707"
    assert p["url_label"] == "เปิด Zoom Meeting"
    assert p["created_by"] == "coo-4da7cfa6"


@pytest.mark.parametrize(
    "bad_args,err_part",
    [
        (["--title", "OK", "--at", "2026-12-29T05:00:00"], "invalid_target_at"),
        (["--title", "OK", "--at", "not-a-date"], "invalid_target_at"),
        (["--title", "OK", "--at", "2026-12-29T05:00:00+07:00", "--url", "http://zoom.us/j/1"], "invalid_url"),
        (["--title", "OK", "--at", "2026-12-29T05:00:00+07:00", "--url", "https://user:pw@zoom.us/j/1"], "invalid_url"),
        (["--title", "OK", "--at", "2026-12-29T05:00:00+07:00", "--url-label", "x" * 29], "invalid_url_label"),
        (["--title", "x" * 121, "--at", "2026-12-29T05:00:00+07:00"], "invalid_title"),
        (["--title", "line1\nline2", "--at", "2026-12-29T05:00:00+07:00"], "invalid_title"),
        (["--title", "OK", "--at", "2026-12-29T05:00:00+07:00", "--context", "api_" + "key=" + "sk-" + "fake" + "1234567890abcdef1234567890"], "secret_shaped_value"),
        (["--title", "OK", "--at", "2026-12-29T05:00:00+07:00", "--grace-minutes", "300"], "invalid_grace_minutes"),
    ],
)
def test_remind_refuses_invalid_inputs_and_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bad_args: list[str],
    err_part: str,
) -> None:
    _clevel_env(monkeypatch)
    rc = ask_run.main(["remind", *bad_args, "--dry-run"])
    assert rc == ask_run.EXIT_REFUSED
    assert err_part in capsys.readouterr().err


def test_remind_refuses_non_clevel_roles(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _clevel_env(monkeypatch, role="project_head", session="19240a71")
    rc = ask_run.main(["remind", "--title", "Test", "--at", "2026-12-29T05:00:00+07:00", "--dry-run"])
    assert rc == ask_run.EXIT_REFUSED
    assert "clevel_only" in capsys.readouterr().err


def test_remind_post_list_and_cancel(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _clevel_env(monkeypatch)
    calls: list[tuple[str, str, Any, Any]] = []

    def fake_call(method: str, path: str, *, body: Any = None, query: Any = None, **_kw: Any) -> dict:
        calls.append((method, path, body, query))
        if method == "POST" and path == "/api/run/reminders":
            return {"id": "REM-20261228-0900-a1b2", "target_at": body["target_at"], "title": body["title"]}
        if method == "GET" and path == "/api/run/reminders":
            return {"reminders": [{
                "id": "REM-20261228-0900-a1b2",
                "state": "soon",
                "status": "active",
                "target_at": "2026-12-28T22:00:00Z",
                "title": "2027 IB & BUILDERS BLUE PRINT",
                "url": "https://us02web.zoom.us/j/87403643707",
            }]}
        if method == "POST" and path == "/api/run/reminders/REM-20261228-0900-a1b2/cancel":
            return {"id": "REM-20261228-0900-a1b2", "status": "dismissed"}
        raise AssertionError(f"Unexpected call: {method} {path}")

    monkeypatch.setattr(ask_run, "_call", fake_call)

    assert ask_run.main(["remind", "--title", "2027 IB", "--at", "2026-12-29T05:00:00+07:00"]) == 0
    assert "REM-20261228-0900-a1b2" in capsys.readouterr().out

    assert ask_run.main(["list", "--reminders"]) == 0
    ls_out = capsys.readouterr().out
    assert "REM-20261228-0900-a1b2" in ls_out
    assert "https://us02web.zoom.us/j/87403643707" in ls_out

    assert ask_run.main(["cancel-reminder", "REM-20261228-0900-a1b2"]) == 0
    assert "REM-20261228-0900-a1b2 dismissed" in capsys.readouterr().out

    assert ask_run.main(["cancel", "REM-20261228-0900-a1b2"]) == 0
    assert "REM-20261228-0900-a1b2 dismissed" in capsys.readouterr().out
