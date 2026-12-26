"""Where a TikTok warning and a DM escalation go: LUNAR_COO_BOX, and `coo` never reaches an AGY room."""
from __future__ import annotations

import subprocess

import pytest

from tools import bl_comment_reply as m
from tools.bl_dm import cli


class FakePage:
    def __init__(self, url):
        self.url, self.visited = url, []

    def goto(self, url, **_kw):
        self.visited.append(url)


@pytest.fixture
def sent(monkeypatch):
    out: dict[str, list] = {"agy": [], "local": []}

    def run(cmd, *_a, **_kw):
        out["agy"].append(cmd[-2])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def local(text, **kw):
        out["local"].append(kw.get("explicit_recipient"))
        return {"delivered": True}

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(cli, "deliver_coo_escalation_alert", local)
    monkeypatch.delenv("LUNAR_COO_BOX", raising=False)
    return out


def test_the_warning_follows_the_environment(sent, monkeypatch):
    monkeypatch.setenv("LUNAR_COO_BOX", "contabo:project_head-synthcoo1")
    assert m.notify_coo_tiktok_warning(account="synthetic", warning_text="synthetic warning")
    assert sent == {"agy": ["contabo:project_head-synthcoo1"], "local": []}


def test_coo_means_the_local_mailbox_never_an_agy_room(sent, monkeypatch):
    monkeypatch.setenv("LUNAR_COO_BOX", "coo")
    assert m.notify_coo_tiktok_warning(account="synthetic", warning_text="synthetic warning")
    assert sent == {"agy": [], "local": ["coo"]}


def test_the_dm_recipient_follows_the_same_variable():
    assert cli.resolve_coo_recipient(env={"LUNAR_COO_BOX": "coo"}, allow_remote_scan=False) == ("coo", None)


@pytest.mark.parametrize("url,visited", [
    ("https://www.tiktok.com/@synthetic/video/123", ["about:blank#bl-comments"]),
    ("https://www.tiktok.com/tiktokstudio/comment", ["about:blank#bl-comments"]),
    ("https://www.tiktok.com/messages", []),          # another job's tab is left alone
])
def test_closing_the_driver_parks_a_busy_tab(url, visited):
    drv = m.StudioDriver.__new__(m.StudioDriver)
    drv.page, drv._listening, drv._pw = FakePage(url), False, None
    drv.close()
    assert drv.page.visited == visited
