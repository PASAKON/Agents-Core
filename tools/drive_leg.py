#!/usr/bin/env python3
"""tools/drive_leg.py -- Contabo's Drive leg of the Machine Contract (ADR 0031, IRON Sec58).

Brief: docs/ops/briefs/machine-contract-drive-leg.md. Contabo holds no rclone and no Drive
token on purpose (CXO_Rules_GDrive_Filing rule 6: the token stays on winbox), so every byte this module
sends to Drive goes through `scripts/rclone_via_winbox.sh <rclone args...>`, which runs
winbox's rclone over ssh with THIS machine's stdin/stdout -- overridable with env
DRIVE_LEG_RCLONE (the tests point it at a fake relay script). The wrapper refuses any arg
with a space/quote/&|<>^ (cmd.exe), so every remote path used here is `gdrive:<folder>/<name>`
with no spaces, addressed by `--drive-root-folder-id <id>` (the six BACKUP/MoonieX HQ family
ids below, from the CXO_Knowledge_GDrive_FolderMap skill's ID table -- never re-created here).

Precedents reused, not reinvented:
  - scripts/stream_backup_to_drive.py  -- freeze -> tar -> rcat -> verify (size+md5) -> manifest
    -> only-then-delete shape; its Sink/Drive.stat()/delete_frozen() patterns are mirrored below
    as _Sink / _lsjson / _delete_verified.
  - claude-home/tools/prune_transcripts.py -- the Mac's transcript archiver; `transcripts` here
    is its Contabo counterpart (session = <slug>/<uuid>.jsonl + sibling <uuid>/ dir), but this
    one archives to Drive instead of a mounted folder, and groups by day (Contabo alone has
    ~5,900 session files -- per-file objects would be thousands of Drive calls per run).
  - tools/work_archive.py -- manifest shape (name/created/files/count/bytes/md5/sha256/restore)
    and the "verified only after both the tar AND the manifest read back correctly" rule.

Five verbs (`transcripts`, `restore-transcript`, `uploads`, `docker-volumes`, `blueprints`) all
funnel through one core, `put()`: stream -> rcat -> verify by `lsjson --hash` (size AND md5) ->
upload the manifest beside it -> verify that too -> append one ledger line to
`$CLAUDE_CONFIG_DIR/logs/drive-archive.log`. `put()` NEVER deletes anything -- it raises
DriveLegError on any mismatch, before anything is logged, so a caller that only deletes local
files after a successful `put()` return can never delete on a failure. Every verb owns its own
delete step (most never delete at all -- see each verb's docstring and the brief).

`--dry-run` on every verb prints what would be streamed and calls the relay zero times.
`class_dir`/`rclone` are always explicit function parameters (never read from a module-global
cache), so tests never depend on process-wide monkeypatching of env vars for the data path --
only `DRIVE_LEG_RCLONE` (read by the relay-launching code) and the fake relay's own
FAKE_RELAY_STORE need an env var at all.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import platform
import random
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Callable
import yaml

_CANDIDATE_ROOT = Path(__file__).resolve().parent.parent
if (_CANDIDATE_ROOT / "config" / "machine-contract.yaml").is_file():
    ROOT = _CANDIDATE_ROOT
else:
    for _fallback in (
        Path.home() / "MoonieXHQ" / "Agents" / "Core",
        Path("/opt/MoonieXHQ/Agents/Core"),
    ):
        if (_fallback / "config" / "machine-contract.yaml").is_file():
            ROOT = _fallback
            break
    else:
        ROOT = _CANDIDATE_ROOT
# Run as a script (`python3 tools/drive_leg.py …`), the repo root is not on
# sys.path and `from lib import db` (state_db's ORG_DB_URL check) would raise
# ModuleNotFoundError -- same fix as tools/workdir.py.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DEFAULT_RCLONE = ROOT / "scripts" / "rclone_via_winbox.sh"
from tools.storage_policy import host_key, MACHINES_PATH as _POLICY_MACHINES_PATH

MACHINES_PATH = (
    _POLICY_MACHINES_PATH
    if _POLICY_MACHINES_PATH.is_file()
    else (ROOT / "config" / "machine-contract.yaml")
)


def host_config():
    return yaml.safe_load(MACHINES_PATH.read_text())["machines"][host_key()]

# Drive ids for the BACKUP/MoonieX HQ family (CXO_Knowledge_GDrive_FolderMap SKILL.md ID table, CEO 2026-09-24).
# "family" and "Work-Archive" are listed for a single source of truth alongside the rest, even
# though no verb here uses them directly -- Work-Archive is tools/work_archive.py's job.
FOLDER_IDS = {
    "family": "1NqyT7TjUHVBuOCo0bw3dRy8niXLcLawK",
    "Claude-Transcripts": "1l5Up71pZWBHKwOQ5A6XNoKLYqICixyxP",
    "Claude-Uploads": "1t-5xXXx6VNP78Ewj1fd7mwcjk1oO_vyl",
    "Work-Archive": "1xu8hXdUZGBino913lCr2zdUz8kTd8tqA",
    "Docker-Volumes": "1bODM090gcAhlusA8g_6Jp-w_bzsDINwC",
    "Machine-Blueprints": "12yjlX_MvhjmJlwuhqFEqVFcQkNR0M7r0",
    "State-DB": "15xudjmiHK6MfSCxM48cqwjPOKOWgoNzO",  # CEO 2026-09-24 "อนุมัติ" — this box's tasks.db
}

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
BLUEPRINT_RE = re.compile(r"^(?P<machine>[a-zA-Z0-9]+)-blueprint-(?P<date>\d{8})$")


class DriveLegError(RuntimeError):
    """Raised on any relay failure or verify mismatch. Always raised BEFORE anything is
    logged or deleted, so every verb's "delete only after verify" rule holds by construction:
    a caller that deletes only after `put()` returns (never after it raises) cannot delete on
    a failure."""


def _quota_retry(operation):
    """Bounded retries for Drive minute quotas, not permission/relay failures."""
    for attempt in range(6):
        try:
            return operation()
        except DriveLegError as exc:
            message = str(exc).lower()
            quota = any(s in message for s in (
                "ratelimitexceeded", "rate_limit_exceeded", "rate-limit", "429"))
            if not quota or attempt == 5:
                raise
            delay = min(120.0, 5 * 2 ** attempt + random.uniform(0, 3))
            print(f"Drive quota: retry {attempt + 1}/5 in {delay:.1f}s", file=sys.stderr)
            time.sleep(delay)


def _relay_run(*args, **kwargs):
    def run():
        result = subprocess.run(*args, **kwargs)
        if result.returncode:
            raise DriveLegError(f"relay rc={result.returncode}: {result.stderr!r}")
        return result
    return _quota_retry(run)


# --------------------------------------------------------------------------- env / paths
def config_dir() -> Path:
    """$CLAUDE_CONFIG_DIR, or ~/.claude when unset -- read fresh on every call, never cached,
    so a test can point it elsewhere without reloading this module."""
    raw = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(raw) if raw else Path(host_config()["claude_config_dir"])


def rclone_path() -> str:
    """The relay command, resolved from the repo root; overridable with DRIVE_LEG_RCLONE (the
    tests point this at a fake relay; dry-runs should pass DRIVE_LEG_RCLONE=/bin/false so a bug
    that skipped the dry-run guard fails loudly instead of silently reaching the real winbox)."""
    if os.environ.get("DRIVE_LEG_RCLONE"):
        return os.environ["DRIVE_LEG_RCLONE"]
    return {"rclone_via_winbox": str(DEFAULT_RCLONE), "rclone_local": "rclone",
            "rest_work_archive": str(ROOT / "scripts/drive_rest_rclone_shim.py")}[host_config()["drive_leg"]]


def _docker_bin() -> str:
    return os.environ.get("DRIVE_LEG_DOCKER") or "docker"


def _default_who() -> str:
    return f"drive_leg.py@{socket.gethostname()}"


def log_path(config_dir_: Path) -> Path:
    return config_dir_ / "logs" / "drive-archive.log"


def transcript_index_path(config_dir_: Path) -> Path:
    return config_dir_ / "logs" / "transcript-archive-index.jsonl"


def uploads_index_path(config_dir_: Path) -> Path:
    return config_dir_ / "logs" / "uploads-archive-index.jsonl"


def blueprint_index_path(config_dir_: Path) -> Path:
    return config_dir_ / "logs" / "blueprint-archive-index.jsonl"


# --------------------------------------------------------------------------- small helpers
def _sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with (_open_runner_source(path) if os.name == 'nt' else path.open('rb')) as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _append_ledger(log_path_: Path, *, source: str, remote: str, folder_id: str,
                    drive_id: str | None, count: int, nbytes: int, md5: str,
                    drive_md5: str | None, who: str) -> None:
    """Same pipe-separated shape as the existing drive-archive.log lines:
    ts | source | destination (id) | n files | bytes | md5 | verify | OK | who."""
    log_path_.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().astimezone().isoformat(timespec="seconds")
    verify = (f"drive md5 {drive_md5} = local" if drive_md5 == md5
              else f"MISMATCH drive md5 {drive_md5} != local {md5}")
    line = " | ".join([
        ts, source, f"{remote} ({folder_id}) id {drive_id}",
        f"{count} files", f"{nbytes} B", f"md5 {md5}", verify, "OK", who,
    ])
    with log_path_.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def build_manifest(*, name: str, machine: str, source: str, files: list[dict], restore: str,
                    excluded: list[str] | None = None, extra: dict | None = None) -> dict:
    """The fields `put()` doesn't fill. `put()` adds bytes/md5/sha256/drive after streaming --
    those aren't knowable until the tar has actually been sent."""
    manifest = {
        "name": name,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "machine": machine,
        "source": source,
        "files": files,
        "count": len(files),
        "restore": restore,
        "excluded": excluded or [],
    }
    if extra:
        manifest.update(extra)
    return manifest


