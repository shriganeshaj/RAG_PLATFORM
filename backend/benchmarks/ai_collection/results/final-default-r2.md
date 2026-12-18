# Quality evaluation: final-default-r2

- profile: `default`  - run at 2026-10-26 04:37:39Z
- questions: 76 (63 answerable, 13 unanswerable); errors: 0
- K = 5; dataset: `items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.921 |
| answer fact recall | 0.944 |
| retrieval recall@K (chunk) | 0.835 |
| retrieval fact coverage@K | 0.841 |
| retrieval precision@K | 0.194 |
| retrieval MRR | 0.741 |
| retrieval nDCG@K | 0.747 |
| post-rerank fact coverage@K | 0.929 |
| context recall (final) | 0.929 |
| context precision (final) | 0.277 |
| faithfulness (LLM judge) | 0.998 |
| answer relevance (LLM judge) | 0.996 |
| citation precision | 0.759 |
| citation recall | 0.921 |
| answers carrying a citation | 1.000 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | 0.846 |
| hallucinated answer (unanswerable) | 0.154 |
| false abstention (answerable) | 0.000 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.156 | 0.776 | 1.000 |
| cross_doc | 6 | 0.667 | 0.750 | 0.583 | 0.458 | 0.284 | 0.569 | 1.000 |
| definition | 9 | 1.000 | 1.000 | 0.778 | 0.583 | 0.379 | 0.836 | 1.000 |
| exact_number | 13 | 1.000 | 1.000 | 1.000 | 0.910 | 0.351 | 0.840 | 1.000 |
| factual | 14 | 0.857 | 0.893 | 0.786 | 0.714 | 0.227 | 0.705 | 1.000 |
| multi_hop | 4 | 0.750 | 0.875 | 0.625 | 0.708 | 0.424 | 0.787 | 1.000 |
| procedural | 8 | 1.000 | 1.000 | 1.000 | 0.838 | 0.152 | 0.661 | 0.986 |
| table | 4 | 1.000 | 1.000 | 0.750 | 0.750 | 0.232 | 0.950 | 1.000 |
| unanswerable | 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 71 | 2278.45 | 2328.52 | 3097.93 | 3466.81 | 4488.34 |
| evidence_manifest_ms | 72 | 7.09 | 6.07 | 14.61 | 15.13 | 24.21 |
| generation_ms | 71 | 8188.36 | 5810.88 | 17870.36 | 22809.4 | 24668.3 |
| guardrail_output_ms | 71 | 7.2 | 6.84 | 15.71 | 15.96 | 17.2 |
| query_classification_ms | 76 | 0.53 | 0.0 | 1.14 | 1.52 | 8.95 |
| rerank_ms | 76 | 4845.75 | 4775.88 | 6095.59 | 6291.86 | 7128.11 |
| retrieval_bm25_search_ms | 76 | 37.37 | 39.09 | 65.4 | 71.98 | 96.7 |
| retrieval_dedup_diversity_ms | 76 | 8.86 | 6.76 | 17.84 | 19.4 | 29.39 |
| retrieval_exact_search_ms | 32 | 12.14 | 9.74 | 25.01 | 25.28 | 26.2 |
| retrieval_expansion_ms | 76 | 144.67 | 15.4 | 506.41 | 624.5 | 1795.39 |
| retrieval_fusion_ms | 76 | 0.34 | 0.39 | 0.57 | 0.63 | 0.8 |
| retrieval_hydrate_ms | 76 | 10.01 | 8.44 | 22.67 | 29.37 | 40.23 |
| retrieval_ms | 76 | 754.55 | 561.93 | 1598.94 | 1899.55 | 3750.63 |
| retrieval_planned_fan_out_ms | 46 | 700.16 | 414.11 | 1601.64 | 2134.64 | 3453.0 |
| retrieval_planning_ms | 76 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 76 | 155.76 | 133.97 | 224.69 | 240.81 | 283.38 |
| retrieval_retrieval_total_ms | 76 | 375.54 | 256.93 | 813.96 | 879.36 | 2218.59 |
| retrieval_vector_search_ms | 76 | 13.41 | 11.62 | 23.36 | 27.78 | 36.62 |
| spellcheck_ms | 76 | 547.66 | 3.71 | 1967.37 | 2264.97 | 3655.47 |
| wall_ms | 76 | 16810.01 | 14896.9 | 28058.5 | 30378.1 | 35132.2 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ab-01 | exact_number | yes | 1.0 | 1.0 | 18.7 |  |
| ab-02 | exact_number | yes | 1.0 | 1.0 | 14.0 |  |
| ab-03 | definition | yes | 1.0 | 1.0 | 11.1 |  |
| ab-04 | definition | yes | 1.0 | 1.0 | 17.6 |  |
| ab-05 | procedural | yes | 1.0 | 1.0 | 35.1 |  |
| ab-06 | procedural | yes | 1.0 | 1.0 | 27.4 |  |
| ab-07 | factual | yes | 1.0 | 1.0 | 19.0 |  |
| ab-08 | exact_number | yes | 1.0 | 1.0 | 11.2 |  |
| ab-09 | factual | yes | 1.0 | 1.0 | 10.5 |  |
| ab-10 | definition | yes | 1.0 | 1.0 | 19.8 |  |
| ab-11 | definition | yes | 1.0 | 1.0 | 18.2 |  |
| ab-12 | comparison | yes | 1.0 | 1.0 | 27.5 |  |
| ab-13 | procedural | yes | 1.0 | 1.0 | 31.7 |  |
| ab-14 | cross_doc | yes | 1.0 | 1.0 | 14.9 |  |
| ab-15 | cross_doc | yes | 1.0 | 0.5 | 28.1 |  |
| ab-16 | unanswerable | yes |  |  | 4.6 |  |
| ab-17 | unanswerable | yes |  |  | 6.8 |  |
| ab-18 | unanswerable | yes |  |  | 5.1 |  |
| cs-01 | exact_number | yes | 1.0 | 1.0 | 11.1 |  |
| cs-02 | factual | yes | 1.0 | 1.0 | 14.6 |  |
| cs-03 | factual | yes | 1.0 | 1.0 | 13.5 |  |
| cs-04 | exact_number | yes | 1.0 | 1.0 | 27.4 |  |
| cs-05 | factual | yes | 1.0 | 1.0 | 14.7 |  |
| cs-06 | exact_number | yes | 1.0 | 1.0 | 12.3 |  |
| cs-07 | definition | yes | 1.0 | 1.0 | 12.1 |  |
| cs-08 | definition | yes | 0.0 | 0.0 | 17.0 |  |
| cs-09 | definition | yes | 1.0 | 1.0 | 21.2 |  |
| cs-10 | comparison | yes | 1.0 | 1.0 | 17.3 |  |
| cs-11 | procedural | yes | 1.0 | 1.0 | 33.7 |  |
| cs-12 | procedural | yes | 1.0 | 1.0 | 26.4 |  |
| cs-13 | procedural | yes | 1.0 | 1.0 | 24.2 |  |
| cs-14 | cross_doc | NO | 1.0 | 0.5 | 20.6 | answer fact recall 0.5 |
| cs-15 | cross_doc | yes | 1.0 | 0.5 | 17.7 |  |
| cs-16 | unanswerable | yes |  |  | 12.9 |  |
| cs-17 | unanswerable | yes |  |  | 10.5 |  |
| cs-18 | unanswerable | yes |  |  | 7.6 |  |
| ml-01 | factual | yes | 1.0 | 1.0 | 15.1 |  |
| ml-02 | exact_number | yes | 1.0 | 1.0 | 12.0 |  |
| ml-03 | exact_number | yes | 1.0 | 1.0 | 12.0 |  |
| ml-04 | exact_number | yes | 1.0 | 1.0 | 12.5 |  |
| ml-05 | table | yes | 1.0 | 1.0 | 11.7 |  |
| ml-06 | table | yes | 1.0 | 1.0 | 10.0 |  |
| ml-07 | factual | yes | 1.0 | 1.0 | 8.4 |  |
| ml-08 | definition | yes | 0.0 | 0.0 | 23.2 |  |
| ml-09 | procedural | yes | 1.0 | 1.0 | 17.6 |  |
| ml-10 | comparison | yes | 1.0 | 1.0 | 19.0 |  |
| ml-11 | exact_number | yes | 1.0 | 1.0 | 11.4 |  |
| ml-12 | factual | NO | 0.0 | 0.0 | 10.9 | answer fact recall 0.0 |
| ml-13 | multi_hop | yes | 1.0 | 0.5 | 14.5 |  |
| ml-14 | multi_hop | yes | 1.0 | 1.0 | 15.2 |  |
| ml-15 | multi_hop | yes | 1.0 | 0.5 | 12.7 |  |
| ml-16 | multi_hop | NO | 1.0 | 0.5 | 10.8 | answer fact recall 0.5 |
| ml-17 | unanswerable | NO |  |  | 33.3 | HALLUCINATED |
| ml-18 | unanswerable | yes |  |  | 9.6 |  |
| ml-19 | unanswerable | yes |  |  | 6.5 |  |
| ml-20 | unanswerable | yes |  |  | 10.4 |  |
| rp-01 | factual | yes | 1.0 | 1.0 | 15.6 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 9.0 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 10.7 |  |
| rp-04 | exact_number | yes | 1.0 | 1.0 | 12.3 |  |
| rp-05 | table | yes | 0.0 | 0.0 | 10.7 |  |
| rp-06 | table | yes | 1.0 | 1.0 | 16.3 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 18.4 |  |
| rp-08 | procedural | yes | 1.0 | 1.0 | 26.8 |  |
| rp-09 | factual | yes | 1.0 | 1.0 | 30.3 |  |
| rp-10 | factual | yes | 1.0 | 1.0 | 26.4 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 30.4 |  |
| rp-12 | comparison | yes | 1.0 | 1.0 | 28.9 |  |
| rp-13 | factual | NO | 0.0 | 0.0 | 15.8 | answer fact recall 0.5 |
| rp-14 | factual | yes | 1.0 | 1.0 | 14.9 |  |
| rp-15 | factual | yes | 0.0 | 0.0 | 14.0 |  |
| rp-16 | cross_doc | yes | 1.0 | 0.5 | 18.8 |  |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 21.6 | answer fact recall 0.0 |
| rp-18 | unanswerable | yes |  |  | 8.6 |  |
| rp-19 | unanswerable | NO |  |  | 24.5 | HALLUCINATED |
| rp-20 | unanswerable | yes |  |  | 10.7 |  |
