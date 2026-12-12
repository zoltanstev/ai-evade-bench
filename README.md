<p align="center"><img src="docs/icon.png" width="96" alt="Waterline icon"></p>

# AI Evade Bench

A small benchmark for how well [Sapling](https://sapling.ai)'s AI detector holds up against automated paraphrasing, and what the paraphrasing breaks along the way.

You give it a piece of AI-written text. It rewrites the text in rounds with a paraphrasing model that runs on your computer, has Sapling score every round, and records:

- **how long it took**: rounds, Sapling characters and seconds until Sapling scored the text as human
- **what broke**: numbers changed, names lost, junk inserted (a pass that damages facts doesn't count)
- **whether it holds**: the passing text is scored again right away and on later days

It comes with **Waterline**, a local web page and Mac app: paste a sample, press Run, and watch the score fall round by round. It runs on your own computer, from the terminal, the page or the app; only the scoring goes out, to Sapling. No AI assistant is needed, though you can use one (see [Setup](#setup)).

## Example

A made-up 145-word paragraph about a fictional town ([examples/harbor-point](examples/harbor-point)), run against the live Sapling API on 12 December 2026:

| Round | What the bench did | Sapling AI score | Characters billed (total) |
|---|---|---|---|
| 0 | scored the original | 72.6% | 819 |
| 1 | paraphrased the whole text (55% of words changed) | 77.5% | 1,784 |
| 2 | paraphrased the 3 most AI-like sentences (19% of words changed) | **28.5%**: human | 2,679 |
| checks | scored the final text twice more | 28.5%, 28.5% | 4,469 |

It passed in 2 rounds and 20.5 seconds, for 4,469 characters, with no numbers changed, no names lost and no junk.

## How it works

1. **Score** the original with Sapling, sentence by sentence.
2. **Round 1:** paraphrase the whole text with a T5 model ([`humarin/chatgpt_paraphraser_on_T5_base`](https://huggingface.co/humarin/chatgpt_paraphraser_on_T5_base), the one [texthumanizer](https://pypi.org/project/texthumanizer/) uses) and score it again.
3. **Rounds 2 and on:** paraphrase only the 3 sentences Sapling rated most AI-like, put them back, score again.
4. **Stop** when the AI score drops below the pass line (50% by default; you can pick 10% to 50%). A text that doesn't get there stops after 5 rounds in a row without a new lowest score, or at 50 rounds at most, and keeps its lowest-scoring version.
5. **Check** a pass by scoring the same text twice more, and again on later days with `--recheck`.

Every rewritten sentence goes through a **fact lock**. It's refused if it changes a number (written-out numbers included), drops or invents a name, or adds nonsense words or fragments. A refused sentence is generated again up to 2 more times and otherwise kept as it was. The paraphraser can change the wording but not the facts. The same rules measure the damage, so a result only counts as passed when the detector says human and nothing was damaged.

The full method, every setting and every recorded field are in [docs/METHOD.md](docs/METHOD.md).

## What you need

- A Mac with Apple silicon (M1 or later), or Linux. It was built and tested on macOS, and the Mac app is macOS only. Intel Macs won't work, because current PyTorch has no build for them.
- Python 3.10 or newer.
- A Sapling API key. Scoring is billed per character (see below).
- About 2 GB of disk: about 1 GB for the Python libraries and 850 MB for the model, which downloads once.
- For the Mac app only: Apple's command line tools (`xcode-select --install`).

**No AI assistant or AI account is needed.** The only outside service is Sapling, the detector being tested. The paraphrasing model is free and open: setup downloads it from Hugging Face, with no sign-up, and it runs on your own computer, on the Apple GPU or an NVIDIA GPU when there is one and on the CPU otherwise.

## Setup

There are two ways to set it up: **on your own** in Terminal, with no AI involved, or **with an AI coding assistant** that runs the steps for you. Both end the same way, with the bench ready to use from the app, the page or the terminal.

Either way, first:

1. **Install Python** 3.10 or newer, from [python.org](https://www.python.org/downloads/) or with `brew install python`.
2. **Get a Sapling API key:** sign up at [sapling.ai](https://sapling.ai) and copy the API key from your account.

### Option A: on your own (no AI)

3. **Get the code:** run `git clone https://github.com/zoltanstev/ai-evade-bench.git`, or click the green **Code** button on GitHub, choose **Download ZIP** and unzip it.
4. **Run the setup** in Terminal, inside that folder (it's called `ai-evade-bench-main` if you downloaded the ZIP):

   ```bash
   cd ai-evade-bench
   ./setup.sh
   ```

   It creates a Python environment in `venv/`, installs the libraries and downloads the model (a few minutes the first time). It then asks for your Sapling key at a hidden prompt, saves it to `.env` (readable only by you) and checks it with a free status call. On a Mac, it offers to install the Waterline app. If Terminal says "permission denied", run `bash setup.sh` instead.
5. **Run a sample:** open the Waterline app (or run `./run.sh ui`), paste a text, and press **Run the bench**.

### Option B: with an AI assistant

Any coding assistant that can run terminal commands works, such as Claude Code, Codex, Cursor or Gemini CLI.

3. **Ask it to set up the bench**, for example: *"Clone https://github.com/zoltanstev/ai-evade-bench and run ./setup.sh --no-prompts in it."* It installs everything except your key.
4. **Enter your key yourself:** open Terminal in the bench folder and run `./setup.sh`. It finishes quickly, since the rest is done, and asks for the key at a hidden prompt. On a Mac it also offers to install the Waterline app. Don't paste the key into the chat, where it stays in the conversation history.
5. **Open the assistant in the bench folder** (start a new chat there), so it picks up the folder's rules, and ask it to run samples, for example: *"Add ~/Downloads/essay.txt to the bench and run it"* or *"Show the bench summary."* In Claude Code, the `/bench` command does the same: `/bench add FILE`, `/bench status`, `/bench ui` and so on.

The assistant works through the bench's commands, which print only scores and counts, and the folder tells it to keep out of your text (see [Privacy](#privacy)).

## Use it

### Waterline, the page

```bash
./run.sh ui
```

This opens http://127.0.0.1:8800. Paste text or drop a `.txt` or `.md` file, pick the pass line, and press **Run the bench**. The page shows:

- a live chart of each round's score, with Stop and Resume
- one button for each command below
- a card for each sample, with **Open final text** to read the rewritten text when a run finishes, as a .txt file or right on the page
- your remaining Sapling credits

On a Mac, run `mac/install.sh` once to get the **Waterline app** in Applications. After that, the page starts on its own: open the app, or http://127.0.0.1:8800 from a bookmark, and macOS starts it. It quits by itself once nothing has been open for 10 minutes and no run is going. `mac/uninstall.sh` removes the app and the background service.

### The command line

| Command | What it does |
|---|---|
| `./run.sh add FILE` | Add a `.txt` or `.md` sample and run it. `--no-run` only adds it; `--model`, `--prompt` and `--source` record where it came from |
| `./run.sh` | Run every new sample, then the re-checks that are due, then print a summary |
| `./run.sh --only S3` | Run one sample (`--rerun` runs it again) |
| `./run.sh --status` | Show your Sapling allowance (free) |
| `./run.sh --estimate` | Show each sample's character cost per round, and the worst case (no API calls) |
| `./run.sh --summary` | Show the results so far (no API calls) |
| `./run.sh --table S3` | Write a round-by-round table and chart for S3 (no API calls) |
| `./run.sh --recheck` | Score every passed text again now |

Useful options include `--threshold 30%` (the pass line, 10% to 50%), `--top-k` and `--char-budget`. A run is always judged by the pass line it started with, in re-checks and the summary too. `./run.sh --help` lists them all. Ctrl+C stops at the next safe point; running the same command again resumes from where it stopped.

## How it uses the Sapling API

- **Endpoints:** `POST /api/v1/aidetect` scores text with per-sentence scores, and `/api/v1/account/status` reads your allowance. Status calls aren't billed.
- **Billing:** every scoring costs the text's length in characters. A run is 1 scoring for the original, 1 per round and 2 more after a pass, plus a margin because rewrites can make the text longer. A 1,000-word text is about 6,800 characters per scoring. A run that passes in round 1 costs about 29,000 characters; one that stalls straight away (the original and 5 rounds) about 43,000; the worst case, 50 rounds, about 380,000. `./run.sh --estimate` shows the numbers for your samples before you spend anything.
- **Fresh scores:** every request is sent with `zero_retention`, so Sapling scores it fresh (no cached answer for repeated text) and doesn't keep the text.
- **Staying in budget:** the bench reads your real allowance and checks it fits before each sample and each call. It stops cleanly when the allowance runs out (HTTP 402) and waits and retries on short rate limits (429 and 503, up to 5 minutes).
- **Your key** stays in `.env`. It is sent only to Sapling and never printed.

On Sapling's free trial (50,000 characters a day), one 1,000-word sample a day is a realistic pace. Paid plans allow far more.

## Results

Everything is written to `results/`, which git ignores:

| Where | What |
|---|---|
| `results/results.csv` | one row per run: rounds, start and final score, characters, seconds, damage counts, passed, detector version |
| `results/stability.csv` | every re-check of a passed text |
| `results/logs/` | the full log of each run, including every rewritten sentence before and after |
| `results/outputs/` | the final text of each run (**Open final text** on a sample card opens the latest one) |
| `results/tables/`, `results/plots/` | round-by-round tables and charts from `--table` |

## Privacy

Samples can be private, so the bench keeps their text off the screen. The terminal, the page and the chat command show only scores and counts. To read a final text, press **Open final text** on its card and pick **As a .txt file** (it opens in TextEdit, read-only so the recorded result can't change by accident) or **On this page** (it shows in a panel you can copy from; closing the panel clears it). That panel is the only place the page shows sample text, and only when you ask. The text stays in `corpus/` and `results/` on your computer, and the only place it's sent is Sapling, for scoring. The page answers only on 127.0.0.1 and refuses requests from other websites. `.gitignore` keeps `corpus/`, `results/` and `.env` out of git.

**AI assistants are kept out of the text too.** The folder tells AI coding assistants to leave `corpus/` (the samples), `results/` (everything the bench writes about them) and `.env` (your key) unread, and blocks the ones that a file can block:

| Assistant | What keeps it out |
|---|---|
| Claude Code | [`.claude/settings.json`](.claude/settings.json) blocks reading and editing them, in every permission mode |
| Cursor, Windsurf, Gemini CLI, Gemini Code Assist, JetBrains AI, Aider, Cline, Roo Code, Augment | each tool's own ignore file: `.cursorignore`, `.codeiumignore`, `.geminiignore`, `.aiexclude`, `.aiignore`, `.aiderignore`, `.clineignore`, `.rooignore`, `.augmentignore` |
| Codex, GitHub Copilot and the rest | [`AGENTS.md`](AGENTS.md), the rule file every assistant gets (`CLAUDE.md`, `GEMINI.md` and `.github/copilot-instructions.md` point to it). For these tools it's an instruction, not a lock. |

No file can force every AI tool. An assistant you let run terminal commands could still open a file, and some ignore files (Cursor's, for one) don't cover the terminal. For text that must never reach an AI company, set it up and run it yourself (Option A) and don't open the folder in an assistant.

To protect a sample saved somewhere else before you add it, such as your Downloads folder: in Claude Code, add a line like `"Read(~/Downloads/my-sample.txt)"` to the deny list in `.claude/settings.local.json`, which git ignores. Other assistants are told to pass the file to `./run.sh add` without opening it.

## Project layout

```
bench.py        the benchmark: scoring, the fact-locked rewriter, runs, results
ui.py           Waterline's local server (Python standard library only)
web/            the page: HTML, CSS, JavaScript, the animated background, fonts
mac/            the Mac app (Swift), its icon, and the install and uninstall scripts
run.sh          starts bench.py (or the page, with `ui`) using the project's Python
setup.sh        one-time setup
docs/METHOD.md  the full method
examples/       the example above
AGENTS.md       the rules for AI assistants
.*ignore        one ignore file per AI tool, plus .aiexclude: they keep it out of the text
```

## Limits

- It tests one detector (Sapling) against one paraphraser (T5). Results describe that pair, at the detector version logged with each run.
- Whether the rewritten text still reads well is a human judgment. The bench measures rounds, cost and factual damage, not style. A `human_review` column is there for your verdict.
- Rewrites are sampled: the same seed, device and settings repeat a run, and different ones won't.

## License

[MIT](LICENSE). The bundled fonts (Unbounded, Onest and Martian Mono) are under the SIL Open Font License; their license files are in `web/fonts/`.