class _Sink:
    """File-like: forwards to the relay's stdin, hashing + counting what passes through.
    Precedent: scripts/stream_backup_to_drive.py's Sink."""

    def __init__(self, fh):
        self.fh = fh
        self.n = 0
        self.md5 = hashlib.md5()
        self.sha256 = hashlib.sha256()

    def write(self, b: bytes) -> int:
        self.fh.write(b)
        self.md5.update(b)
        self.sha256.update(b)
        self.n += len(b)
        return len(b)

    def flush(self) -> None:
        self.fh.flush()


def _lsjson(rclone: str, folder_id: str, remote_dir: str, *, dirs_only: bool = False,
            recursive: bool = False) -> list[dict]:
    remote = f"gdrive:{remote_dir}" if remote_dir else "gdrive:"
    cmd = [rclone, "lsjson", "--hash", "--no-mimetype"]
    cmd.append("--dirs-only" if dirs_only else "--files-only")
    if recursive:
        cmd.append("--recursive")
    cmd += ["--drive-root-folder-id", folder_id, remote]
    r = _relay_run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise DriveLegError(f"lsjson rc={r.returncode} for {remote}: {(r.stderr or '').strip()[-400:]}")
    try:
        return json.loads(r.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise DriveLegError(f"lsjson returned bad JSON for {remote}: {exc}") from exc


def _find(objs: list[dict], name: str) -> dict | None:
    for o in objs:
        if o.get("Name") == name:
            return o
    return None


# --------------------------------------------------------------------------- put() -- the core
def put(stream_fn: Callable[[_Sink], None], folder_id: str, remote_dir: str, base_name: str,
        ext: str, manifest: dict, *, log_path_: Path, who: str,
        rclone: str | None = None, remote_prefix: str = "gdrive:") -> dict:
    """The common upload core every verb funnels through when NOT in --dry-run.

    (The brief's shorthand is `put(stream_fn, folder_id, remote_name, manifest)`; `remote_name`
    is split into `remote_dir` + `base_name` + `ext` here because the manifest's sibling name
    -- `<base_name>.manifest.json` -- must be derivable, and verifying needs to `lsjson` a
    DIRECTORY, not a single object.)

    Streams `stream_fn(sink)` into `rclone rcat <remote_prefix><remote_dir>/<base_name><ext>
    --drive-root-folder-id <folder_id>` through the relay -- md5/sha256/size computed on the
    fly from the bytes actually sent, never re-read off Drive -- confirms the object landed
    with `lsjson --hash` (size AND md5 must match), fills `manifest`'s bytes/md5/sha256/drive
    fields, uploads it beside the archive as `<base_name>.manifest.json`, verifies that too,
    then appends one ledger line to `log_path_`. Returns the completed manifest (with `drive`
    and `verified: True`).

    Raises DriveLegError -- never returns a falsy/partial result -- on any relay failure or
    verify mismatch, always BEFORE the ledger line is written. `put()` itself never deletes
    anything; every verb owns its own delete step, strictly after this returns.
    """
    rclone = rclone or rclone_path()
    tar_name = f"{base_name}{ext}"
    manifest_name = f"{base_name}.manifest.json"
    remote_tar = f"{remote_dir}/{tar_name}" if remote_dir else tar_name
    remote_manifest = f"{remote_dir}/{manifest_name}" if remote_dir else manifest_name

    if remote_dir:
        r = _relay_run([rclone, "mkdir", f"{remote_prefix}{remote_dir}",
                            "--drive-root-folder-id", folder_id],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise DriveLegError(f"mkdir failed for {remote_dir!r}: {(r.stderr or '').strip()[-400:]}")

    sink = _quota_retry(lambda: _stream_upload(rclone, folder_id, remote_prefix + remote_tar, stream_fn))

    objs = _lsjson(rclone, folder_id, remote_dir)
    match = _find(objs, tar_name)
    tar_md5 = sink.md5.hexdigest()
    if not match or match.get("Size") != sink.n or (match.get("Hashes") or {}).get("md5") != tar_md5:
        raise DriveLegError(
            f"VERIFY FAILED for {remote_tar}: stream {sink.n} B md5={tar_md5}; drive object={match!r}")

    manifest = dict(manifest)
    manifest["bytes"] = sink.n
    manifest["md5"] = tar_md5
    manifest["sha256"] = sink.sha256.hexdigest()
    manifest["drive"] = {"folder_id": folder_id, "remote_path": f"{remote_prefix}{remote_tar}",
                         "id": match.get("ID")}
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        _relay_run([rclone, "rcat", f"{remote_prefix}{remote_manifest}",
                    "--drive-root-folder-id", folder_id],
                   input=manifest_bytes, capture_output=True, timeout=300)
    except DriveLegError as exc:
        raise DriveLegError(f"manifest upload failed for {remote_manifest}; "
                            f"archive verified, nothing deleted: {exc}") from exc
    manifest_md5 = hashlib.md5(manifest_bytes).hexdigest()
    mobjs = _lsjson(rclone, folder_id, remote_dir)
    mmatch = _find(mobjs, manifest_name)
    if not mmatch or (mmatch.get("Hashes") or {}).get("md5") != manifest_md5:
        raise DriveLegError(
            f"manifest VERIFY FAILED for {remote_manifest} -- archive verified, manifest not, "
            f"nothing deleted: drive object={mmatch!r}")
    _append_ledger(log_path_, source=str(manifest.get("source", "")),
                   remote=f"{remote_prefix}{remote_tar}", folder_id=folder_id,
                   drive_id=match.get("ID"), count=manifest.get("count", 0), nbytes=sink.n,
                   md5=tar_md5, drive_md5=(match.get("Hashes") or {}).get("md5"), who=who)
    manifest.update(verified=True, tar_name=tar_name, manifest_name=manifest_name,
                    remote_dir=remote_dir, manifest_id=mmatch.get("ID"))
    return manifest


def _stream_upload(rclone, folder_id, remote_tar, stream_fn):
    with tempfile.TemporaryFile() as errf:
        proc = subprocess.Popen([rclone, "rcat", remote_tar,
                                 "--drive-root-folder-id", folder_id],
                                stdin=subprocess.PIPE, stderr=errf)
        sink = _Sink(proc.stdin)
        try:
            stream_fn(sink)
            proc.stdin.close()
        except DriveLegError:
            proc.kill()
            proc.wait()
            raise
        except Exception as exc:
            proc.kill()
            proc.wait()
            errf.seek(0)
            raise DriveLegError(
                f"stream to {remote_tar} broke after {sink.n} bytes: {exc!r} "
                f"(relay stderr: {errf.read()[-400:]!r})") from exc
        rc = proc.wait()
        if rc != 0:
            errf.seek(0)
            raise DriveLegError(f"relay rcat rc={rc} for {remote_tar}: {errf.read()[-400:]!r}")

    return sink


# =========================================================================== 1. transcripts
def _iter_sessions(config_dir_: Path):
    """Yield one dict per <slug>/<uuid>.jsonl under config_dir_/projects/ (+ the sibling
    <uuid>/ dir when it exists -- sub-agent transcripts)."""
    projects = config_dir_ / "projects"
    if any(_linked(p) for p in [projects, *projects.parents]) or not projects.is_dir():
        return
    for slug_dir in sorted(p for p in projects.iterdir() if not _linked(p) and p.is_dir()):
        for jsonl in sorted(slug_dir.glob("*.jsonl")):
            uuid = jsonl.stem
            if not UUID_RE.match(uuid) or _linked(jsonl):
                continue
            try:
                st = jsonl.stat()
            except OSError:
                continue
            subdir = slug_dir / uuid
            yield dict(slug=slug_dir.name, uuid=uuid, jsonl=jsonl,
                       subdir=subdir if not _linked(subdir) and subdir.is_dir() else None,
                       mtime=st.st_mtime)


def _session_files(sess: dict) -> list[Path]:
    files = [sess["jsonl"]]
    if sess["subdir"]:
        for base, dirs, names in os.walk(sess['subdir'], followlinks=False):
            dirs[:] = sorted(d for d in dirs if not _linked(Path(base) / d))
            files += [Path(base) / n for n in sorted(names)
                      if not _linked(Path(base) / n) and (Path(base) / n).is_file()]
    return files[:1] + sorted(files[1:])


def _local_day(mtime: float) -> str:
    return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")


def _group_by_day(sessions: list[dict], min_age_days: float, now: float) -> dict:
    """A (slug, day) group is eligible only when EVERY session in it is older than
    min_age_days -- never a day that mixes an old and a too-young session."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for sess in sessions:
        sess["day"] = _local_day(sess["mtime"])
        sess["age_days"] = (now - sess["mtime"]) / 86400.0
        groups.setdefault((sess["slug"], sess["day"]), []).append(sess)
    return {key: rows for key, rows in groups.items()
            if all(r["age_days"] > min_age_days for r in rows)}


def _all_dirs(root: Path) -> list[Path]:
    if any(_linked(p) for p in [root, *root.parents]) or not root.is_dir():
        return []
    out = [root]
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = [d for d in dirnames if not _linked(Path(dirpath) / d)]
        out += [Path(dirpath) / d for d in dirnames]
    return out


def _delete_verified(frozen: list[tuple[Path, int, int]], dirs: list[Path] | None = None) -> int:
    """Delete each frozen (path, size, mtime_ns) file only if it is unchanged since freeze;
    a changed or already-gone file is skipped, never raised on. Then prune `dirs` (deepest
    first) that ended up empty. Returns the count of files removed. Precedent:
    scripts/stream_backup_to_drive.py's delete_frozen()."""
    removed = 0
    for path, size, mtime_ns in frozen:
        if any(_linked(p) for p in [path, *path.parents]):
            continue
        if os.name == 'nt':
            try:
                with _open_windows_source(path.absolute(), delete=True) as source:
                    st = os.fstat(source.fileno())
                    if (st.st_size, st.st_mtime_ns) != (size, mtime_ns):
                        continue
                    _mark_windows_delete(source)
                removed += 1
            except (OSError, DriveLegError):
                pass
            continue
        try:
            st = path.stat()
        except FileNotFoundError:
            continue
        if st.st_size != size or st.st_mtime_ns != mtime_ns:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    for d in sorted([] if os.name == 'nt' else dirs or [], key=lambda p: -len(str(p))):
        try:
            d.rmdir()
        except OSError:
            pass
    return removed


def _append_transcript_index(config_dir_: Path, slug: str, day: str, sess_list: list[dict],
                              result: dict) -> None:
    path = transcript_index_path(config_dir_)
    ts = datetime.now().astimezone().isoformat(timespec="seconds")
    for sess in sess_list:
        _append_jsonl(path, dict(uuid=sess["uuid"], slug=slug, day=day, archived_at=ts,
                                 drive=result.get("drive")))


def transcripts(*, config_dir: Path, min_age_days: float = 7, only_slug: str | None = None,
                 max_days: int | None = None, dry_run: bool = False, rclone: str | None = None,
                 who: str | None = None, now: float | None = None) -> dict:
    """$CLAUDE_CONFIG_DIR/projects/<slug>/<uuid>.jsonl (+ sibling <uuid>/ dir), grouped by
    (slug, local date of mtime); a day is archived only when every session in it is older
    than `min_age_days`. Per (slug, day): one <day>.tar.gz under
    Claude-Transcripts/<host>/<slug>/ + <day>.manifest.json, plus one row per uuid appended
    to $CLAUDE_CONFIG_DIR/logs/transcript-archive-index.jsonl. Local files for a day are
    deleted only after put() verifies AND only the ones whose size+mtime are still what they
    were at freeze time; a file younger than the threshold is never even considered."""
    now = time.time() if now is None else now
    who = who or _default_who()
    sessions = list(_iter_sessions(config_dir))
    if only_slug:
        sessions = [s for s in sessions if s["slug"] == only_slug]
    groups = _group_by_day(sessions, min_age_days, now)
    keys = sorted(groups)
    if max_days is not None:
        keys = keys[:max_days]

    report: dict = {"dry_run": dry_run, "days": [], "verified": 0, "failed": 0, "deleted_files": 0}
    if not keys:
        print(f"transcripts: nothing eligible (min_age_days={min_age_days})")
        return report

    for n, key in enumerate(keys, 1):
        slug, day = key
        sess_list = sorted(groups[key], key=lambda s: s["uuid"])
        base = config_dir / "projects" / slug
        members = [(f, f.relative_to(base).as_posix()) for sess in sess_list for f in _session_files(sess)]
        total_bytes = sum(f.stat().st_size for f, _ in members)
        print(f"[{n}/{len(keys)}] transcripts {slug} {day}: {len(sess_list)} sessions, "
              f"{len(members)} files, {total_bytes} B")

        if dry_run:
            report["days"].append(dict(slug=slug, day=day, sessions=[s["uuid"] for s in sess_list],
                                        files=len(members), bytes=total_bytes, dry_run=True))
            continue

        frozen = [(f, f.stat().st_size, f.stat().st_mtime_ns) for f, _ in members]
        manifest = build_manifest(
            name=day, machine=host_key(), source=f"{base} ({day})",
            files=[dict(path=arc, size=sz, mtime_ns=mt, sha256=_sha256_file(f))
                   for (f, sz, mt), (_, arc) in zip(frozen, members)],
            restore=f"tools/drive_leg.py restore-transcript <uuid>  (reads {day}.manifest.json "
                     f"under Claude-Transcripts/{host_key()}/{slug}/)",
        )

        def _stream(sink, _members=members):
            with tarfile.open(fileobj=sink, mode="w:gz") as tf:
                for f, arcname in _members:
                    if os.name == 'nt':
                        with _open_runner_source(f) as source:
                            tf.addfile(tf.gettarinfo(str(f), arcname=arcname, fileobj=source), source)
                    else:
                        tf.add(f, arcname=arcname, recursive=False)

        try:
            result = put(_stream, FOLDER_IDS["Claude-Transcripts"], f"{host_key()}/{slug}", day,
                        ".tar.gz", manifest, log_path_=log_path(config_dir), who=who, rclone=rclone)
        except DriveLegError as exc:
            print(f"    FAILED: {exc}")
            report["failed"] += 1
            report["days"].append(dict(slug=slug, day=day, verified=False, error=str(exc)))
            continue

        _append_transcript_index(config_dir, slug, day, sess_list, result)
        prune_dirs = [d for sess in sess_list if sess["subdir"] for d in _all_dirs(sess["subdir"])]
        removed = _delete_verified(frozen, prune_dirs)
        report["deleted_files"] += removed
        report["verified"] += 1
        report["days"].append(dict(slug=slug, day=day, verified=True, files=len(members),
                                    bytes=result["bytes"], deleted=removed))
    return report


# =========================================================================== restore-transcript
def _assert_safe_member(member: tarfile.TarInfo) -> None:
    name = member.name
    if name.startswith("/") or name.startswith("\\") or ".." in Path(name).parts:
        raise DriveLegError(f"unsafe tar member: {name!r}")
    if member.issym() or member.islnk():
        raise DriveLegError(f"unsafe tar member (link): {name!r}")


def _index_lookup(config_dir_: Path, uuid_prefix: str) -> dict | None:
    rows = _read_jsonl(transcript_index_path(config_dir_))
    hits = [r for r in rows if r.get("uuid", "").startswith(uuid_prefix)]
    if not hits:
        return None
    distinct = {h["uuid"] for h in hits}
    if len(distinct) > 1:
        raise DriveLegError(f"ambiguous uuid prefix {uuid_prefix!r}: matches {sorted(distinct)}")
    return hits[-1]


def _index_lookup_via_relay(uuid_prefix: str, rclone: str) -> dict | None:
    """Fallback when the local index is missing or stale: recursively lsjson the whole
    Claude-Transcripts folder, download each day's manifest via `cat`, and search its file
    list for a uuid matching the prefix. Only used when `_index_lookup` finds nothing."""
    folder_id = FOLDER_IDS["Claude-Transcripts"]
    try:
        objs = _lsjson(rclone, folder_id, "", recursive=True)
    except DriveLegError:
        return None
    for obj in objs:
        path = obj.get("Path", "")
        if not path.endswith(".manifest.json"):
            continue
        parts = path.split("/")
        if len(parts) != 3 or parts[0] != host_key():
            continue
        slug, fname = parts[1], parts[2]
        day = fname[: -len(".manifest.json")]
        proc = subprocess.run([rclone, "cat", f"gdrive:{path}", "--drive-root-folder-id", folder_id],
                              capture_output=True, timeout=120)
        if proc.returncode != 0:
            continue
        try:
            manifest = json.loads(proc.stdout)
        except json.JSONDecodeError:
            continue
        for f in manifest.get("files", []):
            uuid = Path(f.get("path", "")).parts[0].split(".")[0] if f.get("path") else ""
            if uuid.startswith(uuid_prefix):
                return {"uuid": uuid, "slug": slug, "day": day}
    return None


def restore_transcript(uuid_prefix: str, *, config_dir: Path, rclone: str | None = None) -> dict:
    """Find the day tar via the local index (fallback: lsjson + read manifests), download it
    through the relay (`cat`), extract only the matching session back into
    projects/<slug>/. Refuses unsafe tar members (path traversal, symlinks/hardlinks)."""
    rclone = rclone or rclone_path()
    print(f"[1/1] restore-transcript {uuid_prefix}")
    hit = _index_lookup(config_dir, uuid_prefix) or _index_lookup_via_relay(uuid_prefix, rclone)
    if hit is None:
        raise DriveLegError(f"no archived session matching {uuid_prefix!r}")
    slug, day, uuid = hit["slug"], hit["day"], hit["uuid"]
    remote_tar = f"{host_key()}/{slug}/{day}.tar.gz"

    proc = subprocess.run([rclone, "cat", f"gdrive:{remote_tar}", "--drive-root-folder-id",
                           FOLDER_IDS["Claude-Transcripts"]], capture_output=True, timeout=1800)
    if proc.returncode != 0:
        raise DriveLegError(f"relay cat rc={proc.returncode} for {remote_tar}: "
                            f"{(proc.stderr or b'').decode('utf-8', 'replace')[-400:]}")

    dest = config_dir / "projects" / slug
    dest.mkdir(parents=True, exist_ok=True)
    extracted = []
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not (member.name == f"{uuid}.jsonl" or member.name.startswith(f"{uuid}/")):
                continue
            _assert_safe_member(member)
            tf.extract(member, dest, filter="data")  # belt-and-suspenders: stdlib's own guard too
            extracted.append(member.name)
    if not extracted:
        raise DriveLegError(f"session {uuid} not found inside {remote_tar}")
    print(f"    restored {uuid} ({len(extracted)} member(s)) into {dest}")
    return dict(uuid=uuid, slug=slug, day=day, dest=str(dest), members=extracted)


# =========================================================================== 3. uploads
def uploads(*, config_dir: Path, dry_run: bool = False, rclone: str | None = None,
            who: str | None = None, now: float | None = None) -> dict:
    """$CLAUDE_CONFIG_DIR/uploads/ -> Claude-Uploads/<host>/<date>.tar + manifest. Skips
    when the sha256 of the sorted (path, size, mtime_ns) listing equals the previous run's
    (recorded locally in uploads-archive-index.jsonl -- the brief's "last ledger entry" read
    without a network call, so --dry-run can answer "unchanged" with zero relay calls too).
    Never deletes anything."""
    who = who or _default_who()
    now = time.time() if now is None else now
    src = config_dir / "uploads"
    files = sorted(p for p in src.rglob("*") if p.is_file()) if src.is_dir() else []
    listing = [[str(p.relative_to(src)), p.stat().st_size, p.stat().st_mtime_ns] for p in files]
    listing_sha256 = hashlib.sha256(json.dumps(listing).encode("utf-8")).hexdigest()

    idx_path = uploads_index_path(config_dir)
    rows = _read_jsonl(idx_path)
    last = rows[-1] if rows else None
    if last and last.get("listing_sha256") == listing_sha256:
        print(f"[1/1] uploads: unchanged since {last.get('date')}, skipping "
              f"({len(files)} files, listing sha256 {listing_sha256[:12]}...)")
        return dict(skipped=True, reason="unchanged", listing_sha256=listing_sha256, files=len(files))

    date = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    total_bytes = sum(row[1] for row in listing)
    print(f"[1/1] uploads {date}: {len(files)} files, {total_bytes} B")
    if not files:
        print("    nothing under uploads/, skipping")
        return dict(skipped=True, reason="empty", listing_sha256=listing_sha256, files=0)
    if dry_run:
        return dict(dry_run=True, listing_sha256=listing_sha256, files=len(files), bytes=total_bytes)

    manifest = build_manifest(
        name=date, machine=host_key(), source=str(src),
        files=[dict(path=str(p.relative_to(src)), size=p.stat().st_size,
                    mtime_ns=p.stat().st_mtime_ns, sha256=_sha256_file(p)) for p in files],
        restore=(f'rclone copy "gdrive:{host_key()}/{date}.tar" . --drive-root-folder-id '
                 f'{FOLDER_IDS["Claude-Uploads"]} && tar xf {date}.tar -C {src}'),
        extra={"listing_sha256": listing_sha256},
    )

    def _stream(sink, _files=files, _src=src):
        with tarfile.open(fileobj=sink, mode="w|") as tf:
            for p in _files:
                tf.add(p, arcname=str(p.relative_to(_src)), recursive=False)

    result = put(_stream, FOLDER_IDS["Claude-Uploads"], host_key(), date, ".tar", manifest,
                log_path_=log_path(config_dir), who=who, rclone=rclone)
    _append_jsonl(idx_path, dict(date=date, listing_sha256=listing_sha256, files=len(files),
                                 bytes=result["bytes"], drive=result["drive"]))
    return result


# =========================================================================== 4. docker-volumes
def _n8n_cmd(volume: str) -> list[str]:
    return [_docker_bin(), "run", "--rm", "-v", f"{volume}:/v:ro", "alpine", "tar", "cf", "-",
            "--exclude=./config", "-C", "/v", "."]


def _pgdump_cmd(container: str, user: str) -> list[str]:
    return [_docker_bin(), "exec", container, "pg_dumpall", "-U", user]


def _copy_subprocess_stdout(cmd: list[str], sink: _Sink) -> None:
    """docker's own stdout IS the tar stream -- forwarded byte for byte, never re-tarred."""
    with tempfile.TemporaryFile() as errf:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf)
        try:
            while True:
                chunk = proc.stdout.read(1 << 20)
                if not chunk:
                    break
                sink.write(chunk)
        finally:
            proc.stdout.close()
        rc = proc.wait()
        if rc != 0:
            errf.seek(0)
            raise DriveLegError(f"command failed rc={rc} ({' '.join(cmd)}): {errf.read()[-400:]!r}")


def _copy_pgdump_gzip(cmd: list[str], sink: _Sink) -> None:
    """pg_dumpall's stdout, gzipped with the stdlib gzip module (no external `gzip` binary --
    stdlib-only requirement) straight into the sink."""
    with tempfile.TemporaryFile() as errf:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf)
        try:
            with gzip.GzipFile(fileobj=sink, mode="wb") as gz:
                while True:
                    chunk = proc.stdout.read(1 << 20)
                    if not chunk:
                        break
                    gz.write(chunk)
        finally:
            proc.stdout.close()
        rc = proc.wait()
        if rc != 0:
            errf.seek(0)
            raise DriveLegError(f"pg_dumpall failed rc={rc} ({' '.join(cmd)}): {errf.read()[-400:]!r}")


