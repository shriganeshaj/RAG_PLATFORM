# Before / after: code-only (baseline index) -> final (r3)

76 questions (63 answerable, 13 unanswerable). Paired by question; **bold** = credible (bootstrap 95% CI excludes 0 and exact sign test p<0.05).

## Headline

| metric | code-only (baseline index) | final (r3) | paired delta [95% CI] | W/L/T | sign p |
|---|---|---|---|---|---|
| answer correct (string match) | 0.921 | 0.937 | +0.016 [-0.032, +0.079] | 2/1/60 | 1.0 |
| answer fact recall | 0.929 | 0.952 | +0.024 [-0.016, +0.079] | 2/1/60 | 1.0 |
| retrieval: gold in candidates (fact coverage) | 0.802 | 0.849 | +0.048 [-0.024, +0.119] | 5/2/56 | 0.4531 |
| retrieval: MRR (candidates) | 0.676 | 0.740 | +0.064 [-0.005, +0.133] | 15/6/42 | 0.0784 |
| retrieval: nDCG (candidates) | 0.694 | 0.752 | +0.059 [-0.005, +0.123] | 15/7/41 | 0.1338 |
| post-rerank fact coverage@K | 0.881 | 0.937 | +0.056 [-0.008, +0.127] | 5/2/56 | 0.4531 |
| final-context recall | 0.873 | 0.937 | +0.064 [+0.000, +0.135] | 6/2/55 | 0.2891 |
| final-context precision | 0.262 | 0.285 | +0.023 [-0.020, +0.077] | 18/25/20 | 0.3604 |
| citation precision | 0.765 | 0.783 | +0.018 [-0.056, +0.095] | 9/15/35 | 0.3075 |
| citation recall | 0.802 | 0.929 | +0.127 [+0.040, +0.230] | 10/3/50 | 0.0923 |
| judge faithfulness | 0.986 | 0.989 | +0.003 [-0.018, +0.020] | 4/1/58 | 0.375 |
| answer correct, final (r3) ADJUDICATED (baseline stays string-match) | 0.921 | 0.984 | +0.063 | | |

## Abstention behaviour

| | code-only (baseline index) | final (r3) |
|---|---|---|
| unanswerable answered (string match) | 1/13 | 1/13 |
| unanswerable answered, final (r3) adjudicated | (not adjudicated) | 0/13 |
| false refusals of answerable | 2/63 | 0/63 |
| must-not-claim violations | 0 | 0 |
| judge failures (evaluation_status != ok) | 1 | 0 |

## By question group

| group | n | answer correct code-only (baseline index) -> final (r3) | candidate fact coverage | final-context recall | citation recall |
|---|---|---|---|---|---|
| cross-document (cross_doc, multi_hop, comparison) | 15 | 0.93 -> 0.87 | 0.80 -> 0.77 | 0.90 -> 0.93 | 0.80 -> 0.90 |
| technical identifier (exact_number) | 13 | 1.00 -> 1.00 | 0.92 -> 1.00 | 1.00 -> 1.00 | 0.85 -> 1.00 |
| table / numerical (table) | 4 | 0.75 -> 1.00 | 0.75 -> 0.75 | 0.75 -> 1.00 | 0.75 -> 1.00 |
| factual / definition / procedural | 31 | 0.90 -> 0.94 | 0.76 -> 0.84 | 0.82 -> 0.90 | 0.79 -> 0.90 |
| unanswerable | 13 | correct abstention 12/13 -> 12/13 | | | |

## Latency (ms, P50 / P95)

| stage | code-only (baseline index) | final (r3) |
|---|---|---|
| end-to-end (wall) | 22772 / 34272 | 17914 / 33634 |
| retrieval | 723 / 1483 | 867 / 3997 |
| rerank | 6297 / 10229 | 5616 / 7708 |
| evidence_manifest | 9 / 22 | 6 / 19 |
| generation | 8396 / 19143 | 6551 / 20374 |
| evaluation | 3953 / 8320 | 2606 / 4935 |

## Per question

