"""Pre-context candidate filtering: removes only what cannot help, never empties the context."""
from app.models.schemas import NodeType, RetrievedChunk
from app.services.retrieval.candidate_filter import filter_candidates


def chunk(cid, text, doc="d1", page=10, node=NodeType.TEXT, score=0.9, caption=None):
    return RetrievedChunk(chunk_id=cid, document_id=doc, collection_id="c", page_number=page, text=text,
                          score=score, node_type=node, **({"caption": caption} if caption else {}))


BODY = "Dense retrieval embeds the query. " * 5
COVER = "O'Reilly Media. ISBN 978-1. All rights reserved. First edition."


def ids(chunks):
    return [c.chunk_id for c in chunks]


def test_identical_and_contained_text_in_one_document_is_dropped_keeping_the_better_ranked():
    kept, rep = filter_candidates([chunk("a", BODY), chunk("b", BODY.upper()), chunk("c", BODY[:60])], "q?", keep_at_least=1)
    assert ids(kept) == ["a"] and {r["reason"] for r in rep.removed} == {"duplicate"}


def test_the_same_text_in_two_documents_is_two_sources_and_both_stay():
    kept, _ = filter_candidates([chunk("a", BODY, doc="d1"), chunk("b", BODY, doc="d2")], "q?")
    assert ids(kept) == ["a", "b"]


def test_front_matter_is_dropped_unless_the_question_is_about_it():
    pool = [chunk("a", BODY), chunk("cover", COVER, page=2), chunk("b", BODY + " more", page=11), chunk("c", "Other text. " * 6, page=12)]
    kept, rep = filter_candidates(pool, "How does dense retrieval work?")
    assert "cover" not in ids(kept) and rep.removed[0]["reason"] == "front_matter"
    kept, _ = filter_candidates(pool, "Who is the publisher and what edition is this?")
    assert "cover" in ids(kept)


def test_front_matter_on_a_late_page_or_with_real_prose_is_kept():
    pool = [chunk("late", COVER, page=40), chunk("prose", COVER + " " + "It explains retrieval. " * 8, page=2), chunk("x", BODY)]
    kept, _ = filter_candidates(pool, "How does retrieval work?")
    assert set(ids(kept)) == {"late", "prose", "x"}


def test_stub_images_are_dropped_unless_asked_for_or_informative():
    stub = chunk("img", "logo", node=NodeType.IMAGE, score=0.1)
    described = chunk("img2", "A bar chart of throughput by region, rising from 10 to 40 requests per second over eight quarters.", node=NodeType.IMAGE, score=0.1)
    captioned = chunk("img3", "x", node=NodeType.IMAGE, score=0.1, caption="Figure 4")
    pool = [chunk("a", BODY), chunk("b", BODY + "b"), chunk("c", BODY + "c"), stub, described, captioned]
    kept, rep = filter_candidates(pool, "How does retrieval work?")
    assert "img" not in ids(kept) and {"img2", "img3"} <= set(ids(kept))
    kept, _ = filter_candidates(pool, "What does the figure show?")
    assert "img" in ids(kept)


def test_the_context_is_never_emptied():
    pool = [chunk("cover", COVER, page=1), chunk("img", "logo", node=NodeType.IMAGE, score=0.0)]
    kept, rep = filter_candidates(pool, "What is dense retrieval?", keep_at_least=2)
    assert set(ids(kept)) == {"cover", "img"} and rep.removed == []


def test_order_is_preserved_and_reasons_are_reported():
    pool = [chunk("a", BODY), chunk("cover", COVER, page=1), chunk("b", "Different text entirely. " * 5), chunk("dup", BODY)]
    kept, rep = filter_candidates(pool, "How does retrieval work?", keep_at_least=1)
    assert ids(kept) == ["a", "b"]
    assert rep.telemetry()["by_reason"] == {"front_matter": 1, "duplicate": 1}
