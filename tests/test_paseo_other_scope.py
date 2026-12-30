"""Exercise each non-Claude launch path with harmless systemd/provider stubs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SID = "aabbccdd"


@pytest.mark.parametrize("role", ["cto", "project_head"])
@pytest.mark.parametrize("provider,args", [("agy", ["acp"]), ("codex", ["app-server"]), ("codex", ["exec"])])
@pytest.mark.parametrize("enabled", [False, True])
def test_provider_gets_room_scope_without_changing_io(tmp_path, role, provider, args, enabled):
    repo = tmp_path / "repo"
    for rel in ("scripts/paseo/org-other.sh", "scripts/paseo/room.sh",
                "scripts/lib/ph-prepare.sh", "scripts/lib/job-scope.sh"):
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dest)
    # Host flag files must never leak into this offline test.
    prepare = repo / "scripts/lib/ph-prepare.sh"
    prepare.write_text(prepare.read_text().replace("ORG_FLAGS_DIR=/etc/org-flags",
                                                f"ORG_FLAGS_DIR={tmp_path}/flags"))

    def write(rel, text, executable=False):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if executable:
            p.chmod(0o755)
        return p

    write("scripts/paseo/ph-env.sh", "# no external session state in tests\n")
    write("scripts/hub/with-org-db-env.sh", 'exec "$@"\n')
    write("scripts/hook-codex-guard-bridge.py", "# guard path fixture\n")
    write("scripts/lib/cos_host.py", "# no host registration\n")
    write("tools/paseo_clevel.py", "# ownership already checked by separate gate tests\n")
    write("scripts/paseo/agy-hooks/.agents/hooks.json", "{}")
    write(".venv/bin/python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', True)
    adapter = "import os,sys; os.execv(sys.argv[1], sys.argv[1:])\n"
    write("scripts/paseo/codex-default-mode.py", adapter)
    write("scripts/paseo/acp-default-mode.py", adapter)
    hooks = {event: [{"command": f"python3 {repo}/scripts/hook-codex-guard-bridge.py {event}"}]
             for event in ("PreToolUse", "UserPromptSubmit", "Stop")}
    write(".codex/hooks.json", json.dumps({"hooks": hooks}))
    cli = write(f"bin/{provider}", '#!/bin/sh\nprintf "args=%s\\n" "$*"\n'
                'echo "slice=${ORG_JOB_SLICE:-off}"\ncat\nexit 7\n', True)
    write("bin/id", '#!/bin/sh\necho 0\n', True)
    write("bin/systemctl", '#!/bin/sh\nexit 0\n', True)
    write("bin/systemd-run", '#!/bin/sh\necho "scope: $*" >&2\n'
          'while [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n', True)
    flags = ("org-clevel-on", "org-agy-clevel-on", "org-codex-clevel-on") if role == "cto" else (
        "org-on", "org-agy-ph-on", "org-codex-ph-on")
    for flag in flags:
        write(flag, role)
    cg = write("cgroup", "0::/system.slice/mooniex-paseo.service\n")
    env = {"PATH": f"{repo}/bin:{os.environ['PATH']}", "HOME": str(tmp_path),
           "ORG_PASEO_HOME": str(repo), "CXO_ROLE": role, "CXO_SESSION_ID": SID,
           "ORG_PASEO_CLEVEL" if role == "cto" else "ORG_PASEO_PH": SID,
           "ORG_SESSION_SCOPE": str(int(enabled)), "ORG_JOB_SCOPE": str(int(enabled)),
           "ORG_CGROUP_FILE": str(cg)}
    result = subprocess.run(["bash", str(repo / "scripts/paseo/org-other.sh"), str(cli), *args],
                            env=env, cwd=repo, input="provider stdin\n", text=True,
                            capture_output=True, timeout=20)
    assert result.returncode == 7, result.stderr
    assert result.stdout.endswith("provider stdin\n")
    assert f"args={args[0]}" in result.stdout
    scopes = [line for line in result.stderr.splitlines() if line.startswith("scope: ")]
    if enabled:
        assert len(scopes) == 1
        assert f"--unit org-paseo-{role}-{SID}-" in scopes[0]
        assert "MemoryHigh=1536M" in scopes[0] and "MemoryMax=2560M" in scopes[0]
        assert "BindsTo=mooniex-paseo.service" in scopes[0]
        assert f"slice=orgjobs-{role}_{SID}.slice" in result.stdout
    else:
        assert not scopes
        assert "slice=off" in result.stdout
