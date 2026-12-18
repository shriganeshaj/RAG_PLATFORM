# Quality evaluation: final-default-r3

- profile: `default`  - run at 2026-10-26 05:07:13Z
- questions: 76 (63 answerable, 13 unanswerable); errors: 0
- K = 5; dataset: `items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | 0.936 |
| answer fact recall | 0.952 |
| retrieval recall@K (chunk) | 0.843 |
| retrieval fact coverage@K | 0.849 |
| retrieval precision@K | 0.197 |
| retrieval MRR | 0.740 |
| retrieval nDCG@K | 0.752 |
| post-rerank fact coverage@K | 0.936 |
| context recall (final) | 0.936 |
| context precision (final) | 0.285 |
| faithfulness (LLM judge) | 0.989 |
| answer relevance (LLM judge) | 0.992 |
| citation precision | 0.777 |
| citation recall | 0.929 |
| answers carrying a citation | 1.000 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | 0.923 |
| hallucinated answer (unanswerable) | 0.077 |
| false abstention (answerable) | 0.000 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 5 | 1.000 | 1.000 | 1.000 | 0.867 | 0.152 | 0.754 | 1.000 |
| cross_doc | 6 | 0.667 | 0.750 | 0.583 | 0.444 | 0.325 | 0.672 | 0.883 |
| definition | 9 | 1.000 | 1.000 | 0.778 | 0.583 | 0.379 | 0.860 | 1.000 |
| exact_number | 13 | 1.000 | 1.000 | 1.000 | 0.910 | 0.353 | 0.849 | 1.000 |
| factual | 14 | 0.857 | 0.893 | 0.786 | 0.714 | 0.238 | 0.720 | 1.000 |
| multi_hop | 4 | 1.000 | 1.000 | 0.750 | 0.708 | 0.424 | 0.775 | 1.000 |
| procedural | 8 | 1.000 | 1.000 | 1.000 | 0.838 | 0.152 | 0.670 | 1.000 |
| table | 4 | 1.000 | 1.000 | 0.750 | 0.750 | 0.252 | 0.950 | 1.000 |
| unanswerable | 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 71 | 2907.98 | 2606.5 | 4387.32 | 4935.44 | 8397.62 |
| evidence_manifest_ms | 71 | 7.53 | 6.06 | 17.37 | 18.52 | 27.05 |
| generation_ms | 71 | 8546.78 | 6550.62 | 17796.01 | 20373.84 | 26420.14 |
| guardrail_output_ms | 71 | 8.13 | 6.15 | 16.2 | 17.69 | 39.97 |
| query_classification_ms | 76 | 0.68 | 0.0 | 2.02 | 2.12 | 6.39 |
| rerank_ms | 76 | 5835.58 | 5615.54 | 7158.95 | 7708.4 | 15007.83 |
| retrieval_bm25_search_ms | 76 | 42.96 | 41.58 | 76.43 | 93.88 | 140.95 |
| retrieval_dedup_diversity_ms | 76 | 8.62 | 8.54 | 16.21 | 17.76 | 21.07 |
| retrieval_exact_search_ms | 32 | 14.12 | 13.27 | 22.88 | 28.61 | 33.69 |
| retrieval_expansion_ms | 76 | 142.18 | 15.86 | 434.44 | 839.98 | 2019.78 |
| retrieval_fusion_ms | 76 | 0.37 | 0.37 | 0.62 | 0.72 | 0.89 |
| retrieval_hydrate_ms | 76 | 11.92 | 9.16 | 24.85 | 29.29 | 43.26 |
| retrieval_ms | 76 | 1120.98 | 867.21 | 1588.97 | 3997.21 | 6313.94 |
| retrieval_planned_fan_out_ms | 46 | 1162.33 | 666.49 | 2450.58 | 4660.58 | 5676.03 |
| retrieval_planning_ms | 76 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 76 | 272.87 | 237.8 | 494.08 | 505.49 | 603.5 |
| retrieval_retrieval_total_ms | 76 | 499.87 | 367.26 | 771.83 | 1286.07 | 2492.18 |
| retrieval_vector_search_ms | 76 | 15.0 | 14.74 | 25.79 | 28.21 | 61.23 |
| spellcheck_ms | 76 | 701.29 | 7.11 | 2303.62 | 2682.53 | 5624.73 |
| wall_ms | 76 | 19308.66 | 17913.6 | 31309.9 | 33633.8 | 44918.4 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ab-01 | exact_number | yes | 1.0 | 1.0 | 21.4 |  |
| ab-02 | exact_number | yes | 1.0 | 1.0 | 13.7 |  |
| ab-03 | definition | yes | 1.0 | 1.0 | 17.2 |  |
| ab-04 | definition | yes | 1.0 | 1.0 | 23.6 |  |
| ab-05 | procedural | yes | 1.0 | 1.0 | 44.9 |  |
| ab-06 | procedural | yes | 1.0 | 1.0 | 31.8 |  |
| ab-07 | factual | yes | 1.0 | 1.0 | 20.6 |  |
| ab-08 | exact_number | yes | 1.0 | 1.0 | 16.4 |  |
| ab-09 | factual | yes | 1.0 | 1.0 | 13.7 |  |
| ab-10 | definition | yes | 1.0 | 1.0 | 22.5 |  |
| ab-11 | definition | yes | 1.0 | 1.0 | 15.7 |  |
| ab-12 | comparison | yes | 1.0 | 1.0 | 31.3 |  |
| ab-13 | procedural | yes | 1.0 | 1.0 | 35.1 |  |
| ab-14 | cross_doc | yes | 1.0 | 1.0 | 14.4 |  |
| ab-15 | cross_doc | yes | 1.0 | 0.5 | 29.2 |  |
| ab-16 | unanswerable | yes |  |  | 5.6 |  |
| ab-17 | unanswerable | yes |  |  | 6.9 |  |
| ab-18 | unanswerable | yes |  |  | 5.6 |  |
| cs-01 | exact_number | yes | 1.0 | 1.0 | 11.8 |  |
| cs-02 | factual | yes | 1.0 | 1.0 | 12.9 |  |
| cs-03 | factual | yes | 1.0 | 1.0 | 13.7 |  |
| cs-04 | exact_number | yes | 1.0 | 1.0 | 22.9 |  |
| cs-05 | factual | yes | 1.0 | 1.0 | 15.8 |  |
| cs-06 | exact_number | yes | 1.0 | 1.0 | 12.4 |  |
| cs-07 | definition | yes | 1.0 | 1.0 | 16.5 |  |
| cs-08 | definition | yes | 0.0 | 0.0 | 21.4 |  |
| cs-09 | definition | yes | 1.0 | 1.0 | 28.4 |  |
| cs-10 | comparison | yes | 1.0 | 1.0 | 14.6 |  |
| cs-11 | procedural | yes | 1.0 | 1.0 | 38.1 |  |
| cs-12 | procedural | yes | 1.0 | 1.0 | 32.4 |  |
| cs-13 | procedural | yes | 1.0 | 1.0 | 26.8 |  |
| cs-14 | cross_doc | NO | 1.0 | 0.5 | 19.3 | answer fact recall 0.5 |
| cs-15 | cross_doc | yes | 1.0 | 0.5 | 19.0 |  |
| cs-16 | unanswerable | yes |  |  | 14.9 |  |
| cs-17 | unanswerable | yes |  |  | 12.1 |  |
| cs-18 | unanswerable | yes |  |  | 9.0 |  |
| ml-01 | factual | yes | 1.0 | 1.0 | 17.9 |  |
| ml-02 | exact_number | yes | 1.0 | 1.0 | 15.2 |  |
| ml-03 | exact_number | yes | 1.0 | 1.0 | 14.1 |  |
| ml-04 | exact_number | yes | 1.0 | 1.0 | 16.4 |  |
| ml-05 | table | yes | 1.0 | 1.0 | 17.0 |  |
| ml-06 | table | yes | 1.0 | 1.0 | 14.4 |  |
| ml-07 | factual | yes | 1.0 | 1.0 | 11.5 |  |
| ml-08 | definition | yes | 0.0 | 0.0 | 29.1 |  |
| ml-09 | procedural | yes | 1.0 | 1.0 | 23.3 |  |
| ml-10 | comparison | yes | 1.0 | 1.0 | 24.4 |  |
| ml-11 | exact_number | yes | 1.0 | 1.0 | 14.1 |  |
| ml-12 | factual | NO | 0.0 | 0.0 | 13.8 | answer fact recall 0.0 |
| ml-13 | multi_hop | yes | 1.0 | 0.5 | 20.9 |  |
| ml-14 | multi_hop | yes | 1.0 | 1.0 | 22.5 |  |
| ml-15 | multi_hop | yes | 1.0 | 0.5 | 19.4 |  |
| ml-16 | multi_hop | yes | 1.0 | 1.0 | 25.0 |  |
| ml-17 | unanswerable | yes |  |  | 24.1 |  |
| ml-18 | unanswerable | yes |  |  | 19.0 |  |
| ml-19 | unanswerable | yes |  |  | 8.9 |  |
| ml-20 | unanswerable | yes |  |  | 13.3 |  |
| rp-01 | factual | yes | 1.0 | 1.0 | 24.0 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 10.4 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 12.4 |  |
| rp-04 | exact_number | yes | 1.0 | 1.0 | 18.6 |  |
| rp-05 | table | yes | 0.0 | 0.0 | 12.8 |  |
| rp-06 | table | yes | 1.0 | 1.0 | 18.2 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 19.0 |  |
| rp-08 | procedural | yes | 1.0 | 1.0 | 27.0 |  |
| rp-09 | factual | yes | 1.0 | 1.0 | 13.6 |  |
| rp-10 | factual | yes | 1.0 | 1.0 | 30.6 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 36.1 |  |
| rp-12 | comparison | yes | 1.0 | 1.0 | 24.4 |  |
| rp-13 | factual | NO | 0.0 | 0.0 | 16.1 | answer fact recall 0.5 |
| rp-14 | factual | yes | 1.0 | 1.0 | 13.5 |  |
| rp-15 | factual | yes | 0.0 | 0.0 | 15.8 |  |
| rp-16 | cross_doc | yes | 1.0 | 0.5 | 20.9 |  |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 33.6 | answer fact recall 0.0 |
| rp-18 | unanswerable | yes |  |  | 7.7 |  |
| rp-19 | unanswerable | NO |  |  | 24.9 | HALLUCINATED |
| rp-20 | unanswerable | yes |  |  | 11.2 |  |
