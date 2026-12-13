#!/usr/bin/env python3
"""
Hybrid Tron: Legacy / Wipeout cinematic sci-fi sound design & mastering pipeline
for River Raid.

Combines verified CC0 real-world recordings in `audio-src/packs/` with sculpted
Python/SciPy DSP (sub-bass synthesis, resonant turbine harmonics, turbulent
jet-nozzle air shear, plasma-rail transients, stereo canyon convolution reverb,
analog-style saturation, and mastering) to output 48 kHz / 24-bit WAV masters
into `audio-src/`.

Run:
    python3 scripts/build-audio.py
"""

from __future__ import annotations

import math
import struct
import subprocess
from pathlib import Path

import numpy as np
from scipy import signal

SR = 48_000
ROOT = Path(__file__).resolve().parent.parent
PACKS = ROOT / "audio-src" / "packs"
OUT = ROOT / "audio-src"


# ---------------------------------------------------------------------------
# I/O helpers (48 kHz float32 decode via ffmpeg, 24-bit PCM WAV encode)
# ---------------------------------------------------------------------------

def load_audio(rel_path: str, stereo: bool = False) -> np.ndarray:
    """Decode any audio file from audio-src/packs/ to float64 at SR Hz."""
    path = PACKS / rel_path
    if not path.exists():
        raise FileNotFoundError(f"Missing CC0 source recording: {path}")
    channels = 2 if stereo else 1
    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-i", str(path),
            "-ac", str(channels),
            "-ar", str(SR),
            "-f", "f32le",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    data = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if stereo:
        data = data.reshape(-1, 2)
    return data.astype(np.float64)


def write_wav_24bit(path: Path, audio: np.ndarray) -> None:
    """Write mono (N,) or stereo (N, 2) float64 audio [-1, 1] as 48 kHz 24-bit PCM WAV."""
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


# ---------------------------------------------------------------------------
# Core DSP building blocks
# ---------------------------------------------------------------------------

def db(val_db: float) -> float:
    return 10.0 ** (val_db / 20.0)


def sos_filter(x: np.ndarray, btype: str, cutoff, order: int = 4) -> np.ndarray:
    sos = signal.butter(order, cutoff, btype=btype, fs=SR, output="sos")
    if x.ndim == 1:
        return signal.sosfilt(sos, x)
    return np.column_stack([signal.sosfilt(sos, x[:, c]) for c in range(x.shape[1])])


def peaking_eq(x: np.ndarray, f0: float, gain_db: float, q: float = 1.0) -> np.ndarray:
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f0 / SR
    alpha = math.sin(w0) / (2.0 * q)
    b0 = 1.0 + alpha * a
    b1 = -2.0 * math.cos(w0)
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * math.cos(w0)
    a2 = 1.0 - alpha / a
    b = np.array([b0, b1, b2]) / a0
    a_coef = np.array([1.0, a1 / a0, a2 / a0])
    if x.ndim == 1:
        return signal.lfilter(b, a_coef, x)
    return np.column_stack([signal.lfilter(b, a_coef, x[:, c]) for c in range(x.shape[1])])


def high_shelf(x: np.ndarray, f0: float, gain_db: float, slope: float = 0.7) -> np.ndarray:
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f0 / SR
    cw = math.cos(w0)
    sw = math.sin(w0)
    alpha = sw / 2.0 * math.sqrt((a + 1.0 / a) * (1.0 / slope - 1.0) + 2.0)
    sq = 2.0 * math.sqrt(a) * alpha
    b0 = a * ((a + 1) + (a - 1) * cw + sq)
    b1 = -2 * a * ((a - 1) + (a + 1) * cw)
    b2 = a * ((a + 1) + (a - 1) * cw - sq)
    a0 = (a + 1) - (a - 1) * cw + sq
    a1 = 2 * ((a - 1) - (a + 1) * cw)
    a2 = (a + 1) - (a - 1) * cw - sq
    b = np.array([b0, b1, b2]) / a0
    a_coef = np.array([1.0, a1 / a0, a2 / a0])
    if x.ndim == 1:
        return signal.lfilter(b, a_coef, x)
    return np.column_stack([signal.lfilter(b, a_coef, x[:, c]) for c in range(x.shape[1])])


def pitch_shift_resample(x: np.ndarray, rate: float) -> np.ndarray:
    n_out = max(1, int(round(len(x) / rate)))
    t_in = np.linspace(0.0, len(x) - 1, n_out)
    idx = np.arange(len(x))
    if x.ndim == 1:
        return np.interp(t_in, idx, x)
    return np.column_stack([np.interp(t_in, idx, x[:, c]) for c in range(x.shape[1])])


def trim_leading_silence(x: np.ndarray, thresh_db: float = -34.0, pre_ms: float = 2.0) -> np.ndarray:
    amp = np.abs(x) if x.ndim == 1 else np.max(np.abs(x), axis=1)
    peak = np.max(amp) + 1e-12
    hits = np.where(amp >= peak * db(thresh_db))[0]
    if len(hits) == 0:
        return x
    start = max(0, int(hits[0]) - int(SR * pre_ms / 1000.0))
    return x[start:]


def fit_length(x: np.ndarray, n: int, offset: int = 0) -> np.ndarray:
    if x.ndim == 1:
        out = np.zeros(n, dtype=np.float64)
        end = min(n, offset + len(x))
        if end > offset:
            out[offset:end] = x[: end - offset]
        return out
    out = np.zeros((n, x.shape[1]), dtype=np.float64)
    end = min(n, offset + len(x))
    if end > offset:
        out[offset:end] = x[: end - offset]
    return out


def make_seamless_loop(x: np.ndarray, loop_sec: float, xfade_sec: float = 0.75, start_sec: float = 0.0) -> np.ndarray:
    n = int(round(loop_sec * SR))
    xf = int(round(xfade_sec * SR))
    start = int(round(start_sec * SR))
    need = n + xf
    src = x
    if len(src) < start + need:
        tiles = int(math.ceil((start + need) / max(1, len(src)))) + 1
        parts = [src if i % 2 == 0 else src[::-1] for i in range(tiles)]
        src = np.concatenate(parts, axis=0)
    seg = src[start : start + need].copy()
    head = seg[:n].copy()
    tail = seg[n : n + xf].copy()
    theta = np.linspace(0.0, math.pi / 2.0, xf)
    w_in = np.sin(theta)
    w_out = np.cos(theta)
    if head.ndim == 2:
        w_in = w_in[:, None]
        w_out = w_out[:, None]
    head[:xf] = head[:xf] * w_in + tail * w_out
    return head


def loop_filter(x: np.ndarray, fn) -> np.ndarray:
    n = len(x)
    tripled = np.concatenate([x, x, x], axis=0)
    filtered = fn(tripled)
    return filtered[n : 2 * n]


def seamless_pink_noise(n: int, seed: int) -> np.ndarray:
    """Generate exact-period pink-ish turbulent noise in frequency domain (zero loop seam)."""
    rng = np.random.default_rng(seed)
    freqs = np.fft.rfftfreq(n, 1.0 / SR)
    mag = np.zeros_like(freqs)
    nz = freqs > 0
    mag[nz] = 1.0 / np.sqrt(freqs[nz])
    phases = rng.uniform(0.0, 2.0 * math.pi, size=len(freqs))
    phases[0] = 0.0
    if n % 2 == 0:
        phases[-1] = 0.0
    spec = mag * np.exp(1j * phases)
    out = np.fft.irfft(spec, n=n)
    return norm_rms(out, 0.25)


def comb_resonator_loop(x: np.ndarray, freq_hz: float, feedback: float = 0.45) -> np.ndarray:
    """Periodic metallic/turbine comb resonance applied cleanly to a loop."""
    delay = max(2, int(round(SR / freq_hz)))
    y = x.copy()
    # 3 recirculating taps (guaranteed stable and periodic via roll)
    acc = x.copy()
    g = feedback
    for k in range(1, 5):
        acc += (g ** k) * np.roll(y, k * delay, axis=0)
    return acc


def soft_clip(x: np.ndarray, drive: float = 1.0) -> np.ndarray:
    if drive <= 1e-6:
        return x
    return np.tanh(x * drive) / math.tanh(drive)


def fade_out(x: np.ndarray, fade_sec: float = 0.025) -> np.ndarray:
    out = x.copy()
    n = min(len(out), int(round(fade_sec * SR)))
    if n > 1:
        env = 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, n)))
        if out.ndim == 2:
            env = env[:, None]
        out[-n:] *= env
    return out


def fade_in(x: np.ndarray, fade_sec: float = 0.002) -> np.ndarray:
    out = x.copy()
    n = min(len(out), int(round(fade_sec * SR)))
    if n > 1:
        env = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, n)))
        if out.ndim == 2:
            env = env[:, None]
        out[:n] *= env
    return out


def norm_rms(x: np.ndarray, target_rms: float = 0.20) -> np.ndarray:
    rms = math.sqrt(float(np.mean(x ** 2)) + 1e-12)
    return x * (target_rms / rms)


def norm_active_rms(x: np.ndarray, target_rms: float = 0.20, thresh_db: float = -30.0) -> np.ndarray:
    """Normalize RMS over the audible active portion (ignores trailing silence)."""
    amp = np.abs(x) if x.ndim == 1 else np.max(np.abs(x), axis=1)
    peak = float(np.max(amp)) + 1e-12
    mask = amp >= peak * db(thresh_db)
    if np.sum(mask) < 64:
        return norm_rms(x, target_rms)
    active = x[mask]
    rms = math.sqrt(float(np.mean(active ** 2)) + 1e-12)
    return x * (target_rms / rms)


def norm_peak(x: np.ndarray, peak_db: float = -4.5) -> np.ndarray:
    peak = float(np.max(np.abs(x))) + 1e-12
    return x * (db(peak_db) / peak)


def pan_mono_to_stereo(x: np.ndarray, pan: float) -> np.ndarray:
    angle = (np.clip(pan, -1.0, 1.0) + 1.0) * math.pi / 4.0
    return np.column_stack([x * math.cos(angle), x * math.sin(angle)])


