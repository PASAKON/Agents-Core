"""Parametrize the specification's single backend boundary without editing it."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(TESTS_DIR), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def pytest_generate_tests(metafunc):
    if metafunc.module.__name__.split(".")[-1] == "test_lease_scenarios" and "backend" in metafunc.fixturenames:
        from lease_model import LeaseModel
        from lease_adapter import LeaseAdapter
        # Direct parametrization replaces only the backend fixture. The copied
        # specification and reference model stay byte-for-byte unchanged.
        metafunc.parametrize("backend", [LeaseModel, LeaseAdapter], ids=["reference", "lib.lease"])


# Live-transport guard (22 Dec 2026): a test run woke a real session and wrote to a
# real room. No test may type into tmux, reach another host, start an AGY turn or
# write a letter into a checkout's live inbox. A test that needs one of those paths
# installs its own fake, which replaces the guarded step.
class LiveTransportBlocked(RuntimeError):
    pass


def _under_tmp(path) -> bool:
    return Path(path).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())


def _live_inboxes() -> set:
    roots = {ROOT}
    dot_git = ROOT / ".git"
    if dot_git.is_file():  # a worktree: the main checkout's inbox is live too
        gitdir = Path(dot_git.read_text().partition("gitdir:")[2].strip())
        if len(gitdir.parents) > 2:
            roots.add(gitdir.parents[2])
    return {(r / "state" / "inbox").resolve() for r in roots}


def _blocked_reason(args, env) -> str:
    if isinstance(args, (str, bytes, os.PathLike)):
        return ""
    argv = [os.fsdecode(a) for a in args]
    if not argv:
        return ""
    env = os.environ if env is None else env
    name = os.path.basename(argv[0])
    if name == "tmux":
        private = {"-L", "-S"} & set(argv) or (env.get("TMUX_TMPDIR") and _under_tmp(env["TMUX_TMPDIR"]))
        typing = {"send-keys", "send", "paste-buffer", "send-prefix"} & set(argv)
        return "tmux typing" if typing and not private else ""
    if name in {"ssh", "scp", "osascript", "agy", "agentapi"} or argv[1:2] == ["agentapi"]:
        exe = shutil.which(argv[0], path=env.get("PATH")) or argv[0]
        return "" if _under_tmp(exe) else f"live transport: {name}"
    if "tools.mail_wake" in argv:            # harmless when its org root (inbox, locks) is a tmp folder
        return "" if env.get("ORG_ROOT") and _under_tmp(env["ORG_ROOT"]) else "detached wake runner"
    return ""


@pytest.fixture(autouse=True)
def _block_live_transport(monkeypatch):
    real_init = subprocess.Popen.__init__

    def guarded_init(self, args, *a, **kw):
        reason = _blocked_reason(args, kw.get("env"))
        if reason:
            raise LiveTransportBlocked(f"test tried {reason}; install a fake")
        real_init(self, args, *a, **kw)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded_init)

    from lib import mailbox

    real_send = mailbox.send
    live = _live_inboxes()

    def guarded_send(*a, **kw):
        base = kw.get("root") or mailbox.INBOX_ROOT
        if Path(base).resolve() in live:
            raise LiveTransportBlocked("test tried to write the live inbox; install a fake")
        return real_send(*a, **kw)

    monkeypatch.setattr(mailbox, "send", guarded_send)
