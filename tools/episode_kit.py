#!/usr/bin/env python3
"""episode_kit.py — Cross-host Google Drive Editable Edit Kit archiver, puller, and env helper.

Implements CEO ruling Q-20261213-1754-0163 (co-designed by MYPASAKON & BLACK LIQUIDITY):
  1. Standard 4-subfolder per-episode layout under ALL DRAFT/<CHANNEL>/<Episode>/:
       - Audio/      (raw voice, approved master, transcript/cues/EDL, voice-takes.tar.gz)
       - AI Drafts/  (paid lipsync takes, episode-specific screen captures)
       - Edit Kit/   (portable render code, Pure-Art cover + cover.html, plates.tar.gz +
                      plates.manifest.json, SHARED_ASSETS.json, BUILD.md)
       - Finals/     (clean deliverables only: Final .mp4, Cover .jpg, description.txt)
  2. Non-destructive Drive versioning (CXO_Rules_GDrive_Filing Rule 11: _v2, _v3...) and
     mandatory per-file md5Checksum read-back by Drive file_id (Rule 12) before any local wipe.
     --clean-local removes a folder only when the content of every file in it was read back
     from Drive in this run (loose upload or packed tar member). Caches are the exception
     (DISPOSABLE_DIRS). It deletes on this host only; there is no ssh in this tool.
  3. Cross-OS CHROME_BIN & PUPPETEER_MODULE_PATH resolution (Mac / Contabo / Winbox).
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import platform
import shutil
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

TH = timezone(timedelta(hours=7))
FOLDER_MIME = "application/vnd.google-apps.folder"

SKIP_DIR_NAMES = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "matte-env",
    "__pycache__",
    ".pytest_cache",
    ".transcode-cache",
    "frames",
    "windows",
    "renders",
    "out",
    "chunks",
    "tmp",
}


# Removed by --clean-local without a Drive copy: caches and files a build recreates.
# "out", "renders", "chunks" are NOT here: they can hold finals and paid takes.
DISPOSABLE_DIRS = {
    "node_modules", ".venv", "venv", "matte-env", "__pycache__",
    ".pytest_cache", ".transcode-cache", "frames", "windows", "tmp",
}
DISPOSABLE_FILES = {".DS_Store", "Thumbs.db"}


def split_spec(spec: str) -> tuple[str, str]:
    """SRC[:DEST_NAME]. A Windows drive letter ("C:\\...") is part of SRC."""
    cut = spec.find(":", 2 if len(spec) > 1 and spec[1] == ":" else 0)
    return (spec, Path(spec).name) if cut < 0 else (spec[:cut], spec[cut + 1:])


def guard_clean_target(target: str) -> Path:
    """Resolve a --clean-local target and refuse the dangerous ones. Deletes nothing."""
    raw = Path(target).expanduser()
    if raw.is_symlink():
        raise RuntimeError(f"Refusing unsafe --clean-local target (a symlink): {raw}")
    cp = raw.resolve()
    if cp == Path(cp.anchor) or cp.parent == Path(cp.anchor):
        raise RuntimeError(f"Refusing unsafe --clean-local target: {cp}")
    if cp.exists():
        if not cp.is_dir():
            raise RuntimeError(f"Refusing unsafe --clean-local target (not a folder): {cp}")
        # samefile, because macOS and Windows paths are case-insensitive
        for keep in (Path.home().resolve(), Path(__file__).resolve().parents[1]):
            if any(a.exists() and os.path.samefile(cp, a) for a in (keep, *keep.parents)):
                raise RuntimeError(f"Refusing unsafe --clean-local target (holds {keep}): {cp}")
    return cp


def unarchived_files(root: Path, verified_md5: set[str]) -> list[str]:
    """Files under root whose content this run did not read back from Drive."""
    def fail(err: OSError):
        raise err  # a folder that cannot be read cannot be declared safe

    missing = []
    for base, dirs, files in os.walk(root, onerror=fail):
        if ".git" in dirs or ".git" in files:
            raise RuntimeError(f"Refusing --clean-local: {base} is a git checkout")
        dirs[:] = sorted(d for d in dirs if d not in DISPOSABLE_DIRS)
        for name in sorted(files):
            path = Path(base) / name
            if name in DISPOSABLE_FILES or name.endswith(".pyc") or path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_size and file_hashes(path)[0] not in verified_md5:
                missing.append(path.relative_to(root).as_posix())
    return missing


def tar_member_md5s(tar_path: Path) -> set[str]:
    """md5 of what the archive really holds (not of what was on disk before packing)."""
    found = set()
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf:
            if member.isfile():
                md5 = hashlib.md5()
                with tf.extractfile(member) as f:
                    for buf in iter(lambda: f.read(1024 * 1024), b""):
                        md5.update(buf)
                found.add(md5.hexdigest())
    return found


def place_keeping_local(new: Path, dest: Path) -> None:
    """Move new to dest. A different file already there is renamed, never overwritten."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and file_hashes(dest)[0] != file_hashes(new)[0]:
        n = 1
        while os.path.lexists(dest.with_name(f"{dest.name}.local-{n}")):
            n += 1
        kept = dest.with_name(f"{dest.name}.local-{n}")
        os.replace(dest, kept)
        print(f"  Kept your different local copy as {kept.name}")
    os.replace(new, dest)


