"""
Tests for the deterministic calculation engine (Phase 2 §7-10):
calc_utils.calculate() / compute_from_evidence() / detect_operation() /
extract_labeled_values().
"""
from __future__ import annotations

from app.models.schemas import CalculationOperation
from app.services.claims import calc_utils


# ─── calculate() — pure arithmetic ──────────────────────────────────────────

def test_percentage_change_100_to_120_is_20_percent():
    r = calc_utils.calculate(CalculationOperation.PERCENTAGE_CHANGE, {"old": 100, "new": 120})
    assert r.result == 20.0
    assert r.error is None


def test_percentage_change_100_to_150_is_50_percent():
    r = calc_utils.calculate(CalculationOperation.PERCENTAGE_CHANGE, {"old": 100, "new": 150})
    assert r.result == 50.0


def test_percentage_change_200_to_150_is_negative_25_percent():
    r = calc_utils.calculate(CalculationOperation.PERCENTAGE_CHANGE, {"old": 200, "new": 150})
    assert r.result == -25.0


def test_sum_10_20_30_is_60():
    r = calc_utils.calculate(CalculationOperation.SUM, {"v1": 10, "v2": 20, "v3": 30})
    assert r.result == 60.0


def test_division_100_by_4_is_25():
    r = calc_utils.calculate(CalculationOperation.DIVISION, {"a": 100, "b": 4})
    assert r.result == 25.0


def test_average_of_three_values():
    r = calc_utils.calculate(CalculationOperation.AVERAGE, {"v1": 10, "v2": 20, "v3": 30})
    assert r.result == 20.0


def test_min_and_max():
    operands = {"v1": 5, "v2": -3, "v3": 12}
    assert calc_utils.calculate(CalculationOperation.MIN, operands).result == -3
    assert calc_utils.calculate(CalculationOperation.MAX, operands).result == 12


def test_addition_subtraction_multiplication_ratio():
    assert calc_utils.calculate(CalculationOperation.ADDITION, {"a": 3, "b": 4}).result == 7
    assert calc_utils.calculate(CalculationOperation.SUBTRACTION, {"a": 10, "b": 3}).result == 7
    assert calc_utils.calculate(CalculationOperation.MULTIPLICATION, {"a": 6, "b": 7}).result == 42
    assert calc_utils.calculate(CalculationOperation.RATIO, {"a": 3, "b": 4}).result == 0.75


def test_percentage_of():
    r = calc_utils.calculate(CalculationOperation.PERCENTAGE_OF, {"part": 25, "whole": 200})
    assert r.result == 12.5


# ─── calculate() — refusals, never guesses ──────────────────────────────────

def test_missing_operand_returns_error_not_a_guess():
    r = calc_utils.calculate(CalculationOperation.PERCENTAGE_CHANGE, {"old": 100})
    assert r.result is None
    assert "missing" in r.error.lower()
    assert "new" in r.error


def test_division_by_zero_returns_error():
    r = calc_utils.calculate(CalculationOperation.DIVISION, {"a": 10, "b": 0})
    assert r.result is None
    assert "division by zero" in r.error


def test_percentage_change_zero_base_returns_error():
    r = calc_utils.calculate(CalculationOperation.PERCENTAGE_CHANGE, {"old": 0, "new": 50})
    assert r.result is None
    assert "non-zero" in r.error


def test_invalid_number_operand_returns_error():
    r = calc_utils.calculate(CalculationOperation.ADDITION, {"a": "not-a-number", "b": 5})
    assert r.result is None
    assert "not a valid number" in r.error


def test_sum_with_no_values_returns_error():
    r = calc_utils.calculate(CalculationOperation.SUM, {})
    assert r.result is None
    assert r.error


# ─── extract_labeled_values() ───────────────────────────────────────────────

def test_extract_labeled_values_percent():
    assert calc_utils.extract_labeled_values("grew by 20%") == [(20.0, "percent")]


def test_extract_labeled_values_currency_prefix():
    # A currency symbol combines with a trailing scale word rather than
    # overriding it: "₹100 crore" vs "₹12 lakh" both start with "₹" but
    # differ 100x in magnitude, and unit-mismatch detection must still
    # catch that (see test_compute_from_evidence_single_chunk_unit_
    # mismatch_still_refuses).
    assert calc_utils.extract_labeled_values("Revenue was ₹100 crore") == [(100.0, "₹crore")]


def test_extract_labeled_values_dollar_prefix():
    values = calc_utils.extract_labeled_values("Price is $50")
    assert values == [(50.0, "$")]


def test_extract_labeled_values_no_unit():
    assert calc_utils.extract_labeled_values("count: 42") == [(42.0, "")]


def test_extract_labeled_values_multiple_numbers_in_one_string():
    values = calc_utils.extract_labeled_values("Q1 was 100 crore and Q2 was 120 crore")
    assert values == [(100.0, "crore"), (120.0, "crore")]


# ─── detect_operation() ─────────────────────────────────────────────────────

def test_detect_operation_percentage_change():
    assert calc_utils.detect_operation("What was the percentage increase in revenue?") == CalculationOperation.PERCENTAGE_CHANGE
    assert calc_utils.detect_operation("what is the percentage change?") == CalculationOperation.PERCENTAGE_CHANGE


def test_detect_operation_percentage_change_with_percent_symbol_not_word():
    # A claim stating the result ("grew by 47%") uses the "%" SYMBOL, not
    # the word "percent" — both must be recognized.
    assert calc_utils.detect_operation("Revenue grew by 47%.") == CalculationOperation.PERCENTAGE_CHANGE
    assert calc_utils.detect_operation("Sales declined 12% this quarter.") == CalculationOperation.PERCENTAGE_CHANGE


