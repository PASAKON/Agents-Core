#!/usr/bin/env python3
"""Unified Config-Driven Video QC Engine (VQC-1228).

Supports Channel/Series x Format (9:16 & 16:9) x Platform YAML matrices under
config/video_qc/ with zero hardcoded channel logic, version-pinned rules & 1-flag
rollback, fail-closed detector fault handling (UNKNOWN/BLOCK, never PASS),
separate short_fast vs long_master queues, and capture_pack.v2 manifest binding.

Reuses tools/video_check_common.py without breaking bl_checker.py,
mypasakon_checker.py, video_preflight.py, or script_preflight.py.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import video_check_common as vcc  # noqa: E402

DEFAULT_CONFIG_DIR = ROOT / "config" / "video_qc"
DEFAULT_ENFORCE_ENV = "VIDEO_QC_ENFORCE"
RESULT_SEVERITIES: tuple[str, ...] = ("BLOCK", "REVIEW", "UNKNOWN", "SUGGEST", "PASS", "N/A")
CREDIT_PILL_ALLOWED_DEFAULT: tuple[str, ...] = ("news_clip", "real_photo")
FORMAT_ALIASES: dict[str, str] = {
    "9x16": "short_9x16",
    "9:16": "short_9x16",
    "short": "short_9x16",
    "16x9": "long_16x9",
    "16:9": "long_16x9",
    "long": "long_16x9",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"missing Video QC config file: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"invalid YAML mapping in {path}")
    return data


def load_rules_version(config_dir: Path | None = None, version: str | None = None) -> tuple[str, dict[str, dict[str, Any]]]:
    """Load merged rule definitions for a specific pinned version (supports inherits)."""
    cfg_root = Path(config_dir or DEFAULT_CONFIG_DIR)
    reg = _read_yaml(cfg_root / "rules.yaml")
    versions = reg.get("versions") or {}
    target = str(version or reg.get("default_rules_version") or "").strip()
    if target not in versions:
        raise ValueError(f"unknown rules version {target!r} (available: {sorted(versions)})")

    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    cur = target
    while cur:
        if cur in seen:
            raise ValueError(f"circular rules inheritance at {cur!r}")
        seen.add(cur)
        entry = versions.get(cur)
        if not isinstance(entry, dict):
            raise ValueError(f"missing inherited rules version {cur!r}")
        chain.append(entry)
        cur = str(entry.get("inherits") or "").strip()

    merged: dict[str, dict[str, Any]] = {}
    for entry in reversed(chain):
        for rid, rmeta in (entry.get("rules") or {}).items():
            base = dict(merged.get(rid) or {})
            base.update(rmeta or {})
            merged[str(rid)] = base
    return target, merged


def load_qc_profile(
    channel: str,
    fmt: str,
    platform: str,
    *,
    series: str | None = None,
    trial: bool = False,
    config_dir: Path | None = None,
    rules_version: str | None = None,
) -> dict[str, Any]:
    """Load an isolated Channel x Series x Format x Platform profile with zero global cache."""
    cfg_root = Path(config_dir or DEFAULT_CONFIG_DIR)
    ch_cfg = _read_yaml(cfg_root / "channels" / f"{channel}.yaml")
    if ch_cfg.get("fixture") and not trial:
        raise ValueError(f"fixture cannot ship: channel {channel!r} requires trial=True")
    allowed_series = ch_cfg.get("series") or []
    if series is not None and allowed_series and series not in allowed_series:
        raise ValueError(f"unsupported series {series!r} for channel {channel!r} (allowed: {allowed_series})")
    fmt_key = str(fmt).strip()
    if not (cfg_root / "formats" / f"{fmt_key}.yaml").is_file():
        fmt_key = FORMAT_ALIASES.get(fmt_key.lower(), fmt_key)
    fmt_cfg = _read_yaml(cfg_root / "formats" / f"{fmt_key}.yaml")
    plat_cfg = _read_yaml(cfg_root / "platforms" / f"{platform}.yaml")
    supported = plat_cfg.get("supported_formats") or []
    if supported and fmt_key not in supported:
        raise ValueError(f"platform {platform!r} does not support format {fmt!r} (supported: {supported})")
    r_ver, rules = load_rules_version(cfg_root, version=rules_version)
    return {
        "channel_name": str(ch_cfg.get("channel") or channel),
        "series_name": str(series) if series is not None else None,
        "format_name": str(fmt_cfg.get("format") or fmt),
        "platform_name": str(plat_cfg.get("platform") or platform),
        "queue_lane": str(fmt_cfg.get("queue_lane") or "short_fast"),
        "rules_version": r_ver,
        "rules": rules,
        "channel": ch_cfg,
        "format": fmt_cfg,
        "platform": plat_cfg,
    }


def resolve_layout_job(
    channel: str,
    series: str,
    fmt: str,
    platform: str,
    episode: str,
    revision: str,
    *,
    trial: bool = False,
    config_dir: Path | None = None,
    rules_version: str | None = None,
) -> dict[str, Any]:
    """Layout-Lab aligned resolver (`format_check.py`): deep-copied isolated job envelope."""
    import copy

    prof = load_qc_profile(
        channel,
        fmt,
        platform,
        series=series,
        trial=trial,
        config_dir=config_dir,
        rules_version=rules_version,
    )
    return copy.deepcopy({
        "job": [channel, series, fmt, platform, str(episode), str(revision), prof["rules_version"]],
        "lane": prof["queue_lane"],
        "brand": prof["channel"],
        "layout": prof["format"],
        "platform": prof["platform"],
    })


def place_layer(
    src: tuple[float, float],
    area: tuple[float, float, float, float] | list[float],
    fit: str = "contain",
) -> list[float]:
    """Aspect-preserving contain (evidence) or cover (presenter) placement (`format_check.py`)."""
    w, h = float(src[0]), float(src[1])
    x, y, area_w, area_h = (float(v) for v in area)
    if min(w, h, area_w, area_h) <= 0 or fit not in ("contain", "cover"):
        raise ValueError("bad geometry")
    scale = (min if fit == "contain" else max)(area_w / w, area_h / h)
    return [x + (area_w - w * scale) / 2.0, y + (area_h - h * scale) / 2.0, w * scale, h * scale]


def audit_layout_geometry(
    job: dict[str, Any],
    src: tuple[float, float],
    box: tuple[float, float, float, float] | list[float],
    chapters: list[int | float],
    duration_ms: int | float,
    spans: list[tuple[int | float, int | float]],
    *,
    rel_tol: float = 0.005,
    fit: str = "contain",
    head_top_pct: float | None = None,
    chin_bottom_pct: float | None = None,
) -> list[str]:
    """Layout-Lab aligned geometry audit returning sorted error codes:
    STRETCH, CHAPTERS, TIMELINE, COVERAGE, HEAD_CLIPPED, CHIN_CLIPPED.
    """
    errs: list[str] = []
    w, h = float(src[0]), float(src[1])
    bw, bh = float(box[2]), float(box[3])
    if min(w, h, bw, bh) <= 0 or not math.isclose(bw / w, bh / h, rel_tol=rel_tol):
        errs.append("STRETCH")
    if fit == "cover":
        if head_top_pct is not None and float(head_top_pct) < 0.0:
            errs.append("HEAD_CLIPPED")
        if chin_bottom_pct is not None and float(chin_bottom_pct) < 0.0:
            errs.append("CHIN_CLIPPED")
    layout = job.get("layout") or {}
    if layout.get("check_long_form_chapters") or layout.get("chapters"):
        if (
            not chapters
            or chapters[0] != 0
            or chapters[-1] >= duration_ms
            or any(a >= b for a, b in zip(chapters, chapters[1:]))
        ):
            errs.append("CHAPTERS")
    cursor = 0
    for a, b in spans:
        if a != cursor or b <= a:
            errs.append("TIMELINE")
        cursor = b
    if cursor != duration_ms:
        errs.append("COVERAGE")
    return sorted(set(errs))


def make_finding(
    *,
    result: str,
    rule_id: str,
    version: str,
    scope: str,
    shot_or_layer: str,
    time_range: tuple[float, float] | list[float] | None,
    expected: str,
    actual: str,
    method: str,
    owner: str,
    fix_action: str = "",
    recheck: str = "",
    frame_range: tuple[int, int] | list[int] | None = None,
    confidence: float = 1.0,
    evidence: str | None = None,
) -> dict[str, Any]:
    if result not in RESULT_SEVERITIES:
        raise ValueError(f"invalid finding result {result!r}")
    return {
        "result": result,
        "rule_id": f"{rule_id}@{version}",
        "scope": scope,
        "shot_or_layer": str(shot_or_layer),
        "time_range": [round(float(time_range[0]), 3), round(float(time_range[1]), 3)] if time_range else None,
        "frame_range": [int(frame_range[0]), int(frame_range[1])] if frame_range else None,
        "expected": str(expected),
        "actual": str(actual),
        "method": str(method),
        "confidence": round(float(confidence), 3),
        "evidence": evidence,
        "fix_action": str(fix_action),
        "owner": str(owner),
        "recheck": str(recheck),
    }


def compute_overall_status(findings: list[dict[str, Any]]) -> str:
    """Fail-closed status rollup: never PASS when BLOCK, UNKNOWN, or REVIEW exists."""
    results = {f.get("result") for f in findings}
    if "BLOCK" in results:
        return "BLOCK"
    if "UNKNOWN" in results:
        return "UNKNOWN"
    if "REVIEW" in results:
        return "REVIEW"
    if "PASS" in results:
        return "PASS"
    return "N/A"


def is_enforce_enabled(env: dict[str, str] | None = None) -> bool:
    e = os.environ if env is None else env
    raw = str(e.get(DEFAULT_ENFORCE_ENV, "1")).strip().lower()
    return raw not in ("0", "false", "no", "off")


def run_detector_safe(
    rule_id: str,
    version: str,
    scope: str,
    owner: str,
    fn: Callable[[], list[dict[str, Any]]],
    *,
    shot_or_layer: str = "clip",
) -> list[dict[str, Any]]:
    """Fail-closed wrapper: any detector crash/missing input emits UNKNOWN (never PASS)."""
    try:
        out = fn()
        return list(out)
    except Exception as exc:  # noqa: BLE001
        return [make_finding(
            result="UNKNOWN",
            rule_id=rule_id,
            version=version,
            scope=scope,
            shot_or_layer=shot_or_layer,
            time_range=None,
            expected="detector completes cleanly",
            actual=f"detector_fault: {type(exc).__name__}: {exc}",
            method="fail_closed_guard",
            confidence=0.0,
            fix_action="Repair missing input or detector error and re-run QC",
            owner=owner,
            recheck=f"re-run {rule_id}",
        )]


def merge_contiguous_events(
    flagged_frames: list[dict[str, Any]],
    *,
    fps: float = 30.0,
) -> list[dict[str, Any]]:
    """Merge consecutive frame indices into single [t_start, t_end) / [f_start, f_end] spans."""
    if not flagged_frames:
        return []
    ordered = sorted(flagged_frames, key=lambda r: int(r["frame"]))
    events: list[dict[str, Any]] = []
    cur_start = int(ordered[0]["frame"])
    cur_end = cur_start
    cur_items = [ordered[0]]
    for row in ordered[1:]:
        fi = int(row["frame"])
        if fi <= cur_end + 1:
            cur_end = max(cur_end, fi)
            cur_items.append(row)
        else:
            events.append({
                "frame_range": [cur_start, cur_end],
                "time_range": [round(cur_start / fps, 3), round((cur_end + 1) / fps, 3)],
                "frame_count": len(cur_items),
                "sample": cur_items[0],
            })
            cur_start = cur_end = fi
            cur_items = [row]
    events.append({
        "frame_range": [cur_start, cur_end],
        "time_range": [round(cur_start / fps, 3), round((cur_end + 1) / fps, 3)],
        "frame_count": len(cur_items),
        "sample": cur_items[0],
    })
    return events


# ═══════════════════════════════════════════════════════════════════════════
# Core & Channel Detectors
# ═══════════════════════════════════════════════════════════════════════════

def check_aspect_stretch(
    layers: list[dict[str, Any]],
    version: str,
    *,
    max_ratio_diff_pct: float = 2.0,
    owner: str = "cto",
) -> list[dict[str, Any]]:
    """Detect non-uniform scaleX != scaleY or source-vs-dest aspect ratio stretching."""
    findings: list[dict[str, Any]] = []
    for layer in layers:
        lid = str(layer.get("layer_id") or layer.get("id") or "layer")
        tr = layer.get("time_range")
        sx = layer.get("scale_x")
        sy = layer.get("scale_y")
        if sx is not None and sy is not None and float(sx) > 0 and float(sy) > 0:
            diff_pct = abs(float(sx) - float(sy)) / max(float(sx), float(sy)) * 100.0
            if diff_pct > max_ratio_diff_pct:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="ASPECT_NON_UNIFORM_STRETCH",
                    version=version,
                    scope="core",
                    shot_or_layer=lid,
                    time_range=tr,
                    expected=f"scale_x == scale_y (diff <= {max_ratio_diff_pct:.1f}%)",
                    actual=f"scale_x={sx:.4f}, scale_y={sy:.4f} (diff={diff_pct:.2f}%)",
                    method="layer_transform_check",
                    owner=owner,
                    fix_action="Use uniform scaling + crop/re-layout; never stretch presenter/video layers.",
                    recheck=f"re-check {lid} transform",
                ))
        sw, sh = layer.get("source_w"), layer.get("source_h")
        dw, dh = layer.get("dest_w"), layer.get("dest_h")
        if all(v is not None and float(v) > 0 for v in (sw, sh, dw, dh)):
            src_ar = float(sw) / float(sh)
            dst_ar = float(dw) / float(dh)
            ar_diff_pct = abs(src_ar - dst_ar) / max(src_ar, dst_ar) * 100.0
            if ar_diff_pct > max_ratio_diff_pct and not layer.get("cropped_to_fit", False):
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="ASPECT_NON_UNIFORM_STRETCH",
                    version=version,
                    scope="core",
                    shot_or_layer=lid,
                    time_range=tr,
                    expected=f"aspect ratio preserved (diff <= {max_ratio_diff_pct:.1f}%)",
                    actual=f"src={sw}x{sh} (AR {src_ar:.3f}) -> dst={dw}x{dh} (AR {dst_ar:.3f}, diff={ar_diff_pct:.2f}%)",
                    method="source_vs_dest_aspect",
                    owner=owner,
                    fix_action="Re-layout or center-crop to match target aspect ratio; never squash/stretch.",
                    recheck=f"verify {lid} crop/re-layout bbox",
                ))
    if not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="ASPECT_NON_UNIFORM_STRETCH",
            version=version,
            scope="core",
            shot_or_layer="all_layers",
            time_range=None,
            expected=f"uniform scale & AR diff <= {max_ratio_diff_pct:.1f}%",
            actual="no stretch detected",
            method="layer_transform_and_aspect",
            owner=owner,
        ))
    return findings


def check_cross_channel_bleed(
    channel_cfg: dict[str, Any],
    texts_and_paths: list[tuple[str, str]],
    version: str,
) -> list[dict[str, Any]]:
    """Hard-BLOCK forbidden foreign-channel tokens (assets, logos, fonts, presets, palette hex)."""
    ch_name = str(channel_cfg.get("channel") or "unknown")
    tokens = [str(t).strip().lower() for t in (channel_cfg.get("forbidden_cross_channel_tokens") or []) if str(t).strip()]
    findings: list[dict[str, Any]] = []
    for source_label, text in texts_and_paths:
        low = str(text or "").lower()
        for tok in tokens:
            if tok in low:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="CROSS_CHANNEL_BLEED",
                    version=version,
                    scope="channel",
                    shot_or_layer=source_label,
                    time_range=None,
                    expected=f"no foreign-channel token for {ch_name}",
                    actual=f"found forbidden token {tok!r} in {source_label}",
                    method="token_scan",
                    owner="cmo",
                    fix_action=f"Remove/replace foreign asset or preset {tok!r} with {ch_name}-approved asset.",
                    recheck=f"re-scan {source_label} for cross-channel tokens",
                ))
    if not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="CROSS_CHANNEL_BLEED",
            version=version,
            scope="channel",
            shot_or_layer=ch_name,
            time_range=None,
            expected=f"0 foreign tokens for {ch_name}",
            actual="clean",
            method="token_scan",
            owner="cmo",
        ))
    return findings


def check_subtitle_gaps(
    cues: list[dict[str, Any]],
    spoken_duration_s: float,
    version: str,
    *,
    max_gap_s: float = 5.0,
    severity: str = "BLOCK",
) -> list[dict[str, Any]]:
    """Flag continuous spoken segments longer than max_gap_s with zero active subtitle cues."""
    if spoken_duration_s <= 0:
        return [make_finding(
            result="N/A",
            rule_id="SUBTITLE_GAP_BLACKOUT",
            version=version,
            scope="core",
            shot_or_layer="subtitles",
            time_range=None,
            expected="spoken_duration_s > 0",
            actual="0.0s",
            method="cue_coverage",
            owner="cmo",
        )]
    spans: list[tuple[float, float]] = []
    for c in cues:
        s = float(c.get("start_s", c.get("start", 0.0)))
        e = float(c.get("end_s", c.get("end", s)))
        if e > s:
            spans.append((max(0.0, s), min(spoken_duration_s, e)))
    spans.sort()
    merged: list[list[float]] = []
    for s, e in spans:
        if not merged or s > merged[-1][1]:
            merged.append([s, e])
        else:
            merged[-1][1] = max(merged[-1][1], e)

    gaps: list[tuple[float, float]] = []
    cursor = 0.0
    for s, e in merged:
        if s - cursor > max_gap_s:
            gaps.append((cursor, s))
        cursor = max(cursor, e)
    if spoken_duration_s - cursor > max_gap_s:
        gaps.append((cursor, spoken_duration_s))

    if not gaps:
        return [make_finding(
            result="PASS",
            rule_id="SUBTITLE_GAP_BLACKOUT",
            version=version,
            scope="core",
            shot_or_layer="subtitles",
            time_range=[0.0, round(spoken_duration_s, 3)],
            expected=f"no gap > {max_gap_s:.1f}s",
            actual=f"{len(merged)} active cue spans cover speech",
            method="cue_coverage",
            owner="cmo",
        )]
    return [
        make_finding(
            result=severity,
            rule_id="SUBTITLE_GAP_BLACKOUT",
            version=version,
            scope="core",
            shot_or_layer="subtitles",
            time_range=[g0, g1],
            expected=f"subtitle gap <= {max_gap_s:.1f}s",
            actual=f"missing subtitles for {g1 - g0:.2f}s ({g0:.2f}s..{g1:.2f}s)",
            method="cue_coverage",
            owner="cmo",
            fix_action="Restore missing subtitle cues aligned to speech timestamps.",
            recheck=f"re-verify subtitle cues across [{g0:.2f}s, {g1:.2f}s)",
        )
        for g0, g1 in gaps
    ]


def check_duplicate_assets(
    current_assets: list[dict[str, Any]],
    version: str,
    *,
    cross_episode_hashes: dict[str, str] | None = None,
    max_hamming: int = 3,
) -> list[dict[str, Any]]:
    """Detect duplicate chart / recycled B-roll hashes within an episode or across episodes."""
    findings: list[dict[str, Any]] = []
    seen_local: dict[str, str] = {}
    for asset in current_assets:
        aid = str(asset.get("id") or "asset")
        h = str(asset.get("sha256") or asset.get("md5") or "").strip().lower()
        dh = str(asset.get("dhash") or "").strip().lower()
        tr = asset.get("time_range")
        if h:
            if h in seen_local:
                findings.append(make_finding(
                    result="REVIEW",
                    rule_id="DUPLICATE_ASSET_HASH",
                    version=version,
                    scope="core",
                    shot_or_layer=aid,
                    time_range=tr,
                    expected="unique asset per shot",
                    actual=f"exact hash match with {seen_local[h]} ({h[:12]})",
                    method="sha256_or_md5",
                    owner="cmo",
                    fix_action="Replace recycled clip/chart or document intentional reuse.",
                ))
            else:
                seen_local[h] = aid
            if cross_episode_hashes and h in cross_episode_hashes:
                findings.append(make_finding(
                    result="REVIEW",
                    rule_id="DUPLICATE_ASSET_HASH",
                    version=version,
                    scope="core",
                    shot_or_layer=aid,
                    time_range=tr,
                    expected="no unlabelled cross-episode recycle",
                    actual=f"matches prior episode asset {cross_episode_hashes[h]} ({h[:12]})",
                    method="cross_episode_hash",
                    owner="cmo",
                    fix_action="Confirm asset is freshly generated or explicitly approved for reuse.",
                ))
        if dh and cross_episode_hashes:
            for ref_h, ref_label in cross_episode_hashes.items():
                if len(ref_h) == 16 and len(dh) == 16:
                    try:
                        dist = bin(int(dh, 16) ^ int(ref_h, 16)).count("1")
                    except ValueError:
                        continue
                    if dist <= max_hamming:
                        findings.append(make_finding(
                            result="REVIEW",
                            rule_id="DUPLICATE_ASSET_HASH",
                            version=version,
                            scope="core",
                            shot_or_layer=aid,
                            time_range=tr,
                            expected=f"dHash distance > {max_hamming}",
                            actual=f"near-duplicate of {ref_label} (hamming={dist})",
                            method="dhash_64",
                            owner="cmo",
                            fix_action="Replace recycled chart/B-roll or mark approved template reuse.",
                        ))
    if not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="DUPLICATE_ASSET_HASH",
            version=version,
            scope="core",
            shot_or_layer="assets",
            time_range=None,
            expected="no unexpected duplicate assets",
            actual=f"checked {len(current_assets)} asset(s)",
            method="hash_and_dhash",
            owner="cmo",
        ))
    return findings


def check_audio_tail_clip(
    tail_last_50ms_db: float | None,
    tail_clipped_samples: int,
    duration_s: float,
    version: str,
    *,
    threshold_db: float = -28.0,
    severity: str = "BLOCK",
) -> list[dict[str, Any]]:
    if tail_last_50ms_db is None:
        return [make_finding(
            result="UNKNOWN",
            rule_id="AUDIO_TAIL_CLIP",
            version=version,
            scope="core",
            shot_or_layer="audio_tail",
            time_range=None,
            expected="measurable last-50ms RMS",
            actual="missing audio tail samples",
            method="tail_rms_db",
            owner="cmo",
        )]
    if tail_last_50ms_db > threshold_db or tail_clipped_samples > 0:
        return [make_finding(
            result=severity,
            rule_id="AUDIO_TAIL_CLIP",
            version=version,
            scope="core",
            shot_or_layer="audio_tail",
            time_range=[max(0.0, duration_s - 0.5), duration_s],
            expected=f"last 50ms RMS <= {threshold_db:.1f} dB and 0 clipped samples",
            actual=f"last_50ms_rms={tail_last_50ms_db:.2f} dB, clipped={tail_clipped_samples}",
            method="tail_rms_db",
            owner="cmo",
            fix_action="Add 120-250ms tail padding + smooth fade-out so ending syllable/CTA is not clipped.",
            recheck="re-measure last 50ms RMS",
        )]
    return [make_finding(
        result="PASS",
        rule_id="AUDIO_TAIL_CLIP",
        version=version,
        scope="core",
        shot_or_layer="audio_tail",
        time_range=[max(0.0, duration_s - 0.5), duration_s],
        expected=f"last 50ms RMS <= {threshold_db:.1f} dB",
        actual=f"last_50ms_rms={tail_last_50ms_db:.2f} dB, clipped=0",
        method="tail_rms_db",
        owner="cmo",
    )]


def check_freezes_with_exemptions(
    freezes: list[dict[str, float]],
    intentional_freezes: list[dict[str, Any]],
    version: str,
    *,
    min_duration_s: float = 1.5,
) -> list[dict[str, Any]]:
    """Honor declared intentional_freeze [start_s, end_s) exemptions; BLOCK unintentional ones."""
    unintended: list[dict[str, float]] = []
    exempted: list[dict[str, float]] = []
    for fz in freezes:
        fs, fe = float(fz["start_s"]), float(fz["end_s"])
        is_exempt = any(
            float(ex.get("start_s", -1)) <= fs + 0.15 and float(ex.get("end_s", -1)) >= fe - 0.15
            for ex in (intentional_freezes or [])
        )
        if is_exempt:
            exempted.append(fz)
        else:
            unintended.append(fz)
    findings: list[dict[str, Any]] = []
    for fz in unintended:
        findings.append(make_finding(
            result="BLOCK",
            rule_id="FREEZE_FULLCLIP",
            version=version,
            scope="core",
            shot_or_layer="video_stream",
            time_range=[fz["start_s"], fz["end_s"]],
            expected=f"no unintended freeze >= {min_duration_s:.1f}s",
            actual=f"frozen {fz['duration_s']:.2f}s ({fz['start_s']:.2f}s..{fz['end_s']:.2f}s)",
            method="ffmpeg_freezedetect",
            owner="cto",
            fix_action="Add motion/cutaway or declare intentional_freeze window with reason in sidecar.",
            recheck="re-run freezedetect",
        ))
    for fz in exempted:
        findings.append(make_finding(
            result="N/A",
            rule_id="FREEZE_FULLCLIP",
            version=version,
            scope="episode",
            shot_or_layer="intentional_freeze",
            time_range=[fz["start_s"], fz["end_s"]],
            expected="declared intentional_freeze",
            actual=f"exempted freeze {fz['duration_s']:.2f}s",
            method="sidecar_exemption",
            owner="cmo",
        ))
    if not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="FREEZE_FULLCLIP",
            version=version,
            scope="core",
            shot_or_layer="video_stream",
            time_range=None,
            expected=f"no freeze >= {min_duration_s:.1f}s",
            actual="0 freezes",
            method="ffmpeg_freezedetect",
            owner="cto",
        ))
    return findings


def measure_text_ink_width(text: str, font_path: Path | None, size_px: int) -> int | None:
    """Dynamically measure rasterized Pillow ink width (returns None if font file missing)."""
    if font_path is None or not Path(font_path).is_file():
        return None
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(str(font_path), int(size_px))
    im = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    bb = d.textbbox((0, 0), text, font=font)
    return int(bb[2] - bb[0])


_THAI_COMBINING_RE = re.compile(r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]")
_REAL_FOOTAGE_TAGS = frozenset({
    "real_footage", "screen_record", "screen_recording", "mt5", "tradingview",
    "live_chart", "real_chart", "real_web", "news_clip", "real_photo", "capture_pack",
})


def visible_base_char_count(text: str) -> int:
    """Count visible horizontal base characters (stripping above/below Thai combining vowels & tone marks)."""
    return len(_THAI_COMBINING_RE.sub("", (text or "").strip()))


def _resolve_pill_font_path(channel_cfg: dict[str, Any], repo_root: Path | None = None) -> Path | None:
    root = Path(repo_root or ROOT)
    rels = ((channel_cfg.get("fonts") or {}).get("pill_font_rel_paths") or []) + [
        "assets/fonts/Kanit-Bold.ttf",
        "assets/fonts/mypasakon/Kanit-Bold.ttf",
        "/usr/share/fonts/truetype/kanit/Kanit-Bold.ttf",
        "/opt/MoonieXHQ/Work/mpk-ebook-30dec/fonts/Kanit-Bold.ttf",
    ]
    for rel in rels:
        cand = Path(rel) if Path(rel).is_absolute() else root / str(rel)
        if cand.is_file():
            return cand
    return None


def estimate_or_measure_text_width_px(
    text: str,
    size_px: int,
    *,
    font_path: Path | None = None,
    fallback_ratio: float = 0.62,
) -> tuple[int, str]:
    """Return (ink_width_px, method='pillow_truetype'|'base_char_estimate')."""
    measured = measure_text_ink_width(text, font_path, size_px)
    if measured is not None:
        return measured, "pillow_truetype"
    base_n = visible_base_char_count(text)
    return int(math.ceil(base_n * float(size_px) * float(fallback_ratio))), "base_char_estimate"


def auto_fit_pill_box(
    text: str,
    *,
    font_size_px: int = 34,
    min_w_px: int = 148,
    max_w_px: int = 340,
    pad_x_px: int = 22,
    min_font_size_px: int = 22,
    font_path: Path | None = None,
    fallback_ratio: float = 0.62,
) -> dict[str, Any]:
    """Deterministic pre-render helper (CEO Q-20261230-0328-0c03):
    1) Counts base characters + measures true ink width BEFORE placing text in a badge/pill.
    2) Auto-expands container width up to max_w_px first; if still wider, auto-steps font_size_px down.
    """
    cur_size = int(font_size_px)
    ink_w, method = estimate_or_measure_text_width_px(
        text, cur_size, font_path=font_path, fallback_ratio=fallback_ratio,
    )
    needed_w = ink_w + 2 * int(pad_x_px)
    while needed_w > int(max_w_px) and cur_size > int(min_font_size_px):
        cur_size -= 1
        ink_w, method = estimate_or_measure_text_width_px(
            text, cur_size, font_path=font_path, fallback_ratio=fallback_ratio,
        )
        needed_w = ink_w + 2 * int(pad_x_px)
    box_w = max(int(min_w_px), min(int(max_w_px), needed_w))
    return {
        "text": text,
        "base_chars": visible_base_char_count(text),
        "font_size_px": cur_size,
        "ink_w_px": ink_w,
        "pad_x_px": int(pad_x_px),
        "box_w_px": box_w,
        "fits": (ink_w + 2 * int(pad_x_px)) <= box_w,
        "method": method,
    }


def check_text_box_overflow_gate(
    *,
    spec: dict[str, Any] | None,
    timeline: dict[str, Any] | None,
    channel_cfg: dict[str, Any],
    rule_meta: dict[str, Any],
    version: str,
    repo_root: Path | None = None,
) -> list[dict[str, Any]]:
    """CEO Q-20261230-0328-0c03 Gate 2: BLOCK any bounded pill/badge/box whose text exceeds max_base_chars or box_w."""
    min_pad_x = int(rule_meta.get("min_pad_x_px", 18))
    default_sz = int(rule_meta.get("default_font_size_px", 34))
    fb_ratio = float(rule_meta.get("fallback_px_per_base_char_ratio", 0.62))
    font_p = _resolve_pill_font_path(channel_cfg, repo_root=repo_root)

    candidates: list[dict[str, Any]] = []
    for src in (spec, timeline):
        if not isinstance(src, dict):
            continue
        for key in ("text_boxes", "drawn_boxes", "pills", "overlays", "layers"):
            seq = src.get(key)
            if isinstance(seq, list):
                for idx, item in enumerate(seq):
                    if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                        if any(k in item for k in ("w", "box_w", "width", "max_base_chars")):
                            row = dict(item)
                            row.setdefault("_src", f"{key}[{idx}]")
                            candidates.append(row)

    findings: list[dict[str, Any]] = []
    for row in candidates:
        txt = row["text"].strip()
        label = str(row.get("id") or row.get("_src") or "pill_box")
        tr = _span(row)
        tr_list = [tr[0], tr[1]] if tr is not None else row.get("time_range")
        base_n = visible_base_char_count(txt)
        max_chars = row.get("max_base_chars")
        if max_chars is not None and base_n > int(max_chars):
            findings.append(make_finding(
                result="BLOCK",
                rule_id="TEXT_BOX_OVERFLOW_GATE",
                version=version,
                scope="core",
                shot_or_layer=label,
                time_range=tr_list,
                expected=f"visible base chars <= {int(max_chars)} before placing in box",
                actual=f"{txt!r} has {base_n} base chars (> {int(max_chars)})",
                method="pre_box_base_char_count",
                owner="cmo",
                fix_action="Shorten pill label or use auto_fit_pill_box() to expand box width.",
            ))
        raw_w = row.get("w", row.get("box_w", row.get("width")))
        if raw_w is not None:
            box_w = float(raw_w)
            sz = int(row.get("font_size_px") or row.get("size_px") or default_sz)
            pad_x = int(row.get("pad_x_px", min_pad_x))
            ink_w, m_used = estimate_or_measure_text_width_px(
                txt, sz, font_path=font_p, fallback_ratio=fb_ratio,
            )
            req_w = ink_w + 2 * pad_x
            if req_w > box_w:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="TEXT_BOX_OVERFLOW_GATE",
                    version=version,
                    scope="core",
                    shot_or_layer=label,
                    time_range=tr_list,
                    expected=f"ink_w + 2*{pad_x}px <= box_w ({box_w:.0f}px)",
                    actual=f"{txt!r} ({base_n} base chars @ {sz}px) needs {req_w}px (ink={ink_w}px) > box_w={box_w:.0f}px",
                    method=m_used,
                    owner="cmo",
                    fix_action=f"Expand {label} width to >= {req_w}px via auto_fit_pill_box() or shorten text.",
                ))

    if candidates and not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="TEXT_BOX_OVERFLOW_GATE",
            version=version,
            scope="core",
            shot_or_layer="text_boxes",
            time_range=None,
            expected="all bounded pills/boxes fit text ink width + horizontal padding",
            actual=f"checked {len(candidates)} bounded text box(es)",
            method="text_box_overflow_gate",
            owner="cmo",
        ))
    return findings


def _is_real_footage_item(item: dict[str, Any]) -> bool:
    if item.get("is_real_footage") is True:
        return True
    for k in ("kind", "type", "asset_type", "role", "source_kind", "chosen_type", "lane"):
        v = str(item.get(k) or "").strip().lower()
        if v in _REAL_FOOTAGE_TAGS:
            return True
    return False


def scan_video_non_fullbleed_bars(
    video_path: Path,
    *,
    sample_fps: float = 2.0,
    edge_strip_px: int = 54,
    top_strip_px: int = 180,
    bottom_strip_px: int = 180,
    max_flat_bar_std: float = 8.5,
    max_flat_bar_luma: float = 38.0,
    min_center_activity_std: float = 35.0,
    min_flagged_span_s: float = 1.0,
) -> list[dict[str, Any]]:
    """Deterministic MP4 pixel-border scanner (CEO Q-20261230-0328-0c03):
    Detects pillarboxed or letterboxed non-full-bleed footage spans directly from decoded frames.
    """
    import tempfile
    from PIL import Image, ImageStat

    spans: list[dict[str, Any]] = []
    dt_s = 1.0 / float(sample_fps)
    with tempfile.TemporaryDirectory(prefix="vqc_fb_") as tmpd:
        out_pat = str(Path(tmpd) / "f_%05d.jpg")
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path),
            "-vf", f"fps={sample_fps}",
            out_pat,
        ]
        subprocess.run(cmd, check=True, timeout=180, stdin=subprocess.DEVNULL)
        frames = sorted(Path(tmpd).glob("f_*.jpg"))
        flagged_samples: list[tuple[float, str]] = []
        for idx, fp in enumerate(frames):
            t_s = idx * dt_s
            with Image.open(fp) as im:
                gray = im.convert("L")
                w, h = gray.size
                ex = min(int(edge_strip_px), max(8, w // 12))
                ty = min(int(top_strip_px), max(12, h // 8))
                by = min(int(bottom_strip_px), max(12, h // 8))
                c_box = (int(w * 0.14), int(h * 0.24), int(w * 0.86), int(h * 0.72))
                c_stat = ImageStat.Stat(gray.crop(c_box))
                c_std = float(c_stat.stddev[0])
                if c_std < float(min_center_activity_std):
                    continue
                l_stat = ImageStat.Stat(gray.crop((0, int(h * 0.16), ex, int(h * 0.75))))
                r_stat = ImageStat.Stat(gray.crop((w - ex, int(h * 0.16), w, int(h * 0.75))))
                t_stat = ImageStat.Stat(gray.crop((int(w * 0.12), 0, int(w * 0.88), ty)))
                b_stat = ImageStat.Stat(gray.crop((int(w * 0.12), h - by - 40, int(w * 0.88), h - 40)))

                pillar = (
                    l_stat.stddev[0] <= max_flat_bar_std
                    and r_stat.stddev[0] <= max_flat_bar_std
                    and l_stat.mean[0] <= max_flat_bar_luma
                    and r_stat.mean[0] <= max_flat_bar_luma
                )
                letter_top = (
                    t_stat.stddev[0] <= (max_flat_bar_std * 0.75)
                    and t_stat.mean[0] <= max_flat_bar_luma
                    and c_std >= (min_center_activity_std * 1.35)
                )
                letter_both = (
                    t_stat.stddev[0] <= max_flat_bar_std
                    and b_stat.stddev[0] <= max_flat_bar_std
                    and t_stat.mean[0] <= max_flat_bar_luma
                    and b_stat.mean[0] <= max_flat_bar_luma
                )
                if pillar or letter_both or letter_top:
                    reasons = []
                    if pillar:
                        reasons.append(f"pillarbox(L_std={l_stat.stddev[0]:.1f},R_std={r_stat.stddev[0]:.1f})")
                    if letter_both or letter_top:
                        reasons.append(f"letterbox(T_std={t_stat.stddev[0]:.1f},B_std={b_stat.stddev[0]:.1f})")
                    flagged_samples.append((t_s, "+".join(reasons)))

        cur_start: float | None = None
        cur_end: float | None = None
        cur_reason = ""
        for t_s, reason in flagged_samples:
            if cur_start is None:
                cur_start, cur_end, cur_reason = t_s, t_s + dt_s, reason
            elif t_s <= (cur_end or 0.0) + dt_s * 0.55:
                cur_end = t_s + dt_s
            else:
                if (cur_end - cur_start) >= float(min_flagged_span_s):
                    spans.append({"start_s": round(cur_start, 2), "end_s": round(cur_end, 2), "reason": cur_reason})
                cur_start, cur_end, cur_reason = t_s, t_s + dt_s, reason
        if cur_start is not None and cur_end is not None and (cur_end - cur_start) >= float(min_flagged_span_s):
            spans.append({"start_s": round(cur_start, 2), "end_s": round(cur_end, 2), "reason": cur_reason})
    return spans


def check_real_footage_fullbleed_gate(
    *,
    spec: dict[str, Any] | None,
    timeline: dict[str, Any] | None,
    format_cfg: dict[str, Any],
    rule_meta: dict[str, Any],
    version: str,
    video_path: Path | None = None,
    scan_video: bool = False,
) -> list[dict[str, Any]]:
    """CEO Q-20261230-0328-0c03 Gate 1: BLOCK any real-footage beat that is not 100% full-bleed."""
    cw = float(format_cfg.get("width", 1080))
    ch = float(format_cfg.get("height", 1920))
    findings: list[dict[str, Any]] = []
    checked_manifest = 0

    for src in (spec, timeline):
        if not isinstance(src, dict):
            continue
        for sk in ("shots", "segments", "scenes", "layers"):
            seq = src.get(sk)
            if not isinstance(seq, list):
                continue
            for idx, item in enumerate(seq):
                if not isinstance(item, dict) or not _is_real_footage_item(item):
                    continue
                checked_manifest += 1
                label, tr = _shot_label_and_range(item, idx)
                if item.get("desktop_smart_zoom_establish") is True and item.get("ambient_backdrop_fullbleed") is True:
                    continue
                fit_mode = str(item.get("fit") or "").strip().lower()
                box = item.get("box") or item.get("rect")
                if fit_mode == "contain" or item.get("full_bleed") is False:
                    findings.append(make_finding(
                        result="BLOCK",
                        rule_id="REAL_FOOTAGE_FULLBLEED_GATE",
                        version=version,
                        scope="channel",
                        shot_or_layer=label,
                        time_range=tr,
                        expected=f"100% full-bleed cover [0, 0, {int(cw)}, {int(ch)}] (zero black bars)",
                        actual=f"fit={fit_mode or 'unset'!r}, full_bleed={item.get('full_bleed')!r}",
                        method="manifest_fullbleed_gate",
                        owner="cmo",
                        fix_action="Render real footage edge-to-edge with fit='cover' (or blurred ambient backdrop for 16:9 desktop establish).",
                    ))
                    continue
                if isinstance(box, (list, tuple)) and len(box) == 4:
                    bx, by, bw, bh = (float(v) for v in box)
                    if abs(bx) > 2.0 or abs(by) > 2.0 or bw < (cw - 4.0) or bh < (ch - 4.0):
                        findings.append(make_finding(
                            result="BLOCK",
                            rule_id="REAL_FOOTAGE_FULLBLEED_GATE",
                            version=version,
                            scope="channel",
                            shot_or_layer=label,
                            time_range=tr,
                            expected=f"full-bleed box [0, 0, {int(cw)}, {int(ch)}]",
                            actual=f"non-full-bleed box={[round(bx,1), round(by,1), round(bw,1), round(bh,1)]}",
                            method="manifest_fullbleed_gate",
                            owner="cmo",
                            fix_action=f"Scale/crop real footage to full {int(cw)}x{int(ch)} canvas with zero pillarbox/letterbox margins.",
                        ))

    if scan_video and video_path is not None and Path(video_path).is_file():
        bar_spans = scan_video_non_fullbleed_bars(
            Path(video_path),
            sample_fps=float(rule_meta.get("sample_fps", 2.0)),
            edge_strip_px=int(rule_meta.get("edge_strip_px", 54)),
            top_strip_px=int(rule_meta.get("top_strip_px", 180)),
            bottom_strip_px=int(rule_meta.get("bottom_strip_px", 180)),
            max_flat_bar_std=float(rule_meta.get("max_flat_bar_std", 8.5)),
            max_flat_bar_luma=float(rule_meta.get("max_flat_bar_luma", 38.0)),
            min_center_activity_std=float(rule_meta.get("min_center_activity_std", 35.0)),
            min_flagged_span_s=float(rule_meta.get("min_flagged_span_s", 1.0)),
        )
        for spn in bar_spans:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="REAL_FOOTAGE_FULLBLEED_GATE",
                version=version,
                scope="channel",
                shot_or_layer="video_frame_borders",
                time_range=[spn["start_s"], spn["end_s"]],
                expected="0 black pillarbox/letterbox bars on rendered footage",
                actual=f"non-full-bleed border bars at {spn['start_s']:.1f}s..{spn['end_s']:.1f}s ({spn['reason']})",
                method="mp4_border_bar_scan",
                owner="cmo",
                fix_action="Replace contain+pad black bars with full-bleed cover scaling (1080x1920 edge-to-edge).",
            ))

    if (checked_manifest > 0 or scan_video) and not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="REAL_FOOTAGE_FULLBLEED_GATE",
            version=version,
            scope="channel",
            shot_or_layer="real_footage",
            time_range=None,
            expected="100% full-bleed real footage (0 black border bars)",
            actual=f"manifest_real_shots={checked_manifest}, video_scan={bool(scan_video)}",
            method="real_footage_fullbleed_gate",
            owner="cmo",
        ))
    return findings


def check_presenter_wardrobe_rotation_gate(
    *,
    spec: dict[str, Any] | None,
    timeline: dict[str, Any] | None,
    channel_cfg: dict[str, Any],
    rule_meta: dict[str, Any],
    version: str,
) -> list[dict[str, Any]]:
    """CEO Q-20261230-0328-0c03 Gate 3: Enforce 4-preset raw 4K master MD5 provenance & consecutive-episode rotation."""
    w_cfg = channel_cfg.get("wardrobe_presets") or {}
    approved_md5s: dict[str, str] = {str(k): str(v).lower() for k, v in (w_cfg.get("approved_raw_4k_md5") or {}).items()}
    if not approved_md5s:
        return []

    pres: dict[str, Any] | None = None
    presenter_shots_present = False
    for src in (spec, timeline):
        if not isinstance(src, dict):
            continue
        if isinstance(src.get("presenter"), dict):
            pres = dict(src["presenter"])
        for sk in ("shots", "segments", "scenes", "layers"):
            for it in (src.get(sk) or []):
                if isinstance(it, dict) and (
                    it.get("is_presenter") is True
                    or str(it.get("kind") or it.get("type") or "").lower() in ("presenter", "lipsync", "aroll", "a_roll")
                ):
                    presenter_shots_present = True

    if pres is None and not presenter_shots_present:
        return []

    findings: list[dict[str, Any]] = []
    if pres is None:
        return [make_finding(
            result="BLOCK",
            rule_id="PRESENTER_WARDROBE_ROTATION_GATE",
            version=version,
            scope="channel",
            shot_or_layer="presenter",
            time_range=None,
            expected="presenter.{preset_id, raw_master_md5, previous_episode_preset_id} declared",
            actual="presenter/lipsync shot present without presenter manifest block",
            method="wardrobe_manifest_gate",
            owner="cmo",
            fix_action="Declare presenter preset_id (01..04) and raw_master_md5 from masters.json.",
        )]

    if pres.get("client_wardrobe_override") is True:
        return [make_finding(
            result="PASS",
            rule_id="PRESENTER_WARDROBE_ROTATION_GATE",
            version=version,
            scope="channel",
            shot_or_layer="presenter",
            time_range=None,
            expected="approved client wardrobe override",
            actual="client_wardrobe_override=True",
            method="wardrobe_manifest_gate",
            owner="cmo",
        )]

    pid = str(pres.get("preset_id") or "").strip().zfill(2) if pres.get("preset_id") is not None else ""
    raw_md5 = str(pres.get("raw_master_md5") or pres.get("md5") or "").strip().lower()
    prev_pid = str(pres.get("previous_episode_preset_id") or "").strip().zfill(2) if pres.get("previous_episode_preset_id") else ""

    if pid not in approved_md5s:
        findings.append(make_finding(
            result="BLOCK",
            rule_id="PRESENTER_WARDROBE_ROTATION_GATE",
            version=version,
            scope="channel",
            shot_or_layer="presenter.preset_id",
            time_range=None,
            expected=f"preset_id in {sorted(approved_md5s)}",
            actual=f"preset_id={pid!r}",
            method="wardrobe_manifest_gate",
            owner="cmo",
            fix_action="Pick one of the 4 approved 4K presenter presets (01, 02, 03, 04) from masters.json.",
        ))
    elif bool(rule_meta.get("require_raw_master_md5", True)):
        exp_md5 = approved_md5s[pid]
        if pres.get("from_raw_master") is False or raw_md5 != exp_md5:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="PRESENTER_WARDROBE_ROTATION_GATE",
                version=version,
                scope="channel",
                shot_or_layer="presenter.raw_master_md5",
                time_range=None,
                expected=f"clean silent 4K raw master MD5 {exp_md5} for preset {pid} (no lipsync-on-lipsync)",
                actual=f"raw_master_md5={raw_md5!r}, from_raw_master={pres.get('from_raw_master')!r}",
                method="raw_master_md5_gate",
                owner="cmo",
                fix_action="Pull the original silent 4K master from Drive (masters.json) for fal_lipsync; never re-lipsync an old episode clip.",
            ))

    if bool(rule_meta.get("forbid_consecutive_same_preset", True)) and pid and prev_pid and pid == prev_pid:
        findings.append(make_finding(
            result="BLOCK",
            rule_id="PRESENTER_WARDROBE_ROTATION_GATE",
            version=version,
            scope="channel",
            shot_or_layer="presenter.rotation",
            time_range=None,
            expected=f"rotated preset != previous_episode_preset_id ({prev_pid})",
            actual=f"consecutive repeat of preset {pid}",
            method="wardrobe_rotation_gate",
            owner="cmo",
            fix_action=f"Rotate to another approved 4K preset in {sorted(k for k in approved_md5s if k != prev_pid)}.",
        ))

    if not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="PRESENTER_WARDROBE_ROTATION_GATE",
            version=version,
            scope="channel",
            shot_or_layer="presenter",
            time_range=None,
            expected="verified raw 4K master MD5 + rotated wardrobe preset",
            actual=f"preset_id={pid}, prev={prev_pid or 'none'}, md5_ok=True",
            method="wardrobe_manifest_gate",
            owner="cmo",
        ))
    return findings


def _extract_pcm_16k_mono(media_path: Path, start_s: float = 0.0, duration_s: float = 5.5) -> list[float]:
    """Decode a slice of audio to normalized 16kHz mono floats (stdlib wave + ffmpeg, stdin=DEVNULL)."""
    import struct
    import tempfile
    import wave

    with tempfile.TemporaryDirectory(prefix="vqc_pcm_") as tmpd:
        wav_p = Path(tmpd) / "slice.wav"
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, float(start_s)):.3f}",
            "-t", f"{max(0.2, float(duration_s)):.3f}",
            "-i", str(media_path),
            "-ac", "1", "-ar", "16000", "-sample_fmt", "s16",
            str(wav_p),
        ]
        subprocess.run(cmd, check=True, timeout=60, stdin=subprocess.DEVNULL)
        with wave.open(str(wav_p), "rb") as w:
            raw = w.readframes(w.getnframes())
    n = len(raw) // 2
    if n <= 0:
        return []
    vals = struct.unpack(f"<{n}h", raw)
    peak = max(1, max(abs(v) for v in vals))
    return [v / peak for v in vals]


def _extract_face_patch_gray(media_path: Path, ts_s: float, crop_frac: tuple[float, float, float, float] = (0.26, 0.28, 0.74, 0.62)) -> list[float]:
    """Extract a single decoded frame at exact timestamp ts_s and return normalized grayscale face patch vector."""
    import tempfile
    from PIL import Image

    with tempfile.TemporaryDirectory(prefix="vqc_fp_") as tmpd:
        jpg_p = Path(tmpd) / "frame.jpg"
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, float(ts_s)):.3f}",
            "-i", str(media_path),
            "-frames:v", "1", "-q:v", "2",
            str(jpg_p),
        ]
        subprocess.run(cmd, check=True, timeout=60, stdin=subprocess.DEVNULL)
        if not jpg_p.is_file():
            return []
        with Image.open(jpg_p) as im:
            g = im.convert("L")
            w, h = g.size
            x0, y0, x1, y1 = crop_frac
            patch = g.crop((int(w * x0), int(h * y0), int(w * x1), int(h * y1))).resize((64, 64), Image.BILINEAR)
            pixels = list(patch.getdata())
    if not pixels:
        return []
    mean = sum(pixels) / len(pixels)
    centered = [p - mean for p in pixels]
    norm = math.sqrt(sum(c * c for c in centered)) or 1.0
    return [c / norm for c in centered]


def _dot_corr(a: list[float], b: list[float]) -> float:
    n = min(len(a), len(b))
    if n <= 0:
        return 0.0
    return float(sum(a[i] * b[i] for i in range(n)))


def verify_lipsync_temporal_sync(
    raw_lipsync_path: Path,
    final_video_path: Path,
    *,
    slot_start_s: float = 0.0,
    slot_end_s: float | None = None,
    max_audio_lag_ms: float = 45.0,
    min_audio_corr: float = 0.70,
    min_face_corr: float = 0.65,
) -> dict[str, Any]:
    """Deterministic raw-vs-final lipsync temporal sync verifier (CEO Q-20261230-0905-da51).

    Catches 24fps->30fps 1:1 speed-up (+1.25x), modulo frame wrap-around, and audio-vs-video
    phase drift by verifying BOTH audio cross-correlation and multi-timestamp face-patch alignment.
    """
    raw_p = Path(raw_lipsync_path)
    fin_p = Path(final_video_path)
    raw_info = vcc.ffprobe_media(raw_p)
    fin_info = vcc.ffprobe_media(fin_p)
    raw_dur = float(raw_info.get("duration_s") or 0.0)
    eff_end = float(slot_end_s) if slot_end_s is not None else (float(slot_start_s) + raw_dur)
    slot_dur = max(0.0, eff_end - float(slot_start_s))
    check_dur = min(raw_dur, slot_dur) if (raw_dur > 0 and slot_dur > 0) else max(raw_dur, slot_dur)

    # 1) Fast 2-stage audio cross-correlation: coarse 500Hz (+-350ms) then fine 2000Hz (+-15ms) -> <1s runtime
    pcm_raw = _extract_pcm_16k_mono(raw_p, 0.0, min(check_dur, 4.5))
    pcm_fin = _extract_pcm_16k_mono(fin_p, float(slot_start_s), min(check_dur, 4.5))
    audio_lag_ms = 0.0
    audio_corr = 0.0
    n_coarse = min(len(pcm_raw) // 32, len(pcm_fin) // 32)
    if n_coarse >= 60:
        ac = pcm_raw[::32][:n_coarse]
        bc = pcm_fin[::32][:n_coarse]
        mac = sum(ac) / n_coarse
        mbc = sum(bc) / n_coarse
        a0c = [x - mac for x in ac]
        b0c = [x - mbc for x in bc]
        nac = math.sqrt(sum(x * x for x in a0c)) or 1.0
        nbc = math.sqrt(sum(x * x for x in b0c)) or 1.0
        max_c = min(175, n_coarse // 4)  # +-350ms @ 500Hz
        best_c = 0
        best_val = -2.0
        for lag in range(-max_c, max_c + 1):
            if lag >= 0:
                s = sum(a0c[i] * b0c[i + lag] for i in range(n_coarse - lag))
            else:
                s = sum(a0c[i - lag] * b0c[i] for i in range(n_coarse + lag))
            val = s / (nac * nbc)
            if val > best_val:
                best_val = val
                best_c = lag
        # Fine stage @ 2000Hz around best_c (+-15ms = +-30 samples)
        af = pcm_raw[::8]
        bf = pcm_fin[::8]
        nf = min(len(af), len(bf))
        af = af[:nf]
        bf = bf[:nf]
        maf = sum(af) / nf
        mbf = sum(bf) / nf
        a0f = [x - maf for x in af]
        b0f = [x - mbf for x in bf]
        naf = math.sqrt(sum(x * x for x in a0f)) or 1.0
        nbf = math.sqrt(sum(x * x for x in b0f)) or 1.0
        center_f = best_c * 4
        lo = max(-(nf // 4), center_f - 30)
        hi = min(nf // 4, center_f + 30)
        best_f = center_f
        best_fval = -2.0
        for lag in range(lo, hi + 1, 2):
            if lag >= 0:
                s = sum(a0f[i] * b0f[i + lag] for i in range(nf - lag))
            else:
                s = sum(a0f[i - lag] * b0f[i] for i in range(nf + lag))
            val = s / (naf * nbf)
            if val > best_fval:
                best_fval = val
                best_f = lag
        audio_lag_ms = (best_f / 2000.0) * 1000.0
        audio_corr = best_fval

    # 2) Visual face-patch temporal match at 5 timestamps vs 1.25x-sped/wrapped wrong timestamps
    sample_ts = [t for t in (0.35, 1.25, 2.33, 3.50, 4.90) if t < max(0.5, check_dur - 0.15)]
    if not sample_ts and check_dur > 0.3:
        sample_ts = [round(check_dur * 0.5, 2)]
    same_corrs: list[float] = []
    drift_corrs: list[float] = []
    per_ts: list[dict[str, float]] = []
    for t in sample_ts:
        fp_fin = _extract_face_patch_gray(fin_p, float(slot_start_s) + t)
        fp_raw_same = _extract_face_patch_gray(raw_p, t)
        t_wrong = ((t * 1.25) % max(0.5, raw_dur)) if raw_dur > 0.6 else max(0.0, t - 0.4)
        if abs(t_wrong - t) < 0.25 and raw_dur > 1.0:
            t_wrong = (t + 0.65) % max(0.5, raw_dur - 0.1)
        fp_raw_wrong = _extract_face_patch_gray(raw_p, t_wrong)
        c_same = _dot_corr(fp_fin, fp_raw_same)
        c_wrong = _dot_corr(fp_fin, fp_raw_wrong)
        same_corrs.append(c_same)
        drift_corrs.append(c_wrong)
        per_ts.append({"t_s": round(t, 2), "same_t_corr": round(c_same, 4), "shifted_corr": round(c_wrong, 4)})

    mean_same = sum(same_corrs) / len(same_corrs) if same_corrs else 0.0
    mean_wrong = sum(drift_corrs) / len(drift_corrs) if drift_corrs else 0.0
    audio_ok = (abs(audio_lag_ms) <= float(max_audio_lag_ms)) and (audio_corr >= float(min_audio_corr))
    face_ok = (mean_same >= float(min_face_corr)) and (mean_same >= mean_wrong + 0.03)
    return {
        "ok": bool(audio_ok and face_ok),
        "raw_fps": raw_info.get("fps"),
        "final_fps": fin_info.get("fps"),
        "raw_duration_s": round(raw_dur, 3),
        "slot_duration_s": round(slot_dur, 3),
        "audio_lag_ms": round(audio_lag_ms, 1),
        "audio_corr": round(audio_corr, 4),
        "mean_face_same_t_corr": round(mean_same, 4),
        "mean_face_shifted_corr": round(mean_wrong, 4),
        "samples": per_ts,
    }


def check_lipsync_temporal_sync_gate(
    *,
    spec: dict[str, Any] | None,
    timeline: dict[str, Any] | None,
    format_cfg: dict[str, Any],
    rule_meta: dict[str, Any],
    version: str,
    video_path: Path | None = None,
    run_media_probes: bool = True,
) -> list[dict[str, Any]]:
    """CEO Q-20261230-0905-da51 Gate: Block 24fps->30fps 1:1 speed-up, modulo wrap-around, and A/V lipsync drift."""
    findings: list[dict[str, Any]] = []
    target_fps = float(
        (timeline.get("fps") if isinstance(timeline, dict) and timeline.get("fps") else None)
        or (spec.get("fps") if isinstance(spec, dict) and spec.get("fps") else None)
        or (format_cfg.get("fps") if isinstance(format_cfg, dict) and format_cfg.get("fps") else 30.0)
    )
    max_fps_diff = float(rule_meta.get("max_fps_diff_without_resample", 0.20))
    max_dur_drift = float(rule_meta.get("max_duration_drift_s", 0.20))
    max_audio_lag_ms = float(rule_meta.get("max_audio_lag_ms", 45.0))
    min_audio_corr = float(rule_meta.get("min_audio_corr", 0.70))
    min_face_corr = float(rule_meta.get("min_face_corr", 0.65))

    slots: list[tuple[str, dict[str, Any]]] = []
    for src in (spec, timeline):
        if not isinstance(src, dict):
            continue
        for idx, item in enumerate(src.get("lipsync_slots") or []):
            if isinstance(item, dict):
                slots.append((str(item.get("id") or f"lipsync_slot_{idx}"), item))
        pres = src.get("presenter")
        if isinstance(pres, dict) and isinstance(pres.get("hot_swap_slots"), dict):
            for k, v in pres["hot_swap_slots"].items():
                if isinstance(v, dict) and not v.get("used_source"):
                    slots.append((f"presenter.{k}", v))

    if not slots:
        return []

    checked = 0
    for label, slot in slots:
        checked += 1
        start_s = float(slot.get("start_s", 0.0))
        end_s = float(slot.get("end_s", start_s))
        slot_dur = max(0.0, end_s - start_s)
        tr = [start_s, end_s] if end_s > start_s else None

        raw_fps = slot.get("raw_fps")
        resampled = slot.get("resampled_to_timeline_fps")
        if raw_fps is not None:
            rf = float(raw_fps)
            if abs(rf - target_fps) > max_fps_diff and resampled is not True:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="LIPSYNC_TEMPORAL_SYNC_GATE",
                    version=version,
                    scope="channel",
                    shot_or_layer=label,
                    time_range=tr,
                    expected=f"lipsync clip resampled to timeline {target_fps:.1f}fps CFR (ffmpeg -vf fps={int(round(target_fps))})",
                    actual=f"raw_fps={rf}, timeline_fps={target_fps}, resampled_to_timeline_fps={resampled!r}",
                    method="lipsync_fps_resample_gate",
                    owner="cmo",
                    fix_action=f"Run ffmpeg -y -i raw.mp4 -vf fps={int(round(target_fps))} -an -c:v libx264 -crf 14 BEFORE RVM die-cut/compositing; never index 24fps frames 1:1 on a 30fps timeline.",
                ))

        if bool(rule_meta.get("forbid_modulo_wrap", True)) and slot.get("modulo_wrap") is True:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="LIPSYNC_TEMPORAL_SYNC_GATE",
                version=version,
                scope="channel",
                shot_or_layer=label,
                time_range=tr,
                expected="monotonic frame indexing (0 modulo wrap-around)",
                actual="modulo_wrap=True",
                method="lipsync_modulo_wrap_gate",
                owner="cmo",
                fix_action="Remove frame_idx % len(frames) wrap-around; resample source video to timeline FPS first.",
            ))

        src_frames = slot.get("source_frames")
        if src_frames is not None and slot_dur > 0.0 and resampled is not True:
            needed_frames = int(math.floor(slot_dur * target_fps)) - 2
            if int(src_frames) < needed_frames:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="LIPSYNC_TEMPORAL_SYNC_GATE",
                    version=version,
                    scope="channel",
                    shot_or_layer=label,
                    time_range=tr,
                    expected=f">= {needed_frames} frames at {target_fps:.1f}fps for {slot_dur:.2f}s slot",
                    actual=f"source_frames={int(src_frames)} (causes 1.25x speed-up or premature wrap)",
                    method="lipsync_frame_count_gate",
                    owner="cmo",
                    fix_action=f"Resample raw lipsync clip to {int(round(target_fps))}fps CFR before compositing so frame count matches slot duration.",
                ))

        raw_dur = slot.get("raw_duration_s")
        if raw_dur is not None and slot_dur > 0.0 and abs(float(raw_dur) - slot_dur) > max_dur_drift:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="LIPSYNC_TEMPORAL_SYNC_GATE",
                version=version,
                scope="channel",
                shot_or_layer=label,
                time_range=tr,
                expected=f"|raw_duration_s - slot_duration_s| <= {max_dur_drift:.2f}s",
                actual=f"raw_duration_s={float(raw_dur):.3f}s vs slot_duration_s={slot_dur:.3f}s",
                method="lipsync_duration_gate",
                owner="cmo",
                fix_action="Align lipsync audio slice duration strictly to the rendered timeline slot.",
            ))

        raw_path_str = slot.get("raw_lipsync_path") or slot.get("raw_path")
        if run_media_probes and video_path is not None and raw_path_str:
            raw_p = Path(str(raw_path_str))
            if raw_p.is_file() and Path(video_path).is_file():
                res = verify_lipsync_temporal_sync(
                    raw_p,
                    Path(video_path),
                    slot_start_s=start_s,
                    slot_end_s=end_s if end_s > start_s else None,
                    max_audio_lag_ms=max_audio_lag_ms,
                    min_audio_corr=min_audio_corr,
                    min_face_corr=min_face_corr,
                )
                if not res["ok"]:
                    findings.append(make_finding(
                        result="BLOCK",
                        rule_id="LIPSYNC_TEMPORAL_SYNC_GATE",
                        version=version,
                        scope="channel",
                        shot_or_layer=label,
                        time_range=tr,
                        expected=f"|audio_lag|<={max_audio_lag_ms:.0f}ms, audio_corr>={min_audio_corr:.2f}, face_same_t_corr>={min_face_corr:.2f} & > shifted_corr",
                        actual=(
                            f"audio_lag={res['audio_lag_ms']}ms, audio_corr={res['audio_corr']}, "
                            f"face_same_t={res['mean_face_same_t_corr']}, face_shifted={res['mean_face_shifted_corr']}"
                        ),
                        method="lipsync_raw_vs_final_media_gate",
                        owner="cmo",
                        fix_action="Resample raw lipsync clip to 30fps CFR before RVM die-cut/compositing and re-verify raw-vs-final alignment.",
                    ))

    if checked > 0 and not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="LIPSYNC_TEMPORAL_SYNC_GATE",
            version=version,
            scope="channel",
            shot_or_layer="lipsync_slots",
            time_range=None,
            expected="30fps CFR resampled lipsync with zero wrap-around and verified A/V sync",
            actual=f"verified {checked} lipsync slot(s) at {target_fps:.1f}fps",
            method="lipsync_temporal_sync_gate",
            owner="cmo",
        ))
    return findings


def check_ui_callout_centering_gate(
    *,
    spec: dict[str, Any],
    timeline: dict[str, Any],
    rule_meta: dict[str, Any],
    version: str,
) -> list[dict[str, Any]]:
    """CEO O-20261231-1245-df34 (Q-20261231-0535-b44a): block off-center highlight boxes, detached pointers, and interior overlap."""
    try:
        from tools import ui_callout
    except ImportError:
        import ui_callout  # type: ignore[no-redef]

    items: list[tuple[str, dict[str, Any]]] = []
    for src in (spec, timeline):
        if not isinstance(src, dict):
            continue
        for key in ("ui_callouts", "callout_specs", "callout_manifest"):
            raw = src.get(key)
            if isinstance(raw, list):
                for idx, entry in enumerate(raw):
                    if isinstance(entry, dict):
                        items.append((str(entry.get("id") or f"{key}_{idx}"), entry))
            elif isinstance(raw, dict):
                nested = raw.get("callouts") if isinstance(raw.get("callouts"), list) else raw.get("items")
                if isinstance(nested, list):
                    for idx, entry in enumerate(nested):
                        if isinstance(entry, dict):
                            items.append((str(entry.get("id") or f"{key}_{idx}"), entry))
                elif "target_box" in raw:
                    items.append((str(raw.get("id") or key), raw))

    if not items:
        return []

    max_center_offset_px = float(rule_meta.get("max_center_offset_px", 2.5))
    max_center_offset_pct = float(rule_meta.get("max_center_offset_pct", 3.0))
    max_anchor_gap_px = float(rule_meta.get("max_anchor_gap_px", 14.0))
    forbid_interior_overlap = bool(rule_meta.get("forbid_interior_overlap", True))
    check_safe_zone = bool(rule_meta.get("check_safe_zone", True))
    owner = str(rule_meta.get("owner") or "cto")

    findings: list[dict[str, Any]] = []
    checked = 0
    for label, entry in items:
        checked += 1
        img_raw = entry.get("frame_path") or entry.get("image_path")
        img_arg: Path | None = None
        if img_raw:
            cand = Path(str(img_raw))
            if cand.is_file():
                img_arg = cand
        res = ui_callout.verify_callout_spec(
            img_arg,
            entry,
            max_center_offset_px=max_center_offset_px,
            max_center_offset_pct=max_center_offset_pct,
            max_anchor_gap_px=max_anchor_gap_px,
            forbid_interior_overlap=forbid_interior_overlap,
            check_safe_zone=check_safe_zone,
        )
        tr = entry.get("time_range")
        if not (isinstance(tr, (list, tuple)) and len(tr) == 2):
            if entry.get("start_s") is not None and entry.get("end_s") is not None:
                tr = [float(entry["start_s"]), float(entry["end_s"])]
            else:
                tr = None
        if not res["ok"]:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="UI_CALLOUT_CENTERING_GATE",
                version=version,
                scope="core",
                shot_or_layer=label,
                time_range=tr,
                expected=(
                    f"centered target_box (offset<={max_center_offset_px:.1f}px or <={max_center_offset_pct:.1f}%, "
                    f"symmetric pad<=1px), pointer anchor gap<={max_anchor_gap_px:.1f}px, zero interior overlap"
                ),
                actual="; ".join(res["errors"]),
                method="ui_callout_centering_gate",
                owner=owner,
                fix_action=(
                    "Generate highlight boxes and vector pointers with tools/ui_callout.py "
                    "(measure | render | verify) instead of hand-guessed coordinates."
                ),
            ))

    if checked > 0 and not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="UI_CALLOUT_CENTERING_GATE",
            version=version,
            scope="core",
            shot_or_layer="ui_callouts",
            time_range=None,
            expected="centered target_box, clean vector pointer anchors, zero interior overlap",
            actual=f"verified {checked} ui callout(s)",
            method="ui_callout_centering_gate",
            owner=owner,
        ))
    return findings


def _boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0


def check_ink_box_collisions(
    drawn_boxes: list[dict[str, Any]],
    channel_cfg: dict[str, Any],
    version: str,
    *,
    repo_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Expand hud_left using actual signature font ink width (e.g. 336px vs 210px) and detect collisions."""
    root = Path(repo_root or ROOT)
    sig_cfg = ((channel_cfg.get("fonts") or {}).get("signature_font_measure") or {})
    expanded: list[tuple[str, tuple[float, float, float, float], dict[str, Any]]] = []
    measured_hud_w: int | None = None
    if sig_cfg:
        for rel in sig_cfg.get("rel_paths") or []:
            cand = Path(rel) if Path(rel).is_absolute() else root / str(rel)
            if cand.is_file():
                measured_hud_w = measure_text_ink_width(
                    str(sig_cfg.get("text") or "MYPASAKON"),
                    cand,
                    int(sig_cfg.get("size_px") or 36),
                )
                break
        if measured_hud_w is None and sig_cfg.get("measured_prod_ink_w_px"):
            measured_hud_w = int(sig_cfg["measured_prod_ink_w_px"])

    for b in drawn_boxes:
        bid = str(b.get("id") or "box")
        x = float(b.get("x", 0))
        y = float(b.get("y", 0))
        w = float(b.get("w", 0))
        h = float(b.get("h", 0))
        if bid == "hud_left" and measured_hud_w is not None:
            w = max(w, float(b.get("ink_w") or 0), float(measured_hud_w))
        expanded.append((bid, (x, y, x + w, y + h), b))

    findings: list[dict[str, Any]] = []
    for i in range(len(expanded)):
        for j in range(i + 1, len(expanded)):
            id_a, ra, ba = expanded[i]
            id_b, rb, bb = expanded[j]
            if ba.get("time_range") and bb.get("time_range"):
                a0, a1 = ba["time_range"]
                b0, b1 = bb["time_range"]
                if a1 <= b0 or b1 <= a0:
                    continue
            if _boxes_overlap(ra, rb):
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="INK_BOX_COLLISION",
                    version=version,
                    scope="channel",
                    shot_or_layer=f"{id_a}<->{id_b}",
                    time_range=ba.get("time_range") or bb.get("time_range"),
                    expected="0px overlap between rasterized ink boxes",
                    actual=f"{id_a} {tuple(round(v) for v in ra)} collides with {id_b} {tuple(round(v) for v in rb)}",
                    method="rasterized_ink_bbox",
                    owner="cmo",
                    fix_action=f"Move {id_b} outside actual rasterized ink box of {id_a}.",
                    recheck="re-render manifest ink boxes and re-run collision check",
                ))
    if not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="INK_BOX_COLLISION",
            version=version,
            scope="channel",
            shot_or_layer="all_boxes",
            time_range=None,
            expected="0 ink collisions",
            actual=f"checked {len(expanded)} boxes (hud_left_ink_w={measured_hud_w})",
            method="rasterized_ink_bbox",
            owner="cmo",
        ))
    return findings