def now_th() -> str:
    return datetime.now(TH).isoformat(timespec="seconds")


def file_hashes(path: Path) -> tuple[str, str, int]:
    md5 = hashlib.md5()
    sha = hashlib.sha256()
    total = 0
    with open(path, "rb") as f:
        for buf in iter(lambda: f.read(1024 * 1024), b""):
            md5.update(buf)
            sha.update(buf)
            total += len(buf)
    return md5.hexdigest(), sha.hexdigest(), total


def detect_runtime_env() -> dict[str, str]:
    chrome = os.environ.get("CHROME_BIN", "")
    if not chrome or not Path(chrome).exists():
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        candidates += sorted(glob.glob(str(Path.home() / ".cache/ms-playwright/chromium-*/chrome-linux*/chrome")), reverse=True)
        candidates += sorted(glob.glob(str(Path.home() / "Library/Caches/ms-playwright/chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium")), reverse=True)
        for c in candidates:
            if Path(c).exists():
                chrome = c
                break

    pptr = os.environ.get("PUPPETEER_MODULE_PATH", "")
    if not pptr or not Path(pptr).exists():
        pptr_candidates = [
            Path.cwd() / "node_modules/puppeteer-core",
            Path.cwd() / "node_modules/puppeteer",
            Path("/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow/node_modules/puppeteer-core"),
            Path("/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow/node_modules/puppeteer"),
            Path("/Users/gob/MoonieXHQ/Projects/MoonieX/ClaudeFlow/node_modules/puppeteer-core"),
            Path("/Users/gob/MoonieXHQ/Projects/MoonieX/ClaudeFlow/node_modules/puppeteer"),
        ]
        for pc in pptr_candidates:
            if pc.exists():
                pptr = str(pc)
                break

    return {
        "OS": platform.system().lower(),
        "CHROME_BIN": chrome,
        "PUPPETEER_MODULE_PATH": pptr,
    }


def _load_drive_client():
    core_root = Path(__file__).resolve().parents[1]
    bridge_dir = core_root / "scripts" / "gdrive-bridge"
    for env_candidate in [
        os.environ.get("MOONIEX_CLAUDEFLOW_ENV", ""),
        "/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow/.env",
        "/Users/gob/MoonieXHQ/Projects/MoonieX/ClaudeFlow/.env",
    ]:
        if env_candidate and Path(env_candidate).exists():
            os.environ.setdefault("MOONIEX_CLAUDEFLOW_ENV", env_candidate)
            break
    if str(bridge_dir) not in sys.path:
        sys.path.insert(0, str(bridge_dir))
    import ilag_rest as d  # type: ignore
    return d


