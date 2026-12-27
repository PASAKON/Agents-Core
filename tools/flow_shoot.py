#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The zero-model Flow shot runner — docs/ops/flow-operator-design.md, built.

Drives the logged-in automation Chrome (port 9223, dedicated profile — see
scripts/flow/launch-chrome-debug.sh) over CDP to shoot a "บัญชี" act's shots
in Google Flow: attach chips, paste the prompt, submit, download, verify.
STANDALONE — no Claude in the loop, zero token cost at runtime, same pattern
as scripts/higgsfield/gen_loop.py. The ledger (tools/flow_ledger.py) is the
runner's memory, not a context window: a crash restarts from the first
non-verified row, and a verified row is never re-fired.

    python3 tools/flow_shoot.py run    --sheet docs/scripts/banchi-ACT2.md \
        --ledger state/banchi/ACT2.tsv --dest ~/Desktop/banchi-ACT2 \
        --credit-cap 300 [--max-credits 300] [--only 37-46] [--dry-run] \
        [--resolution {720p,360p}] [--force-duration N (3-15 seconds)]
        [--model {"Omni 1.1 Flash","Omni 1.2 Flash"}]
    python3 tools/flow_shoot.py pull   --sheet docs/scripts/banchi-ACT2.md \
        --ledger state/banchi/ACT2.tsv --dest ~/Desktop/banchi-ACT2 [--only 53-58]
    python3 tools/flow_shoot.py status --ledger state/banchi/ACT2.tsv

`run` needs --credit-cap or --max-credits (at least one). --max-credits alone is also used as the credit
cap: that is what a Run Inbox spend-labelled card carries.

--dest is required unless $WORK_DIR is set (task-2b587031, WORK_DIR pilot
scope, IRON §55 / Work/RULES.md rule 2): with $WORK_DIR set, --dest defaults
to $WORK_DIR/out and any --dest under ~/Desktop, ~/Downloads or ~/Movies is
refused. $WORK_DIR unset (the default today) leaves --dest required and the
forbidden-path check off, byte-for-byte unchanged. The free-space check
(task-9586db0c, config space_check) is independent of $WORK_DIR — it runs
whenever config/storage-policy.yaml's scope.space_check covers this task;
see check_free_space() below.

All Playwright/CDP calls live behind FlowBrowser below, so every decision the
runner makes (credit cap, refusal handling, zip vs. bare mp4, duration
tolerance, sheet parsing) is unit-testable without a browser — see
tests/test_flow_shoot.py. FlowBrowser itself is unverified against the live
DOM: it was written from docs/scripts/BANCHI-SHOOT-BRIEF.md and the
CMO_Knowledge_Flow_Omni1.1 skill, and the first live check is a human-run --dry-run
after the CEO logs into the automation Chrome (a worker cannot).
"""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import clip_review, flow_cdp, flow_ledger  # noqa: E402
from tools import decide as decide_tool  # noqa: E402
from tools import storage_policy  # noqa: E402

CDP = flow_cdp.DEFAULT_CDP
LOG_PATH = Path("state/banchi/flow_shoot.log")
POLICY_PATH = Path(__file__).resolve().parent.parent / "config" / "storage-policy.yaml"
DOWNLOAD_GAP_S = 8  # brief's rule: never fire two downloads closer than this
POLL_S = 8
# Overridable because Flow's render time is not constant. Note what a "timeout" was on
# 2026-09-25: for taachang S29 `pull` later found the card but no video URL on it (a failed
# card, not a slow render). A longer wait does not rescue that case; it only avoids giving up
# on a genuinely slow one. FLOW_COMPLETION_TIMEOUT_S=900 when Flow is known to be slow.
COMPLETION_TIMEOUT_S = int(os.environ.get("FLOW_COMPLETION_TIMEOUT_S", 8 * 60))
NO_CARD_S = 120  # a submit that has changed nothing in the feed by now made no card
# How long download_card() waits for a video URL after opening ONE card. It used to wait the whole
# COMPLETION_TIMEOUT_S, and poll_result() opened the newest card ~30-60 s after Submit, while it was
# still rendering: the opened view never produced a URL, the runner sat there for 5-15 min and
# reported "timeout" — for clips Flow had in fact finished (taachang S58 and one S70, 2026-09-26,
# both found later in the feed). Now a failed open returns to the feed and polls again.
CARD_OPEN_WAIT_S = int(os.environ.get("FLOW_CARD_OPEN_WAIT_S", 45))
CARD_RETRY_S = 30   # minimum gap between two attempts to open the same newest card


def card_is_finished(batch_text: str) -> bool:
    """A feed batch whose clip is done. Read live 2026-09-26: a finished card's text starts with
    the tile controls 'play_circle download undo delete'; one still rendering shows a percentage
    and no play control.
    CORRECTED 2026-09-27: a card queued a moment ago reads just 'play_circle |' — no percentage
    yet and no download control. Counting that as finished opened it at once, no URL came, the
    runner reloaded the feed (where a queued card is not listed), and after NO_CARD_S reported
    no_card for a clip Flow went on to render and charge (ep4 ACT1 14 and 16). Require the
    download control too."""
    return ("play_circle" in batch_text and "download" in batch_text
            and not re.search(r"\b\d{1,3}%", batch_text))
UPSCALE_TIMEOUT_S = 3 * 60
DURATION_TOLERANCE_S = 0.6
MIN_AUDIO_DB = -60.0

# Mute media without starting playback.
MUTE_JS = """
document.querySelectorAll('video,audio').forEach(v => {v.muted = true; v.volume = 0;});
new MutationObserver(() => document.querySelectorAll('video,audio')
  .forEach(v => {v.muted = true; v.volume = 0;}))
  .observe(document.body, {childList: true, subtree: true});
