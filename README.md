# nabu

A home voice assistant that keeps everything on the home network: an ESP32-S3 Feather with an
I2S mic and speaker, talking to a server you run. Bare-metal Rust on the board (`esp-hal`,
`no_std`, Embassy); the server is all Docker.

## Status

Working:

- Say **"Okay Nabu"**, hear the chime, and talk. The board opens a conversation with the server
  ([docs/api.md](docs/api.md)) and streams the mic while it's your turn. The server works out when
  you've finished and answers in a sentence or two, out loud. Ask a follow-up without the wake
  word; about 6 s of silence ends the conversation.
- The assistant searches the web and reads the pages it finds for anything factual (news,
  weather, prices, results), and knows the date and time.
- BOOT opens a conversation too; pressing it during one ends it.
- Nothing is sent outside a conversation (Recording LED on).
- Reply audio starts ~1.8 s after you stop talking for a plain answer, ~3.5 s with one search,
  ~5.5 s with two.

Known rough edges: if the bot process crashes mid-conversation the board goes back to Ready
without lighting the error LED; the Error LED is also lit while Wi-Fi first connects at boot
(~10 s).

## Models

| job | model | runs on |
|---|---|---|
| Wake word | microWakeWord `okay_nabu` (int8) | the board, ~8 % of its CPU |
| Speech → text | Qwen3-ASR 1.7B (`qwen3-asr`) | Radiance, GPU 1 |
| Answers | Qwen3.8-27B IQ5R-V4 (`qwen38-fp8` alias), thinking on with a 192-token budget | Radiance, GPU 0 |
| Text → speech | Breeze-TTS-2 (`breeze-tts2`), streamed; the voice is described in `instructions` | Radiance, GPU 1 |
| End of your turn | Silero VAD + Pipecat smart-turn v3 | `nabu` container, CPU |

