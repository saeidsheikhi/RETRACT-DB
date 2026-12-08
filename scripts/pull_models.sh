#!/usr/bin/env bash
# Pull the Ollama models used by RETRACT's live mode and by new experiment runs.
# Not needed for the cached demo, the tests or the strict-replay reproduction.
#
#   bash scripts/pull_models.sh            # primary agent model + judge model (about 9 GB)
#   bash scripts/pull_models.sh --tier2    # also the second-family model of Tier 2a (about 15 GB more)
#
# Requires the `ollama` command (https://ollama.com/download) and a running Ollama server.
# The model names can be overridden with PRIMARY_AGENT_MODEL, JUDGE_MODEL and SECOND_FAMILY_MODEL.
set -euo pipefail

PRIMARY="${PRIMARY_AGENT_MODEL:-qwen2.5:7b}"
JUDGE="${JUDGE_MODEL:-mistral:latest}"
SECOND="${SECOND_FAMILY_MODEL:-mistral-small3.1:latest}"

if ! command -v ollama >/dev/null 2>&1; then
  echo "The 'ollama' command was not found. Install Ollama from https://ollama.com/download first." >&2
  exit 1
fi

echo "Pulling the primary agent model: ${PRIMARY}"
ollama pull "${PRIMARY}"
echo "Pulling the judge model (baseline B6): ${JUDGE}"
ollama pull "${JUDGE}"
if [ "${1:-}" = "--tier2" ]; then
  echo "Pulling the second-family model (Tier 2a): ${SECOND}"
  ollama pull "${SECOND}"
fi

echo
echo "Installed models:"
ollama list
echo
echo "The reported results used these builds (see docs/ENVIRONMENT.md):"
echo "  qwen2.5:7b      digest 845dbda0ea48  (Q4_K_M)"
echo "  mistral:latest  digest f974a74358d6  (Q4_0)"
echo "A tag pulled later may point to a different build; live outputs can then differ from the recorded cache."
