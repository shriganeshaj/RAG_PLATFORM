# Quality evaluation: final2-after-grounded

- profile: `grounded`  - run at 2026-10-14 05:58:51Z
- questions: 86 (72 answerable, 14 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.972 |
| answer fact recall | 0.972 |
| retrieval recall@K (chunk) | 0.941 |
| retrieval fact coverage@K | 0.958 |
| retrieval precision@K | 0.303 |
| retrieval MRR | 0.947 |
| retrieval nDCG@K | 0.923 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 1.000 |
| context precision (final) | 0.841 |
| faithfulness (LLM judge) | 0.972 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.968 |
| citation recall | 1.000 |
| answers carrying a citation | 1.000 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 1.000 |
| missing subject acknowledged | 1.000 |
| correct abstention (unanswerable) | 1.000 |
| hallucinated answer (unanswerable) | 0.000 |
| false abstention (answerable) | 0.000 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 1.000 | 1.000 | 1.000 | 0.950 | 0.823 | 0.926 | 1.000 |
| conflict | 9 | 0.889 | 0.889 | 0.667 | 0.759 | 0.822 | 1.000 | 0.944 |
| cross_document | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.789 | 0.928 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.917 | 1.000 | 1.000 |
| insufficient | 14 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.861 | 1.000 | 1.000 |
| partial | 3 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.778 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.733 | 0.900 | 1.000 |
| table | 13 | 0.923 | 0.923 | 1.000 | 0.962 | 0.827 | 1.000 | 0.936 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| answer_planning_ms | 74 | 1631.82 | 1584.06 | 1976.71 | 2157.19 | 2588.58 |
| claim_verification_ms | 74 | 18897.87 | 17630.43 | 34606.37 | 39284.57 | 84692.35 |
| evaluation_ms | 74 | 1507.98 | 1237.53 | 2074.85 | 3178.36 | 6756.26 |
| evidence_assembly_ms | 74 | 0.3 | 0.0 | 0.0 | 1.02 | 15.29 |
| evidence_manifest_ms | 74 | 2.63 | 0.0 | 10.05 | 14.82 | 16.71 |
| generation_ms | 74 | 5239.91 | 3980.23 | 10640.16 | 13065.84 | 18205.53 |
| query_classification_ms | 86 | 0.58 | 0.0 | 0.81 | 2.02 | 16.05 |
| rerank_ms | 86 | 4828.33 | 4883.58 | 5492.01 | 5674.66 | 6282.07 |
| retrieval_bm25_search_ms | 86 | 13.32 | 12.9 | 20.21 | 21.61 | 36.69 |
| retrieval_dedup_diversity_ms | 86 | 5.04 | 4.36 | 7.71 | 9.08 | 16.71 |
| retrieval_exact_search_ms | 13 | 8.65 | 7.53 | 13.69 | 13.69 | 15.87 |
| retrieval_expansion_ms | 10 | 18.15 | 13.97 | 25.16 | 44.31 | 44.31 |
| retrieval_fusion_ms | 86 | 0.36 | 0.38 | 0.45 | 0.46 | 0.49 |
| retrieval_hydrate_ms | 86 | 21.85 | 19.05 | 35.45 | 47.72 | 90.19 |
| retrieval_ms | 86 | 429.69 | 317.82 | 585.48 | 1267.34 | 3223.99 |
| retrieval_planned_fan_out_ms | 70 | 410.97 | 319.77 | 579.39 | 1220.29 | 1401.74 |
| retrieval_planning_ms | 86 | 935.18 | 0.0 | 4022.73 | 4654.22 | 20388.08 |
| retrieval_query_embedding_ms | 86 | 235.05 | 201.44 | 304.72 | 384.12 | 1325.32 |
| retrieval_retrieval_total_ms | 86 | 311.35 | 277.72 | 443.75 | 473.95 | 1361.76 |
| retrieval_vector_search_ms | 86 | 32.32 | 18.87 | 51.67 | 86.04 | 306.09 |
| spellcheck_ms | 86 | 353.07 | 0.0 | 1410.57 | 1707.7 | 2207.51 |
| wall_ms | 86 | 31564.09 | 29616.0 | 55373.3 | 66000.9 | 116757.1 |
