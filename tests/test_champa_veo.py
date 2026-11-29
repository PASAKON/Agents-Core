"""Tests of paid Veo preflight, credit handling and recovery, with no live submits."""
import base64
import csv
import os
import sqlite3
from pathlib import Path

import pytest

from scripts.champa import champa_veo as veo


def make_batch(tmp_path, with_frame):
    reference = tmp_path / "reference.png"
    reference.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jPecAAAAASUVORK5CYII="
    ))
    path = tmp_path / "shots.csv"
    with path.open("w", newline="") as stream:
        csv.writer(stream).writerows([
            ("clip_id", "prompt", "reference"),
            ("phone", "Move phone over walnut desk", reference.name if with_frame else ""),
            ("laptop", "Move hand away from laptop", ""),
        ])
    out = tmp_path / "out"
    settings = {"tier": "Lite", "ratio": "9:16", "duration": "6s", "resolution": "720p"}
    shots, digest = veo.load_batch(path, settings)
    return ["--prompts", str(path), "--out", str(out)], out, digest, shots


@pytest.fixture
def batch(tmp_path):
    return make_batch(tmp_path, with_frame=False)


@pytest.fixture
def frame_batch(tmp_path):
    return make_batch(tmp_path, with_frame=True)


class Composer:
    def __init__(self, prices=(7, 8), balance=100, catch_charge=True, finished=()):
        self.prices = iter(prices)
        self.remaining = balance
        self.catch_charge = catch_charge
        self.finished = set(finished)
        self.prepared = []
        self.submits = []
        self.lookups = []

    def prepare(self, shot, settings, *, frame_quote=False):
        self.prepared.append(shot)
        return next(self.prices)

    def balance(self):
        return self.remaining

    def submit(self, price):
        self.submits.append(price)
        self.remaining -= price

    def charge_received(self, before, price):
        return self.catch_charge and self.remaining == before - price

    def show_history(self):
        pass

    def save_result(self, shot, destination):
        self.lookups.append(shot.prompt)
        if shot.prompt not in self.finished:
            return False
        destination.write_bytes(b"test video")
        return True


def fire(args, digest, cap=15, *extra):
    return [*args, "--fire", "--manifest-sha256", digest, "--max-credits", str(cap), *extra]


def states(out):
    with sqlite3.connect(out / "veo_queue.sqlite3") as db:
        return db.execute("SELECT clip_id, price, state FROM jobs ORDER BY rowid").fetchall()


def test_text_quote_never_submits(batch, capsys):
    args, out, _, _ = batch
    fake = Composer()
    assert veo.main([*args, "--quote"], adapter=fake) == 0
    assert len(fake.prepared) == 2
    assert all(shot.reference is None for shot in fake.prepared)
    assert fake.submits == [] and not out.exists()
    assert "TOTAL 15; available 100" in capsys.readouterr().out



def test_frame_quote_never_submits(frame_batch, capsys):
    args, out, digest, _ = frame_batch
    fake = Composer()
    assert veo.main([*args, "--quote", "--manifest-sha256", digest], adapter=fake) == 0
    assert fake.prepared[0].reference is not None
    assert fake.submits == [] and not out.exists()
    assert "TOTAL 15; available 100" in capsys.readouterr().out


def test_changed_frame_manifest_stops_quote_before_browser_open(frame_batch, monkeypatch):
    args, out, digest, _ = frame_batch
    path = Path(args[1])
    path.write_text(path.read_text().replace("Move phone", "Move tablet"), encoding="utf-8")

    def connect_unexpected(endpoint):
        pytest.fail("changed manifest must not reach the browser or attach files")

    monkeypatch.setattr(veo, "connect", connect_unexpected)
    assert veo.main([*args, "--quote", "--manifest-sha256", digest]) == 2
    assert not out.exists()


def test_batch_cap_survives_resume(batch):
    args, out, digest, _ = batch
    first = Composer()
    assert veo.main(fire(args, digest, 14), adapter=first) == 3
    assert first.submits == [7]
    second = Composer(prices=(8,))
    assert veo.main(fire(args, digest, 14), adapter=second) == 3
    assert [shot.clip_id for shot in second.prepared] == ["laptop"]
    assert not second.submits
    assert states(out) == [("phone", 7, "accepted")]


