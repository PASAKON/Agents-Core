"""The names of org chats in Paseo (tools/paseo_names.py). Paseo is faked."""
from __future__ import annotations

import json
import subprocess

import pytest

from tools import paseo_names, paseo_ph

A, B = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"


class Paseo:
    def __init__(self):
        self.chats = [{"id": A, "name": "x", "workspaceId": "w1"}]
        self.spaces = [{"workspaceId": "w1", "name": "main", "isolation": "local", "cwd": "/opt/Core", "project": "Core"}]
        self.done, self.broken = [], ()

    def __call__(self, *args, timeout=20):
        if args[1] in self.broken:
            return None
        if args[1] == "ls":
            out = json.dumps(self.chats if args[0] == "agent" else self.spaces)
            return subprocess.CompletedProcess(args, 0, out, "")
        self.done.append(args)
        if args[:2] == ("agent", "archive"):
            self.chats = [c for c in self.chats if c["id"] != args[2]]
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.fixture
def paseo(monkeypatch, tmp_path):
    p = Paseo()
    monkeypatch.setattr(paseo_ph, "_run", p)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", tmp_path)
    monkeypatch.setattr(paseo_names, "_next", 0.0)
    monkeypatch.setattr(paseo_names, "_host", lambda: "contabo")
    (tmp_path / "cmo-e785343f.paseo").write_text(A)
    return p


def test_the_names_are_the_ones_every_other_session_has(paseo):
    assert paseo_names.clevel("cto") == "🌐 CTO (👨‍💻: Kavin)"
    assert paseo_names.clevel("cto", learning=True).startswith("🌐 CTO (👨‍💻: Kavin) — ")
    assert paseo_names.project_head("7cf00000", "cto", "Paseo") == "🌐 PH#7cf (CTO) - Paseo"


def test_give_names_the_chat_and_its_workspace(paseo):
    paseo_names.give(A, "N")
    assert paseo.done == [("agent", "update", A, "--name", "N"), ("workspace", "rename", "w1", "N")]


def test_a_shared_workspace_keeps_its_name_and_stays_open(paseo):
    paseo.chats.append({"id": B, "name": "y", "workspaceId": "w1"})
    paseo_names.give(A, "N")
    paseo_names.close(A)
    assert [a[0] for a in paseo.done] == ["agent", "agent"]


@pytest.mark.parametrize("broken", [("ls",), ("update",), ("rename",), ("archive",), ("ls", "update", "archive")])
def test_nothing_that_fails_stops_the_caller(paseo, broken):
    paseo.broken = broken
    paseo_names.give(A, "N")
    paseo_names.close(A)


def test_closing_a_room_closes_its_workspace(paseo):
    paseo_names.close(A, "--force")
    assert paseo.done == [("agent", "archive", A, "--force"), ("workspace", "archive", "w1")]


def test_a_workspace_with_a_worktree_of_its_own_stays(paseo):
    paseo.spaces[0]["isolation"] = "worktree"
    paseo_names.close(A)
    assert paseo.done == [("agent", "archive", A)]


@pytest.mark.parametrize("space, chat, title", [
    ("main", "🌐 CMO (x) — film", "🌐 CMO (x) — film"), ("Core", "CMO #e785343f", None), ("", "main", None),
    ("My CMO", "CMO #e785343f", "typed"), ("My CMO", "main", "typed")])
def test_the_sweep_names_only_what_has_no_name(paseo, space, chat, title):
    paseo.spaces[0]["name"], paseo.chats[0]["name"] = space, chat
    paseo_names.tick()
    renamed = [a[3] for a in paseo.done if a[0] == "workspace"]
    assert renamed == ([] if title == "typed" else [title or paseo_names.clevel("cmo")])
    paseo.done.clear()
    assert paseo_names.tick() == [] and not paseo.done      # at most once in ten minutes


def test_the_sweep_leaves_other_chats_alone(paseo, tmp_path):
    (tmp_path / "cmo-e785343f.paseo").write_text(B)
    paseo_names.tick()
    assert not paseo.done
