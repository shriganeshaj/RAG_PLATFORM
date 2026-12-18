"""Section labelling regressions found on the RAGAS guide PDF.

Before the fix a stale "14 Appendix ..." table-of-contents entry, a list item ("4 Support the
full lifecycle. Beyond ..."), a code-block language tag ("PYTHON") and a code comment
("# minimal evaluation call") each became a root heading that then labelled up to twenty
pages of unrelated sections.
"""
from __future__ import annotations

import pytest

from app.services.ingestion.document_model import SectionTracker, heading_level


def _walk(lines, markdown=False):
    t = SectionTracker(markdown=markdown)
    for line in lines:
        t.observe(line)
    return t.path


@pytest.mark.parametrize("line", [
    "4 Support the full lifecycle. Beyond scoring, RAGAS also helps you generate data",
    "0.25 but are configurable.",
    "Retrieval metrics ........ 12",
    "PYTHON",
    "JSON",
    "RETRIEVAL METRICS GENERATION METRICS",
])
def test_non_headings_are_not_headings(line):
    assert heading_level(line, markdown=False) is None


@pytest.mark.parametrize("line,depth", [
    ("1 Introduction", 1),
    ("01 Introduction and Need for Evaluation", 1),
    ("2.3 The data RAGAS needs", 2),
    ("6.5.1 Metric composability", 3),
    ("INTRODUCTION", 1),
])
def test_real_headings_still_detected(line, depth):
    assert heading_level(line, markdown=False)[0] == depth


def test_code_comment_is_not_a_heading_in_pdf_text_but_is_in_markdown():
    assert heading_level("# minimal evaluation call", markdown=False) is None
    assert heading_level("# minimal evaluation call", markdown=True) == (1, "minimal evaluation call")


def test_stale_toc_root_does_not_label_later_sections():
    path = _walk([
        "14 Appendix Full 2026 Metric Taxonomy",   # from a TOC / appendix mention
        "1.1 What is Retrieval-Augmented Generation (RAG)?",
    ])
    assert path == "1.1 What is Retrieval-Augmented Generation (RAG)?"


def test_numbered_children_keep_their_real_parent():
    path = _walk(["01 Introduction", "1.1 What is RAG?", "1.2 Why evaluate"])
    assert path == "01 Introduction > 1.2 Why evaluate"


def test_sibling_chapter_replaces_previous_chapter():
    assert _walk(["1 Intro", "1.1 A", "2 Metrics", "2.1 B"]) == "2 Metrics > 2.1 B"


def test_code_label_does_not_become_a_sticky_root():
    path = _walk(["PYTHON", "def f(): pass", "9.3 Cost and latency optimization"])
    assert path == "9.3 Cost and latency optimization"


def test_contents_list_entries_are_not_sections():
    toc = ["Table of Contents", "01 Introduction", "02 What is RAGAS?", "14 Appendix Reference",
           "How to use this document",
           "Chapters 1-4 build intuition and get you running your first evaluation, then go deeper later on."]
    assert _walk(toc) == ""
    # ...and the real chapter that follows is labelled by itself, not by the last TOC entry
    assert _walk(toc + ["1.1 What is RAG?"]) == "1.1 What is RAG?"


def test_low_numbered_list_item_inside_a_later_chapter_is_not_a_heading():
    path = _walk(["10.1 Best practices", "5 Skipping cost planning"])
    assert path == "10.1 Best practices"
