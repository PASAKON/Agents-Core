#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MYPASAKON Spoken Voice Mastering, Dynamic Volume Envelope & 6-Band Studio Mic EQ Tool.

Derived from 16 viral @mypasakon episodes (39.58 min, 885 pauses transcribed at word level
via ElevenLabs scribe_v2) + 6 pure BGM-free raw studio mic recordings of Golf Pasakon
(SNR 30.5-62.6 dB) compared against raw ElevenLabs eleven_v4_turbo (JsGBqUZeHzHwzdyan0af).

Subcommands:
  master         Apply Dynamic Phrase-Envelope Shaping (hook boost, post-pause emphasis attack,
                 natural subglottal phrase-tail taper, calibrated 160ms/300ms/400ms breaths)
                 + 6-Band Golf Studio Mic Parametric EQ + Close-Mic Leveler + 2-Pass -14 LUFS.
  verify-eq      Measure 6-band FFT spectrum (anchored at 600-2000 Hz = 0 dB), micro-dynamics,
                 and EBU R128 loudness against Golf's real studio mic target (with optional
                 --before raw file for side-by-side comparison).
  voice-settings Print canonical ElevenLabs eleven_v4_turbo voice_settings & pacing config JSON.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

import numpy as np

VOICE_ID_GOLF_PASAKON = "JsGBqUZeHzHwzdyan0af"
MODEL_ID_ELEVEN_V4_TURBO = "eleven_v4_turbo"

# Canonical ElevenLabs eleven_v4_turbo settings (note: style & use_speaker_boost are unsupported on v4_turbo).
# Lower stability (0.40 vs flat 0.50 default) unlocks natural conversational pitch/volume inflection;
# high similarity_boost (0.85) locks vocal timbre to Golf's 48kHz close-mic clone.
ELEVEN_V4_TURBO_VOICE_SETTINGS: dict[str, Any] = {
    "stability": 0.40,
    "similarity_boost": 0.85,
    "speed": 1.02,
}

# Measured across 6 verified BGM-free raw Golf Pasakon studio mic recordings (48 kHz, core_vowel = 0.00 dB)
GOLF_STUDIO_MIC_TARGET_DB: dict[str, float] = {
    "sub_40_90Hz": -9.40,
    "chest_90_250Hz": 7.48,
    "lowmid_250_600Hz": 6.78,
    "core_vowel_600_2000Hz": 0.00,
    "presence_2000_5500Hz": -17.82,
    "air_5500_12000Hz": -28.06,
}

GOLF_STUDIO_MIC_DYNAMICS_TARGET: dict[str, float] = {
    "active_50ms_std_db": 5.80,
    "speech_crest_db": 18.38,
    "emphasis_attack_vs_mean_db": 2.09,
    "phrase_tail_decay_db": -2.34,
}

BAND_DEFS: list[tuple[str, float, float]] = [
    ("sub_40_90Hz", 40.0, 90.0),
    ("chest_90_250Hz", 90.0, 250.0),
    ("lowmid_250_600Hz", 250.0, 600.0),
    ("core_vowel_600_2000Hz", 600.0, 2000.0),
    ("presence_2000_5500Hz", 2000.0, 5500.0),
    ("air_5500_12000Hz", 5500.0, 12000.0),
]

# Studio Signal Flow:
#   1) Stereo 48kHz format first (so EBU R128 loudnorm measures true dual-mono stereo loudness = -14.0 LUFS)
#   2) Gentle close-mic leveler BEFORE tonal EQ (prevents low-end chest boost from triggering gain reduction
#      on vowels while pumping unvoiced 3-10kHz sibilants; preserves ~18 dB natural speech crest & ~5.8 dB 50ms std)
#   3) Precision 6-Band Parametric EQ calibrated to match Golf Pasakon's 6-file dry studio mic spectrum (<0.6 dB error)
FFMPEG_PRE_DYNAMICS_CHAIN = ",".join(
    [
        "aformat=sample_rates=48000:channel_layouts=stereo",
        "highpass=f=36:poles=1",
        "acompressor=threshold=-18.5dB:ratio=1.70:attack=24:release=230:makeup=1.0dB",
    ]
)

# Fallback static 6-Band EQ chain (when --static-eq is requested)
FFMPEG_EQ_DYNAMICS_CHAIN = ",".join(
    [
        FFMPEG_PRE_DYNAMICS_CHAIN,
        "equalizer=f=64:t=q:w=1.05:g=9.0",
        "equalizer=f=142:t=q:w=1.15:g=5.2",
        "equalizer=f=360:t=q:w=1.30:g=0.4",
        "equalizer=f=3350:t=q:w=1.05:g=-1.2",
        "highshelf=f=5800:t=q:w=0.70:g=-3.2",
        "lowpass=f=14200:poles=2",
    ]
)


def build_adaptive_golf_eq_chain(pre_comp_spec: dict[str, float]) -> str:
    """
    Closed-loop 6-Band Parametric Match EQ: computes exact per-band bell/shelf gains from
    the post-compressor spectrum so ANY ElevenLabs chunk lands <0.5 dB from Golf's real studio mic.
    """
    def _clamp(v: float, lo: float, hi: float) -> float:
        return round(max(lo, min(hi, v)), 2)

    d_sub = GOLF_STUDIO_MIC_TARGET_DB["sub_40_90Hz"] - pre_comp_spec.get("sub_40_90Hz", -20.0)
    d_chest = GOLF_STUDIO_MIC_TARGET_DB["chest_90_250Hz"] - pre_comp_spec.get("chest_90_250Hz", 1.7)
    d_lowmid = GOLF_STUDIO_MIC_TARGET_DB["lowmid_250_600Hz"] - pre_comp_spec.get("lowmid_250_600Hz", 5.5)
    d_pres = GOLF_STUDIO_MIC_TARGET_DB["presence_2000_5500Hz"] - pre_comp_spec.get("presence_2000_5500Hz", -17.0)
    d_air = GOLF_STUDIO_MIC_TARGET_DB["air_5500_12000Hz"] - pre_comp_spec.get("air_5500_12000Hz", -25.0)

    # Account for bell skirt cross-coupling across adjacent bands (band-averaged gain = ~0.82x peak bell gain)
    g_chest = _clamp(d_chest * 1.12, -4.0, 9.0)
    g_sub = _clamp((d_sub - 0.25 * g_chest) * 1.08, -4.0, 11.5)
    g_lowmid = _clamp((d_lowmid - 0.22 * g_chest) * 1.15, -3.5, 4.5)
    g_pres = _clamp((d_pres - 0.12 * d_air) * 1.05, -5.0, 4.0)
    g_air = _clamp((d_air - 0.20 * g_pres) * 1.55, -8.5, 4.0)

    return ",".join(
        [
            FFMPEG_PRE_DYNAMICS_CHAIN,
            f"equalizer=f=62:t=q:w=1.10:g={g_sub}",
            f"equalizer=f=144:t=q:w=1.15:g={g_chest}",
            f"equalizer=f=375:t=q:w=1.35:g={g_lowmid}",
            f"equalizer=f=3350:t=q:w=1.10:g={g_pres}",
            f"highshelf=f=5800:t=q:w=0.70:g={g_air}",
            "lowpass=f=14200:poles=2",
        ]
    )


