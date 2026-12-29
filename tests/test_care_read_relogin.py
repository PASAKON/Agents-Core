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


@pytest.mark.parametrize(
    "url,expected_err,expected_log,forbidden",
    [
        (
            "https://account.line.biz/login?redirect=/secret&token=abc123",
            "oa_not_signed_in",
            "account.line.biz/login",
            "token=abc123",
        ),
        (
            "https://access.line.me/oauth2/v2.1/login?state=xyz999",
            "oa_not_signed_in",
            "access.line.me/oauth2/v2.1/login",
            "state=xyz999",
        ),
        (
            "https://chat.line.biz/Uotheraccount?msg=private",
            "oa_wrong_channel",
            "chat.line.biz/Uotheraccount",
            "msg=private",
        ),
        (
            "https://chat.line.biz/error?detail=page_text_here",
            "oa_wrong_channel",
            "chat.line.biz/error",
            "detail=page_text_here",
        ),
        (
            "about:blank",
            "oa_wrong_channel",
            "about:blank",
            "customer",
        ),
    ],
)
def test_classify_oa_page_error_splits_login_vs_wrong_and_logs_host_path_only(
    capsys, url, expected_err, expected_log, forbidden
):
    class _Page:
        def __init__(self, u):
            self.url = u

    err = care_inbox._classify_oa_page_error(_Page(url))
    captured = capsys.readouterr().err
    assert err == expected_err
    assert expected_log in captured
    assert forbidden not in captured
    assert "?" not in captured


def test_oa_rows_only_opens_relay_for_oa_not_signed_in(monkeypatch):
    from datetime import datetime, timezone
    from tools import care_runner

    calls = []
    monkeypatch.setattr(care_runner, "_auto_open_winbox_oa_relay_request", lambda: calls.append(1))
    now_th = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)

    # oa_not_signed_in -> opens relay and returns []
    rows = care_runner._oa_rows(
        None,
        now_th,
        lambda **_: {"ok": False, "error": "oa_not_signed_in", "threads": []},
        lambda *a, **k: {"ok": False},
    )
    assert rows == []
    assert calls == [1]

    # oa_wrong_channel -> raises RuntimeError, never opens relay
    with pytest.raises(RuntimeError, match="oa_fallback_list_failed:oa_wrong_channel"):
        care_runner._oa_rows(
            None,
            now_th,
            lambda **_: {"ok": False, "error": "oa_wrong_channel", "threads": []},
            lambda *a, **k: {"ok": False},
        )
    assert calls == [1]


