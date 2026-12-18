"""
Tests for the live progress registry.

Progress reporting observes long-running work; it must never be able to break or
stall it. That is the property most of these tests protect.
"""
from __future__ import annotations

import threading
import time

import pytest

from app.services.progress import ProgressTracker


@pytest.fixture()
def tracker():
    return ProgressTracker()


def _job(tracker, job_id="doc_1"):
    return next(j for j in tracker.snapshot() if j["job_id"] == job_id)


def test_job_reports_stage_counts_and_percent(tracker):
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.stage("doc_1", "describing figures", total=4, detail="4 figure(s)")
    tracker.advance("doc_1")
    tracker.advance("doc_1")

    job = _job(tracker)
    assert job["kind"] == "ingestion"
    assert job["label"] == "book.pdf"
    assert job["stage"] == "describing figures"
    assert (job["current"], job["total"]) == (2, 4)
    assert job["percent"] == 50.0
    assert job["detail"] == "4 figure(s)"
    assert job["status"] == "running"


def test_percent_is_none_when_the_total_is_unknown(tracker):
    """Parsing and indexing have no meaningful denominator. The UI shows an
    indeterminate sweep for these — inventing a percentage would be a lie."""
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.stage("doc_1", "parsing")

    assert _job(tracker)["percent"] is None
    assert _job(tracker)["total"] == 0


def test_stages_accumulate_into_a_trail(tracker):
    tracker.start("doc_1", "ingestion", "book.pdf", stage="parsing")
    tracker.stage("doc_1", "describing figures", total=2)
    tracker.stage("doc_1", "embedding", total=10)

    job = _job(tracker)
    assert job["stage"] == "embedding"
    assert job["completed_stages"] == ["parsing", "describing figures"]


def test_entering_a_stage_resets_the_counter(tracker):
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.stage("doc_1", "embedding", total=10)
    tracker.advance("doc_1", 7)
    tracker.stage("doc_1", "indexing")

    assert _job(tracker)["current"] == 0


def test_finish_marks_terminal_state_and_records_the_final_stage(tracker):
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.stage("doc_1", "embedding", total=10)
    tracker.finish("doc_1", "done")

    job = _job(tracker)
    assert job["status"] == "done"
    assert "embedding" in job["completed_stages"]
    assert job["elapsed_seconds"] >= 0


def test_failed_job_carries_a_bounded_error(tracker):
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.finish("doc_1", "failed", "x" * 1000)

    job = _job(tracker)
    assert job["status"] == "failed"
    assert 0 < len(job["error"]) <= 300


def test_running_jobs_sort_before_finished_ones(tracker):
    tracker.start("done_job", "ingestion", "a.pdf")
    tracker.finish("done_job", "done")
    tracker.start("live_job", "ingestion", "b.pdf")

    assert tracker.snapshot()[0]["job_id"] == "live_job"


def test_finished_jobs_are_pruned_after_the_retention_window(tracker, monkeypatch):
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.finish("doc_1", "done")
    assert len(tracker.snapshot()) == 1

    # Age the job past the retention window. The "now" is captured BEFORE
    # patching: referencing time.time() inside the replacement would resolve to
    # the patch itself and recurse.
    import app.services.progress as progress_module

    future = time.time() + progress_module._RETAIN_FINISHED_SECONDS + 10
    monkeypatch.setattr(progress_module.time, "time", lambda: future)
    assert tracker.snapshot() == []


def test_running_jobs_are_never_evicted_by_the_cap(tracker):
    """The cap protects memory, but evicting live work would make the panel go
    blank exactly when it matters."""
    import app.services.progress as progress_module

    for i in range(progress_module._MAX_JOBS + 50):
        tracker.start(f"finished_{i}", "ingestion", "x.pdf")
        tracker.finish(f"finished_{i}", "done")
    tracker.start("live", "ingestion", "live.pdf")
    tracker.start("live2", "summarization", "live2.pdf")

    ids = {j["job_id"] for j in tracker.snapshot()}
    assert {"live", "live2"} <= ids


def test_updates_to_an_unknown_job_are_ignored_not_errors(tracker):
    """Work may outlive its job record (pruned, or never started). Reporting
    against a missing id must be a no-op, not an exception in the worker."""
    tracker.stage("ghost", "embedding", total=5)
    tracker.advance("ghost")
    tracker.finish("ghost", "done")

    assert tracker.get("ghost") is None


def test_reporting_never_raises_even_on_bad_input(tracker):
    """The contract that lets call sites report progress without a try/except."""
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.stage("doc_1", "embedding", total=-5)      # nonsense total
    tracker.advance("doc_1", by=0)
    tracker.finish("doc_1", "done", error=None or "")

    assert _job(tracker)["total"] == 0                 # clamped, not negative


def test_reported_count_never_exceeds_the_total(tracker):
    """A double-report is a bug, but showing "2/1" makes the reader distrust
    every other number on the panel, so the display is clamped."""
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.stage("doc_1", "summarizing", total=1)
    tracker.advance("doc_1")
    tracker.advance("doc_1")

    job = _job(tracker)
    assert job["current"] == 1
    assert job["percent"] == 100.0


def test_single_batch_summarization_counts_exactly_once():
    """Regression: the single-batch path advanced explicitly AND in
    _safe_section's finally, reporting 2/1 in a live run."""
    from types import SimpleNamespace

    from app.models.schemas import Chunk
    from app.services.progress import get_progress_tracker
    from app.services.summarization.summarization_service import SummarizationService

    shared = get_progress_tracker()
    job_id = "sum_single_batch"
    shared.start(job_id, "summarization", "small.pdf")
    settings = SimpleNamespace(
        summarize_batch_chars=8000, summarize_max_concurrency=1,
        summarize_map_max_tokens=900, summarize_reduce_max_tokens=1200,
    )
    try:
        SummarizationService(
            settings=settings, complete_fn=lambda s, u, m: "summary"
        ).summarize(
            [Chunk(chunk_id="c1", document_id="d", collection_id="c",
                   page_number=1, text="hello world")],
            job_id=job_id,
        )
        job = shared.get(job_id)
        assert (job["current"], job["total"]) == (1, 1)
    finally:
        shared.finish(job_id, "done")


