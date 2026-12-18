"""
Metadata normalization & filter validation.

Exact-match metadata filters (collection_id, document_id) silently return zero
results when the value stored at ingestion differs from the value sent at query
time by something invisible — trailing whitespace, casing, smart quotes. That
looks like "retrieval is broken" but is really a metadata mismatch.

The fixes here are applied symmetrically at BOTH ingestion and query time:
  - normalize_id()       : canonical form for id-like values
  - normalize_metadata() : normalize a whole metadata dict
  - validate_filter()    : validate + normalize a query filter, logging issues
"""
from __future__ import annotations

import unicodedata
from typing import Any, Optional

from app.core.logger import get_logger

logger = get_logger(__name__)

# Keys whose values are exact-match identifiers (case/space sensitive in store).
ID_KEYS = {"collection_id", "document_id", "chunk_id"}


def normalize_id(value: Any) -> str:
    """Canonicalize an identifier: unicode-normalize, strip, collapse spaces."""
    text = unicodedata.normalize("NFKC", str(value)).strip()
    return " ".join(text.split())


def normalize_value(key: str, value: Any) -> Any:
    if value is None:
        return None
    if key in ID_KEYS or isinstance(value, str):
        normalized = normalize_id(value) if key in ID_KEYS else _normalize_str(value)
        return normalized
    return value


def _normalize_str(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def normalize_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized copy of a metadata dict. Empty/None values dropped."""
    out: dict[str, Any] = {}
    for key, value in metadata.items():
        norm = normalize_value(key, value)
        if norm is None or (isinstance(norm, str) and norm == ""):
            continue
        out[key] = norm
    return out


def validate_filter(
    collection_id: str, document_id: Optional[str] = None
) -> tuple[str, Optional[str]]:
    """Validate + normalize a retrieval filter. Raises ValueError on an empty
    collection_id; logs when normalization actually changed a value (a likely
    source of silent zero-result mismatches)."""
    if not collection_id or not str(collection_id).strip():
        raise ValueError("collection_id is required for retrieval.")

    norm_collection = normalize_id(collection_id)
    if norm_collection != str(collection_id):
        logger.warning(
            "Filter collection_id normalized %r -> %r (mismatch risk).",
            collection_id, norm_collection,
        )

    norm_document = None
    if document_id is not None and str(document_id).strip():
        norm_document = normalize_id(document_id)
        if norm_document != str(document_id):
            logger.warning(
                "Filter document_id normalized %r -> %r (mismatch risk).",
                document_id, norm_document,
            )

    logger.debug(
        "Validated filter: collection_id=%r document_id=%r", norm_collection, norm_document
    )
    return norm_collection, norm_document
