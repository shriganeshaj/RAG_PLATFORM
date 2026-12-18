# Quality evaluation: prod-final2-default

- profile: `default`  - run at 2026-10-19 11:50:26Z
- questions: 69 (58 answerable, 11 unanswerable); errors: 17
- K = 5; dataset: `benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.879 |
| answer fact recall | 0.879 |
| retrieval recall@K (chunk) | 0.935 |
| retrieval fact coverage@K | 0.948 |
| retrieval precision@K | 0.321 |
| retrieval MRR | 0.954 |
| retrieval nDCG@K | 0.923 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.897 |
| context precision (final) | 0.809 |
| faithfulness (LLM judge) | 0.958 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.974 |
| citation recall | 0.897 |
| answers carrying a citation | 0.897 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 1.000 |
| missing subject acknowledged | 1.000 |
| correct abstention (unanswerable) | 1.000 |
| hallucinated answer (unanswerable) | 0.000 |
| false abstention (answerable) | 0.121 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 6 | 0.833 | 0.833 | 1.000 | 1.000 | 1.000 | 1.000 | 0.903 |
| conflict | 9 | 0.889 | 0.889 | 0.667 | 0.759 | 0.767 | 0.969 | 0.889 |
| cross_document | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 10 | 0.600 | 0.600 | 1.000 | 1.000 | 0.500 | 0.889 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.917 | 1.000 | 1.000 |
| insufficient | 11 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 0.833 | 0.933 | 1.000 |
| partial | 3 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.889 |
| procedural | 3 | 1.000 | 1.000 | 1.000 | 1.000 | 0.889 | 0.963 | 1.000 |
| table | 11 | 0.909 | 0.909 | 1.000 | 0.955 | 0.788 | 1.000 | 0.967 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 55 | 2401.53 | 2149.69 | 3551.96 | 4085.05 | 5206.58 |
| evidence_manifest_ms | 55 | 1.23 | 0.0 | 3.71 | 4.88 | 6.79 |
| generation_ms | 55 | 4887.92 | 4461.41 | 9506.94 | 9615.84 | 13509.03 |
| query_classification_ms | 69 | 0.36 | 0.0 | 0.34 | 0.65 | 15.46 |
| rerank_ms | 69 | 64752.94 | 6292.89 | 7956.47 | 8896.39 | 2016332.91 |
| retrieval_bm25_search_ms | 69 | 9.45 | 8.03 | 17.48 | 22.82 | 48.57 |
| retrieval_dedup_diversity_ms | 69 | 3.56 | 2.4 | 6.49 | 7.62 | 19.25 |
| retrieval_exact_search_ms | 9 | 7.54 | 6.54 | 9.98 | 17.52 | 17.52 |
| retrieval_expansion_ms | 14 | 10.17 | 5.7 | 17.7 | 17.7 | 45.18 |
| retrieval_fusion_ms | 69 | 0.3 | 0.27 | 0.56 | 0.61 | 0.68 |
| retrieval_hydrate_ms | 69 | 14.3 | 9.98 | 31.21 | 42.41 | 83.02 |
| retrieval_ms | 69 | 1893.56 | 1194.09 | 4101.38 | 4964.37 | 5024.92 |
| retrieval_planned_fan_out_ms | 63 | 1750.92 | 1132.94 | 3678.46 | 4118.69 | 5019.39 |
| retrieval_planning_ms | 69 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 65 | 1532.75 | 1100.42 | 3034.22 | 3246.53 | 3911.28 |
| retrieval_retrieval_total_ms | 69 | 1490.27 | 1088.25 | 3087.08 | 3380.4 | 4086.85 |
| retrieval_vector_search_ms | 65 | 16.7 | 11.11 | 31.81 | 49.48 | 112.03 |
| spellcheck_ms | 69 | 518.87 | 0.0 | 2634.94 | 3021.08 | 5502.73 |
| wall_ms | 69 | 74263.88 | 15694.8 | 21748.6 | 23193.1 | 2026345.4 |
