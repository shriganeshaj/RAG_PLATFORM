# Inference endpoint benchmark (isolated: no retrieval, rerank or evaluation)

- endpoint `https://chatops.mkcl.org/gemma/`, model `google/gemma-4-E4B-it`; run 2026-11-02 12:55:17 -> 2026-11-02 13:26:04
- 48 cells = prompt sizes x output sizes x concurrency; one repetition per cell; every prompt unique (no prefix-cache help)

## What is neither prefill nor decode

- gateway round trip for a 404 (network + nginx, no model): [540, 446, 407, 381, 932] ms
- **1-token request, 16-token prompt, run sequentially: [16.799, 18.109, 17.514, 15.886, 12.797] s** (median 16.8 s)
- same request x4 at once: [11.555, 11.454, 11.282, 11.366] s
- embedding endpoint, 1 short text: [1454, 1456, 1846] ms

## Per cell (mean over the concurrent requests of the cell)

| prompt tok (server) | out tok | conc | TTFT s | total s | decode tok/s per stream | errors | timeouts | est. queue vs c=1 (s) |
|---|---|---|---|---|---|---|---|---|
| 348 | 100 | 1 | 26.4 | 29.1 | 37.1 | 0 | 0 | - |
| 378 | 100 | 2 | 31.7 | 34.5 | 35.9 | 0 | 0 | 5.3 |
| 359 | 100 | 4 | 24.2 | 26.8 | 38.8 | 0 | 0 | -2.2 |
| 352 | 200 | 1 | 22.1 | 37.3 | 13.1 | 0 | 0 | - |
| 370 | 200 | 2 | 27.7 | 42.8 | 13.2 | 0 | 0 | 5.6 |
| 371 | 200 | 4 | 36.0 | 45.6 | 20.6 | 0 | 0 | 13.8 |
| 359 | 300 | 1 | 34.5 | 51.5 | 17.6 | 0 | 0 | - |
| 380 | 300 | 2 | 19.1 | 37.1 | 16.6 | 0 | 0 | -15.5 |
| 364 | 300 | 4 | 15.4 | 34.6 | 15.6 | 0 | 0 | -19.1 |
| 370 | 500 | 1 | 12.6 | 50.7 | 13.1 | 0 | 0 | - |
| 360 | 500 | 2 | 12.3 | 51.1 | 12.9 | 0 | 0 | -0.3 |
| 358 | 500 | 4 | 12.4 | 50.0 | 13.3 | 0 | 0 | -0.2 |
| 1068 | 100 | 1 | 11.6 | 14.3 | 36.0 | 0 | 0 | - |
| 1071 | 100 | 2 | 14.3 | 16.6 | 43.7 | 0 | 0 | 2.7 |
| 1087 | 100 | 4 | 15.2 | 18.3 | 32.3 | 0 | 0 | 3.6 |
| 1047 | 200 | 1 | 14.0 | 28.9 | 13.3 | 0 | 0 | - |
| 1088 | 200 | 2 | 16.6 | 26.6 | 19.8 | 0 | 0 | 2.6 |
| 1083 | 200 | 4 | 13.2 | 25.4 | 16.3 | 0 | 0 | -0.8 |
| 1072 | 300 | 1 | 7.5 | 30.6 | 12.9 | 0 | 0 | - |
| 1086 | 300 | 2 | 7.3 | 26.7 | 15.4 | 0 | 0 | -0.1 |
| 1079 | 300 | 4 | 13.0 | 33.7 | 14.5 | 0 | 0 | 5.6 |
| 1062 | 500 | 1 | 7.1 | 45.7 | 12.9 | 0 | 0 | - |
| 1068 | 500 | 2 | 6.9 | 41.6 | 14.4 | 0 | 0 | -0.2 |
| 1082 | 500 | 4 | 9.4 | 49.0 | 12.6 | 0 | 0 | 2.4 |
| 3027 | 100 | 1 | 11.1 | 14.3 | 30.3 | 0 | 0 | - |
| 3060 | 100 | 2 | 10.7 | 14.8 | 24.3 | 0 | 0 | -0.3 |
| 3070 | 100 | 4 | 14.7 | 18.3 | 27.7 | 0 | 0 | 3.7 |
| 3036 | 200 | 1 | 12.1 | 29.3 | 11.6 | 0 | 0 | - |
| 3085 | 200 | 2 | 16.3 | 29.9 | 14.7 | 0 | 0 | 4.3 |
| 3056 | 200 | 4 | 15.7 | 28.8 | 15.3 | 0 | 0 | 3.7 |
| 3052 | 300 | 1 | 13.9 | 35.4 | 13.9 | 0 | 0 | - |
| 3045 | 300 | 2 | 11.1 | 32.7 | 13.8 | 0 | 0 | -2.8 |
| 3088 | 300 | 4 | 10.5 | 33.1 | 13.2 | 0 | 0 | -3.4 |
| 3065 | 500 | 1 | 9.1 | 51.3 | 11.8 | 0 | 0 | - |
| 3070 | 500 | 2 | 9.2 | 45.5 | 13.7 | 0 | 0 | 0.1 |
| 3082 | 500 | 4 | 10.6 | 51.2 | 12.3 | 0 | 0 | 1.6 |
| 5059 | 100 | 1 | 16.6 | 20.0 | 29.4 | 0 | 0 | - |
| 5002 | 100 | 2 | 12.9 | 16.0 | 31.8 | 0 | 0 | -3.7 |
| 5028 | 100 | 4 | 14.6 | 18.0 | 28.9 | 0 | 0 | -2.0 |
| 5030 | 200 | 1 | 24.1 | 34.9 | 18.4 | 0 | 0 | - |
| 5043 | 200 | 2 | 23.2 | 35.6 | 16.1 | 0 | 0 | -0.9 |
| 5043 | 200 | 4 | 19.7 | 29.6 | 20.1 | 0 | 0 | -4.4 |
| 5012 | 300 | 1 | 15.2 | 38.7 | 12.7 | 0 | 0 | - |
| 5036 | 300 | 2 | 12.2 | 37.5 | 11.8 | 0 | 0 | -2.9 |
| 5034 | 300 | 4 | 18.5 | 41.2 | 13.2 | 0 | 0 | 3.3 |
| 5090 | 500 | 1 | 12.2 | 59.2 | 10.6 | 0 | 0 | - |
| 5015 | 500 | 2 | 12.4 | 56.0 | 11.4 | 0 | 0 | 0.2 |
| 5052 | 500 | 4 | 20.4 | 51.3 | 16.1 | 0 | 0 | 8.2 |

