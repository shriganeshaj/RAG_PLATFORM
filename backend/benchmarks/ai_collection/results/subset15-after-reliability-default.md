# Quality evaluation: subset15-after-reliability-default

- profile: `default`  - run at 2026-11-02 16:08:39Z
- questions: 3 (3 answerable, 0 unanswerable); errors: 12
- K = 5; dataset: `subset_items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 1.000 |
| answer fact recall | 1.000 |
| retrieval recall@K (chunk) | 1.000 |
| retrieval fact coverage@K | 1.000 |
| retrieval precision@K | 0.200 |
| retrieval MRR | 1.000 |
| retrieval nDCG@K | 1.000 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 1.000 |
| context precision (final) | 0.486 |
| faithfulness (LLM judge) | 1.000 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 1.000 |
| citation recall | 1.000 |
| answers carrying a citation | 1.000 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | n/a |
| hallucinated answer (unanswerable) | n/a |
| false abstention (answerable) | 0.000 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| exact_number | 2 | 1.000 | 1.000 | 1.000 | 1.000 | 0.667 | 1.000 | 1.000 |
| factual | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 0.125 | 1.000 | 1.000 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| candidate_filter_ms | 3 | 2.67 | 2.65 | 4.71 | 4.71 | 4.71 |
| evaluation_ms | 3 | 4322.8 | 4232.14 | 6031.83 | 6031.83 | 6031.83 |
| evidence_manifest_ms | 3 | 5.69 | 8.29 | 8.78 | 8.78 | 8.78 |
| generation_ms | 3 | 6894.82 | 4483.2 | 12754.35 | 12754.35 | 12754.35 |
| guardrail_output_ms | 3 | 13.9 | 9.44 | 28.47 | 28.47 | 28.47 |
| query_classification_ms | 3 | 0.92 | 1.15 | 1.61 | 1.61 | 1.61 |
| rerank_degraded | 3 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| rerank_ms | 3 | 9530.7 | 10241.86 | 11154.85 | 11154.85 | 11154.85 |
| retrieval_bm25_search_ms | 3 | 73.76 | 78.98 | 99.88 | 99.88 | 99.88 |
| retrieval_dedup_diversity_ms | 3 | 11.18 | 12.37 | 15.02 | 15.02 | 15.02 |
| retrieval_expansion_ms | 3 | 631.06 | 369.43 | 1506.16 | 1506.16 | 1506.16 |
| retrieval_fusion_ms | 3 | 0.67 | 0.74 | 0.75 | 0.75 | 0.75 |
| retrieval_hydrate_ms | 3 | 18.26 | 18.24 | 20.97 | 20.97 | 20.97 |
| retrieval_ms | 3 | 2215.89 | 1124.49 | 4505.62 | 4505.62 | 4505.62 |
| retrieval_planned_fan_out_ms | 3 | 1878.12 | 790.71 | 4256.35 | 4256.35 | 4256.35 |
| retrieval_planning_ms | 3 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 3 | 174.02 | 187.93 | 219.51 | 219.51 | 219.51 |
| retrieval_retrieval_total_ms | 3 | 942.08 | 596.6 | 1859.13 | 1859.13 | 1859.13 |
| retrieval_vector_search_ms | 3 | 33.13 | 33.4 | 42.93 | 42.93 | 42.93 |
| spellcheck_ms | 3 | 2.28 | 1.58 | 5.26 | 5.26 | 5.26 |
| wall_ms | 3 | 25125.53 | 19372.9 | 36710.2 | 36710.2 | 36710.2 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ml-08 | definition | ERR | | | 4.5 | HTTP 500: Internal Server Error |
| ml-13 | multi_hop | ERR | | | 5.6 | HTTP 500: Internal Server Error |
| rp-01 | factual | yes | 1.0 | 1.0 | 36.7 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 19.3 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 19.4 |  |
| rp-05 | table | ERR | | | 17065.4 | HTTP 500: Internal Server Error |
| rp-07 | definition | ERR | | | 12.6 | HTTP 500: Internal Server Error |
| rp-08 | procedural | ERR | | | 5.6 | HTTP 500: Internal Server Error |
| rp-09 | factual | ERR | | | 5.5 | HTTP 500: Internal Server Error |
| rp-11 | comparison | ERR | | | 5.3 | HTTP 500: Internal Server Error |
| rp-16 | cross_doc | ERR | | | 5.2 | HTTP 500: Internal Server Error |
| rp-17 | cross_doc | ERR | | | 5.8 | HTTP 500: Internal Server Error |
| rp-18 | unanswerable | ERR | | | 5.9 | HTTP 500: Internal Server Error |
| rp-19 | unanswerable | ERR | | | 5.3 | HTTP 500: Internal Server Error |
| rp-20 | unanswerable | ERR | | | 4.6 | HTTP 500: Internal Server Error |
