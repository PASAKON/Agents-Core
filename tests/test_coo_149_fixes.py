"""Offline unit tests for #149 fixes: mailbox coo chown, advisor_bridge quiet escalation,
COS_LETTER_MAX_PER_WINDOW=25, broker_revenue Infisical fallback, and org-python.sh tools/ rewrite.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from lib import cos_policy, mailbox
from tools import advisor_bridge, broker_revenue, escalation_watch, owner_relay

ROOT = Path(__file__).resolve().parents[1]


def test_mailbox_chown_for_coo_recipient_only_when_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chowned: list[tuple[Path, int, int]] = []
    monkeypatch.setattr(mailbox.os, "geteuid", lambda: 0)
    monkeypatch.setattr(mailbox.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=1234 if name == "sompong" else 9999))
    monkeypatch.setattr(mailbox.os, "chown", lambda p, uid, gid: chowned.append((Path(p), uid, gid)))

    p = mailbox.send("coo", "11112222", "hello", "cto", "c93d9ff5", root=tmp_path)
    box = tmp_path / "coo-11112222"
    read_dir = box / "read"
    assert read_dir.is_dir()
    assert any(item[0] == box and item[1] == 1234 and item[2] == -1 for item in chowned)
    assert any(item[0] == read_dir and item[1] == 1234 and item[2] == -1 for item in chowned)
    assert any(item[0] == p and item[1] == 1234 and item[2] == -1 for item in chowned)

    # Non-coo box MUST NOT be chowned to sompong.
    chowned.clear()
    mailbox.send("cto", "c93d9ff5", "hi", "cmo", "aaaabbbb", root=tmp_path)
    assert chowned == []


def test_advisor_bridge_default_coo_sender_is_quiet_report_with_single_wake(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []
    woke: list[tuple[str, str]] = []

    from tools import agent_transport, mail_wake

    monkeypatch.setattr(agent_transport, "_active_session_id", lambda role: "deadbeef" if role == "coo" else None)
    monkeypatch.setattr(
        mailbox,
        "send",
        lambda to_role, to_sid, body, from_role, from_sid, **kw: sent.append(
            {"to": (to_role, to_sid), "from": (from_role, from_sid), "body": body, **kw}
        ),
    )
    monkeypatch.setattr(mail_wake, "wake", lambda box, label: woke.append((box, label)))

    ok = advisor_bridge.default_coo_sender("[Advisor WAKE] test", "body", "advisor-1234", do_wake=True)
    assert ok is True
    assert len(sent) == 1
    assert sent[0]["kind"] == "report"
    assert sent[0]["quiet"] is True
    assert sent[0]["from"] == ("system", "advisor-bridge")
    assert woke == [("coo-deadbeef", "ADVISOR-BRIDGE")]


def test_owner_relay_and_escalation_watch_exempt_advisor_bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path)
    box = tmp_path / "cto-c93d9ff5"
    box.mkdir()
    # Legacy letter from advisor-bridge without quiet=True or kind=report
    (box / "id-advisor-1.json").write_text(
        json.dumps(
            {
                "from": {"role": "system", "session_id": "advisor-bridge"},
                "to": {"role": "cto", "session_id": "c93d9ff5"},
                "kind": "message",
                "body": "advisor note",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    unread = owner_relay.unread("cto-c93d9ff5")
    assert len(unread) == 1
    assert unread[0][1] == "fyi"

    # escalation_watch.find ignores advisor_bridge/advisor-bridge blocker rows
    meta = [
        {"from": "advisor-bridge", "to": "coo-deadbeef", "kind": "blocker", "t": 100.0},
        {"from": "advisor_bridge", "to": "cto-c93d9ff5", "kind": "blocker", "t": 100.0},
    ]
    assert escalation_watch.find([], meta, {}, {}, now=5000.0) == []


def test_cos_letter_max_per_window_is_25() -> None:
    assert cos_policy.COS_LETTER_MAX_PER_WINDOW == 25
    assert cos_policy.COO_LETTER_MAX_PER_WINDOW == 25


def test_broker_revenue_infisical_fallback_for_exness_tier1a(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("SOMPONG_INTERNAL_KEY", "SOMPONG_INTERNAL_BEARER", "LUNAR_PARTNER_API_URL",
              "EXNESS_PARTNER_EMAIL", "EXNESS_PARTNER_PASSWORD", "PYTEST_CURRENT_TEST",
              "MOONIEX_CLAUDEFLOW_ENV"):
        monkeypatch.delenv(k, raising=False)

    monkeypatch.setattr(broker_revenue, "_DEFAULT_CLAUDEFLOW_ENV_FILES", ())
    fetched_calls: list[int] = []

    def fake_fetch() -> dict[str, str]:
        fetched_calls.append(1)
        return {
            "SOMPONG_INTERNAL_KEY": "synth-key-only-for-test",
            "LUNAR_PARTNER_API_URL": "http://127.0.0.1:3011",
        }

    monkeypatch.setattr(broker_revenue, "_fetch_claudeflow_infisical_partner_keys", fake_fetch)
    seen_urls: list[str] = []

    def fake_http(method: str, url: str, **kw: Any) -> tuple[int, Any]:
        seen_urls.append(f"{method} {url}")
        return (
            200,
            {
                "commission": 120.5,
                "paid_rebate": 20.5,
            },
        )

    res = broker_revenue.collect_exness_api("2026-12", env=None, http_json=fake_http)
    assert fetched_calls == [1]
    assert res is not None
    assert res["gross_commission_usd"] == 120.5
    assert any("127.0.0.1:3011" in u for u in seen_urls)


def test_fetch_claudeflow_infisical_partner_keys_parses_last_json_line(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], **kw: Any) -> Any:
        return SimpleNamespace(
            returncode=0,
            stdout="[infisical run] project=MoonieX-ClaudeFlow env=prod\n"
                   '{"SOMPONG_INTERNAL_KEY": "synth-abc", "IGNORED": "nope"}\n',
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    got = broker_revenue._fetch_claudeflow_infisical_partner_keys()
    assert got == {"SOMPONG_INTERNAL_KEY": "synth-abc"}


def test_org_python_sh_rewrites_tools_path_from_other_cwd() -> None:
    text = (ROOT / "scripts" / "hub" / "org-python.sh").read_text(encoding="utf-8")
    assert 'if [ "${1:-}" != "${1#tools/}" ] && [ ! -e "$1" ] && [ -f "$ROOT/$1" ]; then' in text
    assert 'set -- "$ROOT/$1" "${@:2}"' in text
