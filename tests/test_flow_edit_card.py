from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re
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

        def call(self, verb: str, on_output=None, **args):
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


def test_connection_lost_after_reserve_keeps_ledger_and_logs_spend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow_edit_card, "WORK_ROOT", tmp_path)
    job_file = tmp_path / "job.json"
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
    local_ledger = tmp_path / "ledger.jsonl"
    live_ledger = tmp_path / "credit-ledger.jsonl"
    live_ledger.write_text("", encoding="utf-8")

    reserve_row = {"event": "reserve", "output": "out_1.mp4", "price": 18, "balance_before": 100}

    class DropRunner:
        def call(self, verb: str, on_output=None, **args):
            if verb == "lock":
                return True
            if verb == "put":
                return hashlib.sha256(base64.b64decode(args["data"])).hexdigest()
            if verb == "run":
                if on_output is not None:
                    on_output("LEDGER_ROW " + json.dumps(reserve_row))
                raise RuntimeError("remote connection lost")
            raise AssertionError(verb)

        def close(self) -> None:
            pass

    rc = flow_edit_card.main([
        "--max-credits", "24",
        "--job", str(job_file),
        "--job-sha256", job_sha,
        "--ledger", str(local_ledger),
        "--dest", str(tmp_path / "dest"),
        "--channel", "ch1",
        "--purpose", "test",
        "--task", "t1",
        "--who", "cto-test",
    ], runner=DropRunner(), live_path=live_ledger)
    assert rc == 2
    saved_rows = [json.loads(ln) for ln in local_ledger.read_text(encoding="utf-8").splitlines()]
    assert len(saved_rows) == 1 and saved_rows[0]["event"] == "reserve" and saved_rows[0]["output"] == "out_1.mp4"
    credit_row = json.loads(live_ledger.read_text(encoding="utf-8").strip())
    assert credit_row["amount"] == 18
    assert credit_row["balance_before"] == 100
    assert credit_row["balance_after"] is None

    # Second run reads the persisted local ledger and skips out_1.mp4 without clicking.
    b2 = FakeBackend(balances=[82], prices=[18])
    summary2 = flow_edit.run_job(
        flow_edit.EditJob(clips=(_clip("out_1.mp4", "in_1.mp4"),)),
        max_credits=24,
        ledger_path=local_ledger,
        dry_run=False,
        resolution="720p",
        input_dir=tmp_path / "inputs",
        out_dir=tmp_path / "out",
        backend=b2,
    )
    assert summary2["skipped"] == ["out_1.mp4"]
    assert b2.clicked == []


def test_click_and_download_exceptions_write_unknown_and_do_not_keep_before_balance(tmp_path: Path) -> None:
    # 1) click_generate raises, balance_after unreadable -> balance_after is None, run_reserved is full price
    class ClickFailBackend(FakeBackend):
        def click_generate(self, clip: flow_edit.EditClip) -> None:
            self.clicked.append(clip.output_name)
            raise RuntimeError("boom on click")

    b1 = ClickFailBackend(balances=[100, None], prices=[18])
    s1, l1 = _run_fake(tmp_path / "c1", [_clip()], b1, max_credits=50)
    assert s1["exit"] == 2
    assert s1["stop_reason"] == "unknown_result"
    assert s1["run_reserved"] == 18
    assert s1["balance_after"] is None
    rows1 = [json.loads(ln) for ln in l1.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows1] == ["reserve", "unknown"]

    # 2) download_output raises, balance_after unreadable -> balance_after is None, run_reserved is full price
    class DownloadFailBackend(FakeBackend):
        def download_output(self, clip: flow_edit.EditClip, out_dir: Path) -> Path:
            raise RuntimeError("boom on download")

    b2 = DownloadFailBackend(balances=[100, None], prices=[18])
    s2, l2 = _run_fake(tmp_path / "c2", [_clip()], b2, max_credits=50)
    assert s2["exit"] == 2
    assert s2["stop_reason"] == "unknown_result"
    assert s2["run_reserved"] == 18
    assert s2["balance_after"] is None
    rows2 = [json.loads(ln) for ln in l2.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows2] == ["reserve", "unknown"]


