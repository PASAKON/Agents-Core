"""tools/elevenlabs_voice_design.py: capped Voice Design spend tool (offline)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import urllib.error
from pathlib import Path

import pytest

from tools import elevenlabs_tts as el
from tools import elevenlabs_voice_design as vd

KEY = "sk_fake_key_for_tests"
DESC = "A calm middle-aged man with a steady, warm voice."


def spec(n=2, chars=120, **over):
    return {"model_id": "eleven_ttv_v3",
            "auditions": [{"id": f"v{i}", "voice_description": DESC, "text": "ก" * chars, **over} for i in range(n)]}


class Resp:
    def __init__(self, body, cost="120"):
        self._b, self.headers = io.BytesIO(body), {"character-cost": cost}

    def read(self, n=-1):
        return self._b.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def answer(audio=b"mp3"):
    clip = {"audio_base_64": base64.b64encode(audio).decode(), "generated_voice_id": "a" * 20,
            "media_type": "audio/mpeg", "duration_secs": 9.5, "language": "th"}
    return json.dumps({"previews": [clip] * 3, "text": "x"}).encode()


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(el, "WORK", tmp_path)
    monkeypatch.setattr(el, "_open_spend_reservation", lambda *a, **k: None)
    monkeypatch.setenv(el.KEY_NAME, KEY)
    calls = []

    def go(job, *extra, cap="3000", reply=None, sha=None):
        path = tmp_path / "spec.json"
        path.write_text(json.dumps(job), encoding="utf-8")

        def http(req, timeout):
            calls.append(req)
            return reply(len(calls)) if reply else Resp(answer())
        monkeypatch.setattr(el, "_http_open", http)
        return vd.main(["--job", str(path), "--job-sha256", sha or hashlib.sha256(path.read_bytes()).hexdigest(),
                        "--out-dir", str(tmp_path / "out"), "--max-credits", cap, *extra])
    go.calls, go.out = calls, tmp_path / "out"
    return go


def test_the_tool_is_declared_with_its_cap_flag():
    lines = (Path(vd.__file__).parent.parent / "config/spend-tools.txt").read_text(encoding="utf-8").splitlines()
    assert "tools/elevenlabs_voice_design.py --max-credits" in lines
    assert vd._build_parser().allow_abbrev is False


def test_saves_three_clips_and_the_voice_ids_and_a_rerun_sends_nothing(run):
    assert run(spec(1)) == el.EXIT_OK
    meta = json.loads((run.out / "v0.json").read_text())
    assert [p["file"] for p in meta["previews"]] == ["v0_p1.mp3", "v0_p2.mp3", "v0_p3.mp3"]
    assert meta["previews"][0]["generated_voice_id"] == "a" * 20
    assert (run.out / "v0_p3.mp3").read_bytes() == b"mp3"
    assert run(spec(1)) == el.EXIT_OK and len(run.calls) == 1


def test_the_request_carries_only_text_fields_and_the_key_is_not_a_redirectable_header(run):
    run(spec(1, seed=7))
    req = run.calls[0]
    assert set(json.loads(req.data)) == {"model_id", "voice_description", "text", "seed"}
    assert req.full_url.startswith("https://api.elevenlabs.io/v1/text-to-voice/design")
    assert KEY not in str(req.headers) and KEY in req.unredirected_hdrs.values()


def test_stops_before_the_cap_and_counts_what_the_ledger_already_holds(run):
    assert run(spec(3), cap="250") == el.EXIT_CAP
    assert len(run.calls) == 2


def test_a_higher_reported_cost_counts_against_the_cap(run):
    assert run(spec(2), cap="400", reply=lambda n: Resp(answer(), cost="360")) == el.EXIT_CAP
    assert len(run.calls) == 1


def test_dry_run_calls_nothing_and_writes_nothing(run, capsys):
    assert run(spec(2), "--dry-run") == el.EXIT_OK
    assert "total 240 of 3000" in capsys.readouterr().out
    assert not run.calls and not run.out.exists()


def test_a_lost_call_is_never_sent_twice(run):
    def lost(n):
        raise TimeoutError("gone")
    assert run(spec(1), reply=lost) == el.EXIT_FAIL
    assert run(spec(1)) == el.EXIT_FAIL and len(run.calls) == 1


def test_a_refused_key_stops_the_job_and_is_not_printed(run, capsys):
    def refuse(n):
        raise urllib.error.HTTPError("u", 401, "no", {}, io.BytesIO(f"bad {KEY}".encode()))
    assert run(spec(2), reply=refuse) == el.EXIT_FAIL
    out = capsys.readouterr()
    assert len(run.calls) == 1 and KEY not in out.out + out.err


@pytest.mark.parametrize("body", [b"{}", b"no json", b'{"previews": []}',
                                  b'{"previews": [{"audio_base_64": "!!", "generated_voice_id": "aaaaaaaaaaaa"}]}'])
def test_an_unusable_answer_fails_and_saves_nothing(run, body):
    assert run(spec(1), reply=lambda n: Resp(body)) == el.EXIT_FAIL
    assert not (run.out / "v0.json").exists()


@pytest.mark.parametrize("job", [spec(1, chars=99), spec(1, chars=1001), spec(1, voice_description="short"),
                                 spec(1, seed=-1), spec(1, id="../x"), {**spec(1), "model_id": "other"}, spec(0), []])
def test_a_bad_job_is_refused_before_any_call(run, job):
    assert run(job) == el.EXIT_BAD and not run.calls


def test_a_changed_job_file_is_refused(run):
    assert run(spec(1), sha="0" * 64) == el.EXIT_BAD and not run.calls
