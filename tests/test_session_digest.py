"""tools/session_digest.py: what a successor reads, and what must never be in it."""
import json
import os
import shutil
import stat

import pytest

from tools import session_digest as sd

UUID = "11111111-2222-3333-4444-555555555555"
FAKE_SECRET = "Zx9" + "kQ7vLm2Rt8Wp4Ns6"      # not a real one


def user(content, **extra):
    return {"type": "user", "timestamp": "2026-12-23T10:00:00Z", "message": {"content": content}, **extra}


def assistant(*blocks, when="2026-12-23T10:01:00Z"):
    return {"type": "assistant", "timestamp": when, "message": {"content": list(blocks)}}


def text(value):
    return {"type": "text", "text": value}


@pytest.fixture
def no_scan(monkeypatch):
    monkeypatch.setattr(sd, "_gitleaks", lambda folder: [])


def digest(tmp_path, *recs, raw=b""):
    src = tmp_path / "t.jsonl"
    src.write_bytes("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs).encode() + raw)
    out = tmp_path / "handoff" / "d"
    info = sd.build(src, out)
    return info, {p.name: p.read_text(encoding="utf-8") for p in out.iterdir()}


def test_only_the_ceos_own_words_are_listed_as_theirs(tmp_path, no_scan):
    info, f = digest(
        tmp_path,
        user("ทำต่อได้เลย"),
        user([{"type": "tool_result", "tool_use_id": "x", "content": "TOOL OUTPUT"}]),
        user("[New message from CTO]"),
        user("caveat", isMeta=True),
        user("<command-name>/model</command-name>"),
        user("side", isSidechain=True),
        user("from a peer", origin={"kind": "peer"}),
        {"type": "attachment", "timestamp": "t", "attachment": {
            "type": "queued_command", "prompt": "typed while busy", "origin": {"kind": "human"}}},
        {"type": "attachment", "timestamp": "t", "attachment": {
            "type": "hook_success", "content": f"## Mailbox — 1\n{sd.CEO_RELAY}] from the phone"}},
        assistant(text("done"), {"type": "tool_use", "id": "a", "name": "Read", "input": {"p": "TOOL INPUT"}}))
    assert info["ceo"] == 3
    for said in ("ทำต่อได้เลย", "typed while busy", "from the phone"):
        assert said in f["ceo.md"]
    for other in ("New message", "caveat", "/model", "side", "from a peer"):
        assert other not in f["ceo.md"]
    assert "other session\nfrom a peer" in f["recent.md"] and "used: Read" in f["recent.md"]
    assert not any("TOOL" in body for body in f.values())


def test_cards_and_the_last_summary_are_kept(tmp_path, no_scan):
    call = {"type": "tool_use", "id": "c1", "name": "mcp__org__ask_ceo", "input": {}}
    _, f = digest(tmp_path,
                  user("old summary", isCompactSummary=True), user("new summary", isCompactSummary=True),
                  assistant(call),
                  user([{"type": "tool_result", "tool_use_id": "c1", "content": "Q-20261223-1032-b1e2: yes"}]))
    assert "Q-20261223-1032-b1e2: yes" in f["cards.md"]
    assert "new summary" in f["summary.md"] and "old summary" not in f["summary.md"]
    assert "summary" not in f["ceo.md"]


def test_a_huge_record_is_skipped_not_loaded(tmp_path, no_scan, monkeypatch):
    monkeypatch.setattr(sd, "LINE_MAX", 200)
    info, f = digest(tmp_path, user("x" * 1000), user("after"), raw=b'{"cut')
    assert info["skipped_long_records"] == 1 and info["ceo"] == 1 and "after" in f["ceo.md"]


@pytest.mark.parametrize("line", [f"the password: {FAKE_SECRET} ok", f"postgres://u:{FAKE_SECRET}@host/db"])
def test_a_secret_is_replaced_everywhere(tmp_path, no_scan, line):
    info, f = digest(tmp_path, user(line))
    assert info["redacted"] == 1 and sd.MASK in f["ceo.md"]
    assert not any(FAKE_SECRET in body for body in f.values())


def test_what_gitleaks_finds_is_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "_gitleaks", lambda d: [FAKE_SECRET] if FAKE_SECRET in (d / "ceo.md").read_text() else [])
    info, f = digest(tmp_path, user(f"use {FAKE_SECRET} here"))
    assert info["redacted"] == 1 and FAKE_SECRET not in f["ceo.md"] + f["recent.md"]


