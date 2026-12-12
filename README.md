<p align="center"><img src="docs/icon.png" width="96" alt="Waterline icon"></p>

# AI Evade Bench

A small benchmark for how well [Sapling](https://sapling.ai)'s AI detector holds up against automated paraphrasing, and what the paraphrasing breaks along the way.

You give it a piece of AI-written text. It rewrites the text in rounds, has Sapling score every round, and records:

- **how long it took**: rounds, Sapling characters and seconds until Sapling scored the text as human
- **what broke**: numbers changed, names lost, junk inserted (a pass that damages facts doesn't count)
- **whether it holds**: the passing text is scored again right away and on later days
- **what other detectors say**: two free detectors that run on your computer score every round too, without steering the rewrite

The rewriter is your choice: a paraphrasing model that runs on your computer (the default), a model of your own in a local model app such as Ollama or LM Studio, or a model in the cloud: Claude at Anthropic, or a model at OpenAI, Google Gemini or OpenRouter.

It comes with **Waterline**, a local web page and Mac app: paste a sample, press Run, and watch the score fall round by round. It runs on your own computer, from the terminal, the page or the app. With the default rewriter only the scoring goes out, to Sapling; with a cloud rewriter, the sentences being rewritten go to that service as well. No AI assistant is needed, though you can use one (see [Setup](#setup)).

## Example

A made-up 145-word paragraph about a fictional town ([examples/harbor-point](examples/harbor-point)), run against the live Sapling API on 12 December 2026 with the default rewriter:

| Round | What the bench did | Sapling AI score | Characters billed (total) |
|---|---|---|---|
| 0 | scored the original | 72.6% | 819 |
| 1 | paraphrased the whole text (55% of words changed) | 77.5% | 1,784 |
| 2 | paraphrased the 3 most AI-like sentences (19% of words changed) | **28.5%**: human | 2,679 |
| checks | scored the final text twice more | 28.5%, 28.5% | 4,469 |

It passed in 2 rounds and 20.5 seconds, for 4,469 characters, with no numbers changed, no names lost and no junk.

## How it works

1. **Score** the original with Sapling, sentence by sentence.
2. **Round 1:** paraphrase the whole text with the rewriter you picked and score it again.
3. **Rounds 2 and on:** paraphrase only the 3 sentences Sapling rated most AI-like, put them back, score again.
4. **Stop** when the AI score drops below the pass line (50% by default; you can pick 10% to 50%). A text that doesn't get there stops after 5 rounds in a row without a new lowest score, or at 50 rounds at most, and keeps its lowest-scoring version.
5. **Check** a pass by scoring the same text twice more, and again on later days with `--recheck`.

Every rewritten sentence goes through a **fact lock**. It's refused if it changes a number (written-out numbers included), drops or invents a name, or adds nonsense words or fragments. A refused sentence is generated again up to 2 more times and otherwise kept as it was. The rewriter can change the wording but not the facts, whichever rewriter it is. The same rules measure the damage, so a result only counts as passed when the detector says human and nothing was damaged.

### The rewriter

| `--rewriter` | What rewrites | Where it runs | Cost |
|---|---|---|---|
| `t5` (the default) | a T5 paraphraser, [`humarin/chatgpt_paraphraser_on_T5_base`](https://huggingface.co/humarin/chatgpt_paraphraser_on_T5_base), the one [texthumanizer](https://pypi.org/project/texthumanizer/) uses | your computer | free |
| `ollama:MODEL`, `lmstudio:MODEL` | any model you have in [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai), such as `ollama:qwen3:4b` | your computer | free |
| `opus` | Claude Opus 5.5 | Anthropic's cloud | $4 per million tokens in, $20 out |
| `sonnet` | Claude Sonnet 5.5 | Anthropic's cloud | $2 in, $10 out |
| `haiku` | Claude Haiku 5.5 | Anthropic's cloud | $0.10 in, $0.50 out |
| `openai:MODEL` | a model at [OpenAI](https://platform.openai.com), the company behind ChatGPT | OpenAI's cloud | OpenAI's prices |
| `gemini:MODEL` | a Gemini model at [Google](https://aistudio.google.com) | Google's cloud | Google's prices |
| `openrouter:MODEL` | any model [OpenRouter](https://openrouter.ai) offers, from many companies | the cloud of whoever hosts it | OpenRouter's prices |

A Claude model is far larger than the T5 paraphraser. Whether it gets a text past the detectors in fewer rounds, and with less damage, is what a run measures. It needs an Anthropic API key (see [Setup](#setup)), and the sentences being rewritten are sent to Anthropic. The prices are Anthropic's list prices in December 2026; the bench counts the tokens of every request and prints what the run cost.

### Your own local model

If you run models in a local model app, any of them can be the rewriter. Nothing is installed for this and nothing more leaves your computer: the bench asks the app, at `127.0.0.1`, to paraphrase the sentences, and puts every reply through the fact lock.

1. **Start the app.** Ollama answers as soon as it's running. In LM Studio, turn on its local server.
2. **Pick a model.** The models you've downloaded there show up in the page's **Rewriter** menu, under "On this computer", and in `./run.sh --rewriters`. On the command line a model is `SERVER:MODEL`, for example `--rewriter ollama:qwen3:4b`.

Another app works too if it answers the OpenAI chat format, as llama.cpp's server does: add its address under **Local model servers…** in the Rewriter menu. From the page, the address has to be on this computer.

How large a model you can run depends on your computer's memory, and a larger model generally paraphrases better. A small model gets more sentences refused by the fact lock and sometimes answers in the wrong shape; the bench then asks again one sentence at a time. This was checked against Ollama. LM Studio documents the same request format, but the bench hasn't been run with it yet.

### Other cloud models: OpenAI, Gemini, OpenRouter

A model at OpenAI, at Google (Gemini) or at any company OpenRouter carries can be the rewriter. The bench calls the service itself, with a key of its own for that service, and puts every reply through the fact lock.

1. **Get an API key** from the service: [platform.openai.com/api-keys](https://platform.openai.com/api-keys), [aistudio.google.com/apikey](https://aistudio.google.com/apikey) or [openrouter.ai/keys](https://openrouter.ai/keys). An API key is billed for what you use and is separate from a chat subscription: a ChatGPT or Gemini plan doesn't include one.
2. **Give the key to the bench:** run `./setup.sh --key openai` (or `gemini`, `openrouter`) in Terminal and paste the key at the hidden prompt. It's saved in `.env` and checked with a free call that lists the service's models.
3. **Pick a model.** On the page, open the **Rewriter** menu and choose **OpenAI…**, **Google Gemini…** or **OpenRouter…** under Cloud: it lists the models that service has now, with a box to search them. On the command line, `./run.sh --models openai` prints the same list, and a model is `--rewriter openai:MODEL`.

The list comes from the service each time, so new models appear without an update to the bench; models that make images, audio or embeddings are left out, and you can type any model name the list doesn't show. Models differ in the settings they accept. When one refuses a setting, the bench leaves that setting out for the rest of the run and says so in the run's output: OpenAI's newest models, for one, take no temperature.

The bench counts the tokens of every request but not the cost: each service bills your key at its own prices. OpenRouter passes the sentences on to the company that hosts the model you picked. Check a service's terms before sending private text; a free tier in particular may keep what you send or use it to improve the service.

Another service works too if it takes the OpenAI chat format with a key: add it by hand to `rewriters.json` (see [docs/METHOD.md](docs/METHOD.md)). These three were checked against stand-in servers that answer the way each service documents, including a bad key, a rate limit and a refused setting. They haven't been run against the live services yet.

### The judges

Sapling steers the rewrite: it picks the sentences to rewrite and decides when to stop. So a falling Sapling score shows the rewrite beats Sapling, and says little about other detectors. Two free, open detectors score the original and every round as well, on your own computer:

| Judge | Model | License |
|---|---|---|
| GPTTrace Ettin-150M | [`nakas/gpttrace-ettin150-text-v5e`](https://huggingface.co/nakas/gpttrace-ettin150-text-v5e) | CC BY-SA 4.0 |
| DeBERTa-ConPara | [`SES-Lab-OTH/deberta-conpara`](https://huggingface.co/SES-Lab-OTH/deberta-conpara) | MIT |

They score and never steer: nothing the rewriter does depends on them. Each gives a score from 0 to 1, where higher is more AI-like and 0.5 is that detector's own flag line. The page draws them as dashed lines on the chart, and the round table and the summary list them. `--no-judges` turns them off.

The full method, every setting and every recorded field are in [docs/METHOD.md](docs/METHOD.md).

## What you need

- A Mac with Apple silicon (M1 or later), or Linux. It was built and tested on macOS, and the Mac app is macOS only. Intel Macs won't work, because current PyTorch has no build for them.
- Python 3.10 or newer.
- A Sapling API key. Scoring is billed per character (see below).
- About 4 GB of disk: about 1 GB for the Python libraries, 850 MB for the paraphrasing model and 1.9 GB for the two judges. The models download once.
- 8 GB of memory is enough.
- For a Claude rewriter only: an Anthropic API key (optional; see [The Claude rewriter](#the-claude-rewriter-optional)).
- For an OpenAI, Gemini or OpenRouter rewriter only: an API key from that service (optional; see [Other cloud models](#other-cloud-models-openai-gemini-openrouter)).
- For a model of your own only: Ollama, LM Studio or a similar app, with a model in it (optional; see [Your own local model](#your-own-local-model)).
- For the Mac app only: Apple's command line tools (`xcode-select --install`).

**No AI assistant or AI account is needed.** With the default rewriter, the only outside service is Sapling, the detector being tested. The paraphrasing model and the judges are free and open: setup downloads them from Hugging Face (and one small helper file from GitHub), with no sign-up, and they run on your own computer. The paraphraser uses the Apple GPU or an NVIDIA GPU when there is one and the CPU otherwise; the judges use the CPU. A cloud rewriter is the optional exception: it runs at Anthropic, OpenAI, Google or a company OpenRouter carries, and needs an account there.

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

   It creates a Python environment in `venv/`, installs the libraries and downloads the paraphrasing model and the judges (several minutes the first time; the judges are about 1.9 GB). It then asks for your Sapling key at a hidden prompt, saves it to `.env` (readable only by you) and checks it with a free status call. It then offers to take an Anthropic key for the Claude rewriter: press Enter to skip it. On a Mac, it offers to install the Waterline app. If Terminal says "permission denied", run `bash setup.sh` instead.
5. **Run a sample:** open the Waterline app (or run `./run.sh ui`), paste a text, and press **Run the bench**.

### Option B: with an AI assistant

Any coding assistant that can run terminal commands works, such as Claude Code, Codex, Cursor or Gemini CLI.

3. **Ask it to set up the bench**, for example: *"Clone https://github.com/zoltanstev/ai-evade-bench and run ./setup.sh --no-prompts in it."* It installs everything except your key.
4. **Enter your key yourself:** open Terminal in the bench folder and run `./setup.sh`. It finishes quickly, since the rest is done, and asks for the key at a hidden prompt. On a Mac it also offers to install the Waterline app. Don't paste the key into the chat, where it stays in the conversation history. The same goes for a cloud rewriter's key: `./setup.sh --key anthropic` (or `openai`, `gemini`, `openrouter`), typed by you.
5. **Open the assistant in the bench folder** (start a new chat there), so it picks up the folder's rules, and ask it to run samples, for example: *"Add ~/Downloads/essay.txt to the bench and run it"* or *"Show the bench summary."* In Claude Code, the `/bench` command does the same: `/bench add FILE`, `/bench status`, `/bench ui` and so on.

The assistant works through the bench's commands, which print only scores and counts, and the folder tells it to keep out of your text (see [Privacy](#privacy)).

### The Claude rewriter (optional)

The bench calls Anthropic's API itself, with a key of its own. It doesn't go through an AI assistant, a chat or a Claude subscription.

1. **Get an Anthropic API key:** sign in at [console.anthropic.com](https://console.anthropic.com), add credits, and create an API key. This is billed by Anthropic for what you use, separately from any Claude subscription.
2. **Give the key to the bench:** run `./setup.sh --key anthropic` in Terminal and paste the key at the hidden prompt. It's saved in `.env` and checked with a free call that lists the Claude models the key can use.
3. **Pick it:** choose a Claude rewriter on the page, or add `--rewriter opus` (or `sonnet`, `haiku`) to a run.

The key is saved under its own name, `BENCH_ANTHROPIC_API_KEY`. Claude Code and other tools look for `ANTHROPIC_API_KEY`, so none of them picks up the bench's key or bills it, and the bench ignores theirs. `./run.sh --check-claude` runs the key check again.

## Use it

### Waterline, the page

```bash
./run.sh ui
```

This opens http://127.0.0.1:8800. Paste text or drop a `.txt` or `.md` file, pick the pass line and the rewriter, and press **Run the bench**. The page shows:

- a live chart of each round's score, with the judges as dashed lines, and Stop and Resume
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
| `./run.sh --only S3 --rerun --rewriter opus` | Run S3 again with Claude Opus 5.5 as the rewriter |
| `./run.sh --status` | Show your Sapling allowance (free) |
| `./run.sh --estimate` | Show each sample's character cost per round, and the worst case (no API calls) |
| `./run.sh --summary` | Show the results so far (no API calls) |
| `./run.sh --table S3` | Write a round-by-round table and chart for S3 (no API calls) |
| `./run.sh --recheck` | Score every passed text again now |
| `./run.sh --check-claude` | Check the Anthropic key and which Claude rewriters it can use (free, no text sent) |
| `./run.sh --rewriters` | List the rewriters you can pick now, with the models in your local model apps (free, no text sent) |
| `./run.sh --models openai` | List the models a cloud service or a local server has (free, no text sent) |
| `./run.sh --check-key openai` | Check a cloud rewriter's key: `anthropic`, `openai`, `gemini` or `openrouter` (free, no text sent) |

Useful options include `--threshold 30%` (the pass line, 10% to 50%), `--rewriter` (`t5`, `opus`, `sonnet`, `haiku`, or a `SERVER:MODEL` such as `ollama:qwen3:4b` or `openai:MODEL`), `--no-judges`, `--top-k` and `--char-budget`. A run is always judged by the pass line it started with, in re-checks and the summary too. `./run.sh --help` lists them all. Ctrl+C stops at the next safe point; running the same command again resumes from where it stopped.

## How it uses the Sapling API

- **Endpoints:** `POST /api/v1/aidetect` scores text with per-sentence scores, and `/api/v1/account/status` reads your allowance. Status calls aren't billed.
- **Billing:** every scoring costs the text's length in characters. A run is 1 scoring for the original, 1 per round and 2 more after a pass, plus a margin because rewrites can make the text longer. A 1,000-word text is about 6,800 characters per scoring. A run that passes in round 1 costs about 29,000 characters; one that stalls straight away (the original and 5 rounds) about 43,000; the worst case, 50 rounds, about 380,000. `./run.sh --estimate` shows the numbers for your samples before you spend anything.
- **Fresh scores:** every request is sent with `zero_retention`, so Sapling scores it fresh (no cached answer for repeated text) and doesn't keep the text.
- **Staying in budget:** the bench reads your real allowance and checks it fits before each sample and each call. It stops cleanly when the allowance runs out (HTTP 402) and waits and retries on short rate limits (429 and 503, up to 5 minutes).
- **Your key** stays in `.env`. It is sent only to Sapling and never printed.

On Sapling's free trial (50,000 characters a day), one 1,000-word sample a day is a realistic pace. Paid plans allow far more.

## How it uses the Anthropic API

Only when you pick a Claude rewriter. The default rewriter never contacts Anthropic.

- **What is sent:** the sentences being rewritten and one fixed instruction: paraphrase each sentence and keep every number, name and fact. Round 1 sends the text's sentences (those under 4 words are left alone and not sent); later rounds send the 3 being rewritten, and sentences the fact lock refused are sent again. Each request stands alone, with no earlier messages, no file and nothing else from your computer.
- **Requests:** `POST /v1/messages`, up to 40 sentences in each. The reply must be a list of rewrites, and every rewrite then goes through the fact lock like any other.
- **Cost:** the bench adds up the tokens Anthropic reports for each request and prints the run's cost at the list price of the model you picked. It's recorded with the run.
- **Declined requests:** Anthropic's safety filters can decline a request. With Opus and Sonnet the bench turns on Anthropic's fallback, which lets another Claude model answer a declined request; the run reports how many requests were declined and how many another model answered. Sentences that get no usable reply keep their original wording.
- **Your key** stays in `.env` as `BENCH_ANTHROPIC_API_KEY`. It is sent only to Anthropic and never printed.
- **Retention:** how long Anthropic keeps API requests is set by its own terms and your account's settings. Check them before sending private text.

## How it uses OpenAI, Gemini and OpenRouter

Only when you pick a model at one of them. No other rewriter contacts them.

- **What is sent:** the same as to Anthropic: the sentences being rewritten and one fixed instruction to paraphrase each and keep every number, name and fact. Each request stands alone, with no earlier messages, no file and nothing else from your computer.
- **Requests:** `POST /chat/completions` in the OpenAI chat format, which all three take, 8 sentences in each. The addresses are `api.openai.com/v1`, `generativelanguage.googleapis.com/v1beta/openai` and `openrouter.ai/api/v1`, and they're fixed in the code.
- **The model list:** opening a service in the Rewriter menu, `--models` and the check before a run ask the service which models it has. That request carries the key and no text.
- **Busy or limited:** a rate limit or a server error is retried up to three times, then the run stops cleanly and can be continued later.
- **Your keys** stay in `.env` as `BENCH_OPENAI_API_KEY`, `BENCH_GEMINI_API_KEY` and `BENCH_OPENROUTER_API_KEY`: names other tools don't read, so nothing else on your computer uses or bills them. Each is sent only to its own service and never printed or shown on the page.
- **Retention:** how long a service keeps what you send, and whether it uses it, is set by its own terms and your account's settings. Check them before sending private text.

## Results

Everything is written to `results/`, which git ignores:

| Where | What |
|---|---|
| `results/results.csv` | one row per run: rounds, start and final score, characters, seconds, damage counts, passed, detector version, the rewriter and its cost, each judge's start and final score |
| `results/stability.csv` | every re-check of a passed text |
| `results/logs/` | the full log of each run, including every rewritten sentence before and after |
| `results/outputs/` | the final text of each run (**Open final text** on a sample card opens the latest one) |
| `results/tables/`, `results/plots/` | round-by-round tables and charts from `--table` |

## Privacy

Samples can be private, so the bench keeps their text off the screen. The terminal, the page and the chat command show only scores and counts. To read a final text, press **Open final text** on its card and pick **As a .txt file** (it opens in TextEdit, read-only so the recorded result can't change by accident) or **On this page** (it shows in a panel you can copy from; closing the panel clears it). That panel is the only place the page shows sample text, and only when you ask. The text stays in `corpus/` and `results/` on your computer. With the default rewriter, the only place it's sent is Sapling, for scoring. With a cloud rewriter, the sentences being rewritten are also sent to that service: Anthropic, OpenAI, Google or OpenRouter. A model in a local model app rewrites on your computer, like the default. The judges run on your computer and send nothing. The page answers only on 127.0.0.1 and refuses requests from other websites. `.gitignore` keeps `corpus/`, `results/` and `.env` out of git.

**AI assistants are kept out of the text too.** The folder tells AI coding assistants to leave `corpus/` (the samples), `results/` (everything the bench writes about them) and `.env` (your key) unread, and blocks the ones that a file can block:

| Assistant | What keeps it out |
|---|---|
| Claude Code | [`.claude/settings.json`](.claude/settings.json) blocks reading and editing them, in every permission mode |
| Cursor, Windsurf, Gemini CLI, Gemini Code Assist, JetBrains AI, Aider, Cline, Roo Code, Augment | each tool's own ignore file: `.cursorignore`, `.codeiumignore`, `.geminiignore`, `.aiexclude`, `.aiignore`, `.aiderignore`, `.clineignore`, `.rooignore`, `.augmentignore` |
| Codex, GitHub Copilot and the rest | [`AGENTS.md`](AGENTS.md), the rule file every assistant gets (`CLAUDE.md`, `GEMINI.md` and `.github/copilot-instructions.md` point to it). For these tools it's an instruction, not a lock. |

No file can force every AI tool. An assistant you let run terminal commands could still open a file, and some ignore files (Cursor's, for one) don't cover the terminal. For text that must never reach an AI company, set it up and run it yourself (Option A), keep the default rewriter, and don't open the folder in an assistant.

To protect a sample saved somewhere else before you add it, such as your Downloads folder: in Claude Code, add a line like `"Read(~/Downloads/my-sample.txt)"` to the deny list in `.claude/settings.local.json`, which git ignores. Other assistants are told to pass the file to `./run.sh add` without opening it.

## Project layout

```
bench.py        the benchmark: scoring, the fact-locked rewriter, runs, results
judges.py       the judges: two free detectors that run on your computer
models/         a helper file one judge needs, downloaded by setup (not in git)
rewriters.json  model servers you added, if any (not in git)
ui.py           Waterline's local server (Python standard library only)
web/            the page: HTML, CSS, JavaScript, the animated background, fonts
mac/            the Mac app (Swift), its icon, and the install and uninstall scripts
run.sh          starts bench.py (or the page, with `ui`) using the project's Python
setup.sh        one-time setup
docs/METHOD.md  the full method
docs/ROADMAP.md what's planned next
examples/       the example above
AGENTS.md       the rules for AI assistants
.*ignore        one ignore file per AI tool, plus .aiexclude: they keep it out of the text
```

## Limits

- Only Sapling steers the rewrite. The judges score the same text and never steer, so their numbers show how a rewrite aimed at Sapling carries over to detectors it wasn't aimed at. Results describe the rewriter and detectors named in each run, at the versions logged with it.
- The judges read 512 tokens at a time. A longer text is scored in chunks and averaged, and under about 75 words their scores are less reliable.
- A Claude rewrite can't be repeated exactly: the API takes no seed. A local model is sent a seed, and how closely it repeats depends on the app. A model at OpenAI, Gemini or OpenRouter is sent a seed and a temperature where it takes them; one that takes no temperature rewrites the same way in every round.
- Whether the rewritten text still reads well is a human judgment. The bench measures rounds, cost and factual damage, not style. A `human_review` column is there for your verdict.
- T5 rewrites are sampled: the same seed, device and settings repeat a run, and different ones won't.

## License

[MIT](LICENSE). The bundled fonts (Unbounded, Onest and Martian Mono) are under the SIL Open Font License; their license files are in `web/fonts/`.

The judges aren't part of this repository. Setup downloads them from their makers at fixed versions: GPTTrace Ettin-150M (CC BY-SA 4.0) and DeBERTa-ConPara (MIT).
