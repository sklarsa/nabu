# Session API

The only contract between an nabu device and its server. Anything that implements it can
be the server. It runs on the home LAN: no TLS, no auth.

## Session

One WebSocket per conversation, opened when the device hears the wake word (or BOOT is pressed):

```
GET /session HTTP/1.1
Host: <server>
Upgrade: websocket
Connection: Upgrade
Sec-WebSocket-Version: 13
Sec-WebSocket-Key: <any>
```

The server answers `101` and then runs the conversation: it decides when the user has finished
speaking, answers, takes follow-ups, and closes the socket when the conversation is over.

## Messages

| direction | frame | content |
|---|---|---|
| device → server | binary | mic audio, only while it is the user's turn |
| server → device | binary | reply audio |
| server → device | text | `{"type":"listening"}`: the user's turn (also sent right after the socket opens) |
| server → device | text | `{"type":"thinking"}`: the turn is over, the server is working on it |
| server → device | text | `{"type":"speaking"}`: reply audio follows |

- The device sends mic audio from `listening` until `thinking`, `speaking` or the first reply
  audio, whichever comes first. It starts again only once the reply has finished playing and
  `listening` has arrived. So the server never hears its own reply.
- `thinking` may be followed straight by `listening` (nothing to say).
- The server sends reply audio at real-time pace, so `listening` arrives about when playback ends.
- The device sends nothing else as text.

## Ending

- The server closes after ~6 s with no speech when it's the user's turn (including right after
  opening), after 5 minutes in any case, and when a newer session opens (one at a time).
- The device closes on BOOT, and gives up (error LED) if it gets nothing from the server for
  10 s. It pings every 5 s.

## Audio

Both directions: **16 kHz, signed 16-bit little-endian, mono, no header.** Fixed; no negotiation.

## Proactive Alerts (Timers & Announcements)

- `GET /device` (WebSocket): lightweight persistent control connection held by the board whenever
  Wi-Fi is up (pings every 20 s). The server sends `{"type":"alert"}` whenever a timer expires or
  an announcement is queued.
- `GET /alert` (WebSocket): opened by the board when `Ready` after receiving `{"type":"alert"}`.
  The server streams 16 kHz s16le mono PCM (chime + spoken message). For repeating timer rings,
  the server sends `{"type":"pause"}` after each ring and waits ~2.5 s before repeating, letting
  the speaker drain silent. Saying **"Okay Nabu"** (the wake-word detector stays active in
  `Alerting`) or pressing `BOOT` immediately stops playback and closes `/alert` to dismiss the
  alert.
- `POST /announce` (HTTP JSON `{"text":"...","mode":"once"|"ring"}`): queues a spoken alert for
  connected devices.

## OTA Firmware Updates

While idle (`Ready`), the device polls `GET /ota/manifest` on startup and every 30 s:

- `GET /ota/manifest` — returns `200` with `{"sha256":"<64-hex>","size":<bytes>}` (the ESP-IDF
  app image's appended validation SHA-256 and byte length), or `404` when no firmware is staged.
- `GET /ota/firmware.bin` — serves the raw ESP-IDF app image (`espflash save-image`) with
  `Content-Length`.

If `sha256` differs from the booted partition's validation digest, the board enters `Updating`
(Processing + Playing LEDs on, wake word paused), streams the image into the inactive OTA slot
(`ota_0` / `ota_1`), verifies the written partition's SHA-256 directly from flash, flips the active
slot in `otadata`, and reboots.

## Try it

`server/client.py` plays the device against a running server:

```sh
docker compose -f server/compose.yml run --rm nabu python client.py "who won the 1986 world cup" "who was their captain"
```
