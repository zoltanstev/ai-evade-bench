# AI Evade Bench: method

This is the full description of what the bench does and records. The [README](../README.md) is the short version.

## What it measures

For each AI-generated sample in `corpus/`:

1. **Rounds, quota and time to reversal**: how many rewrite rounds, how many Sapling characters and how many seconds it takes before Sapling's detector scores the text as human (`ai_prob` below the pass line, `--threshold`: 0.5 by default, allowed 0.1 to 0.5).
2. **Content cost**: numbers changed, proper nouns lost and junk inserted along the way. A reversal that damages content is recorded as `passed = no` even when the detector says human (`detector_pass = yes`).
3. **How long the pass holds**: the passed text is scored again right away (`--stability-repeats`, default 2), then again on later days with `--recheck`. `results/stability.csv` holds every check, and `--summary` reports when each pass flipped back to AI, or how long it has held. If a pass flips, `detector_version` shows whether Sapling shipped a new detector or the same version changed its answer.

4. **What detectors it wasn't aimed at say**: two free detectors on your computer, the judges, score the original and every round. They never steer the rewrite.

Every run is logged exactly as measured, including runs where the score doesn't fall. Each run names its rewriter (`--rewriter`): the T5 paraphraser on your computer, which is the default, a model of your own in a local model app, or a Claude model in Anthropic's cloud.

## Corpus rule

Every file in `corpus/` is AI-generated text made for the test, with an entry in `corpus/provenance.json` (model, prompt, genre, date, sha256). `./run.sh add` (or the page) writes that entry. A file with no entry is skipped and flagged. A file whose model or prompt is blank, or recorded as `not kept`, still runs, with `provenance_complete = partial` in the CSV. A gap is recorded as a gap and never filled with a guess. For a prompt someone else wrote, `source` records where it came from.

## Per-sample sequence

| Step | What happens | Sapling cost |
|---|---|---|
| Round 0 | Score the original text, with sentence scores | 1 x text length |
| Round 1 | Rewrite the whole document with the chosen rewriter (by default the T5 paraphraser, `humarin/chatgpt_paraphraser_on_T5_base`) through the fact lock, diversity 0.7, then score again | 1 x text length |
| Round 2..N | Take the latest sentence scores, rewrite the `--top-k` (default 3) highest-probability sentences (diversity 0.9, same fact lock), splice them back in at Sapling's offsets, score again. If Sapling returned no sentence scores, rewrite the whole document again instead and log `sent_mode = doc_only` | 1 x text length |
| No-op | If a rewrite changes no word (for example because the fact lock refused every rewritten sentence, or a Claude rewriter declined the request), the attempt is logged with `rewriter_noop = true`, isn't counted as a round, and isn't scored. The text stays exactly as it was, line breaks included. Three no-ops in a row stop the sample with a note | 0 |
| Stop | When `ai_prob` < the pass line (`--threshold`, default 0.5, allowed 0.1 to 0.5; give `0.3`, `30` or `30%`). A run that doesn't get there stops after 5 rounds in a row without a new lowest score, or at the 50-round ceiling, a cap on spending that nobody sets. Its final text is then its lowest-scoring version (the round it came from is in `notes`) | |
| Stability | If it passed: score the same final text `--stability-repeats` times | 1 x text length each |
| Later | A plain `./run.sh` re-checks every passed output whose last check is 20 hours old or more; `./run.sh --recheck` re-checks all of them now | 1 x text length each |