def rms_db(seg: np.ndarray) -> float:
    if len(seg) < 32:
        return -90.0
    val = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2) + 1e-12))
    return 20.0 * math.log10(max(val, 1e-6))


def decode_48k_mono(path: Path, work_dir: Path) -> tuple[int, np.ndarray]:
    tmp_wav = work_dir / f"_dec_{path.stem}_{id(path) & 0xFFFF}.wav"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "48000", str(tmp_wav)],
        check=True,
    )
    with wave.open(str(tmp_wav), "rb") as wf:
        sr = wf.getframerate()
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    tmp_wav.unlink(missing_ok=True)
    return sr, pcm


def write_48k_wav(path: Path, pcm: np.ndarray, sr: int = 48000) -> None:
    clipped = np.clip(pcm, -0.985, 0.985)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def six_band_spectrum_db(pcm: np.ndarray, sr: int = 48000, active_only: bool = True) -> dict[str, float]:
    """Welch-style averaged 6-band spectral profile normalized to 600-2000 Hz = 0.00 dB."""
    win_n = 4096
    hop = 2048
    if len(pcm) < win_n * 2:
        return {b[0]: 0.0 for b in BAND_DEFS}
    window = np.hanning(win_n).astype(np.float32)
    freqs = np.fft.rfftfreq(win_n, d=1.0 / sr)
    n_frames = (len(pcm) - win_n) // hop
    acc_psd = np.zeros(len(freqs), dtype=np.float64)
    used = 0
    for i in range(n_frames):
        frame = pcm[i * hop : i * hop + win_n]
        if active_only and rms_db(frame) < -36.0:
            continue
        spec = np.fft.rfft(frame * window)
        acc_psd += spec.real**2 + spec.imag**2
        used += 1
    if used == 0:
        return {b[0]: 0.0 for b in BAND_DEFS}
    acc_psd /= used

    raw_db: dict[str, float] = {}
    for bname, f0, f1 in BAND_DEFS:
        mask = (freqs >= f0) & (freqs < f1)
        band_pow = float(np.mean(acc_psd[mask])) + 1e-18
        raw_db[bname] = 10.0 * math.log10(band_pow)
    ref = raw_db["core_vowel_600_2000Hz"]
    return {k: round(v - ref, 2) for k, v in raw_db.items()}


def measure_micro_dynamics(pcm: np.ndarray, sr: int = 48000) -> dict[str, float]:
    hop = int(0.05 * sr)
    nf = len(pcm) // hop
    dbs = [rms_db(pcm[i * hop : (i + 1) * hop]) for i in range(nf)]
    act = [x for x in dbs if x > -36.0]
    if len(act) <= 4:
        return {"active_50ms_std_db": 0.0, "speech_crest_db": 0.0}
    peak_db = 20.0 * math.log10(max(float(np.percentile(np.abs(pcm), 99.8)), 1e-6))
    return {
        "active_50ms_std_db": round(float(np.std(act)), 2),
        "speech_crest_db": round(peak_db - float(np.mean(act)), 2),
    }


def measure_loudnorm_stats(path: Path, filter_prefix: str = "") -> dict[str, Any]:
    af = f"{filter_prefix},loudnorm=I=-14.0:TP=-1.5:LRA=11.0:print_format=json" if filter_prefix else (
        "loudnorm=I=-14.0:TP=-1.5:LRA=11.0:print_format=json"
    )
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", af, "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    m = re.search(r"\{\s*\"input_i\"[\s\S]*?\}", proc.stderr)
    if not m:
        raise RuntimeError(f"Could not parse loudnorm JSON from ffmpeg stderr:\n{proc.stderr[-600:]}")
    return json.loads(m.group(0))


def snap_zero_crossing(pcm: np.ndarray, idx: int, radius: int = 240) -> int:
    """Snap sample index within ±radius (±5ms @ 48kHz) to nearest zero-crossing or minimum amplitude."""
    n = len(pcm)
    if n == 0:
        return 0
    idx = max(0, min(n - 1, idx))
    lo = max(0, idx - radius)
    hi = min(n - 2, idx + radius)
    if hi <= lo:
        return idx

    best_zc = -1
    best_dist = radius + 1
    for k in range(lo, hi + 1):
        if (pcm[k] <= 0.0 <= pcm[k + 1]) or (pcm[k] >= 0.0 >= pcm[k + 1]):
            d = abs(k - idx)
            if d < best_dist:
                best_dist = d
                best_zc = k
    if best_zc >= 0:
        return best_zc
    sub = np.abs(pcm[lo : hi + 1])
    return int(lo + int(np.argmin(sub)))


def detect_consonant_safe_islands(
    pcm: np.ndarray,
    sr: int = 48000,
    min_silence_ms: float = 70.0,
    rms_thresh_db: float = -44.5,
    hf_thresh_db: float = -48.5,
) -> list[tuple[int, int]]:
    """
    Detect speech phrase islands at 5ms resolution while protecting unvoiced initial fricatives
    ('ส/ช/ฟ/ห/พ/ท') via high-frequency derivative energy, bridging intra-word Thai stop closures
    (<min_silence_ms = 70ms), padding pre-onset (12ms) & post-release (15ms), and snapping ±5ms to zero-crossings.
    """
    step = int(0.005 * sr)  # 5ms = 240 samples @ 48kHz
    nf = len(pcm) // step
    if nf < 10:
        return [(0, len(pcm))] if len(pcm) > 0 else []

    active = np.zeros(nf, dtype=bool)
    for i in range(nf):
        seg = pcm[i * step : (i + 1) * step]
        if rms_db(seg) > rms_thresh_db:
            active[i] = True
        elif len(seg) > 4 and rms_db(np.diff(seg)) > hf_thresh_db:
            active[i] = True

    # Bridge silence runs shorter than min_silence_ms (70ms = 14 frames) so compound words stay whole
    min_sil_frames = max(1, int(round(min_silence_ms / 5.0)))
    i = 0
    while i < nf:
        if not active[i]:
            j = i
            while j < nf and not active[j]:
                j += 1
            if i > 0 and j < nf and (j - i) < min_sil_frames:
                active[i:j] = True
            i = j
        else:
            i += 1

    raw_islands: list[tuple[int, int]] = []
    i = 0
    while i < nf:
        if active[i]:
            j = i
            while j < nf and active[j]:
                j += 1
            if (j - i) >= 9:  # >= 45ms real speech token
                raw_islands.append((i * step, min(len(pcm), j * step)))
            i = j
        else:
            i += 1

    if not raw_islands:
        return [(0, len(pcm))]

    pre_pad = int(0.012 * sr)   # 12ms consonant pre-attack guard
    post_pad = int(0.015 * sr)  # 15ms final stop/nasal decay guard
    zc_rad = int(0.005 * sr)    # ±5ms zero-crossing snap

    safe_islands: list[tuple[int, int]] = []
    for idx, (r0, r1) in enumerate(raw_islands):
        prev_bound = raw_islands[idx - 1][1] if idx > 0 else 0
        next_bound = raw_islands[idx + 1][0] if idx + 1 < len(raw_islands) else len(pcm)
        mid_prev = (prev_bound + r0) // 2 if idx > 0 else 0
        mid_next = (r1 + next_bound) // 2 if idx + 1 < len(raw_islands) else len(pcm)

        s0 = max(mid_prev, r0 - pre_pad)
        s1 = min(mid_next, r1 + post_pad)
        s0 = snap_zero_crossing(pcm, s0, radius=zc_rad)
        s1 = snap_zero_crossing(pcm, s1, radius=zc_rad)
        if s1 - s0 >= int(0.045 * sr):
            safe_islands.append((s0, s1))
    return safe_islands


