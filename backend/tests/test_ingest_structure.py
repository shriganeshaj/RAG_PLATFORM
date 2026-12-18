"""Ingestion cleanup + structure detection (services/ingestion/structure.py)."""
from types import SimpleNamespace

from app.db.metadata_store import MetadataStore
from app.models.schemas import Chunk, NodeType
from app.services.ingestion.document_model import DocumentNode, ParsedDocument
from app.services.ingestion.structure import finalize_chunks, pages_for_chunk, prepare_document, PrepStats

SETTINGS = SimpleNamespace(
    ingest_clean_enabled=True, ingest_running_line_min_pages=4,
    structure_detection_enabled=True, structure_min_sections=3, chunk_min_tokens=20,
)


def _doc(pages: list[list[str]]) -> ParsedDocument:
    doc = ParsedDocument()
    for i, lines in enumerate(pages, start=1):
        doc.add(DocumentNode(node_type=NodeType.TEXT, page_number=i, text="\n".join(lines)))
    return doc.finalize()


def _texts(doc):
    return [n.text for n in doc.nodes if n.node_type == NodeType.TEXT]


WORDS = ["amber", "birch", "cedar", "dune", "ember", "fjord", "grove", "heron"]


def test_running_headers_and_page_numbers_are_removed_but_body_repeats_are_not():
    # Body lines differ per page (a digit-only difference WOULD read as a running
    # header, e.g. "Page 12 of 300", which is exactly what we want to catch).
    pages = [
        ["The Mahabharata", f"The {WORDS[i]} opens this page with its own distinct sentence.",
         "The refrain repeats in the body, not at the edge.",
         f"And the {WORDS[-i]} closes it with something else entirely.", str(100 + i)]
        for i in range(1, 7)
    ]
    doc = _doc(pages)
    stats = prepare_document(doc, SETTINGS)
    joined = "\n".join(_texts(doc))
    assert "The Mahabharata" not in joined              # repeated edge line -> removed
    assert "101" not in joined and "106" not in joined  # page numbers -> removed
    assert joined.count("The refrain repeats") == 6     # mid-page repeats untouched
    assert stats.running_lines_removed == 6 and stats.page_numbers_removed == 6


def test_too_few_pages_means_nothing_is_called_a_running_line():
    doc = _doc([["Same header", "text a"], ["Same header", "text b"]])
    prepare_document(doc, SETTINGS)
    assert "\n".join(_texts(doc)).count("Same header") == 2


def test_soft_hyphens_are_joined_and_real_compounds_keep_their_hyphen():
    doc = _doc([
        ["He was a great bro-", "ther to the king.", "Arjuna-vanavasa is a parva.",
         "Then Arjuna-", "vanavasa began."],
    ])
    stats = prepare_document(doc, SETTINGS)
    text = "\n".join(_texts(doc))
    assert "brother to the king." in text
    assert "Arjuna-vanavasa began." in text        # compound seen intact elsewhere -> kept
    assert stats.hyphens_joined == 1 and stats.hyphens_kept == 1


def test_a_hyphen_split_around_a_stripped_running_header_is_still_joined():
    # Page i ends with a word broken as "bro-"; page i+1 opens with the running
    # header, THEN the rest of the word. The header sits between the two halves.
    pages = [
        ["The Book", f"the {WORDS[i]} sentence opens here", f"and then the {WORDS[-i]} follows on", f"he {WORDS[i]} was a bro-"]
        if i == 0 else
        ["The Book", f"ther {WORDS[i]} continues", f"and then the {WORDS[-i]} follows on", f"he {WORDS[i]} was a bro-"]
        for i in range(0, 6)
    ]
    doc = _doc(pages)
    prepare_document(doc, SETTINGS)
    joined = "\n".join(_texts(doc))
    assert "he " + WORDS[0] + " was a brother " + WORDS[1] + " continues" in joined
    assert "The Book" not in joined