def canyon_reverb(x: np.ndarray, rt60: float = 0.85, wet: float = 0.22, predelay_ms: float = 16.0, stereo_out: bool = False, seed: int = 101) -> np.ndarray:
    """Algorithmic river-canyon convolution reverb (glassy neon walls + water reflection)."""
    ir_len = int(round(rt60 * 1.35 * SR))
    t = np.arange(ir_len) / SR
    decay = np.exp(-6.9 * t / rt60)

    def make_ir(s_offset: int) -> np.ndarray:
        r = np.random.default_rng(seed + s_offset)
        n = r.standard_normal(ir_len) * decay
        ir = np.zeros(ir_len)
        early_times = [0.016, 0.029, 0.047, 0.068, 0.095, 0.132]
        early_gains = [0.55, 0.44, 0.34, 0.25, 0.18, 0.12]
        for et, eg in zip(early_times, early_gains):
            idx = int(round((et + r.uniform(-0.002, 0.002)) * SR))
            if idx < ir_len:
                ir[idx] += eg * (1.0 if r.random() > 0.5 else -1.0)
        pre = int(round(predelay_ms / 1000.0 * SR))
        tail = sos_filter(n, "bandpass", [220, 6800], order=2)
        if pre < ir_len:
            ir[pre:] += 0.35 * tail[: ir_len - pre]
        ir = sos_filter(ir, "highpass", 140, order=2)
        ir /= (np.sqrt(np.sum(ir ** 2)) + 1e-12)
        return ir

    if x.ndim == 1 and not stereo_out:
        ir = make_ir(0)
        rev = signal.fftconvolve(x, ir, mode="full")[: len(x)]
        return x + wet * rev

    x_st = np.column_stack([x, x]) if x.ndim == 1 else x
    rev_l = signal.fftconvolve(x_st[:, 0], make_ir(11), mode="full")[: len(x_st)]
    rev_r = signal.fftconvolve(x_st[:, 1], make_ir(29), mode="full")[: len(x_st)]
    return x_st + wet * np.column_stack([rev_l, rev_r])


def stereo_widen_loop(mono_a: np.ndarray, mono_b: np.ndarray, width: float = 0.28) -> np.ndarray:
    side = loop_filter(mono_b, lambda y: sos_filter(y, "bandpass", [260, 10000], order=2))
    side = norm_rms(side, math.sqrt(float(np.mean(mono_a ** 2)) + 1e-12)) * width
    return np.column_stack([mono_a + side, mono_a - side])


def master_chain(x: np.ndarray, peak_db: float = -4.2, hp_hz: float = 30.0, drive: float = 1.35, is_loop: bool = False) -> np.ndarray:
    if is_loop:
        y = loop_filter(x, lambda z: sos_filter(z, "highpass", hp_hz, order=2))
    else:
        y = sos_filter(x, "highpass", hp_hz, order=2)
    y = norm_peak(y, -0.8)
    y = soft_clip(y, drive=drive)
    y = norm_peak(y, peak_db)
    if not is_loop:
        y = fade_out(y, 0.015)
    return y


# ---------------------------------------------------------------------------
# Sound generators (Tron: Legacy / Wipeout Vertical Slice)
# ---------------------------------------------------------------------------

