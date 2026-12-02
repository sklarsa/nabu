#!/bin/sh
# Host tests for src/lib.rs with plain rustc (+stable: rust-toolchain.toml pins the Xtensa one).
set -e
cd "$(dirname "$0")/.."
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
rustc +stable --edition 2024 --check-cfg 'cfg(test)' --test src/lib.rs -o "$t/nabu-tests"
"$t/nabu-tests" "$@"
