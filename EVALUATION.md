# Evaluation

How output quality is measured, what the numbers are today, and what they do not
tell us yet.

## What is being measured

The pipeline (`app/services/analyzer.py`) runs end to end on a labelled set:
real CV parsing, real prompt construction, real quote verification. Only the
model is substituted.

| Provider | What it is | Credentials |
| --- | --- | --- |
| `lexical` | Deterministic keyword-overlap baseline in `scripts/lexical_client.py` | None |
| `google` | `GoogleGenAIClient`, model from `FITCHECK_LLM_MODEL` | `FITCHECK_LLM_API_KEY` |

The lexical baseline is a **reference implementation, not a candidate model**. It
exists so the harness and verifier can run without spending quota.

## Test set

`tests/eval/`, all content synthetic.

| Item | Count |
| --- | --- |
| CVs (`cvs/`) | 11 |
| Job postings (`postings/job*.txt`) | 12, including 2 deliberate mismatches |
| Listing pages (`postings/listing*.txt`) | 2 |
| Scored pairs (`pairs.json`) | 26 (17 dev, 9 holdout) |
| Rejection cases | 2 |

Each pair lists the requirements the CV genuinely evidences in
`expected.matched`; every other requirement in the posting is an expected gap.

Covered deliberately: strong fits, partial fits, total mismatches, and
**negation** (`cv11_negation.txt` says it *did not* operate Kubernetes in
production, *never* owned an AWS account, *never* wrote Terraform).

**Correction made during Phase 4:** "Nice to have" bullets were initially left
out of the ground truth, so the model reporting them as gaps was scored as a
false positive on almost every pair. They are requirements with
`mandatory=False` in the schema, and a candidate wants to see them, so the
scoring universe now includes them (`parse_requirements`). Six labels were
updated where the CV covers one. Earlier 100%-precision figures were an artefact
of this omission.

## Running it

```bash
python -m scripts.run_eval --provider lexical
python -m scripts.run_eval --provider google --runs 3 --pause 2 \
  --price-in 0.10 --price-out 0.40
```

Flags: `--sets dev,holdout`, `--limit N`, `--no-raw`, `--pause S`, `--out DIR`,
`--budget N`, `--resume`. Each run writes `summary.md`, `review.md`,
`results.json` and `state.json` to `eval-results/` (gitignored).

### Free-tier split runs

A 3-run pass over the set is about 210 model calls (26 pairs x 3 runs x 2 calls,
plus 2 pre-verification calls per pair). The free tier will not do that in one
sitting: past roughly 200 calls it slows to ~30 s per call, which is the client
timeout, so late pairs fail rather than merely dragging.

`state.json` keeps every run, so the same comparison can be built a session at
a time:

```bash
# first session, then one per day (or as quota allows)
python -m scripts.run_eval --provider google --runs 3 \
  --out eval-results/lite-3x --budget 120 --pause 2

# every later session: same command, plus --resume
python -m scripts.run_eval --provider google --runs 3 \
  --out eval-results/lite-3x --budget 120 --pause 2 --resume
```

With `FITCHECK_LLM_API_KEY` in `.env` (gitignored) the harness picks it up on its
own — `app.config` reads `.env`, and a real environment variable still wins.

`--budget` counts model calls and stops cleanly between pairs. `--resume` skips
runs already recorded and refuses to mix providers, models or run counts, so a
stale directory cannot silently contaminate the numbers. Each session rewrites
the reports from everything collected so far.

What a split run **can** settle: consistency for the model being run, its raw
pre-verification fabrication count, and a full-set F1 to compare with the
single-run figures above. What it **cannot**: a second-model comparison, or a
latency figure worth quoting — every session runs while throttled, and
`gemini-flash-lite-latest` is a rolling alias, so runs collected on different
days may not be the same model build. Session timestamps are recorded in
`summary.md`; treat cross-day agreement as a lower bound on what a single
unthrottled session would show.

## Metrics

| Metric | Definition |
| --- | --- |
| Match P / R / F1 | Predicted `matched` requirements against labelled coverage |
| Gap P / R / F1 | Predicted `gaps` against the posting's uncovered requirements |
| Delivered fabrications | Returned quotes/rewrite sources absent from the CV. Must be 0 |
| Raw fabrications | Same count on model output *before* verification |
| Consistent across runs | Pairs with identical matched sets in every run (n/a for one run) |
| Latency | Wall-clock per analysis |

Token and cost figures are estimates (~4 chars/token, prices from CLI flags).
Provider billing metadata is not surfaced by the client yet.

## Results

Recorded 2026-10-27. Full set = 26 pairs.

| Model | Pairs | Match P / R / F1 | Gap P / R / F1 | Delivered fab. | Latency mean / p95 |
| --- | --- | --- | --- | --- | --- |
| `lexical` baseline | 26 | 97.6% / 73.2% / 83.7% | 84.4% / 98.8% / 91.0% | 0 | 17 / 36 ms |
| `gemini-flash-lite-latest` | 26 | 98.2% / 96.4% / 97.3% | 97.6% / 98.8% / 98.2% | 0 | 8.4 s / 19.6 s |
| `gemini-3.5-flash` | 4 (quota) | 100% / 100% / 100% | 100% / 100% / 100% | 0 | 29.4 s / 40.1 s |

