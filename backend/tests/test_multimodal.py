"""
Tests for the multimodal, structure-aware pipeline: structure extraction, the
relationship graph, modality-aware retrieval, and multimodal generation.

Everything here runs offline — the vision model, the LLM and the embedding
endpoint are all stubbed.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.models.schemas import (
    Chunk,
    Collection,
    Document,
    DocumentStatus,
    NodeType,
    RetrievedChunk,
)
from app.services.generation.generation_service import GenerationService
from app.services.ingestion.document_model import (
    DocumentNode,
    ParsedDocument,
    SectionTracker,
    caption_reference_key,
    extract_references,
    find_caption,
    looks_like_caption,
    table_to_markdown,
)
from app.services.ingestion.graph_builder import (
    REL_CAPTION_OF,
    REL_CONTEXT_OF,
    REL_NEXT,
    REL_REFERENCES,
    build_relations,
)
from app.services.ingestion.parsers import _is_background, _table_is_meaningful
from app.services.ingestion.table_service import (
    build_image_index_text,
    build_table_index_text,
)
from app.services.ingestion.vision_service import VisionService, _parse_description
from app.services.reranking.reranker_service import LLMReranker
from app.services.retrieval.graph_expansion import GraphExpander
from app.services.retrieval.query_understanding import understand


# ─── Document model ──────────────────────────────────────────────────────────

def test_table_to_markdown_aligns_header_with_every_row():
    md = table_to_markdown([
        ["Region", "Q1", "Q2"],
        ["North", "120", "145"],
        ["South", "95", "88"],
    ])
    lines = md.split("\n")
    assert lines[0] == "| Region | Q1 | Q2 |"
    assert lines[1] == "| --- | --- | --- |"
    assert lines[2] == "| North | 120 | 145 |"


def test_table_to_markdown_pads_ragged_rows_and_escapes_pipes():
    md = table_to_markdown([["a", "b|c"], ["only"]])
    # The short row is padded so the markdown stays a valid table.
    assert md.split("\n")[2] == "| only |  |"
    assert "b\\|c" in md


def test_table_to_markdown_synthesizes_header_when_first_row_is_blank():
    md = table_to_markdown([["", ""], ["1", "2"], ["3", "4"]])
    assert md.startswith("| col1 | col2 |")
    # The real first data row must not be consumed as a header.
    assert "| 1 | 2 |" in md


def test_table_to_markdown_truncates_on_a_row_boundary():
    rows = [["h1", "h2"]] + [[str(i), str(i)] for i in range(200)]
    md = table_to_markdown(rows, max_chars=120)
    assert "table truncated" in md
    # Every retained line is still a complete markdown row.
    for line in md.split("\n")[:-1]:
        assert line.startswith("|") and line.endswith("|")


def test_table_to_markdown_collapses_newlines_inside_cells():
    md = table_to_markdown([["a", "b"], ["multi\nline\ncell", "x"]])
    assert "| multi line cell | x |" in md


@pytest.mark.parametrize("line", [
    "Figure 3: Revenue by quarter",
    "Fig. 2 - Architecture",
    "Table 12 Results",
    "CHART 4: Growth",
    "Exhibit 1.2: Summary",
])
def test_looks_like_caption_accepts_conventional_forms(line):
    assert looks_like_caption(line)


@pytest.mark.parametrize("line", [
    "The figure below shows revenue",   # prose mentioning a figure
    "",
    "x" * 400,                          # too long to be a caption
])
def test_looks_like_caption_rejects_non_captions(line):
    assert not looks_like_caption(line)


def test_find_caption_prefers_a_numbered_caption_over_an_adjacent_line():
    assert find_caption([
        "some adjacent prose line",
        "Figure 2: The real caption",
    ]) == "Figure 2: The real caption"


def test_extract_references_and_caption_key_agree():
    # The key a body-text mention produces must match the key its caption
    # declares — otherwise no `references` edge would ever be built.
    assert "table:3" in extract_references("As shown in Table 3, revenue grew.")
    assert caption_reference_key("Table 3: Revenue by region") == "table:3"

    assert "figure:2.1" in extract_references("see Figure 2.1 for the trend")
    assert caption_reference_key("Figure 2.1 - Trend") == "figure:2.1"


def test_reference_kinds_are_normalized_so_chart_matches_figure():
    assert extract_references("see Chart 4") == {"figure:4"}
    assert caption_reference_key("Figure 4: x") == "figure:4"


def test_caption_reference_key_is_none_without_a_number():
    assert caption_reference_key("Figure: unnumbered") is None
    assert caption_reference_key("just a sentence") is None


def test_section_tracker_builds_and_pops_a_heading_trail():
    tracker = SectionTracker()
    tracker.observe("# Introduction")
    assert tracker.path == "Introduction"
    tracker.observe("## Background")
    assert tracker.path == "Introduction > Background"
    # A same-or-shallower heading pops the deeper ones.
    tracker.observe("# Results")
    assert tracker.path == "Results"


def test_parsed_document_finalize_orders_by_page_then_vertical_position():
    doc = ParsedDocument()
    doc.add(DocumentNode(node_type=NodeType.TEXT, page_number=2, bbox=(0, 10, 1, 20)))
    doc.add(DocumentNode(node_type=NodeType.TABLE, page_number=1, bbox=(0, 50, 1, 60)))
    doc.add(DocumentNode(node_type=NodeType.IMAGE, page_number=1, bbox=(0, 5, 1, 15)))
    doc.finalize()

    assert [(n.page_number, n.order) for n in doc.nodes] == [(1, 0), (1, 1), (2, 2)]
    assert doc.nodes[0].node_type == NodeType.IMAGE  # higher on page 1
    assert doc.counts() == {"text": 1, "table": 1, "image": 1}


# ─── Parser guards (regressions for two real-document failures) ──────────────

def test_table_is_meaningful_rejects_prose_in_a_box():
    """A bordered callout detected as a "7x21 table" whose single filled cell
    holds a paragraph is not a table — and accepting it would also delete that
    paragraph from text extraction."""
    rows = [["x" * 600] + [None] * 20] + [[None] * 21 for _ in range(6)]
    assert not _table_is_meaningful(rows)


def test_table_is_meaningful_rejects_a_mostly_empty_grid():
    rows = [[None] * 20 for _ in range(16)]
    rows[0][0], rows[1][0], rows[2][0], rows[3][0] = "a", "b", "c", "d"
    assert not _table_is_meaningful(rows)


def test_table_is_meaningful_accepts_a_real_table():
    assert _table_is_meaningful([
        ["Region", "Q1", "Q2"],
        ["North", "120", "145"],
        ["South", "95", "88"],
    ])


def test_table_is_meaningful_rejects_single_column_and_single_row():
    assert not _table_is_meaningful([["a"], ["b"], ["c"]])
    assert not _table_is_meaningful([["a", "b", "c"]])


def _line(text, top, bottom, x0=0.0, x1=100.0):
    return {"text": text, "top": top, "bottom": bottom, "x0": x0, "x1": x1}


def test_is_background_rejects_a_region_covered_in_body_text():
    """Regression: a real PDF tiled five full-width background images across a
    page. Treated as figures, they excluded every text line and the document's
    entire 3076 characters of content vanished."""
    region = (0.0, 0.0, 100.0, 200.0)
    lines = [_line("This is a full line of body prose text. " * 2, i * 10, i * 10 + 8)
             for i in range(12)]
    assert _is_background(region, lines)


def test_is_background_keeps_a_figure_carrying_only_short_labels():
    region = (0.0, 0.0, 100.0, 200.0)
    labels = ["0", "10", "20", "30", "Q1", "Q2", "Revenue"]
    lines = [_line(t, i * 10, i * 10 + 8) for i, t in enumerate(labels)]
    assert not _is_background(region, lines)


def test_is_background_keeps_a_scanned_page_with_no_text_at_all():
    assert not _is_background((0.0, 0.0, 612.0, 792.0), [])


# ─── Relationship graph ──────────────────────────────────────────────────────

def _chunk(chunk_id, node_type=NodeType.TEXT, text="", index=0, page=1):
    return Chunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1",
        page_number=page, text=text, node_type=node_type, node_index=index,
    )


def _build_sample_graph():
    intro = DocumentNode(
        node_type=NodeType.TEXT, page_number=1,
        text="Revenue is summarised in Table 1 and plotted in Figure 1.",
    )
    table = DocumentNode(
        node_type=NodeType.TABLE, page_number=1,
        caption="Table 1: Revenue by region",
        surrounding_text="Revenue is summarised in Table 1 and plotted in Figure 1.",
    )
    caption_text = DocumentNode(
        node_type=NodeType.TEXT, page_number=1,
        text="Table 1: Revenue by region",
    )
    figure = DocumentNode(
        node_type=NodeType.IMAGE, page_number=1,
        caption="Figure 1: Revenue trend",
    )

    node_chunks = [
        (intro, [_chunk("c_intro", text=intro.text, index=0)]),
        (table, [_chunk("c_table", NodeType.TABLE, "[TABLE] ...", index=1)]),
        (caption_text, [_chunk("c_caption", text=caption_text.text, index=2)]),
        (figure, [_chunk("c_figure", NodeType.IMAGE, "[FIGURE] ...", index=3)]),
    ]
    return build_relations(node_chunks, "doc_1")


def test_graph_links_a_caption_to_its_table():
    edges = {(s, d, r) for s, d, r, _, _ in _build_sample_graph()}
    assert ("c_caption", "c_table", REL_CAPTION_OF) in edges


def test_graph_links_prose_to_the_node_it_cross_references():
    edges = {(s, d, r) for s, d, r, _, _ in _build_sample_graph()}
    assert ("c_intro", "c_table", REL_REFERENCES) in edges
    assert ("c_intro", "c_figure", REL_REFERENCES) in edges


def test_graph_links_surrounding_prose_to_a_table():
    edges = {(s, d, r) for s, d, r, _, _ in _build_sample_graph()}
    assert ("c_intro", "c_table", REL_CONTEXT_OF) in edges


def test_graph_records_reading_order_adjacency():
    edges = {(s, d, r) for s, d, r, _, _ in _build_sample_graph()}
    assert ("c_intro", "c_table", REL_NEXT) in edges


def test_graph_weights_rank_caption_above_adjacency():
    weights = {r: w for _, _, r, w, _ in _build_sample_graph()}
    assert weights[REL_CAPTION_OF] > weights[REL_REFERENCES] > weights[REL_CONTEXT_OF]
    assert weights[REL_CONTEXT_OF] > weights[REL_NEXT]


def test_graph_never_self_links_or_duplicates():
    relations = _build_sample_graph()
    assert all(src != dst for src, dst, _, _, _ in relations)
    keys = [(s, d, r) for s, d, r, _, _ in relations]
    assert len(keys) == len(set(keys))


def test_graph_builds_no_reference_edges_without_captions():
    plain = DocumentNode(node_type=NodeType.TEXT, page_number=1, text="See Table 9.")
    figure = DocumentNode(node_type=NodeType.IMAGE, page_number=1)  # no caption
    relations = build_relations(
        [(plain, [_chunk("a", index=0)]), (figure, [_chunk("b", NodeType.IMAGE, index=1)])],
        "doc_1",
    )
    assert not [r for _, _, r, _, _ in relations if r == REL_REFERENCES]


# ─── Query understanding ─────────────────────────────────────────────────────

def test_understand_detects_image_intent():
    intent = understand("What does the architecture diagram show?")
    assert intent.preferred_modalities == [NodeType.IMAGE]


def test_understand_detects_table_intent_from_numeric_phrasing():
    intent = understand("How many people work in the Western region?")
    assert NodeType.TABLE in intent.preferred_modalities


def test_understand_detects_both_when_the_query_spans_modalities():
    intent = understand("What revenue does the chart show?")
    assert set(intent.preferred_modalities) == {NodeType.IMAGE, NodeType.TABLE}


def test_understand_reports_no_preference_for_ordinary_prose():
    intent = understand("Who signed the agreement and when?")
    assert not intent.has_preference


def test_understand_picks_up_explicit_references():
    intent = understand("Summarise Table 3 for me")
    assert "table:3" in intent.references
    assert NodeType.TABLE in intent.preferred_modalities


def test_understand_handles_an_empty_query():
    assert not understand("").has_preference


# ─── Graph expansion ─────────────────────────────────────────────────────────

class _StubGraphStore:
    def __init__(self, neighbours):
        self._neighbours = neighbours
        self.last_limit = None
        self.last_rel_types = None

    def neighbors(self, node_ids, rel_types=None, limit=20, exclude_ids=None):
        self.last_limit = limit
        self.last_rel_types = rel_types
        exclude = exclude_ids or set()
        return [n for n in self._neighbours if n[0].chunk_id not in exclude][:limit]

    def get_nodes(self, node_ids):  # pragma: no cover - hydration not under test
        return []


_EXPANDER_SETTINGS = SimpleNamespace(
    graph_expansion_max_nodes=4,
    graph_expansion_from_top_n=3,
    graph_expansion_rel_type_list=["caption_of"],
    graph_expansion_score_damping=0.5,
)


def _hit(chunk_id, score, node_type=NodeType.TABLE):
    return RetrievedChunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1",
        page_number=1, text="hit", node_type=node_type, score=score,
        retrieved_via="dense",
    )


def test_expansion_adds_neighbours_with_damped_score_and_parentage():
    store = _StubGraphStore([(_chunk("c_caption"), "caption_of", "c_table")])
    expander = GraphExpander(store, _EXPANDER_SETTINGS)

    results, trace = expander.expand([_hit("c_table", 0.4)])

    added = [c for c in results if c.retrieved_via == "graph"]
    assert len(added) == 1
    assert added[0].score == pytest.approx(0.2)     # 0.4 * damping
    assert added[0].graph_parent_id == "c_table"
    assert added[0].graph_rel_type == "caption_of"
    assert trace[0]["rel_type"] == "caption_of"


def test_expansion_respects_an_explicit_modality_filter():
    """A caller asking for tables only must not get text neighbours attached."""
    store = _StubGraphStore([
        (_chunk("c_text", NodeType.TEXT), "caption_of", "c_table"),
        (_chunk("c_other", NodeType.TABLE), "references", "c_table"),
    ])
    expander = GraphExpander(store, _EXPANDER_SETTINGS)

    results, _ = expander.expand([_hit("c_table", 0.4)], allowed_types=[NodeType.TABLE])

    assert {c.node_type for c in results} == {NodeType.TABLE}
    assert "c_other" in {c.chunk_id for c in results}


def test_expansion_is_a_noop_on_empty_results_and_zero_budget():
    store = _StubGraphStore([(_chunk("c_caption"), "caption_of", "c_table")])
    expander = GraphExpander(store, _EXPANDER_SETTINGS)

    assert expander.expand([]) == ([], [])
    hits = [_hit("c_table", 0.4)]
    assert expander.expand(hits, limit=0) == (hits, [])


def test_expansion_degrades_when_the_store_has_no_graph():
    """A substituted metadata store without `neighbors` must fall back to plain
    search rather than raising."""
    expander = GraphExpander(SimpleNamespace(), _EXPANDER_SETTINGS)
    hits = [_hit("c_table", 0.4)]
    assert expander.expand(hits) == (hits, [])


def test_expansion_only_seeds_from_the_top_n_hits():
    store = _StubGraphStore([])
    expander = GraphExpander(store, _EXPANDER_SETTINGS)
    expander.expand([_hit(f"c{i}", 1.0 / (i + 1)) for i in range(10)])
    assert store.last_limit == _EXPANDER_SETTINGS.graph_expansion_max_nodes


# ─── Reranking with attached context ─────────────────────────────────────────

_RERANK_SETTINGS = SimpleNamespace(rerank_min_score=0.5)


def _graph_chunk(chunk_id, parent):
    chunk = RetrievedChunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1",
        page_number=1, text="caption text", score=0.1, retrieved_via="graph",
    )
    chunk.graph_parent_id = parent
    chunk.graph_rel_type = "caption_of"
    return chunk


def test_reranker_never_drops_graph_attached_context_on_its_own_score():
    """A caption scores near zero against most queries; dropping it would
    discard exactly the context that made retrieving the figure worthwhile."""
    ranked = LLMReranker(
        score_fn=lambda q, chunks: [0.9, 0.8], settings=_RERANK_SETTINGS,
    ).rerank(
        "q",
        [_hit("c_table", 0.4), _hit("c_other", 0.3), _graph_chunk("c_caption", "c_table")],
        top_k=2,
    )
    assert "c_caption" in {c.chunk_id for c in ranked}


def test_reranker_drops_context_whose_parent_did_not_survive():
    ranked = LLMReranker(
        score_fn=lambda q, chunks: [0.9, 0.1], settings=_RERANK_SETTINGS,
    ).rerank(
        "q",
        [_hit("c_kept", 0.4), _hit("c_cut", 0.3), _graph_chunk("c_caption", "c_cut")],
        top_k=1,
    )
    ids = {c.chunk_id for c in ranked}
    assert ids == {"c_kept"}


def test_reranker_returns_context_untouched_when_all_candidates_are_graph_nodes():
    chunks = [_graph_chunk("c_caption", "c_table")]
    assert LLMReranker(settings=_RERANK_SETTINGS).rerank("q", chunks, top_k=5) == chunks


def test_reranker_keeps_graph_context_when_scoring_fails():
    def _boom(query, chunks):
        raise RuntimeError("scoring endpoint down")

    ranked = LLMReranker(score_fn=_boom, settings=_RERANK_SETTINGS).rerank(
        "q", [_hit("c_table", 0.4), _graph_chunk("c_caption", "c_table")], top_k=2,
    )
    assert {c.chunk_id for c in ranked} == {"c_table", "c_caption"}


# ─── Vision ──────────────────────────────────────────────────────────────────

def test_parse_description_reads_the_json_contract():
    result = _parse_description(json.dumps({
        "image_kind": "chart", "title": "Revenue", "description": "A line chart.",
        "visible_text": "Q1 | Q2", "data_points": "Q1: 120",
    }))
    assert result.image_kind == "chart"
    index_text = result.to_index_text()
    assert "Revenue" in index_text and "Q1: 120" in index_text and "Q1 | Q2" in index_text


def test_parse_description_tolerates_fences_and_trailing_prose():
    result = _parse_description(
        'Here you go:\n```json\n{"description": "A bar chart of revenue."}\n```'
    )
    assert result.description == "A bar chart of revenue."


def test_parse_description_falls_back_to_prose_when_not_json():
    """A vision model that answers in prose is still useful; discarding the
    reply would leave the figure unsearchable."""
    result = _parse_description("The image shows a flowchart of the ingestion pipeline.")
    assert "flowchart" in result.description


def test_parse_description_returns_none_for_an_empty_reply():
    assert _parse_description("") is None
    assert _parse_description("   ") is None


def test_vision_failure_leaves_the_node_indexable_instead_of_raising():
    def _boom(node):
        raise RuntimeError("vision endpoint down")

    node = DocumentNode(
        node_type=NodeType.IMAGE, page_number=1, image_bytes=b"not-a-real-png",
        caption="Figure 1: Revenue trend", surrounding_text="Revenue grew.",
    )
    service = VisionService(
        describe_fn=_boom,
        settings=SimpleNamespace(
            multimodal_enabled=True, vision_enabled=True, vision_concurrency=1,
            vision_model_name="m", vision_max_tokens=100,
        ),
    )
    service.describe_nodes([node])          # must not raise

    assert node.description == ""
    # The caption still carries it into the index.
    assert "Figure 1" in build_image_index_text(node)


def test_vision_disabled_skips_description_entirely():
    node = DocumentNode(node_type=NodeType.IMAGE, page_number=1, image_bytes=b"x")
    VisionService(
        describe_fn=lambda n: pytest.fail("vision must not be called when disabled"),
        settings=SimpleNamespace(multimodal_enabled=True, vision_enabled=False),
    ).describe_nodes([node])
    assert node.description == ""


# ─── Index-text composition ──────────────────────────────────────────────────

_TABLE_SETTINGS = SimpleNamespace(table_max_markdown_chars=4000)


def test_table_index_text_leads_with_searchable_words_not_the_grid():
    node = DocumentNode(
        node_type=NodeType.TABLE, page_number=1,
        caption="Table 1: Revenue by region", section_path="1 Results",
        table_rows=[["Region", "Q1"], ["North", "120"]],
    )
    text = build_table_index_text(node, table_to_markdown(node.table_rows), "", _TABLE_SETTINGS)

    assert text.startswith("[TABLE] Table 1: Revenue by region")
    assert "Section: 1 Results" in text
    assert "Columns: Region, Q1" in text     # headers repeated as prose
    assert "Dimensions: 2 rows x 2 columns" in text
    assert "| North | 120 |" in text


def test_image_index_text_is_empty_when_nothing_searchable_was_produced():
    """A figure with no description, caption or context can only ever be a
    false positive in the index, so it must be droppable."""
    assert build_image_index_text(DocumentNode(node_type=NodeType.IMAGE, page_number=3)) == ""


def test_image_index_text_falls_back_to_surrounding_prose():
    node = DocumentNode(
        node_type=NodeType.IMAGE, page_number=1,
        surrounding_text="The pipeline ingests documents and indexes them.",
    )
    assert "pipeline ingests" in build_image_index_text(node)


# ─── Node store & relationship queries ───────────────────────────────────────

@pytest.fixture()
def store(tmp_path):
    return MetadataStore(str(tmp_path / "meta.db"))


def _node(chunk_id, node_type=NodeType.TEXT, **kwargs):
    return Chunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1",
        page_number=1, text=kwargs.pop("text", f"text {chunk_id}"),
        node_type=node_type, **kwargs,
    )


def test_nodes_round_trip_every_multimodal_field(store):
    node = _node(
        "n1", NodeType.IMAGE, node_index=7, section_path="1 > 1.1",
        caption="Figure 1: Trend", asset_path="/assets/n1.png", bbox=[1.0, 2.0, 3.0, 4.0],
    )
    store.add_nodes([node])

    (loaded,) = store.get_nodes(["n1"])
    assert loaded.node_type == NodeType.IMAGE
    assert loaded.node_index == 7
    assert loaded.section_path == "1 > 1.1"
    assert loaded.caption == "Figure 1: Trend"
    assert loaded.asset_path == "/assets/n1.png"
    assert loaded.bbox == [1.0, 2.0, 3.0, 4.0]


def test_add_nodes_is_idempotent(store):
    store.add_nodes([_node("n1", caption="first")])
    store.add_nodes([_node("n1", caption="second")])
    (loaded,) = store.get_nodes(["n1"])
    assert loaded.caption == "second"


def test_get_nodes_preserves_the_requested_order(store):
    store.add_nodes([_node("a"), _node("b"), _node("c")])
    assert [n.chunk_id for n in store.get_nodes(["c", "a"])] == ["c", "a"]


def test_list_nodes_filters_by_modality_and_orders_by_reading_position(store):
    store.add_nodes([
        _node("t1", NodeType.TEXT, node_index=2),
        _node("img", NodeType.IMAGE, node_index=0),
        _node("tbl", NodeType.TABLE, node_index=1),
    ])
    assert [n.chunk_id for n in store.list_nodes(document_id="doc_1")] == ["img", "tbl", "t1"]
    assert [n.chunk_id for n in store.list_nodes(node_types=[NodeType.TABLE])] == ["tbl"]


def test_count_nodes_by_type_reports_the_modality_inventory(store):
    store.add_nodes([
        _node("a"), _node("b"), _node("t", NodeType.TABLE), _node("i", NodeType.IMAGE),
    ])
    assert store.count_nodes_by_type() == {"text": 2, "table": 1, "image": 1}


def test_neighbors_traverses_edges_in_both_directions(store):
    store.add_nodes([_node("caption"), _node("table", NodeType.TABLE)])
    store.add_relations([("caption", "table", "caption_of", 1.0, "doc_1")])

    # From the caption to the table (the stored direction)...
    assert [n.chunk_id for n, _, _ in store.neighbors(["caption"])] == ["table"]
    # ...and back, so retrieving the table also surfaces its caption.
    assert [n.chunk_id for n, _, _ in store.neighbors(["table"])] == ["caption"]


def test_neighbors_orders_by_edge_weight_and_reports_the_edge(store):
    store.add_nodes([_node("src"), _node("weak"), _node("strong")])
    store.add_relations([
        ("src", "weak", "next", 0.3, "doc_1"),
        ("src", "strong", "caption_of", 1.0, "doc_1"),
    ])
    neighbours = store.neighbors(["src"])
    assert [n.chunk_id for n, _, _ in neighbours] == ["strong", "weak"]
    assert neighbours[0][1] == "caption_of"
    assert neighbours[0][2] == "src"


def test_neighbors_filters_by_relation_type_and_excludes_seeds(store):
    store.add_nodes([_node("src"), _node("a"), _node("b")])
    store.add_relations([
        ("src", "a", "caption_of", 1.0, "doc_1"),
        ("src", "b", "next", 0.3, "doc_1"),
    ])
    assert [n.chunk_id for n, _, _ in store.neighbors(["src"], rel_types=["caption_of"])] == ["a"]
    # The seed itself is never returned as its own neighbour.
    assert "src" not in {n.chunk_id for n, _, _ in store.neighbors(["src"])}


def test_neighbors_respects_the_budget(store):
    store.add_nodes([_node("src")] + [_node(f"n{i}") for i in range(10)])
    store.add_relations([(f"src", f"n{i}", "next", 0.3, "doc_1") for i in range(10)])
    assert len(store.neighbors(["src"], limit=3)) == 3


def test_sparse_search_hydrates_modality_and_filters_by_it(store):
    store.create_collection(Collection(id="col_1", name="c"))
    nodes = [
        _node("t1", NodeType.TEXT, text="revenue grew across every region"),
        _node("tbl", NodeType.TABLE, text="[TABLE] revenue by region"),
    ]
    store.add_nodes(nodes)
    store.add_chunks_to_fts(nodes)

    hits = store.search_fts("revenue", "col_1")
    assert {h.node_type for h in hits} == {NodeType.TEXT, NodeType.TABLE}
    assert all(h.retrieved_via == "sparse" for h in hits)

    tables = store.search_fts("revenue", "col_1", node_types=[NodeType.TABLE])
    assert [h.chunk_id for h in tables] == ["tbl"]


def test_sparse_search_keeps_pre_multimodal_rows_visible(store):
    """Rows indexed before multimodal support have no node record; a LEFT join
    plus the IS NULL branch keeps them findable and typed as text."""
    store.create_collection(Collection(id="col_1", name="c"))
    store.add_chunks_to_fts([_node("legacy", text="legacy revenue content")])

    hits = store.search_fts("revenue", "col_1", node_types=[NodeType.TEXT])
    assert [h.chunk_id for h in hits] == ["legacy"]
    assert hits[0].node_type == NodeType.TEXT


def test_deleting_a_document_cascades_to_its_nodes_and_edges(store):
    store.create_collection(Collection(id="col_1", name="c"))
    store.create_document(Document(
        id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.READY,
    ))
    store.add_nodes([_node("a"), _node("b")])
    store.add_relations([("a", "b", "next", 0.3, "doc_1")])

    assert store.delete_document("doc_1")
    assert store.get_nodes(["a", "b"]) == []
    assert store.neighbors(["a"]) == []


def test_deleting_a_collection_cascades_to_its_nodes_and_edges(store):
    store.create_collection(Collection(id="col_1", name="c"))
    store.create_document(Document(
        id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.READY,
    ))
    store.add_nodes([_node("a"), _node("b")])
    store.add_relations([("a", "b", "next", 0.3, "doc_1")])

    assert store.delete_collection("col_1")
    assert store.get_nodes(["a", "b"]) == []
    assert store.neighbors(["a"]) == []


def test_document_modality_counts_persist(store):
    store.create_collection(Collection(id="col_1", name="c"))
    store.create_document(Document(
        id="doc_1", collection_id="col_1", filename="f.pdf", status=DocumentStatus.PROCESSING,
    ))
    store.update_document_status(
        "doc_1", DocumentStatus.READY, page_count=2, chunk_count=5,
        modality_counts={"text": 3, "table": 1, "image": 1},
    )
    document = store.get_document("doc_1")
    assert (document.text_count, document.table_count, document.image_count) == (3, 1, 1)


# ─── Multimodal generation ───────────────────────────────────────────────────

_GEN_SETTINGS = SimpleNamespace(
    generation_temperature=0.1, multimodal_enabled=True,
    multimodal_generation_enabled=True, max_images_in_context=2,
)


class _CapturingLLM:
    def __init__(self):
        self.messages = None

    def __call__(self, messages, temperature=0.2, max_tokens=800, model=None):
        self.messages = messages
        return "an answer [1]"


class _StubAssets(AssetStore):
    def __init__(self, data=b"PNGDATA"):
        self._data = data

    def read(self, asset_path):
        return self._data


def _retrieved(chunk_id, node_type, **kwargs):
    return RetrievedChunk(
        chunk_id=chunk_id, document_id="doc_1", collection_id="col_1", page_number=3,
        text=kwargs.pop("text", "body"), node_type=node_type, score=0.9, **kwargs,
    )


def test_generation_sends_the_full_table_markdown_not_the_indexed_blob(monkeypatch):
    llm = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", llm
    )
    chunk = _retrieved(
        "c1", NodeType.TABLE,
        text="[TABLE] Table 1 ... Columns: Region, Q1 ... (indexed blob)",
        table_markdown="| Region | Q1 |\n| --- | --- |\n| North | 120 |",
        caption="Table 1: Revenue",
    )
    GenerationService(settings=_GEN_SETTINGS, asset_store=_StubAssets()).generate("q", [chunk])

    prompt = llm.messages[1]["content"]
    assert "| North | 120 |" in prompt
    assert "(indexed blob)" not in prompt


def test_generation_attaches_image_bytes_for_retrieved_figures(monkeypatch):
    llm = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", llm
    )
    chunk = _retrieved(
        "c1", NodeType.IMAGE, text="[FIGURE] a line chart",
        asset_path="/assets/c1.png", caption="Figure 1: Trend",
    )
    GenerationService(settings=_GEN_SETTINGS, asset_store=_StubAssets()).generate("q", [chunk])

    parts = llm.messages[1]["content"]
    assert isinstance(parts, list)
    image_parts = [p for p in parts if p.get("type") == "image_url"]
    assert len(image_parts) == 1
    assert image_parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    # The image must be labelled with the block it belongs to.
    assert any("context block [1]" in p.get("text", "") for p in parts)


def test_generation_respects_the_image_budget(monkeypatch):
    llm = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", llm
    )
    chunks = [
        _retrieved(f"c{i}", NodeType.IMAGE, asset_path=f"/assets/c{i}.png")
        for i in range(5)
    ]
    GenerationService(settings=_GEN_SETTINGS, asset_store=_StubAssets()).generate("q", chunks)

    parts = llm.messages[1]["content"]
    assert len([p for p in parts if p.get("type") == "image_url"]) == 2  # the cap
    # Every figure still appears as a citable text block.
    assert "[5]" in parts[-1]["text"]


def test_generation_degrades_to_text_when_the_asset_file_is_gone(monkeypatch):
    llm = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", llm
    )

    class _MissingAssets(AssetStore):
        def __init__(self):
            pass

        def read(self, asset_path):
            return None

    chunk = _retrieved(
        "c1", NodeType.IMAGE, text="[FIGURE] a line chart", asset_path="/gone.png",
    )
    answer, sources, _ = GenerationService(
        settings=_GEN_SETTINGS, asset_store=_MissingAssets(),
    ).generate("q", [chunk])

    assert isinstance(llm.messages[1]["content"], str)   # no multimodal parts
    assert "a line chart" in llm.messages[1]["content"]  # description still used
    assert answer == "an answer [1]"


def test_generation_adds_multimodal_rules_only_when_context_has_them(monkeypatch):
    llm = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", llm
    )
    service = GenerationService(settings=_GEN_SETTINGS, asset_store=_StubAssets())

    service.generate("q", [_retrieved("c1", NodeType.TEXT)])
    assert "WORKING WITH TABLES AND FIGURES" not in llm.messages[0]["content"]

    service.generate("q", [_retrieved("c2", NodeType.TABLE, table_markdown="| a |")])
    assert "WORKING WITH TABLES AND FIGURES" in llm.messages[0]["content"]


def test_generation_labels_graph_attached_blocks_as_context(monkeypatch):
    llm = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", llm
    )
    chunk = _retrieved("c1", NodeType.TEXT, retrieved_via="graph")
    chunk.graph_rel_type = "caption_of"
    GenerationService(settings=_GEN_SETTINGS, asset_store=_StubAssets()).generate("q", [chunk])

    assert "context_for_block(rel=caption_of)" in llm.messages[1]["content"]


def test_source_attribution_carries_the_asset_url_and_table_markdown(monkeypatch):
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", _CapturingLLM()
    )
    service = GenerationService(settings=_GEN_SETTINGS, asset_store=_StubAssets())

    _, sources, _ = service.generate("q", [
        _retrieved("img", NodeType.IMAGE, asset_path="/a.png", caption="Figure 1"),
        _retrieved("tbl", NodeType.TABLE, table_markdown="| a |\n| --- |"),
        _retrieved("txt", NodeType.TEXT),
    ])

    assert sources[0].asset_url == "/api/assets/img"
    assert sources[0].node_type == NodeType.IMAGE
    assert sources[1].table_markdown == "| a |\n| --- |"
    assert sources[2].asset_url is None


def test_image_source_without_a_stored_asset_gets_no_url(monkeypatch):
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", _CapturingLLM()
    )
    _, sources, _ = GenerationService(
        settings=_GEN_SETTINGS, asset_store=_StubAssets(),
    ).generate("q", [_retrieved("img", NodeType.IMAGE, asset_path=None)])
    assert sources[0].asset_url is None


def test_multimodal_generation_can_be_switched_off(monkeypatch):
    llm = _CapturingLLM()
    monkeypatch.setattr(
        "app.services.generation.generation_service.chat_completion", llm
    )
    settings = SimpleNamespace(
        generation_temperature=0.1, multimodal_enabled=True,
        multimodal_generation_enabled=False, max_images_in_context=3,
    )
    GenerationService(settings=settings, asset_store=_StubAssets()).generate(
        "q", [_retrieved("c1", NodeType.IMAGE, asset_path="/a.png")],
    )
    assert isinstance(llm.messages[1]["content"], str)


# ─── Asset store ─────────────────────────────────────────────────────────────

def test_asset_store_saves_reads_and_deletes_per_document(tmp_path):
    assets = AssetStore(str(tmp_path))
    path = assets.save("doc_1", "node_1", b"PNGDATA", "png")

    assert assets.read(path) == b"PNGDATA"
    assert assets.resolve(path) is not None

    assets.delete_document("doc_1")
    assert assets.read(path) is None
    assert assets.resolve(path) is None


def test_asset_store_refuses_paths_outside_its_root(tmp_path):
    """Stored paths come from our own DB, but an endpoint that opens a file
    from a stored string is exactly the shape of a traversal bug."""
    assets = AssetStore(str(tmp_path / "assets"))
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"nope")

    assert assets.resolve(str(outside)) is None
    assert assets.resolve("") is None


def test_asset_store_delete_is_safe_when_nothing_was_stored(tmp_path):
    AssetStore(str(tmp_path)).delete_document("never_ingested")  # must not raise


# ─── display_text: one definition shared by generation and summarization ─────

def test_display_text_prefers_clean_table_markdown_over_the_indexed_blob():
    chunk = _node(
        "t", NodeType.TABLE,
        text="[TABLE] Table 1 ... Dimensions: 2 rows ... Columns: a, b ... (blob)",
        table_markdown="| a | b |\n| --- | --- |",
    )
    assert chunk.display_text == "| a | b |\n| --- | --- |"


def test_display_text_falls_back_to_text_for_other_modalities():
    assert _node("x", NodeType.TEXT, text="prose").display_text == "prose"
    assert _node("i", NodeType.IMAGE, text="[FIGURE] a chart").display_text == "[FIGURE] a chart"
    # A table with no stored markdown has nothing better to offer.
    assert _node("t", NodeType.TABLE, text="fallback").display_text == "fallback"


# ─── Multimodal summarization ────────────────────────────────────────────────

_SUMMARIZE_SETTINGS = SimpleNamespace(
    summarize_batch_chars=100_000, summarize_max_concurrency=1,
    summarize_map_max_tokens=900, summarize_reduce_max_tokens=1200,
)


def test_summarization_reads_tables_as_markdown_and_labels_modalities():
    from app.services.summarization.summarization_service import SummarizationService

    seen = {}

    def _complete(system, user, max_tokens):
        seen["user"] = user
        return "a summary"

    chunks = [
        _node("t1", NodeType.TEXT, text="Intro prose.", node_index=0),
        _node(
            "tbl", NodeType.TABLE, node_index=1, caption="Table 1: Revenue",
            text="[TABLE] search blob with Dimensions and Columns boilerplate",
            table_markdown="| Region | Q1 |\n| --- | --- |\n| North | 120 |",
        ),
        _node(
            "img", NodeType.IMAGE, node_index=2, caption="Figure 1: Trend",
            text="[FIGURE] a line chart of revenue",
        ),
    ]
    SummarizationService(settings=_SUMMARIZE_SETTINGS, complete_fn=_complete).summarize(chunks)

    prompt = seen["user"]
    assert "| North | 120 |" in prompt              # clean markdown, not the blob
    assert "search blob" not in prompt
    assert "[Table 1: Revenue]" in prompt           # modality labelled
    assert "[Figure 1: Trend]" in prompt


def test_summarization_orders_by_reading_position_within_a_page():
    from app.services.summarization.summarization_service import SummarizationService

    seen = {}

    def _complete(system, user, max_tokens):
        seen["user"] = user
        return "s"

    # Deliberately supplied out of order; all on page 1.
    chunks = [
        _node("c", NodeType.TEXT, text="THIRD", node_index=2),
        _node("a", NodeType.TEXT, text="FIRST", node_index=0),
        _node("b", NodeType.TEXT, text="SECOND", node_index=1),
    ]
    SummarizationService(settings=_SUMMARIZE_SETTINGS, complete_fn=_complete).summarize(chunks)

    prompt = seen["user"]
    assert prompt.index("FIRST") < prompt.index("SECOND") < prompt.index("THIRD")