def test_detect_operation_sum_average_ratio():
    assert calc_utils.detect_operation("What is the total revenue?") == CalculationOperation.SUM
    assert calc_utils.detect_operation("What is the average revenue?") == CalculationOperation.AVERAGE
    assert calc_utils.detect_operation("What is the ratio of A to B?") == CalculationOperation.RATIO


def test_detect_operation_difference():
    assert calc_utils.detect_operation("What is the difference between the two?") == CalculationOperation.SUBTRACTION


def test_detect_operation_none_for_non_calculation_text():
    assert calc_utils.detect_operation("Who coined the term AI?") is None


# ─── compute_from_evidence() — end-to-end operand extraction ───────────────

def test_compute_from_evidence_percentage_change_matches_master_prompt_example():
    """Q1 revenue = 100 crore, Q2 revenue = 120 crore -> 20% (Section 22 /
    Test B from the acceptance criteria, exercised deterministically here;
    live end-to-end verification is separate — see test_calculation_live.py)."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", "Q1 revenue = ₹100 crore"), ("E2", "Q2 revenue = ₹120 crore")],
    )
    assert r.result == 20.0
    assert r.unit == "percent"
    assert r.evidence_ids == ["E1", "E2"]
    assert r.error is None


def test_compute_from_evidence_sum():
    r = calc_utils.compute_from_evidence(
        CalculationOperation.SUM,
        [("E1", "Region A: 10 units"), ("E2", "Region B: 20 units"), ("E3", "Region C: 30 units")],
    )
    assert r.result == 60.0


def test_compute_from_evidence_missing_operand():
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", "Q1 revenue = ₹100 crore"), ("E2", "Q2 revenue was not disclosed")],
    )
    assert r.result is None
    assert "missing operand" in r.error
    assert "E2" in r.error


def test_compute_from_evidence_conflicting_ambiguous_values():
    """An evidence item with more than one plausible number must refuse,
    not silently pick one — Rule: 'do not perform calculations when
    required operands are ambiguous'."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", "Revenue was either 100 or 105 crore depending on the report"), ("E2", "Q2 revenue = 120 crore")],
    )
    assert r.result is None
    assert "ambiguous" in r.error
    assert "E1" in r.error


def test_compute_from_evidence_unit_mismatch():
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", "Q1 revenue = 100 crore"), ("E2", "Q2 revenue = 12 lakh")],
    )
    assert r.result is None
    assert "unit mismatch" in r.error


def test_compute_from_evidence_currency_mismatch():
    r = calc_utils.compute_from_evidence(
        CalculationOperation.SUBTRACTION,
        [("E1", "Price A = $100"), ("E2", "Price B = ₹120")],
    )
    assert r.result is None
    assert "unit mismatch" in r.error


def test_compute_from_evidence_division_by_zero_propagates():
    r = calc_utils.compute_from_evidence(
        CalculationOperation.DIVISION,
        [("E1", "Numerator = 50"), ("E2", "Denominator = 0")],
    )
    assert r.result is None
    assert "division by zero" in r.error


# ─── compute_from_evidence() — both values in ONE evidence chunk ───────────
# A short retrieved paragraph stating both data points together (e.g.
# "Q1 revenue was 100 crore. Q2 revenue was 120 crore.") is the common case
# for compact source documents, not an edge case. See _SINGLE_EVIDENCE_SAFE_OPS.

def test_compute_from_evidence_single_chunk_percentage_change():
    """Live-verification regression: this is the exact financials.txt
    scenario from Final Acceptance Test B, where the retriever returned Q1
    and Q2 in one chunk instead of two — the engine must still compute
    deterministically rather than falling back to soft corroboration."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", "Q1 revenue was ₹100 crore. Q2 revenue was ₹120 crore.")],
    )
    assert r.result == 20.0
    assert r.unit == "percent"
    assert r.evidence_ids == ["E1"]
    assert r.error is None


def test_compute_from_evidence_single_chunk_addition_is_order_independent():
    r = calc_utils.compute_from_evidence(
        CalculationOperation.ADDITION,
        [("E1", "Region A made ₹40 crore and Region B made ₹60 crore.")],
    )
    assert r.result == 100.0
    assert r.error is None


def test_compute_from_evidence_single_chunk_subtraction_still_refuses():
    """SUBTRACTION is order-sensitive (a - b != b - a): guessing which of
    two co-located values is the minuend could flip a sign and turn a true
    claim into a false CONTRADICTED verdict. Must refuse, not guess."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.SUBTRACTION,
        [("E1", "Q1 revenue was ₹100 crore. Q2 revenue was ₹120 crore.")],
    )
    assert r.result is None
    assert "ambiguous" in r.error


def test_compute_from_evidence_single_chunk_three_values_still_refuses():
    """Three candidate values for a two-operand op is still ambiguous even
    for an order-safe operation — only an exact count match auto-resolves."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", "Q1 was 100 crore, Q2 was 120 crore, Q3 was 130 crore.")],
    )
    assert r.result is None
    assert "ambiguous" in r.error


def test_compute_from_evidence_single_chunk_unit_mismatch_still_refuses():
    """crore vs lakh differ 100x in magnitude despite sharing a "₹" prefix
    (see extract_labeled_values' currency+scale combination). The single-
    evidence split declines on the mismatch and falls through to the
    strict per-item path, which refuses too (as "ambiguous", since it
    can't tell which of the two co-located values it's meant to trust) —
    either refusal reason is fine; silently computing one is not."""
    r = calc_utils.compute_from_evidence(
        CalculationOperation.PERCENTAGE_CHANGE,
        [("E1", "Q1 revenue was ₹100 crore. Q2 revenue was ₹12 lakh.")],
    )
    assert r.result is None
    assert r.error is not None
