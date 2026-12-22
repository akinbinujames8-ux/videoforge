"""Replicate text-to-video provider.

Set REPLICATE_API_TOKEN. Optionally REPLICATE_VIDEO_MODEL to pick the model
(default: lightricks/ltx-video).
"""

from __future__ import annotations

import os
import time

import requests

from .base import ProgressFn, VideoRequest, Provider

DEFAULT_MODEL = "lightricks/ltx-video"


def _input_for(model: str, req: VideoRequest) -> dict:
    w, h = req.dims()
    if "ltx-video" in model:
        return {
            "prompt": req.prompt,
            "negative_prompt": req.negative_prompt or "worst quality, blurry, distorted",
            "width": w,
            "height": h,
            "num_frames": min(req.frames(), 257),
            "fps": req.fps,
        }
    if "wan" in model:
        return {"prompt": req.prompt, "aspect_ratio": req.aspect, "num_frames": min(req.frames(), 121)}
    return {"prompt": req.prompt}


def _extract_video_url(output) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list) and output:
        return _extract_video_url(output[0])
    if isinstance(output, dict):
        for key in ("video", "url", "mp4"):
            if key in output:
                return _extract_video_url(output[key])
    raise RuntimeError(f"could not find a video in model output: {type(output)}")


def _download(url: str, out_path: str, progress: ProgressFn) -> None:
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        with open(out_path, "wb") as fh:
            for chunk in r.iter_content(chunk_size=1 << 16):
                if chunk:
                    fh.write(chunk)
                    done += len(chunk)
                    frac = done / total if total else 0.5
                    progress(0.9 + frac * 0.1, "downloading result")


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
        progress(0.02, f"submitting to {model}")
        resp = requests.post(
            f"https://api.replicate.com/v1/models/{model}/predictions",
            json={"input": _input_for(model, req)}, headers=headers, timeout=60,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"replicate: {resp.status_code} {resp.text[:400]}")
        pred = resp.json()
        deadline = time.time() + 900
        msg = "queued"
        while pred.get("status") not in ("succeeded", "failed", "canceled"):
            if time.time() > deadline:
                raise TimeoutError("replicate prediction timed out")
            status = pred.get("status", "queued")
            if status != msg:
                msg = status
            progress(0.1 if status == "starting" else 0.35, f"{model}: {status}")
            time.sleep(2.0)
            poll = requests.get(pred["urls"]["get"], headers=headers, timeout=60)
            poll.raise_for_status()
            pred = poll.json()
        if pred.get("status") != "succeeded":
            raise RuntimeError(f"replicate failed: {pred.get('error') or pred.get('status')}")
        url = _extract_video_url(pred.get("output"))
        progress(0.9, "downloading result")
        _download(url, out_path, progress)
