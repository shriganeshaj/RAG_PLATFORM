# Retrieval Benchmarks

A benchmark is a list of QA items with **known relevant documents (or chunks)**.
The eval harness retrieves for each question and scores the ranking with
deterministic IR metrics (recall, precision, hit_rate, MRR, NDCG, MAP).

## Item schema

```json
{
  "id": "q1",                                  // unique id
  "question": "free-text user query",
  "collection_id": "col_xxx",                  // must already be ingested
  "relevant_document_ids": ["doc_xxx"],        // document-level relevance
  "relevant_chunk_ids": ["chunk_xxx"],         // OR chunk-level (takes priority)
  "answer": "optional gold answer"             // reserved; not scored yet
}
```

Provide **either** `relevant_document_ids` (practical default) **or**
`relevant_chunk_ids` (precise, but you must know chunk ids from ingestion).
If both are present, chunk-level is used.

## How to author one for your data

1. Upload/ingest documents into a collection (note its `collection_id`).
2. List documents (`GET /api/collections/{id}/documents` or the dashboard) to
   get the real `document_id`s.
3. For each question, mark which document(s) genuinely answer it.
4. Save as `.json` (a list) or `.jsonl` (one object per line).

## Run

```bash
# from backend/
python scripts/run_retrieval_eval.py --dataset benchmarks/your_benchmark.json --k 5
# compare a subset of strategies and save reports:
python scripts/run_retrieval_eval.py \
  --dataset benchmarks/your_benchmark.json \
  --strategies dense sparse hybrid_rrf hybrid_weighted \
  --k 5 --report-md report.md --report-json report.json
```

`sample_benchmark.json` is a template — replace the `REPLACE_WITH_*`
placeholders with real ids before running.

## Comparing against RAGAS

To cross-check our in-house metrics against the RAGAS framework on the same
retrievals:

```bash
pip install -r requirements/eval.txt          # optional, one time
python scripts/run_retrieval_eval.py --dataset benchmarks/your.json --k 5 --ragas
```

RAGAS's retrieval metrics (context_precision / context_recall) need a
ground-truth **`answer`** on every item — so fill in the `answer` field for the
items you want RAGAS to score. RAGAS runs against the same Gemma + BGE endpoints
the app uses (via adapters), so expect it to be slow and to make many LLM calls.

---

## Grounded-synthesis benchmark (`grounded_synthesis_benchmark.json`)

A DIFFERENT kind of benchmark from the one above: this scores generated
ANSWERS end to end (synthesis quality, claim support, citation correctness,
hallucination avoidance) rather than retrieval ranking, so it runs against
the live HTTP API rather than the in-process retrieval service.

### Item schema

```json
{
  "id": "gs001",
  "question": "free-text user query",
  "collection_id": "col_xxx",
  "document_id": "doc_xxx (optional — omit to search the whole collection)",
  "question_type": "fact_lookup | summary | comparison | calculation | multi_hop | explanation | table_analysis | image_analysis | procedural | synthesis | cross_document | ambiguous | unanswerable",
  "expected_answer": "informational only — for a human reviewing the report, not auto-graded",
  "expected_sources": ["doc_xxx", ...],
  "must_not_claim": ["a phrase that must NOT appear in the answer — case-insensitive substring check"]
}
```

### Run

The target server must have `CLAIM_VERIFICATION_ENABLED=true` for the
`grounding`-based checks (claim_support_rate, verified) to have anything to
score; without it, only the `must_not_claim` and source-hit checks run.

```bash
# start a server with the grounded-synthesis pipeline on, e.g.:
CLAIM_VERIFICATION_ENABLED=true ANSWER_PLANNING_ENABLED=true \
CITATION_ALIGNMENT_ENABLED=true python -m uvicorn app.main:app --port 8140

python scripts/run_grounded_benchmark.py \
  --dataset benchmarks/grounded_synthesis_benchmark.json \
  --base-url http://127.0.0.1:8140 \
  --report-json benchmarks/last_run_report.json
```

Prints per-item pass/fail plus the Section-26 style aggregates:
`claim_support_rate`, `unsupported_claim_rate`, `grounded_answer_success_rate`
(no `must_not_claim` violation, no source miss, and grounding verified).

### Current starter set — known scope limits

`grounded_synthesis_benchmark.json` ships with **12 real, live-verified
questions** built from the one real document currently in the "testing"
collection (`coll_d88db0bf83dc`, `ebook_AI.pdf` — an AI course syllabus/
textbook excerpt), covering fact_lookup, summary, multi_hop, comparison,
table_analysis, explanation, procedural, unanswerable, and synthesis. This
is a deliberately honest starter set, not a fabricated 100-200 question
benchmark: every item's `expected_answer` was checked against the actual
retrieved page content, and item `gs009` (unanswerable) was live-verified
to produce the exact canonical fallback string.

Categories this real corpus cannot currently exercise — a genuinely new
document/collection is needed, not more authoring effort against this one:
- **calculation**: the document has almost no clean numeric data to derive
  a total/percentage/rate from. The calculation *mechanism* (deterministic
  corroboration in `calc_utils.py`) is unit-tested against synthetic
  revenue-style numbers instead — see `tests/test_claim_verification.py`.
- **table_analysis / image_analysis** (in the strict sense of a `node_type`
  == table/image evidence item): this document ingested as `table_count=0,
  image_count=0` — `gs006` uses a table that is only *textually* rendered
  in a TEXT node, not a real TABLE node.
- **cross_document / contradiction**: the collection holds two ingested
  copies of the SAME document, not two independently-authored sources —
  `gs012` is labeled `cross_document` but is honestly a same-document
  synthesis question; see its `note` field.

Scaling this to 100-200 items and covering the remaining categories needs:
ingesting a second, genuinely different real document (ideally with real
tables/figures and some numeric/financial content) into a fresh collection,
then authoring more items the same way — verify each `expected_answer`
against real retrieved content before adding it, and run
`run_grounded_benchmark.py` to confirm the item actually behaves as
expected before trusting it as a regression check.

