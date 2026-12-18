"""Phase 2 multimodal evaluation gap: claim verification / the deterministic
calculation engine operating on real TABLE-node evidence, not just text.

Parsing, generation and storage of table/image nodes already have extensive
coverage in test_multimodal.py; EvidenceItem's TEXT/TABLE serialization
equivalence is covered in test_evidence_evaluation_integration.py. What was
untested is the combination this Phase 2 upgrade actually added: does the
claim-verification trust boundary (calc_utils, ClaimVerifier) behave
correctly when the cited evidence is table markdown rather than prose?

This is a SYNTHETIC INTEGRATION TEST using the exact markdown produced by
the real sales_table.csv fixture (doc_f50d32696ebd, coll_42c5a6383246,
ingested with a confirmed table_count: 1) — the same table LIVE-verified
end to end in Final Acceptance Test H.
"""
from __future__ import annotations

from app.models.schemas import CalculationOperation, EvidenceItem, NodeType
from app.services.claims import calc_utils

SALES_TABLE_MARKDOWN = (
    "| Year | Revenue (crore) |\n"
    "| --- | --- |\n"
    "| 2024 | 100 |\n"
    "| 2025 | 125 |"
)


def _table_evidence(eid="E1") -> EvidenceItem:
    return EvidenceItem(
        evidence_id=eid, chunk_id=f"chunk_{eid}", document_id="doc_f50d32696ebd", page_number=1,
        node_type=NodeType.TABLE, content=SALES_TABLE_MARKDOWN, source_type="table",
        table_markdown=SALES_TABLE_MARKDOWN,
    )


def test_evaluation_text_for_a_table_item_carries_the_markdown_grid():
    """The calculation engine (and the claim verifier's judge prompt) both
    read evidence via to_evaluation_text() — confirm a TABLE item's own
    numbers are actually visible there, not summarized away."""
    evidence = _table_evidence()
    text = evidence.to_evaluation_text()
    assert "100" in text
    assert "125" in text


def test_extract_labeled_values_sees_row_labels_as_numbers_too():
    """A 2-column (label, value) table row markdown has NO way, by regex
    alone, to tell a year label from a revenue figure — both are bare
    numbers. This is not a bug to silently paper over: it's exactly why
    the single-evidence-chunk split (calc_utils._try_single_evidence_split)
    only fires on an EXACT operand-count match, so a 2-row table (4 bare
    numbers: 2024, 100, 2025, 125) safely falls through to refusal instead
    of guessing which two of the four are the real operands."""
    values = calc_utils.extract_labeled_values(SALES_TABLE_MARKDOWN)
    assert [v for v, _ in values] == [2024.0, 100.0, 2025.0, 125.0]


def test_percentage_change_over_a_year_labeled_table_chunk_refuses_not_guesses():
    """Regression for the exact shape of Final Acceptance Test H's table:
    given ONE evidence item whose text is the whole table (both rows), the
    engine must NOT mistake a year for a revenue figure — it must refuse,
    not silently compute (2025-2024)/2024 = 0.05% or some other nonsense
    from the wrong pair of the four candidate numbers."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", SALES_TABLE_MARKDOWN)],
    )
    assert r.result is None
    assert "ambiguous" in r.error


def test_percentage_change_over_a_clean_two_value_table_row_does_resolve():
    """Contrast case: a table chunk that states ONLY the two needed values
    (no extra label columns polluting the count) DOES auto-resolve, same
    as prose — the refusal above is about ambiguity, not "tables never
    work"."""
    clean_row = "| Q1 Revenue | Q2 Revenue |\n| --- | --- |\n| 100 | 120 |"
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", clean_row)],
    )
    assert r.result == 20.0
    assert r.error is None


def test_subtraction_across_two_separate_table_row_chunks_computes_cleanly():
    """When a table is chunked per-row (one evidence item per row, each
    contributing exactly one number after its own label), the ordinary
    multi-item extraction path — unrelated to the single-chunk fix — just
    works, same as it does for prose evidence."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.SUBTRACTION,
        [("E1", "Revenue (crore): 125"), ("E2", "Revenue (crore): 100")],
    )
    assert r.result == 25.0
    assert r.error is None
