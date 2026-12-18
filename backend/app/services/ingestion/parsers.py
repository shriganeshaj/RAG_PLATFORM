"""
Structure-aware, per-format parsers.

Each parser returns a `ParsedDocument` — an ordered list of typed nodes (text,
table, image) carrying their page, layout box, heading trail, and caption —
rather than flat text. That structure is what lets the rest of the pipeline
keep a table attached to its caption and a figure attached to the paragraph
that introduces it.

PDF strategy notes:
  - Tables come from pdfplumber's ruling/whitespace detection, and their
    regions are then EXCLUDED from text extraction so a table's contents are
    not indexed twice (once as garbled text, once as a real table).
  - Figures are cropped out of a RENDER of the page rather than pulled from
    embedded image XObjects. That is deliberate: a chart drawn with vector
    strokes is not an embedded image at all, so an XObject-only approach
    silently misses exactly the figures users ask about most.
  - Text is emitted in bands between the non-text regions, so reading order
    (and therefore the next/prev relationship edges) survives a page whose
    prose is interrupted by a figure.

`parse_document` is retained with its original (page_number, text) contract so
pre-multimodal callers and tests keep working.
"""
from __future__ import annotations

import csv
import io
import itertools
import threading
from pathlib import Path
from typing import Iterable, Optional

from docx import Document as DocxDocument
from pypdf import PdfReader

from app.core.config import get_settings
from app.core.logger import get_logger
from app.models.schemas import NodeType
from app.services.ingestion.document_model import (
    DocumentNode,
    ParsedDocument,
    SectionTracker,
    find_caption,
)
from app.services.ingestion.image_utils import is_blank, normalize_image
from app.services.ingestion.limits import (
    IngestionLimitError, guard_image_dimensions, guard_pdf_pages, guard_text_file,
    guard_zip_container, render_dpi_for,
)

logger = get_logger(__name__)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
SPREADSHEET_SUFFIXES = {".xlsx", ".xlsm"}

# How far above/below a figure or table we look for its caption and context,
# in PDF points (~72 per inch). 80pt ≈ 5-6 lines of body text.
_CAPTION_WINDOW_PT = 80.0
_CONTEXT_WINDOW_PT = 160.0

# A candidate figure region that has this much body text sitting inside it is
# not a figure — it is a background image, watermark, letterhead or decorative
# panel that the page's text is printed ON TOP OF. Treating one as a figure
# would exclude all that text from extraction and silently gut the document
# (observed on a real PDF: five full-width background bands tiling one page
# hid all 3076 characters of its content).
#
# A real figure carries only short labels — axis ticks, legend entries — so the
# thresholds sit well above a chart's label budget and well below a paragraph's.
_MAX_TEXT_CHARS_IN_FIGURE = 250
_MAX_TEXT_LINES_IN_FIGURE = 10


# ─── PDF ─────────────────────────────────────────────────────────────────────

def parse_pdf_structured(path: str, settings=None) -> ParsedDocument:
    settings = settings or get_settings()
    doc = ParsedDocument()

    try:
        import pdfplumber
    except ImportError:  # pragma: no cover — pdfplumber is a hard requirement
        logger.warning("pdfplumber unavailable; falling back to text-only PDF parsing.")
        return _pdf_text_only(path)

    want_tables = settings.multimodal_enabled and settings.extract_tables
    want_images = settings.multimodal_enabled and settings.extract_images
    tracker = SectionTracker(markdown=False)  # PDF text: a leading '#' is a code comment

    try:
        with pdfplumber.open(path) as pdf:
            guard_pdf_pages(len(pdf.pages), settings)
            doc.page_count = len(pdf.pages)
            for page_index, page in enumerate(pdf.pages, start=1):
                try:
                    _parse_pdf_page(
                        doc, page, page_index, tracker, settings,
                        want_tables=want_tables, want_images=want_images,
                    )
                except Exception:  # noqa: BLE001 — one bad page must not lose the document
                    logger.exception("Failed to parse page %d; skipping it.", page_index)
    except IngestionLimitError:
        raise  # a limit is a verdict on the file, not a parser failure to paper over
    except Exception:
        logger.exception("pdfplumber could not open %s; falling back to pypdf text.", path)
        return _pdf_text_only(path)

    if not doc.nodes:
        # Nothing structured came out — try the tolerant pypdf reader before
        # declaring the document empty.
        return _pdf_text_only(path)
    return doc.finalize()


