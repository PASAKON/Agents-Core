#!/usr/bin/env python3
"""Wake the CMO for each `#content` message the CEO posted (CEO ruling 2, 1 Dec 2026).

The SomPong inbox saves `#content <text>` (+0-2 images) to
`/var/lib/sompong-inbox/content-intake/<ts>-<event_id>/` and drops a marker in `.queue/`.
`content-intake-wake.path` starts this tool when a marker appears.

Because the CMO room's folder guard refuses `/var/lib/sompong-inbox/content-intake/`,
this tool copies ONLY that message's own regular files (`image-*.jpg/png/webp`, `text.md`;
never `meta.json`, never symlinks, size-capped) into
`/opt/MoonieXHQ/Work/content-intake/<same folder name>/` (dir `0750`, files `0640`),
leaves the source untouched, and puts the Work copy path in the letter. If copying fails,
the letter still goes with an explicit note that images/files are missing.

Kind is `message`: `order` is the CEO's, only relay_to_session makes one (send_to_cxo refuses it;
both CEO #content tests on 1-2 Dec failed that way).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
QUEUE_ROOT = Path("/var/lib/sompong-inbox/content-intake")
WORK_ROOT = Path("/opt/MoonieXHQ/Work/content-intake")
MAX_TEXT = 1500
MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MiB per file
_ALLOWED_IMAGE_RE = re.compile(r"^image-[A-Za-z0-9._-]+\.(?:jpg|png|webp)$", re.IGNORECASE)
_SAFE_FOLDER_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _is_allowed_filename(name: str) -> bool:
    if not name or name in (".", "..") or ".." in name:
        return False
    if name == "text.md":
        return True
    return bool(_ALLOWED_IMAGE_RE.fullmatch(name))


def _assert_dest_outside_git(dest_root: Path) -> None:
    """Refuse destinations inside the repo checkout or any non-ignored git working tree."""
    try:
        resolved = dest_root.resolve()
    except OSError:
        resolved = dest_root
    repo_resolved = ROOT.resolve()
    try:
        resolved.relative_to(repo_resolved)
        raise ValueError(f"destination must not be inside repo checkout: {dest_root}")
    except ValueError as exc:
        if "inside repo checkout" in str(exc):
            raise
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            # Allow only paths explicitly ignored by git (e.g., /opt/MoonieXHQ/Work/*).
            rel = str(resolved.relative_to(parent)) if resolved != parent else "."
            chk = subprocess.run(
                ["git", "-C", str(parent), "check-ignore", "-q", "--", rel],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if chk.returncode == 0:
                return
            raise ValueError(f"destination is inside a git repository and not ignored: {dest_root}")


def _read_regular_text(path: Path, *, max_bytes: int = MAX_FILE_BYTES) -> str:
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return ""
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
        try:
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read(max_bytes).strip()
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
    except OSError:
        return ""


def _copy_regular_file(src: Path, dst: Path, *, max_bytes: int = MAX_FILE_BYTES) -> None:
    st = os.lstat(src)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError("symlink refused")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file")
    if st.st_size > max_bytes:
        raise ValueError(f"file exceeds size cap ({st.st_size} > {max_bytes})")

    src_fd = os.open(src, os.O_RDONLY | _O_NOFOLLOW)
    tmp = dst.with_name(f".{dst.name}.tmp")
    total = 0
    try:
        with os.fdopen(src_fd, "rb") as rf:
            dst_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_NOFOLLOW, 0o640)
            try:
                with os.fdopen(dst_fd, "wb") as wf:
                    while True:
                        chunk = rf.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(f"file exceeds size cap while reading (> {max_bytes})")
                        wf.write(chunk)
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        os.chmod(tmp, 0o640)
        os.replace(tmp, dst)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def copy_intake_files(
    src_folder: Path,
    dest_root: Path = WORK_ROOT,
    *,
    max_file_bytes: int = MAX_FILE_BYTES,
) -> dict[str, Any]:
    """Copy only `image-*.jpg/png/webp` and `text.md` (regular files, no symlinks, size-capped)
    from `src_folder` into `dest_root/<folder.name>/` (dir 0750, files 0640).
    Leaves source untouched. Never writes into a git repository.
    """
    _assert_dest_outside_git(dest_root)
    src_st = os.lstat(src_folder)
    if stat.S_ISLNK(src_st.st_mode) or not stat.S_ISDIR(src_st.st_mode):
        raise ValueError("source folder must be a real directory (not a symlink)")
    name = src_folder.name
    if not _SAFE_FOLDER_NAME_RE.fullmatch(name) or name in (".", ".."):
        raise ValueError(f"unsafe folder name: {name!r}")

    # Never chmod an existing dest_root (e.g. shared /opt/MoonieXHQ/Work/content-intake).
    dest_root.mkdir(parents=True, exist_ok=True)
    dest_dir = dest_root / name
    if dest_dir.exists() and dest_dir.is_symlink():
        raise ValueError("destination folder is a symlink")
    dest_dir.mkdir(exist_ok=True)
    os.chmod(dest_dir, 0o750)

    copied_images: list[str] = []
    copied_text = False
    skipped: list[str] = []

    for entry in sorted(src_folder.iterdir()):
        if not _is_allowed_filename(entry.name):
            continue
        try:
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode):
                skipped.append(f"{entry.name}:symlink")
                continue
            if not stat.S_ISREG(st.st_mode):
                skipped.append(f"{entry.name}:not_regular_file")
                continue
            if st.st_size > max_file_bytes:
                skipped.append(f"{entry.name}:too_large")
                continue
            _copy_regular_file(entry, dest_dir / entry.name, max_bytes=max_file_bytes)
            if entry.name == "text.md":
                copied_text = True
            else:
                copied_images.append(entry.name)
        except Exception as exc:  # noqa: BLE001 -- record per-file failure and continue
            skipped.append(f"{entry.name}:{type(exc).__name__}")

    return {
        "ok": len(skipped) == 0,
        "dest_dir": dest_dir,
        "copied_images": copied_images,
        "copied_text": copied_text,
        "skipped": skipped,
        "error": None if not skipped else f"skipped {len(skipped)} file(s)",
    }


def letter_for(folder: Path, *, copy_result: dict[str, Any] | None = None) -> tuple[str, str]:
    text = _read_regular_text(folder / "text.md") if (folder / "text.md").exists() else ""
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    meta_images = [str(i) for i in (meta.get("images") or ())]
    meta_errors = meta.get("errors") or []
    first = " ".join(text.split())[:60]

    if copy_result is None:
        folder_line = f"Folder: {folder}"
        images_line = (
            f"Images: {', '.join(meta_images) if meta_images else 'none'}"
            + (f" (failed: {len(meta_errors)})" if meta_errors else "")
        )
    elif copy_result.get("dest_dir") is not None:
        copied_images = list(copy_result.get("copied_images") or ())
        skipped = list(copy_result.get("skipped") or ())
        folder_line = f"Folder: {copy_result['dest_dir']}"
        notes: list[str] = []
        if meta_errors:
            notes.append(f"failed: {len(meta_errors)}")
        if skipped:
            notes.append(f"images missing: {', '.join(skipped)}")
        elif meta_images and len(copied_images) < len(meta_images):
            missing = [img for img in meta_images if img not in copied_images]
            if missing:
                notes.append(f"images missing: {', '.join(missing)}")
        images_line = (
            f"Images: {', '.join(copied_images) if copied_images else 'none'}"
            + (f" ({'; '.join(notes)})" if notes else "")
        )
    else:
        err_kind = str(copy_result.get("error") or "copy_error")
        folder_line = f"Folder: (copy failed: {err_kind}; files missing)"
        images_line = "Images: none (images missing: copy failed)"

    lines = [
        "CEO sent #content on Telegram (CEO ruling 2, 1 Dec 2026: it comes to you, not SomPong).",
        folder_line,
        images_line,
        "Text:",
        text[:MAX_TEXT] + (" ...(cut, full text in text.md)" if len(text) > MAX_TEXT else ""),
    ]
    return f"#content: {first}" if first else "#content (images only)", "\n".join(lines)


def send(subject: str, body: str) -> bool:
    """One `message` letter to the live CMO session, then a pane wake. Sent as
    `system/content-intake` like disk_steward and portfolio_watch: a systemd unit has no
    org identity, so send_to_cxo refuses it (CEO album test, 2 Dec 01:26 TH)."""
    sys.path.insert(0, str(ROOT))
    from lib import mailbox
    from tools import agent_transport, mail_wake
    sid = agent_transport._active_session_id("cmo")
    if not sid:
        print("no live CMO session")
        return False
    try:
        mailbox.send("cmo", sid, body, "system", "content-intake", kind="message", subject=subject)
    except Exception as err:  # noqa: BLE001
        print(f"letter not written: {type(err).__name__}")
        return False
    mail_wake.wake(f"cmo-{sid}", "CONTENT-INTAKE")
    return True


def run(
    root: Path = QUEUE_ROOT,
    dest_root: Path = WORK_ROOT,
    sender=send,
    dry: bool = False,
) -> int:
    queue, retry = root / ".queue", root / ".retry"
    markers = sorted([*queue.glob("*.json"), *retry.glob("*.json")])
    if not markers:
        return 0
    rc = 0
    for marker in markers:
        try:
            folder = Path(json.loads(marker.read_text(encoding="utf-8"))["folder"])
        except (OSError, ValueError, KeyError):
            print(f"bad marker {marker.name}")
            rc = 1
            continue
        if folder.parent.resolve() != root.resolve() or not folder.is_dir():
            print(f"marker {marker.name} points outside the intake folder; skipped")
            rc = 1
            continue
        if dry:
            subject, _body = letter_for(folder)
            print(f"DRY {folder.name}: {subject}")
            continue
        try:
            copy_result = copy_intake_files(folder, dest_root)
        except Exception as err:  # noqa: BLE001 -- copy failure MUST NOT stop the letter
            print(f"copy failed for {folder.name}: {type(err).__name__}")
            copy_result = {
                "ok": False,
                "dest_dir": None,
                "copied_images": [],
                "copied_text": False,
                "skipped": [],
                "error": type(err).__name__,
            }
        subject, body = letter_for(folder, copy_result=copy_result)
        if sender(subject, body):
            marker.unlink()
            print(f"cmo woken for {folder.name}")
        else:
            if marker.parent != retry:
                retry.mkdir(exist_ok=True)
                marker.replace(retry / marker.name)
            print(f"letter failed for {folder.name}; marker in .retry")
            rc = 1
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=QUEUE_ROOT)
    ap.add_argument("--dest-root", type=Path, default=WORK_ROOT)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    return run(args.root, args.dest_root, dry=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
