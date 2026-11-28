#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${PIGEON_URL:?Set the URL of a running disposable Pigeon server}"
: "${PIGEON_ADMIN_TOKEN:?Set its admin token}"
version="${1:-0.171.0}"
upstream_args=(--version "$version")
if [[ -n "${CODEX_REVISION:-}" ]]; then
  upstream_args+=(--revision "$CODEX_REVISION")
fi
source_dir=$(uv run --python 3.12 scripts/upstream.py prepare "${upstream_args[@]}")
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/.cache/codex-target}"
export CARGO_NET_GIT_FETCH_WITH_CLI=true
cd "$source_dir"
cargo check --locked -p codex-agent-message-board-client --test pigeon
cargo test --locked -p codex-agent-message-board-client --test pigeon "${PIGEON_TEST_FILTER:-}" -- --test-threads=1
