#!/usr/bin/env python3
"""G1 Video Breakdown bake-off harness, scorer, and CPU baseline/A measurements.

Implements state/ph-briefs/video-breakdown-g1.md (plan v3.2, $0 cash, CPU-safe on Contabo):
  - Pinned 30 fps CFR normalize & social-style re-encode commands.
  - Strict JSON schema validation against schemas/video_breakdown.schema.json.
  - Scorer comparing any tool output against a project- or hand-made answer key:
      * Cuts matched within 0.1 s (F1 * 100).
      * Text timing matched within 0.3 s (+ word similarity when text is present).
      * Beats within 0.1 s, SFX hits within 0.2 s, loudness within 1.5 LUFS.
      * Camera move accuracy by time-weighted segment overlap.
      * Subject motion level agreement by time-weighted segment overlap.
      * Speech normalized similarity (Thai digits normalized, SequenceMatcher).
      * Layers (S3): time-overlap + kind match F1 * 100.
      * Publish check: freezes >= 1.5 s that are NOT present in the reference key.
      * A part a tool does not measure is ALWAYS reported as "not measured" — never 0, never omitted.
  - `measure-baseline`: wraps tools/film_breakdown.py untouched (cuts only).
  - `measure-a-cpu`: CPU-only parts of candidate A (cuts + optical flow camera/subject motion
    + high-contrast text timing bands + audio onset/LUFS via ffmpeg+numpy; optional faster-whisper).
    Zero torch / htdemucs / paid API calls.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "schemas" / "video_breakdown.schema.json"

ALL_PARTS = ("cuts", "camera_move", "subject_motion", "text", "speech", "sfx_beats", "layers")
NOT_MEASURED = "not measured"
CLOCK_FPS = 30
CUT_TOL_S = 0.1
TEXT_TOL_S = 0.3
BEAT_TOL_S = 0.1
SFX_TOL_S = 0.2
FREEZE_MIN_S = 1.5

# CMO weights (plan v3.2 §5): reported ONLY when every weighted component is measured.
CMO_WEIGHTS = {
    "cuts": 25,
    "camera_move": 12.5,
    "subject_motion": 12.5,
    "text": 20,
    "sfx_beats": 15,
    "color_framing": 15,
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pinned_normalize_cmd(src: Path, dst: Path) -> list[str]:
    """Single pinned ffmpeg command to put every clip onto the same 30 fps CFR clock."""
    return [
        "ffmpeg", "-y", "-nostdin", "-hide_banner", "-v", "error",
        "-threads", "1", "-filter_threads", "1",
        "-protocol_whitelist", "file,pipe",
        "-i", str(src),
        "-vf", f"fps={CLOCK_FPS},scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-fps_mode", "cfr",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        str(dst),
    ]


def pinned_reencode_cmd(src: Path, dst: Path) -> list[str]:
    """Single pinned social-app-style re-encode command (used for S1_reenc and S2_reenc)."""
    return [
        "ffmpeg", "-y", "-nostdin", "-hide_banner", "-v", "error",
        "-threads", "1", "-filter_threads", "1",
        "-protocol_whitelist", "file,pipe",
        "-i", str(src),
        "-vf", f"fps={CLOCK_FPS},scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-fps_mode", "cfr",
        "-c:v", "libx264", "-preset", "medium", "-crf", "28", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
        "-movflags", "+faststart",
        str(dst),
    ]


def validate_record(record: dict[str, Any], schema_path: Path = SCHEMA_PATH) -> None:
    import jsonschema
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=record, schema=schema)


def _match_events(pred: list[float], ref: list[float], tol_s: float) -> tuple[int, int, int]:
    """Greedy sorted 1-to-1 matching within tol_s. Returns (tp, fp, fn)."""
    p = sorted(float(x) for x in pred)
    r = sorted(float(x) for x in ref)
    i = j = tp = 0
    while i < len(p) and j < len(r):
        if abs(p[i] - r[j]) <= tol_s:
            tp += 1
            i += 1
            j += 1
        elif p[i] < r[j] - tol_s:
            i += 1
        else:
            j += 1
    return tp, len(p) - tp, len(r) - tp


def _f1_pct(tp: int, fp: int, fn: int, *, both_empty: bool = False) -> float:
    if both_empty:
        return 100.0
    denom = 2 * tp + fp + fn
    return round((200.0 * tp / denom) if denom else 0.0, 1)


def _thai_norm(s: str) -> str:
    digits = {
        "0": "ศูนย์", "1": "หนึ่ง", "2": "สอง", "3": "สาม", "4": "สี่",
        "5": "ห้า", "6": "หก", "7": "เจ็ด", "8": "แปด", "9": "เก้า",
    }
    s = re.sub(r"\d", lambda m: digits[m.group()], s or "")
    return re.sub(r"[\s.,!?…\"'“”‘’()\[\]{}\-_/]+", "", s).lower()


def _overlap_score(
    pred: list[dict[str, Any]],
    ref: list[dict[str, Any]],
    label_key: str,
    duration_s: float,
) -> float:
    """Time-weighted label agreement across all reference segments."""
    if not ref:
        return 100.0 if not pred else 0.0
    total_ref = 0.0
    matched = 0.0
    for r in ref:
        r0, r1 = float(r["start_s"]), float(r["end_s"])
        rlen = max(0.0, r1 - r0)
        if rlen <= 0:
            continue
        total_ref += rlen
        want = r.get(label_key)
        for p in pred:
            if p.get(label_key) != want:
                continue
            ov = min(r1, float(p["end_s"])) - max(r0, float(p["start_s"]))
            if ov > 0:
                matched += ov
    if total_ref <= 0:
        return 100.0 if duration_s <= 0 else 0.0
    return round(min(100.0, 100.0 * matched / total_ref), 1)


def _score_text(pred: list[dict[str, Any]], ref: list[dict[str, Any]]) -> float:
    if not ref and not pred:
        return 100.0
    used: set[int] = set()
    hits = 0.0
    for r in ref:
        best_j = -1
        best_s = 0.0
        r_norm = _thai_norm(r.get("text", ""))
        for j, p in enumerate(pred):
            if j in used:
                continue
            if abs(float(p["start_s"]) - float(r["start_s"])) > TEXT_TOL_S:
                continue
            if r_norm and _thai_norm(p.get("text", "")):
                s = difflib.SequenceMatcher(None, r_norm, _thai_norm(p.get("text", ""))).ratio()
            else:
                s = 1.0 if abs(float(p["end_s"]) - float(r["end_s"])) <= TEXT_TOL_S else 0.6
            if s > best_s:
                best_s = s
                best_j = j
        if best_j >= 0:
            used.add(best_j)
            hits += best_s
    denom = len(ref) + len(pred)
    return round((200.0 * hits / denom) if denom else 100.0, 1)


def _score_speech(pred: list[dict[str, Any]], ref: list[dict[str, Any]]) -> float:
    ref_txt = _thai_norm(" ".join(x.get("text", "") for x in ref))
    pred_txt = _thai_norm(" ".join(x.get("text", "") for x in pred))
    if not ref_txt and not pred_txt:
        return 100.0
    if not ref_txt or not pred_txt:
        return 0.0
    return round(100.0 * difflib.SequenceMatcher(None, ref_txt, pred_txt).ratio(), 1)


def _score_sfx_beats(pred: dict[str, Any], ref: dict[str, Any]) -> float:
    sub: list[float] = []
    if "beats_s" in ref:
        pr, rf = pred.get("beats_s") or [], ref.get("beats_s") or []
        tp, fp, fn = _match_events(pr, rf, BEAT_TOL_S)
        sub.append(_f1_pct(tp, fp, fn, both_empty=(not pr and not rf)))
    if "sfx_s" in ref:
        pr, rf = pred.get("sfx_s") or [], ref.get("sfx_s") or []
        tp, fp, fn = _match_events(pr, rf, SFX_TOL_S)
        sub.append(_f1_pct(tp, fp, fn, both_empty=(not pr and not rf)))
    if "loudness_lufs" in ref and ref["loudness_lufs"] is not None:
        pl = pred.get("loudness_lufs")
        if pl is None:
            sub.append(0.0)
        else:
            diff = abs(float(pl) - float(ref["loudness_lufs"]))
            sub.append(round(max(0.0, 100.0 * (1.0 - diff / 6.0)), 1))
    return round(sum(sub) / len(sub), 1) if sub else 100.0


def _score_layers(pred: list[dict[str, Any]], ref: list[dict[str, Any]]) -> float:
    if not ref and not pred:
        return 100.0
    used: set[int] = set()
    tp = 0.0
    for r in ref:
        r0, r1 = float(r["start_s"]), float(r["end_s"])
        best_j = -1
        best_iou = 0.0
        for j, p in enumerate(pred):
            if j in used or p.get("kind") != r.get("kind"):
                continue
            p0, p1 = float(p["start_s"]), float(p["end_s"])
            inter = max(0.0, min(r1, p1) - max(r0, p0))
            union = max(r1, p1) - min(r0, p0)
            iou = inter / union if union > 0 else 0.0
            if iou > best_iou:
                best_iou = iou
                best_j = j
        if best_j >= 0 and best_iou >= 0.3:
            used.add(best_j)
            tp += best_iou
    denom = len(ref) + len(pred)
    return round((200.0 * tp / denom) if denom else 100.0, 1)


def _unexpected_freezes(pred_freezes: list[dict[str, Any]], ref_freezes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for pf in pred_freezes:
        p0, p1 = float(pf["start_s"]), float(pf["end_s"])
        if p1 - p0 < FREEZE_MIN_S:
            continue
        matched_ref = any(
            min(p1, float(rf["end_s"])) - max(p0, float(rf["start_s"])) >= 0.5 * (p1 - p0)
            for rf in ref_freezes
        )
        if not matched_ref:
            out.append({"start_s": p0, "end_s": p1})
    return out


def score_breakdown(pred: dict[str, Any], ref: dict[str, Any], *, parts: tuple[str, ...] = ALL_PARTS) -> dict[str, Any]:
    """Compare one tool's breakdown JSON against a reference key.

    Every part in `parts` is always present in `scores`: either a numeric 0..100 score
    or the exact string "not measured" (never 0 when unmeasured, never omitted).
    """
    measured = set(pred.get("measured_parts") or [])
    scores: dict[str, float | str] = {}
    dur = float(ref.get("duration_s") or pred.get("duration_s") or 0.0)

    for part in parts:
        if part not in measured or part not in pred:
            scores[part] = NOT_MEASURED
            continue
        if part == "cuts":
            if "cuts" not in ref:
                scores[part] = NOT_MEASURED
            else:
                pr, rf = pred.get("cuts") or [], ref.get("cuts") or []
                tp, fp, fn = _match_events(pr, rf, CUT_TOL_S)
                scores[part] = _f1_pct(tp, fp, fn, both_empty=(not pr and not rf))
        elif part == "camera_move":
            if "camera_move" not in ref:
                scores[part] = NOT_MEASURED
            else:
                scores[part] = _overlap_score(pred.get("camera_move") or [], ref.get("camera_move") or [], "move_type", dur)
        elif part == "subject_motion":
            if "subject_motion" not in ref:
                scores[part] = NOT_MEASURED
            else:
                scores[part] = _overlap_score(pred.get("subject_motion") or [], ref.get("subject_motion") or [], "level", dur)
        elif part == "text":
            if "text" not in ref:
                scores[part] = NOT_MEASURED
            else:
                scores[part] = _score_text(pred.get("text") or [], ref.get("text") or [])
        elif part == "speech":
            if "speech" not in ref:
                scores[part] = NOT_MEASURED
            else:
                scores[part] = _score_speech(pred.get("speech") or [], ref.get("speech") or [])
        elif part == "sfx_beats":
            if "sfx_beats" not in ref:
                scores[part] = NOT_MEASURED
            else:
                scores[part] = _score_sfx_beats(pred.get("sfx_beats") or {}, ref.get("sfx_beats") or {})
        elif part == "layers":
            if "layers" not in ref:
                scores[part] = NOT_MEASURED
            else:
                scores[part] = _score_layers(pred.get("layers") or [], ref.get("layers") or [])

    unexpected = _unexpected_freezes(pred.get("freezes_s") or [], ref.get("freezes_s") or [])
    weighted_keys = ("cuts", "camera_move", "subject_motion", "text", "sfx_beats")
    all_weighted_ok = all(isinstance(scores.get(k), (int, float)) for k in weighted_keys)
    weighted_no_color = None
    if all_weighted_ok:
        total_w = sum(CMO_WEIGHTS[k] for k in weighted_keys)
        weighted_no_color = round(
            sum(float(scores[k]) * CMO_WEIGHTS[k] for k in weighted_keys) / total_w, 1
        )

    return {
        "clip_id": ref.get("clip_id") or pred.get("clip_id"),
        "tool": pred.get("tool"),
        "key_source": ref.get("key_source", "unknown"),
        "result": "test",
        "clock_fps": CLOCK_FPS,
        "runtime_min": round(float(pred.get("runtime_min") or 0.0), 3),
        "scores": scores,
        "weighted_ex_color": weighted_no_color if weighted_no_color is not None else NOT_MEASURED,
        "unexpected_freezes": unexpected,
        "publish_freeze_ok": len(unexpected) == 0,
    }


_THAI_COMBINING_RE = re.compile(r"^[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]+$")


def regroup_thai_words(words: list[dict[str, Any]], *, max_gap_s: float = 0.25) -> list[dict[str, Any]]:
    """Regroup faster-whisper's single-character Thai tokens into readable timed chunks (pure code).

    Combining marks/vowels always attach to the preceding token; adjacent non-space tokens
    within `max_gap_s` merge into one phrase chunk so per-second tables stay readable.
    """
    out: list[dict[str, Any]] = []
    for raw in words or []:
        tok = str(raw.get("word") or "")
        if not tok:
            continue
        t0 = float(raw.get("start_s") or 0.0)
        t1 = float(raw.get("end_s") or t0)
        if not out:
            out.append({"start_s": round(t0, 3), "end_s": round(t1, 3), "word": tok})
            continue
        prev = out[-1]
        gap = t0 - float(prev["end_s"])
        if tok.isspace():
            continue
        if _THAI_COMBINING_RE.match(tok) or gap <= max_gap_s:
            # Preserve a space if the token started with explicit whitespace or ASCII boundary after Thai
            prev["word"] = prev["word"] + ("" if _THAI_COMBINING_RE.match(tok) or not (tok[0].isascii() and not prev["word"][-1].isascii()) else " ") + tok
            prev["end_s"] = round(max(float(prev["end_s"]), t1), 3)
        else:
            out.append({"start_s": round(t0, 3), "end_s": round(t1, 3), "word": tok})
    return out


def _strip_common_shingles(text: str, shingles: set[str], shingle_len: int) -> str:
    """Remove character ranges covered by any recurring N-char non-whitespace shingle."""
    if not shingles or shingle_len <= 0:
        return text
    chars: list[str] = []
    idx_map: list[int] = []
    for i, ch in enumerate(text):
        if not ch.isspace():
            chars.append(ch.lower())
            idx_map.append(i)
    ns = "".join(chars)
    kill = [False] * len(text)
    for i in range(0, max(0, len(ns) - shingle_len + 1)):
        if ns[i : i + shingle_len] in shingles:
            for j in range(i, i + shingle_len):
                kill[idx_map[j]] = True
    out = "".join(ch for i, ch in enumerate(text) if not kill[i])
    return re.sub(r"\s+", " ", out).strip()


def clean_ocr_text(
    entries: list[dict[str, Any]],
    *,
    repeat_ratio: float = 0.6,
    merge_sim: float = 0.8,
    fuzzy_tokens: bool = True,
    shingle_len: int = 12,
) -> list[dict[str, Any]]:
    """Strip repeating HUD/watermark/disclaimer OCR text and merge consecutive similar spans.

    Rule tuned from S2 (EasyOCR 1 fps):
      1. Split each entry into whitespace tokens (EasyOCR output has no newlines).
      2. Drop tokens appearing in > `repeat_ratio` of entries (with optional fuzzy
         clustering at `merge_sim` and recurring `shingle_len`-char substring stripping
         to handle 1-char OCR jitter and unspaced Thai disclaimers).
      3. Merge consecutive non-empty entries whose normalized similarity >= `merge_sim`.
    """
    if not entries:
        return []
    n_sec = len(entries)
    thresh = repeat_ratio * n_sec
    drop_tokens: set[str] = set()
    common_shingles: set[str] = set()

    if not fuzzy_tokens:
        counts: dict[str, int] = {}
        for x in entries:
            for t in {tok.strip() for tok in re.split(r"\s+", str(x.get("text") or "")) if tok.strip()}:
                counts[t] = counts.get(t, 0) + 1
        drop_tokens = {t for t, c in counts.items() if c > thresh}
    else:
        clusters: list[tuple[str, set[str], set[int]]] = []
        for idx, x in enumerate(entries):
            for t in re.split(r"\s+", str(x.get("text") or "")):
                t = t.strip()
                if not t:
                    continue
                nt = _thai_norm(t) or t.lower()
                if len(nt) < 2:
                    continue
                placed = False
                for rep, members, secs in clusters:
                    if difflib.SequenceMatcher(None, nt, rep).ratio() >= merge_sim:
                        members.add(t)
                        secs.add(idx)
                        placed = True
                        break
                if not placed:
                    clusters.append((nt, {t}, {idx}))
        for _rep, members, secs in clusters:
            if len(secs) > thresh:
                drop_tokens.update(members)

        if shingle_len > 0:
            shingle_secs: dict[str, set[int]] = {}
            for idx, x in enumerate(entries):
                ns = re.sub(r"\s+", "", str(x.get("text") or "")).lower()
                seen: set[str] = set()
                for i in range(0, max(0, len(ns) - shingle_len + 1)):
                    sh = ns[i : i + shingle_len]
                    if sh not in seen:
                        seen.add(sh)
                        shingle_secs.setdefault(sh, set()).add(idx)
            common_shingles = {sh for sh, ss in shingle_secs.items() if len(ss) > thresh}

    cleaned: list[dict[str, Any]] = []
    for x in entries:
        toks = [t for t in re.split(r"\s+", str(x.get("text") or "").strip()) if t and t not in drop_tokens]
        txt = " ".join(toks)
        if common_shingles:
            txt = _strip_common_shingles(txt, common_shingles, shingle_len)
        txt = re.sub(r"[\s+*=•|]+$", "", re.sub(r"^[\s+*=•|]+", "", txt)).strip()
        if txt:
            cleaned.append({
                "start_s": float(x.get("start_s") or 0.0),
                "end_s": float(x.get("end_s") or 0.0),
                "text": txt,
            })

    merged: list[dict[str, Any]] = []
    for item in cleaned:
        if merged:
            prev_n = _thai_norm(merged[-1]["text"])
            cur_n = _thai_norm(item["text"])
            if prev_n and cur_n and difflib.SequenceMatcher(None, prev_n, cur_n).ratio() >= merge_sim:
                merged[-1]["end_s"] = item["end_s"]
                if len(item["text"]) > len(merged[-1]["text"]):
                    merged[-1]["text"] = item["text"]
                continue
        merged.append(dict(item))
    return merged


def check_duration_match(
    actual_duration_s: float,
    expected_duration_s: float,
    *,
    tol_s: float = 2.0,
    label: str = "duration_match",
) -> None:
    """Fail loudly if two durations disagree by more than `tol_s` seconds."""
    diff = abs(float(actual_duration_s) - float(expected_duration_s))
    if diff > tol_s:
        raise ValueError(
            f"{label} failed: actual={float(actual_duration_s):.3f}s vs "
            f"expected={float(expected_duration_s):.3f}s (diff={diff:.3f}s > {tol_s:.1f}s)"
        )


def merge_whisper_transcript(
    record: dict[str, Any],
    segments: list[dict[str, Any]],
    *,
    source_duration_s: float | None = None,
    duration_tol_s: float = 2.0,
) -> dict[str, Any]:
    """Return a copy of `record` with Whisper transcript segments wired into `speech`."""
    rec_dur = float(record.get("duration_s") or 0.0)
    if source_duration_s is not None:
        check_duration_match(rec_dur, source_duration_s, tol_s=duration_tol_s, label="transcript duration_match")
    out = dict(record)
    out["speech"] = [
        {
            "start_s": round(float(s["start_s"]), 3),
            "end_s": round(float(s["end_s"]), 3),
            "text": str(s.get("text") or "").strip(),
            "lang": str(s.get("lang") or "th"),
        }
        for s in (segments or [])
    ]
    measured = list(out.get("measured_parts") or [])
    if "speech" not in measured:
        measured.append("speech")
    out["measured_parts"] = measured
    if source_duration_s is not None:
        out["transcript_duration_s"] = round(float(source_duration_s), 3)
    return out


def render_shot_summary_tsv(
    record: dict[str, Any],
    *,
    clean_text: bool = True,
    max_ocr_chars: int = 140,
    expected_duration_s: float | None = None,
    duration_tol_s: float = 2.0,
    retention_by_sec: dict[int, float] | list[float] | None = None,
) -> str:
    """Compact 1-row-per-shot TSV — primary CMO/CGO Read file (much smaller than per_second.tsv).

    Enforces `duration_match` (±`duration_tol_s` s) when `expected_duration_s`,
    `record['source_duration_s']`, or `record['transcript_duration_s']` is present;
    mismatches raise ValueError loudly rather than emitting a misaligned table.
    """
    measured = set(record.get("measured_parts") or [])
    dur = float(record.get("duration_s") or 0.0)
    if expected_duration_s is not None:
        check_duration_match(dur, expected_duration_s, tol_s=duration_tol_s, label="shot-summary duration_match")
    for dk in ("source_duration_s", "transcript_duration_s"):
        if record.get(dk) is not None:
            check_duration_match(dur, float(record[dk]), tol_s=duration_tol_s, label=f"shot-summary {dk} duration_match")

    ret_src = retention_by_sec if retention_by_sec is not None else record.get("retention_by_sec")
    ret_map: dict[int, float] | None = None
    if isinstance(ret_src, dict):
        ret_map = {int(k): float(v) for k, v in ret_src.items()}
    elif isinstance(ret_src, list) and ret_src:
        ret_map = {i: float(v) for i, v in enumerate(ret_src)}

    cuts = sorted(c for c in (float(x) for x in (record.get("cuts") or [])) if 0.0 < c < dur) if "cuts" in measured else []
    bounds = [0.0, *cuts, dur] if dur > 0 else [0.0, 0.0]

    sb = (record.get("sfx_beats") or {}) if "sfx_beats" in measured else None
    speech = (record.get("speech") or []) if "speech" in measured else None
    raw_text = (record.get("text") or []) if "text" in measured else None
    text_segs = clean_ocr_text(raw_text) if (raw_text is not None and clean_text) else raw_text

    def _one_line(val: str, limit: int | None = None) -> str:
        s = re.sub(r"[\t\r\n]+", " ", val or "").strip()
        return s[:limit] if (limit and len(s) > limit) else s

    def _drop_pts(s0: float, s1: float) -> str:
        if not ret_map:
            return NOT_MEASURED
        k0 = int(math.floor(s0))
        k1 = int(math.floor(max(s0, s1 - 1e-6)))
        if k0 in ret_map and k1 in ret_map:
            return f"{ret_map[k1] - ret_map[k0]:.1f}"
        # Fall back to nearest covered boundary inside the shot only if both endpoints are absent
        avail = sorted(k for k in ret_map if k0 <= k <= k1)
        if len(avail) >= 2:
            return f"{ret_map[avail[-1]] - ret_map[avail[0]]:.1f}"
        return NOT_MEASURED

    FLASH_FADE_MAX_S = 0.4
    shots_bounds = list(zip(bounds, bounds[1:]))
    speech_by_shot: dict[int, list[str]] = {i: [] for i in range(1, len(shots_bounds) + 1)}
    if speech is not None and shots_bounds:
        for seg in speech:
            mid = 0.5 * (float(seg["start_s"]) + float(seg["end_s"]))
            target_idx = len(shots_bounds)
            for idx, (b0, b1) in enumerate(shots_bounds, start=1):
                if mid < b1 or idx == len(shots_bounds):
                    target_idx = idx
                    break
            speech_by_shot[target_idx].append(str(seg.get("text", "")))

    lines = ["shot\tstart\tend\tdur\tdrop_pts\tsfx_n\tbeat_n\tspeech_sample\tocr_sample\ttag"]
    for idx, (s0, s1) in enumerate(shots_bounds, start=1):
        drop_col = _drop_pts(s0, s1)
        if sb is None or "sfx_s" not in sb:
            sfx_col = NOT_MEASURED
        else:
            sfx_col = str(sum(1 for t in (sb.get("sfx_s") or []) if s0 <= float(t) < s1))
        if sb is None or "beats_s" not in sb:
            beat_col = NOT_MEASURED
        else:
            beat_col = str(sum(1 for t in (sb.get("beats_s") or []) if s0 <= float(t) < s1))

        if speech is None:
            sp_col = NOT_MEASURED
        else:
            sp_col = _one_line(" ".join(speech_by_shot.get(idx, ())), max_ocr_chars)

        if text_segs is None:
            tx_col = NOT_MEASURED
        else:
            mid = 0.5 * (s0 + s1)
            mid_hits = [str(x.get("text", "")) for x in text_segs if float(x["start_s"]) <= mid < float(x["end_s"])]
            if not mid_hits:
                mid_hits = [str(x.get("text", "")) for x in text_segs if float(x["end_s"]) > s0 and float(x["start_s"]) < s1]
            tx_col = _one_line(" | ".join(mid_hits), max_ocr_chars)

        tag_col = "flash/fade" if (s1 - s0) < FLASH_FADE_MAX_S else ""
        lines.append(f"{idx}\t{s0:.2f}\t{s1:.2f}\t{s1 - s0:.2f}\t{drop_col}\t{sfx_col}\t{beat_col}\t{sp_col}\t{tx_col}\t{tag_col}")
    return "\n".join(lines) + "\n"


def _fuzzy_cluster_count(texts: list[str], sim_thresh: float = 0.8) -> int:
    """Count distinct text clusters under SequenceMatcher >= sim_thresh (ignores 1-char OCR jitter)."""
    reps: list[str] = []
    for raw in texts:
        nt = _thai_norm(raw)
        if not nt:
            continue
        if not any(difflib.SequenceMatcher(None, nt, r).ratio() >= sim_thresh for r in reps):
            reps.append(nt)
    return len(reps)


def detect_subtitle_band(
    ocr_boxes: list[dict[str, Any]],
    *,
    n_bins: int = 20,
    min_conf: float = 0.3,
    repeat_ratio: float = 0.6,
    merge_sim: float = 0.8,
    neighbor_frac: float = 0.45,
) -> dict[str, Any]:
    """Automatically detect the subtitle vertical band [y_min, y_max] (0..1) from 2 fps OCR boxes.

    Zero hardcoded coordinates: scores every vertical bin purely from the clip's own boxes:
      - Drops boxes with conf < min_conf and static HUD strings repeating in > repeat_ratio of frames.
      - Groups near-identical consecutive strings (sim >= merge_sim) so 1-char OCR jitter on a
        watermark/disclaimer does NOT count as changing text.
      - Rewards bins with repeated text changes across the clip, readable hold duration (~1s+),
        letter content (alpha/Thai chars rather than pure numeric price ticks), and reasonable width.
      - Merges contiguous neighbor bins scoring >= neighbor_frac * peak_score.
    """
    if not ocr_boxes:
        return {"band": None, "peak_bin": None, "n_frames": 0, "bins": [], "text": []}

    valid = [
        b for b in ocr_boxes
        if float(b.get("conf", 1.0)) >= min_conf
        and str(b.get("text") or "").strip()
        and isinstance(b.get("box"), list)
        and len(b["box"]) == 4
    ]
    if not valid:
        return {"band": None, "peak_bin": None, "n_frames": 0, "bins": [], "text": []}

    all_ts = sorted({round(float(b["t"]), 3) for b in valid})
    n_frames = len(all_ts)
    if len(all_ts) >= 2:
        diffs = [round(b - a, 3) for a, b in zip(all_ts, all_ts[1:]) if b > a]
        frame_dt = sorted(diffs)[len(diffs) // 2] if diffs else 0.5
    else:
        frame_dt = 0.5

    # Step 1: Identify static HUD/watermark strings repeating > repeat_ratio of sampled frames (fuzzy).
    hud_clusters: list[tuple[str, set[str], set[float]]] = []
    for b in valid:
        raw = str(b["text"]).strip()
        nt = _thai_norm(raw)
        if len(nt) < 2:
            continue
        t = round(float(b["t"]), 3)
        placed = False
        for rep, members, ts_set in hud_clusters:
            if difflib.SequenceMatcher(None, nt, rep).ratio() >= merge_sim:
                members.add(raw)
                ts_set.add(t)
                placed = True
                break
        if not placed:
            hud_clusters.append((nt, {raw}, {t}))
    static_texts: set[str] = set()
    for _rep, members, ts_set in hud_clusters:
        if n_frames >= 3 and len(ts_set) > repeat_ratio * n_frames:
            static_texts.update(members)

    # Step 2: Populate vertical row bins (excluding static HUD boxes).
    by_bin_frame: list[dict[float, list[dict[str, Any]]]] = [{} for _ in range(n_bins)]
    for b in valid:
        raw = str(b["text"]).strip()
        if raw in static_texts:
            continue
        x0, y0, x1, y1 = (float(v) for v in b["box"])
        yc = max(0.0, min(0.9999, 0.5 * (y0 + y1)))
        bi = min(n_bins - 1, max(0, int(yc * n_bins)))
        t = round(float(b["t"]), 3)
        by_bin_frame[bi].setdefault(t, []).append(b)

    bin_stats: list[dict[str, Any]] = []
    for bi in range(n_bins):
        fmap = by_bin_frame[bi]
        y0_b = round(bi / n_bins, 3)
        y1_b = round((bi + 1) / n_bins, 3)
        if not fmap:
            bin_stats.append({
                "bin": bi, "y0": y0_b, "y1": y1_b, "presence": 0.0,
                "unique_clusters": 0, "change_events": 0, "avg_hold_s": 0.0,
                "mean_width": 0.0, "alpha_ratio": 0.0, "score": 0.0,
            })
            continue
        frame_texts: list[tuple[float, str]] = []
        widths: list[float] = []
        alpha_n = total_n = 0
        for t in sorted(fmap):
            items = sorted(fmap[t], key=lambda q: (round(float(q["box"][1]), 2), float(q["box"][0])))
            joined = " ".join(str(q["text"]).strip() for q in items)
            frame_texts.append((t, joined))
            span_w = max(float(q["box"][2]) for q in items) - min(float(q["box"][0]) for q in items)
            widths.append(max(0.0, min(1.0, span_w)))
            for ch in joined:
                if not ch.isspace():
                    total_n += 1
                    if ch.isalpha():
                        alpha_n += 1

        # Count transitions across consecutive frames in this bin (fuzzy sim < merge_sim)
        runs = 1
        transitions = 0
        prev_n = _thai_norm(frame_texts[0][1])
        for _t, txt in frame_texts[1:]:
            cur_n = _thai_norm(txt)
            if cur_n and prev_n and difflib.SequenceMatcher(None, prev_n, cur_n).ratio() >= merge_sim:
                continue
            runs += 1
            transitions += 1
            prev_n = cur_n

        uniq = _fuzzy_cluster_count([txt for _t, txt in frame_texts], sim_thresh=merge_sim)
        avg_hold_s = (len(frame_texts) * frame_dt) / max(1, runs)
        mean_w = sum(widths) / len(widths)
        alpha_ratio = alpha_n / total_n if total_n else 0.0
        presence = len(frame_texts) / max(1, n_frames)

        if uniq < 2 or transitions < 1:
            score = 0.0
        else:
            # Observed & tuned on S2: use unique_clusters (not raw transition count, which
            # lets a flickering top section banner beat the subtitle band) and uncapped
            # mean_width (subtitles span more horizontal width than banners/badges).
            hold_factor = min(1.0, avg_hold_s / 0.8)
            width_factor = max(0.05, mean_w)
            score = round(uniq * hold_factor * width_factor * alpha_ratio, 3)

        bin_stats.append({
            "bin": bi, "y0": y0_b, "y1": y1_b,
            "presence": round(presence, 3),
            "unique_clusters": uniq,
            "change_events": transitions,
            "avg_hold_s": round(avg_hold_s, 3),
            "mean_width": round(mean_w, 3),
            "alpha_ratio": round(alpha_ratio, 3),
            "score": score,
        })

    peak = max(bin_stats, key=lambda s: s["score"])
    if peak["score"] <= 0.0:
        return {"band": None, "peak_bin": None, "n_frames": n_frames, "bins": bin_stats, "text": []}

    p_idx = peak["bin"]
    thresh = neighbor_frac * peak["score"]
    lo = hi = p_idx
    while lo > 0 and bin_stats[lo - 1]["score"] >= thresh:
        lo -= 1
    while hi < n_bins - 1 and bin_stats[hi + 1]["score"] >= thresh:
        hi += 1
    band = [round(lo / n_bins, 3), round((hi + 1) / n_bins, 3)]

    # Step 3: Extract merged timed subtitle segments from boxes inside [band[0], band[1]].
    # Drop individual static HUD tokens even inside the winning band.
    per_t: dict[float, list[dict[str, Any]]] = {}
    for b in valid:
        raw = str(b["text"]).strip()
        if raw in static_texts:
            continue
        _x0, y0, _x1, y1 = (float(v) for v in b["box"])
        yc = 0.5 * (y0 + y1)
        if band[0] <= yc <= band[1]:
            per_t.setdefault(round(float(b["t"]), 3), []).append(b)

    raw_segs: list[dict[str, Any]] = []
    for t in sorted(per_t):
        items = sorted(per_t[t], key=lambda q: (round(float(q["box"][1]), 2), float(q["box"][0])))
        joined = " ".join(str(q["text"]).strip() for q in items if str(q["text"]).strip())
        if joined:
            raw_segs.append({"start_s": t, "end_s": round(t + frame_dt, 3), "text": joined})

    merged: list[dict[str, Any]] = []
    for item in raw_segs:
        if merged:
            prev_n = _thai_norm(merged[-1]["text"])
            cur_n = _thai_norm(item["text"])
            gap = item["start_s"] - merged[-1]["end_s"]
            if gap <= frame_dt * 1.1 and prev_n and cur_n and difflib.SequenceMatcher(None, prev_n, cur_n).ratio() >= merge_sim:
                merged[-1]["end_s"] = item["end_s"]
                if len(item["text"]) > len(merged[-1]["text"]):
                    merged[-1]["text"] = item["text"]
                continue
        merged.append(dict(item))

    return {
        "band": band,
        "peak_bin": p_idx,
        "n_frames": n_frames,
        "frame_dt_s": frame_dt,
        "static_hud_dropped": len(static_texts),
        "bins": bin_stats,
        "text": merged,
    }


def render_per_second_tsv(record: dict[str, Any]) -> str:
    """Pure-code per-second timeline TSV for CGO retention alignment (zero AI calls).

    Columns: second, cut, speech, on_screen_text, sfx_or_beat, camera_move, subject_motion
    Unmeasured parts print "not measured" rather than blank or 0.
    """
    measured = set(record.get("measured_parts") or [])
    dur = max(0, int(math.ceil(float(record.get("duration_s") or 0.0))))
    cuts = [float(x) for x in (record.get("cuts") or [])] if "cuts" in measured else None
    speech = (record.get("speech") or []) if "speech" in measured else None
    text = (record.get("text") or []) if "text" in measured else None
    sb = (record.get("sfx_beats") or {}) if "sfx_beats" in measured else None
    cam = (record.get("camera_move") or []) if "camera_move" in measured else None
    subj = (record.get("subject_motion") or []) if "subject_motion" in measured else None

    def _clean(val: str) -> str:
        return re.sub(r"[\t\r\n]+", " ", val or "").strip()

    lines = ["second\tcut\tspeech\ton_screen_text\tsfx_or_beat\tcamera_move\tsubject_motion"]
    for sec in range(dur):
        t0, t1 = float(sec), float(sec + 1)
        if cuts is None:
            c_col = NOT_MEASURED
        else:
            hits = [round(c, 2) for c in cuts if t0 <= c < t1]
            c_col = ",".join(f"{h:.2f}" for h in hits) if hits else ""

        if speech is None:
            sp_col = NOT_MEASURED
        else:
            bits: list[str] = []
            for x in speech:
                if not (float(x["end_s"]) > t0 and float(x["start_s"]) < t1):
                    continue
                if x.get("words"):
                    grouped = regroup_thai_words(x["words"])
                    hit_words = [g["word"] for g in grouped if float(g["end_s"]) > t0 and float(g["start_s"]) < t1]
                    if hit_words:
                        bits.append(" ".join(hit_words))
                        continue
                bits.append(str(x.get("text", "")))
            sp_col = _clean(" ".join(bits))

        if text is None:
            tx_col = NOT_MEASURED
        else:
            tx_col = _clean(" | ".join(
                str(x.get("text", ""))
                for x in text
                if float(x["end_s"]) > t0 and float(x["start_s"]) < t1
            ))

        if sb is None:
            au_col = NOT_MEASURED
        else:
            evs: list[str] = []
            for ev in (sb.get("sfx_s") or []):
                if t0 <= float(ev) < t1:
                    evs.append(f"sfx@{float(ev):.2f}")
            for ev in (sb.get("beats_s") or []):
                if t0 <= float(ev) < t1:
                    evs.append(f"beat@{float(ev):.2f}")
            au_col = ",".join(evs)

        if cam is None:
            cm_col = NOT_MEASURED
        else:
            mvs = [str(x.get("move_type", "")) for x in cam if float(x["end_s"]) > t0 and float(x["start_s"]) < t1]
            cm_col = mvs[0] if mvs else ""

        if subj is None:
            sj_col = NOT_MEASURED
        else:
            lvs = [str(x.get("level", "")) for x in subj if float(x["end_s"]) > t0 and float(x["start_s"]) < t1]
            sj_col = lvs[0] if lvs else ""

        lines.append(f"{sec}\t{c_col}\t{sp_col}\t{tx_col}\t{au_col}\t{cm_col}\t{sj_col}")
    return "\n".join(lines) + "\n"


def render_score_table(rows: list[dict[str, Any]], *, parts: tuple[str, ...] = ALL_PARTS) -> str:
    """Markdown table with every tool x clip x part; unmeasured parts print 'not measured'."""
    header = ["tool", "clip", "key", *parts, "min", "result"]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * len(header)) + " |",
    ]
    for r in rows:
        cells = [str(r.get("tool", "")), str(r.get("clip_id", "")), str(r.get("key_source", ""))]
        sc = r.get("scores") or {}
        for p in parts:
            v = sc.get(p, NOT_MEASURED)
            cells.append(f"{v:.1f}" if isinstance(v, (int, float)) else NOT_MEASURED)
        cells.append(f"{float(r.get('runtime_min') or 0.0):.2f}")
        cells.append(str(r.get("result", "test")))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CPU measurements (baseline = film_breakdown untouched; A-CPU = zero torch)
# ---------------------------------------------------------------------------

def _run_film_breakdown(video: Path, out_dir: Path) -> tuple[list[float], float, str]:
    with tempfile.TemporaryDirectory() as tmp:
        fb_out = out_dir if out_dir else Path(tmp)
        subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "film_breakdown.py"), str(video), "--out", str(fb_out)],
            check=True, capture_output=True, text=True,
        )
        summary = json.loads((fb_out / "summary.json").read_text(encoding="utf-8"))
        rows = list(csv.DictReader((fb_out / "shots.csv").open(encoding="utf-8")))
        cuts = [round(float(r["start_s"]), 3) for r in rows[1:]]
        return cuts, float(summary["runtime_s"]), str(summary.get("method", "ffmpeg"))


def _classify_camera_and_motion(
    video: Path,
    cuts: list[float],
    duration_s: float,
    *,
    sample_fps: float = 5.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[float]]:
    """Lightweight single-threaded OpenCV Farneback optical flow on <=160px frames decoded via ffmpeg."""
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    probe = json.loads(
        subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-select_streams", "v:0", "-show_entries", "stream=width,height",
                "-of", "json", str(video),
            ],
            text=True,
        )
    )
    sw = int(probe["streams"][0]["width"])
    sh = int(probe["streams"][0]["height"])
    if sw >= sh:
        nw = 160
        nh = max(2, (int(round(sh * 160 / max(sw, 1))) // 2) * 2)
    else:
        nh = 160
        nw = max(2, (int(round(sw * 160 / max(sh, 1))) // 2) * 2)

    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vf", f"fps={sample_fps},scale={nw}:{nh}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True, check=False,
    ).stdout
    size = nw * nh * 3
    frames: list[tuple[float, np.ndarray]] = []
    rgb_means: list[np.ndarray] = []
    for k in range(len(raw) // size):
        rgb = np.frombuffer(raw, dtype=np.uint8, count=size, offset=k * size).reshape((nh, nw, 3))
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        frames.append((k / sample_fps, gray))
        rgb_means.append(rgb.mean(axis=(0, 1)))

    pairs: list[tuple[float, str, float, float]] = []
    freezes: list[dict[str, Any]] = []
    freeze_start: float | None = None
    for (t0, g0), (t1, g1) in zip(frames, frames[1:]):
        diff = float(np.mean(np.abs(g1.astype(np.float32) - g0.astype(np.float32))))
        if diff < 0.8:
            if freeze_start is None:
                freeze_start = t0
        else:
            if freeze_start is not None and (t0 - freeze_start) >= FREEZE_MIN_S:
                freezes.append({"start_s": round(freeze_start, 3), "end_s": round(t0, 3)})
            freeze_start = None

        flow = cv2.calcOpticalFlowFarneback(g0, g1, None, 0.5, 2, 11, 2, 5, 1.1, 0)
        fx, fy = flow[..., 0], flow[..., 1]
        mx = float(np.median(fx))
        my = float(np.median(fy))
        med_mag = math.hypot(mx, my)
        # Radial component checks zoom-in vs zoom-out around center.
        h, w = fx.shape
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        cx, cy = xx - w / 2.0, yy - h / 2.0
        norm = np.sqrt(cx * cx + cy * cy) + 1e-6
        radial = float(np.median(((fx - mx) * cx + (fy - my) * cy) / norm))
        res_mag = float(np.median(np.sqrt((fx - mx) ** 2 + (fy - my) ** 2)))

        if med_mag < 0.35 and abs(radial) < 0.35:
            mv = "static"
        elif abs(radial) > max(0.5, med_mag * 0.8):
            mv = "zoom_in" if radial > 0 else "zoom_out"
        elif abs(mx) >= abs(my) * 1.3:
            mv = "pan_right" if mx < 0 else "pan_left"
        elif abs(my) >= abs(mx) * 1.3:
            mv = "tilt_down" if my < 0 else "tilt_up"
        else:
            mv = "mixed"
        pairs.append((t0, mv, med_mag, res_mag))

    if freeze_start is not None and (duration_s - freeze_start) >= FREEZE_MIN_S:
        freezes.append({"start_s": round(freeze_start, 3), "end_s": round(duration_s, 3)})

    boundaries = [0.0] + sorted(c for c in cuts if 0 < c < duration_s) + [duration_s]
    cam_segs: list[dict[str, Any]] = []
    subj_segs: list[dict[str, Any]] = []
    for s0, s1 in zip(boundaries, boundaries[1:]):
        in_shot = [p for p in pairs if s0 <= p[0] < s1]
        if not in_shot:
            cam_segs.append({"start_s": round(s0, 3), "end_s": round(s1, 3), "move_type": "static", "speed": 0.0})
            subj_segs.append({"start_s": round(s0, 3), "end_s": round(s1, 3), "level": "static", "score": 0.0})
            continue
        counts: dict[str, int] = {}
        for _, mv, _, _ in in_shot:
            counts[mv] = counts.get(mv, 0) + 1
        top = max(counts, key=lambda k: counts[k])
        avg_spd = sum(p[2] for p in in_shot) / len(in_shot)
        avg_res = sum(p[3] for p in in_shot) / len(in_shot)
        level = "static" if avg_res < 0.35 else ("low" if avg_res < 1.2 else ("medium" if avg_res < 3.0 else "high"))
        cam_segs.append({"start_s": round(s0, 3), "end_s": round(s1, 3), "move_type": top, "speed": round(avg_spd, 3)})
        subj_segs.append({"start_s": round(s0, 3), "end_s": round(s1, 3), "level": level, "score": round(avg_res, 3)})

    mean_rgb = [round(float(x), 1) for x in np.mean(rgb_means, axis=0)] if rgb_means else [0.0, 0.0, 0.0]
    return cam_segs, subj_segs, freezes, mean_rgb


def _detect_text_spans(video: Path, *, sample_fps: float = 2.0) -> list[dict[str, Any]]:
    """High-contrast white-on-dark glyph detector across lower/center bands (no OCR binary required)."""
    import numpy as np

    w, h = 360, 180
    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vf", f"fps={sample_fps},scale={w}:{h}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True, check=False,
    ).stdout
    size = w * h * 3
    if len(raw) < size:
        return []
    spans: list[dict[str, Any]] = []
    active_start: float | None = None
    last_t = 0.0
    for k in range(len(raw) // size):
        t = k / sample_fps
        last_t = t
        arr = np.frombuffer(raw, dtype=np.uint8, count=size, offset=k * size).reshape((h, w, 3))
        white = (arr[:, :, 0] > 225) & (arr[:, :, 1] > 225) & (arr[:, :, 2] > 225)
        dark = (arr[:, :, 0] < 90) & (arr[:, :, 1] < 90) & (arr[:, :, 2] < 90)
        left_edge = white[:, 3:-3] & (dark[:, :-6] | dark[:, 6:])
        score = int(left_edge.sum())
        if score >= 120:
            if active_start is None:
                active_start = t
        elif active_start is not None:
            spans.append({"start_s": round(active_start, 3), "end_s": round(t, 3), "text": ""})
            active_start = None
    if active_start is not None:
        spans.append({"start_s": round(active_start, 3), "end_s": round(last_t + 1.0 / sample_fps, 3), "text": ""})
    return spans


def _audio_onsets_and_lufs(video: Path) -> dict[str, Any]:
    """Pure ffmpeg + numpy onset/beat envelope + integrated LUFS (no librosa/scipy needed)."""
    import numpy as np

    eb = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    m_i = re.search(r"I:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*LUFS", eb.stderr or "")
    lufs = float(m_i.group(1)) if m_i else None

    pcm = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
        ],
        capture_output=True, check=False,
    ).stdout
    if len(pcm) < 3200:
        return {"beats_s": [], "sfx_s": [], "loudness_lufs": lufs}
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    hop = 800  # 50 ms
    n_frames = len(samples) // hop
    if n_frames < 3:
        return {"beats_s": [], "sfx_s": [], "loudness_lufs": lufs}
    rms = np.sqrt(np.mean(samples[: n_frames * hop].reshape((n_frames, hop)) ** 2, axis=1))
    diff = np.maximum(0.0, np.diff(rms))
    thresh = float(np.mean(diff) + 1.5 * np.std(diff))
    onsets: list[float] = []
    last = -1.0
    for idx, val in enumerate(diff):
        t = (idx + 1) * (hop / 16000.0)
        if val > max(thresh, 0.02) and (t - last) >= 0.25:
            onsets.append(round(t, 3))
            last = t
    return {"beats_s": onsets, "sfx_s": [], "loudness_lufs": lufs}


def measure_baseline(video: Path, clip_id: str, out_dir: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    cuts, dur, method = _run_film_breakdown(video, out_dir / "film_breakdown")
    rec: dict[str, Any] = {
        "schema_version": "g1.v1",
        "clip_id": clip_id,
        "tool": "baseline",
        "result": "test",
        "clock_fps": CLOCK_FPS,
        "duration_s": round(dur, 3),
        "source_sha256": sha256_file(video),
        "runtime_min": round((time.monotonic() - t0) / 60.0, 4),
        "measured_parts": ["cuts"],
        "cuts": cuts,
        "notes": f"film_breakdown.py untouched (method={method})",
    }
    validate_record(rec)
    return rec


def measure_a_cpu(video: Path, clip_id: str, out_dir: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    cuts, dur, method = _run_film_breakdown(video, out_dir / "film_breakdown")
    cam, subj, freezes, mean_rgb = _classify_camera_and_motion(video, cuts, dur)
    text_spans = _detect_text_spans(video)
    sfx_beats = _audio_onsets_and_lufs(video)
    rec: dict[str, Any] = {
        "schema_version": "g1.v1",
        "clip_id": clip_id,
        "tool": "A_cpu",
        "result": "test",
        "clock_fps": CLOCK_FPS,
        "duration_s": round(dur, 3),
        "source_sha256": sha256_file(video),
        "runtime_min": round((time.monotonic() - t0) / 60.0, 4),
        "measured_parts": ["cuts", "camera_move", "subject_motion", "text", "sfx_beats", "color_framing"],
        "cuts": cuts,
        "camera_move": cam,
        "subject_motion": subj,
        "text": text_spans,
        "sfx_beats": sfx_beats,
        "color_framing": {"mean_rgb": mean_rgb},
        "freezes_s": freezes,
        "notes": f"CPU-only A (method={method}; optical flow 160px Farneback; text contrast gate; ffmpeg+numpy audio; speech/layers/htdemucs deferred to T4 or whisper pass)",
    }
    validate_record(rec)
    return rec


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_n = sub.add_parser("normalize", help="Normalize a clip to 30 fps CFR")
    p_n.add_argument("src", type=Path)
    p_n.add_argument("dst", type=Path)

    p_r = sub.add_parser("reencode", help="Make a social-style re-encoded copy (30 fps CFR, CRF 28)")
    p_r.add_argument("src", type=Path)
    p_r.add_argument("dst", type=Path)

    p_b = sub.add_parser("measure-baseline", help="Run untouched film_breakdown.py baseline")
    p_b.add_argument("video", type=Path)
    p_b.add_argument("--clip-id", required=True)
    p_b.add_argument("--out", type=Path, required=True)

    p_a = sub.add_parser("measure-a-cpu", help="Run CPU-only candidate A measurement")
    p_a.add_argument("video", type=Path)
    p_a.add_argument("--clip-id", required=True)
    p_a.add_argument("--out", type=Path, required=True)

    p_s = sub.add_parser("score", help="Score a breakdown JSON against an answer key JSON")
    p_s.add_argument("--pred", type=Path, required=True)
    p_s.add_argument("--key", type=Path, required=True)
    p_s.add_argument("--out", type=Path)

    p_t = sub.add_parser("table", help="Render a Markdown score table from score JSON files")
    p_t.add_argument("scores", nargs="+", type=Path)
    p_t.add_argument("--out", type=Path)

    p_ps = sub.add_parser("per-second", help="Render a pure-code per-second TSV for CGO retention alignment")
    p_ps.add_argument("--breakdown", type=Path, required=True)
    p_ps.add_argument("--out", type=Path)

    p_ss = sub.add_parser("shot-summary", help="Render compact 1-row-per-shot TSV (primary CMO/CGO Read file)")
    p_ss.add_argument("--breakdown", type=Path, required=True)
    p_ss.add_argument("--raw-text", action="store_true", help="Disable repeating HUD/watermark OCR cleanup")
    p_ss.add_argument("--expected-duration", type=float, help="Fail loudly if breakdown duration differs by >2s")
    p_ss.add_argument("--retention-json", type=Path, help="Optional JSON mapping second -> retention pct for drop_pts")
    p_ss.add_argument("--out", type=Path)

    p_ms = sub.add_parser("merge-speech", help="Wire a Whisper transcript JSON into a breakdown JSON (with ±2s duration guard)")
    p_ms.add_argument("--breakdown", type=Path, required=True)
    p_ms.add_argument("--transcript", type=Path, required=True)
    p_ms.add_argument("--out", type=Path, required=True)

    p_sb = sub.add_parser("subtitle-band", help="Auto-detect subtitle band from 2 fps <clip>.ocr.json (zero GPU)")
    p_sb.add_argument("--ocr", type=Path, required=True)
    p_sb.add_argument("--out", type=Path)
    p_sb.add_argument("--n-bins", type=int, default=20)
    p_sb.add_argument("--min-conf", type=float, default=0.3)

    args = ap.parse_args(argv)
    if args.cmd in ("normalize", "reencode"):
        args.dst.parent.mkdir(parents=True, exist_ok=True)
        cmd = pinned_normalize_cmd(args.src, args.dst) if args.cmd == "normalize" else pinned_reencode_cmd(args.src, args.dst)
        subprocess.run(cmd, check=True)
        print(json.dumps({"cmd": cmd, "sha256": sha256_file(args.dst)}, indent=2))
        return 0
    if args.cmd == "measure-baseline":
        args.out.mkdir(parents=True, exist_ok=True)
        rec = measure_baseline(args.video, args.clip_id, args.out)
        (args.out / "breakdown.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "out": str(args.out / "breakdown.json"), "cuts": len(rec["cuts"])}))
        return 0
    if args.cmd == "measure-a-cpu":
        args.out.mkdir(parents=True, exist_ok=True)
        rec = measure_a_cpu(args.video, args.clip_id, args.out)
        (args.out / "breakdown.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "out": str(args.out / "breakdown.json"), "cuts": len(rec["cuts"])}))
        return 0
    if args.cmd == "score":
        pred = json.loads(args.pred.read_text(encoding="utf-8"))
        ref = json.loads(args.key.read_text(encoding="utf-8"))
        validate_record(pred)
        validate_record(ref)
        res = score_breakdown(pred, ref)
        text = json.dumps(res, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8")
        sys.stdout.write(text)
        return 0
    if args.cmd == "table":
        rows = [json.loads(p.read_text(encoding="utf-8")) for p in args.scores]
        md = render_score_table(rows)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(md, encoding="utf-8")
        sys.stdout.write(md)
        return 0
    if args.cmd == "per-second":
        rec = json.loads(args.breakdown.read_text(encoding="utf-8"))
        validate_record(rec)
        tsv = render_per_second_tsv(rec)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(tsv, encoding="utf-8")
        sys.stdout.write(tsv)
        return 0
    if args.cmd == "shot-summary":
        rec = json.loads(args.breakdown.read_text(encoding="utf-8"))
        validate_record(rec)
        ret = json.loads(args.retention_json.read_text(encoding="utf-8")) if args.retention_json else None
        tsv = render_shot_summary_tsv(
            rec,
            clean_text=not args.raw_text,
            expected_duration_s=args.expected_duration,
            retention_by_sec=ret,
        )
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(tsv, encoding="utf-8")
        sys.stdout.write(tsv)
        return 0
    if args.cmd == "merge-speech":
        rec = json.loads(args.breakdown.read_text(encoding="utf-8"))
        tr = json.loads(args.transcript.read_text(encoding="utf-8"))
        segs = tr.get("segs") if isinstance(tr, dict) and "segs" in tr else tr.get("speech", tr)
        tr_dur = tr.get("duration_s") if isinstance(tr, dict) else None
        merged = merge_whisper_transcript(rec, segs, source_duration_s=tr_dur)
        validate_record(merged)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "out": str(args.out), "speech_segs": len(merged["speech"]), "duration_s": merged["duration_s"]}))
        return 0
    if args.cmd == "subtitle-band":
        boxes = json.loads(args.ocr.read_text(encoding="utf-8"))
        res = detect_subtitle_band(boxes, n_bins=args.n_bins, min_conf=args.min_conf)
        out_txt = json.dumps(res, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(out_txt, encoding="utf-8")
        sys.stdout.write(out_txt)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
