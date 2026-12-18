"""
Shared Pydantic models. These define the contracts between API layer and
services, and are what the Vue dashboard's TypeScript types should mirror.
"""
from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

#: Request-size ceilings for the endpoints that spend LLM tokens. Generous for any
#: real question, small enough that one request cannot ask for an unbounded
#: amount of paid work or write an unbounded trace row.
MAX_QUERY_CHARS = 8000
MAX_ID_CHARS = 128
MAX_TOP_K = 100


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# Collections & Documents
# ---------------------------------------------------------------------------

class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    # private | tenant | restricted. The tenant is NOT a request field — it is
    # taken from the authenticated creator, because letting a client name the
    # tenant its content lands in would make tenant isolation self-service.
    # Private by default: a new knowledge base is visible to its creator (and to
    # administrators) until the creator chooses to share it.
    visibility: Literal["tenant", "private", "restricted"] = "private"


class CollectionVisibilityUpdate(BaseModel):
    visibility: Literal["tenant", "private", "restricted"]


class Collection(BaseModel):
    """A knowledge base. `collection_id` is the platform's retrieval isolation
    boundary — it selects a physical vector index (see
    app.db.vector_store.partition_name), so anything that decides which
    collections a caller may name is the real access-control decision."""

    id: str
    name: str
    description: str = ""
    created_at: float = Field(default_factory=time.time)
    document_count: int = 0
    # ── Tenancy ──────────────────────────────────────────────────────────
    # Defaulted rather than required so every existing caller, stored row and
    # test that predates multi-tenancy keeps constructing a valid Collection.
    # DEFAULT_TENANT_ID is a real tenant, not a bypass: content stamped with it
    # is isolated from other tenants like any other.
    tenant_id: str = "default"
    workspace_id: str = "default"
    owner_user_id: str = ""
    # tenant     — every member of the owning tenant may read it (the default)
    # private    — only the owner and tenant admins/managers
    # restricted — only principals holding an explicit grant
    visibility: str = "tenant"


class DocumentStatus(str, Enum):
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class Document(BaseModel):
    id: str
    collection_id: str
    filename: str
    status: DocumentStatus
    page_count: int = 0
    chunk_count: int = 0
    created_at: float = Field(default_factory=time.time)
    error: Optional[str] = None
    # Per-modality inventory, so the dashboard can show at a glance that a
    # document's tables and figures actually made it into the index.
    text_count: int = 0
    table_count: int = 0
    image_count: int = 0
    # Distinct entities extracted from this document (ENTITY_EXTRACTION_ENABLED
    # only; 0 for documents ingested before the feature existed or with it off).
    entity_count: int = 0
    # SHA-256 of the raw uploaded bytes. Powers duplicate detection: an
    # identical re-upload (even under a different filename) is recognized
    # before any parsing/embedding runs.
    content_hash: str = ""
    # app.core.config Settings.ingestion_pipeline_version at ingestion time.
    # Two documents only have byte-identical indexed output if BOTH their
    # content_hash and pipeline_version match — this is what guards a
    # fast-clone from ever copying output produced under different
    # chunking/vision/embedding settings.
    pipeline_version: str = ""
    # Set when this document's index was copied from another document with
    # identical content instead of freshly parsed/embedded/vision-described.
    # None for a normally-ingested document.
    cloned_from: Optional[str] = None
    # Denormalized from the owning collection so an authorization filter never
    # has to join back to `collections` on the retrieval path.
    tenant_id: str = "default"


# ---------------------------------------------------------------------------
# Nodes / Chunks (vector DB payload)
# ---------------------------------------------------------------------------

class NodeType(str, Enum):
    """The modality a node carries.

    Every node is indexed through the SAME text vector space (BGE-M3), because
    a table is indexed by its linearized markdown and an image by the
    description a vision model wrote for it. `node_type` is what makes that
    lossless at query time: it drives modality filtering, modality-aware
    reranking, and whether the raw asset is sent to the multimodal LLM.
    """
    TEXT = "text"
    TABLE = "table"
    IMAGE = "image"


