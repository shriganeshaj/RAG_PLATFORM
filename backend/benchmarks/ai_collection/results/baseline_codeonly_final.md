### Overall

| metric | ai-default | code-only-baseline-index | final-default-r3 |
|---|---|---|---|
| answer accuracy (all) | 0.714 | 0.921 | 0.936 |
| answer fact recall | 0.746 | 0.929 | 0.952 |
| retrieval recall@K (chunk) | 0.779 | 0.795 | 0.843 |
| retrieval fact coverage@K | 0.786 | 0.802 | 0.849 |
| retrieval precision@K | 0.184 | 0.191 | 0.197 |
| retrieval MRR | 0.676 | 0.676 | 0.740 |
| retrieval nDCG@K | 0.684 | 0.694 | 0.752 |
| post-rerank fact coverage@K | 0.825 | 0.881 | 0.936 |
| context recall (final) | 0.714 | 0.873 | 0.936 |
| context precision (final) | 0.181 | 0.262 | 0.285 |
| faithfulness (LLM judge) | 0.960 | 0.986 | 0.989 |
| answer relevance (LLM judge) | 0.960 | 0.984 | 0.992 |
| citation precision | 0.757 | 0.764 | 0.777 |
| citation recall | 0.675 | 0.802 | 0.929 |
| answers carrying a citation | 0.794 | 0.936 | 1.000 |
| invalid citation markers | 0 | 0 | 0 |
| conflict surfaced+flagged | n/a | n/a | n/a |
| missing subject acknowledged | n/a | n/a | n/a |
| correct abstention (unanswerable) | 0.231 | 0.923 | 0.923 |
| hallucinated answer (unanswerable) | 0.769 | 0.077 | 0.077 |
| false abstention (answerable) | 0.143 | 0.032 | 0.000 |
| must_not_claim violations | 0 | 0 | 0 |

### By category (answer accuracy / fact coverage@K / context precision)

| category | n | ai-default | code-only-baseline-index | final-default-r3 |
|---|---|---|---|---|
| comparison | 5 | 0.600 / 1.000 / 0.084 | 1.000 / 1.000 / 0.192 | 1.000 / 1.000 / 0.152 |
| cross_doc | 6 | 0.333 / 0.583 / 0.163 | 0.833 / 0.667 / 0.311 | 0.667 / 0.583 / 0.325 |
| definition | 9 | 1.000 / 0.778 / 0.278 | 0.889 / 0.778 / 0.206 | 1.000 / 0.778 / 0.379 |
| exact_number | 13 | 0.923 / 0.923 / 0.255 | 1.000 / 0.923 / 0.334 | 1.000 / 1.000 / 0.353 |
| factual | 14 | 0.643 / 0.679 / 0.116 | 0.857 / 0.679 / 0.264 | 0.857 / 0.786 / 0.238 |
| multi_hop | 4 | 0.500 / 0.625 / 0.256 | 1.000 / 0.750 / 0.458 | 1.000 / 0.750 / 0.424 |
| procedural | 8 | 0.625 / 0.875 / 0.123 | 1.000 / 0.875 / 0.151 | 1.000 / 1.000 / 0.152 |
| table | 4 | 0.750 / 0.750 / 0.150 | 0.750 / 0.750 / 0.183 | 1.000 / 0.750 / 0.252 |
| unanswerable | 13 | n/a / n/a / n/a | n/a / n/a / n/a | n/a / n/a / n/a |

### Latency, p50 / p95 (ms)

| stage | ai-default | code-only-baseline-index | final-default-r3 |
|---|---|---|---|
| wall_ms | 20273 / 45875 | 22772 / 34272 | 17914 / 33634 |
| retrieval_ms | 2050 / 3416 | 723 / 1483 | 867 / 3997 |
| rerank_ms | 1471 / 15004 | 6297 / 10229 | 5616 / 7708 |
| evidence_manifest_ms | 9 / 28 | 9 / 22 | 6 / 19 |
| generation_ms | 7144 / 21829 | 8396 / 19143 | 6551 / 20374 |
| evaluation_ms | 5379 / 19235 | 3953 / 8320 | 2606 / 4935 |
