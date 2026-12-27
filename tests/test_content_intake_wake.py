from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import content_intake_wake as ciw  # noqa: E402


def _folder(root: Path, name: str, text: str, images=(), *, extra_files=None) -> Path:
    f = root / name
    f.mkdir(parents=True, exist_ok=True)
    (f / "text.md").write_text(text + "\n", encoding="utf-8")
    (f / "meta.json").write_text(json.dumps({"images": list(images), "errors": []}), encoding="utf-8")
    for img in images:
        (f / img).write_bytes(b"fake-image-bytes")
    for fname, content in (extra_files or {}).items():
        (f / fname).write_bytes(content)
    (root / ".queue").mkdir(exist_ok=True)
    (root / ".queue" / f"{name}.json").write_text(json.dumps({"folder": str(f)}))
    return f


def test_one_letter_per_folder_copies_allowed_files_with_modes(tmp_path: Path) -> None:
    src_root = tmp_path / "inbox"
    dest_root = tmp_path / "work-intake"
    f = _folder(
        src_root,
        "20261202-0900-ev1",
        "ทองร่วง 2%",
        ["image-1.png", "image-2.jpg"],
        extra_files={"notes.exe": b"ignore-me"},
    )
    sent: list[tuple[str, str]] = []
    assert ciw.run(src_root, dest_root, sender=lambda s, b: sent.append((s, b)) or True) == 0
    assert len(sent) == 1
    subject, body = sent[0]
    dst = dest_root / "20261202-0900-ev1"
    assert subject == "#content: ทองร่วง 2%"
    # Letter carries the Work copy path, NOT the restricted inbox path.
    assert str(dst) in body
    assert str(src_root) not in body
    assert "image-1.png" in body and "image-2.jpg" in body
    # Only text.md + allowed images copied; meta.json and notes.exe excluded.
    assert sorted(p.name for p in dst.iterdir()) == ["image-1.png", "image-2.jpg", "text.md"]
    assert stat.S_IMODE(dst.stat().st_mode) == 0o750
    for p in dst.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) == 0o640
    # Source stays intact; queue marker removed.
    assert (f / "text.md").is_file() and (f / "meta.json").is_file() and (f / "image-1.png").is_file()
    assert not list((src_root / ".queue").iterdir())


def test_symlink_and_oversized_files_are_refused(tmp_path: Path) -> None:
    src_root = tmp_path / "inbox"
    dest_root = tmp_path / "work-intake"
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"SECRET")
    f = _folder(src_root, "20261228-sym", "check", ["image-1.png"])
    # Replace image-1.png with a symlink to secret outside the folder.
    (f / "image-1.png").unlink()
    os.symlink(secret, f / "image-1.png")

    res = ciw.copy_intake_files(f, dest_root)
    assert res["ok"] is False
    assert "image-1.png:symlink" in res["skipped"]
    dst = dest_root / "20261228-sym"
    assert not (dst / "image-1.png").exists()
    assert (dst / "text.md").is_file()

    # Run end-to-end: letter still goes and notes missing image.
    sent: list[tuple[str, str]] = []
    assert ciw.run(src_root, dest_root, sender=lambda s, b: sent.append((s, b)) or True) == 0
    assert len(sent) == 1
    assert "images missing: image-1.png:symlink" in sent[0][1]

    # Oversized file refused.
    big = src_root / "20261228-big"
    big.mkdir(parents=True)
    (big / "image-1.jpg").write_bytes(b"x" * 64)
    res_big = ciw.copy_intake_files(big, dest_root, max_file_bytes=16)
    assert res_big["ok"] is False
    assert "image-1.jpg:too_large" in res_big["skipped"]
    assert not (dest_root / "20261228-big" / "image-1.jpg").exists()


def test_copy_failure_still_sends_letter_saying_images_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src_root = tmp_path / "inbox"
    dest_root = tmp_path / "work-intake"
    _folder(src_root, "20261228-fail", "hello", ["image-1.webp"])

    def _boom(*_a, **_kw):
        raise PermissionError("disk read-only")

    monkeypatch.setattr(ciw, "copy_intake_files", _boom)
    sent: list[tuple[str, str]] = []
    assert ciw.run(src_root, dest_root, sender=lambda s, b: sent.append((s, b)) or True) == 0
    assert len(sent) == 1
    assert "copy failed" in sent[0][1]
    assert "images missing" in sent[0][1]
    assert str(src_root) not in sent[0][1]


def test_destination_inside_git_repo_is_refused(tmp_path: Path) -> None:
    src_root = tmp_path / "inbox"
    f = _folder(src_root, "20261228-git", "hello", ["image-1.png"])
    # Inside Agents-Core repo checkout -> ALWAYS refused (even if ignored).
    with pytest.raises(ValueError, match="git|repo"):
        ciw.copy_intake_files(f, ciw.ROOT / "state" / "should-not-copy")
    # Inside another git repo without .gitignore -> refused.
    other_repo = tmp_path / "other-repo"
    other_repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(other_repo)], check=True)
    with pytest.raises(ValueError, match="not ignored"):
        ciw.copy_intake_files(f, other_repo / "out")
    # Inside a git repo where the destination is explicitly git-ignored -> allowed,
    # and existing shared parent mode is NOT changed.
    (other_repo / ".gitignore").write_text("/Work/*\n", encoding="utf-8")
    work_dest = other_repo / "Work" / "content-intake"
    work_dest.mkdir(parents=True)
    os.chmod(work_dest, 0o755)
    res = ciw.copy_intake_files(f, work_dest)
    assert res["ok"] is True
    assert stat.S_IMODE(work_dest.stat().st_mode) == 0o755
    assert stat.S_IMODE((work_dest / "20261228-git").stat().st_mode) == 0o750


def test_failed_letter_moves_marker_to_retry_then_next_run_sends_it(tmp_path: Path) -> None:
    src_root = tmp_path / "inbox"
    dest_root = tmp_path / "work-intake"
    _folder(src_root, "a", "x")
    assert ciw.run(src_root, dest_root, sender=lambda s, b: False) == 1
    assert not list((src_root / ".queue").iterdir())
    assert len(list((src_root / ".retry").iterdir())) == 1
    sent: list[str] = []
    assert ciw.run(src_root, dest_root, sender=lambda s, b: sent.append(s) or True) == 0
    assert sent == ["#content: x"] and not list((src_root / ".retry").iterdir())


def test_letter_kind_is_message_not_order() -> None:
    src = inspect.getsource(ciw.send)
    assert 'kind="message"' in src and "order" not in src and '"system", "content-intake"' in src


def test_marker_outside_root_is_refused(tmp_path: Path) -> None:
    src_root = tmp_path / "inbox"
    (src_root / ".queue").mkdir(parents=True)
    (src_root / ".queue" / "x.json").write_text(json.dumps({"folder": "/etc"}))
    sent: list[str] = []
    assert ciw.run(src_root, tmp_path / "work-intake", sender=lambda s, b: sent.append(s) or True) == 1
    assert sent == []


def test_no_queue_is_quiet(tmp_path: Path) -> None:
    assert ciw.run(tmp_path / "missing", tmp_path / "work-intake", sender=lambda s, b: True) == 0