class Chunk(BaseModel):
    """One indexed node of a document.

    Named `Chunk` for backward compatibility (it is still the vector-DB payload
    and the unit of retrieval), but it now represents a *structure-aware* node:
    a passage of text, a table, or a figure. Every multimodal field is optional
    with a text-flavored default, so pre-multimodal callers and stored rows keep
    working untouched.

    `text` is always the EMBEDDED/searchable representation:
      - TEXT  -> the passage itself
      - TABLE -> caption + section path + linearized markdown (+ optional summary)
      - IMAGE -> caption + the vision model's description and any text it read
                 out of the image
    """
    chunk_id: str
    document_id: str
    collection_id: str
    page_number: int
    text: str

    node_type: NodeType = NodeType.TEXT
    # Reading-order position within the document — the backbone of the
    # next/prev relationship edges used for context expansion.
    node_index: int = 0
    # Heading trail this node sits under, e.g. "3. Results > 3.1 Throughput".
    section_path: str = ""
    # Structure metadata, filled when the document has detectable structure
    # (see services/ingestion/structure.py). `page_number` is the page the node
    # STARTS on; `page_end` is where it ends (0 = same page / unknown).
    parva: str = ""
    section_no: str = ""
    page_end: int = 0
    # Figure/table caption discovered next to the node in the source layout.
    caption: str = ""
    # IMAGE nodes: path on disk to the extracted asset (served via /api/assets).
    asset_path: Optional[str] = None
    # TABLE nodes: the linearized markdown, kept separately from `text` so the
    # UI can render a real table without re-parsing the embedded blob.
    table_markdown: Optional[str] = None
    # Source layout box [x0, top, x1, bottom] in PDF points, when known.
    bbox: Optional[list[float]] = None

    @property
    def display_text(self) -> str:
        """The representation meant for a READER or an LLM.

        `text` is tuned for search: a table's version is padded with dimensions,
        repeated column names and surrounding context so it retrieves well, and
        may be truncated. That boilerplate is noise to a model trying to answer
        from the table, so anything building context or a summary should use
        this instead — one definition, so generation and summarization can't
        drift apart.
        """
        if self.node_type == NodeType.TABLE and self.table_markdown:
            return self.table_markdown
        return self.text


class RetrievedChunk(Chunk):
    score: float
    # How this node entered the result set: "dense", "sparse", "fused", or
    # "graph" for a node pulled in by relationship expansion rather than by
    # matching the query itself. Surfaced in traces so a low-scoring neighbour
    # is never mistaken for a direct hit.
    retrieved_via: str = "search"
    # For retrieved_via == "graph": the chunk_id of the hit that pulled this
    # node in, and the edge it came in on. Lets the reranker drop attached
    # context whose parent didn't survive.
    graph_parent_id: Optional[str] = None
    graph_rel_type: Optional[str] = None
    # The document's human-facing name (its filename). Filled at the end of
    # retrieval so the generator and the citation panel can say WHICH document a
    # passage came from -- `document_id` alone is an opaque key, and two versions
    # of one policy are indistinguishable by it.
    document_name: str = ""
    # Indexes into the retrieval's sub-query list that this chunk answers (empty
    # for ordinary single-query retrieval). Lets a coverage pass guarantee that
    # every required piece of a complex question keeps at least one chunk through
    # reranking and trimming.
    subqueries: list[int] = []
    # The reranker's 0-1 relevance for this chunk. None unless a rerank pass really scored it:
    # `score` alone is on a different scale per stage (RRF ~0.02, BM25, cosine), so it cannot be
    # shown to a reader as a relevance figure; this can.
    relevance: Optional[float] = None
    # Digest of the security scope (tenant + the caller's document scope) this chunk was retrieved under, stamped at
    # the end of retrieval. Lets the rerank cache key on WHO the candidate list was authorized for without changing the
    # reranker's interface. Never serialised: it is bookkeeping, not part of the chunk.
    cache_scope: str = Field(default="", exclude=True)


# ---------------------------------------------------------------------------
# Entity graph (phase 1: extraction + read-only listing)
# ---------------------------------------------------------------------------

class EntityType(str, Enum):
    PERSON = "person"
    ORG = "org"
    LOCATION = "location"
    DATE = "date"
    PRODUCT = "product"
    EVENT = "event"
    METRIC = "metric"
    OTHER = "other"


class Entity(BaseModel):
    """A named entity resolved across a collection's documents. One row per
    distinct (collection, type, normalized name) — repeat mentions of the same
    entity, even worded differently within a document, collapse onto this one
    record rather than creating duplicates (see MetadataStore.get_or_create_entity).
    mention_count/document_count are computed at read time from entity_mentions,
    not stored counters — see MetadataStore.list_entities."""
    entity_id: str
    collection_id: str
    canonical_name: str
    entity_type: EntityType
    mention_count: int = 0
    document_count: int = 0
    first_seen_at: float
    last_seen_at: float


class EntityRef(BaseModel):
    """Lightweight pointer to an Entity, embedded in a SourceAttribution —
    which entities a specific cited chunk mentions, without the full
    Entity's counts/timestamps a citation has no use for."""
    entity_id: str
    name: str
    entity_type: EntityType


class EntityMentionDetail(BaseModel):
    """One occurrence of an entity, with enough provenance (which document,
    which page, the exact wording used) to jump to it."""
    mention_id: str
    document_id: str
    filename: str
    page_number: int
    node_id: str
    surface_form: str
    context_snippet: str = ""


