### Overall

| metric | ai-default | ctl-current-tree | final-default-r2 |
|---|---|---|---|
| answer accuracy (all) | 0.714 | 0.714 | 0.921 |
| answer fact recall | 0.746 | 0.754 | 0.944 |
| retrieval recall@K (chunk) | 0.779 | 0.779 | 0.835 |
| retrieval fact coverage@K | 0.786 | 0.786 | 0.841 |
| retrieval precision@K | 0.184 | 0.184 | 0.194 |
| retrieval MRR | 0.676 | 0.676 | 0.741 |
| retrieval nDCG@K | 0.684 | 0.684 | 0.747 |
| post-rerank fact coverage@K | 0.825 | 0.818 | 0.929 |
| context recall (final) | 0.714 | 0.722 | 0.929 |
| context precision (final) | 0.181 | 0.173 | 0.277 |
| faithfulness (LLM judge) | 0.960 | 0.939 | 0.998 |
| answer relevance (LLM judge) | 0.960 | 0.944 | 0.996 |
| citation precision | 0.757 | 0.761 | 0.759 |
| citation recall | 0.675 | 0.698 | 0.921 |
| answers carrying a citation | 0.794 | 0.825 | 1.000 |
| invalid citation markers | 0 | 0 | 0 |
| conflict surfaced+flagged | n/a | n/a | n/a |
| missing subject acknowledged | n/a | n/a | n/a |
| correct abstention (unanswerable) | 0.231 | 0.923 | 0.846 |
| hallucinated answer (unanswerable) | 0.769 | 0.077 | 0.154 |
| false abstention (answerable) | 0.143 | 0.159 | 0.000 |
| must_not_claim violations | 0 | 0 | 0 |

### By category (answer accuracy / fact coverage@K / context precision)

| category | n | ai-default | ctl-current-tree | final-default-r2 |
|---|---|---|---|---|
| comparison | 5 | 0.600 / 1.000 / 0.084 | 0.800 / 1.000 / 0.119 | 1.000 / 1.000 / 0.156 |
| cross_doc | 6 | 0.333 / 0.583 / 0.163 | 0.333 / 0.583 / 0.163 | 0.667 / 0.583 / 0.284 |
| definition | 9 | 1.000 / 0.778 / 0.278 | 0.889 / 0.778 / 0.164 | 1.000 / 0.778 / 0.379 |
| exact_number | 13 | 0.923 / 0.923 / 0.255 | 0.923 / 0.923 / 0.185 | 1.000 / 1.000 / 0.351 |
| factual | 14 | 0.643 / 0.679 / 0.116 | 0.643 / 0.679 / 0.187 | 0.857 / 0.786 / 0.227 |
| multi_hop | 4 | 0.500 / 0.625 / 0.256 | 0.500 / 0.625 / 0.307 | 0.750 / 0.625 / 0.424 |
| procedural | 8 | 0.625 / 0.875 / 0.123 | 0.625 / 0.875 / 0.126 | 1.000 / 1.000 / 0.152 |
| table | 4 | 0.750 / 0.750 / 0.150 | 0.750 / 0.750 / 0.150 | 1.000 / 0.750 / 0.232 |
| unanswerable | 13 | n/a / n/a / n/a | n/a / n/a / n/a | n/a / n/a / n/a |

### Latency, p50 / p95 (ms)

| stage | ai-default | ctl-current-tree | final-default-r2 |
|---|---|---|---|
| wall_ms | 20273 / 45875 | 27427 / 53409 | 14897 / 30378 |
| retrieval_ms | 2050 / 3416 | 4475 / 10563 | 562 / 1900 |
| rerank_ms | 1471 / 15004 | 415 / 12065 | 4776 / 6292 |
| evidence_manifest_ms | 9 / 28 | 75 / 159 | 6 / 15 |
| generation_ms | 7144 / 21829 | 6506 / 25772 | 5811 / 22809 |
| evaluation_ms | 5379 / 19235 | 4672 / 9624 | 2329 / 3467 |
