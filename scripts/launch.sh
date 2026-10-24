#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")/.."
if [ -x .venv/bin/python ]; then
    exec .venv/bin/python -m digibytes "$@"
fi
exec python3 -m digibytes "$@"
