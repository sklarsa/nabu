# odysseus

A home voice assistant that keeps everything on the home network: an ESP32-S3 Feather with an
I2S mic and speaker, talking to a server you run. Bare-metal Rust (`esp-hal`, `no_std`, Embassy).

**Now:** say **"Okay Nabu"**, wait for the chime, say your request. The board detects the
word and the end of your request on the device; only the request (never the word, never
anything before it) streams to the server's `POST /turn` ([docs/api.md](docs/api.md)), and the
reply plays on the speaker. Say nothing after the chime and nothing is sent: it goes back to
listening after 5 s. Push-to-talk still works: hold BOOT, speak, let go. The stub server
echoes your voice. Next: a self-trained "Odysseus" wake word, then a real server (speech-to-text
→ model → text-to-speech) behind the same API.

The wake word and speech detection run microWakeWord models on a no_std Rust port of
TensorFlow Lite Micro's audio frontend and int8 kernels (`src/wake/`), checked bit for bit
against the reference implementations by `just test`. They use about 8 % of the CPU.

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

Status LEDs, each through 330 Ω to GND:

| LED | Pin | On when |
|---|---|---|
| Ready | 13 (on-board red) | Wi-Fi up, listening for the wake word / BOOT |
| Recording | 12 | Heard the word (audio may be sent soon), or audio going to the server |
| Processing | A3 | Waiting for the reply |
| Playing | A4 | Reply playing |
| Error | A5 | Last turn failed, or Wi-Fi down; clears on the next good turn |

## Use

Needs the `esp` Rust toolchain (`espup install`), `espflash`, `just`, Python 3.

```sh
just serve                     # stub server on :8080 (--save DIR keeps WAVs, --reply FILE.wav)
ODYSSEUS_SERVER=<this-host>:8080 WIFI_SSID=… WIFI_PASSWORD=… just flash
just monitor                   # the board's log
just test                      # host tests for src/lib.rs
just test-server               # stub server tests
just train-image               # Docker image with the training / reference tools
just golden                    # regenerate frontend tables, test vectors, model exports
```

`ODYSSEUS_SECRETS=<sops file with wifi_ssid, wifi_password>` can stand in for the two Wi-Fi
variables. Settings are compiled in: a new server address means reflashing.

## Models

`models/vad` (speech detector) and `models/okay_nabu` are microWakeWord's pretrained models
(Apache-2.0, [esphome/micro-wake-word-models](https://github.com/esphome/micro-wake-word-models);
see `models/NOTICE`), exported to Rust by `training/export_model.py`. A trained
`models/odysseus/` (git-ignored) replaces "Okay Nabu" automatically at build time. Models
trained with microWakeWord's negative datasets (CC-BY-NC-4.0) are for personal, non-commercial
use, which is why the trained one stays out of the repo.

Design: [push-to-talk](docs/superpowers/specs/2026-12-01-push-to-talk-design.md),
[wake word](docs/superpowers/specs/2026-12-01-wake-word-design.md).
