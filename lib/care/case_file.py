"""One folder per escalated customer that the COS session can read: the whole chat plus its pictures.

The COS runs as the unix user `sompong` and cannot open the root-only care store. The folder is
root-owned and group-readable, so `sompong` can read it and nothing it plants there can redirect a
write made by root. Nothing here writes to a database or sends a message.
"""
from __future__ import annotations

try:
    import grp
except ImportError:
    grp = None  # Windows has no grp module
import hashlib
import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

ROOT = Path("/var/lib/org-care-cases")
GROUP = "sompong"
KEEP_DAYS = 30
MAX_MESSAGES = 200
MAX_MEDIA = 20
MAX_MEDIA_BYTES = 25_000_000


def _own(path: Path, mode: int) -> None:
    gid = None
    if grp is not None:
        try:
            gid = int(grp.getgrnam(GROUP).gr_gid)
        except (KeyError, OSError):
            gid = None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return
    try:
        st = os.fstat(fd)
        if not (stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1)):
            return
        if gid is not None and hasattr(os, "geteuid") and os.geteuid() == 0 and hasattr(os, "fchown"):
            os.fchown(fd, -1, gid)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
    except (PermissionError, OSError):  # not Contabo, or not root: keep mode best-effort
        pass
    finally:
        os.close(fd)


def _prune(root: Path, now: float) -> None:
    for d in root.iterdir():
        if d.is_dir() and not d.is_symlink() and now - d.stat().st_mtime > KEEP_DAYS * 86400:
            shutil.rmtree(d, ignore_errors=True)


def _messages(conn: Any, customer_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for text, media, at in conn.execute(
        "SELECT text,media,received_at FROM care_queue WHERE customer_id=?", (customer_id,)
    ).fetchall():
        kinds = [str(m.get("type") or "") for m in json.loads(media or "[]") if isinstance(m, dict)]
        out.append({"at": at, "sender_id": customer_id, "from": "customer", "text": text, "kinds": kinds})
    for payload, state, at in conn.execute(
        "SELECT payload_json, state, COALESCE(sent_at, created_at) FROM care_outbox WHERE recipient_id=?",
        (customer_id,),
    ).fetchall():
        texts = [str(b.get("text") or "") for b in json.loads(payload or "[]") if isinstance(b, dict)]
        out.append({"at": at, "sender_id": "us", "from": "us", "text": "\n".join(texts), "state": state})
    out.sort(key=lambda m: str(m["at"] or ""))
    return out[-MAX_MESSAGES:]


def write(
    conn: Any,
    *,
    customer_id: str,
    display_name: str,
    account_slug: str,
    round_id: str,
    reason: str,
    oa_messages: list[dict[str, Any]] | None = None,
    media: list[str] | tuple[str, ...] = (),
    root: Path | None = None,
) -> Path:
    """Write (or refresh) the customer's case folder and return the path of its case.json."""
    root = root or ROOT
    now = time.time()
    root.mkdir(parents=True, exist_ok=True)
    _own(root, 0o750)
    _prune(root, now)
    d = root / f"{account_slug}-{hashlib.sha256(customer_id.encode()).hexdigest()[:12]}"
    d.mkdir(exist_ok=True)
    _own(d, 0o750)
    for src in (Path(m) for m in media if m):
        if not src.is_file() or src.is_symlink() or src.stat().st_size > MAX_MEDIA_BYTES:
            continue
        digest = hashlib.sha256(src.read_bytes()).hexdigest()[:10]
        dst = d / f"{digest}{src.suffix.lower()}"
        if not dst.exists():
            shutil.copyfile(src, dst)
            _own(dst, 0o640)
    files = sorted((f for f in d.iterdir() if f.name != "case.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    for old in files[MAX_MEDIA:]:
        old.unlink()
    case = d / "case.json"
    tmp = d / ".case.json.tmp"
    tmp.write_text(
        json.dumps(
            {
                "customer_id": customer_id,
                "display_name": display_name,
                "account": account_slug,
                "round_id": round_id,
                "reason": reason,
                "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                # Replies a person typed in LINE are only in `chat_on_screen`, never in `messages`.
                "messages": _messages(conn, customer_id),
                "chat_on_screen": (oa_messages or [])[-MAX_MESSAGES:],
                "media": [f.name for f in files[:MAX_MEDIA]],
            },
            ensure_ascii=False,
            indent=1,
            default=str,
        ),
        encoding="utf-8",
    )
    _own(tmp, 0o640)
    tmp.replace(case)
    os.utime(d, (now, now))
    return case
