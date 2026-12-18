"""Resource ceilings for ingesting an untrusted file.

An upload is capped at MAX_UPLOAD_MB bytes, but bytes are not the cost: a 1 MB PNG
can declare 24000x24000 pixels, a 5 MB .docx can inflate to gigabytes, a 100 KB PDF
can declare a 200 m wide page, and a 200 MB text file becomes 250k embedding calls.
Each guard below rejects the file with a message that is safe to show the user
(IngestionLimitError), BEFORE the expensive step, instead of letting the process
run out of memory and take every other request down with it.
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Optional


class IngestionLimitError(ValueError):
    """A file exceeds a configured resource ceiling. The message is written for the
    person who uploaded it, so it is stored on the document and shown as-is."""


def _setting(settings, name: str, default: int) -> int:
    try:
        return int(getattr(settings, name, default))
    except (TypeError, ValueError):
        return default


# ─── Pre-parse guards ───────────────────────────────────────────────────────

def guard_text_file(path: str, settings) -> None:
    """Plain text / CSV are read whole, so bound their size up front."""
    limit_mb = _setting(settings, "max_text_file_mb", 32)
    if limit_mb <= 0:
        return
    size = Path(path).stat().st_size
    if size > limit_mb * 1024 * 1024:
        raise IngestionLimitError(
            f"Text/CSV file is {size // (1024 * 1024)} MB; the limit is {limit_mb} MB. "
            "Split it into smaller files."
        )


def guard_zip_container(path: str, settings) -> None:
    """DOCX and XLSX are zip files, and a zip bomb is a few KB that inflates to GBs.
    Reject by the sizes the archive DECLARES before any member is decompressed."""
    max_mb = _setting(settings, "max_zip_uncompressed_mb", 512)
    max_members = _setting(settings, "max_zip_members", 20000)
    if max_mb <= 0 and max_members <= 0:
        return
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except zipfile.BadZipFile:
        return  # not a zip: the real parser will report that in its own words
    if max_members > 0 and len(infos) > max_members:
        raise IngestionLimitError(
            f"The file contains {len(infos)} internal parts; the limit is {max_members}."
        )
    declared = sum(i.file_size for i in infos)
    if max_mb > 0 and declared > max_mb * 1024 * 1024:
        raise IngestionLimitError(
            f"The file would expand to {declared // (1024 * 1024)} MB when opened; "
            f"the limit is {max_mb} MB."
        )


def guard_image_dimensions(width: int, height: int, settings) -> None:
    """Reject by declared pixel count. Pillow's own bomb guard only raises at TWICE
    its threshold, and the decode that follows needs several bytes per pixel."""
    limit = _setting(settings, "max_image_pixels", 100_000_000)
    if limit > 0 and width * height > limit:
        raise IngestionLimitError(
            f"Image is {width}x{height} pixels ({width * height // 1_000_000} MP); "
            f"the limit is {limit // 1_000_000} MP."
        )


def guard_pdf_pages(page_count: int, settings) -> None:
    limit = _setting(settings, "max_pdf_pages", 3000)
    if limit > 0 and page_count > limit:
        raise IngestionLimitError(
            f"PDF has {page_count} pages; the limit is {limit}. Split it into parts."
        )


def render_dpi_for(page_width_pt: float, page_height_pt: float, dpi: int, settings) -> Optional[int]:
    """The DPI to rasterize a page at so the bitmap stays under max_image_pixels,
    or None when even a thumbnail-grade render would not (a page declared hundreds
    of metres wide). Normal pages are returned unchanged."""
    limit = _setting(settings, "max_image_pixels", 100_000_000)
    area_pt = max(1.0, float(page_width_pt)) * max(1.0, float(page_height_pt))
    if limit <= 0 or area_pt * (dpi / 72.0) ** 2 <= limit:
        return dpi
    reduced = int((limit / area_pt) ** 0.5 * 72)
    return reduced if reduced >= 36 else None


# ─── Post-parse guard ───────────────────────────────────────────────────────

def enforce_parsed_limits(parsed, settings) -> None:
    """Bound what the parse produced, since each character becomes embedding work."""
    limit = _setting(settings, "max_document_chars", 10_000_000)
    if limit <= 0:
        return
    total = 0
    for node in parsed.nodes:
        total += len(getattr(node, "text", "") or "")
        rows = getattr(node, "table_rows", None)
        if rows:
            total += sum(len(str(cell)) for row in rows for cell in row)
        if total > limit:
            raise IngestionLimitError(
                f"The document has more than {limit:,} characters of text; split it into parts."
            )


# ─── Messages safe to show ──────────────────────────────────────────────────

_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
_PATH = re.compile(r"(?:[A-Za-z]:\\|/)(?:[\w .-]+[\\/])+[\w .-]*")
_SECRETISH = re.compile(r"\b(?:sk|pk|rk|key|token)[-_][A-Za-z0-9_-]{12,}\b|\bBearer\s+\S+", re.IGNORECASE)


def scrub_known_secrets(text: str) -> str:
    """Remove this deployment's own secret VALUES (API keys, JWT secret, admin token, DB URLs with
    credentials) from a message. The prefix patterns above only catch keys that look like `sk-...`;
    an error that echoes the configured value of any other secret needs the by-value check."""
    if not text:
        return text
    try:
        from app.core.config import get_settings
        from app.guardrails.output_guard import known_secret_values, scrub_secrets

        return scrub_secrets(text, known_secret_values(get_settings()))
    except Exception:  # noqa: BLE001 — scrubbing must not turn one error into another
        return text


def public_error(exc: BaseException, limit: int = 240) -> str:
    """Text for an error that ends up on a document, a job or a summary, i.e. where
    users and operators of OTHER roles read it.

    Our own limit errors are already user-facing. Anything else (an httpx error
    carries the internal model-server URL, an OSError a filesystem path, a provider
    error its response body) is reduced to the exception type plus a scrubbed
    excerpt; the full text stays in the server log."""
    if isinstance(exc, IngestionLimitError):
        return str(exc)
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    text = _SECRETISH.sub("[redacted]", _URL.sub("[url]", text))
    text = _PATH.sub("[path]", text)
    text = scrub_known_secrets(text)
    message = type(exc).__name__ + (f": {text}" if text else "")
    return message[:limit]