def check_face_circle_frames(
    frame_rows: list[dict[str, Any]],
    module_rule: dict[str, Any],
    version: str,
    *,
    module_name: str = "pip_circle",
    fps: float = 30.0,
) -> list[dict[str, Any]]:
    """Evaluate pip_circle vs opening_circle separately and merge contiguous flagged frames."""
    min_area = float(module_rule.get("min_area_pct", 4.9))
    max_area = float(module_rule.get("max_area_pct", 10.0))
    min_bot = float(module_rule.get("min_bottom_clear_pct", 12.0))
    max_cy_off = float(module_rule.get("max_cy_offset_pct", 12.0))
    flagged: list[dict[str, Any]] = []
    for row in frame_rows:
        area = float(row.get("area_pct", 0.0))
        bot = float(row.get("bottom_clear_pct", 0.0))
        cy_off = float(row.get("cy_offset_pct", 0.0))
        errs: list[str] = []
        if area < min_area or area > max_area:
            errs.append(f"area={area:.2f}% outside [{min_area},{max_area}]")
        if bot < min_bot:
            errs.append(f"bottom_clear={bot:.1f}% < {min_bot:.1f}%")
        if cy_off > max_cy_off:
            errs.append(f"cy_off={cy_off:.1f}% > {max_cy_off:.1f}%")
        if errs:
            flagged.append({"frame": int(row["frame"]), "errs": errs})
    events = merge_contiguous_events(flagged, fps=fps)
    if not events:
        return [make_finding(
            result="PASS",
            rule_id="FACE_CIRCLE_PIP" if module_name == "pip_circle" else "FACE_CIRCLE_OPENING",
            version=version,
            scope="module",
            shot_or_layer=module_name,
            time_range=None,
            expected=f"{module_name} area [{min_area},{max_area}]% bot_clear>={min_bot}% cy_off<={max_cy_off}%",
            actual=f"0/{len(frame_rows)} frames flagged",
            method="circle_badge_per_frame",
            owner="cmo",
        )]
    return [
        make_finding(
            result="BLOCK",
            rule_id="FACE_CIRCLE_PIP" if module_name == "pip_circle" else "FACE_CIRCLE_OPENING",
            version=version,
            scope="module",
            shot_or_layer=module_name,
            time_range=ev["time_range"],
            frame_range=ev["frame_range"],
            expected=f"{module_name} area [{min_area},{max_area}]% bot_clear>={min_bot}% cy_off<={max_cy_off}%",
            actual=f"{ev['frame_count']} frames flagged ({'; '.join(ev['sample']['errs'])})",
            method="circle_badge_per_frame",
            owner="cmo",
            fix_action="Re-frame presenter inside circle badge with tracked cy across shot cuts.",
            recheck=f"re-audit frames {ev['frame_range'][0]}..{ev['frame_range'][1]}",
        )
        for ev in events
    ]


