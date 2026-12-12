# Example: Harbor Point

`sample.txt` is a made-up 145-word paragraph about a fictional town, written for testing. It was
run once against the live Sapling API on 12 December 2026, through the Waterline page, with
`--max-rounds 3` and every other setting at its default (top-k 3, threshold 0.5, 2 stability
re-scores, 2 fact retries, seed 0).

| Round | What the bench did | Sapling AI score | Characters billed (running total) |
|---|---|---|---|
| 0 | scored the original | 72.6% (AI) | 819 |
| 1 | paraphrased the whole text: 11 sentences rewritten, 55% of words changed | 77.5% (AI) | 1,784 |
| 2 | paraphrased the 3 sentences Sapling rated most AI-like: 19% of words changed | 28.5% (human) | 2,679 |
| check 1 | scored the same final text again | 28.5% | 3,574 |
| check 2 | and once more | 28.5% | 4,469 |

Result: passed in 2 rounds and 20.5 seconds, using 4,469 characters. The fact lock kept every
number and name: 0 numbers changed, 0 names lost, 0 junk fragments.

The first rewrite made the score worse; the targeted second round is what brought it under 50%.
Short texts like this one cost little to test, which is why it's a good first run.

## Run it yourself

```bash
./run.sh add examples/harbor-point/sample.txt --name harbor-point --source "AI Evade Bench example" --max-rounds 3
```

Expect it to cost about 4,500 Sapling characters. Your numbers can differ: rewrites are sampled
(the seed, device and batch size all matter), and Sapling can update its detector at any time
(each run logs the detector version).
