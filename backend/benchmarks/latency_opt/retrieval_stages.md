# Retrieval benchmark: cold vs warm, by stage

- run 2026-11-03 10:19:28; host Intel64 Family 6 Model 154 Stepping 4, GenuineIntel, 12 logical CPUs
- real Chroma + SQLite on a copy of the data dir, real remote embedding endpoint, retrieval cache off, production timeouts; no LLM calls unless a 'loaded' run says so

## Query embedding (remote BGE-M3, unique questions)

| case | n | P50 ms | P95 | P99 | max |
|---|---|---|---|---|---|
| sequential, unique | 76 | 52.5 | 62.6 | 67.3 | 453.8 |
| LRU hit (same question again) | 30 | 0.0 | 0.0 | 0.0 | 0.0 |
| 4 at once | 76 | 66.0 | 133.2 | 220.3 | 229.1 |

First call in a fresh process: 453.8 ms; errors: 0.

## sparse (BM25 / FTS5 only)

questions 76, top_k 20, opening the store 367.5 ms

| pass | e2e P50 ms | P95 | P99 | max | first query | errors | timeouts | candidates (mean) | CPU % mean/max | RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|
| cold (first pass in a fresh process) | 81.3 | 110.1 | 132.3 | 261.0 | 261.0 | 0 | 0 | 22.3 | 92.2/106.3 | 163 |
| warm 1 | 74.0 | 95.2 | 99.1 | 101.0 | 65.3 | 0 | 0 | 22.3 | 96.6/106.3 | 163 |
| warm 2 | 72.0 | 88.9 | 95.0 | 98.1 | 71.0 | 0 | 0 | 22.3 | 97.3/105.7 | 163 |

Stage P50 / P95 / P99 ms:

| stage | cold | warm 1 | warm 2 |
|---|---|---|---|
| bm25_search | 27.9 / 49.1 / 55.0 | 22.5 / 34.9 / 40.5 | 21.3 / 35.4 / 36.2 |
| dedup_diversity | 23.7 / 28.4 / 30.1 | 23.8 / 30.1 / 31.7 | 23.0 / 28.0 / 29.0 |
| expansion | 15.1 / 19.8 / 20.9 | 14.6 / 17.7 / 18.2 | 14.1 / 17.2 / 19.7 |
| fusion | 0.0 / 0.4 / 0.4 | 0.0 / 0.4 / 0.5 | 0.0 / 0.4 / 0.5 |
| hydrate | 10.3 / 13.9 / 14.9 | 10.4 / 12.1 / 14.8 | 9.9 / 11.8 / 14.7 |

## dense (Chroma only)

questions 76, top_k 20, opening the store 382.4 ms, warm() {'warmed': 6, 'partitions': [{'partition': 'kb_17f3924d0c72d4e55cd532396403628c', 'vectors': 6045, 'ms': 4787}, {'partition': 'kb_3c50ee86783d22cfc93eac752471e56d', 'vectors': 764, 'ms': 272}, {'partition': 'kb_7984cd3a5d39f89456ea5cfd61221c4e', 'vectors': 42, 'ms': 572}, {'partition': 'kb_a6242e723eb0d0cb78961f1a1d6b28e4', 'vectors': 24, 'ms': 561}, {'partition': 'kb_4e4b039fe8ea08a9a4ee5b979dc6c70a', 'vectors': 1, 'ms': 510}, {'partition': 'kb_56d9e8c681f6c6c71069769f69b94539', 'vectors': 1, 'ms': 476}], 'total_ms': 7258, 'seconds': 7.26}

| pass | e2e P50 ms | P95 | P99 | max | first query | errors | timeouts | candidates (mean) | CPU % mean/max | RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|
| cold (first pass in a fresh process) | 115.1 | 139.7 | 153.8 | 2975.2 | 2975.2 | 0 | 0 | 22.4 | 55.2/193.8 | 187 |
| warm 1 | 125.5 | 207.1 | 236.1 | 527.9 | 132.5 | 0 | 0 | 22.4 | 50.6/77.8 | 271 |
| warm 2 | 117.3 | 151.7 | 183.4 | 184.4 | 107.8 | 0 | 0 | 22.4 | 54.9/76.4 | 271 |

Stage P50 / P95 / P99 ms:

