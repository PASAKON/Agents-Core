"""Offline tests for CPU contention drop-ins and install-cpu-weights.sh."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "deploy" / "systemd" / "cpu-weights" / "manifest.tsv"
SCRIPT = ROOT / "scripts" / "install-cpu-weights.sh"

# Customer-answering or tmux/core units that MUST NEVER receive batch Nice=15 / CPUWeight=25.
FORBIDDEN_BATCH_UNITS = frozenset({
    "org-mpk-comment-delta.service",
    "org-mpk-dm.service",
    "org-bl-comment-delta.service",
    "org-bl-dm.service",
    "org-bl-line-oa.service",
    "org-care-mooniex.service",
    "org-ea-line-staging-proxy.service",
    "org-line-group-post-scheduled.service",
    "household-reminders.service",
    "org-discord-voice.service",
    "mooniex-sompong.service",
    "sompong-inbox.service",
    "sompong-paseo-bridge.service",
    "org-tmux.scope",
    "mooniex-tmux-anchor.service",
    "org-postgres-tailnet.service",
})


def _load_manifest() -> list[tuple[str, str, str, str]]:
    rows = []
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        unit, nice, weight, cls, _reason = line.split("\t", 4)
        rows.append((unit, nice, weight, cls))
    return rows


def test_manifest_and_dropins_match_and_exclude_customer_units():
    rows = _load_manifest()
    assert len(rows) == 34
    seen = set()
    by_unit = {}
    for unit, nice, weight, cls in rows:
        assert unit not in seen, f"duplicate unit {unit}"
        seen.add(unit)
        by_unit[unit] = (nice, weight, cls)
        assert not unit.startswith(("org-tmux", "mooniex-tmux"))
        dropin = ROOT / "deploy" / "systemd" / f"{unit}.d" / "50-cpu-weight.conf"
        assert dropin.is_file(), f"missing drop-in {dropin}"
        txt = dropin.read_text(encoding="utf-8")
        assert "[Service]" in txt
        assert f"CPUWeight={weight}" in txt
        if nice != "-":
            assert f"Nice={nice}" in txt
            assert unit not in FORBIDDEN_BATCH_UNITS, f"customer/core unit throttled: {unit}"
            assert cls == "batch"
            assert nice == "15" and weight == "25"
        else:
            assert "Nice=" not in txt
            assert cls == "priority"

    assert by_unit["tailscaled.service"][1] == "2000"
    assert by_unit["mooniex-paseo.service"][1] == "1500"
    assert by_unit["mooniex-console.service"][1] == "1500"
    assert by_unit["bl-flow-daemon.service"][1] == "30"


def test_install_script_check_apply_and_rollback(tmp_path: Path):
    etc_dir = tmp_path / "etc-systemd"
    backup_base = tmp_path / "backups"
    etc_dir.mkdir()
    backup_base.mkdir()
    fake_log = tmp_path / "systemctl.log"
    fake_sc = tmp_path / "systemctl"
    fake_sc.write_text(
        "#!/usr/bin/env bash\n"
        f"echo \"$*\" >> '{fake_log}'\n"
        "cmd=\"$1\"; shift || true\n"
        "case \"$cmd\" in\n"
        "  cat)\n"
        "    case \"$1\" in tailscaled.service|org-cfo-reports.service) exit 0 ;; *) exit 1 ;; esac ;;\n"
        "  show)\n"
        "    unit=\"$1\"\n"
        "    if [[ \"$*\" == *\"CPUWeight\"* ]]; then echo 100;\n"
        "    elif [[ \"$*\" == *\"Nice\"* ]]; then echo 0;\n"
        "    elif [[ \"$*\" == *\"DropInPaths\"* ]]; then echo \"/run/systemd/system.control/${unit}.d/50-CPUWeight.conf\";\n"
        "    else echo \"/lib/systemd/system/${unit}\"; fi ;;\n"
        "  daemon-reload) exit 0 ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_sc.chmod(0o755)

    # Pre-existing custom drop-in on tailscaled.service must be backed up and restored on rollback.
    ts_dir = etc_dir / "tailscaled.service.d"
    ts_dir.mkdir()
    (ts_dir / "50-cpu-weight.conf").write_text("[Service]\nCPUWeight=500\n", encoding="utf-8")

    env = {
        **os.environ,
        "CPU_WEIGHTS_ETC_DIR": str(etc_dir),
        "CPU_WEIGHTS_SYSTEMCTL": str(fake_sc),
        "CPU_WEIGHTS_BACKUP_BASE": str(backup_base),
        "CPU_WEIGHTS_ALLOW_NON_ROOT": "1",
    }

    r_chk = subprocess.run(["bash", str(SCRIPT), "--check"], env=env, capture_output=True, text=True, check=True)
    assert "DIFF     tailscaled.service" in r_chk.stdout
    assert "MISSING  org-cfo-reports.service" in r_chk.stdout
    assert "ABSENT   org-disk-steward.service" in r_chk.stdout

    r_app = subprocess.run(["bash", str(SCRIPT), "--apply"], env=env, capture_output=True, text=True, check=True)
    assert "wrote=2" in r_app.stdout
    assert "CPUWeight=2000" in (ts_dir / "50-cpu-weight.conf").read_text(encoding="utf-8")
    assert "Nice=15" in (etc_dir / "org-cfo-reports.service.d" / "50-cpu-weight.conf").read_text(encoding="utf-8")
    assert not (etc_dir / "org-disk-steward.service.d").exists()
    assert "restart" not in fake_log.read_text(encoding="utf-8")

    bdirs = list(backup_base.glob("cpu-weights-backup-*"))
    assert len(bdirs) == 1
    subprocess.run(["bash", str(SCRIPT), "--rollback", str(bdirs[0])], env=env, capture_output=True, text=True, check=True)
    assert "CPUWeight=500" in (ts_dir / "50-cpu-weight.conf").read_text(encoding="utf-8")
    assert not (etc_dir / "org-cfo-reports.service.d" / "50-cpu-weight.conf").exists()
    assert "restart" not in fake_log.read_text(encoding="utf-8")
