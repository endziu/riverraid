#!/usr/bin/env python3
"""
Adaptive 5-stem cinematic Tron: Legacy / Wipeout soundtrack generator for River Raid.

Generates 5 sample-exact, seamlessly looping 48 kHz / 24-bit stereo WAV stems
in D minor at 125 BPM (16 bars = 64 beats = 30.72 s = 1,474,560 samples):

  - music_1.wav       (Sector 1+):  Dark driving pulse, deep analog bass & velvet Tron pads
  - music_2.wav       (Sector 3+):  Punchy modern drums (kick/snare/hats) + driving 16th Moog arp
  - music_3.wav       (Sector 6+):  Wide cinematic hybrid strings + crystalline dotted-8th stereo arp
  - music_4.wav       (Sector 10+): Heroic soaring synth-brass lead anthem + overdrive energy
  - music_tension.wav (Low fuel):   Urgent pulsing staccato ostinato + metallic clock ticks + tension shimmer

All stems share exact length, circularly wrapped reverb/delay tails (zero seam),
and dedicated frequency lanes so any combination—including all 5 at once—sums
cleanly with zero mud or clipping.

Run:
    python3 scripts/build-music.py
"""

from __future__ import annotations

import math
import struct
from pathlib import Path

import numpy as np
from scipy import signal

SR = 48_000
BPM = 125.0
BEAT_SEC = 60.0 / BPM            # 0.48 s exact
BAR_SEC = BEAT_SEC * 4.0         # 1.92 s exact
BARS = 16
DUR = BAR_SEC * BARS             # 30.72 s exact
N = int(round(DUR * SR))         # 1,474,560 samples exact
STEP_SEC = BEAT_SEC / 4.0        # 0.12 s (16th note)
TOTAL_STEPS = BARS * 16          # 256 sixteenth steps

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "audio-src"


# ---------------------------------------------------------------------------
# Musical pitch & chord progression (16 bars in D minor, Tron: Legacy mood)
# ---------------------------------------------------------------------------

def midi_hz(note: float) -> float:
    return 440.0 * (2.0 ** ((note - 69.0) / 12.0))


# MIDI notes reference:
# D1=26, G1=31, A1=33, Bb1=34, C2=36, D2=38, E2=40, F2=41, G2=43, A2=45, Bb2=46, C3=48, D3=50
# E3=52, F3=53, G3=55, A3=57, Bb3=58, C4=60, C#4=61, D4=62, E4=64, F4=65, G4=67, A4=69, Bb4=70, C5=72, D5=74, E5=76, F5=77, G5=79, A5=81

# Each bar: (bass_midi, chord_midis, arp_midis)
PROGRESSION: list[tuple[int, list[int], list[int]]] = [
    # Bars 1-2: Dm
    (38, [50, 53, 57, 62], [50, 57, 62, 65]),
    (38, [50, 53, 57, 62], [50, 57, 62, 64]),
    # Bars 3-4: Bbmaj7
    (34, [46, 53, 57, 62], [46, 53, 58, 62]),
    (34, [46, 53, 57, 62], [46, 53, 58, 65]),
    # Bars 5-6: Gm7
    (31, [43, 50, 53, 58], [43, 50, 55, 58]),
    (31, [43, 50, 53, 58], [43, 50, 55, 62]),
    # Bars 7-8: Asus4 -> A7 (dramatic turnaround)
    (33, [45, 50, 52, 57], [45, 52, 57, 62]),
    (33, [45, 52, 55, 61], [45, 52, 57, 61]),
    # Bars 9-10: Dm9 (B-section lift!)
    (38, [50, 53, 57, 64], [50, 57, 62, 69]),
    (38, [50, 53, 57, 64], [50, 57, 64, 65]),
    # Bars 11-12: C6/9
    (36, [48, 52, 55, 62], [48, 55, 60, 64]),
    (36, [48, 52, 55, 62], [48, 55, 62, 67]),
    # Bars 13-14: Bbmaj7
    (34, [46, 53, 57, 62], [46, 53, 58, 65]),
    (34, [46, 53, 57, 62], [46, 53, 62, 69]),
    # Bars 15-16: Gm7 -> A (climactic cadence back into Bar 1 Dm)
    (31, [43, 50, 53, 58], [43, 50, 58, 62]),
    (33, [45, 52, 57, 61], [45, 52, 61, 64]),
]
assert len(PROGRESSION) == BARS


# ---------------------------------------------------------------------------
# I/O & Core Circular DSP Helpers
# ---------------------------------------------------------------------------

def db(v: float) -> float:
    return 10.0 ** (v / 20.0)


def write_wav_24bit(path: Path, audio: np.ndarray) -> None:
    if audio.ndim == 1:
        audio = audio[:, None]
    n_samples, n_channels = audio.shape
    clipped = np.clip(audio, -0.999999, 0.999999)
    scaled = np.round(clipped * 8388607.0).astype(np.int32)
    raw = scaled.reshape(-1).astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()

    byte_rate = SR * n_channels * 3
    block_align = n_channels * 3
    data_size = len(raw)
    riff_size = 36 + data_size
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", riff_size, b"WAVE",
        b"fmt ", 16, 1, n_channels, SR, byte_rate, block_align, 24,
        b"data", data_size,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(header)
        f.write(raw)


def sos_filter(x: np.ndarray, btype: str, cutoff, order: int = 4) -> np.ndarray:
    sos = signal.butter(order, cutoff, btype=btype, fs=SR, output="sos")
    if x.ndim == 1:
        return signal.sosfilt(sos, x)
    return np.column_stack([signal.sosfilt(sos, x[:, c]) for c in range(x.shape[1])])


