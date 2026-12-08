#!/usr/bin/env bash
# Start the interactive RETRACT demonstration. Cached mode needs only Python and PostgreSQL.
#
#   bash scripts/run_demo.sh                    # http://127.0.0.1:8765
#   bash scripts/run_demo.sh --port 9000
#   bash scripts/run_demo.sh --host 0.0.0.0     # reachable from other machines: only on a trusted network
set -euo pipefail

cd "$(dirname "$0")/.."
PY=python3
[ -x .venv/bin/python ] && PY=.venv/bin/python

"$PY" -m retract.pg start
exec "$PY" -m retract demo "$@"
