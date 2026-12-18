# Quality evaluation: rerun3

- profile: `default`  - run at 2026-10-19 11:03:22Z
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
| false abstention (answerable) | 0.500 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 1 | 0.000 | 0.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| table | 1 | 0.000 | 0.000 | 1.000 | 1.000 | 0.000 | n/a | 0.000 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 2 | 2263.26 | 1825.43 | 2701.08 | 2701.08 | 2701.08 |
| evidence_manifest_ms | 2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| generation_ms | 2 | 4141.69 | 2782.32 | 5501.05 | 5501.05 | 5501.05 |
| query_classification_ms | 2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| rerank_ms | 2 | 5766.18 | 5365.67 | 6166.68 | 6166.68 | 6166.68 |
| retrieval_bm25_search_ms | 2 | 3.22 | 2.18 | 4.27 | 4.27 | 4.27 |
| retrieval_dedup_diversity_ms | 2 | 1.77 | 1.13 | 2.42 | 2.42 | 2.42 |
| retrieval_fusion_ms | 2 | 0.08 | 0.07 | 0.09 | 0.09 | 0.09 |
| retrieval_hydrate_ms | 2 | 4.65 | 2.24 | 7.06 | 7.06 | 7.06 |
| retrieval_ms | 2 | 984.23 | 954.34 | 1014.12 | 1014.12 | 1014.12 |
| retrieval_planned_fan_out_ms | 2 | 982.24 | 953.01 | 1011.47 | 1011.47 | 1011.47 |
| retrieval_planning_ms | 2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 2 | 877.04 | 794.03 | 960.05 | 960.05 | 960.05 |
| retrieval_retrieval_total_ms | 2 | 928.28 | 852.12 | 1004.44 | 1004.44 | 1004.44 |
| retrieval_vector_search_ms | 2 | 41.51 | 31.86 | 51.16 | 51.16 | 51.16 |
| spellcheck_ms | 2 | 113.29 | 0.0 | 226.58 | 226.58 | 226.58 |
| wall_ms | 2 | 14066.0 | 12890.8 | 15241.2 | 15241.2 | 15241.2 |