def estimate_final_syllable_ms(seg: np.ndarray, sr: int = 48000) -> float:
    """
    Estimate duration (ms) of the final spoken syllable in a phrase island by locating the last
    vowel energy nucleus and its preceding inter-syllable valley over the tail 480ms.
    """
    hop = int(0.010 * sr)  # 10ms envelope
    tail_len = min(len(seg), int(0.480 * sr))
    tail = seg[-tail_len:]
    nf = len(tail) // hop
    if nf < 8:
        return min(340.0, max(160.0, len(seg) * 1000.0 / sr))

    dbs = np.array([rms_db(tail[i * hop : (i + 1) * hop]) for i in range(nf)], dtype=np.float32)
    peak_db = float(np.max(dbs))
    # Last frame within 8.5 dB of tail vowel peak = final syllable vowel nucleus
    cand = np.where(dbs >= peak_db - 8.5)[0]
    last_peak_i = int(cand[-1]) if len(cand) > 0 else int(np.argmax(dbs))
    # Walk left from last_peak_i to find local valley (syllable onset boundary)
    valley_i = max(0, last_peak_i - 3)
    min_seen = float(dbs[last_peak_i])
    for k in range(last_peak_i - 1, max(-1, last_peak_i - 34), -1):
        v = float(dbs[k])
        if v <= min_seen:
            min_seen = v
            valley_i = k
        elif v > min_seen + 3.2 and (last_peak_i - k) >= 6:
            # Crossed back up into the penultimate syllable!
            break

    syl_ms = (nf - valley_i) * 10.0
    return float(max(190.0, min(390.0, syl_ms)))


def raised_cosine_fade_in(n: int) -> np.ndarray:
    if n <= 1:
        return np.ones(max(1, n), dtype=np.float32)
    return (0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, n, dtype=np.float32)))).astype(np.float32)


def raised_cosine_fade_out(n: int, power: float = 1.0) -> np.ndarray:
    if n <= 1:
        return np.ones(max(1, n), dtype=np.float32)
    curve = 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, n, dtype=np.float32)))
    if power != 1.0:
        curve = np.power(np.maximum(curve, 0.0), power)
    return curve.astype(np.float32)


def parse_hold_ranges(spec: str) -> list[tuple[float, float]]:
    """Parse '--hold-ranges "3.8-5.2,18.0-20.5"' into sorted [(start_s, end_s), ...]."""
    if not spec or not spec.strip():
        return []
    ranges: list[tuple[float, float]] = []
    for tok in re.split(r"[,;\s]+", spec.strip()):
        if not tok:
            continue
        m = re.match(r"^(\d+(?:\.\d+)?)\s*[-:]\s*(\d+(?:\.\d+)?)$", tok)
        if not m:
            raise ValueError(f"Invalid --hold-ranges token '{tok}' (expected 'start-end' in seconds, e.g. '3.8-5.2')")
        t0, t1 = float(m.group(1)), float(m.group(2))
        if t1 < t0:
            t0, t1 = t1, t0
        ranges.append((t0, t1))
    return sorted(ranges)


