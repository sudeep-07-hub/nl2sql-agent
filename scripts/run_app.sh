#!/usr/bin/env bash
# One command to launch NL2SQL — Local AI Database Analyst (Release 1).
#
#   ./scripts/run_app.sh            # builds the frontend if needed, serves app + API on 127.0.0.1:8765
#   NL2SQL_PORT=9000 ./scripts/run_app.sh
#
# Requirements: Python 3 with requirements-app.txt, Node/npm (only for the first build),
# Ollama running locally with the model configured in NL2SQL_MODEL (default qwen3:4b).
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f frontend/dist/index.html ]; then
  echo "[run_app] frontend/dist missing — installing npm deps and building (first run only)…"
  (cd frontend && npm install --no-fund --no-audit && npm run build)
fi

export PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m uvicorn nl2sql.api.app:app --host 127.0.0.1 --port "${NL2SQL_PORT:-8765}" "$@"
