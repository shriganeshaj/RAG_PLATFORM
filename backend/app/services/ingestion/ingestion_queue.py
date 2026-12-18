"""
Bounded background queue for document ingestion.

Bulk uploads must not spawn one ingestion per file on the request threadpool —
that would overwhelm the embedding endpoint and starve request handling. Instead
all ingestion runs on a single bounded ThreadPoolExecutor: at most
`max_concurrent_ingestions` documents process at once, and the rest queue.

This is the async path: the upload endpoint returns immediately (documents in
`processing` status) and ingestion happens here in the background. For multi-
replica / durable production, swap this for a real queue (Celery/RQ/Arq) — the
call site only uses `submit_ingestion`, so that change is isolated here.
"""
from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)

_executor: Optional[ThreadPoolExecutor] = None


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        workers = max(1, get_settings().max_concurrent_ingestions)
        _executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ingest")
        logger.info("Started ingestion pool with %d worker(s).", workers)
    return _executor


def ensure_ingestion_capacity(incoming: int = 1) -> None:
    """Refuse (HTTP 429) when too many documents already wait for a worker.

    The executor's queue is unbounded and every queued upload is already on disk, so
    without this a burst of uploads is a disk-and-memory ramp with no ceiling."""
    from fastapi import HTTPException

    limit = int(getattr(get_settings(), "max_queued_ingestions", 0) or 0)
    if limit <= 0:
        return
    waiting = _get_executor()._work_queue.qsize()  # noqa: SLF001 - no public accessor
    if waiting + incoming > limit:
        raise HTTPException(
            status_code=429,
            detail="Too many documents are waiting to be processed. Try again in a few minutes.",
            headers={"Retry-After": "60"},
        )


def submit_ingestion(ingest_fn: Callable, *args) -> None:
    """Queue a document ingestion. Returns immediately; work runs in the pool.

    The submitting request's context is captured and re-entered inside the
    worker. `ThreadPoolExecutor.submit` does NOT propagate contextvars, so
    without this the DOCUMENT_PROCESSED event — emitted minutes later on a pool
    thread — would be recorded with no user, no session and no request to tie it
    back to whoever uploaded the file.
    """
    context = contextvars.copy_context()
    _get_executor().submit(context.run, _run, ingest_fn, *args)


def _run(ingest_fn: Callable, *args) -> None:
    # ingest_fn already writes failures to the document status; this guard just
    # ensures a crash never takes down a pool worker silently.
    try:
        ingest_fn(*args)
    except Exception:
        logger.exception("Ingestion job crashed.")