def _parse_pdf_page(
    doc: ParsedDocument, page, page_number: int, tracker: SectionTracker,
    settings, want_tables: bool, want_images: bool,
) -> None:
    page_bbox = page.bbox

    table_nodes: list[DocumentNode] = []
    table_bboxes: list[tuple[float, float, float, float]] = []
    if want_tables:
        for table in _find_tables(page):
            rows = _safe_extract_table(table)
            if not _table_is_meaningful(rows):
                continue
            bbox = _clip_bbox(table.bbox, page_bbox)
            table_bboxes.append(bbox)
            table_nodes.append(
                DocumentNode(
                    node_type=NodeType.TABLE, page_number=page_number,
                    table_rows=rows, bbox=bbox,
                )
            )

    # Text lines are needed before figure regions can be finalized: whether a
    # candidate region is a figure or a background depends on how much of the
    # page's text is printed on top of it.
    try:
        lines = page.extract_text_lines() or []
    except Exception:  # noqa: BLE001 — some malformed pages break line grouping
        logger.debug("extract_text_lines failed on page %d; using extract_text.", page_number)
        lines = _lines_from_plain_text(page)

    image_regions: list[tuple[float, float, float, float]] = []
    if want_images:
        candidates = _figure_regions(page, table_bboxes, settings)
        image_regions = [r for r in candidates if not _is_background(r, lines)]
        if len(image_regions) < len(candidates):
            logger.debug(
                "Page %d: discarded %d image region(s) as background/decoration.",
                page_number, len(candidates) - len(image_regions),
            )

    blocked = table_bboxes + image_regions
    text_lines = [ln for ln in lines if not _line_in_any(ln, blocked)]

    # A page with NO text lines at all is either a genuine full-bleed figure
    # (a scanned photo) or a page whose body text was rendered as vector
    # paths rather than real font glyphs — pdfplumber's glyph-based
    # extraction can't tell those apart (both report zero characters). A
    # region that covers most of such a page is the second case far more
    # often than the first: routed through page-transcription instead of a
    # structured figure description, and reclassified to TEXT on success —
    # see vision_service.py.
    page_has_no_text = not lines

    # Crop figures now that we know which lines are captions vs. body text.
    image_nodes: list[DocumentNode] = []
    if image_regions:
        rendered = _render_page(page, settings.pdf_render_dpi)
        for region in image_regions:
            page_ocr_candidate = (
                page_has_no_text
                and settings.page_ocr_fallback_enabled
                and _region_area_ratio(region, page_bbox) >= settings.page_ocr_min_area_ratio
            )
            node = _build_image_node(
                rendered, page, region, page_number, lines, settings,
                page_ocr_candidate=page_ocr_candidate,
            )
            if node is not None:
                image_nodes.append(node)

    # Attach caption + surrounding prose to every non-text node.
    for node in table_nodes + image_nodes:
        node.caption = node.caption or _nearby_caption(node.bbox, lines)
        node.surrounding_text = _nearby_text(node.bbox, text_lines)

    # Emit text in bands separated by the non-text regions, preserving the
    # order a human reads the page in.
    regions_for_banding = sorted(blocked, key=lambda b: b[1])
    text_nodes: list[DocumentNode] = []
    for band_lines in _band_lines(text_lines, regions_for_banding):
        text_node = _text_node_from_lines(band_lines, page_number, tracker)
        if text_node is not None:
            text_nodes.append(text_node)
            doc.add(text_node)

    # A figure or table belongs to the section it is printed under — the
    # heading trail in effect at its position on the page, not the tracker's
    # end-of-page state (which would file a table under whatever section
    # happens to start below it).
    for node in table_nodes + image_nodes:
        node.section_path = node.section_path or _section_at(node, text_nodes, tracker)
        doc.add(node)


def _find_tables(page) -> list:
    try:
        return page.find_tables() or []
    except Exception:  # noqa: BLE001
        logger.debug("find_tables failed on a page; continuing without tables.")
        return []


def _safe_extract_table(table) -> list[list[str]]:
    try:
        return table.extract() or []
    except Exception:  # noqa: BLE001
        return []


# A table's region is EXCLUDED from text extraction, so a false positive does
# double damage: it invents a junk table node and it removes real prose from
# the text nodes. These thresholds are therefore tuned to reject aggressively.
_MIN_TABLE_FILL_RATIO = 0.25   # a ruling artifact is a mostly-empty grid
_MAX_TABLE_CELL_CHARS = 400    # a cell holding a paragraph is a boxed callout