def check_privacy_30fps_frames(
    risk_frames: list[dict[str, Any]],
    version: str,
    *,
    fps: float = 30.0,
) -> list[dict[str, Any]]:
    """Flag even a SINGLE uncensored PII frame inside 30fps risk spans."""
    leaked = [r for r in risk_frames if r.get("leaked") or r.get("pii_detected")]
    events = merge_contiguous_events(leaked, fps=fps)
    if not events:
        return [make_finding(
            result="PASS",
            rule_id="PRIVACY_30FPS_RISK",
            version=version,
            scope="core",
            shot_or_layer="screen_record",
            time_range=None,
            expected="0 leaked frames across all risk frames at 30fps",
            actual=f"0/{len(risk_frames)} frames leaked",
            method="30fps_privacy_scan",
            owner="cto",
        )]
    return [
        make_finding(
            result="BLOCK",
            rule_id="PRIVACY_30FPS_RISK",
            version=version,
            scope="core",
            shot_or_layer="screen_record",
            time_range=ev["time_range"],
            frame_range=ev["frame_range"],
            expected="0 leaked PII frames at 30fps",
            actual=f"{ev['frame_count']} leaked frame(s): {ev['sample'].get('reason', 'pii_visible')}",
            method="30fps_privacy_scan",
            owner="cto",
            fix_action="Censor exposed PII region with capture_operator.py censor across full frame span.",
            recheck=f"re-scan frames {ev['frame_range'][0]}..{ev['frame_range'][1]} at 30fps",
        )
        for ev in events
    ]


