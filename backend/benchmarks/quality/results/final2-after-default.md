# Quality evaluation: final2-after-default

- profile: `default`  - run at 2026-10-14 05:43:25Z
- questions: 86 (72 answerable, 14 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.986 |
| answer fact recall | 0.986 |
| retrieval recall@K (chunk) | 0.941 |
| retrieval fact coverage@K | 0.958 |
| retrieval precision@K | 0.303 |
| retrieval MRR | 0.947 |
| retrieval nDCG@K | 0.921 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.986 |
| context precision (final) | 0.844 |
| faithfulness (LLM judge) | 0.964 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.956 |
| citation recall | 0.986 |
| answers carrying a citation | 0.986 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 1.000 |
| missing subject acknowledged | 1.000 |
| correct abstention (unanswerable) | 1.000 |
| hallucinated answer (unanswerable) | 0.000 |
| false abstention (answerable) | 0.014 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 1.000 | 1.000 | 1.000 | 0.950 | 0.823 | 0.944 | 0.938 |
| conflict | 9 | 0.889 | 0.889 | 0.667 | 0.759 | 0.767 | 1.000 | 0.889 |
| cross_document | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.822 | 0.896 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.917 | 1.000 | 1.000 |
| insufficient | 14 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.861 | 0.933 | 1.000 |
| partial | 3 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.889 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.733 | 0.880 | 1.000 |
| table | 13 | 1.000 | 1.000 | 1.000 | 0.962 | 0.846 | 1.000 | 0.949 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 74 | 1337.65 | 1195.64 | 1908.68 | 2109.26 | 3185.54 |
| evidence_manifest_ms | 74 | 3.08 | 0.52 | 10.18 | 15.51 | 31.96 |
| generation_ms | 74 | 4156.57 | 3197.98 | 8174.9 | 9359.58 | 17264.77 |
| query_classification_ms | 86 | 0.21 | 0.0 | 0.52 | 1.75 | 6.12 |
| rerank_ms | 86 | 5149.88 | 5097.45 | 6095.7 | 6444.93 | 6985.64 |
| retrieval_bm25_search_ms | 86 | 26.58 | 12.54 | 31.41 | 110.64 | 621.93 |
| retrieval_dedup_diversity_ms | 86 | 5.05 | 4.14 | 8.72 | 9.28 | 11.87 |
| retrieval_exact_search_ms | 13 | 47.08 | 10.64 | 14.69 | 14.69 | 494.43 |
| retrieval_expansion_ms | 10 | 26.67 | 14.53 | 52.96 | 76.23 | 76.23 |
| retrieval_fusion_ms | 86 | 0.35 | 0.34 | 0.45 | 0.48 | 0.59 |
| retrieval_hydrate_ms | 86 | 39.02 | 16.96 | 57.47 | 94.4 | 1089.25 |
| retrieval_ms | 86 | 477.55 | 317.39 | 1010.7 | 1324.75 | 2787.63 |
| retrieval_planned_fan_out_ms | 68 | 508.17 | 379.98 | 1144.23 | 1430.75 | 2619.3 |
| retrieval_planning_ms | 86 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 86 | 290.44 | 214.64 | 458.61 | 642.86 | 1328.86 |
| retrieval_retrieval_total_ms | 86 | 402.5 | 303.34 | 768.45 | 1166.16 | 1510.0 |
| retrieval_vector_search_ms | 86 | 30.84 | 17.3 | 57.4 | 85.6 | 384.58 |
| spellcheck_ms | 86 | 378.56 | 0.0 | 1634.36 | 1824.66 | 2051.25 |
| wall_ms | 86 | 12401.73 | 11758.3 | 17363.9 | 20258.8 | 27499.6 |
