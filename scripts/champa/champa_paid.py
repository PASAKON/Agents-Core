"""Paid Champa submit, Veo 3.1 Quality 9:16 8s 720p. Stops on any mismatch. Never submits a clip twice."""
import argparse, json, os, re, sys, time
from pathlib import Path
os.chdir(Path.home() / "MoonieXHQ/Agents/Core")  # a script card runs without --cwd
try:
    import playwright  # noqa: F401
except ImportError:
    venv = os.path.abspath(".venv/bin/python")
    os.execv(venv, [venv, os.path.abspath(__file__), *sys.argv[1:]])
sys.path.insert(0, "scripts/champa")
from champa_fire import connect_over_cdp, verify_settings

PRICE = 55
SHOTS = [('EP0_01_EXCH-COUNTER_CU', "Close-up of a currency exchange counter with a brass-framed blank rate board behind glass; a hand slides a few generic banknotes under the glass window. Movement: the notes slide across the counter. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('EP0_03_GOLD-BAR-SCALE_CU', "Single gold bar on a brass balance scale on a walnut table, dark library behind. Movement: the scale pans settle and come to rest. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D2_02_DESK-CLOCK_CU', "Brass desk clock with a plain dial (no numerals), walnut desk, warm lamp. Movement: the minute hand sweeps steadily. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D3_01_KEY-LOCK_CU', "A brass key and an ornate small lock box on walnut, warm amber light. Movement: a hand inserts the key and turns it a quarter. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D4_01_SEALED-JAR_CU', "A glass jar of brass practice tokens sealed with a brass padlock on a walnut desk, warm light. Movement: a hand tries the lid and it does not open. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D5_02_LEVER-LIFT_CU', "A brass lever with a small weight at one end lifting a heavy gold block at the other, walnut table. Movement: the lever tips and lifts the block slightly. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D6_02_SEATBELT_CU', "Close-up of a leather car seat belt buckle in warm dashboard light. Movement: a hand clicks the buckle in. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D7_01_LEDGER-CLOSE_CU', "A leather ledger open on walnut under a brass lamp, fountain pen beside it. Movement: a hand closes the ledger and snaps the brass clasp. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D1_01_COIN-PAIR_CU', "Two brass coins on a walnut desk, one engraved with a euro sign and one with a dollar sign, under a warm lamp. Movement: a hand flips the dollar coin over. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark."), ('D1_02_BTC-COIN_CU', "A single heavy brass coin standing on edge on dark walnut, abstract bitcoin glyph, warm side light. Movement: the coin spins slowly and settles. Vertical 9:16 cinematic photoreal insert shot, locked camera, warm walnut wood and dark espresso (#191410) environment, warm amber tungsten key light, muted gold (#E4C68B) rim highlights and brass accents, shallow depth of field, premium calm mood. ONE subtle movement only. No people's faces, no text, no numbers, no logos, no watermark.")]

ap = argparse.ArgumentParser(allow_abbrev=False)
ap.add_argument("--max-credits", type=int, required=True)
ap.add_argument("--retry-unsent", default="", help="ledgered clip_id to send again, only if its prompt is not on the page")
ap.add_argument("--count", type=int, default=8)
args = ap.parse_args()
out = Path.home() / "MoonieXHQ/Work/mypa-broll/champa"
out.mkdir(parents=True, exist_ok=True)
ledger = out / "paid_ledger.jsonl"
done = {json.loads(x)["clip_id"] for x in ledger.read_text().splitlines() if x} if ledger.exists() else set()

done.discard(args.retry_unsent)

a, (pw, _b) = connect_over_cdp("http://127.0.0.1:9280")
p = a.page


def price():
    loc = p.locator('button[aria-label="\u0e2a\u0e23\u0e49\u0e32\u0e07"]:visible')
    nums = re.findall(r"\d+", loc.first.inner_text()) if loc.count() == 1 else []
    return int(nums[-1]) if nums else None


def balance():
    nums = re.findall(r"\d+", (a.read_balance() or "").replace(",", ""))
    return int(nums[0]) if nums else None


def pick(current, want):
    btn = p.locator("button:visible").filter(has_text=re.compile(current)).first
    if btn.count() and btn.inner_text().strip() != want:
        btn.click()
        p.wait_for_timeout(600)
        opt = p.locator("button:visible, [role=option]:visible, [role=menuitem]:visible").filter(
            has_text=re.compile(rf"^\s*{re.escape(want)}(\s|$)"))
        if opt.count():
            opt.last.click()
        p.wait_for_timeout(400)
        p.keyboard.press("Escape")
        p.wait_for_timeout(400)


def quality():
    loc = p.locator("button:visible")
    for i in range(loc.count()):
        if loc.nth(i).inner_text().split()[:1] == ["Quality"]:
            loc.nth(i).click()
            p.wait_for_timeout(900)
            return


def running():
    return "\u0e01\u0e33\u0e25\u0e31\u0e07\u0e2a\u0e23\u0e49\u0e32\u0e07\u0e2a\u0e23\u0e23\u0e04\u0e4c" in p.inner_text("body")


def wait_idle(limit_s=1500):
    """The plan runs one job at a time: a click while one is running is ignored."""
    end = time.time() + limit_s
    calm = 0
    while calm < 3:
        if time.time() > end:
            stop("a job is still running after the wait limit")
        p.wait_for_timeout(5000)
        calm = 0 if running() else calm + 1


def stop(why):
    print("STOP:", why)
    pw.stop()
    sys.exit(4)


a.apply_settings(model="Google Veo 3.1", resolution="720p")
pick(r"^\d+:\d+$", "9:16")
pick(r"^\d+s$", "8s")
quality()
spent = 0
sent = 0
for clip_id, prompt in SHOTS:
    if clip_id in done:
        continue
    if sent >= args.count or spent + PRICE > args.max_credits:
        break
    wait_idle()
    if clip_id == args.retry_unsent and prompt[:40] in p.inner_text("body"):
        stop(f"{clip_id}: its prompt is already on the page")
    a.fill_prompt(prompt)
    p.wait_for_timeout(1200)
    ok, why = verify_settings(a.read_settings(), "Google Veo 3.1", "9:16", "8s", "720p")
    if not ok:
        stop(why)
    if price() != PRICE:
        stop(f"create button shows {price()} not {PRICE}")
    before = balance()
    if before is None or before < PRICE:
        stop(f"balance {before}")
    with ledger.open("a") as f:
        f.write(json.dumps({"clip_id": clip_id, "prompt": prompt, "t": int(time.time())}) + "\n")
    p.locator('button[aria-label="\u0e2a\u0e23\u0e49\u0e32\u0e07"]:visible').click()
    after = before
    for _ in range(40):
        p.wait_for_timeout(1000)
        after = balance()
        if after is not None and after < before:
            break
    if after is None or before - after != PRICE:
        stop(f"{clip_id}: balance {before} -> {after}, expected a drop of {PRICE}; check the page before any rerun")
    spent += PRICE
    sent += 1
    print(f"submitted {clip_id} balance={after}")
    p.wait_for_timeout(3000)
print(f"done: sent={sent} spent={spent} balance={balance()}")
pw.stop()