""".strip()

# "ล้มเหลว / ... อาจละเมิดนโยบาย ..." — task spec's exact detection rule.
_DIALOGUE_RE = re.compile(r'says:\s*"([^"]+)"')
_CREDIT_RE = re.compile(r"(\d+)\s*เครดิต")

# CORRECTED 2026-09-19 (task-04851451, live check against the automation
# Chrome, read-only, on the project's 11 already-charged clips):
# [aria-label="Download"]/[aria-label="ดาวน์โหลด"] confirmed to match ZERO
# elements — the only "download" mat-icon anywhere on the page is nested
# inside a per-batch "ดาวน์โหลดแบบกลุ่ม" (bulk download) button, not a
# per-clip control in the project feed. The signed CDN URL remains useful for
# completion detection and the explicit legacy 720p mode. Production exports
# now open the clip editor and use Flow's free 1080p upscale menu instead.
CDN_VIDEO_RE = re.compile(r"flow-content\.google/video/")


class EstimateUnreadable(RuntimeError):
    """Raised by FlowBrowser.read_credit_estimate() when the live panel's
    credit text cannot be parsed. Deliberately its own type, not a plain
    RuntimeError, so cmd_run can catch it specifically and STOP THE WHOLE
    RUN rather than silently moving on to the next shot — an unreadable
    price is not a free price (task-04851451: the previous behaviour fell
    into the generic per-shot exception handler, which marks one row
    failed and continues to the next todo shot, exactly the "quietly
    proceed past an unknown cost" failure this must not do)."""


class PullFailure(RuntimeError):
    """A fixed, safe reason for a failed editor pull."""

    CODES = frozenset({"no_edit_route", "no_download_button",
                       "no_free_720p_item", "download_timeout", "verify_failed"})

    def __init__(self, code: str):
        if code not in self.CODES:
            raise ValueError("invalid pull failure code")
        super().__init__(code)
        self.code = code


class ChipCountMismatch(RuntimeError):
    """Raised by FlowBrowser.submit() itself when handed an
    expected_chip_count that doesn't match the live count it re-reads at
    that instant. task-04851451, incident 2: a proof-shot run logged
    attach_chip() TimeoutErrors for BOTH handles and still reached
    'submitted' — the caller-side hard gate (cmd_run comparing
    live_chip_count to len(shot['chips']) before calling submit) had
    already covered this class of bug once (see the existing
    test_chip_count_mismatch_blocks_submit, from iteration 2) and a
    read-only pull of the actual clip afterward showed both references had
    in fact rendered correctly — attach_chip()'s own return value is
    decoupled from reality (a Playwright click-wait can time out on a
    confirm button that the browser still processes a moment later; the
    DOM chip count is the ground truth, not that boolean). Still: a guard
    that lives only in the caller is one edit away from being skipped.
    This makes the same check unavoidable at the only place credits can be
    spent, exactly like the dry_run guard above."""

    def __init__(self, expected: int, actual: int):
        super().__init__(
            f"expected {expected} chip(s) attached, found {actual} — refusing to submit")
        self.expected = expected
        self.actual = actual


class CreditCapExceeded(RuntimeError):
    """Raised by _submit_or_raise() as a backstop if browser.submit() is
    ever reached despite the cap already being exceeded — belt-and-braces
    alongside cmd_run's own pre-submit check, so a future refactor that
    adds a second path to Submit still cannot spend past the cap."""

    def __init__(self, spent_this_run: int, estimate: int, cap: int):
        super().__init__(
            f"spent={spent_this_run} + estimate={estimate} > cap={cap}")
        self.spent_this_run = spent_this_run
        self.estimate = estimate
        self.cap = cap


class SpendCapReached(RuntimeError):
    """--max-credits (Run Inbox spend label): the next Submit would take the run's running total
    past the cap. Backstop inside _submit_or_raise, same job as CreditCapExceeded."""

    def __init__(self, spent_this_run: int, estimate: int, max_credits: float):
        super().__init__(f"spent={spent_this_run} + estimate={estimate} > max-credits={max_credits:g}")
        self.spent_this_run = spent_this_run
        self.estimate = estimate
        self.max_credits = max_credits


EXIT_SPEND_CAP = 3  # Console docs/run.md §Spend label: the tool exits 3 when the cap stops it


def spend_cap_message(spent_this_run: int, max_credits: float) -> str:
    return f"spend cap reached: spent {spent_this_run} of {max_credits:.10g} credits"


def spend_cap_arg(text: str) -> float:
    """argparse type for --max-credits: finite and >= 0. A NaN cap would never trip
    (spent + estimate > nan is always False), so it is refused at the door."""
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a finite number >= 0")
    return value


def effective_credit_cap(credit_cap: int | None, max_credits: float | None) -> float | None:
    """The legacy per-run cap `run` enforces. --credit-cap when given (0 is a real value: "never
    spend"), else --max-credits, so a Run Inbox card can carry --max-credits alone. None = neither."""
    return credit_cap if credit_cap is not None else max_credits


# ── pure helpers (no browser — these are what tests/test_flow_shoot.py covers) ──

def parse_only(spec: str) -> set[int]:
    """"37-46" or "37,40,52" or "37-40,52" -> {37,38,...,46} / etc."""
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


def picker_row_pattern(handle: str) -> "re.Pattern[str]":
    """Match a picker row for exactly this asset, never for one whose name
    merely starts with it.

    ``filter(has_text="@cop_wit")`` is a substring match, so it also matched
    ``@cop_wit_uniform_A`` — added 2026-09-23 — and ``.first`` then attached
    whichever row the picker happened to list first. The same trap was
    already live for ``@noodle_shop`` vs ``@noodle_shop_thriving``. The name
    must be bounded by a non-word character or the end of the text, and the
    ``@`` is optional because image assets renamed from a tile show no ``@``.
    ASCII word characters only: handles are ASCII, and Playwright evaluates
    this pattern as a JavaScript RegExp, where ``\\w`` is ASCII.
    """
    name = re.escape(handle.lstrip("@"))
    return re.compile(rf"(?:^|[^A-Za-z0-9_]){name}(?:[^A-Za-z0-9_]|$)")


def feed_changed(before: tuple[int, str], after: tuple[int, str]) -> bool:
    """Has a new batch landed at the top of the feed since Submit?

    More batches, or a different newest batch, both mean yes. A failed read
    (-1) is never taken as a change: that is how a stale card gets accepted."""
    if before[0] < 0 or after[0] < 0:
        return False
    return after[0] > before[0] or (after[0] > 0 and after[1] != before[1])


def is_refusal_text(text: str) -> bool:
    t = (text or "").strip()
    return t.startswith("ล้มเหลว") or "อาจละเมิดนโยบาย" in t


# ── decide()-backed page state (task-b8a9a714) ──────────────────────────────
# extract_state() replaces poll_result()'s old full document.body.innerText
# scan (is_refusal_text() above stays as a thin wrapper for existing callers/
# tests — its two patterns now also live as rules in
# config/decisions/browser.page_state.yaml). The JS below returns ONLY the
# submit button's label/disabled state plus small regex-matched excerpts —
# never a full innerText dump (BROWSER_OPERATOR_Protocol_Playbook SKILL.md §"What each way of
# looking costs") — bounded to <=1500 chars to match
# config/decisions/browser.page_state.yaml's max_state_chars.
#
# Selector/marker verification table:
# | marker                                          | verified                     | source |
# |--------------------------------------------------|-------------------------------|--------|
# | button[aria-label="เริ่มสร้าง"]                   | 2026-09-19 (task-04851451)   | same selector FlowBrowser.submit() already clicks live |
# | "ล้มเหลว" / "อาจละเมิดนโยบาย" body substrings     | 2026-09-19 (is_refusal_text) | refusal card text, moved into browser.page_state.yaml |
# | "sign in" / accounts.google.com/ServiceLogin      | unverified 2026-09-22        | CMO_Knowledge_Flow_Omni1.1 SKILL.md §"Mid-session Google sign-out" — no live browser session available this task |
# | 429 / rate limit / slot-busy                      | unverified 2026-09-22        | memory: reference_rate_limited_false_positive_from_higgsfield_429.md (Higgsfield-observed wording, applied defensively here) |
# | generating / in queue / queued / rendering        | unverified 2026-09-22        | heuristic wording, no confirmed Flow UI string |
# | download / ready to download / generation complete | unverified 2026-09-22       | heuristic; the REAL completion signal stays the captured CDN URL (CDN_VIDEO_RE), checked first and separately in poll_result() |
EXTRACT_STATE_JS = r"""
() => {
  const clip = (s, n) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const body = document.body.innerText || '';
  const parts = [];
  const btn = document.querySelector('button[aria-label="เริ่มสร้าง"]');
  if (btn) parts.push('button="' + clip(btn.innerText, 40) + '" disabled=' + !!btn.disabled);
  const markers = [
    /ล้มเหลว[^\n]*\n?[^\n]*/,
    /(sign in|accounts\.google\.com\/ServiceLogin|myaccount\.google\.com)[^\n]{0,80}/i,
    /(429|too many requests|rate limit|slot.?busy)[^\n]{0,80}/i,
    /(generating|in queue|queued|rendering)[^\n]{0,40}/i,
    /(download|ready to download|generation complete)[^\n]{0,40}/i,
    /(something went wrong|failed to generate)[^\n]{0,80}/i,
  ];
  for (const re of markers) {
    const m = body.match(re);
    if (m) parts.push(clip(m[0], 200));
  }
  return parts.join(' | ').slice(0, 1500);
}
""".strip()


def extract_state(page) -> str:
    """Smallest-sufficient state for decide('browser.page_state', ...) — see
    EXTRACT_STATE_JS's verification table above. Never raises: a page that
    can't evaluate JS (closed tab, navigation mid-flight) yields an empty
    state, which decide() resolves to choice=None ("unknown"), the safe
    default poll_result() already treats as "keep waiting"."""
    try:
        return page.evaluate(EXTRACT_STATE_JS) or ""
    except Exception:
        return ""


def _decision_is_confident(d) -> bool:
    """Conservative action-mapping gate (task-b8a9a714 money guard, Decision
    dataclass from tools/decide.py): act on a decide() result only when it
    came from a free deterministic rule (prob 1.0) or a paid provider
    reported >=0.9 confidence for its own choice. Anything softer — and
    every `unknown`/None — must not drive an action: a wrongly-skipped
    refusal costs nothing (it's refunded), a wrongly re-fired generation
    does not."""
    if d.choice is None:
        return False
    if d.provider == "rules":
        return True
    return d.probs.get(d.choice, 0.0) >= 0.9


def _poll_hazard_or_none(result: dict) -> str | None:
    """Given a poll_result() dict, returns a short reason string if this
    result demands the whole run stop right here (escalate_ceo, or a
    confident signed_out/error classification), else None. Centralized so
    both the first poll and the one-time re-fire's poll in cmd_run apply
    the exact same conservative check."""
    if result.get("moderation_choice") == "escalate_ceo":
        return "escalate_ceo"
    if result["status"] == "stopped":
        return result.get("reason", "unknown")
    return None


def credit_cap_exceeded(spent_this_run: int, estimate: int, cap: int) -> bool:
    return spent_this_run + estimate > cap


def spend_cap_exceeded(spent_this_run: int, estimate: int, max_credits: float | None) -> bool:
    """--max-credits not given (None) never trips: the run behaves as it did before the flag."""
    return max_credits is not None and spent_this_run + estimate > max_credits


def normalize_prompt_whitespace(text: str) -> str:
    """The composer's contenteditable box re-normalizes every run of one or
    more newlines to its own paragraph-break rendering — confirmed live
    2026-09-19 (task-a09ed18a): a single '\\n' between two dialogue lines
    and a blank-line '\\n\\n' between two paragraphs both round-trip through
    the DOM as a different, but internally consistent, number of newlines.
    Every character of actual TEXT survives; only the exact newline COUNT
    does not. Comparing raw strings after a paste therefore always reports
    a false mismatch — this collapses newline runs on both sides so the
    comparison checks content, the thing that can actually go wrong."""
    return re.sub(r"\n+", "\n", text).strip()


def duration_seconds(value) -> int:
    """Validate a Flow duration: an integer from 3 through 15 seconds."""
    if not re.fullmatch(r"\d+", str(value)) or not 3 <= int(value) <= 15:
        raise argparse.ArgumentTypeError("duration must be an integer from 3 to 15 seconds")
    return int(value)


def effective_duration(sheet_dur_s: int, force_duration: int | None) -> int:
    """--force-duration (proof shots only) overrides the sheet's per-shot
    duration for BOTH the composer's duration setting and verify_clip's
    tolerance — the two must never disagree, or a shot generated at the
    override length would fail verification against the sheet's length."""
    duration_seconds(sheet_dur_s)
    return duration_seconds(force_duration) if force_duration is not None else sheet_dur_s


def parse_credit_estimate(text: str) -> int | None:
    m = _CREDIT_RE.search(text or "")
    return int(m.group(1)) if m else None


def first_dialogue_line(prompt: str) -> str | None:
    """The distinctive fragment `pull` searches the feed for — dialogue is
    unique per shot, prompt openings are not (CMO_Knowledge_Flow_Omni1.1 skill)."""
    m = _DIALOGUE_RE.search(prompt)
    return m.group(1) if m else None


def card_fragment(prompt: str) -> str | None:
    """The text the runner tracks a shot's card by, in submit and in `pull`.

    Dialogue first, because it is unique per shot. A shot with NO dialogue —
    "บัญชี" 175, a silent reaction shot, 2026-09-23 — used to have no key at
    all: submit never found its card, logged "failed — timeout" after eight
    minutes while the clip was being generated and paid for, and `pull` then
    refused it too. Fall back to the start of the action clause: the text
    after the LAST " — " in the prompt. The first one belongs to the location
    block, which every shot in that room repeats word for word.
    """
    d = first_dialogue_line(prompt)
    if d:
        return d
    cut = prompt.rfind(" — ")
    if cut < 0:
        return None
    action = prompt[cut + 3:].split("\n", 1)[0].strip().rstrip(".")
    return action[:60] or None


def prompt_search_candidates(prompt: str) -> list[str]:
    """Narration fallback: 8 through 5 opening words from each sentence."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", prompt)
    words_by_sentence = [s.split() for s in sentences]
    candidates = []
    for length in range(8, 4, -1):
        for words in words_by_sentence:
            if len(words) >= length:
                phrase = " ".join(words[:length]).strip()
                if phrase not in candidates:
                    candidates.append(phrase)
    return candidates


def extract_clip(downloaded: Path, dest_dir: Path, shot_no: int) -> Path:
    """Flow's download arrives as a .zip with one .mp4, or a bare .mp4."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"shot-{shot_no:02d}.mp4"
    suffix = downloaded.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(downloaded) as zf:
            mp4s = [n for n in zf.namelist() if n.lower().endswith(".mp4")]
            if len(mp4s) != 1:
                raise ValueError(f"zip has {len(mp4s)} mp4 entries, expected 1: {mp4s}")
            with zf.open(mp4s[0]) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    elif suffix == ".mp4":
        shutil.copyfile(downloaded, dest)
    else:
        raise ValueError(f"unexpected download type: {downloaded.suffix!r}")
    return dest


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def earlier_takes(ledger_path: Path, n: int) -> dict[str, str]:
    """sha256 -> ledger file name, for every take of shot `n` already recorded
    in any ledger beside this one (this ledger's own row included).

    Why: a re-shoot keeps its dialogue and the old take's card is still on the
    feed. 2026-09-26, taachang ACT2 S32 re-fired onto ACT2-reshoot.tsv read
    "verified" 9 s after Submit, and the file was byte-identical to the take
    already in ACT2.tsv — the runner had fetched the OLD clip while the paid
    new one was still rendering (banchi 149/151 did the same through `pull`,
    2026-09-23). A duration/resolution check cannot see that; a hash can. Shot
    numbers run across a whole film, so a sibling ledger's row `n` is the same
    shot. A file that is not a ledger is skipped, not fatal."""
    seen: dict[str, str] = {}
    for p in sorted(ledger_path.parent.glob("*.tsv")):
        try:
            row = flow_ledger.load_ledger(p).get(n)
        except Exception:
            continue
        if row and row.get("sha256"):
            seen[row["sha256"]] = p.name
    return seen


def duplicate_take_reason(sha: str, earlier: dict[str, str]) -> str | None:
    """The refusal text when `sha` is a take we already have, else None."""
    where = earlier.get(sha)
    if not where:
        return None
    return (f"DUPLICATE: byte-identical to the take already recorded in {where} — "
            "the runner fetched an OLD card. The new clip may still be in Flow: "
            "`pull --search` a phrase only it has, do not re-fire")


def probe_video_dimensions(path: Path) -> tuple[int, int]:
    """Return the first video stream's width/height via ffprobe."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0",
         str(path)],
        check=True, capture_output=True, text=True,
    )
    width, height = result.stdout.strip().split(",", 1)
    return int(width), int(height)


def validate_download_option(text: str, resolution: str) -> None:
    """Refuse any paid or mismatched export option before clicking it."""
    normalized = " ".join((text or "").split())
    if resolution == "720p":
        # new editor menu, read live 2026-09-26: "720p ขนาดดั้งเดิม" (original size)
        if "720p" not in normalized or "ขนาดดั้งเดิม" not in normalized:
            raise RuntimeError(
                f"live Flow menu is not the expected original-size 720p: {normalized!r}")
        if "เครดิต" in normalized:
            raise RuntimeError(f"refusing a credit-bearing download option: {normalized!r}")
        return
    if resolution != "1080p":
        raise ValueError(f"unsupported upscale resolution: {resolution!r}")
    if "1080p" not in normalized or "เพิ่มความละเอียดแล้ว" not in normalized:
        raise RuntimeError(
            f"live Flow menu is not the expected free 1080p upscale: {normalized!r}")
    if "เครดิต" in normalized:
        raise RuntimeError(
            f"refusing a credit-bearing download option: {normalized!r}")


def verify_clip(path: Path, expected_dur: float,
                expected_resolution: str | None = None,
                aspect: str = "9:16") -> tuple[bool, str]:
    """ffprobe duration within tolerance, audio present. Reuses
    clip_review's own probes so the two tools never disagree on what a
    passing clip looks like."""
    if not path.exists():
        return False, "file missing"
    got = clip_review.probe_duration(path)
    if abs(got - expected_dur) > DURATION_TOLERANCE_S:
        return False, f"DURATION got {got:.1f}s want {expected_dur}s"
    db = clip_review.mean_db(path)
    if db is None or db < MIN_AUDIO_DB:
        return False, "NO AUDIO"
    if expected_resolution:
        try:
            width, height = probe_video_dimensions(path)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return False, f"RESOLUTION unreadable: {e!r}"
        expected = {"360p": (360, 640), "720p": (720, 1280), "1080p": (1080, 1920)}.get(
            expected_resolution)
        if expected is None:
            return False, f"RESOLUTION unsupported target {expected_resolution!r}"
        if aspect == "16:9":
            expected = expected[::-1]
        if (width, height) != expected:
            return False, (f"RESOLUTION got {width}x{height} want "
                           f"{expected[0]}x{expected[1]}")
        return True, f"{got:.1f}s {width}x{height}"
    return True, f"{got:.1f}s"


# ── Work/ dest guard + space_check (task-2b587031 dest; task-9586db0c space) ─
# --dest resolution/forbidden-path check below is WORK_DIR-pilot only: WORK_DIR
# unset means every function in that half is a no-op, byte-for-byte unchanged
# — other sessions mid-shoot with --dest ~/Desktop/... must see byte-for-byte
# today's behaviour. check_free_space() is separate and NOT WORK_DIR-gated
# (CEO ruling 2026-09-23, config space_check): it runs whenever
# scope.space_check covers this task (see _space_check_scope_applies below),
# "all" meaning always, off meaning a complete no-op.

class DestForbidden(RuntimeError):
    """--dest resolves under a path Work/RULES.md rule 2 forbids a runner
    from defaulting output to (config runner_dest.forbidden_defaults)."""


class InsufficientFreeSpace(RuntimeError):
    """This run's estimated output would leave free space under config
    space_check.min_free_after_gb (CEO ruling 2026-09-23, Work/RULES.md
    rule 9 update) — see check_free_space()."""


def _work_dir() -> str | None:
    return os.environ.get("WORK_DIR") or None


def check_forbidden_dest(dest: Path, policy_path: Path = POLICY_PATH) -> None:
    policy = storage_policy.load(policy_path)
    forbidden = policy.get("runner_dest", {}).get("forbidden_defaults", [])
    home = str(Path.home())
    for pattern in forbidden:
        if storage_policy.match_path(str(dest), pattern, home):
            raise DestForbidden(
                f"--dest {dest} resolves under a forbidden path ({pattern}) — "
                f"IRON §55 rule 2 / Work/RULES.md rule 2: a task's downloads go "
                f"into its Work folder, never ~/Desktop, ~/Downloads or ~/Movies")


def resolve_dest(raw_dest: str | None) -> Path:
    """Central --dest resolution for both `run` and `pull`. WORK_DIR unset:
    raw_dest is never None here (build_parser keeps --dest required=True in
    that case, the same argparse error as today) and no forbidden-path check
    runs — identical to today's behaviour. WORK_DIR set: --dest omitted
    defaults to $WORK_DIR/out; either way the resolved path is checked
    against runner_dest.forbidden_defaults."""
    wd = _work_dir()
    if raw_dest is None:
        if not wd:
            raise RuntimeError("--dest is required when WORK_DIR is unset")
        dest = Path(wd).expanduser() / "out"
    else:
        dest = Path(raw_dest).expanduser()
    if wd:
        check_forbidden_dest(dest, POLICY_PATH)
    return dest


def _space_check_scope_applies(policy: dict) -> bool:
    """config scope.space_check (CEO 2026-09-23): "all" -> every task; a
    list -> only when $WORKER_CTO_ID is a member; missing key or any other
    value -> nobody, so check_free_space() below is a complete no-op —
    byte-for-byte today's behaviour for a task outside scope."""
    scope = (policy.get("scope") or {}).get("space_check")
    if scope == "all":
        return True
    if isinstance(scope, list):
        owner = os.environ.get("WORKER_CTO_ID")
        return bool(owner) and owner in scope
    return False


def _resolve_expect_gb(expect_gb: float | None, project: str | None,
                        space_check: dict) -> float:
    """Estimate order (task-9586db0c): (a) expect_gb (the caller's
    --expect-gb), (b) $WORK_EXPECT_GB, (c) space_check.estimates_gb[project]
    (project from the caller's --project, else $WORK_PROJECT), (d)
    space_check.default_estimate_gb — (d) logs one line so a missing
    estimate is never silent."""
    if expect_gb is not None:
        return float(expect_gb)
    env_gb = os.environ.get("WORK_EXPECT_GB")
    if env_gb:
        return float(env_gb)
    proj = project or os.environ.get("WORK_PROJECT")
    estimates = space_check.get("estimates_gb") or {}
    if proj and proj in estimates:
        return float(estimates[proj])
    default_gb = space_check["default_estimate_gb"]
    _log(f"no size estimate given — assumed {default_gb} GB "
         f"(set --expect-gb or space_check.estimates_gb.<project>)")
    return float(default_gb)


def check_free_space(policy_path: Path = POLICY_PATH, free_bytes_fn=None,
                      expect_gb: float | None = None,
                      project: str | None = None) -> None:
    """CEO ruling 2026-09-23 (config space_check, replaces the old
    work_dir.keep_free_gb fixed floor / Work/RULES.md rule 9): not a fixed
    floor — refuse only when free space minus THIS RUN's estimated total
    output (see _resolve_expect_gb) would leave less than
    space_check.min_free_after_gb. Runs only when config scope.space_check
    covers this task (see _space_check_scope_applies); off is a complete
    no-op regardless of $WORK_DIR. free_bytes_fn is a seam for tests;
    defaults to a real shutil.disk_usage("/") read."""
    policy = storage_policy.load(policy_path)
    if not _space_check_scope_applies(policy):
        return
    space_check = policy["space_check"]
    resolved_gb = _resolve_expect_gb(expect_gb, project, space_check)
    free_bytes = (free_bytes_fn or (lambda: shutil.disk_usage("/").free))()
    free_gb = free_bytes / (1024 ** 3)
    min_free_after_gb = space_check["min_free_after_gb"]
    if free_gb - resolved_gb < min_free_after_gb:
        raise InsufficientFreeSpace(
            f"expected output {resolved_gb:.2f} GB, {free_gb:.2f} GB free — "
            f"would leave < {min_free_after_gb} GB free (space_check, "
            f"CEO ruling 2026-09-23 / Work/RULES.md rule 9)")


def resolve_log_path(ledger_path: Path, log_arg: str | None) -> Path:
    """--log override, else <ledger dir>/flow_shoot.log — the log sits next
    to the ledger it describes instead of a hardcoded state/banchi/ path that
    does not exist for a different production's ledger."""
    return Path(log_arg) if log_arg else ledger_path.parent / "flow_shoot.log"


def _log(msg: str) -> None:
    msg = re.sub(r"(?:https?://|blob:)[^\s'\"<>]+", "[redacted-url]", msg)
    line = f"{datetime.now().isoformat(timespec='seconds')}  {msg}"
    # The log file is UTF-8, but stdout on Windows defaults to cp1252 and every
    # shot in this production carries Thai dialogue. An un-encodable character
    # raised UnicodeEncodeError out of print() and killed a run mid-shoot
    # (measured 2026-09-22: 18 shots in, Act 5 stopped at shot 128). Reporting
    # progress must never be able to stop the work, so the console write degrades
    # and the file keeps the real text.
    try:
        print(line)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(line.encode(enc, errors="replace").decode(enc, errors="replace"))
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ── the only place that touches a browser ───────────────────────────────────

class FlowBrowser:
    """Playwright-over-CDP adapter. Every method here is one decision the
    brief/skill documented; nothing here is exercised by the unit tests —
    swap this class for a stub with the same method names to test the
    runner's control flow without Chrome."""

    def __init__(self, cdp_url: str = CDP):
        self.cdp_url = cdp_url
        self._pw = None
        self._browser = None
        self.page = None
        # Set by cmd_run right after construction. submit() checks this
        # itself (see below) so dry-run is structurally incapable of
        # spending — not just "the caller happens not to call submit()".
        self.dry_run = False
        # Production exports default to Flow's free 1080p upscale. 720p is
        # retained only as an explicit legacy/debug choice. 4K is deliberately
        # unsupported because the live menu labels it as a 50-credit action.
        self.download_resolution = "1080p"
        # Every flow-content.google/video/<id> response observed on this
        # page, in order — see CDN_VIDEO_RE. This detects completion and
        # supports explicit legacy 720p downloads; normal exports use the
        # editor's free 1080p upscale menu.
        self._captured_video_urls: list[str] = []
        self._pending_download: Path | None = None
        self._last_dialogue: str | None = None
        # Stable project/composer route captured at attach time. Submit moves
        # the live page to /edit/<uuid>; later shots must navigate back here,
        # not reload the clip editor.
        self._project_url: str | None = None
        # Tab IDs that failed Runtime.evaluate even after /json/activate/<id>.
        self._unresponsive_tab_ids: list[str] = []

    def _on_response(self, response) -> None:
        if CDN_VIDEO_RE.search(response.url):
            self._captured_video_urls.append(response.url)

    def _wake_frozen_flow_tabs(
        self,
        *,
        list_tabs_fn=None,
        ping_fn=None,
        activate_fn=None,
        sleep_fn=time.sleep,
        ping_timeout_s: float = 3.0,
        wait_after_activate_s: float = 3.0,
    ) -> list[str]:
        """Ping flow.google.com page tabs before connect_over_cdp; activate frozen ones (never close)."""
        import urllib.request
        if ping_fn is None:
            # Outside _answers: a missing module must not look like "every tab is frozen".
            try:
                from tools import flow_tabs_health
            except ImportError as exc:
                _log(f"flow tab health pre-check skipped: {exc}")
                self._unresponsive_tab_ids = []
                return []
        base = str(self.cdp_url or CDP).rstrip("/")

        def _default_list():
            with urllib.request.urlopen(f"{base}/json/list", timeout=8) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))

        def _default_ping(ws_url: str, timeout: float):
            return flow_tabs_health.ping(ws_url, timeout)

        def _default_activate(tab_id: str) -> None:
            with urllib.request.urlopen(f"{base}/json/activate/{tab_id}", timeout=5) as resp:
                resp.read()

        list_fn = list_tabs_fn or _default_list
        p_fn = ping_fn or _default_ping
        act_fn = activate_fn or _default_activate

        try:
            tabs = list_fn()
        except Exception as exc:
            _log(f"flow tab health pre-check skipped: {type(exc).__name__}: {exc}")
            self._unresponsive_tab_ids = []
            return []
        if not isinstance(tabs, list):
            self._unresponsive_tab_ids = []
            return []

        flow_tabs = [
            t for t in tabs
            if isinstance(t, dict)
            and t.get("type") == "page"
            and "flow.google.com" in str(t.get("url") or "")
            and t.get("id")
            and t.get("webSocketDebuggerUrl")
        ]

        def _answers(ws_url: str) -> bool:
            try:
                res = p_fn(ws_url, ping_timeout_s)
                if isinstance(res, tuple) and len(res) >= 2:
                    return bool(res[1])
                return bool(res)
            except Exception:
                return False

        activated: list[dict] = []
        for t in flow_tabs:
            if not _answers(str(t["webSocketDebuggerUrl"])):
                tid = str(t["id"])
                try:
                    act_fn(tid)
                except Exception as exc:
                    _log(f"activate tab {tid} failed: {type(exc).__name__}: {exc}")
                activated.append(t)

        still_frozen: list[str] = []
        if activated:
            sleep_fn(wait_after_activate_s)
            for t in activated:
                if not _answers(str(t["webSocketDebuggerUrl"])):
                    still_frozen.append(str(t["id"]))

        self._unresponsive_tab_ids = still_frozen
        return still_frozen

    def attach(self):
        flow_cdp.enforce_platform()
        self._wake_frozen_flow_tabs()
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
        ctx = self._browser.contexts[0]
        page = next((pg for pg in ctx.pages if "flow.google.com" in pg.url), None)
        if page is None:
            raise RuntimeError(
                "NO_FLOW_TAB — open the project tab in the automation Chrome first")
        try:
            page.bring_to_front()
        except Exception:
            pass
        page.on("response", self._on_response)
        self.page = page
        # A prior interrupted run may have left the tab on a clip editor.
        # Flow's project composer is the same URL prefix before /edit/<uuid>.
        self._project_url = re.sub(r"/edit/[^/?#]+.*$", "", page.url)
        return page

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass

    def mute_all_media(self) -> None:
        self.page.evaluate(MUTE_JS)

    def _close_settings_panel(self) -> None:
        """Close the settings overlay without pressing Escape.

        winbox reserves Escape for the resident CookieRun controller, so the
        Flow runner must use the UI's own controls.  The settings trigger is a
        true toggle (confirmed live on 2026-09-20) and removes both the panel
        and its backdrop when clicked a second time.
        """
        panel = self.page.locator("flow-prompt-box-settings")
        if panel.count():
            self.page.locator(
                'button[aria-label="ทริกเกอร์การตั้งค่า"]'
            ).first.click(timeout=3000, force=True)
            panel.wait_for(state="detached", timeout=3000)

    def _close_account_panel(self) -> None:
        panel = self.page.locator("flow-account-panel")
        if panel.count():
            panel.locator('.close-btn[aria-label="ปิดแผงบัญชี"]').first.click(
                timeout=3000)
            panel.wait_for(state="detached", timeout=3000)

    def reset_composer(self) -> None:
        """Reload the current project route before each shot.

        Flow keeps prompt and ingredient chips in the page session across
        separate runner processes. The picker then hides an already-attached
        asset, making a clean retry report ``no matching .asset-item row``;
        worse, stale chips from another shot can satisfy the count-only gate.
        A reload clears composer state at zero credits. Settings are deliberately
        applied after this call because Flow resets them during navigation.
        """
        if not self._project_url:
            raise RuntimeError("project URL unavailable — attach() must run first")
        self.page.goto(self._project_url, wait_until="domcontentloaded", timeout=60_000)
        self.mute_all_media()
        self.page.locator(
            'button[aria-label="ทริกเกอร์การตั้งค่า"]'
        ).first.wait_for(state="visible", timeout=60_000)
        self.mute_all_media()

    def set_settings(self, dur_s: int, resolution: str = "720p", aspect: str = "9:16",
                     model: str = "Omni 1.1 Flash") -> dict:
        """Set chosen model (default Omni 1.1 Flash), mode=องค์ประกอบ, aspect, qty=x1,
        resolution, duration=dur_s, then read every one of them back off the
        DOM — NONE of them are sticky (BANCHI-SHOOT-BRIEF.md).

        CORRECTED 2026-09-19 (task-a09ed18a, live --dry-run against the
        automation Chrome): the composer's collapsed pill (aria-label
        "ทริกเกอร์การตั้งค่า") only ever shows facets as flattened TEXT —
        there are no per-facet aria-labels ("Ratio"/"Duration"/"Resolution")
        anywhere in the DOM; the original guesses always timed out. Every
        real facet control lives inside the `<flow-prompt-box-settings>`
        overlay panel that button opens, as an Angular Material
        `mat-button-toggle` group per facet (image/video, เฟรม/องค์ประกอบ,
        aspect, resolution, duration, quantity), matched here by each
        option's own visible text — none of them carry a stable aria-label
        either. The panel defaults to the "รูปภาพ" (Image) tab on a fresh
        open; "วิดีโอ" must be clicked first or every later facet click hits
        the wrong (image-mode) panel.
        """
        page = self.page
        # Never press Escape on winbox: it writes a persistent human-hold
        # marker for the resident CookieRun farm. Close known Flow overlays by
        # their explicit controls instead.
        self._close_account_panel()
        self._close_settings_panel()
        panel = page.locator("flow-prompt-box-settings")
        # Opening the panel is racy in the same way chip-attach is
        # documented as racy (CMO_Knowledge_Flow_Omni1.1) — a single click does not
        # reliably land. Poll instead of trusting one click+wait.
        for _ in range(5):
            if panel.count():
                break
            try:
                page.locator('button[aria-label="ทริกเกอร์การตั้งค่า"]').first.click(
                    timeout=3000, force=True)
            except Exception as e:
                _log(f"  settings panel open err: {e!r}")
            page.wait_for_timeout(400)
        if panel.count() == 0:
            _log("  settings panel never opened after 5 attempts")
        # The panel can reopen on either the "รูปภาพ" (Image) or "วิดีโอ"
        # tab depending on what it last showed in this page session — check
        # the actual state (duration buttons only exist in video mode)
        # instead of assuming one click is needed.
        for _ in range(3):
            try:
                txt = panel.evaluate("el => el.innerText") if panel.count() else ""
            except Exception:
                txt = ""
            if "วินาที" in txt:
                break
            try:
                panel.get_by_text("วิดีโอ", exact=True).first.click(timeout=2000)
            except Exception as e:
                _log(f"  video-tab select err: {e!r}")
            page.wait_for_timeout(300)
        try:
            panel.locator('button[aria-label="เลือกกลุ่มผลิตภัณฑ์โมเดล"]').first.click(
                timeout=3000, force=True)
            page.wait_for_timeout(300)
            page.locator("[role=menuitem]").filter(
                has_text=model
            ).first.click(timeout=3000, force=True)
        except Exception as e:
            _log(f"  model select err: {e!r}")
            # Close the model menu through its own backdrop so it cannot
            # intercept every following settings click. Never use Escape on
            # winbox: that key is reserved by the resident farm controller.
            try:
                backdrop = page.locator(
                    ".cdk-overlay-backdrop.settings-menu-backdrop"
                ).last
                if backdrop.count():
                    backdrop.click(timeout=3000, force=True)
                    page.wait_for_timeout(200)
            except Exception:
                pass
        try:
            panel.locator("mat-button-toggle").filter(has_text="องค์ประกอบ").first.click(timeout=3000)
        except Exception as e:
            _log(f"  mode select err: {e!r}")
        try:
            panel.locator("mat-button-toggle").filter(has_text=aspect).first.click(timeout=3000)
        except Exception as e:
            _log(f"  ratio select err: {e!r}")
        try:
            panel.locator("mat-button-toggle").filter(has_text=resolution).first.click(timeout=3000)
        except Exception as e:
            _log(f"  resolution select err: {e!r}")
        try:
            slider = panel.locator("flow-duration-slider input.mdc-slider__input")
            if slider.count():
                inp = slider.first
                inp.focus()
                inp.press("Home")
                for _ in range(max(0, int(dur_s) - 3)):
                    inp.press("ArrowRight")
            else:
                panel.locator("mat-button-toggle").filter(has_text=f"{dur_s} วินาที").first.click(timeout=3000)
        except Exception as e:
            _log(f"  duration select err: {e!r}")
        try:
            panel.locator("mat-button-toggle").filter(has_text="x1").first.click(timeout=3000)
        except Exception as e:
            _log(f"  quantity select err: {e!r}")
        page.wait_for_timeout(200)
        settings = self.read_settings(dur_s, resolution, aspect, model)
        self._close_settings_panel()
        page.wait_for_timeout(200)
        return settings

    def _toggle_checked(self, panel, label_text: str) -> bool:
        """mat-button-toggle labels (720p/360p, x1..x4, เฟรม/องค์ประกอบ, every
        aspect ratio, every duration) are ALL rendered at once regardless of
        which is selected — `"720p" in body` is true whether or not 720p is
        the active choice. The selected option alone carries the
        `mat-button-toggle-checked` class on the <mat-button-toggle> wrapper,
        one level above the clickable <button>; that class is the only
        reliable read-back."""
        el = panel.locator("mat-button-toggle").filter(has_text=label_text).first
        if el.count() == 0:
            return False
        return "mat-button-toggle-checked" in (el.get_attribute("class") or "")

    def read_settings(self, dur_s: int, resolution: str = "720p", aspect: str = "9:16",
                      model: str = "Omni 1.1 Flash") -> dict:
        page = self.page
        panel = page.locator("flow-prompt-box-settings")
        if panel.count() == 0:
            # Panel already closed — the collapsed pill's flattened text is
            # the only signal left for facets it actually renders (model,
            # aspect, resolution, duration); mode/quantity aren't shown
            # collapsed at all, so they can't be contradicted from here.
            body = page.evaluate("() => document.body.innerText")
            return {
                "model_omni": model in body,
                "mode_ingredients": True,
                "aspect": aspect in body,
                "qty_x1": True,
                "resolution": resolution in body,
                "duration": f"{dur_s} วินาที" in body,
            }
        body = panel.evaluate("el => el.innerText")
        return {
            "model_omni": model in body,
            "mode_ingredients": self._toggle_checked(panel, "องค์ประกอบ"),
            "aspect": self._toggle_checked(panel, aspect),
            "qty_x1": self._toggle_checked(panel, "x1"),
            "resolution": self._toggle_checked(panel, resolution),
            "duration": self._toggle_checked(panel, f"{dur_s} วินาที") or f"ความยาว\n{dur_s} วินาที" in body,
        }

    def chip_count(self) -> int:
        """CORRECTED 2026-09-19 (task-a09ed18a, live dry-run): a chip is
        <flow-ingredient-chip><flow-*-ingredient-chip>...</...>, not the
        outdated `span.mention-chip[data-entity-id]` (0 matches, always).
        `flow-ingredient-chip` alone is page-wide — every past generation
        card in the feed renders its own (19+ on a modest project) — so this
        must scope to the composer's own bar, `<flow-ingredient-bar
        class="prompt-ingredient-bar">`, confirmed to appear exactly once."""
        return self.page.locator("flow-ingredient-bar flow-ingredient-chip").count()

    def attach_chip(self, handle: str) -> bool:
        """Attach one ingredient by searching the picker's full dataset.

        Live DOM probe 2026-09-19: the picker renders only ten virtualized
        ``.asset-item`` rows, so scanning rendered rows reports valid assets as
        missing. Its search field is the unique page-level
        ``input[aria-label=ค้นหา]``; it is not a DOM descendant of the visible
        ``[role=dialog]`` overlay. The separate project search uses
        ``aria-label=ค้นหาเนื้อหา``. Search forces the matching asset to render.
        Row click may attach directly or
        open a preview with เพิ่มไปยังพรอมต์, so success is always the live
        composer chip count increasing, never merely a click returning.
        """
        page = self.page
        name = handle.lstrip("@")
        before = self.chip_count()

        # 2026-09-25 (flow.google.com project UI): the picker is no longer a
        # [role=dialog]; it opens as a CDK overlay pane (tabs ทั้งหมด/รูปภาพ/
        # วิดีโอ/เสียง/ตัวละคร, search "ค้นหาเนื้อหา", .asset-item rows) with a dark
        # backdrop that swallows clicks until it is closed. Accept either shape.
        # Scope to the whole overlay container: anchoring on a pane that
        # :has(.asset-item) lost the locator the moment the search emptied the list.
        PICKER = '[role="dialog"]:visible, .cdk-overlay-container:has(input[aria-label="ค้นหาเนื้อหา"])'

        def close_picker() -> None:
            try:
                dialog = page.locator('[role="dialog"]:visible').last
                if dialog.count():
                    dialog.locator('button[aria-label="ปิด"]').first.click(
                        timeout=3000, force=True)
                    dialog.wait_for(state="hidden", timeout=3000)
                if page.locator(".cdk-overlay-backdrop-showing").count():
                    page.keyboard.press("Escape")
                page.wait_for_timeout(200)
            except Exception:
                pass

        try:
            close_picker()  # a half-open picker's backdrop blocks the button
            page.locator(
                'button[aria-label="เพิ่มองค์ประกอบลงในช่องพรอมต์"]'
            ).first.click(timeout=3000)
            dialog = page.locator(PICKER).last
            dialog.wait_for(state="visible", timeout=4000)
            # Current mobile layout labels the picker search "ค้นหาเนื้อหา";
            # older desktop builds used "ค้นหา". Scope both the search and
            # result rows to the dialog so the project-feed search cannot be
            # mistaken for the ingredient picker.
            search = dialog.locator(
                'input[aria-label="ค้นหาเนื้อหา"], input[aria-label="ค้นหา"]'
            ).first
            search.wait_for(state="visible", timeout=3000)

            row = dialog.locator(".asset-item").filter(
                has_text=picker_row_pattern(handle)).first
            matched_query = None
            # 2026-09-25: uploaded images carry no "@" in their names, so "@x"
            # returns nothing — but the unfiltered list is still on screen for a
            # moment, the row "matches", then the debounced search empties the
            # list and the click times out on a vanished row. Bare name first,
            # and let the search settle before looking for the row.
            for query in (name, handle):
                search.fill("")
                search.fill(query)
                page.wait_for_timeout(1200)
                try:
                    row.wait_for(state="visible", timeout=4000)
                    matched_query = query
                    break
                except Exception:
                    pass
            if matched_query is None:
                rendered_rows = []
                rows = dialog.locator(".asset-item:visible")
                for i in range(min(rows.count(), 20)):
                    rendered_rows.append(rows.nth(i).inner_text(timeout=1000))
                _log(
                    f"  attach_chip({handle}): no matching row after picker "
                    f"queries={[handle, name]!r} value={search.input_value()!r} "
                    f"rows={rendered_rows!r}"
                )
                close_picker()
                return False

            # 2026-09-23: image-category rows (@police_uniform) re-render while
            # their thumbnails load — the call log read "element was detached
            # from the DOM, retrying" until the 3 s timeout, on 7 attaches in
            # one afternoon. Let the results settle, then give the click long
            # enough for Playwright's own re-resolve-on-detach to land.
            page.wait_for_timeout(800)
            row.click(timeout=10_000)
            for _ in range(4):
                if self.chip_count() > before:
                    return True
                page.wait_for_timeout(250)

            page.get_by_text(
                "เพิ่มไปยังพรอมต์", exact=False
            ).first.click(timeout=3000)
            for _ in range(12):
                if self.chip_count() > before:
                    return True
                page.wait_for_timeout(250)

            _log(f"  attach_chip({handle}): click landed but chip count did not increase")
            close_picker()
            return False
        except Exception as e:
            # A direct attach can close its dialog while a pending locator is
            # resolving; trust the effect at the composer, not that stale UI.
            if self.chip_count() > before:
                return True
            _log(f"  attach_chip({handle}) failed: {e!r}")
            close_picker()
            return False

    def paste_prompt(self, text: str) -> None:
        """CORRECTED 2026-09-19 (task-a09ed18a, live dry-run): typing the
        prompt character-by-character (`keyboard.type`) mashed the sheet's
        blank-line paragraph breaks together with NO separator at all
        ("staircase.In a narrow...", one word run-on) — CDP key events don't
        drive this editor's own paragraph-insertion logic the way a real
        paste does. `keyboard.insert_text()` (CDP Input.insertText, the same
        primitive a paste uses) reproduces every paragraph break correctly.
        The editor still re-normalizes blank-line COUNT on its own terms —
        see normalize_prompt_whitespace() for why the mismatch check must
        compare content, not exact newline counts."""
        box = self.page.locator('[contenteditable="true"]').first
        box.click()
        self.page.keyboard.press("ControlOrMeta+A")
        self.page.keyboard.press("Backspace")
        box.evaluate("el => el.focus()")
        self.page.keyboard.insert_text(text)
        self._last_dialogue = card_fragment(text)

    def read_prompt_text(self) -> str:
        return self.page.locator('[contenteditable="true"]').first.inner_text()

    def read_credit_estimate(self) -> int:
        """The estimate ("การสร้างจะใช้ N เครดิต") is rendered ONLY inside the
        `<flow-prompt-box-settings>` overlay panel — confirmed live
        2026-09-19: it is present in document.body.innerText while the panel
        is open and gone the instant it closes. BANCHI-SHOOT-BRIEF.md calls
        for reading it "immediately before Submit", so this reopens the
        panel fresh each time rather than reusing a value cached from
        set_settings, and leaves the page exactly as it found it (closes
        the panel again if it opened it)."""
        page = self.page
        panel = page.locator("flow-prompt-box-settings")
        opened_here = panel.count() == 0
        if opened_here:
            for _ in range(5):
                if panel.count():
                    break
                try:
                    page.locator(
                        'button[aria-label="ทริกเกอร์การตั้งค่า"]'
                    ).first.click(timeout=3000, force=True)
                except Exception:
                    pass
                page.wait_for_timeout(400)
            for _ in range(3):
                try:
                    txt = panel.evaluate("el => el.innerText") if panel.count() else ""
                except Exception:
                    txt = ""
                if "วินาที" in txt:
                    break
                try:
                    panel.get_by_text("วิดีโอ", exact=True).first.click(timeout=2000)
                except Exception:
                    pass  # already on วิดีโอ from an earlier open this session
                page.wait_for_timeout(300)
        try:
            text = panel.evaluate("el => el.innerText") if panel.count() else ""
        except Exception:
            text = ""
        if opened_here:
            self._close_settings_panel()
            page.wait_for_timeout(200)
        est = parse_credit_estimate(text)
        if est is None:
            raise EstimateUnreadable(
                "could not read live credit estimate from the panel — "
                "STOP, not a zero: an unreadable price is not a free price")
        return est

    def submit(self, expected_chip_count: int | None = None) -> None:
        if self.dry_run:
            raise RuntimeError(
                "BUG: FlowBrowser.submit() called while dry_run is set — "
                "dry-run must be structurally incapable of spending credits "
                "(task-04851451: 15 real generations fired past two "
                "control-flow-only guards while iteration 2 edited this "
                "file between manual runs)")
        if expected_chip_count is not None:
            actual = self.chip_count()
            if actual != expected_chip_count:
                raise ChipCountMismatch(expected_chip_count, actual)
        self._feed_before = self.feed_signature()
        self.page.locator('button[aria-label="เริ่มสร้าง"]').first.click()
        self._submit_notice = self._capture_submit_notice()

    FEED_BATCH = 'div[class*="batch-container"]'

    def feed_signature(self) -> tuple[int, str]:
        """(rendered batch count, start of the newest batch's text). The feed
        lists newest first, so a submit that produced a card changes this."""
        try:
            batches = self.page.locator(self.FEED_BATCH)
            n = batches.count()
            head = batches.first.inner_text()[:300] if n else ""
            return n, head
        except Exception:
            return -1, ""

    def _capture_submit_notice(self) -> str:
        """What Flow said right after Submit, kept for the ledger note.

        2026-09-23: four submits (banchi 149, 151, 179 x2) left no card in the
        feed at all, and nothing recorded why — the runner only ever looked
        for a finished clip. A screenshot and any alert/snackbar text are the
        evidence an A/B needs."""
        page = self.page
        try:
            page.wait_for_timeout(4000)
        except Exception:
            pass
        texts = []
        for sel in ('[role="alert"]', "mat-snack-bar-container", ".mdc-snackbar",
                    '[role="status"]', "simple-snack-bar"):
            try:
                loc = page.locator(sel)
                for i in range(min(loc.count(), 3)):
                    t = loc.nth(i).inner_text().strip()
                    if t and t not in texts:
                        texts.append(t[:200])
            except Exception:
                pass
        try:
            shots = LOG_PATH.parent / "submit-shots"
            shots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shots / f"{datetime.now():%Y%m%d-%H%M%S}.png"))
        except Exception:
            pass
        note = " | ".join(texts)
        if note:
            _log(f"  flow said after submit: {note!r}")
        return note

    def poll_result(self, timeout_s: int = COMPLETION_TIMEOUT_S) -> dict:
        """CORRECTED 2026-09-19 (task-04851451, live read-only check):
        [aria-label="Download"]/[aria-label="ดาวน์โหลด"] match ZERO elements
        on this account — a run polling for them times out after
        COMPLETION_TIMEOUT_S on every success, exactly as REPORT-iter2
        documented happening to its own proof shot. Submit navigates to the
        clip's own /edit/<uuid> page (CMO_Knowledge_Flow_Omni1.1, "capture each clip's
        id at SUBMIT"); Flow itself fetches the signed CDN URL to render
        that page's <video>, which _on_response captures. Nudging a muted
        play() every poll is what reliably triggers that fetch — proven
        live against an already-completed clip (200, 381529 bytes, ffprobe
        confirmed 4.01s h264+aac).

        MERGED 2026-09-23 (main's task-b8a9a714 decide layer + the branch's
        new-batch check): a refusal counts only when it is in the NEWEST batch,
        after the feed changed since Submit — main's whole-page scan would read
        an old refused card anywhere in the feed as this shot being moderated.
        decide('browser.page_state', extract_state(page)) is kept for the
        page-level states it exists for: a CONFIDENT signed_out or error stops
        the wait; everything else keeps polling."""
        page = self.page
        start = time.time()
        baseline = len(self._captured_video_urls)
        before = getattr(self, "_feed_before", None)
        self._last_card_try = 0.0
        while time.time() - start < timeout_s:
            # CORRECTED 2026-09-23: only the NEWEST batch, and only once the
            # feed has actually changed since Submit, may count as this shot.
            # The old check took the first element on the page carrying the
            # shot's dialogue — for a re-shot scene that is the OLD take's
            # finished card, so four submits that produced no card at all
            # (149, 151, 179 x2) read as "completed card found but download
            # not ready" for eight minutes each, and a later pull fetched the
            # old plainclothes takes as if they were the new ones.
            result_text = ""
            newest = None
            now = self.feed_signature()
            if before is None or feed_changed(before, now):
                try:
                    batch0 = page.locator(self.FEED_BATCH).first
                    if batch0.count():
                        t = batch0.inner_text()
                        if not self._last_dialogue or self._last_dialogue in t:
                            newest, result_text = batch0, t
                except Exception:
                    pass
            elif ("/edit/" not in getattr(page, "url", "/edit/")
                  and time.time() - start > NO_CARD_S):
                return {"status": "no_card",
                        "text": getattr(self, "_submit_notice", "") or ""}
            if is_refusal_text(result_text):
                m = re.search(r"ล้มเหลว[^\n]*\n[^\n]*", result_text)
                return {"status": "refusal", "text": m.group(0) if m else "ล้มเหลว"}
            state_text = extract_state(page)
            decision = decide_tool.decide("browser.page_state", state_text)
            choice = decision.choice if _decision_is_confident(decision) else None
            if choice in ("signed_out", "error"):
                return {"status": "stopped", "text": state_text, "reason": choice}
            if choice == "moderated":
                # With a feed on the page, only THIS shot's batch may be read
                # as moderated — an older refused card anywhere in the feed
                # must not stop a healthy shot. Without a feed (the clip
                # editor, or a page that cannot report one) main's page-level
                # reading stands.
                if now[0] < 0:
                    scoped = state_text
                elif newest is not None:
                    scoped = result_text
                else:
                    scoped = ""
                if scoped:
                    sd = decision if scoped is state_text else decide_tool.decide(
                        "browser.page_state", scoped[:1500])
                    if (sd.choice if _decision_is_confident(sd) else None) == "moderated":
                        action = decide_tool.decide("browser.moderation_action", scoped[:1500])
                        action_choice = action.choice if _decision_is_confident(action) else None
                        return {"status": "refusal", "text": scoped,
                                "moderation_choice": action_choice}
            in_editor = "/edit/" in getattr(page, "url", "/edit/")
            if in_editor and len(self._captured_video_urls) > baseline:
                return {"status": "download", "text": ""}
            # The editor may load the video before poll_result() installs its
            # baseline, or serve it entirely from Chrome's disk cache. In both
            # cases there is no *new* response event, but currentSrc still
            # exposes the same signed CDN URL used by download_card().
            try:
                current_src = (page.locator("video").first.evaluate(
                    "v => v.currentSrc || v.src") if in_editor else None)
                if current_src and CDN_VIDEO_RE.search(current_src):
                    self._captured_video_urls.append(current_src)
                    return {"status": "download", "text": ""}
            except Exception:
                pass
            # Current Flow mobile layout stays on the project feed after
            # Submit instead of navigating to /edit/<uuid>. Once the new card
            # appears, identify it by the shot's unique dialogue, open it, and
            # capture/download its CDN URL using the same cache-safe path as
            # `pull`.
            # Open the new card only once it is FINISHED, and never sit in it: a card opened
            # while still rendering never yields a URL (see CARD_OPEN_WAIT_S). A failed open
            # goes back to the feed and is retried after CARD_RETRY_S.
            if (newest is not None and "/edit/" not in page.url
                    and card_is_finished(result_text)
                    and time.time() - getattr(self, "_last_card_try", 0) >= CARD_RETRY_S):
                card = newest.locator("flow-grid-tile-container").first
                if card.count():
                    self._last_card_try = time.time()
                    try:
                        self._pending_download = self.download_card(card)
                        return {"status": "download", "text": ""}
                    except Exception:
                        _log("finished card unavailable; back to the feed")
                        try:
                            page.goto(self._project_url, wait_until="domcontentloaded", timeout=60_000)
                            self.mute_all_media()
                        except Exception:
                            pass
            try:
                page.evaluate(
                    "() => { const v = document.querySelector('video'); "
                    "if (v) { v.muted = true; v.play().catch(() => {}); } }")
            except Exception:
                pass
            time.sleep(POLL_S)
        return {"status": "timeout", "text": ""}

    def _fetch_captured_video(self) -> Path:
        if not self._captured_video_urls:
            raise RuntimeError(
                "no flow-content.google/video/ response ever observed on "
                "this page — nothing to download")
        url = self._captured_video_urls[-1]
        resp = self.page.request.get(url)
        if resp.status != 200:
            raise RuntimeError(f"CDN fetch failed: HTTP {resp.status}")
        import tempfile
        path = Path(tempfile.mkdtemp()) / "clip.mp4"
        path.write_bytes(resp.body())
        return path

    def _close_download_menus(self) -> None:
        """Dismiss Material menus explicitly, never with Escape."""
        page = self.page
        for _ in range(3):
            backdrops = page.locator(
                ".cdk-overlay-backdrop.cdk-overlay-backdrop-showing")
            visible = [backdrops.nth(i) for i in range(backdrops.count())
                       if backdrops.nth(i).is_visible()]
            if not visible:
                return
            visible[-1].click(force=True)
            page.wait_for_timeout(150)
            # Some Material submenu backdrops consume the click without
            # closing the parent menu. Toggle the editor's already-expanded
            # More button directly; this is the menu's own close action.
            expanded = page.locator(
                'button[aria-label="ตัวเลือกเพิ่มเติม"][aria-expanded="true"]')
            if expanded.count() and expanded.first.is_visible():
                expanded.first.click(force=True)
                page.wait_for_timeout(150)
        remaining = page.locator(
            ".cdk-overlay-backdrop.cdk-overlay-backdrop-showing:visible")
        if remaining.count():
            raise RuntimeError("download menu backdrop would not close")

    def _open_enabled_download_menu(self):
        """Open More and wait until Flow has made Download available.

        The editor route renders before its media model. During that gap the
        genuine Download item exists but carries ``disabled=true`` and cannot
        open the resolution submenu. Reopen the menu while the clip finishes
        initializing instead of mistaking that transient DOM for a selector
        failure.
        """
        page = self.page
        more = page.locator('button[aria-label="ตัวเลือกเพิ่มเติม"]').first
        more.wait_for(state="visible", timeout=30_000)
        deadline = time.time() + 60
        while time.time() < deadline:
            self._close_download_menus()
            more.click()
            download_menu = page.locator('[role="menuitem"]').filter(
                has_text=re.compile(r"ดาวน์โหลด(?:สื่อ|คลิป)")).first
            download_menu.wait_for(state="visible", timeout=5_000)
            if download_menu.is_enabled():
                return download_menu
            self._close_download_menus()
            page.wait_for_timeout(1_000)
        raise RuntimeError(
            "Download stayed disabled for 60s; the editor media did not load")

    def _download_1080p_from_editor(self) -> Path:
        """Use Flow's free 1080p export and wait for the real download.

        Live DOM, 2026-09-20: editor More -> `ดาวน์โหลดสื่อ` (hover) ->
        `1080p / เพิ่มความละเอียดแล้ว`. The neighbouring 4K option says
        `50 เครดิต`; validate_download_option() makes it structurally
        impossible for this path to click a paid entry.
        """
        page = self.page
        if "/edit/" not in page.url:
            raise RuntimeError(
                "1080p upscale requires the clip editor /edit/<id> route")
        try:
            download_menu = self._open_enabled_download_menu()
            option = None
            for _ in range(3):
                download_menu.hover()
                page.wait_for_timeout(500)
                candidate = page.locator(
                    '[role="menuitem"]', has_text="1080p").first
                if candidate.count() and candidate.is_visible():
                    option = candidate
                    break
            if option is None:
                raise RuntimeError(
                    "1080p submenu did not appear after hovering Download")
            validate_download_option(option.inner_text(), "1080p")
            with page.expect_download(timeout=UPSCALE_TIMEOUT_S * 1000) as info:
                option.click()
            download = info.value
            suffix = Path(download.suggested_filename).suffix or ".mp4"
            path = Path(tempfile.mkdtemp()) / f"flow-1080p{suffix}"
            download.save_as(str(path))
            return path
        except Exception:
            self._close_download_menus()
            raise

    def download(self) -> Path:
        """Download the configured export, defaulting to free 1080p upscale."""
        if self._pending_download is not None:
            path = self._pending_download
            self._pending_download = None
            return path
        if self.download_resolution in ("720p", "1080p"):
            card = self.find_card_by_dialogue(self._last_dialogue)
            if card is None:
                raise RuntimeError("original clip card unavailable")
            return self.download_card(card)
        return self._fetch_captured_video()

    def find_card_by_dialogue(self, fragment: str, unique: bool = False):
        # `pull` may start on an editor URL left by a previous target. Return
        # to the project feed, then use its search input so virtualized cards
        # outside the rendered viewport can be found. Searching by dialogue is
        # the production's documented unique-key convention.
        page = self.page
        if not self._project_url:
            raise RuntimeError("project URL unavailable — attach() must run first")
        # Navigate even when already on the feed: this clears a stale search,
        # picker, or other overlay left by an interrupted retrieval.
        page.goto(self._project_url, wait_until="domcontentloaded", timeout=60_000)
        self.mute_all_media()
        search = page.locator('input[aria-label="ค้นหา"]')
        search.first.wait_for(state="visible", timeout=30_000)
        search.first.fill(fragment)
        batches = page.locator("div.batch-container").filter(has_text=fragment)
        try:
            batches.first.wait_for(state="visible", timeout=10_000)
        except Exception:
            return None
        # A narrated fallback phrase is short and may also match another shot's batch, so it
        # must match exactly one. A dialogue key or --search keeps the first batch: a re-rolled
        # shot has several batches with the same prompt.
        if unique and batches.count() != 1:
            return None
        card = batches.first.locator("flow-grid-tile-container").first
        return card if card.count() else None

    def _download_from_editor_button(self, resolution: str) -> Path:
        """New clip-editor UI, read live 2026-09-26: a top-level button [aria-label="ดาวน์โหลดสื่อ"]
        opens 270p GIF / 720p ขนาดดั้งเดิม / 1080p เพิ่มความละเอียดแล้ว / 4K · 50 เครดิต. The editor
        now draws the clip into a canvas and creates no <video> until play is pressed — which the
        CEO's never-press-play rule forbids — so the CDN-capture path found nothing for a clip opened
        before it finished or opened a second time (taachang S58/S70/S73). This path needs no playback."""
        page = self.page
        try:
            btn = page.locator('button[aria-label="ดาวน์โหลดสื่อ"]').first
            btn.wait_for(state="visible", timeout=20_000)
        except Exception:
            raise PullFailure("no_download_button") from None
        deadline = time.time() + 60
        try:
            while not btn.is_enabled() and time.time() < deadline:
                page.wait_for_timeout(1_000)
            if not btn.is_enabled():
                raise PullFailure("no_download_button")
        except Exception:
            raise PullFailure("no_download_button") from None
        try:
            btn.click()
        except Exception:
            raise PullFailure("no_download_button") from None
        try:
            option = page.locator('[role="menuitem"]', has_text=resolution).first
            option.wait_for(state="visible", timeout=10_000)
            validate_download_option(option.inner_text(), resolution)
        except Exception:
            if resolution == "720p":
                raise PullFailure("no_free_720p_item") from None
            raise
        wait_s = UPSCALE_TIMEOUT_S if resolution == "1080p" else 120
        try:
            with page.expect_download(timeout=wait_s * 1000) as info:
                option.click()
            download = info.value
            suffix = Path(download.suggested_filename).suffix or ".mp4"
            path = Path(tempfile.mkdtemp()) / f"flow-{resolution}{suffix}"
            download.save_as(str(path))
            return path
        except Exception:
            raise PullFailure("download_timeout") from None

    def download_card(self, card) -> Path:
        """Pull the matched original; preserve the legacy 360p path."""
        if self.download_resolution in ("720p", "1080p"):
            return self.pull_original(card)
        baseline = len(self._captured_video_urls)
        card.click()
        self.page.wait_for_timeout(1000)
        try:
            self.page.evaluate(MUTE_JS)
        except Exception:
            pass
        deadline = time.time() + min(COMPLETION_TIMEOUT_S, CARD_OPEN_WAIT_S)
        while time.time() < deadline and len(self._captured_video_urls) <= baseline:
            # A clip already played in this Chrome profile may come entirely
            # from disk cache, producing no response event. The signed CDN URL
            # is still exposed as video.currentSrc, so capture that directly.
            try:
                current_src = self.page.locator("video").first.evaluate(
                    "v => v.currentSrc || v.src")
                if current_src and CDN_VIDEO_RE.search(current_src):
                    self._captured_video_urls.append(current_src)
                    break
            except Exception:
                pass
            try:
                self.page.evaluate(
                    "() => { const v = document.querySelector('video'); "
                    "if (v) { v.muted = true; v.play().catch(() => {}); } }")
            except Exception:
                pass
            self.page.wait_for_timeout(1000)
        if len(self._captured_video_urls) <= baseline:
            raise RuntimeError(
                "card opened but no new flow-content.google/video/ URL "
                "appeared before timeout — refusing to reuse a prior clip URL")
        return self._fetch_captured_video()

    def pull_original(self, card) -> Path:
        """Open this tile's editor and download its free original-size export."""
        self._original_download = None
        self._original_clip_id = None
        try:
            card.locator("flow-video-tile").first.click()
            self.page.wait_for_url(
                re.compile(r"/edit/[a-zA-Z0-9-]+(?:[/?#]|$)"), timeout=30_000)
            match = re.search(r"/edit/([a-zA-Z0-9-]+)(?:[/?#]|$)", self.page.url)
            if not match:
                raise PullFailure("no_edit_route")
            self._original_clip_id = match.group(1)
        except Exception:
            raise PullFailure("no_edit_route") from None
        try:
            self.mute_all_media()
        except Exception:
            raise PullFailure("no_edit_route") from None
        path = self._download_from_editor_button("720p")
        self._original_download = path
        return path

    def upscale_original(self) -> Path:
        if not self._original_clip_id or not self._project_url:
            raise RuntimeError("clip editor identity unavailable")
        self.page.goto(self._project_url.rstrip('/') + '/edit/' + self._original_clip_id,
                       wait_until="domcontentloaded", timeout=60_000)
        self.mute_all_media()
        try:
            return self._download_from_editor_button("1080p")
        except Exception:
            self._close_download_menus()
            return self._download_1080p_from_editor()