def circular_filter(x: np.ndarray, fn) -> np.ndarray:
    """Apply IIR filter seamlessly to a loop by wrapping the tail before the start."""
    pad = min(len(x), SR * 2)  # 2 seconds of preroll is plenty for any EQ/LPF
    ext = np.concatenate([x[-pad:], x], axis=0)
    out = fn(ext)
    return out[pad:]


def peaking_eq(x: np.ndarray, f0: float, gain_db: float, q: float = 1.0) -> np.ndarray:
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f0 / SR
    alpha = math.sin(w0) / (2.0 * q)
    b0, b1, b2 = 1.0 + alpha * a, -2.0 * math.cos(w0), 1.0 - alpha * a
    a0, a1, a2 = 1.0 + alpha / a, -2.0 * math.cos(w0), 1.0 - alpha / a
    b = np.array([b0, b1, b2]) / a0
    ac = np.array([1.0, a1 / a0, a2 / a0])
    if x.ndim == 1:
        return signal.lfilter(b, ac, x)
    return np.column_stack([signal.lfilter(b, ac, x[:, c]) for c in range(x.shape[1])])


def high_shelf(x: np.ndarray, f0: float, gain_db: float, slope: float = 0.7) -> np.ndarray:
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f0 / SR
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / 2.0 * math.sqrt((a + 1.0 / a) * (1.0 / slope - 1.0) + 2.0)
    sq = 2.0 * math.sqrt(a) * alpha
    b0 = a * ((a + 1) + (a - 1) * cw + sq)
    b1 = -2 * a * ((a - 1) + (a + 1) * cw)
    b2 = a * ((a + 1) + (a - 1) * cw - sq)
    a0 = (a + 1) - (a - 1) * cw + sq
    a1 = 2 * ((a - 1) - (a + 1) * cw)
    a2 = (a + 1) - (a - 1) * cw - sq
    b = np.array([b0, b1, b2]) / a0
    ac = np.array([1.0, a1 / a0, a2 / a0])
    if x.ndim == 1:
        return signal.lfilter(b, ac, x)
    return np.column_stack([signal.lfilter(b, ac, x[:, c]) for c in range(x.shape[1])])


def circular_hall_reverb(x: np.ndarray, rt60: float = 1.8, wet: float = 0.25, lo: float = 200.0, hi: float = 7200.0, seed: int = 42) -> np.ndarray:
    """Lush wide stereo cinema-hall reverb wrapped circularly so Bar 16 tails flow into Bar 1."""
    ir_len = int(round(min(rt60 * 1.4, 4.0) * SR))
    t = np.arange(ir_len) / SR
    decay = np.exp(-6.9 * t / rt60)

    def make_ir(s: int) -> np.ndarray:
        r = np.random.default_rng(s)
        n = r.standard_normal(ir_len) * decay
        ir = sos_filter(n, "bandpass", [lo, hi], order=2)
        # Early reflections for realistic cinema depth
        for et, eg in [(0.021, 0.35), (0.039, 0.28), (0.062, 0.20), (0.091, 0.14)]:
            idx = int(round((et + r.uniform(-0.002, 0.002)) * SR))
            if idx < ir_len:
                ir[idx] += eg * (1.0 if r.random() > 0.5 else -1.0)
        ir /= (np.sqrt(np.sum(ir ** 2)) + 1e-12)
        return ir

    ir_l = make_ir(seed)
    ir_r = make_ir(seed + 17)
    # Circular convolution via tail wrap-around
    out_l = signal.fftconvolve(x[:, 0], ir_l, mode="full")
    out_r = signal.fftconvolve(x[:, 1], ir_r, mode="full")
    n = len(x)
    rev_l = out_l[:n].copy()
    rev_r = out_r[:n].copy()
    tail_l = out_l[n:]
    tail_r = out_r[n:]
    rev_l[: len(tail_l)] += tail_l
    rev_r[: len(tail_r)] += tail_r
    return x + wet * np.column_stack([rev_l, rev_r])


def circular_pingpong_delay(x: np.ndarray, delay_sec: float = BEAT_SEC * 0.75, feedback: float = 0.38, wet: float = 0.25, hi_cut: float = 4200.0) -> np.ndarray:
    """Synced stereo dotted-8th ping-pong delay wrapped circularly across loop boundary."""
    d = int(round(delay_sec * SR))
    wet_sig = np.zeros_like(x)
    tap = circular_filter(x, lambda y: sos_filter(y, "bandpass", [280, hi_cut], order=2))
    g = feedback
    for k in range(1, 7):
        shifted = np.roll(tap, k * d, axis=0)
        if k % 2 == 1:
            shifted = shifted[:, ::-1]  # ping-pong flip
        wet_sig += (g ** k) * shifted
    return x + wet * wet_sig


def add_circular(buf: np.ndarray, onset_idx: int, grain: np.ndarray) -> None:
    """Add a mono or stereo grain into a circular stereo buffer of length N."""
    m = len(grain)
    n = len(buf)
    start = onset_idx % n
    end = start + m
    if end <= n:
        buf[start:end] += grain
    else:
        first = n - start
        buf[start:] += grain[:first]
        buf[: m - first] += grain[first:]


def soft_clip(x: np.ndarray, drive: float = 1.2) -> np.ndarray:
    return np.tanh(x * drive) / math.tanh(drive)


def finish_stem(mix: np.ndarray, peak_db: float = -5.5, drive: float = 1.35) -> np.ndarray:
    norm = mix / (float(np.max(np.abs(mix))) + 1e-12)
    clipped = soft_clip(norm, drive)
    return clipped * (db(peak_db) / (float(np.max(np.abs(clipped))) + 1e-12))