def test_failed_clip_with_unreadable_balance_after_reports_none(tmp_path: Path) -> None:
    b = FakeBackend(balances=[100, None], prices=[18], statuses=["failed"])
    summary, _ = _run_fake(tmp_path, [_clip()], b, max_credits=50)
    assert summary["exit"] == 5
    assert summary["balance_before"] == 100
    assert summary["balance_after"] is None
    assert summary["run_reserved"] == 18


def test_bad_clip_pull_still_saves_valid_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow_edit_card, "WORK_ROOT", tmp_path)
    job_file = tmp_path / "job.json"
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
    local_ledger = tmp_path / "ledger.jsonl"
    live_ledger = tmp_path / "credit-ledger.jsonl"
    live_ledger.write_text("", encoding="utf-8")

    summary_bytes = json.dumps({
        "exit": 0, "stop_reason": "", "balance_before": 100, "balance_after": 82, "run_reserved": 18,
    }).encode("utf-8")
    ledger_bytes = b'{"event": "reserve", "output": "out_1.mp4", "price": 18}\n'
    good_out = b"good-bytes"

    class BadClipHashRunner:
        def call(self, verb: str, on_output=None, **args):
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
                    {"name": "out/out_1.mp4", "size": len(good_out), "sha256": hashlib.sha256(good_out).hexdigest()},
                ]
            if verb == "get":
                if args["name"] == "out/out_1.mp4":
                    return base64.b64encode(b"corrupt").decode()
                return base64.b64encode({
                    "summary.json": summary_bytes,
                    "edit_ledger.jsonl": ledger_bytes,
                }[args["name"]]).decode()
            raise AssertionError(verb)

        def close(self) -> None:
            pass

    rc = flow_edit_card.main([
        "--max-credits", "24",
        "--job", str(job_file),
        "--job-sha256", job_sha,
        "--ledger", str(local_ledger),
        "--dest", str(tmp_path / "dest"),
        "--channel", "ch1",
        "--purpose", "test",
        "--task", "t1",
        "--who", "cto-test",
    ], runner=BadClipHashRunner(), live_path=live_ledger)
    assert rc == 2
    assert local_ledger.read_bytes() == ledger_bytes


def test_output_matching_input_sha_is_unknown_and_stops(tmp_path: Path) -> None:
    raw_input = b"untouched-input-video"
    input_sha = hashlib.sha256(raw_input).hexdigest()
    clips = [
        flow_edit.EditClip("in_1.mp4", input_sha, "out_1.mp4", "edit 1", SYNTH_PROJECT),
        flow_edit.EditClip("in_2.mp4", input_sha, "out_2.mp4", "edit 2", SYNTH_PROJECT),
    ]

    class SameAsInputBackend(FakeBackend):
        def download_output(self, clip: flow_edit.EditClip, out_dir: Path) -> Path:
            p = out_dir / clip.output_name
            p.write_bytes(raw_input)
            return p

    b = SameAsInputBackend(balances=[100, 82], prices=[18, 18])
    summary, ledger = _run_fake(tmp_path, clips, b, max_credits=60)
    assert summary["exit"] == 2
    assert summary["stop_reason"] == "unknown_result"
    assert b.clicked == ["out_1.mp4"]
    assert (tmp_path / "out" / "out_1.mp4").read_bytes() == raw_input
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["reserve", "unknown"]
    assert rows[-1]["reason"] == "output_matches_input"


