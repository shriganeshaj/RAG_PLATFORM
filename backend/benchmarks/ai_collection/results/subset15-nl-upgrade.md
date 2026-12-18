# Quality evaluation: subset15-nl-upgrade

- profile: `default`  - run at 2026-11-02 07:11:42Z
- questions: 15 (12 answerable, 3 unanswerable); errors: 0
- K = 5; dataset: `subset_items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.917 |
| answer fact recall | 0.917 |
| retrieval recall@K (chunk) | 0.688 |
| retrieval fact coverage@K | 0.708 |
| retrieval precision@K | 0.167 |
| retrieval MRR | 0.597 |
| retrieval nDCG@K | 0.596 |
| post-rerank fact coverage@K | 0.875 |
| context recall (final) | 0.875 |
| context precision (final) | 0.293 |
| faithfulness (LLM judge) | 1.000 |
| answer relevance (LLM judge) | 1.000 |
| citation precision | 0.661 |
| citation recall | 0.833 |
| answers carrying a citation | 1.000 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | 0.667 |
| hallucinated answer (unanswerable) | 0.333 |
| false abstention (answerable) | 0.000 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 1 | 1.000 | 1.000 | 1.000 | 1.000 | 0.125 | 0.500 | 1.000 |
| cross_doc | 2 | 0.500 | 0.500 | 0.500 | 0.417 | 0.222 | 0.464 | 1.000 |
| definition | 2 | 1.000 | 1.000 | 0.500 | 0.500 | 0.083 | 0.417 | 1.000 |
| exact_number | 2 | 1.000 | 1.000 | 1.000 | 1.000 | 0.667 | 1.000 | 1.000 |
| factual | 2 | 1.000 | 1.000 | 1.000 | 0.750 | 0.171 | 0.750 | 1.000 |
| multi_hop | 1 | 1.000 | 1.000 | 0.500 | 0.333 | 0.600 | 0.750 | 1.000 |
| procedural | 1 | 1.000 | 1.000 | 1.000 | 0.500 | 0.167 | 0.417 | 1.000 |
| table | 1 | 1.000 | 1.000 | 0.000 | 0.000 | 0.333 | 1.000 | 1.000 |
| unanswerable | 3 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 14 | 23379.64 | 24708.34 | 31142.95 | 31142.95 | 32348.87 |
| evidence_manifest_ms | 14 | 10.83 | 6.94 | 27.12 | 27.12 | 29.88 |
| generation_ms | 14 | 33062.72 | 32139.87 | 56730.17 | 56730.17 | 62102.33 |
| guardrail_output_ms | 14 | 9.81 | 10.47 | 18.12 | 18.12 | 19.5 |
| query_classification_ms | 15 | 0.57 | 0.0 | 1.3 | 1.3 | 1.99 |
| rerank_ms | 15 | 30609.47 | 30027.17 | 37427.26 | 37427.26 | 58991.96 |
| retrieval_bm25_search_ms | 15 | 75.81 | 80.29 | 162.07 | 162.07 | 164.16 |
| retrieval_dedup_diversity_ms | 15 | 10.17 | 7.94 | 20.68 | 20.68 | 22.33 |
| retrieval_exact_search_ms | 4 | 25.1 | 30.28 | 38.58 | 38.58 | 38.58 |
| retrieval_expansion_ms | 15 | 288.55 | 25.77 | 746.05 | 746.05 | 1833.61 |
| retrieval_fusion_ms | 15 | 0.45 | 0.48 | 0.61 | 0.61 | 0.87 |
| retrieval_hydrate_ms | 15 | 16.29 | 13.18 | 42.7 | 42.7 | 46.86 |
| retrieval_ms | 15 | 3223.41 | 3340.93 | 6193.21 | 6193.21 | 7004.68 |
| retrieval_planned_fan_out_ms | 11 | 3846.48 | 4156.3 | 5777.75 | 6699.2 | 6699.2 |
| retrieval_planning_ms | 15 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 15 | 382.44 | 325.61 | 680.69 | 680.69 | 711.65 |
| retrieval_retrieval_total_ms | 15 | 813.71 | 565.29 | 1517.89 | 1517.89 | 2436.85 |
| retrieval_vector_search_ms | 15 | 33.31 | 33.46 | 47.97 | 47.97 | 53.31 |
| spellcheck_ms | 15 | 3934.68 | 2.01 | 21428.04 | 21428.04 | 21428.21 |
| wall_ms | 15 | 91555.95 | 93906.1 | 119269.2 | 119269.2 | 142524.1 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ml-08 | definition | yes | 0.0 | 0.0 | 76.5 |  |
| ml-13 | multi_hop | yes | 1.0 | 0.5 | 52.5 |  |
| rp-01 | factual | yes | 1.0 | 1.0 | 102.6 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 114.6 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 99.7 |  |
| rp-05 | table | yes | 0.0 | 0.0 | 79.4 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 93.9 |  |
| rp-08 | procedural | yes | 1.0 | 1.0 | 119.3 |  |
| rp-09 | factual | yes | 1.0 | 1.0 | 49.3 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 142.5 |  |
| rp-16 | cross_doc | yes | 1.0 | 0.5 | 103.5 |  |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 85.7 | answer fact recall 0.0 |
| rp-18 | unanswerable | yes |  |  | 55.5 |  |
| rp-19 | unanswerable | NO |  |  | 117.6 | HALLUCINATED |
| rp-20 | unanswerable | yes |  |  | 80.8 |  |
