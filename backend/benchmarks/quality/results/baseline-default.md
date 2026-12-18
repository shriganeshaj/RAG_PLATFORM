# Quality evaluation: baseline-default

- profile: `default`  - run at 2026-10-13 09:58:13Z
- questions: 80 (69 answerable, 11 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.971 |
| answer fact recall | 0.978 |
| retrieval recall@K (chunk) | 0.987 |
| retrieval fact coverage@K | 0.981 |
| retrieval precision@K | 0.324 |
| retrieval MRR | 0.926 |
| retrieval nDCG@K | 0.925 |
| post-rerank fact coverage@K | 0.978 |
| context recall (final) | 0.978 |
| context precision (final) | 0.842 |
| faithfulness (LLM judge) | 0.978 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.933 |
| citation recall | 0.978 |
| answers carrying a citation | 1.000 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 0.833 |
| correct abstention (unanswerable) | 0.909 |
| hallucinated answer (unanswerable) | 0.091 |
| false abstention (answerable) | 0.015 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 1.000 | 1.000 | 0.900 | 0.870 | 0.773 | 0.855 | 0.950 |
| conflict | 9 | 0.778 | 0.833 | 1.000 | 0.815 | 0.944 | 1.000 | 0.926 |
| cross_document | 5 | 1.000 | 1.000 | 0.933 | 0.867 | 1.000 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.791 | 0.875 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 0.833 | 0.917 | 1.000 | 1.000 |
| insufficient | 11 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 1.000 | 0.806 | 0.889 | 1.000 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 0.733 | 0.878 | 1.000 |
| table | 13 | 1.000 | 1.000 | 1.000 | 0.962 | 0.846 | 1.000 | 0.974 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 71 | 1732.25 | 1561.48 | 2641.26 | 3018.76 | 5190.65 |
| generation_ms | 71 | 5161.96 | 3991.93 | 10148.72 | 12111.7 | 36174.18 |
| query_classification_ms | 80 | 0.04 | 0.0 | 0.0 | 0.0 | 1.03 |
| rerank_ms | 80 | 5638.09 | 5581.68 | 6700.98 | 7107.48 | 8972.65 |
| retrieval_bm25_search_ms | 80 | 6.3 | 5.59 | 8.55 | 12.28 | 33.7 |
| retrieval_dedup_diversity_ms | 80 | 2.63 | 2.46 | 3.75 | 4.83 | 13.1 |
| retrieval_expansion_ms | 10 | 5.27 | 4.5 | 6.2 | 11.37 | 11.37 |
| retrieval_fusion_ms | 80 | 0.25 | 0.25 | 0.34 | 0.39 | 0.89 |
| retrieval_hydrate_ms | 80 | 4.11 | 3.39 | 6.39 | 10.61 | 18.87 |
| retrieval_ms | 80 | 275.49 | 261.77 | 350.38 | 391.8 | 498.65 |
| retrieval_query_embedding_ms | 80 | 244.54 | 242.75 | 296.45 | 309.34 | 371.66 |
| retrieval_retrieval_total_ms | 80 | 275.47 | 263.35 | 351.86 | 391.49 | 490.13 |
| retrieval_vector_search_ms | 80 | 16.98 | 6.18 | 14.83 | 83.88 | 202.51 |
| spellcheck_ms | 80 | 433.82 | 0.48 | 1710.14 | 2014.28 | 2276.75 |
| wall_ms | 80 | 13248.36 | 12051.3 | 17495.3 | 20234.7 | 50783.7 |
