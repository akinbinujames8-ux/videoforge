from dataclasses import dataclass
from typing import Callable, Optional, Protocol


ProgressFn = Callable[[float, str], None]


@dataclass
class VideoRequest:
    prompt: str
    negative_prompt: str = ""
    style: str = "auto"
    aspect: str = "16:9"
    duration: float = 4.0
    fps: int = 24
    seed: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    audio: bool = True
    # Per-request hint for providers with a busy shared queue (Agnes free):
    # seconds to keep retrying before failing over. None = provider default.
    queue_wait: Optional[float] = None

    def dims(self) -> tuple[int, int]:
        preset = {"16:9": (640, 360), "9:16": (360, 640), "1:1": (480, 480)}
        w, h = preset.get(self.aspect, preset["16:9"])
        if self.width and self.height:
            w, h = self.width, self.height
        return int(w) // 2 * 2, int(h) // 2 * 2

    def frames(self) -> int:
        return max(2, int(round(self.duration * self.fps)))


class Provider(Protocol):
    id: str
    label: str
    kind: str

    def generate(self, req: VideoRequest, out_path: str, progress: ProgressFn) -> None: ...
