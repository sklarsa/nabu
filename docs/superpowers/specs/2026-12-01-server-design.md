# odysseus, project 3: the real server

## Intent

The device (project 1) and the wake word (project 2) send a spoken request to `POST /turn`
(`docs/api.md`) and play whatever audio comes back. Today the server is `server/stub.py`, which
echoes. This project replaces it with a real one: speech in, a short spoken answer out, on the
user's own machine, able to look things up on the web.

Why: privacy (no cloud accounts; the only thing leaving the network is a search query, through
the user's own SearXNG) and learning. The eventual brain is **pi** run one-shot, so the brain
must be swappable without touching the rest. Models change and get updated often; swapping any
model is a config change, not a code change.

## Goals

- `/turn` = speech-to-text → brain → trim → text-to-speech → device audio. A fixed flow with
  **three pluggable slots** (STT, brain, TTS), each a URL + model in config.
- The brain can call **one tool, `web_search`**, backed by a self-hosted SearXNG.
- **Short answers**: one sentence, two at most; a user should not get bored listening.
- Something always plays: a timeout plays a short "sorry, that took too long".
- **All Docker**, and a spoken sentence can't reach the host.

## Non-goals

- pi (later; see "Later: pi"). Home control, QuestDB, other tools.
- `read_page` / fetching URLs (later; needs private-address blocking, see Safety).
- Streaming reply audio, WebSocket, interrupting replies.
- Conversation memory: each turn stands alone (call).
- Storing transcripts or audio. Might come later; keep the turn's text in one place in code
  so a store can be added, but build none now.
- Running the LLM: Radiance is already up and managed separately.

## Anti-goals

- Anything a spoken sentence (or a search result) can do to the host: no shell tool, no host
  mounts, no Docker socket, ever.
- Search through a cloud API with an account/key.
- A model choice baked into code or an image.
- Installing anything on the host besides containers.
- Long, rambling answers.

## Constraints and facts

- API (unchanged): request and reply raw s16le 16 kHz mono; empty body valid; empty 200 =
  nothing to say; non-200 = device error LED. Device timeouts: connect 3 s, first reply byte
  30 s, stall 5 s.
- LLM today: container `radiance-qwen38-r4d` (`stilldeadcode/radiance:1.6.0`), model
  `qwen38-fp8`, `http://192.168.7.73:8100/v1/chat/completions`, tools supported, bearer key
  required, host networking, both GPUs with 96 MiB headroom → **STT and TTS run on CPU**
  (24 cores, 60 GB RAM). The key goes in `server/.env` (git-ignored).
- Radiance and hipfire serve LLMs only (no STT/TTS); both speak the OpenAI chat API.
- **Measured (2026-12-01, 8 mixed questions, thinking off):** latency 0.1–0.7 s per answer.
  Length is set by the prompt, not `max_tokens`:

  | system prompt | mean | max |
  |---|---|---|
  | "one or two short spoken sentences" | 31 words (~12 s) | 48 |
  | "at most 30 words, answer first" | 23 (~9 s) | 37 |
  | **"one sentence, two at most, under 25 words, lead with the answer"** | **19 (~8 s)** | **33** |
  | "one sentence, under 20 words" | 13 (~5 s) | 17 — curt |

  Thinking off got "who won the 1986 World Cup?" wrong twice (said West Germany) → search.

## Approaches considered

- **A. Thin server, separate OpenAI-compatible services, server runs the tool loop itself
  (picked).** One fixed tool, no shell; isolation = the container.
- **B. pi in a locked-down container now.** pi has no sandbox of its own: it runs as the
  invoking user with `bash`/`write`/`edit` and loads `~/.pi` (keys, extensions, MCP). Its
  `--tools` allowlist filters, it doesn't isolate. Safe only with the same container walls as
  A, plus Node, a pi search extension and a clean config. More to build for the same result
  today.
- **C. All-in-one image** with Whisper/Piper linked in: a new speech model = rebuild. Rejected
  for pluggability.
- **D. Gemma 4 hears audio directly** on Radiance: GPUs full, ties the brain to one family.

## Design

### Containers (`server/compose.yml`)

- **`speech`**: [speaches](https://github.com/speaches-ai/speaches) CPU image, pinned tag.
  OpenAI-compatible STT (faster-whisper) and TTS (Kokoro/Piper). Models in a named volume,
  **downloaded on container start** (entrypoint or one-shot init service pulls the configured
  models before `odysseus` starts — `depends_on` with a healthcheck).
- **`search`**: SearXNG, pinned tag, JSON output enabled in its `settings.yml`
  (`server/searxng/settings.yml`, committed), no published port.
- **`odysseus`**: built from `server/Dockerfile` (python slim + ffmpeg). Publishes `:8080` (the
  board's flashed target; stop the stub first). Reads `server/odysseus.toml` (mounted
  read-only) and `server/.env`.
- Radiance stays outside compose; `odysseus` reaches it at `192.168.7.73:8100`.

`just up` / `down` / `logs` wrap `docker compose -f server/compose.yml`.

### Safety (all containers)

Non-root user, `read_only: true` (tmpfs `/tmp`), `cap_drop: [ALL]`,
`no-new-privileges`, **no host bind mounts except the read-only config files**, never
`/var/run/docker.sock`. `speech` and `search` publish no ports. The model's only power is
`web_search(query)`, which goes to SearXNG and returns titles + snippets as text. Search
results are untrusted text fed to the model; with no other tools, the worst they can do is
make the answer wrong.

### The server (`server/odysseus.py`)

Python 3: stdlib `http.server`/`tomllib`/`wave`/`subprocess` (ffmpeg) plus the official
**`openai`** package (pinned, in the image) for the STT, chat-with-tools and TTS calls —
don't hand-roll multipart or tool-call parsing. SearXNG is one `urllib` GET. Reuses the
stub's body reader. The server is glue only; the heavy parts are existing projects (speaches,
SearXNG, Radiance). Voice-agent frameworks (Pipecat, LiveKit Agents) target realtime streaming
and Home Assistant Assist brings all of Home Assistant: overkill for one request per turn. A turn:

1. Read body. Empty → 200 empty.
2. **STT**: wrap PCM in WAV, multipart POST `{stt.url}/v1/audio/transcriptions`. Empty text →
   200 empty.
3. **Brain** (`brain.kind = "chat"`): POST `{brain.url}/v1/chat/completions` with the system
   prompt, the transcript, `tools = [web_search]`, `max_tokens`, plus `brain.extra` merged in
   (`reasoning_effort = "none"`). If the reply has tool calls, run them (SearXNG
   `/search?q=…&format=json`, top `search.results` hits as title + snippet), append, call
   again. At most `brain.max_rounds` (2) tool rounds; after that, one last call without tools.
4. **Trim**: strip markdown/emoji, cut to the last full sentence within `trim.max_chars`.
5. **TTS**: POST `{tts.url}/v1/audio/speech` (`response_format = "wav"`).
6. **To device**: ffmpeg → s16le 16 kHz mono. 200 with Content-Length.

**Limits:**
- Turn deadline 25 s (under the device's 30 s). Each HTTP call gets the time left.
- Deadline passed or a step fails → 200 with the **"sorry" clip**: "Sorry, that took too long."
  / "Sorry, something went wrong." — synthesised through the TTS slot at startup and kept in
  memory (so they use the current voice). If TTS itself is down at startup, retry until it is
  (the `speech` healthcheck makes that rare); if TTS fails mid-turn, 502 → error LED.
  Each failure logs the step and the reason.
- `max_tokens` hit → the text is cut at its last sentence by `trim`, nothing special.

Brain kinds are a dict of functions: `chat` now; `command` later (pi). No generic step
pipeline.

### Config (`server/odysseus.toml`)

```toml
log_text = false            # transcript + reply in the log line

[stt]
url = "http://speech:8000"
model = "Systran/faster-whisper-small"     # builder: pick by measured latency
language = "en"

[brain]
kind = "chat"
url = "http://192.168.7.73:8100"
model = "qwen38-fp8"
key_env = "RADIANCE_KEY"
max_tokens = 150
max_rounds = 2
extra = { reasoning_effort = "none" }
system = "You are Odysseus, a voice assistant; your reply is spoken aloud. Answer in one sentence, two at most, under 25 words. Lead with the answer. Plain speech: no lists, markdown, preamble, or follow-up questions. Use web_search for facts, news, weather, sports, prices, or anything you are not sure of."

[search]
url = "http://search:8080"
results = 5

[tts]
url = "http://speech:8000"
model = "speaches-ai/Kokoro-82M-v1.0-ONNX"
voice = "af_heart"                          # builder: the user listens and picks

[trim]
max_chars = 300
```

Swap the LLM (hipfire, another Radiance model) = edit `[brain]`. Swap STT/TTS models = edit
`[stt]`/`[tts]` (and the pre-pull list). Thinking on = `extra = { reasoning_effort = "low",
thinking_token_budget = 256 }`.

### Thinking

Off by default: search covers facts, and thinking adds seconds of silence. **Builder
measures** low thinking (budget ~256) vs off on the same question set with search enabled; if
low adds < 2 s and clearly answers better, turn it on and show the user the numbers.

### Tuning (part of the build, not an afterthought)

A script (`server/tune.py`, run in the image) sends a fixed list of ~15 spoken-style questions
(facts, how-tos, opinions, jokes, news/weather that need search) through the brain + trim and
prints per question: words, est. seconds of speech (words ÷ 2.5), tool calls, latency, text.
Iterate the system prompt / `max_tokens` until: mean ≤ 20 words, max ≤ 35, search used for
current facts, the 1986 World Cup answered right. Then a listening pass: the user hears a few
TTS voices on one answer and picks.

### Logging

One line per turn: step timings, audio seconds in/out, word count, tool calls. Text only with
`log_text = true`. Nothing written to disk.

### Testing

`server/test_odysseus.py`, stdlib `unittest`, run in the image (it has `openai`): fake local HTTP
servers stand in for speaches, Radiance (including a tool-call round) and SearXNG. Cases: happy
path; empty transcript → empty 200; tool round → search called, second call has the results;
`max_rounds` respected; deadline → sorry clip; failing brain → sorry clip; `trim` cases; WAV
wrapping. Then live: `curl` a recorded request through the stack, then a turn from the board;
record per-step latency in the README.

## Later: pi

pi runs **inside the odysseus image** (Node + pinned pi), never via `docker run` (that needs
the Docker socket = host root). Brain `kind = "command"`: `pi -p --no-session
--no-extensions --no-skills --no-context-files --no-builtin-tools -e <searxng tool>
--system-prompt … "<transcript>"`, with a config baked into the image whose only provider is
Radiance. Same container walls. Not built in this project.

## Left to the builder

- speaches and SearXNG tags (pin; verify speaches' CPU image serves both endpoints, accepts WAV
  multipart, returns WAV for Kokoro). If speaches doesn't work out, separate OpenAI-compatible
  STT/TTS containers fit the same config.
- Whisper size by measured latency; trim rules; how pre-pull is wired.
- How the brain sees the tool definition (OpenAI `tools` JSON schema) — standard.
