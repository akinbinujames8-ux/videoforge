"""Replicate text-to-video provider.

Set REPLICATE_API_TOKEN. Optionally REPLICATE_VIDEO_MODEL to pick the model
(default: minimax/video-01, which has free runs on Replicate's "Try for free"
collection).

Long prompts/durations: models generate short clips, so anything longer than a
model's native clip length is rendered as several segments and stitched into one
file. Segments are normalised to the same size/fps before concatenation, then
trimmed to the requested duration. A synthesized soundtrack is muxed in unless
the model itself produces audio.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import requests

from .audio import synth_track
from .base import ProgressFn, VideoRequest

DEFAULT_MODEL = "minimax/video-01"

# Native clip limits (seconds) and allowed duration choices per model family.
SPECS: dict[str, dict] = {
    "lightricks/ltx-video": {"max": 10.0},
    "wan-video/wan-2.2-t2v-fast": {"max": 7.5},
    "wan-video/wan-2.2-t2v": {"max": 7.5},
    "kwaivgi/kling-v2.1": {"max": 10.0, "choices": (5, 10)},
    "bytedance/seedance-1-pro": {"max": 12.0},
    "google/veo-3-fast": {"max": 8.0, "choices": (4, 6, 8), "audio": True},
    "minimax/video-01": {"max": 6.0},
    "ltx-2.5-space": {"max": 5.0, "audio": True},
}

ASPECT_DIMS = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720)}


def _spec(model: str) -> dict:
    if model in SPECS:
        return SPECS[model]
    family = model.split("/")[0]
    for key, spec in SPECS.items():
        if key.startswith(family + "/"):
            return spec
    return {"max": 5.0}


def _plan(model: str, duration: float) -> list[float]:
    """Split a requested duration into model-sized generation segments."""
    spec = _spec(model)
    duration = max(0.5, float(duration))
    choices = spec.get("choices")
    if choices:
        segments: list[float] = []
        left = duration
        while left > 0.05 and len(segments) < 120:
            pick = max([c for c in choices if c <= left + 0.05] or [min(choices)])
            segments.append(float(pick))
            left -= pick
        return segments
    longest = float(spec["max"])
    count = max(1, math.ceil(duration / longest - 1e-9))
    return [duration / count] * count


def _input_for(model: str, req: VideoRequest, seconds: float) -> dict:
    prompt = req.prompt
    seed = req.seed
    aspect = req.aspect if req.aspect in ASPECT_DIMS else "16:9"

    if "ltx-video" in model:
        payload = {
            "prompt": prompt,
            "negative_prompt": req.negative_prompt or "worst quality, blurry, distorted, static",
            "length": max(1, min(257, int(round(seconds * 24)))),
            "aspect_ratio": aspect,
            "model": "0.9.1",
        }
        if seed is not None:
            payload["seed"] = int(seed)
        return payload

    if model.startswith("wan-video/"):
        payload = {
            "prompt": prompt,
            "num_frames": max(81, min(121, int(round(seconds * 16)))),
            "frames_per_second": 16,
            "resolution": os.environ.get("REPLICATE_RESOLUTION", "720p"),
            "aspect_ratio": aspect if aspect in ("16:9", "9:16") else "16:9",
            "go_fast": True,
        }
        if seed is not None:
            payload["seed"] = int(seed)
        return payload

    if "kling" in model:
        pick = min((5, 10), key=lambda c: abs(c - seconds))
        payload = {
            "prompt": prompt,
            "duration": pick,
            "mode": os.environ.get("KLING_MODE", "standard"),
        }
        if req.negative_prompt:
            payload["negative_prompt"] = req.negative_prompt
        return payload

    if "seedance" in model:
        payload = {
            "prompt": prompt,
            "duration": max(2, min(12, int(round(seconds)))),
            "resolution": os.environ.get("REPLICATE_RESOLUTION", "720p"),
            "aspect_ratio": aspect,
            "fps": 24,
        }
        if seed is not None:
            payload["seed"] = int(seed)
        return payload

    if "veo" in model:
        allowed = SPECS["google/veo-3-fast"]["choices"]
        pick = min(allowed, key=lambda c: abs(c - seconds))
        payload = {
            "prompt": prompt,
            "duration": pick,
            "resolution": os.environ.get("REPLICATE_RESOLUTION", "720p"),
            "aspect_ratio": aspect if aspect in ("16:9", "9:16") else "16:9",
            "generate_audio": bool(req.audio),
        }
        if req.negative_prompt:
            payload["negative_prompt"] = req.negative_prompt
        if seed is not None:
            payload["seed"] = int(seed)
        return payload

    if "minimax" in model:
        return {"prompt": prompt, "prompt_optimizer": True}

    return {"prompt": prompt, "aspect_ratio": aspect}


def _extract_video_url(output) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list) and output:
        return _extract_video_url(output[0])
    if isinstance(output, dict):
        for key in ("video", "url", "mp4", "output"):
            if key in output:
                return _extract_video_url(output[key])
    raise RuntimeError(f"could not find a video in model output: {type(output)}")


def _request(method: str, url: str, *, timeout: int = 60, attempts: int = 10,
             **kwargs) -> requests.Response:
    """HTTP call with backoff - this network gets transient DNS failures."""
    delay = 2.0
    last_exc: Exception | None = None
    for i in range(attempts):
        try:
            resp = requests.request(method, url, timeout=timeout, **kwargs)
            if resp.status_code >= 500 and i < attempts - 1:
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if i == attempts - 1:
                break
            time.sleep(delay)
            delay = min(delay * 2, 30)
    raise RuntimeError(f"network error talking to {url.split('/')[2]}: {last_exc}")


def _create_prediction(model: str, payload: dict, headers: dict) -> dict:
    resp = _request(
        "POST", f"https://api.replicate.com/v1/models/{model}/predictions",
        json={"input": payload}, headers=headers,
    )
    if resp.status_code == 402:
        raise RuntimeError(
            "Replicate has insufficient credit - add credit at "
            "https://replicate.com/account/billing"
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"replicate: {resp.status_code} {resp.text[:400]}")
    return resp.json()


def _poll(pred: dict, headers: dict, progress: ProgressFn,
          base: float, span: float, label: str) -> dict:
    deadline = time.time() + 1800
    while pred.get("status") not in ("succeeded", "failed", "canceled"):
        if time.time() > deadline:
            raise TimeoutError(f"replicate prediction timed out ({label})")
        status = pred.get("status", "queued")
        frac = 0.12 if status == "starting" else 0.45 if status == "processing" else 0.05
        logs = pred.get("logs") or ""
        last = logs.strip().splitlines()[-1][-80:] if logs.strip() else status
        progress(base + span * frac, f"{label} · {last}")
        time.sleep(2.0)
        poll = _request("GET", pred["urls"]["get"], headers=headers)
        if poll.status_code >= 400:
            raise RuntimeError(f"replicate poll: {poll.status_code} {poll.text[:300]}")
        pred = poll.json()
    if pred.get("status") != "succeeded":
        raise RuntimeError(f"replicate failed: {pred.get('error') or pred.get('status')}")
    return pred


def _download(url: str, out_path: Path, progress: ProgressFn,
              base: float, span: float, label: str) -> None:
    delay = 2.0
    last_exc: Exception | None = None
    for attempt in range(8):
        try:
            with requests.get(url, stream=True, timeout=300) as r:
                r.raise_for_status()
                total = int(r.headers.get("content-length") or 0)
                done = 0
                with open(out_path, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=1 << 16):
                        if chunk:
                            fh.write(chunk)
                            done += len(chunk)
                            frac = done / total if total else 0.5
                            progress(base + span * frac, f"{label} · downloading")
            if out_path.exists() and out_path.stat().st_size > 0:
                return
            last_exc = RuntimeError("empty download")
        except requests.RequestException as exc:
            last_exc = exc
        if attempt < 7:
            time.sleep(delay)
            delay = min(delay * 2, 30)
    raise RuntimeError(f"download failed: {last_exc}")


def _ffmpeg() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-500:]}")


def _assemble(segments: list[Path], req: VideoRequest, model: str,
              out_path: Path, work: Path, progress: ProgressFn,
              keep_audio: bool | None = None) -> None:
    ff = _ffmpeg()
    w, h = ASPECT_DIMS.get(req.aspect, ASPECT_DIMS["16:9"])
    fps = max(6, min(30, int(req.fps or 24)))
    duration = max(0.5, float(req.duration))

    if keep_audio is None:
        keep_audio = bool(_spec(model).get("audio")) and req.audio

    progress(0.86, "stitching segments")
    normalised: list[Path] = []
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,"
          f"crop={w}:{h},setsar=1,fps={fps}")
    for i, seg in enumerate(segments):
        norm = work / f"norm{i:02d}.mp4"
        cmd = [ff, "-y", "-i", str(seg), "-vf", vf]
        if keep_audio:
            cmd += ["-map", "0:v:0", "-map", "0:a?", "-c:a", "aac", "-b:a", "160k",
                    "-ar", "48000", "-ac", "2"]
        else:
            cmd += ["-an"]
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                "-pix_fmt", "yuv420p", str(norm)]
        _run(cmd)
        normalised.append(norm)

    joined = normalised[0]
    if len(normalised) > 1:
        listing = work / "concat.txt"
        listing.write_text("".join(f"file '{p}'\n" for p in normalised))
        joined = work / "joined.mp4"
        _run([ff, "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
              "-c", "copy", str(joined)])

    track = None
    if req.audio and not keep_audio:
        progress(0.92, "synthesizing soundtrack")
        track = work / "track.wav"
        synth_track(int(req.seed or 0), duration, str(track))

    cmd = [ff, "-y", "-i", str(joined)]
    if track is not None:
        cmd += ["-i", str(track)]
    cmd += ["-t", f"{duration:.3f}", "-map", "0:v:0"]
    if track is not None:
        cmd += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "160k"]
    elif keep_audio:
        cmd += ["-map", "0:a:0?", "-c:a", "copy"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "copy", "-movflags", "+faststart", str(out_path)]
    _run(cmd)
    progress(1.0, "archived")


class ReplicateProvider:
    id = "replicate"
    label = "Replicate (AI)"
    kind = "api"

    @staticmethod
    def available() -> tuple[bool, str]:
        if os.environ.get("REPLICATE_API_TOKEN"):
            return True, ""
        return False, "set REPLICATE_API_TOKEN"

    def generate(self, req: VideoRequest, out_path: str, progress: ProgressFn) -> None:
        token = os.environ["REPLICATE_API_TOKEN"]
        model = os.environ.get("REPLICATE_VIDEO_MODEL", DEFAULT_MODEL)
        headers = {"Authorization": f"Bearer {token}"}
        segments = _plan(model, req.duration)
        work = Path(tempfile.mkdtemp(prefix="vf-replicate-", dir=str(Path(out_path).parent)))
        files: list[Path] = []
        try:
            for i, seconds in enumerate(segments):
                label = f"segment {i + 1}/{len(segments)}" if len(segments) > 1 else model
                base = 0.02 + (i / len(segments)) * 0.82
                span = 0.82 / len(segments)
                progress(base, f"{label} · submitting")
                payload = _input_for(model, req, seconds)
                pred = _create_prediction(model, payload, headers)
                pred = _poll(pred, headers, progress, base, span * 0.8, label)
                url = _extract_video_url(pred.get("output"))
                seg_path = work / f"seg{i:02d}.mp4"
                _download(url, seg_path, progress, base + span * 0.8, span * 0.2, label)
                files.append(seg_path)
            _assemble(files, req, model, Path(out_path), work, progress)
        finally:
            shutil.rmtree(work, ignore_errors=True)
