"""
Configurable, token-aware chunker.

Three strategies (select via `chunk_strategy`):
  - "recursive" (default): split on paragraph boundaries, packing paragraphs up
    to chunk_size, hard-splitting oversized paragraphs. Format-agnostic.
  - "section": section-aware splitting. Detect heading boundaries (Markdown
    `#`, numbered headings like `1.2 Title`, or short ALL-CAPS lines) and keep
    each section intact, sub-splitting only sections that exceed chunk_size.
    This preserves semantic units (a heading + its body) so retrieved chunks
    are self-contained, which improves retrieval precision and answer grounding
    over arbitrary fixed windows that straddle topic boundaries.
  - "outline": like "section", but built for question-and-answer and report-style
    text. Only column-0 headings count (so an indented list item inside an answer is
    never a heading), a heading is recognised for "Q12." / "Scenario 3" / "Section 4"
    / "1.2 Title" / Markdown, rules such as "=====" are dropped, a section too big for
    one chunk is split with its heading repeated on every part, and overlap is applied
    only BETWEEN PARTS OF THE SAME SECTION -- never across two unrelated questions.

All honor configurable chunk_size (approx tokens via tiktoken) and overlap.
"""
from __future__ import annotations

import re

from app.core.tokens import count_tokens, encode_ids

def _get_encoding():
    """Kept as a thin alias so `_hard_split`/`_apply_overlap` can still reach the
    encoder directly for encode/decode round-trips."""
    from app.core.tokens import _get_encoding as shared

    return shared()


def _token_len(text: str) -> int:
    return count_tokens(text)


def chunk_text(
    text: str, chunk_size: int, chunk_overlap: int, strategy: str = "recursive"
) -> list[str]:
    """Dispatch to the configured chunking strategy."""
    if strategy == "outline":
        return _chunk_outline(text, chunk_size, chunk_overlap)
    if strategy == "section":
        return _chunk_sections(text, chunk_size, chunk_overlap)
    return _chunk_recursive(text, chunk_size, chunk_overlap)


# Heading heuristics: Markdown headings, numbered headings ("2.", "3.1 Title"),
# or short ALL-CAPS / Title-Case lines acting as section titles.
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+\S")
_NUM_HEADING = re.compile(r"^\s*\d+(\.\d+)*[.)]?\s+\S")


def _is_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 120:
        return False
    if _MD_HEADING.match(line) or _NUM_HEADING.match(line):
        return True
    # Short ALL-CAPS line with no terminal punctuation reads as a section title.
    letters = [c for c in stripped if c.isalpha()]
    if letters and stripped == stripped.upper() and not stripped.endswith((".", ":", "?", "!")):
        return len(stripped.split()) <= 12
    return False