def test_callback_typeerror_causes_exit_2_and_exactly_one_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow_edit_card, "WORK_ROOT", tmp_path)
    job_file = tmp_path / "job.json"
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
    run_calls = []

    class TypeErrorRunner:
        def call(self, verb: str, on_output=None, **args):
            if verb == "lock":
                return True
            if verb == "put":
                return hashlib.sha256(base64.b64decode(args["data"])).hexdigest()
            if verb == "run":
                run_calls.append(args)
                # Invalid JSON line causes callback error if TypeError raised inside it.
                raise TypeError("simulated callback TypeError")
            raise AssertionError(verb)

        def close(self) -> None:
            pass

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
    ], runner=TypeErrorRunner(), live_path=live_ledger)
    assert rc == 2
    assert len(run_calls) == 1


def test_confirm_reserve_ack_and_eof_and_not_counted(tmp_path: Path) -> None:
    # ACK given -> one click
    b_ok = FakeBackend(balances=[100, 82], prices=[18])
    ledger_ok = tmp_path / "ok_ledger.jsonl"
    s_ok = flow_edit.run_job(
        flow_edit.EditJob(clips=(_clip(),)),
        max_credits=50,
        ledger_path=ledger_ok,
        dry_run=False,
        resolution="720p",
        input_dir=tmp_path / "inputs",
        out_dir=tmp_path / "out_ok",
        backend=b_ok,
        confirm_reserve=lambda row: True,
    )
    assert s_ok["exit"] == 0
    assert b_ok.clicked == ["out_1.mp4"]

    # EOF / False -> no click, aborted row written, NOT counted as spent or seen
    b_eof = FakeBackend(balances=[100], prices=[18])
    ledger_eof = tmp_path / "eof_ledger.jsonl"
    s_eof = flow_edit.run_job(
        flow_edit.EditJob(clips=(_clip(),)),
        max_credits=50,
        ledger_path=ledger_eof,
        dry_run=False,
        resolution="720p",
        input_dir=tmp_path / "inputs",
        out_dir=tmp_path / "out_eof",
        backend=b_eof,
        confirm_reserve=lambda row: False,
    )
    assert s_eof["exit"] == 2
    assert s_eof["stop_reason"] == "reserve_not_confirmed"
    assert s_eof["run_reserved"] == 0
    assert s_eof["ledger_reserved_total"] == 0
    assert b_eof.clicked == []
    rows = [json.loads(ln) for ln in ledger_eof.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["reserve", "aborted"]

    # Second run sees the aborted pair and does NOT skip or charge the unclicked clip
    b_retry = FakeBackend(balances=[100, 82], prices=[18])
    s_retry = flow_edit.run_job(
        flow_edit.EditJob(clips=(_clip(),)),
        max_credits=50,
        ledger_path=ledger_eof,
        dry_run=False,
        resolution="720p",
        input_dir=tmp_path / "inputs",
        out_dir=tmp_path / "out_retry",
        backend=b_retry,
        confirm_reserve=lambda row: True,
    )
    assert s_retry["exit"] == 0
    assert s_retry["skipped"] == []
    assert b_retry.clicked == ["out_1.mp4"]


def test_real_serve_subprocess_ack_and_eof_pipes(tmp_path: Path) -> None:
    """Exercise real tools/flow_edit.py serve() pipes with a fake msvcrt and fake edit child."""
    import subprocess
    import sys

    serve_src = (flow_edit_card.ROOT / "tools/flow_edit.py").read_text(encoding="utf-8")
    folder = tmp_path / "jobfolder"
    (folder / "tools").mkdir(parents=True)
    fake_child = tmp_path / "fake_child.py"
    fake_child.write_text(
        "import json, sys\n"
        "row = {'event': 'reserve', 'output': 'out_1.mp4', 'price': 18}\n"
        "print('LEDGER_ROW ' + json.dumps(row), flush=True)\n"
        "ack = sys.stdin.readline().rstrip('\\r\\n')\n"
        "if ack == 'ACK out_1.mp4':\n"
        "    print('CLICKED', flush=True)\n"
        "    sys.exit(0)\n"
        "else:\n"
        "    print('NO_CLICK', flush=True)\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    child_bytes = fake_child.read_bytes()
    child_sha = hashlib.sha256(child_bytes).hexdigest()
    (folder / "tools" / "flow_edit.py").write_bytes(child_bytes)

    harness = (
        "import sys, types\n"
        "from pathlib import Path\n"
        "import tools.flow_edit as fe\n"
        "sys.modules['msvcrt'] = types.SimpleNamespace(LK_NBLCK=1, locking=lambda fd, mode, n: None)\n"
        "fe.other_flow_job = lambda: False\n"
        f"orig_path = fe.Path\n"
        f"def _p(x):\n"
        f"    return orig_path({str(tmp_path / 'lockroot')!r}) if str(x) == r'C:\\mooniex\\flowcard' else orig_path(x)\n"
        "fe.Path = _p\n"
        "fe.serve()\n"
    )

    def _run_case(send_ack: bool) -> tuple[int, list[str]]:
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", harness],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=str(flow_edit_card.ROOT),
        )
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps({"verb": "lock"}) + "\n")
        proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["result"] is True

        proc.stdin.write(json.dumps({
            "verb": "run",
            "folder": str(folder),
            "script_sha256": child_sha,
            "max_credits": 24,
            "resolution": "720p",
            "dry_run": False,
            "input_dir": str(tmp_path / "inputs"),
        }) + "\n")
        proc.stdin.flush()
        outputs: list[str] = []
        result_code = None
        while True:
            msg = json.loads(proc.stdout.readline())
            if "output" in msg:
                outputs.append(msg["output"])
                if msg["output"].startswith("LEDGER_ROW "):
                    if send_ack:
                        proc.stdin.write("ACK out_1.mp4\n")
                        proc.stdin.flush()
                    else:
                        proc.stdin.close()
                        break
            else:
                result_code = msg["result"]
                break
        if send_ack:
            proc.stdin.close()
        rc = proc.wait(timeout=10)
        assert rc == 0
        return (result_code if result_code is not None else -1), outputs

    code_ack, out_ack = _run_case(send_ack=True)
    assert code_ack == 0
    assert "CLICKED" in out_ack

    code_eof, out_eof = _run_case(send_ack=False)
    assert "CLICKED" not in out_eof