def _table_is_meaningful(rows: Optional[list[list]]) -> bool:
    """Decide whether a detected grid is really a table.

    pdfplumber's ruling detection reports any bordered or whitespace-aligned
    region as a table, which on layout-heavy documents (cheatsheets, reports
    with callout boxes, multi-column papers) produces grids that are really
    paragraphs in a box — observed in practice as a "7x21 table" whose first
    cell held 600 characters of prose and whose other 146 cells were empty.

    Two signals separate the cases: a real table fills most of its grid, and
    its cells are short values rather than prose.
    """
    if not rows or len(rows) < 2:
        return False
    width = max((len(r) for r in rows), default=0)
    if width < 2:
        return False

    cells = [
        str(cell).strip() for row in rows for cell in row
        if cell is not None and str(cell).strip()
    ]
    if len(cells) < 4:
        return False

    total_slots = len(rows) * width
    if (len(cells) / total_slots) < _MIN_TABLE_FILL_RATIO:
        return False
    if max(len(c) for c in cells) > _MAX_TABLE_CELL_CHARS:
        return False
    return True


def _clip_bbox(bbox, page_bbox) -> tuple[float, float, float, float]:
    x0, top, x1, bottom = bbox
    px0, ptop, px1, pbottom = page_bbox
    return (
        max(float(x0), float(px0)), max(float(top), float(ptop)),
        min(float(x1), float(px1)), min(float(bottom), float(pbottom)),
    )


def _figure_regions(page, table_bboxes, settings) -> list[tuple[float, float, float, float]]:
    """Regions of the page that hold a figure: embedded raster placements plus
    clusters of vector drawing objects (charts, diagrams, flow charts)."""
    page_bbox = page.bbox
    scale = settings.pdf_render_dpi / 72.0
    min_w = settings.image_min_width_px / scale   # back to PDF points
    min_h = settings.image_min_height_px / scale

    candidates: list[tuple[float, float, float, float]] = []

    for img in getattr(page, "images", None) or []:
        try:
            bbox = _clip_bbox((img["x0"], img["top"], img["x1"], img["bottom"]), page_bbox)
        except (KeyError, TypeError):
            continue
        candidates.append(bbox)

    candidates.extend(_vector_clusters(page, table_bboxes, min_w, min_h))

    kept: list[tuple[float, float, float, float]] = []
    for bbox in candidates:
        x0, top, x1, bottom = bbox
        if (x1 - x0) < min_w or (bottom - top) < min_h:
            continue
        if any(_overlap_ratio(bbox, tb) > 0.5 for tb in table_bboxes):
            continue
        # Merge into an existing region when they substantially overlap, so a
        # figure composed of several stacked images becomes one node.
        merged = False
        for i, existing in enumerate(kept):
            if _overlap_ratio(bbox, existing) > 0.3:
                kept[i] = _union(existing, bbox)
                merged = True
                break
        if not merged:
            kept.append(bbox)
    return kept


def _vector_clusters(page, table_bboxes, min_w, min_h) -> list[tuple[float, float, float, float]]:
    """Group vector drawing primitives into figure-sized regions.

    A chart drawn with lines/curves/rects has no embedded image to extract, so
    without this the most information-dense element on a page is invisible to
    the pipeline.
    """
    page_bbox = page.bbox
    page_area = max(1.0, (page_bbox[2] - page_bbox[0]) * (page_bbox[3] - page_bbox[1]))

    objects = []
    for kind in ("curves", "rects", "lines"):
        for obj in (getattr(page, kind, None) or []):
            try:
                bbox = _clip_bbox((obj["x0"], obj["top"], obj["x1"], obj["bottom"]), page_bbox)
            except (KeyError, TypeError):
                continue
            area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
            # Skip page-background rectangles and hairline rules/borders.
            if area > 0.85 * page_area:
                continue
            if any(_overlap_ratio(bbox, tb) > 0.5 for tb in table_bboxes):
                continue
            objects.append(bbox)
        # A page of dense vector art can carry tens of thousands of primitives;
        # clustering them all would dominate ingestion time for no extra value.
        if len(objects) > 4000:
            logger.debug("Page has >4000 vector objects; using their union as one figure region.")
            union = objects[0]
            for bbox in objects[1:]:
                union = _union(union, bbox)
            return [union]

    if len(objects) < 4:
        return []

    # Vertical sweep: merge objects whose bands touch or nearly touch. Cheap
    # (O(n log n)) and it groups the parts of a chart — axes, bars, gridlines —
    # into one region.
    objects.sort(key=lambda b: b[1])
    clusters: list[list[float]] = []
    counts: list[int] = []
    gap = 12.0
    for bbox in objects:
        if clusters and bbox[1] <= clusters[-1][3] + gap:
            current = clusters[-1]
            clusters[-1] = list(_union(tuple(current), bbox))
            counts[-1] += 1
        else:
            clusters.append(list(bbox))
            counts.append(1)

    out = []
    for cluster, count in zip(clusters, counts):
        x0, top, x1, bottom = cluster
        if count >= 4 and (x1 - x0) >= min_w and (bottom - top) >= min_h:
            out.append((x0, top, x1, bottom))
    return out


