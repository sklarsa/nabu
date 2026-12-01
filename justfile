set shell := ["bash", "-euo", "pipefail", "-c"]

default:
    @just --list

# Build and flash over USB
flash:
    . scripts/env.sh && cargo run --release

# Reset the board, capture its first 4 s recording, write <out> (16 kHz mono)
record out="mic.wav" port="/dev/ttyACM0":
    espflash reset --chip esp32s3 --port {{port}} >/dev/null
    stty -F {{port}} raw -echo -hupcl
    timeout 10 cat {{port}} > /tmp/magi-mic.txt || true
    python3 scripts/hex2wav.py /tmp/magi-mic.txt {{out}}

# Stub server: echoes each turn (--save DIR keeps WAVs, --reply FILE.wav plays a fixed reply)
serve *args:
    python3 server/stub.py {{args}}

# Stub server tests
test-server:
    cd server && python3 -m unittest test_stub

# Host tests for src/lib.rs
test *args:
    scripts/host-test.sh {{args}}

# Watch the board's log
monitor:
    espflash monitor --chip esp32s3 --non-interactive
