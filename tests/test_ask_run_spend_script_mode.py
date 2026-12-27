"""A spend card from the command line: `python3 tools/ask_run.py`, not an import, so tools/ is first on sys.path."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_spend_card_builds_when_ask_run_is_run_as_a_script(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "ORG_DB_URL", "ORG_SPEND_GATE_ON")}
    env.update(CXO_ROLE="cto", CXO_SESSION="1", CXO_SESSION_ID="c93d9ff5", HOME=str(tmp_path))
    done = subprocess.run(
        [sys.executable, "tools/ask_run.py", "create", "--dry-run", "--json", "--host", "contabo", "--why", "test",
         "--spend-provider", "fal", "--spend-unit", "usd", "--spend-estimate", "0.05", "--spend-cap", "0.1",
         "--spend-how", "one line", "--command", "python3 tools/fal_tts.py --max-usd 0.1"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert "Traceback" not in done.stderr, done.stderr
    assert "No module named" not in done.stderr
