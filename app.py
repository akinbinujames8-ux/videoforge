"""VIDEOFORGE server. Run: .venv/bin/python app.py  ->  http://localhost:8000"""

from __future__ import annotations

import mimetypes
import threading
import time
import uuid
from pathlib import Path

mimetypes.add_type("application/vnd.android.package-archive", ".apk")

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from engine import STYLES, generate, provider_info
from engine.base import VideoRequest

BASE = Path(__file__).resolve().parent
OUT = BASE / "outputs"
OUT.mkdir(exist_ok=True)

JOB_LIMIT = 60
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()
render_slots = threading.Semaphore(2)

app = FastAPI(title="VIDEOFORGE")


class JobIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    provider: str = "procedural"
    style: str = "auto"
    aspect: str = "16:9"
    duration: float = Field(default=4.0, ge=0.5, le=600.0)
    fps: int = Field(default=24, ge=6, le=30)
    seed: int | None = None
    negative_prompt: str = ""
    audio: bool = True
    variations: int = Field(default=1, ge=1, le=4)


def public(job: dict) -> dict:
    out = {k: v for k, v in job.items() if k != "path"}
    if job.get("status") == "done" and job.get("file"):
        out["output"] = f"/outputs/{job['file']}"
    return out


def prune() -> None:
    finished = [j for j in jobs.values() if j["status"] in ("done", "error")]
    finished.sort(key=lambda j: j["created"])
    while len(jobs) > JOB_LIMIT and finished:
        old = finished.pop(0)
        if old.get("file"):
            (OUT / old["file"]).unlink(missing_ok=True)
        jobs.pop(old["id"], None)


def run_job(job_id: str, req: VideoRequest) -> None:
    job = jobs[job_id]
    path = OUT / f"{job_id}.mp4"

    def progress(frac: float, message: str) -> None:
        job["progress"] = round(max(0.0, min(1.0, float(frac))), 4)
        job["message"] = message

    try:
        with render_slots:
            job["status"] = "running"
            job["started"] = time.time()
            generate(job["provider"], req, str(path), progress)
        if not path.exists() or path.stat().st_size == 0:
            raise RuntimeError("renderer produced no output")
        job["file"] = path.name
        job["status"] = "done"
        job["progress"] = 1.0
        job["message"] = "archived"
    except Exception as exc:  # surfaced to the UI as-is
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["message"] = "failed"
        path.unlink(missing_ok=True)
    finally:
        job["finished"] = time.time()


@app.get("/api/providers")
def api_providers():
    return {"providers": provider_info(), "styles": STYLES}


@app.get("/api/jobs")
def api_jobs():
    with jobs_lock:
        items = sorted(jobs.values(), key=lambda j: j["created"], reverse=True)
        return {"jobs": [public(j) for j in items]}


@app.post("/api/jobs", status_code=202)
def api_create(body: JobIn):
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(400, "prompt is empty")
    providers = {p["id"]: p for p in provider_info()}
    if body.provider not in providers:
        raise HTTPException(400, f"unknown provider {body.provider}")
    if not providers[body.provider]["available"]:
        raise HTTPException(400, f"{body.provider}: {providers[body.provider]['reason']}")
    req = VideoRequest(
        prompt=prompt, negative_prompt=body.negative_prompt, style=body.style,
        aspect=body.aspect, duration=body.duration, fps=body.fps, seed=body.seed,
        audio=body.audio,
    )
    base_seed = body.seed
    if body.variations > 1:
        from engine.procedural import seed_from
        base_seed = body.seed if body.seed is not None else seed_from(req)
    created = []
    with jobs_lock:
        for i in range(body.variations):
            job_id = uuid.uuid4().hex[:12]
            seed = None if base_seed is None else (int(base_seed) + i * 7919) & 0xFFFFFFFF
            jobs[job_id] = {
                "id": job_id, "prompt": prompt, "provider": body.provider,
                "style": body.style, "aspect": body.aspect, "duration": body.duration,
                "fps": body.fps, "seed": seed, "status": "queued",
                "progress": 0.0, "message": "queued", "error": None,
                "created": time.time(),
            }
            created.append(jobs[job_id])
        prune()
    for item in created:
        variant_req = VideoRequest(
            prompt=prompt, negative_prompt=body.negative_prompt, style=body.style,
            aspect=body.aspect, duration=body.duration, fps=body.fps,
            seed=item["seed"], audio=body.audio,
        )
        threading.Thread(target=run_job, args=(item["id"], variant_req), daemon=True).start()
    return {"jobs": [public(j) for j in created]}


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "no such job")
    return public(job)


@app.delete("/api/jobs/{job_id}")
def api_delete(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "no such job")
    if job["status"] == "running":
        raise HTTPException(409, "job is running")
    if job.get("file"):
        (OUT / job["file"]).unlink(missing_ok=True)
    jobs.pop(job_id, None)
    return {"deleted": job_id}


app.mount("/outputs", StaticFiles(directory=OUT), name="outputs")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.mount("/apk", StaticFiles(directory=BASE / "android" / "dist"), name="apk")


@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
