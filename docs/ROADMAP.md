# AI Evade Bench: roadmap

Where the bench is going: more detectors scoring each run, and stronger rewriters behind the same fact lock. The model for this is [RAID](https://raid-bench.xyz), which tests many detectors against many attacks. The bench stays small and local, and keeps two rules:

- **Detectors are free.** Sapling is the one paid service, because it's the detector being tested. Every other detector is an open model that runs on your computer.
- **One detector steers.** Sapling picks what gets rewritten and when to stop. The others are judges: they score and never steer.

## Done

| Step | What |
|---|---|
| Judges | GPTTrace Ettin-150M and DeBERTa-ConPara score the original and every round, on your computer |
| Rewriter choice | `--rewriter` and a picker on the page: the T5 paraphraser on your computer (default), or Claude Opus 5.5, Sonnet 5.5 or Haiku 5.5 in Anthropic's cloud |

## Next (runs on an 8 GB Mac)

| Step | What | Why |
|---|---|---|
| A stronger local rewriter | A small open chat model run with MLX (candidate: Qwen3-4B, 4-bit) as a `--rewriter` option | Stronger than T5, free, and the text stays on your computer |
| Rewriters side by side | A summary view that lines up the same sample across rewriters: rounds, cost, damage and each judge | The point of having more than one rewriter |

## Later (needs about 32 GB of memory)

These don't fit in 8 GB. They're planned for a Mac with 32 GB.

| Step | Candidates | Size, about |
|---|---|---|
| Stronger local rewriters | Qwen3-14B, 4-bit | 9 GB |
| | Qwen3-30B-A3B, 4-bit | 17 GB |
| | DIPPER, the paraphraser used in detector-robustness research | 22 GB |
| More judges | Binoculars and Fast-DetectGPT, which score text with a local language model instead of a trained classifier | depends on the model they run on |
| | GPTTrace 1B, the larger version of a current judge | not measured yet |

The picks and sizes get checked again when the time comes: better open models may be out by then.

## Not planned

- Paid detectors as judges.
- Runs on a timer or schedule. The bench runs when you start it.
