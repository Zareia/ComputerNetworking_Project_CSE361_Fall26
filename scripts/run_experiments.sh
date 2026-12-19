#!/usr/bin/env bash
# Runs every scenario 5 times each (pcap for the first 2 runs of each).
# Must run as root because severe_loss and delayed_ack use tc netem:
#   sudo ./scripts/run_experiments.sh            (IFACE=lo by default)
set -euo pipefail
cd "$(dirname "$0")/.."

IFACE="${IFACE:-lo}"
RUNS="${RUNS:-5}"

for scenario in baseline worker_crash severe_loss delayed_ack app_loss; do
  python3 scripts/run_experiment.py "$scenario" --runs "$RUNS" --iface "$IFACE"
done
