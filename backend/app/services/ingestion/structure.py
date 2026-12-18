"""Document cleanup and structure detection, between parsing and chunking.

What the raw parse leaves behind in a long, book-like PDF:

  * running headers/footers and page numbers repeated on every page
    ("The Mahabharata", "(Sambhava Parva continued)", "412");
  * words broken across lines by soft hyphenation ("bro-\\nther");
  * headings buried in the middle of a page-sized text node, so a chunk can
    straddle two sections and its section path names only the one it STARTED in.

This module fixes those on the parsed document, so everything downstream
(chunking, retrieval, citations, summarization) sees clean, structure-bounded
text with real metadata.

Detection is driven by a small, replaceable `StructureProfile` of regexes (a
parva/part heading, a section/chapter heading, an optional sub-part marker).
A document is only treated as structured when it contains at least
`structure_min_sections` section headings; anything else is left page-oriented
and only gets the cleanup, so ordinary PDFs behave as before.
"""
from __future__ import annotations

import bisect
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from app.core.logger import get_logger
from app.core.tokens import count_tokens
from app.models.schemas import NodeType
from app.services.ingestion.document_model import DocumentNode, ParsedDocument

logger = get_logger(__name__)


# ─── Structure profile ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class StructureProfile:
    """The regexes that define a document's structure. Each is matched against a
    single stripped line. Defaults suit epic/book-style texts ("ADI PARVA",
    "SECTION LXXX", "(Sambhava Parva continued)"); swap the profile for other
    corpora without touching the algorithm."""
    # Top-level division (e.g. "ADI PARVA", "PART TWO"). group(1) = its name.
    part: re.Pattern = re.compile(r"^([A-Z][A-Z'\-]*(?: [A-Z][A-Z'\-]*){0,3}) PARVA$")
    # Numbered section (e.g. "SECTION LXXX", "CHAPTER 12"). group(2) = its number.
    section: re.Pattern = re.compile(r"^(SECTION|CHAPTER|CANTO)\s+([IVXLCDM]+|\d+)$")
    # Sub-division announced right under a section heading, or repeated as a
    # running header: "(Sambhava Parva continued)". group(1) = its name.
    subpart: re.Pattern = re.compile(r"^\(\s*([A-Z][\w'\-]*(?: [A-Z][\w'\-]*){0,3} Parva)(?:\s+continued)?\s*\)$")
    # A pure book-number line ("BOOK 8"): a boundary, not a name.
    book: re.Pattern = re.compile(r"^BOOK\s+\d+$", re.IGNORECASE)


DEFAULT_PROFILE = StructureProfile()

_PAGE_NUMBER = re.compile(
    r"^(?:page\s+)?(?:\d{1,5}|[ivxlcdm]{1,7})(?:\s*(?:of|/)\s*\d{1,5})?$|^[-–—]\s*\d{1,5}\s*[-–—]$",
    re.IGNORECASE,
)
# Upper-case roman numerals alone ("I", "V") are far more often text than a page
# number, so the case-insensitive pattern above is only trusted for lowercase /
# digits; this guard re-applies that.
_UPPER_ROMAN_ONLY = re.compile(r"^[IVXLCDM]{1,7}$")

_WORD = re.compile(r"[A-Za-z]+")


# ─── Stats ──────────────────────────────────────────────────────────────────

@dataclass
class PrepStats:
    pages: int = 0
    page_numbers_removed: int = 0
    running_lines_removed: int = 0
    running_line_samples: list[str] = field(default_factory=list)
    hyphens_joined: int = 0
    hyphens_kept: int = 0
    structured: bool = False
    section_headings: int = 0
    units: int = 0
    units_merged: int = 0
    chunks_merged: int = 0
    chunks_dropped: int = 0

    def log(self, document_id: str = "") -> None:
        logger.info(
            "Ingest cleanup%s: pages=%d page_numbers_removed=%d running_lines_removed=%d "
            "hyphens_joined=%d hyphens_kept=%d | structured=%s sections=%d units=%d "
            "units_merged=%d | chunks_merged=%d chunks_dropped=%d | running samples=%s",
            f" [{document_id}]" if document_id else "", self.pages, self.page_numbers_removed,
            self.running_lines_removed, self.hyphens_joined, self.hyphens_kept, self.structured,
            self.section_headings, self.units, self.units_merged, self.chunks_merged,
            self.chunks_dropped, self.running_line_samples[:5],
        )


# ─── Internals ──────────────────────────────────────────────────────────────

@dataclass
class _Line:
    page: int
    text: str
    order: float            # reading-order key of the node it came from
    strip: bool = False


