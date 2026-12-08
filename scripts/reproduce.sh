#!/usr/bin/env bash
# Regenerate every reported number from the included result files and replay Tier-1 cells from the recorded
# LLM cache (strict replay: no model server, no GPU, no API key).
#
#   bash scripts/reproduce.sh           # stage A (analysis) + stage B (one Tier-1 cell)
#   bash scripts/reproduce.sh --all     # stage A + strict replay of all 33 Tier-1 repair cells (about 1.5 minutes;
#                                     # exits 1 because 3 cells are not replayable, see docs/REPRODUCING.md)
set -euo pipefail

cd "$(dirname "$0")/.."
PY=python3
[ -x .venv/bin/python ] && PY=.venv/bin/python

"$PY" -m retract.pg start
if [ "${1:-}" = "--all" ]; then
  exec "$PY" -m retract.repro --cells all
fi
exec "$PY" -m retract.repro --quick
