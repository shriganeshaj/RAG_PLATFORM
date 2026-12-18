"""Admission control for every model call: deadlines, per-purpose concurrency, bounded queues,
a circuit breaker, and isolation between interactive answers and background work.

Why this exists. The model endpoint is shared and slow (a 1-token request has a 6-18 s floor, ~14
tokens/s decode). Before this module nothing limited how many calls the application piled onto it:

* a reranker that "timed out" only stopped WAITING -- its worker threads kept the HTTP request open
  (120 s read timeout), then `_with_retry` re-sent it up to 3 more times, and the halves-retry doubled
  that again, so one slow rerank became up to ~8 inference requests;
* evaluation judges (4 calls per answer) and follow-up suggestions ran on the same endpoint at the same
  priority as the user's answer, so background work delayed the very request a person was waiting on;
* nothing failed fast when the endpoint was down: every call burned its full timeout.

Concepts
--------
Purpose class     every call has a purpose (llm_ledger.PURPOSES); `class_of` maps it to
                  ``critical`` (the answer itself), ``interactive`` (rerank, plans, spell-check,
                  claim verification: needed before/for the answer) or ``background`` (judges,
                  follow-ups, ragas, ingestion): work nobody is waiting for.
Slots             a provider has `llm_provider_max_concurrency` slots. Each purpose has its own cap
                  (`llm_purpose_limits`), and ``background`` work may only use slots that leave
                  `llm_interactive_reserve` free, so a burst of judges can never occupy the whole
                  endpoint while someone is chatting.
Bounded queues    a call that cannot get a slot waits in a queue of at most `llm_purpose_queue_max`;
                  beyond that it is REJECTED at once (LLMOverloaded) and the caller degrades. An
                  unbounded queue only turns overload into latency.
Deadlines         `deadline_scope(seconds)` binds an absolute deadline to the current context. The
                  queue wait, every retry and the HTTP read timeout are all clipped to what is left, so
                  an abandoned call ENDS (its connection is closed, which makes the serving engine
                  abort the request) instead of running on after the caller moved on.
Circuit breaker   consecutive infrastructure failures (transport errors, 5xx, provider-default
                  timeouts) open the breaker per provider for `llm_breaker_cooldown_s`; calls then fail
                  at once with LLMUnavailable instead of each burning a timeout. After the cooldown a
                  single probe is allowed. A timeout caused by a caller's own (shorter) deadline is NOT
                  an infrastructure failure and does not count.

Contexts: the deadline, like the ledger's trace/purpose, is a contextvar, so pool submissions must go
through `llm_ledger.submit_in_context` (they already do for every model-calling pool).
"""
from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, Iterator, Optional

from app.core.logger import get_logger

logger = get_logger(__name__)


class LLMAdmissionError(RuntimeError):
    """A call was not sent. `reason` is stable for metrics: queue_full | deadline | breaker_open | cancelled."""

    reason = "rejected"

    def __init__(self, message: str, purpose: str = ""):
        super().__init__(message)
        self.purpose = purpose


class LLMOverloaded(LLMAdmissionError):
    reason = "queue_full"


class LLMDeadlineExceeded(LLMAdmissionError):
    reason = "deadline"


class LLMUnavailable(LLMAdmissionError):
    reason = "breaker_open"


class LLMCancelled(LLMAdmissionError):
    reason = "cancelled"


# --- purpose classes ---------------------------------------------------------------------------

CRITICAL = "critical"
INTERACTIVE = "interactive"
BACKGROUND = "background"

_CLASS = {
    "generation": CRITICAL, "generation_fallback": CRITICAL,
    "rerank": INTERACTIVE, "answer_plan": INTERACTIVE, "retrieval_plan": INTERACTIVE,
    "query_rewrite": INTERACTIVE, "spellcheck": INTERACTIVE, "claim_extract": INTERACTIVE,
    "claim_verify": INTERACTIVE, "answer_repair": INTERACTIVE, "guardrail": INTERACTIVE,
    "judge": BACKGROUND, "ragas": BACKGROUND, "followups": BACKGROUND, "summarization": BACKGROUND,
    "vision": BACKGROUND, "table_summary": BACKGROUND, "entity_extraction": BACKGROUND,
}