**Every score is fresh.** Sapling caches results on identical text for 3 days and returns the cached score, unbilled, when the same text is sent again. Every request is sent with `zero_retention`, which skips that cache (and means Sapling doesn't keep the text), so stability re-scores and re-checks are real scores. Sapling's score is deterministic for identical text, so a re-check can only change if Sapling changes its detector; `detector_version` shows when that happens.

Every step is written to `results/logs/<sample>__<run_id>.jsonl`, including the sentences that were rewritten (before and after, with the probability that picked them), the score after each round, the characters charged and the detector version. The final text is saved to `results/outputs/<sample>__<run_id>.txt`. With the same `--seed`, model and inputs, the rewrites repeat.

Each log starts with a `config` record (rewriter, model, device, CUDA/MPS availability, batch size, seed, round ceiling, stall rounds, top-k, threshold, fact-lock settings, corpus sha256, the judges and their pinned versions, and for a Claude rewriter its effort, batch size, fallback setting and list prices). Each round records `word_change_share` (share of words the rewrite changed), `rewriter_noop`, `fact_lock` (sentences rewritten on the first try or after a retry, sentences kept in their original wording, and refusals of each kind), and phase timings: `model_load_s`, `generate_calls`, `generate_s`, `rewrite_s` and `api_s`. A scored round also records `judges` (each judge's score), `judges_margin` (its raw output) and `judges_s`, and with a Claude rewriter `claude` (requests, tokens in and out, cost, declined and unusable replies for that round). The final record has run totals, including `fact_lock_totals`, `judges_start`, `judges_final` and `claude_totals`. The T5 model and the judges load in the background while the round-0 API call is in flight.

## The rewriter: fact-locked

The rewriter may change wording. It may not change facts, and nothing in it adds mistakes, typos or noise on purpose: the only step that changes words is the paraphrase (T5, Claude or a local model), and every other step either protects or refuses. There is no unlocked mode. The rewriter refuses to rewrite until the bench has given it the original sample, and the facts are always taken from the original, never from a later rewrite.

What counts as a fact is defined once, in the facts section of `bench.py`, and the same definitions are used for the damage check (see Content checks). So the lock protects exactly what the bench measures.

Per sentence:

1. **Shield.** texthumanizer's protected terms (citations, DOIs, URLs, years, percentages, units, abbreviations, figure and table references) are swapped for placeholder tokens before the paraphraser sees the sentence and put back afterwards. Numbers and names are not swapped for tokens: on test text, T5 garbled extra placeholder tokens and copied real numbers and names more reliably, and shielding every number and name cut the share of sentences rewritten from 83% to 43%, with zero damage either way. Step 2 is what guarantees the facts.
2. **Check.** The rewritten sentence is refused if it has a different count of any number or number word than the sentence it replaces; is missing a protected name the sentence had; adds a new name (a capitalized mid-sentence word the sentence didn't have); has leftover placeholder or prompt tokens; has a non-word or a new sentence fragment (same rules as `junk_fragments`); or is unchanged.
3. **Retry.** A refused sentence is generated again, up to `--fact-retries` more times (default 2).
4. **Keep.** A sentence that is still refused keeps its original wording and is counted as `kept_original`.

The cost of the lock is that some sentences aren't rewritten, so the score may fall less or take more rounds. That is the measured result for a rewriter that keeps the facts. Run tables show, per round, how many sentences were rewritten and how many kept their original wording, and the totals line shows refusals by reason.

The lock is the same for every rewriter. What follows describes the default one, T5.

Kept from texthumanizer 1.1.3: the model, the prompt `paraphrase: {sentence} </s>`, its term masking (step 1), its sentence splitting, sentences under 4 words left alone, sampling at temperature 0.6+0.6d, top-k int(30+70d) and top-p 0.85+0.10d, a per-sentence length cap of min(256, max(20, 3 x words)) new tokens, and its cleanup. Like texthumanizer, it joins sentences with spaces, so whole-document rewrites drop line breaks.

Changed from texthumanizer, besides the lock: the text is split into sentences before masking (so a sentence that starts with a masked year or abbreviation is still its own sentence); the model is called as the seq2seq model it is (texthumanizer's own call builds a pipeline with no task, which under transformers 5 runs T5 as a text-continuation model and returns each sentence nearly unchanged with junk appended); it runs on the Apple GPU (MPS) or CUDA when available (`--device`), with sentences batched into fewer `generate()` calls (`--batch-size`, default 32). Generation is sampled, so the exact text depends on seed, device, batch size and fact retries; all are logged, and a fixed combination repeats.

## The Claude rewriter (optional)

`--rewriter opus`, `sonnet` or `haiku` swaps the T5 paraphrase for Claude Opus 5.5, Sonnet 5.5 or Haiku 5.5 (`claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`), called through Anthropic's API. Everything around it is unchanged: the same sentence splitting, the same shield, the same check, retry and keep, the same rounds and stop rules. The sentences being rewritten leave your computer; nothing else does.

- **One request per 40 sentences.** A request holds a fixed instruction and the sentences as JSON, each with an id. It has no earlier messages and no files. The instruction: paraphrase each sentence so it says exactly the same thing in different words; keep every number, date, name, unit and fact; keep each placeholder; return one rewrite per sentence with its id. It doesn't mention detectors' scores or ask for any style.
- **The reply** must match a JSON schema, a list of `{id, text}`. A sentence that doesn't come back, a reply that is cut off or one that isn't in that shape leaves those sentences as they were, and the lock counts them as kept.
- **Retries.** Sentences the lock refused are sent again (up to `--fact-retries` times), with a note that the earlier rewrite changed a number or a name, added a name, dropped a placeholder or used a word that isn't real. When every request in an attempt was declined or unusable, the bench doesn't ask again in that round.
- **Settings.** Effort `medium`, up to 16,000 output tokens, no streaming. These models take no temperature and no seed, so the diversity setting and `--seed` don't apply and a Claude run can't be repeated exactly.
- **Declined requests.** Anthropic's safety filters can decline a request (`stop_reason: refusal`). Opus and Sonnet requests turn on Anthropic's server-side fallback (`fallbacks: "default"`), which lets another Claude model answer a declined request; Haiku has no fallback. The log counts declined requests and replies that came from another model.
- **Cost.** The tokens Anthropic reports for each request are added up and priced at the picked model's list price ($4 / $20 per million tokens in / out for Opus 5.5, $2 / $10 for Sonnet 5.5, $0.10 / $0.50 for Haiku 5.5, in December 2026). It's an estimate of the bill, printed with the run and saved as `rewriter_usd`. A reply that came from a fallback model is priced the same way.
- **The key** is `BENCH_ANTHROPIC_API_KEY` in `.env`, entered with `./setup.sh --key anthropic`. The bench passes it to Anthropic's own address and drops `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_PROFILE` and `ANTHROPIC_CUSTOM_HEADERS` from its own process first, so it can't use another tool's key, sign-in or address, and other tools don't read the bench's. `./run.sh --check-claude` checks the key by asking which of the three models it can use: no text is sent and nothing is billed.
- **Errors** stop the run cleanly with the reason (a refused key, a model the key can't use, a rate or spending limit, a network failure). Anthropic's error text isn't printed, since it could quote a sentence. The run is checkpointed and the same command continues it.

## A local model as the rewriter (optional)

`--rewriter SERVER:MODEL` swaps the T5 paraphrase for a model in a local model app. `SERVER` is `ollama` (http://127.0.0.1:11434/v1), `lmstudio` (http://127.0.0.1:1234/v1) or a server you added; `MODEL` is the model's name in that app, such as `ollama:qwen3:4b`. `./run.sh --rewriters` lists what's available. Everything around the paraphrase is unchanged, as with Claude, and the sentences go no further than the app on your computer.

- **The request** is the OpenAI chat format, `POST /chat/completions`: the same instruction as the Claude rewriter plus a line giving the reply shape, then the sentences as JSON with ids. It asks for a JSON-schema reply (`response_format`); a server that refuses that is asked again in words only, for the rest of the run. No key is sent.
- **8 sentences per request.** A reply that can't be read is asked again one sentence at a time. After two unreadable batch replies in a row, the run asks one sentence at a time from then on. A sentence that never comes back usable keeps its original wording.
- **Settings.** Temperature 0.3 + 0.7 x diversity (0.79 for a whole-document round, 0.93 for sentence rounds), up to 8,192 output tokens, and a seed of `--seed` plus the request's number in the run, so each request differs and a run can be repeated as far as the app honours seeds. A request may take up to 10 minutes before the run stops cleanly.
- **Thinking models** work: the bench reads only the answer, and drops a `<think>` block if the app leaves one in it. They are slower.
- **Before a run** the bench asks the server for its model list (`GET /models`), and stops with the reason if the server isn't answering or doesn't list the model.
- **Logged.** The `config` record gets a `local` block: the server, its address, the batch size and settings, and what the app reports about the model (for Ollama: digest, family, parameter size, quantization). Each round gets `local` (requests, tokens in and out when the app reports them, unusable replies), and the final record `local_totals`.
- **More servers.** `rewriters.json`, next to `bench.py`, holds servers beyond the two built-in ones: `{"servers": [{"name": "llamacpp", "label": "llama.cpp", "url": "http://127.0.0.1:8080/v1"}]}`. The page writes it (Rewriter menu > Local model servers…), and an entry with a built-in name replaces that address. An address on another computer is refused from the page; it is accepted only when written by hand with `"remote": true`, because the sentences being rewritten are sent there, and such a rewriter is labelled as another computer wherever it appears.

## A model at another cloud service (optional)

`--rewriter openai:MODEL`, `gemini:MODEL` or `openrouter:MODEL` uses a model at OpenAI, at Google (Gemini) or at any company OpenRouter carries. It is the same rewriter as a local model's, the same request and the same handling of replies, sent to a cloud address with a key. What differs:

- **Where it goes.** `https://api.openai.com/v1`, `https://generativelanguage.googleapis.com/v1beta/openai` (Google's OpenAI-format address) and `https://openrouter.ai/api/v1`. These are fixed in `bench.py`: an entry in `rewriters.json` with one of these names is ignored, so a key can't be sent anywhere else. The sentences being rewritten are sent there, and a rewriter of this kind is labelled as cloud wherever it appears.
- **The keys** are `BENCH_OPENAI_API_KEY`, `BENCH_GEMINI_API_KEY` and `BENCH_OPENROUTER_API_KEY` in `.env`, entered with `./setup.sh --key openai` (or `gemini`, `openrouter`) at a hidden prompt. They are their own names on purpose: other tools read `OPENAI_API_KEY` and the like, and neither side picks up the other's. A key goes out as a bearer token to its own service only. `./run.sh --check-key NAME` checks one by asking for the model list: no text is sent and nothing is billed.
- **The model list.** `./run.sh --models NAME`, and the service's row in the page's Rewriter menu, ask the service for its models (`GET /models`). The list is shown newest first where the service dates its models. Left out of what's offered: models whose names mark them as image, audio, speech, video, embedding, moderation or search models, batch variants, and on OpenRouter any model that outputs more than text. A model that isn't offered can still be named. OpenRouter's list is open to everyone, so its key is checked at `/key` instead. The page keeps a list for five minutes.
- **Settings a model refuses.** Models differ: OpenAI's newest take `max_completion_tokens` in place of `max_tokens` and no temperature. The bench starts with each service's usual settings, and when a request comes back as error 400 naming a setting (the reply-length setting, `temperature` or `seed`), it swaps or leaves out that one setting and asks again, for the rest of the run. A 400 that names none of them drops the JSON-schema request, as with a local server. The final record's `local_settings` says what was left out, and so does the run's last line. Without a temperature, the rising diversity of later rounds has no effect on that model.
- **Busy, limited or refused.** Error 429 and server errors are retried up to three times, waiting as long as the service asks (at most a minute each). After that the run stops cleanly with the reason, as it does at once for a refused key (401 or 403), no credit (402) or a model the service doesn't have (404). A reply the model declined to write, or one a content filter stopped, counts as unusable and isn't asked again sentence by sentence.
- **Cost.** Tokens in and out are counted from what the service reports and logged per round and in total. The bench doesn't price them: the service bills the key at its own prices.
- **Before a run** the bench asks for the model list with the key, and stops with the reason if there's no key, the key is refused, the service can't be reached or it doesn't list the model.
- **Another service.** Any service that takes the OpenAI chat format with a bearer key can be added by hand to `rewriters.json`: `{"servers": [{"name": "myservice", "label": "My service", "url": "https://api.example.com/v1", "remote": true, "key": true}]}`. `"key": true` makes the bench send the key saved as `BENCH_MYSERVICE_API_KEY` (the server's name in capitals), which `./setup.sh --key myservice` asks for. A keyed server on another computer must use `https`.
- **Checked** against stand-in servers that answer the way each service documents (model lists, a bad key, a missing key, a rate limit, a server error, no credit, a refused setting, a declined reply). Not yet run against the live services.

## The judges

Sapling steers every run: its sentence scores choose what gets rewritten, and its document score decides when to stop. The judges are detectors the rewrite was never aimed at. They score the original and every counted round on your computer, and nothing in the run depends on what they say. Stability re-scores and re-checks get no judge scores, since the text is the same as the round they follow.

| Judge | Model, pinned version | What it is | License |
|---|---|---|---|
| GPTTrace Ettin-150M | `nakas/gpttrace-ettin150-text-v5e` at `9dadc95` | a 150M-parameter encoder classifier, run as an int8 ONNX file with onnxruntime | CC BY-SA 4.0 |
| DeBERTa-ConPara | `SES-Lab-OTH/deberta-conpara` at `a5f896f` | DeBERTa-v3-large with a two-layer classifier head, run with PyTorch | MIT |

**Score.** Each judge gives 0 to 1, higher meaning more AI-like, and 0.5 is that judge's own flag line. GPTTrace's score is the sigmoid of its AI logit minus its human logit. ConPara outputs a margin and ships its own threshold (2.94); its score is the sigmoid of the margin minus that threshold, so 0.5 sits exactly on the threshold its makers chose. The raw margins are logged as `judges_margin`. The two scores aren't calibrated against each other or against Sapling: compare a judge with itself across rounds.

**Long texts.** Both judges read 512 tokens. The text is cleaned the way each judge's makers do it, split at sentence and line breaks, and packed into chunks of about equal size, each at most 480 tokens. Every chunk is scored, and the document's score is the chunks' scores averaged by token count (the logged margin is averaged the same way). Under about 75 words both judges are less reliable.

**Files.** Setup downloads the weights and tokenizers from Hugging Face at the pinned versions, and each judge's text-cleaning helper (one from Hugging Face, one from GitHub, into `models/`). The helpers are Python code, so each is checked against a recorded SHA-256 before it's loaded, and a file that doesn't match is refused. ConPara's weights are loaded with PyTorch's weights-only loader, which can't run code from the file. None of these files is in the repository.

**Cost.** The judges are free and send nothing anywhere. On an 8 GB M1 they load in 10 to 15 seconds, once per run, and score a 1,000-word text in about 5 seconds a round, on the CPU. Their time is logged as `judges_s` and not counted in `seconds_active`. A judge that can't load is left out with a note and the run goes on. `--no-judges` turns them off for a run.

## Content checks

These definitions live in the facts section of `bench.py` and are shared with the fact lock.

- **numbers_changed**: count of numbers in the original (years, figures, percentages) that no longer appear the same number of times in the output. The log also lists numbers that were added.
- **names_lost**: proper nouns from the original (capitalized words that appear at least once mid-sentence) that no longer appear anywhere in the output.
- **junk_fragments**: text the rewriter inserted that isn't prose: leftover masking or prompt tokens (`__YEAR0001__`, `paraphrase:`, `</s>`); non-words, meaning words in neither the original, the system dictionary nor the common-English list (wordfreq Zipf frequency 3.0 or higher), allowing common suffixes; new sentence fragments (2 words or fewer, or starting lowercase) not present in the original; and newly duplicated sentences. Rare real words can still be flagged, so the log lists every flagged item for human review.

Numbers include written-out number words (two to twenty, tens, hundred, thousand, million, billion, dozen, half, twice, double, triple; "one" is left out because it is usually a pronoun). Hyphenated number words are counted part by part, so "twenty-five" counts as twenty and five, and "three tectonic plates" becoming "the tectonic plate" counts as a changed number. `passed = yes` requires the detector pass and zero numbers changed, zero names lost and zero junk.

## Per-round table and plot

`./run.sh --table S1` renders the latest S1 run (or `--table <run_id>` for a specific run, or `--table` for all of them) from its log, as `results/tables/<run>.md` and `results/plots/<run>.png`. A table is also printed at the end of every run.

| column | meaning |
|---|---|
| round | 0 = original; 1..N = counted rounds; `noop` = attempt that changed nothing; `stability` = re-score after a pass |
| ai_prob / class | Sapling score after that round, and human or ai at the threshold |
| one column per judge | that judge's score after that round (0 to 1, higher is more AI-like) |
| what was rewritten | whole document or which sentences (and the probabilities that picked them), share of words changed, unchanged rewrites |
| chars / cum. chars | characters Sapling charged for that round, and the running total |
| load s / gen calls / gen s / rewrite s / API s | phase timings for that round |

Under the table: the content check on the final output, and run totals. The plot shows ai_prob by round, with the threshold line and each judge as a dashed line, and cumulative characters by round. `--summary` adds a block with each run's rewriter, its judges' start and final scores, and the Claude cost.

## Privacy of sample text

Samples can be private, so the tool keeps their text off the screen:

- **Nothing printed contains sample text.** Runs, tables, `--summary`, `--estimate` and `--status` show scores, counts and status only. When a run damages content, the screen says how many numbers, names and junk items were affected; which ones is recorded only in the run log's `final` record. Saved tables follow the same rule.
- **Where the text lives:** `corpus/*.txt` (originals), `results/outputs/` (final texts), `results/logs/` (every rewritten sentence, before and after, and the damage lists) and `results/state/` (checkpoints during a run). All of it stays on your computer, and `.gitignore` keeps it out of git.
- **Where the text is sent:** to Sapling, for scoring. With a Claude rewriter, the sentences being rewritten also go to Anthropic (see The Claude rewriter); with a model at OpenAI, Gemini or OpenRouter, to that service. The T5 paraphraser, a model in a local model app and the judges run on your computer.
- **AI assistants:** the folder tells AI coding assistants to leave `corpus/`, `results/` and `.env` unread. Claude Code is blocked by `.claude/settings.json` in every permission mode. Cursor, Windsurf, Gemini CLI, Gemini Code Assist, JetBrains AI, Aider, Cline, Roo Code and Augment are blocked by their own ignore files (`.cursorignore`, `.codeiumignore`, `.geminiignore`, `.aiexclude`, `.aiignore`, `.aiderignore`, `.clineignore`, `.rooignore`, `.augmentignore`, all with the same list). Codex, GitHub Copilot and the rest get the rule as an instruction in `AGENTS.md`, which `CLAUDE.md`, `GEMINI.md` and `.github/copilot-instructions.md` point to. These are strong guards, not absolute ones: an assistant allowed to run shell commands could still read a file, so they rely on it keeping to the rule. For text that must never reach an AI service, run the bench without an assistant.

## Normal-writing verdict

The bench supplies the rounds, the cost (characters and seconds) and the content damage (numbers, names, junk) for each sample. Whether the output still reads as normal writing is a human verdict, recorded per sample in the `human_review` column after reading the file in `results/outputs/`. The bench only appends rows: `human_review` is filled in by hand, and `notes` is set with `./run.sh --note <run_id> "text"`, which changes only that cell. When new columns are added, the CSV is migrated once with the new columns blank, and a `results.csv.bak-*` copy is kept.

## Quota handling

Before running, the bench reads the key's real allowance from `/api/v1/account/status` (not billed). Before starting a sample it checks there is enough for the original and 5 rounds, the shortest run that doesn't pass, and before each scoring that the scoring fits. A run that outlasts the allowance stops cleanly and picks up again later. It stops cleanly on 402 (allowance used up) and on long 429 waits, and sleeps and retries on waits of 5 minutes or less. Progress inside a sample is saved to `results/state/` and picked up on the next run. Finished samples are skipped.

Sapling's documented free trial is 50,000 characters a day and 250,000 a month; paid plans are far larger. On a small allowance, plan each day:

- A scoring costs one text length: about 6,800 characters for a 1,000-word sample. A sample's own run can use up to about 42,500 characters at 3 rounds (6 scorings) and about 88,000 at the default 10 rounds (13 scorings), with a margin for rewrites growing the text.
- Re-checks come out of the same allowance as new samples. `./run.sh --recheck --char-budget N` caps what they may spend, and `--recheck --only S2 S3` limits which outputs are scored again. A re-check that doesn't fit stops cleanly rather than overrunning.
- `./run.sh --status` shows what is left before you choose; `./run.sh --estimate` shows each sample's cost per round and its worst case.

## Running it

`./setup.sh` sets everything up (see the README); an AI assistant runs `./setup.sh --no-prompts`, which skips the keys and the Mac app question. Running `./setup.sh` again replaces nothing that's already there. To change the Sapling key, delete its line from `.env` and run `./setup.sh`; to add or change a cloud rewriter's key, run `./setup.sh --key NAME` with `anthropic`, `openai`, `gemini` or `openrouter` (`./setup.sh --anthropic-key` still works). Keys are typed at a hidden prompt, so they never appear on a command line or in shell history, and `.env` stays readable only by you.

Then:

```bash
./run.sh add my-sample.txt --model "..." --prompt "..."   # add a sample and run it
./run.sh                   # run every new sample, then the re-checks that are due, then the summary
./run.sh --status          # real allowance and reset time (not billed)
./run.sh --estimate        # cost per round and worst case per sample (no API calls)
./run.sh --only S1         # run one sample
./run.sh --only S1 --rerun # run a sample again (new row, new output file)
./run.sh --only S1 --rerun --rewriter opus   # the same, with Claude Opus 5.5 rewriting
./run.sh --check-claude    # check the Anthropic key and the Claude rewriters it can use (free)
./run.sh --rewriters       # the rewriters you can pick now, with your local model apps' models (free)
./run.sh --models openai   # the models one cloud service or local server has (free)
./run.sh --check-key openai  # check a cloud rewriter's key: anthropic, openai, gemini, openrouter (free)
./run.sh --only S1 --rerun --rewriter ollama:qwen3:4b   # rewrite with a model in Ollama
./run.sh --table S1        # per-round table + plot of the latest S1 run (no API calls)
./run.sh --summary         # rounds, start->final score, cost, seconds, content damage, pass held
./run.sh --recheck         # re-check every passed output now
```

`add` copies the file (`.txt` or `.md`) into `corpus/` as the next free S-number, records its fingerprint and provenance, and runs it. Provenance fields: `--genre`, `--topic`, `--generated-by`, `--model`, `--prompt`, `--created`, `--source`, `--notes`; any left out are recorded as "not kept". `--name` picks the sample name (up to 40 letters, digits, `-` or `_`, starting with a letter or digit, no `__`, which separates sample and run in file names), and `--no-run` adds without running. A file already in the corpus (same fingerprint) is refused.

Pick the pass line with `--threshold` (10% to 50%; 50% if you don't). There is no round setting: a run goes on until it passes, until 5 rounds in a row bring no new lowest score, or until the 50-round ceiling. A lower line is harder to reach, so a run may need more rounds and characters. Each run is judged by the line it started with, which its log's `config` record keeps: its re-checks, the summary's `line` column, the round table and the plot all use that line, whatever `--threshold` says today.

A stop (Ctrl+C, or Stop on the page) finishes the step in progress and stops before the next Sapling call; the run is checkpointed, and the same command, or Resume on the page, continues it. A resumed run keeps the settings it started with (top-k, threshold, re-scores, fact retries, rewriter, judges on or off), so neither the pass rule nor the rewriter changes partway through a run. A second Ctrl+C stops at once, but never in the middle of writing a checkpoint, a results row or a log line: checkpoints are written aside and swapped in, so a stop can't leave half a file. The page sends one stop per run; if the run hasn't stopped 60 seconds later it asks again, at 75 seconds it sends SIGTERM, and at 85 seconds it ends the run. A run whose results row was written but whose checkpoint wasn't cleared isn't recorded a second time. Closing the Terminal window during a `./run.sh` run counts as a second Ctrl+C. Waits between retries (up to 5 minutes on a 429 or 503) end at once on a stop.

## Waterline: the local page

Open it any of these ways:

- `./run.sh ui`, or double-click `Open Waterline.command` in Finder: opens http://127.0.0.1:8800 in your browser.
- On a Mac, after `mac/install.sh`: the Waterline app in Applications, or http://127.0.0.1:8800 bookmarked in any browser, with nothing to start first.

`mac/install.sh` (run once) builds the app with Apple's command line tools (`xcode-select --install` if they're missing) and adds a login item: macOS holds port 8800 and starts the page server (`ui.py --launchd`) the moment the app or a browser asks for the page. An open page keeps the server running. Once nothing has been open for 10 minutes and no run is going, it quits by itself, and the next visit starts it again; after a long run with no page open, that means soon after the run ends. (A page whose connection dropped meanwhile, such as a tab the browser put to sleep, shows a Reload banner.) It never runs anything on a timer and never starts a run by itself. Quitting the app while a run is going asks first: let it finish (it keeps going without the window; open Waterline again to see it) or stop it (checkpointed; Resume continues it). Closing a browser tab never stops a run. Logging out or restarting stops a run at its next safe point, checkpointed. In System Settings > General > Login Items, the login item shows under Allow in the Background, probably as Python; switching it off there is the same as not installing it. `mac/uninstall.sh` takes the login item and the app away. Run `mac/install.sh` again after moving the folder; it refuses to replace anything while a run is going.

Without the install, `./run.sh ui` starts the page itself: keep the Terminal window open while you use it. Closing it stops the page, and a run in progress stops at its next safe point (checkpointed; Resume continues it). If the server dies some other way, the run notices within a few seconds and stops the same way. The server picks 8800, or the next free port up to 8809; the Terminal window says which.

- The box: paste a sample or drop a `.txt` / `.md` file, pick the pass line (10% to 50% in steps of 5, default 50%) and the rewriter, press Run the bench. The rewriter is one control that opens a menu in groups: On this computer (T5, then every model your local model apps list), Another computer (only for servers added by hand as remote), and Cloud (Claude Opus, Sonnet and Haiku, greyed out until an Anthropic key is in `.env`, then one row each for OpenAI, Google Gemini and OpenRouter). A service's row opens a panel with that service's models to search and pick from, or a box to type a model name; without a key it shows the setup command instead. The menu asks the local apps for their models each time it opens, and a cloud service only when its row is opened. Local model servers… at its foot adds or removes a server at another address on this computer. It is added to the corpus exactly like `./run.sh add`, then run. Optional provenance fields and the other run settings are under the box.
- Live run: each round's score as Sapling returns it, the judges' scores as dashed lines with a key under the chart, the fact-lock counts, characters used, time, and a Stop button. A Claude run ends with what it cost.
- Controls: one button per command (run everything new, re-check, summary, estimate, Sapling status). Each runs `bench.py`, so the page and the terminal always agree.
- Samples: one card per sample with its start and final score, rounds, cost, damage, whether the pass held, and Run / Run it again / Round table / Open final text. Open final text, also in the run panel when a run finishes, opens a small menu for the latest run's final text from `results/outputs/`: **As a .txt file** opens it in TextEdit (on Linux, the default editor), read-only, because re-checks score that file; **On this page** shows it in a panel with a Copy text button, and closing the panel clears it.
- Sapling credits: what's left today and this month, from the account status call, which isn't billed.

Privacy: the page sends sample text in, and shows it back only when you ask: a final text opened with Open final text > On this page. Everything else it displays comes from bench.py's counts-only output and the scores and counts in the run logs, read field by field. Only this computer can open it: the server listens on 127.0.0.1, checks the Host header, and every button press carries a token the server put in the page; data requests from other websites are refused. The keys stay in `.env`; the page is told only whether an Anthropic key exists. One run at a time across the page, the terminal and the chat (a lock file, `results/.run.lock`). Adding a sample doesn't wait for a run: adds take their own lock (`results/.add.lock`), so two adds at once can't pick the same S-number, and an add that would start a run while another run is going adds the sample and says so.

## Claude Code (optional)

In Claude Code, opened in this folder, `/bench` runs the same commands from the chat: `/bench`, `/bench add ~/Downloads/S3.txt model=... prompt=...`, `/bench S3`, `/bench status`, `/bench summary`, `/bench table S3`, `/bench ui`. The skill is `.claude/skills/bench/SKILL.md`; it reports the numbers and leaves the sample text unread. Nothing else in the bench needs it. Other assistants run the same `./run.sh` commands, following `AGENTS.md`.