| stage | cold | warm 1 | warm 2 |
|---|---|---|---|
| dedup_diversity | 20.4 / 27.5 / 31.7 | 23.6 / 46.8 / 60.7 | 22.8 / 36.8 / 42.1 |
| expansion | 13.6 / 20.5 / 36.5 | 14.4 / 24.3 / 33.7 | 14.1 / 21.2 / 26.9 |
| fusion | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 |
| hydrate | 9.6 / 12.9 / 17.8 | 11.1 / 18.2 / 23.4 | 10.1 / 16.2 / 19.8 |
| query_embedding | 54.0 / 66.9 / 87.8 | 62.1 / 122.0 / 138.9 | 57.7 / 87.1 / 110.0 |
| vector_search | 14.4 / 24.8 / 31.3 | 14.0 / 26.6 / 32.1 | 13.5 / 19.8 / 21.1 |

## hybrid (RRF)

questions 76, top_k 20, opening the store 419.5 ms, warm() {'warmed': 6, 'partitions': [{'partition': 'kb_17f3924d0c72d4e55cd532396403628c', 'vectors': 6045, 'ms': 1580}, {'partition': 'kb_3c50ee86783d22cfc93eac752471e56d', 'vectors': 764, 'ms': 268}, {'partition': 'kb_7984cd3a5d39f89456ea5cfd61221c4e', 'vectors': 42, 'ms': 537}, {'partition': 'kb_a6242e723eb0d0cb78961f1a1d6b28e4', 'vectors': 24, 'ms': 538}, {'partition': 'kb_4e4b039fe8ea08a9a4ee5b979dc6c70a', 'vectors': 1, 'ms': 557}, {'partition': 'kb_56d9e8c681f6c6c71069769f69b94539', 'vectors': 1, 'ms': 554}], 'total_ms': 4084, 'seconds': 4.08}

| pass | e2e P50 ms | P95 | P99 | max | first query | errors | timeouts | candidates (mean) | CPU % mean/max | RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|
| cold (first pass in a fresh process) | 119.3 | 192.1 | 300.2 | 1762.3 | 1762.3 | 0 | 0 | 22.2 | 81.5/243.8 | 192 |
| warm 1 | 112.0 | 154.5 | 159.0 | 396.6 | 130.8 | 0 | 0 | 22.2 | 77.9/100.0 | 279 |
| warm 2 | 114.4 | 164.8 | 178.2 | 178.9 | 106.0 | 0 | 0 | 22.2 | 73.6/100.2 | 280 |

Stage P50 / P95 / P99 ms:

| stage | cold | warm 1 | warm 2 |
|---|---|---|---|
| bm25_search | 24.6 / 49.8 / 60.2 | 25.9 / 42.3 / 56.2 | 23.8 / 37.2 / 41.8 |
| dedup_diversity | 23.9 / 37.0 / 41.2 | 22.2 / 33.3 / 37.3 | 21.9 / 27.4 / 29.8 |
| expansion | 14.3 / 30.7 / 32.5 | 13.8 / 19.1 / 24.2 | 13.1 / 18.0 / 22.8 |
| fusion | 0.4 / 0.7 / 1.1 | 0.4 / 0.6 / 0.7 | 0.4 / 0.6 / 0.7 |
| hydrate | 9.8 / 14.6 / 16.5 | 9.4 / 14.7 / 16.4 | 9.4 / 13.1 / 14.2 |
| query_embedding | 52.2 / 120.9 / 231.1 | 51.3 / 84.6 / 100.1 | 58.2 / 105.2 / 111.3 |
| vector_search | 13.8 / 23.9 / 43.0 | 12.5 / 18.5 / 21.1 | 12.8 / 16.6 / 17.1 |

## hybrid, authorised-document pre-filter (half the documents)

questions 76, top_k 20, opening the store 312.3 ms, warm() {'warmed': 6, 'partitions': [{'partition': 'kb_17f3924d0c72d4e55cd532396403628c', 'vectors': 6045, 'ms': 1286}, {'partition': 'kb_3c50ee86783d22cfc93eac752471e56d', 'vectors': 764, 'ms': 918}, {'partition': 'kb_7984cd3a5d39f89456ea5cfd61221c4e', 'vectors': 42, 'ms': 835}, {'partition': 'kb_a6242e723eb0d0cb78961f1a1d6b28e4', 'vectors': 24, 'ms': 647}, {'partition': 'kb_4e4b039fe8ea08a9a4ee5b979dc6c70a', 'vectors': 1, 'ms': 578}, {'partition': 'kb_56d9e8c681f6c6c71069769f69b94539', 'vectors': 1, 'ms': 673}], 'total_ms': 4988, 'seconds': 4.99}

