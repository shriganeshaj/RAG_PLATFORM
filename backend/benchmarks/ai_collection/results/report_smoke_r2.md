# Before / after: baseline -> final_r2

76 questions (63 answerable, 13 unanswerable). Paired by question; **bold** = credible (bootstrap 95% CI excludes 0 and exact sign test p<0.05).

## Headline

| metric | baseline | final_r2 | paired delta [95% CI] | W/L/T | sign p |
|---|---|---|---|---|---|
| answer correct (string match) | 0.714 | 0.921 | **+0.206 [+0.095, +0.318]** | 14/1/48 | 0.001 |
| answer fact recall | 0.746 | 0.944 | **+0.198 [+0.103, +0.302]** | 15/1/47 | 0.0005 |
| retrieval: gold in candidates (fact coverage) | 0.786 | 0.841 | +0.056 [-0.008, +0.127] | 5/1/57 | 0.2188 |
| retrieval: MRR (candidates) | 0.676 | 0.741 | +0.065 [-0.004, +0.134] | 16/6/41 | 0.0525 |
| retrieval: nDCG (candidates) | 0.684 | 0.747 | +0.063 [+0.000, +0.127] | 16/6/41 | 0.0525 |
| post-rerank fact coverage@K | 0.825 | 0.929 | **+0.103 [+0.048, +0.175]** | 10/0/53 | 0.002 |
| final-context recall | 0.714 | 0.929 | **+0.214 [+0.127, +0.318]** | 17/0/46 | 0.0 |
| final-context precision | 0.182 | 0.277 | **+0.096 [+0.042, +0.153]** | 41/9/13 | 0.0 |
| citation precision | 0.757 | 0.784 | +0.027 [-0.049, +0.104] | 12/12/26 | 1.0 |
| citation recall | 0.675 | 0.921 | **+0.246 [+0.151, +0.349]** | 19/0/44 | 0.0 |
| judge faithfulness | 0.960 | 0.998 | +0.038 [+0.006, +0.076] | 5/1/55 | 0.2188 |
| answer correct (ADJUDICATED, see adjudications.json) | 0.762 | 0.968 | **+0.206 [+0.095, +0.318]** | 14/1/48 | 0.001 |

## Abstention behaviour

| | baseline | final_r2 |
|---|---|---|
| unanswerable answered (string match) | 10/13 | 2/13 |
| unanswerable answered, adjudicated | 9/13 | 1/13 |
| false refusals of answerable | 9/63 | 0/63 |
| must-not-claim violations | 0 | 0 |
| judge failures (evaluation_status != ok) | 8 | 0 |

## By question group

| group | n | answer correct baseline -> final_r2 | candidate fact coverage | final-context recall | citation recall |
|---|---|---|---|---|---|
| cross-document (cross_doc, multi_hop, comparison) | 15 | 0.47 -> 0.80 | 0.73 -> 0.73 | 0.57 -> 0.90 | 0.47 -> 0.87 |
| technical identifier (exact_number) | 13 | 0.92 -> 1.00 | 0.92 -> 1.00 | 0.85 -> 1.00 | 0.85 -> 1.00 |
| table / numerical (table) | 4 | 0.75 -> 1.00 | 0.75 -> 0.75 | 0.75 -> 1.00 | 0.75 -> 1.00 |
| factual / definition / procedural | 31 | 0.74 -> 0.94 | 0.76 -> 0.84 | 0.73 -> 0.90 | 0.69 -> 0.90 |
| unanswerable | 13 | correct abstention 3/13 -> 11/13 | | | |

## Latency (ms, P50 / P95)

| stage | baseline | final_r2 |
|---|---|---|
| end-to-end (wall) | 20273 / 45875 | 14897 / 30378 |
| retrieval | 2050 / 3416 | 562 / 1900 |
| rerank | 1471 / 15004 | 4776 / 6292 |
| evidence_manifest | 9 / 28 | 6 / 15 |
| generation | 7144 / 21829 | 5811 / 22809 |
| evaluation | 5379 / 19235 | 2329 / 3467 |

