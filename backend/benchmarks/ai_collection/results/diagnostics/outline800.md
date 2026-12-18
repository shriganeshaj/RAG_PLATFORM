# Retrieval diagnostics: outline800

- collection `coll_b41fdf7d552a`, 1238 chunks, 76 questions (63 answerable)
- production candidate depth 20 per source, sources searched 100 deep for attribution

## Gold evidence soundness

- answerable questions with every fact indexed and the answer present in an anchor chunk: **63/63**
- problems: none

## Retrieval by stage (answerable questions; hit = any gold chunk in top K)

| stage | hit@5 | hit@10 | hit@20 | MRR@10 | gold not in top 20 |
|---|---|---|---|---|---|
| dense | 0.8571 | 0.9048 | 0.9524 | 0.7132 | 3 |
| sparse | 0.9365 | 0.9365 | 0.9365 | 0.8201 | 4 |
| rrf | 0.9048 | 0.9365 | 0.9524 | 0.7587 | 3 |
| pool | 0.9048 | 0.9206 | 0.9524 | 0.7515 | 3 |

## Production candidate pool (what the reranker receives)

| K | MRR | nDCG | precision | recall | fact coverage |
|---|---|---|---|---|---|
| 5 | 0.7492 | 0.7471 | 0.1937 | 0.8241 | 0.8333 |
| 10 | 0.7515 | 0.7613 | 0.1032 | 0.8598 | 0.873 |
| 20 | 0.7544 | 0.7787 | 0.0571 | 0.914 | 0.9206 |
