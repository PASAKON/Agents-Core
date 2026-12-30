"""MX-EA-LINE-01 Mandatory Suite 2: Crypto, Tenant, LIFF Auth, CSRF & Cross-Account Isolation."""

from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

import pytest

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line import AccountEnv, LIFFAuthError, LIFFAuthService, OfflineSimulator  # noqa: E402
from mx_ea_line.liff_auth import NO_STORE_HEADERS, sign_test_id_token  # noqa: E402


def _extract_postback_data(flex: dict, button_idx: int = 0) -> dict[str, str]:
    btn = flex["contents"]["footer"]["contents"][button_idx]
    return dict(urllib.parse.parse_qsl(btn["action"]["data"]))


def test_forged_signature_rejected_before_log_and_parse():
    sim = OfflineSimulator()
    raw_pii = b'{"destination":"WRONG","events":[{"source":{"userId":"U_SECRET_RAW_999"}}]}'
    decision = sim.send_webhook([], raw_override=raw_pii, signature="forged-signature-value")

    assert decision.http_status == 401
    assert decision.accepted is False
    assert decision.reason == "invalid_signature"
    assert sim.router.logs == []


def test_empty_secret_fails_closed():
    for bad_secret in ("", "   "):
        sim = OfflineSimulator(channel_secret=bad_secret)
        decision = sim.send_webhook(
            [{"type": "postback", "webhookEventId": "e1", "timestamp": 1, "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": "ns=mxea.v1&action=status"}}],
            signature="anything",
        )
        assert decision.http_status == 500
        assert decision.accepted is False
        assert decision.reason == "empty_secret"
        assert sim.router.logs == []


def test_wrong_destination_and_unallowlisted_user_rejected():
    sim = OfflineSimulator()
    decision = sim.send_webhook(
        [{"type": "postback", "webhookEventId": "e-dest", "timestamp": 1, "source": {"type": "user", "userId": "U_TESTER_A"}, "postback": {"data": "ns=mxea.v1&action=status"}}],
        destination="U_OTHER_TENANT",
    )
    assert decision.http_status == 403
    assert decision.reason == "wrong_destination"

    decision2 = sim.send_webhook(
        [{"type": "postback", "webhookEventId": "e-allow", "timestamp": 2, "source": {"type": "user", "userId": "U_NOT_ALLOWED"}, "postback": {"data": "ns=mxea.v1&action=status"}}],
    )
    assert decision2.ea_replies == []
    assert decision2.ea_commands_triggered == 0
    assert decision2.rejected_ea_events[0]["reason"] == "not_allowlisted"


def test_expired_pairing_duplicate_pairing_broker_server_and_env_separation():
    sim = OfflineSimulator()

    sess_exp, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    sim.clock.advance(301)
    with pytest.raises(PermissionError, match="pairing_code_expired"):
        sim.router.complete_pairing(user_id="U_TESTER_A", code=sess_exp.code)

    sess1, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct1 = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess1.code)

    with pytest.raises(ValueError, match="duplicate_account_binding"):
        sim.router.issue_pairing_session(
            user_id="U_TESTER_B",
            broker_server="XMGlobal-MT5-Demo1",
            account_number="90001234",
            env=AccountEnv.DEMO,
        )

    sess2, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_B",
        broker_server="XMGlobal-MT5-Demo2",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct2 = sim.router.complete_pairing(user_id="U_TESTER_B", code=sess2.code)
    assert acct1.account_ref != acct2.account_ref
    assert acct1.key.canonical_id != acct2.key.canonical_id

    sess_live, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.LIVE,
    )
    assert sess_live.key.canonical_id != acct1.key.canonical_id

    dec_env = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-env-mismatch",
            "timestamp": 10,
            "replyToken": "rt-env",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acct1.account_ref}&env=LIVE"},
        }]
    )
    assert dec_env.ea_commands_triggered == 0
    assert dec_env.rejected_ea_events[0]["reason"] == "env_mismatch"


