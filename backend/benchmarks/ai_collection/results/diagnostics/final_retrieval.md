# Retrieval diagnostics: final_retrieval

- collection `coll_b41fdf7d552a`, 1250 chunks, 76 questions (63 answerable)
- production candidate depth 20 per source, sources searched 100 deep for attribution

## Gold evidence soundness

- answerable questions with every fact indexed and the answer present in an anchor chunk: **63/63**
- problems: none

## Retrieval by stage (answerable questions; hit = any gold chunk in top K)

| stage | hit@5 | hit@10 | hit@20 | MRR@10 | gold not in top 20 |
|---|---|---|---|---|---|
| dense | 0.8095 | 0.9048 | 0.9683 | 0.6736 | 2 |
| sparse | 0.9365 | 0.9365 | 0.9365 | 0.8333 | 4 |
| rrf | 0.9048 | 0.9365 | 0.9683 | 0.7506 | 2 |
| pool | 0.9048 | 0.9206 | 0.9683 | 0.7435 | 2 |

## Production candidate pool (what the reranker receives)

| K | MRR | nDCG | precision | recall | fact coverage |
|---|---|---|---|---|---|
| 5 | 0.7413 | 0.7468 | 0.1937 | 0.8347 | 0.8413 |
| 10 | 0.7435 | 0.7609 | 0.1032 | 0.8704 | 0.881 |
| 20 | 0.7469 | 0.7793 | 0.0579 | 0.9299 | 0.9365 |
