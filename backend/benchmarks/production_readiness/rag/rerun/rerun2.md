# Quality evaluation: rerun2

- profile: `default`  - run at 2026-10-19 11:02:48Z
- questions: 2 (2 answerable, 0 unanswerable); errors: 0
- K = 5; dataset: `benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.000 |
| answer fact recall | 0.000 |
| retrieval recall@K (chunk) | 1.000 |
| retrieval fact coverage@K | 1.000 |
| retrieval precision@K | 0.300 |
| retrieval MRR | 1.000 |
| retrieval nDCG@K | 1.000 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 0.500 |
| context precision (final) | 0.500 |
| faithfulness (LLM judge) | 0.500 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 1.000 |
| citation recall | 0.500 |
| answers carrying a citation | 0.500 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | n/a |
| hallucinated answer (unanswerable) | n/a |
| false abstention (answerable) | 1.000 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 1 | 0.000 | 0.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| table | 1 | 0.000 | 0.000 | 1.000 | 1.000 | 0.000 | n/a | 0.000 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 2 | 2082.05 | 1767.42 | 2396.67 | 2396.67 | 2396.67 |
| evidence_manifest_ms | 2 | 1.5 | 1.0 | 2.0 | 2.0 | 2.0 |
| generation_ms | 2 | 4511.85 | 2752.05 | 6271.64 | 6271.64 | 6271.64 |
| query_classification_ms | 2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| rerank_ms | 2 | 5255.55 | 5113.53 | 5397.56 | 5397.56 | 5397.56 |
| retrieval_bm25_search_ms | 2 | 3.46 | 2.36 | 4.57 | 4.57 | 4.57 |
| retrieval_dedup_diversity_ms | 2 | 1.58 | 0.91 | 2.26 | 2.26 | 2.26 |
| retrieval_fusion_ms | 2 | 0.11 | 0.08 | 0.14 | 0.14 | 0.14 |
| retrieval_hydrate_ms | 2 | 4.32 | 2.23 | 6.4 | 6.4 | 6.4 |
| retrieval_ms | 2 | 960.59 | 753.82 | 1167.36 | 1167.36 | 1167.36 |
| retrieval_planned_fan_out_ms | 2 | 960.11 | 752.94 | 1167.28 | 1167.28 | 1167.28 |
| retrieval_planning_ms | 2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 2 | 896.92 | 701.69 | 1092.15 | 1092.15 | 1092.15 |
| retrieval_retrieval_total_ms | 2 | 957.97 | 753.04 | 1162.89 | 1162.89 | 1162.89 |
| retrieval_vector_search_ms | 2 | 51.58 | 44.42 | 58.73 | 58.73 | 58.73 |
| spellcheck_ms | 2 | 112.19 | 0.32 | 224.05 | 224.05 | 224.05 |
| wall_ms | 2 | 13737.5 | 11328.2 | 16146.8 | 16146.8 | 16146.8 |
