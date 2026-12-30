"""Tests for Stage B proxy client wire compatibility and end-to-end integration with tools/ea_line_staging_proxy.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
STAGE_B_DIR = PROTO_ROOT / "stage_b_pilot"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line.flex_messages import build_start_pairing_flex, to_line_api_message  # noqa: E402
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


def test_proxy_client_matches_merged_ea_line_staging_proxy_wire_contract():
    captured: list[tuple[str, dict]] = []

    def fake_transport(url: str, payload: dict) -> dict:
        captured.append((url, payload))
        return {"ok": True, "url": url}

    client = StageBProxyClient("https://staging-proxy.mooniex-lab.app/proxy/ea-lab-staging", transport=fake_transport)
    assert ALLOWED_PROXY_VERBS == {
        "status",
        "bot-info",
        "validate-flex",
        "reply-tester",
        "richmenu-tester",
        "mock-reset",
        "logs",
    }

    now_ts = 1798623600.0
    raw_flex = build_start_pairing_flex(
        pairing_code="MX-DEMO-0001",
        account_number="90001234",
        broker_server="XMGlobal-MT5-Demo1",
        env="DEMO",
        now_ts=now_ts,
        expires_at_ts=now_ts + 300,
    )
    cleaned = to_line_api_message(raw_flex)
    assert set(cleaned.keys()) == {"type", "altText", "contents"}

    assert client.status()["ok"] is True
    assert client.bot_info()["ok"] is True
    assert client.validate_flex(raw_flex, mode="reply")["ok"] is True
    assert client.reply_tester("rt-1", {"type": "text", "text": "ok", "push_allowed": False})["ok"] is True
    tab1_pb = json.loads((STAGE_B_DIR / "line_richmenu_tab1_postback_switch.json").read_text(encoding="utf-8"))
    assert client.richmenu_tester(action="create", body=tab1_pb)["ok"] is True
    assert client.mock_reset(tester="A")["ok"] is True
    assert client.logs(limit=25)["ok"] is True
    assert len(captured) == 7

    # Validate exact stripped payload sent to validate-flex
    vf_payload = captured[2][1]
    assert vf_payload["mode"] == "reply"
    assert set(vf_payload["messages"][0].keys()) == {"type", "altText", "contents"}

    with pytest.raises(ValueError, match="unsupported proxy verb"):
        client.call("push-all")
    with pytest.raises(ValueError, match="forbidden secret"):
        client.call("bot-info", {"channel_secret": "nope"})
    with pytest.raises(ValueError, match="forbids push_allowed"):
        client.reply_tester("rt-1", {"type": "text", "text": "no", "push_allowed": True})
    with pytest.raises(ValueError, match="refuses user_id='all'"):
        client.richmenu_tester(action="link", user_id="all", richmenu_id="rm-1")
    with pytest.raises(ValueError, match="blocks /v2/bot/richmenu/alias"):
        tab1_alias = json.loads((STAGE_B_DIR / "line_richmenu_tab1_services.json").read_text(encoding="utf-8"))
        client.richmenu_tester(action="create", body=tab1_alias)


def test_validate_flex_bundles_and_postback_switch_menus_are_strict_line_api():
    for fname in ("batch_1_pairing_pending_status.json", "batch_2_confirm_result_offline.json"):
        msgs = json.loads((STAGE_B_DIR / "validate_flex" / fname).read_text(encoding="utf-8"))
        assert isinstance(msgs, list) and len(msgs) == 3
        for m in msgs:
            assert set(m.keys()) == {"type", "altText", "contents"}
            assert m["type"] == "flex"
            assert 1 <= len(m["altText"]) <= 400
            assert "DEMO" in m["altText"]

    for fname in ("line_richmenu_tab1_postback_switch.json", "line_richmenu_tab2_postback_switch.json"):
        raw = (STAGE_B_DIR / fname).read_text(encoding="utf-8")
        spec = json.loads(raw)
        assert "richMenuAliasId" not in raw
        assert "richmenuswitch" not in raw
        assert spec["size"] == {"width": 2500, "height": 1686}
        assert len(spec["chatBarText"]) <= 14
        for area in spec["areas"]:
            assert len(area["action"]["label"]) <= 20


def test_integration_with_merged_tools_ea_line_staging_proxy(tmp_path: Path):
    """When tools.ea_line_staging_proxy (PR #1385) is present on main/merge, verify live wire seams offline."""
    try:
        from tools import ea_line_staging_proxy as proxy
    except ImportError:
        pytest.skip("tools.ea_line_staging_proxy not present on base branch")

    calls: list[tuple[str, str]] = []

    def fake_line_http(method: str, path: str, *, access_token: str, body=None, content_type="application/json"):
        calls.append((method, path))
        if path == "/v2/bot/info":
            return 200, {"basicId": "@ea-lab-staging", "displayName": "MoonieX EA Lab", "userId": "U_STAGING_BOT"}
        if path == "/v2/bot/richmenu":
            return 200, {"richMenuId": "richmenu-staging-001"}
        return 200, {}

    cfg = proxy.StagingConfig(
        db_path=tmp_path / "staging.sqlite3",
        bind_host="127.0.0.1",
        bind_port=18795,
        channel_basic_id="@ea-lab-staging",
        channel_secret="offline-staging-" + "secret-val",
        channel_access_token="offline-staging-" + "access-val",
        proxy_token="offline-staging-" + "proxy-val",
        liff_channel_id="1234567890",
        tester_user_ids=("U_TESTER_A", "U_TESTER_B"),
        prod_destinations=frozenset({"U_PROD_MOONIEX"}),
    )
    store = proxy.StagingStore(cfg.db_path)
    try:
        svc = proxy.StagingService(cfg, store, line_http=fake_line_http)
        assert svc.op_bot_info()["basicId"] == "@ea-lab-staging"

        for fname in ("batch_1_pairing_pending_status.json", "batch_2_confirm_result_offline.json"):
            msgs = json.loads((STAGE_B_DIR / "validate_flex" / fname).read_text(encoding="utf-8"))
            res = svc.op_validate_flex(msgs, mode="reply")
            assert res["status"] == "ok"

        tab1 = json.loads((STAGE_B_DIR / "line_richmenu_tab1_postback_switch.json").read_text(encoding="utf-8"))
        rm = svc.op_richmenu_tester("create", body=tab1)
        assert rm["status"] == "ok"
        link = svc.op_richmenu_tester("link", user_id="U_TESTER_A", richmenu_id="richmenu-staging-001")
        assert link["status"] == "ok"
        assert ("POST", "/v2/bot/message/validate/reply") in calls
        assert ("POST", "/v2/bot/user/u_tester_a/richmenu/richmenu-staging-001") in calls
    finally:
        store.close()


def test_bot_id_collision_check():
    prod = {
        "basicId": {"@587kfqpt", "@484hmkqs", "@590jexxd"},
        "premiumId": {"@mypasakon"},
        "userId": {"U_PROD_MOONIEX"},
    }
    clean = check_bot_id_collision({"basicId": "@staging-ea-lab", "premiumId": None, "userId": "U_STAGING_LAB"}, prod)
    assert clean.collision_free is True
    assert clean.conflicts == ()

    bad = check_bot_id_collision({"basicId": "@587kfqpt", "userId": "U_STAGING_LAB"}, prod)
    assert bad.collision_free is False
    assert bad.conflicts == ("basicId:@587kfqpt",)
