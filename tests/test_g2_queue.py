import json
import types

import pytest

from tools import g2_queue as q


@pytest.fixture
def box(tmp_path, monkeypatch):
    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "a b.mp4").write_bytes(b"x")
    monkeypatch.setattr(q, "WORK", tmp_path / "work")
    monkeypatch.setattr(q, "CLIP_ROOTS", [clips])
    monkeypatch.setattr(q, "RETENTION_DIRS", [tmp_path])
    return clips


def add(*a):
    return q.main(["add", "--by", "cmo", *a])


def inbox():
    return sorted((q.WORK / "queue" / "inbox").glob("*.json"))


def test_add_queues_a_clean_name(box):
    assert add("--clip", str(box / "a b.mp4")) == 0
    assert json.loads(inbox()[0].read_text())["name"] == "a-b"


@pytest.mark.parametrize("extra", [["--name", "../x"], ["--video-id", "--local"[2:] + ";rm"]])
def test_add_refuses_bad_input(box, extra):
    assert add("--clip", str(box / "a b.mp4"), *extra) == 2


def test_add_refuses_a_clip_outside_the_roots(box, tmp_path):
    (tmp_path / "s.mp4").write_bytes(b"x")
    (box / "link.mp4").symlink_to(tmp_path / "s.mp4")
    assert add("--clip", str(tmp_path / "s.mp4")) == 2
    assert add("--clip", str(box / "link.mp4")) == 2


@pytest.mark.parametrize("rc,state", [(0, "done"), (1, "failed")])
def test_run_one_records_and_tells_the_room(box, rc, state):
    add("--clip", str(box / "a b.mp4"))
    sent, seen = [], []

    def runner(cmd, **kw):
        seen.append(cmd)
        kw["stdout"].write("boom\n")
        return types.SimpleNamespace(returncode=rc)

    assert q.run_one(inbox()[0], send=lambda *a: sent.append(a), runner=runner) is (rc == 0)
    assert "--skip-ocr" in seen[0] and "none_external" in seen[0]
    assert not inbox() and len(list((q.WORK / "queue" / state).glob("*.json"))) == 1
    assert sent[0][0] == "cmo" and ("boom" in sent[0][2]) is (rc == 1)


@pytest.mark.parametrize("flag,skip", [("--text", "--skip-ocr"), ("--speech", "--skip-speech")])
def test_slow_parts_run_only_on_request(box, flag, skip):
    add("--clip", str(box / "a b.mp4"))
    job = json.loads(inbox()[0].read_text())
    assert skip in q.command(q.check(job))
    assert skip not in q.command(q.check({**job, flag[2:]: True}))


def test_runner_refuses_a_hand_written_job(box):
    p = q.WORK / "queue" / "inbox" / "1.json"
    q._write(p, {"clip": "/etc/passwd", "by": "cgo", "name": "x"})
    ran = []
    assert q.run_one(p, send=lambda *a: None, runner=lambda *a, **k: ran.append(a)) is False
    assert not ran


def test_retention_pull_is_the_newest_with_the_video(box, tmp_path):
    for day, vid in (("2026-12-25", "7"), ("2026-12-26", "7"), ("2026-12-27", "8")):
        (tmp_path / f"pull-{day}.json").write_text(json.dumps({"videos": [{"video_id": vid}]}))
    assert q.find_pull("7").name == "pull-2026-12-26.json"
    assert q.find_pull("9") is None
