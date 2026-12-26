"""tools/paseo_limit.py: a session in Paseo goes on after Claude's usage limit. Paseo is faked."""
import json
import os

import pytest

from tests.test_paseo_ph import AID, fake, locks  # noqa: F401 (fixtures)
from tools import paseo_limit

CONVERSATION = "99999999-2222-3333-4444-555555555555"
RESET = 1_798_023_600
LATER = RESET + 120


def limit(uuid="e1", resets=RESET, **extra):
    # The shape claude 2.1.356 writes, shortened.
    return {"type": "assistant", "isSidechain": False, "uuid": uuid, "error": "rate_limit", "isApiErrorMessage": True,
            "quotaLimits": {"status": "rejected", "resetsAt": resets, "rateLimitType": "five_hour"},
            "message": {"content": [{"type": "text", "text": "You've hit your 5-hour limit"}]}, **extra}


ANSWER = {"type": "assistant", "isSidechain": False, "uuid": "a1", "message": {"content": []}}
USER = {"type": "user", "uuid": "u1", "message": {"content": "a wait ended"}}


@pytest.fixture
def room(fake, locks, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    folder = tmp_path / "claude" / "projects" / "-opt-x"
    folder.mkdir(parents=True)

    class Room:
        calls = fake.calls

        def add(self, *entries, sid="e785343f", conversation=CONVERSATION):
            (locks / f"cmo-{sid}.paseo").write_text(AID)
            (locks / f"cmo-{sid}.uuid").write_text(conversation + "\n")
            with open(folder / f"{conversation}.jsonl", "a") as fh:
                fh.writelines(json.dumps(e) + "\n" for e in entries)

        def state(self, **kw):
            fake.answers["inspect"] = (0, json.dumps({"Provider": "claude", "Status": "idle", "Archived": False, **kw}), "")

        def sent(self):
            return [c for c in fake.calls if c[1] == "send"]

    r = Room()
    r.state()
    return r


def test_it_is_woken_once_after_the_reset(room, locks):  # noqa: F811
    room.add(ANSWER, limit())
    assert paseo_limit.tick(now=RESET - 600) == [] and room.calls == []      # no question to Paseo either
    assert paseo_limit.tick(now=LATER) == ["cmo-e785343f"]
    assert "usage limit" in room.sent()[0][-1]
    assert paseo_limit.tick(now=LATER + 86400) == [] and len(room.sent()) == 1


def test_the_coo_is_never_woken_with_untagged_text(room, locks):  # noqa: F811
    room.add(ANSWER, limit())
    for end in ("paseo", "uuid"):
        (locks / f"cmo-e785343f.{end}").rename(locks / f"coo-e785343f.{end}")
    assert paseo_limit.tick(now=LATER) == [] and room.calls == []


def test_messages_nobody_answered_do_not_hide_the_stop(room):
    room.add(limit(), USER, {"type": "system", "subtype": "turn_duration"})
    assert paseo_limit.tick(now=LATER) == ["cmo-e785343f"]


@pytest.mark.parametrize("entries", [
    [limit(), ANSWER],                                          # it went on by itself or was woken by a letter
    [ANSWER],
    [limit(), {**ANSWER, "isSidechain": True}, ANSWER],
    [{**limit(), "error": "overloaded"}],
    [{**limit(), "quotaLimits": None}],
    [],
])
def test_a_session_that_did_not_stop_on_a_limit_is_left_alone(room, entries):
    room.add(*entries)
    assert paseo_limit.tick(now=LATER) == [] and room.calls == []


@pytest.mark.parametrize("state", [{"Provider": "antigravity"}, {"Status": "running"}, {"Archived": True}])
def test_another_ai_a_running_or_a_closed_chat_is_left_alone(room, state):
    room.add(limit())
    room.state(**state)
    assert paseo_limit.tick(now=LATER) == [] and room.sent() == []


def test_a_message_paseo_did_not_take_is_sent_again(room, fake):  # noqa: F811
    room.add(limit())
    fake.answers["send"] = (1, "", "no")
    assert paseo_limit.tick(now=LATER) == []
    fake.answers["send"] = (0, "", "")
    assert paseo_limit.tick(now=LATER) == ["cmo-e785343f"]


def test_the_next_limit_wakes_again_but_never_in_a_loop(room, locks):  # noqa: F811
    room.add(limit())
    assert paseo_limit.tick(now=LATER)
    os.utime(locks / "cmo-e785343f.limit-told", (LATER, LATER))
    room.add(limit("e2"))                                       # stopped again, with a reset time in the past
    assert paseo_limit.tick(now=LATER + 300) == []
    assert paseo_limit.tick(now=LATER + 1000) == ["cmo-e785343f"]


def test_one_at_a_time_and_a_broken_one_hides_nobody(room, locks):  # noqa: F811
    other = "88888888-2222-3333-4444-555555555555"
    room.add(limit())
    room.add(limit(), sid="f0000000", conversation=other)
    (locks / "cmo-00000000.paseo").write_text(AID)
    (locks / "cmo-00000000.uuid").mkdir()
    assert paseo_limit.tick(now=LATER) == ["cmo-e785343f"]
    assert paseo_limit.tick(now=LATER) == ["cmo-f0000000"]
