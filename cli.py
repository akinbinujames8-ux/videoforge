#!/usr/bin/env python3
"""Command-line renderer.

Examples:
  .venv/bin/python cli.py "neon city at night, rain" -o city.mp4
  .venv/bin/python cli.py "a dragon over gold mountains" --style aurora --aspect 9:16
  .venv/bin/python cli.py "waves" --provider replicate
  .venv/bin/python cli.py "waves" --provider space   # keyless free fallback
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from engine import STYLES, auto_providers, generate, provider_info
from engine.base import VideoRequest


def main() -> int:
    ap = argparse.ArgumentParser(description="VIDEOFORGE cli")
    ap.add_argument("prompt")
    ap.add_argument("-o", "--out", default=None)
    ap.add_argument("--provider", default="auto")
    ap.add_argument("--style", default="auto", choices=STYLES)
    ap.add_argument("--aspect", default="16:9", choices=["16:9", "9:16", "1:1"])
    ap.add_argument("--duration", type=float, default=4.0)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--negative", default="")
    ap.add_argument("--no-audio", action="store_true", help="skip soundtrack synthesis")
    args = ap.parse_args()

    providers = {p["id"]: p for p in provider_info()}
    if args.provider == "auto":
        chain = auto_providers()
    else:
        if args.provider not in providers:
            print(f"unknown provider, choose from: auto, {', '.join(providers)}",
                  file=sys.stderr)
            return 2
        if not providers[args.provider]["available"]:
            print(f"{args.provider} unavailable: {providers[args.provider]['reason']}",
                  file=sys.stderr)
            return 2
        chain = [args.provider]

    out = args.out or f"out-{int(time.time())}.mp4"
    req = VideoRequest(prompt=args.prompt, negative_prompt=args.negative,
                       style=args.style, aspect=args.aspect,
                       duration=args.duration, fps=args.fps, seed=args.seed,
                       audio=not args.no_audio)
    last = [0.0]

    def progress(frac: float, msg: str) -> None:
        now = time.time()
        if now - last[0] > 0.15 or frac >= 1.0:
            last[0] = now
            bar = "#" * int(frac * 28)
            print(f"\r[{bar:<28}] {frac * 100:5.1f}%  {msg:<32}", end="", flush=True)

    started = time.time()
    errors: list[str] = []
    for i, pid in enumerate(chain):
        if pid == "agnes" and len(chain) > 1:
            req.queue_wait = float(os.environ.get("AGNES_AUTO_QUEUE_WAIT", "120"))
        elif pid != "agnes":
            req.queue_wait = None
        try:
            generate(pid, req, out, progress)
            break
        except Exception as exc:
            Path(out).unlink(missing_ok=True)
            errors.append(f"{pid}: {type(exc).__name__}: {exc}")
            if i == len(chain) - 1:
                print(f"\nrender failed: {' | '.join(errors)}", file=sys.stderr)
                return 1
            print(f"\n{pid} failed ({exc}); falling back to {chain[i + 1]}...",
                  file=sys.stderr)
            last[0] = 0.0
    print(f"\narchived -> {out}  ({time.time() - started:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
