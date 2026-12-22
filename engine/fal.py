"""fal.ai text-to-video provider.

Set FAL_KEY. Optionally FAL_VIDEO_MODEL (default: fal-ai/ltx-video).
"""

from __future__ import annotations

import os
import time

import requests

from .base import ProgressFn, VideoRequest

DEFAULT_MODEL = "fal-ai/ltx-video"


def _input_for(model: str, req: VideoRequest) -> dict:
    w, h = req.dims()
    payload = {"prompt": req.prompt}
    if "ltx" in model:
        payload.update({"negative_prompt": req.negative_prompt or "blurry, distorted",
                        "video_size": {"width": w, "height": h},
                        "num_frames": min(req.frames(), 257), "fps": req.fps})
    elif "kling" in model or "wan" in model:
        payload.update({"aspect_ratio": req.aspect})
    return payload


class FalProvider:
    id = "fal"
    label = "fal.ai (AI)"
    kind = "api"

    @staticmethod
    def available() -> tuple[bool, str]:
        if os.environ.get("FAL_KEY"):
            return True, ""
        return False, "set FAL_KEY"

    def generate(self, req: VideoRequest, out_path: str, progress: ProgressFn) -> None:
        key = os.environ["FAL_KEY"]
        model = os.environ.get("FAL_VIDEO_MODEL", DEFAULT_MODEL)
        headers = {"Authorization": f"Key {key}"}
        progress(0.02, f"submitting to {model}")
        resp = requests.post(f"https://queue.fal.run/{model}",
                             json=_input_for(model, req), headers=headers, timeout=60)
        if resp.status_code >= 400:
            raise RuntimeError(f"fal: {resp.status_code} {resp.text[:400]}")
        job = resp.json()
        deadline = time.time() + 900
        status = "IN_QUEUE"
        while status in ("IN_QUEUE", "IN_PROGRESS"):
            if time.time() > deadline:
                raise TimeoutError("fal job timed out")
            progress(0.15 if status == "IN_QUEUE" else 0.45, f"{model}: {status.lower()}")
            time.sleep(2.0)
            poll = requests.get(job["status_url"], headers=headers, timeout=60)
            poll.raise_for_status()
            status = poll.json().get("status", status)
        if status != "COMPLETED":
            raise RuntimeError(f"fal failed: {status}")
        result = requests.get(job["response_url"], headers=headers, timeout=60).json()
        video = result.get("video") or result
        url = video.get("url") if isinstance(video, dict) else str(video)
        if not url:
            raise RuntimeError("fal returned no video url")
        progress(0.9, "downloading result")
        with requests.get(url, stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(out_path, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    fh.write(chunk)
        progress(1.0, "done")
