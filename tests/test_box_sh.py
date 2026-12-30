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


def _extract_secrets_fn() -> str:
    text = BOX_SH.read_text(encoding="utf-8")
    m = re.search(r"^(secrets\(\) \{\n.*?\n\})", text, re.MULTILINE | re.DOTALL)
    assert m, "expected secrets() function in scripts/paseo/box.sh"
    return m.group(1)


def test_secrets_skips_only_real_venv_and_hides_every_remaining_place(tmp_path: Path) -> None:
    hq = tmp_path / "hq"
    hq.mkdir()
    secret_name = ".e" + "nv"

    must_hide = [
        hq / secret_name,
        hq / "Agents" / secret_name,
        hq / "Agents" / "Core" / "worktrees" / "w1" / secret_name,
        hq / "Projects" / "Console" / secret_name,
        hq / "Work" / secret_name,
        hq / "Work" / "task-x" / "tmp" / secret_name,
        hq / "Work" / "task-x" / "__pycache__" / secret_name,
        hq / "Work" / "task-x" / ".pytest_cache" / secret_name,
        hq / "Work" / "task-x" / ".mypy_cache" / secret_name,
        hq / "Work" / "task-x" / ".ruff_cache" / secret_name,
        hq / "Assets" / secret_name,
        hq / "Work" / "plain_venv_dir" / "venv" / secret_name,
        hq / "Work" / "symlink_cfg_venv" / "venv" / secret_name,
    ]
    for p in must_hide:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("DUMMY=1\n", encoding="utf-8")

    # Symlinked pyvenv.cfg must NOT cause venv to be skipped.
    cfg_target = tmp_path / "real_cfg"
    cfg_target.write_text("home = /usr/bin\n", encoding="utf-8")
    (hq / "Work" / "symlink_cfg_venv" / "venv" / "pyvenv.cfg").symlink_to(cfg_target)

    # Real venv (regular pyvenv.cfg file), .venv, node_modules, Archive are pruned.
    real_venv = hq / "Work" / "real_app" / "venv"
    real_venv.mkdir(parents=True)
    (real_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    must_skip = [
        real_venv / "cert.pem",
        hq / "Work" / "dotvenv" / ".venv" / "cert.pem",
        hq / "Projects" / "web" / "node_modules" / "pkg" / "test.key",
        hq / "Archive" / secret_name,
    ]
    for p in must_skip:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("DUMMY=1\n", encoding="utf-8")

    fn = _extract_secrets_fn()
    res = subprocess.run(
        ["bash", "-c", f'HQ="$1"\n{fn}\nsecrets "$HQ"', "_", str(hq)],
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode(errors="replace")
    found = {p.decode() for p in res.stdout.split(b"\0") if p}
    assert found == {str(p) for p in must_hide}


def test_secrets_cache_dirs_are_not_pruned() -> None:
    fn = _extract_secrets_fn()
    for forbidden in ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"):
        assert forbidden not in fn

