# Quality evaluation: ai-default

- profile: `default`  - run at 2026-10-22 04:43:22Z
- questions: 76 (63 answerable, 13 unanswerable); errors: 0
- K = 5; dataset: `items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.714 |
| answer fact recall | 0.746 |
| retrieval recall@K (chunk) | 0.779 |
| retrieval fact coverage@K | 0.786 |
| retrieval precision@K | 0.184 |
| retrieval MRR | 0.676 |
| retrieval nDCG@K | 0.684 |
| post-rerank fact coverage@K | 0.825 |
| context recall (final) | 0.714 |
| context precision (final) | 0.181 |
| faithfulness (LLM judge) | 0.960 |
| answer relevance (LLM judge) | 0.960 |
| citation precision | 0.757 |
| citation recall | 0.675 |
| answers carrying a citation | 0.794 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | 0.231 |
| hallucinated answer (unanswerable) | 0.769 |
| false abstention (answerable) | 0.143 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 5 | 0.600 | 0.600 | 1.000 | 0.867 | 0.084 | 0.741 | 1.000 |
| cross_doc | 6 | 0.333 | 0.333 | 0.583 | 0.436 | 0.163 | 0.500 | 0.889 |
| definition | 9 | 1.000 | 1.000 | 0.778 | 0.546 | 0.278 | 0.719 | 1.000 |
| exact_number | 13 | 0.923 | 0.923 | 0.923 | 0.776 | 0.255 | 0.828 | 0.979 |
| factual | 14 | 0.643 | 0.714 | 0.679 | 0.631 | 0.116 | 0.740 | 0.929 |
| multi_hop | 4 | 0.500 | 0.750 | 0.625 | 0.708 | 0.256 | 0.646 | 0.875 |
| procedural | 8 | 0.625 | 0.625 | 0.875 | 0.812 | 0.123 | 0.900 | 1.000 |
| table | 4 | 0.750 | 0.750 | 0.750 | 0.625 | 0.150 | 0.750 | 1.000 |
| unanswerable | 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 72 | 6371.55 | 5379.28 | 8884.5 | 19235.46 | 21227.46 |
| evidence_manifest_ms | 75 | 12.22 | 9.14 | 23.54 | 27.75 | 83.96 |
| generation_ms | 72 | 8741.83 | 7143.97 | 15793.72 | 21829.23 | 33727.99 |
| guardrail_output_ms | 72 | 9.66 | 7.88 | 20.4 | 23.43 | 36.4 |
| query_classification_ms | 76 | 0.07 | 0.0 | 0.0 | 0.0 | 1.59 |
| rerank_ms | 76 | 4024.78 | 1471.04 | 10510.17 | 15004.24 | 15015.94 |
| retrieval_bm25_search_ms | 76 | 30.2 | 29.33 | 53.36 | 59.9 | 129.66 |
| retrieval_dedup_diversity_ms | 76 | 14.18 | 11.44 | 24.28 | 25.61 | 78.09 |
| retrieval_exact_search_ms | 32 | 12.57 | 11.24 | 21.41 | 28.31 | 34.66 |
| retrieval_expansion_ms | 76 | 13.5 | 11.55 | 25.02 | 38.28 | 49.07 |
| retrieval_fusion_ms | 76 | 0.29 | 0.34 | 0.46 | 0.49 | 0.55 |
| retrieval_hydrate_ms | 76 | 10.13 | 8.68 | 22.14 | 32.1 | 41.16 |
| retrieval_ms | 76 | 1889.82 | 2049.57 | 2903.92 | 3415.86 | 6958.53 |
| retrieval_planned_fan_out_ms | 46 | 1853.52 | 1983.62 | 2449.84 | 4190.3 | 6000.09 |
| retrieval_planning_ms | 76 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 76 | 1160.95 | 1252.93 | 1938.36 | 2054.48 | 2581.25 |
| retrieval_retrieval_total_ms | 76 | 1251.82 | 1344.04 | 2122.96 | 2227.23 | 2975.75 |
| retrieval_vector_search_ms | 76 | 17.28 | 13.31 | 31.73 | 47.65 | 68.49 |
| spellcheck_ms | 76 | 1607.95 | 1994.64 | 3208.57 | 3434.13 | 5246.38 |
| wall_ms | 76 | 22683.34 | 20273.1 | 38111.6 | 45874.8 | 64807.0 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ab-01 | exact_number | yes | 1.0 | 1.0 | 20.3 |  |
| ab-02 | exact_number | yes | 1.0 | 1.0 | 14.5 |  |
| ab-03 | definition | yes | 1.0 | 1.0 | 19.0 |  |
| ab-04 | definition | yes | 1.0 | 1.0 | 19.4 |  |
| ab-05 | procedural | NO | 1.0 | 1.0 | 54.6 | false abstention |
| ab-06 | procedural | yes | 1.0 | 1.0 | 30.6 |  |
| ab-07 | factual | NO | 0.0 | 0.0 | 10.8 | answer fact recall 0.0 |
| ab-08 | exact_number | NO | 1.0 | 1.0 | 3.4 | false abstention |
| ab-09 | factual | yes | 1.0 | 1.0 | 15.9 |  |
| ab-10 | definition | yes | 1.0 | 1.0 | 21.3 |  |
| ab-11 | definition | yes | 1.0 | 1.0 | 16.7 |  |
| ab-12 | comparison | yes | 1.0 | 1.0 | 25.7 |  |
| ab-13 | procedural | yes | 1.0 | 1.0 | 40.6 |  |
| ab-14 | cross_doc | yes | 1.0 | 1.0 | 19.0 |  |
| ab-15 | cross_doc | NO | 1.0 | 0.5 | 64.8 | false abstention |
| ab-16 | unanswerable | yes |  |  | 5.4 |  |
| ab-17 | unanswerable | NO |  |  | 16.0 | HALLUCINATED |
| ab-18 | unanswerable | NO |  |  | 13.7 | HALLUCINATED |
| cs-01 | exact_number | yes | 1.0 | 1.0 | 22.6 |  |
| cs-02 | factual | yes | 1.0 | 1.0 | 19.6 |  |
| cs-03 | factual | yes | 1.0 | 1.0 | 22.1 |  |
| cs-04 | exact_number | yes | 0.0 | 0.0 | 18.6 |  |
| cs-05 | factual | yes | 1.0 | 1.0 | 21.1 |  |
| cs-06 | exact_number | yes | 1.0 | 1.0 | 19.7 |  |
| cs-07 | definition | yes | 1.0 | 1.0 | 29.3 |  |
| cs-08 | definition | yes | 1.0 | 1.0 | 24.4 |  |
| cs-09 | definition | yes | 0.0 | 0.0 | 34.4 |  |
| cs-10 | comparison | NO | 1.0 | 1.0 | 8.1 | false abstention |
| cs-11 | procedural | NO | 1.0 | 1.0 | 58.2 | false abstention |
| cs-12 | procedural | NO | 1.0 | 1.0 | 57.2 | false abstention |
| cs-13 | procedural | yes | 0.0 | 0.0 | 31.3 |  |
| cs-14 | cross_doc | yes | 1.0 | 0.5 | 14.9 |  |
| cs-15 | cross_doc | NO | 1.0 | 0.5 | 12.3 | answer fact recall 0.0 |
| cs-16 | unanswerable | NO |  |  | 9.1 | HALLUCINATED |
| cs-17 | unanswerable | NO |  |  | 12.7 | HALLUCINATED |
| cs-18 | unanswerable | NO |  |  | 10.2 | HALLUCINATED |
| ml-01 | factual | yes | 1.0 | 1.0 | 20.2 |  |
| ml-02 | exact_number | yes | 1.0 | 1.0 | 15.2 |  |
| ml-03 | exact_number | yes | 1.0 | 1.0 | 21.1 |  |
| ml-04 | exact_number | yes | 1.0 | 1.0 | 23.3 |  |
| ml-05 | table | yes | 1.0 | 1.0 | 23.5 |  |
| ml-06 | table | yes | 1.0 | 1.0 | 24.4 |  |
| ml-07 | factual | yes | 1.0 | 1.0 | 23.8 |  |
| ml-08 | definition | yes | 0.0 | 0.0 | 26.0 |  |
| ml-09 | procedural | yes | 1.0 | 1.0 | 23.7 |  |
| ml-10 | comparison | yes | 1.0 | 1.0 | 28.9 |  |
| ml-11 | exact_number | yes | 1.0 | 1.0 | 23.1 |  |
| ml-12 | factual | NO | 0.0 | 0.0 | 22.7 | answer fact recall 0.0 |
| ml-13 | multi_hop | NO | 1.0 | 0.5 | 21.6 | answer fact recall 0.5 |
| ml-14 | multi_hop | yes | 1.0 | 1.0 | 32.4 |  |
| ml-15 | multi_hop | yes | 1.0 | 0.5 | 16.3 |  |
| ml-16 | multi_hop | NO | 1.0 | 0.5 | 16.1 | answer fact recall 0.5 |
| ml-17 | unanswerable | NO |  |  | 10.1 | HALLUCINATED |
| ml-18 | unanswerable | NO |  |  | 8.3 | HALLUCINATED |
| ml-19 | unanswerable | yes |  |  | 25.2 |  |
| ml-20 | unanswerable | NO |  |  | 11.2 | HALLUCINATED |
| rp-01 | factual | yes | 1.0 | 1.0 | 21.9 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 13.2 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 16.6 |  |
| rp-04 | exact_number | yes | 1.0 | 1.0 | 14.9 |  |
| rp-05 | table | NO | 0.0 | 0.0 | 19.5 | answer fact recall 0.0 |
| rp-06 | table | yes | 1.0 | 1.0 | 14.2 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 19.8 |  |
| rp-08 | procedural | yes | 1.0 | 1.0 | 28.8 |  |
| rp-09 | factual | yes | 1.0 | 1.0 | 18.0 |  |
| rp-10 | factual | yes | 1.0 | 1.0 | 29.8 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 43.4 |  |
| rp-12 | comparison | NO | 1.0 | 1.0 | 30.0 | false abstention |
| rp-13 | factual | NO | 0.0 | 0.0 | 45.9 | false abstention |
| rp-14 | factual | NO | 1.0 | 0.5 | 20.8 | answer fact recall 0.5 |
| rp-15 | factual | NO | 0.0 | 0.0 | 19.9 | answer fact recall 0.5 |
| rp-16 | cross_doc | NO | 1.0 | 0.5 | 19.9 | answer fact recall 0.0 |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 38.1 | false abstention |
| rp-18 | unanswerable | yes |  |  | 14.8 |  |
| rp-19 | unanswerable | NO |  |  | 23.4 | HALLUCINATED |
| rp-20 | unanswerable | NO |  |  | 16.7 | HALLUCINATED |
