"""
Query Understanding: read the modality intent out of a question.

"What does the architecture diagram show?" and "what were Q3 revenues?" want
different kinds of evidence, but they compete in one vector space where a
figure's description and a table's markdown are just more text. This stage
detects that intent and hands retrieval a *preference*, which is applied as a
score boost after fusion.

Deliberately rule-based and LLM-free. It runs on the hot path of every query,
the vocabulary is small and closed, and a wrong LLM guess here would silently
reshape retrieval for the whole request — the same failure mode that keeps
query rewriting off by default.

A preference is never a filter: asking about a chart should still retrieve the
paragraph that discusses it. Hard filtering only happens when the caller
explicitly passes `modalities` on the request.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.logger import get_logger
from app.models.schemas import NodeType
from app.services.ingestion.document_model import extract_references

logger = get_logger(__name__)

_IMAGE_TERMS = {
    "image", "images", "figure", "figures", "fig", "picture", "pictures",
    "photo", "photos", "photograph", "diagram", "diagrams", "chart", "charts",
    "graph", "graphs", "plot", "plots", "screenshot", "screenshots",
    "illustration", "illustrations", "drawing", "drawings", "flowchart",
    "visual", "visuals", "infographic", "map", "maps", "logo", "schematic",
}

_TABLE_TERMS = {
    "table", "tables", "row", "rows", "column", "columns", "cell", "cells",
    "spreadsheet", "sheet", "matrix", "tabular", "grid",
}

# Questions whose answer is characteristically a number read off a table.
_NUMERIC_TERMS = {
    "how much", "how many", "total", "sum", "average", "percentage", "percent",
    "rate", "figure for", "value of", "amount", "count of", "revenue", "cost",
    "price", "quantity", "score for",
}


@dataclass
class QueryIntent:
    """What kind of evidence this question is asking for."""

    # Modalities to boost. Empty means no preference was detected.
    preferred_modalities: list[NodeType] = field(default_factory=list)
    # Explicit cross-references found in the query ("table:3", "figure:2.1").
    references: set[str] = field(default_factory=set)
    # Why the preference fired — surfaced in traces so a surprising ranking is
    # explainable rather than mysterious.
    reason: str = ""

    @property
    def has_preference(self) -> bool:
        return bool(self.preferred_modalities)


def understand(query: str) -> QueryIntent:
    text = (query or "").lower()
    if not text.strip():
        return QueryIntent()

    words = set(re.findall(r"[a-z]+", text))
    reasons: list[str] = []
    preferred: list[NodeType] = []

    image_hits = words & _IMAGE_TERMS
    if image_hits:
        preferred.append(NodeType.IMAGE)
        reasons.append(f"image terms: {', '.join(sorted(image_hits))}")

    table_hits = words & _TABLE_TERMS
    numeric_hits = {phrase for phrase in _NUMERIC_TERMS if phrase in text}
    if table_hits or numeric_hits:
        preferred.append(NodeType.TABLE)
        detail = ", ".join(sorted(table_hits | numeric_hits))
        reasons.append(f"table/numeric terms: {detail}")

    references = extract_references(query)
    if references:
        # "see Table 3" names the modality outright.
        for ref in references:
            kind = NodeType.TABLE if ref.startswith("table:") else NodeType.IMAGE
            if kind not in preferred:
                preferred.append(kind)
        reasons.append(f"explicit reference: {', '.join(sorted(references))}")

    intent = QueryIntent(
        preferred_modalities=preferred, references=references,
        reason="; ".join(reasons),
    )
    if intent.has_preference:
        logger.debug(
            "Query understanding: prefer %s (%s)",
            [m.value for m in preferred], intent.reason,
        )
    return intent
