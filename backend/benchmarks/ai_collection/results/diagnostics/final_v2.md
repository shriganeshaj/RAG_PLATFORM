# Retrieval diagnostics: final_v2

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
| pool | 0.9048 | 0.9206 | 0.9683 | 0.7422 | 2 |

## Production candidate pool (what the reranker receives)

| K | MRR | nDCG | precision | recall | fact coverage |
|---|---|---|---|---|---|
| 5 | 0.7399 | 0.7523 | 0.1968 | 0.8426 | 0.8492 |
| 10 | 0.7422 | 0.7664 | 0.1048 | 0.8783 | 0.8889 |
| 20 | 0.7456 | 0.7848 | 0.0587 | 0.9378 | 0.9444 |

## Root cause of every failed question in the recorded run

| cause | questions |
|---|---|
| RETRIEVAL_MISS | 4 |
| ANSWERED_UNANSWERABLE | 2 |
| LOST_AFTER_CANDIDATES | 1 |

| id | category | cause | detail |
|---|---|---|---|
| rp-13 | factual | RETRIEVAL_MISS | gold not in pre-rerank candidates (never_retrieved_top100) |
| rp-17 | cross_doc | LOST_AFTER_CANDIDATES | gold in candidates, absent from final context; rerank: rerank acted |
| rp-19 | unanswerable | ANSWERED_UNANSWERABLE | answered without sufficient evidence (needs manual adjudication) |
| ml-12 | factual | RETRIEVAL_MISS | gold not in pre-rerank candidates (lost_after_candidate_stage) |
| ml-16 | multi_hop | RETRIEVAL_MISS | gold not in pre-rerank candidates |
| ml-17 | unanswerable | ANSWERED_UNANSWERABLE | answered without sufficient evidence (needs manual adjudication) |
| cs-14 | cross_doc | RETRIEVAL_MISS | gold not in pre-rerank candidates (lost_after_candidate_stage) |
