# Quality evaluation: final2-langgraph

- profile: `langgraph`  - run at 2026-10-14 05:36:40Z
- questions: 24 (21 answerable, 3 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 1.000 |
| answer fact recall | 1.000 |
| retrieval recall@K (chunk) | 0.917 |
| retrieval fact coverage@K | 0.929 |
| retrieval precision@K | 0.371 |
| retrieval MRR | 0.976 |
| retrieval nDCG@K | 0.917 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 1.000 |
| context precision (final) | 0.916 |
| faithfulness (LLM judge) | 0.960 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.985 |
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
| comparison | 4 | 1.000 | 1.000 | 1.000 | 0.875 | 0.850 | 0.947 | 1.000 |
| conflict | 5 | 1.000 | 1.000 | 0.700 | 1.000 | 1.000 | 1.000 | 0.900 |
| cross_document | 2 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 2 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| identifier | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 0.500 | 1.000 | 1.000 |
| insufficient | 3 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 2 | 1.000 | 1.000 | 1.000 | 1.000 | 0.833 | 1.000 | 1.000 |
| partial | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.667 |
| procedural | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 0.667 | 0.900 | 1.000 |
| table | 3 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| answer_planning_ms | 21 | 1595.7 | 1555.14 | 1827.4 | 1863.65 | 1915.32 |
| answer_repair_1_ms | 4 | 5785.77 | 6921.71 | 7067.51 | 7067.51 | 7067.51 |
| citation_alignment_ms | 21 | 3.32 | 3.01 | 4.57 | 6.01 | 7.33 |
| claim_extraction_ms | 21 | 8552.21 | 7712.81 | 13037.98 | 14959.51 | 16761.72 |
| claim_extraction_repair_1_ms | 4 | 9000.05 | 10726.33 | 11481.29 | 11481.29 | 11481.29 |
| claim_verification_ms | 21 | 11570.55 | 12484.91 | 13962.73 | 14587.8 | 17495.79 |
| claim_verification_repair_1_ms | 4 | 13015.08 | 14305.12 | 15714.8 | 15714.8 | 15714.8 |
| evaluation_ms | 21 | 1220.92 | 1096.85 | 1661.11 | 1873.37 | 2128.42 |
| evidence_assembly_ms | 21 | 0.29 | 0.0 | 1.01 | 1.62 | 3.53 |
| evidence_manifest_ms | 24 | 2.81 | 2.0 | 4.0 | 6.05 | 18.81 |
| generation_ms | 21 | 6222.42 | 5330.54 | 11233.21 | 12630.98 | 16236.47 |
| rerank_ms | 24 | 4650.17 | 4726.02 | 5207.01 | 5254.5 | 5337.31 |
| retrieval_bm25_search_ms | 24 | 25.28 | 15.27 | 42.57 | 73.82 | 121.73 |
| retrieval_dedup_diversity_ms | 24 | 5.71 | 4.0 | 11.72 | 18.45 | 26.15 |
| retrieval_exact_search_ms | 4 | 14.88 | 17.27 | 26.05 | 26.05 | 26.05 |
| retrieval_expansion_ms | 2 | 19.88 | 13.83 | 25.93 | 25.93 | 25.93 |
| retrieval_fusion_ms | 24 | 0.36 | 0.38 | 0.46 | 0.48 | 0.48 |
| retrieval_hydrate_ms | 24 | 120.2 | 31.1 | 343.56 | 679.23 | 732.69 |
| retrieval_ms | 24 | 685.66 | 436.45 | 1505.36 | 1529.73 | 1575.03 |
| retrieval_planned_fan_out_ms | 21 | 624.48 | 426.84 | 1168.22 | 1363.52 | 1502.83 |
| retrieval_planning_ms | 24 | 736.72 | 0.0 | 4052.34 | 4186.76 | 5476.57 |
| retrieval_query_embedding_ms | 24 | 282.93 | 241.76 | 319.88 | 342.56 | 1180.81 |
| retrieval_retrieval_total_ms | 24 | 523.16 | 361.64 | 1020.41 | 1099.91 | 1481.94 |
| retrieval_vector_search_ms | 24 | 84.54 | 30.24 | 205.04 | 547.73 | 590.2 |
| retry_count | 24 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| spellcheck_ms | 24 | 456.16 | 1.02 | 1879.14 | 1900.08 | 1933.99 |
| wall_ms | 24 | 41291.11 | 37982.4 | 77647.5 | 80753.6 | 100488.0 |
