#!/usr/bin/env python3
"""Batch Veo 3.1 video on Champa using an authorized local Chrome CDP session.

CSV columns: clip_id,prompt,reference (optional image, relative to the CSV).
Default dry-run is offline. --quote reads the enabled price without submitting.
Frame quotes require the approved --manifest-sha256.
Frame batches cannot fire until the live composer exposes a verifiable price
for the attached Frame. Reuse the same output directory to resume a batch.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

# Run Inbox's Mac executor copies only this entrypoint to the peer.
COMPOSER_URL = "https://champa.io/"


class Refused(Exception):
    """A guard stopped the batch before a new submission."""


@contextmanager
def ledger_lock(out):
    out.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(out / ".veo_runner_lock.sqlite3", timeout=0)
    try:
        try:
            connection.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            raise Refused("cannot lock the output directory for this batch") from error
        yield
    finally:
        connection.close()


def spend_cap(text):
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("credit cap must be finite and nonnegative")
    return value


MODEL = "Google Veo 3.1"
FRAME_PRICE_UNVERIFIED = "Champa does not expose a verified post-attachment Frame price"
MARKER_PREFIX = "Production ID (metadata only; never render): "
MARKER_LENGTH = 32
OUTPUT_SIGNATURES = (b"ftyp", b"moov", b"mdat")


@dataclass(frozen=True)
class Shot:
    clip_id: str
    prompt: str
    reference: Path | None
    frame_hash: str | None


def load_batch(path, settings):
    shots = {}
    prompts = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"clip_id", "prompt"}.issubset(reader.fieldnames or ()):
            raise ValueError("CSV requires clip_id and prompt")
        for row in reader:
            clip_id = (row["clip_id"] or "").strip()
            prompt = (row["prompt"] or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", clip_id) or clip_id in shots:
                raise ValueError("clip_id must be unique and safe for a filename")
            max_prompt_length = 2000 - len(MARKER_PREFIX) - MARKER_LENGTH - 1
            if not prompt or len(prompt) > max_prompt_length or prompt in prompts:
                raise ValueError(f"prompts must be unique and 1–{max_prompt_length} characters")
            relative = (row.get("reference") or "").strip()
            reference = (path.parent / relative).resolve(strict=True) if relative else None
            if reference and (not reference.is_file() or reference.suffix.lower() not in
                              {".png", ".jpg", ".jpeg", ".webp"}):
                raise ValueError(f"{clip_id}: expected a PNG, JPEG or WebP Frame")
            frame_hash = hashlib.sha256(reference.read_bytes()).hexdigest() if reference else None
            shots[clip_id] = Shot(clip_id, prompt, reference, frame_hash)
            prompts.add(prompt)
    if not shots:
        raise ValueError("CSV contains no shots")
    fingerprint = json.dumps([settings, [(s.clip_id, s.prompt, s.frame_hash) for s in shots.values()]],
                             ensure_ascii=False, separators=(",", ":"))
    return shots, hashlib.sha256(fingerprint.encode()).hexdigest()


def paid_price(label):
    match = re.fullmatch(r"สร้าง\s*(?:⚡\s*)?([1-9][0-9]*)", label.strip())
    if not match:
        raise Refused("unrecognized paid price on the Create button")
    return int(match[1])


class BatchLedger:
    def __init__(self, db, digest):
        self.db = db
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS batch (id INTEGER PRIMARY KEY CHECK (id = 1), hash TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS jobs (clip_id TEXT PRIMARY KEY, price INTEGER NOT NULL, "
                       "state TEXT NOT NULL CHECK (state IN ('reserved', 'accepted', 'done')))")
            db.execute("INSERT OR IGNORE INTO batch VALUES (1, ?)", (digest,))
        if db.execute("SELECT hash FROM batch").fetchone() != (digest,):
            raise Refused("output directory belongs to a different manifest")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS history_identity (id INTEGER PRIMARY KEY CHECK (id = 1), nonce TEXT NOT NULL)")
            identity = db.execute("SELECT nonce FROM history_identity").fetchone()
            if identity is None:
                if db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone():
                    raise Refused("existing jobs predate history IDs; reconcile their results in Champa")
                identity = (secrets.token_hex(16),)
                db.execute("INSERT INTO history_identity VALUES (1, ?)", identity)
        self.nonce = identity[0]

    def identify(self, shot):
        marker = hashlib.sha256(f"{self.nonce}:{shot.clip_id}".encode()).hexdigest()[:MARKER_LENGTH]
        return replace(shot, prompt=f"{shot.prompt}\n{MARKER_PREFIX}{marker}")

    def jobs(self):
        return {name: (price, state) for name, price, state in self.db.execute("SELECT * FROM jobs")}

    def reserve(self, name, price):
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES (?, ?, 'reserved')", (name, price))

    def update(self, name, state):
        with self.db:
            self.db.execute("UPDATE jobs SET state = ? WHERE clip_id = ?", (state, name))


class VeoPage:
    def __init__(self, page):
        self.page = page

    def close(self):
        self.page.close()

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def balance(self):
        from playwright.sync_api import expect

        balance_button = self.button("จำปาและการใช้งาน")
        number = re.compile(r"^\s*(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*$")
        try:
            expect(balance_button).to_have_text(number, timeout=8000, use_inner_text=True)
        except AssertionError as error:
            raise ValueError("unreadable credit balance in the authenticated composer") from error
        text = balance_button.inner_text(timeout=2000).strip()
        if not number.fullmatch(text):
            raise ValueError("credit balance changed while reading it")
        return int(text.replace(",", ""))

    def select(self, pattern, value):
        buttons = self.page.locator("button:visible")
        control = buttons.filter(has_text=pattern)
        if control.inner_text().strip() != value:
            control.click()
            buttons.filter(has_text=re.compile(rf"^\s*{re.escape(value)}\s*$")).click()
        if control.inner_text().strip() != value:
            raise ValueError(f"setting did not read back: {value}")

    def select_option(self, attribute, value):
        from playwright.sync_api import expect

        button = self.page.locator(f'button[{attribute}="true"]:visible')
        if button.inner_text().strip() != value:
            button.click()
            choices = self.page.locator(f"button:not([{attribute}]):visible")
            choices.filter(has_text=re.compile(rf"^\s*{re.escape(value)}\s*$")).click()
            expect(button).to_have_text(value, timeout=5000)
            self.page.keyboard.press("Escape")
        expect(button).to_have_text(value, timeout=5000)

    def prepare(self, shot, settings, *, frame_quote=False):
        # A fresh composer for each shot prevents stale Frame attachments and settings.
        self.page.goto(COMPOSER_URL, wait_until="domcontentloaded")
        self.button("วิดีโอ").wait_for(timeout=10000)
        self.balance()
        for label in ("วิดีโอ", "Frame"):
            tab = self.button(label)
            tab.click()
            tab.locator("span.absolute").wait_for(state="attached", timeout=5000)
        self.select(re.compile(r"(Veo|Seedance|Grok|Kling|Luma|Hailuo|MiniMax|Wan)", re.I), MODEL)
        tier = self.page.locator("button:visible").filter(
            has_text=re.compile(rf'^\s*{re.escape(settings["tier"])}\s*$', re.I))
        if "shadow-sm" not in (tier.get_attribute("class") or "").split():
            tier.click()
        if "shadow-sm" not in (tier.get_attribute("class") or "").split():
            raise ValueError("Veo quality tier did not read back")
        self.select_option("data-ratio-button", settings["ratio"])
        self.select_option("data-duration-button", settings["duration"])
        self.select(re.compile(r"^\d+p$"), settings["resolution"])
        if shot.reference:
            content = shot.reference.read_bytes()
            if hashlib.sha256(content).hexdigest() != shot.frame_hash:
                raise Refused("Frame changed after the manifest was read")
            mime_types = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
            with self.page.expect_file_chooser(timeout=8000) as pending:
                self.page.locator('button[title="Attach image"]:visible').click()
            pending.value.set_files({"name": shot.reference.name, "buffer": content,
                                     "mimeType": mime_types[shot.reference.suffix.lower()]})
            self.page.locator('img[src^="blob:"]:visible, img[src^="data:image/"]:visible').first.wait_for(timeout=10000)
            # The displayed quote can be reported without spending. It does not
            # establish that a Frame's actual charge is fixed at that amount.
            if not frame_quote:
                raise Refused(FRAME_PRICE_UNVERIFIED)
            self.page.wait_for_function("""() => Array.from(document.images).some(
                img => /^(blob|data):/.test(img.src) && img.complete && img.naturalWidth > 0
            )""", timeout=8000)
            self.button("Remove image").wait_for(timeout=8000)
        from playwright.sync_api import expect

        self.page.locator("textarea:visible").fill(shot.prompt)
        expect(self.submit_button).to_be_enabled(timeout=8000)
        return self.read_quote()

    @property
    def submit_button(self):
        return self.page.locator('button[aria-label="สร้าง"]:visible')

    def read_quote(self):
        if self.submit_button.count() != 1 or not self.submit_button.is_enabled():
            raise ValueError("Create button missing, ambiguous or disabled")
        return paid_price(self.submit_button.inner_text())

    def submit(self, price):
        # The locator itself must still match the reserved price when it receives the click.
        self.submit_button.filter(has_text=re.compile(rf"^\s*สร้าง\s*(?:⚡\s*)?{price}\s*$")).click(timeout=3000)

    def charge_received(self, before, price):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                after = self.balance()
            except ValueError:
                continue
            if after == before - price:
                return True
            if after != before:
                return False
            self.page.wait_for_timeout(500)
        return False

    def show_history(self):
        # The live Create feed includes the newest jobs and their exact submitted
        # prompts. The separate History view can hide the result while populating.
        self.page.goto(COMPOSER_URL, wait_until="domcontentloaded")
        self.button("วิดีโอ").wait_for(timeout=10000)

    def save_result(self, shot, destination):
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        prompt = self.page.get_by_text(shot.prompt, exact=True)
        try:
            prompt.first.wait_for(state="visible", timeout=7000)
        except PlaywrightTimeout:
            return False
        if prompt.count() != 1:
            return False
        card = prompt.locator('xpath=./ancestor::*[.//button[@aria-label="Play"]][1]')
        more = card.get_by_role("button", name="เพิ่มเติม", exact=True)
        if more.count() != 1:
            return False
        more.click()
        try:
            download = self.page.get_by_text("ดาวน์โหลด", exact=True).locator("visible=true")
            if download.count() != 1:
                return False
            temporary = destination.with_suffix(".mp4.partial")
            try:
                with self.page.expect_download(timeout=15000) as pending:
                    download.click()
                pending.value.save_as(temporary)
                with temporary.open("rb") as stream:
                    if stream.read(8)[4:] not in OUTPUT_SIGNATURES:
                        raise ValueError(f"{shot.clip_id}: downloaded result is not an MP4")
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
        finally:
            self.page.keyboard.press("Escape")
        return True


def connect(endpoint):
    from playwright.sync_api import sync_playwright

    url = urlparse(endpoint)
    if url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1") or url.username:
        raise ValueError("use an authorized, local Chrome CDP endpoint")
    controller = sync_playwright().start()
    adapter = None
    try:
        browser = controller.chromium.connect_over_cdp(endpoint, timeout=5000)
        contexts = [c for c in browser.contexts if any(urlparse(p.url).hostname == "champa.io" for p in c.pages)]
        if not contexts and len(browser.contexts) == 1:
            context = browser.contexts[0]
            if all(not urlparse(page.url).hostname for page in context.pages):
                contexts = [context]
        if len(contexts) != 1:
            raise ValueError("one authorized Chrome context with a Champa tab is required")
        adapter = VeoPage(contexts[0].new_page())
        adapter.page.goto(COMPOSER_URL, wait_until="domcontentloaded")
        adapter.button("วิดีโอ").wait_for(timeout=8000)
        adapter.balance()
        return adapter, (controller, browser)
    except BaseException:
        disconnect(adapter, controller)
        raise


def disconnect(adapter, controller):
    try:
        if adapter:
            adapter.close()
    finally:
        controller.stop()


def valid_mypasakon_clip(path):
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,nb_frames,nb_read_frames,duration",
             "-of", "json", str(path)],
            capture_output=True, check=False, timeout=25,
        )
        if result.returncode or result.stderr:
            return False
        streams = json.loads(result.stdout)["streams"]
        if len(streams) != 1:
            return False
        stream = streams[0]
        return (
            (stream["width"], stream["height"]) == (720, 1280)
            and 5.85 <= float(stream["duration"]) <= 6.15
            and int(stream["nb_read_frames"]) == int(stream["nb_frames"]) >= 140
        )
    except (OSError, KeyError, TypeError, ValueError, subprocess.TimeoutExpired):
        return False


def harvest(adapter, ledger, shots, out, *, verify_mypasakon=False):
    adapter.show_history()
    for name, (_, state) in ledger.jobs().items():
        if state == "done":
            continue
        dest = out / f"{name}.mp4"
        if adapter.save_result(shots[name], dest):
            if verify_mypasakon and not valid_mypasakon_clip(dest):
                print(f"Downloaded {name} did not decode; only its download may be retried", flush=True)
                continue
            ledger.update(name, "done")
            print(f"DONE {name}", flush=True)


def run_batch(args, adapter, shots, settings, ledger):
    if args.finish_approved:
        pilot = args.out / "01_Cash_In_Hand.mp4"
        if ledger.jobs().get("01_Cash_In_Hand") != (7, "done") or not valid_mypasakon_clip(pilot):
            raise Refused("the first pilot must be downloaded and verified before finishing the batch")
    shots = {name: ledger.identify(shot) for name, shot in shots.items()}
    submit_batch = args.fire or args.finish_approved
    verify_clips = args.finish_approved or (
        args.harvest and len(shots) == 10 and next(iter(shots)) == "01_Cash_In_Hand"
    )
    batch_cap = args.max_credits + 7 if args.finish_approved else args.max_credits
    deadline = time.monotonic() + args.wait_seconds
    while True:
        jobs = ledger.jobs()
        if args.harvest or (jobs and args.wait_seconds):
            harvest(adapter, ledger, shots, args.out, verify_mypasakon=verify_clips)
            jobs = ledger.jobs()
        if submit_batch:
            uncertain = [name for name, (_, state) in jobs.items() if state == "reserved"]
            if uncertain:
                raise Refused(f"unconfirmed submission, check Champa history: {', '.join(uncertain)}")
            spent = sum(price for price, _ in jobs.values())
            slots = args.max_jobs - sum(state != "done" for _, state in jobs.values())
            for shot in [s for s in shots.values() if s.clip_id not in jobs][:max(0, slots)]:
                if args.finish_approved:
                    price = adapter.prepare(shot, settings, frame_quote=True)
                    if price != 7 or adapter.read_quote() != 7:
                        raise Refused(f"{shot.clip_id}: current Frame price is not exactly 7")
                else:
                    price = adapter.prepare(shot, settings)
                before = adapter.balance()
                if spent + price > batch_cap or price > before:
                    raise Refused(f"{shot.clip_id}: price {price} exceeds remaining cap or balance")
                ledger.reserve(shot.clip_id, price)
                adapter.submit(price)
                if not adapter.charge_received(before, price):
                    raise Refused(f"{shot.clip_id}: charge unconfirmed; inspect history before retrying")
                ledger.update(shot.clip_id, "accepted")
                spent += price
                print(f"QUEUED {shot.clip_id} at {price} credits; batch reserved {spent}", flush=True)
        jobs = ledger.jobs()
        remaining = sum(state != "done" for _, state in jobs.values())
        if submit_batch:
            remaining += len(shots) - len(jobs)
        if not remaining:
            return 0
        if not args.wait_seconds or time.monotonic() >= deadline:
            print(f"Pending {remaining}; resume with the same manifest and output directory", flush=True)
            return 5
        time.sleep(min(10, max(0, deadline - time.monotonic())))


def run_frame_pilot(adapter, ledger, shots, settings):
    """Submit the approved first frame once, and verify its actual debit."""
    if ledger.jobs():
        raise Refused("pilot already attempted; verify Champa history before any further work")
    shot = ledger.identify(next(iter(shots.values())))
    price = adapter.prepare(shot, settings, frame_quote=True)
    if price != 7:
        raise Refused(f"pilot quote is {price}; expected exactly 7")
    before = adapter.balance()
    if before < price or adapter.read_quote() != price:
        raise Refused("pilot price changed or balance is insufficient")
    ledger.reserve(shot.clip_id, price)
    adapter.submit(price)
    if not adapter.charge_received(before, price):
        raise Refused("pilot charge did not match 7; reconcile before any further work")
    ledger.update(shot.clip_id, "accepted")
    print(f"PILOT {shot.clip_id}: charge {price}; balance {before} -> {before - price}", flush=True)
    return 0


def main(argv=None, adapter=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--prompts", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cdp", default="http://127.0.0.1:9280")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--max-credits", type=spend_cap)
    parser.add_argument("--max-jobs", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--wait-seconds", type=int, default=0)
    parser.add_argument("--tier", choices=("Lite", "Fast", "Quality"), default="Lite")
    parser.add_argument("--ratio", choices=("9:16", "16:9"), default="9:16")
    parser.add_argument("--duration", choices=("4s", "6s", "8s"), default="6s")
    parser.add_argument("--resolution", choices=("720p", "1080p"), default="720p")
    mode = parser.add_mutually_exclusive_group()
    for flag in ("--dry-run", "--quote", "--fire", "--harvest", "--pilot", "--finish-approved"):
        mode.add_argument(flag, action="store_true")
    resources = None
    try:
        args = parser.parse_args(argv)
        if args.wait_seconds < 0:
            raise ValueError("--wait-seconds must be nonnegative")
        settings = {name: getattr(args, name) for name in ("tier", "ratio", "duration", "resolution")}
        shots, digest = load_batch(args.prompts, settings)
        if args.quote and (args.manifest_sha256 or any(shot.reference for shot in shots.values())):
            if args.manifest_sha256 != digest:
                raise ValueError("Frame quote needs the exact approved --manifest-sha256")
        if (args.pilot or args.finish_approved) and (
            args.max_credits != (63 if args.finish_approved else 7) or args.manifest_sha256 != digest
            or len(shots) != 10 or not all(s.reference for s in shots.values())
            or next(iter(shots)) != "01_Cash_In_Hand"
            or settings != dict(tier="Lite", ratio="9:16", duration="6s", resolution="720p")
        ):
            raise ValueError("MYPASAKON paid run requires the approved manifest and exact cap")
        if args.fire and (args.max_credits is None or args.manifest_sha256 != digest):
            raise ValueError("--fire needs --max-credits and the exact --manifest-sha256 from --quote")
    except SystemExit as error:
        return error.code
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"MANIFEST {digest}; {len(shots)} shots", flush=True)
    if not (args.quote or args.fire or args.harvest or args.pilot or args.finish_approved):
        for shot in shots.values():
            print(f"PLAN {shot.clip_id} {'Frame' if shot.reference else 'text'}")
        return 0
    try:
        if args.fire and any(shot.reference for shot in shots.values()):
            raise Refused(FRAME_PRICE_UNVERIFIED)
        if adapter is None:
            adapter, resources = connect(args.cdp)
        if args.quote:
            total = 0
            for shot in shots.values():
                if shot.reference:
                    price = adapter.prepare(shot, settings, frame_quote=True)
                else:
                    price = adapter.prepare(shot, settings)
                total += price
                print(f"QUOTE {shot.clip_id} {price}", flush=True)
            print(f"TOTAL {total}; available {adapter.balance()}", flush=True)
            return 0
        with ledger_lock(args.out):
            db = sqlite3.connect(args.out / "veo_queue.sqlite3")
            try:
                ledger = BatchLedger(db, digest)
                if args.pilot:
                    return run_frame_pilot(adapter, ledger, shots, settings)
                return run_batch(args, adapter, shots, settings, ledger)
            finally:
                db.close()
    except Refused as error:
        print(error, file=sys.stderr)
        return 3
    except ValueError as error:
        print(error, file=sys.stderr)
        return 4
    except Exception as error:
        # Playwright exceptions can contain account URLs or locator inputs.
        print(f"Champa session or page error ({type(error).__name__})", file=sys.stderr)
        return 4
    finally:
        if resources:
            disconnect(adapter, resources[0])


if __name__ == "__main__":
    from importlib.util import find_spec

    # The Mac peer starts with system Python. Reuse the installed project interpreter
    # for Playwright without changing the entrypoint or depending on a checkout import.
    venv = Path.home() / "MoonieXHQ/Agents/Core/.venv"
    python = venv / "bin/python"
    if (set(sys.argv[1:]) & {"--quote", "--fire", "--harvest", "--pilot", "--finish-approved"}
            and find_spec("playwright") is None and python.is_file()
            and Path(sys.prefix) != venv):
        os.execv(python, [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])
    raise SystemExit(main())