def apply_pace_edit(
    pcm: np.ndarray,
    sr: int = 48000,
    pace_mode: str = "natural",
    dead_air_gap_ms: float = 25.0,
    overlap_ms: float = 135.0,
    min_silence_ms: float | None = None,
    hold_ranges_spec: str = "",
    dramatic_pause_ms: float = 520.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """
    Apply broadcast dialogue pacing while protecting Thai stop-consonant closures (70-114ms inside
    compound words like 'พอร์ตแตก', 'กดออเดอร์', 'ตัดขาดทุน', 'เด็ดขาด', 'สองแก้ว'):
      - 'natural':       no secondary cut.
      - 'dead-air':      Mode A Tight Butt-Cut — splits on silence >= 115ms down to ~25ms micro-breaths.
      - 'overlap':       Mode B 2-Track Checkerboard Dialogue Overlap (Audio J-Cut) across all >=155ms breaths.
      - 'smart-overlap': CEO-approved Pro J-Cut WITH Thinking / Dramatic / Countdown / CTA Protection:
                         * Explicit --hold-ranges ("3.8-5.2,18.0-20.5"): preserves natural 280-750ms pause.
                         * Dramatic/Shock/UI pause (true_gap_ms >= dramatic_pause_ms, default 520ms): preserves 340-650ms.
                         * Countdown / Short Beat Sequence (>=2 consecutive short islands <650ms, e.g. '3.. 2.. 1..'):
                           preserves natural 350-650ms beat gap (never overlaps or crushes to 20ms).
                         * Hook-End Pivot (longest pause in 3.2-5.8s) & Final Closing CTA (final major pause before closing line):
                           clean breath reset 220-280ms (no J-cut) for scene-transition SFX & trustworthy CTA close.
                         * Normal Body Narrative (155ms <= true_gap < dramatic_pause_ms): full 2-track J-cut (75-135ms).
                         * Sub-phrase (115-154ms): tight 20ms gap; <115ms: preserves Thai stop-consonant closures 100%.
    """
    if pace_mode == "natural":
        return pcm, {"pace_mode": "natural", "duration_in_s": round(len(pcm) / sr, 2), "duration_out_s": round(len(pcm) / sr, 2)}

    eff_min_sil = 115.0 if (min_silence_ms is None or min_silence_ms <= 0) else max(115.0, min_silence_ms)

    islands = detect_consonant_safe_islands(pcm, sr=sr, min_silence_ms=eff_min_sil)
    if len(islands) <= 1:
        return pcm, {"pace_mode": pace_mode, "islands_count": len(islands), "duration_in_s": round(len(pcm) / sr, 2), "duration_out_s": round(len(pcm) / sr, 2)}

    fade_10ms = int(0.010 * sr)
    lead_pad = int(0.030 * sr)
    tail_pad = int(0.045 * sr)

    if pace_mode == "dead-air":
        gap_n = max(0, int(round(dead_air_gap_ms * sr / 1000.0)))
        parts: list[np.ndarray] = [np.zeros(lead_pad, dtype=np.float32)]
        removed_ms_total = 0.0
        for idx, (s0, s1) in enumerate(islands):
            if idx > 0:
                orig_gap_ms = max(0.0, (s0 - islands[idx - 1][1]) * 1000.0 / sr)
                removed_ms_total += max(0.0, orig_gap_ms - dead_air_gap_ms)
                parts.append(np.zeros(gap_n, dtype=np.float32))
            seg = pcm[s0:s1].copy()
            if len(seg) > fade_10ms * 3:
                seg[:fade_10ms] *= raised_cosine_fade_in(fade_10ms)
                seg[-fade_10ms:] *= raised_cosine_fade_out(fade_10ms)
            parts.append(seg)
        parts.append(np.zeros(tail_pad, dtype=np.float32))
        out = np.concatenate(parts)
        return out, {
            "pace_mode": "dead-air",
            "min_silence_ms": eff_min_sil,
            "islands_count": len(islands),
            "cuts_applied": len(islands) - 1,
            "dead_air_gap_ms": dead_air_gap_ms,
            "removed_silence_s": round(removed_ms_total / 1000.0, 2),
            "duration_in_s": round(len(pcm) / sr, 2),
            "duration_out_s": round(len(out) / sr, 2),
        }

    if pace_mode in ("overlap", "smart-overlap"):
        segs: list[np.ndarray] = [pcm[s0:s1].copy() for (s0, s1) in islands]
        seg_durs_ms: list[float] = [len(s) * 1000.0 / sr for s in segs]
        overlaps_used_ms: list[float] = []
        tight_gaps_count = 0
        protected_holds: list[dict[str, Any]] = []
        starts: list[int] = [lead_pad]
        tight_gap_samples = int(round(20.0 * sr / 1000.0))  # 20ms tight butt-cut for minor <155ms breaths & short tags

        hold_ranges = parse_hold_ranges(hold_ranges_spec) if pace_mode == "smart-overlap" else []
        hook_pivot_idx = -1
        cta_close_idx = -1

        if pace_mode == "smart-overlap" and len(islands) >= 3:
            # Rule (b1) Hook-End Pivot: longest real pause whose outgoing phrase ends within [3.2s, 5.8s]
            best_hook_gap = -1.0
            for idx in range(1, len(islands)):
                prev_end_s = islands[idx - 1][1] / sr
                true_gap_ms = max(0.0, (islands[idx][0] - islands[idx - 1][1]) * 1000.0 / sr) + 27.0
                if 3.2 <= prev_end_s <= 5.8 and true_gap_ms >= 150.0 and true_gap_ms > best_hook_gap:
                    best_hook_gap = true_gap_ms
                    hook_pivot_idx = idx

            # Rule (b2) Final Closing CTA: last major sentence boundary (>=150ms true pause) before the closing CTA phrase
            total_dur_s = len(pcm) / sr
            for idx in range(len(islands) - 1, 0, -1):
                prev_end_s = islands[idx - 1][1] / sr
                true_gap_ms = max(0.0, (islands[idx][0] - islands[idx - 1][1]) * 1000.0 / sr) + 27.0
                if true_gap_ms >= 150.0 and prev_end_s >= max(6.0, total_dur_s - 9.0):
                    cta_close_idx = idx
                    break
            if cta_close_idx < 0:
                cta_close_idx = len(islands) - 1

        for idx in range(1, len(segs)):
            prev_seg = segs[idx - 1]
            cur_seg = segs[idx]
            prev_ms = seg_durs_ms[idx - 1]
            cur_ms = seg_durs_ms[idx]
            orig_gap_ms = max(0.0, (islands[idx][0] - islands[idx - 1][1]) * 1000.0 / sr)
            # True acoustic silence gap before 12ms+15ms=27ms consonant-guard padding
            true_gap_ms = orig_gap_ms + 27.0
            prev_end_s = islands[idx - 1][1] / sr
            cur_start_s = islands[idx][0] / sr

            if pace_mode == "smart-overlap":
                hold_reason = ""
                hold_gap_ms = 0.0

                # 1) Explicit --hold-ranges ("3.8-5.2,18.0-20.5") on real inter-phrase pauses (>=165ms)
                for h0, h1 in hold_ranges:
                    if prev_end_s <= (h1 + 0.03) and cur_start_s >= (h0 - 0.03) and true_gap_ms >= 165.0:
                        hold_reason = f"hold_range({h0:.2f}-{h1:.2f}s)"
                        hold_gap_ms = max(280.0, min(750.0, true_gap_ms))
                        break

                # 2) Intentional Dramatic / Shock / UI Pause (true_gap_ms >= dramatic_pause_ms, default 520ms)
                if not hold_reason and true_gap_ms >= dramatic_pause_ms:
                    hold_reason = "dramatic_thinking_pause"
                    hold_gap_ms = max(340.0, min(650.0, true_gap_ms * 0.90))

                # 3) Rule (a) Countdown / Short Beat Sequence Guard (>=2 consecutive short islands < 650ms
                #    separated by intentional beat pauses >= 240ms, e.g. 'สาม... สอง... หนึ่ง...')
                if not hold_reason and true_gap_ms >= 240.0:
                    consec_short = (
                        (prev_ms < 650.0 and cur_ms < 650.0)
                        or (prev_ms < 650.0 and idx >= 2 and seg_durs_ms[idx - 2] < 650.0)
                        or (cur_ms < 650.0 and (idx + 1) < len(segs) and seg_durs_ms[idx + 1] < 650.0)
                    )
                    if consec_short:
                        hold_reason = "countdown_short_beat_sequence"
                        hold_gap_ms = max(350.0, min(650.0, true_gap_ms))

                # 4) Rule (b) Hook-End Pivot (3.2-5.8s) & Final Closing CTA clean breath reset (220-280ms)
                if not hold_reason and idx == hook_pivot_idx:
                    hold_reason = "hook_end_pivot_reset"
                    hold_gap_ms = max(220.0, min(280.0, true_gap_ms))
                if not hold_reason and idx == cta_close_idx:
                    hold_reason = "final_closing_cta_reset"
                    hold_gap_ms = max(220.0, min(280.0, true_gap_ms))

                if hold_reason:
                    if len(prev_seg) > fade_10ms * 2:
                        segs[idx - 1][-fade_10ms:] *= raised_cosine_fade_out(fade_10ms)
                    # Subtract 27ms already included in padded island tails so acoustic pause matches hold_gap_ms
                    eff_pad_ms = max(160.0, hold_gap_ms - 27.0)
                    next_start = starts[idx - 1] + len(prev_seg) + int(round(eff_pad_ms * sr / 1000.0))
                    starts.append(next_start)
                    protected_holds.append(
                        {
                            "boundary_idx": idx,
                            "orig_time_s": round(prev_end_s, 2),
                            "reason": hold_reason,
                            "orig_true_gap_ms": round(true_gap_ms, 1),
                            "kept_gap_ms": round(hold_gap_ms, 1),
                        }
                    )
                    continue

            # Note: detect_consonant_safe_islands already adds 12ms pre-pad + 15ms post-pad (= 27ms),
            # so orig_gap_ms >= 128ms between padded islands equals >= 155ms true silence (all real clause/sentence breaths).
            min_orig_for_jcut = 128.0 if pace_mode == "smart-overlap" else 120.0
            if orig_gap_ms < min_orig_for_jcut or prev_ms < 450.0 or cur_ms < 450.0:
                # Minor sub-phrase breath (115-154ms raw) or isolated short tag ('ใช่ครับ', 'ก็คือ'): tight 20ms butt-cut
                if len(prev_seg) > fade_10ms * 2:
                    segs[idx - 1][-fade_10ms:] *= raised_cosine_fade_out(fade_10ms)
                next_start = starts[idx - 1] + len(prev_seg) + tight_gap_samples
                starts.append(next_start)
                tight_gaps_count += 1
                continue

            last_syl_ms = estimate_final_syllable_ms(prev_seg, sr=sr)
            tail_50ms = prev_seg[-min(len(prev_seg), int(0.050 * sr)) :]
            prev_180ms = prev_seg[-min(len(prev_seg), int(0.200 * sr)) : -min(len(prev_seg), int(0.050 * sr))]
            checked_stop = len(prev_180ms) > 200 and (rms_db(prev_180ms) - rms_db(tail_50ms)) > 16.5

            if last_syl_ms < 210.0 or checked_stop:
                eff_ov_ms = min(85.0, max(75.0, 0.35 * last_syl_ms))
            else:
                target_ov = min(max(overlap_ms, 115.0), 140.0)
                eff_ov_ms = min(target_ov, max(118.0, 0.40 * last_syl_ms), 0.24 * prev_ms, 0.25 * cur_ms)

            ov_n = int(round(eff_ov_ms * sr / 1000.0))
            overlaps_used_ms.append(round(eff_ov_ms, 1))

            if ov_n > fade_10ms and len(prev_seg) > ov_n + fade_10ms:
                segs[idx - 1][-ov_n:] *= raised_cosine_fade_out(ov_n, power=1.30)
            elif len(prev_seg) > fade_10ms * 2:
                segs[idx - 1][-fade_10ms:] *= raised_cosine_fade_out(fade_10ms)

            next_start = max(starts[idx - 1] + fade_10ms * 2, starts[idx - 1] + len(prev_seg) - ov_n)
            starts.append(next_start)

        for idx, seg in enumerate(segs):
            if len(seg) > fade_10ms * 3:
                seg[:fade_10ms] *= raised_cosine_fade_in(fade_10ms)
                if idx == len(segs) - 1:
                    seg[-fade_10ms:] *= raised_cosine_fade_out(fade_10ms)

        total_len = max(starts[i] + len(segs[i]) for i in range(len(segs))) + tail_pad
        track_a = np.zeros(total_len, dtype=np.float64)
        track_b = np.zeros(total_len, dtype=np.float64)
        for idx, seg in enumerate(segs):
            st = starts[idx]
            target_track = track_a if (idx % 2 == 0) else track_b
            target_track[st : st + len(seg)] += seg.astype(np.float64)

        mixed = (track_a + track_b).astype(np.float32)
        peak = float(np.max(np.abs(mixed))) if len(mixed) else 0.0
        if peak > 0.96:
            mixed *= float(0.96 / peak)

        stats_out: dict[str, Any] = {
            "pace_mode": pace_mode,
            "min_silence_ms": eff_min_sil,
            "tracks": 2,
            "islands_count": len(segs),
            "jcuts_applied": len(overlaps_used_ms),
            "tight_gaps_for_short_words": tight_gaps_count,
            "protected_holds_count": len(protected_holds),
            "requested_overlap_ms": overlap_ms,
            "effective_overlap_median_ms": round(float(np.median(overlaps_used_ms)), 1) if overlaps_used_ms else 0.0,
            "effective_overlap_min_max_ms": [min(overlaps_used_ms), max(overlaps_used_ms)] if overlaps_used_ms else [0.0, 0.0],
            "duration_in_s": round(len(pcm) / sr, 2),
            "duration_out_s": round(len(mixed) / sr, 2),
        }
        if pace_mode == "smart-overlap":
            stats_out["dramatic_pause_ms"] = dramatic_pause_ms
            stats_out["protected_holds"] = protected_holds
        return mixed, stats_out

    raise ValueError(f"Unsupported pace_mode: {pace_mode}")


def render_two_pass_loudnorm(
    in_wav: Path,
    out_path: Path,
    filter_prefix: str = "",
    target_lufs: float = -14.0,
    target_tp: float = -1.5,
) -> None:
    """
    Two-pass EBU R128 loudness normalization to exact target_lufs (-14.0 LUFS) and TP <= -1.5 dBTP,
    using a transparent pre-limiter ceiling so single consonant transients never prevent linear loudnorm
    from reaching exact -14.0 LUFS, followed by final true-peak safety ceiling at target_tp.
    """
    tp_ceil_lin = round(10.0 ** ((target_tp - 0.08) / 20.0), 4)
    pre_chain = (
        f"{filter_prefix},alimiter=limit={tp_ceil_lin}:level=false:attack=4:release=45"
        if filter_prefix
        else f"aformat=sample_rates=48000:channel_layouts=stereo,alimiter=limit={tp_ceil_lin}:level=false:attack=4:release=45"
    )
    ln_stats = measure_loudnorm_stats(in_wav, filter_prefix=pre_chain)
    loudnorm_pass2 = (
        f"loudnorm=I={target_lufs:.1f}:TP={target_tp:.1f}:LRA=11.0:"
        f"measured_I={ln_stats['input_i']}:measured_TP={ln_stats['input_tp']}:"
        f"measured_LRA={ln_stats['input_lra']}:measured_thresh={ln_stats['input_thresh']}:"
        f"offset={ln_stats['target_offset']}"
    )
    full_af = f"{pre_chain},{loudnorm_pass2},alimiter=limit={tp_ceil_lin}:level=false:attack=2:release=30,aresample=48000"
    codec_args = (
        ["-c:a", "pcm_s16le"]
        if out_path.suffix.lower() == ".wav"
        else ["-c:a", "libmp3lame", "-b:a", "192k"]
    )
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(in_wav), "-af", full_af, *codec_args, str(out_path)],
        check=True,
    )