def check_long_form_16x9(
    spec: dict[str, Any],
    format_cfg: dict[str, Any],
    rules: dict[str, dict[str, Any]],
    version: str,
) -> list[dict[str, Any]]:
    """Long-form 16:9 checks: monotonic chapters, continuous audio across chunks, chunk+master sync."""
    findings: list[dict[str, Any]] = []
    if format_cfg.get("check_long_form_chapters"):
        chapters = spec.get("chapters") or []
        prev_t = -1.0
        bad = None
        for ch in chapters:
            t = float(ch.get("start_s", -1.0))
            if t < 0 or t <= prev_t or not str(ch.get("title") or "").strip():
                bad = ch
                break
            prev_t = t
        if len(chapters) < 2 or bad is not None:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="LONG_CHAPTERS_MONOTONIC",
                version=version,
                scope="format",
                shot_or_layer="chapters",
                time_range=None,
                expected=">=2 chapters with strictly increasing start_s and non-empty titles",
                actual=f"count={len(chapters)}, bad={bad}",
                method="chapter_validation",
                owner="cto",
                fix_action="Fix YouTube chapter start_s ordering and titles.",
            ))
        else:
            findings.append(make_finding(
                result="PASS",
                rule_id="LONG_CHAPTERS_MONOTONIC",
                version=version,
                scope="format",
                shot_or_layer="chapters",
                time_range=None,
                expected="monotonic chapters",
                actual=f"{len(chapters)} chapters valid",
                method="chapter_validation",
                owner="cto",
            ))

    if format_cfg.get("check_continuous_audio_chunks"):
        max_gap = float((rules.get("LONG_CONTINUOUS_AUDIO") or {}).get("max_gap_s", 0.25))
        chunks = sorted((spec.get("chunks") or []), key=lambda c: float(c.get("start_s", 0.0)))
        if not chunks:
            findings.append(make_finding(
                result="UNKNOWN",
                rule_id="LONG_CONTINUOUS_AUDIO",
                version=version,
                scope="format",
                shot_or_layer="audio_chunks",
                time_range=None,
                expected="chunks list present for 16:9 long master",
                actual="missing chunks metadata",
                method="chunk_boundary_audio",
                owner="cto",
            ))
        else:
            gaps = []
            for a, b in zip(chunks, chunks[1:]):
                gap = float(b.get("start_s", 0.0)) - float(a.get("end_s", 0.0))
                if gap > max_gap or gap < -max_gap:
                    gaps.append((a.get("id"), b.get("id"), round(gap, 3)))
            if gaps:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="LONG_CONTINUOUS_AUDIO",
                    version=version,
                    scope="format",
                    shot_or_layer="audio_chunks",
                    time_range=None,
                    expected=f"chunk boundary gap within +-{max_gap:.2f}s",
                    actual=f"boundary discontinuities: {gaps}",
                    method="chunk_boundary_audio",
                    owner="cto",
                    fix_action="Align chunk start_s/end_s so audio is continuous across boundaries.",
                ))
            else:
                findings.append(make_finding(
                    result="PASS",
                    rule_id="LONG_CONTINUOUS_AUDIO",
                    version=version,
                    scope="format",
                    shot_or_layer="audio_chunks",
                    time_range=None,
                    expected="continuous chunk audio",
                    actual=f"{len(chunks)} chunks contiguous",
                    method="chunk_boundary_audio",
                    owner="cto",
                ))

    if format_cfg.get("check_chunk_master_sync"):
        chunks = spec.get("chunks") or []
        master_dur = float(spec.get("master_duration_s") or 0.0)
        if not chunks or master_dur <= 0:
            findings.append(make_finding(
                result="UNKNOWN",
                rule_id="LONG_CHUNK_MASTER_SYNC",
                version=version,
                scope="format",
                shot_or_layer="master_manifest",
                time_range=None,
                expected="chunk reviews + master_duration_s present",
                actual=f"chunks={len(chunks)}, master_duration_s={master_dur}",
                method="chunk_master_sync",
                owner="cto",
            ))
        else:
            unreviewed = [c.get("id") for c in chunks if c.get("review_status") not in ("PASS", "APPROVED")]
            sum_dur = sum(float(c.get("end_s", 0.0)) - float(c.get("start_s", 0.0)) for c in chunks)
            if unreviewed or abs(sum_dur - master_dur) > 0.5:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="LONG_CHUNK_MASTER_SYNC",
                    version=version,
                    scope="format",
                    shot_or_layer="master_manifest",
                    time_range=None,
                    expected="all chunks reviewed & sum(chunks) == master_duration_s (+-0.5s)",
                    actual=f"unreviewed={unreviewed}, sum_chunks={sum_dur:.2f}s vs master={master_dur:.2f}s",
                    method="chunk_master_sync",
                    owner="cto",
                    fix_action="Complete chunk reviews and re-sync master duration.",
                ))
            else:
                findings.append(make_finding(
                    result="PASS",
                    rule_id="LONG_CHUNK_MASTER_SYNC",
                    version=version,
                    scope="format",
                    shot_or_layer="master_manifest",
                    time_range=None,
                    expected="chunks synced with master",
                    actual=f"sum_chunks={sum_dur:.2f}s == master={master_dur:.2f}s",
                    method="chunk_master_sync",
                    owner="cto",
                ))
    return findings