# --- find_tile / upload / edit_url tests (fake page, no browser) -------------

EDIT_UUID = "12345678-1234-1234-1234-123456789abc"
GOOD_EDIT_URL = f"https://flow.google.com/project/{SYNTH_PROJECT}/edit/{EDIT_UUID}"


class _FakeLocator:
    def __init__(self, page: "_FakePage", kind: str, arg: str = "") -> None:
        self._page = page
        self._kind = kind
        self._arg = arg

    @property
    def first(self) -> "_FakeLocator":
        return self

    def filter(self, has_text=None) -> "_FakeLocator":
        return self

    def count(self) -> int:
        if self._kind == "tile":
            return len(self._page._matching_tiles(self._arg))
        if self._kind == "label":
            return len(self._page._matching_labels(self._arg))
        if self._kind == "search_input":
            return 1 if self._page.search_open else 0
        if self._kind == "search_btn":
            return 1 if self._page.has_search_button else 0
        if self._kind == "prompt_box":
            return 1 if self._page.has_prompt_box else 0
        if self._kind == "menuitem":
            return 1
        return 0

    def bounding_box(self) -> dict[str, float] | None:
        if self._kind == "tile" and len(self._page._matching_tiles(self._arg)) == 1:
            return {"x": 100.0, "y": 100.0, "width": 80.0, "height": 60.0}
        if self._kind == "label" and self._page._matching_labels(self._arg):
            return {"x": 100.0, "y": 100.0, "width": 80.0, "height": 60.0}
        return None

    def click(self) -> None:
        self._page.clicks.append((self._kind, str(self._arg)))
        if self._kind == "search_btn":
            self._page.search_button_clicks += 1
            if self._page.search_raises is not None:
                raise self._page.search_raises
            self._page.search_open = True
        elif self._kind == "prompt_box":
            self._page.prompt_clicks += 1
        elif self._kind == "menuitem":
            self._page._on_upload_click()

    def fill(self, value: str) -> None:
        if self._kind == "search_input":
            if self._page.search_raises is not None:
                raise self._page.search_raises
            self._page.search_fills.append(value)
            self._page.search_value = value

    def inner_text(self) -> str:
        if self._kind == "prompt_box":
            return self._page.prompt_text
        return ""