def save_verified_download(browser, downloaded, dest, shot_no, duration, resolution, aspect):
    """Original first; a failed/invalid upscale must never replace that file."""
    original = getattr(browser, "_original_download", None) == downloaded
    clip = extract_clip(downloaded, dest, shot_no)
    ok, reason = verify_clip(clip, duration,
                             expected_resolution="720p" if original else resolution,
                             aspect=aspect)
    if original and ok:
        clip_id = browser._original_clip_id or "unknown"
        _log(f"clip {clip_id}: verified {clip.name}")
        if resolution == "1080p":
            try:
                upgrade = browser.upscale_original()
                candidate = extract_clip(upgrade, Path(tempfile.mkdtemp()), shot_no)
                valid, upgraded_reason = verify_clip(
                    candidate, duration, expected_resolution="1080p", aspect=aspect)
                if not valid:
                    raise RuntimeError("upscale verification failed")
                # Stage on the destination filesystem so a failed copy cannot
                # truncate the verified original we promise to retain.
                with tempfile.TemporaryDirectory(dir=dest) as staging:
                    replacement = Path(staging) / clip.name
                    shutil.copyfile(candidate, replacement)
                    replacement.replace(clip)
                reason = upgraded_reason
            except Exception:
                _log(f"clip {clip_id}: upscale failed; kept verified 720p {clip.name}")
    return clip, ok, reason


