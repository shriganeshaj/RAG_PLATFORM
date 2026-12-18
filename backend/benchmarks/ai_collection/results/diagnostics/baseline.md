# Retrieval diagnostics: baseline

- collection `coll_b41fdf7d552a`, 764 chunks, 76 questions (63 answerable)
- production candidate depth 20 per source, sources searched 100 deep for attribution

## Gold evidence soundness

- answerable questions with every fact indexed and the answer present in an anchor chunk: **63/63**
- problems: none

## Retrieval by stage (answerable questions; hit = any gold chunk in top K)

| stage | hit@5 | hit@10 | hit@20 | MRR@10 | gold not in top 20 |
|---|---|---|---|---|---|
| dense | 0.7302 | 0.8095 | 0.9206 | 0.5527 | 5 |
| sparse | 0.9048 | 0.9365 | 0.9365 | 0.7734 | 4 |
| rrf | 0.8571 | 0.9365 | 0.9524 | 0.6963 | 3 |
| pool | 0.8571 | 0.9048 | 0.9524 | 0.6911 | 3 |

## Production candidate pool (what the reranker receives)

| K | MRR | nDCG | precision | recall | fact coverage |
|---|---|---|---|---|---|
| 5 | 0.6844 | 0.6898 | 0.1841 | 0.7791 | 0.7857 |
| 10 | 0.6911 | 0.7056 | 0.1016 | 0.8161 | 0.8333 |
| 20 | 0.6951 | 0.7346 | 0.0587 | 0.914 | 0.9206 |

## Root cause of every failed question in the recorded run

| cause | questions |
|---|---|
| OUTPUT_GUARD_ARTIFACT | 9 |
| FALSE_REFUSAL_JUDGE_FAILED | 7 |
| LOST_AFTER_CANDIDATES | 5 |
| RETRIEVAL_MISS | 4 |
| REFUSAL_PIPELINE_ABSTAIN | 2 |
| ANSWERED_UNANSWERABLE | 1 |

| id | category | cause | detail |
|---|---|---|---|
| rp-05 | table | RETRIEVAL_MISS | gold not in pre-rerank candidates (beyond_candidate_depth) |
| rp-12 | comparison | FALSE_REFUSAL_JUDGE_FAILED | gate fail-closed on judge failure: ranking: judge response missing a 'relevance_array' list; context_recall: judge response missing 'recall_score' |
| rp-13 | factual | FALSE_REFUSAL_JUDGE_FAILED | gate fail-closed on judge failure: ranking: judge response contained no JSON object |
| rp-14 | factual | LOST_AFTER_CANDIDATES | gold in candidates, absent from final context; rerank: rerank_error |
| rp-15 | factual | RETRIEVAL_MISS | gold not in pre-rerank candidates (beyond_candidate_depth) |
| rp-16 | cross_doc | LOST_AFTER_CANDIDATES | gold in candidates, absent from final context; rerank: rerank acted |
| rp-17 | cross_doc | FALSE_REFUSAL_JUDGE_FAILED | gate fail-closed on judge failure: ranking: judge response missing a 'relevance_array' list; context_recall: judge response missing 'recall_score' |
| rp-19 | unanswerable | ANSWERED_UNANSWERABLE | answered without sufficient evidence (needs manual adjudication) |
| rp-20 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| ml-12 | factual | RETRIEVAL_MISS | gold not in pre-rerank candidates (lost_after_candidate_stage) |
| ml-13 | multi_hop | LOST_AFTER_CANDIDATES | gold in candidates, absent from final context; rerank: rerank_error |
| ml-16 | multi_hop | RETRIEVAL_MISS | gold not in pre-rerank candidates (lost_after_candidate_stage) |
| ml-17 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| ml-18 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| ml-20 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| ab-05 | procedural | FALSE_REFUSAL_JUDGE_FAILED | gate fail-closed on judge failure: ranking: judge response contained no JSON object |
| ab-07 | factual | LOST_AFTER_CANDIDATES | gold in candidates, absent from final context; rerank: rerank_error |
| ab-08 | exact_number | REFUSAL_PIPELINE_ABSTAIN | pipeline abstained although gold was in context |
| ab-15 | cross_doc | FALSE_REFUSAL_JUDGE_FAILED | gate fail-closed on judge failure: ranking: judge response contained no JSON object |
| ab-17 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| ab-18 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| cs-10 | comparison | REFUSAL_PIPELINE_ABSTAIN | pipeline abstained although gold was in context |
| cs-11 | procedural | FALSE_REFUSAL_JUDGE_FAILED | gate fail-closed on judge failure: ranking: judge response contained no JSON object |
| cs-12 | procedural | FALSE_REFUSAL_JUDGE_FAILED | gate fail-closed on judge failure: ranking: judge response contained no JSON object |
| cs-15 | cross_doc | LOST_AFTER_CANDIDATES | gold in candidates, absent from final context; rerank: rerank_error |
| cs-16 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| cs-17 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
| cs-18 | unanswerable | OUTPUT_GUARD_ARTIFACT | abstention rewritten to '[withheld: system instructions]' |
