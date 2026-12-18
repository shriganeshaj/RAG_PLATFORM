"""Citation accuracy: do an answer's cited sources point at the right place?

A citation here is the (document, parva, section, page range) a returned source
carries. An item in a benchmark lists the places a correct answer must come from:

    "expected_citations": [
        {"document_id": "doc_x", "parva": "Adi Parva", "section_no": "LXXX", "page": 87}
    ]

Every key an expectation names must match; keys it omits are ignored, so a loose
expectation ("anywhere in Adi Parva") and a tight one ("Section LXXX, page 87")
use the same format. Scoring is mechanical: no model is asked whether a citation
"looks right".

  recall    - the share of expected places that at least one source covers
  precision - the share of returned sources that cover at least one expected place
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional


def _get(source: Any, key: str, default=None):
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


def _norm(value) -> str:
    return " ".join(str(value or "").lower().split())


def _page_range(source: Any) -> tuple[int, int]:
    start = int(_get(source, "page_number", 0) or 0)
    end = int(_get(source, "page_end", 0) or 0) or start
    return start, max(start, end)


def source_matches(source: Any, expected: Mapping) -> bool:
    """True when `source` satisfies every key `expected` specifies."""
    if "document_id" in expected and _norm(_get(source, "document_id")) != _norm(expected["document_id"]):
        return False
    if "parva" in expected and _norm(_get(source, "parva")) != _norm(expected["parva"]):
        return False
    if "section_no" in expected and _norm(_get(source, "section_no")) != _norm(expected["section_no"]):
        return False
    if "page" in expected or "pages" in expected:
        lo, hi = _page_range(source)
        wanted = expected.get("pages") or [expected["page"], expected["page"]]
        want_lo, want_hi = int(wanted[0]), int(wanted[-1])
        if hi < want_lo or lo > want_hi:     # ranges must overlap
            return False
    return True


def citation_accuracy(sources: Iterable[Any], expected: Optional[Iterable[Mapping]]) -> Optional[dict]:
    """None when the item declares no expected citations (nothing to grade)."""
    expected = list(expected or [])
    if not expected:
        return None
    sources = list(sources or [])
    covered = sum(1 for exp in expected if any(source_matches(s, exp) for s in sources))
    useful = sum(1 for s in sources if any(source_matches(s, exp) for exp in expected))
    recall = covered / len(expected)
    precision = (useful / len(sources)) if sources else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "recall": round(recall, 3), "precision": round(precision, 3), "f1": round(f1, 3),
        "n_expected": len(expected), "n_sources": len(sources),
    }