class _FakeFileChooser:
    def __init__(self, page: "_FakePage") -> None:
        self._page = page

    def set_files(self, path: str) -> None:
        self._page.uploads.append(Path(path).name)
        if self._page.upload_adds_label:
            self._page.uploaded_labels.add(Path(path).name)


class _FakeFileChooserCtx:
    def __init__(self, page: "_FakePage") -> None:
        self.value = _FakeFileChooser(page)

    def __enter__(self) -> "_FakeFileChooserCtx":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _FakeKeyboard:
    def __init__(self, page: "_FakePage | None" = None) -> None:
        self._page = page

    def press(self, key: str) -> None:
        if key == "Backspace" and self._page is not None:
            self._page.prompt_text = ""

    def insert_text(self, text: str) -> None:
        if self._page is not None:
            self._page.prompt_text += text


class _FakeMouse:
    def __init__(self, page: "_FakePage") -> None:
        self._page = page

    def click(self, x: float, y: float) -> None:
        self._page.mouse_clicks.append((x, y))
        if self._page.click_enters_editor:
            self._page.url = GOOD_EDIT_URL


class _FakePage:
    def __init__(
        self,
        *,
        on_screen_labels: set[str] | None = None,
        off_screen_labels: set[str] | None = None,
        all_mp4_labels: list[str] | None = None,
        text_only: set[str] | None = None,
        upload_adds_label: bool = True,
        click_enters_editor: bool = True,
        redirect_url: str | None = None,
        search_raises: Exception | None = None,
        body_text: str = "00:05 ready",
        search_open: bool = False,
        has_search_button: bool = True,
        has_prompt_box: bool = True,
        tile_labels: list[str] | None = None,
    ) -> None:
        self.on_screen_labels = set(on_screen_labels or ())
        self.off_screen_labels = set(off_screen_labels or ())
        self.uploaded_labels: set[str] = set()
        self.all_mp4_labels = list(all_mp4_labels or ())
        self.text_only = set(text_only or ())
        self.upload_adds_label = upload_adds_label
        self.click_enters_editor = click_enters_editor
        self.redirect_url = redirect_url
        self.search_raises = search_raises
        self.body_text = body_text
        self.search_open = search_open
        self.has_search_button = has_search_button
        self.has_prompt_box = has_prompt_box
        self.tile_labels = list(tile_labels) if tile_labels is not None else None
        self.url = f"https://flow.google.com/project/{SYNTH_PROJECT}"
        self.gotos: list[str] = []
        self.search_fills: list[str] = []
        self.search_value = ""
        self.search_button_clicks = 0
        self.prompt_clicks = 0
        self.prompt_text = ""
        self.clicks: list[tuple[str, str]] = []
        self.mouse_clicks: list[tuple[float, float]] = []
        self.uploads: list[str] = []
        self.keyboard = _FakeKeyboard(self)
        self.mouse = _FakeMouse(self)

    def _matching_tiles(self, selector: str) -> list[str]:
        wanted = re.findall(r'aria-label="([^"]+)"', selector)
        if self.tile_labels is not None:
            return [lbl for lbl in self.tile_labels if lbl in wanted]
        vis = self.visible_labels()
        return [lbl for lbl in vis if lbl in wanted]

    def visible_labels(self) -> set[str]:
        vis = set(self.on_screen_labels) | set(self.uploaded_labels)
        if self.search_value:
            for lbl in self.off_screen_labels:
                if self.search_value in lbl:
                    vis.add(lbl)
        return vis

    def _matching_labels(self, matcher) -> list[str]:
        if isinstance(matcher, re.Pattern):
            return [lbl for lbl in self.visible_labels() if matcher.search(lbl)]
        return [lbl for lbl in self.visible_labels() if lbl == matcher]

    def goto(self, url: str, **kwargs) -> None:
        self.gotos.append(url)
        self.url = self.redirect_url if self.redirect_url is not None else url

    def wait_for_timeout(self, ms: int) -> None:
        pass

    def evaluate(self, js: str, *args):
        if ".endsWith('.mp4')" in js:
            return list(self.all_mp4_labels)
        return None

    def inner_text(self, sel: str) -> str:
        return self.body_text

    def get_by_label(self, label: str, exact: bool = False) -> _FakeLocator:
        return _FakeLocator(self, "label", label)

    def get_by_text(self, text: str, exact: bool = False) -> _FakeLocator:
        raise AssertionError("loose get_by_text must not be used to detect uploaded clips")

    def locator(self, sel: str) -> _FakeLocator:
        if sel.startswith('flow-grid-tile-container[role="group"]'):
            return _FakeLocator(self, "tile", sel)
        if sel == 'input[aria-label="ค้นหา"]':
            return _FakeLocator(self, "search_input", sel)
        if sel == 'button[aria-label="ค้นหา"]':
            return _FakeLocator(self, "search_btn", sel)
        if sel.startswith('div[role="textbox"][aria-label^="อธิบายวิธีแก้ไขวิดีโอนี้"]'):
            return _FakeLocator(self, "prompt_box", sel)
        if 'menuitem' in sel:
            return _FakeLocator(self, "menuitem", sel)
        return _FakeLocator(self, "other", sel)

    def expect_file_chooser(self, timeout: int = 10000) -> _FakeFileChooserCtx:
        return _FakeFileChooserCtx(self)

    def _on_upload_click(self) -> None:
        pass


