"""
Deterministic calculation engine (Phase 2 §7-10 of the grounded-synthesis
upgrade), plus the lighter-weight `corroborates()` confidence check it grew
out of.

Two distinct capabilities live here, for two distinct callers:

  1. `calculate()` / `compute_from_evidence()` — the actual arithmetic. Given
     a named operation and either explicit operands or a list of
     (evidence_id, text) pairs to extract operands from, this PRODUCES the
     numeric result. It never guesses: a missing operand, an ambiguous
     evidence item (more than one candidate number, no way to tell which is
     meant), a unit/currency mismatch between operands, or a division by
     zero all return a CalculationResult with `result=None` and `error` set
     — never a best-effort number. This is what Section 9 means by "the
     deterministic result wins": ClaimVerifier calls this for any claim
     classified `derived`, and if the LLM's stated number disagrees with
     what this computes, the claim is marked CONTRADICTED regardless of
     what the LLM said — see claim_verifier.py.

  2. `corroborates()` — the ORIGINAL, narrower confidence-adjustment check
     from Phase 1, kept for the case `compute_from_evidence` can't resolve
     (e.g. it can't tell which operation a claim needs, or evidence numbers
     don't cleanly map one-per-item). It does not attempt full claim
     parsing — reliably identifying "which number in a sentence is the
     computed result vs. a restated operand" for arbitrary natural-language
     claims is not tractable with a regex — so it only asks the narrower
     question "does ANY pair of evidence numbers combine to the claimed
     value", as a confidence signal, never a hard override.
"""
from __future__ import annotations

import math
import re
from typing import Optional

from app.models.schemas import CalculationOperation, CalculationResult

# (?<![A-Za-z0-9]) excludes a digit immediately preceded by a letter or
# another digit — without it, a label like "Q1" or "E2" gets its trailing
# digit read as a standalone number (a real bug this regex was rewritten to
# fix: "Q1 revenue = 100 crore" was extracting BOTH 1 and 100).
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])[-+]?\d[\d,]*\.?\d*\s*%?")
_CURRENCY_PREFIX_RE = re.compile(r"[₹$€£]")
_UNIT_WORD_RE = re.compile(r"\b(crores?|lakhs?|millions?|billions?|thousands?)\b", re.IGNORECASE)


def extract_numbers(text: str) -> list[float]:
    """Pull plain numeric values out of text, in order of appearance.
    Handles thousands separators (1,200) and a trailing percent sign (20%
    becomes 20.0, not 0.2 — claims and evidence both state percentages as
    whole numbers, e.g. "grew by 20%")."""
    values: list[float] = []
    for match in _NUMBER_RE.finditer(text or ""):
        raw = match.group(0).strip()
        if raw in ("", "-", "+", "."):
            continue
        raw = raw.rstrip("%").replace(",", "").strip()
        if not raw or raw in ("-", "+", "."):
            continue
        try:
            values.append(float(raw))
        except ValueError:
            continue
    return values


def percentage_change(old: float, new: float) -> float:
    if old == 0:
        raise ZeroDivisionError("percentage_change requires a non-zero base value")
    return (new - old) / old * 100.0


def approx_equal(a: float, b: float, rel_tol: float = 0.02, abs_tol: float = 0.5) -> bool:
    return math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol)


def corroborates(evidence_numbers: list[float], claimed_value: float) -> bool:
    """True if some pair of numbers found in the evidence combines (sum,
    absolute difference, or percentage change in either direction) to
    approximately the claimed value."""
    if len(evidence_numbers) < 2 or claimed_value is None:
        return False
    for i, a in enumerate(evidence_numbers):
        for b in evidence_numbers[i + 1:]:
            candidates = [a + b, abs(a - b)]
            for base, other in ((a, b), (b, a)):
                try:
                    candidates.append(percentage_change(base, other))
                except ZeroDivisionError:
                    pass
            if any(approx_equal(c, claimed_value) for c in candidates):
                return True
    return False


# ─── Deterministic calculation engine ──────────────────────────────────────