class EntityNeighbor(BaseModel):
    """A one-hop related entity, via entity_relations — the semantic-graph
    counterpart to how graph_expansion.py surfaces structurally-related nodes."""
    entity: Entity
    predicate: str
    weight: float
    occurrence_count: int


class EntityProfile(BaseModel):
    """Full detail view for one entity: every mention (with provenance) and
    its directly related entities. Backs GET /api/entities/{entity_id}."""
    entity: Entity
    mentions: list[EntityMentionDetail] = []
    related: list[EntityNeighbor] = []


# ---------------------------------------------------------------------------
# Chat / RAG pipeline
# ---------------------------------------------------------------------------

class ExecutionMode(str, Enum):
    SYNC = "sync"
    ASYNC = "async"


class RetrievalStrategy(str, Enum):
    """How the retriever combines dense (vector) and sparse (BM25) search.

    - DENSE: vector search only (semantic similarity).
    - SPARSE: BM25 / FTS5 keyword search only (lexical match).
    - HYBRID_RRF: run both, fuse by Reciprocal Rank Fusion (rank-based,
      scale-free — the robust default).
    - HYBRID_WEIGHTED: run both, min-max normalize each source's scores and
      combine with configurable dense/sparse weights (magnitude-aware).
    """
    DENSE = "dense"
    SPARSE = "sparse"
    HYBRID_RRF = "hybrid_rrf"
    HYBRID_WEIGHTED = "hybrid_weighted"


class AnswerStyle(str, Enum):
    """How long and how structured the generated answer should be.

    Length is a *presentation* choice, not a grounding one: every style is held
    to the same citation and no-invention rules, and none of them changes what
    was retrieved. Only the shape of the reply differs.

    AUTO is the default and preserves the original behaviour exactly, so the
    styles are additive — existing clients that never send the field see no
    change at all.
    """
    AUTO = "auto"
    ONE_LINE = "one_line"
    BRIEF = "brief"
    DETAILED = "detailed"


# Output budget per style. These are ceilings, not targets — the prompt asks for
# the shape and this stops a verbose model from overrunning it. Sized from the
# instructions: one sentence, a short paragraph, or a full structured answer.
ANSWER_STYLE_MAX_TOKENS: dict[str, int] = {
    AnswerStyle.ONE_LINE.value: 160,
    AnswerStyle.BRIEF.value: 400,
    AnswerStyle.DETAILED.value: 1600,
}


class ChatRequest(BaseModel):
    # Bounded: the query is embedded, sent to an LLM several times (rewrite,
    # rerank, generate, 4-5 judge calls) and stored in the trace, so an unbounded
    # string is an unbounded bill and an unbounded row. `top_k` likewise sizes
    # the retrieval pool and the prompt.
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    collection_id: str = Field(min_length=1, max_length=MAX_ID_CHARS)
    document_id: Optional[str] = Field(default=None, max_length=MAX_ID_CHARS)
    # Default is ASYNC, not SYNC: evaluation (4-5 LLM judge calls) is the
    # single most expensive stage on the critical path, and blocking every
    # caller on it by default trades latency for a safety-gate guarantee
    # most callers don't need pre-emptively — the answer is still evaluated
    # and gated, just after the response has already gone out, with the
    # verdict recorded in telemetry/traces (and, for the interactive UI,
    # surfaced afterward by ChatView.vue's pollAsyncMessages()). The
    # interactive frontend already explicitly sends mode="async" for its
    # primary /chat/stream path regardless of this default (see
    # chatStore.js) and is unaffected by this change; a caller that wants
    # the old pre-emptive-gate behavior can still pass mode="sync"
    # explicitly (e.g. scripts/run_grounded_benchmark.py does, deliberately).
    mode: ExecutionMode = ExecutionMode.ASYNC
    top_k: Optional[int] = Field(default=None, ge=1, le=MAX_TOP_K)
    # Per-request override of the configured default retrieval strategy.
    strategy: Optional[RetrievalStrategy] = None
    # Per-request override of the configured spell-correction default.
    spell_correct: Optional[bool] = None
    # Per-request override of the configured query-rewriting default.
    rewrite: Optional[bool] = None
    # Per-request override of the configured reranking default.
    rerank: Optional[bool] = None
    # Restrict retrieval to these modalities. None = let query understanding
    # decide (the default); an explicit list is an escape hatch for the UI
    # ("search tables only").
    modalities: Optional[list[NodeType]] = None
    # Per-request override of graph relationship expansion.
    expand_graph: Optional[bool] = None
    # Per-request override of entity-graph expansion (pull in other chunks
    # that mention the same corroborated entity as a top hit).
    expand_entities: Optional[bool] = None
    # Answer shape: auto (unchanged) | one_line | brief | detailed.
    answer_style: AnswerStyle = AnswerStyle.AUTO
    # enables answer_correctness if provided
    ground_truth: Optional[str] = Field(default=None, max_length=MAX_QUERY_CHARS)


