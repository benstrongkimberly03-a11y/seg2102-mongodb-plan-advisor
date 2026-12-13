# Selectivity-aware plan advisor (Group 58 extension)

MongoDB chooses a plan by racing candidate index plans ("first past the post").
The race never tries a collection scan when an index exists, so it misses every
case where a scan would be faster. In our reproduction this happened in
66 / 997 / 1,562 of the 2,500 cells (cover / both / single).

The advisor picks the plan before the query runs, then forces it with `hint()`:

1. **Estimate selectivity.** One random `$sample` of the collection (default 1,000
   documents). For each query, the share of sampled documents inside the
   `a` range and the `b` range gives `sel_a` and `sel_b`.
2. **Predict the cost of each plan.** A linear model per plan, fitted on a few
   calibration queries (default 50) whose forced-plan times were measured:
   - index on a field: `w1·sel_field + w2·sel_a·sel_b + w3`
   - covering index: `w1·sel_a + w2·sel_a·sel_b + w3`
   - collection scan: `w1·sel_a·sel_b + w2`
3. **Choose** the plan with the lowest predicted time and run the query with
   `hint()` (`aIdx`, `bIdx`, `coverIdx` or `{$natural: 1}`).

A simpler **threshold rule** (no calibration) is included for the ablation: use
the index with the narrowest range; scan the collection if that range selects
more than `T` of the documents.

## Files

| File | What it does | Needs MongoDB |
|---|---|---|
| `advisor.py` | The advisor: sampling estimator, cost model, decision rules, `run_with_advice()` | for live use |
| `offline_eval.py` | Evaluates the advisor on the saved baseline grids (`results/cover`, `both`, `single`) and runs the ablation | No |
| `live_eval.py` | Runs the advisor against MongoDB 7.0: forced-plan times, MongoDB's choice, advisor's choice, wall-clock time and advice overhead | Yes |
| `cache_concurrency.py` | Plan cache on vs cleared, and 1–8 concurrent clients: throughput, p50/p95 latency | Yes |
| `ext_bench.py` | Normal and zipfian data (authors' generators) and a 1M-document dataset | Yes |
| `bench_common.py` | Shared helpers for the live scripts | — |
| `analysis.ipynb` | Collects every result into tables and charts | No |
| `run_all.ps1` | Runs all of the above in order on Windows, with a transcript | Yes |

The live scripts use their own databases (`advisor_dev`, `advisor_ext`), never `experiment0`.

## How to run (Windows, from the repository folder)

```powershell
# 1. offline evaluation only (about 1 minute, no MongoDB needed)
.\venv\Scripts\python.exe advisor\offline_eval.py

# 2. everything, in order (about 45 minutes; MongoDB 7.0 must be running)
powershell -ExecutionPolicy Bypass -File advisor\run_all.ps1

# 3. the notebook
.\venv\Scripts\pip install notebook
.\venv\Scripts\jupyter notebook advisor\analysis.ipynb      # then Run > Run All Cells
```

## How the offline evaluation avoids leaking the answer

- Selectivity comes from a random sample, not from the true counts.
- The cost model for query set *k* is fitted on calibration cells of query set *k+1*,
  so it never sees the times of the queries it decides on.
- Accuracy and impact factor are computed exactly as in `processing/analyze_result.py`
  (same averaging order, majority vote and tie rule). Re-computing MongoDB's own
  choices this way gives 75.36% / 59.88% / 37.52%, identical to the baseline.
- Each configuration is run with 5 random seeds; the mean and standard deviation are reported.
