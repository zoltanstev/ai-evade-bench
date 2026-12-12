#!/usr/bin/env bash
# Launcher: runs bench.py with the project's Python. bench.py reads the key from .env itself.
#   ./run.sh ui   opens the local web page (ui.py) instead.
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ "$1" = "ui" ]; then
  shift
  exec "$DIR/venv/bin/python" "$DIR/ui.py" "$@"
fi
exec "$DIR/venv/bin/python" "$DIR/bench.py" "$@"
