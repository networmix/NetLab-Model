#!/usr/bin/env bash
# The heavy slot is shared with other runs on the host.
set -euo pipefail
if [[ "$#" -lt 2 ]]; then
    echo "usage: $0 HEAVY_SCRIPT COMMAND [ARGS...]" >&2
    exit 2
fi
heavy="$1"
shift
root="$(cd "$(dirname "$0")/.." && pwd)"
exec bash "$heavy" "$root/.venv/bin/python" -B "$root/workloads/measure.py" "$@"
