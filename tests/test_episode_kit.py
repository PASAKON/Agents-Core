"""tools/episode_kit.py deletion guards.

Nothing is deleted by the tool here: shutil.rmtree is replaced by a recorder for every
test. Drive is a fake, HOME is tmp_path, nothing leaves the machine.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tools import episode_kit as ek  # noqa: E402


class FakeDrive:
    DRIVE_FILES = "fake://files"

    def __init__(self) -> None:
        self.files: dict = {}  # id -> {id, name, parent, md5Checksum, size}
        self.corrupt: set = set()  # names whose read-back md5 is wrong
        self.fail: set = set()  # names whose upload raises
        self.s = self

    def _add(self, name: str, parent: str, data: bytes) -> dict:
        fid = f"id{len(self.files)}"
        self.files[fid] = {"id": fid, "name": name, "parent": parent,
                           "md5Checksum": hashlib.md5(data).hexdigest(), "size": str(len(data))}
        return self.files[fid]

    def mkfolder(self, parent: str, name: str):
        return f"{parent}/{name}", True

    def ls(self, parent: str) -> list:
        return [dict(f) for f in self.files.values() if f["parent"] == parent]

    def upload_stream(self, path: str, name: str, parent: str):
        if name in self.fail:
            raise SystemExit(f"upload failed {name}")
        return dict(self._add(name, parent, Path(path).read_bytes())), True

    def api(self, url: str, params=None) -> dict:
        got = dict(self.files[url.rsplit("/", 1)[1]])
        if got["name"] in self.corrupt:
            got["md5Checksum"] = "0" * 32
        return got


@pytest.fixture(autouse=True)
def removed(monkeypatch) -> list:
    """What the tool asked to delete. The real rmtree is never called by it."""
    calls: list = []
    # Only the tool's own name is swapped, so tempfile still cleans its scratch folders.
    monkeypatch.setattr(ek, "shutil", SimpleNamespace(rmtree=lambda path, *a, **k: calls.append(Path(path))))
    return calls


@pytest.fixture
def drive(tmp_path: Path, monkeypatch) -> FakeDrive:
    fake = FakeDrive()
    monkeypatch.setattr(ek, "_load_drive_client", lambda: fake)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return fake


def work_folder(tmp_path: Path) -> Path:
    work = tmp_path / "Work" / "EP1"
    for rel, text in {"final.mp4": "final", "kit/render.py": "code",
                      "frames/0001.png": "cache", ".DS_Store": "x"}.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
    return work


def archive(work: Path, **kw) -> int:
    values = dict(drive_episode="EP", kit_file=None, pack_dir=[f"{work / 'kit'}:kit"],
                  pack_name="plates.tar.gz", max_member_mb=80, build_cmd=None, shared_assets_json=None,
                  audio_file=None, draft_file=None, final_file=[str(work / "final.mp4")],
                  clean_local=[str(work)])
    values.update(kw)
    return ek.cmd_archive(argparse.Namespace(**values))


def test_a_fully_archived_folder_is_cleaned(drive, removed, tmp_path: Path) -> None:
    work = work_folder(tmp_path)
    assert archive(work) == 0
    assert removed == [work.resolve()]


@pytest.mark.parametrize("rel", ["voice.wav", "out/take.mp4", "renders/final2.mp4", "kit/out/plate.png"])
def test_one_file_without_a_drive_copy_stops_the_deletion(drive, removed, tmp_path: Path, rel: str) -> None:
    work = work_folder(tmp_path)
    (work / rel).parent.mkdir(parents=True, exist_ok=True)
    (work / rel).write_text("only here")
    with pytest.raises(RuntimeError, match="Nothing was deleted"):
        archive(work)
    assert removed == []


def test_nothing_uploaded_means_nothing_deleted(drive, removed, tmp_path: Path) -> None:
    work = work_folder(tmp_path)
    with pytest.raises(RuntimeError, match="Nothing was deleted"):
        archive(work, pack_dir=None, final_file=None)
    assert removed == []


@pytest.mark.parametrize("name", ["final.mp4", "plates.tar.gz", "plates.manifest.json"])
@pytest.mark.parametrize("how", ["corrupt", "fail"])
def test_a_wrong_read_back_or_a_failed_upload_stops_the_deletion(
        drive, removed, tmp_path: Path, name: str, how: str) -> None:
    work = work_folder(tmp_path)
    getattr(drive, how).add(name)
    with pytest.raises((RuntimeError, SystemExit)):
        archive(work)
    assert removed == []


def test_reusing_a_versioned_object_is_read_back_too(drive, removed, tmp_path: Path) -> None:
    work = work_folder(tmp_path)
    drive._add("final.mp4", "EP/Finals", b"older")
    drive._add("final_v2.mp4", "EP/Finals", b"final")
    drive.corrupt.add("final_v2.mp4")
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        archive(work)
    assert removed == []


def test_the_guard_refuses_protected_and_odd_targets(tmp_path: Path, monkeypatch) -> None:
    """guard_clean_target only reads; no protected path is ever given to the archive command."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    work = work_folder(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(work)
    repo = Path(ek.__file__).resolve().parents[1]
    for target in ("/", "/Users", str(home), str(tmp_path), str(link), str(work / "final.mp4"), str(repo)):
        with pytest.raises(RuntimeError, match="unsafe"):
            ek.guard_clean_target(target)
    assert ek.guard_clean_target(str(work)) == work.resolve()


def test_a_git_checkout_is_never_cleaned_and_one_bad_target_keeps_them_all(
        drive, removed, tmp_path: Path) -> None:
    work = work_folder(tmp_path)
    repo = tmp_path / "Work" / "repo"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="git checkout"):
        archive(work, clean_local=[str(work), str(repo)])
    assert removed == []


def test_pull_keeps_a_different_local_file(tmp_path: Path) -> None:
    dest, new = tmp_path / "beats.json", tmp_path / "new"
    dest.write_text("my edit")
    new.write_text("from drive")
    ek.place_keeping_local(new, dest)
    assert dest.read_text() == "from drive"
    assert (tmp_path / "beats.json.local-1").read_text() == "my edit"


def test_split_spec_keeps_a_windows_drive_letter() -> None:
    assert ek.split_spec(r"C:\ep\a.mp4:b.mp4") == (r"C:\ep\a.mp4", "b.mp4")
    assert ek.split_spec("/x/a.mp4:b.mp4") == ("/x/a.mp4", "b.mp4")
    assert ek.split_spec("/x/a.mp4") == ("/x/a.mp4", "a.mp4")


@pytest.mark.parametrize("kinds, warned", [(["user"], False), (["user", "anyone"], True), (None, True)])
def test_archive_says_when_the_files_are_not_private(tmp_path, drive, monkeypatch, capsys, kinds, warned):
    plain = drive.api

    def api(url, params=None):
        got = plain(url, params)
        if "permissions" in (params or {}).get("fields", "") and kinds is not None:
            got["shared"] = len(kinds) > 1
            got["permissions"] = [{"type": k, "role": "owner" if k == "user" else "writer"} for k in kinds]
        return got

    monkeypatch.setattr(drive, "api", api)
    assert archive(work_folder(tmp_path)) == 0
    assert ("NOT PRIVATE" in capsys.readouterr().out) is warned