# ── the runner ───────────────────────────────────────────────────────────────

def _submit_or_raise(browser: FlowBrowser, spent_this_run: int, estimate: int,
                      cap: int, expected_chip_count: int,
                      expect_gb: float | None = None,
                      project: str | None = None,
                      max_credits: float | None = None) -> None:
    """The ONLY call site for browser.submit() in the whole runner. All
    four money/correctness guards are re-checked here, immediately before
    the call — task-04851451: cmd_run already had a cap check and a
    dry-run check ahead of its one submit() call, in that same order, and
    15 real generations still fired while iteration 2 edited the
    surrounding code between manual runs. Centralizing the check into the
    only function that can spend means a future edit has to remove a guard
    from inside this function, not just avoid tripping over one two lines
    above a call. expected_chip_count is forwarded into submit() itself
    (see ChipCountMismatch) rather than checked only here, so a caller
    skipping this wrapper entirely still can't spend with the wrong
    references attached.

    check_free_space() moved here task-2b587031 iteration 1 (CTO review):
    it originally sat right before browser.download(), AFTER this call —
    a disk-space refusal there still spent the credits on a generation
    that then wasn't even downloaded. It belongs beside the other three
    guards for exactly the reason this docstring already gives."""
    if browser.dry_run:
        raise RuntimeError("BUG: _submit_or_raise called while dry_run is set")
    if spend_cap_exceeded(spent_this_run, estimate, max_credits):
        raise SpendCapReached(spent_this_run, estimate, max_credits)
    if credit_cap_exceeded(spent_this_run, estimate, cap):
        raise CreditCapExceeded(spent_this_run, estimate, cap)
    check_free_space(expect_gb=expect_gb, project=project)
    browser.submit(expected_chip_count=expected_chip_count)