def docker_volumes(*, config_dir: Path, volumes: list[str] | None = None, dry_run: bool = False,
                   pg_container: str = "org-postgres", pg_user: str = "org",
                   rclone: str | None = None, who: str | None = None,
                   now: float | None = None) -> dict:
    """n8n_data -> `docker run --rm -v n8n_data:/v:ro alpine tar cf - --exclude=./config -C /v .`
    streamed as Docker-Volumes/contabo/n8n_data/<date>.tar (config excluded -- it holds n8n's
    encryptionKey, a secret; manifest carries the `excluded` note). org-pgdata -> `docker exec
    <pg_container> pg_dumpall -U <pg_user>` gzipped as .../org-pgdata/<date>.sql.gz. Never
    deletes anything local (there is nothing local to delete -- both streams go straight from
    docker's own stdout to the relay). --dry-run prints the docker commands and touches
    neither docker nor the relay."""
    who = who or _default_who()
    now = time.time() if now is None else now
    date = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    volumes = volumes or ["n8n_data", "org-pgdata"]
    report: dict = {"dry_run": dry_run, "volumes": []}

    for n, vol in enumerate(volumes, 1):
        if vol == "n8n_data":
            cmd = _n8n_cmd(vol)
            ext = ".tar"
            excluded = ["config (n8n encryptionKey; restore it from the secrets bundle, see "
                        "registry row)"]
            restore = (f"docker volume create {vol}; rclone cat "
                      f'"gdrive:contabo/{vol}/{date}{ext}" --drive-root-folder-id '
                      f'{FOLDER_IDS["Docker-Volumes"]} | docker run --rm -i -v {vol}:/v alpine '
                      f"tar xf - -C /v   (config excluded: restore encryptionKey from the "
                      f"secrets bundle)")

            def _stream(sink, _cmd=cmd):
                _copy_subprocess_stdout(_cmd, sink)
        elif vol == "org-pgdata":
            cmd = _pgdump_cmd(pg_container, pg_user)
            ext = ".sql.gz"
            excluded = []
            restore = (f'rclone cat "gdrive:contabo/{vol}/{date}{ext}" --drive-root-folder-id '
                      f'{FOLDER_IDS["Docker-Volumes"]} | gunzip | docker exec -i {pg_container} '
                      f"psql -U {pg_user}")

            def _stream(sink, _cmd=cmd):
                _copy_pgdump_gzip(_cmd, sink)
        else:
            print(f"[{n}/{len(volumes)}] docker-volumes {vol}: unknown volume, skipping")
            report["volumes"].append(dict(volume=vol, skipped=True, reason="unknown volume"))
            continue

        print(f"[{n}/{len(volumes)}] docker-volumes {vol}: {' '.join(cmd)}")
        if dry_run:
            report["volumes"].append(dict(volume=vol, dry_run=True, cmd=cmd,
                                          dest=f"contabo/{vol}/{date}{ext}"))
            continue

        manifest = build_manifest(name=date, machine="contabo", source=f"docker volume {vol}",
                                  files=[], restore=restore, excluded=excluded)
        try:
            result = put(_stream, FOLDER_IDS["Docker-Volumes"], f"contabo/{vol}", date, ext,
                        manifest, log_path_=log_path(config_dir), who=who, rclone=rclone)
        except DriveLegError as exc:
            print(f"    FAILED: {exc}")
            report["volumes"].append(dict(volume=vol, verified=False, error=str(exc)))
            continue
        report["volumes"].append(dict(volume=vol, verified=True, bytes=result["bytes"]))
    return report