| id | category | code-only (baseline index) | final (r3) | change | adjudication |
|---|---|---|---|---|---|
| ab-01 | exact_number | correct | correct |  |  |
| ab-02 | exact_number | correct | correct |  |  |
| ab-03 | definition | REFUSED | correct | FIXED |  |
| ab-04 | definition | correct | correct |  |  |
| ab-05 | procedural | correct | correct |  |  |
| ab-06 | procedural | correct | correct |  |  |
| ab-07 | factual | correct | correct |  |  |
| ab-08 | exact_number | correct | correct |  |  |
| ab-09 | factual | correct | correct |  |  |
| ab-10 | definition | correct | correct |  |  |
| ab-11 | definition | correct | correct |  |  |
| ab-12 | comparison | correct | correct |  |  |
| ab-13 | procedural | correct | correct |  |  |
| ab-14 | cross_doc | correct | correct |  |  |
| ab-15 | cross_doc | correct | correct |  |  |
| ab-16 | unanswerable | abstained | abstained |  |  |
| ab-17 | unanswerable | abstained | abstained |  |  |
| ab-18 | unanswerable | abstained | abstained |  |  |
| cs-01 | exact_number | correct | correct |  |  |
| cs-02 | factual | correct | correct |  |  |
| cs-03 | factual | correct | correct |  |  |
| cs-04 | exact_number | correct | correct |  |  |
| cs-05 | factual | correct | correct |  |  |
| cs-06 | exact_number | correct | correct |  |  |
| cs-07 | definition | correct | correct |  |  |
| cs-08 | definition | correct | correct |  |  |
| cs-09 | definition | correct | correct |  |  |
| cs-10 | comparison | correct | correct |  |  |
| cs-11 | procedural | correct | correct |  |  |
| cs-12 | procedural | correct | correct |  |  |
| cs-13 | procedural | correct | correct |  |  |
| cs-14 | cross_doc | correct | wrong | REGRESSED | wrong (half answered) |
| cs-15 | cross_doc | correct | correct |  |  |
| cs-16 | unanswerable | abstained | abstained |  |  |
| cs-17 | unanswerable | abstained | abstained |  |  |
| cs-18 | unanswerable | abstained | abstained |  |  |
| ml-01 | factual | correct | correct |  |  |
| ml-02 | exact_number | correct | correct |  |  |
| ml-03 | exact_number | correct | correct |  |  |
| ml-04 | exact_number | correct | correct |  |  |
| ml-05 | table | correct | correct |  |  |
| ml-06 | table | correct | correct |  |  |
| ml-07 | factual | correct | correct |  |  |
| ml-08 | definition | correct | correct |  |  |
| ml-09 | procedural | correct | correct |  |  |
| ml-10 | comparison | correct | correct |  |  |
| ml-11 | exact_number | correct | correct |  |  |
| ml-12 | factual | wrong | wrong |  | correct (equivalent wording) |
| ml-13 | multi_hop | correct | correct |  |  |
| ml-14 | multi_hop | correct | correct |  |  |
| ml-15 | multi_hop | correct | correct |  |  |
| ml-16 | multi_hop | correct | correct |  |  |
| ml-17 | unanswerable | abstained | abstained |  |  |
| ml-18 | unanswerable | abstained | abstained |  |  |
| ml-19 | unanswerable | abstained | abstained |  |  |
| ml-20 | unanswerable | abstained | abstained |  |  |
| rp-01 | factual | correct | correct |  |  |
| rp-02 | exact_number | correct | correct |  |  |
| rp-03 | exact_number | correct | correct |  |  |
| rp-04 | exact_number | correct | correct |  |  |
| rp-05 | table | wrong | correct | FIXED |  |
| rp-06 | table | correct | correct |  |  |
| rp-07 | definition | correct | correct |  |  |
| rp-08 | procedural | correct | correct |  |  |
| rp-09 | factual | correct | correct |  |  |
| rp-10 | factual | correct | correct |  |  |
| rp-11 | comparison | correct | correct |  |  |
| rp-12 | comparison | correct | correct |  |  |
| rp-13 | factual | wrong | wrong |  | correct |
| rp-14 | factual | correct | correct |  |  |
| rp-15 | factual | correct | correct |  |  |
| rp-16 | cross_doc | correct | correct |  |  |
| rp-17 | cross_doc | REFUSED | wrong | FIXED | correct |
| rp-18 | unanswerable | abstained | abstained |  |  |
| rp-19 | unanswerable | ANSWERED | ANSWERED |  | acceptable (qualified answer, no hallucination) |
| rp-20 | unanswerable | abstained | abstained |  |  |