def _attempt_chip(browser: FlowBrowser, handle: str, tries: int = 2) -> bool:
    """One retry, and only while the chip count has not moved.

    2026-09-23: attach_chip found the @cop_wit_uniform_A row and then timed out
    clicking it on 3 of 5 shots, while the same handle attached cleanly on the
    other 2 — a flaky click, not a missing asset. Each failure cost nothing but
    sent the shot to needs_model. A retry is safe because it runs only when the
    count is unchanged, and the pre-submit hard gate still compares the TOTAL
    count to the sheet, so a late double attach can never reach Submit.
    """
    before = browser.chip_count()
    for _ in range(tries):
        browser.attach_chip(handle)
        for _ in range(5):
            if browser.chip_count() > before:
                return True
            time.sleep(1.5)
    return False


def cmd_run(args: argparse.Namespace, browser_factory=FlowBrowser) -> int:
    """browser_factory is overridable so tests can exercise this control
    flow (e.g. the chip-count hard gate) against a stub instead of a real
    Playwright/CDP connection — nothing else about the CLI changes."""
    sheet_path = Path(args.sheet)
    ledger_path = Path(args.ledger)
    global LOG_PATH
    LOG_PATH = resolve_log_path(ledger_path, getattr(args, "log", None))
    try:
        dest = resolve_dest(args.dest)
    except DestForbidden as e:
        _log(f"REFUSED: {e}")
        return 1
    only = parse_only(args.only) if args.only else None

    flow_ledger.init_ledger(sheet_path, ledger_path)
    rows = flow_ledger.load_ledger(ledger_path)
    sheet_shots = {s["shot"]: s for s in flow_ledger.parse_sheet(sheet_path)}
    for shot in sheet_shots.values():
        try:
            effective_duration(shot["dur_s"], args.force_duration)
        except argparse.ArgumentTypeError as exc:
            _log(f"REFUSED: shot {shot['shot']}: {exc}")
            return 1

    todo = [n for n in sorted(rows)
            if rows[n]["status"] not in ("verified", "refused")
            and (only is None or n in only)]
    if not todo:
        _log("nothing to do")
        return 0

    if args.force_duration is not None:
        _log(f"*** FORCE-DURATION OVERRIDE ACTIVE: {args.force_duration}s overrides "
             f"every shot's sheet duration in this run, for BOTH the composer's "
             f"duration setting AND verify_clip's tolerance — PROOF SHOTS ONLY, "
             f"never use this for a production run ***")

    if getattr(args, "resolution", None) == "360p":
        size = "640x360" if args.aspect == "16:9" else "360x640"
        _log(f"360p run: verify target is {size} (original captured file, {args.aspect}; skips 1080p upscale for throwaway test)")

    max_credits = getattr(args, "max_credits", None)
    credit_cap = effective_credit_cap(getattr(args, "credit_cap", None), max_credits)
    if credit_cap is None:
        _log("run needs --credit-cap or --max-credits (at least one); nothing was attached or spent")
        return 2

    browser = browser_factory()
    # Set immediately after construction, before anything else can touch
    # the browser — FlowBrowser.submit() itself refuses while this is set
    # (structural, not "the control flow happens not to call it").
    browser.dry_run = args.dry_run
    if getattr(args, "resolution", None) == "360p":
        browser.download_resolution = "360p"
    else:
        browser.download_resolution = getattr(args, "download_resolution", "1080p")
    cdp_url = flow_cdp.pick_cdp_url(getattr(args, "cdp_url", None))
    browser.cdp_url = cdp_url
    spent_this_run = 0
    spend_cap_hit = False
    try:
        try:
            browser.attach()
            browser.mute_all_media()
        except Exception as exc:
            _log(f"cannot attach to Chrome: {type(exc).__name__}: {exc}")
            unresp = getattr(browser, "_unresponsive_tab_ids", None) or []
            if unresp:
                _log(f"unresponsive flow tab id(s): {', '.join(unresp)}")
            _log("is windows/flow-chrome-debug.cmd running on winbox, "
                 "logged in, with the project tab open?")
            return 1
        _log(f"attached + muted, {len(todo)} row(s) to attempt")

        for n in todo:
            row = rows[n]
            shot = sheet_shots.get(n)
            if shot is None:
                _log(f"shot {n}: not in sheet — skip")
                continue
            dur_s = effective_duration(shot["dur_s"], args.force_duration)
            # Clear any note from a prior failed attempt on this row before
            # trying again — CTO, 19 Sep: a stale "chip never attached" note
            # from an earlier run survived next to a fresh "submitted"
            # status, reading as if the CURRENT attempt was the broken one.
            row["note"] = ""
            try:
                # Flow composer state outlives this Python process. Reset at
                # every shot boundary so retries cannot inherit prompt/chips
                # from a prior dry-run or another shot. This must precede
                # set_settings(): navigation resets those facets too.
                browser.reset_composer()
                settings = browser.set_settings(dur_s, args.resolution, args.aspect, args.model)
                bad = [k for k, v in settings.items() if not v]
                if bad:
                    row["status"], row["note"] = "needs_model", f"settings not confirmed: {bad}"
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: needs_model — {row['note']}")
                    continue

                attach_fail = None
                for handle in shot["chips"]:
                    if not _attempt_chip(browser, handle):
                        attach_fail = handle
                        break
                if attach_fail:
                    row["status"], row["note"] = "needs_model", f"chip never attached: {attach_fail}"
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: needs_model — {row['note']}")
                    continue

                # HARD GATE (CTO, 19 Sep, live proof run task-a09ed18a): a
                # per-handle "count increased" check is not proof the RIGHT
                # count is attached — a shot submitted 2026-09-19T19:03:31
                # despite an attach_chip() timeout logged one second
                # earlier, because _attempt_chip's polling loop alone
                # decided the count had moved. Re-verify the TOTAL live
                # chip count against what this shot needs, one last time,
                # right before anything that can spend credits. A mismatch
                # here is needs_model and MUST NOT reach submit.
                live_chip_count = browser.chip_count()
                if live_chip_count != len(shot["chips"]):
                    row["status"] = "needs_model"
                    row["note"] = (f"chip count mismatch after attach: expected "
                                    f"{len(shot['chips'])}, found {live_chip_count}")
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: needs_model — {row['note']}")
                    continue

                browser.paste_prompt(shot["prompt"])
                actual = browser.read_prompt_text()
                if normalize_prompt_whitespace(actual) != normalize_prompt_whitespace(shot["prompt"]):
                    browser.paste_prompt(shot["prompt"])
                    actual = browser.read_prompt_text()
                    if normalize_prompt_whitespace(actual) != normalize_prompt_whitespace(shot["prompt"]):
                        row["status"], row["note"] = "needs_model", "prompt mismatch after retry"
                        flow_ledger.save_ledger(ledger_path, rows)
                        _log(f"shot {n}: needs_model — prompt mismatch")
                        continue

                estimate = browser.read_credit_estimate()
                if spend_cap_exceeded(spent_this_run, estimate, max_credits):
                    _log(spend_cap_message(spent_this_run, max_credits))
                    spend_cap_hit = True
                    break
                if credit_cap_exceeded(spent_this_run, estimate, credit_cap):
                    _log(f"CAP REACHED: spent={spent_this_run} + estimate={estimate} "
                         f"> cap={credit_cap} — stopping the whole run")
                    break

                if args.dry_run:
                    _log(f"DRY-RUN shot {n}: settings={settings} chips={shot['chips']} "
                         f"resolution={args.resolution} dur_s={dur_s} "
                         f"prompt_verified=True estimate={estimate} credits — stopping before Submit")
                    return 0

                _submit_or_raise(browser, spent_this_run, estimate, credit_cap,
                                  expected_chip_count=len(shot["chips"]),
                                  expect_gb=args.expect_gb, project=args.project,
                                  max_credits=max_credits)
                row["attempts"] = str(int(row.get("attempts") or 0) + 1)
                row["status"] = "submitted"
                flow_ledger.save_ledger(ledger_path, rows)
                spent_this_run += estimate
                _log(f"shot {n}: submitted (attempt {row['attempts']}, est {estimate} credits)")

                result = browser.poll_result()
                hazard = _poll_hazard_or_none(result)
                if hazard == "escalate_ceo":
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: ESCALATE_CEO — {result['text']!r} — "
                         f"human call only, never auto-retry — exiting")
                    sys.exit(f"shot {n}: escalate_ceo — {result['text']!r}")
                elif hazard:
                    row["status"] = "failed"
                    row["note"] = f"decide: {hazard} — {result['text']!r}"
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: STOPPED (decide: {hazard}) — halting the "
                         f"whole run, never guess past this: {result['text']!r}")
                    break
                elif result["status"] == "refusal" and int(row["attempts"]) == 1:
                    _log(f"shot {n}: refused — re-firing identical prompt once (refunded)")
                    _submit_or_raise(browser, spent_this_run, estimate, credit_cap,
                                  expected_chip_count=len(shot["chips"]),
                                  expect_gb=args.expect_gb, project=args.project,
                                  max_credits=max_credits)
                    row["attempts"] = "2"
                    flow_ledger.save_ledger(ledger_path, rows)
                    result = browser.poll_result()
                    hazard = _poll_hazard_or_none(result)
                    if hazard == "escalate_ceo":
                        flow_ledger.save_ledger(ledger_path, rows)
                        _log(f"shot {n}: ESCALATE_CEO — {result['text']!r} — "
                             f"human call only, never auto-retry — exiting")
                        sys.exit(f"shot {n}: escalate_ceo — {result['text']!r}")
                    elif hazard:
                        row["status"] = "failed"
                        row["note"] = f"decide: {hazard} — {result['text']!r}"
                        flow_ledger.save_ledger(ledger_path, rows)
                        _log(f"shot {n}: STOPPED (decide: {hazard}) after re-fire "
                             f"— halting the whole run: {result['text']!r}")
                        break

                if result["status"] == "refusal":
                    row["status"], row["note"] = "refused", result["text"]
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: refused — {result['text']!r}")
                    continue
                if result["status"] == "no_card":
                    row["status"] = "failed"
                    row["note"] = ("submit produced no card"
                                   + (f": {result['text']}" if result["text"] else "")
                                   + " — see state/banchi/submit-shots/")
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: failed — {row['note']}")
                    continue
                if result["status"] == "timeout":
                    row["status"], row["note"] = "failed", "timeout"
                    flow_ledger.save_ledger(ledger_path, rows)
                    _log(f"shot {n}: failed — timeout")
                    continue

                earlier = earlier_takes(ledger_path, n)
                row["status"] = "generated"
                flow_ledger.save_ledger(ledger_path, rows)

                downloaded = browser.download()
                time.sleep(DOWNLOAD_GAP_S)
                expected_resolution = (
                    args.resolution if getattr(args, "resolution", None) == "360p"
                    else browser.download_resolution
                )
                clip_path, ok, reason = save_verified_download(
                    browser, downloaded, dest, n, dur_s, expected_resolution, args.aspect)
                row["file"] = str(clip_path)
                row["status"] = "downloaded"
                flow_ledger.save_ledger(ledger_path, rows)

                row["sha256"] = sha256_file(clip_path)
                row["got_dur"] = reason
                dup = duplicate_take_reason(row["sha256"], earlier)
                if dup:
                    # Not renamed: the file IS a take we already have, and on a
                    # same-dest re-fire it may be the very path of that take.
                    row["status"], row["note"], reason = "failed", dup, dup
                elif ok:
                    row["status"] = "verified"
                else:
                    bad_path = clip_path.with_name("bad-" + clip_path.name)
                    clip_path.rename(bad_path)
                    row["file"], row["status"], row["note"] = str(bad_path), "failed", reason
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: {row['status']} — {reason}")

            except ChipCountMismatch as e:
                # Same severity as the pre-check hard gate above (needs_model,
                # try the next shot) — this is a per-shot reference problem,
                # not a run-wide money-safety issue like the two below.
                row["status"], row["note"] = "needs_model", f"chip count mismatch at submit: {e!r}"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: needs_model — chip count mismatch caught inside "
                     f"submit() itself: {e!r}")
                continue
            except EstimateUnreadable as e:
                row["status"], row["note"] = "failed", f"estimate unreadable: {e!r}"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: CREDIT ESTIMATE UNREADABLE — STOPPING THE WHOLE "
                     f"RUN, not just this shot (an unreadable price is not a "
                     f"free price): {e!r}")
                break
            except CreditCapExceeded as e:
                row["status"], row["note"] = "failed", f"cap exceeded: {e!r}"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: CAP REACHED (backstop) — stopping the whole run: {e!r}")
                break
            except SpendCapReached as e:
                row["status"], row["note"] = "failed", f"spend cap: {e!r}"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: {spend_cap_message(spent_this_run, max_credits)} (backstop)")
                spend_cap_hit = True
                break
            except InsufficientFreeSpace as e:
                row["status"], row["note"] = "failed", f"space: {e!r}"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: REFUSED (space) — stopping the whole run: {e!r}")
                break
            except Exception as e:
                row["status"], row["note"] = "failed", f"exception: {e!r}"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: EXCEPTION {e!r}")
                continue
    finally:
        browser.close()

    print(flow_ledger.status_summary(ledger_path))
    if spend_cap_hit:
        print(spend_cap_message(spent_this_run, max_credits))
        return EXIT_SPEND_CAP
    final = flow_ledger.load_ledger(ledger_path)
    attempted = [n for n in todo if final[n]["status"] != "todo"]
    all_ok = all(final[n]["status"] == "verified" for n in attempted) if attempted else True
    return 0 if all_ok else 1


