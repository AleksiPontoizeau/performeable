#!/bin/sh
set -eu
umask 077
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$root/perf-evals/python-env.sh"
exec uv run --locked --project "$root/perf-evals" --group telegram python "$root/scripts/weekly.py" "$@"
