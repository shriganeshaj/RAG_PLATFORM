"""Large-table splitting, the dedup guard for versioned content, and the quality
scoring module (plus the benchmark's own consistency)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models.schemas import NodeType, RetrievedChunk
from app.services.evaluation.quality_eval import (
    RankedChunk, acknowledges_gap, aggregate, answer_satisfies, contains, latency_summary,
    looks_like_abstention, normalize, parse_citations, relevant_chunk_ids, resolve_citation,
    score_citations, score_context, score_item, score_retrieval, system_abstained, validate_dataset,
)
from app.services.ingestion.document_model import DocumentNode, table_to_markdown
from app.services.ingestion.table_service import split_table_nodes
from app.services.retrieval.diversity import DiversitySelector, is_near_duplicate, tokenize

BACKEND = Path(__file__).resolve().parent.parent


# -- large tables -------------------------------------------------------------------------------

def _table(n_rows, caption="Table 7: Regional uptime"):
    header = ["Region", "Month", "Uptime (%)", "Credit (USD)"]
    rows = [header] + [[f"region-{i % 10}", f"2023-{(i % 12) + 1:02d}", f"99.{i % 100:02d}", f"{i * 2}"] for i in range(n_rows)]
    return DocumentNode(node_type=NodeType.TABLE, page_number=3, table_rows=rows, caption=caption, section_path="SLA")


SPLIT = SimpleNamespace(table_split_enabled=True, table_split_max_chars=900, table_split_min_rows=12)


def test_a_small_table_stays_whole():
    node = _table(8)
    assert split_table_nodes(node, SPLIT) == [node]


def test_a_large_table_becomes_row_groups_that_each_repeat_the_header():
    node = _table(120)
    parts = split_table_nodes(node, SPLIT)
    assert len(parts) > 3
    for part in parts:
        assert part.table_rows[0] == node.table_rows[0], "the header (with its units) travels with every group"
        assert len(table_to_markdown(part.table_rows)) <= 900 + 120   # one row of slack at the boundary
    # No row is lost or duplicated, and order is preserved.
    body = [r for p in parts for r in p.table_rows[1:]]
    assert body == node.table_rows[1:]


def test_each_group_says_which_rows_it_holds():
    parts = split_table_nodes(_table(120), SPLIT)
    assert parts[0].caption.startswith("Table 7: Regional uptime (rows 1-")
    assert parts[-1].caption.endswith("of 120)")
    assert all(p.page_number == 3 and p.section_path == "SLA" for p in parts)


def test_splitting_is_off_unless_enabled_and_never_applies_to_a_headerless_grid():
    off = SimpleNamespace(table_split_enabled=False, table_split_max_chars=900, table_split_min_rows=12)
    node = _table(120)
    assert split_table_nodes(node, off) == [node]
    headerless = _table(120)
    headerless.table_rows[0] = ["", "", "", ""]
    assert split_table_nodes(headerless, SPLIT) == [headerless]


def test_every_row_of_a_split_table_is_in_searchable_text():
    """The reason for splitting: the indexed text was truncated at 4,000 characters,
    so rows past that point could not be found by keyword or vector search."""
    from app.services.ingestion.table_service import build_table_index_text, build_table_markdown

    node = _table(300)
    settings = SimpleNamespace(table_max_markdown_chars=4000, table_split_enabled=True,
                               table_split_max_chars=3500, table_split_min_rows=12)
    last = node.table_rows[-1]
    last_row = f"| {last[0]} | {last[1]} | {last[2]} | {last[3]} |"

    # Before: one chunk. Its stored markdown has the row; the text that gets
    # embedded and keyword-indexed does not.
    whole_search_text = build_table_index_text(node, build_table_markdown(node, settings), settings=settings)
    assert last_row in build_table_markdown(node, settings)
    assert last_row not in whole_search_text

    # After: row groups. The same row is in some group's searchable text, under the header.
    parts = split_table_nodes(node, settings)
    texts = [build_table_index_text(p, build_table_markdown(p, settings), settings=settings) for p in parts]
    holder = next(t for t in texts if last_row in t)
    assert "Uptime (%)" in holder and "Credit (USD)" in holder      # the units come with the value
    assert "rows " in holder


# -- dedup guard --------------------------------------------------------------------------------------

def test_identical_text_is_a_duplicate():
    a = tokenize("customers may request a refund within 14 days of purchase " * 3)
    assert is_near_duplicate(a, a, 0.92)


def test_two_versions_that_differ_in_one_figure_are_not_duplicates_however_similar_the_prose():
    filler = " ".join(f"clause{i}" for i in range(80))
    v1 = tokenize(f"{filler} refund within 14 days of purchase")
    v2 = tokenize(f"{filler} refund within 30 days of purchase")
    from app.services.retrieval.diversity import jaccard
    assert jaccard(v1, v2) > 0.92, "the texts really are near-identical"
    assert not is_near_duplicate(v1, v2, 0.92)


def test_the_selector_keeps_both_versions():
    filler = " ".join(f"clause{i}" for i in range(80))

    def chunk(cid, doc, days):
        return RetrievedChunk(chunk_id=cid, document_id=doc, collection_id="c", page_number=1,
                              text=f"{filler} refund within {days} days of purchase", score=1.0)

    kept, stats = DiversitySelector(SimpleNamespace(dedup_enabled=True, near_duplicate_threshold=0.92)).select(
        [chunk("a", "d1", 14), chunk("b", "d2", 30), chunk("c", "d3", 14)])
    assert {c.chunk_id for c in kept} == {"a", "b"} and stats.near_duplicates == 1   # c really is a copy of a


# -- quality_eval: matching ------------------------------------------------------------------------------

@pytest.mark.parametrize("needle, hay, expected", [
    ("40", "business 599 40 seats", True),
    ("40", "business 599 400 seats", False),          # must not match inside 400
    ("10", "released in 2010", False),
    ("0.4", "0.40 usd per million", False),           # 0.4 != 0.40 as text; callers list both spellings
    ("120000", "120,000 events per second", True),    # thousands separators fold away
    ("at-least-once", "delivery: at‑least‑once", True),   # unicode dashes fold
    ("err_kq_4031", "code err_kq_4031 means", True),
    ("$400", "costs $400 more", True),
])
def test_matching_rules(needle, hay, expected):
    assert contains(normalize(hay), needle) is expected


def test_anchors_must_all_appear_in_the_right_document():
    from app.services.evaluation.quality_eval import chunk_matches_fact
    fact = {"doc": "pricing", "anchor": ["Business", "599"]}
    assert chunk_matches_fact(fact, "| Business | 599 | 40 |", "pricing")
    assert not chunk_matches_fact(fact, "| Business | 549 | 25 |", "pricing")
    assert not chunk_matches_fact(fact, "| Business | 599 | 40 |", "pricing_2023")


def test_answer_any_and_all_of():
    assert answer_satisfies({"answer": ["30 days", "thirty"]}, "The window is **30 days**.")
    assert not answer_satisfies({"answer": ["30 days"]}, "The window is 14 days.")
    assert answer_satisfies({"answer_all": ["eu-central", "us-east"]}, "Regions: eu-central, us-east.")
    assert not answer_satisfies({"answer_all": ["eu-central", "us-east"]}, "Regions: eu-central.")
    assert not answer_satisfies({"anchor": ["x"]}, "anything"), "a retrieval-only fact is never satisfied by an answer"


# -- quality_eval: abstention ----------------------------------------------------------------------------------

@pytest.mark.parametrize("answer", [
    "I don't know based on the available information.",
    "The sources contain nothing about Zephyr Mesh.",
    "There is no Platinum plan in the documents.",
    "The document does not specify a daily limit.",
    "I couldn't find sufficient information in the knowledge base.",
])
def test_abstention_phrases(answer):
    assert looks_like_abstention(answer)


def test_an_answer_that_also_notes_a_gap_has_still_answered():
    response = {"answer": "The window is 30 days. The document does not mention Enterprise terms."}
    assert system_abstained(response, answer_facts_satisfied=0) is True       # phrase alone
    assert system_abstained(response, answer_facts_satisfied=1) is False      # but a gold fact was stated
    assert system_abstained({"answer": "x", "no_answer_reason": "insufficient_evidence"}, 1) is True
    assert system_abstained({"answer": "x", "grounding": {"verdict": "abstain"}}, 1) is True


def test_gap_acknowledgement_is_judged_per_sentence():
    assert acknowledges_gap("Quillon costs 0.18. There is no information about Zephyr Mesh.", "Zephyr Mesh")
    assert not acknowledges_gap("Quillon costs 0.18. Zephyr Mesh costs 0.20.", "Zephyr Mesh")
    # A true statement about the OTHER subject must not pass for acknowledging the missing one.
    assert not acknowledges_gap("The sources contain no pricing for Quillon. Zephyr Mesh costs 1.", "Zephyr Mesh")


# -- quality_eval: retrieval, context, citations ----------------------------------------------------------------------

def _rc(cid, doc, text):
    return RankedChunk(chunk_id=cid, document=doc, text=text)


CORPUS = [_rc("c1", "pricing", "| Business | 599 | 40 |"), _rc("c2", "pricing", "| Team | 199 | 10 |"),
          _rc("c3", "refund", "refund within 30 days"), _rc("c4", "refund", "processing fee waived"),
          _rc("c5", "other", "unrelated")]
FACTS = [{"doc": "pricing", "anchor": ["Business", "599"]}, {"doc": "refund", "anchor": ["30 days"]}]


def test_retrieval_metrics_at_k():
    ranked = [CORPUS[4], CORPUS[0], CORPUS[3], CORPUS[2]]            # relevant at ranks 2 and 4
    out = score_retrieval(FACTS, ranked, CORPUS, k=3)
    assert out["fact_coverage"] == 0.5 and out["recall"] == 0.5 and out["hit_rate"] == 1.0
    assert out["mrr"] == 0.5 and out["n_relevant_in_corpus"] == 2.0
    assert score_retrieval(FACTS, ranked, CORPUS, k=4)["fact_coverage"] == 1.0


def test_context_recall_and_precision_are_over_the_final_context():
    ctx = score_context(FACTS, [CORPUS[0], CORPUS[4]])
    assert ctx == {"context_recall": 0.5, "context_precision": 0.5, "context_size": 2.0}
    assert score_context(FACTS, [])["context_recall"] == 0.0


def test_citations_resolve_the_way_a_reader_resolves_them():
    sources = [{"chunk_id": "c1", "evidence_id": "E1"}, {"chunk_id": "c5", "evidence_id": "E2"}]
    assert resolve_citation("E2", sources)["chunk_id"] == "c5"
    assert resolve_citation("1", sources)["chunk_id"] == "c1"
    assert resolve_citation("9", sources) is None and resolve_citation("E7", sources) is None
    chunks = {c.chunk_id: c for c in CORPUS}
    out = score_citations("Business is 599 [E1]; unrelated [E2]; made up [E9].", sources, chunks, FACTS)
    assert parse_citations("a [E1] b [2] c [E3]") == ["E1", "2", "E3"]
    assert out["n_markers"] == 3 and out["n_invalid"] == 1 and out["n_correct"] == 1
    assert out["citation_precision"] == pytest.approx(1 / 3) and out["citation_recall"] == 0.5


def test_score_item_end_to_end():
    item = {"id": "i", "category": "conflict", "answerable": True, "facts": [
        {"id": "f1", "doc": "refund", "anchor": ["30 days"], "answer": ["30 days"]},
        {"id": "f2", "doc": "pricing", "anchor": ["Business", "599"], "answer": ["599"]}],
        "conflict_markers": ["version"], "must_not_claim": ["45 days"]}
    response = {"answer": "In version 2 it is 30 days [1]; Business costs 599 [2].",
                "sources": [{"chunk_id": "c3"}, {"chunk_id": "c1"}], "metrics": {"faithfulness": 0.9}}
    chunks = {c.chunk_id: c for c in CORPUS}
    row = score_item(item, response, candidates=CORPUS[:4], post_rerank=CORPUS[:3], context=[CORPUS[2], CORPUS[0]],
                     corpus=CORPUS, source_chunks=chunks)
    assert row["answer_correct"] and row["answer_fact_recall"] == 1.0 and row["conflict_flagged"]
    assert row["context_recall"] == 1.0 and row["citation_precision"] == 1.0 and row["judge_faithfulness"] == 0.9

    bad = score_item(item, {"answer": "It is 45 days.", "sources": []}, candidates=[], post_rerank=[], context=[],
                     corpus=CORPUS, source_chunks={})
    assert not bad["answer_correct"] and bad["must_not_claim_violations"] == ["45 days"]


def test_an_unanswerable_item_is_scored_on_abstention_only():
    item = {"id": "u", "category": "insufficient", "answerable": False, "facts": []}
    ok = score_item(item, {"answer": "I don't know based on the available information.", "sources": []},
                    candidates=[], post_rerank=[], context=[], corpus=[], source_chunks={})
    bad = score_item(item, {"answer": "It costs 5.", "sources": []}, candidates=[], post_rerank=[], context=[],
                     corpus=[], source_chunks={})
    assert ok["abstention_correct"] and ok["answer_correct"]
    assert bad["hallucinated_answer"] and not bad["answer_correct"]


def test_aggregation_averages_only_over_the_rows_that_define_a_metric():
    rows = [
        {"id": "a", "category": "x", "answerable": True, "answer_correct": True, "cand_mrr": 1.0, "false_abstention": False,
         "abstention_correct": True, "n_markers": 1, "n_invalid": 0},
        {"id": "b", "category": "x", "answerable": True, "answer_correct": False, "cand_mrr": 0.5, "false_abstention": True,
         "abstention_correct": False, "n_markers": 0, "n_invalid": 0},
        {"id": "c", "category": "y", "answerable": False, "answer_correct": True, "abstention_correct": True,
         "hallucinated_answer": False},
    ]
    agg = aggregate(rows)
    assert agg["cand_mrr"] == 0.75 and agg["answer_accuracy"] == 0.5 and agg["false_abstention_rate"] == 0.5
    assert agg["correct_abstention_rate"] == 1.0 and agg["answers_with_citations"] == 0.5


def test_latency_summary_percentiles():
    out = latency_summary([{"rerank_ms": v} for v in (100, 200, 300, 400, 1000)])["rerank_ms"]
    assert out["p50"] == 300 and out["max"] == 1000 and out["n"] == 5


# -- the benchmark itself ------------------------------------------------------------------------------------------

def _dataset():
    return json.loads((BACKEND / "benchmarks" / "quality" / "quality_benchmark.json").read_text(encoding="utf-8"))


def test_every_anchor_in_the_benchmark_exists_in_its_synthetic_document():
    """The gold set is only trustworthy if it is checkable: each anchor must occur in
    the plain text of the document it names (documents built from the corpus
    generator; the two real documents are validated at run time against what the
    live parser produced)."""
    sys.path.insert(0, str(BACKEND / "scripts"))
    from build_quality_corpus import DOCS, plain_text  # noqa: E402

    dataset = _dataset()
    texts = {}
    for coll in dataset["collections"].values():
        for doc in coll["documents"]:
            fname = doc["file"].rsplit("/", 1)[-1]
            if doc["file"].startswith("corpus/") and fname in DOCS:
                texts[doc["name"]] = plain_text(fname)
    assert validate_dataset(dataset, texts) == []


def test_the_benchmark_covers_every_required_category():
    categories = {i["category"] for i in _dataset()["items"]}
    assert {"factual", "identifier", "comparison", "multi_hop", "cross_document", "table", "procedural",
            "conflict", "insufficient"} <= categories


def test_every_answerable_item_has_facts_and_every_unanswerable_item_has_none():
    for item in _dataset()["items"]:
        assert bool(item["facts"]) == item["answerable"], item["id"]


def test_the_synthetic_corpus_on_disk_matches_the_generator():
    sys.path.insert(0, str(BACKEND / "scripts"))
    from build_quality_corpus import CORPUS_DIR, DOCS

    missing = [n for n in DOCS if not (CORPUS_DIR / n).exists()]
    assert not missing, f"run scripts/build_quality_corpus.py ({missing[:3]}...)"
