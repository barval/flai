#!/usr/bin/env bash
# Start the ACE-Step REST API through FLAI's lifecycle contract.
#
# `flai_contract` imports the upstream FastAPI app and adds `/v1/unload` and
# `/v1/vram_info`, so the resource manager can ask the sidecar how much VRAM it
# holds and have it given back without restarting the container. Models live in
# the /models volume and download on first start (~11 GB); the API serves on :8001.
#
# Workers MUST stay at 1: the job store and the queue are in memory, exactly as
# upstream's own launcher notes.
set -euo pipefail

mkdir -p "${ACESTEP_CHECKPOINTS_DIR}" "${HF_HOME}"

export ACESTEP_API_HOST="${ACESTEP_API_HOST:-0.0.0.0}"

exec /app/.venv/bin/python -m uvicorn flai_contract:app \
    --host "${ACESTEP_API_HOST}" \
    --port "${PORT:-8001}" \
    --workers 1
