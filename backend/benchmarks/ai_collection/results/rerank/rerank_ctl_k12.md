# Reranker ablation: rerank_ctl_k12

63 answerable questions, same candidate pool for every variant.

| variant | reranked ok | hit@5 | hit@10 | mrr | ndcg@5 | fact_cov@5 | latency P50 / P95 (ms) | calls |
|---|---|---|---|---|---|---|---|---|
| retrieval | 63/63 | 0.857 | 0.905 | 0.683 | 0.684 | 0.786 | 0 / 0 | 0.0 |
| llm_batched | 63/63 | 0.873 | 0.873 | 0.828 | 0.780 | 0.802 | 4437 / 11755 | 2.2 |

## Paired delta vs retrieval order (all questions, then only those the reranker actually scored)

| variant | metric | delta [95% CI] | W/L/T | sign p | | delta, scored-only |
|---|---|---|---|---|---|---|
| llm_batched | hit@5 | +0.016 [-0.079, +0.111] | 5/4/54 | 1.0 | | +0.016 (n=63) |
| llm_batched | mrr | **+0.145 [+0.067, +0.225]** | 18/4/41 | 0.0043 | | +0.145 (n=63) |
| llm_batched | ndcg@5 | **+0.096 [+0.020, +0.173]** | 19/5/39 | 0.0066 | | +0.096 (n=63) |
| llm_batched | fact_cov@5 | +0.016 [-0.071, +0.103] | 7/4/52 | 0.5488 | | +0.016 (n=63) |

## By category: hit@5 / MRR

| category | n | retrieval | llm_batched |
|---|---|---|---|
| comparison | 5 | 1.00 / 0.87 | 1.00 / 1.00 |
| cross_doc | 6 | 1.00 / 0.44 | 0.83 / 0.64 |
| definition | 9 | 0.78 / 0.55 | 0.67 / 0.67 |
| exact_number | 13 | 0.92 / 0.78 | 0.92 / 0.92 |
| factual | 14 | 0.71 / 0.66 | 0.93 / 0.81 |
| multi_hop | 4 | 1.00 / 0.71 | 1.00 / 1.00 |
| procedural | 8 | 0.88 / 0.81 | 0.88 / 0.88 |
| table | 4 | 0.75 / 0.62 | 0.75 / 0.75 |

## Fallbacks (question NOT reranked)

- retrieval: 0 
- llm_batched: 0 
