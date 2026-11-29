#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cargo build --manifest-path "$ROOT_DIR/native/Cargo.toml" --release
echo "Rust helpers built. The cursor trajectory index is used automatically when available."
echo "Run python benchmarks/benchmark_path_render.py to compare the non-integrated path prototype."
