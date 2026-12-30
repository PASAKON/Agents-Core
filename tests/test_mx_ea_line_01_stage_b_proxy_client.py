"""Tests for scoped Stage B 6-verb proxy client contract and bot ID collision check."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line.staging_proxy_client import (  # noqa: E402
    ALLOWED_PROXY_VERBS,
    StageBProxyClient,
    check_bot_id_collision,
)


def test_proxy_client_validates_endpoint_and_rejects_placeholders():
    for bad in (
        "",
        "http://proxy.mooniex-lab.app",
        "https://proxy.example.invalid",
        "https://{{HOST}}/proxy",
        "https://127.0.0.1/proxy",
        "https://user:pass@proxy.mooniex-lab.app",
    ):
        with pytest.raises(ValueError):
            StageBProxyClient(bad)


def test_proxy_client_allows_only_6_verbs_and_blocks_secret_keys():
    captured: list[tuple[str, dict]] = []

    def fake_transport(url: str, payload: dict) -> dict:
        captured.append((url, payload))
        return {"ok": True, "url": url}

    client = StageBProxyClient("https://staging-proxy.mooniex-lab.app/api", transport=fake_transport)
    assert ALLOWED_PROXY_VERBS == {
        "bot-info",
        "validate-flex",
        "reply-tester",
        "richmenu-tester",
        "mock-reset",
        "logs",
    }

    assert client.bot_info()["ok"] is True
    assert client.validate_flex({"type": "flex"})["ok"] is True
    assert client.reply_tester("rt-1", {"type": "text", "text": "ok", "push_allowed": False})["ok"] is True
    assert client.richmenu_tester(op="snapshot")["ok"] is True
    assert client.mock_reset()["ok"] is True
    assert client.logs(limit=25)["ok"] is True
    assert len(captured) == 6

    with pytest.raises(ValueError, match="unsupported proxy verb"):
        client.call("push-all")
    with pytest.raises(ValueError, match="forbidden secret"):
        client.call("bot-info", {"channel_secret": "nope"})
    with pytest.raises(ValueError, match="forbids push_allowed"):
        client.reply_tester("rt-1", {"type": "text", "text": "no", "push_allowed": True})
    with pytest.raises(ValueError, match="unsupported richmenu-tester op"):
        client.richmenu_tester(op="set-default")


def test_bot_id_collision_check():
    prod = {
        "basicId": {"@587kfqpt", "@484hmkqs", "@590jexxd"},
        "premiumId": {"@mypasakon"},
        "userId": {"U_PROD_MOONIEX"},
    }
    clean = check_bot_id_collision(
        {"basicId": "@staging-ea-lab", "premiumId": None, "userId": "U_STAGING_LAB"},
        prod,
    )
    assert clean.collision_free is True
    assert clean.conflicts == ()

    bad = check_bot_id_collision(
        {"basicId": "@587kfqpt", "userId": "U_STAGING_LAB"},
        prod,
    )
    assert bad.collision_free is False
    assert bad.conflicts == ("basicId:@587kfqpt",)
