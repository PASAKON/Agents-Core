"""A CEO-approved customer reply: the card shows every word, and it is attempted once (O-20261225-0023-6be5)."""

from __future__ import annotations

import shlex
from datetime import datetime, timezone

import pytest

from tools import care_approved_reply as car


class Room:
    """A stand-in for the LINE OA page: one room, a message list, a composer."""

    def __init__(self, last=(False, "สวัสดี"), rooms=(3,), draft="", confirms=True):
        self.messages, self.rooms, self.box, self.confirms = [list(last)], list(rooms), draft, confirms
        self.clicks = 0
        self.sel = ""

    def locator(self, sel):
        self.sel = sel
        return self

    first = property(lambda self: self)

    def nth(self, _i):
        return self

    def count(self):
        return 1

    def fill(self, text):
        if self.sel == car.COMPOSER:
            self.box = text

    def input_value(self):
        return self.box

    def click(self, timeout=0):
        if self.sel == car.SEND:
            self.clicks += 1
            if self.confirms:
                self.messages.append([True, self.box])
            self.box = ""

    def wait_for_timeout(self, _ms):
        pass

    def evaluate(self, js, _arg=None):
        return {car.ROWS: self.rooms, car.HEAD: "ลูกค้า", car.LAST: self.messages[-1], car.ROOM_TEXT: ""}[js]


def _send(room, texts=("หนึ่ง", "สอง"), check=False):
    claimed = []
    out = car.send_oa(room, "ลูกค้า", "สวัสดี", list(texts), check=check, before_send=lambda: claimed.append(room.clicks))
    return out, claimed


def test_bubbles_go_in_order_and_the_attempt_is_recorded_before_the_first_click():
    room = Room()
    assert _send(room) == ("SENT 2 of 2", [0])
    assert [m[1] for m in room.messages] == ["สวัสดี", "หนึ่ง", "สอง"]


def test_the_last_message_may_be_our_own():
    assert _send(Room(last=(True, "สวัสดี")))[0].startswith("SENT")


@pytest.mark.parametrize("room", [Room(last=(False, "ข้อความใหม่")), Room(rooms=()), Room(rooms=(1, 2)), Room(draft="ร่างของคน")])
def test_anything_unexpected_in_the_room_sends_nothing(room):
    with pytest.raises(car.Stop):
        _send(room)
    assert room.clicks == 0


def test_an_unconfirmed_bubble_stops_the_rest():
    room = Room(confirms=False)
    with pytest.raises(car.Stop, match="do not resend"):
        _send(room)
    assert room.clicks == 1


def test_check_sends_nothing():
    room = Room()
    assert _send(room, check=True) == ("READY, nothing sent", []) and room.clicks == 0


def test_the_card_line_carries_every_word_and_parses_back(capsys):
    argv = ["oa", "--account=mypasakon", "--name=-A $(x)", "--after=it's\nhere", "--text=บรรทัด 1\nบรรทัด 2", "--text=`y`"]
    assert car.main(["card", *argv]) == 0
    line = capsys.readouterr().out.strip()
    words = shlex.split(line.split(" && ", 1)[1])
    a = car.parse(words[2:])
    assert (a.verb, a.name, a.after, a.text) == ("send", "-A $(x)", "it's\nhere", ["บรรทัด 1\nบรรทัด 2", "`y`"])


@pytest.mark.parametrize("argv", [
    ["openchat", "--group=Another room", "--mention=A", "--text=x"],
    ["openchat", "--group=BLACK LIQUIDITY", "--mention= ", "--text=x"],
    ["oa", "--account=mooniex", "--name=A", "--after=b", "--text=x\u202ey"],
    ["oa", "--account=mooniex", "--name=A", "--after=b", "--text= x"],
    ["oa", "--account=mooniex", "--name=A", "--after=b", *["--text=x"] * 7],
])
def test_a_reply_that_cannot_be_shown_or_placed_is_refused(argv, tmp_path):
    assert car.main(["card", *argv]) == 2
    assert car.main(["send", *argv], state=tmp_path) == 2


def _winbox(monkeypatch, result):
    calls = []
    monkeypatch.setattr(car.time, "sleep", lambda _s: None)
    monkeypatch.setattr(car, "_ps", lambda s: calls.append(s) or ("Ready" if "State" in s else ""))

    def scp(*args):
        if args[0].startswith("winbox:"):
            if result is None:
                raise car.subprocess.CalledProcessError(1, "scp")
            car.Path(args[1]).write_text(result)
    monkeypatch.setattr(car, "_scp", scp)
    return calls


OPENCHAT = ["send", "openchat", "--group=BLACK LIQUIDITY", "--mention=สมาชิก", "--text=ตอบแล้วครับ"]


def test_openchat_posts_once_and_never_starts_again(tmp_path, monkeypatch, capsys):
    calls = _winbox(monkeypatch, '{"ok": true}')
    assert car.main(OPENCHAT, state=tmp_path) == 0
    n = len(calls)
    assert any("Start-ScheduledTask" in c for c in calls) and "Unregister" in calls[-1]
    assert car.main(OPENCHAT, state=tmp_path) == 1
    assert len(calls) == n and "already attempted" in capsys.readouterr().out


@pytest.mark.parametrize("result,word", [(None, "UNCONFIRMED"), ('{"ok": false, "error": "MentionError"}', "NOT POSTED")])
def test_openchat_failure_is_said_plainly(tmp_path, monkeypatch, capsys, result, word):
    _winbox(monkeypatch, result)
    assert car.main(OPENCHAT, state=tmp_path) == 1
    assert word in capsys.readouterr().out


def test_the_openchat_job_waits_for_a_free_screen_and_needs_the_mention():
    job = car.openchat_job(car.parse(OPENCHAT), r"C:\j", "ab", datetime(2026, 12, 25, tzinfo=timezone.utc))
    assert job["screen_guard"] is True and job["on_game"] == "wait" and job["mention"] == "สมาชิก" and job["expect_md5"] == "AB"


def test_openchat_sends_each_text_as_its_own_bubble_and_refuses_a_line_break():
    job = car.openchat_job(car.parse(OPENCHAT), r"C:\j", "ab", datetime(2026, 12, 25, tzinfo=timezone.utc))
    assert job["split_bubbles"] is True
    assert "one line" in car.problems(car.parse([*OPENCHAT, "--text", "a\nb"]))
