#!/usr/bin/env bash
# Double-click in Finder to open Waterline, the AI Evade Bench page, in your browser.
# If Waterline is installed (mac/install.sh), this only opens the page and the window can be closed.
# Otherwise keep this window open while you use the page. Close it (or press Ctrl+C) to stop the page;
# a run in progress stops at its next safe point (checkpointed) and Resume continues it.
cd "$(dirname "$0")" && exec ./run.sh ui