def test_unconfirmed_submit_is_never_retried_and_can_be_harvested(batch):
    args, out, digest, _ = batch
    first = Composer(catch_charge=False)
    assert veo.main(fire(args, digest), adapter=first) == 3
    assert states(out) == [("phone", 7, "reserved")]
    resume = Composer()
    assert veo.main(fire(args, digest), adapter=resume) == 3
    assert not resume.prepared and not resume.submits
    sent_prompt = first.prepared[0].prompt
    old = Composer(finished=(sent_prompt.split("\n")[0],))
    assert veo.main([*args, "--harvest"], adapter=old) == 5
    assert old.lookups == [sent_prompt]
    assert states(out) == [("phone", 7, "reserved")]
    harvest = Composer(finished=(sent_prompt,))
    assert veo.main([*args, "--harvest"], adapter=harvest) == 0
    assert not harvest.submits
    assert (out / "phone.mp4").exists()
    assert states(out) == [("phone", 7, "done")]


def test_second_wave_reuses_ledger_and_queue_limit(batch):
    args, out, digest, _ = batch
    first = Composer()
    assert veo.main(fire(args, digest, 15, "--max-jobs", "1"), adapter=first) == 5
    assert first.submits == [7]
    assert veo.main([*args, "--harvest"], adapter=Composer(finished=(first.prepared[0].prompt,))) == 0
    second = Composer(prices=(8,))
    assert veo.main(fire(args, digest, 15, "--max-jobs", "1"), adapter=second) == 5
    assert second.submits == [8]
    assert states(out) == [("phone", 7, "done"), ("laptop", 8, "accepted")]


def test_modified_frame_rejected_before_any_browser_action(frame_batch):
    args, out, digest, shots = frame_batch
    shots["phone"].reference.write_bytes(b"changed")
    fake = Composer()
    assert veo.main(fire(args, digest), adapter=fake) == 2
    assert not fake.prepared and not fake.submits and not out.exists()


def test_insufficient_balance_prevents_reservation(batch):
    args, out, digest, _ = batch
    fake = Composer(balance=6)
    assert veo.main(fire(args, digest), adapter=fake) == 3
    assert not fake.submits and states(out) == []


def test_frame_batch_has_no_paid_path_without_verified_quote(frame_batch):
    args, out, digest, _ = frame_batch
    fake = Composer()
    assert veo.main(fire(args, digest), adapter=fake) == 3
    assert not fake.prepared and not fake.submits and not out.exists()


def test_history_id_is_stable_on_resume_and_unique_per_batch(batch, tmp_path):
    args, out, digest, shots = batch
    first = Composer(prices=(7,))
    assert veo.main(fire(args, digest, 15, "--max-jobs", "1"), adapter=first) == 5
    with sqlite3.connect(out / "veo_queue.sqlite3") as db:
        resume = veo.BatchLedger(db, digest)
        assert resume.identify(shots["phone"]).prompt == first.prepared[0].prompt
        assert resume.identify(shots["laptop"]).prompt != first.prepared[0].prompt
    with sqlite3.connect(tmp_path / "independent.sqlite3") as db:
        independent = veo.BatchLedger(db, digest)
        assert independent.identify(shots["phone"]).prompt != first.prepared[0].prompt


def test_legacy_ledger_without_history_markers_requires_review(batch):
    _, _, digest, _ = batch
    with sqlite3.connect(":memory:") as db:
        ledger = veo.BatchLedger(db, digest)
        ledger.reserve("phone", 7)
        with db:
            db.execute("DROP TABLE history_identity")
        with pytest.raises(veo.Refused, match="predate history IDs"):
            veo.BatchLedger(db, digest)


@pytest.mark.parametrize("bad", ["สร้าง", "สร้าง 0", "สร้าง 7.5", "ส่งเข้าคิว Unlimited 0", "สร้าง 7 12"])
def test_price_fail_closed(bad):
    with pytest.raises(veo.Refused):
        veo.paid_price(bad)


def test_batch_lock_refuses_second_writer(tmp_path):
    with veo.ledger_lock(tmp_path):
        with pytest.raises(veo.Refused, match="cannot lock"):
            with veo.ledger_lock(tmp_path):
                pytest.fail("simultaneous writer was admitted")


