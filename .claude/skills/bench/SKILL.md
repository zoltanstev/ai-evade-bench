---
name: bench
description: Run the AI Evade Bench in this folder from a short chat command (/bench, /bench add FILE, /bench S3, status, summary, table, estimate, recheck, ui).
---

# /bench

Turn the user's short command into one `./run.sh` call in this folder (the AI Evade Bench), run it, and report the numbers. The tool does the work; you translate and report.

## Commands

| User types | Run |
|---|---|
| `/bench` | `./run.sh` (new samples, then due re-checks, then the summary) |
| `/bench add FILE [field=value ...]` | `./run.sh add FILE --field "value" ...` (copies it in as the next S-number, records provenance, runs it) |
| `/bench add FILE ... norun` | add `--no-run` |
| `/bench S3` or `/bench run S3` | `./run.sh --only S3` |
| `/bench rerun S3` | `./run.sh --only S3 --rerun` |
| `/bench status` / `estimate` / `summary` / `recheck` | `./run.sh --status` / `--estimate` / `--summary` / `--recheck` |
| `/bench table S3` | `./run.sh --table S3` |
| `/bench claude` | `./run.sh --check-claude` (is the Anthropic key good, and which Claude rewriters can it use; free, no text sent) |
| `/bench rewriters` | `./run.sh --rewriters` (every rewriter that can be picked now, with the models in the user's local model apps; free, no text sent) |
| `/bench models SERVER` | `./run.sh --models SERVER` (the models a cloud service or local server has, such as `openai`, `gemini`, `openrouter`, `ollama`; free, no text sent) |
| `/bench ui` | `./run.sh ui` with `run_in_background` (opens Waterline, the local page, in the browser. When `mac/install.sh` has been run, macOS starts the page on demand and this returns at once with `... already running at ...`; otherwise it keeps serving the page). Reply with the link from its first line, `Waterline is running at ...` or `... already running at ...` (usually http://127.0.0.1:8800, or the next port up if 8800 is taken), and mention the Waterline app in Applications when it's installed. |

- Provenance fields for `add`: `genre`, `topic`, `generated_by`, `model`, `prompt`, `created`, `source`, `notes` (each becomes `--field "value"`, with `_` written as `-`). Fields the user leaves out are recorded by the tool as "not kept"; pass only what the user gave.
- Run options pass straight through: `topk=5` → `--top-k 5`, `retries=3` → `--fact-retries 3`, `pass=30` → `--threshold 30%` (also `threshold=0.3` → `--threshold 0.3`), `nojudges` → `--no-judges`.
- Rewriter: T5 on this computer unless the user names one in that message. `rewriter=opus` (also `sonnet`, `haiku`, or the words "with Opus") → `--rewriter opus`: the sentences being rewritten go to Anthropic, billed to the user's Anthropic key. `rewriter=ollama:qwen3:4b` (any `SERVER:MODEL` that `/bench rewriters` lists) → `--rewriter ollama:qwen3:4b`: a model in the user's local model app, on this computer. `rewriter=openai:MODEL` (also `gemini:MODEL`, `openrouter:MODEL`) → the same flag: the sentences being rewritten go to that cloud service, billed to the user's key for it. If the tool says a key is missing, pass on its line: the user runs `./setup.sh --key NAME` in Terminal and types the key there.
- Pass line: the user picks 10% to 50%; left out, the tool uses 50%. A value outside it: say so and ask for one inside it (the tool refuses it too). There is no round setting: a run stops at the line, after 5 rounds in a row without a new lowest score, or at 50 rounds. If the user asks for a number of rounds, say so.
- A file that isn't `.txt` or `.md`: tell the user to save it as `.txt` and send the command again.
- Use a 600000 ms timeout: a sample can run up to 50 rounds. If the command is cut off, the same command picks up from the last saved round.
- `STOPPED CLEANLY` in the output: pass on its reason; the same command continues from the checkpoint.
- `Another bench run is in progress`: a run from the page, the terminal or another chat holds the lock. Say so and offer to run the command when it finishes; don't retry in a loop. After `add`, the sample is already added: the message names the command that runs it.

## Sample text stays private

Work on samples only through `./run.sh`, whose output is scores, counts and status. Sample text lives in `corpus/` and `results/`; leave those and `.env` unread (`.claude/settings.json` denies them, and `AGENTS.md` gives every assistant the same rule). For a provenance field the user didn't give, the answer is "not kept", never a guess from the text.

## Report

Reply with a short table per sample: start → final score, rounds, passed / detector pass, numbers changed, names lost, junk, fact lock (rewritten / kept original), characters used, pass held, and each judge's start → final score (free detectors on this computer that score but never steer). For a Claude rewriter add its cost, and any declined requests. Add a line only for something unusual: a stop, a no-op streak, a re-check that flipped, a provenance gap.

## Saving

Write nothing beyond what `./run.sh` itself writes: no memory, no notes, no `--note`, no docs, unless the user asks for it in that message.