_TWO_OPERAND_KEYS = {
    CalculationOperation.ADDITION: ("a", "b"),
    CalculationOperation.SUBTRACTION: ("a", "b"),
    CalculationOperation.MULTIPLICATION: ("a", "b"),
    CalculationOperation.DIVISION: ("a", "b"),
    CalculationOperation.RATIO: ("a", "b"),
    CalculationOperation.PERCENTAGE_CHANGE: ("old", "new"),
    CalculationOperation.PERCENTAGE_OF: ("part", "whole"),
}
_VARIADIC_OPS = {
    CalculationOperation.SUM, CalculationOperation.AVERAGE,
    CalculationOperation.MIN, CalculationOperation.MAX,
}
# Two-operand ops where reading two values off a SINGLE evidence chunk in
# the order they appear is safe: ADDITION/MULTIPLICATION are commutative
# (order can't change the result), and PERCENTAGE_CHANGE's "old" value
# conventionally precedes "new" in prose (e.g. "Q1 revenue was 100 crore.
# Q2 revenue was 120 crore." in one retrieved paragraph). SUBTRACTION/
# DIVISION/RATIO/PERCENTAGE_OF are deliberately excluded — guessing the
# wrong order flips a sign or inverts a ratio, which could turn a true
# claim into a false CONTRADICTED verdict, worse than refusing.
_SINGLE_EVIDENCE_SAFE_OPS = {
    CalculationOperation.ADDITION,
    CalculationOperation.MULTIPLICATION,
    CalculationOperation.PERCENTAGE_CHANGE,
}


class _MissingOperand(Exception):
    pass


def _require(operands: dict, key: str) -> float:
    if key not in operands or operands[key] is None:
        raise _MissingOperand(f"missing required operand '{key}'")
    try:
        return float(operands[key])
    except (TypeError, ValueError):
        raise _MissingOperand(f"operand '{key}' is not a valid number") from None


def _err(operation: CalculationOperation, operands: dict, message: str) -> CalculationResult:
    # `operands` may contain the very value that made this an error (an
    # invalid, non-numeric operand) — coerce defensively rather than let
    # CalculationResult's `dict[str, float]` field raise a second,
    # unrelated ValidationError while trying to REPORT the first failure.
    safe_operands: dict[str, float] = {}
    for key, value in operands.items():
        try:
            safe_operands[key] = float(value)
        except (TypeError, ValueError):
            continue
    return CalculationResult(operation=operation, operands=safe_operands, error=message)


def calculate(operation: CalculationOperation, operands: dict[str, float]) -> CalculationResult:
    """Pure, deterministic arithmetic. The ONLY function that produces a
    calculated numeric `result` — everything else in this module either
    extracts operands for this or corroborates an LLM-stated one. Never
    raises: any failure (missing/invalid operand, division by zero, an
    unsupported operation) comes back as `error` set and `result=None`.

    Operand key contract:
      ADDITION/SUBTRACTION/MULTIPLICATION/DIVISION/RATIO -> {"a", "b"}
      PERCENTAGE_CHANGE                                  -> {"old", "new"}
      PERCENTAGE_OF                                      -> {"part", "whole"}
      SUM/AVERAGE/MIN/MAX                                -> {"v1", "v2", ...}
    """
    try:
        if operation in _VARIADIC_OPS:
            values = [_require(operands, k) for k in sorted(operands) if k.startswith("v")]
            if not values:
                return _err(operation, operands, "no values supplied")
            if operation == CalculationOperation.SUM:
                result = sum(values)
            elif operation == CalculationOperation.AVERAGE:
                result = sum(values) / len(values)
            elif operation == CalculationOperation.MIN:
                result = min(values)
            else:
                result = max(values)
        elif operation == CalculationOperation.DIVISION or operation == CalculationOperation.RATIO:
            a, b = _require(operands, "a"), _require(operands, "b")
            if b == 0:
                return _err(operation, operands, "division by zero")
            result = a / b
        elif operation == CalculationOperation.PERCENTAGE_CHANGE:
            old, new = _require(operands, "old"), _require(operands, "new")
            if old == 0:
                return _err(operation, operands, "percentage_change requires a non-zero base value")
            result = (new - old) / old * 100.0
        elif operation == CalculationOperation.PERCENTAGE_OF:
            part, whole = _require(operands, "part"), _require(operands, "whole")
            if whole == 0:
                return _err(operation, operands, "division by zero")
            result = part / whole * 100.0
        elif operation in _TWO_OPERAND_KEYS:
            k1, k2 = _TWO_OPERAND_KEYS[operation]
            a, b = _require(operands, k1), _require(operands, k2)
            if operation == CalculationOperation.ADDITION:
                result = a + b
            elif operation == CalculationOperation.SUBTRACTION:
                result = a - b
            else:  # MULTIPLICATION
                result = a * b
        else:
            return _err(operation, operands, f"unsupported operation: {operation}")
    except _MissingOperand as exc:
        return _err(operation, operands, str(exc))
    return CalculationResult(operation=operation, operands=dict(operands), result=round(result, 6))


