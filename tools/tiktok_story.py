#!/usr/bin/env python3
"""TikTok Story pipe: review images, send MP4/image drafts, or post-share CEO cards.

Order O-20261225-2039-afae (CEO 2026-12-25 20:22 TH via COO) + #94 (CEO 2026-12-30 19:18 TH):
- TikTok has no Story posting endpoint; phone automation risks a ban.
- The final tap on "Your Story" is always done by a person.
- Cap: at most 3 Stories per Thai day (Asia/Bangkok) per account. No flag raises the cap.
- `review` raises a mandatory `/run --template review --media` Question Card before uploading.
- `image --go` defaults to `--transport video_file`: renders PNG/JPG -> 5s 1080x1920 30fps MP4
  with silent AAC audio and uploads via `tools.tiktok_post.post_video(..., draft=True)`
  (`FILE_UPLOAD` Inbox Draft, zero URL-prefix verification blocker, never DIRECT_POST).
  `--transport auto` and `--transport photo_pull` keep `post_photo(..., draft=True)` compatibility.
- Real CLI `image --go` runs require `--approved-card <Q-id>` verified as answered via passkey
  with `choice == 0` and not marked `redo`.
- `share --go` sends nothing to TikTok; it raises one Run Inbox question card with the URL and taps.
- Note: `tools/tiktok_post.py` does not keep a clip-draft history, so TikTok's shared
  5-drafts/24h limit cannot be auto-counted here; every `image` run prints a warning.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import tiktok_post

DAILY_CAP = 3
DEFAULT_DURATION_S = 5.0
MIN_DURATION_S = 3.0
MAX_DURATION_S = 15.0
VALID_TRANSPORTS = ("video_file", "auto", "photo_pull")
VIDEO_DRAFT_OK_STATUSES = frozenset({"SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"})
TH_TZ = ZoneInfo("Asia/Bangkok")
DEFAULT_LEDGER = ROOT / "state" / "tiktok-story" / "ledger.jsonl"
DEFAULT_CONFIG = ROOT / "config" / "tiktok-story.yaml"
_RELEASED_STATUSES = frozenset({"init_rejected", "released", "review_requested"})
_INIT_REJECT_CODES = frozenset({400, 401, 403, 404})

POST_URL_RE = re.compile(
    r"^https://www\.tiktok\.com/@(?P<handle>[A-Za-z0-9_.-]+)/(?P<kind>video|photo)/(?P<post_id>[0-9]+)(?:\?.*)?$"
)
DRAFT_WARN = (
    "WARNING: tools/tiktok_post.py does not record clip drafts, so TikTok's shared "
    "5-drafts/24h limit cannot be auto-counted here. Verify recent clip drafts manually."
)


class Refused(RuntimeError):
    """Policy, validation, or ledger refusal; exits non-zero cleanly."""


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def thai_day(ts: datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(TH_TZ).strftime("%Y-%m-%d")


def _parse_iso(raw: str) -> datetime:
    dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _clean_account(account: str) -> str:
    acc = (account or "").strip().lstrip("@")
    try:
        return tiktok_post.validate_account(acc)
    except ValueError as e:
        raise Refused(str(e)) from e


def validate_post_url(url: str, account: str) -> str:
    clean_url = (url or "").strip()
    m = POST_URL_RE.fullmatch(clean_url)
    if not m:
        raise Refused(
            f"invalid --post-url (expected https://www.tiktok.com/@<handle>/video|photo/<id>): {clean_url!r}"
        )
    handle = m.group("handle").lower()
    if handle != account.lower():
        raise Refused(
            f"refused: URL handle @{m.group('handle')} does not match account @{account}"
        )
    return clean_url


@contextmanager
def _ledger_lock(ledger_path: Path, write: bool = True) -> Iterator[None]:
    lock_path = ledger_path.with_suffix(".lock")
    try:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        lf = open(lock_path, "a+", encoding="utf-8")
    except OSError as e:
        if write:
            raise Refused(f"ledger not writable for this user ({ledger_path}): {e}") from e
        yield       # a user who may only look
        return
    with lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _read_ledger(ledger_path: Path) -> list[dict]:
    """Fail-closed ledger reader: any malformed line refuses the operation."""
    if not ledger_path.exists():
        return []
    try:
        text = ledger_path.read_text(encoding="utf-8")
    except OSError as e:
        raise Refused(f"ledger unreadable ({ledger_path}): {e}") from e
    rows: list[dict] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise Refused(f"ledger corrupt at line {lineno}: {e}") from e
        if not isinstance(obj, dict) or not obj.get("id") or not obj.get("account") or not obj.get("ts"):
            raise Refused(f"ledger corrupt at line {lineno}: missing required fields")
        try:
            _parse_iso(obj["ts"])
        except ValueError as e:
            raise Refused(f"ledger corrupt at line {lineno}: invalid ts ({e})") from e
        rows.append(obj)
    return rows


def _append_ledger(ledger_path: Path, entry: dict) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with open(ledger_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _collapse_entries(rows: list[dict]) -> list[dict]:
    """Collapse append-only events by entry id while preserving the original timestamp."""
    by_id: dict[str, dict] = {}
    for row in rows:
        eid = row["id"]
        if eid not in by_id:
            by_id[eid] = dict(row)
        else:
            created_ts = by_id[eid]["ts"]
            merged = {**by_id[eid], **row}
            merged["ts"] = created_ts
            by_id[eid] = merged
    return list(by_id.values())


def _load_verified_url_prefixes(config_path: Path = DEFAULT_CONFIG) -> set[str]:
    """Read `verified_url_prefixes` from YAML using stdlib only (no PyYAML dependency)."""
    if not config_path.is_file():
        return set()
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError:
        return set()
    prefixes: set[str] = set()
    in_list = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped.startswith("verified_url_prefixes:"):
            rest = stripped.split(":", 1)[1].strip()
            if rest.startswith("[") and rest.endswith("]"):
                inner = rest[1:-1].strip()
                if inner:
                    for item in inner.split(","):
                        val = item.strip().strip('"').strip("'").rstrip("/")
                        if val:
                            prefixes.add(val)
                in_list = False
            else:
                in_list = True
            continue
        if in_list:
            if stripped.startswith("- "):
                val = stripped[2:].strip().strip('"').strip("'").rstrip("/")
                if val:
                    prefixes.add(val)
            else:
                in_list = False
    return prefixes


def _is_released_entry(entry: dict) -> bool:
    status = str(entry.get("status") or "")
    if status in _RELEASED_STATUSES:
        return True
    if status == "unknown_error" and "code=url_ownership_unverified" in str(entry.get("error") or ""):
        return True
    return False


def _count_today(rows: list[dict], account: str, day: str) -> int:
    entries = _collapse_entries(rows)
    return sum(
        1 for e in entries
        if str(e.get("account") or "").lower() == account.lower()
        and thai_day(_parse_iso(e["ts"])) == day
        and not _is_released_entry(e)
    )


def _new_entry_id(now: datetime) -> str:
    return f"story-{now.astimezone(TH_TZ).strftime('%Y%m%d')}-{secrets.token_hex(3)}"


def _clamp_duration_s(duration_s: float) -> float:
    return max(MIN_DURATION_S, min(MAX_DURATION_S, float(duration_s)))


def render_story_images_to_mp4(
    images: list[str],
    out_mp4: Path,
    *,
    duration_per_image_s: float = DEFAULT_DURATION_S,
) -> Path:
    """Render 1+ Story PNG/JPG files into a 1080x1920 30fps H.264 MP4 with silent stereo AAC."""
    if not images:
        raise Refused("at least one image is required to render Story MP4")
    img_paths = [Path(x) for x in images]
    for p in img_paths:
        if not p.is_file():
            raise Refused(f"image file not found: {p}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise Refused("ffmpeg not found on PATH; cannot render Story MP4")
    dur = _clamp_duration_s(duration_per_image_s)
    total_dur = dur * len(img_paths)
    target = Path(out_mp4)
    target.parent.mkdir(parents=True, exist_ok=True)
    vf_chain = (
        "scale=1080:1920:force_original_aspect_ratio=decrease,"
        "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=30,format=yuv420p"
    )
    if len(img_paths) == 1:
        cmd = [
            ffmpeg, "-y",
            "-loop", "1", "-t", f"{dur:.3f}", "-i", str(img_paths[0]),
            "-f", "lavfi", "-t", f"{total_dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-vf", vf_chain,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "20", "-r", "30", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart", "-shortest",
            str(target),
        ]
    else:
        cmd = [ffmpeg, "-y"]
        fc_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, p in enumerate(img_paths):
            cmd.extend(["-loop", "1", "-t", f"{dur:.3f}", "-i", str(p)])
            fc_parts.append(f"[{idx}:v]{vf_chain}[v{idx}]")
            concat_inputs.append(f"[v{idx}]")
        audio_idx = len(img_paths)
        cmd.extend(["-f", "lavfi", "-t", f"{total_dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])
        fc_parts.append(f"{''.join(concat_inputs)}concat=n={len(img_paths)}:v=1:a=0[vout]")
        cmd.extend([
            "-filter_complex", ";".join(fc_parts),
            "-map", "[vout]", "-map", f"{audio_idx}:a:0",
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "20", "-r", "30", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart", "-shortest",
            str(target),
        ])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        raise Refused("ffmpeg timed out rendering Story MP4") from exc
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        raise Refused(f"ffmpeg failed (rc={proc.returncode}): {tail}")
    return target


def _default_review_card(
    account: str,
    images: list[str],
    entry_id: str,
    *,
    title: str = "",
    description: str = "",
) -> dict:
    role = (os.environ.get("CXO_ROLE") or "cmo").strip().lower()
    sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
    session = f"{role}-{sid}" if sid else role
    n = len(images)
    what = f"ตรวจภาพ Story @{account}"[:40]
    does = f"ตรวจ {n} ภาพก่อนแปลง MP4 5 วิ 1080x1920 Draft"[:70]
    impact = "ยังไม่อัปโหลด TikTok จนกว่าจะกดอนุมัติ"[:70]
    question = f"ตรวจภาพ TikTok Story @{account} ({n} ภาพ) ก่อนส่งเข้า Inbox Draft"[:140]
    why_lines = [
        (title.strip() or f"Story @{account} ({entry_id})")[:90],
        (description.strip() or "อนุมัติแล้วจึงแปลง MP4 5 วิ ส่งเข้า TikTok Draft")[:90],
    ]
    why = "\n".join(why_lines)
    fields = {
        "title": (title.strip() or f"TikTok Story @{account}")[:100],
        "duration": f"{int(round(DEFAULT_DURATION_S * n))}s",
        "checks": [f"{n} image(s)", "1080x1920 30fps MP4 Inbox Draft"],
    }
    base_cmd = [
        sys.executable, str(ROOT / "tools" / "ask_run.py"), "ask",
        "--role", role,
        "--session", session,
        "--template", "review",
        "--fields", json.dumps(fields, ensure_ascii=False),
        "--what", what,
        "--does", does,
        "--impact", impact,
        "--question", question,
        "--why", why,
        "--option", "อนุมัติส่งเข้า TikTok Story Draft",
        "--option", "ขอแก้ภาพ/ข้อความใหม่",
        "--recommended", "1",
        "--json",
    ]
    if n == 1:
        cmd = [*base_cmd, "--media", str(Path(images[0]))]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    else:
        with tempfile.TemporaryDirectory(prefix="tiktok_story_review_") as td:
            mp4_preview = render_story_images_to_mp4(
                images,
                Path(td) / f"{entry_id}.mp4",
                duration_per_image_s=DEFAULT_DURATION_S,
            )
            cmd = [*base_cmd, "--media", str(mp4_preview)]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ask_run review failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()}")
    return json.loads(proc.stdout)


def _default_fetch_question(qid: str) -> dict:
    from tools import ask_run

    return ask_run._unwrap(ask_run._call("GET", ask_run._question_path(qid)))


def verify_approved_review_card(
    approved_card: str,
    *,
    fetch_question_fn: Callable[[str], dict] | None = None,
) -> dict:
    """Verify `--approved-card <Q-id>` is answered via passkey with choice == 0 and not redo."""
    raw = (approved_card or "").strip()
    if not raw:
        raise Refused(
            "--approved-card <Q-id> is required for real --go runs; run `tiktok_story.py review` first"
        )
    from tools import ask_run

    try:
        qid = ask_run.normalize_id(raw)
    except ask_run.Refused as exc:
        raise Refused(f"invalid --approved-card: {exc}") from exc
    if not ask_run.is_question_id(qid):
        raise Refused(f"--approved-card must be a Q-... question card id: {raw!r}")
    fetcher = fetch_question_fn or _default_fetch_question
    try:
        rec = fetcher(qid)
    except Refused:
        raise
    except Exception as exc:
        raise Refused(f"could not verify --approved-card {qid}: {exc}") from exc
    if not isinstance(rec, dict):
        raise Refused(f"--approved-card {qid} returned invalid record")
    if rec.get("status") != "answered":
        raise Refused(f"--approved-card {qid} is not answered (status={rec.get('status')!r})")
    answer = rec.get("answer")
    if not isinstance(answer, dict):
        raise Refused(f"--approved-card {qid} missing answer object")
    if answer.get("via") != ask_run.ANSWER_VIA:
        raise Refused(
            f"--approved-card {qid} answer.via must be {ask_run.ANSWER_VIA!r} (got {answer.get('via')!r})"
        )
    if answer.get("redo") is True or rec.get("redo") is True:
        raise Refused(f"--approved-card {qid} was marked redo; revise and re-submit review")
    if answer.get("choice") != 0:
        raise Refused(
            f"--approved-card {qid} was not approved (expected choice=0, got {answer.get('choice')!r})"
        )
    return {"id": qid, "status": "answered", "choice": 0}


def cmd_review(
    *,
    account: str,
    images: list[str],
    title: str = "",
    description: str = "",
    ledger_path: Path = DEFAULT_LEDGER,
    review_ask_fn: Callable[..., dict] | None = None,
    clock_fn: Callable[[], datetime] = _now_utc,
) -> dict:
    """Raise Stage-1 CEO `/run --template review --media` card without consuming the 3/day cap."""
    acc = _clean_account(account)
    if not images:
        raise Refused("at least one --images file is required")
    for img in images:
        if not Path(img).is_file():
            raise Refused(f"image file not found: {img}")

    now = clock_fn()
    day = thai_day(now)
    with _ledger_lock(ledger_path, write=True):
        rows = _read_ledger(ledger_path)
        used = _count_today(rows, acc, day)
        if used >= DAILY_CAP:
            raise Refused(f"daily cap reached for @{acc} on {day} TH ({used}/{DAILY_CAP})")
        entry_id = _new_entry_id(now)

    raiser = review_ask_fn or _default_review_card
    try:
        card = raiser(acc, images, entry_id, title=title, description=description)
    except Refused:
        raise
    except Exception as exc:
        raise Refused(f"failed to raise review card for {entry_id}: {exc}") from exc

    card_id = str((card or {}).get("id") or "").strip()
    if not card_id.startswith("Q-"):
        raise Refused(f"review card did not return a Q-... id: {card_id!r}")
    card_url = str((card or {}).get("url") or f"https://terminal.mooniex.com/run#{card_id}")

    with _ledger_lock(ledger_path, write=True):
        _append_ledger(ledger_path, {
            "id": entry_id,
            "account": acc,
            "kind": "review",
            "target": ",".join(Path(x).name for x in images),
            "status": "review_requested",
            "review_card_id": card_id,
            "ts": now.astimezone(timezone.utc).isoformat(),
        })
    return {
        "id": entry_id,
        "account": acc,
        "images": [str(Path(x)) for x in images],
        "thai_day": day,
        "used_today": used,
        "cap": DAILY_CAP,
        "review_card_id": card_id,
        "url": card_url,
        "status": "review_requested",
    }


def _default_ask_card(account: str, post_url: str, entry_id: str) -> dict:
    role = (os.environ.get("CXO_ROLE") or "coo").strip().lower()
    sid = (os.environ.get("CXO_SESSION_ID") or "").strip()
    session = f"{role}-{sid}" if sid else role
    question = f"TikTok Story @{account}: แตะ Share -> Add to Story\n{post_url}"
    cmd = [
        sys.executable, str(ROOT / "tools" / "ask_run.py"), "ask",
        "--role", role,
        "--session", session,
        "--question", question,
        "--option", "ลง Story แล้ว",
        "--option", "ข้ามครั้งนี้",
        "--why", f"TikTok ไม่มี API สำหรับ Story ({entry_id}): เปิดโพสต์ -> Share -> Add to Story",
        "--json",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"ask_run failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()}")
    return json.loads(proc.stdout)


def _run_video_file_upload(
    *,
    acc: str,
    images: list[str],
    entry_id: str,
    title: str,
    description: str,
    duration_s: float,
    post_video_fn: Callable | None,
) -> tuple[str, dict, int]:
    caption = "\n".join(x for x in (title.strip(), description.strip()) if x)
    sender = post_video_fn or tiktok_post.post_video
    with tempfile.TemporaryDirectory(prefix="tiktok_story_") as td:
        mp4_path = render_story_images_to_mp4(
            images,
            Path(td) / f"{entry_id}.mp4",
            duration_per_image_s=duration_s,
        )
        send_kw: dict[str, Any] = {"caption": caption, "draft": True}
        if post_video_fn is None:
            send_kw["pipe_id"] = "tiktok_story"
            send_kw["verify_creator"] = True
        publish_id, final_data = sender(acc, mp4_path, **send_kw)
    return publish_id, final_data, len(images)


def cmd_image(
    *,
    account: str,
    images: list[str],
    title: str = "",
    description: str = "",
    go: bool = False,
    transport: str | None = None,
    duration_s: float = DEFAULT_DURATION_S,
    approved_card: str | None = None,
    ledger_path: Path = DEFAULT_LEDGER,
    media_base_url: str = tiktok_post.DEFAULT_MEDIA_BASE_URL,
    config_path: Path | None = None,
    post_photo_fn: Callable | None = None,
    post_video_fn: Callable | None = None,
    fetch_question_fn: Callable[[str], dict] | None = None,
    clock_fn: Callable[[], datetime] = _now_utc,
) -> dict:
    acc = _clean_account(account)
    if not images:
        raise Refused("at least one --images file is required")
    for img in images:
        p = Path(img)
        if not p.is_file():
            raise Refused(f"image file not found: {img}")

    if transport is None:
        # Preserve backwards compatibility for unit tests injecting post_photo_fn.
        eff_transport = "photo_pull" if (post_photo_fn is not None and post_video_fn is None) else "video_file"
    else:
        eff_transport = transport
    if eff_transport not in VALID_TRANSPORTS:
        raise Refused(f"invalid --transport {eff_transport!r} (expected one of {', '.join(VALID_TRANSPORTS)})")

    eff_duration = _clamp_duration_s(duration_s)
    norm_base = str(media_base_url or "").strip().rstrip("/")
    eff_cfg = config_path if config_path is not None else DEFAULT_CONFIG
    prefix_verified = norm_base in _load_verified_url_prefixes(eff_cfg)

    now = clock_fn()
    day = thai_day(now)
    initial_mode = "VIDEO_FILE_UPLOAD" if (
        eff_transport == "video_file"
        or (eff_transport == "auto" and not prefix_verified and post_photo_fn is None)
    ) else "MEDIA_UPLOAD"

    with _ledger_lock(ledger_path, write=go):
        rows = _read_ledger(ledger_path)
        used = _count_today(rows, acc, day)
        plan = {
            "mode": initial_mode,
            "transport": eff_transport,
            "duration_s": eff_duration,
            "account": acc,
            "images": [str(Path(x)) for x in images],
            "thai_day": day,
            "used_today": used,
            "cap": DAILY_CAP,
            "prefix_verified": prefix_verified,
            "warning": DRAFT_WARN,
            "sent": False,
        }
        if not go:
            return plan
        if eff_transport == "photo_pull" and (config_path is not None or post_photo_fn is None) and not prefix_verified:
            raise Refused(
                f"media URL prefix is not verified in config/tiktok-story.yaml: {norm_base}"
            )
        if used >= DAILY_CAP:
            raise Refused(f"daily cap reached for @{acc} on {day} TH ({used}/{DAILY_CAP})")
        if approved_card is not None or (post_photo_fn is None and post_video_fn is None):
            approved_meta = verify_approved_review_card(
                approved_card or "",
                fetch_question_fn=fetch_question_fn,
            )
        else:
            approved_meta = None

        entry_id = _new_entry_id(now)
        ts_iso = now.astimezone(timezone.utc).isoformat()
        reserve_row: dict[str, Any] = {
            "id": entry_id,
            "account": acc,
            "kind": "image",
            "target": ",".join(Path(x).name for x in images),
            "post_mode": initial_mode,
            "status": "reserved",
            "ts": ts_iso,
        }
        if approved_meta is not None:
            reserve_row["approved_card_id"] = approved_meta["id"]
        # Reserve BEFORE calling the API so an unknown outcome still counts.
        _append_ledger(ledger_path, reserve_row)

    from lib.send_incidents import is_pipe_paused

    if is_pipe_paused("tiktok_story"):
        raise Refused("pipe tiktok_story is paused due to a prior send incident")

    used_mode = initial_mode
    fallback_from = ""
    try:
        if initial_mode == "VIDEO_FILE_UPLOAD":
            publish_id, final_data, n_images = _run_video_file_upload(
                acc=acc,
                images=images,
                entry_id=entry_id,
                title=title,
                description=description,
                duration_s=eff_duration,
                post_video_fn=post_video_fn,
            )
        else:
            sender = post_photo_fn or tiktok_post.post_photo
            # Hard-locked draft=True (MEDIA_UPLOAD). Never DIRECT_POST.
            send_kw: dict[str, Any] = {
                "title": title,
                "description": description,
                "draft": True,
            }
            if post_photo_fn is None:
                send_kw["pipe_id"] = "tiktok_story"
                send_kw["verify_creator"] = True
                send_kw["base_url"] = norm_base
            try:
                publish_id, final_data, n_images = sender(acc, images, **send_kw)
            except tiktok_post.TikTokUrlOwnershipError:
                if eff_transport != "auto":
                    raise
                used_mode = "VIDEO_FILE_UPLOAD"
                fallback_from = "MEDIA_UPLOAD"
                publish_id, final_data, n_images = _run_video_file_upload(
                    acc=acc,
                    images=images,
                    entry_id=entry_id,
                    title=title,
                    description=description,
                    duration_s=eff_duration,
                    post_video_fn=post_video_fn,
                )
    except Exception as exc:
        is_init_reject = isinstance(
            exc,
            (tiktok_post.TikTokUrlOwnershipError, tiktok_post.TikTokConfigError),
        ) or (
            isinstance(exc, tiktok_post.TikTokAPIError)
            and getattr(exc, "status_code", None) in _INIT_REJECT_CODES
        )
        with _ledger_lock(ledger_path):
            _append_ledger(ledger_path, {
                "id": entry_id,
                "account": acc,
                "kind": "image",
                "post_mode": used_mode,
                "status": "init_rejected" if is_init_reject else "unknown_error",
                "error": str(exc)[:200],
                "ts": _now_utc().isoformat(),
            })
        label = "post_video" if used_mode == "VIDEO_FILE_UPLOAD" else "post_photo"
        if is_init_reject:
            raise Refused(
                f"{label} rejected at init for {entry_id} (slot released): {exc}"
            ) from exc
        raise Refused(f"{label} failed for {entry_id} (counted against cap): {exc}") from exc

    status_str = str((final_data or {}).get("status") or "UNKNOWN")
    ok_statuses = VIDEO_DRAFT_OK_STATUSES if used_mode == "VIDEO_FILE_UPLOAD" else frozenset({"SEND_TO_USER_INBOX"})
    is_ok = status_str in ok_statuses
    done_row: dict[str, Any] = {
        "id": entry_id,
        "account": acc,
        "kind": "image",
        "post_mode": used_mode,
        "status": "draft_sent" if is_ok else "unknown_error",
        "publish_id": publish_id,
        "tiktok_status": status_str,
        "n_images": n_images,
        "ts": _now_utc().isoformat(),
    }
    if fallback_from:
        done_row["fallback_from"] = fallback_from
    if approved_meta is not None:
        done_row["approved_card_id"] = approved_meta["id"]
    with _ledger_lock(ledger_path):
        _append_ledger(ledger_path, done_row)
    if not is_ok:
        raise Refused(f"TikTok answered {status_str} for {entry_id} (counted against cap)")
    out: dict[str, Any] = {
        **plan,
        "mode": used_mode,
        "id": entry_id,
        "sent": True,
        "publish_id": publish_id,
        "tiktok_status": status_str,
        "used_today": used + 1,
    }
    if fallback_from:
        out["fallback_from"] = fallback_from
    if approved_meta is not None:
        out["approved_card_id"] = approved_meta["id"]
    return out


def cmd_share(
    *,
    account: str,
    post_url: str,
    go: bool = False,
    ledger_path: Path = DEFAULT_LEDGER,
    ask_fn: Callable[[str, str, str], dict] | None = None,
    clock_fn: Callable[[], datetime] = _now_utc,
) -> dict:
    acc = _clean_account(account)
    clean_url = validate_post_url(post_url, acc)
    now = clock_fn()
    day = thai_day(now)
    with _ledger_lock(ledger_path, write=go):
        rows = _read_ledger(ledger_path)
        used = _count_today(rows, acc, day)
        plan = {
            "mode": "share_card",
            "account": acc,
            "post_url": clean_url,
            "taps": ["open post", "Share", "Add to Story"],
            "thai_day": day,
            "used_today": used,
            "cap": DAILY_CAP,
            "card_raised": False,
        }
        if not go:
            return plan
        if used >= DAILY_CAP:
            raise Refused(f"daily cap reached for @{acc} on {day} TH ({used}/{DAILY_CAP})")

        entry_id = _new_entry_id(now)
        ts_iso = now.astimezone(timezone.utc).isoformat()
        _append_ledger(ledger_path, {
            "id": entry_id,
            "account": acc,
            "kind": "share",
            "target": clean_url,
            "status": "reserved",
            "ts": ts_iso,
        })

    raiser = ask_fn or _default_ask_card
    try:
        card = raiser(acc, clean_url, entry_id)
    except Exception as exc:
        with _ledger_lock(ledger_path):
            _append_ledger(ledger_path, {
                "id": entry_id,
                "account": acc,
                "kind": "share",
                "status": "unknown_error",
                "error": str(exc)[:200],
                "ts": _now_utc().isoformat(),
            })
        raise Refused(f"failed to raise question card for {entry_id} (counted against cap): {exc}") from exc

    card_id = str((card or {}).get("id") or "")
    with _ledger_lock(ledger_path):
        _append_ledger(ledger_path, {
            "id": entry_id,
            "account": acc,
            "kind": "share",
            "status": "card_raised",
            "card_id": card_id,
            "ts": _now_utc().isoformat(),
        })
    return {
        **plan,
        "id": entry_id,
        "card_id": card_id,
        "card_raised": True,
        "used_today": used + 1,
    }


def cmd_done(
    entry_id: str,
    *,
    ledger_path: Path = DEFAULT_LEDGER,
    clock_fn: Callable[[], datetime] = _now_utc,
) -> dict:
    with _ledger_lock(ledger_path):
        rows = _read_ledger(ledger_path)
        entries = {e["id"]: e for e in _collapse_entries(rows)}
        if entry_id not in entries:
            raise Refused(f"story id not found in ledger: {entry_id}")
        cur = entries[entry_id]
        _append_ledger(ledger_path, {
            "id": entry_id,
            "account": cur["account"],
            "kind": cur.get("kind", "unknown"),
            "status": "done",
            "ts": clock_fn().astimezone(timezone.utc).isoformat(),
        })
    return {"id": entry_id, "account": cur["account"], "status": "done"}


def cmd_list(
    *,
    account: str,
    ledger_path: Path = DEFAULT_LEDGER,
    clock_fn: Callable[[], datetime] = _now_utc,
) -> tuple[list[dict], str]:
    acc = _clean_account(account)
    day = thai_day(clock_fn())
    with _ledger_lock(ledger_path, write=False):
        rows = _read_ledger(ledger_path)
    entries = [
        e for e in _collapse_entries(rows)
        if str(e.get("account") or "").lower() == acc.lower()
        and thai_day(_parse_iso(e["ts"])) == day
    ]
    return entries, day


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="TikTok Story pipe (draft image or share question card)")
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("review", help="Raise mandatory Stage-1 CEO /run media review card before uploading")
    pr.add_argument("--account", required=True)
    pr.add_argument("--images", nargs="+", required=True)
    pr.add_argument("--title", default="")
    pr.add_argument("--description", default="")

    pi = sub.add_parser("image", help="Prepare a Story draft (default: 5s MP4 FILE_UPLOAD Inbox Draft, never DIRECT_POST)")
    pi.add_argument("--account", required=True)
    pi.add_argument("--images", nargs="+", required=True)
    pi.add_argument("--title", default="")
    pi.add_argument("--description", default="")
    pi.add_argument("--transport", choices=VALID_TRANSPORTS, default="video_file")
    pi.add_argument("--duration-s", type=float, default=DEFAULT_DURATION_S)
    pi.add_argument("--approved-card", default=None, help="Approved /run review Q-id (required for real --go runs)")
    pi.add_argument("--go", action="store_true", help="Actually send the draft (Run card only)")

    ps = sub.add_parser("share", help="Prepare a share-to-Story CEO question card (nothing sent to TikTok)")
    ps.add_argument("--account", required=True)
    ps.add_argument("--post-url", required=True)
    ps.add_argument("--go", action="store_true", help="Actually raise the question card (Run card only)")

    pd = sub.add_parser("done", help="Mark a prepared Story entry as posted")
    pd.add_argument("id")

    pl = sub.add_parser("list", help="List today's (Thai day) Story entries for an account")
    pl.add_argument("--account", required=True)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "review":
            out = cmd_review(
                account=args.account,
                images=args.images,
                title=args.title,
                description=args.description,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif args.cmd == "image":
            print(DRAFT_WARN, file=sys.stderr)
            out = cmd_image(
                account=args.account,
                images=args.images,
                title=args.title,
                description=args.description,
                go=args.go,
                transport=args.transport,
                duration_s=args.duration_s,
                approved_card=args.approved_card,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif args.cmd == "share":
            out = cmd_share(
                account=args.account,
                post_url=args.post_url,
                go=args.go,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif args.cmd == "done":
            out = cmd_done(args.id)
            print(json.dumps(out, ensure_ascii=False))
        elif args.cmd == "list":
            entries, day = cmd_list(account=args.account)
            print(f"@{args.account.lstrip('@')} · {day} TH · {len(entries)}/{DAILY_CAP}")
            for e in entries:
                print(f"{e['id']} · {e.get('kind', '?')} · {e.get('status', '?')} · {e.get('target', '')}")
        return 0
    except Refused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
