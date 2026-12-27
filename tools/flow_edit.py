#!/usr/bin/env python3
"""Pinned Windows worker for flow_edit_card; bootstrap/serve uses only stdlib.

Core logic (`run_job`) is offline-testable with a fake backend. On winbox,
`serve()` owns the exact same exclusive lock file as `flow_shoot_card_remote.py`
(`C:\\mooniex\\flowcard\\exclusive.lock`), checks for competing Flow processes,
and runs `edit()` only from the sha256-verified copy of this file.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Protocol
import urllib.request

CDP = "http://127.0.0.1:9226"
FLOW_URL_BASE = "https://flow.google.com/project/"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9-]+$")
EDIT_URL_RE = re.compile(
    r"^https://flow\.google\.com/project/([A-Za-z0-9-]+)/edit/"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
MIN_CLIPS = 1
MAX_CLIPS = 4

MUTE_JS = """
(() => {
  const silence = (el) => { try { el.muted = true; el.volume = 0; el.pause(); } catch (_) {} };
  document.querySelectorAll('video, audio').forEach(silence);
  if (!window.__mxMuted) {
    window.__mxMuted = true;
    new MutationObserver(() => document.querySelectorAll('video, audio').forEach(silence))
      .observe(document.documentElement, { childList: true, subtree: true });
  }
})();
"""


@dataclass(frozen=True)
class EditClip:
    input_name: str
    input_sha256: str
    output_name: str
    prompt: str
    project_id: str
    edit_url: str | None = None

    @property
    def project_url(self) -> str:
        return FLOW_URL_BASE + self.project_id

    @property
    def edit_id(self) -> str | None:
        if not self.edit_url:
            return None
        m = EDIT_URL_RE.fullmatch(self.edit_url)
        return m.group(2) if m else None


@dataclass(frozen=True)
class EditJob:
    clips: tuple[EditClip, ...]


def validate_filename(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not NAME_RE.fullmatch(value) or value in (".", ".."):
        raise ValueError(f"invalid {field_name}: {value!r}")
    if ".." in value or "/" in value or "\\" in value:
        raise ValueError(f"invalid {field_name}: {value!r}")
    return value


def validate_edit_url(value: Any, project_id: str, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"invalid {field_name}: must be a string")
    m = EDIT_URL_RE.fullmatch(value)
    if not m:
        raise ValueError(
            f"invalid {field_name}: must be https://flow.google.com/project/{project_id}/edit/<uuid> "
            "with no query or fragment"
        )
    if m.group(1) != project_id:
        raise ValueError(
            f"invalid {field_name}: project id {m.group(1)!r} does not match clip project_id {project_id!r}"
        )
    return value


def parse_job_dict(data: Any) -> EditJob:
    if not isinstance(data, dict):
        raise ValueError("job file must be a JSON object")
    raw_clips = data.get("clips")
    if not isinstance(raw_clips, list):
        raise ValueError("job 'clips' must be a list")
    if not (MIN_CLIPS <= len(raw_clips) <= MAX_CLIPS):
        raise ValueError(f"job must contain {MIN_CLIPS} to {MAX_CLIPS} clips, got {len(raw_clips)}")
    clips: list[EditClip] = []
    seen_outputs: set[str] = set()
    for idx, item in enumerate(raw_clips):
        if not isinstance(item, dict):
            raise ValueError(f"clip[{idx}] must be an object")
        inp = validate_filename(item.get("input"), f"clip[{idx}].input")
        out = validate_filename(item.get("output"), f"clip[{idx}].output")
        if out in seen_outputs:
            raise ValueError(f"duplicate output name in job: {out!r}")
        seen_outputs.add(out)
        sha = item.get("input_sha256")
        if not isinstance(sha, str) or not HEX64_RE.fullmatch(sha):
            raise ValueError(f"invalid clip[{idx}].input_sha256")
        pid = item.get("project_id")
        if not isinstance(pid, str) or not PROJECT_ID_RE.fullmatch(pid):
            raise ValueError(f"invalid clip[{idx}].project_id: {pid!r}")
        prompt = item.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError(f"clip[{idx}].prompt must be a non-empty string")
        edit_url = validate_edit_url(item.get("edit_url"), pid, f"clip[{idx}].edit_url")
        clips.append(EditClip(
            input_name=inp,
            input_sha256=sha.lower(),
            output_name=out,
            prompt=prompt,
            project_id=pid,
            edit_url=edit_url,
        ))
    return EditJob(clips=tuple(clips))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_ledger(ledger_path: Path) -> list[dict[str, Any]]:
    if not ledger_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def _append_ledger_fsync(ledger_path: Path, entry: dict[str, Any]) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _emit_ledger_row(ledger_path: Path, entry: dict[str, Any], *, fail_on_print: bool = False) -> None:
    """Write and fsync entry to the per-job ledger, then print LEDGER_ROW for live streaming."""
    _append_ledger_fsync(ledger_path, entry)
    try:
        print("LEDGER_ROW " + json.dumps(entry, ensure_ascii=False), flush=True)
    except Exception:
        if fail_on_print:
            raise


def _ledger_summary(rows: list[dict[str, Any]]) -> tuple[set[str], int]:
    """Return (outputs already reserved/clicked, total credits reserved-or-spent).

    A reserve row paired with an ``aborted`` row (matching ``reserve_id``) was never
    confirmed or clicked, so it is neither counted as spent nor marked as seen.
    """
    aborted_ids = {
        str(r.get("reserve_id"))
        for r in rows
        if r.get("event") == "aborted" and r.get("reserve_id")
    }
    seen: set[str] = set()
    total = 0
    for row in rows:
        event = row.get("event")
        output = str(row.get("output") or "")
        if event == "reserve" and output:
            rid = row.get("reserve_id")
            if rid and str(rid) in aborted_ids:
                continue
            seen.add(output)
            price = row.get("price")
            if isinstance(price, int) and price > 0:
                total += price
    return seen, total


def _safe_read_balance(backend: "FlowEditBackend", project_url: str) -> int | None:
    try:
        val = backend.read_balance(project_url)
    except Exception:
        return None
    if not isinstance(val, int) or isinstance(val, bool) or val < 0:
        return None
    return val


class FlowEditBackend(Protocol):
    def read_balance(self, project_url: str) -> int | None: ...
    def prepare_editor(self, clip: EditClip, input_dir: Path) -> str: ...
    def type_prompt(self, clip: EditClip) -> None: ...
    def read_price(self, resolution: str) -> int | None: ...
    def click_generate(self, clip: EditClip) -> None: ...
    def wait_for_result(self, clip: EditClip) -> str: ...
    def download_output(self, clip: EditClip, out_dir: Path) -> Path: ...
    def close(self) -> None: ...


def run_job(
    job: EditJob,
    *,
    max_credits: int,
    ledger_path: Path,
    dry_run: bool,
    resolution: str,
    input_dir: Path,
    out_dir: Path,
    backend: FlowEditBackend,
    confirm_reserve=None,
) -> dict[str, Any]:
    """Run 1..4 Flow Video Edits with strict pre-click pricing, fsync reserve, and balance checks.

    Exit codes:
      0 = ok (all eligible clips done or dry-run completed)
      2 = already submitted / skipped / unknown error
      3 = over cap or over balance
      4 = unreadable price, unreadable balance, or validation/input error
      5 = generation failed (counted at full price, no retry)
      6 = balance drop larger than quoted price
    """
    if not isinstance(max_credits, int) or isinstance(max_credits, bool) or max_credits <= 0:
        raise ValueError("max_credits must be a positive int")

    rows = _load_ledger(ledger_path)
    already_seen, reserved_total = _ledger_summary(rows)
    out_dir.mkdir(parents=True, exist_ok=True)

    run_reserved = 0
    balance_start: int | None = None
    balance_last: int | None = None
    completed: list[str] = []
    skipped: list[str] = []
    exit_code = 0
    stop_reason = ""

    try:
        for clip in job.clips:
            if clip.output_name in already_seen:
                print(f"SKIP_ALREADY_IN_LEDGER {clip.output_name}", flush=True)
                skipped.append(clip.output_name)
                continue

            bal_before = _safe_read_balance(backend, clip.project_url)
            if bal_before is None:
                print(f"ABORT_BALANCE_UNREADABLE {clip.output_name}", flush=True)
                exit_code = 4
                stop_reason = "balance_unreadable"
                break
            if balance_start is None:
                balance_start = bal_before
            balance_last = bal_before
            print(f"BALANCE_BEFORE {clip.output_name}={bal_before}", flush=True)

            edit_url = backend.prepare_editor(clip, input_dir)
            if "/edit/" not in edit_url:
                print(f"ABORT_NOT_IN_EDITOR {clip.output_name} url={edit_url}", flush=True)
                exit_code = 4
                stop_reason = "not_in_editor"
                break

            backend.type_prompt(clip)
            price = backend.read_price(resolution)
            print(f"PRICE {clip.output_name}={price}", flush=True)
            if price is None or not isinstance(price, int) or isinstance(price, bool) or price <= 0:
                print(f"ABORT_PRICE_UNREADABLE {clip.output_name}", flush=True)
                exit_code = 4
                stop_reason = "price_unreadable"
                break

            if run_reserved + price > max_credits:
                print(
                    f"ABORT_OVER_CAP {clip.output_name} reserved={run_reserved} price={price} cap={max_credits}",
                    flush=True,
                )
                exit_code = 3
                stop_reason = "over_cap"
                break

            if price > bal_before:
                print(
                    f"ABORT_OVER_BALANCE {clip.output_name} price={price} balance={bal_before}",
                    flush=True,
                )
                exit_code = 3
                stop_reason = "over_balance"
                break

            if dry_run:
                print(f"DRY_RUN_OK {clip.output_name} price={price}", flush=True)
                completed.append(clip.output_name)
                continue

            # Write and fsync the reserve and stream LEDGER_ROW BEFORE the single click site.
            # If emitting/printing fails, DO NOT click.
            reserve_id = f"{clip.output_name}:{time.time_ns()}"
            reserve_row = {
                "event": "reserve",
                "reserve_id": reserve_id,
                "output": clip.output_name,
                "input": clip.input_name,
                "input_sha256": clip.input_sha256,
                "project_id": clip.project_id,
                "price": price,
                "balance_before": bal_before,
                "resolution": resolution,
                "ts": time.time(),
            }
            if clip.edit_url:
                reserve_row["edit_url"] = clip.edit_url
            try:
                _emit_ledger_row(ledger_path, reserve_row, fail_on_print=True)
            except Exception as exc:
                print(f"ABORT_RESERVE_EMIT_FAILED {clip.output_name} error={exc}", flush=True)
                exit_code = 2
                stop_reason = "reserve_emit_failed"
                break

            # Wait for Contabo's ACK (after local fsync) before clicking.
            if confirm_reserve is not None:
                try:
                    confirmed = bool(confirm_reserve(reserve_row))
                except Exception:
                    confirmed = False
                if not confirmed:
                    _emit_ledger_row(ledger_path, {
                        "event": "aborted",
                        "reserve_id": reserve_id,
                        "output": clip.output_name,
                        "price": price,
                        "reason": "reserve_not_confirmed",
                        "ts": time.time(),
                    })
                    print(f"ABORT_RESERVE_NOT_CONFIRMED {clip.output_name}", flush=True)
                    exit_code = 2
                    stop_reason = "reserve_not_confirmed"
                    break

            already_seen.add(clip.output_name)
            reserved_total += price
            run_reserved += price
            # Mark balance_last unknown until re-read after the click.
            balance_last = None

            # THE SINGLE CLICK SITE. Never retried. Any exception after reserve writes summary & exits 2.
            try:
                backend.click_generate(clip)
                print(f"SUBMITTED {clip.output_name} price={price}", flush=True)
                status = backend.wait_for_result(clip)
            except Exception as exc:
                bal_after = _safe_read_balance(backend, clip.project_url)
                balance_last = bal_after
                _emit_ledger_row(ledger_path, {
                    "event": "unknown",
                    "output": clip.output_name,
                    "price": price,
                    "balance_before": bal_before,
                    "balance_after": bal_after,
                    "error": str(exc),
                    "ts": time.time(),
                })
                print(f"ABORT_UNKNOWN_RESULT {clip.output_name} error={exc}", flush=True)
                exit_code = 2
                stop_reason = "unknown_result"
                break

            if status != "done":
                bal_after = _safe_read_balance(backend, clip.project_url)
                balance_last = bal_after
                _emit_ledger_row(ledger_path, {
                    "event": "failed",
                    "output": clip.output_name,
                    "price": price,
                    "balance_before": bal_before,
                    "balance_after": bal_after,
                    "status": status,
                    "ts": time.time(),
                })
                print(f"ABORT_GEN_FAILED {clip.output_name} status={status}", flush=True)
                exit_code = 5 if status == "failed" else 2
                stop_reason = f"gen_{status}"
                break

            try:
                saved = backend.download_output(clip, out_dir)
                valid_output = saved.is_file() and saved.stat().st_size > 0
                out_sha = sha256_file(saved) if valid_output else ""
            except Exception as exc:
                bal_after = _safe_read_balance(backend, clip.project_url)
                balance_last = bal_after
                _emit_ledger_row(ledger_path, {
                    "event": "unknown",
                    "output": clip.output_name,
                    "price": price,
                    "balance_before": bal_before,
                    "balance_after": bal_after,
                    "error": f"download_failed: {exc}",
                    "ts": time.time(),
                })
                print(f"ABORT_DOWNLOAD_FAILED {clip.output_name} error={exc}", flush=True)
                exit_code = 2
                stop_reason = "unknown_result"
                break

            bal_after = _safe_read_balance(backend, clip.project_url)
            balance_last = bal_after
            drop = (bal_before - bal_after) if bal_after is not None else None

            if not valid_output or out_sha == clip.input_sha256:
                _emit_ledger_row(ledger_path, {
                    "event": "unknown",
                    "output": clip.output_name,
                    "price": price,
                    "balance_before": bal_before,
                    "balance_after": bal_after,
                    "drop": drop,
                    "sha256": out_sha,
                    "reason": "missing_or_empty_output" if not valid_output else "output_matches_input",
                    "ts": time.time(),
                })
                print(f"ABORT_UNKNOWN_OUTPUT {clip.output_name} sha256={out_sha}", flush=True)
                exit_code = 2
                stop_reason = "unknown_result"
                break

            _emit_ledger_row(ledger_path, {
                "event": "done",
                "output": clip.output_name,
                "price": price,
                "balance_before": bal_before,
                "balance_after": bal_after,
                "drop": drop,
                "sha256": out_sha,
                "ts": time.time(),
            })
            completed.append(clip.output_name)

            if bal_after is None:
                print(f"ABORT_BALANCE_AFTER_UNREADABLE {clip.output_name}", flush=True)
                exit_code = 4
                stop_reason = "balance_after_unreadable"
                break
            print(f"BALANCE_AFTER {clip.output_name}={bal_after} DROP={drop}", flush=True)
            if drop is not None and drop > price:
                print(
                    f"ABORT_BALANCE_DROP_TOO_LARGE {clip.output_name} drop={drop} price={price}",
                    flush=True,
                )
                exit_code = 6
                stop_reason = "balance_drop_too_large"
                break
    finally:
        backend.close()

    return {
        "exit": exit_code,
        "stop_reason": stop_reason,
        "balance_before": balance_start,
        "balance_after": balance_last,
        "run_reserved": run_reserved,
        "ledger_reserved_total": reserved_total,
        "completed": completed,
        "skipped": skipped,
        "dry_run": dry_run,
    }


class PlaywrightFlowEditBackend:
    """Real Playwright backend over winbox CDP port 9226. Never closes tabs it did not open."""

    def __init__(self, cdp_url: str = CDP) -> None:
        self.cdp_url = cdp_url
        self._pw = None
        self._browser = None
        self._ctx = None
        self._page = None
        self._opened_pages: list[Any] = []

    def _ensure_page(self, project_url: str):
        if self._pw is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
            self._ctx = self._browser.contexts[0]
        project_id = project_url.rsplit("/project/", 1)[1]
        pat = re.compile(r"https://flow\.google\.com/(?:[^?#]*/)?project/" + re.escape(project_id) + r"(?:[/?#]|$)")
        existing = [p for c in self._browser.contexts for p in c.pages if pat.match(p.url)]
        if existing:
            self._page = sorted(existing, key=lambda p: "/edit/" in p.url)[0]
        else:
            self._page = self._ctx.new_page()
            self._opened_pages.append(self._page)
            self._page.goto(project_url, wait_until="domcontentloaded", timeout=35000)
            self._page.wait_for_timeout(4500)
        self._page.set_viewport_size({"width": 1600, "height": 1000})
        self._page.evaluate(MUTE_JS)
        return self._page

    @staticmethod
    def _read_balance_once(pg) -> int | None:
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(300)
        pg.evaluate("document.querySelectorAll('.cdk-overlay-backdrop').forEach(x => x.click())")
        pg.wait_for_timeout(300)
        pg.evaluate("document.querySelector('[aria-label=\"รายละเอียดบัญชี\"]')?.click()")
        pg.wait_for_timeout(1200)
        txt = pg.inner_text("body") or ""
        pg.keyboard.press("Escape")
        pg.evaluate("document.querySelectorAll('.cdk-overlay-backdrop').forEach(x => x.click())")
        m = re.search(r"เครดิต Google Flow\s*([\d,]+)\s*เครดิต", txt)
        return int(m.group(1).replace(",", "")) if m else None

    def read_balance(self, project_url: str) -> int | None:
        pg = self._ensure_page(project_url)
        val = self._read_balance_once(pg)
        if val is not None:
            return val
        # Issue #1125: after a clip save, the edit page may hide the balance popup.
        # Return to the project page once and re-read, then fail closed as before.
        pg.goto(project_url, wait_until="domcontentloaded", timeout=35000)
        pg.wait_for_timeout(4500)
        pg.evaluate(MUTE_JS)
        return self._read_balance_once(pg)

    @staticmethod
    def _tile_selector(name: str) -> str:
        stem = Path(name).stem
        names = [name] if stem == name else [name, stem]
        return ", ".join(
            f'flow-grid-tile-container[role="group"][aria-label="{n}"]'
            for n in names
        )

    @staticmethod
    def _prompt_box(pg):
        return pg.locator('div[role="textbox"][aria-label^="อธิบายวิธีแก้ไขวิดีโอนี้"]')

    @staticmethod
    def _label_pattern(name: str) -> re.Pattern[str]:
        return re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_.-])")

    def find_tile(self, pg, label: str, timeout_s: int = 20):
        """Find the single flow-grid-tile-container[role=group] matching `label` or its stem exactly.

        Returns None ONLY when search ran properly and no matching tile exists.
        Raises RuntimeError when 2+ tiles match, when the search button/input is
        missing or errors, or when the file name appears as page text during search
        without a matching tile. Search is cleared when returning None or raising;
        callers that receive a tile must clear search after clicking it.
        """
        tile = pg.locator(self._tile_selector(label))
        cnt = tile.count()
        if cnt > 1:
            raise RuntimeError(f"multiple tiles matched {label!r}: count={cnt}")
        if cnt == 1:
            return tile.first
        used_search = False
        try:
            search_input = pg.locator('input[aria-label="ค้นหา"]')
            if search_input.count() == 0:
                pg.locator('button[aria-label="ค้นหา"]').first.click()
                pg.wait_for_timeout(400)
                search_input = pg.locator('input[aria-label="ค้นหา"]')
            if search_input.count() == 0:
                raise RuntimeError(f"search input did not appear for {label}")
            search_input.first.fill(Path(label).stem)
            used_search = True
            for _ in range(timeout_s * 2):
                cnt = tile.count()
                if cnt > 1:
                    raise RuntimeError(f"multiple tiles matched {label!r}: count={cnt}")
                if cnt == 1:
                    return tile.first
                pg.wait_for_timeout(500)
            body_text = pg.inner_text("body") or ""
            if self._label_pattern(label).search(body_text):
                labels = self._mp4_tile_labels(pg, limit=20)
                raise RuntimeError(
                    f"clip tile not found (text visible, no matching tile): {label}; visible .mp4 labels={labels}"
                )
        except RuntimeError:
            if used_search:
                self.clear_search(pg)
            raise
        except Exception as exc:
            if used_search:
                self.clear_search(pg)
            raise RuntimeError(f"search box failed while looking for {label}: {exc}") from exc
        if used_search:
            self.clear_search(pg)
        return None

    def clear_search(self, pg) -> None:
        try:
            search_input = pg.locator('input[aria-label="ค้นหา"]')
            if search_input.count() > 0:
                search_input.first.fill("")
                pg.wait_for_timeout(400)
        except Exception:
            pass

    def _mp4_tile_labels(self, pg, limit: int = 20) -> list[str]:
        try:
            raw = pg.evaluate(
                "() => [...document.querySelectorAll('[aria-label]')]"
                ".map(e => e.getAttribute('aria-label') || '')"
                ".filter(s => s.toLowerCase().endsWith('.mp4'))"
            )
        except Exception:
            return []
        seen: set[str] = set()
        out: list[str] = []
        for item in raw or []:
            if isinstance(item, str) and item not in seen:
                seen.add(item)
                out.append(item)
                if len(out) >= limit:
                    break
        return out

    def prepare_editor(self, clip: EditClip, input_dir: Path) -> str:
        fp = input_dir / clip.input_name
        if not fp.is_file():
            raise FileNotFoundError(f"input file missing on winbox: {fp}")
        actual_sha = sha256_file(fp)
        if actual_sha != clip.input_sha256:
            raise ValueError(f"input sha256 mismatch for {clip.input_name}: {actual_sha} != {clip.input_sha256}")

        if clip.edit_url:
            pg = self._ensure_page(clip.project_url)
            pg.goto(clip.edit_url, wait_until="domcontentloaded", timeout=35000)
            pg.wait_for_timeout(4500)
            pg.evaluate(MUTE_JS)
            for _ in range(45):
                txt = pg.inner_text("body") or ""
                if "กำลัง..." not in txt and re.search(r"00:0\d", txt):
                    break
                pg.wait_for_timeout(2000)
            pg.wait_for_timeout(1500)
            if "/edit/" not in pg.url or (clip.edit_id and clip.edit_id.lower() not in pg.url.lower()):
                raise RuntimeError(f"edit_url did not stay on {clip.edit_id}: url={pg.url}")
            if self._prompt_box(pg).count() == 0:
                raise RuntimeError("edit page is empty: clip deleted or wrong edit_url")
            return pg.url

        pg = self._ensure_page(clip.project_url)
        pg.goto(clip.project_url, wait_until="domcontentloaded", timeout=35000)
        pg.wait_for_timeout(4500)
        pg.evaluate(MUTE_JS)

        tile = self.find_tile(pg, fp.name)
        if tile is None:
            pg.get_by_label("เมนูเพิ่มสื่อ").click()
            pg.wait_for_timeout(800)
            mi = pg.locator('[role="menuitem"]').filter(has_text=re.compile(r"^\s*(?:upload\s+)?อัปโหลด\s*$")).first
            if mi.count() == 0:
                mi = pg.locator('[role="menuitem"]').filter(has_text=re.compile(r"อัปโหลด")).first
            with pg.expect_file_chooser(timeout=10000) as fc_info:
                mi.click()
            fc_info.value.set_files(str(fp))
            for _ in range(90):
                pg.wait_for_timeout(1000)
                acc = pg.evaluate("""() => {
                  const b = [...document.querySelectorAll('button')].find(x => (x.innerText || '').trim() === 'ฉันยอมรับ');
                  if (b) {
                    const r = b.getBoundingClientRect();
                    if (r.width > 10 && r.height > 10) return {x: r.left + r.width / 2, y: r.top + r.height / 2};
                  }
                  return null;
                }""")
                if acc:
                    pg.mouse.click(acc["x"], acc["y"])
                    pg.wait_for_timeout(1500)
                if pg.locator(self._tile_selector(fp.name)).count() > 0:
                    break
            else:
                raise RuntimeError(f"upload timeout for {fp.name}")
            pg.wait_for_timeout(4000)
            tile = self.find_tile(pg, fp.name)

        if tile is None:
            labels = self._mp4_tile_labels(pg, limit=20)
            raise RuntimeError(f"clip tile not found: {fp.name}; visible .mp4 labels={labels}")

        try:
            box = tile.bounding_box()
            if not box:
                raise RuntimeError(f"tile has no bounding box: {fp.name}")
            pg.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        finally:
            self.clear_search(pg)
        pg.wait_for_timeout(3500)
        pg.evaluate(MUTE_JS)
        if "/edit/" not in pg.url:
            eb = pg.evaluate("""() => {
              const cands = [...document.querySelectorAll('button, a, [role="button"]')].filter(el => {
                const t = (el.innerText || '').trim();
                const a = el.getAttribute('aria-label') || '';
                return /แก้ไข/.test(t) || /แก้ไข|Edit/i.test(a);
              });
              if (!cands.length) return null;
              const r = cands[0].getBoundingClientRect();
              return {x: r.left + r.width / 2, y: r.top + r.height / 2};
            }""")
            if eb:
                pg.mouse.click(eb["x"], eb["y"])
                pg.wait_for_timeout(3500)
                pg.evaluate(MUTE_JS)
        if "/edit/" not in pg.url:
            raise RuntimeError(f"did not enter editor for {fp.name}: url={pg.url}")
        for _ in range(45):
            txt = pg.inner_text("body") or ""
            if "กำลัง..." not in txt and re.search(r"00:0\d", txt):
                break
            pg.wait_for_timeout(2000)
        pg.wait_for_timeout(1500)
        if self._prompt_box(pg).count() == 0:
            raise RuntimeError("edit page is empty: clip deleted or wrong edit_url")
        return pg.url

    def type_prompt(self, clip: EditClip) -> None:
        pg = self._page
        boxes = self._prompt_box(pg)
        if boxes.count() == 0:
            raise RuntimeError("edit page is empty: clip deleted or wrong edit_url")
        tb = boxes.first
        tb.click()
        pg.wait_for_timeout(200)
        pg.keyboard.press("Control+a")
        pg.keyboard.press("Backspace")
        pg.keyboard.insert_text(clip.prompt)
        pg.wait_for_timeout(600)
        pg.evaluate(MUTE_JS)
        typed = " ".join(tb.inner_text().split())
        if typed != " ".join(clip.prompt.split()):
            raise RuntimeError(f"prompt mismatch: {typed[:120]!r}")

    def read_price(self, resolution: str) -> int | None:
        pg = self._page
        pg.evaluate("document.querySelector('button[aria-label=\"ทริกเกอร์การตั้งค่า\"]')?.click()")
        pg.wait_for_timeout(800)
        pg.evaluate(
            """(res) => {
              const ov = document.querySelector('.cdk-overlay-container');
              if (!ov) return;
              const b = [...ov.querySelectorAll('mat-button-toggle button, button')]
                .find(x => (x.innerText || '').trim() === res);
              if (b) b.click();
            }""",
            resolution,
        )
        pg.wait_for_timeout(400)
        ov = pg.evaluate("() => (document.querySelector('.cdk-overlay-container')?.innerText) || ''")
        pg.keyboard.press("Escape")
        pg.evaluate("document.querySelectorAll('.cdk-overlay-backdrop').forEach(x => x.click())")
        pg.wait_for_timeout(400)
        m = re.search(r"การสร้างจะใช้\s*(\d+)\s*เครดิต", ov)
        return int(m.group(1)) if m else None

    def click_generate(self, clip: EditClip) -> None:
        # THE SINGLE CLICK SITE.
        self._page.locator('button[aria-label="เริ่มสร้าง"]').first.click()

    def wait_for_result(self, clip: EditClip) -> str:
        pg = self._page
        t0 = time.time()
        for _ in range(60):
            pg.wait_for_timeout(4500)
            pg.evaluate(MUTE_JS)
            txt = pg.inner_text("body") or ""
            if "ล้มเหลว" in txt[:600]:
                return "failed"
            pct = re.search(r"\b(\d{1,2})%", txt)
            if pct:
                print(f"  progress {pct.group(1)}% ({int(time.time() - t0)}s)", flush=True)
            elif (time.time() - t0 > 24) and ("กำลังสร้าง" not in txt):
                return "done"
        return "unknown"

    def download_output(self, clip: EditClip, out_dir: Path) -> Path:
        pg = self._page
        cdp = self._ctx.new_cdp_session(pg)
        cdp.send("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(out_dir)})
        before_files = {p.name for p in out_dir.glob("*.mp4")}
        pg.evaluate("""() => {
          const b = document.querySelector('[aria-label="ดาวน์โหลดสื่อ"], [aria-label="ดาวน์โหลด"]') ||
                    [...document.querySelectorAll('button')].find(x => (x.innerText||'').trim() === 'download');
          if (b) b.click();
        }""")
        pg.wait_for_timeout(1200)
        ov_dl = pg.evaluate("() => (document.querySelector('.cdk-overlay-container')?.innerText) || ''")
        if "720p" in ov_dl or "ดั้งเดิม" in ov_dl or "Original" in ov_dl:
            pg.evaluate("""() => {
              const ov = document.querySelector('.cdk-overlay-container');
              const opt = [...ov.querySelectorAll('button, [role="menuitem"]')].find(x => /720p|ดั้งเดิม|Original/i.test(x.innerText||''));
              if (opt) opt.click();
            }""")
        out_file = out_dir / clip.output_name
        for _ in range(30):
            pg.wait_for_timeout(1000)
            new_f = list({p.name for p in out_dir.glob("*.mp4")} - before_files)
            if new_f:
                src_p = out_dir / new_f[0]
                if out_file.exists():
                    out_file.unlink()
                src_p.rename(out_file)
                return out_file
        raise RuntimeError(f"download timeout for {clip.output_name}")

    def close(self) -> None:
        # Close only tabs opened by this run; never touch pre-existing tabs.
        for pg in self._opened_pages:
            try:
                pg.close()
            except Exception:
                pass
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None


def other_flow_job() -> bool:
    """Detect any competing flow_shoot or flow_edit python process on winbox."""
    out = subprocess.run(
        [
            "powershell", "-NoProfile", "-NonInteractive", "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | ForEach-Object { $_.CommandLine }",
        ],
        capture_output=True, text=True, timeout=60,
    ).stdout
    my_pid = str(os.getpid())
    for line in out.splitlines():
        if ("flow_shoot" in line or "flow_edit" in line) and my_pid not in line and "serve" not in line:
            return True
    return False


def _stdin_confirm_reserve(row: dict[str, Any]) -> bool:
    """Wait for exact ``ACK <output_name>`` on stdin; EOF or mismatch means no click."""
    line = sys.stdin.readline()
    if not line:
        return False
    return line.rstrip("\r\n") == f"ACK {row.get('output', '')}"


def edit_main(argv: list[str]) -> int:
    # argv: [folder, max_credits, resolution, dry_run_flag, input_dir]
    folder = Path(argv[0])
    max_credits = int(argv[1])
    resolution = argv[2]
    dry_run = argv[3] == "1"
    input_dir = Path(argv[4])
    job = parse_job_dict(json.loads((folder / "job.json").read_text(encoding="utf-8")))
    summary = run_job(
        job,
        max_credits=max_credits,
        ledger_path=folder / "edit_ledger.jsonl",
        dry_run=dry_run,
        resolution=resolution,
        input_dir=input_dir,
        out_dir=folder / "out",
        backend=PlaywrightFlowEditBackend(),
        confirm_reserve=None if dry_run else _stdin_confirm_reserve,
    )
    (folder / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FLOW_EDIT_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
    return int(summary["exit"])


def serve() -> None:
    lock = None

    def dispatch(q: dict[str, Any]) -> Any:
        nonlocal lock
        verb = q["verb"]
        if verb == "lock":
            import msvcrt
            root = Path(r"C:\mooniex\flowcard")
            root.mkdir(parents=True, exist_ok=True)
            lock = (root / "exclusive.lock").open("a+b")
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                lock.close()
                lock = None
                return False
            if other_flow_job():
                lock.close()
                lock = None
                return False
            return True
        if lock is None:
            raise RuntimeError("lock required")
        folder = Path(q["folder"])
        if verb == "put":
            name = q["name"]
            if name not in ("tools/flow_edit.py", "job.json", "edit_ledger.jsonl"):
                raise RuntimeError(f"disallowed upload name: {name!r}")
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(q["data"]))
            return hashlib.sha256(path.read_bytes()).hexdigest()
        if verb == "run":
            expected_sha = q["script_sha256"]
            script = folder / "tools/flow_edit.py"
            if hashlib.sha256(script.read_bytes()).hexdigest() != expected_sha:
                raise RuntimeError("flow_edit.py sha256 mismatch before exec")
            max_credits = int(q["max_credits"])
            resolution = str(q["resolution"])
            if resolution not in ("720p", "360p"):
                raise RuntimeError("invalid resolution")
            dry_flag = "1" if q.get("dry_run") else "0"
            input_dir = str(q["input_dir"])
            child = subprocess.Popen(
                [sys.executable, "-u", str(script), "edit", str(folder), str(max_credits), resolution, dry_flag, input_dir],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            )
            (folder / "pid").write_text(str(child.pid))
            conn_broken = False

            def _close_child_stdin() -> None:
                if child.stdin and not child.stdin.closed:
                    try:
                        child.stdin.close()
                    except OSError:
                        pass

            for line in child.stdout:
                stripped = line.rstrip("\r\n")
                if not conn_broken:
                    try:
                        print(json.dumps({"output": stripped}), flush=True)
                    except (BrokenPipeError, OSError):
                        conn_broken = True
                        _close_child_stdin()
                is_reserve = False
                if stripped.startswith("LEDGER_ROW "):
                    try:
                        row_obj = json.loads(stripped[len("LEDGER_ROW "):].strip())
                        is_reserve = row_obj.get("event") == "reserve"
                    except Exception:
                        is_reserve = False
                if is_reserve:
                    if conn_broken:
                        _close_child_stdin()
                        continue
                    try:
                        ack_line = sys.stdin.readline()
                    except OSError:
                        ack_line = ""
                    if not ack_line:
                        conn_broken = True
                        _close_child_stdin()
                        continue
                    if child.stdin and not child.stdin.closed:
                        try:
                            child.stdin.write(ack_line)
                            child.stdin.flush()
                        except (BrokenPipeError, OSError):
                            _close_child_stdin()
            _close_child_stdin()
            return child.wait()
        if verb == "list":
            files: dict[str, Path] = {}
            for fixed in ("edit_ledger.jsonl", "summary.json"):
                fp = folder / fixed
                if fp.is_file():
                    files[fixed] = fp
            out_dir = folder / "out"
            if out_dir.is_dir():
                for p in out_dir.glob("*"):
                    if p.is_file():
                        files["out/" + p.name] = p
            result = []
            for name, path in files.items():
                result.append({"name": name, "size": path.stat().st_size, "sha256": sha256_file(path)})
            return result
        if verb == "get":
            name = q["name"]
            if name not in ("edit_ledger.jsonl", "summary.json") and not re.fullmatch(r"out/[A-Za-z0-9_.-]+", name):
                raise RuntimeError("unsafe output filename")
            if Path(name).name in (".", ".."):
                raise RuntimeError("unsafe output filename")
            return base64.b64encode((folder / name).read_bytes()).decode()
        raise RuntimeError("unknown verb")

    try:
        for line in sys.stdin:
            try:
                answer = {"result": dispatch(json.loads(line))}
            except Exception as exc:
                answer = {"error": str(exc)}
            print(json.dumps(answer), flush=True)
    finally:
        if lock:
            lock.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "edit":
        sys.exit(edit_main(sys.argv[2:]))
    else:
        serve()
