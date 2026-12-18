"""
Cooperative stop: a requested cancel is honoured at the next checkpoint, and a
stop is never mistaken for a failure.
"""
from types import SimpleNamespace

import pytest

from app.services import cancellation
from app.services.progress import ProgressTracker
from app.services.summarization.summarization_service import SummarizationService


def test_request_is_visible_and_raises_at_a_checkpoint():
    job = "job_registry_test"
    assert not cancellation.is_cancelled(job)
    cancellation.request_cancel(job)
    assert cancellation.is_cancelled(job)
    with pytest.raises(cancellation.JobCancelled):
        cancellation.raise_if_cancelled(job)


def test_no_job_id_is_never_cancelled():
    assert cancellation.is_cancelled(None) is False
    cancellation.raise_if_cancelled(None)  # must not raise


def test_progress_checkpoint_stops_a_job_between_stages():
    tracker = ProgressTracker()
    job = "job_progress_test"
    tracker.start(job, "ingestion", "doc.pdf", stage="parsing")
    tracker.stage(job, "chunking")  # not cancelled yet: fine
    cancellation.request_cancel(job)
    with pytest.raises(cancellation.JobCancelled):
        tracker.stage(job, "embedding")
    with pytest.raises(cancellation.JobCancelled):
        tracker.advance(job)


def test_summary_sections_are_not_started_after_a_stop():
    service = SummarizationService(
        settings=SimpleNamespace(summarize_max_concurrency=1),
        complete_fn=lambda *_: "unused",
    )
    calls = []
    job = "job_summary_test"
    cancellation.request_cancel(job)

    with pytest.raises(cancellation.JobCancelled):
        service._run_parallel(lambda item: calls.append(item) or item, [1, 2, 3], job)
    assert calls == []


def test_a_stop_is_not_swallowed_as_a_failed_section():
    """_safe_section turns section errors into "", so a stop must bypass it."""
    service = SummarizationService(
        settings=SimpleNamespace(summarize_max_concurrency=2),
        complete_fn=lambda *_: "unused",
    )
    job = "job_summary_swallow_test"
    cancellation.request_cancel(job)
    with pytest.raises(cancellation.JobCancelled):
        service._run_parallel(service._safe_section, ["a", "b"], job)
