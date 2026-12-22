"""Procedural video engine.

Turns a prompt into an animated, palette-driven noise field with a particle
flow layer, kinetic typography and film post-processing. No ML, no keys,
runs on CPU. Deterministic: same prompt + seed = same video.
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import imageio
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .audio import mux, synth_track
from .base import ProgressFn, VideoRequest

PALETTES: dict[str, list[str]] = {
    "void": ["#05040a", "#120726", "#3a0ca3", "#7209b7", "#f72585"],
    "neon": ["#030308", "#0a1030", "#00f5d4", "#f15bb5", "#fee440"],
    "ember": ["#0a0402", "#1a0a05", "#ff4d00", "#ff9505", "#ffd166"],
    "ocean": ["#01040a", "#04182b", "#00b4d8", "#48cae4", "#caf0f8"],
    "aurora": ["#02040a", "#04121a", "#00ffa3", "#7b2ff7", "#00c2ff"],
    "crimson": ["#0a0204", "#1f0308", "#d00000", "#ff4d6d", "#ffb3c1"],
    "gold": ["#0a0602", "#1f1403", "#ffb703", "#fb8500", "#ffe6a7"],
    "ice": ["#02060a", "#0b1c2c", "#90e0ef", "#caf0f8", "#ffffff"],
    "rose": ["#0a0206", "#1f0410", "#ff006e", "#ff85a1", "#ffc2d1"],
    "forest": ["#020603", "#06180b", "#38b000", "#9ef01a", "#ccff33"],
    "noir": ["#050505", "#121212", "#8d8d8d", "#d6d6d6", "#f2c14e"],
    "glitch": ["#050208", "#14011f", "#ff003c", "#00fff0", "#fcee0a"],
}

KEYWORDS: dict[str, str] = {
    "fire": "ember", "flame": "ember", "burn": "ember", "lava": "ember", "ember": "ember",
    "ocean": "ocean", "sea": "ocean", "water": "ocean", "rain": "ocean", "wave": "ocean",
    "forest": "forest", "tree": "forest", "leaf": "forest", "jungle": "forest", "green": "forest",
    "blood": "crimson", "red": "crimson", "crimson": "crimson", "war": "crimson", "heart": "crimson",
    "gold": "gold", "sun": "gold", "king": "gold", "honey": "gold", "warm": "gold",
    "ice": "ice", "frost": "ice", "snow": "ice", "cold": "ice", "winter": "ice",
    "night": "void", "void": "void", "dark": "void", "shadow": "void", "star": "void", "space": "void",
    "love": "rose", "rose": "rose", "kiss": "rose", "soft": "rose",
    "city": "neon", "cyber": "neon", "neon": "neon", "machine": "neon", "code": "neon",
    "ghost": "noir", "rain city": "noir", "smoke": "noir", "noir": "noir",
    "dream": "aurora", "magic": "aurora", "aurora": "aurora", "light": "aurora",
    "glitch": "glitch", "error": "glitch", "broken": "glitch", "static": "glitch",
}

STYLE_PALETTE = {
    "neon": "neon", "noir": "noir", "aurora": "aurora", "glitch": "glitch",
    "cosmic": "void", "ember": "ember", "ocean": "ocean",
}

STYLES = ["auto", "neon", "noir", "aurora", "glitch", "cosmic", "ember", "ocean"]


def hex_rgb(value: str) -> np.ndarray:
    return np.array([int(value[i:i + 2], 16) for i in (1, 3, 5)], dtype=np.float64) / 255.0


def build_lut(colors: list[str], n: int = 256) -> np.ndarray:
    stops = np.linspace(0.0, 1.0, len(colors))
    xs = np.linspace(0.0, 1.0, n)
    channels = [np.interp(xs, stops, [hex_rgb(c)[ch] for c in colors]) for ch in range(3)]
    return (np.stack(channels, axis=-1) * 255.0).astype(np.uint8)


def pick_palette(prompt: str, style: str, rng: np.random.Generator) -> tuple[str, list[str]]:
    if style in STYLE_PALETTE:
        name = STYLE_PALETTE[style]
        return name, PALETTES[name]
    words = prompt.lower().replace(",", " ").replace(".", " ").split()
    for word in words:
        if word in KEYWORDS:
            name = KEYWORDS[word]
            return name, PALETTES[name]
    name = list(PALETTES)[int(rng.integers(0, len(PALETTES)))]
    return name, PALETTES[name]


def seed_from(req: VideoRequest) -> int:
    if req.seed is not None:
        return int(req.seed) & 0xFFFFFFFF
    digest = hashlib.sha256(req.prompt.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def value_noise(x: np.ndarray, y: np.ndarray, lattice: np.ndarray) -> np.ndarray:
    x0 = np.floor(x).astype(np.int32)
    y0 = np.floor(y).astype(np.int32)
    fx = x - x0
    fy = y - y0
    u = fx * fx * (3.0 - 2.0 * fx)
    v = fy * fy * (3.0 - 2.0 * fy)
    h, w = lattice.shape
    y0c = np.clip(y0, 0, h - 2)
    x0c = np.clip(x0, 0, w - 2)
    y1c = y0c + 1
    x1c = x0c + 1
    a = lattice[y0c, x0c]
    b = lattice[y0c, x1c]
    c = lattice[y1c, x0c]
    d = lattice[y1c, x1c]
    return (a * (1 - u) * (1 - v) + b * u * (1 - v)
            + c * (1 - u) * v + d * u * v)


class ProceduralRenderer:
    def __init__(self, width: int, height: int, seed: int) -> None:
        self.w = width
        self.h = height
        self.seed = seed
        self.rng = np.random.default_rng(seed)
        yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
        self.xx = xx
        self.yy = yy
        base = max(width, height)
        self.octaves = []
        for scale, amp, speed in ((base / 4.5, 1.0, 0.11), (base / 9.0, 0.55, 0.17), (base / 18.0, 0.3, 0.25)):
            lat_h = int(height / scale) + 14
            lat_w = int(width / scale) + 14
            lattice = self.rng.random((lat_h, lat_w)).astype(np.float32)
            self.octaves.append((scale, amp, speed, lattice))
        warp_scale = base / 6.0
        self.warp_scale = warp_scale
        self.warp_lattice = self.rng.random(
            (int(height / warp_scale) + 14, int(width / warp_scale) + 14)
        ).astype(np.float32)
        self.n_particles = 110
        self.pos = self.rng.random((self.n_particles, 2)) * np.array([height, width], dtype=np.float32)
        self.vel = (self.rng.random((self.n_particles, 2)) - 0.5).astype(np.float32) * 2.0
        self.psize = self.rng.integers(1, 4, self.n_particles)
        self.phue = self.rng.random(self.n_particles)
        self.canvas = np.zeros((height, width, 3), dtype=np.float32)
        offsets = []
        for oy in range(-2, 3):
            for ox in range(-2, 3):
                weight = math.exp(-(ox * ox + oy * oy) / 2.6)
                offsets.append((oy, ox, weight))
        self.kernel = offsets
        r = np.linspace(-1.0, 1.0, max(width, height)) ** 2
        vx = np.interp(np.arange(width), np.linspace(0, max(width, height) - 1, max(width, height)), r)[:width]
        vy = np.interp(np.arange(height), np.linspace(0, max(width, height) - 1, max(width, height)), r)[:height]
        vig = 1.0 - 0.55 * np.clip(vy[:, None] * 0.7 + vx[None, :] * 0.7, 0.0, 1.0)
        self.vignette = vig.astype(np.float32)
        self.scanlines = (1.0 - 0.035 * (np.arange(height) % 2)).astype(np.float32)[:, None, None]
        self.grain_rng = np.random.default_rng(seed ^ 0x9E3779B9)

    def field(self, t: float) -> np.ndarray:
        warp_x = self.xx / self.warp_scale + 4.0 + 0.8 * math.sin(t * 0.5 + 1.3)
        warp_y = self.yy / self.warp_scale + 4.0 + t * 0.12
        warp = value_noise(warp_x, warp_y, self.warp_lattice) - 0.5
        acc = np.zeros((self.h, self.w), dtype=np.float32)
        amp_sum = 0.0
        for k, (scale, amp, speed, lattice) in enumerate(self.octaves):
            phase = k * 2.1
            nx = self.xx / scale + 4.0 + 1.4 * math.sin(t * speed + phase) + warp * (1.9 + k * 0.6)
            ny = self.yy / scale + 4.0 + t * speed * 0.55 + warp * (1.9 + k * 0.6)
            acc += amp * value_noise(nx, ny, lattice)
            amp_sum += amp
        acc = (acc / amp_sum - 0.5) * 1.7 + 0.5
        return np.clip(acc, 0.0, 1.0)

    def update_particles(self, field: np.ndarray, t: float) -> None:
        gy, gx = np.gradient(field)
        ys = np.clip(self.pos[:, 0].astype(np.int32), 0, self.h - 1)
        xs = np.clip(self.pos[:, 1].astype(np.int32), 0, self.w - 1)
        g = np.stack([gy[ys, xs], gx[ys, xs]], axis=1)
        curl = np.stack([-g[:, 1], g[:, 0]], axis=1)
        self.vel = self.vel * 0.92 + (g * 1.6 + curl * 2.4) * 3.0
        speed = np.linalg.norm(self.vel, axis=1, keepdims=True)
        self.vel = self.vel / np.maximum(1.0, speed / 2.5)
        self.pos += self.vel
        self.pos[:, 0] %= self.h
        self.pos[:, 1] %= self.w
        self.canvas *= 0.86
        colors = self.particle_colors
        y = self.pos[:, 0].astype(np.int32)
        x = self.pos[:, 1].astype(np.int32)
        for oy, ox, weight in self.kernel:
            np.add.at(self.canvas, ((y + oy) % self.h, (x + ox) % self.w), colors * weight * 0.09)

    def draw_type(self, img: Image.Image, prompt: str, t: float, duration: float,
                  palette_name: str, accent: tuple[int, int, int], progress: float) -> None:
        w, h = img.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        for k in range(7):
            draw.rectangle([0, int(h * (0.52 + 0.07 * k)), w, h], fill=(4, 5, 10, 14))
        words = [word.strip(".,!?;:") for word in prompt.split() if word.strip(".,!?;:")]
        words = words[:max(1, min(7, int(duration / 0.5)))]
        small = ImageFont.load_default(size=max(9, int(h * 0.030)))
        if words:
            span = max(0.9, duration - 0.7)
            step = span / max(1, len(words))
            for i, word in enumerate(words):
                start = 0.3 + i * step
                local = t - start
                vis = step
                if 0 <= local <= vis:
                    fade_in = min(1.0, local / (step * 0.22))
                    fade_out = min(1.0, (vis - local) / (step * 0.38))
                    alpha = int(235 * max(0.0, min(fade_in, fade_out)))
                    text = word.upper()
                    size = int(h * 0.085)
                    font = ImageFont.load_default(size=size)
                    while size > 10 and draw.textlength(text, font=font) > w * 0.86:
                        size -= 2
                        font = ImageFont.load_default(size=size)
                    drift = int(local * 5)
                    y = int(h * 0.66) - drift
                    x0 = int(w * 0.07)
                    box = font.getbbox(text)
                    draw.text((x0 + 2, y + 2), text, font=font, fill=(0, 0, 0, int(alpha * 0.8)))
                    draw.text((x0, y), text, font=font, fill=(240, 242, 248, alpha))
                    text_w = draw.textlength(text, font=font)
                    line_w = int(text_w * min(1.0, local / 0.4))
                    base_y = y + box[3] + int(h * 0.014)
                    draw.rectangle([x0, base_y, x0 + line_w, base_y + 2], fill=(*accent, alpha))
        draw.text((int(w * 0.07), int(h * 0.90)),
                  f"VIDEOFORGE  ·  {palette_name}  ·  {self.seed}", font=small,
                  fill=(*accent, 130))
        draw.rectangle([0, h - 3, int(w * progress), h - 1], fill=(*accent, 150))
        img.alpha_composite(overlay) if img.mode == "RGBA" else img.paste(overlay, (0, 0), overlay)

    def render(self, req: VideoRequest, out_path: str, progress: ProgressFn) -> None:
        w, h = req.dims()
        fps = max(4, min(60, req.fps))
        n = req.frames()
        rng = np.random.default_rng(self.seed ^ 0x51ED)
        palette_name, colors = pick_palette(req.prompt, req.style, rng)
        lut = build_lut(colors)
        accent = tuple(int(c) for c in hex_rgb(colors[-2]) * 255)
        self.particle_colors = (lut[rng.integers(150, 256, self.n_particles)].astype(np.float32)
                                / 255.0 * 0.6)
        video_path = out_path + ".video.mp4" if req.audio else out_path
        writer = imageio.get_writer(
            video_path, fps=fps, codec="libx264", quality=8,
            pixelformat="yuv420p", macro_block_size=1,
        )
        try:
            for i in range(n):
                t = i / fps
                field = self.field(t)
                self.update_particles(field, t)
                idx = np.clip(field * 255.0, 0, 255).astype(np.uint8)
                frame = lut[idx].astype(np.float32) / 255.0 * 0.9
                glow = self.canvas
                glow_img = Image.fromarray((np.clip(glow, 0, 1) * 255).astype(np.uint8))
                glow_img = glow_img.filter(ImageFilter.GaussianBlur(2.2))
                frame = np.clip(frame + np.asarray(glow_img, dtype=np.float32) / 255.0 * 1.2, 0.0, 1.0)
                img = Image.fromarray((frame * 255).astype(np.uint8))
                if i % 2 == 0 or i == n - 1:
                    self.draw_type(img, req.prompt, t, n / fps, palette_name, accent, (i + 1) / n)
                frame = np.asarray(img, dtype=np.float32) / 255.0
                frame = frame * self.vignette[:, :, None] * self.scanlines
                bright = np.clip(frame - 0.65, 0.0, None)
                if bright.max() > 0.01:
                    bloom = Image.fromarray((bright * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(4))
                    frame = np.clip(frame + np.asarray(bloom, dtype=np.float32) / 255.0 * 0.55, 0.0, 1.0)
                grain = self.grain_rng.standard_normal((h, w, 1)).astype(np.float32) * 0.012
                frame = np.clip(frame + grain, 0.0, 1.0)
                frame[:, :, 0] = np.roll(frame[:, :, 0], 1, axis=1)
                frame[:, :, 2] = np.roll(frame[:, :, 2], -1, axis=1)
                writer.append_data((frame * 255).astype(np.uint8))
                if i % 3 == 0 or i == n - 1:
                    progress((i + 1) / n * (0.96 if req.audio else 1.0),
                             f"rendering frame {i + 1}/{n}")
        finally:
            writer.close()
        if req.audio:
            wav_path = out_path + ".wav"
            try:
                progress(0.97, "synthesizing soundtrack")
                synth_track(self.seed, n / fps, wav_path)
                progress(0.99, "muxing audio")
                mux(video_path, wav_path, out_path)
            finally:
                Path(video_path).unlink(missing_ok=True)
                Path(wav_path).unlink(missing_ok=True)
