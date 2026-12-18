"""
The intermediate Document Representation produced by structure extraction.

Parsers do NOT return flat text any more. They return a `ParsedDocument`: an
ordered list of `DocumentNode`s, each tagged with its modality, its position in
reading order, the heading trail it sits under, and — for figures and tables —
the layout box it occupied and the caption printed next to it.

Everything downstream (relationship graph, indexing, retrieval, generation)
reads from this one structure, so adding a new source format means writing a
parser that emits `DocumentNode`s and nothing else changes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from app.models.schemas import NodeType


@dataclass
class DocumentNode:
    """One structural unit of a parsed document, before chunking/embedding."""

    node_type: NodeType
    page_number: int
    # Reading-order index, assigned document-wide by `ParsedDocument.finalize()`.
    order: int = 0
    # For TEXT: the passage. For TABLE: unused (see `table_rows`). For IMAGE:
    # unused (the vision model fills the description in later).
    text: str = ""
    section_path: str = ""
    caption: str = ""
    bbox: Optional[tuple[float, float, float, float]] = None

    # TABLE payload — raw cell grid, first row treated as the header when it
    # looks like one.
    table_rows: Optional[list[list[str]]] = None

    # IMAGE payload — the encoded bytes (PNG/JPEG) of the extracted figure.
    image_bytes: Optional[bytes] = None
    image_ext: str = "png"
    # Filled by the vision stage.
    description: str = ""
    ocr_text: str = ""
    # True when this candidate figure region covers most of the page AND
    # pdfplumber found no real text layer on it at all — a strong signal this
    # is a page whose body text was rendered as vector paths rather than font
    # glyphs, not a genuine figure. Vision routes such a node through a
    # dedicated transcription call instead of a structured figure
    # description, and reclassifies it to NodeType.TEXT on success — see
    # vision_service.py and parsers.py's page_ocr_min_area_ratio detection.
    page_ocr_candidate: bool = False

    # Structure metadata (TEXT nodes built by structure.prepare_document). A node
    # may span several pages: `page_number` is where it starts, `page_end` where
    # it ends, and `page_marks` maps character offsets in `text` to pages so a
    # chunk cut from it can report its own page range.
    part: str = ""
    section_no: str = ""
    page_end: int = 0
    page_marks: list = field(default_factory=list)

    # Text found immediately around a figure/table in the source layout. Used
    # both as vision context and to build `context_of` graph edges.
    surrounding_text: str = ""

    def label(self) -> str:
        """Short human-readable identity used in prompts and logs."""
        if self.caption:
            return self.caption
        return f"{self.node_type.value} on page {self.page_number}"


@dataclass
class ParsedDocument:
    nodes: list[DocumentNode] = field(default_factory=list)
    page_count: int = 0

    def add(self, node: DocumentNode) -> None:
        self.nodes.append(node)

    def finalize(self) -> "ParsedDocument":
        """Sort into true reading order (page, then vertical position) and
        stamp each node with its document-wide index.

        Reading order is what makes `next`/`prev` edges meaningful, so it is
        established once here rather than being assumed by each parser.
        """
        def sort_key(n: DocumentNode) -> tuple:
            top = n.bbox[1] if n.bbox else 0.0
            left = n.bbox[0] if n.bbox else 0.0
            return (n.page_number, top, left)

        # Python's sort is stable, so nodes a parser already emitted in order
        # (and which therefore share a sort key) keep that order.
        self.nodes.sort(key=sort_key)
        for i, node in enumerate(self.nodes):
            node.order = i
        if not self.page_count:
            self.page_count = max((n.page_number for n in self.nodes), default=0)
        return self

    def by_type(self, node_type: NodeType) -> list[DocumentNode]:
        return [n for n in self.nodes if n.node_type == node_type]

    def counts(self) -> dict[str, int]:
        out = {t.value: 0 for t in NodeType}
        for n in self.nodes:
            out[n.node_type.value] += 1
        return out


# ─── Table linearization ─────────────────────────────────────────────────────

def _clean_cell(value) -> str:
    if value is None:
        return ""
    # PDF table cells routinely carry hard line breaks mid-phrase; collapse
    # them so a markdown row stays on one line and stays greppable.
    return re.sub(r"\s+", " ", str(value)).strip()


def table_to_markdown(rows: list[list[str]], max_chars: Optional[int] = None) -> str:
    """Linearize a cell grid to GitHub-flavored markdown.

    Markdown (rather than CSV or a flattened sentence stream) because it keeps
    the header aligned with every value beneath it, which is exactly the
    relationship a language model needs to answer "what was revenue in Q3" —
    and it renders directly in the dashboard with no extra work.
    """
    grid = [[_clean_cell(c) for c in row] for row in rows or [] if row is not None]
    if not grid:
        return ""

    width = max(len(row) for row in grid)
    grid = [row + [""] * (width - len(row)) for row in grid]

    # Whether the first row is a header must be decided BEFORE blank rows are
    # dropped. PDFs routinely produce tables whose header row extracts empty
    # (it was an image, or merged cells); dropping it first would silently
    # promote the first row of real data into the header and lose it.
    if any(grid[0]):
        header = [h or f"col{i + 1}" for i, h in enumerate(grid[0])]
        body = [row for row in grid[1:] if any(row)]
    else:
        header = [f"col{i + 1}" for i in range(width)]
        body = [row for row in grid if any(row)]

    if not body and not any(grid[0]):
        return ""

    lines = [
        "| " + " | ".join(c.replace("|", "\\|") for c in header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |")

    md = "\n".join(lines)
    if max_chars and len(md) > max_chars:
        # Truncate on a row boundary so the table stays parseable.
        kept: list[str] = []
        used = 0
        for line in lines:
            if used + len(line) + 1 > max_chars:
                break
            kept.append(line)
            used += len(line) + 1
        dropped = len(lines) - len(kept)
        md = "\n".join(kept) + f"\n_[table truncated — {dropped} more row(s)]_"
    return md


def table_dimensions(rows: Optional[list[list[str]]]) -> tuple[int, int]:
    if not rows:
        return (0, 0)
    return (len(rows), max((len(r) for r in rows), default=0))


# ─── Caption detection ───────────────────────────────────────────────────────

# "Figure 3:", "Fig. 2 -", "Table 12", "Chart 4", "Exhibit 1" — the conventional
# way captions are printed, in any case.
_CAPTION_RE = re.compile(
    r"^\s*(figure|fig\.?|table|chart|exhibit|diagram|image|graph|plate)\s*"
    r"([0-9]+(\.[0-9]+)*|[ivxlcIVXLC]+)?\s*[:.\-–—)]?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)


def looks_like_caption(line: str) -> bool:
    stripped = (line or "").strip()
    if not stripped or len(stripped) > 300:
        return False
    return bool(_CAPTION_RE.match(stripped))


def find_caption(lines: list[str]) -> str:
    """Pick the best caption from candidate lines near a figure/table.

    Prefers an explicitly-numbered caption ("Figure 4: ...") over a bare
    adjacent line, because the numbered form is what cross-references in the
    body text ("as shown in Figure 4") will resolve against.
    """
    for line in lines:
        if looks_like_caption(line):
            return re.sub(r"\s+", " ", line.strip())
    return ""


# References in prose to a numbered figure/table, e.g. "see Table 3",
# "shown in Figure 2.1". Drives the `references` graph edges.
_REFERENCE_RE = re.compile(
    r"\b(figure|fig\.?|table|chart|exhibit|diagram|graph)\s*"
    r"([0-9]+(?:\.[0-9]+)*)\b",
    re.IGNORECASE,
)


def extract_references(text: str) -> set[str]:
    """Return normalized reference keys ("table:3", "figure:2.1") mentioned in
    a passage."""
    out: set[str] = set()
    for kind, number in _REFERENCE_RE.findall(text or ""):
        out.add(f"{_normalize_kind(kind)}:{number}")
    return out


def caption_reference_key(caption: str) -> Optional[str]:
    """The reference key a caption declares, so a body-text mention of
    "Table 3" can be matched to the node captioned "Table 3: Revenue"."""
    match = _CAPTION_RE.match((caption or "").strip())
    if not match:
        return None
    kind, number = match.group(1), match.group(2)
    if not number or not number[0].isdigit():
        return None
    return f"{_normalize_kind(kind)}:{number}"


def _normalize_kind(kind: str) -> str:
    kind = kind.lower().rstrip(".")
    if kind in ("fig", "figure", "image", "plate", "diagram"):
        return "figure"
    if kind in ("chart", "graph"):
        return "figure"
    if kind in ("table", "exhibit"):
        return "table"
    return kind


# ─── Section tracking ────────────────────────────────────────────────────────

_MD_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(\S.*)$")
_NUM_HEADING = re.compile(r"^\s*(\d+(?:\.\d+)*)[.)]?\s+(\S.*)$")


#: A table-of-contents line: a title, a run of dot leaders, a page number.
_TOC_LEADER = re.compile(r"(?:\.\s?){4,}|…{2,}")
#: Language tags / labels that head a code block in extracted PDF text; ALL-CAPS but not headings.
_CODE_LABELS = frozenset({
    "PYTHON", "JSON", "YAML", "YML", "BASH", "SHELL", "SQL", "JAVASCRIPT", "TYPESCRIPT", "TEXT",
    "PLAINTEXT", "OUTPUT", "INPUT", "EXAMPLE", "CODE", "XML", "HTML", "CSS", "CURL", "JAVA",
})


_TOC_TITLE = re.compile(r"^(?:table of contents|contents)$", re.IGNORECASE)


def _number_key(number: str) -> tuple[int, ...]:
    """"01" / "1.2" -> (1,) / (1, 2): leading zeros ignored so "01 Intro" is the parent of "1.1"."""
    return tuple(int(part) for part in number.split("."))


def heading_level(line: str, markdown: bool = True) -> Optional[tuple[int, str]]:
    """(depth, title) when `line` reads as a heading, else None.

    Mirrors the heuristics already used by the "section" chunk strategy so
    section paths and section chunks agree on what a heading is, minus the
    shapes that read like headings but are not:

      * a numbered line whose remainder is a sentence ("4 Support the full lifecycle.
        Beyond scoring ...") is a list item, and one that starts lowercase ("0.25 but
        are configurable.") is a value in running text;
      * a table-of-contents line (dot leaders);
      * an ALL-CAPS code-block label ("PYTHON") or table header row ("RETRIEVAL METRICS
        GENERATION METRICS": a repeated word) -- neither introduces a section;
      * `# text` when `markdown` is False: in PDF-extracted text that is a code comment.
    """
    stripped = (line or "").strip()
    if not stripped or len(stripped) > 120 or _TOC_LEADER.search(stripped):
        return None

    md = _MD_HEADING.match(line) if markdown else None
    if md:
        return (len(md.group(1)), md.group(2).strip())

    num = _NUM_HEADING.match(line)
    if num:
        # "3.1.2 Title" is depth 3. Guard against ordinary numbered list items
        # by requiring a non-sentence-like remainder.
        number, title = num.group(1), num.group(2).strip()
        if (
            (title[0].isupper() or title[0].isdigit() or title[0] in "\"'([")
            and not re.search(r"[.!?]\s+\S", title)
            and not number.startswith("0.")
            and (not title.endswith((".", ";")) or len(title.split()) <= 12)
        ):
            return (number.count(".") + 1, f"{number} {title}")

    letters = [c for c in stripped if c.isalpha()]
    if letters and stripped == stripped.upper() and not stripped.endswith((".", ":", "?", "!")):
        words = stripped.split()
        if len(words) <= 12 and stripped not in _CODE_LABELS and len(set(words)) == len(words):
            return (1, stripped)
    return None


class SectionTracker:
    """Maintains the current heading trail while walking a document in order.

    `markdown=False` for sources that cannot contain markdown headings (PDF text), where a
    leading `#` is a code comment.
    """

    def __init__(self, markdown: bool = True) -> None:
        self._stack: list[tuple[int, str]] = []
        self._markdown = markdown
        self._in_toc = False
        # Highest chapter number proven by a dotted heading ("10.1" -> 10).
        self._max_chapter = 0

    def observe(self, line: str) -> bool:
        """Feed one line. Returns True if it was consumed as a heading."""
        text = (line or "").strip()
        if _TOC_TITLE.match(text):
            self._in_toc = True
            return False
        found = heading_level(line, self._markdown)
        if self._in_toc:
            # A contents list is numbered lines with no body between them. They are entries,
            # not sections; the first line of prose ends the list.
            if found is None and len(text) > 80:
                self._in_toc = False
            elif found is not None and found[0] == 1 and _NUM_HEADING.match(found[1]):
                return False
        if not found:
            return False
        depth, title = found
        num = _NUM_HEADING.match(title)
        if num:
            chapter = _number_key(num.group(1))[0]
            if depth == 1 and chapter < self._max_chapter:
                return False    # "5 Skipping cost planning" inside chapter 10: a list item
            if depth > 1:
                self._max_chapter = max(self._max_chapter, chapter)
        while self._stack and self._stack[-1][0] >= depth:
            self._stack.pop()
        num = _NUM_HEADING.match(title)
        if num:
            # A numbered heading can only sit under its own numeric ancestors. Dropping the
            # numbered entries that are not ("14 Appendix ..." left open by a table of
            # contents, then "1.1 What is RAG" under it) stops a stale root from labelling
            # every later section.
            key = _number_key(num.group(1))
            self._stack = [
                (d, t) for d, t in self._stack
                if not (m := _NUM_HEADING.match(t)) or key[: len(_number_key(m.group(1)))] == _number_key(m.group(1))
            ]
        self._stack.append((depth, title))
        return True

    @property
    def path(self) -> str:
        return " > ".join(title for _, title in self._stack)
