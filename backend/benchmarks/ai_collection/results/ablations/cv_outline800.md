# Out-of-sample fusion check: cv_outline800

63 answerable questions; 5-fold x 20 repeats, stratified by category; config chosen on the train folds by mean mrr@10, scored on the held-out fold only (ties keep production RRF).

| metric | production RRF | tuned (held-out) | paired delta [95% CI] | W/L/T | sign p |
|---|---|---|---|---|---|
| mrr@10 | 0.7587 | 0.8281 | +0.069 [+0.006, +0.139] | 11/7/45 | 0.4807 |
| hit@5 | 0.9048 | 0.9397 | +0.035 [-0.019, +0.098] | 3/1/59 | 0.625 |
| ndcg@10 | 0.7667 | 0.8258 | +0.059 [+0.015, +0.108] | 16/6/41 | 0.0525 |
| fact_cov@5 | 0.8333 | 0.8833 | +0.050 [+0.005, +0.106] | 6/1/56 | 0.125 |

## What the train folds chose

| config | chosen in | share |
|---|---|---|
| weighted 0.4/0.6 | 80/100 | 80% |
| weighted 0.2/0.8 | 16/100 | 16% |
| weighted 0.3/0.7 | 3/100 | 3% |
| weighted 0.5/0.5 | 1/100 | 1% |

## In-sample reference (all 63, the optimistic number)

| config | mrr@10 | hit@5 |
|---|---|---|
| PRODUCTION rrf | 0.7587 | 0.9048 |
| weighted 0.1/0.9 | 0.8095 | 0.9365 |
| weighted 0.2/0.8 | 0.8300 | 0.9365 |
| weighted 0.3/0.7 | 0.8299 | 0.9524 |
| weighted 0.4/0.6 | 0.8320 | 0.9524 |
| weighted 0.5/0.5 | 0.8188 | 0.9524 |
| weighted 0.6/0.4 | 0.7831 | 0.9365 |
| weighted 0.7/0.3 | 0.7563 | 0.9048 |
| weighted 0.8/0.2 | 0.7403 | 0.9048 |
| weighted 0.9/0.1 | 0.7201 | 0.8889 |
| rrf w_dense=0.5 w_sparse=1.0 | 0.7419 | 0.8889 |
| rrf w_dense=1.0 w_sparse=1.5 | 0.7586 | 0.8889 |
| rrf w_dense=1.0 w_sparse=2.0 | 0.7761 | 0.9048 |
| rrf w_dense=2.0 w_sparse=1.0 | 0.7497 | 0.9206 |
