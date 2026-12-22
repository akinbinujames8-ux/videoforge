"""VIDEOFORGE server. Run: .venv/bin/python app.py  ->  http://localhost:8000"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
import time
import uuid
from pathlib import Path

mimetypes.add_type("application/vnd.android.package-archive", ".apk")

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from engine import STYLES, auto_providers, generate, provider_info
from engine.base import VideoRequest

BASE = Path(__file__).resolve().parent
OUT = BASE / "outputs"
OUT.mkdir(exist_ok=True)
ENV_FILE = BASE / ".env"
JOBS_FILE = OUT / "jobs.json"
KEY_RE = re.compile(r"[A-Za-z0-9_\-\.=/+]{8,512}")

JOB_LIMIT = 60
jobs: dict[str, dict] = {}
jobs_lock = threading.RLock()
render_slots = threading.Semaphore(2)

app = FastAPI(title="VIDEOFORGE")


@app.middleware("http")
async def tunnel_gate(request: Request, call_next):
    """Requests arriving through the public Cloudflare tunnel need ACCESS_TOKEN.

    LAN clients (no cf-connecting-ip header) stay open. A request carrying
    ?k=<token> sets an HttpOnly cookie so the SPA, API calls, videos and APK
    downloads keep working without exposing the token in every URL.
    """
    token = (os.environ.get("ACCESS_TOKEN") or "").strip()
    if token and request.headers.get("cf-connecting-ip"):
        supplied = request.query_params.get("k") or request.cookies.get("vf_access")
        if supplied != token:
            return JSONResponse({"detail": "access token required"}, status_code=401)
        response = await call_next(request)
        if request.query_params.get("k") == token and request.cookies.get("vf_access") != token:
            response.set_cookie("vf_access", token, max_age=180 * 24 * 3600,
                                httponly=True, samesite="lax", secure=True)
        return response
    return await call_next(request)


class JobIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    provider: str = "auto"
    style: str = "auto"
    aspect: str = "16:9"
    duration: float = Field(default=4.0, ge=0.5, le=600.0)
    fps: int = Field(default=24, ge=6, le=30)
    seed: int | None = None
    negative_prompt: str = ""
    audio: bool = True
    variations: int = Field(default=1, ge=1, le=4)


class SettingsIn(BaseModel):
    agnes_api_key: str | None = None
    hf_token: str | None = None


def write_env(updates: dict[str, str]) -> None:
    """Persist optional keys to the gitignored .env without exposing other lines."""
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    seen: set[str] = set()
    out: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                out.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        out.append(raw)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={value}")
    tmp = ENV_FILE.with_suffix(".env.tmp")
    tmp.write_text("\n".join(out) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, ENV_FILE)
    for key, value in updates.items():
        if value:
            os.environ[key] = value
        else:
            os.environ.pop(key, None)


def public(job: dict) -> dict:
    out = {k: v for k, v in job.items() if k != "path" and not k.startswith("_")}
    if job.get("status") == "done" and job.get("file"):
        out["output"] = f"/outputs/{job['file']}"
    return out


def save_history() -> None:
    """Keep finished renders visible in the feed across server restarts."""
    with jobs_lock:
        finished = [j for j in jobs.values() if j["status"] in ("done", "error")]
        finished.sort(key=lambda j: j.get("created", 0), reverse=True)
        clean = [{k: v for k, v in j.items() if not k.startswith("_")}
                 for j in finished[:JOB_LIMIT]]
        try:
            tmp = JOBS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(clean, default=str))
            os.replace(tmp, JOBS_FILE)
        except OSError:
            pass


def load_history() -> None:
    if not JOBS_FILE.exists():
        return
    try:
        rows = json.loads(JOBS_FILE.read_text())
    except (OSError, ValueError):
        return
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        if row.get("status") == "done":
            fname = row.get("file") or f"{row['id']}.mp4"
            if not (OUT / fname).exists():
                continue
            row["file"] = fname
        jobs[row["id"]] = row


def prune() -> None:
    finished = [j for j in jobs.values() if j["status"] in ("done", "error")]
    finished.sort(key=lambda j: j["created"])
    removed = False
    while len(jobs) > JOB_LIMIT and finished:
        old = finished.pop(0)
        if old.get("file"):
            (OUT / old["file"]).unlink(missing_ok=True)
        jobs.pop(old["id"], None)
        removed = True
    if removed:
        save_history()


def run_job(job_id: str, req: VideoRequest) -> None:
    job = jobs[job_id]
    path = OUT / f"{job_id}.mp4"
    chain = job.get("_chain") or [job["provider"]]

    def progress(frac: float, message: str) -> None:
        job["progress"] = round(max(0.0, min(1.0, float(frac))), 4)
        job["message"] = message

    errors: list[str] = []
    try:
        with render_slots:
            job["status"] = "running"
            job["started"] = time.time()
            for i, pid in enumerate(chain):
                job["provider"] = pid
                if i:
                    progress(0.0, f"falling back to {pid}")
                if pid == "agnes" and len(chain) > 1:
                    # Auto mode: only wait briefly on Agnes's shared free queue
                    # before falling over; pinned Agnes uses AGNES_QUEUE_WAIT.
                    req.queue_wait = float(os.environ.get("AGNES_AUTO_QUEUE_WAIT", "120"))
                elif pid != "agnes":
                    req.queue_wait = None
                try:
                    generate(pid, req, str(path), progress)
                    if not path.exists() or path.stat().st_size == 0:
                        raise RuntimeError("renderer produced no output")
                except Exception as exc:
                    path.unlink(missing_ok=True)
                    errors.append(f"{pid}: {type(exc).__name__}: {exc}")
                    if i == len(chain) - 1:
                        raise
                    continue
                break
        job["file"] = path.name
        job["status"] = "done"
        job["progress"] = 1.0
        job["message"] = "archived"
    except Exception as exc:  # surfaced to the UI as-is
        job["status"] = "error"
        job["error"] = " | ".join(errors) if len(errors) > 1 else f"{type(exc).__name__}: {exc}"
        job["message"] = "failed"
        path.unlink(missing_ok=True)
    finally:
        job["finished"] = time.time()
        save_history()


@app.get("/api/providers")
def api_providers():
    return {"providers": provider_info(), "styles": STYLES,
            "hf": bool((os.environ.get("HF_TOKEN") or "").strip())}


@app.post("/api/settings")
def api_settings(body: SettingsIn):
    updates: dict[str, str] = {}
    for field, env_key in (("agnes_api_key", "AGNES_API_KEY"),
                           ("hf_token", "HF_TOKEN")):
        value = getattr(body, field)
        if value is None:
            continue
        value = value.strip()
        if value and not KEY_RE.fullmatch(value):
            raise HTTPException(400, "that doesn't look like an api key / token")
        updates[env_key] = value
    if updates:
        write_env(updates)
    info = {p["id"]: p for p in provider_info()}
    return {"saved": list(updates), "agnes": info["agnes"]["available"],
            "hf": bool((os.environ.get("HF_TOKEN") or "").strip())}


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
    requested = body.provider
    if requested == "auto":
        chain = auto_providers()
        provider_id = chain[0]
    else:
        provider_id = requested
        if provider_id not in providers:
            raise HTTPException(400, f"unknown provider {provider_id}")
        if not providers[provider_id]["available"]:
            raise HTTPException(400, f"{provider_id}: {providers[provider_id]['reason']}")
        chain = [provider_id]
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
                "id": job_id, "prompt": prompt, "provider": provider_id,
                "requested_provider": requested, "_chain": list(chain),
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
    save_history()
    return {"deleted": job_id}


app.mount("/outputs", StaticFiles(directory=OUT), name="outputs")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
APK_DIR = BASE / "release"
if not (APK_DIR / "VIDEOFORGE-1.0.apk").exists():
    APK_DIR = BASE / "android" / "dist"
app.mount("/apk", StaticFiles(directory=APK_DIR), name="apk")


@app.get("/apk-qr.png")
def apk_qr():
    qr = BASE / "release" / "apk-qr.png"
    if not qr.exists():
        raise HTTPException(404, "no QR yet")
    return FileResponse(qr, media_type="image/png")


@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")


load_history()


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
