#!/usr/bin/env bash
# One-time setup for AI Evade Bench: a Python environment, the libraries, the paraphrase model,
# and your Sapling API key. On a Mac it then offers to install Waterline (the app and the page).
# Safe to run again: it skips what's already done.
set -euo pipefail
cd "$(dirname "$0")"
chmod +x run.sh setup.sh mac/install.sh mac/uninstall.sh "Open Waterline.command" 2>/dev/null || true   # a ZIP download can drop these

ASK=1   # ask for the key and offer the Mac app; off with --no-prompts or without a terminal
case "${1:-}" in
  "") ;;
  --no-prompts) ASK=0 ;;
  *) echo "Usage: ./setup.sh [--no-prompts]"
     echo "  --no-prompts  install everything but skip the key and the app question (for AI assistants)"
     exit 2 ;;
esac
[ -t 0 ] || ASK=0

PY="${PYTHON:-python3}"
step() { printf '\n== %s\n' "$*"; }

step "Python"
if ! command -v "$PY" >/dev/null; then
  echo "Python 3.10 or newer is needed: https://www.python.org/downloads/"; exit 1
fi
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "Python 3.10 or newer is needed; found $("$PY" -V 2>&1). Run with PYTHON=/path/to/python3.x ./setup.sh"; exit 1
fi
echo "Using $("$PY" -V 2>&1)"
[ -x venv/bin/python ] || "$PY" -m venv venv

step "Libraries (PyTorch is large: the first install takes a few minutes)"
venv/bin/python -m pip install --quiet --upgrade pip
venv/bin/python -m pip install --quiet -r requirements.txt
echo "Installed."

step "Paraphrase model (about 850 MB from Hugging Face, downloaded once)"
venv/bin/python - <<'PY'
import bench
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
AutoTokenizer.from_pretrained(bench.MODEL)
AutoModelForSeq2SeqLM.from_pretrained(bench.MODEL)
print(f"{bench.MODEL} is ready.")
PY

mkdir -p corpus results

step "Sapling API key"
if grep -q '^SAPLING_API_KEY=.' .env 2>/dev/null; then
  echo "Found one in .env."
elif [ "$ASK" = 0 ]; then
  echo "No key yet. Run ./setup.sh yourself in Terminal to enter it."
else
  echo "Paste your Sapling API key and press Enter. It won't show as you type, and it's saved"
  echo "only in .env in this folder, readable by your user alone. (Leave it empty to skip.)"
  read -rs K || K=""; echo
  if [ -n "$K" ]; then
    (umask 077; printf 'SAPLING_API_KEY=%s\n' "$K" > .env)
    echo "Saved to .env."
  else
    echo "Skipped. Add it later by running ./setup.sh again."
  fi
  unset K
fi
if grep -q '^SAPLING_API_KEY=.' .env 2>/dev/null; then
  echo "Checking the key with Sapling (the status call isn't billed):"
  ./run.sh --status || echo "The key check didn't pass; see the message above."
fi

if [ "$(uname)" = "Darwin" ] && [ "$ASK" = 1 ]; then
  step "Waterline for Mac (optional)"
  echo "Installs the Waterline app in Applications and lets the page start on its own when you open it."
  read -r -p "Install it now? [y/N] " a
  case "$a" in
    [yY]*) mac/install.sh ;;
    *) echo "Skipped. Run mac/install.sh any time, or use ./run.sh ui." ;;
  esac
fi

step "Done"
echo "Open the page:        ./run.sh ui"
echo "Or the command line:  ./run.sh add your-sample.txt   (then ./run.sh --summary)"
