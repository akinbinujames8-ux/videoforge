# VIDEOFORGE / IMAGINE

Prompt → video generator with real AI text-to-video backends and free-first
routing. The app renders long clips by splitting a request into model-sized
segments, stitching them into one mp4 and adding or keeping audio.

```
~/videoforge
├── app.py              FastAPI server + job queue (auto fallback chain)
├── cli.py              command-line renderer
├── engine/
│   ├── base.py         VideoRequest + Provider interface
│   ├── replicate.py    Replicate provider (minimax free-try default) + stitcher
│   ├── agnes.py        Agnes Video 2.5 Flash provider (free promo, needs key)
│   ├── space.py        keyless Lightricks/LTX-2.5 Hugging Face Space provider
│   ├── fal.py          fal.ai provider
│   ├── procedural.py   offline CPU engine (abstract palette fields, no prompt understanding)
│   └── local.py        optional CUDA provider (LTX-Video)
├── static/index.html   Grok-style web UI (served to the phone app)
├── android/            signed WebView APK shell + build script
└── outputs/            rendered mp4s
```

## Run

```bash
cd ~/videoforge
.venv/bin/python app.py          # → http://localhost:8000
```

`.env` next to `app.py` is loaded automatically by the server and CLI (it is
gitignored). All keys are optional — the keyless free Space backend works out
of the box:

```
# best free quality: free key from https://platform.agnes-ai.com
AGNES_API_KEY=
# Replicate token; minimax/video-01 has free runs ("Try for free")
REPLICATE_API_TOKEN=r8_...
REPLICATE_VIDEO_MODEL=minimax/video-01
# optional: free Hugging Face token raises Space ZeroGPU quota (5 min/day vs ~2)
HF_TOKEN=
```

## Free AI backends

