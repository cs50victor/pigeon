#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z "${PIGEON_IMAGE:-}" ]]; then
  docker compose up -d --build --wait
else
  mkdir -p .cache
  uv run --python 3.12 - <<'PY'
import json, os, pathlib
pathlib.Path('.cache/compat-compose.json').write_text(json.dumps({'services': {'pigeon': {'image': os.environ['PIGEON_IMAGE']}}}))
PY
  if [[ "$PIGEON_IMAGE" == *@sha256:* ]]; then
    docker pull "$PIGEON_IMAGE"
  fi
  docker compose -f compose.yaml -f .cache/compat-compose.json up -d --no-build --wait
  container=$(docker compose ps -q pigeon)
  expected=$(docker image inspect "$PIGEON_IMAGE" --format '{{.Id}}')
  actual=$(docker inspect "$container" --format '{{.Image}}')
  [[ "$actual" == "$expected" ]] || { echo 'Running container does not match selected image' >&2; exit 1; }
fi
