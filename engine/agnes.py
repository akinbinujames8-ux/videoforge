"""Free Agnes Video 2.5 Flash provider (async OpenAI-Videos-style API).

Currently free during Agnes AI's promotion: 4-12 s clips at 720P, rate
limited to roughly one request per minute. Needs a free API key from
https://platform.agnes-ai.com in AGNES_API_KEY.

A long request is split into 4-12 s segments; each is created with
POST /v1/videos and polled at GET /agnesapi, then stitched by the shared
assembler in engine.replicate. The segments' own audio is kept when the
model returns it, otherwise the usual synthesized soundtrack is muxed in.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .base import ProgressFn, VideoRequest

API_BASE = "https://apihub.agnes-ai.com"
DEFAULT_MODEL = "agnes-video-2.5-flash"
MAX_SEGMENT = 12.0
MIN_SEGMENT = 4.0

ASPECTS = {"16:9": "16:9", "9:16": "9:16", "1:1": "1:1",
           "4:3": "4:3", "3:4": "3:4", "21:9": "21:9"}


def plan_segments(duration: float) -> list[int]:
    """Whole-second 4-12 s requests whose total covers the duration."""
    total = max(1.0, float(duration))
    count = max(1, math.ceil(total / MAX_SEGMENT - 1e-9))
    base = int(total // count)
    rem = math.ceil(total - base * count)
    sizes = [base + (1 if i >= count - rem else 0) for i in range(count)]
    return [max(int(MIN_SEGMENT), min(int(MAX_SEGMENT), int(s))) for s in sizes]


def _headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _retry_after(resp, default: float) -> float:
    try:
        return max(1.0, min(120.0, float(resp.headers.get("retry-after") or default)))
    except (TypeError, ValueError):
        return default


def _has_audio(ff: str, path: Path) -> bool:
    proc = subprocess.run([ff, "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True)
    return "Audio:" in proc.stderr


def _create_video(key: str, payload: dict, report=None,
                  budget: float | None = None) -> dict:
    from .replicate import _request

    url = f"{API_BASE}/v1/videos"
    # The free Flash queue is shared and often returns 503 video_queue_full.
    # Rejected requests create nothing and cost nothing, so keep retrying for
    # a while (pinned: AGNES_QUEUE_WAIT, default 15 min; auto mode passes a
    # shorter per-request budget so it can fall back quickly).
    if budget is None:
        budget = float(os.environ.get("AGNES_QUEUE_WAIT", "900"))
    budget = max(20.0, float(budget))
    deadline = time.time() + budget
    delay = 15.0
    while True:
        resp = _request("POST", url, json=payload, headers=_headers(key),
                        timeout=60, attempts=5)
        if resp.status_code in (401, 403):
            raise RuntimeError(
                "Agnes rejected AGNES_API_KEY - create a fresh key at "
                "https://platform.agnes-ai.com"
            )
        if resp.status_code == 402:
            raise RuntimeError(
                f"Agnes account has no free allowance / balance: {resp.text[:200]}"
            )
        if resp.status_code < 400:
            return resp.json()
        if resp.status_code == 429:
            reason = "rate limited"
            wait = _retry_after(resp, delay)
        elif resp.status_code in (502, 503, 504):
            reason = ("queue full" if "queue" in resp.text.lower()
                      else f"api busy ({resp.status_code})")
            wait = _retry_after(resp, delay)
        else:
            raise RuntimeError(f"agnes create: {resp.status_code} {resp.text[:300]}")
        if time.time() + wait > deadline:
            raise RuntimeError(
                f"Agnes free queue stayed full for {int(budget)}s. No task was "
                "created or charged. Try again later, or raise AGNES_QUEUE_WAIT "
                "(seconds) to keep waiting."
            )
        if report:
            report(wait, reason)
        time.sleep(wait)
        delay = min(delay * 1.4, 60.0)


def _poll(key: str, video_id: str, model: str, progress: ProgressFn,
          base: float, span: float, label: str) -> str:
    from .replicate import _request

    deadline = time.time() + 1800
    started = time.time()
    while time.time() < deadline:
        resp = _request(
            "GET", f"{API_BASE}/agnesapi",
            params={"video_id": video_id, "model_name": model},
            headers={"Authorization": f"Bearer {key}"}, timeout=45, attempts=5,
        )
        if resp.status_code in (429, 502, 503, 504):
            time.sleep(4.0)
            continue
        if resp.status_code >= 400:
            raise RuntimeError(f"agnes poll: {resp.status_code} {resp.text[:300]}")
        data = resp.json()
        status = str(data.get("status") or "working").lower()
        if status == "completed":
            url = data.get("url")
            if not url:
                raise RuntimeError("agnes completed without a video url")
            return str(url)
        if status == "failed":
            err = data.get("error")
            if isinstance(err, dict):
                err = err.get("message") or err
            raise RuntimeError(f"agnes generation failed: {err or 'unknown error'}")
        pct = data.get("progress")
        if isinstance(pct, (int, float)):
            frac = max(0.02, min(0.97, float(pct) / 100.0))
        else:
            frac = max(0.02, min(0.9, (time.time() - started) / 120.0))
        elapsed = int(time.time() - started)
        progress(base + span * frac, f"{label} · {status} · {elapsed}s")
        time.sleep(2.0)
    raise TimeoutError(f"agnes task timed out ({label})")


class AgnesProvider:
    id = "agnes"
    label = "Agnes Video 2.5 Flash (free)"
    kind = "free"

    @staticmethod
    def available() -> tuple[bool, str]:
        if (os.environ.get("AGNES_API_KEY") or "").strip():
            return True, ""
        return False, "set AGNES_API_KEY (free key from platform.agnes-ai.com)"

    def generate(self, req: VideoRequest, out_path: str, progress: ProgressFn) -> None:
        from .replicate import _assemble, _download, _ffmpeg

        key = os.environ["AGNES_API_KEY"].strip()
        model = (os.environ.get("AGNES_VIDEO_MODEL") or DEFAULT_MODEL).strip()
        aspect = ASPECTS.get(req.aspect, "16:9")
        segments = plan_segments(req.duration)
        work = Path(tempfile.mkdtemp(prefix="vf-agnes-", dir=str(Path(out_path).parent)))
        files: list[Path] = []
        prompt = req.prompt.strip()
        if req.style and req.style != "auto":
            prompt += f", {req.style} mood, cinematic look"

        try:
            interval = float(os.environ.get("AGNES_CREATE_INTERVAL", "60"))
            last_create = 0.0
            ff = _ffmpeg()
            for i, seconds in enumerate(segments):
                label = (f"segment {i + 1}/{len(segments)}" if len(segments) > 1
                         else "Agnes Video 2.5 Flash")
                base = 0.03 + (i / len(segments)) * 0.8
                span = 0.8 / len(segments)

                wait = interval - (time.time() - last_create)
                if i > 0 and wait > 0:
                    progress(base, f"{label} · pacing free rate limit · {int(wait)}s")
                    time.sleep(wait)

                seg_prompt = prompt
                if i > 0:
                    seg_prompt = prompt + (
                        " Continue the same scene smoothly: same location, same subjects, "
                        "same lighting and consistent camera movement."
                    )
                payload = {
                    "model": model, "prompt": seg_prompt,
                    "seconds": str(int(seconds)), "mode": "text",
                    "size": "720P", "aspect_ratio": aspect,
                }
                if req.seed is not None:
                    payload["seed"] = (int(req.seed) + i * 7919) & 0x7FFFFFFF

                progress(base, f"{label} · submitting")

                def report_rate_limit(wait_s: float, reason: str = "rate limited",
                                      _label=label, _base=base) -> None:
                    progress(_base, f"{_label} · {reason}, retrying in {int(wait_s)}s")

                task = _create_video(key, payload, report_rate_limit, req.queue_wait)
                last_create = time.time()
                video_id = task.get("video_id") or task.get("id")
                if not video_id:
                    raise RuntimeError(f"agnes create returned no video_id: {str(task)[:200]}")
                url = _poll(key, str(video_id), str(task.get("model") or model),
                            progress, base, span * 0.85, label)
                seg = work / f"seg{i:02d}.mp4"
                _download(url, seg, progress, base + span * 0.85, span * 0.15, label)
                files.append(seg)
                progress(base + span * 0.99, f"{label} · ready")

            has_audio = bool(files) and all(_has_audio(ff, f) for f in files)
            keep_audio = bool(req.audio) and has_audio
            _assemble(files, req, model, Path(out_path), work, progress,
                      keep_audio=keep_audio)
        finally:
            shutil.rmtree(work, ignore_errors=True)
