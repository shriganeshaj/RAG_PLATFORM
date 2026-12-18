# Quality evaluation: smoke

- profile: `default`  - run at 2026-10-13 09:46:49Z
- questions: 6 (5 answerable, 1 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 1.000 |
| answer fact recall | 1.000 |
| retrieval recall@K (chunk) | 1.000 |
| retrieval fact coverage@K | 1.000 |
| retrieval precision@K | 0.280 |
| retrieval MRR | 0.900 |
| retrieval nDCG@K | 0.910 |
| post-rerank fact coverage@K | 1.000 |
| context recall (final) | 1.000 |
| context precision (final) | 0.767 |
| faithfulness (LLM judge) | 0.933 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.886 |
| citation recall | 1.000 |
| answers carrying a citation | 1.000 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 1.000 |
| correct abstention (unanswerable) | 1.000 |
| hallucinated answer (unanswerable) | 0.000 |
| false abstention (answerable) | 0.000 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| conflict | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| factual | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 0.333 | 0.429 | 1.000 |
| identifier | 1 | 1.000 | 1.000 | 1.000 | 0.500 | 0.500 | 1.000 | 1.000 |
| insufficient | 1 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| table | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.667 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 5 | 1248.78 | 1192.65 | 1558.45 | 1558.45 | 1558.45 |
| generation_ms | 5 | 3634.95 | 3734.71 | 6239.36 | 6239.36 | 6239.36 |
| query_classification_ms | 6 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| rerank_ms | 6 | 5493.49 | 5597.75 | 5789.54 | 5792.7 | 5792.7 |
| retrieval_bm25_search_ms | 6 | 14.97 | 7.9 | 22.16 | 26.43 | 26.43 |
| retrieval_dedup_diversity_ms | 6 | 4.93 | 4.18 | 5.29 | 8.44 | 8.44 |
| retrieval_fusion_ms | 6 | 0.4 | 0.39 | 0.45 | 0.48 | 0.48 |
| retrieval_hydrate_ms | 6 | 11.84 | 9.68 | 17.26 | 20.57 | 20.57 |
| retrieval_ms | 6 | 409.93 | 391.86 | 487.38 | 494.42 | 494.42 |
| retrieval_query_embedding_ms | 6 | 312.22 | 268.74 | 398.74 | 406.14 | 406.14 |
| retrieval_retrieval_total_ms | 6 | 407.14 | 387.54 | 479.51 | 479.66 | 479.66 |
| retrieval_vector_search_ms | 6 | 62.78 | 30.55 | 107.34 | 176.48 | 176.48 |
| spellcheck_ms | 6 | 527.01 | 703.17 | 705.63 | 1048.93 | 1048.93 |
| wall_ms | 6 | 14370.13 | 13931.6 | 17025.4 | 18266.5 | 18266.5 |
