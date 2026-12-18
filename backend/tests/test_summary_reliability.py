"""Stage 2: continuity, per-level length limits, dead-letter queue, retry-failed."""
from types import SimpleNamespace

from app.core.prompts import SUMMARIZE_PROMPT_VERSION
from app.models.schemas import Chunk
from app.services.summarization import summarization_service as ss
from app.services.summarization.summary_cache import SummaryCache, get_summary_cache
from app.services.summarization.summarization_service import SummarizationService


def _settings(tmp_path, **kw):
    base = dict(
        llm_model="m", llm_context_tokens=8192, llm_safety_margin_tokens=800,
        summary_cache_path=str(tmp_path / "cache.db"),
        summarize_batch_chars=200, summarize_max_concurrency=1,
        summarize_map_max_tokens=300, summarize_reduce_max_tokens=300,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _chunk(i, text):
    return Chunk(chunk_id=f"c{i}", document_id="doc_1", collection_id="col", text=text, page_number=i)


def test_each_batch_after_the_first_carries_the_previous_batchs_tail(tmp_path):
    prompts = []

    def complete(system, user, max_tokens):
        prompts.append(user)
        return "s"

    chunks = [_chunk(1, "ALPHA " * 60 + "ENDOFONE"), _chunk(2, "BETA " * 60 + "ENDOFTWO"), _chunk(3, "GAMMA " * 60)]
    SummarizationService(settings=_settings(tmp_path), complete_fn=complete).summarize(chunks)
    map_prompts = [p for p in prompts if "Section:" in p and "Section 1:" not in p]
    assert len(map_prompts) == 3
    assert "End of the previous section" not in map_prompts[0]
    assert "ENDOFONE" in map_prompts[1] and "End of the previous section" in map_prompts[1]
    assert "ENDOFTWO" in map_prompts[2]


def test_every_level_gets_its_own_word_limit(tmp_path):
    prompts = []

    def complete(system, user, max_tokens):
        prompts.append(user)
        return "s"

    chunks = [_chunk(i, "word " * 80) for i in range(1, 6)]
    SummarizationService(settings=_settings(tmp_path), complete_fn=complete).summarize(chunks)
    assert any("at most 120 words" in p for p in prompts)          # map level
    assert any("at most 500 words" in p for p in prompts)          # final (book) level


def test_failed_section_is_dead_lettered_with_its_full_prompt_and_flagged(tmp_path):
    def complete(system, user, max_tokens):
        if "Section:\n" in user and "BOOM" in user.split("Section:\n", 1)[1]:  # map call; own text, not carry
            raise RuntimeError("endpoint down")
        return "ok"

    chunks = [_chunk(1, "fine " * 60), _chunk(2, "BOOM " * 60), _chunk(3, "fine " * 60)]
    svc = SummarizationService(settings=_settings(tmp_path), complete_fn=complete)
    out = svc.summarize(chunks)
    assert "1 section(s) could not be summarized" in out

    rows = SummaryCache(tmp_path / "cache.db").list_failures("doc_1")
    assert len(rows) == 1
    assert "BOOM" in rows[0]["user"] and rows[0]["level"] == "map"
    assert "endpoint down" in rows[0]["error"]


def test_failed_combine_keeps_every_summary_not_just_the_first(tmp_path):
    def complete(system, user, max_tokens):
        raise RuntimeError("down")

    svc = SummarizationService(settings=_settings(tmp_path), complete_fn=complete)
    kept = svc._safe_combine((["first", "second", "third"], 250))
    assert all(x in kept for x in ("first", "second", "third"))


def test_retry_failed_resolves_rows_and_warms_the_cache(tmp_path, monkeypatch):
    state = {"up": False}

    def chat(messages, temperature, max_tokens):
        if not state["up"]:
            raise RuntimeError("down")
        return "recovered summary"

    monkeypatch.setattr(ss, "chat_completion", chat)
    svc = SummarizationService(
        settings=_settings(tmp_path), complete_fn=lambda *a: "unused",
    )
    # Fail once through the real _llm_complete path so a row is queued.
    svc._complete = svc._llm_complete
    svc._doc_id = "doc_1"
    assert svc._safe_section(("some text " * 40, "", 120)) == ""
    cache = get_summary_cache(svc.settings.summary_cache_path)
    assert len(cache.list_failures("doc_1")) == 1

    # Still down: stays queued, attempts bumped.
    assert svc.retry_failed("doc_1") == {"retried": 1, "resolved": 0, "still_failing": 1}
    assert cache.list_failures("doc_1")[0]["attempts"] >= 2

    state["up"] = True
    assert svc.retry_failed("doc_1") == {"retried": 1, "resolved": 1, "still_failing": 0}
    assert cache.list_failures("doc_1") == []

    # The recovered result is now a cache hit for a normal run: no model call.
    state["up"] = False
    assert svc._safe_section(("some text " * 40, "", 120)) == "recovered summary"


def test_cached_rows_record_prompt_version_and_doc(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "chat_completion", lambda **kw: "an answer")
    svc = SummarizationService(settings=_settings(tmp_path), complete_fn=lambda *a: "x")
    svc._doc_id = "doc_9"
    svc._llm_complete("sys", "Section:\nhello", 100)
    row = get_summary_cache(svc.settings.summary_cache_path)._conn.execute(
        "SELECT prompt_version, level, doc_id FROM summary_calls"
    ).fetchone()
    assert row == (SUMMARIZE_PROMPT_VERSION, "map", "doc_9")


def test_old_cache_databases_are_migrated_in_place(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE summary_calls (key TEXT PRIMARY KEY, model TEXT NOT NULL, "
                 "output TEXT NOT NULL, created_at REAL NOT NULL)")
    conn.execute("INSERT INTO summary_calls VALUES ('k','m','kept',0)")
    conn.commit()
    conn.close()
    cache = SummaryCache(path)  # must not lose the row, must add the columns
    assert cache.get("k") == "kept"
    cache.put("k2", "m", "new", prompt_version="v2")
