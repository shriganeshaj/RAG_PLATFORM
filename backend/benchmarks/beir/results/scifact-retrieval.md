# BEIR/scifact (test) — retrieval benchmark

5183 documents (5259 chunks), 300 queries with human relevance labels. Embeddings BAAI/bge-m3, reranker google/gemma-4-E4B-it. Finished 2026-10-21 07:11:21Z.

| variant | nDCG@10 | Recall@5 | Recall@10 | Hit@1 | Hit@5 | Hit@10 | MRR@10 | retrieval p50 / p95 ms | rerank p95 ms |
|---|---|---|---|---|---|---|---|---|---|
| dense (BGE-M3 only) | 0.6476 | 0.7199 | 0.7934 | 0.5100 | 0.7400 | 0.8100 | 0.6105 | 826.9 / 2023.9 | - |
| sparse (BM25 / FTS5 only) | 0.6493 | 0.7259 | 0.8006 | 0.4967 | 0.7467 | 0.8200 | 0.6067 | 71.0 / 104.4 | - |
| hybrid RRF | 0.6835 | 0.7818 | 0.8519 | 0.5167 | 0.8067 | 0.8667 | 0.6383 | 1573.5 / 2058.4 | - |
| hybrid weighted | 0.6878 | 0.7567 | 0.8303 | 0.5500 | 0.7800 | 0.8433 | 0.6533 | 802.3 / 2042.0 | - |

Latency was measured with concurrent queries (see `concurrency` in the JSON), so it includes contention on the shared embedding endpoint.