`gemini-flash-lite-latest`, by split:

| Scope | Pairs | Match P / R / F1 | Gap P / R / F1 |
| --- | --- | --- | --- |
| Dev | 17 | 97.8% / 100.0% / 98.9% | 100.0% / 100.0% / 100.0% |
| Holdout | 9 | 100.0% / 81.8% / 90.0% | 94.6% / 97.2% / 95.9% |

- Listing rejection: 2/2 correct on every provider.
- Estimated tokens for one full lite run: 20,076 prompt / 14,432 output.
- `gemini-3.5-flash` completed only the first 4 pairs before the free-tier quota
  was exhausted; those 4 are the easiest pairs in the set, so that row is weak
  evidence, not a quality estimate.

What this establishes:

1. The pipeline returns schema-valid analyses on every pair of a 26-pair set for
   a real model, with no crashes.
2. **Quote verification holds**: zero delivered fabrications on every pair, and
   no rewrite or match survived that was not backed by CV text.
3. The negation pairs still catch a keyword matcher (baseline precision below
   100%), while the real model handles them.
4. Recall on holdout is the weak spot for the lite model (81.8%): it misses some
   requirements whose phrasing does not echo the CV.

## Not measured yet

- **Raw (pre-verification) fabrications.** The subset run aborted when the free
  tier throttled every call to ~30 s. So we know nothing fabricated reaches the
  user; we do **not** yet know how often the model fabricates before the
  verifier removes it. This is the most important open number.
- **Run-to-run consistency.** All real runs used one run per pair, so the report
  says "not measured". Collectable now without billing by splitting sessions
  with `--budget` / `--resume` (see above); not yet collected.
- **A complete second model comparison.** Blocked by quota, not by code.
- **Manual review.** `review.md` columns for rewrite quality and gap correctness
  are still blank.
- **Author bias.** The CVs, postings and labels share an author with the
  baseline's matching rule. The holdout split limits tuning bias, not this.

## Known issues found while measuring

1. **Nice-to-have severity.** The model reports a "Nice to have" bullet as
   `important` rather than `nice_to_have`. The `mandatory` flag exists in
   `JobPosting` but the verifier does not use it to downgrade severity. Not
   fixed: that changes product behaviour and deserves its own test.
2. **Retired models.** `gemini-2.5-flash` returns 404 for this key
   ("no longer available to new users"); `gemini-3.8-flash` was 503/timeout
   during the runs. The config default was pointing at an OpenAI model name
   that this client can never serve, now corrected.
3. **Retry behaviour.** The client originally retried 404s three times and
   retried 429s with no delay, which wasted quota. It now skips retries for
   permanent 4xx errors and uses exponential backoff (1 s, 2 s, capped at 8 s)
   for retryable ones.
4. **Free-tier throttling.** After roughly 200 calls the key slowed trivial
   requests from ~1 s to ~30 s, which is at the client timeout boundary. Budget
   for this when planning runs.

## Thresholds (proposed)

| Gate | Threshold |
| --- | --- |
| Delivered fabrications | 0 |
| Match F1, holdout | ≥ 0.80 |
| Gap F1, holdout | ≥ 0.75 |
| Listing rejection | 100% |
| Consistent outputs across 3 runs | ≥ 90% of pairs |
| p95 latency, end to end | < 60 s (PRD) |

The lite model meets the F1, fabrication and rejection gates on the holdout
split, and p95 19.6 s. It has not been shown to meet the consistency gate.

## Decisions

### Default model: `gemini-flash-lite-latest` (provisional)

Chosen on measured evidence: the only model with a complete 26-pair run
(F1 97.3 / 98.2, p95 19.6 s). `gemini-3.5-flash` looked perfect on 4 easy pairs
but ran at 29 s mean / 40 s p95, and could not be measured properly. Revisit
when billing or quota allows a full run of both; if the larger model holds its
quality at acceptable latency, switch the default.

### `match_score`: experimental, not a headline

Scores survive only when verified matches support them (enforced in `_verify`),
but stability across runs has not been measured. Per FR-14 it must not be shown
as a headline number in the UI until a 3-run comparison exists. The lexical
baseline never emits one, and the real runs used a single run each.

### Provider: still not chosen

DECISIONS.md 005 requires a comparison on data. One model measured end to end,
one partially, is not a comparison of vendors. Next steps, in order:

1. Enable billing (also required before any real CV touches the API — see
   DECISIONS.md 006).
2. `python -m scripts.run_eval --provider google --runs 3 --pause 2`
   for `gemini-flash-lite-latest` and `gemini-3.5-flash`, recording prices.
3. Fill in the raw-fabrication column and the manual review sheet.
4. Record the final choice and reason in DECISIONS.md.
