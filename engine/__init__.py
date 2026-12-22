import os
from pathlib import Path


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE lines from .env without overriding the real environment."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env_file(Path(__file__).resolve().parent.parent / ".env")

from .base import ProgressFn, VideoRequest, Provider
from .procedural import ProceduralRenderer, STYLES
from .replicate import ReplicateProvider
from .fal import FalProvider
from .local import LocalProvider
from .space import SpaceProvider
from .agnes import AgnesProvider

PROVIDERS = {
    "procedural": {
        "label": "Procedural (local, no key)",
        "kind": "local",
        "available": lambda: (True, ""),
        "cls": None,
    },
    "agnes": {
        "label": AgnesProvider.label,
        "kind": "free",
        "available": AgnesProvider.available,
        "cls": AgnesProvider,
    },
    "space": {
        "label": SpaceProvider.label,
        "kind": "free",
        "available": SpaceProvider.available,
        "cls": SpaceProvider,
    },
    "replicate": {
        "label": ReplicateProvider.label,
        "kind": "api",
        "available": ReplicateProvider.available,
        "cls": ReplicateProvider,
    },
    "fal": {
        "label": FalProvider.label,
        "kind": "api",
        "available": FalProvider.available,
        "cls": FalProvider,
    },
    "local": {
        "label": LocalProvider.label,
        "kind": "local",
        "available": LocalProvider.available,
        "cls": LocalProvider,
    },
}


# Order used by "auto": free-key backend first (12 s clips), then Replicate's
# free-try model, then the keyless Space. Any other available API backend is
# appended so nothing configured is ignored.
AUTO_ORDER = ("agnes", "replicate", "space")


def auto_providers() -> list[str]:
    info = {p["id"]: p for p in provider_info()}
    chain = [pid for pid in AUTO_ORDER if info.get(pid, {}).get("available")]
    chain += [p["id"] for p in info.values()
              if p["available"] and p["id"] not in chain and p["kind"] in ("free", "api")]
    if chain:
        return chain
    return [p["id"] for p in info.values() if p["available"]]


def provider_info() -> list[dict]:
    out = []
    for pid, meta in PROVIDERS.items():
        ok, reason = meta["available"]()
        out.append({"id": pid, "label": meta["label"], "kind": meta["kind"],
                    "available": bool(ok), "reason": reason})
    return out


def generate(provider_id: str, req: VideoRequest, out_path: str, progress: ProgressFn) -> None:
    if provider_id == "procedural":
        from .procedural import ProceduralRenderer, seed_from
        w, h = req.dims()
        ProceduralRenderer(w, h, seed_from(req)).render(req, out_path, progress)
        return
    meta = PROVIDERS.get(provider_id)
    if meta is None or meta["cls"] is None:
        raise ValueError(f"unknown provider: {provider_id}")
    ok, reason = meta["available"]()
    if not ok:
        raise RuntimeError(f"{provider_id} not available: {reason}")
    meta["cls"]().generate(req, out_path, progress)