def cmd_pull(args: argparse.Namespace) -> int:
    sheet_path = Path(args.sheet)
    ledger_path = Path(args.ledger)
    global LOG_PATH
    LOG_PATH = resolve_log_path(ledger_path, getattr(args, "log", None))
    try:
        dest = resolve_dest(args.dest)
    except DestForbidden as e:
        _log(f"REFUSED: {e}")
        return 1
    only = parse_only(args.only) if args.only else None

    flow_ledger.init_ledger(sheet_path, ledger_path)
    rows = flow_ledger.load_ledger(ledger_path)
    sheet_shots = {s["shot"]: s for s in flow_ledger.parse_sheet(sheet_path)}

    targets = [n for n in sorted(rows)
               if rows[n]["status"] != "verified" and (only is None or n in only)]
    if not targets:
        _log("nothing to pull")
        return 0

    cdp_url = flow_cdp.pick_cdp_url(getattr(args, "cdp_url", None))
    browser = FlowBrowser(cdp_url=cdp_url)
    browser.download_resolution = getattr(args, "download_resolution", "1080p")
    try:
        try:
            browser.attach()
            browser.mute_all_media()
        except Exception as exc:
            _log(f"cannot attach to Chrome: {type(exc).__name__}: {exc}")
            unresp = getattr(browser, "_unresponsive_tab_ids", None) or []
            if unresp:
                _log(f"unresponsive flow tab id(s): {', '.join(unresp)}")
            _log("is windows/flow-chrome-debug.cmd running on winbox, "
                 "logged in, with the project tab open?")
            return 1
        for n in targets:
            row = rows[n]
            shot = sheet_shots.get(n)
            dialogue = card_fragment(shot["prompt"]) if shot else None
            fallback = shot is not None and dialogue is None
            if getattr(args, "search", None):
                if len(targets) != 1:
                    raise SystemExit("--search needs exactly one target shot (--only N)")
                if shot and args.search not in shot["prompt"]:
                    raise SystemExit(f"--search text is not in shot {n}'s current prompt — "
                                     "it would find some other card")
                dialogue = args.search
                fallback = False
            card = None
            if fallback:
                for candidate in prompt_search_candidates(shot["prompt"]):
                    try:
                        card = browser.find_card_by_dialogue(candidate, unique=True)
                    except Exception:
                        card = None
                    if card is not None:
                        dialogue = candidate
                        break
            elif dialogue:
                try:
                    card = browser.find_card_by_dialogue(dialogue)
                except Exception:
                    card = None
            if card is None:
                row["status"], row["note"] = "needs_model", "needs --search"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: needs --search")
                continue
            try:
                check_free_space(expect_gb=args.expect_gb, project=args.project)
            except InsufficientFreeSpace as e:
                row["status"], row["note"] = "failed", f"space: {e!r}"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: REFUSED (space) — stopping the whole pull: {e!r}")
                break
            earlier = earlier_takes(ledger_path, n)
            # A transient editor failure can recover after re-finding the tile.
            downloaded, last_code = None, "no_edit_route"
            for attempt in range(4):
                try:
                    downloaded = browser.download_card(card)
                    break
                except RuntimeError as e:
                    last_code = e.code if isinstance(e, PullFailure) else "no_edit_route"
                    _log(f"shot {n}: retry {attempt + 1} {last_code}")
                    try:
                        card = browser.find_card_by_dialogue(dialogue, unique=fallback)
                    except Exception:
                        card = None
                    if card is None:
                        break
            if downloaded is None:
                row["status"], row["note"] = "failed", last_code
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: failed {last_code}")
                continue
            time.sleep(DOWNLOAD_GAP_S)
            try:
                clip_path, ok, reason = save_verified_download(
                    browser, downloaded, dest, n, shot["dur_s"],
                    browser.download_resolution, args.aspect)
            except Exception:
                row["status"], row["note"] = "failed", "verify_failed"
                flow_ledger.save_ledger(ledger_path, rows)
                _log(f"shot {n}: failed verify_failed")
                continue
            try:
                row["file"] = str(clip_path)
                row["sha256"] = sha256_file(clip_path)
                row["got_dur"] = reason
                dup = duplicate_take_reason(row["sha256"], earlier)
                if dup:
                    row["status"], row["note"] = "failed", "verify_failed"
                elif ok:
                    row["status"] = "verified"
                else:
                    bad_path = clip_path.with_name("bad-" + clip_path.name)
                    clip_path.rename(bad_path)
                    row["file"], row["status"], row["note"] = str(bad_path), "failed", "verify_failed"
            except Exception:
                row["status"], row["note"] = "failed", "verify_failed"
            flow_ledger.save_ledger(ledger_path, rows)
            _log(f"shot {n}: verified" if row["status"] == "verified"
                 else f"shot {n}: failed verify_failed")
    finally:
        browser.close()

    print(flow_ledger.status_summary(ledger_path))
    return 0 if all(rows[n]["status"] == "verified" for n in targets) else 1


