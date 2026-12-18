# Reranker ablation: rerank_ctl_k30

63 answerable questions, same candidate pool for every variant.

| variant | reranked ok | hit@5 | hit@10 | mrr | ndcg@5 | fact_cov@5 | latency P50 / P95 (ms) | calls |
|---|---|---|---|---|---|---|---|---|
| retrieval | 63/63 | 0.857 | 0.905 | 0.675 | 0.678 | 0.786 | 0 / 0 | 0.0 |
| llm_batched | 61/63 | 0.889 | 0.889 | 0.810 | 0.786 | 0.841 | 5861 / 13273 | 3.4 |

## Paired delta vs retrieval order (all questions, then only those the reranker actually scored)

| variant | metric | delta [95% CI] | W/L/T | sign p | | delta, scored-only |
|---|---|---|---|---|---|---|
| llm_batched | hit@5 | +0.032 [-0.048, +0.127] | 5/3/55 | 0.7266 | | +0.033 (n=61) |
| llm_batched | mrr | **+0.135 [+0.068, +0.205]** | 18/3/42 | 0.0015 | | +0.139 (n=61) |
| llm_batched | ndcg@5 | **+0.108 [+0.038, +0.178]** | 19/5/39 | 0.0066 | | +0.111 (n=61) |
| llm_batched | fact_cov@5 | +0.056 [-0.032, +0.143] | 11/4/48 | 0.1185 | | +0.057 (n=61) |

## By category: hit@5 / MRR

| category | n | retrieval | llm_batched |
|---|---|---|---|
| comparison | 5 | 1.00 / 0.87 | 1.00 / 1.00 |
| cross_doc | 6 | 1.00 / 0.44 | 1.00 / 0.72 |
| definition | 9 | 0.78 / 0.55 | 0.67 / 0.61 |
| exact_number | 13 | 0.92 / 0.78 | 0.92 / 0.87 |
| factual | 14 | 0.71 / 0.66 | 0.93 / 0.77 |
| multi_hop | 4 | 1.00 / 0.71 | 1.00 / 1.00 |
| procedural | 8 | 0.88 / 0.75 | 0.88 / 0.88 |
| table | 4 | 0.75 / 0.62 | 0.75 / 0.75 |

## Fallbacks (question NOT reranked)

- retrieval: 0 
- llm_batched: 2 {'rp-09': ['rerank_error'], 'rp-17': ['rerank_error']}