def _make_input_file(tmp_path: Path, name: str = "real_part2.mp4", data: bytes = b"video-bytes") -> tuple[Path, str]:
    inp_dir = tmp_path / "inputs"
    inp_dir.mkdir(parents=True, exist_ok=True)
    fp = inp_dir / name
    fp.write_bytes(data)
    return inp_dir, hashlib.sha256(data).hexdigest()


def _pw_backend(pg: _FakePage) -> flow_edit.PlaywrightFlowEditBackend:
    b = flow_edit.PlaywrightFlowEditBackend()
    b._ensure_page = lambda url: pg  # type: ignore[method-assign]
    b._page = pg
    return b


def test_tile_off_screen_found_by_search_and_search_cleared(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    pg = _FakePage(off_screen_labels={"real_part2.mp4"})
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)

    url = b.prepare_editor(clip, inp_dir)
    assert "/edit/" in url
    assert pg.uploads == []
    assert pg.search_button_clicks == 1
    assert pg.search_fills == ["real_part2", ""]
    assert pg.search_value == ""


def test_not_in_project_uploaded_once(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    pg = _FakePage(upload_adds_label=True)
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)

    url = b.prepare_editor(clip, inp_dir)
    assert "/edit/" in url
    assert pg.uploads == ["real_part2.mp4"]
    assert pg.search_value == ""


def test_text_match_without_label_triggers_upload(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    pg = _FakePage(text_only={"real_part2"}, upload_adds_label=True)
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)

    url = b.prepare_editor(clip, inp_dir)
    assert "/edit/" in url
    assert pg.uploads == ["real_part2.mp4"]


