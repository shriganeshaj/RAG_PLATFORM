# Quality evaluation: prod-baseline-default

- profile: `default`  - run at 2026-10-19 03:24:16Z
- questions: 86 (72 answerable, 14 unanswerable); errors: 0
- K = 5; dataset: `benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.972 |
| answer fact recall | 0.972 |
| retrieval recall@K (chunk) | 0.941 |
| retrieval fact coverage@K | 0.958 |
| retrieval precision@K | 0.303 |
| retrieval MRR | 0.947 |
| retrieval nDCG@K | 0.921 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.986 |
| context precision (final) | 0.834 |
| faithfulness (LLM judge) | 0.961 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.965 |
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
| comparison | 10 | 0.900 | 0.900 | 1.000 | 0.950 | 0.823 | 0.939 | 0.950 |
| conflict | 9 | 0.889 | 0.889 | 0.667 | 0.759 | 0.767 | 1.000 | 0.889 |
| cross_document | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.828 | 0.937 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.917 | 1.000 | 1.000 |
| insufficient | 14 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.806 | 0.944 | 1.000 |
| partial | 3 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.778 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.733 | 0.878 | 1.000 |
| table | 13 | 1.000 | 1.000 | 1.000 | 0.962 | 0.808 | 1.000 | 0.949 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 75 | 2281.91 | 1738.63 | 4071.92 | 4580.25 | 9181.06 |
| evidence_manifest_ms | 75 | 2.15 | 1.0 | 6.25 | 10.35 | 20.66 |
| generation_ms | 75 | 4922.54 | 3699.83 | 10101.18 | 11565.74 | 17439.08 |
| query_classification_ms | 86 | 0.13 | 0.0 | 0.53 | 1.0 | 2.05 |
| rerank_ms | 86 | 5832.11 | 5664.7 | 7503.41 | 7867.21 | 11511.13 |
| retrieval_bm25_search_ms | 86 | 9.8 | 8.15 | 17.12 | 20.0 | 44.48 |
| retrieval_dedup_diversity_ms | 86 | 3.26 | 2.0 | 8.28 | 9.33 | 18.7 |
| retrieval_exact_search_ms | 13 | 7.09 | 4.74 | 10.55 | 10.55 | 22.75 |
| retrieval_expansion_ms | 10 | 14.84 | 9.09 | 25.7 | 32.19 | 32.19 |
| retrieval_fusion_ms | 86 | 0.26 | 0.26 | 0.37 | 0.46 | 0.68 |
| retrieval_hydrate_ms | 86 | 12.03 | 9.06 | 20.48 | 25.09 | 100.34 |
| retrieval_ms | 86 | 326.65 | 301.73 | 458.89 | 504.6 | 608.53 |
| retrieval_planned_fan_out_ms | 68 | 335.03 | 321.19 | 470.13 | 504.55 | 601.14 |
| retrieval_planning_ms | 86 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 86 | 266.82 | 252.02 | 355.61 | 391.11 | 399.12 |
| retrieval_retrieval_total_ms | 86 | 314.82 | 288.85 | 447.36 | 480.55 | 556.71 |
| retrieval_vector_search_ms | 86 | 19.84 | 11.74 | 47.13 | 76.91 | 125.08 |
| spellcheck_ms | 86 | 458.57 | 0.0 | 1710.17 | 2072.85 | 6269.88 |
| wall_ms | 86 | 13769.11 | 12709.4 | 21893.3 | 24446.7 | 29453.8 |
