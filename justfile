set shell := ["bash", "-euo", "pipefail", "-c"]

default:
    @just --list

# Build and flash over USB (installs the dual-OTA partition table)
flash:
    . scripts/env.sh && cargo run --release

# Build an OTA firmware image and stage it for the server (board pulls it automatically when Ready)
ota:
    . scripts/env.sh && cargo build --release \
        && mkdir -p server/ota \
        && espflash save-image --chip esp32s3 --flash-size 4mb --partition-table partitions.csv \
            target/xtensa-esp32s3-none-elf/release/nabu server/ota/firmware.bin.tmp \
        && mv server/ota/firmware.bin.tmp server/ota/firmware.bin

# Server stack (docs/api.md): speaches, SearXNG, egress proxy, the bot. Needs server/.env.
# Runs inside server/ so an optional gitignored server/compose.override.yml is picked up automatically.
up:
    cd server && docker compose up -d --build

down:
    cd server && docker compose down

# Server tests, inside the bot image (explicit -f ignores local private overrides)
server-test:
    docker compose -f server/compose.yml build nabu
    docker compose -f server/compose.yml run --rm --no-deps nabu python -m unittest discover -s /app

logs *args:
    cd server && docker compose logs -f {{args}}

# Host tests for src/lib.rs
test *args:
    scripts/host-test.sh {{args}}

# Watch the board's log
monitor:
    espflash monitor --chip esp32s3 --non-interactive

# Build the training image (Docker)
train-image:
    docker build -t nabu-train training

# Run a command inside the training image, repo mounted at /repo
[positional-arguments]
train-run *args:
    docker run --rm --user $(id -u):$(id -g) -e HOME=/tmp -v "$PWD":/repo -w /repo nabu-train "$@"

# Regenerate frontend tables, reference vectors and model exports (in the training image)
golden:
    just train-run sh -c 'L=/opt/pmf/tensorflow/lite/experimental/microfrontend/lib; \
        g++ -O1 -DFIXED_POINT=16 -I/opt/pmf -I/opt/pmf/kissfft -o /tmp/frontend_dump training/frontend_dump.cc \
        $L/fft.cc $L/fft_util.cc $L/filterbank.cc $L/filterbank_util.cc $L/frontend.cc $L/frontend_util.cc \
        $L/log_lut.cc $L/log_scale.cc $L/log_scale_util.cc $L/noise_reduction.cc $L/noise_reduction_util.cc \
        $L/pcan_gain_control.cc $L/pcan_gain_control_util.cc $L/window.cc $L/window_util.cc \
        && /tmp/frontend_dump > src/wake/frontend_tables.rs && python3 training/golden.py frontend \
        && for m in vad okay_nabu; do python3 training/export_model.py models/$m/$m.tflite models/$m/$m.json models/$m $m && python3 training/golden.py model $m; done'
