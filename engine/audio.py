"""Seeded ambient soundtrack synthesis.

Builds a slow-moving pad in a minor-ish scale from the prompt seed, writes a
stereo WAV, and can mux it into a rendered video with the bundled ffmpeg.
"""

from __future__ import annotations

import subprocess
import wave

import numpy as np

SR = 44100
SCALE = np.array([0, 3, 5, 7, 10, 12, 15, 19, 24])


def synth_track(seed: int, duration: float, out_path: str) -> None:
    rng = np.random.default_rng(seed ^ 0xA0D10)
    n = max(SR // 2, int(SR * duration))
    t = np.arange(n) / SR
    root = rng.uniform(55.0, 98.0)
    chord = root * 2 ** (SCALE[rng.choice(len(SCALE), 4, replace=False)] / 12.0)

    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    for i, freq in enumerate(chord):
        detune = 1.0 + rng.uniform(-0.0025, 0.0025)
        lfo_rate = 0.03 + 0.025 * i
        lfo_l = 0.5 + 0.5 * np.sin(2 * np.pi * lfo_rate * t + rng.uniform(0, 6.28))
        lfo_r = 0.5 + 0.5 * np.sin(2 * np.pi * (lfo_rate * 1.13) * t + rng.uniform(0, 6.28))
        tone = np.sin(2 * np.pi * freq * t) + 0.45 * np.sin(2 * np.pi * freq * detune * t + 1.0)
        amp = 0.16 / (1.0 + 0.5 * i)
        left += tone * amp * (0.55 + 0.45 * lfo_l)
        right += tone * amp * (0.55 + 0.45 * lfo_r)

    sub = np.sin(2 * np.pi * root * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.05 * t))
    left += sub * 0.10
    right += sub * 0.10

    shimmer_f = chord[0] * 4.0
    trem = 0.5 + 0.5 * np.sin(2 * np.pi * 5.2 * t)
    shimmer = np.sin(2 * np.pi * shimmer_f * t) * trem * 0.02
    left += shimmer
    right += np.sin(2 * np.pi * shimmer_f * 1.003 * t) * trem * 0.02

    noise = rng.standard_normal(n)
    kernel = np.ones(32) / 32.0
    noise = np.convolve(noise, kernel, mode="same")
    tex = 0.4 + 0.6 * (0.5 + 0.5 * np.sin(2 * np.pi * 0.06 * t + 2.1))
    left += noise * tex * 0.055
    right += np.roll(noise, 733) * tex * 0.055

    beat = 1.1
    env_len = int(SR * 0.5)
    thump_env = np.exp(-np.arange(env_len) / (SR * 0.11))
    thump = np.sin(2 * np.pi * 52 * np.arange(env_len) / SR) * thump_env * 0.16
    for k in range(int(duration / beat)):
        start = int(k * beat * SR)
        end = min(start + env_len, n)
        if start < n:
            left[start:end] += thump[: end - start]
            right[start:end] += thump[: end - start]

    fade_in = min(int(0.8 * SR), n)
    fade_out = min(int(1.4 * SR), n)
    env = np.ones(n)
    env[:fade_in] = np.linspace(0, 1, fade_in) ** 1.5
    env[-fade_out:] = np.linspace(1, 0, fade_out) ** 1.2
    left *= env
    right *= env

    stereo = np.stack([left, right], axis=1)
    peak = float(np.max(np.abs(stereo))) or 1.0
    stereo = np.tanh(stereo / peak * 1.25) * 0.88
    pcm = (stereo * 32767).astype(np.int16)

    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def mux(video_path: str, audio_path: str, out_path: str) -> None:
    import imageio_ffmpeg

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    proc = subprocess.run(
        [ff, "-y", "-i", video_path, "-i", audio_path,
         "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", out_path],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg mux failed: {proc.stderr[-400:]}")