#: Per-purpose concurrency when settings give none. The provider total is the hard ceiling.
DEFAULT_PURPOSE_LIMITS = {
    "generation": 6, "generation_fallback": 2, "rerank": 4, "claim_extract": 2, "claim_verify": 3,
    "answer_repair": 2, "answer_plan": 2, "retrieval_plan": 2, "query_rewrite": 2, "spellcheck": 2,
    "judge": 2, "ragas": 2, "followups": 1, "summarization": 4, "vision": 2, "table_summary": 2,
    "entity_extraction": 2,
}

#: Calls the application deliberately does NOT retry at the HTTP layer: each has its own fallback
#: (keep retrieval order, mark evaluation failed, show no suggestions), and a retry would multiply load
#: on an endpoint that is already the problem. Generation keeps connection-level retries only.
NO_RETRY_PURPOSES = frozenset({"rerank", "judge", "ragas", "followups", "spellcheck", "query_rewrite"})


def class_of(purpose: str) -> str:
    return _CLASS.get(purpose or "", INTERACTIVE)


# --- deadline / cancellation context ---------------------------------------------------------

_deadline: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar("llm_deadline", default=None)
_cancel: contextvars.ContextVar[Optional[threading.Event]] = contextvars.ContextVar("llm_cancel", default=None)


