"""Hard gate tests for CEO rule O-20261226-2129-e042: cross-host PH sends require Shadow Tab when Paseo is active."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import clevel_gate, paseo_ph, send_to_cxo  # noqa: E402


def _setup_remote_ph(monkeypatch, tmp_path: Path, host: str, sid: str = "9981093b"):
    locks = tmp_path / "locks"
    locks.mkdir(exist_ok=True)
    (locks / f"project_head-{sid}.remote").write_text(f"{host}\n", encoding="utf-8")
    monkeypatch.setattr(send_to_cxo, "LOCKS_DIR", locks)
    monkeypatch.setattr(send_to_cxo.mesh, "enabled", lambda: True)
    monkeypatch.setattr(send_to_cxo, "_trusted_record", lambda _p: True)
    monkeypatch.setattr(clevel_gate, "live_lock", lambda *_a, **_kw: None)
    monkeypatch.setattr(send_to_cxo, "current_identity", lambda: send_to_cxo.Identity("cxo", "cto", "c93d9ff5"))
    monkeypatch.setattr(send_to_cxo, "authorize", lambda *_a, **_kw: None)
    monkeypatch.setattr(send_to_cxo, "_log_hop", lambda *_a, **_kw: None)
    monkeypatch.setattr(send_to_cxo, "_sender_label", lambda *_a: "CTO")

    created: list[tuple] = []
    dispatched: list[int] = []
    monkeypatch.setattr(send_to_cxo.db, "create_letter", lambda *a, **kw: (created.append((a, kw)), 99)[1])
    monkeypatch.setattr(send_to_cxo, "dispatch_letter", lambda lid, *_a, **_kw: (dispatched.append(lid), "delivered")[1])
    return created, dispatched


@pytest.mark.parametrize("host", ["winbox", "mac"])
def test_remote_ph_uses_shadow_tab_without_background_letter(monkeypatch, tmp_path: Path, host: str):
    created, dispatched = _setup_remote_ph(monkeypatch, tmp_path, host)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(paseo_ph, "enabled", lambda: True)
    monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda sid, text: (sent.append((sid, text)), True)[1])

    out = send_to_cxo._send_to_ph("9981093b", "Run wave 1", subject="Wave 1")
    assert f"delivered via shadow tab to Project Head #9981093b on {host}" in out
    assert sent == [("9981093b", "[CTO] (Wave 1): Run wave 1")]
    assert created == []
    assert dispatched == []


@pytest.mark.parametrize("host", ["winbox", "mac"])
@pytest.mark.parametrize("tab_result", [None, False])
def test_remote_ph_refuses_background_fallback_when_paseo_enabled(
    monkeypatch, tmp_path: Path, host: str, tab_result
):
    created, dispatched = _setup_remote_ph(monkeypatch, tmp_path, host)
    ls_calls: list[int] = []
    monkeypatch.setattr(paseo_ph, "enabled", lambda: True)
    monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda _sid, _text: tab_result)
    monkeypatch.setattr(paseo_ph, "_retry_agent_ls", lambda **_kw: (ls_calls.append(1), [])[1])

    with pytest.raises(PermissionError, match="O-20261226-2129-e042") as exc_info:
        send_to_cxo._send_to_ph("9981093b", "Invisible fallback should fail")
    msg = str(exc_info.value)
    assert "Paseo did not answer" not in msg
    assert "must go through a Shadow Tab" in msg
    if tab_result is False:
        assert ls_calls == []
    else:
        assert ls_calls == [1]
    assert created == []
    assert dispatched == []


@pytest.mark.parametrize("host", ["winbox", "mac"])
def test_remote_ph_reports_paseo_timeout_when_agent_ls_unreadable(
    monkeypatch, tmp_path: Path, host: str
):
    created, dispatched = _setup_remote_ph(monkeypatch, tmp_path, host)
    monkeypatch.setattr(paseo_ph, "enabled", lambda: True)
    monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda _sid, _text: None)
    monkeypatch.setattr(paseo_ph, "_retry_agent_ls", lambda **_kw: None)

    with pytest.raises(PermissionError, match="Paseo did not answer, try again in a minute") as exc_info:
        send_to_cxo._send_to_ph("9981093b", "Should report timeout instead of missing tab")
    assert "O-20261226-2129-e042" in str(exc_info.value)
    assert created == []
    assert dispatched == []


@pytest.mark.parametrize("host", ["winbox", "mac"])
@pytest.mark.parametrize("tab_result", [None, False])
def test_remote_ph_keeps_legacy_fallback_when_paseo_disabled(
    monkeypatch, tmp_path: Path, host: str, tab_result
):
    created, dispatched = _setup_remote_ph(monkeypatch, tmp_path, host)
    monkeypatch.setattr(paseo_ph, "enabled", lambda: False)
    monkeypatch.setattr(paseo_ph, "shadow_tab_send", lambda _sid, _text: tab_result)

    out = send_to_cxo._send_to_ph("9981093b", "Legacy non-Paseo message")
    assert f"delivered on {host}" in out
    assert len(created) == 1
    assert dispatched == [99]
