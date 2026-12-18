"""Recover from ingestions a restart (or a crash) interrupted.

Ingestion runs on an in-process thread pool, so a restart kills every job that is
in flight, but the `documents` row still says `processing`. Nothing would ever
move it, and the UI would show a spinner forever on a document that will never
finish. This marks those documents failed, with a reason the user can act on.

Which `processing` documents are genuinely orphaned?

  * one this process is running (or has queued) right now: NOT orphaned;
  * one whose job is mirrored in Redis as `running` by ANOTHER process that is
    still beating (core/redis_client heartbeat): NOT orphaned, a sibling owns it;
  * anything else: orphaned. In particular a Redis job record that says `running`
    but whose owner stopped beating is a dead process's leftover. Trusting the
    record alone (as this used to) left a document restarted within the stall
    window `processing` forever, because recovery only ran once, at startup.

The sweep also runs periodically, so a sibling that crashes later is reconciled
without waiting for the next restart.
"""
from __future__ import annotations

import threading
import time

from app.core import redis_client
from app.core.logger import get_logger
from app.models.schemas import DocumentStatus

logger = get_logger(__name__)

INTERRUPTED_MESSAGE = (
    "Ingestion was interrupted by a server restart. Delete this document and upload it again."
)


def interrupted_by_shutdown(exc: BaseException) -> bool:
    """Was this failure the process shutting down underneath the job?

    A dev-server reload, a deploy or a Ctrl+C stops the interpreter while an upload is
    still being indexed; the worker thread then fails with "cannot schedule new futures
    after interpreter shutdown" (or the equivalent for a closed pool/loop). That is not
    a fault in the document, so it is reported as an interruption, not as a RuntimeError."""
    text = str(exc).lower()
    return isinstance(exc, RuntimeError) and (
        "interpreter shutdown" in text or "cannot schedule new futures" in text
    )


def _active_here(tracker, document_id: str) -> bool:
    with tracker._lock:  # noqa: SLF001 - the tracker has no narrower accessor
        job = tracker._jobs.get(document_id)  # noqa: SLF001
        return job is not None and job.status == "running"


def _alive_elsewhere(tracker_cls, document_id: str) -> bool:
    remote = tracker_cls._remote_job(document_id)   # None without Redis
    if not remote or remote.get("status") != "running":
        return False
    owner = remote.get("owner_instance") or ""
    return bool(owner) and owner != redis_client.INSTANCE_ID and redis_client.instance_alive(owner)


def recover_interrupted_ingestions(store, min_age_seconds: float = 0.0) -> int:
    """Mark orphaned `processing` documents as failed. Returns how many.

    `min_age_seconds` keeps a periodic sweep from touching a document uploaded a
    moment ago whose job is not registered yet; startup passes 0."""
    from app.services.progress import ProgressTracker, get_progress_tracker

    tracker = get_progress_tracker()
    now = time.time()
    recovered = 0
    for document in store.list_processing_documents():
        if min_age_seconds and now - float(document.created_at or 0) < min_age_seconds:
            continue
        if _active_here(tracker, document.id):
            continue
        if _alive_elsewhere(ProgressTracker, document.id):
            logger.info("Document %s is still being ingested by another instance; leaving it.", document.id)
            continue
        store.update_document_status(document.id, DocumentStatus.FAILED, error=INTERRUPTED_MESSAGE)
        logger.warning("Document %s (%s) was left processing by a restart; marked failed.",
                       document.id, document.filename)
        recovered += 1
    return recovered


def start_periodic_recovery(
    store, interval_seconds: float = 120.0, grace_seconds: float = 20.0, first_after_seconds: float = 30.0,
):
    """Re-run the sweep on a daemon thread. Returns the stop event (set it to end the loop).

    The FIRST re-run comes `first_after_seconds` after startup, just past the heartbeat TTL
    (core/redis_client): a process killed a moment before this one started still has a
    live-looking heartbeat at startup, so the startup sweep leaves its jobs alone, and this
    one adopts them."""
    stop = threading.Event()

    def loop() -> None:
        delay = first_after_seconds
        while not stop.wait(delay):
            delay = interval_seconds
            try:
                n = recover_interrupted_ingestions(store, min_age_seconds=grace_seconds)
                if n:
                    logger.warning("Periodic recovery marked %d orphaned ingestion(s) failed.", n)
                from app.services.progress import ProgressTracker

                ProgressTracker.reap_orphans()
            except Exception:  # noqa: BLE001 - a sweep must never kill its thread
                logger.warning("Periodic ingestion recovery failed.", exc_info=True)

    threading.Thread(target=loop, name="ingestion-recovery", daemon=True).start()
    return stop
