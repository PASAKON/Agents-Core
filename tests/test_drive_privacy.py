"""A report may say "private" only when Drive itself says so, inherited sharing included."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tools import drive_privacy as dp

ME = {"type": "user", "role": "owner"}
EDITOR = {"type": "user", "role": "writer"}
LINK = {"type": "anyone", "role": "writer"}
NAME_ONLY = {"type": "anyone", "role": "reader", "view": "metadata"}     # a limited-access folder under an open one


def client(answers: dict):
    def api(url, params=None):
        assert "permissions(type,role,view)" in params["fields"]
        got = answers[url.rsplit("/", 1)[1]]
        if isinstance(got, BaseException):
            raise got
        return got
    ns = SimpleNamespace(DRIVE_FILES="fake://files", api=api)
    ns.s = ns
    return ns


@pytest.mark.parametrize("perms, shared, want", [
    ([ME], False, dp.OWNER),
    ([ME, EDITOR], True, dp.NAMED),
    ([ME, EDITOR, LINK], True, dp.OPEN),
    ([ME, {"type": "anyone", "role": "reader"}], True, dp.OPEN),
    ([ME, {"type": "domain", "role": "reader"}], True, dp.OPEN),
    ([ME, {"type": "robot", "role": "reader"}], True, dp.UNKNOWN),
    ([ME, EDITOR, NAME_ONLY], True, dp.NAMED),
    ([ME, NAME_ONLY], True, dp.NAMED),           # the name shows, so never "owner only"
    ([ME, NAME_ONLY], False, dp.NAMED),
    ([ME, NAME_ONLY, LINK], True, dp.OPEN),
    ([ME, {"type": "anyone", "role": "reader", "view": "published"}], True, dp.OPEN),
    ([NAME_ONLY], True, dp.UNKNOWN),
    ([ME], True, dp.UNKNOWN),      # Drive says shared but lists nobody: do not guess
    ([], False, dp.UNKNOWN),
    (None, False, dp.UNKNOWN),
    (["x"], False, dp.UNKNOWN),
])
def test_audience(perms, shared, want):
    assert dp.audience({"id": "a", "shared": shared, "permissions": perms}) == want


def test_one_open_file_fails_the_whole_check(capsys):
    c = client({"a": {"id": "a", "shared": False, "permissions": [ME]},
                "b": {"id": "b", "shared": True, "permissions": [ME, LINK]}})
    assert dp.main(["a"], client=c) == 0
    assert dp.main(["a", "b"], client=c) == 1
    assert dp.main(["--allow", "named", "a", "b"], client=c) == 1
    assert json.loads("{" + capsys.readouterr().out.rsplit("\n{", 1)[1])["private"] is False


def test_named_people_pass_only_when_allowed():
    c = client({"a": {"id": "a", "shared": True, "permissions": [ME, EDITOR]}})
    assert dp.main(["a"], client=c) == 1
    assert dp.main(["--allow", "named", "a"], client=c) == 0


@pytest.mark.parametrize("answer", [OSError("x"), SystemExit("x"), {}, None, {"id": "other", "shared": False,
                                                                            "permissions": [ME]}])
def test_a_file_that_cannot_be_read_fails(answer):
    assert dp.main(["--allow", "named", "a"], client=client({"a": answer})) == 1


def test_output_carries_no_address_or_name(capsys):
    person = {**EDITOR, "emailAddress": "someone@example.com", "displayName": "Someone"}
    dp.main(["a"], client=client({"a": {"id": "a", "name": "secret.mp4", "shared": True, "permissions": [ME, person]}}))
    out = capsys.readouterr().out
    assert "example.com" not in out and "Someone" not in out and "secret" not in out
