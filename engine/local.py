"""Optional local GPU provider (LTX-Video via diffusers).

Needs a CUDA GPU plus: torch, diffusers, accelerate, imageio-ffmpeg.
Install: pip install torch diffusers accelerate --index-url https://download.pytorch.org/whl/cu124
Model weights download on first run (~ several GB).
"""

from __future__ import annotations

import os

from .base import ProgressFn, VideoRequest

MODEL = os.environ.get("LOCAL_VIDEO_MODEL", "Lightricks/LTX-Video")


def _check() -> tuple[bool, str]:
    try:
        import torch
        import diffusers  # noqa: F401
    except ImportError:
        return False, "pip install torch diffusers accelerate"
    if not torch.cuda.is_available():
        return False, "no CUDA GPU on this machine"
    return True, ""


class LocalProvider:
    id = "local"
    label = "Local GPU (LTX-Video)"
    kind = "local"

    @staticmethod
    def available() -> tuple[bool, str]:
        return _check()

    def generate(self, req: VideoRequest, out_path: str, progress: ProgressFn) -> None:
        ok, reason = _check()
        if not ok:
            raise RuntimeError(reason)
        import torch
        from diffusers import LTXPipeline
        from diffusers.utils import export_to_video

        progress(0.02, "loading pipeline")
        pipe = LTXPipeline.from_pretrained(MODEL, torch_dtype=torch.bfloat16)
        pipe.to("cuda")
        w, h = req.dims()
        progress(0.1, "generating")
        result = pipe(
            prompt=req.prompt,
            negative_prompt=req.negative_prompt or "worst quality, blurry",
            width=w, height=h,
            num_frames=min(req.frames(), 257),
            num_inference_steps=30,
        )
        frames = result.frames[0]
        progress(0.9, "encoding")
        export_to_video(frames, out_path, fps=req.fps)
        progress(1.0, "done")
