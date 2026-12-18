"""
Live progress registry for long-running work (ingestion, summarization).

Why this exists: a 428-page PDF takes minutes to ingest — 317 figures each need
a vision call — and whole-document summarization takes minutes more. Until now
the only signal was `status="processing"`, which is indistinguishable from
"hung". This registry reports WHICH stage is running and how far through it is.

Deliberately NOT in the database:

  - It describes work happening right now. A restart kills the work, so
    persisting its progress durably would only preserve a lie.
  - It updates hundreds of times per job (once per embedded batch, once per
    described figure). Routing that through a database would make the reporting
    cost more than the work it reports on.

The authoritative copy is in this process's memory. When Redis is configured it is
ALSO mirrored there (throttled), so the API process, a separate worker and the UI
all read the same live numbers, and they survive a worker restart long enough to
show how the job ended. Active-job keys carry no TTL (they cannot be evicted);
finished jobs get a short one.

Everything is best-effort: progress reporting must never slow down or break the
operation it is observing, so every public call swallows its own failures.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from app.core import redis_client
from app.core.config import get_settings
from app.core.logger import get_logger
from app.services import cancellation

logger = get_logger(__name__)

# Finished jobs linger briefly so the UI can show a completed state before it
# disappears, rather than rows vanishing mid-glance.
_RETAIN_FINISHED_SECONDS = 45.0
# Hard cap so a runaway producer cannot grow this without bound.
_MAX_JOBS = 200
# Redis mirror writes per job are throttled to this interval (stage changes and
# completion always write).
_MIRROR_INTERVAL = 0.5
# A job another process mirrored to Redis that has not reported for this long is
# shown as "stalled" (its worker most likely died).
_STALLED_AFTER = 600.0


@dataclass
class Job:
    job_id: str
    kind: str                      # "ingestion" | "summarization"
    label: str                     # filename or collection name
    stage: str = "queued"
    # Knowledge base this job works on. Authorization for who may see or cancel a
    # job is derived from it ("" = unattributed: visible to platform admins only).
    collection_id: str = ""
    # Document this job works on ("" when it covers a whole collection). Needed
    # so a job over a RESTRICTED document is not listed - filename and all - to
    # colleagues who cannot read that document.
    document_id: str = ""
    # Who started it. Server-set from the authenticated caller, and the reason a
    # peer in the same tenant cannot stop someone else's job. "" = unknown.
    owner_user_id: str = ""
    # Progress within the current stage. `total` of 0 means indeterminate —
    # the UI shows a moving bar rather than a false percentage.
    current: int = 0
    total: int = 0
    detail: str = ""
    status: str = "running"        # running | done | failed
    error: str = ""
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    # Stage names already completed, so the UI can show the pipeline walked
    # so far instead of only the current step.
    completed_stages: list[str] = field(default_factory=list)
    # When the CURRENT stage began, for a per-stage ETA.
    stage_started_at: float = field(default_factory=time.time)
    # LLM accounting. `calls` counts real model calls; cache hits are separate so
    # the hit rate is honest.
    calls: int = 0
    cache_hits: int = 0
    failed: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_sum_s: float = 0.0
    cost_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        now = time.time()
        elapsed = (self.finished_at or now) - self.started_at
        # Clamped for display. A double-report is a bug (and one was found this
        # way), but "2/1" on screen is worse than a capped count — the reader
        # loses trust in every other number on the panel.
        current = min(self.current, self.total) if self.total > 0 else self.current
        percent: Optional[float] = None
        if self.total > 0:
            percent = round(min(100.0, 100.0 * current / self.total), 1)
        lookups = self.calls + self.cache_hits
        eta: Optional[float] = None
        if self.total > 0 and 0 < current < self.total and self.status == "running":
            eta = round((now - self.stage_started_at) / current * (self.total - current), 1)
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "label": self.label,
            "collection_id": self.collection_id,
            "document_id": self.document_id,
            # Used for authorization and stripped before it reaches a client
            # (see app.api.progress); carried here so the Redis mirror keeps it.
            "owner_user_id": self.owner_user_id,
            "stage": self.stage,
            "current": current,
            "total": self.total,
            "percent": percent,
            "detail": self.detail,
            "status": self.status,
            "error": self.error,
            "elapsed_seconds": round(elapsed, 1),
            "completed_stages": list(self.completed_stages),
            "updated_at": self.updated_at,
            "cancellable": self.status == "running",
            # Stage ETA (None when it cannot be estimated yet, e.g. 0 items done).
            "eta_seconds": eta,
            "llm_calls": self.calls,
            "cache_hits": self.cache_hits,
            "cache_hit_rate": round(self.cache_hits / lookups, 3) if lookups else None,
            "failed": self.failed,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "avg_latency_ms": round(1000 * self.latency_sum_s / self.calls, 1) if self.calls else None,
            "cost_usd": round(self.cost_usd, 4),
        }


class ProgressTracker:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._last_mirror: dict[str, float] = {}

    # -- producers ---------------------------------------------------------

    def start(
        self, job_id: str, kind: str, label: str, stage: str = "queued", collection_id: str = "",
        document_id: str = "", owner_user_id: str = "",
    ) -> None:
        try:
            with self._lock:
                self._prune_locked()
                previous = self._jobs.get(job_id)
                # The API registers a job (with its owner) the moment it is
                # queued; the worker that later picks it up calls start() again
                # without knowing who asked. Keep the owner rather than lose it.
                if previous is not None and previous.status == "running":
                    owner_user_id = owner_user_id or previous.owner_user_id
                    document_id = document_id or previous.document_id
                self._jobs[job_id] = Job(
                    job_id=job_id, kind=kind, label=label, stage=stage, collection_id=collection_id,
                    document_id=document_id, owner_user_id=owner_user_id,
                )
        except Exception:  # noqa: BLE001 — reporting must not break the work
            logger.debug("progress.start failed", exc_info=True)
        self._mirror(job_id, force=True)

    def stage(
        self, job_id: str, stage: str, total: int = 0, detail: str = ""
    ) -> None:
        """Enter a new stage, resetting the counter.

        This is a checkpoint: a stop requested while the job was between stages
        raises JobCancelled here, outside the best-effort try below.
        """
        cancellation.raise_if_cancelled(job_id)
        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                if job.stage and job.stage != stage and job.stage not in job.completed_stages:
                    job.completed_stages.append(job.stage)
                job.stage = stage
                job.current = 0
                job.total = max(0, int(total))
                job.detail = detail
                job.updated_at = job.stage_started_at = time.time()
        except Exception:  # noqa: BLE001
            logger.debug("progress.stage failed", exc_info=True)
        self._mirror(job_id, force=True)

    def advance(self, job_id: str, by: int = 1, detail: Optional[str] = None) -> None:
        cancellation.raise_if_cancelled(job_id)
        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                job.current += by
                if detail is not None:
                    job.detail = detail
                job.updated_at = time.time()
        except Exception:  # noqa: BLE001
            logger.debug("progress.advance failed", exc_info=True)
        self._mirror(job_id)

    def record_call(
        self, job_id: Optional[str], *, tokens_in: int = 0, tokens_out: int = 0,
        latency_s: float = 0.0, cache_hit: bool = False,
    ) -> None:
        """Account for one LLM lookup: a cache hit (free) or a real call."""
        if not job_id:
            return
        try:
            settings = get_settings()
            cost = (
                tokens_in / 1000.0 * float(getattr(settings, "llm_cost_per_1k_input_usd", 0.0))
                + tokens_out / 1000.0 * float(getattr(settings, "llm_cost_per_1k_output_usd", 0.0))
            )
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                if cache_hit:
                    job.cache_hits += 1
                else:
                    job.calls += 1
                    job.tokens_in += tokens_in
                    job.tokens_out += tokens_out
                    job.latency_sum_s += latency_s
                    job.cost_usd += cost
                job.updated_at = time.time()
        except Exception:  # noqa: BLE001
            logger.debug("progress.record_call failed", exc_info=True)

    def record_failure(self, job_id: Optional[str]) -> None:
        if not job_id:
            return
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.failed += 1

    def finish(self, job_id: str, status: str = "done", error: str = "") -> None:
        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                if job.stage and job.stage not in job.completed_stages:
                    job.completed_stages.append(job.stage)
                job.status = status
                job.error = error[:300]
                job.stage = status
                job.finished_at = time.time()
                job.updated_at = job.finished_at
        except Exception:  # noqa: BLE001
            logger.debug("progress.finish failed", exc_info=True)
        self._mirror(job_id, force=True, finished=True)

    # -- consumers ---------------------------------------------------------

    def snapshot(self) -> list[dict[str, Any]]:
        """All known jobs, running first, newest first."""
        with self._lock:
            self._prune_locked()
            jobs = [j.to_dict() for j in self._jobs.values()]
        # Jobs running in OTHER processes (a separate worker) appear via Redis.
        known = {j["job_id"] for j in jobs}
        jobs.extend(j for j in self._remote_jobs() if j["job_id"] not in known)
        jobs.sort(key=lambda j: (j["status"] != "running", -j["updated_at"]))
        return jobs

    def get(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                return job.to_dict()
        return self._remote_job(job_id)

    # -- Redis mirror ------------------------------------------------------

    def _mirror(self, job_id: str, force: bool = False, finished: bool = False) -> None:
        """Best-effort copy of one job's state to Redis for other processes."""
        settings = get_settings()
        if not getattr(settings, "redis_url", ""):
            return
        now = time.monotonic()
        if not force and now - self._last_mirror.get(job_id, 0.0) < _MIRROR_INTERVAL:
            return
        with self._lock:
            job = self._jobs.get(job_id)
            payload = job.to_dict() if job else None
        if payload is None:
            return
        self._last_mirror[job_id] = now
        # Who is running this, so recovery can tell a live sibling from a dead process.
        payload["owner_instance"] = redis_client.INSTANCE_ID
        redis_client.ensure_heartbeat()
        ttl = int(getattr(settings, "redis_finished_job_ttl_seconds", 3600))
        key = redis_client.key("progress", job_id)

        def write(r):
            # No TTL while the job runs, so it cannot be evicted mid-flight.
            r.set(key, json.dumps(payload), ex=ttl if finished else None)

        redis_client.safely(write)
        if finished:
            from app.services import cancellation

            cancellation.expire_cancel(job_id, ttl)
            self._last_mirror.pop(job_id, None)

    @staticmethod
    def _flag_stalled(job: dict[str, Any]) -> dict[str, Any]:
        """An active-job key has no TTL (so it cannot be evicted), which means a
        worker that died mid-job leaves it behind. A running job that has not
        reported for this long is shown as stalled rather than eternally running."""
        if job.get("status") == "running" and time.time() - float(job.get("updated_at") or 0) > _STALLED_AFTER:
            job = {**job, "status": "stalled", "cancellable": False}
        return job

    @classmethod
    def _remote_job(cls, job_id: str) -> Optional[dict[str, Any]]:
        raw = redis_client.safely(lambda r: r.get(redis_client.key("progress", job_id)))
        try:
            return cls._flag_stalled(json.loads(raw)) if raw else None
        except ValueError:
            return None

    @classmethod
    def _remote_jobs(cls) -> list[dict[str, Any]]:
        def scan(r):
            keys = list(r.scan_iter(match=redis_client.key("progress", "*"), count=100))[:_MAX_JOBS]
            return r.mget(keys) if keys else []

        out: list[dict[str, Any]] = []
        for raw in redis_client.safely(scan, default=[]) or []:
            try:
                if raw:
                    out.append(cls._flag_stalled(json.loads(raw)))
            except ValueError:
                continue
        return out

    @classmethod
    def reap_orphans(cls) -> int:
        """Finish Redis job records whose owning process is gone.

        An active-job key has no TTL (so memory pressure cannot evict a live job's
        progress), which means a process that dies mid-job leaves its record
        `running` forever. A record whose owner has stopped beating is finished as
        failed and given the normal short TTL, so it stops cluttering /api/progress
        and stops crowding live jobs out of the capped listing."""
        reaped = 0
        ttl = int(getattr(get_settings(), "redis_finished_job_ttl_seconds", 3600))
        for job in cls._remote_jobs():
            if job.get("status") not in ("running", "stalled"):
                continue
            owner = job.get("owner_instance") or ""
            if owner == redis_client.INSTANCE_ID:
                continue  # ours: the in-memory copy is authoritative
            if owner and redis_client.instance_alive(owner):
                continue  # a live sibling's
            dead = {**job, "status": "failed", "stage": "failed", "cancellable": False,
                    "error": "The process running this job stopped before it finished."}
            redis_client.safely(lambda r, j=dead: r.set(
                redis_client.key("progress", j["job_id"]), json.dumps(j), ex=ttl,
            ))
            reaped += 1
        return reaped

    def _prune_locked(self) -> None:
        now = time.time()
        stale = [
            jid for jid, job in self._jobs.items()
            if job.finished_at is not None and (now - job.finished_at) > _RETAIN_FINISHED_SECONDS
        ]
        for jid in stale:
            self._jobs.pop(jid, None)

        if len(self._jobs) > _MAX_JOBS:
            # Drop the oldest finished jobs first; never evict running work.
            evictable = sorted(
                (j for j in self._jobs.values() if j.finished_at is not None),
                key=lambda j: j.finished_at or 0,
            )
            for job in evictable[: len(self._jobs) - _MAX_JOBS]:
                self._jobs.pop(job.job_id, None)


_tracker: Optional[ProgressTracker] = None


def get_progress_tracker() -> ProgressTracker:
    global _tracker
    if _tracker is None:
        _tracker = ProgressTracker()
    return _tracker
