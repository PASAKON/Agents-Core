from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import pytest

from tools import flow_edit
from tools import flow_edit_card

SYNTH_SHA = "a" * 64
SYNTH_PROJECT = "proj-1111-2222-3333"


def _clip(name: str = "out_1.mp4", inp: str = "in_1.mp4", prompt: str = "Keep subject locked, change shirt.") -> flow_edit.EditClip:
    return flow_edit.EditClip(
        input_name=inp,
        input_sha256=SYNTH_SHA,
        output_name=name,
        prompt=prompt,
        project_id=SYNTH_PROJECT,
    )


class FakeBackend:
    def __init__(
        self,
        *,
        balances: list[int | None],
        prices: list[int | None],
        statuses: list[str] | None = None,
        wait_raises: Exception | None = None,
    ) -> None:
        self.balances = list(balances)
        self.prices = list(prices)
        self.statuses = list(statuses or ["done"] * 10)
        self.wait_raises = wait_raises
        self.clicked: list[str] = []
        self.prompts_typed: list[str] = []
        self.events: list[str] = []
        self.closed = False

    def read_balance(self, project_url: str) -> int | None:
        self.events.append("read_balance")
        return self.balances.pop(0) if self.balances else None

    def prepare_editor(self, clip: flow_edit.EditClip, input_dir: Path) -> str:
        self.events.append(f"prepare:{clip.output_name}")
        return f"{clip.project_url}/edit/clip-1"

    def type_prompt(self, clip: flow_edit.EditClip) -> None:
        self.events.append(f"type_prompt:{clip.output_name}")
        self.prompts_typed.append(clip.prompt)

    def read_price(self, resolution: str) -> int | None:
        self.events.append("read_price")
        return self.prices.pop(0) if self.prices else None

    def click_generate(self, clip: flow_edit.EditClip) -> None:
        self.events.append(f"click:{clip.output_name}")
        self.clicked.append(clip.output_name)

    def wait_for_result(self, clip: flow_edit.EditClip) -> str:
        if self.wait_raises is not None:
            raise self.wait_raises
        return self.statuses.pop(0) if self.statuses else "done"

    def download_output(self, clip: flow_edit.EditClip, out_dir: Path) -> Path:
        p = out_dir / clip.output_name
        p.write_bytes(b"fake-mp4-bytes-" + clip.output_name.encode())
        return p

    def close(self) -> None:
        self.closed = True


def _run_fake(tmp_path: Path, clips: list[flow_edit.EditClip], backend: FakeBackend, *, max_credits: int, dry_run: bool = False):
    ledger = tmp_path / "edit_ledger.jsonl"
    summary = flow_edit.run_job(
        flow_edit.EditJob(clips=tuple(clips)),
        max_credits=max_credits,
        ledger_path=ledger,
        dry_run=dry_run,
        resolution="720p",
        input_dir=tmp_path / "inputs",
        out_dir=tmp_path / "out",
        backend=backend,
    )
    return summary, ledger


def test_over_cap_stops_before_click(tmp_path: Path) -> None:
    b = FakeBackend(balances=[100, 100], prices=[25])
    summary, ledger = _run_fake(tmp_path, [_clip()], b, max_credits=20)
    assert summary["exit"] == 3
    assert summary["stop_reason"] == "over_cap"
    assert b.clicked == []
    assert not ledger.exists()
    assert b.events.index("type_prompt:out_1.mp4") < b.events.index("read_price")


def test_unreadable_price_stops_before_click(tmp_path: Path) -> None:
    b = FakeBackend(balances=[100], prices=[None])
    summary, _ = _run_fake(tmp_path, [_clip()], b, max_credits=50)
    assert summary["exit"] == 4
    assert summary["stop_reason"] == "price_unreadable"
    assert b.clicked == []


def test_unreadable_balance_before_click_stops(tmp_path: Path) -> None:
    b = FakeBackend(balances=[None], prices=[12])
    summary, _ = _run_fake(tmp_path, [_clip()], b, max_credits=50)
    assert summary["exit"] == 4
    assert summary["stop_reason"] == "balance_unreadable"
    assert b.clicked == []


def test_second_clip_over_cap_stops_without_second_click(tmp_path: Path) -> None:
    clips = [_clip("out_1.mp4", "in_1.mp4"), _clip("out_2.mp4", "in_2.mp4")]
    b = FakeBackend(balances=[100, 82, 82], prices=[18, 18])
    summary, ledger = _run_fake(tmp_path, clips, b, max_credits=30)
    assert summary["exit"] == 3
    assert summary["stop_reason"] == "over_cap"
    assert b.clicked == ["out_1.mp4"]
    assert summary["run_reserved"] == 18
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["reserve", "done"]


