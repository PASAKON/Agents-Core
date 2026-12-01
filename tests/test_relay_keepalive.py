from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import relay_keepalive as rk  # noqa: E402

LINE = ("manager.line.biz", "chat.line.biz")
XM = ("mypartners.xm.com",)


def test_signed_in_pages():
    assert rk.is_signed_in("https://manager.line.biz/", LINE)
    assert rk.is_signed_in("https://chat.line.biz/U123/chat", LINE)
    assert rk.is_signed_in("https://mypartners.xm.com/#/", XM)
    assert rk.is_signed_in("https://mypartners.xm.com/#/reports/lots", XM)


def test_signed_out_pages():
    assert not rk.is_signed_in("https://account.line.biz/login?redirectUri=x", LINE)
    assert not rk.is_signed_in("https://access.line.me/oauth2/v2.1/login", LINE)
    assert not rk.is_signed_in("https://mypartners.xm.com/#/login", XM)
    assert not rk.is_signed_in("https://my.xm.com/member/login", XM)
    assert not rk.is_signed_in("", XM)


def test_alert_is_rate_limited(monkeypatch):
    calls = []
    monkeypatch.setattr(rk.subprocess, "run", lambda *a, **kw: calls.append(a) or rk.subprocess.CompletedProcess(a, 0, "rq-1234abcd\n", ""))
    state: dict = {}
    home = rk.HOMES[0]
    assert rk.alert(home, "signed out", state, dry=False).startswith("alert sent")
    assert rk.alert(home, "signed out", state, dry=False).startswith("alert suppressed")
    assert len(calls) == 2  # relay request + letter, once


def test_outside_hours_does_nothing(monkeypatch, capsys):
    from datetime import datetime

    monkeypatch.setattr(rk, "now_th", lambda: datetime(2026, 12, 2, 3, 0, tzinfo=rk.TH))
    assert rk.main([]) == 0
    assert "outside" in capsys.readouterr().out