def test_concurrent_advances_are_not_lost(tracker):
    """Vision and embedding report from a thread pool, so the counter has to be
    safe against concurrent increments."""
    tracker.start("doc_1", "ingestion", "book.pdf")
    tracker.stage("doc_1", "describing figures", total=400)

    def worker():
        for _ in range(100):
            tracker.advance("doc_1")

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert _job(tracker)["current"] == 400


def test_snapshot_filters_by_kind_through_the_api():
    from app.api.progress import list_progress as _list_progress
    from app.auth.authorization import Identity
    from app.services.progress import get_progress_tracker

    # Called directly, so the dependencies are supplied by hand: an identity-less
    # caller spans tenants, so no store lookup is needed.
    def list_progress(kind=None):
        return _list_progress(kind=kind, store=None, identity=Identity.anonymous())

    shared = get_progress_tracker()
    shared.start("ing_1", "ingestion", "a.pdf")
    shared.start("sum_1", "summarization", "b.pdf")
    try:
        assert {j["job_id"] for j in list_progress(kind="ingestion")["jobs"]} >= {"ing_1"}
        assert "sum_1" not in {j["job_id"] for j in list_progress(kind="ingestion")["jobs"]}
        assert list_progress()["active"] >= 2
    finally:
        shared.finish("ing_1", "done")
        shared.finish("sum_1", "done")


# ─── Integration with the services that report ───────────────────────────────


def test_summarization_reports_map_and_reduce_progress():
    """The stage that took 8 minutes in practice — it must be observable."""
    from types import SimpleNamespace

    from app.models.schemas import Chunk
    from app.services.progress import get_progress_tracker
    from app.services.summarization.summarization_service import SummarizationService

    tracker = get_progress_tracker()
    job_id = "sum_test_job"
    tracker.start(job_id, "summarization", "book.pdf")
    seen: list[str] = []

    def _complete(system, user, max_tokens):
        job = tracker.get(job_id)
        seen.append(f"{job['stage']}:{job['current']}/{job['total']}")
        return "a summary of this section"

    settings = SimpleNamespace(
        summarize_batch_chars=60, summarize_max_concurrency=1,
        summarize_map_max_tokens=900, summarize_reduce_max_tokens=1200,
    )
    chunks = [
        Chunk(chunk_id=f"c{i}", document_id="d", collection_id="c",
              page_number=1, text="word " * 20, node_index=i)
        for i in range(6)
    ]
    try:
        SummarizationService(settings=settings, complete_fn=_complete).summarize(
            chunks, job_id=job_id
        )
        stages = {s.split(":")[0] for s in seen}
        assert "summarizing sections" in stages
        assert any(s.startswith("combining") for s in stages)

        final = tracker.get(job_id)
        assert final["completed_stages"]
    finally:
        tracker.finish(job_id, "done")


def test_summarization_without_a_job_id_reports_nothing():
    """Progress is opt-in — the service must work untouched when unobserved."""
    from types import SimpleNamespace

    from app.models.schemas import Chunk
    from app.services.summarization.summarization_service import SummarizationService

    settings = SimpleNamespace(
        summarize_batch_chars=8000, summarize_max_concurrency=1,
        summarize_map_max_tokens=900, summarize_reduce_max_tokens=1200,
    )
    result = SummarizationService(
        settings=settings, complete_fn=lambda s, u, m: "summary"
    ).summarize(
        [Chunk(chunk_id="c1", document_id="d", collection_id="c",
               page_number=1, text="hello world")]
    )
    assert result == "summary"


def test_vision_reports_once_per_described_figure():
    from types import SimpleNamespace

    from app.models.schemas import NodeType
    from app.services.ingestion.document_model import DocumentNode
    from app.services.ingestion.vision_service import ImageDescription, VisionService

    calls: list[int] = []
    service = VisionService(
        describe_fn=lambda node: ImageDescription(description="a chart"),
        settings=SimpleNamespace(
            multimodal_enabled=True, vision_enabled=True, vision_concurrency=2,
            vision_model_name="m", vision_max_tokens=100,
        ),
    )
    nodes = [
        DocumentNode(node_type=NodeType.IMAGE, page_number=1, image_bytes=b"x")
        for _ in range(5)
    ]
    service.describe_nodes(nodes, on_progress=lambda: calls.append(1))

    assert len(calls) == 5
    assert all(n.description for n in nodes)


def test_vision_progress_callback_failure_does_not_break_description():
    """Reporting is observation; a broken reporter must not lose the work."""
    from types import SimpleNamespace

    from app.models.schemas import NodeType
    from app.services.ingestion.document_model import DocumentNode
    from app.services.ingestion.vision_service import ImageDescription, VisionService

    def _boom():
        raise RuntimeError("progress backend exploded")

    service = VisionService(
        describe_fn=lambda node: ImageDescription(description="a chart"),
        settings=SimpleNamespace(
            multimodal_enabled=True, vision_enabled=True, vision_concurrency=1,
            vision_model_name="m", vision_max_tokens=100,
        ),
    )
    node = DocumentNode(node_type=NodeType.IMAGE, page_number=1, image_bytes=b"x")
    service.describe_nodes([node], on_progress=_boom)   # must not raise

    # `to_index_text` also appends the image_kind, so match on content.
    assert "a chart" in node.description