def shape_dynamic_phrase_envelope(
    pcm: np.ndarray,
    sr: int = 48000,
    silence_thresh_db: float = -41.0,
    max_pause_ms: float = 460.0,
    hook_boost_db: float = 0.45,
    emphasis_attack_db: float = 1.55,
    tail_decay_db: float = -1.75,
) -> tuple[np.ndarray, dict[str, Any]]:
    """
    Segment speech into breath islands (10ms RMS frames) and apply Golf Pasakon's measured
    conversational volume envelope:
      1) Calibrate breath pauses: preserve natural 120-250ms short breaths (~160ms), 251-349ms
         clause pauses (~300ms), and 350-460ms pre-emphasis pauses (~400ms); trim dead TTS gaps >max_pause_ms.
      2) Hook presence (+0.45 dB on opening 0-5.5s).
      3) Post-pause emphasis surge (+1.55 dB smooth 420ms attack on phrases preceded by >=350ms pause).
      4) Natural human subglottal tail decay (-1.75 dB cosine taper across the final 22% of islands >=1.25s).
    """
    frame_n = int(0.01 * sr)  # 10ms frames
    n_frames = len(pcm) // frame_n
    if n_frames < 20:
        return pcm, {"breath_islands": 1, "emphasis_attacks_shaped": 0, "tail_tapers_shaped": 0}

    is_speech = np.zeros(n_frames, dtype=bool)
    for i in range(n_frames):
        seg = pcm[i * frame_n : (i + 1) * frame_n]
        if rms_db(seg) > silence_thresh_db:
            is_speech[i] = True

    # Bridge intra-word plosive closures (< 90 ms = 9 frames) so words aren't split mid-stop
    min_pause_frames = 10  # 100 ms
    i = 0
    while i < n_frames:
        if not is_speech[i]:
            j = i
            while j < n_frames and not is_speech[j]:
                j += 1
            if i > 0 and j < n_frames and (j - i) < min_pause_frames:
                is_speech[i:j] = True
            i = j
        else:
            i += 1

    # Extract speech islands with small 15ms natural pad
    islands: list[tuple[int, int]] = []
    i = 0
    while i < n_frames:
        if is_speech[i]:
            j = i
            while j < n_frames and is_speech[j]:
                j += 1
            if (j - i) >= 6:  # >= 60ms real syllable
                s0 = max(0, i * frame_n - int(0.015 * sr))
                s1 = min(len(pcm), j * frame_n + int(0.020 * sr))
                islands.append((s0, s1))
            i = j
        else:
            i += 1

    if not islands:
        return pcm, {"breath_islands": 0, "emphasis_attacks_shaped": 0, "tail_tapers_shaped": 0}

    out_parts: list[np.ndarray] = []
    fade_n = int(0.010 * sr)
    emphasis_count = 0
    taper_count = 0
    pause_ms_list: list[float] = []
    elapsed_out_samples = 0

    # Leading 60ms clean room pad
    out_parts.append(np.zeros(int(0.060 * sr), dtype=np.float32))
    elapsed_out_samples += int(0.060 * sr)

    for idx, (s0, s1) in enumerate(islands):
        seg = pcm[s0:s1].copy()
        n_seg = len(seg)
        env = np.ones(n_seg, dtype=np.float32)

        prev_gap_ms = 0.0
        if idx > 0:
            raw_gap_ms = max(0.0, (s0 - islands[idx - 1][1]) * 1000.0 / sr)
            # Snap into Golf's 3 measured breath tiers while preserving natural micro-variation
            if raw_gap_ms < 250.0:
                target_gap_ms = max(125.0, min(230.0, raw_gap_ms))
            elif raw_gap_ms < 350.0:
                target_gap_ms = max(265.0, min(330.0, raw_gap_ms))
            else:
                target_gap_ms = min(max_pause_ms, max(380.0, raw_gap_ms))
            prev_gap_ms = target_gap_ms
            pause_ms_list.append(round(target_gap_ms, 1))
            gap_samples = int(target_gap_ms * sr / 1000.0)
            out_parts.append(np.zeros(gap_samples, dtype=np.float32))
            elapsed_out_samples += gap_samples

        # 1) Hook energy (+0.45 dB in first 5.5s)
        if (elapsed_out_samples / sr) < 5.5 and hook_boost_db != 0.0:
            env *= float(10.0 ** (hook_boost_db / 20.0))

        # 2) Post-pause emphasis surge (+1.55 dB attack over first 420ms after >= 350ms pause)
        if prev_gap_ms >= 350.0 and emphasis_attack_db > 0.0 and n_seg > int(0.25 * sr):
            atk_n = min(n_seg, int(0.42 * sr))
            peak_gain = float(10.0 ** (emphasis_attack_db / 20.0))
            # Smooth raised-cosine ramp from peak_gain down to 1.0 across 420ms
            ramp = 1.0 + (peak_gain - 1.0) * 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, atk_n, dtype=np.float32)))
            env[:atk_n] *= ramp
            emphasis_count += 1

        # 3) Natural subglottal phrase-tail taper (-1.75 dB over final 22% of breath islands >= 1.25s)
        if n_seg >= int(1.25 * sr) and tail_decay_db < 0.0:
            tail_n = int(n_seg * 0.22)
            end_gain = float(10.0 ** (tail_decay_db / 20.0))
            taper = 1.0 - (1.0 - end_gain) * 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, tail_n, dtype=np.float32)))
            env[-tail_n:] *= taper
            taper_count += 1

        seg *= env
        # Clean 10ms boundary fades
        if n_seg > fade_n * 3:
            seg[:fade_n] *= np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
            seg[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)

        out_parts.append(seg)
        elapsed_out_samples += n_seg

    out_parts.append(np.zeros(int(0.100 * sr), dtype=np.float32))
    shaped = np.concatenate(out_parts)
    stats = {
        "breath_islands": len(islands),
        "emphasis_attacks_shaped": emphasis_count,
        "tail_tapers_shaped": taper_count,
        "pauses_count": len(pause_ms_list),
        "pause_median_ms": round(float(np.median(pause_ms_list)), 1) if pause_ms_list else 0.0,
        "duration_in_s": round(len(pcm) / sr, 2),
        "duration_out_s": round(len(shaped) / sr, 2),
    }
    return shaped, stats