class SummarizeRequest(BaseModel):
    collection_id: str = Field(min_length=1, max_length=MAX_ID_CHARS)
    # Omit document_id to summarize the whole collection.
    document_id: Optional[str] = Field(default=None, max_length=MAX_ID_CHARS)
    # SYNC holds the connection until the summary is finished. That is fine for
    # a small document and untenable for a large one: a 966-node book takes
    # 10-20 minutes of LLM calls, which browsers and proxies abandon long before
    # (observed as net::ERR_EMPTY_RESPONSE).
    #
    # ASYNC returns immediately with a trace_id; the client polls
    # GET /api/progress/{trace_id} for live stage progress and
    # GET /api/traces/{trace_id} for the finished summary. This mirrors how the
    # langgraph async chat path already works, so it is the platform's existing
    # convention rather than a new one.
    mode: ExecutionMode = ExecutionMode.SYNC


class SourceAttribution(BaseModel):
    document_id: str
    page_number: int
    # Citation metadata (empty/0 when the document has no detected structure).
    page_end: int = 0
    parva: str = ""
    section_no: str = ""
    chunk_id: str
    snippet: str
    # Multimodal attribution: lets the dashboard render a figure thumbnail or a
    # real table instead of a text snippet, and shows the reader *what kind* of
    # evidence the answer stands on.
    node_type: NodeType = NodeType.TEXT
    caption: str = ""
    section_path: str = ""
    # IMAGE nodes only: relative URL the frontend can load the asset from.
    asset_url: Optional[str] = None
    # TABLE nodes only: markdown the frontend can render as a table.
    table_markdown: Optional[str] = None
    # True when this node was added by relationship expansion rather than
    # matching the query directly.
    from_graph: bool = False
    # Entities (phase 1/2 of the knowledge graph) mentioned in THIS specific
    # chunk. Only direct mentions — no one-hop expansion here, that would
    # bloat every chat response's payload even for callers who never asked
    # for entity exploration; see GET /api/entities/{entity_id} for that.
    # Always [] when ENTITY_EXTRACTION_ENABLED is off.
    entities: list[EntityRef] = []
    # The evidence_id (E1, E2, ...) this source was assigned during evidence
    # assembly. None unless claim_verification_enabled (or another consumer
    # of EvidenceAssembler) is on for this request — existing callers that
    # never enable it see this field stay None, same as `entities` before
    # ENTITY_EXTRACTION_ENABLED existed.
    evidence_id: Optional[str] = None
    # The document's filename, so a citation can say which document and version
    # it points at. Additive: empty for sources built before this field existed.
    document_name: str = ""
    # Reranker relevance (0-1) when the passage was actually scored; None otherwise.
    relevance: Optional[float] = None


class EvaluationMetrics(BaseModel):
    context_precision: float
    context_recall: float
    faithfulness: float
    answer_relevance: float
    hit_rate: float = 0.0
    mrr: float = 0.0
    ndcg: float = 0.0
    answer_correctness: Optional[float] = None
    # "ok" (every judge call parsed) or "failed" (at least one judge call's
    # LLM response was unparseable/errored). Distinguishing this from a
    # genuine mediocre score is the fix for the old silent "default to 0.5"
    # behavior — see Settings.evaluation_fail_closed and MCPService.decide().
    # Existing callers that never inspect this field see identical metrics.
    evaluation_status: str = "ok"
    # Short machine-readable reason when evaluation_status=="failed", e.g.
    # "faithfulness_judge_unparseable". None when evaluation_status=="ok".
    evaluation_error: Optional[str] = None
    # Per-judge-call wall time in ms (ranking/context_recall/faithfulness/
    # answer_relevance/answer_correctness), for diagnosing which judge is
    # actually slow now that they run concurrently — evaluation_ms alone
    # only shows the max, not which call it was. Empty for callers that
    # never populate it (e.g. the RAGAS backend). Retrieval-latency
    # optimization pass: found live that faithfulness routinely takes far
    # longer than the other three judges (7.69s vs ~1-2s each in one
    # controlled measurement), previously invisible inside the aggregate.
    judge_latency_ms: dict[str, float] = {}
    # Where each figure came from: "llm_judge" (a fresh call), "cache" (an identical judgement made
    # earlier: same prompt, model and inputs) or "claim_verification" (computed by the claim pipeline
    # for this answer; no second LLM pass). Empty for callers that never populate it.
    judge_sources: dict[str, str] = {}
    # How to read the numbers above. hit_rate / mrr / ndcg / context_precision / context_recall are an
    # LLM judge's opinion of whether each retrieved passage is relevant to THIS question -- there is no
    # gold label at serving time -- so they can read 1.0 while the answer is still partly unsupported
    # (faithfulness 0.83 beside "perfect retrieval" on the observed request). Gold-labelled retrieval
    # and answer-correctness numbers come only from the benchmark harness (scripts/run_collection_benchmark.py).
    metric_basis: dict[str, str] = {
        "hit_rate": "llm_judged_relevance", "mrr": "llm_judged_relevance", "ndcg": "llm_judged_relevance",
        "context_precision": "llm_judged_relevance", "context_recall": "llm_judged",
        "faithfulness": "llm_judged_claim_support", "answer_relevance": "llm_judged",
    }


