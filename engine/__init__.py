from .base import ProgressFn, VideoRequest, Provider
from .procedural import ProceduralRenderer, STYLES
from .replicate import ReplicateProvider
from .fal import FalProvider
from .local import LocalProvider

PROVIDERS = {
    "procedural": {
        "label": "Procedural (local, no key)",
        "kind": "local",
        "available": lambda: (True, ""),
        "cls": None,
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
