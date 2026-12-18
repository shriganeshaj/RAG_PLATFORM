# Quality evaluation: final-default

- profile: `default`  - run at 2026-10-22 15:56:50Z
- questions: 36 (33 answerable, 3 unanswerable); errors: 40
- K = 5; dataset: `items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.879 |
| answer fact recall | 0.909 |
| retrieval recall@K (chunk) | 0.760 |
| retrieval fact coverage@K | 0.773 |
| retrieval precision@K | 0.188 |
| retrieval MRR | 0.727 |
| retrieval nDCG@K | 0.707 |
| post-rerank fact coverage@K | 0.879 |
| context recall (final) | 0.879 |
| context precision (final) | 0.268 |
| faithfulness (LLM judge) | 1.000 |
| answer relevance (LLM judge) | 0.985 |
| citation precision | 0.719 |
| citation recall | 0.864 |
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
| comparison | 3 | 1.000 | 1.000 | 1.000 | 0.778 | 0.162 | 0.619 | 1.000 |
| cross_doc | 2 | 0.500 | 0.500 | 0.500 | 0.417 | 0.222 | 0.438 | 1.000 |
| definition | 2 | 1.000 | 1.000 | 0.500 | 0.500 | 0.083 | 0.417 | 1.000 |
| exact_number | 7 | 1.000 | 1.000 | 1.000 | 1.000 | 0.417 | 0.893 | 1.000 |
| factual | 9 | 0.778 | 0.833 | 0.667 | 0.611 | 0.203 | 0.639 | 1.000 |
| multi_hop | 4 | 0.750 | 0.875 | 0.625 | 0.708 | 0.424 | 0.754 | 1.000 |
| procedural | 2 | 1.000 | 1.000 | 1.000 | 0.750 | 0.183 | 0.667 | 1.000 |
| table | 4 | 1.000 | 1.000 | 0.750 | 0.750 | 0.232 | 0.950 | 1.000 |
| unanswerable | 3 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 35 | 4823.3 | 3714.47 | 9614.24 | 10447.67 | 20136.13 |
| evidence_manifest_ms | 35 | 8.26 | 6.0 | 19.44 | 20.04 | 30.28 |
| generation_ms | 35 | 11181.3 | 9880.68 | 22219.1 | 23327.21 | 25509.06 |
| guardrail_output_ms | 35 | 6.99 | 4.03 | 15.88 | 23.51 | 25.96 |
| query_classification_ms | 36 | 0.23 | 0.0 | 1.06 | 1.13 | 2.02 |
| rerank_ms | 36 | 7805.1 | 6942.53 | 11539.1 | 12731.99 | 15005.88 |
| retrieval_bm25_search_ms | 36 | 31.14 | 27.11 | 52.18 | 55.11 | 101.7 |
| retrieval_dedup_diversity_ms | 36 | 9.71 | 7.47 | 18.2 | 19.14 | 31.78 |
| retrieval_exact_search_ms | 12 | 11.64 | 12.93 | 21.88 | 21.88 | 23.27 |
| retrieval_expansion_ms | 36 | 62.69 | 12.07 | 210.77 | 277.14 | 863.07 |
| retrieval_fusion_ms | 36 | 0.38 | 0.43 | 0.66 | 0.67 | 0.73 |
| retrieval_hydrate_ms | 36 | 12.12 | 8.2 | 31.76 | 35.82 | 61.57 |
| retrieval_ms | 36 | 713.88 | 572.9 | 1037.59 | 1288.43 | 4294.46 |
| retrieval_planned_fan_out_ms | 26 | 523.45 | 393.33 | 553.46 | 754.01 | 4052.47 |
| retrieval_planning_ms | 36 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 36 | 140.41 | 120.47 | 212.54 | 264.88 | 288.2 |
| retrieval_retrieval_total_ms | 36 | 273.73 | 209.34 | 451.72 | 474.58 | 1228.85 |
| retrieval_vector_search_ms | 36 | 13.41 | 11.52 | 21.51 | 21.72 | 45.63 |
| spellcheck_ms | 36 | 494.85 | 8.21 | 1974.03 | 2356.37 | 3874.67 |
| wall_ms | 36 | 25603.81 | 23209.7 | 41564.5 | 42840.6 | 53533.3 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ab-01 | exact_number | ERR | | | 16.4 | HTTP 500: Internal Server Error |
| ab-02 | exact_number | ERR | | | 19.5 | HTTP 500: Internal Server Error |
| ab-03 | definition | ERR | | | 12.6 | HTTP 500: Internal Server Error |
| ab-04 | definition | ERR | | | 1.4 | HTTP 500: Internal Server Error |
| ab-05 | procedural | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| ab-06 | procedural | ERR | | | 1.3 | HTTP 500: Internal Server Error |
| ab-07 | factual | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| ab-08 | exact_number | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| ab-09 | factual | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| ab-10 | definition | ERR | | | 1.1 | HTTP 500: Internal Server Error |
| ab-11 | definition | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| ab-12 | comparison | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| ab-13 | procedural | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| ab-14 | cross_doc | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| ab-15 | cross_doc | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| ab-16 | unanswerable | ERR | | | 1.1 | HTTP 500: Internal Server Error |
| ab-17 | unanswerable | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| ab-18 | unanswerable | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-01 | exact_number | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-02 | factual | ERR | | | 1.2 | HTTP 500: Internal Server Error |
| cs-03 | factual | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| cs-04 | exact_number | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-05 | factual | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| cs-06 | exact_number | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-07 | definition | ERR | | | 1.1 | HTTP 500: Internal Server Error |
| cs-08 | definition | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| cs-09 | definition | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-10 | comparison | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-11 | procedural | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| cs-12 | procedural | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-13 | procedural | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-14 | cross_doc | ERR | | | 1.0 | HTTP 500: Internal Server Error |
| cs-15 | cross_doc | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| cs-16 | unanswerable | ERR | | | 0.8 | HTTP 500: Internal Server Error |
| cs-17 | unanswerable | ERR | | | 1.1 | HTTP 500: Internal Server Error |
| cs-18 | unanswerable | ERR | | | 0.9 | HTTP 500: Internal Server Error |
| ml-01 | factual | yes | 1.0 | 1.0 | 53.5 |  |
| ml-02 | exact_number | yes | 1.0 | 1.0 | 36.3 |  |
| ml-03 | exact_number | yes | 1.0 | 1.0 | 42.8 |  |
| ml-04 | exact_number | yes | 1.0 | 1.0 | 32.0 |  |
| ml-05 | table | yes | 1.0 | 1.0 | 17.2 |  |
| ml-06 | table | yes | 1.0 | 1.0 | 20.0 |  |
| ml-07 | factual | yes | 1.0 | 1.0 | 16.4 |  |
| ml-08 | definition | yes | 0.0 | 0.0 | 31.1 |  |
| ml-09 | procedural | yes | 1.0 | 1.0 | 26.1 |  |
| ml-10 | comparison | yes | 1.0 | 1.0 | 34.5 |  |
| ml-11 | exact_number | yes | 1.0 | 1.0 | 16.5 |  |
| ml-12 | factual | NO | 0.0 | 0.0 | 20.2 | answer fact recall 0.0 |
| ml-13 | multi_hop | yes | 1.0 | 0.5 | 29.1 |  |
| ml-14 | multi_hop | yes | 1.0 | 1.0 | 28.6 |  |
| ml-15 | multi_hop | yes | 1.0 | 0.5 | 23.2 |  |
| ml-16 | multi_hop | NO | 1.0 | 0.5 | 17.2 | answer fact recall 0.5 |
| ml-17 | unanswerable | ERR | | | 17099.6 | HTTP 500: Internal Server Error |
| ml-18 | unanswerable | ERR | | | 16.7 | HTTP 500: Internal Server Error |
| ml-19 | unanswerable | ERR | | | 15.4 | HTTP 500: Internal Server Error |
| ml-20 | unanswerable | ERR | | | 15.6 | HTTP 500: Internal Server Error |
| rp-01 | factual | yes | 1.0 | 1.0 | 23.2 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 15.1 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 11.9 |  |
| rp-04 | exact_number | yes | 1.0 | 1.0 | 15.7 |  |
| rp-05 | table | yes | 0.0 | 0.0 | 15.5 |  |
| rp-06 | table | yes | 1.0 | 1.0 | 22.1 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 19.9 |  |
| rp-08 | procedural | yes | 1.0 | 1.0 | 34.3 |  |
| rp-09 | factual | yes | 1.0 | 1.0 | 15.4 |  |
| rp-10 | factual | yes | 1.0 | 1.0 | 38.2 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 41.6 |  |
| rp-12 | comparison | yes | 1.0 | 1.0 | 24.6 |  |
| rp-13 | factual | NO | 0.0 | 0.0 | 22.8 | answer fact recall 0.5 |
| rp-14 | factual | yes | 1.0 | 1.0 | 18.2 |  |
| rp-15 | factual | yes | 0.0 | 0.0 | 19.3 |  |
| rp-16 | cross_doc | yes | 1.0 | 0.5 | 27.0 |  |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 44.8 | answer fact recall 0.0 |
| rp-18 | unanswerable | yes |  |  | 9.8 |  |
| rp-19 | unanswerable | NO |  |  | 35.2 | HALLUCINATED |
| rp-20 | unanswerable | yes |  |  | 22.1 |  |