# ---------------------------------------------------------------------------
# Grounded synthesis / claim verification
# ---------------------------------------------------------------------------

class EvidenceItem(BaseModel):
    """Canonical, stable-ID evidence unit. Built by EvidenceAssembler from a
    reranked RetrievedChunk — retrieval and reranking keep working on
    RetrievedChunk unchanged; EvidenceItem is what everything DOWNSTREAM of
    reranking (answer planning, generation, claim extraction/verification,
    citation alignment) reasons over, so a claim's cited evidence_id, the
    generation prompt's block label, and the final citation all refer to the
    exact same item. `evidence_id` (E1, E2, ...) is assigned once per request
    at assembly time and stays stable through the rest of the pipeline.
    """
    evidence_id: str
    chunk_id: str
    document_id: str
    page_number: int
    # Source location, so a citation can be validated against where the passage
    # really sits: the document's name and the last page it spans.
    document_name: str = ""
    page_end: int = 0
    # Which sub-queries of a decomposed question this item answers (indexes into
    # the retrieval's sub-query list); [] for an ordinary question.
    subqueries: list[int] = []
    node_type: NodeType = NodeType.TEXT
    section_path: str = ""
    caption: str = ""
    # The reader/LLM-facing representation (RetrievedChunk.display_text).
    content: str
    source_type: str = "text"  # mirrors node_type.value; kept as a plain str per evidence-model convention
    retrieval_score: Optional[float] = None
    rerank_score: Optional[float] = None
    retrieval_method: str = "search"  # mirrors RetrievedChunk.retrieved_via ("dense"/"sparse"/"graph"/"entity")
    # Set when this item was pulled in by graph/entity expansion rather than
    # matching the query directly (mirrors RetrievedChunk.graph_parent_id,
    # translated to the parent's evidence_id).
    parent_evidence_id: Optional[str] = None
    # Sibling items grouped at assembly time (e.g. a table plus its caption
    # text) so the generator/verifier can treat them as one evidence cluster.
    related_evidence_ids: list[str] = []
    asset_path: Optional[str] = None
    table_markdown: Optional[str] = None
    entities: list[EntityRef] = []
    metadata: dict[str, Any] = {}
    # Set when CompressionService shortened `content`. Kept on the item rather
    # than only in a stat so a citation rendered from compressed evidence is
    # identifiable after the fact — if a user disputes a quote, the trace says
    # whether the model was shown the full passage or an extract of it.
    compressed: bool = False
    original_token_count: Optional[int] = None

    def to_generation_text(self) -> str:
        """The prompt-block body — identical to RetrievedChunk.display_text's
        rule (table markdown for TABLE nodes, else content)."""
        if self.node_type == NodeType.TABLE and self.table_markdown:
            return self.table_markdown
        return self.content

    def to_evaluation_text(self) -> str:
        """Text passed to evaluation/claim-verification judges. Same
        underlying content as to_generation_text — one definition so
        generation and verification can never judge different text — kept as
        a separate method because a future evaluator-specific formatting
        need (e.g. stripping markdown) must not silently change what the
        generator sees."""
        return self.to_generation_text()


class TaskType(str, Enum):
    FACT_LOOKUP = "fact_lookup"
    SUMMARY = "summary"
    COMPARISON = "comparison"
    CALCULATION = "calculation"
    MULTI_HOP = "multi_hop"
    EXPLANATION = "explanation"
    TABLE_ANALYSIS = "table_analysis"
    IMAGE_ANALYSIS = "image_analysis"
    PROCEDURAL = "procedural"
    SYNTHESIS = "synthesis"
    UNANSWERABLE = "unanswerable"


class AnswerPlan(BaseModel):
    """Structured output of AnswerPlanner — classifies the query so
    generation can shape the answer. Produced AFTER retrieval/rerank (it
    reads the assembled evidence — see services/planning/answer_planner.py),
    so it cannot itself change what was retrieved; that's RetrievalPlan's
    job, produced BEFORE retrieval by services/planning/retrieval_planner.py
    (Phase 2 §2-3)."""
    task_type: TaskType = TaskType.SYNTHESIS
    required_operations: list[str] = []
    answer_structure: list[str] = []