def cmd_status(args: argparse.Namespace) -> int:
    print(flow_ledger.status_summary(Path(args.ledger)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    # --dest is required unless $WORK_DIR is set, in which case it defaults
    # to $WORK_DIR/out (resolve_dest) — WORK_DIR unset keeps argparse's own
    # "required" error byte-for-byte identical to before this task.
    dest_required = not _work_dir()
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter,
                                  allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", allow_abbrev=False)
    p_run.add_argument("--aspect", choices=["9:16", "16:9"], default="9:16")
    p_run.add_argument("--sheet", required=True)
    p_run.add_argument("--ledger", required=True)
    p_run.add_argument("--dest", required=dest_required,
                        help="Output dir for downloaded clips. Optional when "
                             "$WORK_DIR is set (defaults to $WORK_DIR/out); "
                             "required otherwise.")
    p_run.add_argument("--credit-cap", type=int, default=None,
                        help="Stop the whole run before a Submit that would take its credits past N. "
                             "At least one of --credit-cap / --max-credits is required; with "
                             "--max-credits alone it is used as the cap too.")
    p_run.add_argument("--max-credits", type=spend_cap_arg, default=None,
                        help="Run Inbox spend label: stop before any Submit that would take this "
                             "run's credits past N; prints 'spend cap reached: spent X of N credits' "
                             "and exits 3. Enough on its own (also used as --credit-cap).")
    p_run.add_argument("--only", default=None)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--resolution", choices=["720p", "360p"], default="720p",
                        help="Composer resolution facet — read back off the "
                             "settings row like the other settings.")
    p_run.add_argument(
        "--download-resolution", choices=["1080p", "720p"], default="1080p",
        help="Export resolution. Defaults to Flow's free 1080p upscale; 4K "
             "is intentionally unsupported because it costs 50 credits.")
    p_run.add_argument("--model", choices=["Omni 1.1 Flash", "Omni 1.2 Flash"],
                       default="Omni 1.1 Flash", help="Composer model; verified by page read-back.")
    p_run.add_argument("--force-duration", type=duration_seconds, default=None,
                        help="PROOF SHOTS ONLY. Integer 3-15 seconds. Overrides the sheet's per-shot "
                             "duration for both the composer's duration setting "
                             "and verify_clip's tolerance.")
    p_run.add_argument("--expect-gb", type=float, default=None,
                        help="Estimated total output size for this run, in GB — "
                             "highest-priority check_free_space() estimate source "
                             "(config space_check, CEO ruling 2026-09-23). Falls "
                             "back to $WORK_EXPECT_GB, then "
                             "space_check.estimates_gb[--project], then "
                             "space_check.default_estimate_gb.")
    p_run.add_argument("--project", default=None,
                        help="Project key into config space_check.estimates_gb. "
                             "Falls back to $WORK_PROJECT.")
    p_run.add_argument("--cdp-url", dest="cdp_url", default=None,
                        help="Flow automation Chrome's CDP endpoint. Defaults to "
                             "$FLOW_CDP, else the winbox default (tools/flow_cdp.py).")
    p_run.add_argument("--log", default=None,
                        help="Override the log path. Defaults to <ledger dir>/flow_shoot.log.")
    p_run.set_defaults(func=cmd_run)

    p_pull = sub.add_parser("pull", allow_abbrev=False)
    p_pull.add_argument("--aspect", choices=["9:16", "16:9"], default="9:16")
    p_pull.add_argument("--sheet", required=True)
    p_pull.add_argument("--ledger", required=True)
    p_pull.add_argument("--dest", required=dest_required,
                         help="Output dir for downloaded clips. Optional when "
                              "$WORK_DIR is set (defaults to $WORK_DIR/out); "
                              "required otherwise.")
    p_pull.add_argument("--only", default=None)
    p_pull.add_argument(
        "--download-resolution", choices=["1080p", "720p"], default="1080p",
        help="Export resolution. Defaults to Flow's free 1080p upscale.")
    p_pull.add_argument(
        "--search", default=None,
        help="Search text instead of the shot's dialogue, for ONE shot. A re-shoot "
             "keeps its dialogue, so a dialogue search returns the OLD take's card "
             "(banchi 149/151, 2026-09-23). Pass a phrase only the new prompt has.")
    p_pull.add_argument("--expect-gb", type=float, default=None,
                         help="Estimated total output size for this pull, in GB — "
                              "see --expect-gb under `run` for the full estimate "
                              "order (config space_check).")
    p_pull.add_argument("--project", default=None,
                         help="Project key into config space_check.estimates_gb. "
                              "Falls back to $WORK_PROJECT.")
    p_pull.add_argument("--cdp-url", dest="cdp_url", default=None,
                         help="Flow automation Chrome's CDP endpoint. Defaults to "
                              "$FLOW_CDP, else the winbox default (tools/flow_cdp.py).")
    p_pull.add_argument("--log", default=None,
                         help="Override the log path. Defaults to <ledger dir>/flow_shoot.log.")
    p_pull.set_defaults(func=cmd_pull)

    p_status = sub.add_parser("status", allow_abbrev=False)
    p_status.add_argument("--ledger", required=True)
    p_status.set_defaults(func=cmd_status)

    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.cmd == "run" and args.credit_cap is None and args.max_credits is None:
        ap.error("run: give --credit-cap or --max-credits (at least one)")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
