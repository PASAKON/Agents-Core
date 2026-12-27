"""tools/tiktok_post.py must find `lib` when it runs as a script (27 Dec 2026).

The creator check imports lib.send_incidents lazily. The queue service runs the file by path, so only tools/
was on sys.path and every upload died with ModuleNotFoundError. In-process tests passed because pytest adds
the repo root itself.
"""
import os
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools" / "tiktok_post.py"

PROBE = """
import runpy, sys
tool = sys.argv[1]
sys.path[0] = tool.rsplit('/', 1)[0]
runpy.run_path(tool, run_name='probe')
import lib.send_incidents
print(lib.send_incidents.__file__)
"""


def test_lib_is_importable_when_run_by_path(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    script = tmp_path / "probe.py"
    script.write_text(PROBE, encoding="utf-8")
    r = subprocess.run([sys.executable, str(script), str(TOOL)], cwd=tmp_path, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == TOOL.parent.parent / "lib" / "send_incidents.py"
