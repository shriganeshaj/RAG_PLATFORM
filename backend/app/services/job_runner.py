"""
Asyncio scheduler for background jobs (whole-document summaries).

Why asyncio, and what it does and does not change. The work itself is blocking
HTTP to the LLM and CPU-bound parsing, so each job still executes in a worker
thread (asyncio.to_thread). What asyncio adds is a single scheduler that:

  - runs many jobs at once without a thread per request or per queued job,
  - caps how many run concurrently (a semaphore, MAX_CONCURRENT_SUMMARIES),
    so ten uploaded books cannot starve the LLM endpoint,
  - keeps a queued job cheap until its turn arrives.

The scheduler runs on its own event loop in a daemon thread, so the synchronous
FastAPI endpoints can submit work without becoming async themselves.
"""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import Future
from typing import Any, Callable, Optional

from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)


class JobRunner:
    def __init__(self, max_concurrent: int) -> None:
        self._max = max(1, max_concurrent)
        self._loop = asyncio.new_event_loop()
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="job-runner", daemon=True
        )
        self._thread.start()

    def submit(self, fn: Callable[..., Any], *args: Any) -> Future:
        """Schedule fn(*args) and return immediately with a concurrent Future."""
        future = asyncio.run_coroutine_threadsafe(self._run(fn, args), self._loop)
        future.add_done_callback(self._log_failure)
        return future

    async def _run(self, fn: Callable[..., Any], args: tuple) -> Any:
        # Created lazily on the loop's own thread, where asyncio primitives belong.
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self._max)
        async with self._semaphore:
            return await asyncio.to_thread(fn, *args)

    @staticmethod
    def _log_failure(future: Future) -> None:
        if future.cancelled():
            return
        exc = future.exception()
        if exc is not None:
            # The job itself finalizes its trace on failure; this only makes sure
            # an exception is never silently dropped by the scheduler.
            logger.error("Background job failed: %s", exc)


_runner: Optional[JobRunner] = None
_runner_lock = threading.Lock()


def get_job_runner() -> JobRunner:
    global _runner
    with _runner_lock:
        if _runner is None:
            _runner = JobRunner(get_settings().max_concurrent_summaries)
        return _runner
