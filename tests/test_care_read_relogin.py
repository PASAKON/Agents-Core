"""A read that lands on LINE's login page resumes the remembered login, as a send already did."""
import pytest

from tools import care_inbox

CHAT = "https://chat.line.biz/Uchannel"
LOGIN = "https://account.line.biz/login"
CONSENT = "https://access.line.me/oauth2/v2.1/login"


class Loc:
    def __init__(self, page, n, to=None):
        self.page, self.n, self.to, self.first = page, n, to, self

    def count(self):
        return self.n

    def is_visible(self):
        return self.n > 0

    def click(self, timeout=None):
        self.page.clicks += 1
        if self.page.click_fails:
            raise TimeoutError("not visible")
        self.page.url = self.to
        self.page.signed_in = self.page.signed_in or self.to == CHAT


class Page:
    def __init__(self, signed_in=False, password=False, click_fails=False):
        self.url, self.clicks, self.gotos = "about:blank", 0, 0
        self.signed_in, self.password, self.click_fails = signed_in, password, click_fails

    def goto(self, url, timeout=None):
        self.gotos += 1
        self.url = url if self.signed_in else LOGIN

    def wait_for_timeout(self, ms):
        pass

    def locator(self, sel):
        if "captcha" in sel:
            return Loc(self, 0)
        if "password" in sel:
            return Loc(self, int(self.password))
        if "submit" in sel:
            return Loc(self, 1, CHAT)
        return Loc(self, 1, CONSENT)


def test_signed_in_is_left_alone():
    p = Page(signed_in=True)
    care_inbox._goto_signed_in(p, CHAT)
    assert (p.url, p.clicks, p.gotos) == (CHAT, 0, 1)


def test_signed_out_resumes_and_reopens_the_channel():
    p = Page()
    care_inbox._goto_signed_in(p, CHAT)
    assert (p.url, p.clicks, p.gotos) == (CHAT, 2, 2)


@pytest.mark.parametrize("kw", [{"password": True}, {"click_fails": True}])
def test_a_real_login_is_left_for_a_person(kw):
    p = Page(**kw)
    care_inbox._goto_signed_in(p, CHAT)
    assert "/login" in p.url and p.clicks == 1 and p.gotos == 1
