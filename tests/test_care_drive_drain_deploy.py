"""Offline tests for org-care-drive-drain systemd units and install script (PM-20261227-039)."""
from __future__ import annotations

import configparser
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
SVC_PATH = ROOT / "deploy" / "systemd" / "org-care-drive-drain.service"
TMR_PATH = ROOT / "deploy" / "systemd" / "org-care-drive-drain.timer"
INSTALLER = ROOT / "scripts" / "install-care-drive-drain.sh"


def _parse_unit(path: Path) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.optionxform = str  # type: ignore[assignment]
    cfg.read_string(path.read_text(encoding="utf-8"))
    return cfg


def test_systemd_units_point_to_real_files_and_enforce_limits() -> None:
    svc = _parse_unit(SVC_PATH)
    tmr = _parse_unit(TMR_PATH)

    assert svc["Service"]["Type"] == "oneshot"
    assert svc["Service"]["User"] == "root"
    assert svc["Service"]["UMask"] == "0077"
    assert svc["Service"]["WorkingDirectory"] == "/opt/MoonieXHQ/Agents/Core"
    assert "CPUQuota=" in SVC_PATH.read_text(encoding="utf-8")
    assert "MemoryMax=" in SVC_PATH.read_text(encoding="utf-8")

    envs = [
        line.split("=", 1)[1].strip()
        for line in SVC_PATH.read_text(encoding="utf-8").splitlines()
        if line.startswith("Environment=")
    ]
    assert "ORG_HOST=contabo" in envs
    assert "PYTHONPATH=/opt/MoonieXHQ/Agents/Core" in envs

    exec_start = svc["Service"]["ExecStart"]
    assert "/scripts/hub/with-org-db-env.sh" in exec_start
    assert "-m tools.care_drive_file --drain-queue --go" in exec_start

    # Every repo file referenced by the unit must exist in this checkout.
    for rel in (
        "scripts/hub/with-org-db-env.sh",
        "tools/infisical_setup.py",
        "tools/care_drive_file.py",
        "scripts/gdrive-bridge/ilag_rest.py",
    ):
        assert (ROOT / rel).is_file(), f"missing unit target: {rel}"

    # Timer runs every 10 minutes on calendar (staggered) and persists across reboots.
    assert tmr["Timer"]["OnCalendar"] == "*-*-* *:7/10:25"
    assert tmr["Timer"]["RandomizedDelaySec"] == "30s"
    assert tmr["Timer"]["Persistent"] == "true"
    assert tmr["Install"]["WantedBy"] == "timers.target"


def test_runner_module_invocation_reads_private_0600_queue(tmp_path: Path) -> None:
    qdir = tmp_path / "care-q"
    qdir.mkdir(mode=0o700)
    sample = tmp_path / "media.bin"
    sample.write_bytes(b"synthetic-test-image")
    qfile = qdir / "drive-queue.jsonl"
    qfile.write_text(
        json.dumps(
            {
                "queued_at": "2026-12-27T10:00:00Z",
                "customer_id": "U00000000000000000000000000000001",
                "display_name": "Synthetic User",
                "caller": "ingest",
                "kind": "media",
                "paths": [str(sample)],
                "attempts": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(qfile, 0o600)
    assert stat.S_IMODE(qfile.stat().st_mode) == 0o600

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.care_drive_file",
            "--drain-queue",
            "--dry-run",
            "--queue-path",
            str(qfile),
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["ok"] is True
    assert out["dry_run"] is True
    assert out["processed"] == 1
    assert out["succeeded"] == 1


def test_install_script_dry_run_apply_and_rollback(tmp_path: Path) -> None:
    # Syntax check
    chk = subprocess.run(["bash", "-n", str(INSTALLER)], capture_output=True, text=True, timeout=10)
    assert chk.returncode == 0, chk.stderr

    systemd_dir = tmp_path / "systemd"
    flags_dir = tmp_path / "org-flags"
    qdir = tmp_path / "queue"
    qdir.mkdir(mode=0o700)
    qfile = qdir / "drive-queue.jsonl"
    qfile.write_text("", encoding="utf-8")
    os.chmod(qfile, 0o600)
    fake_log = tmp_path / "systemctl.log"
    fake_ctl = tmp_path / "fake-systemctl"
    fake_ctl.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$@" >> "{fake_log}"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake_ctl, 0o755)

    env = {
        **os.environ,
        "REPO_ROOT": str(ROOT),
        "SYSTEMD_DIR": str(systemd_dir),
        "ORG_FLAGS_DIR": str(flags_dir),
        "QUEUE_PATH": str(qfile),
        "SYSTEMCTL": str(fake_ctl),
        "PYTHON_BIN": sys.executable,
    }

    # 1. Dry-run mutates nothing
    r_dry = subprocess.run(["bash", str(INSTALLER), "--dry-run"], env=env, capture_output=True, text=True, timeout=15)
    assert r_dry.returncode == 0, r_dry.stderr
    assert not systemd_dir.exists()
    assert not flags_dir.exists()
    assert not fake_log.exists()

    # 2. Apply installs both units, enables timer, sets flag, verifies
    r_app = subprocess.run(["bash", str(INSTALLER), "--apply"], env=env, capture_output=True, text=True, timeout=15)
    assert r_app.returncode == 0, r_app.stderr
    assert (systemd_dir / "org-care-drive-drain.service").is_file()
    assert (systemd_dir / "org-care-drive-drain.timer").is_file()
    assert (flags_dir / "CARE_DRIVE_FILING_ENABLED").is_file()
    ctl_calls = fake_log.read_text(encoding="utf-8")
    assert "daemon-reload" in ctl_calls
    assert "enable --now org-care-drive-drain.timer" in ctl_calls
    assert "is-enabled org-care-drive-drain.timer" in ctl_calls
    assert "is-active org-care-drive-drain.timer" in ctl_calls

    # 3. Rollback removes flag and units while keeping queue file untouched
    r_rb = subprocess.run(["bash", str(INSTALLER), "--rollback"], env=env, capture_output=True, text=True, timeout=15)
    assert r_rb.returncode == 0, r_rb.stderr
    assert not (flags_dir / "CARE_DRIVE_FILING_ENABLED").exists()
    assert not (systemd_dir / "org-care-drive-drain.service").exists()
    assert not (systemd_dir / "org-care-drive-drain.timer").exists()
    assert qfile.is_file()
    assert "disable --now org-care-drive-drain.timer" in fake_log.read_text(encoding="utf-8")


def test_queue_never_changes_the_mode_of_an_existing_folder(tmp_path):
    """MoonieXCare/ is shared with the COS user; closing it to 0700 would lock that user out."""
    from tools import care_drive_file as cdf

    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    cdf._ensure_private_file(shared / "drive-queue.jsonl")
    assert shared.stat().st_mode & 0o777 == 0o755
    assert (shared / "drive-queue.jsonl").stat().st_mode & 0o777 == 0o600
    assert cdf.DEFAULT_QUEUE_PATH.parent.name == "state"
