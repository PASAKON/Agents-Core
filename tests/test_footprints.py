"""Tests for config/job-footprints.yaml and lib/footprints.py."""
from __future__ import annotations

from lib import footprints


def test_config_values_match_spec():
    assert footprints.peak("session", "contabo") == {
        "peak_ram_gb": 0.5, "peak_cpu_cores": 0.25, "peak_disk_gb": 0.2, "basis": "measured"
    }
    assert footprints.peak("agy_room", "contabo") == {
        "peak_ram_gb": 0.35, "peak_cpu_cores": 0.2, "peak_disk_gb": 0.0, "basis": "measured"
    }
    assert footprints.peak("agy_room", "winbox") == {
        "peak_ram_gb": 0.26, "peak_cpu_cores": 0.2, "peak_disk_gb": 0.0, "basis": "measured"
    }
    for host in ("contabo", "winbox", "mac"):
        assert footprints.peak("code", host) == {
            "peak_ram_gb": 1.5, "peak_cpu_cores": 1.0, "peak_disk_gb": 0.9, "basis": "estimated"
        }
        assert footprints.peak("text", host) == {
            "peak_ram_gb": 0.5, "peak_cpu_cores": 0.25, "peak_disk_gb": 0.1, "basis": "estimated"
        }
    assert footprints.peak("render", "contabo") == {
        "peak_ram_gb": 1.5, "peak_cpu_cores": 3.0, "peak_disk_gb": 3.1, "basis": "estimated"
    }
    assert footprints.peak("backtest", "winbox") == {
        "peak_ram_gb": 0.51, "peak_cpu_cores": 1.0, "peak_disk_gb": 0.2, "basis": "measured"
    }


def test_mac_and_unknown_fall_back_to_default():
    default = {"peak_ram_gb": 1.5, "peak_cpu_cores": 1.0, "peak_disk_gb": 1.0, "basis": "estimated"}
    assert footprints.peak("session", "mac") == default
    assert footprints.peak("agy_room", "mac") == default
    assert footprints.peak("backtest", "contabo") == default
    assert footprints.peak("unknown_kind", "winbox") == default
    assert footprints.peak(None, None) == default


def test_case_insensitive_and_returns_copy():
    row = footprints.peak(" AGY_ROOM ", " WINBOX ")
    assert row["peak_ram_gb"] == 0.26
    row["peak_ram_gb"] = 999.0
    assert footprints.peak("agy_room", "winbox")["peak_ram_gb"] == 0.26


def test_missing_or_malformed_file_never_raises(tmp_path):
    missing = tmp_path / "does-not-exist.yaml"
    assert footprints.peak("code", "contabo", path=missing) == footprints.DEFAULT_PEAK

    broken = tmp_path / "broken.yaml"
    broken.write_text("::: not yaml [[[", encoding="utf-8")
    assert footprints.peak("code", "contabo", path=broken) == footprints.DEFAULT_PEAK

    non_dict = tmp_path / "list.yaml"
    non_dict.write_text("- a\n- b\n", encoding="utf-8")
    assert footprints.peak("code", "contabo", path=non_dict) == footprints.DEFAULT_PEAK

    bad_vals = tmp_path / "bad.yaml"
    bad_vals.write_text(
        "jobs:\n"
        "  code:\n"
        "    contabo:\n"
        "      peak_ram_gb: -5\n"
        "      peak_cpu_cores: true\n"
        "      peak_disk_gb: .nan\n"
        "      basis: guess\n",
        encoding="utf-8",
    )
    assert footprints.peak("code", "contabo", path=bad_vals) == {
        "peak_ram_gb": 1.5,
        "peak_cpu_cores": 1.0,
        "peak_disk_gb": 1.0,
        "basis": "estimated",
    }
