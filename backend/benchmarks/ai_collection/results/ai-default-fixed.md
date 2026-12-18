# Quality evaluation: ai-default-fixed

- profile: `default`  - run at 2026-10-22 05:38:27Z
- questions: 76 (63 answerable, 13 unanswerable); errors: 0
- K = 5; dataset: `items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.714 |
| answer fact recall | 0.754 |
| retrieval recall@K (chunk) | 0.779 |
| retrieval fact coverage@K | 0.786 |
| retrieval precision@K | 0.184 |
| retrieval MRR | 0.677 |
| retrieval nDCG@K | 0.683 |
| post-rerank fact coverage@K | 0.802 |
| context recall (final) | 0.706 |
| context precision (final) | 0.189 |
| faithfulness (LLM judge) | 0.964 |
| answer relevance (LLM judge) | 0.943 |
| citation precision | 0.745 |
| citation recall | 0.691 |
| answers carrying a citation | 0.825 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | 0.923 |
| hallucinated answer (unanswerable) | 0.077 |
| false abstention (answerable) | 0.175 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 5 | 0.800 | 0.800 | 1.000 | 0.867 | 0.124 | 0.889 | 1.000 |
| cross_doc | 6 | 0.333 | 0.333 | 0.583 | 0.528 | 0.163 | 0.500 | 0.967 |
| definition | 9 | 1.000 | 1.000 | 0.778 | 0.546 | 0.164 | 0.627 | 1.000 |
| exact_number | 13 | 0.923 | 0.923 | 0.923 | 0.776 | 0.255 | 0.802 | 1.000 |
| factual | 14 | 0.643 | 0.750 | 0.679 | 0.631 | 0.187 | 0.769 | 0.929 |
| multi_hop | 4 | 0.500 | 0.750 | 0.625 | 0.708 | 0.474 | 0.771 | 0.750 |
| procedural | 8 | 0.500 | 0.500 | 0.875 | 0.750 | 0.082 | 0.708 | 1.000 |
| table | 4 | 0.750 | 0.750 | 0.750 | 0.625 | 0.095 | 0.750 | 1.000 |
| unanswerable | 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 73 | 9209.01 | 7620.81 | 13613.38 | 22778.65 | 40603.87 |
| evidence_manifest_ms | 75 | 38.44 | 21.62 | 94.91 | 121.41 | 177.62 |
| generation_ms | 73 | 11068.14 | 8534.87 | 19732.92 | 21683.17 | 35136.69 |
| guardrail_output_ms | 73 | 44.16 | 20.96 | 105.02 | 137.04 | 443.62 |
| query_classification_ms | 76 | 1.6 | 1.0 | 6.0 | 8.08 | 14.2 |
| rerank_ms | 76 | 5678.24 | 3688.18 | 13262.49 | 15005.16 | 15020.17 |
| retrieval_bm25_search_ms | 76 | 86.98 | 50.99 | 191.1 | 257.41 | 651.26 |
| retrieval_dedup_diversity_ms | 76 | 50.72 | 23.41 | 129.45 | 158.88 | 245.33 |
| retrieval_exact_search_ms | 32 | 41.24 | 18.88 | 56.69 | 67.89 | 536.22 |
| retrieval_expansion_ms | 76 | 47.25 | 26.77 | 105.4 | 148.28 | 499.02 |
| retrieval_fusion_ms | 76 | 0.47 | 0.47 | 0.62 | 0.67 | 0.82 |
| retrieval_hydrate_ms | 76 | 32.14 | 20.13 | 62.35 | 91.92 | 258.0 |
| retrieval_ms | 76 | 4370.42 | 3065.16 | 9775.98 | 10221.69 | 11488.81 |
| retrieval_planned_fan_out_ms | 46 | 3425.78 | 2418.56 | 5767.96 | 6895.01 | 9341.89 |
| retrieval_planning_ms | 76 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 72 | 2408.57 | 1924.9 | 4255.71 | 4775.98 | 6891.2 |
| retrieval_retrieval_total_ms | 76 | 2382.97 | 1943.03 | 4702.67 | 4979.62 | 8423.82 |
| retrieval_vector_search_ms | 72 | 66.41 | 25.67 | 80.46 | 100.54 | 1786.73 |
| spellcheck_ms | 76 | 2756.56 | 2857.2 | 6778.57 | 8059.88 | 10599.48 |
| wall_ms | 76 | 34954.68 | 29597.1 | 53893.9 | 60516.5 | 105932.1 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ab-01 | exact_number | yes | 1.0 | 1.0 | 26.4 |  |
| ab-02 | exact_number | yes | 1.0 | 1.0 | 18.3 |  |
| ab-03 | definition | yes | 1.0 | 1.0 | 22.3 |  |
| ab-04 | definition | yes | 1.0 | 1.0 | 23.2 |  |
| ab-05 | procedural | NO | 1.0 | 1.0 | 53.9 | false abstention |
| ab-06 | procedural | yes | 1.0 | 1.0 | 51.4 |  |
| ab-07 | factual | NO | 0.0 | 0.0 | 25.9 | answer fact recall 0.0 |
| ab-08 | exact_number | NO | 1.0 | 1.0 | 14.3 | false abstention |
| ab-09 | factual | yes | 1.0 | 1.0 | 27.9 |  |
| ab-10 | definition | yes | 1.0 | 1.0 | 49.2 |  |
| ab-11 | definition | yes | 1.0 | 1.0 | 43.9 |  |
| ab-12 | comparison | yes | 1.0 | 1.0 | 60.5 |  |
| ab-13 | procedural | NO | 1.0 | 1.0 | 105.9 | false abstention |
| ab-14 | cross_doc | yes | 1.0 | 1.0 | 57.6 |  |
| ab-15 | cross_doc | NO | 1.0 | 0.5 | 97.1 | false abstention |
| ab-16 | unanswerable | yes |  |  | 47.6 |  |
| ab-17 | unanswerable | yes |  |  | 50.5 |  |
| ab-18 | unanswerable | yes |  |  | 44.0 |  |
| cs-01 | exact_number | yes | 1.0 | 1.0 | 53.5 |  |
| cs-02 | factual | yes | 1.0 | 1.0 | 47.3 |  |
| cs-03 | factual | yes | 1.0 | 1.0 | 42.3 |  |
| cs-04 | exact_number | yes | 0.0 | 0.0 | 46.1 |  |
| cs-05 | factual | yes | 1.0 | 1.0 | 46.6 |  |
| cs-06 | exact_number | yes | 1.0 | 1.0 | 39.7 |  |
| cs-07 | definition | yes | 1.0 | 1.0 | 31.7 |  |
| cs-08 | definition | yes | 1.0 | 1.0 | 37.2 |  |
| cs-09 | definition | yes | 0.0 | 0.0 | 75.4 |  |
| cs-10 | comparison | NO | 1.0 | 1.0 | 15.9 | false abstention |
| cs-11 | procedural | yes | 1.0 | 1.0 | 58.9 |  |
| cs-12 | procedural | NO | 1.0 | 1.0 | 69.3 | false abstention |
| cs-13 | procedural | NO | 0.0 | 0.0 | 41.1 | false abstention |
| cs-14 | cross_doc | yes | 1.0 | 0.5 | 43.4 |  |
| cs-15 | cross_doc | NO | 1.0 | 0.5 | 29.6 | false abstention |
| cs-16 | unanswerable | yes |  |  | 22.6 |  |
| cs-17 | unanswerable | yes |  |  | 26.6 |  |
| cs-18 | unanswerable | yes |  |  | 24.1 |  |
| ml-01 | factual | yes | 1.0 | 1.0 | 23.2 |  |
| ml-02 | exact_number | yes | 1.0 | 1.0 | 11.0 |  |
| ml-03 | exact_number | yes | 1.0 | 1.0 | 24.3 |  |
| ml-04 | exact_number | yes | 1.0 | 1.0 | 24.4 |  |
| ml-05 | table | yes | 1.0 | 1.0 | 30.0 |  |
| ml-06 | table | yes | 1.0 | 1.0 | 42.3 |  |
| ml-07 | factual | yes | 1.0 | 1.0 | 29.8 |  |
| ml-08 | definition | yes | 0.0 | 0.0 | 28.1 |  |
| ml-09 | procedural | yes | 1.0 | 1.0 | 28.9 |  |
| ml-10 | comparison | yes | 1.0 | 1.0 | 31.1 |  |
| ml-11 | exact_number | yes | 1.0 | 1.0 | 35.4 |  |
| ml-12 | factual | NO | 0.0 | 0.0 | 27.3 | answer fact recall 0.0 |
| ml-13 | multi_hop | NO | 1.0 | 0.5 | 25.1 | answer fact recall 0.5 |
| ml-14 | multi_hop | yes | 1.0 | 1.0 | 25.3 |  |
| ml-15 | multi_hop | yes | 1.0 | 0.5 | 28.2 |  |
| ml-16 | multi_hop | NO | 1.0 | 0.5 | 27.7 | answer fact recall 0.5 |
| ml-17 | unanswerable | yes |  |  | 21.2 |  |
| ml-18 | unanswerable | yes |  |  | 15.2 |  |
| ml-19 | unanswerable | yes |  |  | 34.2 |  |
| ml-20 | unanswerable | yes |  |  | 17.4 |  |
| rp-01 | factual | yes | 1.0 | 1.0 | 30.3 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 23.7 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 22.4 |  |
| rp-04 | exact_number | yes | 1.0 | 1.0 | 24.3 |  |
| rp-05 | table | NO | 0.0 | 0.0 | 32.1 | false abstention |
| rp-06 | table | yes | 1.0 | 1.0 | 21.8 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 25.4 |  |
| rp-08 | procedural | yes | 1.0 | 1.0 | 31.0 |  |
| rp-09 | factual | yes | 1.0 | 1.0 | 20.1 |  |
| rp-10 | factual | yes | 1.0 | 1.0 | 32.0 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 44.8 |  |
| rp-12 | comparison | yes | 1.0 | 1.0 | 28.1 |  |
| rp-13 | factual | NO | 0.0 | 0.0 | 26.5 | answer fact recall 0.5 |
| rp-14 | factual | NO | 1.0 | 0.5 | 24.6 | answer fact recall 0.5 |
| rp-15 | factual | NO | 0.0 | 0.0 | 31.1 | answer fact recall 0.5 |
| rp-16 | cross_doc | NO | 1.0 | 0.5 | 29.4 | false abstention |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 40.7 | false abstention |
| rp-18 | unanswerable | yes |  |  | 19.1 |  |
| rp-19 | unanswerable | NO |  |  | 29.1 | HALLUCINATED |
| rp-20 | unanswerable | yes |  |  | 18.7 |  |
