#!/usr/bin/env sh
# Runs AMPI from a source checkout on Linux or macOS. Creates the virtual environment on first use.
#   ./start.sh          only this computer
#   ./start.sh --lan    reachable on the home network (set an access token first!)
# For autostart and shortcuts run once:  .venv/bin/ampi install
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
    .venv/bin/python -m pip install --disable-pip-version-check --quiet -e .
fi
HOST=127.0.0.1
case "${1:-}" in --lan|--netz) HOST=0.0.0.0 ;; esac
exec .venv/bin/python -m ampi serve --host "$HOST" --port "${AMPI_PORT:-8770}"
