#!/usr/bin/env bash
# Local, user-owned PostgreSQL cluster for RETRACT (no root needed; data in .retract/pgdata).
#
#   bash scripts/pg_local.sh start | stop | status | dsn
#
# The port is RETRACT_PG_PORT (default 55432). To use an existing server instead, set RETRACT_PG_DSN.
set -euo pipefail

cd "$(dirname "$0")/.."
PY=python3
[ -x .venv/bin/python ] && PY=.venv/bin/python
exec "$PY" -m retract.pg "${1:-status}"
