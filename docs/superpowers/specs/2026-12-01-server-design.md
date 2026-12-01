# odysseus, project 3: the real server (Pipecat, conversations)

## Intent

Say "Okay Nabu" (later "Odysseus"), hear the chime, and talk with the assistant: ask, hear a
short spoken answer, ask a follow-up without the wake word, and let it drop back to listening
for the word when you stop. Everything runs on the user's machine; the assistant can search
the web and read the pages it finds.

Why: privacy (no cloud accounts; the only traffic leaving the network is web searches and page
fetches, through the user's own SearXNG and server) and learning. The brain will later be **pi**
run one-shot, and models change often, so every model is swappable without code changes, and
the assistant is built on an existing framework rather than hand-rolled glue.

## Goals

- **Conversations:** the wake word opens a session; follow-ups need no wake word; ~6 s of
  silence after a reply (or after the chime, if nothing is said) ends the session.
- **Short answers:** one sentence, two at most; nobody gets bored listening.
- **Smart enough to find things out:** `web_search` + `read_page`.
- **Fast:** reply audio starts ~2 s after the user stops talking (measured in the spike:
  1.9–2.4 s with Whisper-small on CPU).
- **Pluggable:** STT, LLM and TTS are each a URL + model in config.
- **All Docker**, and nothing said (or read on a web page) can reach the host or the LAN.

## Non-goals

- Barge-in (interrupting a reply by talking): needs echo cancellation; the mic is muted while
  the reply plays.
- pi (later; see "Later: pi"). Home control, QuestDB, a weather API.
- Storing transcripts or audio (might come later; build none now).
- Running the LLM (Radiance is managed separately).
- Training "Odysseus" (separate, already planned; drops in with no server change).

## Anti-goals

- Audio reaching the server outside a session (session = Recording LED on).
- The wake word detected on the server (needs always-on streaming: rejected).
- Any tool that touches the host or LAN; host mounts; the Docker socket.
- Search through a cloud API with an account.
- A model baked into code or an image.
- Rambling answers; spoken announcements like "let me search for that".

## Constraints and facts

- LLM today: container `radiance-qwen38-r4d`, model `qwen38-fp8`,
  `http://192.168.7.73:8100/v1`, OpenAI chat API with tools, bearer key (goes in
  `server/.env`, git-ignored). Both GPUs full → STT/TTS on CPU.
- Thinking off per request: `reasoning_effort = "none"`. Answers start in ~0.02 s.
- **Spike results (2026-12-01, Pipecat 1.17.0, throwaway, deleted):** a ~60-line Pipecat bot
  over a raw-PCM WebSocket with speaches (faster-whisper-small, Kokoro) + Radiance + SearXNG
  worked end to end: correct 1986 World Cup answer, tool loop with search (0.7 s), TTS
  streamed per sentence. Found: Pipecat's `OpenAITTSService` rejects non-OpenAI voice names
  (`af_heart`); the model announced its search aloud; SearXNG snippets lacked a weather
  forecast (→ `read_page`); many deprecation warnings (pin the version).
- Prompt measurements (thinking off, 8 questions): "Answer in one sentence, two at most, under
  25 words. Lead with the answer." → mean 19 words (~8 s), max 33.
- Pipecat supports server-side turn detection (Silero VAD, smart-turn analyzer, speech-timeout
  stop strategies), user-mute strategies, idle events, and direct functions as tools.
- speaches: `ghcr.io/speaches-ai/speaches:latest-cpu` (pin by digest), models pulled with
  `POST /v1/models/{id}`. The host's stale ghcr login gets "denied"; pull anonymously.
- Everything runs on this PC (192.168.7.73), the same host as Radiance; the spike's latency
  was measured here, so STT/TTS share the CPU with Radiance's host side.
- Firmware today (main `44b6f1d`): wake word (microWakeWord "Okay Nabu") + on-chip VAD +
  `Waiting` state + 300 ms pre-roll + chime + HTTP `POST /turn` client (`src/http.rs`) +
  BOOT push-to-talk. Board: ESP32-S3, 2 MB PSRAM.

## Approaches considered

- **A. Pipecat over a WebSocket session, server-side turn-taking (picked).** Conversations,
  sentence-streamed replies, tool loop and turn detection come from Pipecat; the firmware
  loses its VAD and HTTP code and gains a small WebSocket client.
- **B. Hand-written glue behind the existing `POST /turn`.** ~200 lines, no firmware change,
  but one request per wake word (no conversations), reply only after the full answer, and
  reinvents what Pipecat does.
- **C. Pipecat with on-board turn detection** (board sends start/stop). Works, but each
  follow-up needs the chip's VAD plus timers for the follow-up window: turn-taking built twice.
- **D. Pipecat's own wake phrase** (transcript match). Needs the mic streamed to the server
  all the time: rejected for privacy, CPU and reliability.

## Design

### Protocol (`docs/api.md`, replaces `POST /turn`)

WebSocket `ws://<ODYSSEUS_SERVER>/session`, one per conversation.

- **Device → server, binary:** mic audio, 16 kHz s16le mono, sent only while the device is
  listening (from session open until a `speaking` event, and again after it has finished
  playing everything and received `listening`).
- **Server → device, binary:** reply audio, same format.
- **Server → device, text (JSON):** `{"type":"listening"}` (your turn),
  `{"type":"thinking"}` (turn ended, working), `{"type":"speaking"}` (reply audio follows),
  then `listening` again after the last reply byte. The server closes the socket to end the
  session (idle, cap, error). Device → server text: none.
- Server ends the session after `idle_secs` (6) with no user speech once it is the user's
  turn, and after `session_cap_secs` (300) in any case. The device closes if it gets no
  frame or pong for 10 s (pings every 5 s).

### Firmware changes

- Remove: on-chip VAD model and `Mode::Speech`, `Waiting` state and its timeouts, the
  pre-roll buffer, `src/http.rs`, the 30 s turn cap, BOOT hold-to-talk.
- Keep: wake word (`Mode::Word` in Ready), chime (mic discarded while chiming), Player, LEDs.
- New state flow: Ready —(word or BOOT press)→ chime → open socket → **Listening** (Recording
  LED; mic streamed) —`thinking`→ **Thinking** (Processing LED; mic not sent) —`speaking`→
  **Speaking** (Playing LED; reply played; mic not sent) —`listening` + playback drained→
  Listening … socket closed → Ready. Connect failure or socket error → Ready + error LED.
  Wake word off for the whole session (the reply can't re-trigger it); warm-up after.
- New `src/ws.rs`: a minimal RFC 6455 client (handshake, masked binary/text frames out,
  unmasked frames in, ping/pong, close) with host tests, or the `embedded-websocket` crate if
  it fits no_std/embassy cleanly (builder's call; prefer the crate).

### Containers (`server/compose.yml`)

- **`speech`**: speaches CPU, pinned; models (`Systran/faster-whisper-small`,
  `speaches-ai/Kokoro-82M-v1.0-ONNX`) pulled before `odysseus` starts (init step +
  healthcheck), cached in a named volume.
- **`search`**: SearXNG, pinned, JSON format on, limiter off (`server/searxng/settings.yml`).
- **`odysseus`**: Pipecat (pinned) + FastAPI/uvicorn + trafilatura, `server/Dockerfile`,
  publishes `:8080`; reads `server/odysseus.toml` (read-only mount) and `server/.env`.
- **`egress`**: smokescreen, the only path `read_page` uses; default deny of non-public
  addresses, no allowlist of internal hosts.
- Network-level isolation beyond that (host firewall rules, internal-only networks) is not
  built (call): `search` and `speech` need the internet (searches, model pulls), `odysseus`
  needs Radiance on this host, and the model has no tool that opens connections except
  through `egress`. Revisit if tools that run code (pi) arrive.
- All: non-root, `read_only` + tmpfs `/tmp`, `cap_drop: [ALL]`, `no-new-privileges`, no host
  mounts beyond the config files, never the Docker socket; `speech`/`search` publish nothing.
- `just up` / `down` / `logs`. The old stub (`server/stub.py`) and `just serve` are removed.

### Protocol details (calls)

- The server sends `listening` right after the socket opens.
- `thinking` may be followed by `listening` with no `speaking` (empty transcript or reply).
- The server paces reply audio at real time (Pipecat's output transport does), so
  `listening` and the idle timer line up with the end of playback.
- The board opens the socket while the chime plays and streams from the moment it is open
  and the chime has ended; mic audio during the chime is discarded, as today.
- A good connect clears the error LED. BOOT during a session ends it (board closes the socket);
  handy to cut a reply short.
- One session at a time: a new connection closes the previous one.
- `log_text` covers transcripts, replies and tool queries/URLs in the log lines.

### The bot (`server/bot.py`)

Per WebSocket connection, one Pipecat pipeline:
`transport.input() → STT → user aggregator → LLM → TTS → transport.output() → assistant aggregator`.

- Transport: Pipecat's FastAPI WebSocket transport with our serializer: binary ↔ audio
  frames; Pipecat's user-turn/bot-speaking frames → the `listening`/`thinking`/`speaking` text
  events.
- Turns: Silero VAD + a stop strategy chosen by measurement (smart-turn if it runs well on
  CPU, else a speech timeout ~0.8 s). User muted while the bot speaks. Idle → end session.
- STT: `OpenAISTTService` → `[stt]` URL/model. LLM: `OpenAILLMService` → `[llm]`, with
  `extra = { reasoning_effort = "none" }`, `max_tokens`. TTS → `[tts]`: a small TTS service
  for OpenAI-compatible servers that passes `voice` through (Pipecat's OpenAI one validates
  against OpenAI's voice list). Markdown stripped before TTS (Pipecat's text filter).
- Conversation context lives for the session only.
- Errors (LLM/STT/TTS failure, tool timeout) → the bot says "Sorry, something went wrong."
  (pre-synthesised at startup) and keeps the session; three in a row → close.

### Tools (`server/tools.py`)

- `web_search(query)` → SearXNG JSON, top 5 as `title — url — snippet`.
- `read_page(url)` → main text of the page, ≤ 4000 chars. Guards:
  - only URLs returned by `web_search` earlier **in this session**;
  - `http`/`https` only, fetched **through an egress proxy container, `egress`** (Stripe's
    [smokescreen](https://github.com/stripe/smokescreen), built from a pinned tag): it refuses
    private, loopback, link-local and other non-public addresses after DNS resolution,
    including on redirects. Using it instead of hand-written IP checks (call: an existing,
    hardened SSRF filter beats ours);
  - 5 s timeout, ≤ 2 MB body, no cookies; text via trafilatura;
  - ≤ 2 `read_page` calls per user turn.
- Tool results are untrusted text; the model's only powers are these two tools.

### Config (`server/odysseus.toml`)

```toml
log_text = false
idle_secs = 6
session_cap_secs = 300

[stt]
url = "http://speech:8000/v1"
model = "Systran/faster-whisper-small"

[llm]
url = "http://192.168.7.73:8100/v1"
model = "qwen38-fp8"
key_env = "RADIANCE_KEY"
max_tokens = 150
extra = { reasoning_effort = "none" }
system = """You are Odysseus, a voice assistant; your reply is spoken aloud. Answer in one \
sentence, two at most, under 25 words. Lead with the answer. Plain speech: no lists, markdown, \
preamble, or follow-up questions. Use web_search for facts, news, weather, sports, prices or \
anything you are not sure of, and read_page when the snippets don't hold the answer. Never say \
that you are searching or reading; just answer."""

[tts]
url = "http://speech:8000/v1"
model = "speaches-ai/Kokoro-82M-v1.0-ONNX"
voice = "af_heart"

[search]
url = "http://search:8080"
results = 5
```

### Tuning (part of the build)

`server/tune.py` runs ~15 questions (facts, how-tos, opinions, jokes, follow-ups, ones that
need search and page reads, incl. "weather in Lisbon tomorrow" and the 1986 World Cup) through
the LLM + tools and prints words, est. speech seconds, tool calls, latency and the text.
Iterate the prompt / `max_tokens` until mean ≤ 20 words, max ≤ 35, no spoken search
announcements, those two answered right. Measure thinking `low` (budget 256) vs off; switch
only if it adds < 2 s and is clearly better. Then the user picks a Kokoro voice by ear.

### Testing

- Server (`server/test_*.py`, run in the image): `read_page` guards (private/loopback/
  link-local v4+v6, redirect to private, URL not from search, non-http scheme, size cap);
  serializer (audio ↔ binary, events → JSON); a session test with a fake WebSocket client and
  fake STT/LLM/TTS/SearXNG servers: turn → reply audio + events in order; idle → server closes.
- Firmware: host tests for the new state machine and `ws.rs` framing (like `http.rs` today);
  existing wake/frontend/model tests unchanged.
- Live: a PC client (`server/client.py`, streams a WAV like the board) for latency; then the
  board: conversation with a follow-up, idle close, reply doesn't re-trigger the word, no mic
  audio sent while speaking, server down → error LED.

## Later: pi

pi runs inside the odysseus image (Node + pinned pi), never via `docker run` (Docker socket =
host root): a Pipecat LLM-like processor that runs `pi -p --no-session --no-extensions
--no-skills --no-context-files --no-builtin-tools` with its own baked-in config whose only
provider is Radiance, and the same two tools. Same container walls.

## Left to the builder

- Image tags/digests; Whisper size by latency; the stop strategy by measurement.
- `embedded-websocket` vs a hand-written client.
- Exact mapping of Pipecat frames to the three events.
