# Scripts

Command-line tools. Run them from `backend/` (`python scripts/<name>.py --help`); each file's
docstring has the full usage. Nothing here runs as part of the application.

## Operations

| Script | What it does |
|---|---|
| [`provision_admin.py`](provision_admin.py) | Create (or promote) the platform's first super_admin. |
| [`reindex_embeddings.py`](reindex_embeddings.py) | Re-embed and re-index all stored chunks with the CURRENT embedding model. |
| [`reingest_multimodal.py`](reingest_multimodal.py) | Re-ingest already-uploaded documents through the multimodal pipeline. |
| [`migrate_vector_partitions.py`](migrate_vector_partitions.py) | CLI: migrate the legacy shared Chroma index into per-knowledge-base partitions. |
| [`build_document_profiles.py`](build_document_profiles.py) | CLI: build (or rebuild) document-level routing profiles. |
| [`summarize_cli.py`](summarize_cli.py) | Summarize large documents from the command line, and manage failures. |

## Evaluation and benchmarks

| Script | What it does |
|---|---|
| [`run_quality_eval.py`](run_quality_eval.py) | Quality evaluation: retrieval accuracy and grounded-answer quality, end to end. |
| [`run_retrieval_eval.py`](run_retrieval_eval.py) | CLI: benchmark retrieval strategies against a QA dataset. |
| [`run_grounded_benchmark.py`](run_grounded_benchmark.py) | CLI: run the grounded-synthesis benchmark against a LIVE running server. |
| [`run_compression_ab.py`](run_compression_ab.py) | A/B the evidence-compression feature: token savings AND answer quality. |
| [`run_latency_benchmark.py`](run_latency_benchmark.py) | CLI: stage-level latency benchmark for the retrieval pipeline. |
| [`run_scalability_benchmark.py`](run_scalability_benchmark.py) | CLI: how retrieval latency behaves as the corpus grows. |
| [`build_quality_corpus.py`](build_quality_corpus.py) | Build the synthetic evaluation corpus (fictional company "Kestrel Analytics"). |
| [`author_quality_benchmark.py`](author_quality_benchmark.py) | One-off authoring helper: emits quality_benchmark.json from compact specs. |

## Checks and diagnostics

| Script | What it does |
|---|---|
| [`check_auth_flow.py`](check_auth_flow.py) | Live end-to-end check of sign-in / sign-out against the REAL app. |
| [`verify_token_budget.py`](verify_token_budget.py) | Verify the token budget against the REAL endpoint. |
| [`ingest_dryrun.py`](ingest_dryrun.py) | Parse -> clean -> chunk a document and report what ingestion WOULD produce. |
| [`check_diagnostics.py`](check_diagnostics.py) | Live end-to-end check of the diagnostics framework against the REAL app (mock LLM): stages recorded, degraded paths labelled, a slowdown flagged, a quiet control NOT flagged, outage captured. |
| [`diagnose_report.py`](diagnose_report.py) | Stage-attributed gold-label diagnosis of a benchmark report and a paired comparison of two runs (CIs, family-wise correction). |
