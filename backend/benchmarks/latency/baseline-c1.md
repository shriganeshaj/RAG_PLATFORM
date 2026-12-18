# Quality evaluation: baseline-c1

- profile: `default`  - run at 2026-10-22 05:12:12Z
- questions: 86 (72 answerable, 14 unanswerable); errors: 0
- K = 5; dataset: `benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.958 |
| answer fact recall | 0.958 |
| retrieval recall@K (chunk) | 0.941 |
| retrieval fact coverage@K | 0.958 |
| retrieval precision@K | 0.303 |
| retrieval MRR | 0.947 |
| retrieval nDCG@K | 0.921 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.972 |
| context precision (final) | 0.831 |
| faithfulness (LLM judge) | 0.951 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.961 |
| citation recall | 0.972 |
| answers carrying a citation | 0.972 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 1.000 |
| missing subject acknowledged | 1.000 |
| correct abstention (unanswerable) | 0.857 |
| hallucinated answer (unanswerable) | 0.143 |
| false abstention (answerable) | 0.028 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 0.900 | 0.900 | 1.000 | 0.950 | 0.823 | 0.927 | 1.000 |
| conflict | 9 | 0.889 | 0.889 | 0.667 | 0.759 | 0.767 | 1.000 | 0.889 |
| cross_document | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.822 | 0.923 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.917 | 1.000 | 1.000 |
| insufficient | 14 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.806 | 0.944 | 1.000 |
| partial | 3 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.611 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.800 | 0.900 | 1.000 |
| table | 13 | 0.923 | 0.923 | 1.000 | 0.962 | 0.769 | 1.000 | 0.897 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 74 | 3736.65 | 3247.84 | 5903.63 | 7327.01 | 8738.01 |
| evidence_manifest_ms | 74 | 2.38 | 1.06 | 4.81 | 7.66 | 23.29 |
| generation_ms | 74 | 7023.49 | 5447.27 | 12397.58 | 17118.26 | 24063.36 |
| guardrail_output_ms | 74 | 7.26 | 5.11 | 16.77 | 20.46 | 34.63 |
| query_classification_ms | 86 | 0.4 | 0.0 | 1.21 | 2.03 | 8.82 |
| rerank_ms | 86 | 8021.88 | 7739.08 | 9900.28 | 10897.26 | 12600.43 |
| retrieval_bm25_search_ms | 86 | 11.53 | 8.85 | 14.89 | 29.71 | 69.96 |
| retrieval_dedup_diversity_ms | 86 | 4.18 | 3.87 | 7.7 | 8.14 | 10.21 |
| retrieval_exact_search_ms | 13 | 14.33 | 8.52 | 41.38 | 41.38 | 44.39 |
| retrieval_expansion_ms | 10 | 14.87 | 14.34 | 20.85 | 42.26 | 42.26 |
| retrieval_fusion_ms | 86 | 0.3 | 0.3 | 0.45 | 0.49 | 0.64 |
| retrieval_hydrate_ms | 86 | 15.52 | 13.91 | 27.61 | 32.76 | 54.69 |
| retrieval_ms | 86 | 1904.02 | 1967.24 | 2521.68 | 2779.0 | 5296.46 |
| retrieval_planned_fan_out_ms | 68 | 1821.73 | 1876.83 | 2400.04 | 3029.03 | 5070.87 |
| retrieval_planning_ms | 86 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 86 | 1681.02 | 1713.58 | 2190.33 | 2539.53 | 4745.87 |
| retrieval_retrieval_total_ms | 86 | 1744.97 | 1826.76 | 2289.68 | 2651.67 | 5071.82 |
| retrieval_vector_search_ms | 86 | 28.54 | 18.87 | 51.43 | 69.78 | 196.5 |
| spellcheck_ms | 86 | 796.81 | 0.0 | 3201.14 | 3897.64 | 9804.37 |
| wall_ms | 86 | 21401.22 | 19986.0 | 32025.7 | 37552.3 | 48487.7 |