def _structured_pages():
    return [
        ["THE MAHABHARATA", "ADI PARVA", "SECTION I", "Om! First section text " + "alpha " * 40],
        ["more of section one " + "beta " * 40, "SECTION II", "(Pauloma Parva)", "second text " + "gamma " * 40],
        ["(Pauloma Parva continued)", "still section two " + "delta " * 40, "SECTION III",
         "(Pauloma Parva continued)", "third text " + "eps " * 40],
        ["(Pauloma Parva continued)", "section three goes on " + "zeta " * 40],
    ]


def test_sections_become_units_with_parva_section_and_page_range():
    doc = _doc(_structured_pages())
    stats = prepare_document(doc, SETTINGS)
    assert stats.structured and stats.section_headings == 3
    nodes = [n for n in doc.nodes if n.node_type == NodeType.TEXT]
    by_sec = {n.section_no: n for n in nodes}
    assert set(by_sec) >= {"I", "II", "III"}
    assert by_sec["II"].part == "Adi Parva"
    assert by_sec["II"].section_path == "Adi Parva > Pauloma Parva > Section II"
    assert (by_sec["II"].page_number, by_sec["II"].page_end) == (2, 3)   # spans two pages
    assert (by_sec["III"].page_number, by_sec["III"].page_end) == (3, 4)


def test_running_subparva_headers_stay_out_of_the_text_but_the_subtitle_is_kept():
    doc = _doc(_structured_pages())
    prepare_document(doc, SETTINGS)
    sec2 = next(n for n in doc.nodes if n.section_no == "II")
    # the subtitle directly under the heading is kept; the page-top running header is not
    assert sec2.text.count("(Pauloma Parva") == 1


def test_a_tiny_unit_is_merged_forward_and_counted():
    pages = _structured_pages()
    stats = prepare_document(_doc(pages), SETTINGS)
    # "THE MAHABHARATA / ADI PARVA" alone is a stray two-line unit
    assert stats.units_merged >= 1


def test_unstructured_documents_stay_page_oriented_and_are_only_cleaned():
    pages = [[f"Heading free prose page {i} wi-", "thout any sections at all."] for i in range(1, 4)]
    doc = _doc(pages)
    stats = prepare_document(doc, SETTINGS)
    assert not stats.structured
    assert len(_texts(doc)) == 3
    assert all("without any sections" in t for t in _texts(doc))


def test_cleanup_can_be_switched_off():
    doc = _doc([["a bro-", "ther"], ["x"], ["y"], ["z"]])
    prepare_document(doc, SimpleNamespace(ingest_clean_enabled=False))
    assert "bro-\nther" in _texts(doc)[0]


def test_finalize_chunks_drops_junk_and_folds_a_tiny_tail():
    stats = PrepStats()
    big = "word " * 300
    out = finalize_chunks([big, "...", "tail words here"], chunk_size=400, min_tokens=50, stats=stats)
    assert stats.chunks_dropped == 1 and stats.chunks_merged == 1
    assert len(out) == 1 and out[0].endswith("tail words here")


def test_chunk_page_range_is_located_inside_its_unit():
    node = DocumentNode(
        node_type=NodeType.TEXT, page_number=10, page_end=12,
        text="page ten text\npage eleven text\npage twelve text",
        page_marks=[(0, 10), (14, 11), (31, 12)],
    )
    assert pages_for_chunk(node, "page ten text") == (10, 10)
    assert pages_for_chunk(node, "page eleven text\npage twelve text") == (11, 12)
    assert pages_for_chunk(node, "text that is not in the node") == (10, 12)   # safe fallback


def test_structure_metadata_survives_the_node_store(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.add_nodes([Chunk(
        chunk_id="c1", document_id="d1", collection_id="col", page_number=87, text="hello",
        section_path="Adi Parva > Section LXXX", parva="Adi Parva", section_no="LXXX", page_end=88,
    )])
    got = store.get_nodes(["c1"])[0]
    assert (got.parva, got.section_no, got.page_number, got.page_end) == ("Adi Parva", "LXXX", 87, 88)


def test_old_node_tables_are_migrated_in_place(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    store = MetadataStore(str(path))      # creates the current schema
    del store
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(document_nodes)")}
    assert {"parva", "section_no", "page_end"} <= cols
