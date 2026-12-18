# Retrieval benchmark: cold vs warm, by stage

- run 2026-11-03 10:23:17; host Intel64 Family 6 Model 154 Stepping 4, GenuineIntel, 12 logical CPUs
- real Chroma + SQLite on a copy of the data dir, real remote embedding endpoint, retrieval cache off, production timeouts; no LLM calls unless a 'loaded' run says so

## hybrid, authorised-document pre-filter (half the documents)

questions 76, top_k 20, opening the store 1580.7 ms, warm() {'warmed': 6, 'partitions': [{'partition': 'kb_17f3924d0c72d4e55cd532396403628c', 'vectors': 6045, 'ms': 1648}, {'partition': 'kb_3c50ee86783d22cfc93eac752471e56d', 'vectors': 764, 'ms': 273}, {'partition': 'kb_7984cd3a5d39f89456ea5cfd61221c4e', 'vectors': 42, 'ms': 588}, {'partition': 'kb_a6242e723eb0d0cb78961f1a1d6b28e4', 'vectors': 24, 'ms': 537}, {'partition': 'kb_4e4b039fe8ea08a9a4ee5b979dc6c70a', 'vectors': 1, 'ms': 544}, {'partition': 'kb_56d9e8c681f6c6c71069769f69b94539', 'vectors': 1, 'ms': 555}], 'total_ms': 4261, 'seconds': 4.26}

| pass | e2e P50 ms | P95 | P99 | max | first query | errors | timeouts | candidates (mean) | CPU % mean/max | RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|
| cold (first pass in a fresh process) | 190.6 | 745.2 | 917.7 | 9837.1 | 9837.1 | 0 | 0 | 22.1 | 82.4/212.3 | 195 |
| warm 1 | 150.1 | 451.8 | 504.2 | 526.6 | 145.3 | 0 | 0 | 22.1 | 81.6/105.7 | 281 |
| warm 2 | 163.1 | 460.3 | 503.9 | 562.0 | 122.6 | 0 | 0 | 22.1 | 84.2/106.3 | 284 |

Stage P50 / P95 / P99 ms:

| stage | cold | warm 1 | warm 2 |
|---|---|---|---|
| bm25_search | 54.2 / 110.3 / 252.6 | 27.8 / 49.9 / 65.5 | 29.5 / 53.3 / 57.0 |
| dedup_diversity | 20.7 / 41.4 / 62.1 | 16.1 / 22.2 / 24.3 | 16.1 / 27.6 / 36.2 |
| expansion | 17.7 / 33.7 / 40.0 | 14.0 / 17.8 / 21.5 | 13.0 / 21.4 / 35.2 |
| fusion | 0.5 / 1.4 / 1.5 | 0.5 / 0.6 / 0.6 | 0.5 / 0.8 / 1.6 |
| hydrate | 12.3 / 22.4 / 26.2 | 10.1 / 13.7 / 16.2 | 10.4 / 16.6 / 20.9 |
| query_embedding | 55.2 / 95.9 / 106.6 | 59.9 / 98.6 / 135.8 | 62.4 / 90.9 / 108.8 |
| vector_search | 43.3 / 553.2 / 591.9 | 38.2 / 320.7 / 337.0 | 38.6 / 330.3 / 359.6 |
