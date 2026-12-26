"""Offline tests for tools/credit_balance.py."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tools import credit_balance as cb

FIXED_NOW = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)


def _write_config(tmp_path: Path, deposits_block: str = "deposits: []") -> Path:
    cfg = tmp_path / "credit-balance.yaml"
    cfg.write_text(
        "\n".join(
            [
                "currency: USD",
                "budget_usd: 80",
                "thresholds:",
                "  openrouter: 5",
                "  fal: 5",
                "  google_paid: 5",
                "  flow: 1000",
                "  colab_cu: 50",
                "topup_urls:",
                "  openrouter: https://openrouter.ai/settings/credits",
                "  fal: https://fal.ai/dashboard/billing",
                "  google_free: https://aistudio.google.com/billing",
                "  google_paid: https://aistudio.google.com/billing",
                "  flow: https://labs.google/fx/tools/flow",
                "  colab_cu: https://colab.research.google.com/signup",
                deposits_block,
            ]
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    return cfg


def _seed_deposits(data_root: Path) -> None:
    cb.record_deposit(
        "google_free",
        50,
        date="2026-12-16",
        note="Free Gemini credit",
        data_root=data_root,
        now=FIXED_NOW,
    )
    cb.record_deposit(
        "google_paid",
        4.30,
        thb=150,
        date="2026-12-16",
        note="Initial top-up",
        data_root=data_root,
        now=FIXED_NOW,
    )


def _write_spend_guard(data_root: Path, lines: list[str]) -> Path:
    p = data_root / "state" / "spend_guard" / "snapshots.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _row_by_id(payload: dict) -> dict[str, dict]:
    return {r["id"]: r for r in payload["rows"]}


def test_repo_config_file_parses_expected_defaults():
    cfg = cb.load_config(cb.DEFAULT_CONFIG)
    assert cfg["currency"] == "USD"
    assert cfg["budget_usd"] == 80
    assert cfg["thresholds"] == {
        "openrouter": 5,
        "fal": 5,
        "google_paid": 5,
        "flow": 1000,
        "colab_cu": 50,
    }
    assert cfg["topup_urls"]["openrouter"] == "https://openrouter.ai/settings/credits"
    assert cfg["topup_urls"]["fal"] == "https://fal.ai/dashboard/billing"
    assert cfg["topup_urls"]["google_paid"] == "https://aistudio.google.com/billing"
    assert cfg["topup_urls"]["flow"] == "https://labs.google/fx/tools/flow"
    assert cfg["topup_urls"]["colab_cu"] == "https://colab.research.google.com/signup"
    # Public repo must not carry personal deposit amounts.
    assert cfg["deposits"] == []


def test_deposit_writes_jsonl_not_yaml_and_snapshot_reads_it(tmp_path: Path):
    cfg = _write_config(tmp_path)
    yaml_before = cfg.read_text(encoding="utf-8")

    rec_free = cb.record_deposit(
        "google_free",
        50,
        date="2026-12-16",
        note="Free Gemini credit",
        data_root=tmp_path,
        now=FIXED_NOW,
    )
    rec_paid = cb.record_deposit(
        "google_paid",
        4.30,
        thb=150,
        date="2026-12-16",
        note="Initial top-up",
        data_root=tmp_path,
        now=FIXED_NOW,
    )

    # YAML is never edited by deposit.
    assert cfg.read_text(encoding="utf-8") == yaml_before

    # deposits.jsonl holds the two appended JSON objects with the expected shape.
    dep_path = tmp_path / "state" / "credits" / "deposits.jsonl"
    assert dep_path.exists()
    lines = [json.loads(line) for line in dep_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0] == rec_free
    assert set(lines[0].keys()) == {"ts", "id", "usd", "date", "note"}
    assert lines[0]["id"] == "google_free"
    assert lines[0]["usd"] == pytest.approx(50.0)
    assert lines[0]["date"] == "2026-12-16"
    assert lines[0]["note"] == "Free Gemini credit"

    assert lines[1] == rec_paid
    assert set(lines[1].keys()) == {"ts", "id", "usd", "thb", "date", "note"}
    assert lines[1]["id"] == "google_paid"
    assert lines[1]["usd"] == pytest.approx(4.30)
    assert lines[1]["thb"] == 150
    assert lines[1]["date"] == "2026-12-16"
    assert lines[1]["note"] == "Initial top-up"

    # Snapshot reads deposits.jsonl and exposes both rows.
    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(payload)
    assert rows["google_free"]["value"] == pytest.approx(50.0)
    assert rows["google_free"]["max"] == pytest.approx(50.0)
    assert rows["google_paid"]["value"] == pytest.approx(4.30)
    assert rows["google_paid"]["low"] is True
    assert payload["total_usd"] == pytest.approx(54.30)


def test_snapshot_sums_yaml_and_jsonl_deposits(tmp_path: Path):
    cfg = _write_config(
        tmp_path,
        deposits_block="\n".join(
            [
                "deposits:",
                "  - id: google_free",
                "    usd: 10",
                '    date: "2026-12-15"',
            ]
        ),
    )
    cb.record_deposit("google_free", 40, date="2026-12-16", data_root=tmp_path, now=FIXED_NOW)
    cb.record_deposit("google_paid", 6.50, thb=220, date="2026-12-16", data_root=tmp_path, now=FIXED_NOW)

    # Inject a garbled line into deposits.jsonl to verify resilience.
    dep_path = tmp_path / "state" / "credits" / "deposits.jsonl"
    with dep_path.open("a", encoding="utf-8") as f:
        f.write("{corrupt-json\n")

    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(payload)
    assert rows["google_free"]["value"] == pytest.approx(50.0)
    assert rows["google_free"]["max"] == pytest.approx(50.0)
    assert rows["google_paid"]["value"] == pytest.approx(6.50)
    assert rows["google_paid"]["low"] is False
    assert payload["total_usd"] == pytest.approx(56.50)


def test_snapshot_full_payload_and_total_usd_sums_usd_only(tmp_path: Path):
    cfg = _write_config(tmp_path)
    _seed_deposits(tmp_path)
    _write_spend_guard(
        tmp_path,
        [
            json.dumps(
                {
                    "at": "2026-12-16T08:00:00+00:00",
                    "openrouter": {"ok": True, "balance": 99.0},
                    "fal": {"ok": True, "balance": 99.0},
                }
            ),
            json.dumps(
                {
                    "at": "2026-12-16T09:45:00+00:00",
                    "openrouter": {"ok": True, "balance": 12.5},
                    "fal": {"ok": True, "balance": 7.25},
                }
            ),
        ],
    )
    cb.record_manual("flow", 2400, note="ultra pool", data_root=tmp_path, now=FIXED_NOW)
    cb.record_manual("colab_cu", 120, note="pro+", data_root=tmp_path, now=FIXED_NOW)

    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    assert payload["at"] == "2026-12-16T10:00:00+00:00"
    assert payload["currency"] == "USD"
    assert payload["budget_usd"] == 80
    # 12.5 + 7.25 + 50 + 4.30 = 74.05 (flow 2400 and colab_cu 120 excluded)
    assert payload["total_usd"] == pytest.approx(74.05)
    # Only google_paid (4.30 <= 5) is low
    assert payload["low_count"] == 1

    rows = _row_by_id(payload)
    assert list(rows.keys()) == ["openrouter", "fal", "google_free", "google_paid", "flow", "colab_cu"]

    required_keys = {"id", "label", "value", "unit", "low", "topup_url", "source", "estimated", "as_of"}
    for row in payload["rows"]:
        assert required_keys.issubset(row.keys())

    assert rows["openrouter"]["value"] == pytest.approx(12.5)
    assert rows["openrouter"]["estimated"] is False
    assert rows["openrouter"]["as_of"] == "2026-12-16T09:45:00+00:00"
    assert rows["fal"]["value"] == pytest.approx(7.25)
    assert rows["google_free"]["estimated"] is True
    assert rows["google_free"]["max"] == pytest.approx(50.0)
    assert rows["google_paid"]["estimated"] is True
    assert rows["google_paid"]["low"] is True
    assert rows["flow"]["unit"] == "credits"
    assert rows["flow"]["value"] == 2400
    assert rows["colab_cu"]["unit"] == "cu"
    assert rows["colab_cu"]["value"] == 120


def test_rows_dropped_at_zero_and_negative(tmp_path: Path):
    cfg = _write_config(tmp_path)
    _seed_deposits(tmp_path)
    _write_spend_guard(
        tmp_path,
        [
            json.dumps(
                {
                    "at": "2026-12-16T09:45:00+00:00",
                    "openrouter": {"ok": True, "balance": 0},
                    "fal": {"ok": True, "balance": -0.5},
                }
            )
        ],
    )
    cb.record_manual("flow", 1500, data_root=tmp_path, now=FIXED_NOW)
    cb.record_manual("flow", 0, note="empty", data_root=tmp_path, now=FIXED_NOW)
    cb.record_manual("colab_cu", 0, data_root=tmp_path, now=FIXED_NOW)
    # Drain both Google buckets completely (50 + 4.30 = 54.30)
    cb.record_google_spend(54.30, by="batch_job", data_root=tmp_path, now=FIXED_NOW)

    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    assert payload["rows"] == []
    assert payload["total_usd"] == 0
    assert payload["low_count"] == 0


def test_google_free_before_paid_draw(tmp_path: Path):
    cfg = _write_config(tmp_path)
    _seed_deposits(tmp_path)

    # Spend $20 -> draws from free only
    cb.record_google_spend(20.0, by="tool_a", data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW))
    assert rows["google_free"]["value"] == pytest.approx(30.0)
    assert rows["google_paid"]["value"] == pytest.approx(4.30)

    # Spend another $30 (total $50) -> free hits 0 and drops, paid still untouched
    cb.record_google_spend(30.0, by="tool_b", data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW))
    assert "google_free" not in rows
    assert rows["google_paid"]["value"] == pytest.approx(4.30)

    # Spend another $2.30 (total $52.30) -> paid draws down to $2.00
    cb.record_google_spend(2.30, by="tool_c", data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW))
    assert "google_free" not in rows
    assert rows["google_paid"]["value"] == pytest.approx(2.0)

    # Spend another $5 (total $57.30 > $54.30) -> paid also hits 0 and drops
    cb.record_google_spend(5.0, by="tool_d", data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW))
    assert "google_free" not in rows
    assert "google_paid" not in rows


def test_low_flags_and_thresholds(tmp_path: Path):
    cfg = _write_config(tmp_path)
    _seed_deposits(tmp_path)
    _write_spend_guard(
        tmp_path,
        [
            json.dumps(
                {
                    "at": "2026-12-16T09:45:00+00:00",
                    "openrouter": {"ok": True, "balance": 5.0},   # at threshold -> low
                    "fal": {"ok": True, "balance": 5.01},         # above -> not low
                }
            )
        ],
    )
    cb.record_manual("flow", 999, data_root=tmp_path, now=FIXED_NOW)       # below 1000 -> low
    cb.record_manual("colab_cu", 51, data_root=tmp_path, now=FIXED_NOW)    # above 50 -> not low
    cb.record_google_spend(49.0, by="tester", data_root=tmp_path, now=FIXED_NOW)  # google_free=$1 (no threshold)

    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(payload)
    assert rows["openrouter"]["low"] is True
    assert rows["fal"]["low"] is False
    assert rows["google_free"]["low"] is False
    assert rows["google_paid"]["low"] is True
    assert rows["flow"]["low"] is True
    assert rows["colab_cu"]["low"] is False
    assert payload["low_count"] == 3


def test_missing_and_garbled_snapshots_omitted_without_crash(tmp_path: Path):
    cfg = _write_config(tmp_path)

    # 1. No state directory at all -> empty rows, no crash
    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    assert payload["rows"] == []
    assert payload["total_usd"] == 0

    _seed_deposits(tmp_path)

    # 2. Garbled last line in spend_guard/snapshots.jsonl -> openrouter & fal omitted
    _write_spend_guard(
        tmp_path,
        [
            json.dumps(
                {
                    "at": "2026-12-16T09:00:00+00:00",
                    "openrouter": {"ok": True, "balance": 10.0},
                    "fal": {"ok": True, "balance": 10.0},
                }
            ),
            "{not valid json",
        ],
    )
    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(payload)
    assert "openrouter" not in rows
    assert "fal" not in rows

    # 3. ok=False for openrouter, ok=True for fal -> only fal included
    _write_spend_guard(
        tmp_path,
        [
            json.dumps(
                {
                    "at": "2026-12-16T09:30:00+00:00",
                    "openrouter": {"ok": False, "balance": 10.0, "error": "timeout"},
                    "fal": {"ok": True, "balance": 8.5},
                }
            )
        ],
    )
    # Also inject garbled lines into manual.jsonl and google-spend.jsonl
    manual_path = tmp_path / "state" / "credits" / "manual.jsonl"
    manual_path.parent.mkdir(parents=True, exist_ok=True)
    manual_path.write_text(
        "corrupt-line\n"
        + json.dumps({"ts": "2026-12-16T09:00:00+00:00", "id": "flow", "value": 1200, "note": ""})
        + "\n{broken\n",
        encoding="utf-8",
    )
    gspend_path = tmp_path / "state" / "credits" / "google-spend.jsonl"
    gspend_path.write_text(
        "not-json\n"
        + json.dumps({"ts": "2026-12-16T09:10:00+00:00", "usd": 5.0, "by": "cli"})
        + "\n"
        + json.dumps({"ts": "2026-12-16T09:15:00+00:00", "usd": "bad", "by": "cli"})
        + "\n",
        encoding="utf-8",
    )

    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    rows = _row_by_id(payload)
    assert "openrouter" not in rows
    assert rows["fal"]["value"] == pytest.approx(8.5)
    assert rows["google_free"]["value"] == pytest.approx(45.0)
    assert rows["flow"]["value"] == 1200


def test_cli_subcommands_end_to_end(tmp_path: Path):
    cfg = _write_config(tmp_path)
    yaml_before = cfg.read_text(encoding="utf-8")
    out_file = tmp_path / "usage" / "credit-balance.json"

    assert cb.main(["set", "flow", "2500", "--note", "checked web", "--data-root", str(tmp_path)]) == 0
    assert cb.main(["set", "colab_cu", "40", "--data-root", str(tmp_path)]) == 0
    assert (
        cb.main(
            [
                "deposit",
                "google_free",
                "50",
                "--date",
                "2026-12-16",
                "--note",
                "free credit",
                "--data-root",
                str(tmp_path),
            ]
        )
        == 0
    )
    assert (
        cb.main(
            [
                "deposit",
                "google_paid",
                "14.30",
                "--thb",
                "500",
                "--date",
                "2026-12-17",
                "--data-root",
                str(tmp_path),
            ]
        )
        == 0
    )
    assert (
        cb.main(
            [
                "spend",
                "google",
                "51.5",
                "--by",
                "gemini_worker",
                "--data-root",
                str(tmp_path),
            ]
        )
        == 0
    )
    assert (
        cb.main(
            [
                "snapshot",
                "--out",
                str(out_file),
                "--config",
                str(cfg),
                "--data-root",
                str(tmp_path),
            ]
        )
        == 0
    )

    # deposit CLI must never modify the YAML file.
    assert cfg.read_text(encoding="utf-8") == yaml_before
    dep_path = tmp_path / "state" / "credits" / "deposits.jsonl"
    assert dep_path.exists()
    assert len(dep_path.read_text(encoding="utf-8").splitlines()) == 2

    assert out_file.exists()
    data = json.loads(out_file.read_text(encoding="utf-8"))
    rows = _row_by_id(data)
    assert "google_free" not in rows
    # 14.30 - 1.5 = 12.80 (> threshold 5 -> not low)
    assert rows["google_paid"]["value"] == pytest.approx(12.8)
    assert rows["google_paid"]["low"] is False
    assert rows["flow"]["value"] == 2500
    assert rows["flow"]["low"] is False
    assert rows["colab_cu"]["value"] == 40
    assert rows["colab_cu"]["low"] is True
    assert data["total_usd"] == pytest.approx(12.8)
    assert data["low_count"] == 1


def test_atomic_write_uses_tmp_and_os_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = _write_config(tmp_path)
    out_file = tmp_path / "credit-balance.json"
    out_file.write_text('{"old": true}\n', encoding="utf-8")

    replace_calls: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def spy_replace(src, dst):
        src_p, dst_p = Path(src), Path(dst)
        replace_calls.append((src_p, dst_p))
        assert src_p.parent == dst_p.parent
        assert src_p != dst_p
        assert src_p.exists()
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    cb.write_snapshot(out_file, config_path=cfg, data_root=tmp_path, now=FIXED_NOW)

    assert len(replace_calls) == 1
    assert replace_calls[0][1] == out_file
    assert not replace_calls[0][0].exists()
    assert list(tmp_path.glob("*.tmp")) == []
    assert json.loads(out_file.read_text(encoding="utf-8"))["currency"] == "USD"


def test_atomic_write_preserves_existing_file_on_replace_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = _write_config(tmp_path)
    out_file = tmp_path / "credit-balance.json"
    out_file.write_text('{"sentinel": "keep"}\n', encoding="utf-8")

    def boom_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom_replace)
    with pytest.raises(OSError, match="disk full"):
        cb.write_snapshot(out_file, config_path=cfg, data_root=tmp_path, now=FIXED_NOW)

    assert json.loads(out_file.read_text(encoding="utf-8")) == {"sentinel": "keep"}
    assert list(tmp_path.glob("*.tmp")) == []


def test_large_widget_sections_honest_nulls_and_cash_total(tmp_path: Path):
    cfg = _write_config(tmp_path)
    _seed_deposits(tmp_path)  # google_free=50, google_paid=4.30
    _write_spend_guard(
        tmp_path,
        [
            json.dumps(
                {
                    "at": "2026-12-16T08:00:00+00:00",
                    "openrouter": {"ok": True, "balance": 15.0},
                    "fal": {"ok": True, "balance": 10.0},
                }
            ),
            json.dumps(
                {
                    "at": "2026-12-16T09:45:00+00:00",
                    "openrouter": {"ok": True, "balance": 12.5},  # -$2.50 spent
                    "fal": {"ok": True, "balance": 7.25},         # -$2.75 spent
                }
            ),
        ],
    )
    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)

    # Backwards-compat total_usd kept, cash_total_usd drops google_free (12.5 + 7.25 + 4.30 = 24.05)
    assert payload["total_usd"] == pytest.approx(74.05)
    assert payload["cash_total_usd"] == pytest.approx(24.05)

    api = {r["id"]: r for r in payload["api_rows"]}
    assert list(api.keys()) == ["fal", "openrouter", "google_paid", "runpod"]
    assert "google_free" not in api
    assert api["openrouter"]["cap_usd"] == pytest.approx(75.0)
    assert api["runpod"]["value"] is None
    assert api["runpod"]["source"] == "unmeasured"

    subs = {r["id"]: r for r in payload["sub_rows"]}
    assert list(subs.keys()) == ["flow", "elevenlabs", "flow_image", "colab"]
    assert payload["subscription_rows"] == payload["sub_rows"]
    assert subs["flow"]["max"] == 25000
    assert subs["flow"]["sub_note"] == "+50/วัน"
    assert subs["flow"]["sub"] == "+50/วัน"
    assert subs["flow"]["value"] is None  # missing manual reading -> null, never 0
    assert subs["elevenlabs"]["max"] == 40000
    assert subs["elevenlabs"]["value"] is None
    assert subs["flow_image"]["max"] == 600
    assert subs["flow_image"]["sub_note"] == "ฟรี/วัน"
    assert subs["flow_image"]["sub"] == "ฟรี/วัน"
    assert subs["flow_image"]["value"] is None
    assert subs["colab"]["value"] is None

    # 7-day BKK spend array derived from snapshots.jsonl deltas (2.5 + 2.75 = 5.25 today)
    assert len(payload["daily_spend_7d"]) == 7
    assert payload["daily_spend_7d"][-1]["date"] == "2026-12-16"
    assert payload["daily_spend_7d"][-1]["dow_th"] == "วันนี้"
    assert payload["daily_spend_7d"][-1]["label"] == "วันนี้"
    assert payload["daily_spend_7d"][-1]["usd"] == pytest.approx(5.25)
    assert payload["daily_target_usd"] == pytest.approx(round(80.0 / 31, 2))
    assert payload["budget"]["month_cap"] == pytest.approx(80.0)
    assert payload["budget"]["day_spent"] == pytest.approx(5.25)
    assert payload["budget"]["day"]["spent"] == pytest.approx(5.25)
    assert payload["budget"]["week"]["cap"] == pytest.approx(payload["budget"]["week_cap"])
    assert payload["budget"]["month"]["room"] == pytest.approx(payload["budget"]["month_room"])
    assert payload["budget"]["daily_target_usd"] == pytest.approx(round(80.0 / 31, 2))

    # Offline missing usage-budget.json & DB -> graceful None values
    assert payload["plans"] == {"agy": None, "claude": None, "chatgpt": None}
    assert payload["collectors"] == [
        {"host": "contabo", "label": "Contabo", "ok": None, "status": "no_data"},
        {"host": "mac", "label": "Mac", "ok": None, "status": "no_data"},
        {"host": "winbox", "label": "Winbox", "ok": None, "status": "no_data"},
    ]


def test_large_widget_reads_flow_image_plans_ledger_and_collectors(tmp_path: Path):
    from contextlib import nullcontext
    from lib.spend_ledger import BKK, SpendLedger

    cfg = _write_config(tmp_path)
    # 2026-12-16 17:00 BKK = 10:00 UTC
    now = datetime(2026, 12, 16, 17, 0, 0, tzinfo=BKK)

    # Seed flow_image_daily.json for today
    fi_path = tmp_path / "state" / "flow_image_daily.json"
    fi_path.parent.mkdir(parents=True, exist_ok=True)
    fi_path.write_text(
        json.dumps({"day": "2026-12-16", "counts": {"nano-banana-3-1k": 120}}),
        encoding="utf-8",
    )

    # Seed usage-budget.json
    ub_path = tmp_path / "state" / "usage-budget" / "usage-budget.json"
    ub_path.parent.mkdir(parents=True, exist_ok=True)
    ub_path.write_text(
        json.dumps(
            {
                "ts": "2026-12-16T10:00:00+00:00",
                "day": "2026-12-16",
                "rows": {
                    "agy": {"bucket": "agy-gemini", "now_remaining": 0.8, "used": 0.2, "target": 0.19, "state": "over"},
                    "claude": {"bucket": "claude", "now_remaining": 0.5, "used": 0.1, "target": 0.15, "state": "under"},
                    "chatgpt": {"bucket": "codex", "now_remaining": 1.0, "used": 0.0, "target": 0.12, "state": "under"},
                },
            }
        ),
        encoding="utf-8",
    )

    # Seed fake collector health cursor
    class _FakeConn:
        def execute(self, _sql):
            class _Res:
                def fetchall(self_inner):
                    return [
                        {"host": "contabo", "last_success_at": "2026-12-16T09:55:00+00:00", "last_error_at": None, "last_error": None},
                        {"host": "mac", "last_success_at": "2026-12-16T09:00:00+00:00", "last_error_at": None, "last_error": None},  # stale >900s
                    ]
            return _Res()

    with SpendLedger(":memory:") as led:
        s1 = led.reserve(lane="cmo", provider="fal", unit="usd", reserved_amount=3.0, reserved_by="cmo-1", now=now)
        led.settle(s1, 2.2, now=now)
        payload = cb.build_snapshot(
            config_path=cfg,
            data_root=tmp_path,
            now=now,
            ledger=led,
            collectors_conn_ctx=lambda: nullcontext(_FakeConn()),
        )

    subs = {r["id"]: r for r in payload["sub_rows"]}
    assert subs["flow_image"]["value"] == 480
    assert payload["budget"]["month_spent"] == pytest.approx(2.2)
    assert payload["daily_spend_7d"][-1]["usd"] == pytest.approx(2.2)
    assert payload["plans"]["agy"]["now_remaining"] == pytest.approx(0.8)
    assert payload["plans"]["agy"]["left_pct"] == pytest.approx(80.0)
    assert payload["plans"]["claude"]["state"] == "under"
    assert payload["plans"]["claude"]["left_pct"] == pytest.approx(50.0)
    assert payload["plans"]["chatgpt"]["bucket"] == "codex"
    assert payload["plans"]["chatgpt"]["left_pct"] == pytest.approx(100.0)
    assert payload["collectors"] == [
        {"host": "contabo", "label": "Contabo", "ok": True, "status": "healthy"},
        {"host": "mac", "label": "Mac", "ok": False, "status": "stale"},
        {"host": "winbox", "label": "Winbox", "ok": None, "status": "no_data"},
    ]


def test_cross_repo_contract_with_scriptable_large_widget(tmp_path: Path):
    """Feed real build_snapshot() JSON straight into Scriptable's credit-balance-harness.mjs."""
    import shutil
    import subprocess
    from contextlib import nullcontext
    from lib.spend_ledger import BKK, SpendLedger

    harness = Path("/opt/MoonieXHQ/Work/scriptable-credit-balance-large/tests/credit-balance-harness.mjs")
    widget = Path("/opt/MoonieXHQ/Work/scriptable-credit-balance-large/widgets/credit-balance/Credit Balance.js")
    if not harness.is_file() or not widget.is_file() or shutil.which("node") is None:
        pytest.skip("scriptable checkout or node unavailable")

    cfg = _write_config(tmp_path)
    _seed_deposits(tmp_path)  # google_free=50 (excluded from cash_total_usd), google_paid=4.30
    _write_spend_guard(
        tmp_path,
        [
            json.dumps({"at": "2026-12-16T08:00:00+00:00", "openrouter": {"ok": True, "balance": 15.0}, "fal": {"ok": True, "balance": 10.0}}),
            json.dumps({"at": "2026-12-16T09:45:00+00:00", "openrouter": {"ok": True, "balance": 12.5}, "fal": {"ok": True, "balance": 7.25}}),
        ],
    )
    credits_dir = tmp_path / "state" / "credits"
    credits_dir.mkdir(parents=True, exist_ok=True)
    (credits_dir / "manual.jsonl").write_text(
        "\n".join([
            json.dumps({"id": "flow", "value": 23900, "ts": "2026-12-16T09:00:00+00:00"}),
            json.dumps({"id": "elevenlabs", "value": 27000, "ts": "2026-12-16T09:00:00+00:00"}),
            json.dumps({"id": "colab_cu", "value": 18.5, "ts": "2026-12-16T09:00:00+00:00"}),
        ]) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "state" / "flow_image_daily.json").write_text(
        json.dumps({"day": "2026-12-16", "counts": {"nano-banana-3-1k": 100}}),
        encoding="utf-8",
    )
    ub = tmp_path / "state" / "usage-budget" / "usage-budget.json"
    ub.parent.mkdir(parents=True, exist_ok=True)
    ub.write_text(json.dumps({
        "ts": "2026-12-16T09:50:00+00:00",
        "day": "2026-12-16",
        "rows": {
            "agy": {"bucket": "agy-gemini", "now_remaining": 0.91, "used": 0.141, "target": 0.194, "pace": 0.12, "state": "under"},
            "claude": {"bucket": "claude", "now_remaining": 0.51, "used": 0.10, "target": 0.153, "pace": 0.11, "state": "under"},
            "chatgpt": {"bucket": "codex", "now_remaining": 1.0, "used": 0.0, "target": 0.125, "pace": 0.06, "state": "under"},
        },
    }), encoding="utf-8")

    class _FakeConn:
        def execute(self, _sql):
            class _Res:
                def fetchall(self_inner):
                    return [
                        {"host": "contabo", "last_success_at": "2026-12-16T09:55:00+00:00", "last_error_at": None, "last_error": None},
                    ]
            return _Res()

    now = datetime(2026, 12, 16, 17, 0, 0, tzinfo=BKK)
    with SpendLedger(":memory:") as led:
        s1 = led.reserve(lane="cmo", provider="fal", unit="usd", reserved_amount=3.0, reserved_by="cmo-1", now=now)
        led.settle(s1, 2.2, now=now)
        payload = cb.build_snapshot(
            config_path=cfg, data_root=tmp_path, now=now, ledger=led,
            collectors_conn_ctx=lambda: nullcontext(_FakeConn()),
        )

    assert payload["cash_total_usd"] == pytest.approx(24.05)
    payload_file = tmp_path / "live-payload.json"
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    env = {
        **os.environ,
        "CREDIT_WIDGET": str(widget),
        "CROSS_CONTRACT_JSON": str(payload_file),
    }
    done = subprocess.run(["node", str(harness)], capture_output=True, text=True, timeout=120, cwd=harness.parent.parent, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "0 failed" in done.stdout


def test_snapshot_daily_spend_ignores_topups(tmp_path: Path):
    cfg = _write_config(tmp_path)
    _write_spend_guard(
        tmp_path,
        [
            json.dumps({"at": "2026-12-16T06:00:00+00:00", "openrouter": {"ok": True, "balance": 5.0}}),
            json.dumps({"at": "2026-12-16T07:00:00+00:00", "openrouter": {"ok": True, "balance": 25.0}}),  # top-up +20
            json.dumps({"at": "2026-12-16T08:00:00+00:00", "openrouter": {"ok": True, "balance": 23.5}}),  # spend 1.5
        ],
    )
    payload = cb.build_snapshot(config_path=cfg, data_root=tmp_path, now=FIXED_NOW)
    assert payload["daily_spend_7d"][-1]["usd"] == pytest.approx(1.5)