def versioned_upload(d, local_path: Path, dest_name: str, parent_id: str) -> dict:
    """Upload local_path into parent_id following Rules 11 & 12:
    - If same name + same md5 exists -> return verified existing object (no duplicate).
    - If same name + different md5 exists -> pick next free <stem>_v2<ext>, _v3... (never overwrite!).
    - Always read back md5Checksum directly by Drive file_id and assert equality.
    """
    local_md5, local_sha, local_size = file_hashes(local_path)
    existing = {f["name"]: f for f in d.ls(parent_id)}

    target_name = dest_name
    if target_name in existing:
        ex = existing[target_name]
        if ex.get("md5Checksum") == local_md5:
            check = d.s.api(d.s.DRIVE_FILES + "/" + ex["id"], params={"fields": "id,name,size,md5Checksum"})
            if check.get("md5Checksum") != local_md5:
                raise RuntimeError(f"Drive MD5 read-back mismatch on existing {target_name}: {check}")
            return {
                "drive_id": check["id"],
                "drive_name": check["name"],
                "bytes": int(check.get("size", local_size)),
                "md5": local_md5,
                "sha256": local_sha,
                "created": False,
                "source": str(local_path),
                "parent_id": parent_id,
            }
        stem = Path(dest_name).stem
        suffix = "".join(Path(dest_name).suffixes)
        if dest_name.endswith(".tar.gz"):
            stem = dest_name[:-7]
            suffix = ".tar.gz"
        v = 2
        while True:
            cand = f"{stem}_v{v}{suffix}"
            if cand not in existing:
                target_name = cand
                break
            if existing[cand].get("md5Checksum") == local_md5:
                check = d.s.api(d.s.DRIVE_FILES + "/" + existing[cand]["id"], params={"fields": "id,name,size,md5Checksum"})
                if check.get("md5Checksum") != local_md5:
                    raise RuntimeError(f"Drive MD5 read-back mismatch on existing {cand}: {check}")
                return {
                    "drive_id": check["id"],
                    "drive_name": check["name"],
                    "bytes": int(check.get("size", local_size)),
                    "md5": local_md5,
                    "sha256": local_sha,
                    "created": False,
                    "source": str(local_path),
                    "parent_id": parent_id,
                }
            v += 1

    info, created = d.upload_stream(str(local_path), target_name, parent_id)
    check = d.s.api(d.s.DRIVE_FILES + "/" + info["id"], params={"fields": "id,name,size,md5Checksum"})
    if check.get("md5Checksum") != local_md5:
        raise RuntimeError(f"Drive MD5 mismatch after upload of {target_name}: got {check.get('md5Checksum')} != {local_md5}")
    return {
        "drive_id": check["id"],
        "drive_name": check["name"],
        "bytes": int(check.get("size", local_size)),
        "md5": local_md5,
        "sha256": local_sha,
        "created": created,
        "source": str(local_path),
        "parent_id": parent_id,
    }


