# Reranker ablation: rerank_ctl_full

63 answerable questions, same candidate pool for every variant.

| variant | reranked ok | hit@5 | hit@10 | mrr | ndcg@5 | fact_cov@5 | latency P50 / P95 (ms) | calls |
|---|---|---|---|---|---|---|---|---|
| retrieval | 63/63 | 0.857 | 0.905 | 0.683 | 0.684 | 0.786 | 0 / 0 | 0.0 |
| llm_single | 60/63 | 0.841 | 0.841 | 0.795 | 0.756 | 0.794 | 8576 / 12361 | 1.0 |
| llm_batched | 59/63 | 0.889 | 0.889 | 0.833 | 0.795 | 0.825 | 5469 / 8882 | 3.3 |

## Paired delta vs retrieval order (all questions, then only those the reranker actually scored)

| variant | metric | delta [95% CI] | W/L/T | sign p | | delta, scored-only |
|---|---|---|---|---|---|---|
| llm_single | hit@5 | -0.016 [-0.111, +0.079] | 4/5/54 | 1.0 | | -0.017 (n=60) |
| llm_single | mrr | +0.112 [+0.031, +0.198] | 14/6/43 | 0.1153 | | +0.117 (n=60) |
| llm_single | ndcg@5 | +0.072 [-0.007, +0.153] | 14/7/42 | 0.1892 | | +0.076 (n=60) |
| llm_single | fact_cov@5 | +0.008 [-0.079, +0.095] | 8/5/50 | 0.5811 | | +0.008 (n=60) |
| llm_batched | hit@5 | +0.032 [-0.064, +0.127] | 6/4/53 | 0.7539 | | +0.034 (n=59) |
| llm_batched | mrr | **+0.150 [+0.073, +0.230]** | 17/4/42 | 0.0072 | | +0.160 (n=59) |
| llm_batched | ndcg@5 | **+0.111 [+0.036, +0.190]** | 18/6/39 | 0.0227 | | +0.119 (n=59) |
| llm_batched | fact_cov@5 | +0.040 [-0.048, +0.135] | 9/5/49 | 0.424 | | +0.042 (n=59) |

## By category: hit@5 / MRR

| category | n | retrieval | llm_single | llm_batched |
|---|---|---|---|---|
| comparison | 5 | 1.00 / 0.87 | 0.80 / 0.80 | 1.00 / 1.00 |
| cross_doc | 6 | 1.00 / 0.44 | 0.83 / 0.64 | 0.83 / 0.64 |
| definition | 9 | 0.78 / 0.55 | 0.67 / 0.67 | 0.78 / 0.78 |
| exact_number | 13 | 0.92 / 0.78 | 0.85 / 0.85 | 0.92 / 0.87 |
| factual | 14 | 0.71 / 0.66 | 0.93 / 0.84 | 0.93 / 0.81 |
| multi_hop | 4 | 1.00 / 0.71 | 1.00 / 1.00 | 1.00 / 1.00 |
| procedural | 8 | 0.88 / 0.81 | 0.88 / 0.88 | 0.88 / 0.88 |
| table | 4 | 0.75 / 0.62 | 0.75 / 0.62 | 0.75 / 0.75 |

## Fallbacks (question NOT reranked)

- retrieval: 0 
- llm_single: 3 {'rp-17': ['rerank_error'], 'cs-01': ['rerank_error'], 'cs-12': ['rerank_error']}
- llm_batched: 4 {'rp-09': ['rerank_error'], 'rp-16': ['rerank_error'], 'rp-17': ['rerank_error'], 'cs-12': ['rerank_error']}
