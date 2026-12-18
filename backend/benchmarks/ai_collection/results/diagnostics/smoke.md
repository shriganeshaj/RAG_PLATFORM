# Retrieval diagnostics: smoke

- collection `coll_b41fdf7d552a`, 764 chunks, 6 questions (6 answerable)
- production candidate depth 20 per source, sources searched 100 deep for attribution

## Gold evidence soundness

- answerable questions with every fact indexed and the answer present in an anchor chunk: **6/6**
- problems: none

## Retrieval by stage (answerable questions; hit = any gold chunk in top K)

| stage | hit@5 | hit@10 | hit@20 | MRR@10 | gold not in top 20 |
|---|---|---|---|---|---|
| dense | 0.8333 | 0.8333 | 0.8333 | 0.575 | 1 |
| sparse | 0.8333 | 0.8333 | 0.8333 | 0.6111 | 1 |
| rrf | 0.8333 | 0.8333 | 0.8333 | 0.6667 | 1 |
| pool | 0.8333 | 0.8333 | 0.8333 | 0.6667 | 1 |

## Production candidate pool (what the reranker receives)

| K | MRR | nDCG | precision | recall | fact coverage |
|---|---|---|---|---|---|
| 5 | 0.6667 | 0.7103 | 0.1667 | 0.8333 | 0.8333 |
| 10 | 0.6667 | 0.7103 | 0.0833 | 0.8333 | 0.8333 |
| 20 | 0.6667 | 0.7103 | 0.0417 | 0.8333 | 0.8333 |

## Root cause of every failed question in the recorded run

| cause | questions |
|---|---|
| RETRIEVAL_MISS | 1 |

| id | category | cause | detail |
|---|---|---|---|
| rp-05 | table | RETRIEVAL_MISS | gold not in pre-rerank candidates (beyond_candidate_depth) |
