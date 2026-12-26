"""The conftest guard blocks real wake and send steps. Targets here are made up."""
import subprocess

import pytest

from lib import mailbox


@pytest.mark.parametrize("argv", [
    ["tmux", "send-keys", "-t", "no-such-session-guard", "-l", "x"],
    ["ssh", "guard.invalid", "true"],
    ["/nonexistent/agy", "agentapi", "send-message", "x", "y"],
    ["python3", "-m", "tools.mail_wake", "coo-fake", "--run-agy"],
])
def test_live_transport_is_blocked(argv, monkeypatch):
    monkeypatch.delenv("TMUX_TMPDIR", raising=False)
    monkeypatch.delenv("ORG_ROOT", raising=False)      # a sandboxed run sets it to a tmp folder
    with pytest.raises(RuntimeError, match="install a fake"):
        subprocess.run(argv, capture_output=True, timeout=5)


def test_live_inbox_write_is_blocked(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(mailbox, "INBOX_ROOT", Path(__file__).resolve().parents[1] / "state" / "inbox")
    with pytest.raises(RuntimeError, match="install a fake"):
        mailbox.send("coo", "guardfake", "x", "system", "guardtest")


def test_temp_inbox_and_temp_fake_binaries_still_work(tmp_path):
    assert mailbox.send("coo", "guardfake", "x", "system", "guardtest", root=tmp_path).exists()
    fake = tmp_path / "ssh"
    fake.write_text("#!/bin/sh\necho ok\n")
    fake.chmod(0o755)
    assert subprocess.run([str(fake)], capture_output=True, text=True, timeout=5).stdout == "ok\n"


def test_coo_box_named_coo_uses_the_local_mailbox_only(monkeypatch):
    from lib import mailbox
    from tools import agent_transport, care_outbox, mail_wake, send_to_agy

    sent = []
    monkeypatch.setattr(send_to_agy, "send", lambda *a, **k: pytest.fail("reached an AGY room"))
    monkeypatch.setattr(agent_transport, "_active_session_id", lambda _role: "synth")
    monkeypatch.setattr(mailbox, "send", lambda role, sid, body, *a, **k: sent.append((role, sid, body)))
    monkeypatch.setattr(mail_wake, "wake", lambda *a, **k: None)
    assert care_outbox._letter_to_coo("s", "hello", "blocker", "coo") is True
    assert sent == [("coo", "synth", "hello")]