def check_capture_pack_v2(
    pack_manifest: dict[str, Any],
    channel_cfg: dict[str, Any],
    version: str,
) -> tuple[list[dict[str, Any]], str]:
    """Validate capture_pack.v2 contract (PR #1310) and return (findings, pack_sha256)."""
    raw_bytes = json.dumps(pack_manifest, sort_keys=True, ensure_ascii=False).encode("utf-8")
    pack_sha = hashlib.sha256(raw_bytes).hexdigest()
    allowed = tuple(channel_cfg.get("credit_pill_allowed_types") or CREDIT_PILL_ALLOWED_DEFAULT)
    findings: list[dict[str, Any]] = []
    if pack_manifest.get("schema_version") != "capture_pack.v2":
        findings.append(make_finding(
            result="BLOCK",
            rule_id="CAPTURE_PACK_SCHEMA",
            version=version,
            scope="core",
            shot_or_layer="capture_pack",
            time_range=None,
            expected="schema_version == capture_pack.v2",
            actual=str(pack_manifest.get("schema_version")),
            method="manifest_validation",
            owner="cto",
        ))
        return findings, pack_sha
    for it in pack_manifest.get("items") or []:
        if it.get("chosen_type") not in allowed and it.get("credit_pill"):
            findings.append(make_finding(
                result="BLOCK",
                rule_id="CAPTURE_PACK_CREDIT_PILL",
                version=version,
                scope="channel",
                shot_or_layer=str(it.get("line_id") or "item"),
                time_range=None,
                expected=f"credit_pill only for {allowed}",
                actual=f"credit_pill={it.get('credit_pill')!r} on chosen_type={it.get('chosen_type')!r}",
                method="manifest_validation",
                owner="cmo",
            ))
    return findings, pack_sha


