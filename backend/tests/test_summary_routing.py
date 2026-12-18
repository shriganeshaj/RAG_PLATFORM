"""Summary routing: answer "summarize the book / <part>" from stored summaries."""
from types import SimpleNamespace

from app.api.chat import _route_to_summary
from app.core.prompts import SUMMARIZE_PROMPT_VERSION
from app.models.schemas import Chunk, ChatRequest, DocumentStatus, ExecutionMode
from app.services.routing.summary_router import find_summary, is_summary_query
from app.services.summarization.summarization_service import SummarizationService
from app.services.summarization.summary_cache import get_summary_cache


def _settings(tmp_path, **kw):
    base = dict(
        summary_cache_path=str(tmp_path / "cache.db"), summary_routing_enabled=True,
        llm_model="m", llm_context_tokens=8192, llm_safety_margin_tokens=800,
        summarize_batch_chars=10_000, summarize_max_concurrency=1,
        summarize_map_max_tokens=300, summarize_reduce_max_tokens=300,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _store(*doc_ids, collection="col", extra=()):
    """`extra`: (doc_id, collection_id) pairs that exist but live elsewhere."""
    docs = [SimpleNamespace(id=d, status=DocumentStatus.READY, collection_id=collection) for d in doc_ids]
    everything = docs + [
        SimpleNamespace(id=d, status=DocumentStatus.READY, collection_id=c) for d, c in extra
    ]
    return SimpleNamespace(
        list_documents=lambda cid: [d for d in docs if d.collection_id == cid],
        get_document=lambda doc_id: next((d for d in everything if d.id == doc_id), None),
    )


def _seed(settings, doc="doc_1", prompt_version=SUMMARIZE_PROMPT_VERSION):
    cache = get_summary_cache(settings.summary_cache_path)
    cache.put_document_summary(doc, "book", "", "THE WHOLE BOOK SUMMARY",
                               prompt_version=prompt_version, page_start=1, page_end=900)
    cache.put_document_summary(doc, "part", "Adi Parva", "ADI PARVA SUMMARY",
                               prompt_version=prompt_version, page_start=3, page_end=210)
    cache.put_document_summary(doc, "part", "Sabha Parva", "SABHA PARVA SUMMARY",
                               prompt_version=prompt_version, page_start=211, page_end=300)


def test_summary_intent_detection():
    assert is_summary_query("Summarize the book")
    assert is_summary_query("give me an overview of Adi Parva")
    assert not is_summary_query("Who killed Karna?")


def test_book_question_gets_the_book_summary(tmp_path):
    s = _settings(tmp_path)
    _seed(s)
    hit = find_summary("Summarize the whole book", "col", "doc_1", _store("doc_1"), s)
    assert hit.level == "book" and hit.text == "THE WHOLE BOOK SUMMARY"


def test_a_named_part_gets_that_parts_summary_with_its_pages(tmp_path):
    s = _settings(tmp_path)
    _seed(s)
    hit = find_summary("Can you summarize Adi Parva for me?", "col", "doc_1", _store("doc_1"), s)
    assert hit.level == "part" and hit.name == "Adi Parva"
    assert "pages 3–210" in hit.answer() and "ADI PARVA SUMMARY" in hit.answer()


def test_an_unsummarized_part_is_not_answered_with_the_whole_book(tmp_path):
    s = _settings(tmp_path)
    _seed(s)
    # Karna Parva has no stored summary: answering with the book summary would be
    # answering a different question, so the router declines.
    assert find_summary("Summarize Karna Parva", "col", "doc_1", _store("doc_1"), s) is None
    # "the book" is not a specific division, so it still gets the book summary.
    assert find_summary("Summarize the book", "col", "doc_1", _store("doc_1"), s) is not None


def test_scope_must_be_unambiguous(tmp_path):
    s = _settings(tmp_path)
    _seed(s)
    two = _store("doc_1", "doc_2")
    assert find_summary("Summarize it", "col", None, two, s) is None             # two docs, no doc id
    assert find_summary("Summarize it", "col", None, _store("doc_1"), s) is not None  # exactly one


def test_stale_prompt_versions_are_never_served(tmp_path):
    s = _settings(tmp_path)
    _seed(s, prompt_version="v1-old")
    assert find_summary("Summarize the book", "col", "doc_1", _store("doc_1"), s) is None


def test_non_summary_questions_and_disabled_flag_fall_through(tmp_path):
    s = _settings(tmp_path)
    _seed(s)
    assert find_summary("Who was Bhishma?", "col", "doc_1", _store("doc_1"), s) is None
    off = _settings(tmp_path, summary_routing_enabled=False)
    assert find_summary("Summarize the book", "col", "doc_1", _store("doc_1"), off) is None


def test_finished_summaries_are_persisted_by_level_and_incomplete_ones_are_not(tmp_path):
    s = _settings(tmp_path)

    def chunk(i, path, text):
        return Chunk(chunk_id=f"c{i}", document_id="doc_9", collection_id="col",
                     page_number=i, text=text, section_path=path)

    chunks = [chunk(1, "Adi Parva > Section I", "alpha " * 80), chunk(2, "Sabha Parva > Section I", "beta " * 80)]
    SummarizationService(settings=s, complete_fn=lambda sys, user, mt: "ok").summarize_hierarchical(chunks)
    rows = {(r["level"], r["name"]) for r in get_summary_cache(s.summary_cache_path).list_document_summaries("doc_9")}
    assert rows == {("book", ""), ("part", "Adi Parva"), ("part", "Sabha Parva")}

    # A run with a failed call must not become the authoritative summary.
    def flaky(sys, user, mt):
        if "gamma" in user:
            raise RuntimeError("down")
        return "ok"

    bad = [chunk(1, "Adi Parva > Section I", "gamma " * 80), chunk(2, "Sabha Parva > Section I", "delta " * 80)]
    for c in bad:
        c.document_id = "doc_10"
    SummarizationService(settings=s, complete_fn=flaky).summarize_hierarchical(bad)
    after = {(r["level"], r["name"]) for r in get_summary_cache(s.summary_cache_path).list_document_summaries("doc_10")}
    assert ("part", "Adi Parva") not in after and ("book", "") not in after


class _Obs:
    def __init__(self):
        self.finalized = None

    def start_span(self, *a, **k): pass
    def end_span(self, *a, **k): pass
    def finalize_trace(self, trace_id, answer, blocked, **k): self.finalized = (answer, blocked)


def test_chat_route_returns_a_finished_response_without_retrieval(tmp_path):
    s = _settings(tmp_path)
    _seed(s)
    obs = _Obs()
    req = ChatRequest(query="Summarize Sabha Parva", collection_id="col", document_id="doc_1", mode=ExecutionMode.SYNC)
    resp = _route_to_summary("t1", req, _store("doc_1"), s, obs, {})
    assert resp.route == "summary:part" and "SABHA PARVA SUMMARY" in resp.answer
    assert resp.sources == [] and resp.blocked is False
    assert obs.finalized[1] is False

    miss = ChatRequest(query="Who was Drona?", collection_id="col", document_id="doc_1", mode=ExecutionMode.SYNC)
    assert _route_to_summary("t2", miss, _store("doc_1"), s, obs, {}) is None


# -- authorization: a stored summary is keyed by document id alone ----------------

def test_a_document_from_another_collection_is_never_served(tmp_path):
    """The attack: pass YOUR authorized collection with SOMEONE ELSE'S document id
    and a "summarize" question. The summary store is keyed by document id alone, so
    the router itself must check the document belongs to the authorized collection."""
    s = _settings(tmp_path)
    _seed(s, doc="doc_victim")
    store = _store("doc_mine", extra=[("doc_victim", "victims_collection")])
    assert find_summary("Summarize the book", "my_collection_is_col", "doc_victim", store, s) is None
    # ...and an id that is in a DIFFERENT collection than the authorized one:
    assert find_summary("Summarize the book", "col", "doc_victim", store, s) is None
    # an unknown id declines the same way (it must not reveal whether it exists)
    assert find_summary("Summarize the book", "col", "doc_does_not_exist", store, s) is None


def test_restricted_callers_only_get_summaries_of_documents_they_may_read(tmp_path):
    s = _settings(tmp_path)
    _seed(s, doc="doc_1")
    _seed(s, doc="doc_2")
    store = _store("doc_1", "doc_2")
    only_2 = SimpleNamespace(allowed_document_ids=frozenset({"doc_2"}))
    assert find_summary("Summarize it", "col", "doc_1", store, s, access=only_2) is None
    assert find_summary("Summarize it", "col", "doc_2", store, s, access=only_2) is not None
    # without a document id, the scope is narrowed to what the caller can see:
    # two ready docs but only one visible -> unambiguous, and it is THEIR document
    hit = find_summary("Summarize it", "col", None, store, s, access=only_2)
    assert hit is not None and hit.doc_id == "doc_2"
    nothing = SimpleNamespace(allowed_document_ids=frozenset())
    assert find_summary("Summarize it", "col", None, store, s, access=nothing) is None


def test_unrestricted_access_still_works_normally(tmp_path):
    s = _settings(tmp_path)
    _seed(s)
    open_scope = SimpleNamespace(allowed_document_ids=None)
    assert find_summary("Summarize the book", "col", "doc_1", _store("doc_1"), s, access=open_scope) is not None


def test_the_chat_route_passes_the_callers_scope_through(tmp_path):
    s = _settings(tmp_path)
    _seed(s, doc="doc_victim")
    obs = _Obs()
    req = ChatRequest(query="Summarize the book", collection_id="col", document_id="doc_victim", mode=ExecutionMode.SYNC)
    store = _store("doc_mine", extra=[("doc_victim", "other")])
    assert _route_to_summary("t", req, store, s, obs, {}, access=SimpleNamespace(allowed_document_ids=None)) is None
    assert obs.finalized is None          # nothing was finalized: it fell through to normal retrieval
