# odysseus, project 1: push-to-talk device and the turn API

## Intent

odysseus is a home voice assistant that keeps everything on the home network. The motives are
**privacy** (no cloud listener, nothing leaves the LAN) and **learning** (build every piece,
including a self-trained wake word, later).

The whole system is three projects, built in this order:

1. **This one:** device firmware plus a clean server API and a stub server. A button stands in
   for the wake word.
2. Wake word: training pipeline + on-device model, replacing the button.
3. A real server (speech-to-text → model → text-to-speech) behind the same API.

Project 1 proves the loop end to end: press, speak, hear a reply.

## Goals

- Hold the Feather's BOOT button (GPIO 0) → the device streams mic audio to the server while it
  is held → on release the server's reply streams back and plays on the speaker.
- A server API that is the only contract between device and server: speech in, audio out.
  Anything implementing it can be the server; it can be exercised with `curl`, no device needed.
- Status LEDs, one per state, so it is always visible when audio is leaving the device.
- A stub server that implements the API, so the loop works before any model exists.

## Non-goals (this project)

- Wake word, end-of-speech detection (the button replaces both).
- Speech-to-text, a model, text-to-speech (the stub stands in).
- Interrupting a reply (barge-in) or streaming the reply while still speaking: that is what a
  later move to WebSocket would buy. The API is turn-based.
- TLS and authentication: the device and server are both on the home LAN.
- Several devices talking to one server at once.
- OTA updates, battery operation.

## Anti-goals (failure even if it works)

- Audio leaving the device without the button held and the recording LED on.
- Audio going anywhere but the configured LAN server.
- Recordings kept by default. The stub may save a turn to disk only when explicitly started
  with a flag for debugging.

## Hardware

Adafruit ESP32-S3 Feather 5477 (4 MB flash, 2 MB PSRAM expected — confirm at startup; the
design does not depend on PSRAM), on USB power.

