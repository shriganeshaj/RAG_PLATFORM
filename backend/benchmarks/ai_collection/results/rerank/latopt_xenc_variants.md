# Reranker ablation: latopt_xenc_variants

63 answerable questions, same candidate pool for every variant.

| variant | reranked ok | hit@5 | hit@10 | mrr | ndcg@5 | fact_cov@5 | latency P50 / P95 (ms) | calls |
|---|---|---|---|---|---|---|---|---|
| retrieval | 63/63 | 0.857 | 0.905 | 0.683 | 0.694 | 0.802 | 0 / 0 | 0.0 |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | 63/63 | 0.603 | 0.651 | 0.470 | 0.441 | 0.548 | 1590 / 2144 | 0.0 |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256:fp32 | 63/63 | 0.603 | 0.651 | 0.472 | 0.442 | 0.556 | 2246 / 2572 | 0.0 |
| xenc:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | 63/63 | 0.603 | 0.651 | 0.472 | 0.442 | 0.556 | 1765 / 2028 | 0.0 |
| onnx:BAAI/bge-reranker-base@256 | 63/63 | 0.619 | 0.794 | 0.504 | 0.457 | 0.563 | 5776 / 6762 | 0.0 |

## Paired delta vs retrieval order (all questions, then only those the reranker actually scored)

| variant | metric | delta [95% CI] | W/L/T | sign p | | delta, scored-only |
|---|---|---|---|---|---|---|
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | hit@5 | **-0.254 [-0.381, -0.127]** | 3/19/41 | 0.0009 | | -0.254 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | mrr | **-0.213 [-0.331, -0.097]** | 8/27/28 | 0.0019 | | -0.213 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | ndcg@5 | **-0.252 [-0.364, -0.144]** | 9/30/24 | 0.0011 | | -0.252 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | fact_cov@5 | **-0.254 [-0.381, -0.127]** | 4/21/38 | 0.0009 | | -0.254 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256:fp32 | hit@5 | **-0.254 [-0.381, -0.127]** | 3/19/41 | 0.0009 | | -0.254 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256:fp32 | mrr | **-0.211 [-0.330, -0.095]** | 9/28/26 | 0.0026 | | -0.211 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256:fp32 | ndcg@5 | **-0.252 [-0.364, -0.143]** | 9/31/23 | 0.0007 | | -0.252 (n=63) |
| onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256:fp32 | fact_cov@5 | **-0.246 [-0.373, -0.119]** | 4/21/38 | 0.0009 | | -0.246 (n=63) |
| xenc:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | hit@5 | **-0.254 [-0.381, -0.127]** | 3/19/41 | 0.0009 | | -0.254 (n=63) |
| xenc:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | mrr | **-0.211 [-0.330, -0.095]** | 9/28/26 | 0.0026 | | -0.211 (n=63) |
| xenc:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | ndcg@5 | **-0.252 [-0.364, -0.143]** | 9/31/23 | 0.0007 | | -0.252 (n=63) |
| xenc:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | fact_cov@5 | **-0.246 [-0.373, -0.119]** | 4/21/38 | 0.0009 | | -0.246 (n=63) |
| onnx:BAAI/bge-reranker-base@256 | hit@5 | **-0.238 [-0.365, -0.111]** | 3/18/42 | 0.0015 | | -0.238 (n=63) |
| onnx:BAAI/bge-reranker-base@256 | mrr | **-0.180 [-0.297, -0.067]** | 12/28/23 | 0.0166 | | -0.180 (n=63) |
| onnx:BAAI/bge-reranker-base@256 | ndcg@5 | **-0.237 [-0.354, -0.127]** | 12/30/21 | 0.0079 | | -0.237 (n=63) |
| onnx:BAAI/bge-reranker-base@256 | fact_cov@5 | **-0.238 [-0.365, -0.111]** | 5/21/37 | 0.0025 | | -0.238 (n=63) |

## By category: hit@5 / MRR

| category | n | retrieval | onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256:fp32 | xenc:cross-encoder/ms-marco-MiniLM-L-6-v2@256 | onnx:BAAI/bge-reranker-base@256 |
|---|---|---|---|---|---|---|
| comparison | 5 | 1.00 / 0.87 | 0.80 / 0.49 | 0.80 / 0.49 | 0.80 / 0.49 | 0.60 / 0.49 |
| cross_doc | 6 | 1.00 / 0.44 | 0.67 / 0.33 | 0.67 / 0.33 | 0.67 / 0.33 | 0.67 / 0.28 |
| definition | 9 | 0.78 / 0.55 | 0.44 / 0.46 | 0.56 / 0.47 | 0.56 / 0.47 | 0.56 / 0.53 |
| exact_number | 13 | 0.92 / 0.78 | 0.46 / 0.47 | 0.46 / 0.43 | 0.46 / 0.43 | 0.46 / 0.48 |
| factual | 14 | 0.71 / 0.66 | 0.64 / 0.51 | 0.64 / 0.56 | 0.64 / 0.56 | 0.71 / 0.60 |
| multi_hop | 4 | 1.00 / 0.71 | 0.50 / 0.33 | 0.25 / 0.32 | 0.25 / 0.32 | 0.75 / 0.60 |
| procedural | 8 | 0.88 / 0.81 | 0.75 / 0.43 | 0.75 / 0.42 | 0.75 / 0.42 | 0.62 / 0.42 |
| table | 4 | 0.75 / 0.62 | 0.75 / 0.75 | 0.75 / 0.75 | 0.75 / 0.75 | 0.75 / 0.62 |

## Fallbacks (question NOT reranked)

- retrieval: 0 
- onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256: 0 
- onnx:cross-encoder/ms-marco-MiniLM-L-6-v2@256:fp32: 0 
- xenc:cross-encoder/ms-marco-MiniLM-L-6-v2@256: 0 
- onnx:BAAI/bge-reranker-base@256: 0 