def test_already_in_ledger_never_clicked_again(tmp_path: Path) -> None:
    ledger = tmp_path / "edit_ledger.jsonl"
    ledger.write_text(
        json.dumps({"event": "reserve", "output": "out_1.mp4", "price": 18}) + "\n",
        encoding="utf-8",
    )
    b = FakeBackend(balances=[100, 82], prices=[18])
    summary, _ = _run_fake(
        tmp_path,
        [_clip("out_1.mp4", "in_1.mp4"), _clip("out_2.mp4", "in_2.mp4")],
        b,
        max_credits=40,
    )
    assert summary["exit"] == 0
    assert summary["skipped"] == ["out_1.mp4"]
    assert b.clicked == ["out_2.mp4"]


def test_failed_clip_counted_at_full_price_no_retry(tmp_path: Path) -> None:
    clips = [_clip("out_1.mp4", "in_1.mp4"), _clip("out_2.mp4", "in_2.mp4")]
    b = FakeBackend(balances=[100], prices=[18], statuses=["failed"])
    summary, ledger = _run_fake(tmp_path, clips, b, max_credits=50)
    assert summary["exit"] == 5
    assert summary["stop_reason"] == "gen_failed"
    assert b.clicked == ["out_1.mp4"]
    assert summary["run_reserved"] == 18
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["reserve", "failed"]


def test_balance_drop_too_large_stops_run(tmp_path: Path) -> None:
    clips = [_clip("out_1.mp4", "in_1.mp4"), _clip("out_2.mp4", "in_2.mp4")]
    b = FakeBackend(balances=[100, 70], prices=[18])
    summary, _ = _run_fake(tmp_path, clips, b, max_credits=60)
    assert summary["exit"] == 6
    assert summary["stop_reason"] == "balance_drop_too_large"
    assert b.clicked == ["out_1.mp4"]


def test_dry_run_reads_price_and_never_clicks(tmp_path: Path) -> None:
    clips = [_clip("out_1.mp4", "in_1.mp4"), _clip("out_2.mp4", "in_2.mp4")]
    b = FakeBackend(balances=[100, 100], prices=[18, 18])
    summary, ledger = _run_fake(tmp_path, clips, b, max_credits=50, dry_run=True)
    assert summary["exit"] == 0
    assert b.clicked == []
    assert b.prompts_typed == [clips[0].prompt, clips[1].prompt]
    assert summary["run_reserved"] == 0
    assert not ledger.exists()


@pytest.mark.parametrize("bad_name", ["../evil.mp4", "sub/a.mp4", r"sub\a.mp4", ".", "..", "bad name.mp4", ""])
def test_bad_file_name_rejected(bad_name: str) -> None:
    with pytest.raises(ValueError):
        flow_edit.parse_job_dict({
            "clips": [{
                "input": bad_name,
                "input_sha256": SYNTH_SHA,
                "output": "out_1.mp4",
                "prompt": "test prompt",
                "project_id": SYNTH_PROJECT,
            }]
        })


def test_job_clip_count_bounds() -> None:
    with pytest.raises(ValueError):
        flow_edit.parse_job_dict({"clips": []})
    with pytest.raises(ValueError):
        flow_edit.parse_job_dict({
            "clips": [
                {
                    "input": f"in_{i}.mp4",
                    "input_sha256": SYNTH_SHA,
                    "output": f"out_{i}.mp4",
                    "prompt": "p",
                    "project_id": SYNTH_PROJECT,
                }
                for i in range(5)
            ]
        })


def test_abbreviated_and_invalid_cap_flags_refused(tmp_path: Path) -> None:
    base = [
        "--job", str(tmp_path / "job.json"),
        "--job-sha256", SYNTH_SHA,
        "--ledger", str(tmp_path / "ledger.jsonl"),
        "--dest", str(tmp_path / "dest"),
        "--channel", "ch1",
        "--purpose", "test",
        "--task", "t1",
        "--who", "cto-test",
    ]
    with pytest.raises(SystemExit):
        flow_edit_card.parse(base + ["--max-cred", "10"])
    with pytest.raises(SystemExit):
        flow_edit_card.parse(base + ["--max-credits", "10", "--max-credits", "20"])
    with pytest.raises(SystemExit):
        flow_edit_card.parse(base + ["--max-credits", "0"])
    with pytest.raises(SystemExit):
        flow_edit_card.parse(base + ["--max-credits", "12.5"])


