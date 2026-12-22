"""Free AI video provider via the public Lightricks/LTX-2.5 Hugging Face Space.

No API key and no credit: runs on the Space's ZeroGPU quota through the
public Gradio API. LTX-2.5 generates 1-5s clips with synchronized audio at up
to 1024px on the short side. Longer requests are rendered as several segments;
after the first, the last frame of the previous segment is fed back as the
image conditioning for a continuous shot (falling back to text-to-video per
segment if conditionning is rejected). Segments are stitched by the shared
assembler in engine.replicate.

Anonymous ZeroGPU quota is tiny (about 2 minutes/day, shared by IP), so set
HF_TOKEN to a free Hugging Face token for the larger 5 minutes/day account
quota. A quota error from the Space includes the time until reset.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .base import ProgressFn, VideoRequest

SPACE_ID = "Lightricks/LTX-2.5"
MAX_SEGMENT = 5.0

# (height, width) passed to the Space's 64px sliders - all within 512..1536.
DIMS = {
    "16:9": (576, 1024),
    "9:16": (1024, 576),
    "1:1": (768, 768),
}


def plan_segments(duration: float) -> list[float]:
    """Evenly split a duration into 1-5s segments for LTX-2.5."""
    duration = max(1.0, float(duration))
    count = max(1, int(-(-duration // MAX_SEGMENT)))
    each = round(duration / count, 2)
    return [min(MAX_SEGMENT, max(1.0, each))] * count


def _is_quota(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(word in text for word in ("quota", "exceeded", "rate limit", "too many requests"))


def _is_app_error(exc: Exception) -> bool:
    try:
        from gradio_client.exceptions import AppError
        return isinstance(exc, AppError)
    except Exception:
        return False


def _build_client():
    from gradio_client import Client
    token = (os.environ.get("HF_TOKEN") or "").strip() or None
    return Client(SPACE_ID, token=token, verbose=False,
                  httpx_kwargs={"timeout": 900.0})


def _last_frame(ff: str, video: Path, out_jpg: Path) -> bool:
    for args in (["-sseof", "-0.4"], []):
        proc = subprocess.run(
            [ff, "-y", "-loglevel", "error", *args, "-i", str(video),
             "-frames:v", "1", "-q:v", "2", str(out_jpg)],
            capture_output=True, text=True,
        )
        if proc.returncode == 0 and out_jpg.exists() and out_jpg.stat().st_size > 0:
            return True
    return False


def _result_path(result) -> str:
    first = result[0] if isinstance(result, (list, tuple)) and result else result
    if isinstance(first, dict):
        first = first.get("video") or first.get("path") or first.get("url")
    if not first:
        raise RuntimeError(f"Space returned no video: {str(result)[:200]}")
    path = Path(str(first))
    if not path.exists() or path.stat().st_size == 0:
        raise RuntimeError(f"Space video file missing: {first}")
    return str(path)


class SpaceProvider:
    id = "space"
    label = "LTX-2.5 (free AI, no key)"
    kind = "free"

    @staticmethod
    def available() -> tuple[bool, str]:
        try:
            import gradio_client  # noqa: F401
            return True, ""
        except ImportError:
            return False, "pip install gradio_client"

    def generate(self, req: VideoRequest, out_path: str, progress: ProgressFn) -> None:
        from gradio_client import handle_file
        from .replicate import _assemble, _ffmpeg

        segments = plan_segments(req.duration)
        work = Path(tempfile.mkdtemp(prefix="vf-space-", dir=str(Path(out_path).parent)))
        files: list[Path] = []
        client = None
        progress(0.02, "connecting to free LTX-2.5 Space")

        try:
            h, w = DIMS.get(req.aspect, DIMS["16:9"])
            prompt = req.prompt.strip()
            if req.style and req.style != "auto":
                prompt = f"{prompt}, {req.style} mood, cinematic color grade"
            ff = _ffmpeg()

            for i, seconds in enumerate(segments):
                label = f"segment {i + 1}/{len(segments)}" if len(segments) > 1 else "LTX-2.5"
                base = 0.05 + (i / len(segments)) * 0.78
                span = 0.78 / len(segments)
                start = time.time()

                # heartbeat so the UI shows elapsed time during a long generation
                stop = threading.Event()

                def beat() -> None:
                    while not stop.wait(3.0):
                        elapsed = time.time() - start
                        frac = min(0.78, 0.08 + elapsed / 150.0 * 0.7)
                        progress(base + span * frac,
                                 f"{label} · rendering on free Space · {int(elapsed)}s")

                threading.Thread(target=beat, daemon=True).start()
                try:
                    kwargs = dict(
                        prompt=prompt, image_path=None, height=h, width=w,
                        duration_s=float(min(MAX_SEGMENT, max(1.0, seconds))),
                        seed=int(req.seed) if req.seed is not None else 42,
                        decoder="conv", auto_len=False,
                        randomize_seed=req.seed is None, do_enhance=False,
                    )
                    if i > 0:
                        jpg = work / f"start{i:02d}.jpg"
                        if _last_frame(ff, files[-1], jpg):
                            kwargs["image_path"] = handle_file(str(jpg))
                            kwargs["prompt"] = prompt + (
                                " Continue seamlessly from the previous frame: same place, "
                                "same subjects, same lighting, same camera direction."
                            )
                    try:
                        result, client = self._predict_with_retry(client, kwargs)
                    except Exception as exc:
                        if kwargs.get("image_path") is not None and not _is_quota(exc):
                            kwargs["image_path"] = None
                            kwargs["prompt"] = prompt
                            result, client = self._predict_with_retry(client, kwargs)
                        else:
                            raise
                finally:
                    stop.set()

                seg = work / f"seg{i:02d}.mp4"
                shutil.copy(_result_path(result), seg)
                files.append(seg)
                progress(base + span * 0.95, f"{label} · ready")

            _assemble(files, req, "ltx-2.5-space", Path(out_path), work, progress,
                      keep_audio=bool(req.audio))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    @staticmethod
    def _predict_with_retry(client, kwargs: dict):
        """Call /run, riding out transient DNS/connection drops; returns (result, client)."""
        last_exc: Exception | None = None
        delay = 3.0
        for attempt in range(10):
            started = time.time()
            try:
                client = client or _build_client()
                result = client.predict(api_name="/run", **kwargs)
                return result, client
            except Exception as exc:
                last_exc = exc
                if _is_quota(exc):
                    raise RuntimeError(f"free LTX-2.5 Space quota hit: {exc}") from exc
                if _is_app_error(exc):
                    raise
                if time.time() - started > 120 or attempt == 9:
                    break
                time.sleep(delay)
                delay = min(delay * 2, 20)
                client = None  # reconnect before retrying
        assert last_exc is not None
        raise last_exc