def pack_tar_with_manifest(src_items: list[tuple[Path, str]], out_tar: Path, max_member_mb: int = 80) -> Path:
    """Pack (filesystem_path, arc_prefix) items into out_tar (.tar.gz) + <stem>.manifest.json,
    skipping regenerable caches/frames/windows/venvs and recording per-entry size + md5."""
    members = []
    with tarfile.open(out_tar, "w:gz") as tf:
        for src_path, arc_prefix in src_items:
            if not src_path.exists():
                continue
            if src_path.is_file():
                md5, sha, sz = file_hashes(src_path)
                tf.add(str(src_path.resolve()), arcname=arc_prefix)
                members.append({"path": arc_prefix, "bytes": sz, "md5": md5})
                continue
            for root, dirs, files in os.walk(src_path):
                dirs[:] = sorted([dn for dn in dirs if dn not in SKIP_DIR_NAMES and not dn.startswith(".tmp")])
                for fn in sorted(files):
                    if fn.startswith(".tmp") or fn.endswith(".pyc") or fn.endswith(".lock"):
                        continue
                    fp = Path(root) / fn
                    if fp.is_symlink() or not fp.is_file():
                        continue
                    sz = fp.stat().st_size
                    if fp.suffix.lower() == ".mp4" and sz > max_member_mb * 1024 * 1024:
                        # Full rendered episode cuts belong in Finals/ or AI Drafts/, not inside plates.tar.gz
                        continue
                    rel = fp.relative_to(src_path).as_posix()
                    arc = f"{arc_prefix}/{rel}" if arc_prefix else rel
                    md5, _, _ = file_hashes(fp)
                    tf.add(str(fp), arcname=arc)
                    members.append({"path": arc, "bytes": sz, "md5": md5})

    manifest_path = Path(str(out_tar).replace(".tar.gz", ".manifest.json"))
    tar_md5, tar_sha, tar_sz = file_hashes(out_tar)
    manifest = {
        "created_at": now_th(),
        "archive": out_tar.name,
        "archive_bytes": tar_sz,
        "archive_md5": tar_md5,
        "archive_sha256": tar_sha,
        "entry_count": len(members),
        "entries": members,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest_path


def append_archive_log(rows: list[dict]) -> None:
    log_path = Path.home() / ".claude" / "logs" / "drive-archive.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as lf:
        for r in rows:
            entry = {"ts": now_th(), "tool": "episode_kit", "status": "verified_ok", **r}
            lf.write(json.dumps(entry, ensure_ascii=False) + "\n")


def download_drive_file(d, file_id: str, dest: Path, expected_md5: str | None = None) -> None:
    import urllib.request

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(
        f"{d.s.DRIVE_FILES}/{file_id}?alt=media",
        headers={"Authorization": "Bearer " + d.s.access_token()},
    )
    md5 = hashlib.md5()
    with urllib.request.urlopen(req, timeout=300) as resp, open(part, "wb") as out:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            md5.update(chunk)
            out.write(chunk)
    if expected_md5 and md5.hexdigest() != expected_md5:
        part.unlink()
        raise RuntimeError(f"Downloaded MD5 mismatch for {dest}: {md5.hexdigest()} != {expected_md5}")
    place_keeping_local(part, dest)


def cmd_env(args: argparse.Namespace) -> int:
    env = detect_runtime_env()
    if args.export:
        for k, v in env.items():
            print(f'export {k}={json.dumps(v)}')
    else:
        print(json.dumps(env, indent=2, ensure_ascii=False))
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    clean_targets = [guard_clean_target(t) for t in args.clean_local or []]
    d = _load_drive_client()
    ep_id = args.drive_episode
    packed_md5: set[str] = set()

    sub_ids = {}
    for sub in ["Audio", "AI Drafts", "Edit Kit", "Finals"]:
        fid, created = d.mkfolder(ep_id, sub)
        sub_ids[sub] = fid
        if created:
            print(f"[episode_kit] Created standard subfolder '{sub}' -> {fid}")

    uploaded_rows: list[dict] = []

    with tempfile.TemporaryDirectory(prefix="epkit-") as td:
        tmp = Path(td)

        # 1. Upload loose Edit Kit code/spec files (--kit-file SRC[:DEST_NAME])
        for spec in args.kit_file or []:
            src_s, dest_name = split_spec(spec)
            src_p = Path(src_s)
            if not src_p.exists():
                raise FileNotFoundError(f"Missing --kit-file: {src_p}")
            row = versioned_upload(d, src_p, dest_name, sub_ids["Edit Kit"])
            uploaded_rows.append(row)
            print(f"  [Edit Kit] {row['drive_name']} -> {row['drive_id']} (md5={row['md5']})")

        # 2. Pack --pack-dir DIR[:ARC_PREFIX] into plates.tar.gz (or --pack-name) + manifest
        if args.pack_dir:
            items = []
            for spec in args.pack_dir:
                src_s, prefix = split_spec(spec)
                src_p = Path(src_s)
                if not src_p.exists():
                    raise FileNotFoundError(f"Missing --pack-dir: {src_p}")
                items.append((src_p, prefix))
            pack_name = args.pack_name or "plates.tar.gz"
            if not pack_name.endswith(".tar.gz"):
                pack_name += ".tar.gz"
            out_tar = tmp / pack_name
            manifest_p = pack_tar_with_manifest(items, out_tar, max_member_mb=args.max_member_mb)
            for p in [out_tar, manifest_p]:
                row = versioned_upload(d, p, p.name, sub_ids["Edit Kit"])
                uploaded_rows.append(row)
                print(f"  [Edit Kit] {row['drive_name']} ({row['bytes']//1024} KB) -> {row['drive_id']} (md5={row['md5']})")
            packed_md5 = tar_member_md5s(out_tar)  # the tar itself is verified by now

        # 3. Auto-generate BUILD.md & SHARED_ASSETS.json if provided or missing
        if args.build_cmd:
            build_md = tmp / "BUILD.md"
            build_md.write_text(
                f"# Episode Edit Kit — Portable Build Instructions\n\n"
                f"- Archived: `{now_th()}`\n"
                f"- Drive Episode Folder: `https://drive.google.com/drive/folders/{ep_id}`\n"
                f"- Restore locally:\n"
                f"  ```bash\n"
                f"  python3 Agents/Core/tools/episode_kit.py pull --drive-episode {ep_id} --dest Work/<ep-slug>\n"
                f"  ```\n"
                f"- Resolve cross-OS Chrome & Puppeteer paths:\n"
                f"  ```bash\n"
                f"  eval \"$(python3 Agents/Core/tools/episode_kit.py env --export)\"\n"
                f"  ```\n"
                f"- Rebuild / render revision:\n"
                f"  ```bash\n"
                f"  {args.build_cmd}\n"
                f"  ```\n",
                encoding="utf-8",
            )
            row = versioned_upload(d, build_md, "BUILD.md", sub_ids["Edit Kit"])
            uploaded_rows.append(row)
            print(f"  [Edit Kit] {row['drive_name']} -> {row['drive_id']} (md5={row['md5']})")

        if args.shared_assets_json:
            sa_p = Path(args.shared_assets_json)
            row = versioned_upload(d, sa_p, "SHARED_ASSETS.json", sub_ids["Edit Kit"])
            uploaded_rows.append(row)
            print(f"  [Edit Kit] {row['drive_name']} -> {row['drive_id']} (md5={row['md5']})")

        # 4. Upload Audio/, AI Drafts/, and Finals/ items
        for flag_vals, folder_key in [
            (args.audio_file, "Audio"),
            (args.draft_file, "AI Drafts"),
            (args.final_file, "Finals"),
        ]:
            for spec in flag_vals or []:
                src_s, dest_name = split_spec(spec)
                src_p = Path(src_s)
                if not src_p.exists():
                    raise FileNotFoundError(f"Missing file for {folder_key}: {src_p}")
                row = versioned_upload(d, src_p, dest_name, sub_ids[folder_key])
                uploaded_rows.append(row)
                print(f"  [{folder_key}] {row['drive_name']} ({row['bytes']//1024} KB) -> {row['drive_id']} (md5={row['md5']})")

    append_archive_log(uploaded_rows)
    print(f"[episode_kit] SUCCESS: {len(uploaded_rows)} objects uploaded & MD5-verified by Drive ID (Edit Kit={sub_ids['Edit Kit']}).")
    core_root = str(Path(__file__).resolve().parents[1])
    if core_root not in sys.path:       # run as a script, sys.path holds tools/ and not the repo
        sys.path.insert(0, core_root)
    from tools import drive_privacy
    seen = [drive_privacy.check(d, row["drive_id"])["audience"] for row in uploaded_rows]
    counts = {word: seen.count(word) for word in sorted(set(seen))}
    print(f"[episode_kit] WHO CAN OPEN THESE FILES: {counts}")
    if set(seen) - {drive_privacy.OWNER}:
        print("[episode_kit] NOT PRIVATE: do not report these files as private (tools/drive_privacy.py).")

    # Check every target before removing any.
    verified = packed_md5 | {row["md5"] for row in uploaded_rows}
    for cp in clean_targets:
        missing = unarchived_files(cp, verified) if cp.exists() else []
        if missing:
            shown = "\n  ".join(missing[:20]) + ("\n  ..." if len(missing) > 20 else "")
            raise RuntimeError(
                f"Nothing was deleted. {len(missing)} file(s) in {cp} are not on Drive from this run:\n  {shown}")
    for cp in clean_targets:
        if cp.exists():
            shutil.rmtree(cp)
            print(f"[episode_kit] Cleaned verified local directory: {cp}")
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    d = _load_drive_client()
    dest = Path(args.dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    for item in d.ls(args.drive_episode):
        nm = item["name"]
        if item.get("mimeType") == FOLDER_MIME and nm in {"Audio", "AI Drafts", "Edit Kit", "Finals", "real"}:
            sub_dest = dest / nm
            sub_dest.mkdir(parents=True, exist_ok=True)
            for child in d.ls(item["id"]):
                if child.get("mimeType") == FOLDER_MIME or not child.get("md5Checksum"):
                    continue
                if child["name"] in {".", ".."} or Path(child["name"]).name != child["name"]:
                    raise RuntimeError(f"Unsafe file name on Drive: {child['name']!r}")
                out_f = sub_dest / child["name"]
                if out_f.exists() and file_hashes(out_f)[0] == child["md5Checksum"]:
                    continue
                print(f"  Downloading {nm}/{child['name']} ({int(child.get('size', 0))//1024} KB)...")
                download_drive_file(d, child["id"], out_f, expected_md5=child["md5Checksum"])
                if out_f.name.endswith(".tar.gz"):
                    unpack_dir = sub_dest / out_f.name[:-7]
                    unpack_dir.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(dir=sub_dest, prefix=".unpack-") as td:
                        with tarfile.open(out_f, "r:gz") as tf:
                            tf.extractall(td, filter="data")
                        for src in sorted(Path(td).rglob("*")):
                            if src.is_file() and not src.is_symlink():
                                place_keeping_local(src, unpack_dir / src.relative_to(td))
                    print(f"  Unpacked {out_f.name} -> {unpack_dir}")

    sa_file = dest / "Edit Kit" / "SHARED_ASSETS.json"
    if sa_file.exists():
        assets = json.loads(sa_file.read_text(encoding="utf-8"))
        for row in assets if isinstance(assets, list) else assets.get("assets", []):
            fid = row.get("drive_id")
            rel = row.get("local_rel_path")
            md5 = row.get("md5")
            if fid and rel:
                target = (dest / "Edit Kit" / rel).resolve()
                if not target.is_relative_to(dest):
                    raise RuntimeError(f"Unsafe local_rel_path in SHARED_ASSETS.json: {rel}")
                if target.exists() and (not md5 or file_hashes(target)[0] == md5):
                    continue
                print(f"  Pulling shared asset {rel} ({fid})...")
                download_drive_file(d, fid, target, expected_md5=md5)

    print(f"[episode_kit] Pull complete -> {dest}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Cross-host Google Drive Editable Edit Kit manager")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_env = sub.add_parser("env", help="Detect cross-OS CHROME_BIN and PUPPETEER_MODULE_PATH")
    p_env.add_argument("--export", action="store_true", help="Print shell export lines")
    p_env.set_defaults(func=cmd_env)

    p_arc = sub.add_parser("archive", help="Upload & MD5-verify episode Edit Kit/ + deliverables, then optionally clean local workdir")
    p_arc.add_argument("--drive-episode", required=True, help="Drive folder ID of the episode")
    p_arc.add_argument("--kit-file", action="append", help="SRC[:DEST_NAME] loose file to upload into Edit Kit/")
    p_arc.add_argument("--pack-dir", action="append", help="DIR[:ARC_PREFIX] directory/file to pack into Edit Kit/<pack-name>")
    p_arc.add_argument("--pack-name", default="plates.tar.gz", help="Tarball name inside Edit Kit/ (default: plates.tar.gz)")
    p_arc.add_argument("--max-member-mb", type=int, default=80, help="Skip .mp4 renders larger than N MB inside pack-dir")
    p_arc.add_argument("--build-cmd", help="One-line rebuild command written into Edit Kit/BUILD.md")
    p_arc.add_argument("--shared-assets-json", help="Path to SHARED_ASSETS.json to upload into Edit Kit/")
    p_arc.add_argument("--audio-file", action="append", help="SRC[:DEST_NAME] file to upload into Audio/")
    p_arc.add_argument("--draft-file", action="append", help="SRC[:DEST_NAME] file to upload into AI Drafts/")
    p_arc.add_argument("--final-file", action="append", help="SRC[:DEST_NAME] file to upload into Finals/")
    p_arc.add_argument("--clean-local", action="append", help="Local working directory to remove ONLY after 100%% MD5 verification")
    p_arc.set_defaults(func=cmd_archive)

    p_pull = sub.add_parser("pull", help="Restore an episode's Audio/, AI Drafts/, Edit Kit/, Finals/ from Drive for revision")
    p_pull.add_argument("--drive-episode", required=True, help="Drive folder ID of the episode")
    p_pull.add_argument("--dest", required=True, help="Destination working folder")
    p_pull.set_defaults(func=cmd_pull)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