# =========================================================================== 5. blueprints
def _find_blueprint_dirs(state_dir: Path, only_machine: str | None = None) -> list[dict]:
    if not state_dir.is_dir():
        return []
    out = []
    for d in sorted(state_dir.iterdir()):
        if not d.is_dir():
            continue
        m = BLUEPRINT_RE.match(d.name)
        if not m:
            continue
        machine = m.group("machine")
        if only_machine and machine != only_machine:
            continue
        raw = m.group("date")
        out.append(dict(machine=machine, date=f"{raw[0:4]}-{raw[4:6]}-{raw[6:8]}", dir=d, name=d.name))
    return out


def blueprints(*, state_dir: Path, config_dir: Path, only_machine: str | None = None,
               dry_run: bool = False, rclone: str | None = None, who: str | None = None) -> dict:
    """state/<machine>-blueprint-<date>/ dirs (default: every one present in state_dir) ->
    Machine-Blueprints/<machine>/<date>/<machine>-blueprint-<date>.tar + manifest. Skips a
    dir whose tar sha256 is already recorded in blueprint-archive-index.jsonl. Never deletes
    the source dir -- git is the primary copy; the temp tar this function builds to compute
    the sha256 before uploading is its own scratch file, removed in `finally` regardless of
    outcome."""
    who = who or _default_who()
    dirs = _find_blueprint_dirs(state_dir, only_machine)
    idx_path = blueprint_index_path(config_dir)
    known_sha256 = {row.get("sha256") for row in _read_jsonl(idx_path)}
    report: dict = {"dry_run": dry_run, "blueprints": []}

    for n, bp in enumerate(dirs, 1):
        base_name = f"{bp['machine']}-blueprint-{bp['date']}"
        files = sorted(p for p in bp["dir"].rglob("*") if p.is_file())
        total_bytes = sum(p.stat().st_size for p in files)
        print(f"[{n}/{len(dirs)}] blueprints {base_name}: {len(files)} files, {total_bytes} B")
        if dry_run:
            report["blueprints"].append(dict(machine=bp["machine"], date=bp["date"],
                                              files=len(files), bytes=total_bytes, dry_run=True))
            continue

        tmp_fd, tmp_name = tempfile.mkstemp(prefix="drive_leg_blueprint_", suffix=".tar")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        try:
            with tarfile.open(tmp_path, mode="w") as tf:
                for p in files:
                    tf.add(p, arcname=str(p.relative_to(bp["dir"].parent)), recursive=False)
            tar_sha256 = _sha256_file(tmp_path)
            if tar_sha256 in known_sha256:
                print("    already archived (same sha256), skipping")
                report["blueprints"].append(dict(machine=bp["machine"], date=bp["date"],
                                                  skipped=True, reason="sha256 already archived"))
                continue

            manifest = build_manifest(
                name=base_name, machine=bp["machine"], source=str(bp["dir"]),
                files=[dict(path=str(p.relative_to(bp["dir"].parent)), size=p.stat().st_size,
                            mtime_ns=p.stat().st_mtime_ns, sha256=_sha256_file(p)) for p in files],
                restore=f"git checkout state/{bp['name']}/  (git is the primary copy; this Drive "
                         f"tar is a redundant copy)")

            def _stream(sink, _tmp=tmp_path):
                with _tmp.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        sink.write(chunk)

            try:
                result = put(_stream, FOLDER_IDS["Machine-Blueprints"], f"{bp['machine']}/{bp['date']}",
                            base_name, ".tar", manifest, log_path_=log_path(config_dir), who=who,
                            rclone=rclone)
            except DriveLegError as exc:
                print(f"    FAILED: {exc}")
                report["blueprints"].append(dict(machine=bp["machine"], date=bp["date"],
                                                  verified=False, error=str(exc)))
                continue
            _append_jsonl(idx_path, dict(machine=bp["machine"], date=bp["date"], sha256=tar_sha256,
                                         drive=result["drive"]))
            known_sha256.add(tar_sha256)
            report["blueprints"].append(dict(machine=bp["machine"], date=bp["date"], verified=True,
                                             bytes=result["bytes"]))
        finally:
            tmp_path.unlink(missing_ok=True)
    return report