| Part | Connection |
|---|---|
| INMP441 VDD | **3V** (moved back from GPIO 12: the mic stays powered) |
| INMP441 GND, L/R | GND (left channel) |
| INMP441 SCK / WS / SD | GPIO 11 / 10 / 9 — I2S0, RX |
| MAX98357A (Adafruit 3006) VIN | **USB** pin (5 V, for full 3 W), 100 µF electrolytic across VIN–GND |
| MAX98357A GND | GND |
| MAX98357A BCLK / LRC / DIN | A0 (GPIO 18) / A1 (GPIO 17) / A2 (GPIO 16) — I2S1, TX |
| MAX98357A GAIN, SD | unconnected (9 dB gain; SD's board pull-up plays (L+R)/2) |
| Speaker (Adafruit 3351, 4 Ω 3 W) | amp output terminals (JST-PH plug cut or adapted) |
| BOOT button | GPIO 0, active low, on-board |

Status LEDs, each through its own 330 Ω resistor to GND:

| LED | Pin | On when |
|---|---|---|
| Ready | 13 (on-board red) | Wi-Fi up, idle, waiting for the button |
| Recording | 12 | Button held, audio streaming to the server |
| Processing | A3 (GPIO 15) | Button released, waiting for the first reply bytes |
| Playing | A4 (GPIO 14) | Reply audio playing |
| Error | A5 (GPIO 8) | Last turn failed, or Wi-Fi down; clears on the next good turn |

Pin choices are the designer's call; they avoid the strapping pins and the flash/PSRAM pins.

## Turn API

One HTTP/1.1 request per turn. Documented in `docs/api.md`, which is the contract.

```
POST /turn HTTP/1.1
Host: <server>
Content-Type: application/octet-stream
Transfer-Encoding: chunked

<raw audio, chunked, until the button is released>
```

```
HTTP/1.1 200 OK
Content-Type: application/octet-stream
Transfer-Encoding: chunked   (or Content-Length)

<raw reply audio>
```

- Audio both ways: **16 kHz, signed 16-bit little-endian, mono, no header**. The format is
  fixed; no negotiation.
- The request body is chunked because its length is unknown while recording.
- The server answers only after the request body ends (turn-based). It may stream the reply.
- Any non-200 status, a refused connection, or a timeout is a failed turn → Error LED.
- An empty 200 body is a valid turn with nothing to say.

## Device behaviour

States: `Connecting → Ready → Recording → Processing → Playing → Ready`. A failed turn goes
back to `Ready` (or `Connecting` if Wi-Fi dropped).

Error is **not a state but a sticky flag** next to it (designer's call): set by a failed turn or
by Wi-Fi being down (including at first boot), cleared by the next good turn or by Wi-Fi coming
up. LEDs are derived from (state, error flag), so Error can be lit together with Ready.

- **Mic** runs continuously from boot (I2S0, 16 kHz, 32-bit Philips slots, left channel,
  sample = top 16 bits of the 24-bit word — what the recorder firmware already does and was
  verified by ear). Frames are popped whole (8 bytes) to keep alignment. In `Ready` the
  samples are read and discarded; nothing is kept.
- **Button press** (debounced): open the TCP connection, send headers, stream audio chunks.
- **Release**: send the final zero-length chunk. **Max turn length 30 s**: at the cap the device
  ends the request as if released.
- **Reply**: parse status line and headers (chunked or Content-Length), feed the body to the
  amp through I2S1 TX DMA, as mono duplicated into both slots. A small jitter buffer (start
  playing after ~100 ms of audio is queued) absorbs Wi-Fi stalls.
- **Button pressed during Processing/Playing**: ignored in this project.
- **Speaker silent when idle**: the amp's I2S stream is stopped or fed zeros outside `Playing`
  (MAX98357A auto-mutes without BCLK).

## Firmware stack

- Rust, `no_std`, the `esp` toolchain, `esp-hal` 1.2 — same as `thermo-feathers`.
- Async on Embassy via `esp-rtos`, Wi-Fi via `esp-radio`, TCP via `embassy-net`: **port the
  Wi-Fi station + DHCP bring-up from `thermo-feathers/src/bin/gateway.rs`** (same chip, same
  crate versions) — only that part; its ESP-NOW, OTA, custom bootloader and PSRAM ring stay
  behind.
- HTTP: hand-written HTTP/1.1 over `embassy-net` TCP (request line, headers, chunked encoder,
  response status/header parser, chunked decoder). No HTTP crate.
- Build-time settings from the environment, like thermo-feathers: `WIFI_SSID`, `WIFI_PASSWORD`,
  `ODYSSEUS_SERVER` (`ip:port`). A `scripts/env.sh` may load them from a sops file like
  thermo-feathers' does.
- Logic that does not touch hardware (chunked encode/decode, response parsing, state machine)
  lives in `src/lib.rs` and runs as host tests (`just test`), the thermo-feathers pattern.
- The existing recorder firmware is replaced; `scripts/hex2wav.py` and `just record` can go once
  the stub server can save turns.

## Stub server

- `server/stub.py`, Python 3 stdlib only. Implements `POST /turn`.
- Default behaviour: **echo** — reply with the received audio, so pressing, saying something
  and releasing plays your own voice back. Proves mic, upload, reply and speaker together.
- `--save DIR` writes each turn's request audio as a WAV (off by default: anti-goal).
- `--reply FILE.wav` replies with a fixed 16 kHz mono WAV's samples instead of echoing.
- Listens on `0.0.0.0:8080` by default (`--port`).
- `just serve` runs it.

## Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | HTTP POST per turn, audio streamed in the body, reply streamed back | Simplest clean boundary, testable with curl; server can't reply until the speaker is done, no barge-in | **Chosen** |
| B | WebSocket per turn, audio frames both ways | Barge-in, server can start STT while you talk; more code both ends, harder to poke at | Later, if barge-in or live transcription is wanted |
| C | Raw TCP, own framing | Least firmware; invents a protocol, loses the clean boundary | Rejected |

Moving A → B later changes the transport only; the audio format and device states stay.

## Left to the builder

- Buffer and chunk sizes (DMA buffers, HTTP chunk size, jitter buffer), within ~300 KB SRAM.
- Task split across Embassy tasks and how audio crosses between them.
- Debounce timing, LED blink patterns (e.g. Error blinking vs steady).
- Connect/read timeouts (suggested: connect 3 s, first reply byte 30 s, stalled reply 5 s).
- Whether PSRAM is enabled (only for headroom; not required).
