"""
Shared test fixtures and lightweight fakes.

Tests must run offline — no embedding endpoint, no LLM, no real Chroma/SQLite.
The fakes below implement just the VectorStore / MetadataStore surface the
retrieval service depends on.
"""
from __future__ import annotations

import os

# Point the telemetry/auth database at memory BEFORE anything imports the app.
# Several tests build a TestClient over `app.main`, which fires its startup hook
# and calls init_db() — without this, running the suite would create a stray
# telemetry.db inside the developer's real ./data directory.
# Set via the environment (not a fixture) because Settings is lru_cached from the
# first call, which happens during app import.
os.environ.setdefault("TELEMETRY_DB_URL", "sqlite://")

# The suite must never touch the developer's real data: a test that creates a collection
# through the app would otherwise write it into ./data/metadata.db (it did: every run left
# empty "kb" collections behind). Every runtime path points into one throwaway directory
# that is removed when the session ends. Set BEFORE the app is imported, because Settings
# is read once, at first use.
import atexit
import shutil
import tempfile

_TEST_DATA = tempfile.mkdtemp(prefix="rag-tests-")
atexit.register(shutil.rmtree, _TEST_DATA, ignore_errors=True)
for _name, _leaf in (
    ("METADATA_DB_PATH", "metadata.db"), ("UPLOAD_DIR", "uploads"), ("ASSETS_DIR", "assets"),
    ("CHROMA_DB_DIR", "chroma_db"), ("TRACE_LOG_PATH", "traces.jsonl"),
    ("SUMMARY_CACHE_PATH", "summary_cache.db"), ("SUMMARY_FAILURES_PATH", "summary_failures.jsonl"),
):
    os.environ[_name] = os.path.join(_TEST_DATA, _leaf)

# Hermetic auth: a developer's .env (or shell) may configure JWT_SECRET, which
# turns the platform from "open" into "login required" and would make every test
# that calls an endpoint anonymously depend on the machine it runs on. Tests that
# exercise authentication set their own secret explicitly.
os.environ["JWT_SECRET"] = ""
# Authentication is now deny-by-default: AUTH_ENABLED=true with no secret answers
# 503 rather than serving everyone. The suite's anonymous "open mode" is therefore
# an explicit AUTH_ENABLED=false; auth tests turn it back on in their own fixtures.
os.environ["AUTH_ENABLED"] = "false"
os.environ["APP_ENV"] = "development"
os.environ["ENVIRONMENT"] = "development"
os.environ["REGISTRATION_ENABLED"] = "true"
os.environ["ANALYTICS_ADMIN_TOKEN"] = ""
os.environ["AUTH_ADMIN_EMAILS"] = ""
# Health probes cache their dependency check for a few seconds in production; tests
# change dependency state between calls and need every call to be real.
os.environ["HEALTH_PROBE_CACHE_SECONDS"] = "0"

from typing import Optional

import pytest

from app.models.schemas import RetrievedChunk


def make_chunk(chunk_id: str, score: float, text: str = "", page: int = 1) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        document_id="doc_1",
        collection_id="col_1",
        page_number=page,
        text=text or f"text for {chunk_id}",
        score=score,
    )


class FakeVectorStore:
    """Returns a fixed, pre-ranked dense result list (best-first)."""

    def __init__(self, results: list[RetrievedChunk]):
        self._results = results
        self.last_top_k: Optional[int] = None
        self.last_embedding_version: Optional[str] = None

    def add(self, chunks, embeddings, embedding_version) -> None:  # pragma: no cover
        raise NotImplementedError

    def search(self, query_embedding, top_k, collection_id, document_id=None, embedding_version=None):
        self.last_top_k = top_k
        self.last_embedding_version = embedding_version
        return [c.model_copy(deep=True) for c in self._results[:top_k]]


class FakeMetadataStore:
    """Returns a fixed, pre-ranked sparse (BM25) result list (best-first)."""

    def __init__(self, results: list[RetrievedChunk]):
        self._results = results
        self.last_top_k: Optional[int] = None

    def search_fts(self, query, collection_id, document_id=None, top_k=10):
        self.last_top_k = top_k
        return [c.model_copy(deep=True) for c in self._results[:top_k]]


@pytest.fixture(autouse=True)
def _no_real_embeddings(monkeypatch):
    """Replace the network embedding call with a deterministic stub everywhere
    the retrieval service imports it."""
    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.embed_text",
        lambda text: [0.0, 1.0, 0.0],
    )


@pytest.fixture(autouse=True)
def _isolate_process_wide_model_state():
    """Per-process model-call state must not leak between tests: judge verdicts cached from one test's
    fake model would be replayed to the next test that uses the same inputs, the governor's breaker /
    slots would carry one test's failures into another, and follow-up entries would linger."""
    from app.core.llm_governor import get_governor
    from app.services import cancellation
    from app.services.evaluation.evaluation_service import get_judge_cache
    from app.services.response import followups_async

    def reset() -> None:
        get_judge_cache().clear()
        get_governor().reset()
        followups_async.reset_for_tests()
        # A stop flag set by one test ("t1") must not stop the next test's run of the same trace id.
        with cancellation._lock:
            cancellation._requested.clear()
        cancellation._remote_checked.clear()

    reset()
    yield
    reset()
