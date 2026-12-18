# Quality evaluation: rerun1

- profile: `default`  - run at 2026-10-19 11:02:14Z
- questions: 2 (2 answerable, 0 unanswerable); errors: 0
- K = 5; dataset: `benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.500 |
| answer fact recall | 0.500 |
| retrieval recall@K (chunk) | 1.000 |
| retrieval fact coverage@K | 1.000 |
| retrieval precision@K | 0.300 |
| retrieval MRR | 1.000 |
| retrieval nDCG@K | 1.000 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.500 |
| context precision (final) | 0.500 |
| faithfulness (LLM judge) | 0.400 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 1.000 |
| citation recall | 0.500 |
| answers carrying a citation | 0.500 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | n/a |
| hallucinated answer (unanswerable) | n/a |
| false abstention (answerable) | 0.500 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.800 |
| table | 1 | 0.000 | 0.000 | 1.000 | 1.000 | 0.000 | n/a | 0.000 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 2 | 1983.01 | 1692.43 | 2273.58 | 2273.58 | 2273.58 |
| evidence_manifest_ms | 2 | 1.68 | 0.0 | 3.36 | 3.36 | 3.36 |
| generation_ms | 2 | 4642.65 | 2467.35 | 6817.96 | 6817.96 | 6817.96 |
| query_classification_ms | 2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| rerank_ms | 2 | 5310.33 | 5072.44 | 5548.23 | 5548.23 | 5548.23 |
| retrieval_bm25_search_ms | 2 | 3.77 | 3.38 | 4.16 | 4.16 | 4.16 |
| retrieval_dedup_diversity_ms | 2 | 1.83 | 0.86 | 2.81 | 2.81 | 2.81 |
| retrieval_fusion_ms | 2 | 0.07 | 0.06 | 0.07 | 0.07 | 0.07 |
| retrieval_hydrate_ms | 2 | 3.87 | 1.9 | 5.83 | 5.83 | 5.83 |
| retrieval_ms | 2 | 923.85 | 778.71 | 1068.99 | 1068.99 | 1068.99 |
| retrieval_planned_fan_out_ms | 2 | 921.33 | 776.88 | 1065.78 | 1065.78 | 1065.78 |
| retrieval_planning_ms | 2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 2 | 872.73 | 702.73 | 1042.73 | 1042.73 | 1042.73 |
| retrieval_retrieval_total_ms | 2 | 913.5 | 763.31 | 1063.68 | 1063.68 | 1063.68 |
| retrieval_vector_search_ms | 2 | 31.23 | 10.81 | 51.65 | 51.65 | 51.65 |
| spellcheck_ms | 2 | 149.1 | 0.0 | 298.2 | 298.2 | 298.2 |
| wall_ms | 2 | 13839.05 | 10901.6 | 16776.5 | 16776.5 | 16776.5 |
