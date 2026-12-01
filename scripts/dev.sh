#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cleanup() {
  trap - INT TERM EXIT
  kill 0 2>/dev/null || true
}
trap cleanup INT TERM EXIT

(
  cd "$ROOT_DIR/backend"
  uv run uvicorn aulab.api.app:app --reload --host 0.0.0.0 --port 8000
) &

(
  cd "$ROOT_DIR/frontend"
  npm run dev -- --host 0.0.0.0
) &

wait
