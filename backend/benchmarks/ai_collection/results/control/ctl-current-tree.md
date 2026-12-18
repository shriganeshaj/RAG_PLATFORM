# Quality evaluation: ctl-current-tree

- profile: `default`  - run at 2026-10-22 05:55:46Z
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
| retrieval MRR | 0.676 |
| retrieval nDCG@K | 0.684 |
| post-rerank fact coverage@K | 0.818 |
| context recall (final) | 0.722 |
| context precision (final) | 0.173 |
| faithfulness (LLM judge) | 0.939 |
| answer relevance (LLM judge) | 0.944 |
| citation precision | 0.761 |
| citation recall | 0.698 |
| answers carrying a citation | 0.825 |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | 0.923 |
| hallucinated answer (unanswerable) | 0.077 |
| false abstention (answerable) | 0.159 |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|
| comparison | 5 | 0.800 | 0.800 | 1.000 | 0.867 | 0.119 | 0.906 | 1.000 |
| cross_doc | 6 | 0.333 | 0.333 | 0.583 | 0.436 | 0.163 | 0.333 | 0.917 |
| definition | 9 | 0.889 | 0.889 | 0.778 | 0.546 | 0.164 | 0.688 | 0.889 |
| exact_number | 13 | 0.923 | 0.923 | 0.923 | 0.776 | 0.185 | 0.828 | 0.979 |
| factual | 14 | 0.643 | 0.750 | 0.679 | 0.631 | 0.187 | 0.750 | 0.929 |
| multi_hop | 4 | 0.500 | 0.750 | 0.625 | 0.708 | 0.307 | 0.671 | 0.750 |
| procedural | 8 | 0.625 | 0.625 | 0.875 | 0.812 | 0.126 | 0.878 | 1.000 |
| table | 4 | 0.750 | 0.750 | 0.750 | 0.625 | 0.150 | 0.750 | 1.000 |
| unanswerable | 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|
| evaluation_ms | 72 | 5835.09 | 4671.91 | 8535.81 | 9623.86 | 27983.21 |
| evidence_manifest_ms | 75 | 80.83 | 74.59 | 145.55 | 158.65 | 289.3 |
| generation_ms | 72 | 9588.51 | 6505.67 | 21781.99 | 25771.76 | 34158.59 |
| guardrail_output_ms | 72 | 65.28 | 64.81 | 111.16 | 124.7 | 167.35 |
| query_classification_ms | 76 | 3.68 | 2.0 | 11.52 | 11.88 | 15.37 |
| rerank_ms | 76 | 3673.78 | 415.31 | 11418.31 | 12065.4 | 15012.74 |
| retrieval_bm25_search_ms | 76 | 203.03 | 171.39 | 355.24 | 426.31 | 1180.57 |
| retrieval_dedup_diversity_ms | 76 | 96.36 | 88.29 | 154.64 | 168.61 | 237.74 |
| retrieval_exact_search_ms | 32 | 69.11 | 60.26 | 147.86 | 172.12 | 258.88 |
| retrieval_expansion_ms | 76 | 729.13 | 156.92 | 2170.85 | 3579.89 | 8873.88 |
| retrieval_fusion_ms | 76 | 0.53 | 0.53 | 0.62 | 0.65 | 1.28 |
| retrieval_hydrate_ms | 76 | 73.1 | 67.23 | 124.66 | 173.45 | 206.69 |
| retrieval_ms | 76 | 4742.44 | 4475.1 | 8129.68 | 10563.19 | 14504.02 |
| retrieval_planned_fan_out_ms | 46 | 2787.04 | 1571.47 | 6326.97 | 9517.44 | 10054.73 |
| retrieval_planning_ms | 76 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| retrieval_query_embedding_ms | 76 | 233.41 | 226.81 | 386.94 | 416.4 | 569.14 |
| retrieval_retrieval_total_ms | 76 | 1449.42 | 1045.18 | 2912.59 | 4630.15 | 10405.78 |
| retrieval_vector_search_ms | 76 | 84.76 | 75.85 | 152.26 | 166.88 | 249.76 |
| spellcheck_ms | 76 | 1752.56 | 1620.56 | 4550.35 | 5583.39 | 7360.22 |
| wall_ms | 76 | 30440.99 | 27427.0 | 47564.7 | 53409.2 | 76787.9 |


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ab-01 | exact_number | yes | 1.0 | 1.0 | 27.2 |  |
| ab-02 | exact_number | yes | 1.0 | 1.0 | 14.7 |  |
| ab-03 | definition | yes | 1.0 | 1.0 | 27.8 |  |
| ab-04 | definition | yes | 1.0 | 1.0 | 23.6 |  |
| ab-05 | procedural | NO | 1.0 | 1.0 | 60.6 | false abstention |
| ab-06 | procedural | yes | 1.0 | 1.0 | 40.7 |  |
| ab-07 | factual | NO | 0.0 | 0.0 | 17.7 | answer fact recall 0.0 |
| ab-08 | exact_number | NO | 1.0 | 1.0 | 12.2 | false abstention |
| ab-09 | factual | yes | 1.0 | 1.0 | 21.0 |  |
| ab-10 | definition | yes | 1.0 | 1.0 | 30.5 |  |
| ab-11 | definition | yes | 1.0 | 1.0 | 26.4 |  |
| ab-12 | comparison | yes | 1.0 | 1.0 | 47.6 |  |
| ab-13 | procedural | yes | 1.0 | 1.0 | 55.5 |  |
| ab-14 | cross_doc | yes | 1.0 | 1.0 | 30.3 |  |
| ab-15 | cross_doc | NO | 1.0 | 0.5 | 67.0 | false abstention |
| ab-16 | unanswerable | yes |  |  | 13.0 |  |
| ab-17 | unanswerable | yes |  |  | 18.6 |  |
| ab-18 | unanswerable | yes |  |  | 19.6 |  |
| cs-01 | exact_number | yes | 1.0 | 1.0 | 33.7 |  |
| cs-02 | factual | yes | 1.0 | 1.0 | 29.5 |  |
| cs-03 | factual | yes | 1.0 | 1.0 | 40.4 |  |
| cs-04 | exact_number | yes | 0.0 | 0.0 | 35.5 |  |
| cs-05 | factual | yes | 1.0 | 1.0 | 30.8 |  |
| cs-06 | exact_number | yes | 1.0 | 1.0 | 22.2 |  |
| cs-07 | definition | yes | 1.0 | 1.0 | 20.3 |  |
| cs-08 | definition | yes | 1.0 | 1.0 | 30.0 |  |
| cs-09 | definition | NO | 0.0 | 0.0 | 24.3 | false abstention |
| cs-10 | comparison | NO | 1.0 | 1.0 | 14.1 | false abstention |
| cs-11 | procedural | yes | 1.0 | 1.0 | 48.6 |  |
| cs-12 | procedural | NO | 1.0 | 1.0 | 76.8 | false abstention |
| cs-13 | procedural | yes | 0.0 | 0.0 | 47.0 |  |
| cs-14 | cross_doc | yes | 1.0 | 0.5 | 32.9 |  |
| cs-15 | cross_doc | NO | 1.0 | 0.5 | 31.6 | false abstention |
| cs-16 | unanswerable | yes |  |  | 27.2 |  |
| cs-17 | unanswerable | yes |  |  | 26.8 |  |
| cs-18 | unanswerable | yes |  |  | 18.9 |  |
| ml-01 | factual | yes | 1.0 | 1.0 | 20.5 |  |
| ml-02 | exact_number | yes | 1.0 | 1.0 | 16.6 |  |
| ml-03 | exact_number | yes | 1.0 | 1.0 | 21.3 |  |
| ml-04 | exact_number | yes | 1.0 | 1.0 | 20.7 |  |
| ml-05 | table | yes | 1.0 | 1.0 | 25.5 |  |
| ml-06 | table | yes | 1.0 | 1.0 | 26.0 |  |
| ml-07 | factual | yes | 1.0 | 1.0 | 24.2 |  |
| ml-08 | definition | yes | 0.0 | 0.0 | 23.7 |  |
| ml-09 | procedural | yes | 1.0 | 1.0 | 27.4 |  |
| ml-10 | comparison | yes | 1.0 | 1.0 | 31.7 |  |
| ml-11 | exact_number | yes | 1.0 | 1.0 | 22.2 |  |
| ml-12 | factual | NO | 0.0 | 0.0 | 22.1 | answer fact recall 0.0 |
| ml-13 | multi_hop | NO | 1.0 | 0.5 | 20.3 | answer fact recall 0.5 |
| ml-14 | multi_hop | yes | 1.0 | 1.0 | 22.7 |  |
| ml-15 | multi_hop | yes | 1.0 | 0.5 | 24.9 |  |
| ml-16 | multi_hop | NO | 1.0 | 0.5 | 25.5 | answer fact recall 0.5 |
| ml-17 | unanswerable | yes |  |  | 24.0 |  |
| ml-18 | unanswerable | yes |  |  | 12.7 |  |
| ml-19 | unanswerable | yes |  |  | 38.1 |  |
| ml-20 | unanswerable | yes |  |  | 13.6 |  |
| rp-01 | factual | yes | 1.0 | 1.0 | 36.3 |  |
| rp-02 | exact_number | yes | 1.0 | 1.0 | 29.8 |  |
| rp-03 | exact_number | yes | 1.0 | 1.0 | 25.2 |  |
| rp-04 | exact_number | yes | 1.0 | 1.0 | 40.2 |  |
| rp-05 | table | NO | 0.0 | 0.0 | 20.6 | answer fact recall 0.0 |
| rp-06 | table | yes | 1.0 | 1.0 | 30.2 |  |
| rp-07 | definition | yes | 1.0 | 1.0 | 38.0 |  |
| rp-08 | procedural | NO | 1.0 | 1.0 | 50.0 | false abstention |
| rp-09 | factual | yes | 1.0 | 1.0 | 29.1 |  |
| rp-10 | factual | yes | 1.0 | 1.0 | 47.2 |  |
| rp-11 | comparison | yes | 1.0 | 1.0 | 36.8 |  |
| rp-12 | comparison | yes | 1.0 | 1.0 | 53.4 |  |
| rp-13 | factual | NO | 0.0 | 0.0 | 35.2 | answer fact recall 0.5 |
| rp-14 | factual | NO | 1.0 | 0.5 | 36.1 | answer fact recall 0.5 |
| rp-15 | factual | NO | 0.0 | 0.0 | 41.0 | answer fact recall 0.5 |
| rp-16 | cross_doc | NO | 1.0 | 0.5 | 37.7 | false abstention |
| rp-17 | cross_doc | NO | 1.0 | 0.5 | 47.5 | false abstention |
| rp-18 | unanswerable | yes |  |  | 20.3 |  |
| rp-19 | unanswerable | NO |  |  | 30.7 | HALLUCINATED |
| rp-20 | unanswerable | yes |  |  | 19.6 |  |
