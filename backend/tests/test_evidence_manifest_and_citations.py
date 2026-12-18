"""Step 4: the evidence manifest, citation validation and the verdicts that decide
what a user actually receives.

The question these answer is not "is each claim supported by what we gave the
model?" (claim verification already does that) but the two before and after it:
did we give the model what the QUESTION needed, and is every citation in the final
text real, locatable and attached to something that says what the sentence says?
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import (
    ClaimVerification, EvidenceItem, GroundingInfo, NodeType, SupportType,
)
from app.services.claims.citations import validate_and_repair
from app.services.claims.grounding import build_grounding_info
from app.services.claims.validation import (
    Verdict, apply_validation, decide, drop_unsupported_sentences, grounding_status,
)
from app.services.evidence.manifest import (
    FactStatus, build_manifest, reconcile, strong_identifiers,
)
from app.services.retrieval.subqueries import SubQuery


def _chunk(cid, doc, name, text, score=0.8, subs=()):
    return SimpleNamespace(
        chunk_id=cid, document_id=doc, document_name=name, text=text, display_text=text,
        score=score, subqueries=list(subs),
    )


V1 = _chunk("c1", "d1", "kestrel_refund_policy_v1.docx",
            "Customers may request a refund within 14 days of the initial purchase date. "
            "Enterprise contracts may allow up to 30 days. A processing fee of 2.5% is deducted.")
V2 = _chunk("c2", "d2", "kestrel_refund_policy_v2.docx",
            "Customers may request a refund within 30 days of the initial purchase date on any plan. "
            "Enterprise contracts allow up to 45 days. The processing fee has been waived.", score=0.7)


# -- manifest: statuses -----------------------------------------------------------------

def test_a_well_scored_answerable_question_is_supported():
    m = build_manifest("What is the audit log retention?", [_chunk("c", "d", "wp.pdf", "Audit logs are retained for 400 days.", .9)], calibrated=True)
    assert m.overall == "grounded" and m.entries[0].status == FactStatus.SUPPORTED
    assert m.prompt_note() == "", "nothing to add when everything is cleanly supported"


def test_weak_relevance_is_partial_and_very_weak_is_unsupported():
    weak = build_manifest("q about things", [_chunk("c", "d", "a.pdf", "something loosely related", .3)], calibrated=True)
    assert weak.entries[0].status == FactStatus.PARTIAL and weak.overall == "partially_grounded"
    none = build_manifest("q about things", [_chunk("c", "d", "a.pdf", "unrelated", .05)], calibrated=True)
    assert none.entries[0].status == FactStatus.UNSUPPORTED and none.nothing_supported


def test_no_evidence_at_all_is_unsupported():
    m = build_manifest("anything", [], calibrated=True)
    assert m.nothing_supported and m.overall == "insufficient_evidence"


def test_an_identifier_absent_from_every_passage_is_unsupported_however_similar_they_look():
    """ERR_KQ_4031 and ERR_KQ_4013 are one digit apart to an embedding model. The
    question asked about ERR_KQ_4040, which appears nowhere."""
    near = _chunk("c", "d", "runbook.pdf", "ERR_KQ_4031 Key revoked or expired. ERR_KQ_4013 Partition key missing.", .9)
    m = build_manifest("What does error code ERR_KQ_4040 mean?", [near], calibrated=True)
    assert m.nothing_supported
    assert "ERR_KQ_4040" in m.entries[0].reason


def test_the_same_identifier_in_a_different_spelling_is_found():
    chunk = _chunk("c", "d", "runbook.pdf", "ERR-KQ-4031: key revoked or expired", .9)
    assert build_manifest("What does ERR_KQ_4031 mean?", [chunk], calibrated=True).overall == "grounded"


def test_ordinary_hyphenated_words_are_not_treated_as_identifiers():
    assert strong_identifiers("fine-tuning vs at-least-once and ERR_KQ_4031 and POL-RF-2024-03") == [
        "ERR_KQ_4031", "POL-RF-2024-03"]
    chunk = _chunk("c", "d", "g.pdf", "A model that was fine tuned on data", .9)
    assert build_manifest("What is fine-tuning?", [chunk], calibrated=True).overall == "grounded"


# -- manifest: decomposed questions ---------------------------------------------------------

SUBS = [SubQuery(text="Quillon Stream price", label="Quillon Stream", kind="entity"),
        SubQuery(text="Zephyr Mesh price", label="Zephyr Mesh", kind="entity")]


def test_a_missing_comparison_subject_is_unsupported_while_the_other_is_supported():
    quillon = _chunk("q", "d1", "quillon.pdf", "Quillon Stream price: 0.18 USD per million events.", .9, [0])
    other = _chunk("f", "d2", "falcon.pdf", "Falcon Cache price: 0.12 USD per million operations.", .5, [1])
    m = build_manifest("Compare Quillon Stream and Zephyr Mesh on price.", [quillon, other], SUBS, calibrated=True)
    assert [e.status for e in m.entries] == [FactStatus.SUPPORTED, FactStatus.UNSUPPORTED]
    assert m.overall == "partially_grounded" and not m.nothing_supported
    assert "Zephyr Mesh" in m.entries[1].reason
    note = m.prompt_note()
    assert "No evidence was retrieved for: Zephyr Mesh" in note and "general knowledge" in note


def test_nothing_supported_ends_in_an_explicit_message_naming_what_was_missing():
    m = build_manifest("Compare Zephyr Mesh and Cobalt Relay",
                       [_chunk("x", "d", "a.pdf", "unrelated text about caching", .6, [0, 1])],
                       [SubQuery("Zephyr Mesh", "Zephyr Mesh", "entity"), SubQuery("Cobalt Relay", "Cobalt Relay", "entity")],
                       calibrated=True)
    assert m.nothing_supported
    message = m.insufficient_message()
    assert "Zephyr Mesh" in message and "Cobalt Relay" in message and "couldn't find" in message


def test_a_second_hop_is_a_means_not_a_requirement():
    chunks = [_chunk("a", "d", "a.pdf", "the pager group is psec-oncall", .9, [0]), _chunk("h", "d2", "b.pdf", "bridge text", .1, [1])]
    subs = [SubQuery("who is paged", "paged", "clause"), SubQuery("psec-oncall lead", "second hop", "hop")]
    m = build_manifest("who leads the paged team", chunks, subs, calibrated=True)
    assert len(m.entries) == 1


# -- manifest: conflicts ---------------------------------------------------------------------

def test_two_versions_stating_different_figures_are_a_conflict_with_both_values_named():
    m = build_manifest("What is the refund window for a standard paid plan?", [V1, V2], calibrated=True)
    entry = m.entries[0]
    assert entry.status == FactStatus.CONFLICTING and m.overall == "conflicting_evidence"
    assert "14 days" in " ".join(entry.conflict_values["kestrel_refund_policy_v1.docx"])
    # Only sentences that speak to the QUESTION (the refund window) count: the
    # Enterprise figure in each document is about something else.
    assert "30 days" in " ".join(entry.conflict_values["kestrel_refund_policy_v2.docx"])
    assert "45 days" not in " ".join(entry.conflict_values["kestrel_refund_policy_v2.docx"])
    note = m.prompt_note()
    assert "DISAGREE" in note and "kestrel_refund_policy_v1.docx" in note and "supersedes" in note


def test_agreeing_versions_are_not_a_conflict_but_the_reader_is_still_told_there_are_two():
    same = _chunk("c3", "d3", "kestrel_refund_policy_v3.docx",
                  "Customers may request a refund within 30 days of the initial purchase date on any plan.")
    m = build_manifest("What is the refund window?", [V2.__class__(**{**V2.__dict__}), same], calibrated=True)
    assert m.overall != "conflicting_evidence"
    assert "more than one version of the same document" in m.prompt_note()


def test_unrelated_documents_that_quote_different_numbers_are_not_flagged_by_the_version_rule():
    a = _chunk("a", "d1", "expense_policy.docx", "Employees may submit expenses within 14 days.", .8)
    b = _chunk("b", "d2", "refund_policy.docx", "Customers may request a refund within 30 days.", .8)
    m = build_manifest("What is the window in days?", [a, b], calibrated=True)
    assert m.entries[0].status != FactStatus.CONFLICTING


def test_without_a_relevance_score_only_term_coverage_is_trusted():
    chunk = _chunk("c", "d", "a.pdf", "Quillon Stream delivery guarantee at least once", 0.02)
    m = build_manifest("What is the Quillon Stream delivery guarantee?", [chunk], calibrated=False)
    assert m.entries[0].status == FactStatus.SUPPORTED


# -- manifest: reconciliation after claim verification ------------------------------------------

def _cv(cid, supported=True, kind=SupportType.DIRECT, evidence=("E1",)):
    return ClaimVerification(claim_id=cid, claim_text=f"claim {cid}", supported=supported, support_type=kind,
                             evidence_ids=list(evidence), confidence=.9)


def test_a_contradicted_claim_turns_a_supported_fact_conflicting():
    m = build_manifest("What is the audit log retention?", [_chunk("c", "d", "wp.pdf", "Audit logs kept 400 days.", .9)], calibrated=True)
    m.bind_evidence_ids([SimpleNamespace(chunk_id="c", evidence_id="E1")])
    reconcile(m, [_cv("1", False, SupportType.CONTRADICTED)], "Logs are kept 90 days.")
    assert m.entries[0].status == FactStatus.CONFLICTING


def test_unverified_claims_downgrade_a_supported_fact_to_partial():
    m = build_manifest("What is the audit log retention?", [_chunk("c", "d", "wp.pdf", "Audit logs kept 400 days.", .9)], calibrated=True)
    m.bind_evidence_ids([SimpleNamespace(chunk_id="c", evidence_id="E1")])
    reconcile(m, [_cv("1"), _cv("2", False, SupportType.UNSUPPORTED)], "Logs are kept 400 days and encrypted.")
    assert m.entries[0].status == FactStatus.PARTIAL


def test_reconcile_records_whether_the_answer_spoke_to_each_part():
    quillon = _chunk("q", "d1", "quillon.pdf", "Quillon Stream price 0.18", .9, [0])
    vessel = _chunk("v", "d2", "vessel.pdf", "Vessel Batch price 0.05", .9, [1])
    subs = [SubQuery("Quillon Stream price", "Quillon Stream", "entity"), SubQuery("Vessel Batch price", "Vessel Batch", "entity")]
    m = build_manifest("Compare Quillon Stream and Vessel Batch on price", [quillon, vessel], subs, calibrated=True)
    reconcile(m, [], "Quillon Stream costs 0.18 USD per million events.")
    assert [e.addressed for e in m.entries] == [True, False], "a grounded answer can still ignore half the question"


# -- citations ----------------------------------------------------------------------------------

def _ev(eid, text, doc="d1", name="f.docx", page=1, section=""):
    return SimpleNamespace(evidence_id=eid, document_id=doc, document_name=name, page_number=page,
                           page_end=0, section_path=section, content=text, to_evaluation_text=lambda t=text: t)


EVIDENCE = [
    _ev("E1", "| Plan | Monthly price (USD) | Included seats |\n| Business | 599 | 40 |\n| Team | 199 | 10 |"),
    _ev("E2", "Customers may request a refund within 30 days of the initial purchase date on any plan.", "d2", "v2.docx"),
    _ev("E3", "Audit logs are retained for 400 days. Customer data is deleted within 60 days of contract end.", "d3", "wp.pdf"),
]


def test_a_derived_figure_keeps_its_citation():
    out, report = validate_and_repair("The Business plan costs $400 more per month than the Team plan [E1].", EVIDENCE)
    assert "[E1]" in out and report.removed == 0


def test_a_citation_to_the_wrong_source_is_repointed_to_the_one_that_says_it():
    out, report = validate_and_repair(
        "Customers may request a refund within 30 days of the purchase date on any plan [E3].", EVIDENCE)
    assert "[E2]" in out and "[E3]" not in out and report.reassigned == 1


def test_a_citation_with_nothing_in_common_with_its_sentence_is_removed():
    out, report = validate_and_repair(
        "Quantum teleportation is supported on the Platinum tier of the Zephyr product line today [E1].", EVIDENCE)
    assert "[E1]" not in out and report.checks[0].action == "removed_unsupported"


def test_a_dangling_citation_is_removed_and_the_gap_closed():
    out, report = validate_and_repair("The Business plan includes 40 seats [E9] .", EVIDENCE)
    assert out == "The Business plan includes 40 seats." and report.checks[0].action == "removed_unknown"


def test_citation_locations_are_validated_and_reported():
    sourceless = _ev("E1", "Business plan 599 40 seats included in the table", doc="", name="", page=0)
    _, report = validate_and_repair("The Business plan includes 40 seats and costs 599 in the table [E1].", [sourceless])
    assert report.checks[0].resolved and not report.checks[0].location_valid and report.invalid_locations == 1
    good, report = validate_and_repair("The Business plan includes 40 seats and costs 599 in the table [E1].", [EVIDENCE[0]])
    assert report.checks[0].location_valid and report.checks[0].document_name == "f.docx"


def test_positional_markers_are_checked_against_the_returned_sources():
    sources = [SimpleNamespace(document_id="d", document_name="p.pdf", page_number=2, page_end=0, section_path="",
                               text="Business 599 40 seats included", content="Business 599 40 seats included")]
    out, report = validate_and_repair("Business has 40 seats [1] and a made-up fact [4].", sources, positional=True)
    assert "[1]" in out and "[4]" not in out
    assert [c.action for c in report.checks] == ["kept", "removed_unknown"]


def test_markers_of_the_other_style_are_left_alone():
    out, _ = validate_and_repair("Fact one [E1] and fact two [2].", [EVIDENCE[0]], positional=False)
    assert "[2]" in out


def test_a_very_short_sentence_is_not_judged_on_word_overlap():
    out, _ = validate_and_repair("Yes [E1].", EVIDENCE)
    assert "[E1]" in out


def test_repair_can_be_switched_off_leaving_only_the_dangling_check():
    out, report = validate_and_repair(
        "Quantum teleportation is supported on the Platinum tier of the Zephyr product line today [E1] [E9].",
        EVIDENCE, repair=False)
    assert "[E1]" in out and "[E9]" not in out


# -- verdicts ------------------------------------------------------------------------------------

SETTINGS = SimpleNamespace(
    validation_enabled=True, validation_min_support_rate=0.7, validation_abstain_on_contradiction=True,
    citation_support_check_enabled=True, validation_remove_unsupported=True,
)


def _evidence_item(eid="E1", text="Revenue was 100 crore in Q1 and 120 crore in Q2."):
    return EvidenceItem(evidence_id=eid, chunk_id=f"c_{eid}", document_id="d", page_number=1, node_type=NodeType.TEXT,
                        content=text, source_type="text", document_name="report.pdf")


def _cvt(cid, text, supported=True, kind=None):
    kind = kind or (SupportType.DIRECT if supported else SupportType.UNSUPPORTED)
    return ClaimVerification(claim_id=cid, claim_text=text, supported=supported, support_type=kind,
                             evidence_ids=["E1"] if supported else [], confidence=.9)


def _grounding(verifs, answer=None):
    return build_grounding_info(verifications=verifs, evidence=[_evidence_item()], task_type=None,
                                repair_attempts=0, answer=answer)


def test_an_answer_that_asserts_facts_but_yielded_no_claims_is_not_called_verified():
    answer = "Revenue was 100 crore in Q1 and 120 crore in Q2, a 20 percent increase."
    grounding = _grounding([], answer=answer)
    assert grounding.verified is False and grounding.failure_reason == "no_checkable_claims"
    final, grounding = apply_validation(answer, grounding, SETTINGS)
    assert grounding.verdict == Verdict.UNVERIFIED.value and grounding.grounding_status == "unverified"
    assert "Not verified" in final and grounding.verified is False


def test_a_greeting_or_an_i_dont_know_with_no_claims_is_not_flagged():
    for answer in ("Hello! Happy to help.", "I don't know based on the available information."):
        grounding = _grounding([], answer=answer)
        assert grounding.verified is True
        out, _ = apply_validation(answer, grounding, SETTINGS)
        assert out == answer


def test_unsupported_sentences_are_removed_and_named_not_just_footnoted():
    answer = ("Revenue was 100 crore in Q1 [E1]. The company plans to open an office in Berlin next year. "
              "Revenue was 120 crore in Q2 [E1]. The reporting currency is rupees [E1].")
    verifs = [_cvt("1", "Revenue was 100 crore in Q1"), _cvt("2", "The company plans to open an office in Berlin next year", False),
              _cvt("3", "Revenue was 120 crore in Q2"), _cvt("4", "The reporting currency is rupees")]
    out, grounding = apply_validation(answer, _grounding(verifs, answer), SETTINGS)
    assert grounding.verdict == Verdict.PARTIAL.value
    assert "Berlin" not in out.split("Left out")[0], "the unverified sentence must not remain in the body"
    assert "Revenue was 100 crore" in out and "Revenue was 120 crore" in out
    assert grounding.removed_unsupported and "Berlin" in grounding.removed_unsupported[0]
    assert "Left out because it could not be verified" in out
    assert grounding.verified is False and grounding.grounding_status == "partially_grounded"


def test_removal_is_off_by_default_for_partial_settings():
    legacy = SimpleNamespace(validation_enabled=True, validation_min_support_rate=0.7,
                             validation_abstain_on_contradiction=True)
    answer = ("Revenue was 100 crore in Q1. The company will open in Berlin. Revenue was 120 crore in Q2. "
              "The reporting currency is rupees.")
    verifs = [_cvt("1", "Revenue was 100 crore in Q1"), _cvt("2", "The company will open in Berlin", False),
              _cvt("3", "Revenue was 120 crore in Q2"), _cvt("4", "The reporting currency is rupees")]
    out, grounding = apply_validation(answer, _grounding(verifs, answer), legacy)
    assert "Berlin" in out.split("Not verified")[0]  # still present, footnoted as before
    assert grounding.removed_unsupported == []


def test_a_sentence_a_supported_claim_also_restates_is_not_removed():
    sentence = "Revenue was 100 crore in Q1"
    kept, removed = drop_unsupported_sentences(sentence + ". Other.", [sentence], [sentence])
    assert removed == [] and sentence in kept


def test_removing_everything_is_an_abstention_not_an_empty_answer():
    answer = "The company will open in Berlin."
    verifs = [_cvt("1", "The company will open in Berlin", False), _cvt("2", "Revenue was 100 crore", True)]
    out, grounding = apply_validation(answer, _grounding(verifs, answer), SETTINGS)
    # 1/2 supported is below the 70% bar: the draft is withheld entirely.
    assert grounding.verdict == Verdict.ABSTAIN.value and "couldn't verify" in out


def test_grounding_status_reports_the_strictest_applicable_word():
    answer = "Revenue was 100 crore in Q1 [E1]."
    ok = _grounding([_cvt("1", "Revenue was 100 crore in Q1")], answer)
    apply_validation(answer, ok, SETTINGS)
    assert ok.grounding_status == "grounded"

    manifest = build_manifest("What is the refund window?", [V1, V2], calibrated=True)
    conflicted = _grounding([_cvt("1", "Revenue was 100 crore in Q1")], answer)
    apply_validation(answer, conflicted, SETTINGS, manifest)
    assert conflicted.grounding_status == "conflicting_evidence", "every claim supported, and still not 'grounded'"
    assert conflicted.manifest["status"] == "conflicting_evidence"


def test_partial_support_tells_the_generator_to_answer_the_supported_part():
    """Seen live: told Zephyr Mesh had no evidence, the grounded profile answered
    "I don't know" to the WHOLE comparison, discarding the half it could answer."""
    quillon = _chunk("q", "d1", "quillon.pdf", "Quillon Stream price: 0.18 USD per million events.", .9, [0])
    other = _chunk("f", "d2", "falcon.pdf", "Falcon Cache price: 0.12 USD per million operations.", .5, [1])
    note = build_manifest("Compare Quillon Stream and Zephyr Mesh on price.", [quillon, other], SUBS, calibrated=True).prompt_note()
    assert "Part of this question IS supported. Answer that part fully" in note
    # ...and not when NOTHING is supported (that case never reaches the generator).
    none = build_manifest("q", [_chunk("c", "d", "a.pdf", "zzz", .01)], calibrated=True)
    assert "IS supported" not in none.prompt_note()


def test_an_i_dont_know_is_never_reported_as_grounded():
    answer = "I don't know based on the available information."
    grounding = _grounding([], answer=answer)
    _, grounding = apply_validation(answer, grounding, SETTINGS)
    assert grounding.grounding_status == "insufficient_evidence"
    assert grounding.verified is True, "nothing failed verification -- the badge contract is unchanged"


def test_number_plus_word_compounds_are_not_identifiers():
    """"1024-dimensional" / "100-million-document" are measure phrases: evidence saying "1024-dim"
    or "100 million documents" supports them (benchmark ab-08, cs-10 abstained on this)."""
    q = "By what factor does PQ shrink a 1024-dimensional vector in a 100-million-document design with 3-node shards?"
    assert strong_identifiers(q) == []


def test_codes_and_snake_case_stay_strong_identifiers():
    q = "What does ERR_KQ_4031 mean, and POL-RF-2024-03, E-1001, gpt-4o and max_tokens_256 and learning_rate?"
    assert strong_identifiers(q) == ["ERR_KQ_4031", "POL-RF-2024-03", "E-1001", "gpt-4o", "max_tokens_256", "learning_rate"]


def test_a_measure_phrase_the_evidence_words_differently_is_not_unsupported():
    chunk = SimpleNamespace(
        chunk_id="c1", document_id="d1", document_name="d", score=0.0, subqueries=[],
        text="A 1024-dim float32 vector is 4096 bytes; product quantisation gives 64x compression.",
    )
    m = build_manifest("By what factor does product quantisation shrink a 1024-dimensional float32 vector?", [chunk])
    assert m.entries[0].status != FactStatus.UNSUPPORTED