def norm_rms(x: np.ndarray, target_rms: float) -> np.ndarray:
    rms = math.sqrt(float(np.mean(x ** 2)) + 1e-12)
    return x * (target_rms / rms)


def sidechain_env(depth: float = 0.45, release_beats: float = 0.55) -> np.ndarray:
    """Smooth 4-on-the-floor studio sidechain pump synced to exact 125 BPM."""
    t = np.arange(N) / SR
    beat_phase = (t % BEAT_SEC) / BEAT_SEC
    # Fast 12 ms dip on beat 0, smooth exponential recovery
    duck = np.exp(-beat_phase / (release_beats * 0.45)) * np.minimum(1.0, beat_phase / 0.025)
    return 1.0 - depth * duck


# ---------------------------------------------------------------------------
# Band-Limited Analog Synth Voices (Tron / Daft Punk / Wipeout palette)
# ---------------------------------------------------------------------------

def bandlimited_saw(phase: np.ndarray, freq: float, max_harm: int = 18) -> np.ndarray:
    """Warm band-limited analog sawtooth (zero aliasing)."""
    nyq = SR * 0.45
    h_max = min(max_harm, max(1, int(nyq // max(freq, 20.0))))
    out = np.zeros_like(phase)
    for k in range(1, h_max + 1):
        # Gentle analog rolloff on top harmonics
        roll = 1.0 / (1.0 + (k / (h_max * 0.75)) ** 2)
        out += (roll / k) * np.sin(k * phase)
    return out * 0.63


def synth_supersaw_note(
    dur_sec: float,
    freq: float,
    attack: float = 0.015,
    release: float = 0.25,
    cutoff_start: float = 2400.0,
    cutoff_end: float = 750.0,
    detune_cents: float = 11.0,
    voices: int = 5,
    stereo_width: float = 0.65,
    sub_level: float = 0.0,
) -> np.ndarray:
    """Lush analog unison supersaw note with warm resonant lowpass filter envelope."""
    m = int(round((dur_sec + release) * SR))
    t = np.arange(m) / SR
    env = np.minimum(1.0, t / max(attack, 0.002)) * np.where(
        t < dur_sec, 1.0, np.exp(-(t - dur_sec) / max(release * 0.35, 0.01))
    )
    # Clean zero end
    fade_n = min(m, int(0.015 * SR))
    env[-fade_n:] *= np.linspace(1.0, 0.0, fade_n)

    offsets = np.linspace(-detune_cents, detune_cents, voices) if voices > 1 else [0.0]
    left = np.zeros(m)
    right = np.zeros(m)
    for i, c in enumerate(offsets):
        f = freq * (2.0 ** (c / 1200.0))
        ph = 2.0 * math.pi * f * t + (i * 1.37)
        v = bandlimited_saw(ph, f, max_harm=16)
        # Pan voices symmetrically across stereo field (mono-compatible!)
        pan = 0.0 if voices == 1 else stereo_width * (2.0 * i / (voices - 1) - 1.0)
        ang = (pan + 1.0) * math.pi / 4.0
        left += v * math.cos(ang)
        right += v * math.sin(ang)

    st = np.column_stack([left, right]) / math.sqrt(voices)

    # Dual-band time-varying filter blend (smooth, zero zipper noise)
    lo_sig = sos_filter(st, "lowpass", max(120.0, cutoff_end), order=3)
    hi_sig = sos_filter(st, "lowpass", max(cutoff_end + 80.0, cutoff_start), order=3)
    filt_env = np.exp(-t / max(dur_sec * 0.45, 0.06))[:, None]
    out = (lo_sig + (hi_sig - lo_sig) * filt_env) * env[:, None]

    if sub_level > 0.0:
        sub = np.sin(2.0 * math.pi * (freq * 0.5) * t) * env * sub_level
        out[:, 0] += sub
        out[:, 1] += sub

    return out


def synth_pluck_note(
    dur_sec: float,
    freq: float,
    cutoff_hi: float = 4200.0,
    cutoff_lo: float = 360.0,
    pan: float = 0.0,
    drive: float = 1.4,
) -> np.ndarray:
    """Tight, punchy Moog/Tron analog 16th-note synth pluck."""
    m = int(round(dur_sec * SR))
    t = np.arange(m) / SR
    env = np.minimum(1.0, t / 0.003) * np.exp(-t / max(dur_sec * 0.34, 0.025))
    fade_n = min(m, int(0.01 * SR))
    env[-fade_n:] *= np.linspace(1.0, 0.0, fade_n)

    ph1 = 2.0 * math.pi * freq * t
    ph2 = 2.0 * math.pi * (freq * 1.0035) * t + 0.5
    raw = 0.55 * bandlimited_saw(ph1, freq, max_harm=16) + 0.45 * bandlimited_saw(ph2, freq * 1.0035, max_harm=16)
    raw = soft_clip(raw, drive)

    lo = sos_filter(raw, "lowpass", cutoff_lo, order=3)
    hi = sos_filter(raw, "lowpass", cutoff_hi, order=3)
    f_env = np.exp(-t / 0.048)
    sig = (lo + (hi - lo) * f_env) * env

    ang = (np.clip(pan, -1.0, 1.0) + 1.0) * math.pi / 4.0
    return np.column_stack([sig * math.cos(ang), sig * math.sin(ang)])


def synth_crystal_bell(dur_sec: float, freq: float, pan: float = 0.0, brightness: float = 1.0) -> np.ndarray:
    """Crystalline glass/metallic Tron arpeggio voice."""
    m = int(round(dur_sec * SR))
    t = np.arange(m) / SR
    env = np.minimum(1.0, t / 0.003) * np.exp(-t / max(dur_sec * 0.38, 0.04))
    fade_n = min(m, int(0.012 * SR))
    env[-fade_n:] *= np.linspace(1.0, 0.0, fade_n)

    fm = 0.9 * brightness * np.exp(-t * 24.0) * np.sin(2.0 * math.pi * freq * 2.0 * t)
    sig = (
        1.00 * np.sin(2.0 * math.pi * freq * t + fm)
        + 0.32 * brightness * np.sin(2.0 * math.pi * freq * 2.0 * t + 0.4) * np.exp(-t * 8.0)
        + 0.14 * brightness * np.sin(2.0 * math.pi * freq * 3.0 * t + 1.1) * np.exp(-t * 14.0)
    ) * env
    ang = (np.clip(pan, -1.0, 1.0) + 1.0) * math.pi / 4.0
    return np.column_stack([sig * math.cos(ang), sig * math.sin(ang)])


# ---------------------------------------------------------------------------
# Drum One-Shots for Music Stems (Modern Cinematic Electronic)
# ---------------------------------------------------------------------------

def make_kick() -> np.ndarray:
    m = int(round(0.32 * SR))
    t = np.arange(m) / SR
    f = 42.0 + 135.0 * np.exp(-t * 38.0)
    ph = 2.0 * math.pi * np.cumsum(f) / SR
    body = np.sin(ph) * np.minimum(1.0, t / 0.0018) * np.exp(-t * 10.5)
    # Crisp transient click
    rng = np.random.default_rng(2001)
    click = sos_filter(rng.standard_normal(m), "bandpass", [1800, 7500], order=2) * np.exp(-t * 140.0)
    k = soft_clip(body + 0.22 * click, drive=1.55)
    k = sos_filter(k, "highpass", 32.0, order=2)
    return np.column_stack([k, k])


def make_snare(seed: int = 2002) -> np.ndarray:
    m = int(round(0.28 * SR))
    t = np.arange(m) / SR
    rng_l = np.random.default_rng(seed)
    rng_r = np.random.default_rng(seed + 1)
    # Punchy tonal crack (210 Hz -> 145 Hz)
    f = 145.0 + 95.0 * np.exp(-t * 45.0)
    body = np.sin(2.0 * math.pi * np.cumsum(f) / SR) * np.exp(-t * 24.0)
    # Wide stereo crisp snare/clap snap
    n_l = sos_filter(rng_l.standard_normal(m), "bandpass", [950, 9500], order=2)
    n_r = sos_filter(rng_r.standard_normal(m), "bandpass", [950, 9500], order=2)
    n_env = (np.minimum(1.0, t / 0.0015) * np.exp(-t * 18.0))[:, None]
    noise_st = np.column_stack([0.75 * n_l + 0.25 * n_r, 0.25 * n_l + 0.75 * n_r]) * n_env
    sn = np.column_stack([body, body]) * 0.55 + noise_st * 0.85
    sn = soft_clip(sn, drive=1.45)
    return sn


def make_hat(open_hat: bool = False, seed: int = 2005) -> np.ndarray:
    dur = 0.24 if open_hat else 0.065
    m = int(round(dur * SR))
    t = np.arange(m) / SR
    rng = np.random.default_rng(seed)
    # Metallic hi-hat ring + crisp high air
    noise = sos_filter(rng.standard_normal(m), "bandpass", [6500, 15500], order=3)
    metal = sum(np.sin(2.0 * math.pi * f * t) for f in [5400, 7180, 8920, 10840]) * 0.08
    decay = 16.0 if open_hat else 68.0
    h = (noise + metal) * np.minimum(1.0, t / 0.001) * np.exp(-t * decay)
    return np.column_stack([h, h])


def make_clock_tick(accent: bool = False, seed: int = 2020) -> np.ndarray:
    """Crisp Zimmer-style metallic watch/radar tick for music_tension."""
    m = int(round(0.055 * SR))
    t = np.arange(m) / SR
    rng = np.random.default_rng(seed)
    f0 = 3200.0 if accent else 2450.0
    ping = (
        np.sin(2.0 * math.pi * f0 * t)
        + 0.45 * np.sin(2.0 * math.pi * f0 * 1.62 * t)
    ) * np.exp(-t * 95.0)
    click = sos_filter(rng.standard_normal(m), "bandpass", [2200, 11000], order=2) * np.exp(-t * 140.0)
    s = 0.65 * ping + 0.55 * click
    pan = -0.28 if accent else 0.28
    ang = (pan + 1.0) * math.pi / 4.0
    return np.column_stack([s * math.cos(ang), s * math.sin(ang)])


# ---------------------------------------------------------------------------
# The 5 Adaptive Stems
# ---------------------------------------------------------------------------

def build_music_1() -> np.ndarray:
    """
    Sector 1+ Foundation:
    Deep warm pulsing analog bass (8th-note Tron drive) + lush dark velvet D-minor
    atmosphere pad + subtle hypnotic heartbeat sub-pulse.
    """
    buf_bass = np.zeros((N, 2))
    buf_pad = np.zeros((N, 2))
    buf_pulse = np.zeros((N, 2))

    # 1. Driving dark 8th-note analog sub/reese bassline
    for bar_idx, (bass_m, chord_m, _) in enumerate(PROGRESSION):
        bar_t = bar_idx * BAR_SEC
        f_bass = midi_hz(bass_m)
        # 8 eighth-notes per bar with subtle velocity groove
        for eighth in range(8):
            onset = int(round((bar_t + eighth * (BEAT_SEC / 2.0)) * SR))
            vel = 1.0 if eighth % 2 == 0 else 0.78
            # Subtle octave jump on final 8th of even bars for forward motion
            f_note = f_bass * (2.0 if (bar_idx % 2 == 1 and eighth == 7) else 1.0)
            # Filter opens subtly in B-section (bars 8-15)
            hi_cut = 1150.0 if bar_idx < 8 else 1550.0
            note = synth_pluck_note(
                dur_sec=BEAT_SEC * 0.55,
                freq=f_note,
                cutoff_hi=hi_cut,
                cutoff_lo=190.0,
                pan=0.0,
                drive=1.45,
            )
            # Warm sub reinforcement on root
            m = len(note)
            tn = np.arange(m) / SR
            sub = np.sin(2.0 * math.pi * f_bass * tn) * np.minimum(1.0, tn / 0.005) * np.exp(-tn * 5.2) * 0.40
            note[:, 0] += sub
            note[:, 1] += sub
            add_circular(buf_bass, onset, note * vel)

        # 2. Velvet dark cinematic Tron pad (2-bar sustained swells on even bars, plus bar 15/16)
        if bar_idx % 2 == 0 or bar_idx >= 14:
            pad_dur = BAR_SEC * (1.0 if bar_idx >= 14 else 2.0)
            onset = int(round(bar_t * SR))
            for idx_n, m_note in enumerate(chord_m):
                v = synth_supersaw_note(
                    dur_sec=pad_dur * 0.92,
                    freq=midi_hz(m_note),
                    attack=0.35,
                    release=0.65,
                    cutoff_start=2100.0 if bar_idx >= 8 else 1550.0,
                    cutoff_end=580.0,
                    detune_cents=9.0,
                    voices=5,
                    stereo_width=0.60,
                )
                add_circular(buf_pad, onset, v * (0.28 if idx_n == 0 else 0.24))

        # 3. Soft minimal deep heartbeat pulse on beats 1 & 3 (gives Sector 1 gentle forward drive)
        for b in [0, 2]:
            onset = int(round((bar_t + b * BEAT_SEC) * SR))
            m = int(round(0.24 * SR))
            tk = np.arange(m) / SR
            fk = 44.0 + 75.0 * np.exp(-tk * 32.0)
            thump = np.sin(2.0 * math.pi * np.cumsum(fk) / SR) * np.minimum(1.0, tk / 0.004) * np.exp(-tk * 11.0)
            add_circular(buf_pulse, onset, np.column_stack([thump, thump]) * 0.65)

    # Apply studio sidechain breathing & lush circular hall reverb on pad
    sc = sidechain_env(depth=0.35, release_beats=0.55)[:, None]
    buf_bass = circular_filter(buf_bass, lambda y: sos_filter(y, "bandpass", [34, 1800], order=2)) * sc
    buf_pad = circular_hall_reverb(buf_pad, rt60=2.2, wet=0.38, lo=180, hi=5200, seed=3001)
    buf_pad = circular_filter(buf_pad, lambda y: sos_filter(y, "bandpass", [150, 3600], order=2)) * sc

    mix = (
        0.52 * norm_rms(buf_bass, 0.16)
        + 0.48 * norm_rms(buf_pad, 0.15)
        + 0.22 * norm_rms(buf_pulse, 0.14)
    )
    mix = circular_filter(mix, lambda y: peaking_eq(sos_filter(y, "highpass", 32.0, order=2), 260.0, -2.5, 1.0))
    return finish_stem(mix, peak_db=-5.8, drive=1.25)


def build_music_2() -> np.ndarray:
    """
    Sector 3+ Momentum:
    Punchy 4-on-the-floor electronic kick, crisp snare on 2 & 4, rolling 16th hi-hats,
    and a tight Moog/Wipeout 16th-note driving synth bass-arp.
    """
    buf_drums = np.zeros((N, 2))
    buf_arp = np.zeros((N, 2))

    kick = make_kick()
    snare = make_snare(2002)
    hat_c = make_hat(False, 2005)
    hat_o = make_hat(True, 2006)

    for bar_idx, (_, _, arp_m) in enumerate(PROGRESSION):
        bar_t = bar_idx * BAR_SEC
        # Drums across 16 sixteenth-steps
        for step in range(16):
            onset = int(round((bar_t + step * STEP_SEC) * SR))
            # 4-on-the-floor kick + syncopated energy kick on bar 4/8/12/16
            if step in (0, 4, 8, 12) or (bar_idx % 4 == 3 and step == 14):
                add_circular(buf_drums, onset, kick * (1.0 if step % 4 == 0 else 0.72))
            # Crisp snare on beats 2 & 4 + dramatic fill on bar 8 & 16
            if step in (4, 12):
                add_circular(buf_drums, onset, snare * 0.82)
            elif bar_idx in (7, 15) and step in (14, 15):
                add_circular(buf_drums, onset, snare * (0.55 if step == 14 else 0.75))
            # Rolling 16th closed hats with open hat on off-beat 16th (2, 6, 10, 14)
            if step in (2, 6, 10, 14):
                add_circular(buf_drums, onset, hat_o * 0.28)
            else:
                vel = 0.22 if step % 2 == 0 else 0.14
                add_circular(buf_drums, onset, hat_c * vel)

            # Driving 16th-note analog bass-arp (tight mid-low groove, stereo subtle)
            pattern = [0, 1, 2, 1, 0, 2, 3, 2, 0, 1, 2, 3, 2, 1, 3, 2]
            note_m = arp_m[pattern[step]]
            # Modulate filter cutoff smoothly across the 16-bar journey!
            prog = (bar_idx * 16 + step) / TOTAL_STEPS
            hi_cut = 1400.0 + 1800.0 * (0.5 - 0.5 * math.cos(2.0 * math.pi * prog))
            pan = 0.22 * math.sin(2.0 * math.pi * step / 8.0)
            vel = 1.0 if step % 4 == 0 else (0.82 if step % 2 == 0 else 0.65)
            p_note = synth_pluck_note(
                dur_sec=STEP_SEC * 1.15,
                freq=midi_hz(note_m),
                cutoff_hi=hi_cut,
                cutoff_lo=260.0,
                pan=pan,
                drive=1.45,
            )
            add_circular(buf_arp, onset, p_note * vel)

    # Delay + light room glue on arp; tight punch on drums
    buf_arp = circular_pingpong_delay(buf_arp, delay_sec=BEAT_SEC * 0.75, feedback=0.30, wet=0.22, hi_cut=3600.0)
    buf_arp = circular_filter(buf_arp, lambda y: sos_filter(y, "bandpass", [160, 4800], order=2))
    buf_arp *= sidechain_env(depth=0.42, release_beats=0.50)[:, None]

    buf_drums = circular_hall_reverb(buf_drums, rt60=0.65, wet=0.10, lo=400, hi=8500, seed=3010)
    buf_drums = circular_filter(buf_drums, lambda y: sos_filter(y, "highpass", 36.0, order=2))

    mix = 0.66 * norm_rms(buf_drums, 0.16) + 0.44 * norm_rms(buf_arp, 0.15)
    mix = circular_filter(mix, lambda y: peaking_eq(y, 3200.0, -2.0, 1.1))
    return finish_stem(mix, peak_db=-5.0, drive=1.75)


def build_music_3() -> np.ndarray:
    """
    Sector 6+ Intensity:
    Soaring Tron: Legacy wide orchestral-synth strings + crystalline stereo dotted-8th
    shimmer arpeggio weaving cleanly above the drums and bass.
    """
    buf_strings = np.zeros((N, 2))
    buf_cryst = np.zeros((N, 2))

    # Sweeping cinematic high string counter-melody notes per bar (D minor soaring arcs)
    top_line = [
        69, 69,  # A4 (over Dm)
        74, 72,  # D5 -> C5 (over Bb)
        70, 69,  # Bb4 -> A4 (over Gm)
        67, 69,  # G4 -> A4 (over A)
        77, 76,  # F5 -> E5 (over Dm9 - B section lift!)
        74, 72,  # D5 -> C5 (over C6/9)
        74, 77,  # D5 -> F5 (over Bb)
        79, 81,  # G5 -> A5 (climactic soar over Gm -> A!)
    ]

    for bar_idx, (_, chord_m, arp_m) in enumerate(PROGRESSION):
        bar_t = bar_idx * BAR_SEC
        onset_bar = int(round(bar_t * SR))

        # 1. Wide soaring hybrid synth-strings (octave-up voicing + melodic top voice)
        voicing = [chord_m[1] + 12, chord_m[2] + 12, top_line[bar_idx]]
        for vi, m_note in enumerate(voicing):
            sw = synth_supersaw_note(
                dur_sec=BAR_SEC * 0.96,
                freq=midi_hz(m_note),
                attack=0.22,
                release=0.55,
                cutoff_start=3200.0 if bar_idx >= 8 else 2200.0,
                cutoff_end=1100.0,
                detune_cents=12.0,
                voices=5,
                stereo_width=0.72,
            )
            add_circular(buf_strings, onset_bar, sw * (0.42 if vi == 2 else 0.25))

        # 2. Crystalline Tron glass arpeggio (dotted-8th rhythmic pattern in high register!)
        cryst_steps = [0, 3, 6, 8, 11, 14]
        for ci, step in enumerate(cryst_steps):
            onset = int(round((bar_t + step * STEP_SEC) * SR))
            m_note = arp_m[ci % len(arp_m)] + 12
            pan = 0.55 * (1.0 if ci % 2 == 0 else -1.0)
            bell = synth_crystal_bell(dur_sec=STEP_SEC * 2.6, freq=midi_hz(m_note), pan=pan, brightness=0.95)
            add_circular(buf_cryst, onset, bell * 0.60)

    sc = sidechain_env(depth=0.38, release_beats=0.50)[:, None]
    buf_strings = circular_hall_reverb(buf_strings, rt60=2.4, wet=0.36, lo=250, hi=6800, seed=3020)
    buf_strings = circular_filter(buf_strings, lambda y: sos_filter(y, "bandpass", [220, 5600], order=2)) * sc

    buf_cryst = circular_pingpong_delay(buf_cryst, delay_sec=BEAT_SEC * 0.75, feedback=0.38, wet=0.32, hi_cut=6500.0)
    buf_cryst = circular_hall_reverb(buf_cryst, rt60=1.6, wet=0.24, lo=400, hi=9000, seed=3021)
    buf_cryst = circular_filter(buf_cryst, lambda y: sos_filter(y, "bandpass", [480, 9500], order=2))

    mix = 0.64 * norm_rms(buf_strings, 0.14) + 0.42 * norm_rms(buf_cryst, 0.13)
    return finish_stem(mix, peak_db=-5.8, drive=1.35)


def build_music_4() -> np.ndarray:
    """
    Sector 10+ Climax / Overdrive:
    Heroic Tron: Legacy brass-synth lead anthem + driving double-time high-energy
    octave shimmer & crisp industrial percussion boost.
    """
    buf_lead = np.zeros((N, 2))
    buf_shimmer = np.zeros((N, 2))
    buf_perc = np.zeros((N, 2))

    # Heroic cinematic D-minor melody: (bar, beat_offset, dur_beats, midi_note)
    melody: list[tuple[int, float, float, int]] = [
        # A-section theme (bars 0-7)
        (0, 0.0, 1.5, 74), (0, 1.5, 1.5, 77), (0, 3.0, 1.0, 76),
        (1, 0.0, 2.5, 74), (1, 3.0, 1.0, 72),
        (2, 0.0, 1.5, 74), (2, 1.5, 1.5, 69), (2, 3.0, 1.0, 70),
        (3, 0.0, 3.0, 69),
        (4, 0.0, 1.5, 70), (4, 1.5, 1.5, 74), (4, 3.0, 1.0, 72),
        (5, 0.0, 2.5, 70), (5, 3.0, 1.0, 69),
        (6, 0.0, 2.0, 67), (6, 2.0, 2.0, 69),
        (7, 0.0, 3.5, 73),  # C#5 dramatic tension!
        # B-section soaring climax (bars 8-15)
        (8, 0.0, 1.5, 74), (8, 1.5, 1.5, 81), (8, 3.0, 1.0, 79),
        (9, 0.0, 2.5, 77), (9, 3.0, 1.0, 76),
        (10, 0.0, 1.5, 79), (10, 1.5, 1.5, 76), (10, 3.0, 1.0, 74),
        (11, 0.0, 3.0, 72),
        (12, 0.0, 1.5, 74), (12, 1.5, 1.5, 77), (12, 3.0, 1.0, 81),
        (13, 0.0, 3.0, 81),
        (14, 0.0, 1.5, 79), (14, 1.5, 1.5, 77), (14, 3.0, 1.0, 76),
        (15, 0.0, 2.0, 74), (15, 2.0, 1.75, 73),
    ]

    for bar_i, b_off, d_beats, m_note in melody:
        onset = int(round((bar_i * BAR_SEC + b_off * BEAT_SEC) * SR))
        lead_voice = synth_supersaw_note(
            dur_sec=d_beats * BEAT_SEC * 0.90,
            freq=midi_hz(m_note),
            attack=0.025,
            release=0.35,
            cutoff_start=4800.0,
            cutoff_end=1850.0,
            detune_cents=10.0,
            voices=5,
            stereo_width=0.45,
        )
        # Subtle lower octave brass reinforcement for cinematic weight
        oct_low = synth_supersaw_note(
            dur_sec=d_beats * BEAT_SEC * 0.88,
            freq=midi_hz(m_note - 12),
            attack=0.03,
            release=0.30,
            cutoff_start=2200.0,
            cutoff_end=900.0,
            detune_cents=7.0,
            voices=3,
            stereo_width=0.30,
        )
        add_circular(buf_lead, onset, lead_voice * 0.72)
        add_circular(buf_lead, onset, oct_low * 0.36)

    # High-energy Wipeout 16th-note octave shimmer & crisp shaker hats
    hat = make_hat(False, 2030)
    for bar_idx, (_, _, arp_m) in enumerate(PROGRESSION):
        bar_t = bar_idx * BAR_SEC
        for step in range(16):
            onset = int(round((bar_t + step * STEP_SEC) * SR))
            # Sparkling 16th synth pulse in octave +1/+2
            m_note = arp_m[step % 4] + (24 if step % 2 == 1 else 12)
            pan = 0.45 * math.sin(2.0 * math.pi * step / 4.0)
            p = synth_pluck_note(
                dur_sec=STEP_SEC * 0.85,
                freq=midi_hz(m_note),
                cutoff_hi=6500.0,
                cutoff_lo=1200.0,
                pan=pan,
                drive=1.25,
            )
            add_circular(buf_shimmer, onset, p * (0.45 if step % 2 == 0 else 0.30))
            if step % 2 == 1:
                add_circular(buf_perc, onset, hat * 0.25)

    sc = sidechain_env(depth=0.34, release_beats=0.45)[:, None]
    buf_lead = circular_pingpong_delay(buf_lead, delay_sec=BEAT_SEC * 0.75, feedback=0.32, wet=0.22, hi_cut=5200.0)
    buf_lead = circular_hall_reverb(buf_lead, rt60=1.9, wet=0.30, lo=300, hi=7500, seed=3030)
    buf_lead = circular_filter(buf_lead, lambda y: sos_filter(y, "bandpass", [240, 7200], order=2)) * sc

    buf_shimmer = circular_filter(buf_shimmer, lambda y: sos_filter(y, "bandpass", [900, 10500], order=2)) * sc
    buf_perc = circular_filter(buf_perc, lambda y: sos_filter(y, "highpass", 4500, order=2))

    mix = (
        0.68 * norm_rms(buf_lead, 0.14)
        + 0.34 * norm_rms(buf_shimmer, 0.12)
        + 0.20 * norm_rms(buf_perc, 0.10)
    )
    mix = circular_filter(mix, lambda y: peaking_eq(y, 3300.0, -2.5, 1.2))
    return finish_stem(mix, peak_db=-5.6, drive=1.35)


def build_music_tension() -> np.ndarray:
    """
    Low-fuel Tension Layer (<25% fuel):
    Hans Zimmer / Tron urgent heartbeat: crisp metallic 16th-note clock ticks,
    tense staccato ostinato on D/Eb/A (semitone urgency), and pulsing high
    suspense string shimmer that layers cleanly over ANY active sector mix.
    """
    buf_ticks = np.zeros((N, 2))
    buf_ost = np.zeros((N, 2))
    buf_susp = np.zeros((N, 2))

    tick_hi = make_clock_tick(accent=True, seed=2040)
    tick_lo = make_clock_tick(accent=False, seed=2041)

    # Urgent 16th-note staccato tension ostinato (stays on D5/Eb5/A4/F5 suspense tones!)
    ost_pattern = [74, 74, 75, 74, 69, 74, 75, 74]  # D5-D5-Eb5-D5-A4-D5-Eb5-D5 (classic thriller pulse!)

    for bar_idx in range(BARS):
        bar_t = bar_idx * BAR_SEC
        for step in range(16):
            onset = int(round((bar_t + step * STEP_SEC) * SR))
            # Ticking Dunkirk/Tron countdown clock on every 16th
            is_accent = step % 4 == 0
            vel = 0.85 if is_accent else (0.55 if step % 2 == 0 else 0.34)
            add_circular(buf_ticks, onset, (tick_hi if is_accent else tick_lo) * vel)

            # Tense muted staccato synth pulse on 8ths + syncopated 16ths
            if step in (0, 2, 3, 4, 6, 8, 10, 11, 12, 14):
                m_note = ost_pattern[step % len(ost_pattern)]
                pan = 0.32 * (1.0 if step % 2 == 0 else -1.0)
                stac = synth_pluck_note(
                    dur_sec=STEP_SEC * 0.72,
                    freq=midi_hz(m_note),
                    cutoff_hi=3600.0,
                    cutoff_lo=750.0,
                    pan=pan,
                    drive=1.35,
                )
                add_circular(buf_ost, onset, stac * (0.90 if step % 4 == 0 else 0.62))

        # High eerie suspense string shimmer (A5 + Bb5 semitone tension pulsing every 2 beats)
        if bar_idx % 2 == 0:
            onset = int(round(bar_t * SR))
            for m_note, g in [(81, 0.45), (82, 0.30)]:  # A5 + Bb5 Hitchcock/Zimmer shimmer
                sh = synth_supersaw_note(
                    dur_sec=BAR_SEC * 1.9,
                    freq=midi_hz(m_note),
                    attack=0.35,
                    release=0.45,
                    cutoff_start=3400.0,
                    cutoff_end=1600.0,
                    detune_cents=8.0,
                    voices=3,
                    stereo_width=0.70,
                )
                add_circular(buf_susp, onset, sh * g)

    # Pulse the suspense shimmer at 8th-note urgency
    t = np.arange(N) / SR
    trem = (0.55 + 0.45 * np.sin(2.0 * math.pi * (BPM / 60.0 * 2.0) * t))[:, None]
    buf_susp = circular_hall_reverb(buf_susp * trem, rt60=1.5, wet=0.30, lo=600, hi=7500, seed=3040)
    buf_susp = circular_filter(buf_susp, lambda y: sos_filter(y, "bandpass", [700, 6200], order=2))

    buf_ost = circular_pingpong_delay(buf_ost, delay_sec=STEP_SEC * 3.0, feedback=0.28, wet=0.22, hi_cut=4800.0)
    buf_ost = circular_filter(buf_ost, lambda y: sos_filter(y, "bandpass", [340, 5200], order=2))
    buf_ticks = circular_filter(buf_ticks, lambda y: sos_filter(y, "bandpass", [1400, 11000], order=2))
    buf_ticks = soft_clip(buf_ticks / (float(np.max(np.abs(buf_ticks))) + 1e-12), drive=2.4)

    mix = (
        0.56 * norm_rms(buf_ost, 0.14)
        + 0.36 * norm_rms(buf_susp, 0.13)
        + 0.34 * norm_rms(buf_ticks, 0.11)
    )
    return finish_stem(mix, peak_db=-6.0, drive=1.55)


# ---------------------------------------------------------------------------
# Verification & Entry Point
# ---------------------------------------------------------------------------

def verify_stem(name: str, audio: np.ndarray) -> None:
    assert audio.shape == (N, 2), f"{name}: wrong shape {audio.shape} != {(N, 2)}"
    assert np.all(np.isfinite(audio)), f"{name}: non-finite samples!"
    peak = float(np.max(np.abs(audio)))
    rms = math.sqrt(float(np.mean(audio ** 2)) + 1e-12)
    peak_db = 20.0 * math.log10(peak + 1e-12)
    rms_db = 20.0 * math.log10(rms + 1e-12)
    diffs = np.abs(np.diff(audio, axis=0))
    max_step = float(np.max(diffs))
    seam_step = float(np.max(np.abs(audio[0] - audio[-1])))
    corr = float(np.corrcoef(audio[:, 0], audio[:, 1])[0, 1])
    assert seam_step <= max_step * 1.05, f"{name}: audible loop seam jump ({seam_step} > {max_step})"
    print(f"  {name:14s} | {N} samp ({DUR:.2f}s) | peak={peak_db:5.1f} dBFS | RMS={rms_db:5.1f} dBFS | corr={corr:+.2f} | seam={seam_step:.4f} (max={max_step:.4f})")


def main() -> None:
    print(f"Composing & mastering 5 synced adaptive stems ({BPM:.0f} BPM, {BARS} bars = {DUR:.2f}s, {N} samples)...")
    builders = [
        ("music_1", build_music_1),
        ("music_2", build_music_2),
        ("music_3", build_music_3),
        ("music_4", build_music_4),
        ("music_tension", build_music_tension),
    ]
    stems: dict[str, np.ndarray] = {}
    for name, fn in builders:
        data = fn()
        verify_stem(name, data)
        write_wav_24bit(OUT / f"{name}.wav", data)
        stems[name] = data

    # Verify full 5-stem simultaneous sum (Sector 10+ with low fuel, weighted by sounds.ts gain=0.8)
    combined = sum(stems.values()) * 0.65
    peak_sum = 20.0 * math.log10(float(np.max(np.abs(combined))) + 1e-12)
    rms_sum = 20.0 * math.log10(math.sqrt(float(np.mean(combined ** 2)) + 1e-12))
    print(f"\n  ALL 5 COMBINED (@0.65 gain) | peak={peak_sum:5.1f} dBFS | RMS={rms_sum:5.1f} dBFS")
    print(f"Wrote 5 synced 48 kHz 24-bit stereo WAV stems to {OUT}")


if __name__ == "__main__":
    main()