def test_auto_open_relay_checks_open_state_and_handles_exit_5(tmp_path):
    from types import SimpleNamespace
    from tools import care_runner

    state_file = tmp_path / "relay_9285_request.txt"

    # 1. Request already open in list -> returns existing id, never calls open
    cmds_1 = []

    def runner_already_open(cmd, **kw):
        cmds_1.append(" ".join(cmd))
        assert "list" in cmds_1[-1]
        return SimpleNamespace(
            returncode=0,
            stdout="rq-abcdef12  line-oa-win  port=9285  open\n",
            stderr="",
        )

    assert care_runner._auto_open_winbox_oa_relay_request(state_file=state_file, run_fn=runner_already_open) == "rq-abcdef12"
    assert len(cmds_1) == 1

    # 2. No open request + open exits 5 (no login showing) -> treated as not_needed, not error
    cmds_2 = []

    def runner_exit_5(cmd, **kw):
        line = " ".join(cmd)
        cmds_2.append(line)
        if "relay-request.mjs list" in line:
            return SimpleNamespace(returncode=0, stdout="(no open requests)\n", stderr="")
        return SimpleNamespace(returncode=5, stdout="no login page showing\n", stderr="")

    assert care_runner._auto_open_winbox_oa_relay_request(state_file=state_file, run_fn=runner_exit_5) == "not_needed"
    assert len(cmds_2) == 2
    assert not state_file.exists()

    # 3. No open request + open exits 0 -> records rq id + opened_at timestamp
    import json

    t0 = 1_767_000_000.0

    def runner_open_ok(cmd, **kw):
        line = " ".join(cmd)
        if "relay-request.mjs list" in line:
            return SimpleNamespace(returncode=0, stdout="(no open requests)\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="opened rq-11223344\n", stderr="")

    assert care_runner._auto_open_winbox_oa_relay_request(state_file=state_file, run_fn=runner_open_ok, now_ts=t0) == "rq-11223344"
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved == {"rq_id": "rq-11223344", "opened_at": t0}

    # 4. Closed 1 minute ago -> 6h floor blocks opening a new request
    cmds_4 = []

    def runner_closed(cmd, **kw):
        cmds_4.append(" ".join(cmd))
        if "relay-request.mjs list" in cmds_4[-1]:
            return SimpleNamespace(returncode=0, stdout="(no open requests)\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="opened rq-99887766\n", stderr="")

    assert care_runner._auto_open_winbox_oa_relay_request(state_file=state_file, run_fn=runner_closed, now_ts=t0 + 60) is None
    assert cmds_4 == []

    # 5. Closed 7 hours ago -> allowed to open a new request
    assert care_runner._auto_open_winbox_oa_relay_request(state_file=state_file, run_fn=runner_closed, now_ts=t0 + 7 * 3600) == "rq-99887766"
    saved_2 = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved_2 == {"rq_id": "rq-99887766", "opened_at": t0 + 7 * 3600}


def test_browser_sender_defers_logged_out_only_on_line_login_page(tmp_path):
    import sqlite3
    from lib.care.browser_sender import (
        BrowserSender,
        BrowserSenderConfig,
        FixtureBrowserDriver,
        SENDER_ENABLED_FLAG,
    )
    from lib.care.outbox import Outbox, make_idempotency_key

    def _run_case(name, html, url):
        conn = sqlite3.connect(tmp_path / f"{name}.db")
        try:
            ob = Outbox(conn)
            ob.init_schema()
            ob.set_flag(SENDER_ENABLED_FLAG, "true")
            rid, _ = ob.enqueue(
                idempotency_key=make_idempotency_key("@587kfqpt", "U1", "Synth", name),
                recipient_id="U1",
                recipient_display_name="Synth",
                message_kind="care_reply",
                payload=[{"type": "text", "text": "hello"}],
                reply_token=None,
                channel_basic_id="@587kfqpt",
            )
            alerts = []
            drv = FixtureBrowserDriver(html, url=url)
            bs = BrowserSender(ob, drv, cfg=BrowserSenderConfig(enabled=True), alert_coo=alerts.append, winbox_only=True)
            out = bs.process(rid)
            row = ob.get(rid)
            return out, row["last_error"], alerts
        finally:
            conn.close()

    # True LINE login page -> deferred_logged_out
    out_login, err_login, alerts_login = _run_case(
        "login", "<html><body>LINE Business ID Login</body></html>", "https://account.line.biz/login?next=/chat"
    )
    assert out_login == "deferred_logged_out"
    assert err_login == "oa_logged_out_awaiting_relay"
    assert len(alerts_login) == 1

    # Non-login pages that inspect_oa_dom classifies as logout -> NOT deferred_logged_out, 1 alert per event
    for name, url, expected_loc in (
        ("blank", "about:blank", "about:blank"),
        ("error", "https://chat.line.biz/error?detail=session", "chat.line.biz/error"),
        ("other_account", "https://chat.line.biz/Uother?next=/login", "chat.line.biz/Uother"),
    ):
        out, err, alerts = _run_case(name, "<html><body>Session expired</body></html>", url)
        assert out == "deferred_wrong_channel"
        assert err == "oa_wrong_channel_not_login_page"
        assert len(alerts) == 1
        assert expected_loc in alerts[0]
        assert "no login was asked for" in alerts[0]
        assert "?" not in alerts[0]


def test_wrong_page_alert_fires_once_per_event_and_clears_after_usable_page(tmp_path):
    import sqlite3
    from lib.care.browser_sender import (
        BrowserSender,
        BrowserSenderConfig,
        FixtureBrowserDriver,
        LOGOUT_ALERT_FLAG,
        SENDER_ENABLED_FLAG,
        WRONG_PAGE_ALERT_FLAG,
    )
    from lib.care.outbox import Outbox, make_idempotency_key

    conn = sqlite3.connect(tmp_path / "wrong_page_alert.db")
    try:
        ob = Outbox(conn)
        ob.init_schema()
        ob.set_flag(SENDER_ENABLED_FLAG, "true")

        def _enqueue(tag):
            rid, _ = ob.enqueue(
                idempotency_key=make_idempotency_key("@587kfqpt", "U1", "Synth", tag),
                recipient_id="U1",
                recipient_display_name="Synth",
                message_kind="care_reply",
                payload=[{"type": "text", "text": "hello"}],
                reply_token=None,
                channel_basic_id="@587kfqpt",
            )
            return rid

        alerts = []
        err_html = "<html><body>Session expired</body></html>"
        err_url = "https://chat.line.biz/error?token=secret"
        ok_html = (
            '<div data-oa-header="true" data-display-name="MoonieX Officials" '
            'data-basic-id="@587kfqpt" data-account-name="@mooniex"></div>'
            '<div data-chat-header="true" data-recipient-id="U1" data-recipient-display-name="Synth"></div>'
            '<textarea class="chat-composer-input"></textarea><button class="chat-send-btn">Send</button>'
        )

        # Two rows on an error page => exactly 1 alert, 0 login requests (not deferred_logged_out).
        bs_err = BrowserSender(
            ob,
            FixtureBrowserDriver(err_html, url=err_url),
            cfg=BrowserSenderConfig(enabled=True),
            alert_coo=alerts.append,
            winbox_only=True,
        )
        assert bs_err.process(_enqueue("r1")) == "deferred_wrong_channel"
        assert bs_err.process(_enqueue("r2")) == "deferred_wrong_channel"
        assert len(alerts) == 1
        assert "chat.line.biz/error" in alerts[0]
        assert "secret" not in alerts[0]
        assert ob.get_flag(WRONG_PAGE_ALERT_FLAG) == "1"
        assert ob.get_flag(LOGOUT_ALERT_FLAG) is None

        # A usable page clears WRONG_PAGE_ALERT_FLAG, so a later error page sends a 2nd alert.
        bs_ok = BrowserSender(
            ob,
            FixtureBrowserDriver(ok_html, url="https://chat.line.biz/Uchannel/chat/U1"),
            cfg=BrowserSenderConfig(enabled=True),
            alert_coo=alerts.append,
            winbox_only=True,
        )
        assert bs_ok.process(_enqueue("r3")) == "sent_browser"
        assert ob.get_flag(WRONG_PAGE_ALERT_FLAG) is None

        assert bs_err.process(_enqueue("r4")) == "deferred_wrong_channel"
        assert len(alerts) == 2
    finally:
        conn.close()