# ═══════════════════════════════════════════════════════════════════════════
# Separate Queue Partitioning (short_fast vs long_master)
# ═══════════════════════════════════════════════════════════════════════════

class UnifiedQCQueue:
    """Lane-isolated QC job queue so long 16:9 jobs never block daily 9:16 shorts."""

    def __init__(self) -> None:
        self._lanes: dict[str, deque[dict[str, Any]]] = {
            "short_fast": deque(),
            "long_master": deque(),
        }

    def enqueue(self, job: dict[str, Any], format_cfg: dict[str, Any]) -> str:
        lane = str(format_cfg.get("queue_lane") or "short_fast")
        if lane not in self._lanes:
            self._lanes[lane] = deque()
        self._lanes[lane].append(dict(job))
        return lane

    def pop_next(self, lane: str) -> dict[str, Any] | None:
        q = self._lanes.get(lane)
        return q.popleft() if q else None

    def size(self, lane: str) -> int:
        return len(self._lanes.get(lane) or ())


# ═══════════════════════════════════════════════════════════════════════════
# Top-Level Evaluation Entrypoint
# ═══════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════
# #120 Human Voice Text Gate (parity with scripts/check-post-text.sh + script-preflight.yaml)
# ═══════════════════════════════════════════════════════════════════════════

SOCIAL_GLYPH_HINTS: dict[str, str] = {
    "—": "เว้นวรรค หรือขึ้นบรรทัดใหม่ (EN: comma/period)",
    "–": "-",
    "…": "... (จุดสามจุดพิมพ์เอง)",
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "«": '" หรือไม่ต้องใส่',
    "»": '" หรือไม่ต้องใส่',
    "·": "- หรือ / หรือขึ้นบรรทัดใหม่",
    "→": "-> หรือเขียนเป็นคำ",
    "←": "<- หรือเขียนเป็นคำ",
    "×": "x",
}
_FORMAL_ALLOWED_GLYPHS: frozenset[str] = frozenset({"“", "”", "‘", "’"})
_ON_SCREEN_KEYS: tuple[str, ...] = (
    "on_screen_texts",
    "subtitles",
    "overlays",
    "pills",
    "chart_labels",
    "footer_text",
    "cues",
)
_MANIFEST_SEQ_KEYS: tuple[str, ...] = ("shots", "segments", "scenes")
_DISPLAY_TEXT_KEYS: frozenset[str] = frozenset({
    "text", "label", "title", "subtitle", "subhead", "headline", "content",
    "caption", "pill", "badge", "value", "unit", "note", "footer", "footer_text",
    "cta", "equation", "header", "wordmark_extra", "disclaimer", "heading",
    "kicker", "chip", "tag", "stat", "left", "right", "line1", "line2",
})
_NESTED_TEXT_CONTAINERS: frozenset[str] = frozenset({
    "lines", "items", "bullets", "cards", "bars", "rows", "columns", "series",
    "overlays", "pills", "chart_labels", "on_screen_texts", "subtitles", "cues",
    "elements", "children", "card", "banner", "callout",
})
_NON_DISPLAY_KEYS: frozenset[str] = frozenset({
    "id", "shot_id", "segment_id", "scene_id", "shot_index", "layer", "mode",
    "type", "kind", "style", "variant", "position", "align", "anchor", "slot",
    "role", "class", "animation", "effect", "sfx", "bgm", "icon", "asset",
    "image", "video", "clip", "src", "path", "file", "font", "font_family",
    "font_weight", "color", "bg_color", "stroke_color", "hex", "accent_bar_hex",
    "accent_bar_size", "sha256", "md5", "drive_id", "linked_card", "project",
    "episode", "resolution", "silent_reason", "removed_assets_from_v2",
    "clips_used", "source_drive_ids", "start", "end", "start_s", "end_s",
    "t", "time", "ts", "dur", "duration", "duration_s",
})
_MEANINGFUL_TEXT_RE = re.compile(r"[0-9A-Za-z\u0E00-\u0E7F]")
_LINK_META_KEYS: tuple[str, ...] = (
    "shot_id", "segment_id", "scene_id", "shot_index", "layer", "mode",
    "start", "end", "start_s", "end_s", "t", "time", "ts",
)


def _has_meaningful_text(text: str) -> bool:
    return bool(_MEANINGFUL_TEXT_RE.search(text or ""))


def _collect_link_meta(obj: dict[str, Any], inherited: dict[str, Any] | None = None) -> dict[str, Any]:
    meta = dict(inherited or {})
    for k in _LINK_META_KEYS:
        if k in obj and obj[k] is not None:
            meta[k] = obj[k]
    return meta


def _extract_text_entries(
    val: Any,
    *,
    field_path: str = "",
    inherited_meta: dict[str, Any] | None = None,
    in_text_container: bool = False,
) -> list[dict[str, Any]]:
    """Recursively extract ALL displayed text fields + nested containers (no break after first key)."""
    out: list[dict[str, Any]] = []
    if val is None:
        return out
    if isinstance(val, str):
        s = val.strip()
        if s:
            out.append({"path": field_path or "text", "text": s, "meta": dict(inherited_meta or {})})
        return out
    if isinstance(val, list):
        for idx, item in enumerate(val):
            p = f"{field_path}[{idx}]" if field_path else f"[{idx}]"
            out.extend(_extract_text_entries(
                item, field_path=p, inherited_meta=inherited_meta, in_text_container=in_text_container,
            ))
        return out
    if isinstance(val, dict):
        meta = _collect_link_meta(val, inherited_meta)
        for k, v in val.items():
            if k in _NON_DISPLAY_KEYS:
                continue
            sub_path = f"{field_path}.{k}" if field_path else str(k)
            if k in _DISPLAY_TEXT_KEYS or (in_text_container and isinstance(v, str)):
                out.extend(_extract_text_entries(
                    v, field_path=sub_path, inherited_meta=meta, in_text_container=True,
                ))
            elif k in _NESTED_TEXT_CONTAINERS:
                out.extend(_extract_text_entries(
                    v, field_path=sub_path, inherited_meta=meta, in_text_container=True,
                ))
            elif isinstance(v, (dict, list)):
                if k not in ("aspect_ratio_locks", "brand_lock", "brand_lock_hud", "aspect_ratio_lock", "fixproof_timestamps"):
                    out.extend(_extract_text_entries(
                        v, field_path=sub_path, inherited_meta=meta, in_text_container=in_text_container,
                    ))
    return out


def _extract_strings_from_value(val: Any) -> list[str]:
    """Backward-compatible helper returning all extracted displayed text strings."""
    return [e["text"] for e in _extract_text_entries(val, in_text_container=True)]