def _union(a, b) -> tuple[float, float, float, float]:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _overlap_ratio(a, b) -> float:
    """Intersection area as a fraction of the smaller box."""
    ix0, itop = max(a[0], b[0]), max(a[1], b[1])
    ix1, ibottom = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or ibottom <= itop:
        return 0.0
    inter = (ix1 - ix0) * (ibottom - itop)
    area_a = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / min(area_a, area_b)


# PDFium (behind pdfplumber's `to_image`) is NOT thread-safe: two threads rendering
# at once make each other's "Failed to load document" - measured 110 of 120
# renders failing with four threads. Ingestion runs documents on a thread pool, so
# every render goes through this one lock. Rendering is the only PDFium use; text
# and table extraction (pdfminer) are unaffected and still run in parallel.
_PDFIUM_LOCK = threading.Lock()


def _render_page(page, dpi: int):
    """Rasterize a page once; every figure on it is cropped from this render."""
    # A page's declared size is attacker-controlled: a few thousand points wide at
    # 150 DPI is a multi-gigabyte bitmap. Scale the DPI down to the pixel ceiling,
    # or skip the render (and so the figures on that page) if it cannot fit.
    safe_dpi = render_dpi_for(
        getattr(page, "width", 612), getattr(page, "height", 792), dpi, get_settings(),
    )
    if safe_dpi is None:
        logger.warning(
            "Page %s declares an enormous size; not rasterizing it (figures on it are skipped).",
            getattr(page, "page_number", "?"),
        )
        return None
    if safe_dpi != dpi:
        logger.warning(
            "Page %s is very large; rasterizing at %d DPI instead of %d.",
            getattr(page, "page_number", "?"), safe_dpi, dpi,
        )
        dpi = safe_dpi
    try:
        with _PDFIUM_LOCK:
            return page.to_image(resolution=dpi).original
    except ImportError:
        logger.warning(
            "Could not rasterize page %s at %d DPI; figures on it will be skipped. "
            "Install pypdfium2 to enable figure extraction.",
            getattr(page, "page_number", "?"), dpi,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - one bad page must not fail the document
        # Say what actually went wrong: the old message blamed a missing package
        # even when pypdfium2 was installed and the real cause was something else.
        logger.warning(
            "Could not rasterize page %s at %d DPI (%s: %s); figures on it will be skipped.",
            getattr(page, "page_number", "?"), dpi, type(exc).__name__, str(exc)[:160],
        )
        return None


def _region_area_ratio(region, page_bbox) -> float:
    """What fraction of the page a candidate region covers — used to tell
    "this is effectively the whole page" from a bounded figure."""
    x0, top, x1, bottom = region
    px0, ptop, px1, pbottom = page_bbox
    page_area = max(1e-6, (float(px1) - float(px0)) * (float(pbottom) - float(ptop)))
    region_area = max(0.0, (x1 - x0) * (bottom - top))
    return region_area / page_area


def _build_image_node(
    rendered, page, region, page_number: int, lines, settings,
    page_ocr_candidate: bool = False,
) -> Optional[DocumentNode]:
    if rendered is None:
        return None
    page_bbox = page.bbox
    pw = max(1e-6, page_bbox[2] - page_bbox[0])
    ph = max(1e-6, page_bbox[3] - page_bbox[1])
    sx = rendered.width / pw
    sy = rendered.height / ph

    x0, top, x1, bottom = region
    # A few points of bleed keeps axis labels and legends inside the crop.
    pad = 4.0
    box = (
        max(0, int((x0 - page_bbox[0] - pad) * sx)),
        max(0, int((top - page_bbox[1] - pad) * sy)),
        min(rendered.width, int((x1 - page_bbox[0] + pad) * sx)),
        min(rendered.height, int((bottom - page_bbox[1] + pad) * sy)),
    )
    if box[2] - box[0] < settings.image_min_width_px or box[3] - box[1] < settings.image_min_height_px:
        return None

    try:
        crop = rendered.crop(box)
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        raw = buf.getvalue()
    except Exception:  # noqa: BLE001
        logger.debug("Crop failed for region %s on page %d.", region, page_number)
        return None

    data = normalize_image(raw, max_edge=settings.image_max_edge_px)
    if data is None or is_blank(data):
        return None

    return DocumentNode(
        node_type=NodeType.IMAGE, page_number=page_number,
        image_bytes=data, image_ext="png", bbox=region,
        page_ocr_candidate=page_ocr_candidate,
    )


def _section_at(
    node: DocumentNode, text_nodes: list[DocumentNode], tracker: SectionTracker
) -> str:
    """The heading trail in effect at a node's vertical position on the page."""
    if not node.bbox:
        return tracker.path
    top = node.bbox[1]
    above = [
        t for t in text_nodes
        if t.bbox and t.bbox[1] <= top and t.section_path
    ]
    if not above:
        # Nothing above it on this page — the trail carried in from earlier
        # pages still applies.
        return text_nodes[0].section_path if text_nodes else tracker.path
    return max(above, key=lambda t: t.bbox[1]).section_path


def _is_background(region, lines: list[dict]) -> bool:
    """True when a candidate figure region is really page background.

    Decided by how much body text is printed inside it. A background image or
    letterhead panel sits *behind* the page's prose, so the prose falls within
    its box; a genuine figure contains only short labels of its own. Getting
    this wrong in the permissive direction is catastrophic — every line inside
    the region would be dropped from extraction — so the test is on text
    volume, which separates the two cases cleanly.
    """
    inside = [ln for ln in lines if _line_in_any(ln, [region])]
    if not inside:
        # No text on top of it at all: a real figure, or a scanned page. Both
        # are exactly what we want to capture.
        return False
    chars = sum(len(str(ln.get("text", "")).strip()) for ln in inside)
    return chars > _MAX_TEXT_CHARS_IN_FIGURE or len(inside) > _MAX_TEXT_LINES_IN_FIGURE


def _line_in_any(line: dict, boxes: Iterable[tuple[float, float, float, float]]) -> bool:
    """True when a text line sits inside one of the given regions.

    Uses the line's vertical midpoint so a line that merely grazes a region's
    edge (a caption tucked against a figure) still counts as outside it.
    """
    mid = (float(line.get("top", 0)) + float(line.get("bottom", 0))) / 2.0
    x_mid = (float(line.get("x0", 0)) + float(line.get("x1", 0))) / 2.0
    for x0, top, x1, bottom in boxes:
        if top <= mid <= bottom and x0 <= x_mid <= x1:
            return True
    return False


def _band_lines(lines: list[dict], regions) -> list[list[dict]]:
    """Split text lines into runs separated by the non-text regions."""
    if not lines:
        return []
    ordered = sorted(lines, key=lambda ln: (float(ln.get("top", 0)), float(ln.get("x0", 0))))
    if not regions:
        return [ordered]

    bands: dict[int, list[dict]] = {}
    for line in ordered:
        mid = (float(line.get("top", 0)) + float(line.get("bottom", 0))) / 2.0
        band = sum(1 for (_, _, _, bottom) in regions if bottom < mid)
        bands.setdefault(band, []).append(line)
    return [bands[k] for k in sorted(bands)]


def _text_node_from_lines(
    lines: list[dict], page_number: int, tracker: SectionTracker
) -> Optional[DocumentNode]:
    if not lines:
        return None
    raw_lines = [str(ln.get("text", "")) for ln in lines]
    text = "\n".join(raw_lines).strip()
    if not text:
        return None

    # Walk the lines through the section tracker so this node records the
    # heading trail in effect where it begins. When nothing was open yet (the
    # top of a document), adopt the FIRST heading this node introduces rather
    # than the tracker's end state — otherwise a node spanning several sections
    # gets labelled with the last one, which reads as plainly wrong.
    section_at_start = tracker.path
    first_path = ""
    for raw in raw_lines:
        if tracker.observe(raw) and not first_path:
            first_path = tracker.path

    x0 = min(float(ln.get("x0", 0)) for ln in lines)
    x1 = max(float(ln.get("x1", 0)) for ln in lines)
    top = min(float(ln.get("top", 0)) for ln in lines)
    bottom = max(float(ln.get("bottom", 0)) for ln in lines)

    return DocumentNode(
        node_type=NodeType.TEXT, page_number=page_number, text=text,
        section_path=section_at_start or first_path, bbox=(x0, top, x1, bottom),
    )


def _nearby_caption(bbox, lines: list[dict]) -> str:
    """Find the caption printed with a figure/table.

    Looks below first (the dominant convention for figures) and then above
    (common for tables), preferring an explicitly-numbered caption.
    """
    if not bbox:
        return ""
    _, top, _, bottom = bbox
    below = [
        ln for ln in lines
        if 0 <= float(ln.get("top", 0)) - bottom <= _CAPTION_WINDOW_PT
    ]
    above = [
        ln for ln in lines
        if 0 <= top - float(ln.get("bottom", 0)) <= _CAPTION_WINDOW_PT
    ]
    below.sort(key=lambda ln: float(ln.get("top", 0)))
    above.sort(key=lambda ln: -float(ln.get("bottom", 0)))

    caption = find_caption([str(ln.get("text", "")) for ln in below])
    if caption:
        return caption
    return find_caption([str(ln.get("text", "")) for ln in above])


def _nearby_text(bbox, lines: list[dict]) -> str:
    """Body prose around a figure/table — vision context and the basis for
    `context_of` graph edges."""
    if not bbox:
        return ""
    _, top, _, bottom = bbox
    near = [
        ln for ln in lines
        if (0 <= float(ln.get("top", 0)) - bottom <= _CONTEXT_WINDOW_PT)
        or (0 <= top - float(ln.get("bottom", 0)) <= _CONTEXT_WINDOW_PT)
    ]
    near.sort(key=lambda ln: float(ln.get("top", 0)))
    text = " ".join(str(ln.get("text", "")).strip() for ln in near)
    return text[:1200]


def _lines_from_plain_text(page) -> list[dict]:
    """Degraded fallback when line grouping fails: synthesize evenly-spaced
    line boxes from plain text so banding/caption logic still has something to
    work with."""
    try:
        text = page.extract_text() or ""
    except Exception:  # noqa: BLE001
        return []
    raw = [ln for ln in text.split("\n") if ln.strip()]
    if not raw:
        return []
    height = float(page.bbox[3] - page.bbox[1])
    step = height / max(1, len(raw))
    return [
        {
            "text": ln, "x0": float(page.bbox[0]), "x1": float(page.bbox[2]),
            "top": page.bbox[1] + i * step, "bottom": page.bbox[1] + (i + 1) * step,
        }
        for i, ln in enumerate(raw)
    ]


def _pdf_text_only(path: str) -> ParsedDocument:
    """The original pypdf text path, kept as the last-resort fallback."""
    doc = ParsedDocument()
    try:
        reader = PdfReader(path, strict=False)
    except Exception:
        logger.exception("pypdf could not read %s.", path)
        return doc
    doc.page_count = len(reader.pages)
    tracker = SectionTracker(markdown=False)
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001
            text = ""
        if not text.strip():
            continue
        section_at_start = tracker.path
        for line in text.split("\n"):
            tracker.observe(line)
        doc.add(DocumentNode(
            node_type=NodeType.TEXT, page_number=i, text=text,
            section_path=section_at_start or tracker.path,
        ))
    return doc.finalize()


# ─── DOCX ────────────────────────────────────────────────────────────────────

def parse_docx_structured(path: str, settings=None) -> ParsedDocument:
    """Walk the document body in true order so tables and inline images land
    between the paragraphs they belong with, not appended at the end.

    DOCX has no page concept until rendered, so everything reports page 1 —
    the same convention the original text parser used.
    """
    settings = settings or get_settings()
    doc = ParsedDocument(page_count=1)
    guard_zip_container(path, settings)
    docx = DocxDocument(path)
    tracker = SectionTracker()

    want_tables = settings.multimodal_enabled and settings.extract_tables
    want_images = settings.multimodal_enabled and settings.extract_images

    body = docx.element.body
    # Map the body's XML children back to the python-docx wrapper objects, which
    # is the only way to get both document order and a usable API.
    from docx.table import Table as DocxTable
    from docx.text.paragraph import Paragraph as DocxParagraph

    ns_p = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"
    ns_tbl = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tbl"

    pending_lines: list[str] = []
    order_hint = 0

    def flush_text() -> None:
        nonlocal pending_lines, order_hint
        text = "\n".join(pending_lines).strip()
        pending_lines = []
        if not text:
            return
        section_at_start = tracker.path
        for line in text.split("\n"):
            tracker.observe(line)
        order_hint += 1
        doc.add(DocumentNode(
            node_type=NodeType.TEXT, page_number=1, text=text,
            section_path=section_at_start or tracker.path,
            bbox=(0.0, float(order_hint), 1.0, float(order_hint)),
        ))

    for child in body.iterchildren():
        if child.tag == ns_p:
            paragraph = DocxParagraph(child, docx)
            images = _docx_paragraph_images(paragraph, docx) if want_images else []
            if images:
                flush_text()
                for data, ext in images:
                    normalized = normalize_image(data, max_edge=settings.image_max_edge_px)
                    if normalized is None or is_blank(normalized):
                        continue
                    order_hint += 1
                    doc.add(DocumentNode(
                        node_type=NodeType.IMAGE, page_number=1,
                        image_bytes=normalized, image_ext="png",
                        section_path=tracker.path,
                        caption=paragraph.text.strip()[:300],
                        bbox=(0.0, float(order_hint), 1.0, float(order_hint)),
                    ))
            if paragraph.text.strip():
                pending_lines.append(paragraph.text)
        elif child.tag == ns_tbl and want_tables:
            flush_text()
            table = DocxTable(child, docx)
            rows = _docx_table_rows(table)
            if _table_is_meaningful(rows):
                order_hint += 1
                doc.add(DocumentNode(
                    node_type=NodeType.TABLE, page_number=1, table_rows=rows,
                    section_path=tracker.path,
                    bbox=(0.0, float(order_hint), 1.0, float(order_hint)),
                ))

    flush_text()

    # Captions in DOCX are ordinary paragraphs; adopt an adjacent one when it
    # reads like a caption, and record the surrounding prose as context.
    _attach_docx_context(doc)
    return doc.finalize()


def _docx_table_rows(table) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.rows:
        try:
            rows.append([cell.text for cell in row.cells])
        except Exception:  # noqa: BLE001 — merged/nested cells can raise
            continue
    return rows


def _docx_paragraph_images(paragraph, docx) -> list[tuple[bytes, str]]:
    """Pull image blobs referenced by a paragraph's inline drawings."""
    blip_tag = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
    embed_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
    out: list[tuple[bytes, str]] = []
    for blip in paragraph._p.iter(blip_tag):
        rid = blip.get(embed_attr)
        if not rid:
            continue
        try:
            part = docx.part.related_parts[rid]
            ext = Path(str(part.partname)).suffix.lstrip(".").lower() or "png"
            out.append((part.blob, ext))
        except Exception:  # noqa: BLE001 — a broken relationship must not stop parsing
            logger.debug("Could not resolve DOCX image relationship %s", rid)
    return out


def _attach_docx_context(doc: ParsedDocument) -> None:
    nodes = doc.nodes
    for i, node in enumerate(nodes):
        if node.node_type == NodeType.TEXT:
            continue
        neighbours = []
        if i > 0 and nodes[i - 1].node_type == NodeType.TEXT:
            neighbours.append(nodes[i - 1].text)
        if i + 1 < len(nodes) and nodes[i + 1].node_type == NodeType.TEXT:
            neighbours.append(nodes[i + 1].text)
        if not node.caption:
            candidate_lines = [ln for block in neighbours for ln in block.split("\n")]
            node.caption = find_caption(candidate_lines)
        node.surrounding_text = " ".join(neighbours)[:1200]


# ─── Spreadsheets & CSV ──────────────────────────────────────────────────────

def parse_xlsx_structured(path: str, settings=None) -> ParsedDocument:
    """Each worksheet becomes a table node; the sheet name is its caption."""
    settings = settings or get_settings()
    doc = ParsedDocument(page_count=1)
    try:
        from openpyxl import load_workbook
    except ImportError:
        logger.warning("openpyxl not installed; cannot parse %s", path)
        return doc

    guard_zip_container(path, settings)
    # read_only + values_only keeps memory flat on large workbooks.
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for index, sheet in enumerate(workbook.worksheets, start=1):
            rows: list[list[str]] = []
            for row in sheet.iter_rows(values_only=True):
                rows.append(["" if v is None else str(v) for v in row])
                if len(rows) >= 2000:  # guard against a runaway sheet
                    rows.append([f"[truncated at 2000 rows of {sheet.max_row}]"])
                    break
            if not _table_is_meaningful(rows):
                continue
            doc.add(DocumentNode(
                node_type=NodeType.TABLE, page_number=index,
                table_rows=rows, caption=f"Sheet: {sheet.title}",
                section_path=sheet.title,
            ))
        doc.page_count = max(1, len(workbook.worksheets))
    finally:
        workbook.close()
    return doc.finalize()


def parse_csv_structured(path: str, settings=None) -> ParsedDocument:
    """A CSV is a table, so index it as one rather than as a wall of text."""
    settings = settings or get_settings()
    doc = ParsedDocument(page_count=1)
    guard_text_file(path, settings)
    # Streamed: only the first 2000 rows are ever kept, so a file of millions of
    # short rows must not be materialised as a list of lists just to be sliced.
    with open(path, encoding="utf-8", errors="ignore", newline="") as handle:
        head = handle.read(8192)
        if not head.strip():
            return doc
        try:
            dialect = csv.Sniffer().sniff(head, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        handle.seek(0)
        rows = list(itertools.islice(csv.reader(handle, dialect), 2000))

    if _table_is_meaningful(rows):
        doc.add(DocumentNode(
            node_type=NodeType.TABLE, page_number=1, table_rows=rows,
            caption=Path(path).stem,
        ))
    else:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
        doc.add(DocumentNode(node_type=NodeType.TEXT, page_number=1, text=text))
    return doc.finalize()


# ─── Standalone images ───────────────────────────────────────────────────────

def parse_image_structured(path: str, filename: str, settings=None) -> ParsedDocument:
    """An uploaded image is a single image node — the vision stage gives it its
    searchable description."""
    settings = settings or get_settings()
    doc = ParsedDocument(page_count=1)
    try:
        from PIL import Image

        with Image.open(path) as probe:  # reads the header only, not the pixels
            guard_image_dimensions(probe.width, probe.height, settings)
    except IngestionLimitError:
        raise
    except Exception:  # noqa: BLE001 - an unreadable image is reported by normalize_image below
        pass
    data = normalize_image(Path(path).read_bytes(), max_edge=settings.image_max_edge_px)
    if data is None:
        logger.warning("Uploaded image %s could not be decoded.", filename)
        return doc
    doc.add(DocumentNode(
        node_type=NodeType.IMAGE, page_number=1, image_bytes=data,
        image_ext="png", caption=Path(filename).stem,
    ))
    return doc.finalize()


# ─── Plain text ──────────────────────────────────────────────────────────────

def parse_txt_structured(path: str, settings=None) -> ParsedDocument:
    doc = ParsedDocument(page_count=1)
    guard_text_file(path, settings or get_settings())
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    if text.strip():
        doc.add(DocumentNode(node_type=NodeType.TEXT, page_number=1, text=text))
    return doc.finalize()


# ─── Dispatch ────────────────────────────────────────────────────────────────

def parse_document_structured(path: str, filename: str, settings=None) -> ParsedDocument:
    """Parse into the structure-aware node representation."""
    settings = settings or get_settings()
    suffix = Path(filename).suffix.lower()

    if suffix == ".pdf":
        return parse_pdf_structured(path, settings)
    if suffix == ".docx":
        return parse_docx_structured(path, settings)
    if suffix in SPREADSHEET_SUFFIXES:
        return parse_xlsx_structured(path, settings)
    if suffix == ".csv":
        return parse_csv_structured(path, settings)
    if suffix in IMAGE_SUFFIXES:
        return parse_image_structured(path, filename, settings)
    return parse_txt_structured(path, settings)


# ─── Backward-compatible text-only API ───────────────────────────────────────
# Retained so pre-multimodal callers (and the re-index script) keep working.

def parse_pdf(path: str) -> list[tuple[int, str]]:
    """Parse PDF, tolerating truncated/malformed files via strict=False."""
    reader = PdfReader(path, strict=False)
    pages = []
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text.strip():
            pages.append((i, text))
    return pages


def parse_docx(path: str) -> list[tuple[int, str]]:
    """
    DOCX has no native page concept until rendered, so we treat the whole
    document as "page 1" — production systems either render to PDF first to
    get real pagination, or chunk by section/heading instead of page.
    """
    doc = DocxDocument(path)
    full_text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    return [(1, full_text)] if full_text.strip() else []


def parse_txt(path: str) -> list[tuple[int, str]]:
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    return [(1, text)] if text.strip() else []


def parse_document(path: str, filename: str) -> list[tuple[int, str]]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(path)
    if suffix == ".docx":
        return parse_docx(path)
    # Default to text parsing for everything else (.txt, .md, .csv, .json, etc)
    return parse_txt(path)