class CancelToken:
    """Set by whoever abandons a group of calls; checked before every queue wait and retry."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


@contextlib.contextmanager
def deadline_scope(seconds: Optional[float], token: Optional[CancelToken] = None) -> Iterator[Optional[CancelToken]]:
    """Every model call made inside the block must finish within `seconds` (the tighter of this and
    any enclosing deadline). `token`, when given, lets the caller abort them early."""
    marks = []
    if seconds is not None and seconds > 0:
        new = time.monotonic() + float(seconds)
        current = _deadline.get()
        marks.append((_deadline, _deadline.set(new if current is None else min(current, new))))
    if token is not None:
        marks.append((_cancel, _cancel.set(token._event)))
    try:
        yield token
    finally:
        for var, mark in reversed(marks):
            var.reset(mark)


def remaining_seconds() -> Optional[float]:
    """Seconds left on the current deadline, or None when there is none."""
    deadline = _deadline.get()
    return None if deadline is None else deadline - time.monotonic()


def is_cancelled() -> bool:
    event = _cancel.get()
    return bool(event is not None and event.is_set())


def request_timeout(default: float) -> float:
    """HTTP timeout for one provider call: the provider default, clipped to the deadline.

    This is what makes cancellation real. A blocking `httpx` call cannot be interrupted from
    another thread, but a read timeout equal to the time left closes the socket when the deadline
    passes, and a closed connection is how a serving engine learns to abort the request."""
    left = remaining_seconds()
    if left is None:
        return default
    if left <= 0:
        raise LLMDeadlineExceeded("deadline already passed before the request was sent")
    return max(0.05, min(default, left))


def deadline_expired() -> bool:
    left = remaining_seconds()
    return left is not None and left <= 0


# --- in-flight streams: the only way to interrupt a blocked read ---------------------------------------------
# A blocking `httpx` read cannot be interrupted from another thread, but CLOSING the response from that thread
# makes the read raise at once, and a closed socket is how a serving engine learns to stop generating. A
# streamed call registers its response's `close` here under its trace id; whoever abandons the request (a client
# that disconnected, a stop button) calls `abort_inflight(trace_id)`.

_INFLIGHT: Dict[str, set] = {}
_INFLIGHT_LOCK = threading.Lock()
_ABORTED: Dict[str, float] = {}


def register_inflight(trace_id: Optional[str], closer) -> None:
    if not trace_id:
        return
    with _INFLIGHT_LOCK:
        _INFLIGHT.setdefault(trace_id, set()).add(closer)
        already = trace_id in _ABORTED
    if already:                                 # the request was abandoned before this call opened: close it now
        try:
            closer()
        except Exception:  # noqa: BLE001
            pass


def unregister_inflight(trace_id: Optional[str], closer) -> None:
    if not trace_id:
        return
    with _INFLIGHT_LOCK:
        bucket = _INFLIGHT.get(trace_id)
        if bucket is not None:
            bucket.discard(closer)
            if not bucket:
                _INFLIGHT.pop(trace_id, None)


def abort_inflight(trace_id: Optional[str]) -> int:
    """Close every model stream this request has open. Returns how many were closed. Also remembers the
    abort so a call that opens a moment later is closed on arrival."""
    if not trace_id:
        return 0
    with _INFLIGHT_LOCK:
        closers = list(_INFLIGHT.pop(trace_id, ()))
        now = time.monotonic()
        _ABORTED[trace_id] = now
        for k in [k for k, t in _ABORTED.items() if now - t > 120.0]:
            _ABORTED.pop(k, None)
    closed = 0
    for closer in closers:
        try:
            closer()
            closed += 1
        except Exception:  # noqa: BLE001 - already closed / finished
            pass
    return closed


def was_aborted(trace_id: Optional[str]) -> bool:
    if not trace_id:
        return False
    with _INFLIGHT_LOCK:
        return trace_id in _ABORTED


# --- the governor --------------------------------------------------------------------------------

@dataclass
class _PurposeStats:
    admitted: int = 0
    rejected_queue_full: int = 0
    rejected_deadline: int = 0
    rejected_breaker: int = 0
    rejected_cancelled: int = 0
    deadline_timeouts: int = 0       # calls that started and ran into their own deadline
    wait_ms: Deque[float] = field(default_factory=lambda: deque(maxlen=500))


class Breaker:
    """Closed -> open after `threshold` consecutive infrastructure failures -> one probe after the
    cooldown -> closed on success / open again on failure."""

    def __init__(self, threshold: int, cooldown_s: float):
        self.threshold = max(1, int(threshold))
        self.cooldown_s = float(cooldown_s)
        self._failures = 0
        self._opened_at: Optional[float] = None
        self._probing = False
        self._lock = threading.Lock()

    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "closed"
            return "half_open" if time.monotonic() - self._opened_at >= self.cooldown_s else "open"

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if time.monotonic() - self._opened_at < self.cooldown_s:
                return False
            if self._probing:
                return False
            self._probing = True
            return True

    def success(self) -> None:
        with self._lock:
            self._failures, self._opened_at, self._probing = 0, None, False

    def failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._probing or self._failures >= self.threshold:
                if self._opened_at is None:
                    logger.warning("LLM circuit breaker OPEN after %d consecutive failures.", self._failures)
                self._opened_at = time.monotonic()
                self._probing = False

    def release_probe(self) -> None:
        """A probe that ended without a verdict (e.g. the caller's own deadline): allow another."""
        with self._lock:
            self._probing = False


class Slot:
    """Held for the life of one admitted call. Report the outcome so the breaker learns."""

    def __init__(self, governor: "LLMGovernor", purpose: str, provider: str, waited_ms: float,
                 tenant: Optional[str] = None):
        self._g, self.purpose, self.provider, self.waited_ms = governor, purpose, provider, waited_ms
        self.tenant = tenant
        self.lease = None            # cross-worker lease (llm_global_slots), when global limits are on
        self._done = False

    def finish(self, exc: Optional[BaseException] = None, deadline_induced: bool = False) -> None:
        if self._done:
            return
        self._done = True
        self._g._release(self, exc, deadline_induced)


class LLMGovernor:
    def __init__(self, settings=None):
        self._settings = settings
        self._cond = threading.Condition()
        self._in_flight: Dict[str, int] = {}
        self._queued: Dict[str, int] = {}
        self._provider_in_flight: Dict[str, int] = {}
        self._stats: Dict[str, _PurposeStats] = {}
        self._breakers: Dict[str, Breaker] = {}
        # Work whose caller gave up (deadline) while the worker was still running. With the deadline bound
        # to the HTTP timeout this should drain to zero within moments; a value that stays above zero is
        # an abandoned request still holding the endpoint, which is exactly what must be visible.
        self._abandoned_active = 0
        self._abandoned_total = 0
        self._abandoned_resolved = 0
        self._tenant_in_flight: Dict[tuple, int] = {}
        self._tenant_queued: Dict[tuple, int] = {}
        self._global_wait_ms: Deque[float] = deque(maxlen=500)
        self._global_refused: Dict[str, int] = {}

    def abandoned_start(self) -> None:
        with self._cond:
            self._abandoned_active += 1
            self._abandoned_total += 1

    def abandoned_end(self) -> None:
        with self._cond:
            self._abandoned_active = max(0, self._abandoned_active - 1)
            self._abandoned_resolved += 1

    # -- configuration (read live so tests and env changes apply without a restart) ----------------
    def _cfg(self, name: str, default):
        settings = self._settings
        if settings is None:
            try:
                from app.core.config import get_settings

                settings = get_settings()
            except Exception:  # noqa: BLE001
                return default
        value = getattr(settings, name, None)
        return default if value is None else value

    def enabled(self) -> bool:
        return bool(self._cfg("llm_governor_enabled", True))

    def _purpose_limit(self, purpose: str) -> int:
        limits = self._cfg("llm_purpose_limits", None) or {}
        return max(1, int(limits.get(purpose, DEFAULT_PURPOSE_LIMITS.get(purpose, 2))))

    def _provider_total(self) -> int:
        return max(1, int(self._cfg("llm_provider_max_concurrency", 8)))

    def _background_cap(self) -> int:
        """Slots background work may hold in total: the provider total minus the interactive reserve."""
        reserve = max(0, int(self._cfg("llm_interactive_reserve", 3)))
        return max(1, self._provider_total() - reserve)

    def _queue_max(self, purpose: str) -> int:
        return max(0, int(self._cfg("llm_purpose_queue_max", 8)))

    def breaker(self, provider: str) -> Breaker:
        with self._cond:
            br = self._breakers.get(provider)
            if br is None:
                br = self._breakers[provider] = Breaker(
                    self._cfg("llm_breaker_threshold", 5), self._cfg("llm_breaker_cooldown_s", 20.0),
                )
            return br

    def _stat(self, purpose: str) -> _PurposeStats:
        st = self._stats.get(purpose)
        if st is None:
            st = self._stats[purpose] = _PurposeStats()
        return st

    # -- admission -------------------------------------------------------------------------------------
    def _background_in_flight(self) -> int:
        return sum(n for p, n in self._in_flight.items() if class_of(p) == BACKGROUND)

    def _tenant_cap(self, purpose: str) -> int:
        """Slots of one purpose a single tenant may hold WHILE another tenant wants some. 0 = no cap."""
        share = float(self._cfg("llm_tenant_max_share", 0.6))
        if share >= 1.0:
            return 0
        import math

        return max(1, math.ceil(self._purpose_limit(purpose) * share))

    def _others_want(self, purpose: str, tenant: str) -> bool:
        """Is any OTHER tenant holding or waiting for a slot of this purpose? (work-conserving fairness)"""
        for (p, t), n in self._tenant_in_flight.items():
            if p == purpose and t != tenant and n > 0:
                return True
        for (p, t), n in self._tenant_queued.items():
            if p == purpose and t != tenant and n > 0:
                return True
        return False

    def _can_run(self, purpose: str, provider: str, tenant: Optional[str] = None) -> bool:
        if self._in_flight.get(purpose, 0) >= self._purpose_limit(purpose):
            return False
        cap = self._tenant_cap(purpose) if tenant else 0
        if cap and self._tenant_in_flight.get((purpose, tenant), 0) >= cap and self._others_want(purpose, tenant):
            return False
        if self._provider_in_flight.get(provider, 0) >= self._provider_total():
            return False
        if class_of(purpose) == BACKGROUND and self._background_in_flight() >= self._background_cap():
            return False
        return True

    def acquire(self, purpose: str, provider: str = "default") -> Slot:
        """Wait (bounded) for a slot. Raises LLMUnavailable / LLMOverloaded / LLMDeadlineExceeded /
        LLMCancelled -- in every case the call was NOT sent."""
        purpose = purpose or "unlabelled"
        started = time.monotonic()
        breaker = self.breaker(provider)
        try:
            from app.core.llm_ledger import current_tenant_id

            tenant = current_tenant_id()
        except Exception:  # noqa: BLE001
            tenant = None
        with self._cond:
            stat = self._stat(purpose)
            if not breaker.allow():
                stat.rejected_breaker += 1
                raise LLMUnavailable(f"model endpoint circuit breaker is {breaker.state()}", purpose)
            queued = False
            try:
                while not self._can_run(purpose, provider, tenant):
                    if not queued:
                        if self._queued.get(purpose, 0) >= self._queue_max(purpose):
                            stat.rejected_queue_full += 1
                            raise LLMOverloaded(f"{purpose}: queue full", purpose)
                        self._queued[purpose] = self._queued.get(purpose, 0) + 1
                        if tenant:
                            self._tenant_queued[(purpose, tenant)] = self._tenant_queued.get((purpose, tenant), 0) + 1
                        queued = True
                    if is_cancelled():
                        stat.rejected_cancelled += 1
                        raise LLMCancelled(f"{purpose}: cancelled while queued", purpose)
                    left = remaining_seconds()
                    if left is not None and left <= 0:
                        stat.rejected_deadline += 1
                        raise LLMDeadlineExceeded(f"{purpose}: deadline passed while queued", purpose)
                    self._cond.wait(timeout=min(0.25, left) if left is not None else 0.25)
            except BaseException:
                breaker.release_probe()
                raise
            finally:
                if queued:
                    self._queued[purpose] -= 1
                    if tenant:
                        self._tenant_queued[(purpose, tenant)] = max(
                            0, self._tenant_queued.get((purpose, tenant), 0) - 1,
                        )
            self._in_flight[purpose] = self._in_flight.get(purpose, 0) + 1
            self._provider_in_flight[provider] = self._provider_in_flight.get(provider, 0) + 1
            if tenant:
                self._tenant_in_flight[(purpose, tenant)] = self._tenant_in_flight.get((purpose, tenant), 0) + 1
            stat.admitted += 1
            waited = (time.monotonic() - started) * 1000.0
            stat.wait_ms.append(waited)
        slot = Slot(self, purpose, provider, waited, tenant)
        # The process-level slot is held; now the cross-worker one (outside the lock: it may poll).
        try:
            self._acquire_global(slot, purpose, provider, tenant)
        except BaseException as exc:
            slot.finish(exc, deadline_induced=_is_deadline_induced(exc))
            raise
        return slot

    def _acquire_global(self, slot: "Slot", purpose: str, provider: str, tenant: Optional[str]) -> None:
        """Take a lease against the limits shared by every worker (Redis). No-op without Redis or when
        `llm_global_limits` is "off". Waits only as long as the caller's deadline (or llm_global_wait_s)."""
        from app.core.llm_global_slots import get_global_slots

        slots = get_global_slots()
        if not slots.enabled(self._settings):
            return
        started = time.monotonic()
        wait_cap = float(self._cfg("llm_global_wait_s", 30.0))
        left0 = remaining_seconds()
        # Short and renewed while the call runs (see llm_global_slots): a crashed worker's slots free up within
        # about `llm_lease_ttl_s`, however long the longest legitimate call is.
        ttl = float(self._cfg("llm_lease_ttl_s", 30.0))
        while True:
            lease, refused_by = slots.try_acquire(
                provider=provider, purpose=purpose, is_background=class_of(purpose) == BACKGROUND, tenant=tenant,
                provider_limit=self._provider_total(), background_limit=self._background_cap(),
                purpose_limit=self._purpose_limit(purpose), tenant_cap=self._tenant_cap(purpose) if tenant else 0,
                ttl_s=max(1.0, ttl),
            )
            if lease is not None:
                slot.lease = lease
                self._global_wait_ms.append((time.monotonic() - started) * 1000.0)
                return
            with self._cond:
                self._global_refused[refused_by or "?"] = self._global_refused.get(refused_by or "?", 0) + 1
            if is_cancelled():
                raise LLMCancelled(f"{purpose}: cancelled while waiting for a shared slot", purpose)
            left = remaining_seconds()
            if left is not None and left <= 0:
                raise LLMDeadlineExceeded(f"{purpose}: deadline passed waiting for a shared slot", purpose)
            if time.monotonic() - started >= (min(wait_cap, left) if left is not None else wait_cap):
                raise LLMOverloaded(f"{purpose}: shared limit ({refused_by}) held by other workers", purpose)
            time.sleep(0.05)

    def _release(self, slot: Slot, exc: Optional[BaseException], deadline_induced: bool) -> None:
        breaker = self.breaker(slot.provider)
        if slot.lease is not None:
            from app.core.llm_global_slots import get_global_slots

            get_global_slots().release(slot.lease)
            slot.lease = None
        with self._cond:
            self._in_flight[slot.purpose] = max(0, self._in_flight.get(slot.purpose, 0) - 1)
            self._provider_in_flight[slot.provider] = max(0, self._provider_in_flight.get(slot.provider, 0) - 1)
            if slot.tenant:
                key = (slot.purpose, slot.tenant)
                self._tenant_in_flight[key] = max(0, self._tenant_in_flight.get(key, 0) - 1)
            if deadline_induced:
                self._stat(slot.purpose).deadline_timeouts += 1
            self._cond.notify_all()
        if exc is None:
            breaker.success()
        elif deadline_induced:
            breaker.release_probe()          # the caller's own limit: says nothing about the endpoint
        elif is_infrastructure_failure(exc):
            breaker.failure()
        else:
            breaker.success()                # a 4xx / bad request: the endpoint answered

    @contextlib.contextmanager
    def admit(self, purpose: str, provider: str = "default") -> Iterator[Slot]:
        if not self.enabled():
            yield Slot(self, purpose or "unlabelled", provider, 0.0)
            return
        slot = self.acquire(purpose, provider)
        try:
            yield slot
        except BaseException as exc:
            slot.finish(exc, deadline_induced=_is_deadline_induced(exc))
            raise
        else:
            slot.finish(None)

    # -- metrics ------------------------------------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._cond:
            purposes = {}
            for name in sorted(set(self._stats) | set(self._in_flight)):
                st = self._stat(name)
                waits = sorted(st.wait_ms)
                purposes[name] = {
                    "class": class_of(name), "limit": self._purpose_limit(name),
                    "in_flight": self._in_flight.get(name, 0), "queued": self._queued.get(name, 0),
                    "admitted": st.admitted, "rejected_queue_full": st.rejected_queue_full,
                    "rejected_deadline": st.rejected_deadline, "rejected_breaker": st.rejected_breaker,
                    "rejected_cancelled": st.rejected_cancelled, "deadline_timeouts": st.deadline_timeouts,
                    "queue_wait_ms_p50": round(waits[len(waits) // 2], 1) if waits else None,
                    "queue_wait_ms_p95": round(waits[min(len(waits) - 1, int(0.95 * (len(waits) - 1)))], 1)
                    if waits else None,
                }
            breakers = {p: b.state() for p, b in self._breakers.items()}
        return {
            "enabled": self.enabled(), "provider_max_concurrency": self._provider_total(),
            "background_cap": self._background_cap(), "breakers": breakers, "purposes": purposes,
            "abandoned": {"active": self._abandoned_active, "total": self._abandoned_total,
                          "resolved": self._abandoned_resolved},
            "global": {
                "refused": dict(self._global_refused),
                "wait_ms_p95": round(sorted(self._global_wait_ms)[min(len(self._global_wait_ms) - 1,
                                      int(0.95 * (len(self._global_wait_ms) - 1)))], 1) if self._global_wait_ms else None,
            },
        }

    def reset(self) -> None:  # tests
        with self._cond:
            self._in_flight.clear()
            self._queued.clear()
            self._provider_in_flight.clear()
            self._stats.clear()
            self._breakers.clear()
            self._abandoned_active = self._abandoned_total = self._abandoned_resolved = 0
            self._tenant_in_flight.clear()
            self._tenant_queued.clear()
            self._global_wait_ms.clear()
            self._global_refused.clear()
            self._cond.notify_all()


def _is_httpx(exc: BaseException, *names: str) -> bool:
    """`exc` is (a subclass of) one of the named httpx exception classes.

    Matched on the class hierarchy instead of `import httpx`: this module makes no network calls, and
    keeping the import out of it keeps "only the model-client modules touch the network" true (and
    checkable) for the whole application.
    """
    return any(c.__module__.split(".")[0] == "httpx" and c.__name__ in names for c in type(exc).__mro__)


def is_timeout_exception(exc: BaseException) -> bool:
    """A timeout however it surfaced: an httpx timeout or the builtin."""
    return isinstance(exc, TimeoutError) or _is_httpx(exc, "TimeoutException")


def is_infrastructure_failure(exc: BaseException) -> bool:
    """Transport errors, 5xx and 429 are the endpoint's health; a 4xx the caller caused is not."""
    if isinstance(exc, LLMAdmissionError):
        return False
    if is_timeout_exception(exc) or _is_httpx(exc, "TransportError"):
        return True
    if _is_httpx(exc, "HTTPStatusError"):
        code = exc.response.status_code  # type: ignore[attr-defined]
        return code == 429 or code >= 500
    return False


def _is_deadline_induced(exc: BaseException) -> bool:
    """A timeout/disconnect that happened because the CALLER's deadline (or cancel) ran out."""
    if isinstance(exc, LLMAdmissionError):
        return isinstance(exc, (LLMDeadlineExceeded, LLMCancelled))
    left = remaining_seconds()
    return bool((left is not None and left <= 0.25) or is_cancelled())


_GOVERNOR = LLMGovernor()


def get_governor() -> LLMGovernor:
    return _GOVERNOR
