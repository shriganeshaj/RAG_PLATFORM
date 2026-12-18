# BEIR/nfcorpus (test) — retrieval benchmark

3633 documents (3670 chunks), 323 queries with human relevance labels. Embeddings BAAI/bge-m3, reranker google/gemma-4-E4B-it. Finished 2026-10-21 07:17:09Z.

| variant | nDCG@10 | Recall@5 | Recall@10 | Hit@1 | Hit@5 | Hit@10 | MRR@10 | retrieval p50 / p95 ms | rerank p95 ms |
|---|---|---|---|---|---|---|---|---|---|
| dense (BGE-M3 only) | 0.3137 | 0.1215 | 0.1470 | 0.4334 | 0.6347 | 0.6780 | 0.5210 | 1772.0 / 2129.1 | - |
| sparse (BM25 / FTS5 only) | 0.3236 | 0.1216 | 0.1553 | 0.4303 | 0.6471 | 0.6935 | 0.5244 | 42.6 / 70.7 | - |
| hybrid RRF | 0.3436 | 0.1331 | 0.1623 | 0.4613 | 0.6718 | 0.7245 | 0.5604 | 1846.7 / 2043.9 | - |
| hybrid weighted | 0.3475 | 0.1330 | 0.1644 | 0.4582 | 0.6904 | 0.7245 | 0.5571 | 930.9 / 2048.1 | - |

Latency was measured with concurrent queries (see `concurrency` in the JSON), so it includes contention on the shared embedding endpoint.