class RetrievalRoutingStrategy(str, Enum):
    STANDARD = "standard"
    DUAL_ENTITY = "dual_entity"
    MULTI_HOP = "multi_hop"
    CALCULATION = "calculation"
    DOCUMENT_SUMMARY = "document_summary"
    TABLE_ANALYSIS = "table_analysis"
    IMAGE_ANALYSIS = "image_analysis"
    CROSS_DOCUMENT = "cross_document"


class RetrievalPlan(BaseModel):
    """Produced BEFORE retrieval, from the query alone (no evidence exists
    yet) — the point of this model is that it can change what gets
    retrieved, unlike AnswerPlan which only shapes the write-up of whatever
    was already retrieved. See services/planning/retrieval_planner.py."""
    task_type: TaskType = TaskType.SYNTHESIS
    retrieval_strategy: RetrievalRoutingStrategy = RetrievalRoutingStrategy.STANDARD
    requires_multi_hop: bool = False
    requires_calculation: bool = False
    requires_multimodal: bool = False
    requires_document_summary: bool = False
    # DUAL_ENTITY: the comparison subjects (2 to 4) to retrieve independently,
    # so retrieval cannot collapse onto just one side of a comparison.
    comparison_entities: list[str] = []
    # Self-contained questions a compound question breaks into (<= 4). Each gets
    # its own retrieval and must keep a chunk in the final context.
    sub_queries: list[str] = []
    # The answer probably lives in a table: add a table-only retrieval so a grid
    # of numbers is not outranked by prose that merely mentions them.
    wants_tables: bool = False
    # CALCULATION: informational hints threaded to the deterministic engine.
    calculation_operation: Optional[str] = None
    calculation_required_values: list[str] = []


class CalculationOperation(str, Enum):
    ADDITION = "addition"
    SUBTRACTION = "subtraction"
    MULTIPLICATION = "multiplication"
    DIVISION = "division"
    AVERAGE = "average"
    PERCENTAGE_CHANGE = "percentage_change"
    PERCENTAGE_OF = "percentage_of"
    RATIO = "ratio"
    MIN = "min"
    MAX = "max"
    SUM = "sum"


class CalculationResult(BaseModel):
    """Provenance-preserving output of calc_utils' deterministic engine
    (Phase 2 §7-10). `result` is None exactly when `error` is set — the
    engine never guesses at an ambiguous or incomplete calculation."""
    operation: CalculationOperation
    operands: dict[str, float] = {}
    result: Optional[float] = None
    unit: str = ""
    evidence_ids: list[str] = []
    error: Optional[str] = None


class CitationMapping(BaseModel):
    """Explicit claim -> evidence -> rendered-citation record produced by
    CitationAligner's per-claim surgery pass (Phase 2 §11-13) — the
    structured artifact behind the text-level rewrite `align()` performs."""
    claim_id: str
    evidence_ids: list[str] = []
    rendered: str = ""  # e.g. "[E1][E2]"


class SupportType(str, Enum):
    DIRECT = "direct"            # verbatim/near-verbatim match to one evidence item
    ENTAILED = "entailed"        # a paraphrase/summary logically entailed by the evidence
    DERIVED = "derived"          # a deterministic derivation (e.g. arithmetic) from evidence values
    CONTRADICTED = "contradicted"  # evidence items disagree, or the claim conflicts with evidence
    UNSUPPORTED = "unsupported"  # no evidence item supports this claim
    AMBIGUOUS = "ambiguous"      # the verifier could not confidently classify it


class Claim(BaseModel):
    claim_id: str
    text: str


class ClaimVerification(BaseModel):
    claim_id: str
    claim_text: str = ""
    supported: bool
    support_type: SupportType
    evidence_ids: list[str] = []
    confidence: float = 0.0
    # Short structured reason (e.g. "conflicts with E2 on the reported
    # figure"), NOT chain-of-thought — see core/prompts.py's claim-verifier
    # prompt, which explicitly asks for a one-line justification only.
    note: str = ""
    # Set only for support_type=="derived" claims where calc_utils could
    # deterministically compute a result from the cited evidence (Phase 2
    # §7-10) — the provenance-preserving record of what was actually
    # computed, never the LLM's own arithmetic.
    calculation: Optional[CalculationResult] = None


