# magi

ESP32-S3 Feather + INMP441 I2S mic. Bare-metal Rust (`esp-hal`, no_std).

## Wiring

| Part | Feather pin |
|---|---|
| INMP441 VDD | 12 (GPIO powers the mic) |
| INMP441 GND, L/R | GND (L/R low = left channel) |
| INMP441 SCK / WS / SD | 11 / 10 / 9 |
| LED (+) via 330 Ω | 12 |

Pin 13 (on-board red LED) is held on.

## Use

Needs the `esp` Rust toolchain (`espup install`) and `espflash`.

- `just flash` — build and flash
- `just record` — capture the board's 4 s recording to `mic.wav`

Firmware records 4 s of the left channel into RAM, then dumps it over USB as hex
lines between `START` / `END`. The first ~1 s after power-up is mic settling.
