# Quality evaluation: prod-final-default

- profile: `default`  - run at 2026-10-19 11:00:17Z
- questions: 83 (70 answerable, 13 unanswerable); errors: 3
- K = 5; dataset: `benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.957 |
| answer fact recall | 0.957 |
| retrieval recall@K (chunk) | 0.939 |
| retrieval fact coverage@K | 0.957 |
| retrieval precision@K | 0.306 |
| retrieval MRR | 0.945 |
| retrieval nDCG@K | 0.919 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.971 |
| context precision (final) | 0.821 |
| faithfulness (LLM judge) | 0.957 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.955 |
| citation recall | 0.971 |
| answers carrying a citation | 0.971 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 1.000 |
| missing subject acknowledged | 1.000 |
| correct abstention (unanswerable) | 1.000 |
| hallucinated answer (unanswerable) | 0.000 |
| false abstention (answerable) | 0.043 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 0.900 | 0.900 | 1.000 | 0.950 | 0.807 | 0.937 | 0.967 |
| conflict | 9 | 0.889 | 0.889 | 0.667 | 0.759 | 0.778 | 1.000 | 0.889 |
| cross_document | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.822 | 0.894 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.917 | 1.000 | 1.000 |
| insufficient | 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.861 | 0.944 | 1.000 |
| partial | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.733 | 0.900 | 1.000 |
| table | 13 | 0.923 | 0.923 | 1.000 | 0.962 | 0.750 | 1.000 | 0.872 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 72 | 2248.07 | 1962.9 | 3341.41 | 3587.16 | 6468.3 |
| evidence_manifest_ms | 72 | 1.4 | 1.0 | 3.22 | 4.29 | 19.29 |
| generation_ms | 72 | 5346.12 | 4495.31 | 10326.05 | 12384.75 | 21945.0 |
| query_classification_ms | 83 | 0.08 | 0.0 | 0.0 | 0.75 | 2.75 |
| rerank_ms | 83 | 6156.4 | 6113.76 | 7279.56 | 7722.24 | 11069.59 |
| retrieval_bm25_search_ms | 83 | 5.37 | 4.09 | 10.09 | 12.85 | 29.76 |
| retrieval_dedup_diversity_ms | 83 | 2.02 | 1.73 | 3.43 | 3.96 | 5.06 |
| retrieval_exact_search_ms | 13 | 3.96 | 2.95 | 4.84 | 4.84 | 16.91 |
| retrieval_expansion_ms | 9 | 7.84 | 7.42 | 13.2 | 13.71 | 13.71 |
| retrieval_fusion_ms | 83 | 0.18 | 0.16 | 0.28 | 0.35 | 0.6 |
| retrieval_hydrate_ms | 83 | 6.86 | 5.04 | 13.29 | 14.59 | 33.54 |
| retrieval_ms | 83 | 923.39 | 821.39 | 1200.17 | 2024.4 | 3248.46 |
| retrieval_planned_fan_out_ms | 65 | 975.52 | 852.52 | 1284.56 | 2022.07 | 3223.64 |
| retrieval_planning_ms | 83 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 83 | 842.54 | 785.3 | 1075.83 | 1360.8 | 2345.73 |
| retrieval_retrieval_total_ms | 83 | 881.61 | 812.87 | 1116.47 | 2002.29 | 2455.21 |
| retrieval_vector_search_ms | 83 | 23.17 | 7.76 | 40.62 | 53.03 | 847.35 |
| spellcheck_ms | 83 | 480.83 | 0.0 | 2163.44 | 2444.76 | 2951.32 |
| wall_ms | 83 | 14827.52 | 14170.6 | 20334.5 | 25324.2 | 39121.6 |
