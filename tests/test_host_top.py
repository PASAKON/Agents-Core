"""Tests for tools/host_top.py using fake cgroup v2 folders only."""
from __future__ import annotations

import json
from pathlib import Path

from tools import host_top


def _write_unit(base: Path, rel: str, mem_bytes: int, cpu_usec: int) -> Path:
    d = base / rel
    d.mkdir(parents=True, exist_ok=True)
    (d / "memory.current").write_text(f"{mem_bytes}\n", encoding="utf-8")
    (d / "cpu.stat").write_text(f"usage_usec {cpu_usec}\nnr_periods 0\n", encoding="utf-8")
    return d


def test_unavailable_without_cgroup_v2(tmp_path):
    report = host_top.collect(cgroup_root=tmp_path / "missing")
    assert report["available"] is False
    assert report["top_ram"] == []
    assert report["top_cpu"] == []

    # Folder exists but has no cgroup.controllers -> not v2
    empty = tmp_path / "not_v2"
    empty.mkdir()
    assert host_top.collect(cgroup_root=empty)["available"] is False


def test_top3_ram_and_cpu_and_unknown_scope(tmp_path):
    root = tmp_path / "cgroup"
    root.mkdir()
    (root / "cgroup.controllers").write_text("cpu memory\n", encoding="utf-8")

    gb = 1024 ** 3
    u_tmux = _write_unit(root, "system.slice/org-tmux.scope", int(2.0 * gb), 1_000_000)
    u_lunar = _write_unit(root, "system.slice/org-lunar-gateway.service", int(1.0 * gb), 5_000_000)
    u_custom = _write_unit(root, "system.slice/org-mystery.scope", int(0.5 * gb), 10_000_000)
    u_small = _write_unit(root, "system.slice/org-join.service", int(0.1 * gb), 100_000)
    # Non-org unit must be ignored.
    _write_unit(root, "system.slice/sshd.service", int(9.0 * gb), 99_000_000)

    # Nested unit inside org-tmux.scope must not be double-counted.
    _write_unit(u_tmux, "org-tmux-nested.scope", int(5.0 * gb), 50_000_000)

    now = [100.0]

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        assert seconds == 2.0
        now[0] += seconds
        # 2s window:
        # org-tmux.scope: +1,000,000 usec -> 0.500 cores
        (u_tmux / "cpu.stat").write_text("usage_usec 2000000\n", encoding="utf-8")
        # org-lunar-gateway.service: +3,000,000 usec -> 1.500 cores
        (u_lunar / "cpu.stat").write_text("usage_usec 8000000\n", encoding="utf-8")
        # org-mystery.scope: +4,000,000 usec -> 2.000 cores
        (u_custom / "cpu.stat").write_text("usage_usec 14000000\n", encoding="utf-8")
        # org-join.service: +0 usec -> 0.000 cores
        (u_small / "cpu.stat").write_text("usage_usec 100000\n", encoding="utf-8")

    report = host_top.collect(
        cgroup_root=root,
        interval_s=2.0,
        top=3,
        sleep_fn=fake_sleep,
        clock_fn=fake_clock,
    )
    assert report["available"] is True
    assert report["sample_interval_s"] == 2.0

    # Top 3 RAM: sessions (2.0), mooniex-lunar (1.0), org-mystery.scope (0.5)
    assert [r["project"] for r in report["top_ram"]] == ["sessions", "mooniex-lunar", "org-mystery.scope"]
    assert report["top_ram"][0]["ram_gb"] == 2.0

    # Top 3 CPU: org-mystery.scope (2.0), mooniex-lunar (1.5), sessions (0.5)
    assert [r["project"] for r in report["top_cpu"]] == ["org-mystery.scope", "mooniex-lunar", "sessions"]
    assert report["top_cpu"][0]["cpu_cores"] == 2.0
    assert report["top_cpu"][1]["cpu_cores"] == 1.5
    assert report["top_cpu"][2]["cpu_cores"] == 0.5


def test_never_reads_process_environ():
    src = Path(host_top.__file__).read_text(encoding="utf-8")
    assert "/environ" not in src
    assert "os.environ" not in src


def test_cli_json_and_text(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(host_top, "CGROUP_ROOT", tmp_path / "none")
    assert host_top.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["available"] is False
    assert host_top.main([]) == 0
    assert "unavailable" in capsys.readouterr().out


def test_clevel_rooms_get_a_readable_name():
    assert host_top.scope_to_project("org-cmo-e785343f.scope") == "room-cmo"
    assert host_top.scope_to_project("org-paseo-coo-4da7cfa6.scope") == "room-cos"
    assert host_top.scope_to_project("mooniex-paseo.service") == "paseo"
    assert host_top.scope_to_project("org-coo-dispatch.service") == "org-coo"
