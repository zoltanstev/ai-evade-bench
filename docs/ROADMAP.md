# AI Evade Bench: roadmap

Where the bench is going: more detectors scoring each run, and stronger rewriters behind the same fact lock. The model for this is [RAID](https://raid-bench.xyz), which tests many detectors against many attacks. The bench stays small and local, and keeps two rules:

- **Detectors are free.** Sapling is the one paid service, because it's the detector being tested. Every other detector is an open model that runs on your computer.
- **One detector steers.** Sapling picks what gets rewritten and when to stop. The others are judges: they score and never steer.

## Done

| Step | What |
|---|---|
| Judges | GPTTrace Ettin-150M and DeBERTa-ConPara score the original and every round, on your computer |
| Rewriter choice | `--rewriter` and a menu on the page: the T5 paraphraser on your computer (default), or Claude Opus 5.5, Sonnet 5.5 or Haiku 5.5 in Anthropic's cloud |
| Your own local model | Any model in Ollama, LM Studio or another app that answers the OpenAI chat format can be the rewriter, with nothing more leaving your computer |
| Other cloud models | A model at OpenAI, Google Gemini or OpenRouter can be the rewriter, each with its own key; another service in the same format can be added by hand |

## Next (runs on an 8 GB Mac)

| Step | What | Why |
|---|---|---|
| Local models, measured | Runs with a small local model (candidate: Qwen3-4B) on real samples, and a run with LM Studio | The option is built and checked against Ollama, but not yet used on real samples |
| Cloud models, run live | A run with a real key at OpenAI, at Google Gemini and through OpenRouter | The option is built and checked against stand-in servers, but not yet against the live services |
| Rewriters side by side | A summary view that lines up the same sample across rewriters: rounds, cost, damage and each judge | The point of having more than one rewriter |

## Later (needs about 32 GB of memory)

These don't fit in 8 GB. They're planned for a Mac with 32 GB.

| Step | Candidates | Size, about |
|---|---|---|
| Stronger local rewriters, through a local model app (nothing to build) | Qwen3-14B, 4-bit | 9 GB |
| | Qwen3-30B-A3B, 4-bit | 17 GB |
| A research paraphraser (needs its own support: it isn't a chat model) | DIPPER, the paraphraser used in detector-robustness research | 22 GB |
| More judges | Binoculars and Fast-DetectGPT, which score text with a local language model instead of a trained classifier | depends on the model they run on |
| | GPTTrace 1B, the larger version of a current judge | not measured yet |

The picks and sizes get checked again when the time comes: better open models may be out by then.

## Not planned

- Paid detectors as judges.
- Runs on a timer or schedule. The bench runs when you start it.