SECRET_PATTERNS = (".env", ".env.*", "*.key", "*.pem", "credentials", "rclone.conf",
                   "hosts.yml", ".credentials.json", "auth*.json", "oauth*")


def _runner_secret(path: Path) -> bool:
    return any(fnmatch.fnmatchcase(part.lower(), pattern)
               for part in path.parts for pattern in SECRET_PATTERNS)


def _linked(path: Path) -> bool:
    """Junctions and all other Windows reparse points are links, too."""
    try:
        st = path.lstat()
        return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)
    except FileNotFoundError:
        return False


@contextmanager
def _open_windows_source(path, delete=False):
    """Pin every component without delete sharing; open reparse points themselves.

    Holding parent handles prevents junction substitution during the read.
    No Unix flag emulation or check-then-follow fallback is safe here.
    """
    import ctypes
    from ctypes import wintypes
    import msvcrt
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    create = api.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = api.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    info = api.GetFileInformationByHandleEx
    info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    class Attributes(ctypes.Structure):
        _fields_ = [('attributes', wintypes.DWORD), ('tag', wintypes.DWORD)]
    handles = []
    try:
        for component in [*reversed(path.parents), path]:
            access = 0x80000000 | (0x10000 if delete and component == path else 0)
            handle = create(str(component), access, 1, None, 3, 0x02200000, None)
            if handle == wintypes.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
            attrs = Attributes()
            if not info(handle, 9, ctypes.byref(attrs), ctypes.sizeof(attrs)):
                raise ctypes.WinError(ctypes.get_last_error())
            if attrs.attributes & 0x400:
                raise DriveLegError('refusing reparse point source')
        fd = msvcrt.open_osfhandle(handles[-1], os.O_RDONLY | os.O_BINARY)
        handles.pop()  # fd now owns the final handle
        with os.fdopen(fd, 'rb') as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise DriveLegError('not a regular source')
            yield source
    finally:
        for handle in reversed(handles):
            close(handle)


def _mark_windows_delete(source):
    """Delete the verified open file, never re-traverse its pathname."""
    import ctypes
    from ctypes import wintypes
    import msvcrt
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    dispose = api.SetFileInformationByHandle
    dispose.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    flag = ctypes.c_ubyte(1)
    if not dispose(msvcrt.get_osfhandle(source.fileno()), 4, ctypes.byref(flag), ctypes.sizeof(flag)):
        raise ctypes.WinError(ctypes.get_last_error())


