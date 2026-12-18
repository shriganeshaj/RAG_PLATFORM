"""Tests for the configurable chunker (recursive + section-aware)."""
from __future__ import annotations

import pytest

from app.services.ingestion.chunker import _is_heading, chunk_text


# -- Recursive strategy ----------------------------------------------------

def test_recursive_empty_text_returns_empty():
    assert chunk_text("", 100, 0) == []
    assert chunk_text("   \n  ", 100, 0) == []


def test_recursive_packs_small_paragraphs_together():
    text = "Para one.\nPara two.\nPara three."
    chunks = chunk_text(text, chunk_size=100, chunk_overlap=0, strategy="recursive")
    assert len(chunks) == 1
    assert "Para one." in chunks[0] and "Para three." in chunks[0]


def test_recursive_splits_when_exceeding_chunk_size():
    # Tiny chunk_size forces multiple chunks.
    text = "\n".join(f"sentence number {i} with several words" for i in range(20))
    chunks = chunk_text(text, chunk_size=10, chunk_overlap=0, strategy="recursive")
    assert len(chunks) > 1


# -- Heading detection -----------------------------------------------------

def test_is_heading_detects_markdown_and_numbered_and_caps():
    assert _is_heading("# Introduction")
    assert _is_heading("## 1.2 Background")
    assert _is_heading("2. Methodology")
    assert _is_heading("OVERVIEW")
    assert not _is_heading("This is a normal sentence that ends with a period.")
    assert not _is_heading("")
    assert not _is_heading("a" * 200)


# -- Section strategy ------------------------------------------------------

def test_section_strategy_splits_on_headings():
    text = (
        "# Section A\n"
        "Content of section A here.\n"
        "# Section B\n"
        "Content of section B here.\n"
        "# Section C\n"
        "Content of section C."
    )
    chunks = chunk_text(text, chunk_size=100, chunk_overlap=0, strategy="section")
    assert len(chunks) == 3
    assert chunks[0].startswith("# Section A")
    assert chunks[1].startswith("# Section B")
    assert chunks[2].startswith("# Section C")


def test_section_keeps_heading_with_its_body():
    text = "# Title\nbody line one\nbody line two"
    chunks = chunk_text(text, chunk_size=100, chunk_overlap=0, strategy="section")
    assert len(chunks) == 1
    assert "# Title" in chunks[0] and "body line two" in chunks[0]


def test_section_subsplits_oversized_section():
    big_body = "\n".join(f"line {i} with several words here" for i in range(40))
    text = f"# Big\n{big_body}"
    chunks = chunk_text(text, chunk_size=10, chunk_overlap=0, strategy="section")
    assert len(chunks) > 1


def test_unknown_strategy_falls_back_to_recursive():
    text = "Para one.\nPara two."
    assert chunk_text(text, 100, 0, strategy="bogus") == chunk_text(text, 100, 0, strategy="recursive")


# -- "outline" strategy: question/section-led corpora (interview guides, FAQs, numbered notes) --

_GUIDE = """=====================================
SECTION 1 - BASICS
=====================================

Q1. What is a token?
A token is the unit of text a model reads, usually a word piece.

Q2. What is an embedding?
An embedding is a vector that represents meaning.

=====================================
SECTION 2 - ADVANCED
=====================================

Q3. What is LoRA?
  1. Freeze the base weights.
  2. Train small low-rank adapters.
"""


def test_outline_keeps_each_question_with_its_answer():
    from app.services.ingestion.chunker import chunk_text
    chunks = chunk_text(_GUIDE, 800, 100, strategy="outline")
    q1 = next(c for c in chunks if "Q1." in c)
    assert "unit of text a model reads" in q1             # heading and body stay together
    assert "Q2." not in q1                                # but one question per chunk
    assert any("Q2." in c and "vector that represents meaning" in c for c in chunks)


def test_outline_banner_joins_the_first_question_instead_of_standing_alone():
    from app.services.ingestion.chunker import chunk_text
    chunks = chunk_text(_GUIDE, 800, 100, strategy="outline")
    assert not any(c.strip().startswith("SECTION") and "Q" not in c for c in chunks)
    assert any("SECTION 2 - ADVANCED" in c and "Q3." in c for c in chunks)


def test_outline_indented_list_items_are_not_headings():
    from app.services.ingestion.chunker import chunk_text
    chunks = chunk_text(_GUIDE, 800, 100, strategy="outline")
    q3 = next(c for c in chunks if "Q3." in c)
    assert "1. Freeze the base weights." in q3 and "2. Train small low-rank adapters." in q3


def test_outline_oversized_section_repeats_its_heading_on_every_part():
    from app.services.ingestion.chunker import chunk_text
    body = " ".join(f"sentence{i} carries some words about topic." for i in range(400))
    chunks = chunk_text(f"Q9. A very long answer?\n{body}", 120, 10, strategy="outline")
    assert len(chunks) > 2
    assert all(c.startswith("Q9. A very long answer?") for c in chunks)


def test_outline_empty_and_headingless_text():
    from app.services.ingestion.chunker import chunk_text
    assert chunk_text("   \n ", 800, 100, strategy="outline") == []
    plain = "Just a paragraph of prose with no headings at all."
    assert chunk_text(plain, 800, 100, strategy="outline") == [plain]


def test_outline_is_an_accepted_config_value():
    from app.core.config import Settings
    assert Settings(chunk_strategy="outline").chunk_strategy == "outline"
    with pytest.raises(Exception):
        Settings(chunk_strategy="bogus")
