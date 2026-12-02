# odysseus

A home voice assistant that keeps everything on the home network: an ESP32-S3 Feather with an
I2S mic and speaker, talking to a server you run. Bare-metal Rust (`esp-hal`, `no_std`, Embassy).

**Now:** say **"Okay Nabu"**, hear the chime, and talk. The board opens a conversation with
the server ([docs/api.md](docs/api.md)): it streams the mic while it's your turn, the server
works out when you've finished, answers in a sentence or two, and you can ask a follow-up
without the wake word. About 6 s of silence ends the conversation and the board goes back to
listening for the word. BOOT opens a conversation too, and pressing it during one ends it.
Nothing is sent outside a conversation (Recording LED on). Next: a self-trained "Odysseus".

The server (`server/`, all Docker) is a [Pipecat](https://github.com/pipecat-ai/pipecat) bot:
Whisper (speech to text) → an LLM that can search the web and read the pages it finds →
Kokoro (text to speech). Each model is a URL + name in `server/odysseus.toml`.

The wake word runs a microWakeWord model on a no_std Rust port of
TensorFlow Lite Micro's audio frontend and int8 kernels (`src/wake/`), checked bit for bit
against the reference implementations by `just test`. It uses about 8 % of the CPU.

## Wiring

Adafruit ESP32-S3 Feather (5477, 4 MB flash / 2 MB PSRAM), on USB power.

| Part | Feather pin |
|---|---|
| INMP441 VDD | 3V |
| INMP441 GND, L/R | GND (L/R low = left channel) |
| INMP441 SCK / WS / SD | 11 / 10 / 9 |
| MAX98357A Vin | USB (5 V), 100 µF across Vin–GND |
| MAX98357A GND | GND |
| MAX98357A BCLK / LRC / DIN | A0 / A1 / A2 |
| MAX98357A GAIN, SD | unconnected |
| Speaker (4 Ω, 3 W) | amp + / − |

Status LEDs, each through 150 Ω to GND:

| LED | Pin | On when |
|---|---|---|
| Ready | 13 (on-board red) | Wi-Fi up, listening for the wake word / BOOT |
| Recording | 12 | Conversation opening, or your turn: mic audio going to the server |
| Processing | A3 | The server is working on what you said |
| Playing | A4 | Reply playing (mic not sent) |
| Error | A5 | Last conversation failed (server unreachable or silent), or Wi-Fi down; clears on the next good connect |

## Use

Needs the `esp` Rust toolchain (`espup install`), `espflash`, `just`, Docker.

```sh
cp server/.env.example server/.env   # then fill in RADIANCE_KEY and SEARXNG_SECRET
just up                        # server stack on :8080 (first start downloads the speech models)
ODYSSEUS_SERVER=<this-host>:8080 WIFI_SSID=… WIFI_PASSWORD=… just flash
just monitor                   # the board's log
just logs odysseus             # the server's log
just test                      # host tests for src/lib.rs
just server-test               # server tests (in the bot image)
just train-image               # Docker image with the training / reference tools
just golden                    # regenerate frontend tables, test vectors, model exports
```

`ODYSSEUS_SECRETS=<sops file with wifi_ssid, wifi_password>` can stand in for the two Wi-Fi
variables. Settings are compiled in: a new server address means reflashing.

## Models

`models/okay_nabu` and `models/vad` (a speech detector, now only a test vector for the
interpreter) are microWakeWord's pretrained models
(Apache-2.0, [esphome/micro-wake-word-models](https://github.com/esphome/micro-wake-word-models);
see `models/NOTICE`), exported to Rust by `training/export_model.py`. A trained
`models/odysseus/` (git-ignored) replaces "Okay Nabu" automatically at build time. Models
trained with microWakeWord's negative datasets (CC-BY-NC-4.0) are for personal, non-commercial
use, which is why the trained one stays out of the repo.

## Server

| container | what | notes |
|---|---|---|
| `odysseus` | Pipecat bot behind FastAPI, `:8080` | `server/bot.py`, `server/odysseus.toml` |
| `speech` | [speaches](https://github.com/speaches-ai/speaches): faster-whisper-small + Kokoro, CPU | models downloaded on start |
| `search` | [SearXNG](https://github.com/searxng/searxng) | the model's `web_search` |
| `egress` | [smokescreen](https://github.com/stripe/smokescreen) | `read_page` fetches go through it; refuses LAN/private addresses |

The LLM is the separately run Radiance (Qwen3.8-27B) at `192.168.7.73:8100`, thinking on with
a 192-token budget. The model's only tools are `web_search` and `read_page`; `read_page` only
opens URLs its own searches returned. Containers run read-only, non-root, with no host mounts
but their config, and never the Docker socket. Searches and page fetches are the only traffic
that leaves the network.

Measured: reply audio starts ~1.8 s after you stop talking for a plain answer, ~3.5 s with one
search, ~5.5 s with two. `server/tune.py` checks answer length and tool use for a prompt;
`server/client.py` plays the board against the server. `log_text = true` puts transcripts and
replies in the log.

## Debugging audio

Off unless set at flash time (`just flash` with these exported):

- `ODYSSEUS_TELEMETRY=<ip>:9000`: every 20 ms the board posts a row to QuestDB's HTTP `/write`
  (table `odysseus`): state, reply bytes received, peak and biggest sample step of what was
  played (`out_*`) and of what the mic heard (`mic_*`), least audio queued for the amp, underruns,
  and USB voltage if a 10k/10k divider from USB to GND feeds pin 5 (`vbus_*`, mV).
- `ODYSSEUS_TAP=<ip>:<port>`: the board streams the exact samples it plays to `<port>` and the
  mic, while the amp plays, to `<port>+1`. `python3 scripts/tap.py <port> <dir>` (one per port)
  saves a WAV per reply.
- `cargo build --release --features selftest` (with telemetry and tap): at boot, plays
  `tap/clip.raw` (s16le 16 kHz mono) 24 times, starting and stopping the amp as a reply does.
  `python3 scripts/score.py tap/<run>/mic` scores each round from the mic recording.

That is how the crackle was found: with 16-bit I2S slots (a 512 kHz bit clock) about one
playback start in three left the amp sounding quiet and gritty for the whole reply; 32-bit slots
(64 bit clocks per sample) played 24 of 24 rounds clean.

Design: [server](docs/superpowers/specs/2026-12-01-server-design.md),
[push-to-talk](docs/superpowers/specs/2026-12-01-push-to-talk-design.md),
[wake word](docs/superpowers/specs/2026-12-01-wake-word-design.md).
