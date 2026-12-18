# Quality evaluation: subset15-after-reliability-grounded

- profile: `grounded`  - run at 2026-11-02 16:09:53Z
- questions: 0 (0 answerable, 0 unanswerable); errors: 15
- K = 5; dataset: `subset_items.json`

## Overall

| metric | value |
|---|---|
| answer accuracy (all) | n/a |
| answer fact recall | n/a |
| retrieval recall@K (chunk) | n/a |
| retrieval fact coverage@K | n/a |
| retrieval precision@K | n/a |
| retrieval MRR | n/a |
| retrieval nDCG@K | n/a |
| post-rerank fact coverage@K | n/a |
| context recall (final) | n/a |
| context precision (final) | n/a |
| faithfulness (LLM judge) | n/a |
| answer relevance (LLM judge) | n/a |
| citation precision | n/a |
| citation recall | n/a |
| answers carrying a citation | n/a |
| invalid citation markers | 0 |
| conflict surfaced+flagged | n/a |
| missing subject acknowledged | n/a |
| correct abstention (unanswerable) | n/a |
| hallucinated answer (unanswerable) | n/a |
| false abstention (answerable) | n/a |
| must_not_claim violations | 0 |

## By category

| category | n | answer_accuracy | answer_fact_recall | cand_fact_coverage | cand_mrr | context_precision | citation_precision | judge_faithfulness |
|---|---|---|---|---|---|---|---|---|

## Latency (ms)

| stage | n | mean | p50 | p90 | p95 | max |
|---|---|---|---|---|---|---|


## Per-question outcomes

| id | category | ok | hit@K | fact cov@K | wall s | note |
|---|---|---|---|---|---|---|
| ml-08 | definition | ERR | | | 2.0 | HTTP 500: Internal Server Error |
| ml-13 | multi_hop | ERR | | | 2.9 | HTTP 500: Internal Server Error |
| rp-01 | factual | ERR | | | 4.9 | HTTP 500: Internal Server Error |
| rp-02 | exact_number | ERR | | | 2.2 | HTTP 500: Internal Server Error |
| rp-03 | exact_number | ERR | | | 2.0 | HTTP 500: Internal Server Error |
| rp-05 | table | ERR | | | 2.3 | HTTP 500: Internal Server Error |
| rp-07 | definition | ERR | | | 2.3 | HTTP 500: Internal Server Error |
| rp-08 | procedural | ERR | | | 2.5 | HTTP 500: Internal Server Error |
| rp-09 | factual | ERR | | | 2.7 | HTTP 500: Internal Server Error |
| rp-11 | comparison | ERR | | | 3.4 | HTTP 500: Internal Server Error |
| rp-16 | cross_doc | ERR | | | 3.0 | HTTP 500: Internal Server Error |
| rp-17 | cross_doc | ERR | | | 2.8 | HTTP 500: Internal Server Error |
| rp-18 | unanswerable | ERR | | | 2.8 | HTTP 500: Internal Server Error |
| rp-19 | unanswerable | ERR | | | 1.7 | HTTP 500: Internal Server Error |
| rp-20 | unanswerable | ERR | | | 1.9 | HTTP 500: Internal Server Error |
