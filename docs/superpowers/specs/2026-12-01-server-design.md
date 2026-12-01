# odysseus, project 3: the real server

## Intent

The device (project 1) and the wake word (project 2) send a spoken request to `POST /turn`
(`docs/api.md`) and play whatever audio comes back. Today the server is `server/stub.py`, which
echoes. This project replaces it with a real one: speech in, a spoken answer out, everything on
the user's own machine.

Why: privacy (no cloud, nothing leaves the home network) and learning. What the assistant
*does* is not decided yet. The first version is plain chat. The eventual "brain" is **pi** run
one-shot (`pi -p`, the agent harness already installed on the PC), so the brain must be
swappable without touching the rest. Models also change and get updated often; swapping any
model must be a config change, not a code change.

## Goals

- A **pipeline server**: `/turn` runs an ordered list of steps (API calls and transformations)
  defined in a config file. Plain chat = speech-to-text → chat model → trim → text-to-speech →
  convert to device audio.
- Every model is behind a URL + model name in config. Swapping Whisper, the TTS voice/engine,
  or the LLM (Radiance, hipfire, anything OpenAI-compatible) = edit config, restart.
- **Short answers**: spoken replies of one or two sentences, never cut mid-word.
- Answers start playing within the device's 30 s first-byte limit with margin (target: < 5 s
  for a short request).
- **All Docker.** Nothing installed on the host beyond what is there (Docker, the running
  Radiance container).

## Non-goals

- Tools, home control, QuestDB queries: later, through pi.
- Streaming (reply audio starts before the whole answer exists). Answers are short; add if
  latency demands it.
- A WebSocket transport, interrupting replies.
- Running pi. This project builds the generic `command` step (tested with `cat`); putting pi
  in the image or mounting it, and checking it only talks to local models, is the later
  project that adopts it.
- Conversation memory: each turn stands alone (call; add when follow-up questions matter).
- Running the LLM: Radiance is already up and managed separately; this project only calls it.

## Anti-goals

- Audio or text leaving the home network, at any step.
- Recordings or transcripts kept by default.
- A model choice baked into code or into an image.
- Installing Python packages, ROCm, or model runtimes on the host.

## Constraints and facts

- API (unchanged): request and reply are raw s16le 16 kHz mono; empty body is a valid turn;
  empty 200 = nothing to say; any non-200 = device error LED. Device timeouts: connect 3 s,
  first reply byte 30 s, stall 5 s.
- The LLM today: `radiance-qwen38-r4d` (`stilldeadcode/radiance:1.6.0`) serving `qwen38-fp8` at
  `http://192.168.7.73:8100/v1/chat/completions`, bearer key required, host networking, both
  GPUs, 96 MiB GPU headroom. **Nothing else fits on the GPUs** → STT and TTS run on CPU
  (24 cores, 60 GB RAM).
- Radiance defaults to thinking on (`--reasoning-effort low`, budget 2048 tokens). A request
  sending `"reasoning_effort": "none"` turns thinking off for that request. Thinking would cost
  seconds and tokens a spoken answer can't use.
- Neither Radiance nor hipfire serves speech-to-text or text-to-speech (LLM engines only;
  checked `--help`, architectures, hipfire repo).
- The Radiance key is a secret: passed via env from a git-ignored file, never committed.

## Approaches considered

- **A. Thin pipeline server + separate OpenAI-compatible services (picked).** The odysseus
  server only orchestrates: it calls `/v1/audio/transcriptions`, `/v1/chat/completions`,
  `/v1/audio/speech` at configured URLs and does the transformations in between. Every model
  is someone else's container. Trade-off: one more container than B.
- **B. All-in-one image** with Whisper and Piper linked in. Fewer moving parts, but a new
  speech model means a rebuilt image — against "models change".
- **C. Gemma 4 on Radiance hears the audio directly** (Radiance supports an audio encoder).
  Skips STT, but the GPUs are full with Qwen and it ties the brain to one model family.
  Possible later as a pipeline variant.

The user picked A.

## Design

### Containers (`server/compose.yml`)