def _parse_float_opt(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _entry_has_linkage(meta: dict[str, Any]) -> bool:
    if any(meta.get(k) not in (None, "") for k in ("shot_id", "segment_id", "scene_id", "shot_index", "layer", "mode")):
        return True
    if _parse_float_opt(meta.get("start")) is not None or _parse_float_opt(meta.get("start_s")) is not None:
        return True
    if any(_parse_float_opt(meta.get(k)) is not None for k in ("t", "time", "ts")):
        return True
    return False


def _entry_links_to_shot(meta: dict[str, Any], shot_idx: int, shot: dict[str, Any]) -> bool:
    s0 = _parse_float_opt(shot.get("start"))
    if s0 is None:
        s0 = _parse_float_opt(shot.get("start_s"))
    s1 = _parse_float_opt(shot.get("end"))
    if s1 is None:
        s1 = _parse_float_opt(shot.get("end_s"))
    e0 = _parse_float_opt(meta.get("start"))
    if e0 is None:
        e0 = _parse_float_opt(meta.get("start_s"))
    e1 = _parse_float_opt(meta.get("end"))
    if e1 is None:
        e1 = _parse_float_opt(meta.get("end_s"))
    has_shot_span = s0 is not None and s1 is not None and s1 >= s0
    has_entry_span = e0 is not None and e1 is not None and e1 > e0
    if has_shot_span and has_entry_span:
        return min(e1, s1) > max(e0, s0)
    if has_shot_span:
        pts = [_parse_float_opt(meta.get(tk)) for tk in ("t", "time", "ts")]
        valid_pts = [tv for tv in pts if tv is not None]
        if valid_pts:
            return any(s0 <= tv <= s1 for tv in valid_pts)

    shot_ids = {str(shot[k]) for k in ("id", "shot_id", "segment_id", "scene_id") if shot.get(k) not in (None, "")}
    entry_ids = {str(meta[k]) for k in ("shot_id", "segment_id", "scene_id") if meta.get(k) not in (None, "")}
    if shot_ids and entry_ids and (shot_ids & entry_ids):
        return True
    if meta.get("shot_index") is not None:
        try:
            if int(meta["shot_index"]) == shot_idx:
                return True
        except (TypeError, ValueError):
            pass
    if shot.get("layer") and meta.get("layer") and str(meta["layer"]) == str(shot["layer"]):
        return True
    if shot.get("mode") and meta.get("mode") and str(meta["mode"]) == str(shot["mode"]):
        return True
    return False


def _shot_label_and_range(shot: dict[str, Any], idx: int) -> tuple[str, list[float] | None]:
    label = (
        str(shot.get("id") or shot.get("shot_id") or shot.get("segment_id") or "").strip()
        or str(shot.get("layer") or shot.get("mode") or "").strip()
        or f"shot_{idx}"
    )
    s0 = _parse_float_opt(shot.get("start"))
    if s0 is None:
        s0 = _parse_float_opt(shot.get("start_s"))
    s1 = _parse_float_opt(shot.get("end"))
    if s1 is None:
        s1 = _parse_float_opt(shot.get("end_s"))
    tr = [s0, s1] if (s0 is not None and s1 is not None and s1 >= s0) else None
    return label, tr


def extract_human_voice_texts(
    timeline: dict[str, Any] | None = None,
    spec: dict[str, Any] | None = None,
    *,
    script_text: str | None = None,
    caption_text: str | None = None,
    first_comment_text: str | None = None,
) -> dict[str, Any]:
    """Extract ALL UTF-8 decoded text entries + manifest inline shot entries."""
    on_screen_entries: list[dict[str, Any]] = []
    subtitle_entries: list[dict[str, Any]] = []
    inline_by_shot: dict[tuple[str, int], list[dict[str, Any]]] = {}
    spoken: list[str] = []
    public_written: list[tuple[str, str]] = []
    bio: list[str] = []

    for src in (timeline, spec):
        if not isinstance(src, dict):
            continue
        for k in _ON_SCREEN_KEYS:
            if k not in src:
                continue
            entries = _extract_text_entries(src[k], field_path=k, in_text_container=True)
            if k in ("subtitles", "cues"):
                subtitle_entries.extend(entries)
            else:
                on_screen_entries.extend(entries)
        for sk in _MANIFEST_SEQ_KEYS:
            seq = src.get(sk)
            if not isinstance(seq, list):
                continue
            for idx, shot in enumerate(seq):
                if not isinstance(shot, dict):
                    continue
                entries = _extract_text_entries(shot, field_path=f"{sk}[{idx}]", inherited_meta={"shot_index": idx})
                inline_by_shot[(sk, idx)] = entries
                on_screen_entries.extend(entries)
        if src.get("script_text"):
            spoken.extend(_extract_strings_from_value(src["script_text"]))
        if src.get("caption"):
            for s in _extract_strings_from_value(src["caption"]):
                public_written.append(("caption", s))
        if src.get("first_comment"):
            for s in _extract_strings_from_value(src["first_comment"]):
                public_written.append(("first_comment", s))
        if src.get("bio_text"):
            bio.extend(_extract_strings_from_value(src["bio_text"]))

    if script_text and script_text.strip():
        spoken.append(script_text.strip())
    if caption_text and caption_text.strip():
        public_written.append(("caption", caption_text.strip()))
    if first_comment_text and first_comment_text.strip():
        public_written.append(("first_comment", first_comment_text.strip()))

    return {
        "on_screen": [e["text"] for e in on_screen_entries],
        "on_screen_entries": on_screen_entries,
        "subtitles": [e["text"] for e in subtitle_entries],
        "subtitle_entries": subtitle_entries,
        "inline_by_shot": inline_by_shot,
        "spoken": spoken,
        "public_written": public_written,
        "bio": bio,
    }


def _layer_text_entries(timeline: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every string the renderer draws from ``layers[]`` (text, label, title ...)."""
    layers = timeline.get("layers") if isinstance(timeline, dict) else None
    return _extract_text_entries(layers, field_path="layers") if isinstance(layers, list) else []


def _span(obj: dict[str, Any]) -> tuple[float, float] | None:
    for a, b in (("t_start", "t_end"), ("start", "end"), ("start_s", "end_s")):
        s0, s1 = _parse_float_opt(obj.get(a)), _parse_float_opt(obj.get(b))
        if s0 is not None and s1 is not None:
            return s0, s1
    return None


def _layer_texts_not_listed(timeline: dict[str, Any]) -> list[str]:
    """Layer texts that ``on_screen_texts[]`` does not list with the same words at the same time."""
    listed = timeline.get("on_screen_texts")
    if not isinstance(listed, list):
        return []
    have: dict[str, list[tuple[float, float] | None]] = {}
    for item in listed:
        span = _span(item) if isinstance(item, dict) else None
        for e in _extract_text_entries(item, in_text_container=True):
            have.setdefault(e["text"], []).append(span)
    missing: list[str] = []
    for idx, layer in enumerate(timeline.get("layers") or []):
        if not isinstance(layer, dict) or not isinstance(layer.get("text"), str):
            continue
        text, span = layer["text"].strip(), _span(layer)
        if not _has_meaningful_text(text):
            continue
        ok = any(
            span is None or got is None or min(span[1], got[1]) > max(span[0], got[0])
            for got in have.get(text, [])
        )
        if not ok:
            missing.append(f"layers[{idx}] {text[:60]!r}")
    return missing


def _check_manifest_shot_coverage(
    timeline: dict[str, Any],
    linked_entries: list[dict[str, Any]],
    inline_by_shot: dict[tuple[str, int], list[dict[str, Any]]],
    version: str,
) -> list[dict[str, Any]]:
    """Verify every shot/segment/scene in timeline is covered by inline/linked text or valid silent_reason."""
    findings: list[dict[str, Any]] = []
    manifest_key: str | None = None
    manifest_seq: list[dict[str, Any]] = []
    for sk in _MANIFEST_SEQ_KEYS:
        seq = timeline.get(sk)
        if isinstance(seq, list) and seq and all(isinstance(x, dict) for x in seq):
            manifest_key = sk
            manifest_seq = seq
            break
    if not manifest_key:
        return findings

    has_any_linked = any(_entry_has_linkage(e["meta"]) and _has_meaningful_text(e["text"]) for e in linked_entries)
    has_any_unlinked = any((not _entry_has_linkage(e["meta"])) or (not _has_meaningful_text(e["text"])) for e in linked_entries)
    has_any_inline = any(
        any(_has_meaningful_text(e["text"]) for e in (inline_by_shot.get((manifest_key, i)) or []))
        for i in range(len(manifest_seq))
    )

    if has_any_unlinked and not has_any_linked and not has_any_inline:
        findings.append(make_finding(
            result="BLOCK",
            rule_id="HUMAN_VOICE_TEXT_GATE",
            version=version,
            scope="core",
            shot_or_layer="timeline.coverage",
            time_range=None,
            expected="each manifest shot covered by inline text, linked/timed entries, or silent_reason",
            actual=f"unlinked flat strings cannot satisfy manifest shot coverage ({len(manifest_seq)} {manifest_key})",
            method="human_voice_manifest_coverage",
            owner="cmo",
            fix_action="Attach shot_id/layer/mode or start/end timestamps to every text entry, or mark silent shots with silent_reason.",
            recheck="re-run video_qc.py --timeline <manifest_with_coverage.json>",
        ))
        return findings

    for idx, shot in enumerate(manifest_seq):
        shot_label, tr = _shot_label_and_range(shot, idx)
        reason = str(shot.get("silent_reason") or "").strip()
        if shot.get("silent") is True or shot.get("text_exempt") is True:
            if len(reason) >= 3:
                continue
            findings.append(make_finding(
                result="BLOCK",
                rule_id="HUMAN_VOICE_TEXT_GATE",
                version=version,
                scope="core",
                shot_or_layer=shot_label,
                time_range=tr,
                expected="non-empty silent_reason (>= 3 chars) for silent/text_exempt shot",
                actual="silent/text_exempt shot missing non-empty silent_reason",
                method="human_voice_manifest_coverage",
                owner="cmo",
                fix_action="Provide a specific silent_reason (e.g. 'SFX vault door slam beat').",
                recheck=f"re-verify {shot_label} silent_reason",
            ))
            continue
        if shot.get("requires_text") is False and len(reason) >= 3:
            continue

        inline_ok = any(_has_meaningful_text(e["text"]) for e in (inline_by_shot.get((manifest_key, idx)) or []))
        linked_ok = any(
            _has_meaningful_text(e["text"]) and _entry_links_to_shot(e["meta"], idx, shot)
            for e in linked_entries
            if _entry_has_linkage(e["meta"])
        )
        if not inline_ok and not linked_ok:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="HUMAN_VOICE_TEXT_GATE",
                version=version,
                scope="core",
                shot_or_layer=shot_label,
                time_range=tr,
                expected="shot covered by inline/linked/timed text or silent=True with silent_reason",
                actual=f"uncovered {manifest_key}[{idx}] ({shot_label}) with no text linkage or silent_reason",
                method="human_voice_manifest_coverage",
                owner="cmo",
                fix_action="Export displayed text for this shot/time range or mark silent=True with silent_reason.",
                recheck=f"re-verify coverage on {shot_label}",
            ))
    return findings


def _load_preflight_yaml(repo_root: Path | None = None) -> dict[str, Any]:
    cand = Path(repo_root or ROOT) / "config" / "creative" / "script-preflight.yaml"
    if not cand.is_file():
        return {}
    data = yaml.safe_load(cand.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def check_human_voice_text_gate(
    *,
    channel: str,
    version: str,
    timeline: dict[str, Any] | None = None,
    spec: dict[str, Any] | None = None,
    timeline_provided: bool = False,
    script_text: str | None = None,
    caption_text: str | None = None,
    first_comment_text: str | None = None,
    mode: str = "social",
    require_on_screen_when_timeline: bool = True,
    require_manifest_coverage: bool = True,
    forbid_public_links_and_codes: bool = True,
    repo_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Fail-closed TH/EN Human Voice, 13-glyph, pronoun isolation, Rule 7, and shot coverage gate."""
    sp_cfg = _load_preflight_yaml(repo_root)
    ch_cfg = ((sp_cfg.get("channels") or {}).get(channel.strip().lower()) or {})
    buckets = extract_human_voice_texts(
        timeline,
        spec,
        script_text=script_text,
        caption_text=caption_text,
        first_comment_text=first_comment_text,
    )
    all_on_screen_entries = buckets["on_screen_entries"] + buckets["subtitle_entries"]
    findings: list[dict[str, Any]] = []

    # Hollow-timeline fail-closed guard (#120: V3 *_timeline.json caused 5/5 false passes!)
    sp_require = bool((spec or {}).get("require_on_screen_texts", False))
    if (timeline_provided and require_on_screen_when_timeline) or sp_require:
        if not all_on_screen_entries:
            findings.append(make_finding(
                result="BLOCK",
                rule_id="HUMAN_VOICE_TEXT_GATE",
                version=version,
                scope="core",
                shot_or_layer="timeline",
                time_range=None,
                expected="timeline exports non-empty on_screen_texts[] / subtitles[] / pills[]",
                actual="timeline provided with 0 extracted on-screen strings (hollow timeline)",
                method="human_voice_text_gate",
                owner="cmo",
                fix_action="Export all rendered on-screen strings (UTF-8) into timeline JSON before running QC.",
                recheck="re-run video_qc.py --timeline <populated_timeline.json>",
            ))
        elif isinstance(timeline, dict) and require_manifest_coverage:
            top_entries = [
                e for e in (buckets["on_screen_entries"] + buckets["subtitle_entries"])
                if not any(str(e["path"]).startswith(f"{sk}[") for sk in _MANIFEST_SEQ_KEYS)
            ]
            findings.extend(_check_manifest_shot_coverage(
                timeline,
                top_entries,
                buckets["inline_by_shot"],
                version,
            ))

    # The list the checks read must name every text the renderer draws (VQC-1228: a removed entry passed).
    unlisted = _layer_texts_not_listed(timeline) if isinstance(timeline, dict) else []
    if unlisted:
        findings.append(make_finding(
            result="BLOCK",
            rule_id="HUMAN_VOICE_TEXT_GATE",
            version=version,
            scope="core",
            shot_or_layer="on_screen_texts",
            time_range=None,
            expected="every layers[].text is in on_screen_texts[] with the same words at the same time",
            actual=f"{len(unlisted)} drawn text(s) not listed: " + "; ".join(unlisted[:3]),
            method="layer_text_parity",
            owner="cmo",
            fix_action="Export on_screen_texts[] from the same layers the renderer draws.",
        ))

    glyphs = [str(g) for g in (sp_cfg.get("social_banned_glyphs") or list(SOCIAL_GLYPH_HINTS.keys()))]
    ai_phrases = [str(p) for p in (sp_cfg.get("global_banned_ai_phrases") or []) if str(p)]
    ai_regexes = [str(r) for r in (sp_cfg.get("global_banned_ai_regex") or []) if str(r)]
    link_pats = [str(r) for r in (sp_cfg.get("public_banned_link_patterns") or []) if str(r)]
    spoken_pronouns = [str(p) for p in (ch_cfg.get("forbidden_pronouns") or []) if str(p)]
    cap_pronouns = [str(p) for p in (ch_cfg.get("caption_forbidden_pronouns") or spoken_pronouns) if str(p)]

    targets: list[tuple[str, str, list[str], bool]] = []
    for entry in buckets["on_screen_entries"]:
        targets.append((entry["path"], entry["text"], spoken_pronouns, forbid_public_links_and_codes))
    for entry in buckets["subtitle_entries"]:
        targets.append((entry["path"], entry["text"], spoken_pronouns, forbid_public_links_and_codes))
    for entry in _layer_text_entries(timeline):
        targets.append((entry["path"], entry["text"], spoken_pronouns, forbid_public_links_and_codes))
    for txt in buckets["spoken"]:
        targets.append(("script", txt, spoken_pronouns, forbid_public_links_and_codes))
    for label, txt in buckets["public_written"]:
        targets.append((label, txt, cap_pronouns, forbid_public_links_and_codes))
    # bio_text allows https://linktr.ee/... ONLY (Rule 7.2); non-Linktree links & partner codes still BLOCK!
    for txt in buckets["bio"]:
        targets.append(("bio_text", txt, cap_pronouns, forbid_public_links_and_codes))

    if not targets:
        return findings

    for bucket_label, text, pronouns, check_links in targets:
        low = text.lower()
        for glyph in glyphs:
            if glyph not in text:
                continue
            if mode == "formal" and glyph in _FORMAL_ALLOWED_GLYPHS:
                continue
            if mode == "formal" and glyph == "–":
                cleaned = re.sub(r"[0-9A-Za-z\u0e00-\u0e7f]\u2013[0-9A-Za-z\u0e00-\u0e7f]", "", text)
                if "–" not in cleaned:
                    continue
            hint = SOCIAL_GLYPH_HINTS.get(glyph, "replace with plain keyboard punctuation")
            findings.append(make_finding(
                result="BLOCK",
                rule_id="HUMAN_VOICE_TEXT_GATE",
                version=version,
                scope="core",
                shot_or_layer=bucket_label,
                time_range=None,
                expected=f"no banned {mode} glyph ({glyph!r})",
                actual=f"found {glyph!r} in {text[:120]!r}",
                method="human_voice_glyph_scan",
                owner="cmo",
                fix_action=f"Replace {glyph!r} with: {hint}",
            ))
        for phrase in ai_phrases:
            if phrase.lower() in low:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="HUMAN_VOICE_TEXT_GATE",
                    version=version,
                    scope="core",
                    shot_or_layer=bucket_label,
                    time_range=None,
                    expected="no TH/EN AI-slop phrase",
                    actual=f"found {phrase!r} in {text[:120]!r}",
                    method="human_voice_slop_scan",
                    owner="cmo",
                    fix_action=f"Rewrite to remove AI tell {phrase!r}.",
                ))
        for rx in ai_regexes:
            m = re.search(rx, text, flags=re.IGNORECASE)
            if m:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="HUMAN_VOICE_TEXT_GATE",
                    version=version,
                    scope="core",
                    shot_or_layer=bucket_label,
                    time_range=None,
                    expected="no TH/EN AI-slop pattern",
                    actual=f"matched {m.group(0)!r} in {text[:120]!r}",
                    method="human_voice_slop_regex",
                    owner="cmo",
                    fix_action="Rewrite directly without AI phrasing.",
                ))
        for pron in pronouns:
            if pron in text:
                findings.append(make_finding(
                    result="BLOCK",
                    rule_id="HUMAN_VOICE_TEXT_GATE",
                    version=version,
                    scope="channel",
                    shot_or_layer=bucket_label,
                    time_range=None,
                    expected=f"channel {channel} pronoun rule ({bucket_label})",
                    actual=f"found forbidden pronoun {pron!r} in {text[:120]!r}",
                    method="human_voice_pronoun_scan",
                    owner="cmo",
                    fix_action=f"Remove/replace forbidden pronoun {pron!r} for {channel} ({bucket_label}).",
                ))
        if check_links:
            link_scan_text = (
                re.sub(r"(?:https?://)?(?:www\.)?linktr\.ee/[A-Za-z0-9_./-]*", "", text, flags=re.IGNORECASE)
                if bucket_label == "bio_text"
                else text
            )
            for rx in link_pats:
                m = re.search(rx, link_scan_text, flags=re.IGNORECASE)
                if m:
                    findings.append(make_finding(
                        result="BLOCK",
                        rule_id="HUMAN_VOICE_TEXT_GATE",
                        version=version,
                        scope="core",
                        shot_or_layer=bucket_label,
                        time_range=None,
                        expected="no public URL or partner code outside bio (ALL_Rules_HumanVoice Rule 7)",
                        actual=f"found {m.group(0)!r} in {text[:120]!r}",
                        method="human_voice_rule7_link_scan",
                        owner="cmo",
                        fix_action="Move link to bio or say 'ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท'.",
                    ))

    if not findings:
        findings.append(make_finding(
            result="PASS",
            rule_id="HUMAN_VOICE_TEXT_GATE",
            version=version,
            scope="core",
            shot_or_layer="text_gate",
            time_range=None,
            expected="clean TH/EN human voice, 0 banned glyphs, 0 Rule 7 leaks",
            actual=f"checked {len(targets)} text item(s)",
            method="human_voice_text_gate",
            owner="cmo",
        ))
    return findings


