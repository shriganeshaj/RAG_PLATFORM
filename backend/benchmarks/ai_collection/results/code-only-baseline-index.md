# Quality evaluation: code-only-baseline-index

- profile: `default`  - run at 2026-10-26 05:36:26Z
- questions: 76 (63 answerable, 13 unanswerable); errors: 0
- K = 5; dataset: `items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.921 |
| answer fact recall | 0.929 |
| retrieval recall@K (chunk) | 0.795 |
| retrieval fact coverage@K | 0.802 |
| retrieval precision@K | 0.191 |
| retrieval MRR | 0.676 |
| retrieval nDCG@K | 0.694 |
| post-rerank fact coverage@K | 0.881 |
| context recall (final) | 0.873 |
| context precision (final) | 0.262 |
| faithfulness (LLM judge) | 0.986 |
| answer relevance (LLM judge) | 0.984 |
| citation precision | 0.764 |
| citation recall | 0.802 |
| answers carrying a citation | 0.936 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | 0.923 |
| hallucinated answer (unanswerable) | 0.077 |
| false abstention (answerable) | 0.032 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.192 | 0.927 | 1.000 |
| cross_doc | 6 | 0.833 | 0.833 | 0.667 | 0.436 | 0.311 | 0.656 | 0.944 |
| definition | 9 | 0.889 | 0.889 | 0.778 | 0.546 | 0.206 | 0.750 | 1.000 |
| exact_number | 13 | 1.000 | 1.000 | 0.923 | 0.776 | 0.334 | 0.839 | 1.000 |
| factual | 14 | 0.857 | 0.893 | 0.679 | 0.631 | 0.264 | 0.782 | 1.000 |
| multi_hop | 4 | 1.000 | 1.000 | 0.750 | 0.708 | 0.458 | 0.775 | 1.000 |
| procedural | 8 | 1.000 | 1.000 | 0.875 | 0.812 | 0.151 | 0.592 | 0.929 |
| table | 4 | 0.750 | 0.750 | 0.750 | 0.625 | 0.183 | 0.750 | 1.000 |
| unanswerable | 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 69 | 4465.1 | 3952.77 | 7399.4 | 8320.32 | 15199.4 |
| evidence_manifest_ms | 70 | 9.07 | 9.29 | 18.14 | 21.81 | 27.01 |
| generation_ms | 69 | 9827.42 | 8395.77 | 17370.15 | 19143.23 | 22282.89 |
| guardrail_output_ms | 69 | 6.99 | 3.43 | 16.47 | 17.13 | 26.92 |
| query_classification_ms | 76 | 0.2 | 0.0 | 0.0 | 1.51 | 4.2 |
| rerank_ms | 76 | 6924.68 | 6297.39 | 9702.83 | 10229.14 | 15022.16 |
| retrieval_bm25_search_ms | 76 | 27.79 | 28.85 | 37.36 | 46.99 | 66.01 |
| retrieval_dedup_diversity_ms | 76 | 10.3 | 9.86 | 17.12 | 18.94 | 24.01 |
| retrieval_exact_search_ms | 32 | 10.2 | 9.45 | 14.5 | 17.17 | 21.19 |
| retrieval_expansion_ms | 76 | 48.44 | 10.64 | 110.4 | 248.06 | 628.9 |
| retrieval_fusion_ms | 76 | 0.3 | 0.3 | 0.5 | 0.52 | 0.87 |
| retrieval_hydrate_ms | 76 | 8.38 | 7.25 | 13.82 | 16.02 | 32.95 |
| retrieval_ms | 76 | 834.15 | 722.91 | 1095.32 | 1482.92 | 3132.53 |
| retrieval_planned_fan_out_ms | 46 | 689.92 | 549.51 | 1048.41 | 1737.19 | 2868.66 |
| retrieval_planning_ms | 76 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 76 | 322.74 | 261.2 | 511.61 | 652.04 | 1132.3 |
| retrieval_retrieval_total_ms | 76 | 437.8 | 342.41 | 738.07 | 924.19 | 1221.08 |
| retrieval_vector_search_ms | 76 | 15.54 | 15.22 | 24.26 | 27.92 | 39.33 |
| spellcheck_ms | 76 | 927.08 | 0.0 | 3046.88 | 4215.44 | 7647.79 |
| wall_ms | 76 | 22290.49 | 22772.0 | 32257.1 | 34271.6 | 43116.0 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ab-01 | exact_number | yes | 1.0 | 1.0 | 32.3 |  |
| ab-02 | exact_number | yes | 1.0 | 1.0 | 12.9 |  |
| ab-03 | definition | NO | 1.0 | 1.0 | 12.2 | false abstention |
| ab-04 | definition | yes | 1.0 | 1.0 | 19.8 |  |
| ab-05 | procedural | yes | 1.0 | 1.0 | 27.5 |  |
| ab-06 | procedural | yes | 1.0 | 1.0 | 24.6 |  |
| ab-07 | factual | yes | 0.0 | 0.0 | 23.6 |  |
| ab-08 | exact_number | yes | 1.0 | 1.0 | 20.7 |  |
| ab-09 | factual | yes | 1.0 | 1.0 | 21.8 |  |
| ab-10 | definition | yes | 1.0 | 1.0 | 32.4 |  |
| ab-11 | definition | yes | 1.0 | 1.0 | 18.3 |  |
| ab-12 | comparison | yes | 1.0 | 1.0 | 32.9 |  |
| ab-13 | procedural | yes | 1.0 | 1.0 | 27.2 |  |
| ab-14 | cross_doc | yes | 1.0 | 1.0 | 24.1 |  |
| ab-15 | cross_doc | yes | 1.0 | 0.5 | 26.0 |  |
| ab-16 | unanswerable | yes |  |  | 6.6 |  |
| ab-17 | unanswerable | yes |  |  | 7.5 |  |
| ab-18 | unanswerable | yes |  |  | 8.7 |  |
| cs-01 | exact_number | yes | 1.0 | 1.0 | 24.0 |  |
| cs-02 | factual | yes | 1.0 | 1.0 | 23.6 |  |
| cs-03 | factual | yes | 1.0 | 1.0 | 21.3 |  |
| cs-04 | exact_number | yes | 0.0 | 0.0 | 27.6 |  |
| cs-05 | factual | yes | 1.0 | 1.0 | 22.5 |  |
| cs-06 | exact_number | yes | 1.0 | 1.0 | 24.3 |  |
| cs-07 | definition | yes | 1.0 | 1.0 | 22.8 |  |
| cs-08 | definition | yes | 1.0 | 1.0 | 34.3 |  |
| cs-09 | definition | yes | 0.0 | 0.0 | 30.3 |  |
| cs-10 | comparison | yes | 1.0 | 1.0 | 18.7 |  |
| cs-11 | procedural | yes | 1.0 | 1.0 | 31.8 |  |
| cs-12 | procedural | yes | 1.0 | 1.0 | 28.3 |  |
| cs-13 | procedural | yes | 0.0 | 0.0 | 29.2 |  |
| cs-14 | cross_doc | yes | 1.0 | 1.0 | 26.5 |  |
| cs-15 | cross_doc | yes | 1.0 | 0.5 | 20.2 |  |
| cs-16 | unanswerable | yes |  |  | 9.5 |  |
| cs-17 | unanswerable | yes |  |  | 12.5 |  |
| cs-18 | unanswerable | yes |  |  | 7.7 |  |
| ml-01 | factual | yes | 1.0 | 1.0 | 17.6 |  |
| ml-02 | exact_number | yes | 1.0 | 1.0 | 14.4 |  |
| ml-03 | exact_number | yes | 1.0 | 1.0 | 21.5 |  |
| ml-04 | exact_number | yes | 1.0 | 1.0 | 23.2 |  |
| ml-05 | table | yes | 1.0 | 1.0 | 16.4 |  |
| ml-06 | table | yes | 1.0 | 1.0 | 28.5 |  |
| ml-07 | factual | yes | 1.0 | 1.0 | 17.5 |  |
| ml-08 | definition | yes | 0.0 | 0.0 | 28.2 |  |
| ml-09 | procedural | yes | 1.0 | 1.0 | 21.7 |  |
| ml-10 | comparison | yes | 1.0 | 1.0 | 26.1 |  |
| ml-11 | exact_number | yes | 1.0 | 1.0 | 15.5 |  |
| ml-12 | factual | NO | 0.0 | 0.0 | 24.8 | answer fact recall 0.0 |
| ml-13 | multi_hop | yes | 1.0 | 0.5 | 29.0 |  |
| ml-14 | multi_hop | yes | 1.0 | 1.0 | 27.3 |  |
| ml-15 | multi_hop | yes | 1.0 | 0.5 | 23.4 |  |
| ml-16 | multi_hop | yes | 1.0 | 1.0 | 21.3 |  |
| ml-17 | unanswerable | yes |  |  | 28.0 |  |
| ml-18 | unanswerable | yes |  |  | 22.2 |  |
| ml-19 | unanswerable | yes |  |  | 8.4 |  |
| ml-20 | unanswerable | yes |  |  | 24.2 |  |
| rp-01 | factual | yes | 1.0 | 1.0 | 39.2 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 16.3 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 14.2 |  |
| rp-04 | exact_number | yes | 1.0 | 1.0 | 16.1 |  |
| rp-05 | table | NO | 0.0 | 0.0 | 19.9 | answer fact recall 0.0 |
| rp-06 | table | yes | 1.0 | 1.0 | 17.1 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 20.1 |  |
| rp-08 | procedural | yes | 1.0 | 1.0 | 27.2 |  |
| rp-09 | factual | yes | 1.0 | 1.0 | 27.4 |  |
| rp-10 | factual | yes | 1.0 | 1.0 | 36.4 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 31.4 |  |
| rp-12 | comparison | yes | 1.0 | 1.0 | 20.1 |  |
| rp-13 | factual | NO | 0.0 | 0.0 | 15.7 | answer fact recall 0.5 |
| rp-14 | factual | yes | 1.0 | 0.5 | 16.9 |  |
| rp-15 | factual | yes | 0.0 | 0.0 | 19.0 |  |
| rp-16 | cross_doc | yes | 1.0 | 0.5 | 24.8 |  |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 43.1 | false abstention |
| rp-18 | unanswerable | yes |  |  | 10.7 |  |
| rp-19 | unanswerable | NO |  |  | 34.5 | HALLUCINATED |
| rp-20 | unanswerable | yes |  |  | 10.6 |  |
