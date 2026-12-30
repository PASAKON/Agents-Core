"""Offline unit tests for tools/ea_line_staging_proxy.py (#161 Stage B)."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import ea_line_staging_proxy as proxy  # noqa: E402

SECRET = "synthetic-staging-secret-001"
ACCESS_TOK = "synthetic-staging-access-001"
PROXY_TOK = "synthetic-proxy-bearer-001"
TESTER_A = "UtestA000000000000000000000000001"
TESTER_B = "UtestB000000000000000000000000002"
STRANGER = "Ustranger000000000000000000000009"


def _sign(body: bytes, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _make_service(tmp_path: Path, **overrides):
    cfg = proxy.StagingConfig(
        channel_basic_id=overrides.get("basic_id", "@ea-lab-staging"),
        channel_secret=overrides.get("secret", SECRET),
        channel_access_token=overrides.get("access_token", ACCESS_TOK),
        liff_channel_id=overrides.get("liff_id", "2000000001"),
        proxy_token=overrides.get("proxy_token", PROXY_TOK),
        tester_user_ids=overrides.get("testers", (TESTER_A, TESTER_B)),
        prod_destinations=overrides.get("prod_dests", frozenset({"UprodBot001"})),
        db_path=tmp_path / "stage" / "ea_lab_staging.sqlite3",
    )
    store = proxy.StagingStore(cfg.db_path)
    calls: list[tuple[str, str, object]] = []

    def fake_line(method, path, *, access_token, body=None, content_type="application/json"):
        calls.append((method, path, body))
        if path == "/v2/bot/info":
            return 200, {"basicId": overrides.get("bot_info_basic_id", "@ea-lab-staging"), "displayName": "EA Lab", "userId": "Ulab001", "chatMode": "bot", "markAsReadMode": "auto"}
        if path.startswith("/v2/bot/message/validate/"):
            return 200, {}
        if path == "/v2/bot/message/reply":
            return 200, {"sentMessages": [{"id": "m1"}]}
        if path.startswith("/v2/bot/richmenu") or path.startswith("/v2/bot/user/"):
            return 200, {"richMenuId": "richmenu-123"}
        return 200, {}

    def fake_verifier(id_token: str, client_id: str):
        now = datetime.now(timezone.utc)
        if id_token == "valid-a":
            return {"iss": proxy.LINE_ISSUER, "aud": client_id, "exp": (now + timedelta(minutes=5)).timestamp(), "nonce": "n-1", "sub": TESTER_A}
        if id_token == "stranger":
            return {"iss": proxy.LINE_ISSUER, "aud": client_id, "exp": (now + timedelta(minutes=5)).timestamp(), "nonce": "n-1", "sub": STRANGER}
        raise ValueError("bad_token")

    svc = proxy.StagingService(cfg, store, line_http=fake_line, id_token_verifier=fake_verifier)
    return svc, store, calls


@pytest.mark.parametrize(
    "prod_oa",
    ["@587kfqpt", "@mooniex", "@484hmkqs", "@blackliquidity", "@590jexxd", "@sompong", "@mypasakon"],
)
def test_prod_oa_collision_refused_at_boot(tmp_path: Path, prod_oa: str) -> None:
    cfg = proxy.StagingConfig(
        channel_basic_id=prod_oa,
        channel_secret=SECRET,
        channel_access_token=ACCESS_TOK,
        liff_channel_id="2000000001",
        proxy_token=PROXY_TOK,
        tester_user_ids=(TESTER_A,),
        prod_destinations=frozenset(),
        db_path=tmp_path / "x.sqlite3",
    )
    with pytest.raises(proxy.IsolationViolation):
        cfg.validate_boot(require_live_secrets=True)


def test_empty_secret_or_empty_testers_refused_and_db_mode(tmp_path: Path) -> None:
    svc_empty_sec, store1, _ = _make_service(tmp_path / "a", secret="")
    try:
        with pytest.raises(proxy.IsolationViolation):
            svc_empty_sec.op_bot_info()
    finally:
        store1.close()

    svc_no_testers, store2, _ = _make_service(tmp_path / "b", testers=())
    try:
        with pytest.raises(proxy.IsolationViolation):
            svc_no_testers.op_bot_info()
    finally:
        store2.close()

    svc, store, _ = _make_service(tmp_path / "c")
    try:
        assert stat.S_IMODE(store.db_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(store.db_path.parent.stat().st_mode) == 0o750
    finally:
        store.close()


@pytest.mark.parametrize(
    "blocked_path",
    [
        "/v2/bot/message/broadcast",
        "/v2/bot/message/multicast",
        "/v2/bot/message/narrowcast",
        "/v2/bot/richmenu/alias/a1",
        "/v2/bot/user/all/richmenu/rm-1",
        "/v2/bot/message/../message/broadcast",
    ],
)
def test_forbidden_line_endpoints_hard_blocked(tmp_path: Path, blocked_path: str) -> None:
    svc, store, calls = _make_service(tmp_path)
    try:
        with pytest.raises(proxy.IsolationViolation):
            svc.raw_line_guard("POST", blocked_path, body={})
        assert calls == []
    finally:
        store.close()


def test_bot_info_refuses_prod_basic_id_returned_by_api(tmp_path: Path) -> None:
    svc, store, _ = _make_service(tmp_path, bot_info_basic_id="@587kfqpt")
    try:
        with pytest.raises(proxy.IsolationViolation):
            svc.op_bot_info()
    finally:
        store.close()


def test_webhook_signature_dedup_non_tester_and_text_guard(tmp_path: Path) -> None:
    svc, store, calls = _make_service(tmp_path)
    try:
        now = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
        nonce = store.issue_command(command_id="cmd-1", tester_label="A", ttl_s=300, now=now)
        expired_nonce = store.issue_command(command_id="cmd-exp", tester_label="A", ttl_s=1, now=now - timedelta(seconds=60))

        # 1. Invalid HMAC signature -> 401.
        body = json.dumps({"destination": "Ulab001", "events": []}).encode("utf-8")
        code, resp = svc.handle_webhook(body, "bad-sig", now=now)
        assert code == 401 and resp["error"] == "invalid_signature"

        # 2. Forbidden production destination -> 403.
        prod_body = json.dumps({"destination": "UprodBot001", "events": []}).encode("utf-8")
        code, _ = svc.handle_webhook(prod_body, _sign(prod_body), now=now)
        assert code == 403

        # 3. Non-tester + typed "Close All" + expired nonce + valid mxea.v1 postback + duplicate webhookEventId.
        events = [
            {"webhookEventId": "ev-stranger", "type": "postback", "source": {"type": "user", "userId": STRANGER}, "postback": {"data": f"ns=mxea.v1&cmd=cmd-1&nonce={nonce}"}},
            {"webhookEventId": "ev-text", "type": "message", "replyToken": "rt-a1", "source": {"type": "user", "userId": TESTER_A}, "message": {"type": "text", "text": "Close All"}},
            {"webhookEventId": "ev-exp", "type": "postback", "source": {"type": "user", "userId": TESTER_A}, "postback": {"data": f"ns=mxea.v1&cmd=cmd-exp&nonce={expired_nonce}"}},
            {"webhookEventId": "ev-ok", "type": "postback", "replyToken": "rt-a2", "source": {"type": "user", "userId": TESTER_A}, "postback": {"data": f"ns=mxea.v1&cmd=cmd-1&nonce={nonce}"}},
            {"webhookEventId": "ev-ok", "type": "postback", "source": {"type": "user", "userId": TESTER_A}, "postback": {"data": f"ns=mxea.v1&cmd=cmd-1&nonce={nonce}"}},
        ]
        ev_body = json.dumps({"destination": "Ulab001", "events": events}).encode("utf-8")
        code, res = svc.handle_webhook(ev_body, _sign(ev_body), now=now)
        assert code == 200
        outcomes = [r["outcome"] for r in res["results"]]
        assert outcomes == ["ignored_non_tester", "ignored_non_postback", "expired_nonce", "acknowledged", "duplicate"]

        # 4. reply-tester works ONLY for verified tester replyToken.
        ok_reply = svc.op_reply_tester("rt-a2", [{"type": "text", "text": "pong"}], now=now)
        assert ok_reply["status"] == "ok" and ok_reply["tester"] == "A"
        with pytest.raises(proxy.IsolationViolation):
            svc.op_reply_tester("rt-unknown", [{"type": "text", "text": "nope"}], now=now)
        assert len(calls) == 1
    finally:
        store.close()


def test_liff_verify_richmenu_mock_reset_and_redacted_logs(tmp_path: Path) -> None:
    svc, store, _ = _make_service(tmp_path)
    try:
        code, res = svc.handle_liff_verify("valid-a", "n-1")
        assert code == 200 and res["tester"] == "A" and res["session_token"]
        code_bad, _ = svc.handle_liff_verify("stranger", "n-1")
        assert code_bad == 403
        code_nonce, _ = svc.handle_liff_verify("valid-a", "wrong")
        assert code_nonce == 401

        assert svc.op_richmenu_tester("link", user_id=TESTER_A, richmenu_id="rm-1")["status"] == "ok"
        with pytest.raises(proxy.IsolationViolation):
            svc.op_richmenu_tester("link", user_id=STRANGER, richmenu_id="rm-1")
        with pytest.raises(proxy.IsolationViolation):
            svc.op_richmenu_tester("link", user_id="all", richmenu_id="rm-1")

        assert svc.op_mock_reset("B")["binding"]["tester_label"] == "B"
        with pytest.raises(proxy.IsolationViolation):
            svc.op_mock_reset("Z")

        store.audit(correlation_id="c1", actor_pseudonym="tester_A", action="test", state="ok", reason="token=secret123456 9988776655")
        logs = svc.op_logs(10)["logs"]
        dump = json.dumps(logs)
        assert "secret123456" not in dump and "9988776655" not in dump
        assert TESTER_A not in dump
    finally:
        store.close()


@pytest.mark.parametrize(
    ("role", "sid", "cmd"),
    [
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py status"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh -m tools.ea_line_staging_proxy bot-info"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py validate-flex --file docs/plans/flex.json"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py richmenu-tester --action get --user-id UtestA1"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py mock-reset --tester A"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py logs --limit 20"),
        ("cto", "c93d9ff5", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py status"),
    ],
)
def test_agy_permit_allows_d2edb2cf_and_cto(role: str, sid: str, cmd: str) -> None:
    from tools import agy_permit

    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, str(agy_permit.ROOT), role=role, session_id=sid) is None


@pytest.mark.parametrize(
    ("role", "sid", "cmd"),
    [
        ("project_head", "7d219706", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py status"),
        ("project_head", "deadbeef", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py logs"),
        ("cmo", "e785343f", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py status"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py serve"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py reply-tester"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py bot-info --token secret"),
        ("project_head", "d2edb2cf", "bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py status --proxy-token=abc"),
        ("project_head", "d2edb2cf", f"bash scripts/hub/org-python.sh tools/ea_line_staging_proxy.py validate-flex --file /etc/passwd"),
    ],
)
def test_agy_permit_refuses_other_ph_and_secret_flags(role: str, sid: str, cmd: str) -> None:
    from tools import agy_permit

    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, str(agy_permit.ROOT), role=role, session_id=sid) is not None


def test_win_in_returns_explicit_bool_and_single_hash_helper_defs() -> None:
    import ast
    from tools import agy_permit

    assert agy_permit._win_in("c:/other/file", ("c:/users/passg/ea-v846",)) is False
    tree = ast.parse((ROOT / "tools" / "agy_permit.py").read_text(encoding="utf-8"))
    names = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
    assert names.count("_ea_winbox_hash_path_ok") == 1
    assert names.count("_ea_winbox_hash_command_ok") == 1