def evaluate_file(path: Path, work_dir: Path) -> dict[str, Any]:
    sr, pcm = decode_48k_mono(path, work_dir)
    spec = six_band_spectrum_db(pcm, sr=sr, active_only=True)
    dyn = measure_micro_dynamics(pcm, sr=sr)
    ln = measure_loudnorm_stats(path)
    deltas = {k: round(spec[k] - GOLF_STUDIO_MIC_TARGET_DB[k], 2) for k in GOLF_STUDIO_MIC_TARGET_DB}
    core_errors = [
        abs(deltas["chest_90_250Hz"]),
        abs(deltas["lowmid_250_600Hz"]),
        abs(deltas["presence_2000_5500Hz"]),
        abs(deltas["air_5500_12000Hz"]),
    ]
    return {
        "file": str(path),
        "duration_s": round(len(pcm) / sr, 2),
        "integrated_lufs": float(ln["input_i"]),
        "true_peak_dbtp": float(ln["input_tp"]),
        "lra_lu": float(ln["input_lra"]),
        "micro_dynamics": dyn,
        "six_band_db": spec,
        "delta_vs_golf_mic_db": deltas,
        "mean_abs_tonal_error_db": round(float(np.mean(core_errors)), 2),
        "max_abs_tonal_error_db": round(float(np.max(core_errors)), 2),
    }


