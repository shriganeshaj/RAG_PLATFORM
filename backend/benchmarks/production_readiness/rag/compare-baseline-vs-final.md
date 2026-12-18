### Overall

| metric | prod-baseline-default | prod-final-default | delta |
|---|---|---|---|
| answer accuracy (all) | 0.972 | 0.957 | -0.015 |
| answer fact recall | 0.972 | 0.957 | -0.015 |
| retrieval recall@K (chunk) | 0.941 | 0.939 | -0.002 |
| retrieval fact coverage@K | 0.958 | 0.957 | -0.001 |
| retrieval precision@K | 0.303 | 0.306 | +0.003 |
| retrieval MRR | 0.947 | 0.945 | -0.002 |
| retrieval nDCG@K | 0.921 | 0.919 | -0.002 |
| post-rerank fact coverage@K | 1.000 | 1.000 | +0.000 |
| context recall (final) | 0.986 | 0.971 | -0.015 |
| context precision (final) | 0.834 | 0.821 | -0.013 |
| faithfulness (LLM judge) | 0.961 | 0.957 | -0.004 |
| answer relevance (LLM judge) | 1.000 | 1.000 | +0.000 |
| citation precision | 0.965 | 0.955 | -0.010 |
| citation recall | 0.986 | 0.971 | -0.015 |
| answers carrying a citation | 0.986 | 0.971 | -0.015 |
| invalid citation markers | 0 | 0 | +0.000 |
| conflict surfaced+flagged | 1.000 | 1.000 | +0.000 |
| missing subject acknowledged | 1.000 | 1.000 | +0.000 |
| correct abstention (unanswerable) | 1.000 | 1.000 | +0.000 |
| hallucinated answer (unanswerable) | 0.000 | 0.000 | +0.000 |
| false abstention (answerable) | 0.014 | 0.043 | +0.029 |
| must_not_claim violations | 0 | 0 | +0.000 |

### By category (answer accuracy / fact coverage@K / context precision)

| category | n | prod-baseline-default | prod-final-default |
|---|---|---|---|
| comparison | 10 | 0.900 / 1.000 / 0.823 | 0.900 / 1.000 / 0.807 |
| conflict | 9 | 0.889 / 0.667 / 0.767 | 0.889 / 0.667 / 0.778 |
| cross_document | 5 | 1.000 / 1.000 / 1.000 | 1.000 / 1.000 / 1.000 |
| factual | 15 | 1.000 / 1.000 / 0.828 | 1.000 / 1.000 / 0.822 |
| identifier | 6 | 1.000 / 1.000 / 0.917 | 1.000 / 1.000 / 0.917 |
| insufficient | 14 | n/a / n/a / n/a | n/a / n/a / n/a |
| multi_hop | 6 | 1.000 / 1.000 / 0.806 | 1.000 / 1.000 / 0.861 |
| partial | 3 | 1.000 / 1.000 / 1.000 | 1.000 / 1.000 / 1.000 |
| procedural | 5 | 1.000 / 1.000 / 0.733 | 1.000 / 1.000 / 0.733 |
| table | 13 | 1.000 / 1.000 / 0.808 | 0.923 / 1.000 / 0.750 |

### Latency, p50 / p95 (ms)

| stage | prod-baseline-default | prod-final-default | p50 delta |
|---|---|---|---|
| wall_ms | 12709 / 24447 | 14171 / 25324 | +1461 |
| retrieval_ms | 302 / 505 | 821 / 2024 | +520 |
| rerank_ms | 5665 / 7867 | 6114 / 7722 | +449 |
| evidence_manifest_ms | 1 / 10 | 1 / 4 | +0 |
| generation_ms | 3700 / 11566 | 4495 / 12385 | +795 |
| evaluation_ms | 1739 / 4580 | 1963 / 3587 | +224 |
