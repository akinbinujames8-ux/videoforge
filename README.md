# VIDEOFORGE

Prompt → video generator with pluggable backends. Runs fully locally on CPU
with the procedural engine, or talks to real AI video models (Replicate,
fal.ai) when you add an API key. Optional local GPU backend (LTX-Video via
diffusers) if you have CUDA.

```
~/videoforge
├── app.py              FastAPI server + job queue
├── cli.py              command-line renderer
├── engine/
│   ├── base.py         VideoRequest + Provider interface
│   ├── procedural.py   local CPU engine (noise field, particles, kinetic type)
│   ├── replicate.py    Replicate text-to-video provider
│   ├── fal.py          fal.ai provider
│   └── local.py        optional CUDA provider (LTX-Video)
├── static/index.html   web UI
└── outputs/            rendered mp4s
```

## Run

```bash
cd ~/videoforge
.venv/bin/python app.py          # → http://localhost:8000
```

Or from the terminal:

```bash
.venv/bin/python cli.py "neon city at night, rain" -o city.mp4
.venv/bin/python cli.py "a dragon over gold mountains" --style aurora --aspect 9:16
```

## Backends

| id | what | needs |
|---|---|---|
| `procedural` | local generative renderer (works out of the box) | nothing |
| `replicate` | real AI text-to-video models | `REPLICATE_API_TOKEN` |
| `fal` | real AI text-to-video models | `FAL_KEY` |
| `local` | LTX-Video on your own GPU | CUDA + `pip install torch diffusers accelerate` |

Optional model overrides: `REPLICATE_VIDEO_MODEL`, `FAL_VIDEO_MODEL`,
`LOCAL_VIDEO_MODEL`.

The procedural engine is deterministic: the same prompt and seed produce
the same video. Palettes react to keywords in the prompt (fire, ocean, gold,
ice, …) and can be forced with `style` (`neon`, `noir`, `aurora`, `glitch`,
`cosmic`, `ember`, `ocean`, `auto`).

## Android app

A real signed APK (a WebView shell around this UI, with a server switcher) is
served by the app itself:

```
http://<server-address>:8000/apk/VIDEOFORGE-1.0.apk
```

Open that on the phone, download, install (allow installs from the browser).
The gear icon inside the app changes the render server address.

Rebuild it:

```bash
cd android
./build.sh
```

Needs JDK 17 plus android platform 34 and build tools (aapt, zipalign,
apksigner, d8). The signed APK lands in `android/dist/`. On an arm64 host the
native build tools come from Ubuntu's own packages; `build.sh` documents the
paths it expects.

## API

- `POST /api/jobs` `{prompt, provider, style, aspect, duration, fps, seed, audio, variations}`
  → `{jobs: [...]}` (one job per variation, up to 4)
- `GET /api/jobs` list · `GET /api/jobs/{id}` status · `DELETE /api/jobs/{id}`
- `GET /api/providers` backends and availability
- rendered files under `/outputs/{id}.mp4`

Aspect ratios: `16:9` (640×360), `9:16` (360×640), `1:1` (480×480).
Duration 0.5–600 s, fps 6–30. Long renders simply take longer: frames are
streamed straight into the encoder, so a 10-minute clip is just a slow job,
not a memory problem.

## Soundtrack

The procedural engine synthesizes a matching ambient track (seeded pad,
sub drone, shimmer, rain texture, soft pulse) and muxes it into the mp4.
`--no-audio` in the CLI or the soundtrack checkbox in the UI turns it off.
Variations share a prompt and shift the seed by a fixed stride, so a batch
is coherent but each clip is its own take.
