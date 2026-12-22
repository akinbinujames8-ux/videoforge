#!/usr/bin/env python3
"""Command-line renderer.

Examples:
  .venv/bin/python cli.py "neon city at night, rain" -o city.mp4
  .venv/bin/python cli.py "a dragon over gold mountains" --style aurora --aspect 9:16
  REPLICATE_API_TOKEN=... .venv/bin/python cli.py "waves" --provider replicate
"""

from __future__ import annotations

import argparse
import sys
import time

from engine import STYLES, generate, provider_info
from engine.base import VideoRequest


def main() -> int:
    ap = argparse.ArgumentParser(description="VIDEOFORGE cli")
    ap.add_argument("prompt")
    ap.add_argument("-o", "--out", default=None)
    ap.add_argument("--provider", default="procedural")
    ap.add_argument("--style", default="auto", choices=STYLES)
    ap.add_argument("--aspect", default="16:9", choices=["16:9", "9:16", "1:1"])
    ap.add_argument("--duration", type=float, default=4.0)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--negative", default="")
    ap.add_argument("--no-audio", action="store_true", help="skip soundtrack synthesis")
    args = ap.parse_args()

    providers = {p["id"]: p for p in provider_info()}
    if args.provider not in providers:
        print(f"unknown provider, choose from: {', '.join(providers)}", file=sys.stderr)
        return 2
    if not providers[args.provider]["available"]:
        print(f"{args.provider} unavailable: {providers[args.provider]['reason']}", file=sys.stderr)
        return 2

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
    generate(args.provider, req, out, progress)
    print(f"\narchived -> {out}  ({time.time() - started:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
