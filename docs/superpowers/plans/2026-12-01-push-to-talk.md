# Push-to-talk Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hold BOOT, speak, release, hear the server's reply: ESP32-S3 firmware, the `POST /turn` API, and an echo stub server.

**Architecture:** Hardware-free logic (HTTP codec, state machine, sample conversion) lives in `src/lib.rs` modules and is tested on the host with plain `rustc +stable --test`. The firmware (`src/main.rs`) is one Embassy app: a Wi-Fi task, a net task, an LED task, and one `turn` task that owns the mic, the amp, the button and the TCP socket and runs a turn start to finish. The stub server is a stdlib Python script.

**Tech Stack:** Rust `no_std`, `esp` toolchain, `esp-hal` 1.2 (`unstable`), `esp-rtos` + `embassy-*`, `esp-radio` (Wi-Fi), `embassy-net` TCP; Python 3 stdlib.

**Spec:** `docs/superpowers/specs/2026-12-01-push-to-talk-design.md`

## Global Constraints

- Audio both directions: 16 kHz, signed 16-bit little-endian, mono, no header. No negotiation.
- API: `POST /turn`, request `Transfer-Encoding: chunked`, `Content-Type: application/octet-stream`; reply `200` with chunked or `Content-Length` body; non-200 / refused / timeout = failed turn; empty 200 body = valid turn.
- Max turn 30 s (480 000 samples), then end the request as if released.
- Timeouts: connect 3 s, first reply byte 30 s, reply stalled 5 s.
- Pins — mic I2S0 RX: BCLK 11, WS 10, DIN 9. Amp I2S1 TX: BCLK 18, WS 17, DOUT 16. Button GPIO 0 (active low, pull-up). LEDs: Ready 13, Recording 12, Processing 15, Playing 14, Error 8.
- Mic sample = top 16 bits of the left 32-bit slot word (`(u32 >> 16) as i16`); pop whole 8-byte frames only.
- Build-time env: `WIFI_SSID`, `WIFI_PASSWORD`, `ODYSSEUS_SERVER` (`ip:port`).
- Crate versions as `thermo-feathers/Cargo.toml` (esp-hal ~1.2.2, esp-rtos 0.4.0, esp-radio 1.0.0-beta.1, embassy-net 0.9.1, embassy-executor 0.10.0, embassy-time 0.5.0, static_cell 2.1.1). No HTTP crate.
- Nothing is persisted on the device. The stub saves audio only with `--save`.

## Review Focus

1. Server down or `ODYSSEUS_SERVER` unreachable when the button is pressed → Error LED, back to Ready within ~3 s, next press works (Task 3 test `connect_fail_sets_error`; Task 6 manual check).
2. A tap shorter than one audio chunk → a valid turn with an empty or tiny body; server must not 500 (Task 1 test `test_empty_body`).
3. Reply with an odd byte count or a chunk boundary splitting a sample → no panic; the dangling byte is carried to the next chunk or dropped at the end (Task 2 test `odd_bytes_across_chunks`).
4. Wi-Fi drops mid-turn → turn fails, Error on, Connecting until DHCP is back, not a hang (Task 3 test `wifi_down_mid_turn`).
5. Long reply (30 s echo) → plays to the end without the amp starving or the TCP window stalling (Task 6 manual check).

---

### Task 1: API doc and stub server

**Files:**
- Create: `docs/api.md`, `server/stub.py`, `server/test_stub.py`
- Modify: `justfile` (add `serve`, `test-server`)

**Interfaces:**
- Produces: `POST /turn` on `0.0.0.0:8080`; CLI `python3 server/stub.py [--port N] [--save DIR] [--reply FILE.wav]`.

- [ ] **Step 1: Write `docs/api.md`** — the Turn API section of the spec as the contract, plus the curl example: `curl -H 'Transfer-Encoding: chunked' --data-binary @in.raw http://HOST:8080/turn > out.raw`.

- [ ] **Step 2: Write failing tests** in `server/test_stub.py` (unittest; start the server on port 0 in a thread via a `make_server(port, save_dir, reply) -> ThreadingHTTPServer` function):

