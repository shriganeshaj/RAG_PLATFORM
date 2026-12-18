# Reranker ablation: rerank_ctl_batched2

63 answerable questions, same candidate pool for every variant.

| variant | reranked ok | hit@5 | hit@10 | mrr | ndcg@5 | fact_cov@5 | latency P50 / P95 (ms) | calls |
|---|---|---|---|---|---|---|---|---|
| retrieval | 63/63 | 0.857 | 0.905 | 0.683 | 0.684 | 0.786 | 0 / 0 | 0.0 |
| llm_batched | 63/63 | 0.921 | 0.921 | 0.842 | 0.819 | 0.873 | 4815 / 7760 | 3.5 |

## Paired delta vs retrieval order (all questions, then only those the reranker actually scored)

| variant | metric | delta [95% CI] | W/L/T | sign p | | delta, scored-only |
|---|---|---|---|---|---|---|
| llm_batched | hit@5 | +0.064 [-0.016, +0.159] | 6/2/55 | 0.2891 | | +0.064 (n=63) |
| llm_batched | mrr | **+0.159 [+0.084, +0.235]** | 19/3/41 | 0.0009 | | +0.159 (n=63) |
| llm_batched | ndcg@5 | **+0.135 [+0.059, +0.209]** | 21/5/37 | 0.0025 | | +0.135 (n=63) |
| llm_batched | fact_cov@5 | +0.087 [+0.000, +0.175] | 12/3/48 | 0.0352 | | +0.087 (n=63) |

## By category: hit@5 / MRR

| category | n | retrieval | llm_batched |
|---|---|---|---|
| comparison | 5 | 1.00 / 0.87 | 1.00 / 1.00 |
| cross_doc | 6 | 1.00 / 0.44 | 1.00 / 0.75 |
| definition | 9 | 0.78 / 0.55 | 0.78 / 0.72 |
| exact_number | 13 | 0.92 / 0.78 | 1.00 / 0.95 |
| factual | 14 | 0.71 / 0.66 | 0.93 / 0.80 |
| multi_hop | 4 | 1.00 / 0.71 | 1.00 / 1.00 |
| procedural | 8 | 0.88 / 0.81 | 0.88 / 0.88 |
| table | 4 | 0.75 / 0.62 | 0.75 / 0.62 |

## Fallbacks (question NOT reranked)

- retrieval: 0 
- llm_batched: 0 
