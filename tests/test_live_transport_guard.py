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