class GroundingInfo(BaseModel):
    """Additive grounding summary attached to ChatResponse only when
    claim_verification_enabled. Optional/None by default (see ChatResponse
    below) so existing clients that never enable the feature see no schema
    change — see Section 31 of the upgrade spec ("API compatibility")."""
    verified: bool
    task_type: Optional[TaskType] = None
    claim_count: int = 0
    supported_claim_count: int = 0
    unsupported_claim_count: int = 0
    contradicted_claim_count: int = 0
    derived_claim_count: int = 0
    claim_support_rate: Optional[float] = None
    repair_attempts: int = 0
    claims: list[ClaimVerification] = []
    evidence: list[EvidenceItem] = []
    # One of: no_relevant_evidence | insufficient_evidence |
    # contradictory_evidence | claim_verification_failed. None when verified.
    failure_reason: Optional[str] = None
    generation_prompt_version: str = ""
    claim_verifier_prompt_version: str = ""
    # Per-claim citation surgery record (Phase 2 §11-14) — which evidence_ids
    # ended up actually rendered in the answer text for each claim, distinct
    # from ClaimVerification.evidence_ids (what the VERIFIER attributed the
    # claim to, whether or not citation surgery found a confident home for
    # it in the prose). Empty when citation_alignment_enabled is off.
    citation_mappings: list[CitationMapping] = []
    # Final-response validation (services/claims/validation.py). `verdict` is one
    # of pass | repaired | partial | abstain, or "" when validation did not run.
    verdict: str = ""
    verdict_reason: str = ""
    invalid_citations_removed: int = 0
    # Texts of the claims that could not be verified (for the UI / an audit).
    unverified_claims: list[str] = []
    # Sentences removed from the draft because the claims in them could not be
    # verified (validation_remove_unsupported); also named in the answer's note.
    removed_unsupported: list[str] = []
    # One of: grounded | partially_grounded | conflicting_evidence |
    # insufficient_evidence | unverified. Stricter than `verified`: an answer can
    # have every claim supported and still be "conflicting_evidence" (the sources
    # disagree) or "partially_grounded" (part of the question has no evidence).
    grounding_status: str = ""
    # The evidence manifest (services/evidence/manifest.py): each fact the question
    # required, its status, and the evidence behind it.
    manifest: Optional[dict] = None
    # Every citation marker examined: where it points (document, page, section),
    # whether that location is usable, and whether it was kept, re-pointed or removed.
    citation_checks: list[dict] = []
    citations_reassigned: int = 0


class MCPDecisionResult(BaseModel):
    allow: bool
    reason: str
    thresholds_applied: dict[str, float]
    # Which stored configuration decided this ("platform:v3", "platform:v3|tenant:acme:v2", "env-defaults",
    # or "process-memory" for a service built without the store). Lets any decision be tied to the exact
    # thresholds in force when it was made, across restarts and workers.
    config_version: str = ""


class ChatResponse(BaseModel):
    trace_id: str
    mode: ExecutionMode
    answer: str
    blocked: bool
    sources: list[SourceAttribution] = []
    metrics: Optional[EvaluationMetrics] = None
    mcp_decision: Optional[MCPDecisionResult] = None
    latency_ms: dict[str, float] = {}
    # Set only when claim_verification_enabled; None otherwise, so this is a
    # purely additive field — see GroundingInfo and Section 31 of the
    # upgrade spec ("API compatibility").
    grounding: Optional[GroundingInfo] = None
    # Product-grade response extras (all additive/optional):
    # Set when the low-relevance guardrail refused to generate an answer.
    no_answer_reason: Optional[str] = None
    # Set when the question was answered from a stored summary instead of
    # retrieval: "summary:book" or "summary:part".
    route: Optional[str] = None
    # Best retrieval relevance score (0-1 when reranked) — drives the UI's
    # confidence indicator.
    top_relevance: Optional[float] = None
    suggested_followups: list[str] = []
    # Set when suggestions are produced after the answer (followups_mode=async): {"status": "pending",
    # "url": ...} -- fetch them from GET /api/chat/{trace_id}/followups. None when returned inline or off.
    followups_status: Optional[dict] = None
    # The evidence manifest for this answer: the facts the question required and
    # whether each is supported, partial, unsupported or conflicting. Present
    # whenever the question was decomposed or its evidence was weak; additive.
    manifest: Optional[dict] = None
    # direct answer, checked claims with their evidence ids, missing evidence, conflicts, final answer and
    # ONE explicit verification status (services/response/answer_record.py). Additive.
    answer_record: Optional[dict] = None


# ---------------------------------------------------------------------------
# Observability / Traces
# ---------------------------------------------------------------------------

class TraceSpan(BaseModel):
    name: str
    start_ts: float
    end_ts: Optional[float] = None
    data: dict[str, Any] = {}

    @property
    def latency_ms(self) -> Optional[float]:
        if self.end_ts is None:
            return None
        return round((self.end_ts - self.start_ts) * 1000, 2)