```python
def test_echo_chunked(self):      # body sent with Transfer-Encoding: chunked, 3 chunks
    self.assertEqual(post(chunks=[b"\x01\x00", b"\x02\x00\x03", b"\x00"]), (200, b"\x01\x00\x02\x00\x03\x00"))
def test_echo_content_length(self):
    self.assertEqual(post(body=b"\x05\x00"), (200, b"\x05\x00"))
def test_empty_body(self):
    self.assertEqual(post(chunks=[]), (200, b""))
def test_wrong_path_404(self):
    self.assertEqual(post(path="/nope", body=b""), (404, ANY))
def test_reply_file(self):        # --reply: a 16 kHz mono 16-bit WAV's frames, regardless of request
    self.assertEqual(post(body=b"\x00\x00", reply=wav_of(b"\x07\x00\x08\x00")), (200, b"\x07\x00\x08\x00"))
def test_save_writes_wav(self):   # --save DIR: one .wav per turn, 16 kHz mono 16-bit, frames == request body
def test_no_save_by_default(self): # no files written anywhere under a temp cwd
def test_reply_wav_wrong_format_rejected(self): # make_server raises ValueError for 44.1 kHz or stereo
```

- [ ] **Step 3: Run** `python3 -m unittest server/test_stub.py` — Expected: FAIL (no module).

- [ ] **Step 4: Implement `server/stub.py`** — `http.server.ThreadingHTTPServer`; `do_POST` reads chunked bodies by hand (`rfile.readline()` hex size, read, CRLF, until 0) or `Content-Length`; reply with `Content-Length`. `--save` names files `turn-YYYYmmdd-HHMMSS-<n>.wav` using `wave`. Log one line per turn: bytes in, seconds, bytes out.

- [ ] **Step 5: Run** tests — Expected: PASS. Add `serve *args: python3 server/stub.py {{args}}` and `test-server: python3 -m unittest server/test_stub.py` to `justfile`.

- [ ] **Step 6: Commit** `stub server and turn API doc`.

### Task 2: HTTP client codec (host-tested)

**Files:**
- Create: `src/lib.rs`, `src/http.rs`, `scripts/host-test.sh`
- Modify: `justfile` (add `test`)

**Interfaces:**
- Produces (in `odysseus::http`):
  - `fn request_head(host_port: &str, out: &mut [u8]) -> usize` — `POST /turn HTTP/1.1\r\nHost: …\r\nContent-Type: application/octet-stream\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n`.
  - `fn chunk_header(len: usize, out: &mut [u8; 10]) -> usize` — lowercase hex + `\r\n`; caller writes data then `b"\r\n"`. `const LAST_CHUNK: &[u8] = b"0\r\n\r\n";`
  - `struct Response` (incremental parser): `fn new() -> Self`; `fn feed(&mut self, input: &[u8], out: &mut [u8]) -> Result<Fed, HttpError>` where `Fed { consumed: usize, produced: usize }`, body bytes copied into `out`; `fn status(&self) -> Option<u16>`; `fn done(&self) -> bool`.
  - `enum HttpError { BadStatusLine, HeaderTooLong, BadChunk, NotOk(u16) }`.
- `src/lib.rs`: `#![cfg_attr(not(test), no_std)] pub mod http; pub mod state; pub mod audio;` (later modules added by Tasks 3–4).

- [ ] **Step 1: Write `scripts/host-test.sh`** — `rustc +stable --edition 2024 --test src/lib.rs -o "$t/odysseus-tests" && "$t/odysseus-tests" "$@"` (temp dir, trap cleanup; `+stable` because `rust-toolchain.toml` pins `esp`). `just test` runs it.

- [ ] **Step 2: Write failing tests** in `src/http.rs` `#[cfg(test)] mod tests`:

```rust
#[test] fn head_has_chunked_and_host()   // contains "Host: 10.0.0.5:8080\r\n" and "Transfer-Encoding: chunked\r\n", ends "\r\n\r\n"
#[test] fn chunk_header_hex()            // 1024 -> b"400\r\n", 0 -> b"0\r\n", 10 -> b"a\r\n"
#[test] fn content_length_body()         // "HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nabcd" -> status 200, body "abcd", done
#[test] fn chunked_body()                // "…Transfer-Encoding: chunked\r\n\r\n2\r\nab\r\n3\r\ncde\r\n0\r\n\r\n" -> "abcde", done
#[test] fn fed_one_byte_at_a_time()      // same two responses fed 1 byte per call -> same body
#[test] fn odd_bytes_across_chunks()     // chunks "3\r\nabc\r\n1\r\nd\r\n" -> body "abcd" (codec is byte-level; sample pairing is audio.rs's job)
#[test] fn non_200_is_error()            // "HTTP/1.1 500 …" -> Err(NotOk(500))
#[test] fn empty_200()                   // "Content-Length: 0" -> done, no body
#[test] fn close_delimited_body()        // neither header: body until EOF; `fn finish_eof(&mut self) -> Result<(), HttpError>` marks done
#[test] fn header_case_insensitive()     // "content-length: 2" works
```

- [ ] **Step 3: Run** `just test` — Expected: FAIL (compile errors).
- [ ] **Step 4: Implement** — headers buffered in a fixed `[u8; 512]` (longer → `HeaderTooLong`); no allocation.
- [ ] **Step 5: Run** `just test` — Expected: PASS.
- [ ] **Step 6: Commit** `http client codec with host tests`.

