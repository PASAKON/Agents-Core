"""One driver at a time on a LINE OA browser tab, across processes on this host.

The gateway, `care_outbox drain` and the inbox reader all drive the same tab. The lock is
re-entrant inside one thread, because the gateway drains while it already holds its session.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path
import sys
import threading
import time
from typing import Iterator

_DEFAULT_DIR = Path("/opt/MoonieXHQ/Work/MoonieXCare/state")
_held = threading.local()


class TabBusy(RuntimeError):
    """Another process or thread is driving the tab."""


def _lock_path(port: int) -> Path:
    base = os.environ.get("CARE_TAB_LOCK_DIR")
    directory = Path(base) if base else (_DEFAULT_DIR if _DEFAULT_DIR.is_dir() else Path("/tmp"))
    return directory / f"oa-tab-{port}.lock"


@contextlib.contextmanager
def tab_lock(port: int = 9285, *, wait_s: float = 120) -> Iterator[None]:
    path = _lock_path(port)
    held = _held.__dict__.setdefault("paths", set())
    if path in held:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TabBusy(f"tab_busy:{port}")
                time.sleep(0.25)
        held.add(path)
        try:
            yield
        finally:
            held.discard(path)
    finally:
        os.close(fd)  # closing releases the lock


def take_tab(port: int, *, purpose: str, wait_s: float) -> contextlib.AbstractContextManager:
    """Enter the local lock and then the cross-host Console lock; return what to `__exit__`.

    A Console lock held by someone else means busy. A Console that cannot be reached does not
    stop the send: the local lock still keeps this host's drivers apart.
    """

    @contextlib.contextmanager
    def both() -> Iterator[None]:
        with tab_lock(port, wait_s=wait_s):
            from tools.home_lock import HomeLockHeld, default_owner, home_lock

            lock = home_lock(f"home:winbox:{port}", purpose=purpose, wait_s=wait_s,
                             owner=default_owner() or f"card-{os.getpid()}")  # a Run card has no session id
            try:
                lock.__enter__()
            except HomeLockHeld as exc:
                raise TabBusy(f"tab_busy:{port}") from exc
            except Exception as exc:  # noqa: BLE001
                print(f"tab lock: Console lock unavailable ({type(exc).__name__})", file=sys.stderr)
                lock = None
            try:
                yield
            finally:
                if lock is not None:
                    with contextlib.suppress(Exception):
                        lock.__exit__(None, None, None)

    held = both()
    held.__enter__()
    return held
