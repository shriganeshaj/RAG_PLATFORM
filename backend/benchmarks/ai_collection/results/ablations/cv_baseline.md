# Out-of-sample fusion check: cv_baseline

63 answerable questions; 5-fold x 20 repeats, stratified by category; config chosen on the train folds by mean mrr@10, scored on the held-out fold only (ties keep production RRF).

| metric | production RRF | tuned (held-out) | paired delta [95% CI] | W/L/T | sign p |
|---|---|---|---|---|---|
| mrr@10 | 0.6884 | 0.7888 | +0.100 [+0.030, +0.175] | 20/9/34 | 0.0614 |
| hit@5 | 0.8571 | 0.9056 | +0.048 [+0.001, +0.112] | 4/0/59 | 0.125 |
| ndcg@10 | 0.7105 | 0.7902 | **+0.080 [+0.032, +0.130]** | 23/9/31 | 0.0201 |
| fact_cov@5 | 0.7857 | 0.8262 | +0.041 [+0.008, +0.087] | 5/0/58 | 0.0625 |

## What the train folds chose

| config | chosen in | share |
|---|---|---|
| weighted 0.3/0.7 | 79/100 | 79% |
| weighted 0.4/0.6 | 19/100 | 19% |
| weighted 0.1/0.9 | 2/100 | 2% |

## In-sample reference (all 63, the optimistic number)

| config | mrr@10 | hit@5 |
|---|---|---|
| PRODUCTION rrf | 0.6884 | 0.8571 |
| weighted 0.1/0.9 | 0.7793 | 0.9048 |
| weighted 0.2/0.8 | 0.7732 | 0.9048 |
| weighted 0.3/0.7 | 0.7990 | 0.9048 |
| weighted 0.4/0.6 | 0.7926 | 0.9048 |
| weighted 0.5/0.5 | 0.7303 | 0.8889 |
| weighted 0.6/0.4 | 0.6896 | 0.8730 |
| weighted 0.7/0.3 | 0.6567 | 0.8095 |
| weighted 0.8/0.2 | 0.6186 | 0.7937 |
| weighted 0.9/0.1 | 0.5843 | 0.7460 |
| rrf w_dense=0.5 w_sparse=1.0 | 0.7096 | 0.8730 |
| rrf w_dense=1.0 w_sparse=1.5 | 0.6968 | 0.8730 |
| rrf w_dense=1.0 w_sparse=2.0 | 0.7254 | 0.8730 |
| rrf w_dense=2.0 w_sparse=1.0 | 0.6898 | 0.8571 |