Each server-side model is a URL + name in `server/nabu.toml`: edit, then
`docker compose -f server/compose.yml restart nabu`. The three GPU models share one Radiance
process at `192.168.7.73:8100` (see [Radiance](#radiance)); Whisper and Kokoro still run on CPU in
the `speech` container as a fallback (`nabu.toml` shows how to switch back).

The wake word runs on a no_std Rust port of TensorFlow Lite Micro's audio frontend and int8
kernels (`src/wake/`), checked bit for bit against the reference implementations by
`just test`. `models/okay_nabu` and `models/vad` (a speech detector, now only a test vector for
the interpreter) are microWakeWord's pretrained models (Apache-2.0,
[esphome/micro-wake-word-models](https://github.com/esphome/micro-wake-word-models); see
`models/NOTICE`), exported to Rust by `training/export_model.py`.

## Wiring

Adafruit ESP32-S3 Feather (5477, 4 MB flash / 2 MB PSRAM), on USB power.

| Part | Feather pin |
|---|---|
| INMP441 VDD | 3V |
| INMP441 GND, L/R | GND (L/R low = left channel) |
| INMP441 SCK / WS / SD | 11 / 10 / 9 |
| MAX98357A Vin | USB (5 V), 100 µF across Vin–GND |
| MAX98357A GND | GND |
| MAX98357A BCLK / LRC / DIN | A0 / A1 / A2 (32-bit slots: 64 bit clocks per sample) |
| MAX98357A GAIN, SD | unconnected |
| Speaker (4 Ω, 3 W) | amp + / − |

Status LEDs, each from its pin through 150 Ω, long leg toward the pin, short leg to GND:

| LED | Pin | Colour here | On when |
|---|---|---|---|
| Ready | 13 | on-board red | Wi-Fi up, listening for the wake word / BOOT |
| Recording | 12 | red | Conversation opening, or your turn: mic audio going to the server |
| Processing | A3 | blue | The server is working on what you said |
| Playing | A4 | green | Reply playing (mic not sent) |
| Error | A5 | yellow | Last conversation failed (server unreachable or silent), or Wi-Fi down; clears on the next good connect |

## Use

Needs the `esp` Rust toolchain (`espup install`), `espflash`, `just`, Docker.

```sh
cp server/.env.example server/.env   # then fill in RADIANCE_KEY and SEARXNG_SECRET
just up                        # server stack on :8080 (first start downloads the speech models)
NABU_SERVER=<this-host>:8080 WIFI_SSID=… WIFI_PASSWORD=… just flash  # USB flash (installs dual-OTA partition table)
NABU_SERVER=<this-host>:8080 WIFI_SSID=… WIFI_PASSWORD=… just ota    # build & stage Wi-Fi OTA update (pulled when Ready)
just monitor                   # the board's log
just logs nabu                 # the server's log
just test                      # host tests for src/lib.rs
just server-test               # server tests (in the bot image)
just train-image               # Docker image with the reference tools (TensorFlow etc.)
just golden                    # regenerate frontend tables, test vectors, model exports
```

`NABU_SECRETS=<sops file with wifi_ssid, wifi_password>` can stand in for the two Wi-Fi
variables. Settings are compiled in: a new server address means reflashing (or pushing via `just ota`
while the old server is still up). Flash once over USB with `just flash` to install the dual-OTA
partition table (`partitions.csv`); subsequent firmware updates can be pushed over Wi-Fi with
`just ota`, which writes `server/ota/firmware.bin` (mounted read-only into `nabu`). While an OTA
update is writing, both the Processing (blue) and Playing (green) LEDs light together.

## Server

| container | what | notes |
|---|---|---|
| `nabu` | Pipecat bot behind FastAPI, `:8080` | `server/bot.py`, `server/nabu.toml` |
| `speech` | [speaches](https://github.com/speaches-ai/speaches): faster-whisper-small + Kokoro, CPU | fallback, unused by default; patched to clamp Kokoro's output |
| `search` | [SearXNG](https://github.com/searxng/searxng) | the model's `web_search` |
| `egress` | [smokescreen](https://github.com/stripe/smokescreen) | `read_page` fetches go through it; refuses LAN/private addresses |

The built-in tools are `web_search`, `read_page` (only opens URLs its own searches returned),
`get_weather` (Open-Meteo weather, UV index, air quality, sunrise/sunset), `get_tides` (NOAA
high/low tides + Open-Meteo marine water temp & waves), `get_sports` (ESPN live scores &
schedules), `wikipedia`, `convert_currency`, `get_market_price`, `get_news` (RSS/Atom),
`define_word`, `convert_units`, `world_clock`, `date_math`, `set_timer` / `check_timers` /
`modify_timer` (persisted in SQLite; stop a ringing timer by saying **"Okay Nabu"** or pressing
`BOOT`), `manage_list` / `read_list` (SQLite to-do & named lists), `set_voice_style` (live
Breeze-TTS-2 delivery changes), and `end_conversation`. Short-term cross-session memory keeps the
last 3 minutes of turns for follow-ups or *"repeat that"*. You can toggle built-ins under
`[builtins]` in `server/nabu.toml` (and set a default home location under `[weather]` in
`nabu.local.toml`), or extend `nabu` with private personalization, drop-in Python plugins, and
external MCP servers without putting anything private in this repo — see
[docs/plugins.md](docs/plugins.md).
Containers run read-only, non-root, with no host mounts but their config, and never the Docker
socket. Searches and page fetches are the only traffic that leaves the network by default.

Tuning knobs in `server/nabu.toml`: the system prompt (answers stay under ~25 words), `volume`
(reply loudness), `idle_secs` (silence that ends a conversation), `reply_secs` (a turn with no
reply by then hands the turn back), `log_text` (transcripts and replies in the log).
`server/tune.py` checks answer length and tool use for a prompt; `server/client.py` plays the
board against the server.

## Radiance

`radiance/` runs [Radiance](https://codeberg.org/StillDeadcode/radiance) 2.4.1 on the GPU host:
one process on port 8100 serving all three GPU models (`radiance/radiance.yaml`). Card 0 holds
the chat model alone; card 1 holds speech to text and text to speech. All three stay loaded.

```sh
cp radiance/.env.example radiance/.env   # the API key (server/.env's RADIANCE_KEY) and GPU group ids
docker compose -f radiance/compose.yml up -d
```

Models live in the btrfs subvolume `/mnt/local/cluster/models/radiance`, mounted read-only:
`qwen3.8-27b-iq5r-v4.rad`, `qwen3-asr-1.7b/` (the Hugging Face checkout) and
`breeze-tts2-bf16.rad`. Notes from setting it up:

- It binds to `192.168.7.73`, not every address: Tailscale already holds 8100 on its own.
- This Qwen build takes an `i8` KV cache, not `fp8`.
- Breeze streams only when asked (`stream_format = "audio"`, sent through `extra` in
  `[tts]`): ~0.2 s to first audio, against ~3 s for the whole clip otherwise.
- Gemma 4 31B (EXL3 4.07 bpw) needs ~36.9 GB on one card and doesn't fit.

## Debugging audio

Off unless set at flash time (`just flash` with these exported):

- `NABU_TELEMETRY=<ip>:9000`: every 20 ms the board posts a row to QuestDB's HTTP `/write`
  (table `nabu`): state, reply bytes received, peak and biggest sample step of what was
  played (`out_*`) and of what the mic heard (`mic_*`), least audio queued for the amp,
  underruns, and USB voltage if a 10k/10k divider from USB to GND feeds pin 5 (`vbus_*`, mV).
- `NABU_TAP=<ip>:<port>`: the board streams the exact samples it plays to `<port>` and the mic,
  while the amp plays, to `<port>+1`. `python3 scripts/tap.py <port> <dir>` (one per port) saves
  a WAV per reply.
- `cargo build --release --features selftest` (with telemetry and tap): plays `tap/clip.raw`
  (s16le 16 kHz mono) 24 times, starting and stopping the amp as a reply does.
  `python3 scripts/score.py tap/<run>/mic` scores each round from the mic recording.

That is how the crackle was found: with 16-bit I2S slots (a 512 kHz bit clock) about one
playback start in three left the amp sounding quiet and gritty for the whole reply; 32-bit
slots (64 bit clocks per sample) played 24 of 24 rounds clean.