def test_user_b_cannot_read_confirm_switch_or_leak_user_a_account():
    sim = OfflineSimulator()
    sess_a, _ = sim.router.issue_pairing_session(
        user_id="U_TESTER_A",
        broker_server="XMGlobal-MT5-Demo1",
        account_number="90001234",
        env=AccountEnv.DEMO,
    )
    acct_a = sim.router.complete_pairing(user_id="U_TESTER_A", code=sess_a.code)

    dec_issue = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-a-pause",
            "timestamp": 10,
            "replyToken": "rt-a",
            "source": {"type": "user", "userId": "U_TESTER_A"},
            "postback": {"data": f"ns=mxea.v1&action=pause_new_entries&account_ref={acct_a.account_ref}"},
        }]
    )
    confirm_params = _extract_postback_data(dec_issue.ea_replies[0][1], 0)

    dec_b_confirm = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-b-steal-confirm",
            "timestamp": 11,
            "replyToken": "rt-b",
            "source": {"type": "user", "userId": "U_TESTER_B"},
            "postback": {"data": urllib.parse.urlencode(confirm_params)},
        }]
    )
    assert dec_b_confirm.ea_commands_triggered == 0
    assert dec_b_confirm.rejected_ea_events[0]["reason"] == "cross_account_denied"

    dec_b_status = sim.send_webhook(
        [{
            "type": "postback",
            "webhookEventId": "ev-b-status",
            "timestamp": 12,
            "replyToken": "rt-b2",
            "source": {"type": "user", "userId": "U_TESTER_B"},
            "postback": {"data": f"ns=mxea.v1&action=status&account_ref={acct_a.account_ref}"},
        }]
    )
    assert dec_b_status.ea_replies == []
    assert dec_b_status.rejected_ea_events[0]["reason"] == "cross_account_denied"

    with pytest.raises(PermissionError, match="cross_account_denied"):
        sim.router.get_user_dashboard("U_TESTER_B", account_ref=acct_a.account_ref)

    serialized_logs = json.dumps(sim.router.logs, ensure_ascii=False)
    assert "U_TESTER_A" not in serialized_logs
    assert "U_TESTER_B" not in serialized_logs
    assert "90001234" not in serialized_logs
    assert confirm_params["nonce"] not in serialized_logs
    assert "rt-a" not in serialized_logs
    assert "****1234" in serialized_logs


def test_liff_id_token_verification_and_csrf_no_store_headers():
    sim = OfflineSimulator()
    signing_key = "offline-liff-" + "test-key"
    auth = LIFFAuthService(expected_aud="liff-aud-stage-a", signing_key=signing_key, clock_fn=sim.clock.now)
    nonce = auth.issue_login_nonce()
    now = int(sim.clock.now())

    valid_token = sign_test_id_token(
        {"iss": "https://access.line.me", "aud": "liff-aud-stage-a", "sub": "U_TESTER_A", "exp": now + 300, "iat": now, "nonce": nonce},
        signing_key,
    )
    session = auth.create_session_from_token(valid_token, expected_nonce=nonce)
    assert session.user_id == "U_TESTER_A"
    assert session.headers["Cache-Control"] == NO_STORE_HEADERS["Cache-Control"]
    assert "no-store" in session.headers["Cache-Control"]

    with pytest.raises(LIFFAuthError) as exc_replay:
        auth.verify_id_token(valid_token, expected_nonce=nonce)
    assert exc_replay.value.code == "nonce_replayed"

    bad_nonce = auth.issue_login_nonce()
    bad_aud = sign_test_id_token({"iss": "https://access.line.me", "aud": "wrong-aud", "sub": "U_TESTER_A", "exp": now + 300, "nonce": bad_nonce}, signing_key)
    with pytest.raises(LIFFAuthError) as exc_aud:
        auth.verify_id_token(bad_aud, expected_nonce=bad_nonce)
    assert exc_aud.value.code == "invalid_aud"

    bad_iss = sign_test_id_token({"iss": "https://evil.example", "aud": "liff-aud-stage-a", "sub": "U_TESTER_A", "exp": now + 300, "nonce": bad_nonce}, signing_key)
    with pytest.raises(LIFFAuthError) as exc_iss:
        auth.verify_id_token(bad_iss, expected_nonce=bad_nonce)
    assert exc_iss.value.code == "invalid_iss"

    expired = sign_test_id_token({"iss": "https://access.line.me", "aud": "liff-aud-stage-a", "sub": "U_TESTER_A", "exp": now - 10, "nonce": bad_nonce}, signing_key)
    with pytest.raises(LIFFAuthError) as exc_exp:
        auth.verify_id_token(expired, expected_nonce=bad_nonce)
    assert exc_exp.value.code == "token_expired"

    assert auth.verify_request(session_id=session.session_id, mutating=False).user_id == "U_TESTER_A"
    with pytest.raises(LIFFAuthError) as exc_csrf:
        auth.verify_request(session_id=session.session_id, csrf_token="bad-csrf", mutating=True)
    assert exc_csrf.value.code == "invalid_csrf"
    assert auth.verify_request(session_id=session.session_id, csrf_token=session.csrf_token, mutating=True).user_id == "U_TESTER_A"

    assert auth.revoke_user_sessions("U_TESTER_A") == 1
    with pytest.raises(LIFFAuthError) as exc_revoked:
        auth.verify_request(session_id=session.session_id, mutating=False)
    assert exc_revoked.value.code == "session_not_found"
