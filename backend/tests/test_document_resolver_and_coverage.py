"""Which documents a question names / which are versions of each other, and the
coverage guarantee that keeps every required piece of a complex question alive
through reranking."""
from __future__ import annotations

import pytest

from app.models.schemas import RetrievedChunk
from app.services.retrieval.coverage import select_with_coverage
from app.services.retrieval.document_resolver import DocumentResolver, family_key


# -- family keys -----------------------------------------------------------------

@pytest.mark.parametrize("a, b", [
    ("kestrel_refund_policy_v1.docx", "kestrel_refund_policy_v2.docx"),
    ("kestrel_pricing_2023.docx", "kestrel_pricing_2024.docx"),
    ("Annual Report 2022.pdf", "Annual Report 2023.pdf"),
    ("contract_final.pdf", "contract_draft.pdf"),
    ("spec-1.0.pdf", "spec-2.1.pdf"),
])
def test_versions_of_one_document_share_a_family(a, b):
    assert family_key(a) == family_key(b) != ""


def test_different_documents_do_not_share_a_family():
    assert family_key("kestrel_refund_policy_v1.docx") != family_key("kestrel_pricing_2024.docx")
    assert family_key("quillon_stream_datasheet.pdf") != family_key("vessel_batch_datasheet.pdf")


# -- resolution ---------------------------------------------------------------------

class _Store:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def document_labels(self, collection_id, document_ids=None):
        self.calls += 1
        rows = self.rows
        if document_ids is not None:
            rows = [r for r in rows if r["id"] in set(document_ids)]
        return [dict(r) for r in rows]


def _corpus():
    def doc(i, name, head):
        return {"id": i, "filename": name, "head": head}
    return _Store([
        doc("r1", "kestrel_refund_policy_v1.docx", "Kestrel Analytics Refund Policy - Version 1.0 Policy code: POL-RF-2023-07 effective 1 January 2023"),
        doc("r2", "kestrel_refund_policy_v2.docx", "Kestrel Analytics Refund Policy - Version 2.0 Policy code: POL-RF-2024-03 supersedes POL-RF-2023-07 effective 1 March 2024"),
        doc("p3", "kestrel_pricing_2023.docx", "Kestrel Analytics Pricing and Plan Limits (2023) This sheet lists the 2023 list prices"),
        doc("p4", "kestrel_pricing_2024.docx", "Kestrel Analytics Pricing and Plan Limits (2024) This sheet lists the 2024 list prices"),
        doc("q", "quillon_stream_datasheet.pdf", "Quillon Stream Datasheet Quillon Stream is Kestrel's real-time event pipeline"),
        doc("v", "vessel_batch_datasheet.pdf", "Vessel Batch Datasheet Vessel Batch is Kestrel's scheduled bulk-processing product"),
        doc("h", "harbor_sync_datasheet.pdf", "Harbor Sync Datasheet connector service"),
    ])


def test_a_named_product_resolves_to_its_datasheet():
    res = DocumentResolver(_corpus()).resolve("What delivery guarantee does Quillon Stream provide?", "c")
    assert res.named == ["q"]


def test_two_named_products_resolve_to_both_datasheets():
    res = DocumentResolver(_corpus()).resolve("Which regions are supported by both Quillon Stream and Vessel Batch?", "c")
    assert set(res.named) == {"q", "v"}


def test_a_year_pins_one_version_and_leaves_its_sibling_alone():
    res = DocumentResolver(_corpus()).resolve("In the 2024 pricing sheet, how many seats does Business include?", "c")
    assert res.named == ["p4"] and res.pinned == ["p4"]
    assert res.siblings == {}, "asking about 2024 must not drag the 2023 numbers into the context"


def test_a_version_number_pins_that_version():
    res = DocumentResolver(_corpus()).resolve("Under Version 1.0 of the refund policy, what is the window?", "c")
    assert res.pinned == ["r1"]


def test_a_policy_code_pins_the_document_that_carries_it():
    res = DocumentResolver(_corpus()).resolve("What does policy POL-RF-2024-03 change?", "c")
    assert "r2" in res.named


def test_an_unversioned_question_about_a_family_names_every_version():
    """The conflicting-evidence case: nothing in the question picks a version."""
    res = DocumentResolver(_corpus()).resolve("What is the refund window for a standard paid plan?", "c")
    assert set(res.named) >= {"r1", "r2"}
    assert res.pinned == []
    assert set(res.siblings["r1"]) == {"r2"} and set(res.siblings["r2"]) == {"r1"}


def test_siblings_of_a_retrieved_document_are_its_other_versions():
    resolver = DocumentResolver(_corpus())
    assert resolver.siblings_of(["r1"], "c", query="Can a customer request a refund by email?") == {"r1": ["r2"]}
    # ...but not when the question has already chosen a version.
    assert resolver.siblings_of(["r1"], "c", query="Under version 1.0 can a customer email?") == {}
    # Documents with no other versions have none.
    assert resolver.siblings_of(["q"], "c", query="anything") == {}


