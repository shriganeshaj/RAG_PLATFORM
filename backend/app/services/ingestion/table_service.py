"""
Table indexing: build the searchable text that represents a table.

A table's markdown alone retrieves well for lookups that name a column or a
value, and badly for questions phrased in prose ("which region grew fastest?"),
because the query shares almost no vocabulary with a grid of numbers. So the
indexed blob leads with the words a person would actually search — the caption,
the heading trail, the column headers — and only then the grid itself.

TABLE_SUMMARIZATION_ENABLED adds an LLM-written sentence on top, which closes
most of the remaining gap at the cost of one call per table.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Optional

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import TABLE_SUMMARY_SYSTEM_PROMPT, TABLE_SUMMARY_TEMPLATE
from app.services.ingestion.document_model import (
    DocumentNode,
    table_dimensions,
    table_to_markdown,
)

logger = get_logger(__name__)


def split_table_nodes(node: DocumentNode, settings=None) -> list[DocumentNode]:
    """Split a LARGE table into row groups that each carry the header.

    Small tables stay whole -- a half a table answers nothing, and the original
    design rested on that. It stops being true when a table outgrows what search
    and the prompt can hold: the searchable text is truncated at
    `table_max_markdown_chars`, so every row past that point was invisible to
    keyword and vector search, and the full grid went into the prompt as one
    block that could crowd out everything else (or be dropped whole by the context
    budget).

    Each group repeats the header row, so a value is always read against the
    column (and unit) that gives it meaning, and its caption names the rows it
    holds ("... (rows 31-60 of 120)"). Groups are cut on row boundaries.

    A table is split only when its markdown exceeds `table_split_max_chars` AND it
    has more than `table_split_min_rows` data rows; otherwise [node] is returned
    unchanged.
    """
    settings = settings or get_settings()
    if not getattr(settings, "table_split_enabled", False) or not node.table_rows:
        return [node]
    limit = int(getattr(settings, "table_split_max_chars", 0) or 0)
    min_rows = int(getattr(settings, "table_split_min_rows", 12) or 12)
    rows = [r for r in node.table_rows if r is not None]
    if limit <= 0 or len(rows) < 2:
        return [node]
    header, body = rows[0], rows[1:]
    if len(body) <= min_rows or len(table_to_markdown(rows)) <= limit:
        return [node]
    # A header-less grid (first row empty) cannot be repeated meaningfully.
    if not any(str(c).strip() for c in header):
        return [node]

    groups: list[list[list[str]]] = []
    current: list[list[str]] = []
    for row in body:
        trial = table_to_markdown([header] + current + [row])
        if current and len(trial) > limit and len(current) >= max(3, min_rows // 3):
            groups.append(current)
            current = []
        current.append(row)
    if current:
        groups.append(current)
    if len(groups) < 2:
        return [node]

    out: list[DocumentNode] = []
    start = 1
    for group in groups:
        end = start + len(group) - 1
        label = f"rows {start}-{end} of {len(body)}"
        out.append(replace(
            node,
            table_rows=[header] + group,
            caption=f"{node.caption} ({label})".strip() if node.caption else f"({label})",
        ))
        start = end + 1
    return out


def build_table_markdown(node: DocumentNode, settings=None) -> str:
    settings = settings or get_settings()
    return table_to_markdown(node.table_rows or [], max_chars=None)


def build_table_index_text(
    node: DocumentNode, markdown: str, summary: str = "", settings=None
) -> str:
    """Compose the blob that gets embedded and keyword-indexed for a table."""
    settings = settings or get_settings()
    rows, cols = table_dimensions(node.table_rows)

    parts: list[str] = []
    header = "[TABLE]"
    if node.caption:
        header += f" {node.caption}"
    parts.append(header)
    if node.section_path:
        parts.append(f"Section: {node.section_path}")
    parts.append(f"Dimensions: {rows} rows x {cols} columns")

    # Column headers repeated as plain prose: they are the highest-signal terms
    # in the whole table and this makes them survive any downstream truncation.
    headers = _header_row(node.table_rows)
    if headers:
        parts.append(f"Columns: {', '.join(headers)}")
    if summary:
        parts.append(summary)
    if node.surrounding_text:
        parts.append(f"Context: {node.surrounding_text[:400]}")

    body = markdown
    limit = settings.table_max_markdown_chars
    if limit and len(body) > limit:
        body = table_to_markdown(node.table_rows or [], max_chars=limit)
    parts.append(body)

    return "\n".join(p for p in parts if p).strip()


def _header_row(rows: Optional[list[list[str]]]) -> list[str]:
    if not rows:
        return []
    return [str(c).strip() for c in rows[0] if c and str(c).strip()]


def summarize_table(node: DocumentNode, markdown: str, settings=None) -> str:
    """One-line LLM summary of a table. Returns "" on any failure — a missing
    summary degrades recall slightly; a raised exception would lose the whole
    document."""
    settings = settings or get_settings()
    if not settings.table_summarization_enabled:
        return ""
    if not markdown.strip():
        return ""

    caption_suffix = f' "{node.caption}"' if node.caption else ""
    section_suffix = f" (section: {node.section_path})" if node.section_path else ""
    try:
        summary = chat_completion(
            messages=[
                {"role": "system", "content": TABLE_SUMMARY_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": TABLE_SUMMARY_TEMPLATE.format(
                        caption_suffix=caption_suffix,
                        section_suffix=section_suffix,
                        # Cap what we send: the first rows establish the shape,
                        # and a 2000-row table would blow the context window.
                        table_markdown=markdown[:6000],
                    ),
                },
            ],
            temperature=0.0,
            max_tokens=200,
        )
        return (summary or "").strip()
    except Exception:  # noqa: BLE001 — never fail ingestion on a summary
        logger.warning("Table summarization failed; indexing without it.", exc_info=True)
        return ""


def build_image_index_text(node: DocumentNode) -> str:
    """Compose the blob that represents an image node in the index.

    Returns "" when the figure yielded nothing searchable at all (vision off or
    failed, no caption, no surrounding prose) — the caller drops those rather
    than seeding the index with entries that can only ever be false positives.
    """
    parts: list[str] = []
    header = "[FIGURE]"
    if node.caption:
        header += f" {node.caption}"
    parts.append(header)
    if node.section_path:
        parts.append(f"Section: {node.section_path}")
    if node.description:
        parts.append(node.description)
    elif node.surrounding_text:
        # No description available — index on the prose printed around it, which
        # at least lets the figure be found alongside its own discussion.
        parts.append(f"Context: {node.surrounding_text[:600]}")

    has_content = bool(node.caption or node.description or node.surrounding_text)
    return "\n".join(p for p in parts if p).strip() if has_content else ""
