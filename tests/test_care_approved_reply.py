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


OLD_KEY = "a0" * 8


def _seed_old_post(state, key=OLD_KEY, text="เก่า 1\nเก่า 2", mention="สมาชิกเก่า", md5_override=None):
    import hashlib
    import json
    d = state / key
    d.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    (d / "message.txt").write_bytes(raw)
    expect = md5_override if md5_override is not None else hashlib.md5(raw).hexdigest().upper()
    (d / "job.json").write_text(json.dumps({"expect_md5": expect, "mention": mention}), encoding="utf-8")
    return key


REPLACE = [
    "send", "openchat-replace",
    "--group=BLACK LIQUIDITY",
    f"--unsend-key={OLD_KEY}",
    "--mention=สมาชิกใหม่",
    "--text=ใหม่ 1",
    "--text=ใหม่ 2",
]


def test_openchat_replace_refuses_bad_unsend_key(tmp_path):
    bad = ["card", "openchat-replace", "--group=BLACK LIQUIDITY", "--unsend-key=nothex", "--mention=A", "--text=x"]
    assert car.main(bad, state=tmp_path) == 2


def test_openchat_replace_md5_mismatch_stops_without_running_winbox(tmp_path, monkeypatch, capsys):
    _seed_old_post(tmp_path, md5_override="0" * 32)
    ran = []
    monkeypatch.setattr(car, "_run_winbox_job", lambda *a, **kw: ran.append(a))
    assert car.main(REPLACE, state=tmp_path) == 1
    assert ran == [] and "md5 mismatch" in capsys.readouterr().out


def test_openchat_replace_only_posts_when_all_unsent(tmp_path, monkeypatch, capsys):
    _seed_old_post(tmp_path)
    jobs = []

    def fake_run(job, body, **kw):
        jobs.append(job)
        if job["mode"] == "unsend":
            return {"ok": True, "wanted": 2, "found": 2, "removed": 2}
        return {"ok": True}

    monkeypatch.setattr(car, "_run_winbox_job", fake_run)
    assert car.main(REPLACE, state=tmp_path) == 0
    assert [j["mode"] for j in jobs] == ["unsend", "post"]
    assert jobs[0]["mention"] == "สมาชิกเก่า" and jobs[1]["mention"] == "สมาชิกใหม่"
    assert "REPLACED" in capsys.readouterr().out

    # Second attempt blocked by attempted-once record
    assert car.main(REPLACE, state=tmp_path) == 1
    assert len(jobs) == 2 and "already attempted" in capsys.readouterr().out


def test_openchat_replace_incomplete_unsend_posts_nothing(tmp_path, monkeypatch, capsys):
    _seed_old_post(tmp_path)
    jobs = []

    def fake_run(job, body, **kw):
        jobs.append(job)
        return {"ok": False, "wanted": 2, "found": 2, "removed": 1, "error": "stopped"}

    monkeypatch.setattr(car, "_run_winbox_job", fake_run)
    assert car.main(REPLACE, state=tmp_path) == 1
    assert [j["mode"] for j in jobs] == ["unsend"]
    assert "nothing posted" in capsys.readouterr().out


def test_openchat_replace_check_runs_dry_unsend_and_posts_nothing(tmp_path, monkeypatch, capsys):
    _seed_old_post(tmp_path)
    jobs = []

    def fake_run(job, body, **kw):
        jobs.append(job)
        return {"ok": True, "dry_run": True, "wanted": 2, "found": 2, "removed": 0}

    monkeypatch.setattr(car, "_run_winbox_job", fake_run)
    assert car.main([*REPLACE, "--check"], state=tmp_path) == 0
    assert [j["mode"] for j in jobs] == ["unsend"] and jobs[0]["dry_run"] is True
    assert "nothing removed or posted" in capsys.readouterr().out


def test_openchat_replace_card_line_parses_back(capsys):
    assert car.main(["card", "openchat-replace", *REPLACE[2:]]) == 0
    line = capsys.readouterr().out.strip()
    words = shlex.split(line.split(" && ", 1)[1])
    a = car.parse(words[2:])
    assert (a.verb, a.channel, a.unsend_key, a.mention, a.text) == (
        "send", "openchat-replace", OLD_KEY, "สมาชิกใหม่", ["ใหม่ 1", "ใหม่ 2"]
    )


