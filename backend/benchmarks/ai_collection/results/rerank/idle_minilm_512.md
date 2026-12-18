# Reranker ablation: idle_minilm_512

63 answerable questions, same candidate pool for every variant.

| variant | reranked ok | hit@5 | hit@10 | mrr | ndcg@5 | fact_cov@5 | latency P50 / P95 / P99 (ms) | calls |
|---|---|---|---|---|---|---|---|---|
| retrieval | 63/63 | 0.857 | 0.905 | 0.683 | 0.694 | 0.802 | 0 / 0 / 0 | 0.0 |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512 | 63/63 | 0.683 | 0.778 | 0.574 | 0.543 | 0.643 | 3360 / 5556 / 5924 | 0.0 |

Candidates per question: {'min': 20, 'mean': 20, 'max': 20}. Host: Intel64 Family 6 Model 154 Stepping 4, GenuineIntel, 12 logical CPUs, system CPU 87.1% / 1.1 GB free at the end of the run.

| variant | cold init s | first call ms | RSS MB before -> loaded -> after | process CPU s / wall s (avg cores) |
|---|---|---|---|---|
| retrieval | - | 0 | 197 -> 197 -> 201 | 5.0 / 5.0 (0.99) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512 | 21.91 | 3473 | 201 -> 420 -> 1219 | 1578.1 / 237.5 (6.65) |

## Paired delta vs retrieval order (all questions, then only those the reranker actually scored)

| variant | metric | delta [95% CI] | W/L/T | sign p | | delta, scored-only |
|---|---|---|---|---|---|---|
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512 | hit@5 | **-0.175 [-0.286, -0.048]** | 3/14/46 | 0.0127 | | -0.175 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512 | mrr | -0.109 [-0.217, -0.002] | 12/22/29 | 0.1214 | | -0.109 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512 | ndcg@5 | -0.151 [-0.255, -0.050] | 12/24/27 | 0.0652 | | -0.151 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512 | fact_cov@5 | -0.159 [-0.278, -0.048] | 6/14/43 | 0.1153 | | -0.159 (n=63) |

## By category: hit@5 / MRR

| category | n | retrieval | onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512 |
|---|---|---|---|
| comparison | 5 | 1.00 / 0.87 | 0.80 / 0.64 |
| cross_doc | 6 | 1.00 / 0.44 | 0.67 / 0.61 |
| definition | 9 | 0.78 / 0.55 | 0.56 / 0.56 |
| exact_number | 13 | 0.92 / 0.78 | 0.69 / 0.60 |
| factual | 14 | 0.71 / 0.66 | 0.79 / 0.56 |
| multi_hop | 4 | 1.00 / 0.71 | 0.75 / 0.49 |
| procedural | 8 | 0.88 / 0.81 | 0.50 / 0.47 |
| table | 4 | 0.75 / 0.62 | 0.75 / 0.75 |

## Fallbacks (question NOT reranked)

- retrieval: 0 
- onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@512: 0 