def test_tile_not_found_raises_with_mp4_labels_and_clears_search_no_paid_click(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    labels = [f"other_{i}.mp4" for i in range(25)]
    pg = _FakePage(all_mp4_labels=labels, upload_adds_label=False)
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)

    # Simulate tile still missing after upload
    orig_find = b.find_tile
    pg_upload_done = [False]

    def _find_missing(page, label, timeout_s=20):
        # Exercise real find_tile so search is filled & cleared on failure.
        return orig_find(page, label, timeout_s=1)

    b.find_tile = _find_missing  # type: ignore[method-assign]
    pg._on_upload_click = lambda: pg_upload_done.__setitem__(0, True)

    with pytest.raises(RuntimeError) as exc_info:
        b.prepare_editor(clip, inp_dir)
    # Either upload timeout (no loose match) or clip tile not found; either way search cleared and no click.
    assert "real_part2.mp4" in str(exc_info.value)
    assert pg.search_value == ""
    assert pg.mouse_clicks == []

    # Direct find_tile failure path + mp4 label cap of 20
    pg2 = _FakePage(all_mp4_labels=labels)
    b2 = _pw_backend(pg2)
    assert b2.find_tile(pg2, "real_part2.mp4", timeout_s=1) is None
    assert pg2.search_fills == ["real_part2", ""]
    assert len(b2._mp4_tile_labels(pg2, limit=20)) == 20


def test_click_without_edit_url_raises(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    pg = _FakePage(on_screen_labels={"real_part2.mp4"}, click_enters_editor=False)
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)

    with pytest.raises(RuntimeError, match="did not enter editor"):
        b.prepare_editor(clip, inp_dir)


def test_edit_url_validation() -> None:
    good = flow_edit.parse_job_dict({
        "clips": [{
            "input": "in_1.mp4",
            "input_sha256": SYNTH_SHA,
            "output": "out_1.mp4",
            "prompt": "test",
            "project_id": SYNTH_PROJECT,
            "edit_url": GOOD_EDIT_URL,
        }]
    })
    assert good.clips[0].edit_url == GOOD_EDIT_URL
    assert good.clips[0].edit_id == EDIT_UUID

    bad_urls = [
        f"https://flow.google.com/project/other-proj/edit/{EDIT_UUID}",
        GOOD_EDIT_URL + "?foo=1",
        GOOD_EDIT_URL + "#bar",
        f"https://evil.example.com/project/{SYNTH_PROJECT}/edit/{EDIT_UUID}",
        f"https://flow.google.com/project/{SYNTH_PROJECT}/edit/not-a-uuid",
    ]
    for bad in bad_urls:
        with pytest.raises(ValueError):
            flow_edit.parse_job_dict({
                "clips": [{
                    "input": "in_1.mp4",
                    "input_sha256": SYNTH_SHA,
                    "output": "out_1.mp4",
                    "prompt": "test",
                    "project_id": SYNTH_PROJECT,
                    "edit_url": bad,
                }]
            })


def test_edit_url_skips_search_and_upload_and_checks_sha_and_url(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    pg = _FakePage()
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT, edit_url=GOOD_EDIT_URL)

    url = b.prepare_editor(clip, inp_dir)
    assert url == GOOD_EDIT_URL
    assert pg.gotos == [GOOD_EDIT_URL]
    assert pg.search_fills == []
    assert pg.uploads == []

    # Wrong sha256 still refused even with edit_url
    bad_clip = flow_edit.EditClip("real_part2.mp4", "0" * 64, "out_1.mp4", "prompt", SYNTH_PROJECT, edit_url=GOOD_EDIT_URL)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        b.prepare_editor(bad_clip, inp_dir)

    # Redirect away from edit_id stops with error
    pg_redir = _FakePage(redirect_url=f"https://flow.google.com/project/{SYNTH_PROJECT}")
    b_redir = _pw_backend(pg_redir)
    with pytest.raises(RuntimeError, match="did not stay"):
        b_redir.prepare_editor(clip, inp_dir)


