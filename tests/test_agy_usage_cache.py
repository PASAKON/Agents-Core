"""Tests for agy /usage cache shared by tools/quota.py and scripts/paseo/org-other.sh."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tools.quota as quota_mod

WRAPPER = ROOT / "scripts" / "paseo" / "org-other.sh"
SAMPLE_SUCCESS = json.dumps(
    {
        "status": "SUCCESS",
        "command": {
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"window": "weekly", "remaining_fraction": 0.72, "reset_time": "2026-12-30T09:57:48Z"},
                            {"window": "5h", "remaining_fraction": 0.90, "reset_time": "2026-12-27T04:00:00Z"},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"window": "weekly", "remaining_fraction": 0.0, "reset_time": "2026-12-28T06:37:51Z"},
                        ],
                    },
                ]
            }
        },
    }
)
LIVE_MARKER = json.dumps({"status": "SUCCESS", "source": "live-agy"})


def _make_fake_agy(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    agy = bin_dir / "agy"
    calls = tmp_path / "calls"
    agy.write_text(
        f"#!/bin/sh\necho \"$*\" >>'{calls}'\nprintf '%s' '{LIVE_MARKER}'\n",
        encoding="utf-8",
    )
    agy.chmod(0o755)
    return agy, calls


def _run_wrapper(tmp_path: Path, agy: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "ORG_PASEO_HOME": str(tmp_path),
    }
    return subprocess.run(
        ["bash", str(WRAPPER), str(agy), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )


def test_wrapper_serves_fresh_usage_cache_without_running_agy(tmp_path: Path) -> None:
    agy, calls = _make_fake_agy(tmp_path)
    cache = tmp_path / "agy-usage.cache.json"
    cache.write_text(SAMPLE_SUCCESS, encoding="utf-8")

    r = _run_wrapper(tmp_path, agy, "-p", "/usage", "--output-format", "json")
    assert r.returncode == 0
    assert r.stdout == SAMPLE_SUCCESS
    assert not calls.exists()

    # Paseo may pass flags before `-p /usage --output-format json`.
    r_prefixed = _run_wrapper(tmp_path, agy, "--quiet", "-p", "/usage", "--output-format", "json")
    assert r_prefixed.returncode == 0
    assert r_prefixed.stdout == SAMPLE_SUCCESS
    assert not calls.exists()


def test_wrapper_falls_through_on_stale_cache(tmp_path: Path) -> None:
    agy, calls = _make_fake_agy(tmp_path)
    cache = tmp_path / "agy-usage.cache.json"
    cache.write_text(SAMPLE_SUCCESS, encoding="utf-8")
    old = time.time() - 901
    os.utime(cache, (old, old))

    r = _run_wrapper(tmp_path, agy, "-p", "/usage", "--output-format", "json")
    assert r.returncode == 0
    assert r.stdout == LIVE_MARKER
    assert calls.read_text(encoding="utf-8").strip() == "-p /usage --output-format json"


def test_wrapper_falls_through_on_missing_cache(tmp_path: Path) -> None:
    agy, calls = _make_fake_agy(tmp_path)
    r = _run_wrapper(tmp_path, agy, "-p", "/usage", "--output-format", "json")
    assert r.returncode == 0
    assert r.stdout == LIVE_MARKER
    assert calls.exists()


@pytest.mark.parametrize(
    "bad_content",
    [
        "{not json",
        "",
        json.dumps({"status": "ERROR", "message": "boom"}),
        json.dumps(["not", "a", "dict"]),
    ],
)
def test_wrapper_falls_through_on_corrupted_or_non_success_cache(tmp_path: Path, bad_content: str) -> None:
    agy, calls = _make_fake_agy(tmp_path)
    cache = tmp_path / "agy-usage.cache.json"
    cache.write_text(bad_content, encoding="utf-8")

    r = _run_wrapper(tmp_path, agy, "-p", "/usage", "--output-format", "json")
    assert r.returncode == 0
    assert r.stdout == LIVE_MARKER
    assert calls.exists()


@pytest.mark.parametrize(
    "args",
    [
        ("-p", "hello", "--output-format", "json"),
        ("-p", "/usage"),
        ("-p", "/usage", "--output-format", "text"),
        ("-p", "/usage", "--output-format", "json", "--extra"),
    ],
)
def test_wrapper_passes_other_args_through_untouched(tmp_path: Path, args: tuple[str, ...]) -> None:
    agy, calls = _make_fake_agy(tmp_path)
    cache = tmp_path / "agy-usage.cache.json"
    cache.write_text(SAMPLE_SUCCESS, encoding="utf-8")

    r = _run_wrapper(tmp_path, agy, *args)
    assert r.returncode == 0
    assert r.stdout == LIVE_MARKER
    assert calls.read_text(encoding="utf-8").strip() == " ".join(args)


def test_quota_fetch_agy_writes_cache_mode_600_only_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORG_PASEO_HOME", str(tmp_path))
    cache = tmp_path / "agy-usage.cache.json"
    cfg = {"quota_sources": {"agy": {"ssh": "", "cmd": ["agy", "-p", "/usage", "--output-format", "json"]}}}

    monkeypatch.setattr(
        quota_mod.subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0, SAMPLE_SUCCESS, ""),
    )
    res = quota_mod.fetch_agy(cfg)
    assert res["agy-gemini"].error is None
    assert cache.is_file()
    assert cache.read_text(encoding="utf-8") == SAMPLE_SUCCESS
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    assert not list(tmp_path.glob(".agy-usage.cache.*"))

    # Non-SUCCESS stdout, invalid JSON, or non-zero exit must NOT overwrite good cache.
    for fake_proc in (
        subprocess.CompletedProcess([], 0, json.dumps({"status": "ERROR"}), ""),
        subprocess.CompletedProcess([], 0, "{broken", ""),
        subprocess.CompletedProcess([], 1, SAMPLE_SUCCESS, "fail"),
    ):
        monkeypatch.setattr(quota_mod.subprocess, "run", lambda *_a, _p=fake_proc, **_k: _p)
        quota_mod.fetch_agy(cfg)
        assert cache.read_text(encoding="utf-8") == SAMPLE_SUCCESS

    # SSH source must NOT write into local Paseo home cache.
    cache.unlink()
    ssh_cfg = {"quota_sources": {"agy": {"ssh": "remote-host", "cmd": ["agy", "-p", "/usage", "--output-format", "json"]}}}
    monkeypatch.setattr(
        quota_mod.subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0, SAMPLE_SUCCESS, ""),
    )
    quota_mod.fetch_agy(ssh_cfg)
    assert not cache.exists()