def build_engines(src: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """
    3 cohesive, crossfade-matched stereo engine loops (4.0 s, D-rooted):
      - engine_low:  Deep dark magnetic idle & low-speed hover-turbine
      - engine_mid:  Full-bodied sleek Light-Jet / Wipeout cruise propulsion + jet air
      - engine_high: Exhilarating afterburner / overdrive with nozzle roar, air shear & harmonic whine
    """
    dur = 4.0
    n = int(round(dur * SR))
    t = np.arange(n) / SR

    # Real organic seamless loops extracted from CC0 recordings
    rumble_a = make_seamless_loop(src["deep_rumble"], dur, 0.9, start_sec=4.0)
    rumble_b = make_seamless_loop(src["deep_rumble"], dur, 0.9, start_sec=22.0)
    rocket_a = make_seamless_loop(src["rocket_engine"], dur, 0.85, start_sec=0.5)
    rocket_b = make_seamless_loop(src["rocket_engine"], dur, 0.85, start_sec=1.9)
    wind_a = make_seamless_loop(src["wind1"], dur, 0.9, start_sec=5.0)
    wind_b = make_seamless_loop(src["wind2"], dur, 0.9, start_sec=12.0)
    veh_a = make_seamless_loop(src["sci_fi_vehicle"], dur, 0.45, start_sec=0.05)
    mach_lo = make_seamless_loop(src["loop_machine_02"], dur, 0.6, start_sec=0.1)
    mach_hi = make_seamless_loop(src["loop_machine_03"], dur, 0.6, start_sec=0.2)

    # Seamless broadband turbulent air-shear textures (for hi-fi jet nozzle air above 2 kHz)
    air_pink_1 = seamless_pink_noise(n, seed=701)
    air_pink_2 = seamless_pink_noise(n, seed=702)
    # Slow aerodynamic turbulence modulation (exact integer cycles over 4s)
    turb_mod = 0.82 + 0.12 * np.sin(2.0 * math.pi * 0.75 * t) + 0.06 * np.sin(2.0 * math.pi * 1.75 * t + 1.1)

    def phase_mod_tone(f0: float, harms: list[tuple[float, float]], lfo_hz: float, lfo_depth: float) -> np.ndarray:
        out = np.zeros(n)
        am = 1.0 - lfo_depth + lfo_depth * (0.5 + 0.5 * np.sin(2.0 * math.pi * lfo_hz * t))
        for mult, amp in harms:
            freq = round(f0 * mult * dur) / dur
            ph = 0.37 * mult
            out += amp * np.sin(2.0 * math.pi * freq * t + ph)
        return out * am

    # --- 1. engine_low: Dark resonant Light-Jet idle / slow hover ---
    sub_low = phase_mod_tone(
        36.75,
        [(1.0, 0.40), (2.0, 1.0), (3.0, 0.50), (4.0, 0.30), (6.0, 0.16), (8.0, 0.08)],
        lfo_hz=1.25,
        lfo_depth=0.12,
    )
    mag_low = (
        0.40 * np.sin(2.0 * math.pi * 73.75 * t)
        + 0.30 * np.sin(2.0 * math.pi * 110.5 * t + 0.8)
        + 0.18 * np.sin(2.0 * math.pi * 147.25 * t + 1.4)
    )
    rumble_low = loop_filter(rumble_a, lambda y: sos_filter(y, "bandpass", [36, 240], order=3))
    air_low = loop_filter(wind_a, lambda y: sos_filter(y, "bandpass", [260, 1800], order=2))
    nozzle_low = loop_filter(air_pink_1 * turb_mod, lambda y: sos_filter(y, "bandpass", [900, 4200], order=2))
    mach_low_f = loop_filter(mach_lo, lambda y: sos_filter(y, "bandpass", [180, 1100], order=3))

    mono_low = (
        0.46 * norm_rms(sub_low + 0.55 * mag_low, 0.22)
        + 0.36 * norm_rms(rumble_low, 0.22)
        + 0.24 * norm_rms(mach_low_f, 0.22)
        + 0.18 * norm_rms(air_low, 0.22)
        + 0.12 * norm_rms(nozzle_low, 0.22)
    )
    mono_low = loop_filter(mono_low, lambda y: peaking_eq(y, 300.0, -2.5, 1.1))
    st_low = stereo_widen_loop(mono_low, nozzle_low + 0.5 * air_low, width=0.24)
    engine_low = master_chain(st_low, peak_db=-5.6, hp_hz=32.0, drive=1.25, is_loop=True)

    # --- 2. engine_mid: Sleek Wipeout / Light-Jet Cruise Propulsion ---
    core_mid = phase_mod_tone(
        73.5,
        [(0.5, 0.28), (1.0, 0.90), (1.5, 0.58), (2.0, 0.56), (3.0, 0.34), (4.0, 0.22), (6.0, 0.11)],
        lfo_hz=2.5,
        lfo_depth=0.09,
    )
    beating_mid = (
        0.42 * np.sin(2.0 * math.pi * 147.5 * t + 0.4)
        + 0.32 * np.sin(2.0 * math.pi * 220.75 * t + 1.2)
        + 0.20 * np.sin(2.0 * math.pi * 294.5 * t + 2.1)
    )
    rocket_mid = loop_filter(rocket_a, lambda y: sos_filter(y, "bandpass", [48, 650], order=3))
    rumble_mid = loop_filter(rumble_a, lambda y: sos_filter(y, "bandpass", [40, 260], order=2))
    wind_mid = loop_filter(wind_a, lambda y: sos_filter(y, "bandpass", [380, 3400], order=2))
    veh_mid = loop_filter(veh_a, lambda y: sos_filter(y, "bandpass", [260, 2200], order=3))
    # Comb-resonated jet air stream gives authentic Wipeout anti-grav / turbine air!
    nozzle_mid = comb_resonator_loop(
        loop_filter(air_pink_1 * turb_mod, lambda y: sos_filter(y, "bandpass", [1100, 7200], order=2)),
        freq_hz=294.0,
        feedback=0.32,
    )

    mono_mid = (
        0.38 * norm_rms(core_mid + 0.48 * beating_mid, 0.22)
        + 0.34 * norm_rms(rocket_mid, 0.22)
        + 0.18 * norm_rms(rumble_mid, 0.22)
        + 0.28 * norm_rms(wind_mid, 0.22)
        + 0.22 * norm_rms(veh_mid, 0.22)
        + 0.24 * norm_rms(nozzle_mid, 0.22)
    )
    mono_mid = loop_filter(mono_mid, lambda y: peaking_eq(y, 3100.0, -3.5, 1.1))
    st_mid = stereo_widen_loop(mono_mid, nozzle_mid + 0.4 * wind_b, width=0.30)
    engine_mid = master_chain(st_mid, peak_db=-5.4, hp_hz=32.0, drive=1.35, is_loop=True)

    # --- 3. engine_high: Full Throttle Afterburner / Wipeout Overdrive ---
    core_hi = phase_mod_tone(
        110.25,
        [(0.5, 0.35), (1.0, 0.85), (1.5, 0.55), (2.0, 0.72), (3.0, 0.44), (4.0, 0.30), (6.0, 0.16)],
        lfo_hz=4.0,
        lfo_depth=0.09,
    )
    turbine_whine = (
        0.40 * np.sin(2.0 * math.pi * 441.0 * t)
        + 0.28 * np.sin(2.0 * math.pi * 661.5 * t + 0.7)
        + 0.18 * np.sin(2.0 * math.pi * 882.5 * t + 1.5)
        + 0.10 * np.sin(2.0 * math.pi * 1323.0 * t + 2.3)
    ) * (0.90 + 0.10 * np.sin(2.0 * math.pi * 3.5 * t))

    rocket_hi = loop_filter(rocket_a, lambda y: sos_filter(y, "bandpass", [50, 950], order=3))
    rumble_hi = loop_filter(rumble_b, lambda y: sos_filter(y, "bandpass", [40, 220], order=2))
    jet_air_hi = loop_filter(wind_b, lambda y: sos_filter(y, "bandpass", [650, 4500], order=2))
    nozzle_hi = comb_resonator_loop(
        loop_filter(air_pink_2 * turb_mod, lambda y: sos_filter(y, "bandpass", [1600, 11500], order=2)),
        freq_hz=441.0,
        feedback=0.38,
    )
    mach_hi_f = loop_filter(mach_hi, lambda y: sos_filter(y, "bandpass", [1800, 8500], order=3))

    mono_hi = (
        0.34 * norm_rms(rocket_hi, 0.22)
        + 0.20 * norm_rms(rumble_hi, 0.22)
        + 0.36 * norm_rms(core_hi, 0.22)
        + 0.30 * norm_rms(jet_air_hi, 0.22)
        + 0.34 * norm_rms(nozzle_hi, 0.22)
        + 0.22 * norm_rms(turbine_whine, 0.22)
        + 0.16 * norm_rms(mach_hi_f, 0.22)
    )
    mono_hi = loop_filter(
        mono_hi,
        lambda y: high_shelf(peaking_eq(y, 3300.0, -3.5, 1.1), 5800.0, +2.5),
    )
    st_hi = stereo_widen_loop(mono_hi, nozzle_hi + 0.5 * jet_air_hi, width=0.38)
    engine_high = master_chain(st_hi, peak_db=-5.0, hp_hz=32.0, drive=1.45, is_loop=True)

    return {
        "engine_low": engine_low,
        "engine_mid": engine_mid,
        "engine_high": engine_high,
    }


def build_shots(src: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """
    4 distinct tactile Light-Jet Rail/Plasma Autocannon variations (Mono, ~180 ms).
    Balanced full-spectrum punch: crisp mechanical breech click + real ballistic
    air crack + tight low chest thump + sleek crystalline plasma-rail discharge.
    """
    variants = [
        ("shot_01", "shot_01", "metal_hit_01", 1.00, 3600.0, 520.0, 250.0, 66.0),
        ("shot_02", "shot_02", "metal_hit_02", 1.05, 3850.0, 560.0, 265.0, 70.0),
        ("shot_03", "shot_03", "metal_hit_04", 0.96, 3350.0, 485.0, 235.0, 62.0),
        ("shot_04", "shot_02", "metal_hit_01", 1.08, 4050.0, 590.0, 275.0, 72.0),
    ]
    out: dict[str, np.ndarray] = {}
    dur = 0.185
    n = int(round(dur * SR))
    t = np.arange(n) / SR

    for idx, (name, bang_key, metal_key, rate_mul, f_hi, f_lo, punch_hi, punch_lo) in enumerate(variants):
        rng = np.random.default_rng(810 + idx)

        # Layer 1: Real ballistic air-crack transient (full mid-high body)
        crack = trim_leading_silence(src[bang_key], thresh_db=-24.0, pre_ms=1.0)
        crack = pitch_shift_resample(crack, rate_mul * 1.18)
        crack = fit_length(crack, n)
        crack = sos_filter(crack, "bandpass", [480, 11500], order=2) * np.exp(-t * 24.0)

        # Layer 2: Real metallic magnetic rail bolt snap (ultra-crisp 0–35 ms)
        mech = trim_leading_silence(src[metal_key], thresh_db=-22.0, pre_ms=0.5)
        mech = pitch_shift_resample(mech, rate_mul * 1.55)
        mech = fit_length(mech, n)
        mech = sos_filter(mech, "bandpass", [1800, 12500], order=2) * np.exp(-t * 65.0)

        # Layer 3: Sculpted plasma air-burst hiss (modern hi-fi muzzle shimmer)
        air_burst = sos_filter(rng.standard_normal(n), "bandpass", [2200, 13000], order=2)
        air_burst *= np.minimum(1.0, t / 0.0015) * np.exp(-t * 36.0)

        # Layer 4: Tight tactile chest thump (fast decay so sub never dominates or muddies rapid fire)
        f_punch = punch_lo + (punch_hi - punch_lo) * np.exp(-t * 68.0)
        ph_punch = 2.0 * math.pi * np.cumsum(f_punch) / SR
        punch = (np.sin(ph_punch) + 0.35 * np.sin(2.0 * ph_punch)) * np.minimum(1.0, t / 0.0015) * np.exp(-t * 38.0)

        # Layer 5: Sleek Tron/Wipeout plasma-rail FM sweep (crystalline & modern)
        f_sweep = f_lo + (f_hi - f_lo) * np.exp(-t * 32.0)
        ph_sweep = 2.0 * math.pi * np.cumsum(f_sweep) / SR
        fm_mod = 2.1 * np.exp(-t * 42.0) * np.sin(ph_sweep * 2.5)
        plasma = (np.sin(ph_sweep + fm_mod) + 0.42 * np.sin(ph_sweep * 1.5)) * np.minimum(1.0, t / 0.0015) * np.exp(-t * 23.0)
        plasma = sos_filter(plasma, "bandpass", [360, 10500], order=2)

        mix = (
            0.46 * norm_active_rms(crack, 0.25)
            + 0.42 * norm_active_rms(plasma, 0.25)
            + 0.34 * norm_active_rms(punch, 0.25)
            + 0.30 * norm_active_rms(mech, 0.25)
            + 0.24 * norm_active_rms(air_burst, 0.25)
        )
        # Sculpted modern tone: carve slight pocket at 3.4 kHz, punch at 180 Hz, crisp sheen at 7.5 kHz
        mix = peaking_eq(mix, 3400.0, -3.0, 1.3)
        mix = peaking_eq(mix, 180.0, +2.0, 1.0)
        mix = high_shelf(mix, 7000.0, +2.0)
        mix = canyon_reverb(mix, rt60=0.22, wet=0.08, predelay_ms=6.0, stereo_out=False, seed=200 + idx)
        mix = fade_in(mix, 0.001)
        out[name] = master_chain(mix, peak_db=-4.0, hp_hz=48.0, drive=1.55)

    return out


def build_impacts(src: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """
    3 cohesive crisp plasma-on-neon-bank ricochet/impact variations (Mono, ~210 ms).
    Real rock/glass/metal strike + electric spark deflection.
    """
    configs = [
        ("impact_01", "rock_breaking_01", "metal_hit_01", 1.12, 2300.0),
        ("impact_02", "rock_falling_01", "metal_hit_02", 1.06, 2050.0),
        ("impact_03", "glass_breaking_01", "metal_hit_04", 1.02, 2500.0),
    ]
    out: dict[str, np.ndarray] = {}
    dur = 0.22
    n = int(round(dur * SR))
    t = np.arange(n) / SR

    for idx, (name, rock_key, metal_key, rate_mul, spark_hz) in enumerate(configs):
        rng = np.random.default_rng(910 + idx)

        rock = trim_leading_silence(src[rock_key], thresh_db=-26.0, pre_ms=1.0)
        rock = pitch_shift_resample(rock, rate_mul)
        rock = fit_length(rock, n) * np.exp(-t * 16.0)
        rock = sos_filter(rock, "bandpass", [450, 6200], order=2)

        metal = trim_leading_silence(src[metal_key], thresh_db=-24.0, pre_ms=0.5)
        metal = pitch_shift_resample(metal, rate_mul * 1.25)
        metal = fit_length(metal, n) * np.exp(-t * 24.0)
        metal = sos_filter(metal, "bandpass", [1200, 9000], order=2)

        spark = sos_filter(rng.standard_normal(n), "bandpass", [2800, 11500], order=2) * np.exp(-t * 42.0)

        f_arc = spark_hz * np.exp(-t * 20.0) + 460.0
        arc = np.sin(2.0 * math.pi * np.cumsum(f_arc) / SR) * np.exp(-t * 34.0)
        thud = np.sin(2.0 * math.pi * np.cumsum(190.0 * np.exp(-t * 50.0) + 85.0) / SR) * np.exp(-t * 36.0)

        mix = (
            0.46 * norm_active_rms(rock, 0.22)
            + 0.36 * norm_active_rms(metal, 0.22)
            + 0.30 * norm_active_rms(thud, 0.22)
            + 0.24 * norm_active_rms(spark, 0.22)
            + 0.18 * norm_active_rms(arc, 0.22)
        )
        mix = canyon_reverb(mix, rt60=0.32, wet=0.14, predelay_ms=9.0, stereo_out=False, seed=300 + idx)
        mix = fade_in(mix, 0.001)
        out[name] = master_chain(mix, peak_db=-4.8, hp_hz=70.0, drive=1.40)

    return out


def build_explosions(src: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """
    Full-spectrum modern cinematic explosions (balanced sub + punchy mid blast + crisp real debris):
      - explode_small_01..03 (Mono, 1.25s): Boats & helis — punchy blast + metallic debris + subtle derez tail
      - explode_jet_01..02   (Mono, 1.35s): Airborne jets — crisp airburst + turbine spin-down + shatter
      - explode_fuel_01..02  (Mono, 1.65s): Fuel depots — volatile tank breach + roaring plasma fireball & crackle
      - explode_bridge       (Stereo, 2.85s): Showstopper — concussive shockwave + seismic sub + collapsing bridge cascade
    """
    out: dict[str, np.ndarray] = {}

    # ---- 1. explode_small (3 cohesive full-spectrum variations) ----
    small_cfgs = [
        ("explode_small_01", "cannon_01", "bang_01", "metal_falling_01", 1.00, 105.0),
        ("explode_small_02", "cannon_04", "bang_02", "breaking_01", 0.96, 98.0),
        ("explode_small_03", "cannon_01", "bang_08", "metal_falling_03", 1.08, 112.0),
    ]
    for idx, (name, blast_k, body_k, deb_k, rate_mul, sub_f0) in enumerate(small_cfgs):
        dur = 1.25
        n = int(round(dur * SR))
        t = np.arange(n) / SR
        rng = np.random.default_rng(410 + idx)

        # Real explosive blast crack + body
        blast = trim_leading_silence(src[blast_k], thresh_db=-24.0, pre_ms=1.5)
        blast = fit_length(pitch_shift_resample(blast, rate_mul), n)
        blast = sos_filter(blast, "bandpass", [85, 6500], order=2)

        body = trim_leading_silence(src[body_k], thresh_db=-24.0, pre_ms=1.0)
        body = fit_length(pitch_shift_resample(body, rate_mul * 0.88), n)
        body = sos_filter(body, "bandpass", [90, 2600], order=2)

        # Real metallic shrapnel & wireframe shatter
        debris = trim_leading_silence(src[deb_k], thresh_db=-28.0, pre_ms=1.0)
        debris = fit_length(pitch_shift_resample(debris, rate_mul * 1.05), n, offset=int(0.035 * SR))
        debris = sos_filter(debris, "bandpass", [1100, 8500], order=2)

        # Warm blast-wave punch & crack
        crack = sos_filter(rng.standard_normal(n), "bandpass", [300, 5200], order=2)
        crack *= np.minimum(1.0, t / 0.002) * np.exp(-t * 8.5)

        # Controlled LFE sub-punch
        f_sub = 34.0 + (sub_f0 - 34.0) * np.exp(-t * 10.0)
        sub = np.sin(2.0 * math.pi * np.cumsum(f_sub) / SR) * np.minimum(1.0, t / 0.003) * np.exp(-t * 4.5)

        # Subtle Tron digital-core derez resonance
        f_derez = 460.0 * np.exp(-t * 4.2) + 82.0
        derez = (
            np.sin(2.0 * math.pi * np.cumsum(f_derez) / SR)
            + 0.45 * np.sin(2.0 * math.pi * np.cumsum(f_derez * 1.498) / SR)
        ) * np.exp(-t * 5.2) * np.minimum(1.0, t / 0.012)

        mix = (
            0.52 * norm_active_rms(blast, 0.24)
            + 0.44 * norm_active_rms(body, 0.24)
            + 0.44 * norm_active_rms(sub, 0.24)
            + 0.34 * norm_active_rms(crack, 0.24)
            + 0.24 * norm_active_rms(debris, 0.24)
            + 0.16 * norm_active_rms(derez, 0.24)
        )
        mix = peaking_eq(mix, 240.0, -2.0, 1.0)
        mix = canyon_reverb(mix, rt60=0.72, wet=0.22, predelay_ms=14.0, stereo_out=False, seed=400 + idx)
        mix *= np.exp(-np.maximum(0.0, t - 0.58) * 3.4)
        out[name] = master_chain(mix, peak_db=-3.6, hp_hz=30.0, drive=1.90)

    # ---- 2. explode_jet (2 airborne variations) ----
    jet_cfgs = [
        ("explode_jet_01", "cannon_03", "fw_02", "glass_breaking_01", 1.06),
        ("explode_jet_02", "cannon_04", "fw_01", "metal_falling_03", 0.98),
    ]
    for idx, (name, blast_k, crackle_k, shatter_k, rate_mul) in enumerate(jet_cfgs):
        dur = 1.35
        n = int(round(dur * SR))
        t = np.arange(n) / SR
        rng = np.random.default_rng(510 + idx)

        blast = trim_leading_silence(src[blast_k], thresh_db=-24.0, pre_ms=1.0)
        blast = fit_length(pitch_shift_resample(blast, rate_mul * 1.15), n)
        blast = sos_filter(blast, "highpass", 150, order=2)

        air_c = trim_leading_silence(src[crackle_k], thresh_db=-28.0, pre_ms=1.0)
        air_c = fit_length(pitch_shift_resample(air_c, rate_mul), n, offset=int(0.015 * SR))
        air_c = sos_filter(air_c, "bandpass", [1400, 12500], order=2)

        shatter = trim_leading_silence(src[shatter_k], thresh_db=-26.0, pre_ms=1.0)
        shatter = fit_length(pitch_shift_resample(shatter, rate_mul * 1.12), n, offset=int(0.025 * SR))
        shatter = sos_filter(shatter, "bandpass", [1800, 13500], order=2)

        # Supersonic air-shear whoosh
        whoosh_src = fit_length(src["wind2"][int(3.0 * SR) :], n)
        whoosh_air = sos_filter(rng.standard_normal(n), "bandpass", [1400, 11000], order=2)
        whoosh = (0.55 * norm_rms(whoosh_src, 0.22) + 0.45 * norm_rms(whoosh_air, 0.22))
        whoosh *= np.minimum(1.0, t / 0.035) * np.exp(-t * 3.2)

        # Dying Light-Jet turbine spin-down shriek
        f_turb = 1850.0 * np.exp(-t * 3.0) + 180.0
        ph_turb = 2.0 * math.pi * np.cumsum(f_turb) / SR
        turbine = (np.sin(ph_turb) + 0.40 * np.sin(ph_turb * 1.5)) * np.minimum(1.0, t / 0.012) * np.exp(-t * 3.4)

        f_sub = 44.0 + 115.0 * np.exp(-t * 12.0)
        sub = np.sin(2.0 * math.pi * np.cumsum(f_sub) / SR) * np.minimum(1.0, t / 0.002) * np.exp(-t * 4.8)

        mix = (
            0.48 * norm_active_rms(blast, 0.24)
            + 0.44 * norm_active_rms(sub, 0.24)
            + 0.38 * norm_active_rms(whoosh, 0.24)
            + 0.28 * norm_active_rms(shatter, 0.24)
            + 0.24 * norm_active_rms(air_c, 0.24)
            + 0.28 * norm_active_rms(turbine, 0.24)
        )
        mix = high_shelf(mix, 6000.0, +1.0)
        mix = canyon_reverb(mix, rt60=0.82, wet=0.22, predelay_ms=16.0, stereo_out=False, seed=500 + idx)
        mix *= np.exp(-np.maximum(0.0, t - 0.65) * 3.2)
        out[name] = master_chain(mix, peak_db=-3.6, hp_hz=35.0, drive=1.80)

    # ---- 3. explode_fuel (2 volatile liquid-plasma fireball variations) ----
    fuel_cfgs = [
        ("explode_fuel_01", "bang_03", "fw_04", 0.0, 1.00),
        ("explode_fuel_02", "cannon_02", "fw_02", 0.6, 0.94),
    ]
    for idx, (name, pop_k, fizz_k, fire_off, rate_mul) in enumerate(fuel_cfgs):
        dur = 1.65
        n = int(round(dur * SR))
        t = np.arange(n) / SR
        rng = np.random.default_rng(610 + idx)

        # Pressurized tank breach pop
        pop = trim_leading_silence(src[pop_k], thresh_db=-24.0, pre_ms=1.0)
        pop = fit_length(pitch_shift_resample(pop, rate_mul), n)

        # Real fire crackle & burning mid-roar
        fire = fit_length(src["fire_crackle"][int(fire_off * SR) :], n)
        fire_env = np.minimum(1.0, t / 0.045) * np.exp(-np.maximum(0.0, t - 0.16) * 2.2)
        fire_roar = sos_filter(fire, "bandpass", [220, 4200], order=2) * fire_env

        # Blossoming liquid-plasma fireball swoosh (broadband turbulent flame roar!)
        flame_noise = rng.standard_normal(n)
        flame_mid = sos_filter(flame_noise, "bandpass", [260, 2600], order=2) * (
            np.minimum(1.0, t / 0.075) * np.exp(-np.maximum(0.0, t - 0.14) * 2.4)
        )
        # Sparkling volatile fuel sizzle / plasma hiss (controlled 2.4–8.5 kHz)
        sizzle_mod = 0.65 + 0.35 * np.abs(sos_filter(rng.standard_normal(n), "lowpass", 28, order=2)) * 8.0
        flame_sizzle = sos_filter(rng.standard_normal(n), "bandpass", [2400, 8500], order=2) * np.minimum(1.5, sizzle_mod)
        flame_sizzle *= np.minimum(1.0, t / 0.03) * np.exp(-np.maximum(0.0, t - 0.12) * 2.5)

        # Real firework spark fizz
        fizz = trim_leading_silence(src[fizz_k], thresh_db=-28.0, pre_ms=1.0)
        fizz = fit_length(pitch_shift_resample(fizz, rate_mul * 1.10), n, offset=int(0.025 * SR))
        fizz = sos_filter(fizz, "bandpass", [1800, 8000], order=2) * np.exp(-t * 2.2)

        # Rocket ignition low-mid combustion swell
        ignite = fit_length(src["rocket_engine"][int(0.4 * SR) :], n)
        ignite = sos_filter(ignite, "bandpass", [70, 1400], order=2) * (
            np.minimum(1.0, t / 0.06) * np.exp(-np.maximum(0.0, t - 0.16) * 2.3)
        )

        # Blossoming warm fireball sub-wave
        f_sub = 36.0 + 78.0 * np.exp(-t * 6.5)
        sub = np.sin(2.0 * math.pi * np.cumsum(f_sub) / SR) * np.minimum(1.0, t / 0.015) * np.exp(-t * 3.0)

        mix = (
            0.44 * norm_active_rms(pop, 0.24)
            + 0.48 * norm_active_rms(flame_mid, 0.24)
            + 0.46 * norm_active_rms(ignite, 0.24)
            + 0.44 * norm_active_rms(sub, 0.24)
            + 0.22 * norm_active_rms(flame_sizzle, 0.24)
            + 0.20 * norm_active_rms(fizz, 0.24)
            + 0.26 * norm_active_rms(fire_roar, 0.24)
        )
        mix = peaking_eq(mix, 180.0, +2.0, 0.9)
        mix = canyon_reverb(mix, rt60=0.92, wet=0.22, predelay_ms=18.0, stereo_out=False, seed=600 + idx)
        mix *= np.exp(-np.maximum(0.0, t - 0.95) * 3.0)
        out[name] = master_chain(mix, peak_db=-3.4, hp_hz=30.0, drive=1.85)

    # ---- 4. explode_bridge (WIDE STEREO SHOWSTOPPER, 2.85 s) ----
    dur = 2.85
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    rng_l = np.random.default_rng(771)
    rng_r = np.random.default_rng(772)

    # 1. Dual stereo shockwave crack (heavy real cannons + crisp broadband stereo blast wave)
    blast_l = fit_length(trim_leading_silence(src["cannon_02"], thresh_db=-24.0, pre_ms=1.0), n)
    blast_r = fit_length(
        pitch_shift_resample(trim_leading_silence(src["cannon_01"], thresh_db=-24.0, pre_ms=1.0), 0.93),
        n,
        offset=int(0.008 * SR),
    )
    shock_st = np.column_stack([norm_active_rms(blast_l, 0.25), norm_active_rms(blast_r, 0.25)])

    # Wide stereo blast-wave roar & air-rip (gives huge cinema presence in 300–8000 Hz!)
    wave_env = (np.minimum(1.0, t / 0.004) * np.exp(-t * 2.2) + 0.45 * np.minimum(1.0, np.maximum(0.0, t - 0.16) / 0.04) * np.exp(-np.maximum(0.0, t - 0.16) * 1.9))[:, None]
    wave_st = np.column_stack([
        sos_filter(rng_l.standard_normal(n), "bandpass", [220, 7500], order=2),
        sos_filter(rng_r.standard_normal(n), "bandpass", [220, 7500], order=2),
    ]) * wave_env

    # 2. Colossal seismic sub-bass drop (balanced RMS so it hits hard without drowning the collapse)
    dist = trim_leading_silence(src["distant_explosion"], thresh_db=-28.0, pre_ms=2.0)
    dist_l = fit_length(dist, n)
    dist_r = fit_length(pitch_shift_resample(dist, 0.985), n, offset=int(0.012 * SR))
    dist_st = sos_filter(np.column_stack([dist_l, dist_r]), "bandpass", [32, 360], order=2)

    f_lfe = 29.0 + 68.0 * np.exp(-t * 5.2)
    lfe = np.sin(2.0 * math.pi * np.cumsum(f_lfe) / SR) * np.minimum(1.0, t / 0.005) * np.exp(-t * 2.0)
    lfe_st = np.column_stack([lfe, lfe])

    # 3. Structural collapse cascade: bridge splits down the middle and plunges L/R into the neon river!
    deb_events = [
        ("breaking_01", 0.04, -0.70, 0.88, 0.65),
        ("breaking_02", 0.11, +0.72, 0.92, 0.62),
        ("glass_breaking_01", 0.15, -0.45, 0.95, 0.48),
        ("metal_falling_01", 0.24, -0.58, 0.82, 0.58),
        ("rock_falling_01", 0.30, +0.60, 0.85, 0.55),
        ("cannon_04", 0.20, +0.32, 0.72, 0.52),  # Secondary pylon detonation
        ("metal_falling_03", 0.48, +0.48, 0.76, 0.52),
        ("rock_breaking_01", 0.66, -0.50, 0.78, 0.45),
        ("metal_hit_02", 0.02, 0.0, 0.65, 0.42),  # Initial steel girder shear snap
    ]
    collapse_st = np.zeros((n, 2))
    for key, onset_s, pan_val, r_mul, gain in deb_events:
        seg = trim_leading_silence(src[key], thresh_db=-30.0, pre_ms=1.0)
        seg = pitch_shift_resample(seg, r_mul)
        seg = fit_length(seg, n, offset=int(onset_s * SR))
        collapse_st += gain * pan_mono_to_stereo(norm_active_rms(seg, 0.25), pan_val)
    collapse_st = sos_filter(collapse_st, "highpass", 240, order=2)

    # 4. Roaring canyon fireball surge
    roar_l = fit_length(src["rocket_engine"][int(0.2 * SR) :], n)
    roar_r = fit_length(src["rocket_engine"][int(1.6 * SR) :], n)
    roar_env = (np.minimum(1.0, t / 0.05) * np.exp(-np.maximum(0.0, t - 0.25) * 1.55))[:, None]
    roar_st = sos_filter(np.column_stack([roar_l, roar_r]), "bandpass", [70, 2400], order=2) * roar_env

    # 5. Cinematic Tron power-grid derez chord (dark D-minor fifth power-down)
    f_grid = 294.0 * np.exp(-t * 1.8) + 46.0
    ph_g1 = 2.0 * math.pi * np.cumsum(f_grid) / SR
    ph_g2 = 2.0 * math.pi * np.cumsum(f_grid * 1.498) / SR
    grid_env = np.minimum(1.0, t / 0.025) * np.exp(-t * 1.9)
    grid_st = np.column_stack([
        (np.sin(ph_g1) + 0.45 * np.sin(ph_g2)) * grid_env,
        (np.sin(ph_g1 + 0.5) + 0.45 * np.sin(ph_g2 + 1.1)) * grid_env,
    ])

    mix_bridge = (
        0.54 * shock_st
        + 0.46 * norm_active_rms(lfe_st, 0.28)
        + 0.46 * norm_active_rms(roar_st, 0.28)
        + 0.44 * norm_active_rms(wave_st, 0.26)
        + 0.36 * norm_active_rms(dist_st, 0.26)
        + 0.34 * norm_active_rms(collapse_st, 0.24)
        + 0.24 * norm_active_rms(grid_st, 0.24)
    )
    mix_bridge = peaking_eq(peaking_eq(mix_bridge, 120.0, +2.5, 0.9), 4200.0, -2.5, 1.0)
    mix_bridge = canyon_reverb(mix_bridge, rt60=1.35, wet=0.28, predelay_ms=22.0, stereo_out=True, seed=777)
    mix_bridge *= np.exp(-np.maximum(0.0, t - 1.65) * 2.4)[:, None]
    out["explode_bridge"] = master_chain(mix_bridge, peak_db=-2.8, hp_hz=28.0, drive=2.25)

    return out


def glass_bell_note(
    n: int,
    start_s: float,
    freq: float,
    decay: float,
    brightness: float = 1.0,
    detune_cents: float = 4.5,
) -> np.ndarray:
    """
    Modern cinematic glass-bell / holographic UI tone (stereo, detuned partials,
    subtle metallic FM attack transient, smooth natural decay).
    """
    t = np.arange(n) / SR
    dt = np.maximum(0.0, t - start_s)
    active = (t >= start_s).astype(np.float64)
    atk = np.minimum(1.0, dt / 0.004)
    env = active * atk * np.exp(-dt * decay)
    env_hi = active * atk * np.exp(-dt * (decay * 2.4))

    ratio = 2.0 ** (detune_cents / 1200.0)
    osc_a = np.zeros(n)
    osc_b = np.zeros(n)
    for out_arr, mul in [(osc_a, 1.0 / math.sqrt(ratio)), (osc_b, math.sqrt(ratio))]:
        f = freq * mul
        fm = 0.45 * brightness * np.exp(-dt * 26.0) * np.sin(2.0 * math.pi * f * 2.756 * dt)
        out_arr[:] = (
            1.00 * np.sin(2.0 * math.pi * f * dt + fm) * env
            + 0.36 * brightness * np.sin(2.0 * math.pi * f * 2.0 * dt + 0.3) * env_hi
            + 0.16 * brightness * np.sin(2.0 * math.pi * f * 3.0 * dt + 0.9) * env_hi
            + 0.08 * brightness * np.sin(2.0 * math.pi * f * 4.0 * dt + 1.5) * np.exp(-dt * decay * 4.0) * active
        )
    # Cross-blended stereo unison: wide & shimmering, always mono-compatible (Corr ~ +0.8)
    return np.column_stack([0.74 * osc_a + 0.38 * osc_b, 0.38 * osc_a + 0.74 * osc_b])


def build_flight_and_crash(src: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """
    Player flight showpieces:
      - launch (Stereo, 1.30s): Magnetic catapult release + Light-Jet turbine spool-up & afterburner surge
      - crash  (Stereo wide, 1.85s): Visceral hull impact + metallic/glass shatter + catastrophic core shutdown
    """
    out: dict[str, np.ndarray] = {}

    # ---- 1. launch (Stereo, 1.30 s) ----
    dur = 1.30
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    rng_l = np.random.default_rng(1001)
    rng_r = np.random.default_rng(1002)

    # Mechanical launch clamp release (0-90 ms)
    clamp = trim_leading_silence(src["metal_hit_02"], thresh_db=-24.0, pre_ms=1.0)
    clamp = fit_length(pitch_shift_resample(clamp, 0.92), n)
    clamp_st = np.column_stack([
        clamp,
        fit_length(pitch_shift_resample(trim_leading_silence(src["metal_hit_04"], thresh_db=-24.0, pre_ms=1.0), 1.08), n, offset=int(0.012 * SR)),
    ])
    clamp_st = sos_filter(clamp_st, "bandpass", [220, 6500], order=2) * np.exp(-t * 14.0)[:, None]

    # Real rocket afterburner ignition surge
    rk_l = fit_length(src["rocket_engine"][int(0.3 * SR) :], n)
    rk_r = fit_length(src["rocket_engine"][int(1.8 * SR) :], n)
    surge_env = (np.minimum(1.0, t / 0.16) * np.exp(-np.maximum(0.0, t - 0.38) * 3.8))[:, None]
    rocket_st = sos_filter(np.column_stack([rk_l, rk_r]), "bandpass", [50, 2600], order=2) * surge_env

    # Rising broadband jet-nozzle air whoosh (rich mid-high sweep as velocity spikes)
    air_l = sos_filter(rng_l.standard_normal(n), "bandpass", [420, 9500], order=2)
    air_r = sos_filter(rng_r.standard_normal(n), "bandpass", [420, 9500], order=2)
    air_mid = 0.5 * (air_l + air_r)
    air_env = (np.sin(np.minimum(1.0, t / 0.42) * math.pi / 2.0) ** 1.6 * np.exp(-np.maximum(0.0, t - 0.36) * 4.2))[:, None]
    air_st = np.column_stack([0.65 * air_mid + 0.35 * air_l, 0.65 * air_mid + 0.35 * air_r]) * air_env

    # Sleek Tron Light-Jet magnetic turbine spool-up (D2 -> D4 + fifth harmonic shimmer)
    f_spool = 73.5 * (3.2 ** np.minimum(1.0, (t / 0.52) ** 0.85))
    ph1 = 2.0 * math.pi * np.cumsum(f_spool) / SR
    ph2 = 2.0 * math.pi * np.cumsum(f_spool * 1.5) / SR
    ph3 = 2.0 * math.pi * np.cumsum(f_spool * 2.0) / SR
    spool_env = np.minimum(1.0, t / 0.10) * np.exp(-np.maximum(0.0, t - 0.42) * 4.0)
    spool_c = (0.75 * np.sin(ph1) + 0.50 * np.sin(ph2) + 0.35 * np.sin(ph3)) * spool_env
    spool_s = (0.35 * np.sin(ph2 + 0.7) + 0.25 * np.sin(ph3 + 1.3)) * spool_env
    spool_st = np.column_stack([spool_c + 0.22 * spool_s, spool_c - 0.22 * spool_s])

    # Tight catapult ignition thump at t=0.02s
    dt_thump = np.maximum(0.0, t - 0.015)
    f_thump = 46.0 + 95.0 * np.exp(-dt_thump * 18.0)
    thump = (t >= 0.015) * np.sin(2.0 * math.pi * np.cumsum(f_thump) / SR) * np.minimum(1.0, dt_thump / 0.005) * np.exp(-dt_thump * 6.5)
    thump_st = np.column_stack([thump, thump])

    mix_launch = (
        0.44 * norm_active_rms(rocket_st, 0.24)
        + 0.40 * norm_active_rms(spool_st, 0.24)
        + 0.34 * norm_active_rms(air_st, 0.24)
        + 0.34 * norm_active_rms(thump_st, 0.24)
        + 0.28 * norm_active_rms(clamp_st, 0.24)
    )
    mix_launch = canyon_reverb(mix_launch, rt60=0.65, wet=0.18, predelay_ms=14.0, stereo_out=True, seed=1010)
    mix_launch *= np.exp(-np.maximum(0.0, t - 0.78) * 5.2)[:, None]
    out["launch"] = master_chain(mix_launch, peak_db=-3.8, hp_hz=32.0, drive=1.55)

    # ---- 2. crash (Stereo wide, 1.85 s) ----
    dur = 1.85
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    rng_l = np.random.default_rng(1101)
    rng_r = np.random.default_rng(1102)

    # Massive stereo impact blast
    imp_l = fit_length(trim_leading_silence(src["cannon_02"], thresh_db=-24.0, pre_ms=1.0), n)
    imp_r = fit_length(pitch_shift_resample(trim_leading_silence(src["bang_03"], thresh_db=-24.0, pre_ms=1.0), 0.95), n, offset=int(0.005 * SR))
    imp_st = np.column_stack([norm_active_rms(imp_l, 0.26), norm_active_rms(imp_r, 0.26)])

    # Heavy crunching hull metal + canopy glass shatter across stereo field
    crunch_events = [
        ("metal_hit_04", 0.00, 0.0, 0.72, 0.65),
        ("glass_breaking_01", 0.015, -0.55, 1.02, 0.55),
        ("breaking_01", 0.03, +0.60, 0.90, 0.55),
        ("metal_falling_01", 0.14, -0.45, 0.85, 0.45),
        ("breaking_02", 0.22, +0.50, 0.82, 0.42),
        ("metal_falling_03", 0.36, -0.35, 0.78, 0.36),
    ]
    crunch_st = np.zeros((n, 2))
    for key, onset_s, pan_val, r_mul, gain in crunch_events:
        seg = trim_leading_silence(src[key], thresh_db=-28.0, pre_ms=1.0)
        seg = fit_length(pitch_shift_resample(seg, r_mul), n, offset=int(onset_s * SR))
        crunch_st += gain * pan_mono_to_stereo(norm_active_rms(seg, 0.24), pan_val)
    crunch_st = sos_filter(crunch_st, "highpass", 180, order=2)

    # Deep concussive sub-impact
    f_sub = 26.0 + 72.0 * np.exp(-t * 6.5)
    sub = np.sin(2.0 * math.pi * np.cumsum(f_sub) / SR) * np.minimum(1.0, t / 0.003) * np.exp(-t * 2.6)
    sub_st = np.column_stack([sub, sub])

    # Catastrophic Light-Jet power-core flameout / derez whine
    f_die = 760.0 * np.exp(-t * 2.8) + 48.0
    ph_d1 = 2.0 * math.pi * np.cumsum(f_die) / SR
    ph_d2 = 2.0 * math.pi * np.cumsum(f_die * 1.498) / SR
    fm_die = 1.4 * np.exp(-t * 2.5) * np.sin(ph_d1 * 2.0)
    die_env = np.minimum(1.0, t / 0.015) * np.exp(-t * 2.6)
    die_st = np.column_stack([
        (np.sin(ph_d1 + fm_die) + 0.45 * np.sin(ph_d2)) * die_env,
        (np.sin(ph_d1 + fm_die + 0.5) + 0.45 * np.sin(ph_d2 + 1.0)) * die_env,
    ])

    # Broadband hull-explosion fireball roar
    roar_st = np.column_stack([
        sos_filter(rng_l.standard_normal(n), "bandpass", [180, 6200], order=2),
        sos_filter(rng_r.standard_normal(n), "bandpass", [180, 6200], order=2),
    ]) * (np.minimum(1.0, t / 0.004) * np.exp(-t * 3.1))[:, None]

    mix_crash = (
        0.52 * imp_st
        + 0.44 * norm_active_rms(sub_st, 0.26)
        + 0.42 * norm_active_rms(crunch_st, 0.25)
        + 0.36 * norm_active_rms(roar_st, 0.24)
        + 0.26 * norm_active_rms(die_st, 0.24)
    )
    mix_crash = peaking_eq(mix_crash, 140.0, +2.0, 0.9)
    mix_crash = canyon_reverb(mix_crash, rt60=1.05, wet=0.25, predelay_ms=18.0, stereo_out=True, seed=1110)
    mix_crash *= np.exp(-np.maximum(0.0, t - 1.15) * 3.8)[:, None]
    out["crash"] = master_chain(mix_crash, peak_db=-3.0, hp_hz=28.0, drive=2.0)

    return out


def build_enemy_and_fuel_loops(src: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """
    Remaining 4 continuous seamless loops:
      - jet_pass   (Mono, 3.0s): Supersonic enemy fighter afterburner scream (panned & doppler-shifted live)
      - heli_rotor (Mono, 2.0s): Real twin-blade helicopter chop + stealth turbine shaft hum
      - refuel     (Stereo, 2.0s): Tactile plasma-conduit energy siphon (rises in pitch as tank fills)
      - low_fuel   (Stereo, 1.0s): Modern fighter-jet cockpit dual-pulse master-caution chime
    """
    out: dict[str, np.ndarray] = {}

    # ---- 1. jet_pass (Mono, 3.0 s seamless loop) ----
    dur = 3.0
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    rk = make_seamless_loop(src["rocket_engine"], dur, 0.7, start_sec=0.8)
    wd = make_seamless_loop(src["wind2"], dur, 0.7, start_sec=8.0)
    pink = seamless_pink_noise(n, seed=1201)
    turb = 0.85 + 0.10 * np.sin(2.0 * math.pi * 1.0 * t) + 0.05 * np.sin(2.0 * math.pi * 2.0 * t + 1.2)

    rk_f = loop_filter(rk, lambda y: sos_filter(y, "bandpass", [65, 1600], order=3))
    wd_f = loop_filter(wd, lambda y: sos_filter(y, "bandpass", [500, 4200], order=2))
    # Comb-resonated jet intake shriek (exact periodic)
    nozzle = comb_resonator_loop(
        loop_filter(pink * turb, lambda y: sos_filter(y, "bandpass", [1400, 11500], order=2)),
        freq_hz=588.0,
        feedback=0.44,
    )
    # High-velocity supersonic turbine whine (exact integer cycles over 3.0s)
    whine = (
        0.45 * np.sin(2.0 * math.pi * 588.0 * t)
        + 0.30 * np.sin(2.0 * math.pi * 882.0 * t + 0.6)
        + 0.16 * np.sin(2.0 * math.pi * 1176.0 * t + 1.4)
    ) * (0.88 + 0.12 * np.sin(2.0 * math.pi * 3.0 * t))

    jet_mono = (
        0.42 * norm_rms(rk_f, 0.22)
        + 0.38 * norm_rms(nozzle, 0.22)
        + 0.32 * norm_rms(wd_f, 0.22)
        + 0.24 * norm_rms(whine, 0.22)
    )
    jet_mono = loop_filter(jet_mono, lambda y: peaking_eq(y, 3200.0, -2.5, 1.0))
    out["jet_pass"] = master_chain(jet_mono, peak_db=-4.8, hp_hz=45.0, drive=1.5, is_loop=True)

    # ---- 2. heli_rotor (Mono, 2.0 s seamless loop) ----
    dur = 2.0
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    # Real field-recorded helicopter at rock-steady 8.5 Hz blade chop (exact 17 cycles / 2.0s)
    heli_real = make_seamless_loop(src["helicopter"], dur, 0.45, start_sec=0.45)
    heli_real = loop_filter(heli_real, lambda y: sos_filter(y, "bandpass", [36, 4800], order=2))

    # Blade-pass modulation at exact 8.5 Hz (17 cycles per 2.0s -> zero loop seam!)
    blade_hz = 8.5
    blade_pulse = (0.5 + 0.5 * np.sin(2.0 * math.pi * blade_hz * t)) ** 2.6
    # Sculpted blade-vortex air thump + high-velocity blade-tip swish
    pink_h = seamless_pink_noise(n, seed=1202)
    tip_swish = loop_filter(pink_h, lambda y: sos_filter(y, "bandpass", [900, 6200], order=2)) * (0.25 + 0.75 * blade_pulse)
    # Low pressure thump synced with blade beat
    thump_h = np.sin(2.0 * math.pi * 59.5 * t) * (0.30 + 0.70 * blade_pulse)
    # Modern stealth-chopper turbine shaft whine
    shaft = (
        0.50 * np.sin(2.0 * math.pi * 294.0 * t)
        + 0.28 * np.sin(2.0 * math.pi * 588.0 * t + 0.8)
    ) * (0.90 + 0.10 * np.sin(2.0 * math.pi * blade_hz * t))

    heli_mono = (
        0.60 * norm_rms(heli_real, 0.22)
        + 0.28 * norm_rms(tip_swish, 0.22)
        + 0.24 * norm_rms(thump_h, 0.22)
        + 0.16 * norm_rms(shaft, 0.22)
    )
    out["heli_rotor"] = master_chain(heli_mono, peak_db=-5.0, hp_hz=32.0, drive=1.4, is_loop=True)

    # ---- 3. refuel (Stereo, 2.0 s seamless loop) ----
    dur = 2.0
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    # Smooth 6 Hz plasma energy siphon cadence (12 exact cycles / 2.0s)
    pulse = 0.58 + 0.42 * np.sin(2.0 * math.pi * 6.0 * t)
    # Warm D-major resonant plasma-beam harmonic (phase-coherent mid + gentle shimmer side)
    beam_mid = (
        0.65 * np.sin(2.0 * math.pi * 220.5 * t)
        + 0.48 * np.sin(2.0 * math.pi * 294.0 * t + 0.4)
        + 0.30 * np.sin(2.0 * math.pi * 441.0 * t + 0.9)
        + 0.16 * np.sin(2.0 * math.pi * 661.5 * t + 1.5)
    ) * pulse
    beam_side = (
        0.35 * np.sin(2.0 * math.pi * 441.5 * t + 0.8)
        + 0.24 * np.sin(2.0 * math.pi * 662.0 * t + 1.9)
    ) * pulse
    beam_st = np.column_stack([beam_mid + 0.26 * beam_side, beam_mid - 0.26 * beam_side])

    # Silky pressurized plasma-flow air rush
    flow_m = loop_filter(seamless_pink_noise(n, seed=1203), lambda y: sos_filter(y, "bandpass", [1100, 7500], order=2)) * (0.65 + 0.35 * pulse)
    flow_s = loop_filter(seamless_pink_noise(n, seed=1204), lambda y: sos_filter(y, "bandpass", [1400, 8200], order=2)) * (0.65 + 0.35 * pulse)
    flow_st = np.column_stack([flow_m + 0.32 * flow_s, flow_m - 0.32 * flow_s])
    # Subtle real liquid-fire crackle texture
    crackle = make_seamless_loop(src["fire_crackle"], dur, 0.4, start_sec=0.2)
    crackle_f = loop_filter(crackle, lambda y: sos_filter(y, "bandpass", [1800, 8500], order=2))

    ref_st = (
        0.58 * norm_rms(beam_st, 0.22)
        + 0.28 * norm_rms(flow_st, 0.22)
        + 0.16 * norm_rms(np.column_stack([crackle_f, crackle_f]), 0.22)
    )
    out["refuel"] = master_chain(ref_st, peak_db=-5.6, hp_hz=80.0, drive=1.25, is_loop=True)

    # ---- 4. low_fuel (Stereo, 1.0 s seamless loop, bus='ui') ----
    dur = 1.0
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    # Modern fighter-jet cockpit dual-pulse master-caution chime (0.02-0.145s, 0.21-0.335s, silent tail)
    def smooth_gate(start: float, end: float, ramp: float = 0.008) -> np.ndarray:
        up = np.clip((t - start) / ramp, 0.0, 1.0)
        dn = np.clip((end - t) / ramp, 0.0, 1.0)
        return 0.5 * (1.0 - np.cos(math.pi * np.minimum(up, dn)))

    g1 = smooth_gate(0.02, 0.145, 0.007)
    g2 = smooth_gate(0.21, 0.335, 0.007)
    # Phase-coherent centered avionics bell-chime with subtle stereo air (Corr > +0.85)
    def cockpit_tone(freq: float, env: np.ndarray) -> np.ndarray:
        mid = (
            1.00 * np.sin(2.0 * math.pi * freq * t)
            + 0.32 * np.sin(2.0 * math.pi * freq * 0.5 * t)
            + 0.24 * np.sin(2.0 * math.pi * freq * 1.5 * t + 0.4)
            + 0.12 * np.sin(2.0 * math.pi * freq * 2.0 * t + 0.9)
        ) * env
        side = (0.14 * np.sin(2.0 * math.pi * freq * 1.5 * t + 1.9)) * env
        return np.column_stack([mid + side, mid - side])

    warn = cockpit_tone(987.77, g1) + 0.92 * cockpit_tone(880.0, g2)
    warn = canyon_reverb(warn, rt60=0.22, wet=0.14, predelay_ms=8.0, stereo_out=True, seed=1220)
    warn *= np.minimum(1.0, (1.0 - t) / 0.04)[:, None]  # guarantee exact 0 at boundary
    out["low_fuel"] = master_chain(warn, peak_db=-5.2, hp_hz=180.0, drive=1.15, is_loop=True)

    return out


def build_ui_cues(src: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """
    Modern cinematic Tron: Legacy / Wipeout UI & game-state cues (all Stereo, D-rooted):
      - checkpoint (1.15s): Radiant holographic sector-cleared major-9th chime
      - fuel_full  (0.58s): Crisp pneumatic/magnetic latch + clean cockpit confirmation chime
      - extra_life (1.35s): Prestige D-major 9th crystalline fanfare + analog pad swell
      - respawn    (0.85s): Light-Jet holographic grid re-rez whoosh + harmonic lock-in
      - game_over  (2.45s): Dark D-minor cinematic sub-brass power-down sting
    """
    out: dict[str, np.ndarray] = {}

    # ---- 1. checkpoint (Stereo, 1.15 s) ----
    dur = 1.15
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    # D5 -> A5 + D6 + E6 shimmering holographic chord
    chime = (
        0.75 * glass_bell_note(n, 0.00, 587.33, decay=4.6, brightness=0.95)
        + 0.95 * glass_bell_note(n, 0.10, 880.00, decay=3.2, brightness=1.05)
        + 0.65 * glass_bell_note(n, 0.105, 1174.66, decay=3.5, brightness=1.10)
        + 0.42 * glass_bell_note(n, 0.115, 1318.51, decay=3.8, brightness=0.90)
    )
    # Warm resonant sub-pad glow in D3/A3 (phase-coherent stereo)
    pad_env = (np.minimum(1.0, t / 0.08) * np.exp(-np.maximum(0.0, t - 0.12) * 3.0))[:, None]
    pad_m = 0.6 * np.sin(2.0 * math.pi * 146.83 * t) + 0.4 * np.sin(2.0 * math.pi * 220.0 * t + 0.4)
    pad_s = 0.25 * np.sin(2.0 * math.pi * 293.66 * t + 1.2)
    pad = np.column_stack([pad_m + 0.25 * pad_s, pad_m - 0.25 * pad_s]) * pad_env

    mix_cp = 0.72 * norm_active_rms(chime, 0.22) + 0.28 * norm_active_rms(pad, 0.22)
    mix_cp = canyon_reverb(mix_cp, rt60=0.85, wet=0.28, predelay_ms=14.0, stereo_out=True, seed=1301)
    mix_cp *= np.exp(-np.maximum(0.0, t - 0.75) * 6.0)[:, None]
    out["checkpoint"] = master_chain(mix_cp, peak_db=-4.5, hp_hz=60.0, drive=1.15)

    # ---- 2. fuel_full (Stereo, 0.58 s) ----
    dur = 0.58
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    # Crisp micro magnetic fuel-lock click at t=0
    latch = trim_leading_silence(src["metal_hit_01"], thresh_db=-24.0, pre_ms=0.5)
    latch = fit_length(pitch_shift_resample(latch, 1.45), n) * np.exp(-t * 48.0)
    latch_st = np.column_stack([latch, latch])

    tones = (
        0.80 * glass_bell_note(n, 0.00, 880.00, decay=9.5, brightness=0.90)
        + 1.00 * glass_bell_note(n, 0.075, 1174.66, decay=6.2, brightness=1.05)
        + 0.45 * glass_bell_note(n, 0.080, 1760.00, decay=7.5, brightness=0.80)
    )
    mix_ff = 0.76 * norm_active_rms(tones, 0.22) + 0.26 * norm_active_rms(latch_st, 0.22)
    mix_ff = canyon_reverb(mix_ff, rt60=0.38, wet=0.20, predelay_ms=8.0, stereo_out=True, seed=1302)
    mix_ff *= np.exp(-np.maximum(0.0, t - 0.36) * 8.5)[:, None]
    out["fuel_full"] = master_chain(mix_ff, peak_db=-4.6, hp_hz=90.0, drive=1.15)

    # ---- 3. extra_life (Stereo, 1.35 s) ----
    dur = 1.35
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    # Prestige D-major 9th crystalline arpeggio: D5 -> F#5 -> A5 -> D6 + E6 shimmer
    arp = (
        0.72 * glass_bell_note(n, 0.00, 587.33, decay=4.8, brightness=0.95)
        + 0.80 * glass_bell_note(n, 0.085, 739.99, decay=4.4, brightness=1.00)
        + 0.88 * glass_bell_note(n, 0.170, 880.00, decay=3.8, brightness=1.05)
        + 1.00 * glass_bell_note(n, 0.255, 1174.66, decay=2.8, brightness=1.15)
        + 0.45 * glass_bell_note(n, 0.270, 1318.51, decay=3.2, brightness=0.95)
    )
    # Lush warm analog D-major pad swell underneath (phase-coherent stereo)
    pad_env = (np.minimum(1.0, t / 0.22) * np.exp(-np.maximum(0.0, t - 0.35) * 2.6))[:, None]
    pad_a = (
        0.55 * np.sin(2.0 * math.pi * 146.83 * t)
        + 0.40 * np.sin(2.0 * math.pi * 220.00 * t + 0.3)
        + 0.35 * np.sin(2.0 * math.pi * 293.66 * t + 0.7)
        + 0.25 * np.sin(2.0 * math.pi * 369.99 * t + 1.2)
    )
    pad_b = (
        0.55 * np.sin(2.0 * math.pi * 147.25 * t + 0.4)
        + 0.40 * np.sin(2.0 * math.pi * 220.55 * t + 0.9)
        + 0.35 * np.sin(2.0 * math.pi * 294.25 * t + 1.4)
        + 0.25 * np.sin(2.0 * math.pi * 370.65 * t + 2.0)
    )
    pad_st = np.column_stack([0.74 * pad_a + 0.38 * pad_b, 0.38 * pad_a + 0.74 * pad_b]) * pad_env

    # Subtle airy shimmer lift
    rng = np.random.default_rng(1303)
    shimmer = np.column_stack([
        sos_filter(rng.standard_normal(n), "bandpass", [3800, 11500], order=2),
        sos_filter(rng.standard_normal(n), "bandpass", [3800, 11500], order=2),
    ]) * (np.minimum(1.0, t / 0.26) * np.exp(-np.maximum(0.0, t - 0.26) * 5.2))[:, None]

    mix_el = (
        0.68 * norm_active_rms(arp, 0.22)
        + 0.36 * norm_active_rms(pad_st, 0.22)
        + 0.14 * norm_active_rms(shimmer, 0.22)
    )
    mix_el = canyon_reverb(mix_el, rt60=0.95, wet=0.30, predelay_ms=16.0, stereo_out=True, seed=1304)
    mix_el *= np.exp(-np.maximum(0.0, t - 0.92) * 5.5)[:, None]
    out["extra_life"] = master_chain(mix_el, peak_db=-4.2, hp_hz=55.0, drive=1.18)

    # ---- 4. respawn (Stereo, 0.85 s) ----
    dur = 0.85
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    rng_l = np.random.default_rng(1310)
    rng_r = np.random.default_rng(1311)

    # Rising holographic re-rez air sweep (peaks at 0.36s as ship locks into frame)
    whoosh_env = (np.exp(-((t - 0.34) / 0.15) ** 2))[:, None]
    whoosh_st = np.column_stack([
        sos_filter(rng_l.standard_normal(n), "bandpass", [500, 6500], order=2),
        sos_filter(rng_r.standard_normal(n), "bandpass", [500, 6500], order=2),
    ]) * whoosh_env

    # Ascending magnetic grid lock-in harmonic sweep (D3 -> D4 + fifth)
    f_rez = 146.83 * (2.0 ** np.minimum(1.0, t / 0.36))
    ph_r1 = 2.0 * math.pi * np.cumsum(f_rez) / SR
    ph_r2 = 2.0 * math.pi * np.cumsum(f_rez * 1.5) / SR
    rez_env = np.minimum(1.0, t / 0.08) * np.exp(-np.maximum(0.0, t - 0.36) * 5.8)
    rez_st = np.column_stack([
        (0.75 * np.sin(ph_r1) + 0.45 * np.sin(ph_r2)) * rez_env,
        (0.75 * np.sin(ph_r1 + 0.3) + 0.45 * np.sin(ph_r2 + 0.8)) * rez_env,
    ])

    # Crisp holographic "systems online" ping + latch at 0.36s
    ready_ping = glass_bell_note(n, 0.35, 880.0, decay=6.5, brightness=1.0) + 0.55 * glass_bell_note(n, 0.36, 1174.66, decay=6.0, brightness=0.95)
    click = fit_length(pitch_shift_resample(trim_leading_silence(src["metal_hit_01"], thresh_db=-24.0, pre_ms=0.5), 1.6), n, offset=int(0.35 * SR))
    click_st = np.column_stack([click, click]) * np.exp(-np.maximum(0.0, t - 0.35) * 45.0)[:, None]

    mix_rsp = (
        0.46 * norm_active_rms(rez_st, 0.22)
        + 0.44 * norm_active_rms(ready_ping, 0.22)
        + 0.32 * norm_active_rms(whoosh_st, 0.22)
        + 0.20 * norm_active_rms(click_st, 0.22)
    )
    mix_rsp = canyon_reverb(mix_rsp, rt60=0.55, wet=0.22, predelay_ms=10.0, stereo_out=True, seed=1312)
    mix_rsp *= np.exp(-np.maximum(0.0, t - 0.58) * 7.0)[:, None]
    out["respawn"] = master_chain(mix_rsp, peak_db=-4.5, hp_hz=65.0, drive=1.20)

    # ---- 5. game_over (Stereo wide, 2.45 s) ----
    dur = 2.45
    n = int(round(dur * SR))
    t = np.arange(n) / SR

    # Deep dark Tron/Zimmer sub-brass drone in D minor (D1 36.7 + D2 73.4 + A2 110.0 + F3 174.6 -> dark fade)
    brass_env = np.minimum(1.0, t / 0.14) * np.exp(-np.maximum(0.0, t - 0.40) * 1.45)
    # Slight downward pitch sag over 2.4s like systems losing power
    sag = 1.0 - 0.035 * (t / dur) ** 1.4
    def dark_brass(freq: float, detune: float, ch_phase: float) -> np.ndarray:
        ph = 2.0 * math.pi * np.cumsum(freq * detune * sag) / SR + ch_phase
        raw = sum((1.0 / k) * np.sin(k * ph) for k in range(1, 8))
        return sos_filter(raw, "lowpass", 920, order=2)

    br_a = (
        0.50 * dark_brass(36.71, 1.000, 0.0)
        + 0.75 * dark_brass(73.42, 0.9985, 0.2)
        + 0.45 * dark_brass(110.00, 1.0015, 0.6)
        + 0.34 * dark_brass(174.61, 0.999, 1.1)
    ) * brass_env
    br_b = (
        0.50 * dark_brass(36.71, 1.000, 0.05)
        + 0.75 * dark_brass(73.42, 1.002, 0.5)
        + 0.45 * dark_brass(110.00, 0.998, 1.0)
        + 0.34 * dark_brass(174.61, 1.0015, 1.5)
    ) * brass_env
    brass_st = np.column_stack([0.74 * br_a + 0.38 * br_b, 0.38 * br_a + 0.74 * br_b])

    # Haunting crystalline descending D-minor motif: A4 -> F4 -> E4 -> D4 (clear above dark brass)
    motif = (
        0.88 * glass_bell_note(n, 0.04, 440.00, decay=2.6, brightness=1.10)
        + 0.85 * glass_bell_note(n, 0.34, 349.23, decay=2.4, brightness=1.05)
        + 0.82 * glass_bell_note(n, 0.64, 329.63, decay=2.3, brightness=1.00)
        + 1.00 * glass_bell_note(n, 0.94, 293.66, decay=1.7, brightness=0.95)
    )

    rum = fit_length(src["deep_rumble"][int(6.0 * SR) :], n)
    rum_f = sos_filter(rum, "bandpass", [32, 180], order=2) * brass_env
    rum_st = np.column_stack([rum_f, rum_f])

    mix_go = (
        0.58 * norm_active_rms(motif, 0.24)
        + 0.46 * norm_active_rms(brass_st, 0.22)
        + 0.20 * norm_active_rms(rum_st, 0.20)
    )
    mix_go = canyon_reverb(mix_go, rt60=1.55, wet=0.34, predelay_ms=24.0, stereo_out=True, seed=1320)
    mix_go *= np.exp(-np.maximum(0.0, t - 1.75) * 3.8)[:, None]
    out["game_over"] = master_chain(mix_go, peak_db=-3.8, hp_hz=28.0, drive=1.35)

    return out


# ---------------------------------------------------------------------------
# Quality verification & entry point
# ---------------------------------------------------------------------------

def verify_audio(name: str, audio: np.ndarray, is_loop: bool) -> None:
    arr = audio if audio.ndim == 2 else audio[:, None]
    assert np.all(np.isfinite(arr)), f"{name}: non-finite samples!"
    peak = float(np.max(np.abs(arr)))
    rms = math.sqrt(float(np.mean(arr ** 2)) + 1e-12)
    peak_db = 20.0 * math.log10(peak + 1e-12)
    rms_db = 20.0 * math.log10(rms + 1e-12)
    dur = len(arr) / SR
    ch = arr.shape[1]

    extra = ""
    if is_loop:
        diffs = np.abs(np.diff(arr, axis=0))
        max_step = float(np.max(diffs))
        seam_step = float(np.max(np.abs(arr[0] - arr[-1])))
        extra = f" | seam={seam_step:.4f} (max_step={max_step:.4f})"
        assert seam_step <= max_step * 1.05, f"{name}: audible loop seam jump!"
    else:
        tail_end = float(np.max(np.abs(arr[-1])))
        extra = f" | end={tail_end:.6f}"
        assert tail_end < 1e-3, f"{name}: one-shot does not end on silence!"

    print(f"  {name:18s} | {ch}ch | {dur:4.2f}s | peak={peak_db:5.1f} dBFS | RMS={rms_db:5.1f} dBFS{extra}")


def main() -> None:
    print("Loading verified CC0 real-world recordings from audio-src/packs/ ...")
    sources = {
        "deep_rumble": load_audio("deep_rumble.ogg"),
        "rocket_engine": load_audio("rocket_engine.wav"),
        "sci_fi_vehicle": load_audio("sci_fi_vehicle.wav"),
        "helicopter": load_audio("helicopter_0.mp3"),
        "wind1": load_audio("wind1.wav"),
        "wind2": load_audio("wind2.wav"),
        "fire_crackle": load_audio("fire_crackle.wav"),
        "distant_explosion": load_audio("distant_explosion.wav"),
        "loop_machine_02": load_audio("scifi50/loop_machine_02.ogg"),
        "loop_machine_03": load_audio("scifi50/loop_machine_03.ogg"),
        "cannon_01": load_audio("bang/cannon_01.ogg"),
        "cannon_02": load_audio("bang/cannon_02.ogg"),
        "cannon_03": load_audio("bang/cannon_03.ogg"),
        "cannon_04": load_audio("bang/cannon_04.ogg"),
        "cannon_05": load_audio("bang/cannon_05.ogg"),
        "bang_01": load_audio("bang/bang_01.ogg"),
        "bang_02": load_audio("bang/bang_02.ogg"),
        "bang_03": load_audio("bang/bang_03.ogg"),
        "bang_08": load_audio("bang/bang_08.ogg"),
        "shot_01": load_audio("bang/shot_01.ogg"),
        "shot_02": load_audio("bang/shot_02.ogg"),
        "shot_03": load_audio("bang/shot_03.ogg"),
        "fw_01": load_audio("bang/fw_01.ogg"),
        "fw_02": load_audio("bang/fw_02.ogg"),
        "fw_04": load_audio("bang/fw_04.ogg"),
        "metal_hit_01": load_audio("breaking/bfh1_metal_hit_01.ogg"),
        "metal_hit_02": load_audio("breaking/bfh1_metal_hit_02.ogg"),
        "metal_hit_04": load_audio("breaking/bfh1_metal_hit_04.ogg"),
        "metal_falling_01": load_audio("breaking/bfh1_metal_falling_01.ogg"),
        "metal_falling_03": load_audio("breaking/bfh1_metal_falling_03.ogg"),
        "breaking_01": load_audio("breaking/bfh1_breaking_01.ogg"),
        "breaking_02": load_audio("breaking/bfh1_breaking_02.ogg"),
        "rock_breaking_01": load_audio("breaking/bfh1_rock_breaking_01.ogg"),
        "rock_falling_01": load_audio("breaking/bfh1_rock_falling_01.ogg"),
        "glass_breaking_01": load_audio("breaking/bfh1_glass_breaking_01.ogg"),
    }

    print("Synthesizing, layering & mastering full 20-SFX suite (48 kHz / 24-bit WAV)...")
    outputs: list[tuple[str, np.ndarray, bool]] = []
    for k, v in build_engines(sources).items():
        outputs.append((k, v, True))
    for k, v in build_shots(sources).items():
        outputs.append((k, v, False))
    for k, v in build_impacts(sources).items():
        outputs.append((k, v, False))
    for k, v in build_explosions(sources).items():
        outputs.append((k, v, False))
    for k, v in build_flight_and_crash(sources).items():
        outputs.append((k, v, False))
    for k, v in build_enemy_and_fuel_loops(sources).items():
        outputs.append((k, v, True))
    for k, v in build_ui_cues(sources).items():
        outputs.append((k, v, False))

    for name, data, is_loop in outputs:
        verify_audio(name, data, is_loop)
        write_wav_24bit(OUT / f"{name}.wav", data)

    print(f"\nWrote {len(outputs)} 48 kHz 24-bit WAV files to {OUT}")


if __name__ == "__main__":
    main()