def test_openchat_check_handles_unreadable_state_folder(tmp_path, monkeypatch, capsys):
    orig_exists = car.Path.exists

    def deny_exists(self):
        if str(self).startswith(str(tmp_path)):
            raise PermissionError("permission denied")
        return orig_exists(self)

    monkeypatch.setattr(car.Path, "exists", deny_exists)
    assert car.main([*OPENCHAT, "--check"], state=tmp_path) == 0
    out = capsys.readouterr().out
    assert "READY" in out and "unreadable" in out


def test_raise_builds_red_and_amber_cards_with_timeouts_and_never_sends(monkeypatch, capsys):
    import subprocess
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="RUN-20261225-0900-abcd\n", stderr="")

    monkeypatch.setattr(car.subprocess, "run", fake_run)
    monkeypatch.setattr(car, "_run_winbox_job", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("winbox called")))

    from tools import ask_run
    long_name = "ลูกค้าชื่อยาวมากๆ " * 6
    cases = [
        (["raise", "oa", "--account=mooniex", f"--name={long_name}", "--after=เดิม", "--text=ข้อ 1", "--text=ข้อ 2", "--why=close case"], "red", "300", "ลูกค้าเห็นทันที"),
        (["raise", "openchat", "--group=BLACK LIQUIDITY", "--mention=สมาชิก", "--text=ตอบ", "--why=reply"], "red", "2700", "สมาชิกในกลุ่มเห็นทันที"),
        (["raise", "openchat-replace", "--group=BLACK LIQUIDITY", f"--unsend-key={OLD_KEY}", "--mention=สมาชิก", "--text=ใหม่", "--why=replace"], "red", "5400", "สมาชิกในกลุ่มเห็นทันที"),
        (["raise", "openchat", "--group=BLACK LIQUIDITY", "--mention=สมาชิก", "--text=ตอบ", "--check", "--why=check"], "amber", "2700", "ดูอย่างเดียว ไม่ส่ง"),
        (["raise", "posts", "--why=list old posts"], "amber", "300", "ดูอย่างเดียว ไม่ส่ง"),
    ]
    for argv, want_risk, want_timeout, want_impact in cases:
        assert car.main(argv) == 0
        assert capsys.readouterr().out.strip() == "RUN-20261225-0900-abcd"
        sent = calls[-1]
        assert sent[sent.index("--risk") + 1] == want_risk
        assert sent[sent.index("--timeout") + 1] == want_timeout
        for field in ("what", "does", "impact"):
            assert len(sent[sent.index(f"--{field}") + 1]) <= ask_run.BRIEF_LIMITS[field]
        assert sent[sent.index("--impact") + 1] == want_impact
        cmd = sent[sent.index("--command") + 1]
        if "--check" in argv:
            assert "--check" in cmd
        if "oa" in argv:
            assert "2 ข้อความ · อ่านเต็มในคำสั่งด้านล่าง" == sent[sent.index("--does") + 1]

    # --why with a line break must be refused (exit 2).
    assert car.main(["raise", "posts", "--why=line1\nline2"]) == 2
    assert car.main(["raise", "posts", "--why=line1\rline2"]) == 2


def test_posts_lists_earlier_openchat_posts_and_handles_permission_error(tmp_path, monkeypatch, capsys):
    import json
    d = tmp_path / OLD_KEY
    d.mkdir()
    (d / "message.txt").write_text("บรรทัด 1\nบรรทัด 2\n", encoding="utf-8")
    (d / "job.json").write_text(json.dumps({"mode": "post", "group": "BLACK LIQUIDITY"}), encoding="utf-8")

    assert car.main(["posts"], state=tmp_path) == 0
    out = capsys.readouterr().out
    assert OLD_KEY in out and "BLACK LIQUIDITY" in out and "bubbles=2" in out

    orig_iterdir = car.Path.iterdir

    def deny_iterdir(self):
        if self == tmp_path:
            raise PermissionError("denied")
        return orig_iterdir(self)

    monkeypatch.setattr(car.Path, "iterdir", deny_iterdir)
    assert car.main(["posts"], state=tmp_path) == 1
    assert "unreadable" in capsys.readouterr().out


