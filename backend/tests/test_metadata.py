"""Tests for metadata normalization and filter validation."""
from __future__ import annotations

import pytest

from app.db.metadata_normalization import (
    normalize_id,
    normalize_metadata,
    validate_filter,
)


# -- normalize_id ----------------------------------------------------------

def test_normalize_id_strips_and_collapses_whitespace():
    assert normalize_id("  col_1  ") == "col_1"
    assert normalize_id("col\t1\n") == "col 1"


def test_normalize_id_unicode_nfkc():
    # Full-width chars normalize to ASCII under NFKC.
    assert normalize_id("ｃol_1") == "col_1"


def test_normalize_id_coerces_non_strings():
    assert normalize_id(123) == "123"


# -- normalize_metadata ----------------------------------------------------

def test_normalize_metadata_normalizes_ids_and_drops_empty():
    meta = {"collection_id": " col_1 ", "document_id": "doc_1", "note": "  ", "page": 3}
    out = normalize_metadata(meta)
    assert out["collection_id"] == "col_1"
    assert out["document_id"] == "doc_1"
    assert out["page"] == 3
    assert "note" not in out  # whitespace-only string dropped


# -- validate_filter -------------------------------------------------------

def test_validate_filter_normalizes_values():
    coll, doc = validate_filter("  col_1 ", "  doc_9 ")
    assert coll == "col_1"
    assert doc == "doc_9"


def test_validate_filter_document_optional():
    coll, doc = validate_filter("col_1")
    assert coll == "col_1"
    assert doc is None


def test_validate_filter_blank_document_becomes_none():
    coll, doc = validate_filter("col_1", "   ")
    assert doc is None


def test_validate_filter_requires_collection_id():
    with pytest.raises(ValueError):
        validate_filter("   ")


def test_validate_filter_logs_on_normalization(caplog):
    import logging

    with caplog.at_level(logging.WARNING):
        validate_filter(" col_1 ")
    assert any("normalized" in r.message for r in caplog.records)