@pytest.mark.skipif(not os.environ.get("CHAMPA_TEST_CHROME"), reason="requires local Chrome")
def test_browser_composer_preview_does_not_authorize_delayed_frame_price(frame_batch):
    from playwright.sync_api import sync_playwright

    _, _, _, shots = frame_batch
    html = '''<button aria-label="จำปาและการใช้งาน">839</button>
    <button>วิดีโอ<span class="absolute"></span></button><button>Frame<span class="absolute"></span></button>
    <button>Google Veo 3.1</button><button class="shadow-sm" style="text-transform:capitalize">lite</button>
    <button data-ratio-button="true">9:16</button><button data-duration-button="true" id="duration" onclick="options.hidden=false">4s</button>
    <div id="options" hidden><button onclick="duration.textContent='6s';options.hidden=true">6s</button></div>
    <button>720p</button><button title="Attach image" onclick="document.querySelector('input[type=file]').click()">📎</button>
    <input type="file" id="frame" hidden onchange="const reader=new FileReader();reader.onload=()=>{document.querySelector('#preview').src=reader.result;document.querySelector('#preview').hidden=false;setTimeout(()=>{document.querySelector('#price').textContent='9'},1500)};reader.readAsDataURL(this.files[0])">
    <img id="preview" width="12" height="12" hidden><textarea oninput="document.querySelector('#create').disabled=!this.value"></textarea>
    <button aria-label="สร้าง" id="create" disabled onclick="this.dataset.clicked='yes'">สร้าง<span id="price">7</span></button>'''
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["CHAMPA_TEST_CHROME"])
        page = browser.new_page()
        page.route(veo.COMPOSER_URL, lambda route: route.fulfill(body=html, content_type="text/html; charset=utf-8"))
        adapter = veo.VeoPage(page)
        settings = {"tier": "Lite", "ratio": "9:16", "duration": "6s", "resolution": "720p"}
        with pytest.raises(veo.Refused, match="verified post-attachment Frame price"):
            adapter.prepare(shots["phone"], settings)
        assert page.locator("#preview").is_visible()
        assert adapter.submit_button.get_attribute("data-clicked") is None
        page.locator("#price:text-is('9')").wait_for(timeout=3000)
        assert adapter.prepare(shots["laptop"], settings) == 7
        with pytest.raises(Exception):
            adapter.submit(9)
        assert adapter.submit_button.get_attribute("data-clicked") is None
        browser.close()


def test_frame_pilot_refuses_changed_price_and_does_not_retry_unknown_charge(frame_batch, tmp_path):
    _, _, digest, shots = frame_batch
    settings = dict(tier="Lite", ratio="9:16", duration="6s", resolution="720p")
    with sqlite3.connect(tmp_path / "pilot.sqlite3") as db:
        ledger = veo.BatchLedger(db, digest)
        repriced = Composer(prices=(7,))
        repriced.read_quote = lambda: 14
        with pytest.raises(veo.Refused, match="price changed"):
            veo.run_frame_pilot(repriced, ledger, shots, settings)
        assert repriced.submits == [] and not ledger.jobs()

        uncertain = Composer(prices=(7,), catch_charge=False)
        uncertain.read_quote = lambda: 7
        with pytest.raises(veo.Refused, match="charge did not match"):
            veo.run_frame_pilot(uncertain, ledger, shots, settings)
        assert uncertain.submits == [7]
        assert ledger.jobs() == {"phone": (7, "reserved")}

        with pytest.raises(veo.Refused, match="already attempted"):
            veo.run_frame_pilot(uncertain, ledger, shots, settings)
        assert uncertain.submits == [7]


def test_finish_waits_for_pilot_and_reserves_once(frame_batch, tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    _, _, digest, original = frame_batch
    shots = {
        "01_Cash_In_Hand": replace(original["phone"], clip_id="01_Cash_In_Hand"),
        "02_Next": replace(original["laptop"], clip_id="02_Next"),
    }
    settings = dict(tier="Lite", ratio="9:16", duration="6s", resolution="720p")
    args = SimpleNamespace(out=tmp_path, finish_approved=True, fire=False, harvest=False,
                           wait_seconds=0, max_jobs=1, max_credits=63)
    fake = Composer(prices=(7, 7))
    fake.read_quote = lambda: 7
    with sqlite3.connect(tmp_path / "continuation.sqlite3") as db:
        ledger = veo.BatchLedger(db, digest)
        ledger.reserve("01_Cash_In_Hand", 7)
        ledger.update("01_Cash_In_Hand", "accepted")
        with pytest.raises(veo.Refused, match="first pilot must be downloaded"):
            veo.run_batch(args, fake, shots, settings, ledger)
        assert fake.submits == []

        pilot = tmp_path / "01_Cash_In_Hand.mp4"
        pilot.touch()
        ledger.update("01_Cash_In_Hand", "done")
        with pytest.raises(veo.Refused, match="first pilot must be downloaded"):
            veo.run_batch(args, fake, shots, settings, ledger)
        assert fake.submits == []
        pilot.write_bytes(b"test video")
        monkeypatch.setattr(veo, "valid_mypasakon_clip", lambda path: path.stat().st_size > 0)
        fake.read_quote = lambda: 14
        with pytest.raises(veo.Refused, match="price is not exactly 7"):
            veo.run_batch(args, fake, shots, settings, ledger)
        assert fake.submits == []

        fake.read_quote = lambda: 7
        assert veo.run_batch(args, fake, shots, settings, ledger) == 5
        assert fake.submits == [7]
        assert ledger.jobs()["02_Next"] == (7, "accepted")
        assert veo.run_batch(args, fake, shots, settings, ledger) == 5
        assert fake.submits == [7]
