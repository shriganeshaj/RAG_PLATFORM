# Measured results — evidence index

Every number below was produced by a script in this repo against the real platform code and the
live model endpoints (Gemma `google/gemma-4-E4B-it` on vLLM, `BAAI/bge-m3` embeddings). Each row
names the result file and the command that regenerates it. Run commands from `backend/`.

## 1. Retrieval on a public benchmark (BEIR, human relevance labels) — measured 2026-10-21

8,816 documents ingested through the platform's own pipeline (parser, chunker, BGE-M3, partitioned
Chroma, SQLite FTS5). 0 ingestion failures. Document-level metrics; nDCG@10 uses graded qrels.

| dataset | docs / chunks | queries | dense only | BM25 only | **hybrid RRF** | hybrid weighted |
|---|---|---|---|---|---|---|
| SciFact nDCG@10 | 5,183 / 5,259 | 300 | 0.648 | 0.649 | **0.684** | 0.688 |
| SciFact Hit@10 | | | 81.0% | 82.0% | **86.7%** | 84.3% |
| SciFact Recall@10 | | | 79.3% | 80.1% | **85.2%** | 83.0% |
| NFCorpus nDCG@10 | 3,633 / 3,670 | 323 | 0.314 | 0.324 | **0.344** | 0.348 |
| NFCorpus Hit@10 | | | 67.8% | 69.4% | **72.5%** | 72.5% |

Files: `benchmarks/beir/results/{scifact,nfcorpus}-retrieval.{md,json}` (per-query rows included).

    python scripts/run_beir_benchmark.py ingest --dataset scifact      # ~18 min
    python scripts/run_beir_benchmark.py eval --dataset scifact --no-rerank --label retrieval

Sanity check: an exact brute-force cosine search over the same stored vectors gives dense
nDCG@10 = 0.6476, identical to the platform's dense path (so HNSW loses nothing here).

**Single-request latency** (150 SciFact queries, one at a time, cold embedding cache each time):

| stage | p50 ms | p95 ms |
|---|---|---|
| vector search (Chroma HNSW) | 13.5 | 35.2 |
| BM25 search (SQLite FTS5) | 14.1 | 52.1 |
| retrieval excluding the embedding call | 19.9 | **56.1** |
| query embedding (remote BGE-M3 HTTP call) | 529 | 1,399 |
| total hybrid retrieval | 544 | 1,438 |

File: `benchmarks/beir/results/scifact-latency-hybrid_rrf.json` —
`python scripts/run_beir_latency.py --dataset scifact --queries 150`

**Bug found by this benchmark (fixed):** with `strategy=dense`, `_apply_modality_boost` sorted
Chroma distances (lower = better) descending, reversing the ranking for any query with a modality
preference. Dense nDCG@10 measured 0.484 before the fix, 0.648 after. The default hybrid strategy
was unaffected. Regression tests: `tests/test_retrieval_pipeline_stages.py` (modality boost section).

## 2. In-house 86-question benchmark (synthetic "Kestrel Analytics" corpus) — measured 2026-10-13/14

32 invented documents (`scripts/build_quality_corpus.py`) so answers cannot come from model training
data; gold facts are anchored in the generated text and re-verified by `tests/test_quality_benchmark.py`.
72 answerable + 14 unanswerable questions. 0 request errors in both runs.

| metric | before (`final-baseline-default`) | after (`final2-after-default`) |
|---|---|---|
| answer accuracy | 0.931 (67/72) | **0.986 (71/72)** |
| correct abstention on unanswerable | 0.929 (13/14) | **1.000 (14/14)** |
| hallucinated answers on unanswerable | 0.071 (1/14) | **0.000 (0/14)** |
| faithfulness (LLM judge) | 0.992 | 0.964 |

Within the "after" run, pre-rerank -> post-rerank: Hit@5 0.986 -> 1.000, MRR 0.947 -> 0.979.
Files: `benchmarks/quality/results/`. Command: `python scripts/run_quality_eval.py --label X --profile default`.
Small sample: one question = 1.4 points; the harness' documented run-to-run noise is about +-1-2 points.

## 3. Vector index partitioning — measured 2026-09-01

6,045-chunk collection: filtered top-20 search 966 ms -> 4.5 ms (one HNSW index per collection and
embedding version instead of a metadata filter). Recall@5 against exact brute force 0.625 -> 0.975
(**8 queries**). Source: `docs/design/RETRIEVAL_UPGRADE.md` §D1.

## 4. MapReduce summarization on a 2,328-page book — measured 2026-10-21

`Mahabharata (Unabridged in English).pdf`: 2,328 pages, 6,044 chunks, 4,053,802 tokens
(495x the 8,192-token window).

* 1,977 LLM calls; largest request (prompt + max output) **7,233 tokens = 88% of the window**;
  largest map prompt 5,573, largest reduce prompt 6,033. **0 context-window errors.**
* Run INCOMPLETE: 709 of ~1,896 map sections and 22 reduce calls succeeded before a network
  outage (DNS failures, then the gateway's IP allowlist returning 403). All 1,246 failed calls are
  those network errors. The partial summary is in `benchmarks/summarization/mahabharata_summary.md`.
* Finish it on an allowed network (reuses every finished call):
  `python scripts/run_summarization_benchmark.py --document doc_ba772ef1cae8 --label mahabharata-resume --resume-cache benchmarks/summarization/work/mahabharata/summary_cache_1792563734.db`

File: `benchmarks/summarization/mahabharata.json` (every call's level, tokens, latency, error).

## 5. Tests — run 2026-10-21

* Backend: 2,173 collected, **2,168 passed, 0 failed, 0 errors**, 5 skipped (need a Redis server).
  `benchmarks/proof/pytest_backend.xml` (JUnit). Plus 2 regression tests added afterwards (pass).
* Frontend: **418 passed** (31 files). `benchmarks/proof/vitest_frontend.txt`.

## Not measured today (blocked)

The model gateway started returning 403 to this machine during the run, so these still need an
allowed network: BEIR hybrid + LLM rerank, a fresh rerun of the 86-question eval, and finishing the
summary. Observed before the block: with 20 BEIR abstracts the rerank prompt reached 8,096-8,907
tokens, above the 8,192 window (the budget guard is in warn mode); worth capping before relying on
rerank for long candidates.
