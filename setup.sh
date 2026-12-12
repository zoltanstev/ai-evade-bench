#!/usr/bin/env bash
# One-time setup for AI Evade Bench: a Python environment, the libraries, the paraphrase model,
# the judges (free AI detectors that run on this computer), your Sapling API key and, if you want
# the Claude rewriter, an Anthropic API key. On a Mac it then offers to install Waterline (the app
# and the page). Safe to run again: it skips what's already done.
#   ./setup.sh --key NAME   only adds or replaces one cloud rewriter's key: anthropic, openai,
#                           gemini or openrouter (or a server in rewriters.json marked "key": true)
set -euo pipefail
cd "$(dirname "$0")"
chmod +x run.sh setup.sh mac/install.sh mac/uninstall.sh "Open Waterline.command" 2>/dev/null || true   # a ZIP download can drop these

ASK=1   # ask for the keys and offer the Mac app; off with --no-prompts or without a terminal
KEY_FOR=""   # --key NAME: only add or replace that cloud rewriter's key
usage() {
  echo "Usage: ./setup.sh [--no-prompts | --key NAME]"
  echo "  --no-prompts  install everything but skip the keys and the app question (for AI assistants)"
  echo "  --key NAME    only add or replace the key for one cloud rewriter:"
  echo "                anthropic (Claude), openai, gemini or openrouter"
  echo "                (--anthropic-key, --openai-key, --gemini-key and --openrouter-key do the same)"
  exit 2
}
case "${1:-}" in
  "") ;;
  --no-prompts) ASK=0 ;;
  --key) KEY_FOR="${2:-}"; [ -n "$KEY_FOR" ] || usage ;;
  --anthropic-key|--openai-key|--gemini-key|--openrouter-key) KEY_FOR="${1#--}"; KEY_FOR="${KEY_FOR%-key}" ;;
  *) usage ;;
esac
[ "$KEY_FOR" = claude ] && KEY_FOR=anthropic
[ -t 0 ] || ASK=0

step() { printf '\n== %s\n' "$*"; }

set_env() {   # set one NAME=value line in .env and keep the others; the file is readable by you alone
  local tmp=".env.tmp.$$"
  (umask 077; { if [ -f .env ]; then grep -v "^$1=" .env || true; fi; printf '%s=%s\n' "$1" "$2"; } > "$tmp")
  mv "$tmp" .env
  chmod 600 .env
}

anthropic_key() {
  step "Anthropic API key (optional: only for the Claude rewriter)"
  if [ "$KEY_FOR" != anthropic ] && grep -q '^BENCH_ANTHROPIC_API_KEY=.' .env 2>/dev/null; then
    echo "Found one in .env. (To replace it: ./setup.sh --key anthropic)"
  elif [ "$ASK" = 0 ]; then
    echo "None added. It's optional: the T5 rewriter needs no key. To add one, run"
    echo "./setup.sh --key anthropic yourself in Terminal."
    return 0
  else
    echo "The Claude rewriter (Opus 5.5, Sonnet 5.5 or Haiku 5.5) runs in Anthropic's cloud: when you"
    echo "pick it, the sentences being rewritten are sent to Anthropic. It needs its own API key from"
    echo "console.anthropic.com, billed by Anthropic and separate from any Claude subscription."
    echo "It's saved only in .env in this folder as BENCH_ANTHROPIC_API_KEY, a name Claude Code and"
    echo "other tools don't read, so nothing else on this computer uses it or bills it."
    echo "Paste the key and press Enter (it won't show), or leave it empty to skip:"
    read -rs K || K=""; echo
    if [ -n "$K" ]; then
      set_env BENCH_ANTHROPIC_API_KEY "$K"
      echo "Saved to .env."
    else
      echo "Skipped."
    fi
    unset K
  fi
  if grep -q '^BENCH_ANTHROPIC_API_KEY=.' .env 2>/dev/null; then
    echo "Checking the key with Anthropic (lists the models it can use; no text is sent, nothing billed):"
    ./run.sh --check-claude || echo "The key check didn't pass; see the message above."
  fi
}

service_key() {   # $1: openai, gemini, openrouter, or a server in rewriters.json marked "key": true
  local info env label where
  info="$(./run.sh --key-info "$1")" || exit 1
  env="$(printf '%s\n' "$info" | sed -n 1p)"
  label="$(printf '%s\n' "$info" | sed -n 2p)"
  where="$(printf '%s\n' "$info" | sed -n 3p)"
  case "$env" in BENCH_*_API_KEY) ;; *) echo "Couldn't work out the key's name for $1."; exit 1 ;; esac
  step "$label API key (optional: only for a $label model as the rewriter)"
  echo "A $label model runs in the cloud: when you pick one as the rewriter, the sentences being"
  echo "rewritten are sent to $label. It needs an API key from $where, billed by"
  echo "$label and separate from any chat subscription (a ChatGPT or Gemini plan doesn't include one)."
  echo "It's saved only in .env in this folder as $env, a name other tools"
  echo "don't read, and it's only ever sent to $label."
  echo "Paste the key and press Enter (it won't show), or leave it empty to skip:"
  read -rs K || K=""; echo
  if [ -n "$K" ]; then
    set_env "$env" "$K"
    echo "Saved to .env."
  else
    echo "Skipped."
  fi
  unset K
  if grep -q "^$env=." .env 2>/dev/null; then
    echo "Checking the key with $label (lists its models; no text is sent, nothing billed):"
    ./run.sh --check-key "$1" || echo "The key check didn't pass; see the message above."
  fi
}

if [ -n "$KEY_FOR" ]; then
  [ -x venv/bin/python ] || { echo "Run ./setup.sh first."; exit 1; }
  [ -t 0 ] || { echo "Run ./setup.sh --key $KEY_FOR yourself in Terminal: the key is typed at a hidden prompt."; exit 1; }
  if [ "$KEY_FOR" = anthropic ]; then anthropic_key; else service_key "$KEY_FOR"; fi
  exit 0
fi

PY="${PYTHON:-python3}"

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

step "Judges: free AI detectors that run on this computer (about 1.9 GB, downloaded once)"
echo "GPTTrace Ettin-150M (CC BY-SA 4.0) and DeBERTa-ConPara (MIT), at pinned versions."
echo "They score every round but never steer, and send nothing anywhere."
venv/bin/python judges.py --download
venv/bin/python judges.py --check || echo "A judge didn't load; runs go on without it (see above)."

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
    set_env SAPLING_API_KEY "$K"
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

anthropic_key

step "Other cloud rewriters (optional)"
echo "A model at OpenAI, Google Gemini or OpenRouter can rewrite too. Each needs its own key:"
echo "  ./setup.sh --key openai      (or gemini, or openrouter)"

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