def test_small_collections_are_not_resolved():
    store = _Store(_corpus().rows[:2])
    assert DocumentResolver(store).resolve("refund policy", "c").named == []


def test_labels_are_cached_per_scope():
    store = _corpus()
    resolver = DocumentResolver(store)
    resolver.resolve("quillon", "c")
    resolver.resolve("vessel", "c")
    assert store.calls == 1
    resolver.resolve("quillon", "c", allowed_document_ids={"q", "v", "h"})  # a different scope is a different entry
    assert store.calls == 2


def test_resolution_respects_the_authorized_document_set():
    res = DocumentResolver(_corpus()).resolve("refund policy", "c", allowed_document_ids={"q", "v", "h"})
    assert not set(res.named) & {"r1", "r2"}, "a document the caller may not read cannot even be named"


def test_a_store_without_labels_resolves_nothing():
    assert DocumentResolver(object()).resolve("anything", "c").named == []


# -- coverage ---------------------------------------------------------------------------

def _chunk(cid, score, subs=(), via="search", parent=None):
    return RetrievedChunk(
        chunk_id=cid, document_id=f"d_{cid}", collection_id="c", page_number=1, text=f"text {cid}",
        score=score, subqueries=list(subs), retrieved_via=via, graph_parent_id=parent,
    )


def test_every_required_piece_keeps_a_chunk_when_one_side_would_be_trimmed_away():
    """Subject A dominates the ranking; B's best chunk sits below the cut."""
    ranked = [_chunk("a1", .95, [0]), _chunk("a2", .9, [0]), _chunk("a3", .85, [0]),
              _chunk("a4", .8, [0]), _chunk("a5", .75, [0]), _chunk("b1", .6, [1])]
    plain = ranked[:5]
    assert not any(1 in c.subqueries for c in plain)

    final, report = select_with_coverage(ranked, limit=5, required=[0, 1], min_score=.3)
    assert "b1" in {c.chunk_id for c in final}
    assert len(final) == 5
    assert report.covered == [0, 1] and report.uncovered == [] and report.swapped_in == ["b1"]


def test_the_swap_never_evicts_the_only_cover_of_another_piece():
    ranked = [_chunk("a1", .9, [0]), _chunk("b1", .8, [1]), _chunk("c1", .7, [2]),
              _chunk("x1", .6, []), _chunk("d1", .5, [3])]
    final, report = select_with_coverage(ranked, limit=3, required=[0, 1, 2, 3], min_score=.2)
    ids = {c.chunk_id for c in final}
    assert {"a1", "b1", "c1", "d1"} <= ids or len(final) >= 4  # grows by one rather than leave a hole
    assert report.uncovered == []


def test_a_piece_with_no_relevant_chunk_is_reported_uncovered_not_filled_with_noise():
    """Retrieval always returns its top-k; "something was retrieved for B" proves
    nothing. A chunk below the relevance floor must not be forced in."""
    ranked = [_chunk("a1", .9, [0]), _chunk("a2", .8, [0]), _chunk("b1", .05, [1])]
    final, report = select_with_coverage(ranked, limit=2, required=[0, 1], min_score=.3)
    assert "b1" not in {c.chunk_id for c in final}
    assert report.uncovered == [1]


def test_chunks_dropped_by_an_earlier_filter_can_be_recovered_from_the_reserve():
    ranked = [_chunk("a1", .9, [0])]
    reserve = [_chunk("b1", .4, [1])]
    final, report = select_with_coverage(ranked, limit=3, required=[0, 1], reserve=reserve, min_score=.3)
    assert {c.chunk_id for c in final} == {"a1", "b1"}


def test_without_a_calibrated_score_relevance_means_a_top_ranked_hit_for_that_piece():
    ranked = [_chunk("a1", .03, [0]), _chunk("a2", .029, [0]), _chunk("b1", .01, [1])]
    final, report = select_with_coverage(ranked, limit=2, required=[0, 1], rank_is_score=True)
    assert "b1" in {c.chunk_id for c in final} and report.uncovered == []


def test_attached_context_follows_its_parent_and_never_counts_as_coverage():
    ranked = [_chunk("a1", .9, [0]), _chunk("cap", .5, [1], via="graph", parent="a1")]
    final, report = select_with_coverage(ranked, limit=1, required=[0, 1], min_score=.2)
    assert {c.chunk_id for c in final} == {"a1", "cap"}      # the caption rides with a1
    assert 1 in report.uncovered                              # but it does not cover piece 1


def test_a_plain_question_is_a_plain_truncation():
    ranked = [_chunk(f"c{i}", 1 - i / 10) for i in range(8)]
    final, report = select_with_coverage(ranked, limit=5)
    assert [c.chunk_id for c in final] == [f"c{i}" for i in range(5)]
    assert report.required == []
