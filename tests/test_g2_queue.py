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


def test_write_sets_0644_and_read_refuses_symlinks(tmp_path):
    import os
    import stat

    target = tmp_path / "inbox" / "job.json"
    q._write(target, {"ok": True, "name": "test"})
    mode = stat.S_IMODE(os.stat(target).st_mode)
    assert mode == 0o644
    assert q._read(target) == {"ok": True, "name": "test"}

    # _read must refuse symlinks (O_NOFOLLOW)
    sym = tmp_path / "inbox" / "link.json"
    sym.symlink_to(target)
    with pytest.raises(OSError):
        q._read(sym)

    # _write must refuse symlinked parent directory (O_DIRECTORY | O_NOFOLLOW)
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(OSError):
        q._write(sym_dir / "escape.json", {"x": 1})
    assert not (real_dir / "escape.json").exists()

    # _write must refuse replacing through a symlinked directory, and create 0o3775/0o2755 dirs on main
    assert stat.S_ISREG(os.stat(target).st_mode)


def test_main_sets_queue_dir_modes(box):
    import os
    import stat

    assert add("--clip", str(box / "a b.mp4")) == 0
    assert stat.S_IMODE(os.stat(q.WORK / "queue" / "inbox").st_mode) == 0o3775
    for sub_name in ("done", "failed", "logs"):
        assert stat.S_IMODE(os.stat(q.WORK / "queue" / sub_name).st_mode) == 0o2755
    assert stat.S_IMODE(os.stat(inbox()[0]).st_mode) == 0o644


@pytest.mark.parametrize("by,rc,expect_acl", [("coo", 0, True), ("coo", 1, False), ("cmo", 0, False)])
def test_coo_transcribe_acl_runs_only_on_success(box, by, rc, expect_acl):
    assert q.main(["add", "--by", by, "--url", "https://www.tiktok.com/@x/video/123", "--name", "vid-acl"]) == 0
    out_dir = q.WORK / "transcripts" / "vid-acl"
    acl_calls, sent = [], []

    def runner(cmd, **kw):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "transcript.md").write_text("ok\n", encoding="utf-8")
        return types.SimpleNamespace(returncode=rc)

    def acl_runner(cmd, **kw):
        acl_calls.append(cmd)
        assert not sent, "ACL must be applied before notifying COO"
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    ok = q.run_one(inbox()[0], send=lambda *a: sent.append(a), runner=runner, acl_runner=acl_runner)
    assert ok is (rc == 0)
    if expect_acl:
        assert acl_calls == [["setfacl", "-R", "-m", "u:sompong:rX", str(out_dir)]]
    else:
        assert acl_calls == []


@pytest.mark.parametrize("mode", ["nonzero", "missing_bin"])
def test_coo_acl_failure_logs_without_failing_job(box, mode, capsys):
    assert q.main(["add", "--by", "coo", "--url", "https://www.tiktok.com/@x/video/456", "--name", "vid-fail"]) == 0
    out_dir = q.WORK / "transcripts" / "vid-fail"
    sent = []

    def runner(cmd, **kw):
        out_dir.mkdir(parents=True, exist_ok=True)
        return types.SimpleNamespace(returncode=0)

    def acl_runner(cmd, **kw):
        if mode == "missing_bin":
            raise FileNotFoundError("setfacl")
        return types.SimpleNamespace(returncode=1, stdout="", stderr="operation not supported")

    ok = q.run_one(inbox()[0], send=lambda *a: sent.append(a), runner=runner, acl_runner=acl_runner)
    assert ok is True
    assert len(list((q.WORK / "queue" / "done").glob("*.json"))) == 1
    assert sent and sent[0][0] == "coo"
    captured = capsys.readouterr().out
    assert "ACL grant failed" in captured


def test_coo_acl_skips_symlink_dir(box, tmp_path, capsys):
    assert q.main(["add", "--by", "coo", "--url", "https://www.tiktok.com/@x/video/789", "--name", "vid-sym"]) == 0
    real_dir = tmp_path / "elsewhere"
    real_dir.mkdir()
    out_dir = q.WORK / "transcripts" / "vid-sym"
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    out_dir.symlink_to(real_dir)
    acl_calls = []

    def runner(cmd, **kw):
        return types.SimpleNamespace(returncode=0)

    ok = q.run_one(inbox()[0], send=lambda *a: None, runner=runner, acl_runner=lambda cmd, **kw: acl_calls.append(cmd))
    assert ok is True
    assert acl_calls == []
    assert "ACL skipped" in capsys.readouterr().out