def extract_labeled_values(text: str) -> list[tuple[float, str]]:
    """Every (value, unit) pair in `text`, in order of appearance. `unit` is
    "" when no recognized unit/currency token is found near the number — a
    trailing "%" is treated as unit "percent"; a leading currency symbol
    (₹/$/€/£) or a following unit word (crore, lakh, million, billion,
    thousand) is also captured, normalized to lowercase singular."""
    text = text or ""
    out: list[tuple[float, str]] = []
    for m in _NUMBER_RE.finditer(text):
        raw = m.group(0)
        has_percent = raw.rstrip().endswith("%")
        num_str = raw.rstrip("%").replace(",", "").strip()
        if not num_str or num_str in ("-", "+", "."):
            continue
        try:
            value = float(num_str)
        except ValueError:
            continue
        if has_percent:
            out.append((value, "percent"))
            continue
        prefix = text[max(0, m.start() - 2):m.start()]
        currency = _CURRENCY_PREFIX_RE.search(prefix)
        window_after = text[m.end():m.end() + 15]
        unit_after = _UNIT_WORD_RE.search(window_after)
        if unit_after:
            # A scale word (crore/lakh/million/...) is combined with a
            # currency prefix, not overridden by it — "₹100 crore" and
            # "₹12 lakh" both start with "₹" but differ by 100x in
            # magnitude, and unit-mismatch detection must still catch that
            # (a bug found via test_compute_from_evidence_single_chunk_
            # unit_mismatch_still_refuses: the old currency-takes-precedence
            # rule made "₹" alone look like agreement).
            scale = unit_after.group(0).lower().rstrip("s")
            unit = f"{currency.group(0)}{scale}" if currency else scale
            out.append((value, unit))
            continue
        if currency:
            out.append((value, currency.group(0)))
            continue
        out.append((value, ""))
    return out


# Keyword -> operation. Checked in order; the first match wins, so more
# specific phrases (e.g. "percentage change") are listed before the generic
# ones ("difference") they could otherwise be mistaken for.
def detect_operation(text: str) -> Optional[CalculationOperation]:
    """Best-effort operation classification from a claim/question's own
    wording. Rule-based (no LLM call) — matches this codebase's existing
    convention for fast, deterministic query classification (see
    services/retrieval/query_understanding.py)."""
    t = (text or "").lower()
    if "percentage of" in t or "percent of" in t or "proportion of" in t:
        return CalculationOperation.PERCENTAGE_OF
    if any(p in t for p in ("percentage change", "percent change", "% increase", "% decrease")) or (
        ("percent" in t or "%" in t)
        and any(w in t for w in ("increase", "decrease", "change", "grew", "grow", "growth", "decline", "drop"))
    ):
        return CalculationOperation.PERCENTAGE_CHANGE
    if "average" in t or "mean" in t:
        return CalculationOperation.AVERAGE
    if "ratio" in t:
        return CalculationOperation.RATIO
    if any(w in t for w in ("minimum", "lowest", "smallest")):
        return CalculationOperation.MIN
    if any(w in t for w in ("maximum", "highest", "largest")):
        return CalculationOperation.MAX
    if any(w in t for w in ("total", "sum", "combined", "altogether")):
        return CalculationOperation.SUM
    if any(w in t for w in ("multiplied", "product of")):
        return CalculationOperation.MULTIPLICATION
    if any(w in t for w in ("divided", "quotient")):
        return CalculationOperation.DIVISION
    if any(w in t for w in ("difference", "increased by", "decreased by", "more than", "fewer than")):
        return CalculationOperation.SUBTRACTION
    return None


