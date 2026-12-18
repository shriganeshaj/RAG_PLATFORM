# Quality evaluation: final-baseline-default

- profile: `default`  - run at 2026-10-13 11:08:52Z
- questions: 86 (72 answerable, 14 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.931 |
| answer fact recall | 0.938 |
| retrieval recall@K (chunk) | 0.987 |
| retrieval fact coverage@K | 0.995 |
| retrieval precision@K | 0.317 |
| retrieval MRR | 0.921 |
| retrieval nDCG@K | 0.922 |
| post-rerank fact coverage@K | 0.993 |
| context recall (final) | 0.993 |
| context precision (final) | 0.833 |
| faithfulness (LLM judge) | 0.992 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.939 |
| citation recall | 0.951 |
| answers carrying a citation | 0.958 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 0.833 |
| missing subject acknowledged | 0.333 |
| correct abstention (unanswerable) | 0.929 |
| hallucinated answer (unanswerable) | 0.071 |
| false abstention (answerable) | 0.056 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 1.000 | 1.000 | 1.000 | 0.883 | 0.807 | 0.927 | 0.975 |
| conflict | 9 | 0.778 | 0.833 | 1.000 | 0.815 | 0.889 | 0.944 | 1.000 |
| cross_document | 5 | 1.000 | 1.000 | 0.933 | 0.867 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.761 | 0.887 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 0.833 | 0.917 | 1.000 | 1.000 |
| insufficient | 14 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.806 | 0.889 | 1.000 |
| partial | 3 | 0.333 | 0.333 | 1.000 | 0.778 | 1.000 | 1.000 | 1.000 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 0.733 | 0.880 | 1.000 |
| table | 13 | 0.923 | 0.923 | 1.000 | 0.962 | 0.808 | 1.000 | 0.974 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 75 | 1346.56 | 1219.07 | 1858.52 | 1982.18 | 2751.68 |
| generation_ms | 75 | 4234.72 | 3478.07 | 8029.3 | 11720.65 | 18498.87 |
| query_classification_ms | 86 | 0.08 | 0.0 | 0.0 | 0.56 | 2.05 |
| rerank_ms | 86 | 5139.04 | 5141.85 | 5864.43 | 6282.14 | 7255.47 |
| retrieval_bm25_search_ms | 86 | 10.28 | 9.02 | 11.72 | 16.34 | 59.02 |
| retrieval_dedup_diversity_ms | 86 | 5.2 | 4.42 | 8.67 | 10.19 | 16.48 |
| retrieval_expansion_ms | 11 | 10.34 | 9.46 | 12.35 | 16.25 | 16.25 |
| retrieval_fusion_ms | 86 | 0.39 | 0.38 | 0.51 | 0.63 | 0.64 |
| retrieval_hydrate_ms | 86 | 6.78 | 5.89 | 8.13 | 14.06 | 22.95 |
| retrieval_ms | 86 | 301.37 | 286.66 | 363.07 | 443.13 | 518.27 |
| retrieval_query_embedding_ms | 86 | 259.95 | 247.15 | 314.46 | 338.29 | 485.8 |
| retrieval_retrieval_total_ms | 86 | 303.52 | 288.04 | 368.85 | 449.83 | 515.59 |
| retrieval_vector_search_ms | 86 | 19.6 | 11.14 | 16.4 | 116.53 | 168.78 |
| spellcheck_ms | 86 | 371.0 | 0.99 | 1539.08 | 1747.24 | 1983.85 |
| wall_ms | 86 | 12212.59 | 11537.8 | 17504.2 | 21058.7 | 26091.6 |