- **`speech`**: [speaches](https://github.com/speaches-ai/speaches), CPU image, pinned tag.
  OpenAI-compatible STT (faster-whisper) and TTS (Kokoro, Piper). Models live in a named
  volume and are pre-pulled when the stack starts (`just up`), so the first turn doesn't
  time out on a download (call). Port bound to the LAN interface only as needed by `odysseus`; ideally
  not published at all (compose network).
- **`odysseus`**: the pipeline server, built from `server/Dockerfile`. Publishes `:8080` (the
  port the board is flashed with — the stub is stopped first). Reads `server/pipeline.toml`
  (mounted) and `RADIANCE_KEY` from `server/.env` (git-ignored).
- **Radiance stays as it is**, outside compose. `odysseus` reaches it at its LAN address.

`just up` / `just down` / `just logs` wrap `docker compose -f server/compose.yml`.

### The pipeline server (`server/odysseus.py`)

Python 3, standard library only (`http.server`, `urllib.request`, `tomllib`, `wave`,
`subprocess`, `json`), plus `ffmpeg` in the image. Reuses the stub's request-body reader
(chunked + Content-Length). A turn:

1. Read the body (raw PCM). Empty → 200 empty.
2. Run the configured steps in order. Each step takes a value and returns one; the value is
   bytes (audio) or str (text). A step returning empty text ends the turn with an empty 200
   (e.g. Whisper heard nothing).
3. Final value must be device audio (bytes) → 200 with Content-Length.
4. Any step error or timeout → 502 and a log line naming the step. One turn deadline of
   25 s (under the device's 30 s); each step gets `min(its timeout, time left)` (call).

### Steps (each a small function, selected by `kind`)

| kind | in → out | does |
|---|---|---|
| `stt` | audio → text | wrap PCM in a WAV header, multipart POST to `{url}/v1/audio/transcriptions` with `model`, `language` |
| `chat` | text → text | POST `{url}/v1/chat/completions`: `system` prompt + user text, `max_tokens`, extra JSON fields from config merged in (e.g. `reasoning_effort = "none"`); bearer key from the env var named by `key_env` |
| `trim` | text → text | strip markdown/emoji/stage directions, cut to the last full sentence within `max_chars` |
| `tts` | text → audio | POST `{url}/v1/audio/speech` with `model`, `voice`, `response_format = "wav"` |
| `to_device` | audio → audio | `ffmpeg` → s16le 16 kHz mono raw (handles whatever rate/format TTS returns) |
| `command` | text → text | run `argv` with the text on stdin, stdout is the result (the pi hook: `["pi", "-p", ...]`); not used in plain chat |

Adding a step kind = one function + one dict entry. No plugin system.

### Config (`server/pipeline.toml`), plain chat

```toml
[[step]]
kind = "stt"
url = "http://speech:8000"
model = "Systran/faster-whisper-small"     # builder: pick size by measured latency
language = "en"
timeout = 8

[[step]]
kind = "chat"
url = "http://192.168.7.73:8100"
model = "qwen38-fp8"
key_env = "RADIANCE_KEY"
system = "You are Odysseus, a voice assistant. Answer in one or two short spoken sentences. No lists, no markdown, no emoji."
max_tokens = 150
extra = { reasoning_effort = "none" }
timeout = 12

[[step]]
kind = "trim"
max_chars = 300

[[step]]
kind = "tts"
url = "http://speech:8000"
model = "speaches-ai/Kokoro-82M-v1.0-ONNX"
voice = "af_heart"                          # builder: the user listens and picks
timeout = 8

[[step]]
kind = "to_device"
```

Swapping the brain to hipfire = change `url`/`model`/`key_env`. Swapping to pi later = replace
the `chat` step with a `command` step.

### Short answers, three layers

1. System prompt asks for one or two spoken sentences.
2. `max_tokens` (~150) with thinking off.
3. `trim` cuts at the last sentence end within `max_chars` (~300 chars ≈ 15–20 s of speech),
   and removes markdown so TTS doesn't read asterisks.

### Logging

Per turn, one line: step timings, audio in/out seconds, text lengths. Transcript and reply
text only when `log_text = true` (top-level config, default false). Nothing written to disk.

### Testing

- Unit tests (`server/test_odysseus.py`, stdlib `unittest`, run on the host like the stub's
  or inside the image): `trim` cases; step chaining with fake local HTTP services standing in
  for speaches/Radiance (as `test_stub.py` does); empty transcript → empty 200; failing step
  → 502; WAV wrapping round-trips.
- Live check: `curl` a recorded request through the real stack, then a turn from the board.
  Record latency per step in the README.

## Left to the builder

- speaches image tag (pin it; verify the CPU image serves both endpoints and that its STT
  accepts WAV multipart and TTS returns WAV for Kokoro). If speaches doesn't work out,
  separate OpenAI-compatible STT and TTS containers fit the same config.
- Whisper size (small vs medium vs turbo) by measured latency on this CPU.
- Exact `trim` rules.
- Whether tests run on host python or in the image (host python is already used for the stub).
