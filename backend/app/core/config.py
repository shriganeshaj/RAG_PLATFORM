"""
Centralized configuration. All env-tunable values live here so swapping
adapters (vector DB, LLM, observability backend) in production never
requires hunting through service code for hardcoded values.
"""
import hashlib
from functools import lru_cache
from typing import Optional

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Imported for validation only; keep this module free of heavier app imports.
from app.models.schemas import RetrievalStrategy


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # LLM (OpenAI-compatible custom endpoint)
    llm_api_key: str = ""
    llm_url: str = "https://chatops.mkcl.org/gemma/"
    llm_model: str = "google/gemma-4-E4B-it"
    # Low temperature for grounded generation — reduces the model's tendency to
    # "fill gaps" (hallucinate) when the retrieved context is only partial.
    generation_temperature: float = 0.1

    # Provider selection (app.core.llm_providers). Default reproduces the
    # platform's original hardcoded vLLM deployment exactly — llm_url/
    # llm_api_key/llm_model above ARE that provider's config, unchanged.
    # "openai_compatible" also covers OpenAI itself, Ollama (OpenAI-compat
    # mode), Groq, Mistral, and most other hosted/self-hosted LLM servers —
    # any endpoint speaking the OpenAI chat-completions JSON shape needs
    # only a config change (llm_url/llm_api_key/llm_model), not new code.
    # "anthropic" is a genuinely different wire protocol (system prompt as
    # a top-level field, x-api-key header, content-block response shape).
    llm_provider: str = "openai_compatible"
    # Verify the model servers' TLS certificates. ON by default: prompts, document
    # text and the API key cross this connection, and unverified TLS lets anyone
    # on the path read or alter them. An endpoint with a self-signed/internal cert
    # should be trusted explicitly via LLM_CA_BUNDLE (below), which keeps the
    # connection authenticated; LLM_VERIFY_SSL=false is a local-development escape
    # hatch only and is refused at startup in production.
    llm_verify_ssl: bool = True
    # Path to a PEM CA bundle for an internal CA. Preferred over turning
    # verification off: the connection stays authenticated and encrypted.
    llm_ca_bundle: str = ""
    # Embedding endpoint verification. None = follow llm_verify_ssl (it used to be
    # hardcoded off with no switch at all).
    embedding_verify_ssl: Optional[bool] = None

    # Only read when llm_provider == "anthropic". No default URL/model
    # forced on providers that don't use them, so a misconfigured
    # llm_provider fails loudly (missing api key) rather than silently
    # falling back to something unintended.
    anthropic_api_key: str = ""
    anthropic_url: str = "https://api.anthropic.com"
    anthropic_model: str = "claude-sonnet-4-5-20250929"
    anthropic_version: str = "2023-06-01"

    # Remote BGE-M3 embedding endpoint
    embedding_url: str = "https://chatops.mkcl.org/bge"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    # Only read when embedding_provider == "openai_compatible" — bge_custom
    # is unauthenticated (the pre-existing endpoint takes no headers at
    # all). Separate from llm_api_key: a deployment can mix a self-hosted
    # chat model with a hosted embedding provider using a different key.
    embedding_api_key: str = ""
    # "bge_custom" (default, the platform's existing non-OpenAI-shaped
    # endpoint: POST /embed {"text": "<str>"} -> {"embedding": [...]}) or
    # "openai_compatible" (standard POST /embeddings {"input": [...]} ->
    # {"data": [{"embedding": [...]}, ...]} shape — OpenAI itself, or any
    # embedding server that mimics it). Independent from llm_provider: a
    # deployment can mix a self-hosted chat model with a hosted embedding
    # model, matching the platform's existing llm_url/embedding_url split.
    # There is no "anthropic" embedding provider — Anthropic has no
    # embeddings API.
    embedding_provider: str = "bge_custom"

    @field_validator("llm_provider")
    @classmethod
    def _validate_llm_provider(cls, v: str) -> str:
        allowed = {"openai_compatible", "anthropic"}
        if v not in allowed:
            raise ValueError(f"llm_provider must be one of {sorted(allowed)}, got {v!r}")
        return v

    @field_validator("embedding_provider")
    @classmethod
    def _validate_embedding_provider(cls, v: str) -> str:
        allowed = {"bge_custom", "openai_compatible"}
        if v not in allowed:
            raise ValueError(f"embedding_provider must be one of {sorted(allowed)}, got {v!r}")
        return v

    # Chunking
    chunk_size: int = 800
    chunk_overlap: int = 100

    # Ingestion (async/background) — bulk upload tuning
    # Parallel embedding calls per document (the embedding endpoint takes one
    # text at a time, so we fan out concurrent calls).
    ingest_embed_concurrency: int = 8
    # Global cap on documents ingested at once (backpressure for bulk uploads;
    # protects the embedding endpoint and the process).
    max_concurrent_ingestions: int = 4
    # "recursive" (paragraph packing), "section" (heading-aware) or "outline"
    # (heading-aware for Q&A / report text: see services/ingestion/chunker.py).
    chunk_strategy: str = "recursive"

    @field_validator("chunk_strategy")
    @classmethod
    def _validate_chunk_strategy(cls, v: str) -> str:
        if v not in ("recursive", "section", "outline"):
            raise ValueError(f"CHUNK_STRATEGY={v!r} must be 'recursive', 'section' or 'outline'.")
        return v

    # ─── Multimodal ingestion ───────────────────────────────────────────────
    # Master switch. OFF => parsers emit text nodes only and the pipeline
    # behaves exactly as it did before multimodal support existed.
    multimodal_enabled: bool = True
    extract_tables: bool = True
    extract_images: bool = True

    # DPI used to rasterize a PDF page before cropping figure regions out of it.
    # We crop from a RENDER rather than pulling embedded image XObjects so that
    # charts drawn as vector graphics — which are not embedded images at all —
    # are captured too. Higher = sharper crops, slower ingestion, bigger files.
    pdf_render_dpi: int = 150
    # Ignore extracted regions smaller than this (in rendered pixels): bullets,
    # rules, logos and icons are noise, not figures.
    image_min_width_px: int = 80
    image_min_height_px: int = 80
    # Longest edge an extracted image is downscaled to before storage/vision.
    # Caps both disk usage and vision-token cost; 1024 preserves chart labels.
    image_max_edge_px: int = 1024

    # Vision model — writes the searchable description for every image node.
    # Uses the same OpenAI-compatible chat endpoint (LLM_URL/LLM_MODEL), which
    # must be a vision-capable model. Falls back to caption/nearby text when a
    # call fails, so ingestion never dies on the vision step.
    vision_enabled: bool = True
    # Blank => reuse llm_model. Set only if vision is served by a second model.
    vision_model: str = ""
    vision_max_tokens: int = 500
    # Images are described independently, so they run concurrently. This is the
    # single biggest lever on ingestion time for a figure-heavy document: a
    # measured ~5.4s per figure, and a 428-page book yielded 317 of them.
    # Measured against the deployed vLLM endpoint: 8 concurrent vision calls
    # complete in about the wall time of 1 (~3.1x effective), so 8 roughly halves
    # ingestion versus 4. Raise further only if the endpoint has headroom —
    # beyond its batch capacity, extra concurrency just queues.
    vision_concurrency: int = 8

    # ─── Whole-page transcription fallback ──────────────────────────────────
    # Some PDFs render their body text as vector paths (outlined glyphs) rather
    # than real font characters with a text layer — pdfplumber's glyph-based
    # extraction finds ZERO characters on such a page, even though it looks
    # like an ordinary page of prose. Without this, the whole page falls
    # through to the figure pipeline (parsers.py's vector-cluster detection)
    # and gets indexed as an IMAGE node: the citation then shows a page
    # thumbnail for what is really running text, and the vision model's
    # brief figure-description budget never even attempts a transcription.
    #
    # When a candidate figure region covers most of the page AND pdfplumber
    # found no text lines on it at all (parsers.py's page_ocr_candidate flag),
    # this reclassifies it: a dedicated transcription vision call
    # (PAGE_OCR_TEMPLATE) reads out the page's actual text, and the result
    # becomes a genuine TEXT node — searchable, chunked, cited as text like
    # any other passage — instead of an image with a page-image thumbnail.
    page_ocr_fallback_enabled: bool = True
    # Fraction of the page area a candidate figure region must cover to be
    # treated as "this is effectively the whole page", not a bounded figure a
    # normal page of text happens to sit near.
    page_ocr_min_area_ratio: float = 0.5
    # Generous budget: unlike a figure's few-sentence description, this is a
    # full-page verbatim transcription.
    page_ocr_max_tokens: int = 2000

    # Tables are always indexed as caption + section path + linearized markdown.
    # Enabling this adds ONE extra LLM call per table to also write a short
    # natural-language summary, which materially improves recall for questions
    # phrased in prose ("which region grew fastest?") against a numeric table.
    # OFF by default because it scales ingestion cost with table count.
    table_summarization_enabled: bool = False
    # Truncate a table's markdown beyond this many characters when embedding
    # (the full markdown is still stored for display and for the LLM context).
    table_max_markdown_chars: int = 4000
    # Split a table larger than this into row groups that each repeat the header
    # (services/ingestion/table_service.py::split_table_nodes). Without it every
    # row past table_max_markdown_chars is invisible to search. Applies at
    # ingestion: existing documents keep their single-chunk tables until re-ingested.
    table_split_enabled: bool = True
    table_split_max_chars: int = 3500
    table_split_min_rows: int = 12

    # Query understanding infers which modality a question wants ("what does
    # the diagram show?" -> images) and boosts those nodes by this fraction
    # after fusion. A boost rather than a filter: a question about a chart is
    # often best answered by the paragraph discussing it, so the other
    # modalities must stay in contention. 0.0 disables the preference.
    modality_boost: float = 0.5

    # ─── Relationship graph ────────────────────────────────────────────────
    # After search, pull in structurally-related neighbours of the top hits —
    # a figure's caption, the paragraph that introduces a table, the table a
    # sentence says "see Table 3" about. This is what stops a retrieved table
    # from arriving with no idea what its columns mean.
    graph_expansion_enabled: bool = True
    # Max neighbour nodes added per query (budget guard on context size).
    graph_expansion_max_nodes: int = 4
    # Only expand from hits this well-ranked (0-based index into the results).
    graph_expansion_from_top_n: int = 3
    # Edge types traversed. Full vocabulary (see ingestion/graph_builder.py):
    #   caption_of | references | context_of | next | prev
    # The default deliberately expands only the modality-bridging edges — those
    # are what a chunker destroys. next/prev are still recorded and can be added
    # here for classic neighbouring-passage expansion, at the cost of a bigger
    # context on every single query.
    graph_expansion_rel_types: str = "caption_of,references,context_of"
    # Score assigned to an expanded neighbour, as a fraction of the score of
    # the hit it was pulled in by. Keeps neighbours below real hits when the
    # final list is sorted, without dropping them.
    graph_expansion_score_damping: float = 0.5

    # ─── Entity / relation extraction (knowledge graph, phase 1) ────────────
    # Extracts named entities (people, orgs, dates, ...) and the factual
    # relationships stated between them from ingested text/tables, building a
    # second, semantic graph alongside the structural one above
    # (node_relations). OFF by default: it adds LLM-call cost to ingestion on
    # top of the pipeline this session already tuned for speed (same
    # rationale as table_summarization_enabled/query_rewriting_enabled). A
    # failure here never fails the document — see ingestion_service.py's
    # isolated try/except around this stage.
    #
    # entity_extraction_enabled/entity_extract_batch_chars/entity_extract_
    # max_tokens/entity_extract_types ARE part of ingestion_pipeline_version
    # below (entity_extract_concurrency/entity_merge_* deliberately are not —
    # see that property's docstring for why). IngestionService.clone_from
    # reuses a source document's already-extracted entities via RESOLUTION
    # only (entity_service.clone_entities_for_document), so a source whose
    # entities were extracted under DIFFERENT settings must not be treated as
    # a valid clone source — the hash is what stops that.
    entity_extraction_enabled: bool = False
    # Batched like whole-document summarization (summarize_batch_chars), NOT
    # per-chunk like vision: extraction runs over TEXT, which vastly
    # outnumbers images, so one LLM call per chunk would multiply ingestion's
    # call count 10-100x on a large document. Smaller than summarize_batch_
    # chars (24000) because the model must ENUMERATE every entity/relation in
    # structured JSON rather than write a bullet summary — output is far more
    # token-dense per input char here, so a smaller input keeps the response
    # from truncating at entity_extract_max_tokens. Tune against measured
    # behavior on the deployed endpoint, the same way summarize_batch_chars was.
    entity_extract_batch_chars: int = 8000
    # Batches are independent -> run concurrently, same idiom as
    # summarize_max_concurrency/vision_concurrency.
    entity_extract_concurrency: int = 8
    entity_extract_max_tokens: int = 1200
    # Allowlist offered to the extraction prompt so the model can't invent
    # open-ended types. Comma-separated -> parsed list, mirrors
    # graph_expansion_rel_types.
    entity_extract_types: str = "person,org,location,date,product,event,metric,other"

    # ─── Entity merge (knowledge graph, phase 2) ─────────────────────────────
    # Cross-document dedup beyond phase 1's free exact-name match: when a
    # newly-extracted entity's normalized name has no exact match in its
    # collection, resolve it against already-indexed entities of the SAME
    # type in the SAME collection using TWO independent embedding signals —
    # see entity_service._find_semantic_match.
    #
    # Originally this embedded `{type}: {name} — {context}` as ONE vector and
    # thresholded its cosine similarity. Live-measured against BGE-M3, that
    # does not work: topic similarity in the context dominates over name
    # identity. "Acme Corp announced an acquisition" vs "Acme Corp announced
    # a product launch" (the SAME company, genuinely should merge) scored
    # LOWER (0.71) than two DIFFERENT companies both discussing an
    # acquisition (0.79) — a single threshold cannot separate those. Splitting
    # into NAME similarity (the real identity signal, checked first) and a
    # CONTEXT-similarity floor (a secondary check, only to catch the rare
    # same-literal-name-different-real-entity case, e.g. two different real
    # people both named "John Smith") correctly separated every case in that
    # same measurement.
    #
    # Both thresholds are biased toward FALSE NEGATIVES over false positives:
    # a missed merge just leaves two entity rows instead of one, each still
    # individually correct and citable; a false merge corrupts provenance (a
    # fact from document B gets attributed to an entity whose canonical
    # identity is really document A's).
    entity_merge_name_similarity_threshold: float = 0.85
    entity_merge_context_similarity_floor: float = 0.65
    # How much of the entity's extracted `context` (the sentence/phrase it
    # appeared in) is embedded for the context signal.
    entity_merge_context_chars: int = 200

    # ─── Entity expansion (knowledge graph, phase 4) ─────────────────────────
    # Retrieval-time payoff of the entity graph: pull in OTHER chunks
    # (possibly from entirely different documents) that mention the SAME
    # corroborated entity as a top hit — the semantic counterpart to
    # graph_expansion_enabled's structural neighbours (captions,
    # cross-references). OFF by default: it only has data to work with once
    # ENTITY_EXTRACTION_ENABLED has actually run, and it touches the hottest
    # path in the codebase (every /api/chat call).
    entity_expansion_enabled: bool = False
    entity_expansion_max_nodes: int = 3
    # Score assigned to an expanded node, as a fraction of the score of the
    # hit it was pulled in by — lower than graph_expansion_score_damping
    # (0.5) because an entity-linked passage is a weaker relevance signal
    # than a structural attachment (a caption is CERTAIN to explain its
    # figure; a passage merely mentioning the same org might be unrelated).
    entity_expansion_score_damping: float = 0.4
    # Only entities mentioned at least this many times (across the whole
    # collection) are expanded through — a single passing mention has no
    # cross-document value to expand to, and expanding through it would just
    # add noise.
    entity_expansion_min_mention_count: int = 2

    # ─── LLM context budget ────────────────────────────────────────────────
    # The model's total context window (input + output). Generation subtracts
    # the estimated prompt from this and clamps max_tokens to what is left,
    # trimming context blocks if even that does not fit.
    #
    # Without this the request simply 400s: the endpoint reported
    #   "maximum context length is 16385 tokens ... you requested 1600 output
    #    tokens and your prompt contains at least 14786 input tokens"
    # which is what a long retrieved context plus a detailed-length answer
    # produces.
    #
    # This is now a FLOOR, not the answer: app/core/model_context.py resolves
    # the real window per model (a value the provider disclosed in an error, a
    # /v1/models probe, or a published-window registry) and prefers the smaller
    # of that and this number. The default moved 16385 -> 8192 because this
    # deployment's endpoint actually reports "This model's maximum context
    # length is 8192 tokens" — the old default was double the truth, so every
    # request was budgeted against a window it could not use.
    llm_context_tokens: int = 8192
    # Resolve the window from the model/provider instead of trusting the number
    # above. Turn OFF to pin it — an operator who has measured their deployment
    # outranks every heuristic.
    llm_context_auto_detect: bool = True
    # Fixed headroom for the chat template's own constant overhead.
    llm_context_safety_margin: int = 512
    # PROPORTIONAL headroom for tokenizer drift. We estimate with cl100k_base
    # while the server runs Gemma's tokenizer, and the gap grows with the
    # content. Measured against the endpoint's own usage.prompt_tokens:
    #     plain prose          1.004x
    #     book text            1.030x
    #     figure descriptions  1.038x
    #     table markdown       1.068x   <- worst; pipes and symbols
    # A fixed margin cannot cover this because the error scales with the prompt:
    # a 4% underestimate on a 15.5k-token prompt is 617 tokens, which is what
    # produced a 400 even after trimming. 1.12 clears the worst case measured.
    llm_token_estimate_headroom: float = 1.12
    # Never squeeze the answer below this; drop context blocks instead. An
    # answer truncated to a few tokens is worse than one grounded in less.
    llm_min_output_tokens: int = 256

    # ─── Multimodal generation ─────────────────────────────────────────────
    # Send the actual image bytes (not just the description) of retrieved image
    # nodes to the LLM, so it can read a chart it was asked about. Requires a
    # vision-capable LLM_MODEL.
    multimodal_generation_enabled: bool = True
    # Hard cap on images attached to one answer.
    #
    # 2, not 3, because the deployed endpoint enforces its own limit and rejects
    # the request outright:
    #   "At most 2 image(s) may be provided in one prompt. (parameter=image)"
    # Raise this only if the deployed server allows more; each image also costs
    # ~300 prompt tokens against the context window.
    # Figures beyond the cap still reach the model as their vision-written
    # descriptions — only the pixels are omitted.
    max_images_in_context: int = 2

    # Vector index — HNSW (Hierarchical Navigable Small World) ANN parameters.
    # These trade retrieval quality (recall) against speed/memory. Chroma's
    # stock defaults (search_ef=10, M=16) favour speed; we raise them for recall.
    #   - hnsw_space: distance metric ("ip" = cosine on L2-normalized vectors).
    #   - hnsw_construction_ef: candidate-list size while BUILDING the graph.
    #       Higher = a better-connected graph = higher recall. BUILD-time only:
    #       changing it needs a re-index of existing data.
    #   - hnsw_m: bi-directional links per node. Higher = higher recall + memory.
    #       BUILD-time only (needs re-index to change).
    #   - hnsw_search_ef: candidate-list size at QUERY time. Higher = explores
    #       more neighbours = higher recall, slightly slower. Applies immediately.
    hnsw_space: str = "ip"
    hnsw_construction_ef: int = 200
    hnsw_m: int = 32
    hnsw_search_ef: int = 100

    # Index partitioning — one physical Chroma index per (collection,
    # embedding version) instead of one shared index filtered by metadata.
    #
    # Chroma 0.5.5 answers a metadata-filtered query by scanning the matched
    # set rather than traversing HNSW. Measured on this deployment's own index
    # (6,504 vectors): unfiltered top-20 = 4.5 ms, the same query filtered by
    # collection_id + embedding_version = 966 ms, and the cost tracks matched-
    # set size (6,045 matched -> 503 ms, 444 -> 101 ms, 0 -> 65 ms). That is
    # linear growth with the corpus, which is precisely the scalability failure
    # this platform had to remove. Partitioning moves both filters into the
    # index name so the hot path issues no `where` at all.
    #
    # Existing deployments keep working with this off; turning it on makes new
    # writes partitioned and reads fall back to the legacy index until
    # scripts/migrate_vector_partitions.py has run (which is non-destructive).
    vector_index_partitioned: bool = False

    # Retrieval
    top_k: int = 5
    # Default fusion strategy: dense | sparse | hybrid_rrf | hybrid_weighted.
    # Per-request override available via ChatRequest.strategy.
    retrieval_strategy: str = RetrievalStrategy.HYBRID_RRF.value
    # Candidate pool fetched from EACH source before fusion (hybrid only).
    # Larger pools improve fusion recall at the cost of a bigger sort.
    retrieval_candidate_k: int = 20
    # Reciprocal Rank Fusion constant (higher => flatter rank weighting).
    # Also readable as RAG_RRF_K.
    rrf_k: int = Field(default=60, validation_alias=AliasChoices("RRF_K", "RAG_RRF_K"))
    # Weighted-fusion mixing weights (used only by hybrid_weighted).
    dense_weight: float = 0.5
    sparse_weight: float = 0.5

    # ── Per-stage candidate budgets ──────────────────────────────────────
    # Named after the pipeline stage each one feeds, and readable under the
    # RAG_-prefixed names as well so a deployment can be tuned with one
    # consistent vocabulary:
    #
    #   vector_top_k ──┐
    #                  ├─> RRF ─> hybrid_top_k ─> rerank ─> final_context_k
    #   bm25_top_k   ──┘
    #
    # 0 means "inherit retrieval_candidate_k / rerank_input_k / top_k", which is
    # what keeps a deployment that only ever set the older knobs behaving
    # exactly as before. Resolve them through the `resolved_*` properties
    # below rather than reading these directly.
    vector_top_k: int = Field(
        default=0, validation_alias=AliasChoices("VECTOR_TOP_K", "RAG_VECTOR_TOP_K")
    )
    bm25_top_k: int = Field(
        default=0, validation_alias=AliasChoices("BM25_TOP_K", "RAG_BM25_TOP_K")
    )
    hybrid_top_k: int = Field(
        default=0, validation_alias=AliasChoices("HYBRID_TOP_K", "RAG_HYBRID_TOP_K")
    )
    rerank_top_k: int = Field(
        default=0, validation_alias=AliasChoices("RERANK_TOP_K", "RAG_RERANK_TOP_K")
    )
    final_context_k: int = Field(
        default=0, validation_alias=AliasChoices("FINAL_CONTEXT_K", "RAG_FINAL_CONTEXT_K")
    )

    # ── Retrieval feature switches ───────────────────────────────────────
    enable_hybrid: bool = Field(
        default=True, validation_alias=AliasChoices("ENABLE_HYBRID", "RAG_ENABLE_HYBRID")
    )
    # Query classification is DETERMINISTIC (regex/keyword, no LLM call) and
    # decides which of the expensive optional stages a query actually needs.
    # It is the mechanism that keeps a simple fact lookup on the fast path
    # while a comparison still gets decomposition — see
    # app/services/retrieval/query_classifier.py.
    query_classification_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "QUERY_CLASSIFICATION_ENABLED", "RAG_ENABLE_QUERY_CLASSIFICATION"
        ),
    )
    # When classification is on, only these query classes pay for LLM query
    # rewriting / decomposition. A SIMPLE or FACT_LOOKUP query never does.
    query_rewrite_classes: str = "complex,multi_hop,comparison,ambiguous"

    # --- Query-aware retrieval (services/retrieval/{subqueries,planned_retrieval,
    # document_resolver,coverage,query_terms}.py). Each is switchable on its own
    # so it can be measured against its own absence. -------------------------------
    # Use the free deterministic plan (comparison subjects, cross-document, table,
    # calculation) even when RETRIEVAL_ROUTING_ENABLED (the LLM planner) is off.
    deterministic_planning_enabled: bool = True
    # Run one search per required piece of a decomposed question (comparison
    # subjects, clauses, operands) and keep every piece represented after reranking.
    subquery_retrieval_enabled: bool = True
    # Resolve documents the question names (filename / title / version / year /
    # policy code) and make sure they are searched.
    document_mention_enabled: bool = True
    # When retrieval surfaces one version of a document the question did not pick,
    # also search its other versions so conflicting evidence is not silently lost.
    sibling_versions_enabled: bool = True
    # Hard cap on retrieval calls one request may make (the base search included).
    max_retrieval_calls: int = 8
    # A chunk counts as covering a sub-query only at or above this rerank score.
    coverage_min_score: float = 0.1
    # Keyword (BM25) query: drop function words, and search identifier-shaped
    # words ("ERR_KQ_4031") and quoted spans as phrases, fused with extra weight.
    keyword_query_cleaning: bool = True
    exact_match_enabled: bool = True
    exact_match_weight: float = 2.0
    # A restricted caller's document allow-list is pushed into the vector search
    # when the permitted documents hold at most this many chunks (the filter costs
    # O(matched vectors)); above it the search over-fetches and filters instead.
    # 0 disables the pre-filter.
    dense_prefilter_max_chunks: int = 3000

    # Parent/neighbour expansion — pull the chunks either side of a hit so a
    # passage that was split mid-argument arrives whole. Bounded by BOTH a
    # node count and a token budget: unbounded expansion is just "send the
    # document", which is what retrieval exists to avoid.
    parent_expansion_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("PARENT_EXPANSION_ENABLED", "RAG_ENABLE_PARENT_EXPANSION"),
    )
    # How many neighbours either side of a hit may be pulled in.
    neighbor_window: int = 1
    # Only the strongest hits are expanded; expanding rank 20 adds noise.
    parent_expansion_from_top_n: int = 3
    parent_expansion_max_nodes: int = 4
    parent_expansion_token_budget: int = 1200
    # Neighbours are context, not matches — their score is damped so they can
    # never outrank the hit that pulled them in (same convention as
    # graph_expansion_score_damping).
    parent_expansion_score_damping: float = 0.4

    # Deduplication + diversity. Near-duplicate detection is token-set Jaccard
    # (deterministic, no embedding call); 1.0 disables it.
    dedup_enabled: bool = Field(
        default=True, validation_alias=AliasChoices("DEDUP_ENABLED", "RAG_ENABLE_DEDUP")
    )
    near_duplicate_threshold: float = 0.92
    # 0 = unlimited. A cap stops one verbose document monopolising the context
    # when several documents could answer.
    max_chunks_per_document: int = 0
    max_chunks_per_section: int = 0

    # Document-level routing: score documents by centroid similarity and search
    # only the most relevant ones. Off by default and inert on small corpora —
    # it only engages once a collection has at least routing_min_documents.
    document_routing_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("DOCUMENT_ROUTING_ENABLED", "RAG_ENABLE_DOCUMENT_ROUTING"),
    )
    routing_top_documents: int = 10
    routing_min_documents: int = 20
    # Dense hits are restricted to routed documents after the ANN search, so
    # over-fetch to keep the post-restriction pool at the requested depth.
    routing_overfetch: float = 3.0

    # ── Retrieval timeouts and caching ───────────────────────────────────
    # A retrieval source that hangs must degrade the answer, not the service.
    # 0 disables the timeout for that source.
    retrieval_timeout_ms: int = Field(
        default=5000, validation_alias=AliasChoices("RETRIEVAL_TIMEOUT_MS", "RAG_RETRIEVAL_TIMEOUT_MS")
    )
    # The query-embedding call and the vector-index search are timed SEPARATELY (they used to
    # share retrieval_timeout_ms). 0 = no timeout for embedding; the search falls back to
    # retrieval_timeout_ms when vector_search_timeout_ms is 0.
    embedding_timeout_ms: int = 10000
    # Pre-load the biggest vector partitions at startup (see ChromaVectorStore.warm).
    vector_warmup_enabled: bool = True
    # Document-scoped dense search: "auto" asks the index for more neighbours and restricts them to the
    # document set afterwards (falls back to the exact filtered query); "filter" always uses the metadata
    # filter. See ChromaVectorStore._overfetch_search for why the result is the same set.
    vector_doc_filter_mode: str = "auto"
    vector_overfetch_max: int = 400
    vector_overfetch_min_matched: int = 40
    # Pay the model-call path's first-use costs (TLS context, tokenizer, context-window probe) at startup.
    inference_warmup_enabled: bool = True
    vector_warmup_max_partitions: int = 8
    vector_search_timeout_ms: int = 8000
    # How long the stream waits for follow-up suggestions before sending without them.
    followups_max_wait_ms: int = 5000
    # "async" (default): the answer stream closes as soon as the answer is done; suggestions are produced
    # in the background and fetched from GET /api/chat/{trace_id}/followups when ready. "inline" keeps the
    # old behaviour (wait up to followups_max_wait_ms after `done`, inside the stream).
    followups_mode: str = "async"
    # Deadline for one background suggestion call (s) and how many may be in progress before new ones are
    # skipped rather than queued.
    followups_deadline_s: float = 30.0
    followups_queue_max: int = 8
    # Tokens held back for claim verification / repair when those run on the answer. 0 = none.
    llm_verification_reserve_tokens: int = 0
    rerank_timeout_ms: int = Field(
        default=15000, validation_alias=AliasChoices("RERANK_TIMEOUT_MS", "RAG_RERANK_TIMEOUT_MS")
    )
    cache_enabled: bool = Field(
        default=True, validation_alias=AliasChoices("CACHE_ENABLED", "RAG_CACHE_ENABLED")
    )
    retrieval_cache_size: int = 512
    retrieval_cache_ttl_seconds: float = 300.0
    rerank_cache_size: int = 512
    rerank_cache_ttl_seconds: float = 300.0

    # Spell correction — LLM fix of clear typos in the query before retrieval
    # (search only; the user's literal wording is still used for generation).
    # Deliberately narrower than query rewriting below: it never rephrases,
    # expands acronyms, or adds context, and is instructed to leave anything
    # that could plausibly be a proper noun/acronym/technical term untouched.
    # Much lower risk than rewriting, so it's ON by default.
    spell_correction_enabled: bool = True
    # Skip the spell-check LLM call when a cheap deterministic pre-check finds
    # no suspicious token. Measured live: the unconditional call cost 900-1380
    # ms on EVERY request, against a ~165 ms retrieval stage. The pre-check is
    # biased towards calling — it only skips when every token is confidently
    # well-formed — so a typo still reaches the corrector. Turn OFF to restore
    # the unconditional behaviour (e.g. a corpus of heavy OCR noise).
    spell_correction_gate_enabled: bool = True
    # Deadline for the spell-correction model call (ms). On timeout the original query is searched.
    # 0 = no deadline.
    spell_correction_timeout_ms: int = 2500
    # With the gate on, a word that occurs in the searched collection's own keyword index
    # (scoped to the caller's readable documents) is not treated as a possible typo.
    spell_correction_corpus_vocab_enabled: bool = True

    # Query rewriting — LLM expansion/clarification of the query before
    # retrieval. OFF by default: the rewriter has no document context, so it
    # guesses domain acronyms wrong (e.g. "MMR" -> "Measles, Mumps, Rubella
    # vaccine" instead of "Maximal Marginal Relevance"), sending retrieval off
    # a cliff. Only enable for prose-heavy corpora without domain jargon.
    query_rewriting_enabled: bool = False

    # Reranking — a relevance re-scoring pass applied after retrieval.
    # When enabled, retrieval fetches `rerank_input_k` candidates, the reranker
    # re-orders them, and the final top_k is taken from the reranked list.
    # On by default for higher-precision context (less gap-filling).
    reranking_enabled: bool = True
    # The reranker is a SINGLE listwise LLM call scoring every candidate at
    # once (not a local cross-encoder) — its latency scales with how many
    # candidates (and how much candidate text) go into that one prompt, not
    # with query complexity. Measured live against a real production
    # collection: rerank_ms was consistently ~7.1-7.4s across three varied
    # queries (long/short, relevant/irrelevant) at the old default of 20 —
    # that stability is the signature of a cost bound to candidate COUNT,
    # not content. A real quality comparison (scripts/run_retrieval_eval.py
    # varying rerank_input_k, 12 real questions against an ingested
    # document, ground truth = which document each question's answer comes
    # from) showed IDENTICAL recall/hit_rate/MRR/nDCG at rerank_input_k =
    # 20, 12, and 8 — no measured quality loss down to 8. Set to 12 rather
    # than the most aggressive measured value (8) as a safety margin: the
    # test corpus was a single small document, and a larger/denser
    # collection may need a wider candidate pool than this one did.
    rerank_input_k: int = 12
    # Drop reranked candidates scoring below this (0-1) instead of always
    # padding the context out to top_k. A low-relevance filler chunk lowers
    # context_precision and can distract the generator even when it doesn't
    # cause an outright hallucination — this matters most for small/sparse
    # collections where there simply aren't top_k truly relevant chunks.
    # Always keeps at least the single best-scoring chunk, so a pessimistic
    # or miscalibrated rerank pass can never zero out the context entirely.
    # Set to 0.0 to restore the old "always return exactly top_k" behavior.
    rerank_min_score: float = 0.15
    # Which scorer the reranker uses. "llm" (default) = the listwise LLM call
    # above. "cross_encoder" = a local cross-encoder (transformers + torch, CPU
    # unless CUDA is present), loaded once per process and scored in batches;
    # scores are sigmoid(logit) in 0-1 so rerank_min_score and the
    # low-relevance guardrail keep working, but their calibration differs, so
    # switch only with an end-to-end eval (scripts/run_quality_eval.py).
    rerank_backend: str = "llm"
    # RERANK_BACKEND=onnx: the same cross-encoder run by ONNX Runtime, int8-quantised by default.
    # rerank_cross_encoder_model then names the HF checkpoint (e.g. cross-encoder/ms-marco-MiniLM-L-6-v2).
    rerank_onnx_quantize: bool = True
    rerank_onnx_cache_dir: str = ""
    # Concurrent local scoring calls (CPU-bound): more just oversubscribes the cores.
    rerank_local_concurrency: int = 2
    # Deadline for a LOCAL scorer (cross_encoder / onnx). Far tighter than rerank_timeout_ms, which
    # is sized for a remote LLM call: a local pool that takes seconds is something to know about.
    rerank_local_timeout_ms: int = 3000
    rerank_cross_encoder_model: str = "BAAI/bge-reranker-v2-m3"
    # Tokens per (query, passage) pair; longer passages are truncated.
    rerank_cross_encoder_max_length: int = 512
    rerank_cross_encoder_batch_size: int = 16
    # torch intra-op threads for the cross-encoder; 0 = torch's default.
    rerank_cross_encoder_threads: int = 0

    # Low-relevance guardrail: when the best reranked chunk scores below this
    # (0-1, the reranker's relevance score) the pipeline refuses to generate and
    # returns an explicit "couldn't find sufficient information" answer instead
    # of letting the model improvise. Only applied when the reranker produced
    # real scores — raw retrieval scores are on incomparable scales. 0.0 disables
    # the score check (an empty retrieval still abstains).
    low_relevance_guardrail_enabled: bool = True
    min_retrieval_relevance: float = 0.25
    # Before the context is built, drop identical / contained chunks, cover pages and stub images (never when
    # the question is about them, never below `keep_at_least` candidates). services/retrieval/candidate_filter.py
    candidate_prefilter_enabled: bool = True
    candidate_prefilter_keep_at_least: int = 3

    # Suggested follow-up questions returned with each answer (one small LLM call).
    followup_suggestions_enabled: bool = True
    followup_suggestions_count: int = 3

    # Whole-document summarization: max characters of source text per LLM call
    # before the map-reduce splits it into multiple section summaries.
    #
    # Measured on a 966-node book (945k chars) against the deployed endpoint:
    #
    #     budget   batches   s/call   serial
    #      8,000       130    10.9s    23.7 min
    #     24,000        41    16.1s    11.0 min
    #
    # Tripling the batch cuts the call count 3x while each call gets only ~1.5x
    # slower, because output is capped at summarize_map_max_tokens and OUTPUT
    # dominates LLM latency, not input. Fewer partial summaries also collapse
    # the reduce tree from 6 sequential levels to 2 — and reduce levels are
    # strictly serial, so that is the deeper win.
    # Lower it if a model with a smaller context window is configured.
    summarize_batch_chars: int = 24000
    # Durable summary-call cache (resume + idempotent reruns) and the dead-letter
    # file for sections that failed. Both under the data directory by default.
    summary_cache_path: str = "./data/summary_cache.db"
    summary_failures_path: str = "./data/summary_failures.jsonl"
    # Section summaries are independent, so they run concurrently, and this
    # dominates whole-document summarization time: a real batch measured ~13s,
    # and a 428-page book produces ~129 of them (~28 min serial).
    # Measured against the deployed vLLM endpoint: 8 concurrent text calls
    # complete in about the wall time of 1 (~7.8x effective), so concurrency is
    # nearly free here — 8 roughly halves the wall time versus 4.
    # Lower to 1-2 only if the endpoint drops connections under load.
    summarize_max_concurrency: int = 8
    # Whole-document summaries that may run at once; the rest wait in the
    # asyncio job runner (app/services/job_runner.py) until a slot frees up.
    max_concurrent_summaries: int = 3
    # Max output tokens per map call (one section -> bullet-point summary) and
    # per reduce call (combining section summaries into the final one). Too
    # low silently truncates mid-sentence rather than erroring — observed in
    # practice on a single-batch (short) document whose bullet summary was
    # cut off mid-word at the old hardcoded 500-token cap.
    # Tokens held back from every LLM call's window (see core/token_budget.py):
    # window = system + input + max_output + this margin. Absorbs tokenizer drift
    # (cl100k_base vs the model's own) and per-message framing.
    llm_safety_margin_tokens: int = 800

    # --- Deployment hardening (core/hardening.py) -----------------------------
    # "production" turns insecure settings (no/short JWT secret, RBAC off, auth
    # off) into a STARTUP ERROR instead of a log line. Anything else only warns.
    app_env: str = "development"
    jwt_min_secret_length: int = 32
    # Per-file cap on an upload (read in bounded chunks, rejected with 413) and
    # the number of files in one bulk upload.
    max_upload_mb: int = 256
    max_bulk_files: int = 50
    # Whole-request ceiling for /api/upload/bulk (all files together). The per-file
    # cap above does not bound 50 files x 256 MB; this does.
    max_bulk_total_mb: int = 1024
    # Ceiling for every other request body (JSON). Chat queries, grants and saved
    # conversations are far below this; it only stops an unbounded body.
    max_json_body_mb: int = 8
    # Ingestion resource ceilings (services/ingestion/limits.py). A byte cap alone
    # does not bound the cost of a file: these bound what it expands into. 0 = off.
    max_text_file_mb: int = 32          # .txt/.md/.csv are read whole
    max_zip_uncompressed_mb: int = 512  # .docx/.xlsx declared inflated size
    max_zip_members: int = 20000
    max_image_pixels: int = 100_000_000  # per image, and per rasterized PDF page
    max_pdf_pages: int = 3000
    max_document_chars: int = 10_000_000  # parsed text; each char is embedding work

    # --- Audit trail (app/audit) ------------------------------------------------
    audit_enabled: bool = True
    # 0 = keep forever. Audit data is evidence, so there is no destructive default;
    # set this to your compliance window (e.g. 365) to purge older events.
    audit_retention_days: int = 0

    # --- Privacy (core/privacy.py) ------------------------------------------------
    # Keep a hash + length of every question/answer/prompt in stored traces instead
    # of the text, and/or stop sending content to Langfuse. Both off = today's
    # behaviour (full content, which is what makes a bad answer debuggable).
    trace_redact: bool = False

    # --- Retention (services/retention.py) ---------------------------------------
    # Days to keep each store; 0 = keep forever (the safe default: an upgrade must
    # never start deleting data on its own). Telemetry, uploads and audit have their
    # own settings above.
    trace_retention_days: int = 0
    summary_cache_retention_days: int = 0
    embedding_cache_retention_days: int = 0
    retention_interval_hours: float = 24.0
    langfuse_capture_content: bool = True
    # Comma-separated IPs/CIDRs of reverse proxies whose X-Forwarded-For may be
    # trusted for client-IP resolution (rate limiting). Empty = trust nobody.
    trusted_proxies: str = ""

    # Pre-inference check of the complete serialized prompt on EVERY chat call
    # (core/token_budget.preflight): "off" | "warn" (log + stats, send anyway) |
    # "enforce" (raise instead of sending an over-budget prompt).
    llm_budget_guard: str = "warn"
    # Drift margin for that check only (tokenizer mismatch), tokens.
    llm_guard_margin_tokens: int = 256

    # Answer "summarize the book / <part>" questions from stored summaries
    # (services/routing/summary_router.py) instead of running retrieval.
    summary_routing_enabled: bool = True

    # Evidence manifest (services/evidence/manifest.py): before generation, work out
    # which parts of the question the retrieved evidence supports, which it does not,
    # and where it disagrees with itself. Deterministic, no LLM call. Nothing
    # supported -> an explicit insufficient-evidence response instead of an answer;
    # otherwise a short coverage note is added to the generator's instructions.
    evidence_manifest_enabled: bool = True
    # Relevance (reranker score, 0-1) at which a required fact counts as supported /
    # as having at least partial evidence. Below the second it is unsupported.
    manifest_supported_min: float = 0.5
    manifest_partial_min: float = 0.2
    # Citation validation beyond "does the id exist": drop or re-point a citation
    # whose passage has nothing in common with its sentence (claims/citations.py).
    citation_support_check_enabled: bool = True
    # Validate citation markers on the non-grounded path too ([n] must name one of
    # the returned sources); on by default because it is deterministic and free.
    citation_validation_enabled: bool = True
    # When some claims cannot be verified, remove the sentences that make them
    # (and say so) instead of shipping them with a footnote.
    validation_remove_unsupported: bool = True

    # Final-response validation (services/claims/validation.py). Only acts when
    # claim verification produced a verdict, i.e. on the grounded path.
    validation_enabled: bool = True
    # Below this share of supported claims the draft is withheld (abstain).
    validation_min_support_rate: float = 0.7
    # Any claim that CONTRADICTS the evidence withholds the draft, regardless of rate.
    validation_abstain_on_contradiction: bool = True

    # --- Ingestion cleanup & structure (services/ingestion/structure.py) -------
    # Strip page numbers and repeated header/footer lines, rejoin soft-hyphenated
    # words, and (when the document has numbered sections) cut text into
    # section-bounded units carrying parva / section_no / page-range metadata.
    ingest_clean_enabled: bool = True
    # A page-edge line repeated on at least this many distinct pages is treated
    # as a running header/footer. Needs at least this many pages to apply at all.
    ingest_running_line_min_pages: int = 4
    structure_detection_enabled: bool = True
    # A document counts as structured only with at least this many section headings.
    structure_min_sections: int = 3
    # Units / trailing chunks under this many tokens are folded into a neighbour.
    chunk_min_tokens: int = 120

    # --- Redis (optional; empty URL = disabled, everything still works) ------
    # Shared, ephemeral state only: LLM cache (with TTL), the rate limiter, stop
    # flags and live job progress. Never the source of truth for finished work.
    # e.g. redis://127.0.0.1:6380/0 (the docker-compose.yml default port).
    redis_url: str = ""
    redis_key_prefix: str = "rag:"
    # Cache entries are always written with a TTL so they stay evictable.
    redis_cache_ttl_seconds: int = 7 * 24 * 3600
    # Stop flags / progress keys have NO TTL while a job runs; this applies after.
    redis_finished_job_ttl_seconds: int = 3600

    # --- Redis cache tier (app/core/cache_service.py) ------------------------
    # Active only when REDIS_URL is set; with it empty the pre-existing in-process caches apply unchanged.
    # Cache traffic uses its OWN small connection pool with tight timeouts, so a slow Redis costs a request at
    # most one socket timeout and then trips a short cooldown (the request runs uncached, never fails).
    cache_redis_enabled: bool = True
    cache_redis_connect_timeout_ms: int = 250
    cache_redis_socket_timeout_ms: int = 500
    cache_redis_max_connections: int = 32
    cache_redis_cooldown_s: float = 5.0
    # A value larger than this is not stored (bounded Redis memory + bounded deserialisation cost).
    cache_max_value_bytes: int = 262_144
    # +/- fraction applied to every TTL so entries written together do not all expire together.
    cache_ttl_jitter: float = 0.1
    # Collapse concurrent identical misses onto one computation: in-process always, across workers via a
    # short Redis lease (followers poll for the leader's result for a bounded time, then compute themselves).
    cache_singleflight_enabled: bool = True
    cache_cross_worker_singleflight: bool = True
    cache_singleflight_lease_ms: int = 15000
    # Per category. Embeddings are a pure function of (model, text); retrieval/rerank are protected by
    # versioned keys, so their TTLs only bound memory, not correctness.
    cache_embedding_enabled: bool = True
    cache_embedding_ttl_s: int = 86_400
    # The per-stage (dense / BM25 / exact) rankings are OPT-IN: they only pay off when the same query is retrieved again
    # under a different final key (e.g. another top_k) with identical stage parameters. Over the 63-question benchmark
    # (identical repeats, filters, tenants, concurrency) they produced zero hits while adding ~6 Redis round trips to every
    # cold request, so they are off until a workload shows otherwise.
    cache_retrieval_stages_enabled: bool = False
    cache_retrieval_final_enabled: bool = True
    cache_retrieval_ttl_s: int = 900
    cache_rerank_enabled: bool = True
    cache_rerank_ttl_s: int = 1800
    # Answer cache: OFF by default. See app/services/answer_cache.py for what must hold before enabling it.
    answer_cache_enabled: bool = False
    answer_cache_ttl_s: int = 1800

    # --- LLM rate limiting (token bucket; 0 = unlimited) ---------------------
    # Requests/min and tokens/min (prompt + max output), shared across every
    # worker when Redis is on, per-process otherwise.
    llm_rate_limit_rpm: int = 0
    llm_rate_limit_tpm: int = 0
    llm_rate_limit_max_wait_seconds: float = 120.0

    # --- Cost estimate shown on job progress (USD per 1k tokens; 0 = free/self-hosted)
    llm_cost_per_1k_input_usd: float = 0.0
    llm_cost_per_1k_output_usd: float = 0.0
    # Hard length limits (words) written into the prompt at each level of the
    # hierarchy: batch summary, per-part summary, whole-book summary.
    summarize_map_words: int = 120
    summarize_part_words: int = 250
    summarize_book_words: int = 500
    summarize_map_max_tokens: int = 900
    summarize_reduce_max_tokens: int = 1200

    @field_validator("retrieval_strategy")
    @classmethod
    def _validate_strategy(cls, v: str) -> str:
        try:
            return RetrievalStrategy(v).value
        except ValueError as exc:
            valid = ", ".join(s.value for s in RetrievalStrategy)
            raise ValueError(
                f"RETRIEVAL_STRATEGY={v!r} is invalid. Must be one of: {valid}"
            ) from exc

    # Workflow orchestration for /api/chat: "linear" (the original single-shot
    # chat.py flow, unchanged) or "langgraph" (a self-correcting graph that can
    # re-plan and retry retrieval+generation when the MCP gate blocks a
    # response, before falling back). Both backends produce an identical
    # ChatResponse. Default is "linear" so this ships inert; flip per
    # environment only after validating against a real collection. Falls back
    # to "linear" automatically, with a warning, if langgraph is selected but
    # not installed (see requirements/workflow.txt).
    workflow_backend: str = "linear"

    @field_validator("workflow_backend")
    @classmethod
    def _validate_workflow_backend(cls, v: str) -> str:
        if v not in ("linear", "langgraph"):
            raise ValueError("WORKFLOW_BACKEND must be 'linear' or 'langgraph'.")
        return v

    # Max additional attempts the langgraph workflow takes after an MCP block
    # before giving up and returning the fallback (the SAME fallback the linear
    # path uses). 0 disables retrying entirely (blocks fall back immediately,
    # identical to today's linear behavior). Keep small: each retry re-runs
    # retrieval + generation + evaluation (2-4 extra LLM/embedding calls), so
    # worst-case latency on a blocked query scales roughly linearly with this
    # value. Ignored when workflow_backend="linear".
    max_retry_loops: int = 1

    # Evaluation backend for the live pipeline: "inhouse" (lightweight LLM-judge,
    # no extra deps) or "ragas" (the RAGAS framework — needs requirements/eval.txt).
    # Both return the same EvaluationMetrics, so the gate/traces/dashboard are
    # unchanged. RAGAS falls back to in-house if it isn't installed or errors.
    evaluation_backend: str = "inhouse"
    # Each LLM judge call's own deadline (s). 0 = none. A judge that hits it counts as FAILED (never as a
    # pass): evaluation_status="failed" and the gate's fail-closed rule apply as for any unusable reply.
    evaluation_judge_deadline_s: float = 120.0
    # Reuse a judge's result for an identical (judge, prompt, model, inputs). See _JudgeCache.
    evaluation_cache_enabled: bool = True

    @field_validator("rerank_backend")
    @classmethod
    def _validate_rerank_backend(cls, v: str) -> str:
        if v not in ("llm", "cross_encoder", "onnx"):
            raise ValueError("RERANK_BACKEND must be 'llm', 'cross_encoder' or 'onnx'.")
        return v

    @field_validator("evaluation_backend")
    @classmethod
    def _validate_eval_backend(cls, v: str) -> str:
        if v not in ("inhouse", "ragas"):
            raise ValueError("EVALUATION_BACKEND must be 'inhouse' or 'ragas'.")
        return v

    # MCP default thresholds — overridable at runtime via /api/mcp/thresholds.
    #
    # Gate on FAITHFULNESS (groundedness / hallucination), NOT context_precision.
    # Context precision measures how much retrieval noise came back — a low value
    # (e.g. 2 of 5 chunks relevant = 0.4) does NOT mean the answer is bad if it is
    # faithfully grounded in the relevant chunks. Blocking on it throws away good
    # answers, so precision gating is disabled (0.0). Faithfulness is the real
    # hallucination guard; a neutral/failed eval defaults to ~0.5, so 0.5 fails
    # open (allows) while genuinely low faithfulness (< 0.5) blocks.
    mcp_context_precision_min: float = 0.0
    mcp_faithfulness_min: float = 0.5
    # The quality-gate thresholds are stored durably and versioned (services/mcp/gate_config.py); the two
    # values above are only the DEFAULTS used until someone saves a configuration. Environment-only floor:
    # an API change can never set faithfulness_min below it (0 would admit wholly unfaithful answers).
    mcp_faithfulness_floor: float = 0.10
    mcp_config_store_enabled: bool = True
    # How long a worker may keep using a loaded configuration. With Redis a write is seen on the very next
    # decision (revision counter); without Redis this is the staleness bound.
    mcp_config_cache_ttl_s: float = 2.0
    # When True, a blocked response is replaced by an LLM-generated, nicely
    # formatted low-confidence message (built from the question only). When
    # False, the fixed FALLBACK_MESSAGE string is used.
    llm_fallback_message_enabled: bool = False

    # Storage
    upload_dir: str = "./data/uploads"
    # Extracted figures/images, one subdirectory per document so deleting a
    # document reclaims its assets in a single rmtree.
    assets_dir: str = "./data/assets"
    chroma_db_dir: str = "./data/chroma_db"
    metadata_db_path: str = "./data/metadata.db"
    trace_log_path: str = "./data/traces.jsonl"

    # Observability — optional Langfuse export, running alongside the local
    # JSONL/SQLite trace store above (which the /api/traces dashboard reads
    # from; Langfuse does not replace it). OFF by default so this ships
    # inert. If enabled but the langfuse package isn't installed or the keys
    # aren't set, ObservabilityService falls back to local-only, with a
    # warning, the same way EVALUATION_BACKEND=ragas falls back.
    langfuse_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    # Needed only to build deep links from the analytics dashboard into a
    # Langfuse trace (Langfuse trace URLs are project-scoped). Without it the
    # dashboard still shows trace_id, just without a clickable link.
    langfuse_project_id: str = ""

    # Resilience / performance
    # Reuse HTTPS connections to the LLM / embedding endpoints (app/core/llm_providers.py).
    # Measured: a new connection per call cost 511 ms p50 / 917 ms p95 vs 54 / 91 ms reused.
    # false = one client per call (the old behaviour), for a proxy that mishandles keep-alive.
    llm_http_pooling_enabled: bool = True
    llm_max_retries: int = 3          # retries for transient LLM/embedding errors
    llm_retry_backoff: float = 0.5    # base seconds for exponential backoff
    query_embedding_cache_size: int = 512  # LRU cache of query embeddings

    # ── Model-call admission control (app/core/llm_governor.py) ───────────────
    # Deadlines, per-purpose concurrency, bounded queues, a circuit breaker, and a reserve of slots
    # that background work (judges, follow-ups) can never take from interactive answers.
    llm_governor_enabled: bool = True
    # Concurrent requests this application will have in flight at the model endpoint.
    llm_provider_max_concurrency: int = 8
    # Slots held back from background work, so a burst of judges cannot occupy the whole endpoint.
    llm_interactive_reserve: int = 3
    # Per-purpose caps, e.g. {"judge": 1, "followups": 1}. Unlisted purposes use the built-in defaults.
    llm_purpose_limits: dict = Field(default_factory=dict)
    # Callers waiting for a slot, per purpose, before new ones are rejected at once (not queued).
    llm_purpose_queue_max: int = 8
    # Consecutive infrastructure failures that open the breaker, and how long it stays open.
    # One tenant may hold at most this share of a purpose's slots WHILE another tenant wants some
    # (work-conserving: a lone tenant may use everything). 1.0 disables the cap.
    llm_tenant_max_share: float = 0.6
    # "auto": enforce the limits ACROSS WORKERS through Redis when REDIS_URL is set (and fall back to the
    # per-process limits, counted, when Redis is down); "off": per-process only.
    llm_global_limits: str = "auto"
    # How long a call waits for a shared slot held by other workers when it has no deadline of its own.
    llm_global_wait_s: float = 30.0
    # A cross-worker slot is a lease this long, renewed every third of it while its call is running. A worker
    # that dies stops renewing, so its slots are free again after about this many seconds.
    llm_lease_ttl_s: float = 30.0
    llm_max_lease_s: float = 150.0
    llm_breaker_threshold: int = 5
    llm_breaker_cooldown_s: float = 20.0
    # Ask the server for its own token counts and stop reason on streamed calls (stream_options).
    llm_stream_usage_enabled: bool = True

    # Rate limiting (simple in-process limiter; use a gateway in real prod)
    # Per-USER ceilings on the endpoints that cost LLM calls (core/rate_limit.py).
    # Counted in Redis when REDIS_URL is set (shared by every worker), else in this
    # process. Generous: they stop one account from spending the model budget, they are
    # not meant to be felt in normal use. 0 disables a quota. Not applied on an open
    # (no-accounts) deployment, which has no users to apportion between.
    quota_chat_per_minute: int = 30
    quota_summarize_per_hour: int = 20
    quota_upload_per_hour: int = 300
    # Documents waiting for an ingestion worker. Past this the upload is refused with
    # 429 instead of queueing without bound (each queued file is already on disk).
    max_queued_ingestions: int = 200
    # /healthz-style probes are reachable without a credential; their dependency check
    # is remembered this long so hammering them cannot drive the database. 0 = no cache.
    health_probe_cache_seconds: float = 5.0
    rate_limit_enabled: bool = False
    rate_limit_per_minute: int = 120

    # ─── Guardrails (app/guardrails) ─────────────────────────────────────────
    # Operator-level defaults. The master switch and the locked controls (secret redaction,
    # authorization re-checks) can only be changed HERE, in the environment: neither a tenant
    # administrator nor a user can turn them off through the API. Tenants may only tighten
    # the keys listed in app/guardrails/policy.py.
    guardrails_enabled: bool = True
    guardrail_policy_revision: str = "1"           # bump when you change defaults deliberately
    guardrail_max_query_tokens: int = 2000
    # Direct prompt injection in the user's own message. "flag" never refuses on its own: a
    # person may legitimately ask what prompt injection is. Security does not depend on this
    # check; it only records the attempt and lets a stricter tenant refuse high-confidence ones.
    guardrail_injection_action: str = "flag"          # flag | reject
    guardrail_injection_flag_score: float = 0.45
    guardrail_injection_reject_score: float = 0.85
    # Instructions found inside retrieved documents (indirect injection). A chunk that scores
    # above the threshold AND addresses the assistant is left out of the prompt.
    guardrail_chunk_injection_action: str = "quarantine"   # flag | quarantine
    guardrail_chunk_quarantine_score: float = 0.8
    guardrail_semantic_classifier_enabled: bool = False
    guardrail_semantic_timeout_seconds: float = 3.0
    guardrail_classifier_failure: str = "flag"        # flag | reject
    guardrail_max_context_chunks: int = 40
    guardrail_stale_after_days: int = 0               # 0 = do not judge staleness
    guardrail_redact_pii: bool = True
    guardrail_block_external_images: bool = True
    guardrail_max_answer_chars: int = 60000
    # Streaming: "provisional" sends tokens as produced (screened as they go) and corrects the
    # text with a `replace` frame when the final check finds a problem; "buffered" holds the
    # whole answer until it has passed every output check.
    guardrail_stream_policy: str = "provisional"      # provisional | buffered
    guardrail_timeout_seconds: float = 2.0            # budget for one deterministic guard

    # ─── Duplicate detection / storage optimization ─────────────────────────
    # Re-uploading a file that is already indexed re-runs the full parse ->
    # vision -> embed pipeline for byte-identical content — the dominant
    # ingestion cost (vision alone measured ~8 minutes on a figure-heavy
    # document) for zero new information. When enabled, an upload whose
    # SHA-256 content hash matches a document already known is short-circuited:
    # a match in the SAME collection returns that document immediately with no
    # new row and no re-ingestion; a match in ANY collection (ingested under
    # the current settings) is CLONED — its nodes/vectors/assets/graph are
    # copied onto fresh ids instead of reprocessed from scratch.
    duplicate_detection_enabled: bool = True
    # Delete raw uploaded source files (NOT the index, NOT extracted assets)
    # older than this many days, on startup. 0 = keep forever (default; ships
    # inert, matching the RATE_LIMIT_ENABLED/LANGFUSE_ENABLED convention). The
    # index stays fully searchable after a purge — only re-parsing that exact
    # document from scratch (e.g. after a chunking setting changes) would
    # require re-uploading it.
    upload_retention_days: int = 0

    # ─── Deployment identity (stamped on every telemetry record) ────────────
    environment: str = "development"
    app_version: str = "1.0.0"

    # ─── Relational application database (auth + telemetry) ─────────────────
    # SQLAlchemy URL. Defaults to a local SQLite file so the app runs with zero
    # setup; point it at Postgres in production by changing this one value:
    #   postgresql+psycopg://user:pass@host:5432/ragplatform
    #
    # This is a SEPARATE database from METADATA_DB_PATH. That store (collections,
    # documents, nodes, RAG traces) stays on stdlib sqlite3 behind a single
    # global write lock; routing high-frequency telemetry writes through that
    # lock would make analytics contend with ingestion and retrieval.
    #
    # The `users` table lives here too, alongside telemetry: every user metric
    # (DAU/WAU/MAU, per-user drill-down) is a join between users and telemetry,
    # and a cross-database join cannot be done in SQL.
    telemetry_db_url: str = "sqlite:///./data/telemetry.db"

    # Master switch. false => middleware is not installed and no telemetry is
    # written; the application behaves exactly as it did before this layer.
    telemetry_enabled: bool = True
    # Records are handed to a bounded in-memory queue and written by a
    # background worker, so the request path never waits on the database.
    # When the queue is full, records are DROPPED and counted — telemetry must
    # degrade, never block a user request.
    telemetry_queue_size: int = 10_000
    telemetry_batch_size: int = 200
    telemetry_flush_interval: float = 1.0   # seconds
    # Idle gap after which a session is considered ended.
    session_idle_timeout_minutes: int = 30
    # Delete telemetry rows older than this on startup (0 = keep forever).
    telemetry_retention_days: int = 0

    # ─── Authentication ─────────────────────────────────────────────────────
    # JWT bearer auth. Endpoints stay open to anonymous callers (this platform
    # had no auth at all before), but an authenticated caller is attributed in
    # telemetry, which is what makes per-user analytics possible.
    auth_enabled: bool = True
    # REQUIRED when auth_enabled. A blank secret disables token issuing rather
    # than silently signing with a guessable key; with AUTH_ENABLED=true and no
    # secret every protected endpoint answers 503 (deny by default). The only
    # open mode is an explicit AUTH_ENABLED=false outside production.
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    # Access token lifetime. Short on purpose: the refresh token (below) keeps the
    # user signed in, and a leaked access token is useful for minutes, not a day.
    jwt_expire_minutes: int = 15
    # Refresh token lifetime (sliding, rotated on every use) and the absolute cap
    # on one login's total lifetime no matter how often it is refreshed.
    refresh_token_expire_days: int = 7
    session_max_days: int = 30
    # A refresh token presented a second time within this window is treated as a
    # benign race (two tabs refreshing together); after it, as theft, and the
    # whole session is revoked.
    refresh_reuse_grace_seconds: int = 10
    # Session cookies (HttpOnly access + refresh, readable CSRF token).
    # AUTH_COOKIE_SECURE unset => Secure in production, off otherwise so plain
    # http://localhost development works.
    auth_cookie_secure: Optional[bool] = None
    auth_cookie_samesite: str = "lax"          # lax | strict | none
    auth_cookie_domain: str = ""
    # Brute-force protection (persisted, so it survives restarts and is shared by
    # every worker). Failures are counted per (email, ip), per email and per ip
    # inside the window; the first limit reached locks that scope out.
    login_max_failures: int = 5
    login_max_failures_per_email: int = 20
    login_max_failures_per_ip: int = 50
    login_lockout_window_seconds: int = 900
    register_max_per_ip_per_hour: int = 10
    # Open self-registration drops every newcomer into the default tenant. Turn it
    # off and create accounts as an administrator (POST /api/auth/admin/users or
    # scripts/provision_admin.py) for anything but a demo.
    registration_enabled: bool = True
    password_min_length: int = 8
    # bcrypt work factor. 12 ≈ 0.3s per hash — deliberately slow, on login only.
    bcrypt_rounds: int = 12
    # DEPRECATED AND IGNORED. Promoting whoever registers a given email to
    # super_admin let anyone who got there first own the platform. Provision the
    # first administrator with scripts/provision_admin.py instead.
    auth_admin_emails: str = ""

    # ─── Multi-tenancy / RBAC ───────────────────────────────────────────────
    # Two separate switches, because they are two different properties:
    #
    #   TENANT ISOLATION is always enforced for any caller who HAS a tenant —
    #   it is containment, not permission, and a containment guarantee with an
    #   off switch is not a guarantee. See app/auth/authorization.py.
    #
    #   RBAC_ENABLED gates the permission checks (roles, knowledge-base
    #   visibility, per-document grants). It ships OFF so an existing
    #   single-tenant deployment sees no behaviour change on upgrade; main.py
    #   warns loudly at startup when it is off, the same ship-inert-but-say-so
    #   convention ANALYTICS_ADMIN_TOKEN already uses.
    rbac_enabled: bool = False
    # Tenant assigned to callers and content that predate multi-tenancy. A real
    # tenant, isolated like any other — not a wildcard.
    default_tenant_id: str = "default"
    # Role given to a newly registered user (admin | manager | user | viewer).
    # AUTH_ADMIN_EMAILS still overrides this to admin.
    default_user_role: str = "user"

    # ─── Analytics access ───────────────────────────────────────────────────
    # Machine/dashboard access to aggregate analytics without a user login.
    # When blank, aggregate endpoints are OPEN and log a warning at startup —
    # the same ship-inert convention as RATE_LIMIT_ENABLED / LANGFUSE_ENABLED.
    analytics_admin_token: str = ""
    # Largest window an analytics query may span, so one request cannot scan
    # the whole table.
    analytics_max_range_days: int = 400
    # Where the admin dashboard reads evaluation reports (scripts/run_quality_eval.py
    # output) from. Blank = backend/benchmarks/quality/results.
    benchmark_report_dir: str = ""

    @field_validator("jwt_algorithm")
    @classmethod
    def _validate_jwt_algorithm(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in {"HS256", "HS384", "HS512"}:
            raise ValueError("JWT_ALGORITHM must be HS256, HS384 or HS512.")
        return v

    @field_validator("auth_cookie_samesite")
    @classmethod
    def _validate_samesite(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in {"lax", "strict", "none"}:
            raise ValueError("AUTH_COOKIE_SAMESITE must be lax, strict or none.")
        return v

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, v: str) -> str:
        # Credentials are allowed cross-origin, so a wildcard here would let any
        # website make authenticated requests as the signed-in user.
        if any(o.strip() == "*" for o in v.split(",")):
            raise ValueError("CORS_ORIGINS must list explicit origins; '*' is not allowed with credentials.")
        return v

    @field_validator("telemetry_db_url")
    @classmethod
    def _validate_telemetry_db_url(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("TELEMETRY_DB_URL must not be empty.")
        return v

    # Server
    cors_origins: str = "http://localhost:5173,http://localhost:5174,http://localhost:3000"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def vision_model_name(self) -> str:
        """The model used for image description — VISION_MODEL when set,
        otherwise the main chat model (which is vision-capable in the default
        deployment)."""
        return self.vision_model or self.llm_model

    @property
    def graph_expansion_rel_type_list(self) -> list[str]:
        return [r.strip() for r in self.graph_expansion_rel_types.split(",") if r.strip()]

    @property
    def entity_extract_type_list(self) -> list[str]:
        return [t.strip() for t in self.entity_extract_types.split(",") if t.strip()]

    @property
    def admin_email_set(self) -> set[str]:
        """Emails granted admin, normalized for case-insensitive comparison."""
        return {e.strip().lower() for e in self.auth_admin_emails.split(",") if e.strip()}

    @property
    def is_production(self) -> bool:
        """True when either environment switch says production (APP_ENV is the
        hardening switch, ENVIRONMENT the telemetry label; honour both so setting
        only one cannot leave the other side thinking this is a dev box)."""
        return "production" in {str(self.app_env).strip().lower(), str(self.environment).strip().lower()}

    @property
    def rbac_effective(self) -> bool:
        """Whether permission checks actually run.

        RBAC_ENABLED=false only ever meant "open single-user deployment". Once
        real authentication is on, permissions are always enforced: a flag that
        silently turned authorization off for signed-in users is how a
        misconfigured deployment ends up with every user acting as admin.
        """
        return bool(self.rbac_enabled or self.auth_usable)

    @property
    def cookie_secure(self) -> bool:
        if self.auth_cookie_secure is not None:
            return bool(self.auth_cookie_secure) or self.is_production
        return self.is_production

    @property
    def llm_tls_verify(self):
        """`verify=` argument for LLM/embedding httpx clients: a CA bundle path
        when LLM_CA_BUNDLE is set (internal CAs), else the boolean switch."""
        return self.llm_ca_bundle or bool(self.llm_verify_ssl)

    @property
    def embedding_tls_verify(self):
        if self.embedding_verify_ssl is None:
            return self.llm_tls_verify
        return self.llm_ca_bundle or bool(self.embedding_verify_ssl)

    @property
    def auth_usable(self) -> bool:
        """True only when auth is enabled AND a signing secret is configured.
        Without a secret we refuse to issue tokens rather than sign with a
        predictable key."""
        return bool(self.auth_enabled and self.jwt_secret)

    # ─── Resolved per-stage budgets ─────────────────────────────────────────
    # Each stage's candidate count, resolved from the RAG_*_TOP_K knob when set
    # and from the pre-existing setting otherwise. Every call site reads these
    # rather than the raw fields, so "which knob wins" is decided once.

    @property
    def resolved_vector_top_k(self) -> int:
        return self.vector_top_k or self.retrieval_candidate_k

    @property
    def resolved_bm25_top_k(self) -> int:
        return self.bm25_top_k or self.retrieval_candidate_k

    @property
    def resolved_hybrid_top_k(self) -> int:
        """Size of the fused candidate pool handed to the reranker."""
        return self.hybrid_top_k or max(self.rerank_input_k, self.retrieval_candidate_k)

    @property
    def resolved_rerank_top_k(self) -> int:
        """How many candidates the reranker actually scores."""
        return self.rerank_top_k or self.rerank_input_k

    @property
    def resolved_final_context_k(self) -> int:
        """How many evidence items reach the model."""
        return self.final_context_k or self.top_k

    @property
    def query_rewrite_class_list(self) -> list[str]:
        return [c.strip().lower() for c in self.query_rewrite_classes.split(",") if c.strip()]

    @property
    def retrieval_version(self) -> str:
        """Identifier for everything that changes WHICH chunks a query returns.

        Stamped on retrieval cache keys and on request telemetry, so a cached
        result can never survive a retrieval change and an answer that shifted
        after a deploy can be attributed to the setting that moved. Retrieval
        settings only — generation and evaluation knobs deliberately excluded,
        since they do not change the retrieved set.
        """
        parts = "|".join(str(p) for p in (
            self.retrieval_strategy, self.resolved_vector_top_k, self.resolved_bm25_top_k,
            self.resolved_hybrid_top_k, self.rrf_k, self.dense_weight, self.sparse_weight,
            self.enable_hybrid, self.hnsw_search_ef, self.vector_index_partitioned,
            self.parent_expansion_enabled, self.neighbor_window,
            self.parent_expansion_max_nodes, self.parent_expansion_from_top_n,
            self.dedup_enabled, self.near_duplicate_threshold,
            self.max_chunks_per_document, self.max_chunks_per_section,
            self.document_routing_enabled, self.routing_top_documents,
            self.graph_expansion_enabled, self.entity_expansion_enabled,
            self.modality_boost, self.embedding_version,
            # Keyword-query construction and fusion change the chunk set.
            self.keyword_query_cleaning, self.exact_match_enabled, self.exact_match_weight,
            self.dense_prefilter_max_chunks,
        ))
        return hashlib.sha256(parts.encode("utf-8")).hexdigest()[:16]

    @property
    def reranker_version(self) -> str:
        """Identifier for everything that changes the ORDER of the reranked
        list. Used for the rerank cache key and telemetry."""
        parts = "|".join(str(p) for p in (
            self.reranking_enabled, self.resolved_rerank_top_k, self.rerank_min_score,
            *((self.llm_model, "listwise-llm-v2-batched") if self.rerank_backend == "llm"
              else (self.rerank_cross_encoder_model, self.rerank_cross_encoder_max_length,
                    "cross-encoder-v1" if self.rerank_backend == "cross_encoder"
                    else f"onnx-v1-{'int8' if self.rerank_onnx_quantize else 'fp32'}")),
        ))
        return hashlib.sha256(parts.encode("utf-8")).hexdigest()[:16]

    @property
    def embedding_version(self) -> str:
        """Identifier stamped on every stored vector so query and document
        embeddings are guaranteed to come from the same model. Includes the
        dimension to also catch dimension changes within a renamed model."""
        return f"{self.embedding_model}@{self.embedding_dim}"

    # ─── Grounded synthesis / claim verification ─────────────────────────────
    # The generation prompt (core/prompts.py) moved from strictly-extractive
    # ("copy/rephrase only, never compute, never infer") to a grounded-
    # synthesis policy: paraphrase, combine evidence, compare, and compute
    # deterministically from explicitly-retrieved values, while still citing
    # every claim and never introducing outside facts. That prompt change
    # alone is necessary but not sufficient — these flags add the programmatic
    # safety net (extract the draft's claims, verify each against the actual
    # evidence set, repair or flag what fails) that makes the looser prompt
    # safe. All OFF by default, same "ships inert, adds LLM-call cost"
    # convention as entity_extraction_enabled/table_summarization_enabled:
    # with everything below off, generation behaves like today except for the
    # prompt text itself (still fully grounded/cited, just allowed to
    # synthesize). Recommended to enable claim_verification_enabled +
    # citation_alignment_enabled once validated against a real collection —
    # answer_repair_enabled adds the most extra latency/LLM-calls for the
    # marginal gain of auto-fixing rather than just flagging a bad claim.
    # Classifies the query BEFORE retrieval (unlike answer_planning_enabled,
    # which runs after and can only shape generation) so a comparison
    # question retrieves BOTH sides, a multi-hop question gets a bounded
    # second retrieval pass, etc. — see services/planning/retrieval_planner
    # .py and services/retrieval/planned_retrieval.py. Off by default: it
    # costs an extra LLM call before retrieval even starts, on every query.
    retrieval_routing_enabled: bool = False
    answer_planning_enabled: bool = False
    claim_verification_enabled: bool = False
    citation_alignment_enabled: bool = False
    answer_repair_enabled: bool = False
    # Ignored unless answer_repair_enabled. Each attempt re-runs claim
    # extraction + verification (2 extra LLM calls), so cost scales linearly.
    max_repair_attempts: int = 1
    # Claims are verified in parallel batches of this size (0 = one call for all).
    # Verification latency is dominated by OUTPUT length, which grows with the
    # claim count: measured p50 16 s / p95 72 s per request on this deployment's
    # grounded profile before batching. Answers with at most this many claims are
    # unaffected.
    claim_verify_batch_size: int = 6
    claim_verify_max_parallel: int = 4
    # Caps the claim extractor's output so one runaway answer can't explode
    # verification cost; extra claims beyond this are dropped, not silently
    # merged, and the drop is logged.
    max_claims: int = 20
    # A DERIVED/ENTAILED claim whose verifier confidence falls below this is
    # treated as UNSUPPORTED regardless of the raw support_type the judge
    # returned — mirrors mcp_faithfulness_min's role as the real gate, not
    # just a label.
    claim_verification_threshold: float = 0.5
    # Collapse near-duplicate evidence items (e.g. two chunks paraphrasing the
    # same figure) before generation. OFF by default: dedup is already done at
    # assembly by chunk_id, this is the more aggressive LLM-based compression
    # pass and is rarely needed at evidence_max_items' current size.
    evidence_compression_enabled: bool = False
    # Which compressor runs when the flag above is on.
    #   "extractive" (default) — built-in, zero new dependencies, deterministic,
    #       and VERBATIM: every sentence it keeps is a real span of the source,
    #       so citation verification still has something to verify against.
    #   "headroom"             — Headroom (`headroom-ai`), the context
    #       optimization layer. Requires
    #       `pip install -r requirements/compression.txt`, which pulls ~21
    #       packages and wants pydantic >= 2.13 while this project pins 2.9.2 —
    #       so it is a deliberate, isolated decision, not a default.
    #       MEASURED on headroom-ai 0.39.1: it routes by content TYPE and has no
    #       compressor for prose (ratio 0.000, transforms=['router:noop']). It
    #       saves 31% on JSON retrieval payloads and 98% on logs. Worth enabling
    #       only for a corpus of structured content. Falls back to "extractive"
    #       when the package is absent.
    compression_provider: str = "extractive"
    # Items at or below this many tokens are left alone — there is nothing to
    # reclaim, and a short passage is more likely to be entirely load-bearing.
    compression_min_item_tokens: int = 120
    # Tokens each eligible item is compressed toward when no explicit budget is
    # supplied by the caller.
    compression_target_tokens: int = 180
    # "on_demand" (default) compresses ONLY when the prompt would otherwise not
    # fit, so a request with room to spare pays no quality cost at all and
    # compression acts purely as a cheaper alternative to dropping evidence.
    # "always" compresses every eligible item on every request, which is the
    # right setting when the goal is input-token cost rather than fitting.
    compression_mode: str = "on_demand"

    @field_validator("compression_mode")
    @classmethod
    def _validate_compression_mode(cls, v: str) -> str:
        if v not in ("on_demand", "always"):
            raise ValueError(
                f"COMPRESSION_MODE must be 'on_demand' or 'always', got {v!r}"
            )
        return v

    @field_validator("compression_provider")
    @classmethod
    def _validate_compression_provider(cls, v: str) -> str:
        allowed = {"extractive", "headroom"}
        if v not in allowed:
            raise ValueError(
                f"COMPRESSION_PROVIDER must be one of {sorted(allowed)}, got {v!r}"
            )
        return v
    # Hard cap on evidence items passed into generation/claim verification,
    # applied after reranking/assembly. Matches the "5-8 high-value evidence
    # units" guidance — deliberately smaller than rerank_input_k (20).
    evidence_max_items: int = 8
    # Lower than generation_temperature: verification/repair are judgment and
    # correction tasks, not creative writing, and should be as deterministic
    # as the evaluation judge calls already are (see EVALUATION_SYSTEM_PROMPT
    # usage, always temperature=0.0).
    verification_temperature: float = 0.0
    # Folded into the claim verifier's existing LLM call (no extra call), so
    # this can safely default ON: flags when two evidence items assert
    # different values for what looks like the same fact instead of the
    # verifier/generator silently preferring one.
    contradiction_detection_enabled: bool = True

    # Prompt versions, stamped into every generation/verification telemetry
    # event and trace so an A/B or regression in answer quality can be traced
    # to a specific prompt revision rather than guessed at. Bump manually when
    # editing the corresponding prompt block in core/prompts.py.
    generation_prompt_version: str = "v2"
    retrieval_planner_prompt_version: str = "v1"
    answer_planner_prompt_version: str = "v1"
    claim_verifier_prompt_version: str = "v1"
    repair_prompt_version: str = "v1"

    # ─── Evaluation fail-closed ───────────────────────────────────────────────
    # Historically, an evaluation judge-call failure (unparseable JSON, LLM
    # error) silently defaulted to a neutral 0.5 score — indistinguishable
    # from a genuine mid-confidence judgment, and 0.5 fails OPEN against
    # mcp_faithfulness_min's default 0.5 threshold (see that setting's
    # comment). EvaluationService now sets EvaluationMetrics.evaluation_status
    # to "failed" (rather than fabricating 0.5) when any judge call could not
    # be parsed. This flag controls what MCPService.decide() does with that:
    # True (default) = treat evaluation_status=="failed" as an explicit block
    # (reason="evaluation_failed"), never silently allowing an unjudged
    # answer through. False restores the old fail-open behavior for anyone
    # who depended on it. This is a bug fix, not a cost-adding feature, so —
    # unlike the flags above — it defaults ON.
    evaluation_fail_closed: bool = True

    @property
    def ingestion_pipeline_version(self) -> str:
        """Identifier stamped on every ingested document, capturing every
        setting that affects WHAT gets stored (chunking, multimodal
        extraction, vision, table handling, embedding model) — deliberately
        NOT retrieval-time settings (reranking, graph expansion, modality
        boost), which don't change what was indexed.

        Used to gate document cloning: reusing an already-ingested document's
        nodes/vectors for a new byte-identical upload is only correct when the
        two were (or would be) processed identically. If any of these changed
        since the source was ingested — a new embedding model, multimodal
        toggled, chunk size retuned — a fresh upload of the same file must be
        fully reprocessed rather than silently inheriting stale output.

        Includes entity_extraction_enabled/entity_extract_batch_chars/
        entity_extract_max_tokens/entity_extract_types — the same "affects
        WHAT gets stored" test — since IngestionService.clone_from now
        reuses a source's already-extracted entities
        (entity_service.clone_entities_for_document) rather than
        re-extracting; a source whose entities came from different settings
        must not look like a valid clone source. Deliberately EXCLUDES
        entity_extract_concurrency (parallelism only, same reason
        vision_concurrency/ingest_embed_concurrency are excluded above) and
        entity_merge_name_similarity_threshold/entity_merge_context_similarity_
        floor/entity_merge_context_chars (these govern how raw entity data
        gets DEDUPED, which is applied fresh with CURRENT settings at both
        extraction time and clone-resolution time — there is no "stale merge
        decision" a source could carry).
        """
        parts = "|".join(str(v) for v in (
            self.embedding_version,
            self.chunk_size, self.chunk_overlap, self.chunk_strategy,
            self.multimodal_enabled, self.extract_tables, self.extract_images,
            self.pdf_render_dpi, self.image_min_width_px, self.image_min_height_px,
            self.image_max_edge_px,
            self.vision_enabled, self.vision_model_name, self.vision_max_tokens,
            self.table_summarization_enabled, self.table_max_markdown_chars,
            self.table_split_enabled, self.table_split_max_chars, self.table_split_min_rows,
            self.page_ocr_fallback_enabled, self.page_ocr_min_area_ratio,
            self.page_ocr_max_tokens,
            self.entity_extraction_enabled, self.entity_extract_batch_chars,
            self.entity_extract_max_tokens, self.entity_extract_types,
        ))
        return hashlib.sha256(parts.encode("utf-8")).hexdigest()[:16]


@lru_cache
def get_settings() -> Settings:
    return Settings()