def _open_runner_source(path: Path):
    """Open a regular member without following substituted symlink components."""
    path = path.absolute()
    if os.name == 'nt':
        return _open_windows_source(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(path.anchor, flags | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        source = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(source).st_mode):
        os.close(source)
        raise DriveLegError(f"not a regular source: {path}")
    return os.fdopen(source, "rb")


def runner_state(*, config_dir: Path, runner: str = "all", dry_run: bool = False,
                 home: Path | None = None, policy_path: Path | None = None,
                 now: float | None = None, rclone: str | None = None) -> dict:
    """Freeze old regular files; verify tar AND manifest before deleting any source.

    Policy entries accept retention_days and paths [{path, action: drive|delete}].
    Plain path strings (archive) and log_paths (discard) are also accepted.
    No symlinks are followed. Each root gets one uniquely named tar and manifest.
    AGY log deletion is deferred until all uploads succeed, including relay health.
    """
    home = home or Path(host_config()["home"])
    now = time.time() if now is None else now
    policy_path = policy_path or ROOT / "config/storage-policy.yaml"
    policy = yaml.safe_load(policy_path.read_text()) if policy_path.exists() else {}
    runners = (policy or {}).get("runners", {})
    defaults = {"codex": ["~/.codex/sessions"], "agy": [
        "~/.gemini/antigravity-cli/conversations", "~/.gemini/antigravity-cli/brain"]}
    # Runner-State/<machine>/: the host this runs on (ORG_HOST, else by OS), never a fixed name.
    machine = host_key()
    report = dict(failed=0, deleted_files=0, dry_run=dry_run)
    pending = []
    logs = []
    for name in defaults if runner == "all" else [runner]:
        settings = (runners.get(name) or (runners.get("agy-gemini") or runners.get("agy-claude")
                    if name == "agy" else {}) or {})
        days = float(settings.get("retention_days", 7))
        if days < 0:
            raise DriveLegError("retention_days must not be negative")
        paths = settings.get("paths", defaults[name])
        log_paths = settings.get("log_paths", ["~/.gemini/antigravity-cli/log"]
                                 if name == "agy" and "paths" not in settings else [])
        sources = []
        for item in paths:
            if isinstance(item, dict):
                if item.get("action", "drive") not in ("drive", "delete"):
                    raise DriveLegError(f"unknown runner path action: {item.get('action')}")
                sources.append((item["path"], item.get("action") == "delete"))
            else:
                sources.append((item, False))
        sources.extend((p, True) for p in log_paths)
        for raw, discard in sources:
            expanded = str(raw).replace("$HOME", str(home)).replace("$CLAUDE_CONFIG_DIR", str(config_dir))
            root = home / expanded[2:] if expanded.startswith("~/") else Path(expanded)
            if any(_linked(p) for p in [root, *root.parents]):
                print(f"runner-state skip symlink root: {root}")
                continue
            frozen = []
            for parent, dirs, files in os.walk(root, followlinks=False):
                dirs[:] = [d for d in dirs if not _linked(Path(parent) / d)]
                for filename in sorted(files):
                    path = Path(parent) / filename
                    if _linked(path) or not path.is_file():
                        continue
                    if _runner_secret(path):
                        print(f"runner-state skip secret: {path}")
                        continue
                    st = path.stat()
                    if st.st_mtime < now - days * 86400:
                        frozen.append((path, st.st_size, st.st_mtime_ns))
            print(f"runner-state {name}: {root}: {len(frozen)} files, "
                  f"{sum(s for _, s, _ in frozen)} B, "
                  f"{'delete logs (no upload)' if discard else f'archive to Runner-State/{machine}/' + name}, "
                  f"older than {days:g} days" + (" [dry-run]" if dry_run else ""))
            if dry_run or not frozen:
                continue
            if discard:
                logs.extend(frozen)
                continue
            # A disk-backed snapshot bounds memory and makes quota retries replayable.
            # Hash the bytes actually archived, not a second potentially changed read.
            try:
                with tempfile.TemporaryFile() as archive:
                    members = []
                    with tarfile.open(fileobj=archive, mode="w") as tf:
                        for path, size, mtime in frozen:
                            with _open_runner_source(path) as src:
                                st = os.fstat(src.fileno())
                                if st.st_size != size or st.st_mtime_ns != mtime:
                                    raise DriveLegError(f"source changed: {path}")
                                info = tarfile.TarInfo(path.relative_to(root).as_posix())
                                info.size = size
                                info.mtime = st.st_mtime
                                info.mode = st.st_mode & 0o777
                                digest = hashlib.md5()
                                class Reader:
                                    def read(self, n):
                                        data = src.read(n)
                                        digest.update(data)
                                        return data
                                tf.addfile(info, Reader())
                                after = os.fstat(src.fileno())
                                if (after.st_size, after.st_mtime_ns) != (size, mtime):
                                    raise DriveLegError(f"source changed during archive: {path}")
                                members.append(dict(path=info.name, size=size, md5=digest.hexdigest()))
                    base = f"{root.name}-{time.time_ns()}"
                    manifest = build_manifest(name=base, machine=machine, source=str(root),
                        files=members, restore=f"Extract tar into {root}")
                    def stream(sink):
                        archive.seek(0)
                        shutil.copyfileobj(archive, sink)
                    result = put(stream, FOLDER_IDS["family"], f"Runner-State/{machine}/{name}",
                                 base, ".tar", manifest, log_path_=log_path(config_dir),
                                 who=_default_who(), rclone=rclone)
                    if result.get("verified") is not True:
                        raise DriveLegError("archive not verified")
                    pending.extend(frozen)
            except (OSError, DriveLegError) as exc:
                print(f"    FAILED: {exc}")
                report["failed"] += 1
    if not dry_run and not report["failed"]:
        # Even a log-only run must fail closed when the winbox relay is down.
        if logs and not pending:
            _lsjson(rclone or rclone_path(), FOLDER_IDS["family"], "")
        report["deleted_files"] = _delete_verified(pending)
        for path, size, mtime in logs:
            removed = _delete_verified([(path, size, mtime)])
            _append_jsonl(config_dir / "logs" / "runner-state.jsonl",
                          dict(action="delete-log", path=str(path), removed=removed))
            report["deleted_files"] += removed
    return report


# =========================================================================== CLI
# =========================================================================== 6. state-db
def state_db_index_path(config_dir_: Path) -> Path:
    return config_dir_ / "logs" / "state-db-archive-index.jsonl"


def _pg_dump_cmd_env(url: str) -> tuple[list[str], dict]:
    """pg_dump's argv and env for `url`, with the password moved into PGPASSWORD.
    argv is readable by every user on the box (`ps`), and the failure message
    below prints it, so only the password-free URL goes there."""
    parts = urllib.parse.urlsplit(url)
    env = dict(os.environ)
    if parts.password is not None:
        env["PGPASSWORD"] = urllib.parse.unquote(parts.password)
        userinfo, hostport = parts.netloc.rsplit("@", 1)
        parts = parts._replace(netloc=f"{userinfo.split(':', 1)[0]}@{hostport}")
    return ["pg_dump", "--no-password", urllib.parse.urlunsplit(parts)], env


def _state_db_pg(*, url: str, idx_path: Path, date: str, dry_run: bool,
                  rclone: str | None, who: str, config_dir: Path) -> dict:
    """ORG_DB_URL branch (ADR 0025): the org ledger lives in the Postgres hub, so a
    file copy of the (now stale/absent) local state/tasks.db would back up nothing.
    `pg_dump "$ORG_DB_URL"` replaces the sqlite3 online-backup copy -- same
    destination naming/skip-if-unchanged/manifest shape as the SQLite branch below,
    ".sql.gz" instead of ".sqlite.gz". Fails loudly (DriveLegError) if pg_dump is
    not on PATH -- a missing tool must never be mistaken for "nothing changed"."""
    rows = _read_jsonl(idx_path)
    last = rows[-1] if rows else None
    drive = (last or {}).get("drive")
    done = str(drive.get("remote_path", "") if isinstance(drive, dict) else drive or "")
    if last and last.get("date") == date and done.endswith(".sql.gz"):
        # One dump per date: the same name again would replace the earlier
        # upload in place (CXO_Rules_GDrive_Filing rule 11).
        print(f"[1/1] state-db tasks-{date}: already on Drive today ({done}), skipping")
        return dict(skipped=True, reason="already backed up today", drive=done)
    if not shutil.which("pg_dump"):
        raise DriveLegError(
            "ORG_DB_URL is set but pg_dump is not on PATH -- cannot back up the org ledger"
        )
    cmd, env = _pg_dump_cmd_env(url)
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    if proc.returncode != 0:
        raise DriveLegError(
            f"pg_dump failed rc={proc.returncode} ({' '.join(cmd)}): {proc.stderr[-400:]!r}"
        )
    dump = proc.stdout
    size = len(dump)
    sha = hashlib.sha256(dump).hexdigest()
    print(f"[1/1] state-db tasks-{date}: {size} B, sha256 {sha[:12]}... (pg_dump $ORG_DB_URL)")
    if last and last.get("sha256") == sha:
        print(f"    unchanged since {last.get('date')}, skipping")
        return dict(skipped=True, reason="unchanged", sha256=sha, bytes=size)
    if dry_run:
        return dict(dry_run=True, sha256=sha, bytes=size)
    manifest = build_manifest(
        name=f"tasks-{date}", machine="contabo", source="pg_dump $ORG_DB_URL",
        files=[dict(path="tasks.sql", size=size, mtime_ns=time.time_ns(), sha256=sha)],
        restore=(f'rclone copy "gdrive:contabo/tasks-{date}.sql.gz" . --drive-root-folder-id '
                 f'{FOLDER_IDS["State-DB"]} && gunzip tasks-{date}.sql.gz && '
                 f'psql "$ORG_DB_URL" -f tasks-{date}.sql'),
        extra={"backup_api": "pg_dump", "gzip": True},
    )

    def _stream(sink, _data=dump):
        with gzip.GzipFile(fileobj=sink, mode="wb", mtime=0) as gz:
            gz.write(_data)

    result = put(_stream, FOLDER_IDS["State-DB"], "contabo", f"tasks-{date}", ".sql.gz",
                 manifest, log_path_=log_path(config_dir), who=who, rclone=rclone)
    _append_jsonl(idx_path, dict(date=date, sha256=sha, bytes_db=size, bytes=result["bytes"],
                                 drive=result["drive"]))
    return result


def state_db(*, config_dir: Path, db_path: Path | None = None, dry_run: bool = False,
             rclone: str | None = None, who: str | None = None, now: float | None = None) -> dict:
    """state/tasks.db (this box's org task ledger: SQLite, gitignored, sole copy) ->
    State-DB/contabo/tasks-<date>.sqlite.gz + manifest. The copy comes from sqlite3's online
    backup API -- never a cp of a live database -- and is gzipped on the way into put().
    Skips when the copy's sha256 equals the previous run's (state-db-archive-index.jsonl).
    Never deletes. Registry row: <hq>/Agents/Core/state/tasks.db (config/machine-contract.yaml).

    ORG_DB_URL set (ADR 0025, lib.db.pg_url()): delegates to `_state_db_pg` -- a local
    file copy backs up nothing once the ledger lives in the Postgres hub. ORG_DB_URL
    unset: SQLite behaviour below, byte-for-byte unchanged."""
    from lib import db as db_lib
    who = who or _default_who()
    now = time.time() if now is None else now
    date = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    idx_path = state_db_index_path(config_dir)
    url = db_lib.pg_url()
    if url:
        return _state_db_pg(url=url, idx_path=idx_path, date=date, dry_run=dry_run,
                            rclone=rclone, who=who, config_dir=config_dir)

    import sqlite3
    src = Path(db_path) if db_path else ROOT / "state" / "tasks.db"
    if src.is_dir():
        # The hub-cutover tombstone: the ledger lives in Postgres, and only the
        # ORG_DB_URL branch above backs it up. A run that lands here was started
        # without the env wrapper; "not found, skipping" would hide that forever.
        raise DriveLegError(
            f"{src} is the hub-cutover tombstone and ORG_DB_URL is unset -- run the leg "
            "through scripts/hub/with-org-db-env.sh so pg_dump backs up the hub")
    if not src.is_file():
        print(f"[1/1] state-db: {src} not found, skipping")
        return dict(skipped=True, reason="missing", source=str(src))
    with tempfile.TemporaryDirectory() as td:
        snap = Path(td) / "tasks.db"
        con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(str(snap))
            try:
                con.backup(dst)
            finally:
                dst.close()
        finally:
            con.close()
        size = snap.stat().st_size
        sha = _sha256_file(snap)
        rows = _read_jsonl(idx_path)
        last = rows[-1] if rows else None
        print(f"[1/1] state-db tasks-{date}: {size} B, sha256 {sha[:12]}... (from {src})")
        if last and last.get("sha256") == sha:
            print(f"    unchanged since {last.get('date')}, skipping")
            return dict(skipped=True, reason="unchanged", sha256=sha, bytes=size)
        if dry_run:
            return dict(dry_run=True, sha256=sha, bytes=size)
        manifest = build_manifest(
            name=f"tasks-{date}", machine="contabo", source=str(src),
            files=[dict(path="tasks.db", size=size, mtime_ns=src.stat().st_mtime_ns, sha256=sha)],
            restore=(f'rclone copy "gdrive:contabo/tasks-{date}.sqlite.gz" . --drive-root-folder-id '
                     f'{FOLDER_IDS["State-DB"]} && gunzip tasks-{date}.sqlite.gz && '
                     f"stop the org daemon, then mv tasks-{date}.sqlite {src}"),
            extra={"backup_api": "sqlite3.Connection.backup", "gzip": True},
        )
        data = snap.read_bytes()

    def _stream(sink, _data=data):
        with gzip.GzipFile(fileobj=sink, mode="wb", mtime=0) as gz:
            gz.write(_data)

    result = put(_stream, FOLDER_IDS["State-DB"], "contabo", f"tasks-{date}", ".sqlite.gz",
                 manifest, log_path_=log_path(config_dir), who=who, rclone=rclone)
    _append_jsonl(idx_path, dict(date=date, sha256=sha, bytes_db=size, bytes=result["bytes"],
                                 drive=result["drive"]))
    return result


def _format_df(tag: str, path: str = "/") -> str:
    du = shutil.disk_usage(path)
    gib = 1024 ** 3
    pct = (du.used / du.total * 100.0) if du.total else 0.0
    return (
        f"df {path} [{tag}]: total={du.total / gib:.2f} GiB "
        f"used={du.used / gib:.2f} GiB free={du.free / gib:.2f} GiB used_pct={pct:.1f}%"
    )


def closed_agy(
    *,
    config_dir: Path,
    days: float = 7.0,
    dry_run: bool = False,
    print_df: bool = False,
    home: Path | None = None,
    now: float | None = None,
    rclone: str | None = None,
) -> dict:
    """Archive and remove ONLY closed AGY rooms inactive for > `days` (Q-20261230-1227-56cd).

    Scans both `~/.gemini/antigravity` (`agy-app`) and `~/.gemini/antigravity-cli` (`agy-cli`).
    For each `<uuid>` room under `brain/`, computes `newest_mtime` across EVERY file inside
    `brain/<uuid>/` and `conversations/<uuid>.pb` (no symlinks followed via `_linked`). A room
    is eligible ONLY when `newest_mtime < now - days * 86400`, so active rooms keep 100% of
    their files including older attachments. Never touches ComfyRunpod or `_runner_secret` files.
    """
    if days < 0:
        raise DriveLegError("days must not be negative")
    home = home or Path(host_config()["home"])
    now = time.time() if now is None else now
    cutoff = now - float(days) * 86400.0
    machine = host_key()
    who = _default_who()
    if print_df:
        print(_format_df("before"))

    roots = (
        ("agy-app", home / ".gemini" / "antigravity"),
        ("agy-cli", home / ".gemini" / "antigravity-cli"),
    )
    report: dict = {
        "dry_run": dry_run,
        "days": float(days),
        "roots": [],
        "failed": 0,
        "deleted_files": 0,
        "closed_rooms": 0,
        "open_rooms": 0,
    }

    for label, base_root in roots:
        entry: dict = {
            "label": label,
            "root": str(base_root),
            "rooms_closed": [],
            "rooms_open": [],
            "files": 0,
            "bytes": 0,
            "deleted_files": 0,
        }
        if any(_linked(p) for p in [base_root, *base_root.parents]) or not base_root.is_dir():
            print(f"closed-agy {label}: {base_root}: absent or symlink, skipping")
            report["roots"].append(entry)
            continue
        brain_dir = base_root / "brain"
        conv_dir = base_root / "conversations"
        if _linked(brain_dir) or not brain_dir.is_dir():
            print(f"closed-agy {label}: {brain_dir}: absent or symlink, skipping")
            report["roots"].append(entry)
            continue

        conv_dir_ok = not _linked(conv_dir) and conv_dir.is_dir()
        eligible_files: list[Path] = []
        prune_dirs: list[Path] = []
        for room_dir in sorted(brain_dir.iterdir()):
            if _linked(room_dir) or not room_dir.is_dir() or not UUID_RE.match(room_dir.name):
                continue
            uuid = room_dir.name
            room_all_files: list[Path] = []
            room_archivable: list[Path] = []
            room_dirs: list[Path] = [room_dir]
            for parent, dirs, files in os.walk(room_dir, followlinks=False):
                kept_dirs = []
                for d in sorted(dirs):
                    dp = Path(parent) / d
                    if _linked(dp):
                        continue
                    kept_dirs.append(d)
                    room_dirs.append(dp)
                dirs[:] = kept_dirs
                for filename in sorted(files):
                    fp = Path(parent) / filename
                    if _linked(fp) or not fp.is_file():
                        continue
                    room_all_files.append(fp)
                    if _runner_secret(fp):
                        print(f"closed-agy skip secret: {fp}")
                        continue
                    room_archivable.append(fp)
            if conv_dir_ok:
                conv_pb = conv_dir / f"{uuid}.pb"
                if not _linked(conv_pb) and conv_pb.is_file():
                    room_all_files.append(conv_pb)
                    if not _runner_secret(conv_pb):
                        room_archivable.append(conv_pb)

            if not room_all_files:
                continue
            newest_mtime = max(p.stat().st_mtime for p in room_all_files)
            if newest_mtime >= cutoff:
                entry["rooms_open"].append(uuid)
                continue
            entry["rooms_closed"].append(uuid)
            eligible_files.extend(room_archivable)
            prune_dirs.extend(room_dirs)

        report["closed_rooms"] += len(entry["rooms_closed"])
        report["open_rooms"] += len(entry["rooms_open"])
        if not eligible_files:
            print(
                f"closed-agy {label}: {len(entry['rooms_closed'])} closed, "
                f"{len(entry['rooms_open'])} open, 0 archivable files"
            )
            report["roots"].append(entry)
            continue

        frozen = []
        for p in eligible_files:
            st = p.stat()
            frozen.append((p, st.st_size, st.st_mtime_ns))
        total_bytes = sum(sz for _, sz, _ in frozen)
        entry["files"] = len(frozen)
        entry["bytes"] = total_bytes
        print(
            f"closed-agy {label}: {base_root}: {len(entry['rooms_closed'])} closed room(s), "
            f"{len(entry['rooms_open'])} open kept, {len(frozen)} files, {total_bytes} B -> "
            f"Runner-State/{machine}/agy (older than {days:g} days)"
            + (" [dry-run]" if dry_run else "")
        )
        if dry_run:
            report["roots"].append(entry)
            continue

        try:
            with tempfile.TemporaryFile() as archive:
                members = []
                with tarfile.open(fileobj=archive, mode="w") as tf:
                    for path, size, mtime_ns in frozen:
                        with _open_runner_source(path) as src:
                            st = os.fstat(src.fileno())
                            if st.st_size != size or st.st_mtime_ns != mtime_ns:
                                raise DriveLegError(f"source changed: {path}")
                            info = tarfile.TarInfo(path.relative_to(base_root).as_posix())
                            info.size = size
                            info.mtime = st.st_mtime
                            info.mode = st.st_mode & 0o777
                            digest = hashlib.md5()

                            class _Reader:
                                def read(self, n):
                                    data = src.read(n)
                                    digest.update(data)
                                    return data

                            tf.addfile(info, _Reader())
                            after = os.fstat(src.fileno())
                            if (after.st_size, after.st_mtime_ns) != (size, mtime_ns):
                                raise DriveLegError(f"source changed during archive: {path}")
                            members.append(dict(path=info.name, size=size, md5=digest.hexdigest()))
                base_name = f"{label}-{time.time_ns()}"
                manifest = build_manifest(
                    name=base_name,
                    machine=machine,
                    source=str(base_root),
                    files=members,
                    restore=f"Extract tar into {base_root}",
                    extra={"closed_rooms": entry["rooms_closed"], "retention_days": float(days)},
                )

                def _stream(sink):
                    archive.seek(0)
                    shutil.copyfileobj(archive, sink)

                result = put(
                    _stream,
                    FOLDER_IDS["family"],
                    f"Runner-State/{machine}/agy",
                    base_name,
                    ".tar",
                    manifest,
                    log_path_=log_path(config_dir),
                    who=who,
                    rclone=rclone,
                )
                if result.get("verified") is not True:
                    raise DriveLegError("archive not verified")
            removed = _delete_verified(frozen, prune_dirs)
            entry["verified"] = True
            entry["tar_name"] = result.get("tar_name")
            entry["drive"] = result.get("drive")
            entry["deleted_files"] = removed
            report["deleted_files"] += removed
        except (OSError, DriveLegError) as exc:
            print(f"    FAILED: {exc}")
            entry["verified"] = False
            entry["error"] = str(exc)
            report["failed"] += 1
        report["roots"].append(entry)

    if print_df:
        print(_format_df("after"))
    return report


def lineposter(*, config_dir: Path, dry_run: bool = False, rclone: str | None = None,
               source: Path | None = None) -> dict:
    """Weekly upload-only snapshot; exclude secrets, verify tar and manifest by ID."""
    from tools.disksteward_p2 import backup, LINEPOSTER
    if dry_run:
        print('LinePoster: dated tar + manifest -> BACKUP/MoonieX HQ/Projects/contabo/LinePoster/; no deletion [dry-run]')
        return dict(dry_run=True)
    return backup(source or LINEPOSTER, 'Projects/contabo/LinePoster',
                  config_dir=config_dir, rclone=rclone)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="drive_leg.py",
                                 description="Contabo's Drive leg of the Machine Contract")
    sub = ap.add_subparsers(dest="command", required=True)
    lp = sub.add_parser('lineposter', help='weekly upload-only LinePoster backup')
    lp.add_argument('--dry-run', action='store_true')

    rs = sub.add_parser("runner-state", help="archive old Codex / AGY state to Drive")
    rs.add_argument("--runner", choices=["codex", "agy", "all"], default="all")
    rs.add_argument("--dry-run", action="store_true")

    ca = sub.add_parser("closed-agy", help="archive and delete ONLY closed AGY rooms inactive > N days")
    ca.add_argument("--days", type=float, default=7.0)
    ca.add_argument("--dry-run", action="store_true")
    ca.add_argument("--print-df", action="store_true")

    t = sub.add_parser("transcripts", help="archive Claude Code session transcripts to Drive")
    t.add_argument("--min-age-days", type=float, default=7)
    t.add_argument("--only-slug")
    t.add_argument("--max-days", type=int)
    t.add_argument("--dry-run", action="store_true")

    r = sub.add_parser("restore-transcript", help="restore one archived session")
    r.add_argument("uuid_prefix")

    u = sub.add_parser("uploads", help="archive $CLAUDE_CONFIG_DIR/uploads/ to Drive")
    u.add_argument("--dry-run", action="store_true")

    d = sub.add_parser("docker-volumes", help="back up n8n_data + org-pgdata to Drive")
    d.add_argument("--volumes", default="n8n_data,org-pgdata")
    d.add_argument("--pg-container", default="org-postgres")
    d.add_argument("--pg-user", default="org")  # POSTGRES_USER of org-postgres; there is no "postgres" role (measured 2026-09-24)
    d.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("state-db", help="back up state/tasks.db (sqlite online backup, gzip) to Drive State-DB")
    s.add_argument("--db", help="path of the SQLite file (default state/tasks.db)")
    s.add_argument("--dry-run", action="store_true")

    b = sub.add_parser("blueprints", help="archive state/<machine>-blueprint-<date>/ dirs to Drive")
    b.add_argument("--only-machine")
    b.add_argument("--dry-run", action="store_true")

    args = ap.parse_args(argv)
    cfg_dir = config_dir()

    try:
        if args.command == 'lineposter':
            lineposter(config_dir=cfg_dir, dry_run=args.dry_run)
            return 0
        if args.command == "runner-state":
            return 1 if runner_state(config_dir=cfg_dir, runner=args.runner,
                                     dry_run=args.dry_run)["failed"] else 0
        if args.command == "closed-agy":
            return 1 if closed_agy(config_dir=cfg_dir, days=args.days,
                                   dry_run=args.dry_run, print_df=args.print_df)["failed"] else 0
        if args.command == "transcripts":
            report = transcripts(config_dir=cfg_dir, min_age_days=args.min_age_days,
                                 only_slug=args.only_slug, max_days=args.max_days,
                                 dry_run=args.dry_run)
            return 1 if report.get("failed") else 0

        if args.command == "restore-transcript":
            restore_transcript(args.uuid_prefix, config_dir=cfg_dir)
            return 0

        if args.command == "uploads":
            result = uploads(config_dir=cfg_dir, dry_run=args.dry_run)
            return 1 if result.get("verified") is False else 0

        if args.command == "docker-volumes":
            volumes = [v.strip() for v in args.volumes.split(",") if v.strip()]
            report = docker_volumes(config_dir=cfg_dir, volumes=volumes, dry_run=args.dry_run,
                                    pg_container=args.pg_container, pg_user=args.pg_user)
            failed = sum(1 for v in report["volumes"] if v.get("verified") is False)
            return 1 if failed else 0

        if args.command == "state-db":
            result = state_db(config_dir=cfg_dir, db_path=Path(args.db) if args.db else None,
                              dry_run=args.dry_run)
            return 1 if result.get("verified") is False else 0

        if args.command == "blueprints":
            report = blueprints(state_dir=ROOT / "state", config_dir=cfg_dir,
                               only_machine=args.only_machine, dry_run=args.dry_run)
            failed = sum(1 for row in report["blueprints"] if row.get("verified") is False)
            return 1 if failed else 0
    except Exception as exc:  # the CLI must always exit non-zero, never a raw traceback
        print(f"drive_leg.py: ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
