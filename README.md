# odysseus

A home voice assistant that keeps everything on the home network: an ESP32-S3 Feather with an
I2S mic and speaker, talking to a server you run. Bare-metal Rust (`esp-hal`, `no_std`, Embassy).

**Now:** push-to-talk. Hold BOOT, speak, let go: the audio streams to the server's
`POST /turn` ([docs/api.md](docs/api.md)) and the reply plays on the speaker. The stub server
echoes your voice. Next: a self-trained wake word, then a real server (speech-to-text → model →
text-to-speech) behind the same API.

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
| Ready | 13 (on-board red) | Wi-Fi up, waiting for the button |
| Recording | 12 | BOOT held, audio going to the server |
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
```

`ODYSSEUS_SECRETS=<sops file with wifi_ssid, wifi_password>` can stand in for the two Wi-Fi
variables. Settings are compiled in: a new server address means reflashing.

Design: [docs/superpowers/specs/2026-12-01-push-to-talk-design.md](docs/superpowers/specs/2026-12-01-push-to-talk-design.md).
