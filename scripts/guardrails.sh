#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
exec "${PERF_PYTHON:-python3}" "$root/orchestrator/guardrails.py" "$@"