| id | what | needs | limits |
|---|---|---|---|
| `agnes` | Agnes Video 2.5 Flash, 4–12 s 720P clips with audio | `AGNES_API_KEY` (free signup at https://platform.agnes-ai.com) | free during current promo; ~1 request/minute; shared free queue can return `503 video_queue_full` at peak times (retried automatically; `AGNES_QUEUE_WAIT` seconds, default 900) |
| `replicate` | real AI video; default `minimax/video-01` | `REPLICATE_API_TOKEN` | free-try model: limited runs, 6 s 1280×720 clips with audio |
| `space` | LTX-2.5 on the public `Lightricks/LTX-2.5` HF Space, no key | nothing (works anonymously) | ZeroGPU daily quota shared per IP/account (~1 clip/day anonymous, more with `HF_TOKEN`); Space reports reset time |
| `fal` | fal.ai models | `FAL_KEY` | paid |
| `procedural` | offline CPU renderer, not semantic | nothing | always available |
| `local` | LTX-Video on your own GPU | CUDA + torch/diffusers | hardware-dependent |

The UI default and API default are `provider: "auto"`: it tries available AI
backends in order **agnes → replicate → space** (then any other configured API
backend) and automatically falls back to the next one when a provider is out of
quota/credit. The Settings panel also lets you pin a single backend.

The quickest reliable free setup is Agnes: sign up at
https://platform.agnes-ai.com, create an API key, and paste it into **Settings →
Agnes free key** in the app (or set `AGNES_API_KEY` in `.env`). The key is
stored server-side in `.env` and never sent back to the browser. The same
Settings panel accepts a free Hugging Face token for the Space quota via
`POST /api/settings`.

Agnes's free Flash capacity is a **shared queue**: at busy times every request
is rejected with `503 video_queue_full` before a task is created (nothing is
charged). The provider retries with backoff, and rejected requests never cost
anything. A pinned `agnes` job waits up to `AGNES_QUEUE_WAIT` seconds (default
900, e.g. `AGNES_QUEUE_WAIT=3600` to wait an hour). In `auto` mode the Agnes
attempt only waits `AGNES_AUTO_QUEUE_WAIT` seconds (default 120) before falling
back to the next backend, so the queue never stalls a request for long. Off-peak
requests usually enter the queue immediately; the resulting clips still render
and archive normally.

Paid Replicate models (`wan-video/wan-2.2-t2v-fast`, `kwaivgi/kling-v2.1`,
`bytedance/seedance-1-pro`, `google/veo-3-fast`) work once the account has
credit at https://replicate.com/account/billing. Select one with
`REPLICATE_VIDEO_MODEL`.

Or from the terminal:

```bash
.venv/bin/python cli.py "neon city at night, rain" -o city.mp4
.venv/bin/python cli.py "a dragon over gold mountains" --style aurora --aspect 9:16
```

### How long renders are built

Each model has a native clip length (Agnes Flash 12 s, minimax/video-01 6 s,
Wan 2.2 7.5 s, Kling 2.1 10 s, Seedance 1 Pro 12 s, Veo 3 Fast 8 s, LTX-2.5
Space 5 s). `engine/replicate.py` / `engine/agnes.py` / `engine/space.py` split
a longer request into that many segments and render them one at a time; the
shared `_assemble` step normalises every segment to the requested aspect/fps
(1280×720, 720×1280 or 720×720), concatenates, trims to the exact duration and
handles audio. So 60 s is 5 Agnes segments, 10 Minimax segments or 12 Space
segments. Duration is 0.5–600 s, fps 6–30.

Audio: segments with native audio (minimax, LTX-2.5, Veo, Agnes when present)
keep it; otherwise a seeded ambient soundtrack is synthesized and muxed in
(`--no-audio` in the CLI or the soundtrack checkbox in the UI turns it off).
Long AI renders take a few minutes because every segment is a separate
generation.

## Android app

A signed APK (a WebView shell with a server switcher and gear settings) is
served by the app itself:

```
http://<server-address>:8000/apk/VIDEOFORGE-1.0.apk
```

Updates to the UI and backends go live on the server without rebuilding the
APK. Rebuild it with:

```bash
cd android
./build.sh
```

Needs JDK 17 plus android platform 34 and build tools (aapt, zipalign,
apksigner, d8). The signed APK lands in `android/dist/`.

### Using the app on mobile data (public tunnel)

The server is reachable on the LAN by default, which only works while the phone
is on the same Wi‑Fi. For mobile data, expose it with a Cloudflare quick tunnel:

```bash
cloudflared tunnel --url http://localhost:8000
```

Set a random `ACCESS_TOKEN=<long-random-string>` in `.env` before exposing it:
requests arriving through the tunnel (those with a Cloudflare `cf-connecting-ip`
header) then require `?k=<token>` or the `vf_access` cookie, while plain LAN
clients stay open. On load, `?k=` sets an HttpOnly cookie so the SPA, API calls,
video playback and APK downloads keep working.

To build an APK that opens the tunnel first and falls back to the LAN address,
pass the URLs at build time and write the result to `release/` (gitignored, and
served at `/apk/` in preference to `android/dist/`):

```bash
VF_DEFAULT_URL="https://<tunnel-host>/?k=<token>" \
VF_FALLBACK_URL="http://<lan-ip>:8000" \
VF_OUT_DIR="$PWD/../release" ./build.sh
```

A quick-tunnel hostname is random and changes when `cloudflared` restarts; the
gear / offline "server" button in the app can always point it at a new address,
and the LAN fallback keeps working on Wi‑Fi.

## API

- `POST /api/jobs` `{prompt, provider, style, aspect, duration, fps, seed, audio, variations}`
  → `{jobs: [...]}` (one job per variation, up to 4). `provider` defaults to
  `"auto"`: the fallback chain above. A job's `provider` field updates to the
  backend actually rendering it; failed auto jobs list every attempt's error.
- `GET /api/jobs` list · `GET /api/jobs/{id}` status · `DELETE /api/jobs/{id}`
- `POST /api/settings` `{agnes_api_key, hf_token}` → saves optional keys into the
  gitignored `.env` server-side (never returned); `GET /api/providers` backends,
  labels and availability/reason
- rendered files under `/outputs/{id}.mp4`
