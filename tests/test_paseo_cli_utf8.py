"""winbox, 27 Dec: Python decoded the Paseo CLI's answer as cp1252. One Thai byte left stdout None, and a
Project Head that had started was reported as "not confirmed"."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_run_reads_thai_output_when_the_locale_is_not_utf8(tmp_path):
    cli = tmp_path / "paseo"
    # U+0E0F ends in byte 0x8f, which cp1252 cannot decode; the last byte is not valid UTF-8 at all.
    cli.write_text("#!/bin/sh\nprintf '[\\340\\270\\217]\\377'\n", encoding="utf-8")
    cli.chmod(0o755)
    env = {**os.environ, "ORG_PASEO_CLI": str(cli), "ORG_PASEO_HOME": str(tmp_path),
           "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    code = ("from tools import paseo_ph; r = paseo_ph._run('agent', 'ls', '--json'); "
            "print(ascii(r.stdout) if r else r)")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ascii("[\u0e0f]\ufffd")