class Trace(BaseModel):
    trace_id: str
    query: str
    collection_id: str
    document_id: Optional[str] = None
    mode: ExecutionMode
    created_at: float = Field(default_factory=time.time)
    spans: dict[str, TraceSpan] = {}
    metrics: Optional[EvaluationMetrics] = None
    mcp_decision: Optional[MCPDecisionResult] = None
    answer: Optional[str] = None
    blocked: Optional[bool] = None
    # Number of self-correction retries taken (langgraph workflow backend
    # only; always 0 for the linear backend, which never retries).
    retry_count: int = 0
    # Who asked. Server-set from the authenticated identity, never from the
    # request: it is what lets "stop this answer" and "rate this answer" be
    # limited to the asker (or a manager), instead of anyone who learns a trace
    # id. None for traces written before this field existed or on an open
    # (no-accounts) deployment.
    user_id: Optional[str] = None
    # §27: every version that could have changed this answer — embedding model,
    # chunker, retriever, reranker, index layout, prompt, generator, decoding
    # config, compression, ingestion pipeline. Recorded so "why did this answer
    # change after the deploy?" is answerable from the trace instead of from a
    # hand-diff of configuration. See app/core/versions.py.
    versions: dict[str, str] = {}


# ---------------------------------------------------------------------------
# MCP thresholds
# ---------------------------------------------------------------------------

class MCPThresholds(BaseModel):
    # Scores are in [0, 1]; a value outside that range would silently block every
    # answer (>1) or none (<0), so it is rejected rather than stored.
    context_precision_min: float = Field(ge=0.0, le=1.0)
    faithfulness_min: float = Field(ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# Metrics summary (dashboard)
# ---------------------------------------------------------------------------

class MetricsSummary(BaseModel):
    total_queries: int
    allowed: int
    blocked: int
    avg_context_precision: float
    avg_context_recall: float
    avg_faithfulness: float
    avg_answer_relevance: float
    avg_hit_rate: float = 0.0
    avg_mrr: float = 0.0
    avg_ndcg: float = 0.0
    block_rate: float
    # Operational tiles
    hallucination_rate: float = 0.0
    avg_retrieval_score: float = 0.0
    indexed_documents: int = 0
    avg_chunk_size_chars: float = 0.0
    error_rate: float = 0.0
    # Latency percentiles (ms)
    p90_retrieval_ms: Optional[float] = None
    p95_retrieval_ms: Optional[float] = None
    p90_generation_ms: Optional[float] = None
    p95_generation_ms: Optional[float] = None
    p90_evaluation_ms: Optional[float] = None
    p95_evaluation_ms: Optional[float] = None
    # The same two percentiles over the last `trend_window_days` days and over the window before
    # it, so a reader can see whether evaluation is getting faster or slower. None when a window
    # has no evaluated traces.
    trend_window_days: int = 7
    p90_evaluation_ms_recent: Optional[float] = None
    p95_evaluation_ms_recent: Optional[float] = None
    p90_evaluation_ms_previous: Optional[float] = None
    p95_evaluation_ms_previous: Optional[float] = None


# ---------------------------------------------------------------------------
# Evaluation comparison (in-house vs RAGAS) — defined after EvaluationMetrics
# ---------------------------------------------------------------------------

class EvalCompareRequest(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    collection_id: str = Field(min_length=1, max_length=MAX_ID_CHARS)
    document_id: Optional[str] = Field(default=None, max_length=MAX_ID_CHARS)
    ground_truth: Optional[str] = Field(default=None, max_length=MAX_QUERY_CHARS)


class MetricComparison(BaseModel):
    metric: str
    inhouse: float
    ragas: Optional[float] = None
    delta: Optional[float] = None      # ragas - inhouse
    agree: Optional[bool] = None       # |delta| within the agreement threshold
    # Why a RAGAS value is missing or not directly comparable (e.g. "needs
    # ground truth"). When set, the UI shows this instead of a fake divergence.
    note: Optional[str] = None
    # True only when both sides computed a real, like-for-like number.
    comparable: bool = False


class EvalCompareLatency(BaseModel):
    """Per-stage wall-clock timing for one comparison run, in milliseconds."""
    retrieval_ms: float = 0.0
    generation_ms: float = 0.0
    inhouse_eval_ms: float = 0.0
    ragas_eval_ms: Optional[float] = None   # None when RAGAS didn't run
    total_ms: float = 0.0


class EvalCompareResponse(BaseModel):
    query: str
    answer: str
    ragas_available: bool
    inhouse: EvaluationMetrics
    ragas: Optional[EvaluationMetrics] = None
    rows: list[MetricComparison] = []
    note: Optional[str] = None
    ground_truth_provided: bool = False
    latency: Optional[EvalCompareLatency] = None
