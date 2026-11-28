#!/usr/bin/env bash
# Entry point for the Sprite service. Loads .env, then serves on :8080.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .env ]; then
  set -a; . ./.env; set +a
fi
exec .venv/bin/python -m uvicorn nickelgrin.web:app --host 0.0.0.0 --port 8080
