#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
export VESSEL_KEEPER_BUILD="${VESSEL_KEEPER_BUILD:-linux-gtk4}"
PYTHON="${PYTHON:-python3}"

exec "$PYTHON" vessel_keeper_gtk4.py "$@"