def evaluate_qc(
    *,
    channel: str,
    fmt: str,
    platform: str,
    series: str | None = None,
    trial: bool = False,
    video_path: Path | None = None,
    spec: dict[str, Any] | None = None,
    timeline: dict[str, Any] | None = None,
    timeline_path: Path | None = None,
    script_text: str | None = None,
    caption_text: str | None = None,
    first_comment_text: str | None = None,
    capture_pack: dict[str, Any] | None = None,
    config_dir: Path | None = None,
    rules_version: str | None = None,
    extra_detectors: list[tuple[str, str, str, Callable[[], list[dict[str, Any]]]]] | None = None,
    cross_episode_hashes: dict[str, str] | None = None,
    run_media_probes: bool = True,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run isolated config-driven QC and return a structured receipt dictionary."""
    prof = load_qc_profile(channel, fmt, platform, series=series, trial=trial, config_dir=config_dir, rules_version=rules_version)
    ver = prof["rules_version"]
    rules = prof["rules"]
    ch_cfg = prof["channel"]
    fmt_cfg = prof["format"]
    plat_cfg = prof["platform"]
    sp = spec or {}
    tl_data = timeline
    tl_provided = timeline is not None or timeline_path is not None
    if timeline_path is not None and tl_data is None:
        tl_data = json.loads(Path(timeline_path).read_text(encoding="utf-8"))
    findings: list[dict[str, Any]] = []

    video_sha = None
    media_info: dict[str, Any] | None = None
    if video_path is not None and run_media_probes:
        try:
            media_info = vcc.ffprobe_media(Path(video_path))
            video_sha = vcc.sha256_file(Path(video_path))
            findings.append(make_finding(
                result="PASS" if (media_info["has_video"] and media_info["has_audio"]) else "BLOCK",
                rule_id="MEDIA_STREAM_OK",
                version=ver,
                scope="core",
                shot_or_layer="container",
                time_range=[0.0, media_info["duration_s"]],
                expected="video + audio streams present",
                actual=f"has_video={media_info['has_video']}, has_audio={media_info['has_audio']}",
                method="ffprobe",
                owner="cto",
            ))
            ew, eh = int(fmt_cfg["width"]), int(fmt_cfg["height"])
            res_ok = (media_info["width"], media_info["height"]) == (ew, eh)
            findings.append(make_finding(
                result="PASS" if res_ok else "BLOCK",
                rule_id="MEDIA_RESOLUTION_OK",
                version=ver,
                scope="format",
                shot_or_layer="video_stream",
                time_range=None,
                expected=f"{ew}x{eh}",
                actual=f"{media_info['width']}x{media_info['height']}",
                method="ffprobe",
                owner="cto",
                fix_action=f"Re-render natively at {ew}x{eh}; never stretch.",
            ))
            allowed_fps = fmt_cfg.get("fps_allowed") or [float(fmt_cfg.get("fps", 30.0))]
            tol = float(fmt_cfg.get("fps_tolerance", 0.15))
            fps_ok = any(abs(media_info["fps"] - float(f)) <= tol for f in allowed_fps)
            findings.append(make_finding(
                result="PASS" if fps_ok else "BLOCK",
                rule_id="MEDIA_FPS_OK",
                version=ver,
                scope="core",
                shot_or_layer="video_stream",
                time_range=None,
                expected=f"{allowed_fps} (+-{tol})",
                actual=f"{media_info['fps']}",
                method="ffprobe",
                owner="cto",
            ))
        except Exception as exc:  # noqa: BLE001
            findings.append(make_finding(
                result="UNKNOWN",
                rule_id="MEDIA_STREAM_OK",
                version=ver,
                scope="core",
                shot_or_layer="container",
                time_range=None,
                expected="readable media file",
                actual=f"probe_failed: {exc}",
                method="ffprobe",
                confidence=0.0,
                owner="cto",
            ))

    # Layer / split-screen non-uniform aspect stretch check
    if sp.get("layers"):
        r_meta = rules.get("ASPECT_NON_UNIFORM_STRETCH") or {}
        if r_meta.get("enabled", True):
            findings.extend(check_aspect_stretch(
                sp["layers"],
                ver,
                max_ratio_diff_pct=float(r_meta.get("max_ratio_diff_pct", 2.0)),
            ))

    # Cross-channel asset/token isolation (enabled in rules v1.1.0+)
    bleed_meta = rules.get("CROSS_CHANNEL_BLEED") or {}
    if bleed_meta.get("enabled", False):
        pairs: list[tuple[str, str]] = []
        for k in ("title", "caption", "script_text", "presenter_preset", "template"):
            if sp.get(k):
                pairs.append((k, str(sp[k])))
        for asset in sp.get("assets") or []:
            pairs.append((str(asset.get("id") or "asset"), json.dumps(asset, ensure_ascii=False)))
        for fnt in sp.get("fonts_used") or []:
            pairs.append(("fonts_used", str(fnt)))
        if capture_pack:
            pairs.append(("capture_pack", json.dumps(capture_pack.get("items") or [], ensure_ascii=False)))
        findings.extend(check_cross_channel_bleed(ch_cfg, pairs, ver))

    # Subtitle gap blackout detector
    sub_meta = rules.get("SUBTITLE_GAP_BLACKOUT") or {}
    if sub_meta.get("enabled", False) and ("cues" in sp or sp.get("spoken_duration_s")):
        spoken_dur = float(sp.get("spoken_duration_s") or (media_info["duration_s"] if media_info else 0.0))
        findings.extend(check_subtitle_gaps(
            sp.get("cues") or [],
            spoken_dur,
            ver,
            max_gap_s=float(sub_meta.get("max_gap_s", 5.0)),
            severity=str(sub_meta.get("severity", "BLOCK")),
        ))

    # Duplicate chart / B-roll hash detector
    dup_meta = rules.get("DUPLICATE_ASSET_HASH") or {}
    if dup_meta.get("enabled", False) and sp.get("assets"):
        findings.extend(check_duplicate_assets(
            sp["assets"],
            ver,
            cross_episode_hashes=cross_episode_hashes,
            max_hamming=int(dup_meta.get("max_hamming", 3)),
        ))

    # Ink-box collision check (uses dynamic Sacramento-Regular.ttf ink width when configured)
    if sp.get("drawn_boxes") is not None:
        findings.extend(check_ink_box_collisions(sp["drawn_boxes"], ch_cfg, ver))

    # Freeze frames with declared intentional_freeze exemptions
    if sp.get("detected_freezes") is not None:
        findings.extend(check_freezes_with_exemptions(
            sp["detected_freezes"],
            sp.get("intentional_freezes") or [],
            ver,
            min_duration_s=float((rules.get("FREEZE_FULLCLIP") or {}).get("min_duration_s", 1.5)),
        ))

    # Face circle module rules (pip_circle vs opening_circle)
    if sp.get("face_circle_frames") is not None:
        mod_name = str(sp.get("face_circle_module") or "pip_circle")
        mod_rule = ((ch_cfg.get("module_rules") or {}).get(mod_name) or {})
        findings.extend(check_face_circle_frames(sp["face_circle_frames"], mod_rule, ver, module_name=mod_name))

    # 30fps privacy leak check
    if sp.get("privacy_risk_frames") is not None:
        findings.extend(check_privacy_30fps_frames(sp["privacy_risk_frames"], ver))

    # Audio tail clipping check
    tail_meta = rules.get("AUDIO_TAIL_CLIP") or {}
    if tail_meta.get("enabled", False) and sp.get("audio_tail"):
        at = sp["audio_tail"]
        findings.extend(check_audio_tail_clip(
            at.get("tail_last_50ms_db"),
            int(at.get("tail_clipped_samples", 0)),
            float(media_info["duration_s"] if media_info else sp.get("duration_s", 0.0)),
            ver,
            threshold_db=float(tail_meta.get("tail_rms_block_db", -28.0)),
            severity=str(tail_meta.get("severity", "BLOCK")),
        ))

    # Long-form 16:9 specific checks
    if fmt_cfg.get("check_long_form_chapters") or fmt_cfg.get("check_continuous_audio_chunks"):
        findings.extend(check_long_form_16x9(sp, fmt_cfg, rules, ver))

    # capture_pack.v2 integration
    pack_sha = None
    if capture_pack is not None:
        pf, pack_sha = check_capture_pack_v2(capture_pack, ch_cfg, ver)
        findings.extend(pf)

    # #120 TH/EN Human Voice, 13 social glyphs, pronoun isolation & Rule 7 no-link gate (v1.2.0+)
    hv_meta = rules.get("HUMAN_VOICE_TEXT_GATE") or {}
    if hv_meta.get("enabled", False):
        findings.extend(check_human_voice_text_gate(
            channel=prof["channel_name"],
            version=ver,
            timeline=tl_data,
            spec=sp,
            timeline_provided=tl_provided,
            script_text=script_text,
            caption_text=caption_text,
            first_comment_text=first_comment_text,
            mode=str(hv_meta.get("mode") or "social"),
            require_on_screen_when_timeline=bool(hv_meta.get("require_on_screen_texts_when_timeline", True)),
            require_manifest_coverage=bool(hv_meta.get("require_manifest_coverage", False)),
            forbid_public_links_and_codes=bool(hv_meta.get("forbid_public_links_and_codes", True)),
        ))

    # v1.3.0 (CEO Q-20261230-0328-0c03): 1) Full-bleed real footage, 2) Pre-box char/ink overflow, 3) 4-preset raw 4K rotation
    fb_meta = rules.get("REAL_FOOTAGE_FULLBLEED_GATE") or {}
    if fb_meta.get("enabled", False):
        want_video_scan = bool(
            sp.get("scan_fullbleed_frames")
            or (isinstance(tl_data, dict) and tl_data.get("scan_fullbleed_frames"))
            or (media_info is not None and float(media_info.get("duration_s") or 0.0) >= 3.0)
        )
        findings.extend(check_real_footage_fullbleed_gate(
            spec=sp,
            timeline=tl_data,
            format_cfg=fmt_cfg,
            rule_meta=fb_meta,
            version=ver,
            video_path=Path(video_path) if video_path else None,
            scan_video=bool(want_video_scan and run_media_probes),
        ))

    tb_meta = rules.get("TEXT_BOX_OVERFLOW_GATE") or {}
    if tb_meta.get("enabled", False):
        findings.extend(check_text_box_overflow_gate(
            spec=sp,
            timeline=tl_data,
            channel_cfg=ch_cfg,
            rule_meta=tb_meta,
            version=ver,
        ))

    wr_meta = rules.get("PRESENTER_WARDROBE_ROTATION_GATE") or {}
    if wr_meta.get("enabled", False):
        findings.extend(check_presenter_wardrobe_rotation_gate(
            spec=sp,
            timeline=tl_data,
            channel_cfg=ch_cfg,
            rule_meta=wr_meta,
            version=ver,
        ))

    ls_meta = rules.get("LIPSYNC_TEMPORAL_SYNC_GATE") or {}
    if ls_meta.get("enabled", False):
        findings.extend(check_lipsync_temporal_sync_gate(
            spec=sp,
            timeline=tl_data,
            format_cfg=fmt_cfg,
            rule_meta=ls_meta,
            version=ver,
            video_path=Path(video_path) if video_path else None,
            run_media_probes=run_media_probes,
        ))

    uc_meta = rules.get("UI_CALLOUT_CENTERING_GATE") or {}
    if uc_meta.get("enabled", False):
        findings.extend(check_ui_callout_centering_gate(
            spec=sp,
            timeline=tl_data,
            rule_meta=uc_meta,
            version=ver,
        ))

    # Extra pluggable detectors (always wrapped fail-closed)
    for rid, scope, owner, fn in (extra_detectors or []):
        findings.extend(run_detector_safe(rid, ver, scope, owner, fn))

    overall = compute_overall_status(findings)
    enforce = is_enforce_enabled(env)
    return {
        "schema_version": "video_qc_receipt.v1",
        "generated_at_utc": _utc_now_iso(),
        "channel": prof["channel_name"],
        "format": prof["format_name"],
        "platform": prof["platform_name"],
        "queue_lane": prof["queue_lane"],
        "rules_version": ver,
        "mode": "enforce" if enforce else "report_only",
        "overall_status": overall,
        "gate_blocked": bool(enforce and overall in ("BLOCK", "UNKNOWN", "REVIEW")),
        "video_path": str(video_path) if video_path else None,
        "video_sha256": video_sha,
        "capture_pack_sha256": pack_sha,
        "script_preflight_sha256": sp.get("script_preflight_sha256"),
        "platform_redzone": plat_cfg.get("redzone"),
        "findings": findings,
    }


def _read_text_or_path(raw: str | None) -> str | None:
    if raw is None:
        return None
    p = Path(raw)
    if p.is_file():
        return p.read_text(encoding="utf-8")
    return raw


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--channel", required=True)
    ap.add_argument("--format", dest="fmt", required=True)
    ap.add_argument("--platform", required=True)
    ap.add_argument("--video", default=None)
    ap.add_argument("--spec", default=None)
    ap.add_argument("--timeline", default=None)
    ap.add_argument("--script", default=None)
    ap.add_argument("--caption", default=None)
    ap.add_argument("--first-comment", dest="first_comment", default=None)
    ap.add_argument("--capture-pack", default=None)
    ap.add_argument("--config-dir", default=None)
    ap.add_argument("--rules-version", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    spec_data = json.loads(Path(args.spec).read_text(encoding="utf-8")) if args.spec else None
    pack_data = json.loads(Path(args.capture_pack).read_text(encoding="utf-8")) if args.capture_pack else None
    receipt = evaluate_qc(
        channel=args.channel,
        fmt=args.fmt,
        platform=args.platform,
        video_path=Path(args.video) if args.video else None,
        spec=spec_data,
        timeline_path=Path(args.timeline) if args.timeline else None,
        script_text=_read_text_or_path(args.script),
        caption_text=_read_text_or_path(args.caption),
        first_comment_text=_read_text_or_path(args.first_comment),
        capture_pack=pack_data,
        config_dir=Path(args.config_dir) if args.config_dir else None,
        rules_version=args.rules_version,
    )
    rendered = json.dumps(receipt, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 1 if receipt["gate_blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