def _try_single_evidence_split(
    operation: CalculationOperation, item: tuple[str, str],
) -> Optional[CalculationResult]:
    """For an order-safe two-operand op (see _SINGLE_EVIDENCE_SAFE_OPS),
    attempt to read both operands off ONE evidence chunk in appearance
    order, e.g. "Q1 revenue was 100 crore. Q2 revenue was 120 crore."
    Returns None (never an error result) when the chunk doesn't cleanly
    contain exactly two same-unit values — the caller falls through to the
    standard strict per-item path, which produces the normal refusal."""
    evidence_id, text = item
    labeled = extract_labeled_values(text)
    if len(labeled) != 2:
        return None
    values = [v for v, _ in labeled]
    units = [u for _, u in labeled]
    non_empty_units = {u for u in units if u}
    if len(non_empty_units) > 1:
        return None
    keys = _TWO_OPERAND_KEYS[operation]
    operands = {keys[0]: values[0], keys[1]: values[1]}
    result = calculate(operation, operands)
    result.evidence_ids = [evidence_id]
    if operation == CalculationOperation.PERCENTAGE_CHANGE:
        result.unit = "percent"
    else:
        result.unit = next(iter(non_empty_units), "")
    return result


def compute_from_evidence(
    operation: CalculationOperation, evidence_texts: list[tuple[str, str]],
) -> CalculationResult:
    """Extract operands from a list of (evidence_id, text) pairs — in the
    order they should be treated as operands (e.g. the earlier period
    first, for PERCENTAGE_CHANGE) — and compute deterministically.

    Refuses (returns `error`, never guesses) when:
      - an evidence item yields NO numeric value ("missing operand")
      - an evidence item yields MORE THAN ONE candidate value with no way
        to tell which is meant ("ambiguous operand" — see calc_utils
        module docstring: "do not perform calculations when required
        operands are ambiguous")
      - operands carry different recognized units/currencies ("unit
        mismatch") — refusing rather than silently computing 100 crore
        against 100 lakh as if they were the same number
    """
    evidence_ids = [eid for eid, _ in evidence_texts]

    if len(evidence_texts) == 1 and operation in _SINGLE_EVIDENCE_SAFE_OPS:
        single_result = _try_single_evidence_split(operation, evidence_texts[0])
        if single_result is not None:
            return single_result

    values: list[float] = []
    units: list[str] = []
    for evidence_id, text in evidence_texts:
        labeled = extract_labeled_values(text)
        if not labeled:
            return CalculationResult(
                operation=operation, evidence_ids=evidence_ids,
                error=f"missing operand: no numeric value found in evidence {evidence_id}",
            )
        if len(labeled) > 1:
            return CalculationResult(
                operation=operation, evidence_ids=evidence_ids,
                error=(
                    f"ambiguous operand: evidence {evidence_id} contains "
                    f"{len(labeled)} candidate numeric values"
                ),
            )
        value, unit = labeled[0]
        values.append(value)
        units.append(unit)

    non_empty_units = {u for u in units if u}
    if len(non_empty_units) > 1:
        return CalculationResult(
            operation=operation, evidence_ids=evidence_ids,
            error=f"unit mismatch: {', '.join(sorted(non_empty_units))}",
        )

    if operation in _VARIADIC_OPS:
        operands = {f"v{i + 1}": v for i, v in enumerate(values)}
    else:
        if len(values) < 2:
            return CalculationResult(
                operation=operation, evidence_ids=evidence_ids,
                error=f"{operation.value} requires two values, found {len(values)}",
            )
        keys = _TWO_OPERAND_KEYS.get(operation, ("a", "b"))
        operands = {keys[0]: values[0], keys[1]: values[1]}

    result = calculate(operation, operands)
    result.evidence_ids = evidence_ids
    if operation in (CalculationOperation.PERCENTAGE_CHANGE, CalculationOperation.PERCENTAGE_OF):
        result.unit = "percent"
    else:
        result.unit = next(iter(non_empty_units), "")
    return result
