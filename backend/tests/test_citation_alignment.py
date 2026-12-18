"""Tests for CitationAligner (app.services.claims.citation_aligner)."""
from __future__ import annotations

from app.models.schemas import ClaimVerification, EvidenceItem, NodeType, SupportType
from app.services.claims.citation_aligner import CitationAligner


def _ev(eid) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=eid, chunk_id=f"chunk_{eid}", document_id="doc_1", page_number=1,
        node_type=NodeType.TEXT, content="x", source_type="text",
    )


def _supported(claim_id, text, evidence_ids):
    return ClaimVerification(
        claim_id=claim_id, claim_text=text, supported=True, support_type=SupportType.DIRECT,
        evidence_ids=evidence_ids, confidence=0.95,
    )


def _unsupported(claim_id, text):
    return ClaimVerification(
        claim_id=claim_id, claim_text=text, supported=False, support_type=SupportType.UNSUPPORTED,
        evidence_ids=[], confidence=0.1,
    )


def test_align_keeps_citations_matching_known_evidence():
    evidence = [_ev("E1"), _ev("E2")]
    answer = "Revenue grew [E1][E2]."
    assert CitationAligner().align(answer, evidence) == answer


def test_align_drops_citation_with_no_matching_evidence():
    evidence = [_ev("E1")]
    answer = "Revenue grew [E1][E99]."
    aligned = CitationAligner().align(answer, evidence)
    assert "[E1]" in aligned
    assert "[E99]" not in aligned


def test_align_cleans_up_dangling_punctuation_after_drop():
    evidence = [_ev("E1")]
    answer = "Revenue grew [E99] [E1]."
    aligned = CitationAligner().align(answer, evidence)
    assert "[E99]" not in aligned
    assert "[E1]" in aligned
    assert "  " not in aligned


def test_align_noop_when_no_evidence():
    answer = "Revenue grew [E1]."
    assert CitationAligner().align(answer, []) == answer


def test_align_noop_on_empty_answer():
    assert CitationAligner().align("", [_ev("E1")]) == ""


def test_align_normalizes_positional_citation_to_evidence_id():
    """Observed live: the model sometimes cites a plain positional number
    ([1], [2]) even though every block it was shown was labelled by
    evidence_id — not a fake citation, just the wrong format, so it's
    remapped to the real evidence_id rather than dropped."""
    evidence = [_ev("E1"), _ev("E2")]
    answer = "Revenue grew [1] and profit rose [2]."
    aligned = CitationAligner().align(answer, evidence)
    assert aligned == "Revenue grew [E1] and profit rose [E2]."


def test_align_drops_out_of_range_positional_citation():
    evidence = [_ev("E1")]
    answer = "Revenue grew [1] and something else [5]."
    aligned = CitationAligner().align(answer, evidence)
    assert "[E1]" in aligned
    assert "[5]" not in aligned


# ─── align_per_claim() — true per-claim citation surgery (Phase 2 §11-13) ──

def test_align_per_claim_replaces_incorrect_citation_with_verified_evidence():
    """Master-prompt Test F: draft cites the wrong evidence id; the
    VERIFIED claim->evidence mapping wins, not what the LLM wrote."""
    evidence = [_ev("E1"), _ev("E2"), _ev("E7")]
    answer = "Revenue increased by 20% [E7]."
    verifications = [_supported("C1", "Revenue increased by 20%", ["E1", "E2"])]

    aligned, mappings = CitationAligner().align_per_claim(answer, evidence, verifications)
    assert aligned == "Revenue increased by 20% [E1][E2]."
    assert "[E7]" not in aligned
    assert mappings[0].claim_id == "C1"
    assert mappings[0].evidence_ids == ["E1", "E2"]
    assert mappings[0].rendered == "[E1][E2]"