### Task 3: Turn state machine and LEDs (host-tested)

**Files:**
- Create: `src/state.rs`
- Modify: `src/lib.rs`

**Interfaces:**
- Produces (in `odysseus::state`):
  - `enum State { Connecting, Ready, Recording, Processing, Playing }`
  - `enum Event { WifiUp, WifiDown, Pressed, Released, CapReached, ConnectFailed, FirstReplyByte, ReplyDone, TurnFailed }`
  - `struct Machine { pub state: State, pub error: bool }`; `fn new() -> Self` (Connecting, error = true); `fn on(&mut self, e: Event)`.
  - `struct Leds { ready, recording, processing, playing, error: bool }`; `fn leds(&self) -> Leds`.

- [ ] **Step 1: Write failing tests**:

```rust
#[test] fn boots_connecting_with_error()       // new(): Connecting, leds.error, !leds.ready
#[test] fn wifi_up_is_ready_and_clears_error()
#[test] fn happy_turn()                        // Ready -Pressed-> Recording -Released-> Processing -FirstReplyByte-> Playing -ReplyDone-> Ready, error false
#[test] fn cap_ends_like_release()             // Recording -CapReached-> Processing
#[test] fn connect_fail_sets_error()           // Recording -ConnectFailed-> Ready, error true; leds.ready && leds.error
#[test] fn next_good_turn_clears_error()
#[test] fn press_ignored_while_busy()          // Pressed in Processing/Playing: no change
#[test] fn wifi_down_mid_turn()                // Recording/Processing/Playing -WifiDown-> Connecting, error true
#[test] fn empty_reply_is_good()               // Processing -ReplyDone-> Ready, error false (no Playing)
#[test] fn one_led_per_state()                 // exactly one of ready/recording/processing/playing lit in each non-Connecting state; none in Connecting
```

- [ ] **Step 2: Run** `just test` — Expected: FAIL.
- [ ] **Step 3: Implement** — unlisted (state, event) pairs leave the machine unchanged.
- [ ] **Step 4: Run** `just test` — Expected: PASS.
- [ ] **Step 5: Commit** `turn state machine and LED mapping`.

### Task 4: Sample conversion (host-tested)

**Files:**
- Create: `src/audio.rs`
- Modify: `src/lib.rs`

**Interfaces:**
- Produces (in `odysseus::audio`):
  - `const RATE: u32 = 16_000; const MAX_TURN_SAMPLES: u32 = 30 * RATE;`
  - `fn mic_frames_to_pcm(frames: &[u8], out: &mut [u8]) -> usize` — each 8-byte frame (L word, R word, LE) → 2 bytes s16le of `(L >> 16)`; `frames.len()` must be a multiple of 8; returns bytes written.
  - `fn pcm_to_stereo(pcm: &[u8], out: &mut [u8]) -> usize` — each s16le sample → 4 bytes (same sample in L and R); ignores a trailing odd byte.
  - `struct Carry` — `fn push<'a>(&mut self, input: &'a [u8], scratch: &'a mut [u8]) -> &'a [u8]` returns whole samples, holding back a trailing odd byte for the next call.

- [ ] **Step 1: Write failing tests**: `mic_takes_top_16_of_left` (frame `[0x00,0x50,0x4f,0xf8, 1,0,0,0]` → `[0x4f,0xf8]`), `stereo_duplicates`, `stereo_ignores_odd_tail`, `carry_joins_split_sample` (`[1]` then `[0, 2, 0]` → `[]` then `[1,0,2,0]`).
- [ ] **Step 2: Run** `just test` — FAIL. **Step 3: Implement.** **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `mic/amp sample conversion`.

### Task 5: Firmware bring-up — Wi-Fi, LEDs

**Files:**
- Modify: `Cargo.toml` (deps per Global Constraints; `esp-radio` features `["esp-alloc","esp32s3","unstable","wifi"]` — no `esp-now`), `.cargo/config.toml` (keep runner, add `--monitor`), `src/main.rs` (replace recorder)
- Create: `scripts/env.sh` (sources `~/export-esp.sh`; if `ODYSSEUS_SECRETS` is set, fills `WIFI_SSID`/`WIFI_PASSWORD` via `sops -d --extract`; exports all three; errors if `ODYSSEUS_SERVER` unset), `build.rs` (`cargo:rustc-link-arg=-Tlinkall.x`, `rerun-if-env-changed` for the three vars)
- Modify: `justfile` (`flash: . scripts/env.sh && cargo run --release`)

