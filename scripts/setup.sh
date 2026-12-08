#!/usr/bin/env bash
# One-time setup: Python virtual environment, dependencies, local PostgreSQL cluster, self-check.
#
#   bash scripts/setup.sh
#
# Environment:
#   PYTHON           Python interpreter to use (default: python3; needs Python >= 3.10)
#   RETRACT_PG_DSN   connection string of an existing PostgreSQL server; if set, no local cluster is created
#   RETRACT_PG_PORT  port of the local cluster (default 55432)
set -euo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"

if [ ! -x .venv/bin/python ]; then
  echo "[setup] creating the virtual environment .venv"
  "$PYTHON" -m venv .venv
fi
echo "[setup] installing the Python dependencies"
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements-dev.txt

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[setup] created .env from .env.example (edit it to change settings)"
fi

echo "[setup] PostgreSQL"
.venv/bin/python -m retract.pg start

echo "[setup] self-check"
.venv/bin/python -m retract doctor

cat <<'MSG'

Setup finished. Next steps:
  bash scripts/run_demo.sh            # cached demo at http://127.0.0.1:8765 (no GPU, no API key)
  .venv/bin/python -m pytest          # automated tests
  bash scripts/reproduce.sh           # regenerate the reported numbers and replay one Tier-1 cell
MSG
