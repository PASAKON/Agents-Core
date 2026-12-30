"""Tests for #152 COS AGY ACP initialize fallback cache and guards_work() mtime cache."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASEO_DIR = ROOT / "scripts" / "paseo"
if str(PASEO_DIR) not in sys.path:
    sys.path.insert(0, str(PASEO_DIR))


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_acp_init_cache_single_file_ignores_params_difference(tmp_path: Path, monkeypatch) -> None:
    acp = _load("acp_cache_test", "scripts/paseo/acp-default-mode.py")
    monkeypatch.setenv("ORG_ACP_INIT_CACHE", str(tmp_path))

    exe = tmp_path / "fake-agy"
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cmd = [str(exe), "acp"]

    req_probe = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "probe"}}}).encode()
    req_live = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"clientInfo": {"name": "paseo-live"}}}).encode()

    path_probe, id1 = acp._init_cache(cmd, req_probe)
    path_live, id2 = acp._init_cache(cmd, req_live)
    assert id1 == 1 and id2 == 2
    assert path_probe == path_live

    sample_result = {"protocolVersion": 1, "agentCapabilities": {}}
    acp._keep(path_probe, sample_result)

    assert len(list(tmp_path.glob("*.json"))) == 1
    assert acp._kept(path_live) == sample_result


def test_cos_agy_guards_work_caches_pass_by_bridge_mtime(tmp_path: Path, monkeypatch) -> None:
    cos_agy = _load("cos_agy_cache_test", "scripts/paseo/cos-agy.py")
    monkeypatch.setenv("ORG_ACP_INIT_CACHE", str(tmp_path))

    calls = 0

    def fake_run(cmd, **kwargs):
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"decision": "deny"}), stderr="")

    monkeypatch.setattr(cos_agy.subprocess, "run", fake_run)

    assert cos_agy.guards_work() is True
    assert calls == 1
    markers = list(tmp_path.glob("guards-ok-*"))
    assert len(markers) == 1

    # Second invocation hits the mtime cache with zero subprocess spawns.
    assert cos_agy.guards_work() is True
    assert calls == 1


def test_cos_agy_guards_work_does_not_cache_failure(tmp_path: Path, monkeypatch) -> None:
    cos_agy = _load("cos_agy_fail_test", "scripts/paseo/cos-agy.py")
    monkeypatch.setenv("ORG_ACP_INIT_CACHE", str(tmp_path))

    monkeypatch.setattr(
        cos_agy.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"decision": "allow"}), stderr=""),
    )
    assert cos_agy.guards_work() is False
    assert list(tmp_path.glob("guards-ok-*")) == []