**Interfaces:**
- Consumes: `odysseus::state::{Machine, Event, Leds}`.
- Produces: `static MACHINE: Mutex<CriticalSectionRawMutex, RefCell<Machine>>` and `fn send(e: Event)` (lock, `on`, signal LED task) in `src/main.rs` for Task 6.

- [ ] **Step 1: Port Wi-Fi** from `thermo-feathers/src/bin/gateway.rs`: `esp_alloc::heap_allocator!(size: 73744)`, `esp_rtos::start(timg0.timer0, FROM_CPU_INTR0)`, station `Config`, `WifiController::new`, `embassy_net::new(Interface::station(), dhcpv4, StackResources<3>, seed)`, the `connection` and `net_task` tasks — without ESP-NOW, PSRAM, flash, watchdog, OTA. `connection` sends `WifiDown` on disconnect/failed connect; a task awaiting `stack.wait_config_up()` sends `WifiUp` (and again after each reconnect).
- [ ] **Step 2: LED task** — owns the five `Output`s, waits on a `Signal`, applies `MACHINE.leds()`.
- [ ] **Step 3: Log PSRAM size** at boot (`esp_hal::psram` if exposed, else skip with a log line) — the spec's "confirm PSRAM".
- [ ] **Step 4: Verify** — `just test` still passes; `ODYSSEUS_SERVER=x:1 WIFI_SSID=… WIFI_PASSWORD=… just flash`. Expected: Error LED on at boot, then Ready on and Error off once DHCP gives an address (log shows IP). Power the AP off/on or use a wrong password build: Error on, Ready off.
- [ ] **Step 5: Commit** `firmware: wifi bring-up and status LEDs`.

### Task 6: Firmware turn — button, mic upload, reply playback

**Files:**
- Modify: `src/main.rs`

**Interfaces:**
- Consumes: Task 2 `request_head`, `chunk_header`, `LAST_CHUNK`, `Response`; Task 4 `mic_frames_to_pcm`, `pcm_to_stereo`, `Carry`, `MAX_TURN_SAMPLES`; Task 5 `send`.

- [ ] **Step 1: `turn` task** owning: button `Input` (GPIO 0, pull-up, debounced 20 ms), mic I2S0 RX stream (as the recorder does today), amp I2S1 TX (`Data16Channel16`, stereo, as the beep test did), a `TcpSocket` with static rx/tx buffers. Loop:
  1. Ready: pop and discard mic frames; on press `send(Pressed)`.
  2. Connect to `ODYSSEUS_SERVER` (3 s) — fail → `send(ConnectFailed)`, back to 1.
  3. Write `request_head`; while held and samples < `MAX_TURN_SAMPLES`: pop whole frames → `mic_frames_to_pcm` → one chunk per pop. Released → `send(Released)`; cap → `send(CapReached)`. Write `LAST_CHUNK`.
  4. Read with `Response::feed` (first byte 30 s, then 5 s stall timeout). First body byte → `send(FirstReplyByte)`; start the amp TX transfer once ≥100 ms (6400 stereo bytes) is queued; feed body through `Carry` + `pcm_to_stereo`. EOF → `finish_eof`.
  5. Done → let the amp buffer drain, stop the TX transfer (amp auto-mutes), `send(ReplyDone)`. Any error/timeout → `send(TurnFailed)`. Close the socket.
  Keep the mic RX stream running throughout and discard while not recording, so it never overruns.
- [ ] **Step 2: Verify happy path** — `just serve` on the LAN host; flash with `ODYSSEUS_SERVER=<host>:8080`. Hold BOOT, say "testing one two three", release. Expected: Recording LED while held, Processing briefly, Playing while your voice plays back, Ready after. Stub logs bytes ≈ 32 000 × seconds held.
- [ ] **Step 3: Verify Review Focus** — (1) stop the stub, press: Error + Ready within ~3 s, restart stub, next turn clears Error. (2) quick tap: valid turn, near-silent reply. (4) power-cycle the AP mid-turn: Error, Connecting, recovers. (5) hold 30 s: cap ends the turn at 30 s, full 30 s echo plays without gaps. Also `just serve --reply some16k.wav` plays that file.
- [ ] **Step 4: Commit** `firmware: push-to-talk turn`.

### Task 7: Cleanup and README

**Files:**
- Delete: `scripts/hex2wav.py`; justfile `record` recipe
- Modify: `README.md` (wiring table from the spec incl. amp and LEDs, `just test` / `just test-server` / `just serve` / `just flash`, env vars, link to `docs/api.md`)

- [ ] **Step 1:** Make the changes; `just test` and `just test-server` pass; `cargo build --release` passes with dummy env.
- [ ] **Step 2: Commit** `readme and cleanup for push-to-talk`.