def test_align_per_claim_inserts_citation_where_none_existed():
    evidence = [_ev("E1")]
    answer = "Revenue increased significantly."
    verifications = [_supported("C1", "Revenue increased significantly", ["E1"])]

    aligned, mappings = CitationAligner().align_per_claim(answer, evidence, verifications)
    assert aligned == "Revenue increased significantly [E1]."
    assert mappings[0].rendered == "[E1]"


def test_align_per_claim_two_claims_in_one_sentence_get_union_of_evidence():
    evidence = [_ev("E1"), _ev("E2")]
    answer = "Revenue was 100 crore and profit was 20 crore [E1]."
    verifications = [
        _supported("C1", "Revenue was 100 crore", ["E1"]),
        _supported("C2", "profit was 20 crore", ["E2"]),
    ]
    aligned, mappings = CitationAligner().align_per_claim(answer, evidence, verifications)
    assert "[E1]" in aligned and "[E2]" in aligned
    by_id = {m.claim_id: m for m in mappings}
    assert set(by_id["C1"].evidence_ids) == {"E1", "E2"}
    assert set(by_id["C2"].evidence_ids) == {"E1", "E2"}


def test_align_per_claim_unsupported_claim_citation_is_stripped_not_replaced():
    evidence = [_ev("E1")]
    answer = "Revenue reached one trillion dollars [E9]."
    verifications = [_unsupported("C1", "Revenue reached one trillion dollars")]

    aligned, mappings = CitationAligner().align_per_claim(answer, evidence, verifications)
    assert "[E9]" not in aligned
    assert "[E1]" not in aligned  # nothing verified to cite it to
    assert mappings[0].evidence_ids == []
    assert mappings[0].rendered == ""


def test_align_per_claim_unmatched_sentence_falls_back_to_validate_only():
    """A sentence no claim matches (e.g. a connective/closing line) keeps
    whatever format-only validation would already do to it, rather than
    losing a legitimate citation to an over-eager rewrite."""
    evidence = [_ev("E1")]
    answer = "Revenue was 100 crore [E1]. This is a general note with no extracted claim [E1]."
    verifications = [_supported("C1", "Revenue was 100 crore", ["E1"])]

    aligned, _mappings = CitationAligner().align_per_claim(answer, evidence, verifications)
    assert "This is a general note with no extracted claim [E1]." in aligned


def test_align_per_claim_multi_sentence_paragraph_matches_each_claim_independently():
    evidence = [_ev("E1"), _ev("E2")]
    answer = "Revenue was 100 crore in Q1. Profit was 20 crore in Q1."
    verifications = [
        _supported("C1", "Revenue was 100 crore in Q1", ["E1"]),
        _supported("C2", "Profit was 20 crore in Q1", ["E2"]),
    ]
    aligned, mappings = CitationAligner().align_per_claim(answer, evidence, verifications)
    assert "Revenue was 100 crore in Q1 [E1]." in aligned
    assert "Profit was 20 crore in Q1 [E2]." in aligned
    by_id = {m.claim_id: m for m in mappings}
    assert by_id["C1"].evidence_ids == ["E1"]
    assert by_id["C2"].evidence_ids == ["E2"]


def test_align_per_claim_returns_mapping_even_when_no_confident_match():
    """A claim ClaimVerifier processed but citation surgery couldn't
    confidently place in the text still gets a CitationMapping record —
    empty `rendered`, not silently dropped."""
    evidence = [_ev("E1")]
    answer = "Something entirely unrelated to any claim text."
    verifications = [_supported("C1", "A claim whose wording shares nothing with the answer", ["E1"])]

    _aligned, mappings = CitationAligner().align_per_claim(answer, evidence, verifications)
    assert len(mappings) == 1
    assert mappings[0].claim_id == "C1"
    assert mappings[0].rendered == ""


def test_align_per_claim_no_evidence_returns_answer_unchanged():
    answer = "Some answer [E1]."
    aligned, mappings = CitationAligner().align_per_claim(answer, [], [])
    assert aligned == answer
    assert mappings == []
