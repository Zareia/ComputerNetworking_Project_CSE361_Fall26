#!/usr/bin/env bash
# Baseline (LAN): 1 server + 4 workers, no netem, 1000 tasks, 5 runs.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/run_experiment.py baseline "$@"