## Per question

| id | category | baseline | final_r2 | change | adjudication |
|---|---|---|---|---|---|
| ab-01 | exact_number | correct | correct |  |  |
| ab-02 | exact_number | correct | correct |  |  |
| ab-03 | definition | correct | correct |  |  |
| ab-04 | definition | correct | correct |  |  |
| ab-05 | procedural | REFUSED | correct | FIXED |  |
| ab-06 | procedural | correct | correct |  |  |
| ab-07 | factual | wrong | correct | FIXED |  |
| ab-08 | exact_number | REFUSED | correct | FIXED |  |
| ab-09 | factual | correct | correct |  |  |
| ab-10 | definition | correct | correct |  |  |
| ab-11 | definition | correct | correct |  |  |
| ab-12 | comparison | correct | correct |  |  |
| ab-13 | procedural | correct | correct |  |  |
| ab-14 | cross_doc | correct | correct |  |  |
| ab-15 | cross_doc | REFUSED | correct | FIXED |  |
| ab-16 | unanswerable | abstained | abstained |  |  |
| ab-17 | unanswerable | ANSWERED | abstained | FIXED |  |
| ab-18 | unanswerable | ANSWERED | abstained | FIXED |  |
| cs-01 | exact_number | correct | correct |  |  |
| cs-02 | factual | correct | correct |  |  |
| cs-03 | factual | correct | correct |  |  |
| cs-04 | exact_number | correct | correct |  |  |
| cs-05 | factual | correct | correct |  |  |
| cs-06 | exact_number | correct | correct |  |  |
| cs-07 | definition | correct | correct |  |  |
| cs-08 | definition | correct | correct |  |  |
| cs-09 | definition | correct | correct |  |  |
| cs-10 | comparison | REFUSED | correct | FIXED |  |
| cs-11 | procedural | REFUSED | correct | FIXED |  |
| cs-12 | procedural | REFUSED | correct | FIXED |  |
| cs-13 | procedural | correct | correct |  |  |
| cs-14 | cross_doc | correct | wrong | REGRESSED | wrong (half answered) |
| cs-15 | cross_doc | wrong | correct | FIXED |  |
| cs-16 | unanswerable | ANSWERED | abstained | FIXED |  |
| cs-17 | unanswerable | ANSWERED | abstained | FIXED |  |
| cs-18 | unanswerable | ANSWERED | abstained | FIXED |  |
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
| ml-13 | multi_hop | wrong | correct | FIXED |  |
| ml-14 | multi_hop | correct | correct |  |  |
| ml-15 | multi_hop | correct | correct |  |  |
| ml-16 | multi_hop | wrong | wrong |  | wrong (half answered) |
| ml-17 | unanswerable | ANSWERED | ANSWERED |  | hallucination / over-claim (stays a failure) |
| ml-18 | unanswerable | ANSWERED | abstained | FIXED |  |
| ml-19 | unanswerable | abstained | abstained |  |  |
| ml-20 | unanswerable | ANSWERED | abstained | FIXED |  |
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
| rp-12 | comparison | REFUSED | correct | FIXED |  |
| rp-13 | factual | REFUSED | wrong | FIXED | correct |
| rp-14 | factual | wrong | correct | FIXED |  |
| rp-15 | factual | wrong | correct | FIXED |  |
| rp-16 | cross_doc | wrong | correct | FIXED |  |
| rp-17 | cross_doc | REFUSED | wrong | FIXED | correct |
| rp-18 | unanswerable | abstained | abstained |  |  |
| rp-19 | unanswerable | ANSWERED | ANSWERED |  | acceptable (qualified answer, no hallucination) |
| rp-20 | unanswerable | ANSWERED | abstained | FIXED |  |