def test_card_main_refuses_bad_edit_url_before_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow_edit_card, "WORK_ROOT", tmp_path)
    job_file = tmp_path / "bad_edit_url.json"
    job_bytes = json.dumps({
        "clips": [{
            "input": "in_1.mp4",
            "input_sha256": SYNTH_SHA,
            "output": "out_1.mp4",
            "prompt": "test prompt",
            "project_id": SYNTH_PROJECT,
            "edit_url": f"https://flow.google.com/project/other-proj/edit/{EDIT_UUID}",
        }]
    }).encode("utf-8")
    job_file.write_bytes(job_bytes)
    live_ledger = tmp_path / "credit-ledger.jsonl"
    live_ledger.write_text("", encoding="utf-8")

    rc = flow_edit_card.main([
        "--max-credits", "20",
        "--job", str(job_file),
        "--job-sha256", hashlib.sha256(job_bytes).hexdigest(),
        "--ledger", str(tmp_path / "ledger.jsonl"),
        "--dest", str(tmp_path / "dest"),
        "--channel", "ch1",
        "--purpose", "test",
        "--task", "t1",
        "--who", "cto-test",
    ], live_path=live_ledger)
    assert rc == 4


def test_label_with_extra_words_matches_and_near_misses_do_not(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    # Real Flow tile carries stem "real_part2" (no extension), found after clicking search button.
    pg = _FakePage(off_screen_labels={"real_part2"})
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)
    url = b.prepare_editor(clip, inp_dir)
    assert "/edit/" in url
    assert pg.uploads == []
    assert pg.search_button_clicks == 1
    assert pg.search_value == ""

    # Two matching tiles MUST raise RuntimeError naming count (never pick first).
    pg_dup = _FakePage(tile_labels=["real_part2", "real_part2"])
    b_dup = _pw_backend(pg_dup)
    with pytest.raises(RuntimeError, match="count=2"):
        b_dup.prepare_editor(clip, inp_dir)

    # Deleted / empty edit page (no prompt box) MUST raise before typing or pricing.
    pg_empty = _FakePage(has_prompt_box=False, body_text="")
    b_empty = _pw_backend(pg_empty)
    clip_url = flow_edit.EditClip(
        "real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT, edit_url=GOOD_EDIT_URL
    )
    with pytest.raises(RuntimeError, match="edit page is empty"):
        b_empty.prepare_editor(clip_url, inp_dir)

    # type_prompt uses the exact prompt box locator, never a broad .last selector.
    pg_tp = _FakePage(has_prompt_box=True)
    b_tp = _pw_backend(pg_tp)
    b_tp.type_prompt(clip)
    assert pg_tp.prompt_clicks == 1
    assert pg_tp.prompt_text == "prompt"


def test_search_box_missing_raises_and_does_not_upload(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    pg = _FakePage(search_raises=RuntimeError("search input missing"))
    b = _pw_backend(pg)
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)

    with pytest.raises(RuntimeError, match="search input missing"):
        b.prepare_editor(clip, inp_dir)
    assert pg.uploads == []
    assert pg.mouse_clicks == []


def test_full_name_as_text_without_tile_raises_and_does_not_upload(tmp_path: Path) -> None:
    inp_dir, sha = _make_input_file(tmp_path, "real_part2.mp4")
    pg = _FakePage(
        all_mp4_labels=["other_1.mp4", "other_2.mp4"],
        body_text="00:05 ready real_part2.mp4",
    )
    b = _pw_backend(pg)
    orig_find = b.find_tile
    b.find_tile = lambda page, label, timeout_s=20: orig_find(page, label, timeout_s=1)  # type: ignore[method-assign]
    clip = flow_edit.EditClip("real_part2.mp4", sha, "out_1.mp4", "prompt", SYNTH_PROJECT)

    with pytest.raises(RuntimeError, match="clip tile not found") as exc_info:
        b.prepare_editor(clip, inp_dir)
    assert "real_part2.mp4" in str(exc_info.value)
    assert "other_1.mp4" in str(exc_info.value)
    assert pg.uploads == []
    assert pg.search_value == ""
    assert pg.mouse_clicks == []




