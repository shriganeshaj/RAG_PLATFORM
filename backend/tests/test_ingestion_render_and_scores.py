"""
Two defects found in a live server log:

1. PDF page rendering failed for many pages ("Could not rasterize page N ... Install
   pypdfium2") although pypdfium2 WAS installed: PDFium is not thread-safe and
   ingestion runs documents on a thread pool, so overlapping renders failed each
   other. Renders are now serialized, and the warning names the real cause.
2. Every evaluated answer logged a Langfuse validation ERROR because the dict-valued
   `judge_latency_ms` was sent as a score.
"""
import logging
import threading
import time

from app.models.schemas import EvaluationMetrics
from app.services.ingestion import parsers
from app.services.observability.observability_service import ObservabilityService, langfuse_scores


class _Page:
    """A page whose render fails if another render is in progress (like PDFium)."""

    in_flight = 0
    overlaps = 0
    guard = threading.Lock()

    def __init__(self, number):
        self.page_number = number

    def to_image(self, resolution):
        with _Page.guard:
            _Page.in_flight += 1
            if _Page.in_flight > 1:
                _Page.overlaps += 1
        try:
            time.sleep(0.01)
            if _Page.overlaps:
                raise RuntimeError("Failed to load document (PDFium: Data format error).")
            return type("Rendered", (), {"original": f"image-{self.page_number}"})()
        finally:
            with _Page.guard:
                _Page.in_flight -= 1


def test_concurrent_renders_never_overlap_and_all_succeed():
    _Page.in_flight = _Page.overlaps = 0
    results, lock = [], threading.Lock()

    def worker(start):
        for n in range(start, start + 8):
            image = parsers._render_page(_Page(n), 150)
            with lock:
                results.append(image)

    threads = [threading.Thread(target=worker, args=(i * 100,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert _Page.overlaps == 0
    assert len(results) == 32 and None not in results


def test_a_render_failure_reports_the_real_cause_not_a_missing_package(caplog):
    class Broken:
        page_number = 7

        def to_image(self, resolution):
            raise RuntimeError("Failed to load document (PDFium: Data format error).")

    with caplog.at_level(logging.WARNING, logger=parsers.logger.name):
        assert parsers._render_page(Broken(), 150) is None

    message = " ".join(r.getMessage() for r in caplog.records)
    assert "page 7" in message
    assert "RuntimeError" in message and "Data format error" in message
    assert "Install pypdfium2" not in message


def test_a_genuinely_missing_package_still_says_to_install_it(caplog):
    class NoRenderer:
        page_number = 3

        def to_image(self, resolution):
            raise ImportError("No module named 'pypdfium2'")

    with caplog.at_level(logging.WARNING, logger=parsers.logger.name):
        assert parsers._render_page(NoRenderer(), 150) is None
    assert "Install pypdfium2" in " ".join(r.getMessage() for r in caplog.records)


# ─── Langfuse scores ────────────────────────────────────────────────────────

def _metrics(**over):
    return EvaluationMetrics(
        context_precision=0.8, context_recall=0.3, faithfulness=1.0, answer_relevance=0.9,
        judge_latency_ms={"ranking": 3725.22, "faithfulness": 7690.0}, **over,
    )


def test_dict_metrics_are_flattened_into_numeric_scores():
    scores = dict(langfuse_scores(_metrics()))
    assert scores["judge_latency_ms.ranking"] == 3725.22
    assert scores["judge_latency_ms.faithfulness"] == 7690.0
    assert "judge_latency_ms" not in scores


def test_every_score_value_is_a_number_or_a_string():
    for name, value in langfuse_scores(_metrics()):
        assert isinstance(value, (float, str)), (name, value)
        assert not isinstance(value, bool)


def test_ordinary_metrics_are_still_sent_and_none_values_are_skipped():
    scores = dict(langfuse_scores(_metrics()))
    assert scores["faithfulness"] == 1.0
    assert scores["context_recall"] == 0.3
    assert scores["evaluation_status"] == "ok"
    assert "answer_correctness" not in scores  # None


def test_set_metrics_sends_only_accepted_scores_to_langfuse():
    sent = []

    class Root:
        def score_trace(self, name, value):
            if isinstance(value, dict):
                raise AssertionError("Langfuse would reject a dict score")
            sent.append((name, value))

    service = ObservabilityService.__new__(ObservabilityService)
    service._active_traces = {}
    service._lf_roots = {"t1": Root()}

    service.set_metrics("t1", _metrics())

    names = {n for n, _ in sent}
    assert {"faithfulness", "judge_latency_ms.ranking"} <= names
