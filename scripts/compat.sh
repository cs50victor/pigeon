#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${PIGEON_URL:?Set the URL of a running disposable Pigeon server}"
: "${PIGEON_ADMIN_TOKEN:?Set its admin token}"
version="${1:-0.172.0}"
args=(--version "$version")
if [[ "${CODEX_CANDIDATE:-0}" == 1 ]]; then
  args+=(--candidate)
fi
export PIGEON_CODEX_BINARY
PIGEON_CODEX_BINARY=$(uv run --python 3.12 scripts/codex_binary.py "${args[@]}")
export PIGEON_CODEX_VERSION="$version"
uv run --python 3.12 tests/compat/native.py
uv run --python 3.12 tests/compat/wire.py
