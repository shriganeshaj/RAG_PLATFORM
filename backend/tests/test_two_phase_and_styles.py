"""
Tests for the ingestion split (text/tables searchable before figures are
described) and for the answer-style controls.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import (
    ANSWER_STYLE_MAX_TOKENS,
    AnswerStyle,
    DocumentStatus,
    NodeType,
    RetrievedChunk,
)
from app.services.generation.generation_service import GenerationService
from app.services.ingestion.document_model import DocumentNode, ParsedDocument
from app.services.ingestion.vision_service import ImageDescription


# ─── Two-phase ingestion ─────────────────────────────────────────────────────


class _FakeStore:
    def __init__(self):
        self.statuses = []
        self.fts, self.nodes, self.relations = [], [], []

    def get_cached_embeddings(self, hashes, version):
        return {}

    def cache_embeddings(self, entries):
        pass

    def add_chunks_to_fts(self, chunks):
        self.fts.extend(chunks)

    def add_nodes(self, chunks):
        self.nodes.extend(chunks)

    def add_relations(self, relations):
        self.relations.extend(relations)

    def update_document_status(self, document_id, status, page_count=0,
                               chunk_count=0, error=None, modality_counts=None):
        self.statuses.append({
            "status": status, "chunk_count": chunk_count,
            "counts": dict(modality_counts or {}), "error": error,
        })


class _FakeVectors:
    def __init__(self):
        self.added = []

    def add(self, chunks, embeddings, version):
        self.added.append(list(chunks))


class _FakeAssets:
    def save(self, document_id, node_id, data, ext="png"):
        return f"/assets/{node_id}.{ext}"


class _RecordingVision:
    """Records WHEN it ran, so a test can prove text was indexed first."""

    def __init__(self, observer):
        self._observer = observer

    def describe_nodes(self, nodes, on_progress=None):
        self._observer("vision-ran")
        for node in nodes:
            if node.node_type == NodeType.IMAGE and node.image_bytes:
                node.description = ImageDescription(
                    description="a chart of revenue"
                ).to_index_text()
                if on_progress:
                    on_progress()


@pytest.fixture()
def parsed_doc():
    doc = ParsedDocument(page_count=1)
    doc.add(DocumentNode(node_type=NodeType.TEXT, page_number=1,
                         text="Revenue grew steadily. See Figure 1.", bbox=(0, 0, 1, 1)))
    doc.add(DocumentNode(node_type=NodeType.TABLE, page_number=1,
                         caption="Table 1: Revenue",
                         table_rows=[["Region", "Q1"], ["North", "120"]], bbox=(0, 2, 1, 3)))
    doc.add(DocumentNode(node_type=NodeType.IMAGE, page_number=1,
                         caption="Figure 1: Revenue trend",
                         image_bytes=b"PNG", bbox=(0, 4, 1, 5)))
    return doc.finalize()


def _service(store, vectors, vision, monkeypatch, parsed):
    from app.services.ingestion import ingestion_service as module

    monkeypatch.setattr(module, "parse_document_structured", lambda *a, **k: parsed)
    monkeypatch.setattr(module, "embed_texts", lambda texts: [[0.1, 0.2]] * len(texts))
    service = module.IngestionService(store, vectors, asset_store=_FakeAssets(),
                                      vision_service=vision)
    service.settings = SimpleNamespace(
        chunk_size=800, chunk_overlap=100, chunk_strategy="recursive",
        embedding_version="v1", ingest_embed_concurrency=8,
        table_max_markdown_chars=4000, table_summarization_enabled=False,
        multimodal_enabled=True, entity_extraction_enabled=False,
    )
    return service


def test_document_is_ready_before_figures_are_described(parsed_doc, monkeypatch):
    """The whole point of the split: prose and tables become searchable without
    waiting on the per-figure vision calls."""
    order: list[str] = []
    store, vectors = _FakeStore(), _FakeVectors()
    original_update = store.update_document_status

    def tracking_update(*args, **kwargs):
        order.append(f"status:{args[1].value}")
        return original_update(*args, **kwargs)

    store.update_document_status = tracking_update
    vision = _RecordingVision(order.append)

    service = _service(store, vectors, vision, monkeypatch, parsed_doc)
    service.ingest("f.pdf", "f.pdf", "doc_1", "col_1")

    # READY is reached BEFORE vision runs...
    assert order.index("status:ready") < order.index("vision-ran")
    # ...and again afterwards, with the figures included.
    assert order.count("status:ready") == 2


def test_first_ready_carries_text_and_tables_only(parsed_doc, monkeypatch):
    store, vectors = _FakeStore(), _FakeVectors()
    service = _service(store, vectors, _RecordingVision(lambda _: None),
                       monkeypatch, parsed_doc)
    service.ingest("f.pdf", "f.pdf", "doc_1", "col_1")

    first, final = store.statuses[0], store.statuses[-1]
    assert first["counts"]["image"] == 0
    assert first["counts"]["text"] >= 1 and first["counts"]["table"] == 1
    assert final["counts"]["image"] == 1
    assert final["chunk_count"] > first["chunk_count"]


def test_figures_keep_their_reading_order_position(parsed_doc, monkeypatch):
    """Positions are reserved during phase 1. Without that, figures would be
    indexed after all the prose and their node_index would scramble both the
    next/prev graph edges and summarization order."""
    store, vectors = _FakeStore(), _FakeVectors()
    service = _service(store, vectors, _RecordingVision(lambda _: None),
                       monkeypatch, parsed_doc)
    service.ingest("f.pdf", "f.pdf", "doc_1", "col_1")

    by_type = {c.node_type: c.node_index for c in store.nodes}
    # Source order is text(0) -> table(1) -> figure(2).
    assert by_type[NodeType.TEXT] < by_type[NodeType.TABLE] < by_type[NodeType.IMAGE]


def test_relationships_span_both_phases(parsed_doc, monkeypatch):
    """caption_of / references link prose to figures, so the graph can only be
    built once phase 2 has produced them."""
    store, vectors = _FakeStore(), _FakeVectors()
    service = _service(store, vectors, _RecordingVision(lambda _: None),
                       monkeypatch, parsed_doc)
    service.ingest("f.pdf", "f.pdf", "doc_1", "col_1")

    image_ids = {c.chunk_id for c in store.nodes if c.node_type == NodeType.IMAGE}
    linked_to_image = {d for _, d, _, _, _ in store.relations if d in image_ids}
    assert linked_to_image, "no edges reach the figure"


def test_text_only_document_skips_phase_two(monkeypatch):
    doc = ParsedDocument(page_count=1)
    doc.add(DocumentNode(node_type=NodeType.TEXT, page_number=1, text="Just prose here."))
    doc.finalize()

    store, vectors = _FakeStore(), _FakeVectors()
    service = _service(store, vectors, _RecordingVision(lambda _: None), monkeypatch, doc)
    service.ingest("f.txt", "f.txt", "doc_1", "col_1")

    assert store.statuses[-1]["status"] == DocumentStatus.READY
    assert store.statuses[-1]["counts"]["image"] == 0


def test_every_node_reaches_all_three_indexes(parsed_doc, monkeypatch):
    """Both phases must write to the vector store, the FTS index and the node
    store — a node indexed in only some of them retrieves inconsistently."""
    store, vectors = _FakeStore(), _FakeVectors()
    service = _service(store, vectors, _RecordingVision(lambda _: None),
                       monkeypatch, parsed_doc)
    service.ingest("f.pdf", "f.pdf", "doc_1", "col_1")

    vector_ids = {c.chunk_id for batch in vectors.added for c in batch}
    assert vector_ids == {c.chunk_id for c in store.fts} == {c.chunk_id for c in store.nodes}
    assert len(vector_ids) == 3   # one text chunk, one table, one figure


# ─── Answer styles ───────────────────────────────────────────────────────────


class _CapturingLLM:
    def __init__(self):
        self.system = None
        self.max_tokens = None

    def __call__(self, messages, temperature=0.2, max_tokens=800, model=None):
        self.system = messages[0]["content"]
        self.max_tokens = max_tokens
        return "an answer [1]"


def _chunk():
    return RetrievedChunk(
        chunk_id="c1", document_id="d", collection_id="c", page_number=1,
        text="body", node_type=NodeType.TEXT, score=0.9,
    )


_GEN_SETTINGS = SimpleNamespace(
    generation_temperature=0.1, multimodal_enabled=False,
    multimodal_generation_enabled=False, max_images_in_context=3,
)


@pytest.fixture()
def llm(monkeypatch):
    fake = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", fake
    )
    return fake


@pytest.mark.parametrize("style,marker", [
    (AnswerStyle.ONE_LINE, "ANSWER LENGTH"),
    (AnswerStyle.BRIEF, "ANSWER LENGTH"),
    (AnswerStyle.DETAILED, "ANSWER LENGTH"),
])
def test_style_directive_is_appended(llm, style, marker):
    GenerationService(settings=_GEN_SETTINGS).generate("q", [_chunk()], answer_style=style)
    assert marker in llm.system
    assert style.value.replace("_", " ").upper() in llm.system.upper()


def test_auto_style_leaves_the_prompt_untouched(llm):
    """AUTO is the default, so existing clients see identical behaviour."""
    GenerationService(settings=_GEN_SETTINGS).generate("q", [_chunk()])
    assert "ANSWER LENGTH" not in llm.system
    assert llm.max_tokens == 800


@pytest.mark.parametrize("style", [AnswerStyle.ONE_LINE, AnswerStyle.BRIEF, AnswerStyle.DETAILED])
def test_each_style_caps_output_tokens(llm, style):
    GenerationService(settings=_GEN_SETTINGS).generate("q", [_chunk()], answer_style=style)
    assert llm.max_tokens == ANSWER_STYLE_MAX_TOKENS[style.value]


def test_token_budgets_are_ordered():
    assert (ANSWER_STYLE_MAX_TOKENS["one_line"]
            < ANSWER_STYLE_MAX_TOKENS["brief"]
            < ANSWER_STYLE_MAX_TOKENS["detailed"])


def test_style_never_relaxes_the_grounding_rules(llm):
    """Length is presentation. A one-line answer is held to the same citation
    and no-invention standard as a detailed one."""
    for style in AnswerStyle:
        GenerationService(settings=_GEN_SETTINGS).generate("q", [_chunk()], answer_style=style)
        assert "traceable to one or more evidence blocks" in llm.system
        assert "Never rely on outside or prior knowledge" in llm.system


def test_style_accepts_a_plain_string(llm):
    """The workflow state carries it as a string, not an enum."""
    GenerationService(settings=_GEN_SETTINGS).generate("q", [_chunk()], answer_style="brief")
    assert "ANSWER LENGTH" in llm.system
    assert llm.max_tokens == ANSWER_STYLE_MAX_TOKENS["brief"]


def test_unknown_style_falls_back_to_auto(llm):
    GenerationService(settings=_GEN_SETTINGS).generate("q", [_chunk()], answer_style="nonsense")
    assert "ANSWER LENGTH" not in llm.system
    assert llm.max_tokens == 800
