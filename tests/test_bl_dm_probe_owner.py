"""Offline tests for tools/bl_dm/cli.py --owner alias and read-only probe default lock_owner."""
from __future__ import annotations

import pytest

from tools.bl_dm import cli
from tools.bl_dm.channel import resolve_channel


def test_owner_alias_sets_lock_owner() -> None:
    parser = cli.build_parser()
    a1 = parser.parse_args(["probe", "--channel", "mypasakon", "--owner", "cto-mpk-probe"])
    assert a1.lock_owner == "cto-mpk-probe"
    a2 = parser.parse_args(["probe", "--channel", "mypasakon", "--lock-owner", "cto-mpk-2"])
    assert a2.lock_owner == "cto-mpk-2"
    a3 = parser.parse_args(["defense", "--channel", "mypasakon", "--owner", "sess-1"])
    assert a3.lock_owner == "sess-1"


def test_readonly_probe_defaults_lock_owner_from_env_or_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = cli.build_parser()
    ch = resolve_channel("mypasakon")
    for k in ("BL_DM_LIVE", "ORG_SESSION_ID", "WORKER_TASK_ID", "RUN_CARD_ID"):
        monkeypatch.delenv(k, raising=False)

    args = parser.parse_args(["probe", "--channel", "mypasakon"])
    assert cli._build_browser(args, {}, dry_run=True, channel=ch).lock_owner == "bl-dm-readonly-probe"

    monkeypatch.setenv("RUN_CARD_ID", "RUN-20261231-0001-abcd")
    assert cli._build_browser(args, {}, dry_run=True, channel=ch).lock_owner == "RUN-20261231-0001-abcd"

    monkeypatch.setenv("WORKER_TASK_ID", "task-12345678")
    assert cli._build_browser(args, {}, dry_run=True, channel=ch).lock_owner == "task-12345678"

    monkeypatch.setenv("ORG_SESSION_ID", "cto-c93d9ff5")
    assert cli._build_browser(args, {}, dry_run=True, channel=ch).lock_owner == "cto-c93d9ff5"

    # Explicit --owner always overrides env.
    args_exp = parser.parse_args(["probe", "--channel", "mypasakon", "--owner", "explicit-owner"])
    assert cli._build_browser(args_exp, {}, dry_run=True, channel=ch).lock_owner == "explicit-owner"


def test_live_probe_and_non_probe_keep_strict_owner_requirement(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = cli.build_parser()
    ch = resolve_channel("mypasakon")
    for k in ("ORG_SESSION_ID", "WORKER_TASK_ID", "RUN_CARD_ID"):
        monkeypatch.delenv(k, raising=False)

    monkeypatch.setenv("BL_DM_LIVE", "1")
    args_probe = parser.parse_args(["probe", "--channel", "mypasakon"])
    assert cli._build_browser(args_probe, {}, dry_run=True, channel=ch).lock_owner is None

    monkeypatch.delenv("BL_DM_LIVE", raising=False)
    for argv in (
        ["defense", "--channel", "mypasakon", "--inbox"],
        ["send-reply", "--channel", "mypasakon", "--handle", "u1", "--bubble", "hi"],
        ["followup", "--channel", "mypasakon"],
    ):
        args_other = parser.parse_args(argv)
        assert cli._build_browser(args_other, {}, dry_run=True, channel=ch).lock_owner is None
