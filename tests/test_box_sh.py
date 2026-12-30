"""Regression tests for scripts/paseo/box.sh foreign-UID non-o+x directory handling."""
from __future__ import annotations

import os
import re
import subprocess
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOX_SH = ROOT / "scripts" / "paseo" / "box.sh"


def test_box_sh_syntax_and_prune_rule() -> None:
    res = subprocess.run(["bash", "-n", str(BOX_SH)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    text = BOX_SH.read_text(encoding="utf-8")
    assert '! -user "$(id -u)" ! -perm -0001' in text


def test_box_sh_ancestor_filter_skips_foreign_uid_without_world_exec(monkeypatch) -> None:
    text = BOX_SH.read_text(encoding="utf-8")
    m = re.search(r"python3 -c '\n(.*?)\n' < \"\$cache/list\"", text, re.DOTALL)
    assert m, "expected python3 ancestor filter in scripts/paseo/box.sh"
    code = m.group(1)

    stat_map = {
        "/": (0, 0o040755),
        "/hq": (0, 0o040755),
        "/hq/Option": (1002, 0o040750),           # foreign UID, no o+x -> skip
        "/hq/Option/sub": (0, 0o040755),
        "/hq/PublicApp": (1002, 0o040755),        # foreign UID, o+x set -> keep
        "/hq/OwnPrivate": (0, 0o040700),          # caller UID -> keep
    }
    existing = {
        "/hq/Option/.env",
        "/hq/Option/sub/.env",
        "/hq/PublicApp/.env",
        "/hq/OwnPrivate/.env",
        "/hq/OwnPrivate/gone.env",
    }

    def fake_stat(p: str):
        if p not in stat_map:
            raise OSError("missing")
        uid, mode = stat_map[p]
        return types.SimpleNamespace(st_uid=uid, st_mode=mode)

    class _Buf:
        def __init__(self, data: bytes):
            self._data = data
            self.written = b""

        def read(self) -> bytes:
            return self._data

        def write(self, b: bytes) -> int:
            self.written += b
            return len(b)

    stdin_buf = _Buf(b"\0".join(p.encode() for p in existing) + b"\0")
    stdout_buf = _Buf(b"")
    fake_os = types.SimpleNamespace(
        getuid=lambda: 0,
        fsdecode=os.fsdecode,
        path=types.SimpleNamespace(
            exists=lambda p: p in existing and p != "/hq/OwnPrivate/gone.env",
            dirname=os.path.dirname,
        ),
        stat=fake_stat,
    )
    fake_sys = types.SimpleNamespace(
        stdin=types.SimpleNamespace(buffer=stdin_buf),
        stdout=types.SimpleNamespace(buffer=stdout_buf),
    )

    ns = {"__builtins__": __builtins__}
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "os":
            return fake_os
        if name == "sys":
            return fake_sys
        return real_import(name, *args, **kwargs)

    ns["__builtins__"] = {**vars(builtins), "__import__": fake_import}
    exec(compile(code, "box_sh_filter", "exec"), ns)

    kept = {p.decode() for p in stdout_buf.written.split(b"\0") if p}
    assert kept == {"/hq/PublicApp/.env", "/hq/OwnPrivate/.env"}
