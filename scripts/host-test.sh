#!/bin/sh
# Host tests for src/lib.rs with plain rustc (+stable: rust-toolchain.toml pins the Xtensa one).
set -e
cd "$(dirname "$0")/.."
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
# the trained model is git-ignored: test against it only when it is here
cfg=""
[ -f models/odysseus/odysseus.rs ] && cfg="--cfg have_odysseus"
rustc +stable --edition 2024 --check-cfg 'cfg(have_odysseus, test)' $cfg --test src/lib.rs -o "$t/odysseus-tests"
"$t/odysseus-tests" "$@"
