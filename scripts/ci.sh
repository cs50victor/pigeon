#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-}" in
  tools)
    uv run --python 3.12 tests/check_tools.py
    uv run --python 3.12 tests/test_releases.py
    uv run --python 3.12 scripts/releases.py validate
    ;;
  static)
    cargo fmt --all -- --check
    cargo sqlx migrate run
    SQLX_OFFLINE=false cargo check --all-targets --locked
    SQLX_OFFLINE=false cargo sqlx prepare --check -- --all-targets
    SQLX_OFFLINE=true cargo clippy --all-targets --all-features --locked -- -D warnings
    cargo build --locked
    uv run --python 3.12 scripts/openapi_check.py
    ;;
  runtime)
    SQLX_OFFLINE=true cargo check --all-targets --locked
    SQLX_OFFLINE=true cargo build --locked
    uv run --python 3.12 tests/runtime.py
    uv run --locked --python 3.12 tests/openapi_runtime.py
    ;;
  sql-negative)
    uv run --python 3.12 scripts/sql_negative.py
    ;;
  *) echo 'Usage: scripts/ci.sh {tools|static|runtime|sql-negative}' >&2; exit 2 ;;
esac