@dataclass
class _Unit:
    part: str = ""
    subpart: str = ""
    section_no: str = ""
    lines: list[_Line] = field(default_factory=list)
    order: float = 0.0

    def tokens(self) -> int:
        return count_tokens("\n".join(ln.text for ln in self.lines))


def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", line.strip().lower()))


def _is_page_number(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 20 or _UPPER_ROMAN_ONLY.match(s):
        return False
    return bool(_PAGE_NUMBER.match(s))


def _is_structural(line: str, profile: StructureProfile) -> bool:
    s = line.strip()
    return bool(
        profile.part.match(s) or profile.section.match(s)
        or profile.subpart.match(s) or profile.book.match(s)
    )


def _title(name: str) -> str:
    return " ".join(w.capitalize() for w in name.split(" "))


def _collect_lines(doc: ParsedDocument) -> list[_Line]:
    lines: list[_Line] = []
    for node in doc.nodes:
        if node.node_type != NodeType.TEXT:
            continue
        for raw in node.text.split("\n"):
            if raw.strip():
                lines.append(_Line(page=node.page_number, text=raw.rstrip(), order=float(node.order)))
    return lines


def _mark_running_lines(
    lines: list[_Line], profile: StructureProfile, min_pages: int, stats: PrepStats,
) -> None:
    """Flag page numbers and repeated edge lines for removal.

    Only the first/last two lines of each page are considered, which is where
    running headers and footers live, so a line repeated in the BODY (a refrain,
    a stock phrase) is never touched.
    """
    by_page: dict[int, list[_Line]] = {}
    for ln in lines:
        by_page.setdefault(ln.page, []).append(ln)
    stats.pages = len(by_page)
    if len(by_page) < min_pages:
        return  # too few pages to tell a running line from ordinary text

    edge_pages: dict[str, set[int]] = {}
    for page, plines in by_page.items():
        for ln in plines[:2] + plines[-2:]:
            if _is_structural(ln.text, profile):
                continue
            if _is_page_number(ln.text):
                ln.strip = True
                stats.page_numbers_removed += 1
                continue
            if len(ln.text.strip()) <= 90:
                edge_pages.setdefault(_norm(ln.text), set()).add(page)

    running = {k for k, pages in edge_pages.items() if len(pages) >= min_pages}
    if not running:
        return
    for plines in by_page.values():
        for ln in plines[:2] + plines[-2:]:
            if not ln.strip and not _is_structural(ln.text, profile) and _norm(ln.text) in running:
                ln.strip = True
                stats.running_lines_removed += 1
                if len(stats.running_line_samples) < 8 and ln.text.strip() not in stats.running_line_samples:
                    stats.running_line_samples.append(ln.text.strip())


def _hyphenated_compounds(lines: list[_Line]) -> set[str]:
    """Real compounds that appear intact inside a line ("arjuna-vanavasa"), so a
    line-end break of the same compound keeps its hyphen."""
    found: set[str] = set()
    for ln in lines:
        if ln.strip:
            continue
        # {1,40}, not +: an unbounded run makes this quadratic (every start position scans
        # to the end of the run before failing), so 100 KB of letters with no hyphen took
        # ~80 s and held the worker. No real compound word has a 40-letter half.
        for m in re.finditer(r"[A-Za-z]{1,40}-[A-Za-z]{1,40}", ln.text):
            found.add(m.group(0).lower())
    return found


# Joining a hyphenated line copies the merged line, so an unbroken chain of them (every line of
# a file ending in a hyphen) is quadratic. Past this length the chain is cut.
_MAX_MERGED_LINE_CHARS = 4000


def _ends_with_soft_hyphen(text: str) -> bool:
    # Looks at the last two characters only. `re.search(r"[A-Za-z]-$", text)` tries every
    # start position, and on a line that keeps growing (a run of hyphenated line ends being
    # merged one into the next) that made the whole pass quadratic.
    return (
        len(text) >= 2 and text[-1] == "-" and text[-2].isascii() and text[-2].isalpha()
        and not text.endswith("--")
    )


def _dehyphenate(lines: list[_Line], stats: PrepStats) -> list[_Line]:
    """Rejoin words split across lines, in place in the stream (stripped lines
    pass through untouched and never take part in a join).

    Soft hyphenation (the line break fell inside a word) is by far the commoner
    case in typeset text, so the hyphen is dropped by default; it is kept only
    when that exact compound appears elsewhere in the document hyphenated."""
    compounds = _hyphenated_compounds(lines)
    result: list[_Line] = []
    pending: Optional[int] = None  # index in `result` of a kept line awaiting its tail
    for ln in lines:
        if ln.strip:
            result.append(ln)
            continue
        if pending is not None and len(result[pending].text) > _MAX_MERGED_LINE_CHARS:
            pending = None  # a real line is never this long; stop growing it (each join copies it)
        if pending is not None:
            prev = result[pending]
            m = re.match(r"^([a-z]+)(.*)$", ln.text.lstrip(), re.DOTALL)
            # Only the tail can hold the hyphenated word, so only the tail is searched
            # (a merged line grows with every join, and searching all of it is quadratic).
            tail = prev.text[-64:]
            left_m = re.search(r"([A-Za-z]{1,40})-$", tail)
            if m and left_m:
                left_start = len(prev.text) - len(tail) + left_m.start()
                left, right = left_m.group(1), m.group(1)
                if f"{left}-{right}".lower() in compounds:
                    sep = "-"
                    stats.hyphens_kept += 1
                else:
                    sep = ""
                    stats.hyphens_joined += 1
                merged = _Line(
                    prev.page, prev.text[:left_start] + left + sep + right + m.group(2),
                    prev.order, prev.strip,
                )
                result[pending] = merged
                pending = pending if _ends_with_soft_hyphen(merged.text) else None
                continue
            pending = None
        result.append(ln)
        if _ends_with_soft_hyphen(ln.text):
            pending = len(result) - 1
    return result


# ─── Public API ─────────────────────────────────────────────────────────────

def prepare_document(
    doc: ParsedDocument, settings, profile: StructureProfile = DEFAULT_PROFILE,
) -> PrepStats:
    """Clean `doc` in place and, when it has detectable structure, replace its
    page-sized text nodes with structure-bounded units carrying real metadata
    (`part`, `section_no`, page range). Tables and figures are left where they are."""
    stats = PrepStats()
    if not getattr(settings, "ingest_clean_enabled", True):
        return stats

    text_nodes = [n for n in doc.nodes if n.node_type == NodeType.TEXT]
    if not text_nodes:
        return stats

    lines = _collect_lines(doc)
    _mark_running_lines(
        lines, profile, int(getattr(settings, "ingest_running_line_min_pages", 4)), stats,
    )

    stats.section_headings = sum(1 for ln in lines if profile.section.match(ln.text.strip()))
    structured = (
        getattr(settings, "structure_detection_enabled", True)
        and stats.section_headings >= int(getattr(settings, "structure_min_sections", 3))
    )
    stats.structured = bool(structured)

    if structured:
        units = _build_units(lines, profile, stats)
        units = _merge_tiny_units(units, int(getattr(settings, "chunk_min_tokens", 120)), stats)
        new_nodes = [_unit_to_node(u, stats) for u in units]
        stats.units = len(new_nodes)
        non_text = [n for n in doc.nodes if n.node_type != NodeType.TEXT]
        doc.nodes = sorted(
            [n for n in new_nodes if n.text.strip()] + non_text,
            key=lambda n: (n.page_number, n.order),
        )
    else:
        _rewrite_nodes_in_place(doc, lines, stats)

    for i, n in enumerate(doc.nodes):
        n.order = i
    return stats


def _rewrite_nodes_in_place(doc: ParsedDocument, lines: list[_Line], stats: PrepStats) -> None:
    """Unstructured document: keep page-oriented nodes, just clean their text."""
    kept = [ln for ln in _dehyphenate(lines, stats) if not ln.strip]
    by_node: dict[float, list[str]] = {}
    for ln in kept:
        by_node.setdefault(ln.order, []).append(ln.text)
    survivors = []
    for node in doc.nodes:
        if node.node_type != NodeType.TEXT:
            survivors.append(node)
            continue
        text = "\n".join(by_node.get(float(node.order), []))
        if text.strip():
            node.text = text
            node.page_end = node.page_end or node.page_number
            survivors.append(node)
    doc.nodes = survivors


def _build_units(lines: list[_Line], profile: StructureProfile, stats: PrepStats) -> list[_Unit]:
    """Walk the whole stream once. Stripped lines (running headers) never reach
    the text, but they still update the part/sub-part state: a header such as
    "(Sambhava Parva continued)" is the best evidence of where we are."""
    units: list[_Unit] = []
    part = sub = ""
    cur = _Unit(order=lines[0].order if lines else 0.0)
    prev_was_section = False

    def start(section_no: str, order: float) -> None:
        nonlocal cur
        if cur.lines:
            units.append(cur)
        cur = _Unit(part=part, subpart=sub, section_no=section_no, order=order)

    for ln in _dehyphenate(lines, stats):
        keep = not ln.strip
        s = ln.text.strip()

        pm = profile.part.match(s)
        if pm:
            part, sub = _title(pm.group(1)) + " Parva", ""
            if keep:
                start("", ln.order)
                cur.lines.append(ln)
            prev_was_section = False
            continue

        sec = profile.section.match(s)
        if sec and keep:
            start(sec.group(2).upper(), ln.order)
            cur.lines.append(ln)
            prev_was_section = True
            continue

        subm = profile.subpart.match(s)
        if subm:
            sub = subm.group(1)
            # Kept only as the subtitle directly under a section heading; anywhere
            # else it is a running header and stays out of the text.
            if keep and prev_was_section:
                cur.subpart = sub
                cur.lines.append(ln)
            prev_was_section = False
            continue

        if keep and profile.book.match(s):
            start("", ln.order)
            cur.lines.append(ln)
            prev_was_section = False
            continue

        if keep:
            cur.lines.append(ln)
            prev_was_section = False
    if cur.lines:
        units.append(cur)
    return units


def _merge_tiny_units(units: list[_Unit], min_tokens: int, stats: PrepStats) -> list[_Unit]:
    """A unit under `min_tokens` (a stray title line, an empty part heading) is
    folded into a neighbour so it does not become a near-empty chunk: forward
    into the next unit of the same part when there is one (taking ITS metadata,
    since that is the real content), otherwise backward into the previous."""
    if min_tokens <= 0 or len(units) < 2:
        return units
    out: list[_Unit] = []
    i = 0
    while i < len(units):
        u = units[i]
        if u.tokens() < min_tokens:
            nxt = units[i + 1] if i + 1 < len(units) else None
            if nxt is not None and (nxt.part == u.part or not u.part or not u.section_no):
                nxt.lines = u.lines + nxt.lines
                nxt.order = min(nxt.order, u.order)
                stats.units_merged += 1
                i += 1
                continue
            if out:
                out[-1].lines.extend(u.lines)
                stats.units_merged += 1
                i += 1
                continue
        out.append(u)
        i += 1
    return out


def _unit_to_node(u: _Unit, stats: PrepStats) -> DocumentNode:
    texts: list[str] = []
    marks: list[tuple[int, int]] = []
    offset = 0
    for ln in u.lines:
        marks.append((offset, ln.page))
        texts.append(ln.text)
        offset += len(ln.text) + 1
    path_parts = [u.part, u.subpart, f"Section {u.section_no}" if u.section_no else ""]
    path = " > ".join(p for p in path_parts if p)
    pages = [ln.page for ln in u.lines] or [0]
    return DocumentNode(
        node_type=NodeType.TEXT, page_number=min(pages), text="\n".join(texts),
        section_path=path or "Front matter", order=int(u.order),
        part=u.part, section_no=u.section_no, page_end=max(pages), page_marks=marks,
    )


# ─── Chunk post-processing ──────────────────────────────────────────────────

def finalize_chunks(
    texts: list[str], chunk_size: int, min_tokens: int, stats: Optional[PrepStats] = None,
) -> list[str]:
    """Drop empty fragments and fold a tiny trailing chunk into its predecessor.

    A section whose last piece is a few words would otherwise become its own
    near-useless chunk; it is appended to the previous one when the result still
    fits comfortably (<= chunk_size + min_tokens).
    """
    out: list[str] = []
    for t in texts:
        if sum(c.isalnum() for c in t) < 3:
            if stats is not None:
                stats.chunks_dropped += 1
            continue
        out.append(t)
    if min_tokens > 0 and len(out) > 1 and count_tokens(out[-1]) < min_tokens:
        if count_tokens(out[-2]) + count_tokens(out[-1]) <= chunk_size + min_tokens:
            out[-2] = f"{out[-2]}\n{out[-1]}"
            out.pop()
            if stats is not None:
                stats.chunks_merged += 1
    return out


def pages_for_chunk(node: DocumentNode, chunk: str) -> tuple[int, int]:
    """(page_start, page_end) of a chunk cut from `node`, located by where its
    text sits in the node. Falls back to the node's own range if it cannot be
    located (e.g. the chunker rewrote whitespace)."""
    marks = node.page_marks
    if not marks:
        return node.page_number, node.page_end or node.page_number
    offsets = [m[0] for m in marks]

    def page_at(pos: int) -> int:
        return marks[max(0, bisect.bisect_right(offsets, pos) - 1)][1]

    head = chunk[:60]
    pos = node.text.find(head) if head else -1
    if pos < 0:
        tail = chunk[-60:]
        end = node.text.find(tail) if tail else -1
        if end < 0:
            return node.page_number, node.page_end or node.page_number
        end += len(tail) - 1
        start = max(0, end - len(chunk) + 1)
        return page_at(start), page_at(end)
    return page_at(pos), page_at(min(len(node.text) - 1, pos + len(chunk) - 1))