| pass | e2e P50 ms | P95 | P99 | max | first query | errors | timeouts | candidates (mean) | CPU % mean/max | RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|
| cold (first pass in a fresh process) | 110.3 | 208.5 | 244.2 | 787.3 | 787.3 | 0 | 0 | 0 | 95.7/135.1 | 128 |
| warm 1 | 124.3 | 209.0 | 234.7 | 262.5 | 220.9 | 0 | 0 | 0 | 99.0/123.8 | 232 |
| warm 2 | 108.5 | 179.2 | 205.3 | 208.0 | 149.5 | 0 | 0 | 0 | 100.2/118.7 | 230 |

Stage P50 / P95 / P99 ms:

| stage | cold | warm 1 | warm 2 |
|---|---|---|---|
| bm25_search | 98.8 / 196.1 / 232.7 | 109.8 / 194.6 / 216.5 | 96.9 / 166.1 / 191.7 |
| dedup_diversity | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 |
| fusion | 0.0 / 0.0 / 0.1 | 0.0 / 0.1 / 0.1 | 0.0 / 0.0 / 0.1 |
| hydrate | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 |
| query_embedding | 64.6 / 87.0 / 117.2 | 60.0 / 77.9 / 105.4 | 62.7 / 71.2 / 76.0 |
| vector_search | 1.6 / 2.4 / 3.4 | 1.7 / 2.9 / 3.3 | 1.8 / 2.2 / 2.7 |

## hybrid next to model inference (embed+cpu)

questions 76, top_k 20, opening the store 285.1 ms, warm() {'warmed': 6, 'partitions': [{'partition': 'kb_17f3924d0c72d4e55cd532396403628c', 'vectors': 6045, 'ms': 533}, {'partition': 'kb_3c50ee86783d22cfc93eac752471e56d', 'vectors': 764, 'ms': 88}, {'partition': 'kb_7984cd3a5d39f89456ea5cfd61221c4e', 'vectors': 42, 'ms': 243}, {'partition': 'kb_a6242e723eb0d0cb78961f1a1d6b28e4', 'vectors': 24, 'ms': 215}, {'partition': 'kb_4e4b039fe8ea08a9a4ee5b979dc6c70a', 'vectors': 1, 'ms': 236}, {'partition': 'kb_56d9e8c681f6c6c71069769f69b94539', 'vectors': 1, 'ms': 602}], 'total_ms': 1943, 'seconds': 1.94}

| pass | e2e P50 ms | P95 | P99 | max | first query | errors | timeouts | candidates (mean) | CPU % mean/max | RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|
| cold (first pass in a fresh process) | 92.1 | 205.9 | 415.5 | 2016.8 | 2016.8 | 0 | 0 | 22.2 | 63.5/212.5 | 192 |
| warm 1 | 102.0 | 183.4 | 248.3 | 282.3 | 152.1 | 0 | 0 | 22.2 | 53.8/82.5 | 278 |
| warm 2 | 82.7 | 106.7 | 121.6 | 122.2 | 80.1 | 0 | 0 | 22.2 | 52.2/70.8 | 280 |
| warm + concurrent load (embed+cpu) | 302.0 | 402.2 | 536.8 | 977.2 | 977.2 | 0 | 0 | 22.2 | 117.8/839.6 | 602 |

Stage P50 / P95 / P99 ms:

| stage | cold | warm 1 | warm 2 | warm + concurrent load |
|---|---|---|---|---|
| bm25_search | 14.5 / 30.5 / 33.8 | 16.2 / 31.5 / 37.3 | 12.6 / 19.9 / 22.5 | 23.8 / 48.2 / 73.8 |
| dedup_diversity | 9.9 / 23.7 / 26.6 | 11.2 / 22.4 / 24.3 | 8.6 / 13.5 / 15.0 | 14.1 / 30.7 / 34.7 |
| expansion | 9.0 / 23.7 / 38.4 | 9.4 / 17.3 / 22.3 | 6.4 / 14.7 / 22.0 | 17.2 / 52.0 / 67.0 |
| fusion | 0.3 / 0.8 / 1.5 | 0.3 / 0.7 / 1.0 | 0.2 / 0.4 / 0.9 | 0.3 / 0.8 / 1.1 |
| hydrate | 6.1 / 19.8 / 76.4 | 7.7 / 12.3 / 15.2 | 4.5 / 11.3 / 17.1 | 13.1 / 33.4 / 49.4 |
| query_embedding | 53.9 / 99.7 / 338.9 | 59.2 / 139.3 / 206.2 | 54.0 / 64.0 / 67.1 | 209.0 / 289.5 / 416.7 |
| vector_search | 8.5 / 17.0 / 20.2 | 9.8 / 17.5 / 20.5 | 6.0 / 16.2 / 21.8 | 24.1 / 56.4 / 115.3 |

Background work done during the loaded pass: [{'embed_calls': 174, 'cpu_scorings': 2}]
