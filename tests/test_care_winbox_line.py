import json
import os
import sqlite3
from pathlib import Path

import pytest

from lib.care.browser_sender import (
    CEO_RECIPIENT_ID,
    WinboxPlaywrightDriver,
    _extract_outbox_items,
)
from lib.care.outbox import Outbox
from tools import care_outbox, send_to_ceo


@pytest.mark.parametrize(("environment", "prefix"), [
    ({"CXO_ROLE": "coo", "CXO_SESSION_ID": "fixture-coo"}, "COO#"),
    ({"CXO_ROLE": "coo", "CXO_SESSION_ID": "fixture-agy", "AGY_BOX": "coo-agy-fixture"}, "agy:COO#"),
    ({"CODEX_THREAD_ID": "00000000-0000-0000-0000-000000000001"}, "codex:"),
    ({"WORKER_ROLE": "developer", "WORKER_TASK_ID": "task-fixture"}, "developer#"),
])
def test_existing_launcher_resolves_to_same_ceo_only_transport(environment, prefix, monkeypatch, capsys, tmp_path):
    for key in ("CXO_ROLE", "CXO_SESSION_ID", "CTO_SESSION_ID", "AGY_BOX", "CODEX_THREAD_ID",
                "WORKER_ROLE", "WORKER_TASK_ID", "ORG_ROLE", "ORG_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    assert send_to_ceo.receive({"caller": care_outbox.ceo_caller(), "mode": "dry-run",
                                "request_id": "fixture", "items": [{"kind": "text", "text": "ทดสอบ"}]},
                               db_path=tmp_path / "state.db") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["caller"].startswith(prefix)
    assert summary["destination"] == CEO_RECIPIENT_ID
    assert summary["transport"] == "winbox_oa_browser"
    assert not list(tmp_path.iterdir())


def test_receiver_idempotency_and_fixed_destination(tmp_path):
    db = tmp_path / "state" / "line.db"
    request = {"caller": "fixture", "mode": "queue", "request_id": "same",
               "recipient_id": "ignored",
               "items": [{"kind": "text", "text": "ข้อความ"}, {"kind": "audio", "name": "tone.wav", "data": "YWJj"}]}
    assert send_to_ceo.receive(request, db_path=db) == 0
    assert send_to_ceo.receive(request, db_path=db) == 0
    con = sqlite3.connect(db)
    outbox = Outbox(con)
    assert outbox.pending() == [1]
    row = outbox.get(1)
    assert row["recipient_id"] == CEO_RECIPIENT_ID
    payload = _extract_outbox_items(row["payload_json"])
    assert payload[1]["type"] == "audio"
    assert Path(payload[1]["file_path"]).read_bytes() == b"abc"
    request["items"][0]["text"] = "Changed"
    assert send_to_ceo.receive(request, db_path=db) == 2
    con.close()


def test_external_filename_cannot_write_outside_spool(tmp_path):
    with pytest.raises(ValueError, match="filename"):
        send_to_ceo.store_attachment(tmp_path, {"name": "../data", "data": "YWJj"})


def test_webhook_and_browser_recipient_namespaces_differ():
    webhook = "U" + "1" * 32
    chat = "U" + "2" * 32
    driver = WinboxPlaywrightDriver(routes={webhook: chat})
    driver.bind_expected_recipient(webhook, "G.")
    assert not driver._recipient_matches(webhook)
    assert driver._recipient_matches(chat)
    driver.bind_expected_recipient("U" + "3" * 32, "G.")
    assert not driver._recipient_matches(chat)


@pytest.mark.skipif(not os.getenv("CARE_TEST_CHROME"), reason="set CARE_TEST_CHROME for local browser fixture")
def test_winbox_dom_hidden_captcha_and_native_voice_receipt():
    from playwright.sync_api import sync_playwright

    webhook = "U" + "1" * 32
    chat = "U" + "2" * 32
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["CARE_TEST_CHROME"])
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
            <div id="header-user"><div class="account-name">MoonieX Officials</div></div>
            <iframe src="about:blank#captcha" style="display:none"></iframe>
            <div id="content-secondary"><h4>G.</h4>
              <textarea-ex id="editor"><textarea></textarea></textarea-ex>
              <div class="send-group"><input class="btn-primary"></div>
              <div class="chat-reverse"><div class="chat-body" data-id="test">
                <div class="chat-main"><div class="chat-item">
                  <div class="chat-item-voice"><a class="chat-item-voice-control">Play</a></div>
                </div></div>
              </div></div>
            </div>
        """))
        driver = WinboxPlaywrightDriver(routes={webhook: chat})
        driver._page = page
        driver.bind_expected_recipient(webhook, "G.")
        page.goto(f"{driver.OA_CHAT_URL}/chat/{chat}")
        assert driver._verified_thread()
        assert driver._outbound()[0]["audio"] == 1
        driver.routes.clear()
        with pytest.raises(RuntimeError):
            driver._verified_thread()
        browser.close()


def test_private_registry_rejects_duplicate_chat_bindings(tmp_path):
    path = tmp_path / "oa-recipient-routes.json"
    path.write_text(json.dumps({"U" + "1" * 32: "U" + "9" * 32,
                                "U" + "2" * 32: "U" + "9" * 32}), encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(ValueError, match="ambiguous"):
        care_outbox.load_recipient_routes(tmp_path / "care.db")


@pytest.mark.parametrize(("status", "expected"), [
    ({"BackendState": "Stopped"}, "tailscale_unavailable"),
    ({"BackendState": "Running", "Self": {"Online": True},
      "Peer": {"id": {"HostName": "winbox", "Online": False}}}, "winbox_offline"),
    ({"BackendState": "Running", "Self": {"Online": True}}, "winbox_ssh_unreachable"),
])
def test_health_classification_requires_transport_evidence(status, expected, monkeypatch):
    from types import SimpleNamespace

    def command(argv, **kwargs):
        if argv[0] == "tailscale":
            return SimpleNamespace(stdout=json.dumps(status))
        return SimpleNamespace(stdout="hostname winbox\n")

    monkeypatch.setattr(care_outbox.subprocess, "run", command)
    assert care_outbox.classify_winbox_transport("winbox_ssh_unreachable") == expected