@pytest.mark.skipif(not shutil.which("gitleaks"), reason="gitleaks is not installed")
def test_the_real_gitleaks_finds_a_token(tmp_path):
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    info, f = digest(tmp_path, user(f"use {token} here"))
    assert info["redacted"] >= 1 and not any(token in body for body in f.values())


def test_a_card_answer_that_came_by_letter_is_kept(tmp_path, no_scan):
    read = {"type": "tool_use", "id": "r1", "name": "mcp__org__read_letter", "input": {}}
    _, f = digest(tmp_path,
                  {"type": "attachment", "attachment": {"type": "hook_success",
                                                        "content": "## Mailbox — 1\nQ-20261223-1032-b1e2 answered: yes"}},
                  {"type": "attachment", "attachment": {"type": "hook_success", "content": "recall Q-20261223-1032-aaaa"}},
                  assistant(read),
                  user([{"type": "tool_result", "tool_use_id": "r1", "content": f"{sd.CEO_RELAY}] a long order"}]))
    assert "b1e2 answered: yes" in f["cards.md"] and "aaaa" not in f["cards.md"]
    assert "a long order" in f["ceo.md"]


def test_only_the_newest_cards_are_for_reading(tmp_path, no_scan, monkeypatch):
    monkeypatch.setattr(sd, "CARDS_BYTES", 400)
    letters = [{"type": "attachment", "timestamp": f"2026-12-{d:02d}T10:00:00Z", "attachment": {
        "type": "hook_success", "content": f"## Mailbox — 1\nQ-202612{d:02d}-1032-b1e2: คำตอบ {d}"}} for d in range(10, 20)]
    _, f = digest(tmp_path, *letters)
    new, old = f["cards.md"], f["cards-older.md"]
    assert len(new.encode()) <= 400 and new.startswith("## 2026-12-") and "คำตอบ 19" in new and "คำตอบ 10" in old
    assert all((f"คำตอบ {d}" in new) != (f"คำตอบ {d}" in old) for d in range(10, 20))
    _, f = digest(tmp_path, letters[0])
    assert "cards-older.md" not in f


@pytest.mark.parametrize("scan", ["missing", "still there"])
def test_no_clean_scan_no_digest_and_the_old_one_stays(tmp_path, monkeypatch, scan):
    monkeypatch.setattr(sd, "_gitleaks", lambda folder: [])
    digest(tmp_path, user("first"))
    monkeypatch.undo()
    if scan == "missing":
        monkeypatch.setattr(sd.shutil, "which", lambda name: None)
    else:
        monkeypatch.setattr(sd, "_gitleaks", lambda folder: ["a secret split over two lines"])
    with pytest.raises(sd.DigestError):
        digest(tmp_path, user("second"))
    assert [p.name for p in (tmp_path / "handoff").iterdir()] == ["d"]
    assert "first" in (tmp_path / "handoff" / "d" / "ceo.md").read_text()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_only_the_owner_can_read_it(tmp_path, no_scan):
    digest(tmp_path, user("x"))
    out = tmp_path / "handoff" / "d"
    assert all(stat.S_IMODE(p.stat().st_mode) & 0o077 == 0 for p in [out, *out.iterdir()])


def test_the_transcript_is_the_recorded_one(tmp_path):
    locks, projects = tmp_path / "locks", tmp_path / "projects"
    (projects / "p").mkdir(parents=True)
    locks.mkdir()
    with pytest.raises(sd.DigestError):
        sd.find_transcript("cmo", "1a2b3c4d", locks, projects)
    (locks / "cmo-1a2b3c4d.uuid").write_text(UUID + "\n")
    with pytest.raises(sd.DigestError):
        sd.find_transcript("cmo", "1a2b3c4d", locks, projects)
    (projects / "p" / f"{UUID}.jsonl").write_text("{}\n")
    assert sd.find_transcript("cmo", "1a2b3c4d", locks, projects).stem == UUID