## TTFT versus prompt size (concurrency 1, averaged over output sizes)

| prompt tokens | TTFT s (mean) | min | max |
|---|---|---|---|
| 256 | 23.9 | 12.6 | 34.5 |
| 1000 | 10.0 | 7.1 | 14.0 |
| 3000 | 11.5 | 9.1 | 13.9 |
| 5000 | 17.0 | 12.2 | 24.1 |

## Decode speed versus concurrency

| concurrency | per-stream tok/s (mean) | aggregate tok/s (mean) |
|---|---|---|
| 1 | 18.4 | 18.4 |
| 2 | 19.3 | 38.7 |
| 4 | 19.4 | 77.7 |

## Is the stream delivered steadily?

- across 112 streamed responses the median burst held **68 chunks** (max 69), bursts arrived every **5.6 s**
- a steady stream would be ~1 chunk per group; large, regularly spaced bursts mean an intermediary is buffering the SSE response

## Prefix caching probe (3,000-token shared prefix)

| request | TTFT s | total s |
|---|---|---|
| same-prefix #1 | 14.27 | 14.27 |
| same-prefix #2 | 9.20 | 9.20 |
| different prefix | 13.82 | 13.82 |

**Totals:** 112 requests, 0 errors, 0 timeouts.

## Reading (inferences from client-side timings)

- **Prefill is cheap relative to the fixed wait.** TTFT rose -6.9 s from a 256- to a 5000-token prompt (~-1.46 ms per prompt token, i.e. an implied prefill rate of ~inf tok/s at best): shaving prompt tokens buys little here.
- **Decode scales with concurrency** (per stream 18.4 -> 19.4 tok/s at 4x; aggregate 18.4 -> 77.7 tok/s): the server batches requests rather than serialising them. That is accelerator behaviour (continuous batching); a CPU-bound or single-slot server divides per-stream speed by the concurrency.
- Compare the 1-token floor above with the TTFT of the smallest prompt: whatever the floor is, EVERY model call pays it before any token, so the number of sequential model calls on the critical path matters more than their size.
