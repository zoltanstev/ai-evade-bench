# AGENTS.md

For AI assistants working in this folder: the AI Evade Bench, which rewrites a text sample in rounds and has Sapling's AI detector score each round. For people, see README.md.

## Sample text stays unread

The samples can be private, and the person may not want any of their text sent to an AI. Leave these unread:

- `corpus/`: the samples and where they came from
- `results/`: everything the bench writes about them
- `.env`: the Sapling API key

Unread means by any route: file tools, `cat`, `head`, `grep`, `less`, editors, scripts that print the contents, a copy made somewhere else, or Waterline's "On this page" view of a final text (or its `/api/final`). A file the person asks you to add as a sample is private too: pass its path to `./run.sh add` without opening it.

Work through the bench's commands instead. They print scores, counts and status, never sample text. Report those numbers. A provenance field the person didn't give (model, prompt, source and so on) is recorded as "not kept"; leave it at that.

## Setup

Run `./setup.sh --no-prompts`. It installs everything and skips the Sapling key and the Mac app question. The key goes in by the person's own hand: tell them to run `./setup.sh` themselves in Terminal and type the key at its hidden prompt, and keep the key out of the chat.

## Running it

The commands are in README.md under "The command line", and in `./run.sh --help`.

- Scoring spends the person's Sapling characters. `./run.sh --status`, `--estimate`, `--summary` and `--table` are free. `./run.sh`, `./run.sh add FILE` (it runs the sample unless you pass `--no-run`), `--only` and `--recheck` score text: run them when the person asks for a run, and ask first when the run is your own idea.
- A sample can run up to 50 rounds and take several minutes: allow up to 10 minutes per command. If a command is cut off, running it again picks up from the last saved round.
- `STOPPED CLEANLY`: pass on the reason. Running the same command again continues from where it stopped.
- `Another bench run is in progress`: a run from the page or the terminal holds the lock. Say so and wait for the person instead of retrying.
- `./run.sh ui` opens Waterline, the local page, at http://127.0.0.1:8800. It keeps running until stopped, unless the Mac app is installed (`mac/install.sh`), in which case macOS starts it on demand and the command returns at once.
