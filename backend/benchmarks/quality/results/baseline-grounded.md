# Quality evaluation: baseline-grounded

- profile: `grounded`  - run at 2026-10-13 10:14:46Z
- questions: 80 (69 answerable, 11 unanswerable); errors: 0
- K = 5; dataset: `data\benchmarks\quality\quality_benchmark.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.957 |
| answer fact recall | 0.964 |
| retrieval recall@K (chunk) | 0.987 |
| retrieval fact coverage@K | 0.981 |
| retrieval precision@K | 0.324 |
| retrieval MRR | 0.912 |
| retrieval nDCG@K | 0.920 |
| post-rerank fact coverage@K | 0.978 |
| context recall (final) | 0.978 |
| context precision (final) | 0.805 |
| faithfulness (LLM judge) | 0.988 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.946 |
| citation recall | 0.964 |
| answers carrying a citation | 0.986 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | 0.833 |
| correct abstention (unanswerable) | 0.909 |
| hallucinated answer (unanswerable) | 0.091 |
| false abstention (answerable) | 0.015 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 10 | 1.000 | 1.000 | 0.900 | 0.815 | 0.615 | 0.832 | 0.988 |
| conflict | 9 | 0.778 | 0.833 | 1.000 | 0.815 | 0.944 | 1.000 | 1.000 |
| cross_document | 5 | 1.000 | 1.000 | 0.933 | 0.867 | 0.950 | 1.000 | 1.000 |
| factual | 15 | 1.000 | 1.000 | 1.000 | 1.000 | 0.791 | 0.950 | 1.000 |
| identifier | 6 | 1.000 | 1.000 | 1.000 | 0.833 | 0.917 | 1.000 | 1.000 |
| insufficient | 11 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| multi_hop | 6 | 1.000 | 1.000 | 1.000 | 0.917 | 0.764 | 0.889 | 1.000 |
| procedural | 5 | 1.000 | 1.000 | 1.000 | 1.000 | 0.733 | 0.880 | 1.000 |
| table | 13 | 0.923 | 0.923 | 1.000 | 0.962 | 0.808 | 1.000 | 0.946 |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| answer_planning_ms | 71 | 1887.84 | 1592.44 | 2339.73 | 2722.17 | 10786.66 |
| claim_verification_ms | 71 | 22692.49 | 16040.07 | 49500.91 | 71615.47 | 106698.68 |
| evaluation_ms | 71 | 1712.12 | 1281.99 | 2133.68 | 2338.56 | 12375.57 |
| evidence_assembly_ms | 71 | 0.32 | 0.0 | 1.0 | 1.57 | 5.74 |
| generation_ms | 71 | 4990.99 | 3892.82 | 10028.1 | 11194.5 | 17933.46 |
| query_classification_ms | 80 | 0.38 | 0.0 | 1.0 | 1.03 | 10.0 |
| rerank_ms | 80 | 4921.48 | 4822.24 | 5396.57 | 5485.59 | 14949.35 |
| retrieval_bm25_search_ms | 65 | 17.77 | 13.1 | 33.77 | 47.87 | 91.54 |
| retrieval_dedup_diversity_ms | 65 | 6.84 | 5.49 | 12.77 | 14.88 | 30.28 |
| retrieval_expansion_ms | 9 | 12.74 | 10.51 | 17.66 | 30.17 | 30.17 |
| retrieval_fusion_ms | 65 | 0.41 | 0.41 | 0.54 | 0.55 | 1.44 |
| retrieval_hydrate_ms | 65 | 9.5 | 7.99 | 16.77 | 21.59 | 25.81 |
| retrieval_ms | 80 | 369.22 | 308.21 | 605.02 | 699.13 | 1372.85 |
| retrieval_planning_ms | 80 | 712.39 | 0.0 | 3560.86 | 4202.19 | 4514.64 |
| retrieval_query_embedding_ms | 65 | 239.56 | 235.53 | 306.7 | 311.38 | 397.63 |
| retrieval_retrieval_total_ms | 65 | 301.28 | 291.62 | 376.08 | 451.21 | 767.53 |
| retrieval_vector_search_ms | 65 | 25.43 | 12.62 | 38.99 | 44.41 | 390.76 |
| spellcheck_ms | 80 | 406.2 | 1.0 | 1483.13 | 1771.42 | 1933.05 |
| wall_ms | 80 | 36115.03 | 31826.3 | 66671.8 | 94491.5 | 126666.3 |
