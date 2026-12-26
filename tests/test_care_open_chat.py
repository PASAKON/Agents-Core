"""Rooms open by direct URL, unreadable chats do not stop a batch. Made-up ids and names."""
from datetime import datetime, timedelta, timezone

import pytest

from lib.care import browser_sender as bs
from tools import care_inbox, care_outbox, care_runner

BOT = "U" + "0" * 32
CID = "U" + "1" * 32


class _Loc:
    def __init__(self, page, text=None):
        self.page, self.text = page, text

    first = property(lambda self: self)

    def get_by_text(self, text, exact=False):
        return _Loc(self.page, text)

    def filter(self, **_k):
        return self

    def count(self):
        return self.page.names.count(self.text) if self.text else 0

    def click(self, **_k):
        if self.text not in self.page.names:
            raise TimeoutError("not in the list")
        self.page.header = self.text


class _Page:
    def __init__(self, rooms=None, names=()):
        self.rooms, self.names = rooms or {}, list(names)
        self.url, self.header, self.visited = f"https://chat.line.biz/{BOT}", "", []

    def goto(self, url, **_k):
        self.url, self.header = url, self.rooms.get(url.rsplit("/", 1)[-1], "")
        self.visited.append(url)

    def wait_for_timeout(self, _ms):
        return None

    def evaluate(self, js):
        return self.header if "h4" in js and "textarea" not in js else 0

    def locator(self, sel):
        return _Loc(self)

    def get_by_text(self, text, exact=False):
        return _Loc(self, text)


def test_room_below_the_list_opens_by_url():
    page = _Page(rooms={CID: "Synth Person"})
    assert bs.open_chat(page, bot_id=BOT, chat_id=CID, name="Synth Person") == "id"
    assert page.visited == [f"https://chat.line.biz/{BOT}/chat/{CID}"]


def test_name_is_the_fallback_and_must_be_unique():
    twins = _Page(names=["Synth Twin", "Synth Twin"])
    assert bs.open_chat(twins, bot_id=BOT, chat_id="", name="Synth Twin") == "ambiguous"
    assert twins.header == ""
    assert bs.open_chat(_Page(names=["Synth One"]), bot_id=BOT, chat_id="", name="Synth One") == "name"
    assert bs.open_chat(_Page(names=["Synth One"]), bot_id=BOT, chat_id=CID, name="Synth One") == "name"


def test_the_webhook_id_is_not_the_url_id():
    """23 Dec: in both accounts the open room's URL id was not the id stored for that customer."""
    page = _Page(names=["Synth One"])
    click = _Loc.click

    def open_room(self, **k):
        click(self, **k)
        self.page.url = f"https://chat.line.biz/{BOT}/chat/U" + "2" * 32

    page.get_by_text = lambda text, exact=False: type("L", (_Loc,), {"click": open_room})(page, text)
    assert bs.open_chat(page, bot_id=BOT, chat_id=CID, name="Synth One") == "name"
    assert page.visited == []


def test_twins_open_by_url_or_not_at_all():
    twins = ["Synth Twin", "Synth Twin"]
    assert bs.open_chat(_Page(rooms={CID: "Synth Twin"}, names=twins), bot_id=BOT, chat_id=CID, name="Synth Twin") == "id"
    lost = _Page(names=twins)
    assert bs.open_chat(lost, bot_id=BOT, chat_id=CID, name="Synth Twin") == "ambiguous"
    assert lost.url.endswith(BOT) and lost.header == ""


def test_a_name_found_nowhere_raises_and_a_login_page_is_blocked():
    with pytest.raises(TimeoutError):
        bs.open_chat(_Page(), bot_id=BOT, chat_id=CID, name="Synth Gone")
    page = _Page(names=["Synth One"])
    page.url = "https://account.line.biz/login"
    assert bs.open_chat(page, bot_id=BOT, chat_id=CID, name="Synth One") == "blocked"


def test_wrong_header_in_the_id_room_is_a_mismatch():
    driver = bs.WinboxPlaywrightDriver(bot_id=BOT, prebound_page=_Page(rooms={CID: "Somebody Else"}))
    driver.bind_expected_recipient(CID, "Synth Person")
    driver._opened_how = "id"
    page = driver._page
    page.goto(f"https://chat.line.biz/{BOT}/chat/{CID}")
    page.locator = lambda _sel: type("L", (), {"inner_text": lambda self, **k: "", "count": lambda self: 0})()
    assert 'data-recipient-id="MISMATCH"' in driver._build_snapshot(require_thread=True).html


def test_reader_returns_an_error_instead_of_raising(monkeypatch):
    def boom(*_a, **_k):
        raise TimeoutError("private words")

    monkeypatch.setattr(care_inbox, "_read_oa_chat", boom)
    assert care_inbox.read_oa_chat_local("Synth") == {"ok": False, "error": "oa_read_failed:TimeoutError"}


def test_followup_skips_the_unreadable_customer_and_goes_on(tmp_path):
    now = datetime(2026, 12, 20, 5, 0, tzinfo=timezone.utc)
    db = tmp_path / "care.db"
    conn, _o, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    care_runner._ensure_auxiliary_tables(conn)
    with conn:
        for i, name in enumerate(("synth-broken", "synth-fine")):
            stamp = (now - timedelta(hours=30 - i)).isoformat()
            conn.execute(
                "INSERT INTO care_followups (customer_id, display_name, followup_count, steps_sent, verified_done,"
                " is_rebate_hold, last_out_at, updated_at) VALUES (?, ?, 0, 0, 0, 0, ?, ?)",
                (name, name, stamp, stamp),
            )
    conn.close()

    def read(name, **_k):
        if name == "synth-broken":
            raise TimeoutError("click")
        return {"ok": True, "last_direction": "out"}

    res = care_runner.run_line_oa_followup_batch(
        db_path=db, account_slug="black_liquidity", live_send=True, force_outside_hours=True,
        read_oa_fn=read, drain_fn=lambda **k: {"ok": True}, clock_fn=lambda: now,
    )
    assert [c["action"] for c in res["checked"]] == ["read_failed", "followed_up"]
    conn, outbox, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    assert [outbox.get(i)["recipient_id"] for i in outbox.pending()] == ["synth-fine"]
    conn.close()
