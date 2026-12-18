"""Keyword-query construction and question decomposition.

These cover the two places a question is rewritten before any index is touched:
the BM25 expression (function words out, identifiers as phrases) and the split of a
comparison / compound question into the pieces it needs evidence for.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import RetrievalPlan, RetrievalRoutingStrategy
from app.services.retrieval.query_terms import (
    build_or_query,
    build_phrase_query,
    content_tokens,
    extract_phrases,
    identifier_tokens,
)
from app.services.retrieval.subqueries import (
    MAX_SUBQUERIES,
    clause_subqueries,
    entity_subqueries,
    extract_subjects,
    operand_subqueries,
    plan_subqueries,
)


# -- keyword query -------------------------------------------------------------

def test_function_words_are_dropped_from_the_or_query():
    assert build_or_query("What is the refund window for premium plans?") == "refund OR window OR premium OR plans"


def test_an_all_function_word_question_keeps_its_tokens():
    # An emptied query would return nothing at all.
    assert build_or_query("what is the") == "what OR is OR the"


def test_uppercase_boolean_words_cannot_become_fts5_operators():
    """"OR"/"AND"/"NOT" in a question used to be passed through and parsed by FTS5 as
    operators, turning an ordinary question into a syntax error."""
    query = build_or_query("refund AND NOT fee OR charge")
    assert "AND" not in query and "NOT" not in query
    assert query == "refund OR fee OR charge"


def test_repeated_terms_are_deduplicated():
    assert build_or_query("price price price") == "price"


@pytest.mark.parametrize("question, phrases", [
    ("What does error code ERR_KQ_4031 mean?", ["err kq 4031"]),
    ("Which policy supersedes POL-RF-2024-03?", ["pol rf 2024 03"]),
    ("How do I run kestrelctl keys revoke?", []),
    ('Find the "audit log" retention', ["audit log"]),
    ("Is it at-least-once or exactly-once?", ["at least once", "exactly once"]),
])
def test_identifiers_and_quoted_spans_become_phrases(question, phrases):
    assert extract_phrases(question) == phrases


def test_plain_decimals_and_percentages_are_not_identifiers():
    assert extract_phrases("a fee of 2.5% or 0.40 USD") == []
    assert identifier_tokens("a fee of 2.5% or 0.40 USD") == []


def test_phrase_query_is_quoted_and_injection_free():
    # A lone quoted word (" DROP") is not a phrase, and nothing a user typed can
    # reach the FTS5 grammar: the expression is only quoted runs of word tokens.
    expression = build_phrase_query(extract_phrases('x "a b" OR " DROP" ERR_KQ_4031'))
    assert expression == '"a b" OR "err kq 4031"'


def test_content_tokens_lowercases_and_splits_like_the_tokenizer():
    assert content_tokens("ERR_KQ_4031 Key-Revoked") == ["err", "kq", "4031", "key", "revoked"]


# -- subject extraction ----------------------------------------------------------

@pytest.mark.parametrize("question, subjects", [
    ("Compare Quillon Stream, Vessel Batch and Harbor Sync on supported regions.",
     ["Quillon Stream", "Vessel Batch", "Harbor Sync"]),
    ("Compare the delivery guarantees of Quillon Stream and Vessel Batch.", ["Quillon Stream", "Vessel Batch"]),
    ("Compare PostgreSQL and MongoDB in terms of scalability", ["PostgreSQL", "MongoDB"]),
    ("What is the difference between logs, metrics, and traces in an LLM system?", ["logs", "metrics", "traces"]),
    ("How does RAG differ from fine-tuning when facts change frequently?", ["RAG", "fine-tuning"]),
    ("In the 2024 pricing sheet, how do the Team plan and the Business plan differ in included seats?",
     ["Team plan", "Business plan"]),
    ("Which is faster, Quillon Stream or Harbor Sync, and by what measure?", ["Quillon Stream", "Harbor Sync"]),
    ("Which regions are supported by both Quillon Stream and Vessel Batch?", ["Quillon Stream", "Vessel Batch"]),
    ("PostgreSQL vs MongoDB", ["PostgreSQL", "MongoDB"]),
])
def test_comparison_subjects_are_extracted_in_order(question, subjects):
    assert extract_subjects(question) == subjects


@pytest.mark.parametrize("question", [
    "",
    "Which is better?",
    "What is the refund window?",
    # A comparison word with no extractable pair must NOT invent subjects: wrong
    # subjects retrieve confidently for the wrong things.
    "What is the current market share of this AI course's provider compared to its competitors in 2025?",
    "How does the refund window in Version 1.0 of the refund policy compare with Version 2.0?",
])
def test_no_credible_pair_means_no_subjects(question):
    assert extract_subjects(question) == []


def test_subjects_are_capped():
    assert len(extract_subjects("Compare A1x, B2x, C3x, D4x, E5x and F6x")) <= MAX_SUBQUERIES


# -- entity sub-queries --------------------------------------------------------------

def test_each_subquery_names_only_its_own_subject():
    """The old splitter appended the WHOLE question to each subject, so subject A's
    search still contained subject B's name and pulled B's chunks back in."""
    q = "Compare Quillon Stream, Vessel Batch and Harbor Sync on supported regions."
    subs = entity_subqueries(q, extract_subjects(q))
    assert [s.label for s in subs] == ["Quillon Stream", "Vessel Batch", "Harbor Sync"]
    for s in subs:
        others = {"Quillon Stream", "Vessel Batch", "Harbor Sync"} - {s.label}
        assert s.label in s.text
        assert not any(o in s.text for o in others)
        assert "supported regions" in s.text


def test_scope_words_are_shared_by_every_subquery():
    q = "In the 2024 pricing sheet, how do the Team plan and the Business plan differ in included seats?"
    subs = entity_subqueries(q, extract_subjects(q))
    assert all("2024" in s.text and "pricing" in s.text and "seats" in s.text for s in subs)


def test_a_one_letter_subject_is_not_cut_out_of_other_words():
    subs = entity_subqueries("compare A and B on price", ["A", "B"])
    assert [s.text for s in subs] == ["A price", "B price"]
    assert "comp" not in subs[0].text  # "compare" would have lost its "a" to a sloppy removal


# -- clause sub-queries ----------------------------------------------------------------

def test_a_compound_question_is_split_into_clauses():
    q = "What does an extra seat cost per month, and what is the overage price per additional million API calls?"
    clauses = clause_subqueries(q)
    assert len(clauses) == 2
    assert "extra seat" in clauses[0].text and "overage" in clauses[1].text


def test_a_leading_scope_phrase_is_carried_onto_every_clause():
    q = "In the 2024 pricing sheet, what does an extra seat cost per month, and what is the overage price per million API calls?"
    clauses = clause_subqueries(q)
    assert len(clauses) == 2 and all(c.text.startswith("In the 2024 pricing sheet") for c in clauses)


@pytest.mark.parametrize("question", [
    "What is the refund window?",
    "Who leads the team that owns the refund policies?",                 # one question
    "Which documents mention notifying customers within 72 hours, and what triggers it in each?",  # 2nd clause too thin
])
def test_single_or_thin_questions_are_not_fragmented(question):
    assert clause_subqueries(question) == []


# -- plan precedence ----------------------------------------------------------------------

def test_plan_subqueries_precedence():
    q = "Compare A1 and B1 on cost"
    operands = RetrievalPlan(calculation_required_values=["Q1 revenue", "Q2 revenue"], comparison_entities=["A1", "B1"])
    assert [s.kind for s in plan_subqueries(q, operands)] == ["operand", "operand"]
    entities = RetrievalPlan(comparison_entities=["A1", "B1"])
    assert [s.kind for s in plan_subqueries(q, entities)] == ["entity", "entity"]
    given = RetrievalPlan(sub_queries=["what is x for us", "who owns y here"])
    assert [s.kind for s in plan_subqueries("anything", given)] == ["clause", "clause"]
    assert plan_subqueries(q, None) == []
    assert plan_subqueries("What is the refund window?", RetrievalPlan()) == []


def test_one_piece_is_not_a_decomposition():
    assert operand_subqueries("q", ["only one"]) == []
    assert plan_subqueries("q", RetrievalPlan(comparison_entities=["only one"])) == []


# -- ", and <filler> <question word>" (benchmark ml-16, cs-14) ---------------------------------

import pytest as _pytest

from app.services.retrieval.subqueries import clause_subqueries as _clause_subqueries


@_pytest.mark.parametrize("question,expected", [
    ("At what CPU or memory usage does a SageMaker production endpoint auto-scale, and roughly how much does "
     "Amazon S3 storage cost per GB?",
     ["At what CPU or memory usage does a SageMaker production endpoint auto-scale",
      "roughly how much does Amazon S3 storage cost per GB"]),
    ("What similarity threshold gave a 0.6% wrong-answer rate in the semantic cache example, and at what fraction "
     "of the normal input price are cached prompt prefixes billed?",
     ["What similarity threshold gave a 0.6% wrong-answer rate in the semantic cache example",
      "at what fraction of the normal input price are cached prompt prefixes billed"]),
])
def test_second_question_after_and_plus_filler_is_searched_on_its_own(question, expected):
    assert [s.label for s in _clause_subqueries(question)] == expected


@_pytest.mark.parametrize("question", [
    "What is the difference between precision, and recall in retrieval systems today?",   # no second question
    "Which cache stores keys, and values, and how large is it?",                          # 'and values' is a list item
    "How does RAG work?",
])
def test_ordinary_questions_are_not_fragmented(question):
    assert _clause_subqueries(question) == []