def _chunk_sections(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    """Group lines into heading-delimited sections, then size-bound each."""
    if not text.strip():
        return []

    lines = text.split("\n")
    sections: list[str] = []
    current: list[str] = []
    for line in lines:
        if _is_heading(line) and current:
            sections.append("\n".join(current).strip())
            current = [line]
        else:
            current.append(line)
    if current:
        tail = "\n".join(current).strip()
        if tail:
            sections.append(tail)

    chunks: list[str] = []
    for section in sections:
        if not section.strip():
            continue
        if _token_len(section) <= chunk_size:
            chunks.append(section)
        else:
            # Oversized section: fall back to recursive packing within it.
            chunks.extend(_chunk_recursive(section, chunk_size, chunk_overlap=0))

    if chunk_overlap > 0 and len(chunks) > 1:
        chunks = _apply_overlap(chunks, chunk_overlap)
    return chunks


# --- outline strategy ----------------------------------------------------------------------

#: A horizontal rule: one punctuation character repeated ("=======", "-----").
_RULE = re.compile(r"^\s*([=\-_*#~])\1{4,}\s*$")
#: "Q12." / "Question 7:" / "Scenario 3." / "Section 4 -" / "Chapter 2)" at column 0.
_LABELLED_HEADING = re.compile(
    r"^(?:Q(?:uestion)?|Scenario|Section|Chapter|Part|Appendix)\s*\d+[A-Za-z]?"
    r"(?:\s*[-–]\s*Q?\d+)?\s*[.):\-–]\s*\S",
    re.IGNORECASE,
)
#: "1.2 Title" / "3.1.4 Title" at column 0. At least one dot, so "2 x 80 x 8" and a
#: bare "1. item" are not headings.
_DOTTED_HEADING = re.compile(r"^\d+(?:\.\d+)+[.)]?\s+[A-Z\"'(\[]")
_OUTLINE_MAX_HEADING_CHARS = 140


def _is_outline_heading(line: str) -> bool:
    # Column 0 only: an indented "  1. SFT: ..." inside an answer is a list item.
    if not line or line[0] in (" ", "\t"):
        return False
    stripped = line.strip()
    if not stripped or len(stripped) > _OUTLINE_MAX_HEADING_CHARS:
        return False
    if _MD_HEADING.match(line) or _LABELLED_HEADING.match(stripped):
        return True
    if _DOTTED_HEADING.match(stripped) and not stripped.endswith((".", ";", ",")):
        return True
    letters = [c for c in stripped if c.isalpha()]
    if letters and stripped == stripped.upper() and not stripped.endswith((".", ":", "?", "!", ",")):
        return 1 <= len(stripped.split()) <= 12 and len(letters) >= 4
    return False


def _outline_sections(text: str) -> list[list[str]]:
    """Group lines into heading-led sections. A heading directly after another
    heading (a banner above a question) joins the same section instead of leaving
    a body-less one behind."""
    sections: list[list[str]] = []
    current: list[str] = []
    has_body = False
    for line in text.split("\n"):
        if _RULE.match(line):
            continue
        if not line.strip():
            if current:
                current.append("")
            continue
        heading = _is_outline_heading(line)
        if heading and current and has_body:
            sections.append(current)
            current, has_body = [], False
        current.append(line.rstrip())
        if not heading:
            has_body = True
    if current:
        sections.append(current)
    return sections


def _chunk_outline(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    if not text.strip():
        return []
    chunks: list[str] = []
    for lines in _outline_sections(text):
        body = "\n".join(lines).strip()
        if not body:
            continue
        if _token_len(body) <= chunk_size:
            chunks.append(body)
            continue
        # Oversized section: its leading heading line(s) are repeated on every part,
        # so a continuation chunk still says which question or section it belongs to.
        head_lines: list[str] = []
        for ln in lines:
            if not ln.strip():
                continue
            if _is_outline_heading(ln):
                head_lines.append(ln.strip())
            else:
                break
        head = "\n".join(head_lines)
        head_tokens = _token_len(head) if head else 0
        budget = max(chunk_size // 2, chunk_size - head_tokens - 1)
        rest = body[len(head):].lstrip("\n") if head and body.startswith(head) else body
        for i, part in enumerate(_chunk_recursive(rest, budget, chunk_overlap)):
            chunks.append(part if (i == 0 and not head) else f"{head}\n{part}" if head else part)
    return chunks


def _chunk_recursive(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    if not text.strip():
        return []

    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    current_tokens = 0

    # Re-tokenizing the whole growing chunk for every line made the cost lines x chunk_size
    # (a file of short lines took minutes). The running size is carried forward instead, as
    # an UPPER BOUND: joining can only merge tokens (BPE has tokens such as "|\n" and ".\n"),
    # never add them, so parts + 1 newline >= the joint count. If that bound fits, the chunk
    # certainly fits. If it does not, the exact count decides, so every decision (and so every
    # chunk boundary) is identical to tokenizing the candidate each time.
    for para in paragraphs:
        para_tokens = _token_len(para)
        if current:
            bound = current_tokens + 1 + para_tokens
            if bound <= chunk_size:
                current = f"{current}\n{para}"
                current_tokens = bound
                continue
            candidate = f"{current}\n{para}"
            exact = _token_len(candidate)
            if exact <= chunk_size:
                current, current_tokens = candidate, exact
                continue
        elif para_tokens <= chunk_size:
            current, current_tokens = para, para_tokens
            continue

        if current:
            chunks.append(current)
        if para_tokens > chunk_size:
            chunks.extend(_hard_split(para, chunk_size))
            current, current_tokens = "", 0
        else:
            current, current_tokens = para, para_tokens

    if current:
        chunks.append(current)

    if chunk_overlap > 0 and len(chunks) > 1:
        chunks = _apply_overlap(chunks, chunk_overlap)

    return chunks


def _hard_split(text: str, chunk_size: int) -> list[str]:
    enc = _get_encoding()
    if enc is None:
        words = text.split()
        approx_words_per_chunk = max(1, int(chunk_size * 0.75))
        return [
            " ".join(words[i : i + approx_words_per_chunk])
            for i in range(0, len(words), approx_words_per_chunk)
        ]
    tokens = encode_ids(enc, text)
    out = []
    for i in range(0, len(tokens), chunk_size):
        out.append(enc.decode(tokens[i : i + chunk_size]))
    return out


def _apply_overlap(chunks: list[str], overlap: int) -> list[str]:
    enc = _get_encoding()
    result = [chunks[0]]
    if enc is None:
        approx_words = max(1, int(overlap * 0.75))
        for prev, curr in zip(chunks, chunks[1:]):
            prev_words = prev.split()
            overlap_words = prev_words[-approx_words:] if len(prev_words) > approx_words else prev_words
            result.append(f"{' '.join(overlap_words)}\n{curr}")
        return result
    for prev, curr in zip(chunks, chunks[1:]):
        prev_tokens = encode_ids(enc, prev)
        overlap_tokens = prev_tokens[-overlap:] if len(prev_tokens) > overlap else prev_tokens
        overlap_text = enc.decode(overlap_tokens)
        result.append(f"{overlap_text}\n{curr}")
    return result
