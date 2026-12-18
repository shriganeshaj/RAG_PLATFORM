# Quality evaluation: final-after-grounded-nobatch

- profile: `grounded`  - run at 2026-10-14 04:54:21Z
- questions: 86 (72 answerable, 14 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.944 |
| answer fact recall | 0.944 |
| retrieval recall@K (chunk) | 0.941 |
| retrieval fact coverage@K | 0.958 |
| retrieval precision@K | 0.303 |
| retrieval MRR | 0.947 |
| retrieval nDCG@K | 0.923 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.986 |
| context precision (final) | 0.831 |
| faithfulness (LLM judge) | 0.991 |
| answer relevance (LLM judge) | 0.986 |
| citation precision | 0.966 |
| citation recall | 0.958 |
| answers carrying a citation | 0.958 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 1.000 |
| missing subject acknowledged | 0.333 |
| correct abstention (unanswerable) | 1.000 |
| hallucinated answer (unanswerable) | 0.000 |
| false abstention (answerable) | 0.042 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 0.900 | 0.900 | 1.000 | 0.950 | 0.723 | 0.905 | 0.982 |
| conflict | 9 | 0.889 | 0.889 | 0.667 | 0.759 | 0.822 | 1.000 | 0.944 |
| cross_document | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.822 | 0.933 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.917 | 1.000 | 1.000 |
| insufficient | 14 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.778 | 1.000 | 1.000 |
| partial | 3 | 0.333 | 0.333 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.733 | 0.900 | 1.000 |
| table | 13 | 1.000 | 1.000 | 1.000 | 0.962 | 0.846 | 1.000 | 1.000 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| answer_planning_ms | 74 | 1612.47 | 1508.03 | 2016.47 | 2350.83 | 3349.49 |
| claim_verification_ms | 74 | 22641.78 | 16483.79 | 48950.55 | 66339.29 | 119553.63 |
| evaluation_ms | 73 | 1287.23 | 1205.7 | 1733.52 | 1933.76 | 2037.38 |
| evidence_assembly_ms | 74 | 0.28 | 0.0 | 0.51 | 1.02 | 12.91 |
| evidence_manifest_ms | 74 | 4.39 | 1.13 | 14.63 | 16.17 | 57.35 |
| generation_ms | 74 | 5022.73 | 3548.12 | 10324.43 | 11334.41 | 25286.37 |
| query_classification_ms | 86 | 0.14 | 0.0 | 0.99 | 1.0 | 1.69 |
| rerank_ms | 86 | 4699.46 | 4741.55 | 5355.16 | 5578.31 | 6157.99 |
| retrieval_bm25_search_ms | 86 | 18.67 | 15.17 | 27.92 | 35.03 | 113.44 |
| retrieval_dedup_diversity_ms | 86 | 7.46 | 4.46 | 13.76 | 21.18 | 48.58 |
| retrieval_exact_search_ms | 13 | 11.67 | 10.55 | 17.33 | 17.33 | 22.9 |
| retrieval_expansion_ms | 10 | 21.38 | 19.47 | 32.76 | 42.82 | 42.82 |
| retrieval_fusion_ms | 86 | 0.38 | 0.39 | 0.5 | 0.55 | 0.61 |
| retrieval_hydrate_ms | 86 | 26.08 | 24.48 | 42.87 | 53.17 | 82.04 |
| retrieval_ms | 86 | 454.37 | 371.11 | 684.55 | 992.08 | 2320.71 |
| retrieval_planned_fan_out_ms | 70 | 441.35 | 385.71 | 705.87 | 982.51 | 1403.49 |
| retrieval_planning_ms | 86 | 726.73 | 0.0 | 3882.86 | 4566.93 | 5085.22 |
| retrieval_query_embedding_ms | 86 | 304.27 | 233.91 | 481.2 | 662.63 | 1247.15 |
| retrieval_retrieval_total_ms | 86 | 408.71 | 340.13 | 640.61 | 897.97 | 1337.04 |
| retrieval_vector_search_ms | 86 | 47.6 | 29.28 | 86.3 | 135.53 | 408.92 |
| spellcheck_ms | 86 | 348.63 | 0.0 | 1404.55 | 1677.0 | 2114.0 |
| wall_ms | 86 | 34448.49 | 27279.6 | 64384.5 | 86489.0 | 145049.5 |
