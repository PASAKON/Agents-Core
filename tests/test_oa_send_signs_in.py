"""LINE signed the browser out on 25 Dec: the send tool stopped although one remembered click was enough."""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from lib.care import browser_sender
from tools import care_approved_reply as car
from tools import care_inbox, care_tab_lock, home_lock

LOGIN = "https://account.line.biz/login"


class _Loc:
    def __init__(self, n, on_click=None):
        self.n, self.on_click, self.first = n, on_click, self

    def count(self):
        return self.n

    def is_visible(self):
        return bool(self.n)

    def click(self, **_kw):
        self.on_click()


class _LoginPage:
    def __init__(self, captcha_visible):
        self.url, self.captcha_visible, self.clicks = LOGIN, captcha_visible, []

    def wait_for_timeout(self, _ms):
        pass

    def _go(self, url):
        self.clicks.append(url)
        self.url = url

    def locator(self, sel):
        if "captcha" in sel:
            return _Loc(1 if self.captcha_visible or ":visible" not in sel else 0)
        if "LINE account" in sel:
            return _Loc(1, lambda: self._go("https://access.line.me/oauth2/v2.1/login"))
        if "submit" in sel:
            return _Loc(1, lambda: self._go("https://chat.line.biz/U1"))
        return _Loc(0)


@pytest.mark.parametrize(("captcha_visible", "clicks"), [(False, 2), (True, 0)])
def test_only_a_captcha_a_person_can_see_stops_the_login(captcha_visible, clicks):
    page = _LoginPage(captcha_visible)
    browser_sender.resume_line_sso(page)
    assert len(page.clicks) == clicks


def test_the_send_tool_opens_the_channel_through_the_self_login(monkeypatch, tmp_path):
    opened = []

    @contextmanager
    def tab(*_a, **_kw):
        yield SimpleNamespace(locator=lambda _s: SimpleNamespace(inner_text=lambda: "signed out")), True

    monkeypatch.setattr(care_inbox, "_open_or_reuse_oa_page", tab)
    monkeypatch.setattr(care_inbox, "_goto_signed_in", lambda _page, url: opened.append(url))
    a = car.parse(["send", "oa", "--account", "mooniex", "--name", "A", "--after", "hi", "--text", "yo"])
    with pytest.raises(car.Stop, match="signed out"):
        car.run_oa(a, tmp_path)
    assert len(opened) == 1
    assert not list(tmp_path.iterdir())


def test_a_run_card_without_a_session_still_takes_the_console_lock(monkeypatch):
    owners = []

    @contextmanager
    def lock(_key, owner=None, **_kw):
        owners.append(owner)
        yield

    @contextmanager
    def local(*_a, **_kw):
        yield

    monkeypatch.setattr(home_lock, "home_lock", lock)
    monkeypatch.setattr(home_lock, "default_owner", lambda: "")
    monkeypatch.setattr(care_tab_lock, "tab_lock", local)
    care_tab_lock.take_tab(9285, purpose="t", wait_s=0).__exit__(None, None, None)
    assert home_lock.OWNER_RE.match(owners[0])


@pytest.mark.parametrize(("want", "seen", "same"), [
    ("สวัสดีค่ะ 😊\n\nสนใจไหมคะ 🤍", "สวัสดีค่ะ \n\nสนใจไหมคะ", True),
    ("ok 👍🏽", "ok", True),
    ("โอนแล้ว 100", "โอนแล้ว 200", False),
    ("สวัสดี", "สวัสดีค่ะ", False),
    ("😊", "", False),
])
def test_an_emoji_line_draws_as_a_picture_is_not_a_changed_message(want, seen, same):
    assert car._same_text(want, seen) is same


def test_a_bubble_with_only_emoji_is_refused():
    a = car.parse(["send", "oa", "--account", "mooniex", "--name", "A", "--after", "hi", "--text", "😊"])
    assert "needs words" in car.problems(a)