def test_bad_job_sha_refused_before_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow_edit_card, "WORK_ROOT", tmp_path)
    job_file = tmp_path / "bad_sha_job.json"
    job_file.write_text(json.dumps({
        "clips": [{
            "input": "in_1.mp4",
            "input_sha256": SYNTH_SHA,
            "output": "out_1.mp4",
            "prompt": "test prompt",
            "project_id": SYNTH_PROJECT,
        }]
    }), encoding="utf-8")
    live_ledger = tmp_path / "credit-ledger.jsonl"
    live_ledger.write_text("", encoding="utf-8")
    rc = flow_edit_card.main([
        "--max-credits", "20",
        "--job", str(job_file),
        "--job-sha256", "b" * 64,
        "--ledger", str(tmp_path / "ledger.jsonl"),
        "--dest", str(tmp_path / "dest"),
        "--channel", "ch1",
        "--purpose", "test",
        "--task", "t1",
        "--who", "cto-test",
    ], live_path=live_ledger)
    assert rc == 4


def test_card_main_pins_hashes_and_writes_credit_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow_edit_card, "WORK_ROOT", tmp_path)
    job_file = tmp_path / "ok_job.json"
    job_bytes = json.dumps({
        "clips": [{
            "input": "in_1.mp4",
            "input_sha256": SYNTH_SHA,
            "output": "out_1.mp4",
            "prompt": "test prompt",
            "project_id": SYNTH_PROJECT,
        }]
    }).encode("utf-8")
    job_file.write_bytes(job_bytes)
    job_sha = hashlib.sha256(job_bytes).hexdigest()

    live_ledger = tmp_path / "credit-ledger.jsonl"
    live_ledger.write_text("", encoding="utf-8")
    summary_bytes = json.dumps({
        "exit": 0,
        "stop_reason": "",
        "balance_before": 100,
        "balance_after": 82,
        "run_reserved": 18,
    }).encode("utf-8")
    ledger_bytes = b'{"event": "reserve", "output": "out_1.mp4", "price": 18}\n'
    out_bytes = b"clip-bytes"

    class FakeRunner:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def call(self, verb: str, **args):
            self.calls.append((verb, args))
            if verb == "lock":
                return True
            if verb == "put":
                return hashlib.sha256(base64.b64decode(args["data"])).hexdigest()
            if verb == "run":
                return 0
            if verb == "list":
                return [
                    {"name": "summary.json", "size": len(summary_bytes), "sha256": hashlib.sha256(summary_bytes).hexdigest()},
                    {"name": "edit_ledger.jsonl", "size": len(ledger_bytes), "sha256": hashlib.sha256(ledger_bytes).hexdigest()},
                    {"name": "out/out_1.mp4", "size": len(out_bytes), "sha256": hashlib.sha256(out_bytes).hexdigest()},
                ]
            if verb == "get":
                return base64.b64encode({
                    "summary.json": summary_bytes,
                    "edit_ledger.jsonl": ledger_bytes,
                    "out/out_1.mp4": out_bytes,
                }[args["name"]]).decode()
            raise AssertionError(verb)

        def close(self) -> None:
            pass

    runner = FakeRunner()
    rc = flow_edit_card.main([
        "--max-credits", "24",
        "--job", str(job_file),
        "--job-sha256", job_sha,
        "--ledger", str(tmp_path / "ledger.jsonl"),
        "--dest", str(tmp_path / "dest"),
        "--channel", "ch1",
        "--purpose", "test",
        "--task", "t1",
        "--who", "cto-test",
    ], runner=runner, live_path=live_ledger)
    assert rc == 0
    run_call = [args for v, args in runner.calls if v == "run"][0]
    assert run_call["max_credits"] == 24
    assert run_call["script_sha256"] == hashlib.sha256((flow_edit_card.ROOT / "tools/flow_edit.py").read_bytes()).hexdigest()
    credit_row = json.loads(live_ledger.read_text(encoding="utf-8").strip())
    assert credit_row["amount"] == 18
    assert credit_row["balance_before"] == 100
    assert credit_row["balance_after"] == 82
    assert (tmp_path / "dest" / "out_1.mp4").read_bytes() == out_bytes