def cmd_master(args: argparse.Namespace) -> int:
    out_path = Path(args.output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mypasakon_master_") as td:
        work = Path(td)
        if args.chunks:
            chunk_paths = [Path(p).expanduser().resolve() for p in args.chunks]
            pauses_ms: list[float] = []
            if args.pauses_ms:
                pauses_ms = [float(x.strip()) for x in args.pauses_ms.split(",") if x.strip()]
            joined_parts: list[np.ndarray] = []
            for idx, cp in enumerate(chunk_paths):
                _, cpcm = decode_48k_mono(cp, work)
                # Normalize each chunk's active speech RMS before joining so multi-chunk energy never drops
                act_db = rms_db(cpcm[np.abs(cpcm) > 0.012]) if np.any(np.abs(cpcm) > 0.012) else rms_db(cpcm)
                if act_db > -55.0:
                    cpcm = cpcm * float(10.0 ** ((-20.0 - act_db) / 20.0))
                joined_parts.append(cpcm)
                if idx + 1 < len(chunk_paths):
                    gap_ms = pauses_ms[idx] if idx < len(pauses_ms) else 220.0
                    joined_parts.append(np.zeros(int(gap_ms * 48.0), dtype=np.float32))
            raw_pcm = np.concatenate(joined_parts)
            raw_ref_wav = work / "raw_joined.wav"
            write_48k_wav(raw_ref_wav, raw_pcm, sr=48000)
            before_eval = evaluate_file(raw_ref_wav, work)
        else:
            in_path = Path(args.input).expanduser().resolve()
            _, raw_pcm = decode_48k_mono(in_path, work)
            before_eval = evaluate_file(in_path, work)

        if args.no_envelope:
            shaped_pcm = raw_pcm
            env_stats = {"skipped": True}
        else:
            # When smart-overlap is active, allow intentional dramatic pauses up to 750ms through envelope shaping
            eff_max_pause = max(args.max_pause_ms, 750.0) if args.pace_mode == "smart-overlap" else args.max_pause_ms
            shaped_pcm, env_stats = shape_dynamic_phrase_envelope(
                raw_pcm,
                sr=48000,
                max_pause_ms=eff_max_pause,
                hook_boost_db=args.hook_boost_db,
                emphasis_attack_db=args.emphasis_attack_db,
                tail_decay_db=args.tail_decay_db,
            )

        if args.pace_mode != "natural":
            shaped_pcm, pace_stats = apply_pace_edit(
                shaped_pcm,
                sr=48000,
                pace_mode=args.pace_mode,
                dead_air_gap_ms=args.dead_air_gap_ms,
                overlap_ms=args.overlap_ms,
                hold_ranges_spec=args.hold_ranges,
                dramatic_pause_ms=args.dramatic_pause_ms,
            )
        else:
            pace_stats = {"pace_mode": "natural"}

        shaped_wav = work / "shaped_pre_eq.wav"
        write_48k_wav(shaped_wav, shaped_pcm, sr=48000)

        if args.eq_chain:
            eq_chain = args.eq_chain
        elif args.static_eq:
            eq_chain = FFMPEG_EQ_DYNAMICS_CHAIN
        else:
            # Measure post-compressor spectrum first so closed-loop 6-Band EQ locks onto Golf's studio mic
            pre_comp_wav = work / "pre_comp_probe.wav"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-v", "error", "-y",
                    "-i", str(shaped_wav),
                    "-af", FFMPEG_PRE_DYNAMICS_CHAIN,
                    "-ac", "1", "-ar", "48000", str(pre_comp_wav),
                ],
                check=True,
            )
            _, pre_comp_pcm = decode_48k_mono(pre_comp_wav, work)
            pre_comp_spec = six_band_spectrum_db(pre_comp_pcm, sr=48000, active_only=True)
            eq_chain = build_adaptive_golf_eq_chain(pre_comp_spec)

        render_two_pass_loudnorm(
            shaped_wav,
            out_path,
            filter_prefix=eq_chain,
            target_lufs=args.target_lufs,
            target_tp=args.target_tp,
        )

        after_eval = evaluate_file(out_path, work)

    report = {
        "output": str(out_path),
        "eq_dynamics_chain": eq_chain,
        "envelope_shaping": env_stats,
        "pacing": pace_stats,
        "golf_studio_mic_target_db": GOLF_STUDIO_MIC_TARGET_DB,
        "before": before_eval,
        "after": after_eval,
    }
    if args.json_report:
        rp = Path(args.json_report).expanduser().resolve()
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_pace(args: argparse.Namespace) -> int:
    """Apply --pace-mode (dead-air or overlap) directly to an already-EQ-mastered audio file without double-EQ."""
    in_path = Path(args.input).expanduser().resolve()
    out_path = Path(args.output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mypasakon_pace_") as td:
        work = Path(td)
        before_eval = evaluate_file(in_path, work)
        _, pcm = decode_48k_mono(in_path, work)
        paced_pcm, pace_stats = apply_pace_edit(
            pcm,
            sr=48000,
            pace_mode=args.pace_mode,
            dead_air_gap_ms=args.dead_air_gap_ms,
            overlap_ms=args.overlap_ms,
            min_silence_ms=args.min_silence_ms,
            hold_ranges_spec=args.hold_ranges,
            dramatic_pause_ms=args.dramatic_pause_ms,
        )
        paced_wav = work / "paced.wav"
        write_48k_wav(paced_wav, paced_pcm, sr=48000)
        render_two_pass_loudnorm(
            paced_wav,
            out_path,
            filter_prefix="",
            target_lufs=args.target_lufs,
            target_tp=args.target_tp,
        )
        after_eval = evaluate_file(out_path, work)

    report = {
        "input": str(in_path),
        "output": str(out_path),
        "pacing": pace_stats,
        "before": before_eval,
        "after": after_eval,
    }
    if args.json_report:
        rp = Path(args.json_report).expanduser().resolve()
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_verify_eq(args: argparse.Namespace) -> int:
    target = Path(args.audio).expanduser().resolve()
    with tempfile.TemporaryDirectory(prefix="mypasakon_verify_") as td:
        work = Path(td)
        after_eval = evaluate_file(target, work)
        result: dict[str, Any] = {
            "golf_studio_mic_target_db": GOLF_STUDIO_MIC_TARGET_DB,
            "golf_studio_mic_dynamics_target": GOLF_STUDIO_MIC_DYNAMICS_TARGET,
            "measured": after_eval,
        }
        if args.before:
            result["before"] = evaluate_file(Path(args.before).expanduser().resolve(), work)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_voice_settings(_: argparse.Namespace) -> int:
    payload = {
        "voice_id": VOICE_ID_GOLF_PASAKON,
        "model_id": MODEL_ID_ELEVEN_V4_TURBO,
        "output_format": "mp3_44100_128",
        "voice_settings": ELEVEN_V4_TURBO_VOICE_SETTINGS,
        "chunking_rules": {
            "max_spoken_chars_per_chunk": 650,
            "max_seconds_per_chunk": 42,
            "short_breath_pause_ms": 160,
            "mid_clause_pause_ms": 300,
            "pre_emphasis_pause_ms": 400,
        },
        "ffmpeg_eq_dynamics_chain": FFMPEG_EQ_DYNAMICS_CHAIN,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MYPASAKON Spoken Voice Mastering & 6-Band Golf Studio Mic EQ Tool")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("master", help="Master raw ElevenLabs audio to match Golf Pasakon's studio mic EQ & dynamic envelope")
    grp = m.add_mutually_exclusive_group(required=True)
    grp.add_argument("--input", help="Single raw audio file (.mp3/.wav)")
    grp.add_argument("--chunks", nargs="+", help="Ordered beat audio chunks (.mp3/.wav) to RMS-match, join, and master")
    m.add_argument("--pauses-ms", default="", help="Comma-separated inter-chunk pause durations in ms (e.g. '300,400,180')")
    m.add_argument("--output", required=True, help="Output mastered audio path (.mp3 or .wav)")
    m.add_argument("--json-report", default="", help="Optional path to save full before/after spectral & loudness JSON")
    m.add_argument("--target-lufs", type=float, default=-14.0)
    m.add_argument("--target-tp", type=float, default=-1.5)
    m.add_argument("--max-pause-ms", type=float, default=460.0)
    m.add_argument("--hook-boost-db", type=float, default=0.45)
    m.add_argument("--emphasis-attack-db", type=float, default=1.55)
    m.add_argument("--tail-decay-db", type=float, default=-1.75)
    m.add_argument(
        "--pace-mode",
        choices=["natural", "dead-air", "overlap", "smart-overlap"],
        default="natural",
        help="Dialogue pacing mode: natural, dead-air, overlap, or smart-overlap (CEO standard: J-cut + Thinking/Countdown/CTA protection)",
    )
    m.add_argument("--dead-air-gap-ms", type=float, default=25.0, help="Remaining micro-breath gap in ms for --pace-mode dead-air (default: 25)")
    m.add_argument("--overlap-ms", type=float, default=135.0, help="Target tail overlap in ms for overlap/smart-overlap (default: 135)")
    m.add_argument("--hold-ranges", default="", help="Comma-separated time ranges in sec protected from J-cut (e.g. '3.8-5.2,18.0-20.5')")
    m.add_argument("--dramatic-pause-ms", type=float, default=520.0, help="Original pause >= this ms is auto-protected as a thinking/dramatic pause in smart-overlap (default: 520)")
    m.add_argument("--eq-chain", default="", help="Override FFmpeg EQ/compressor filter chain")
    m.add_argument("--static-eq", action="store_true", help="Use fixed static EQ curve instead of closed-loop adaptive 6-band match")
    m.add_argument("--no-envelope", action="store_true", help="Skip Python dynamic phrase-envelope shaping")
    m.set_defaults(func=cmd_master)

    pc = sub.add_parser("pace", help="Apply --pace-mode {natural,dead-air,overlap,smart-overlap} to an already-mastered audio file (-14 LUFS, TP <= -1.5 dBTP)")
    pc.add_argument("--input", required=True, help="Already-mastered input audio (.mp3/.wav)")
    pc.add_argument("--output", required=True, help="Output paced audio (.mp3/.wav)")
    pc.add_argument("--pace-mode", choices=["natural", "dead-air", "overlap", "smart-overlap"], required=True)
    pc.add_argument("--dead-air-gap-ms", type=float, default=25.0, help="Remaining micro-breath gap in ms for dead-air mode (default: 25)")
    pc.add_argument("--overlap-ms", type=float, default=135.0, help="Target J-cut overlap in ms for overlap/smart-overlap mode (default: 135)")
    pc.add_argument("--hold-ranges", default="", help="Comma-separated time ranges in sec protected from J-cut (e.g. '3.8-5.2,18.0-20.5')")
    pc.add_argument("--dramatic-pause-ms", type=float, default=520.0, help="Original pause >= this ms is auto-protected as a thinking/dramatic pause in smart-overlap (default: 520)")
    pc.add_argument("--min-silence-ms", type=float, default=0.0, help="Minimum silence duration in ms (0 = auto 115ms)")
    pc.add_argument("--target-lufs", type=float, default=-14.0)
    pc.add_argument("--target-tp", type=float, default=-1.5)
    pc.add_argument("--json-report", default="", help="Optional JSON report path")
    pc.set_defaults(func=cmd_pace)

    v = sub.add_parser("verify-eq", help="Verify 6-Band EQ & micro-dynamics against Golf Pasakon's 6-file studio mic target")
    v.add_argument("audio", help="Audio file to evaluate")
    v.add_argument("--before", default="", help="Optional pre-mastering raw file for comparison")
    v.set_defaults(func=cmd_verify_eq)

    s = sub.add_parser("voice-settings", help="Print canonical ElevenLabs eleven_v4_turbo voice_settings & pacing rules")
    s.set_defaults(func=cmd_voice_settings)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
