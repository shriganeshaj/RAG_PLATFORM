"""One ledger for EVERY model call the platform makes.

Why this exists: before, only the final generation call reached the usage table
(`chat._track_generation_usage`) and `token_budget.GLOBAL_STATS` only counted
prompt sizes. Rerank batches, the four evaluation judges, claim extraction /
verification / repair, follow-up suggestions, planning, spell-check and every
summarization call were invisible, so a 70-second request showed one 37-second
call and nothing to explain the rest.

`llm_client.chat_completion` / `stream_chat_completion` record each call here with:

  purpose            what the call was for (a fixed vocabulary, see PURPOSES)
  queue_ms           time spent waiting BEFORE the request left: rate-limit slot,
                     budget pre-flight, retry back-off sleeps
  provider_ms        time inside the provider call (network + model inference)
  ttft_ms            streaming only: request sent -> first token
  prompt_tokens      counted with the calibrated tokenizer (the providers do not
                     surface `usage`, see TelemetryUsage)
  completion_tokens  counted from the returned text
  tokens_per_second  completion_tokens / generation time (streaming: after the
                     first token; blocking: over provider_ms)
  attempts, status

Cache hits are a SEPARATE counter (`cache_hit`): "0 model calls because every
summarization section was served from the cache" and "0 model calls because
nothing was instrumented" used to look identical.

A call is attributed to a request through `llm_scope(trace_id=..., purpose=...)`
(contextvars). Thread pools do not propagate contextvars, so pool submissions go
through `submit_in_context`.
"""
from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from collections import deque
from concurrent.futures import Executor, Future
from dataclasses import asdict, dataclass, field
from typing import Callable, Deque, Dict, Iterator, List, Optional

#: Fixed vocabulary so dashboards group stably. Anything else is stored as given.
PURPOSES = (
    "generation", "generation_fallback", "followups", "rerank", "judge",
    "claim_extract", "claim_verify", "answer_repair", "answer_plan", "retrieval_plan",
    "query_rewrite", "spellcheck", "summarization", "vision", "table_summary",
    "entity_extraction", "guardrail", "ragas", "unlabelled",
)

_purpose: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("llm_purpose", default=None)
_trace: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("llm_trace", default=None)
_request: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("llm_request", default=None)
_tenant: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("llm_tenant", default=None)

_RING = 5000          # calls kept in memory for percentiles / per-trace lookups
_TRACE_CAP = 200      # calls kept per trace


@dataclass
class CallRecord:
    purpose: str
    model: str
    stream: bool
    trace_id: Optional[str]
    started_at: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    queue_ms: float = 0.0
    #: Retry back-off sleeping, a PART of `queue_ms` (which has always included it) reported separately
    #: so queue time and retry time can be told apart. 0.0 for a call that was not retried.
    retry_ms: float = 0.0
    provider_ms: float = 0.0
    total_ms: float = 0.0
    ttft_ms: Optional[float] = None
    tokens_per_second: Optional[float] = None
    attempts: int = 1
    max_tokens: int = 0
    hit_cap: bool = False   # output reached max_tokens: the text was probably cut off
    finish_reason: str = ""      # the provider's own stop reason ("stop" | "length" | ...) when it gave one
    usage_source: str = "estimated"   # "server" when prompt/completion tokens are the provider's counts
    status: str = "ok"
    error: str = ""
    # --- lifecycle (how the call ENDED, separate from whether it errored) -----------------------
    #: One id per logical request (e.g. one rerank pass); every model call it makes shares it, so a
    #: pass's queue wait, provider time, retries and cancellation can be read together.
    request_id: str = ""
    #: critical | interactive | background (app.core.llm_governor.class_of)
    workload: str = ""
    #: completed | timed_out | cancelled | skipped_overloaded | breaker_open | provider_error
    outcome: str = "completed"
    #: The deadline the call ran under (ms from when it was admitted), None when unbounded.
    deadline_ms: Optional[float] = None
    #: Milliseconds the call was still running past that deadline (0 = it ended in time). Non-zero is
    #: the signature of an abandoned request: the caller moved on but the connection stayed open.
    overrun_ms: float = 0.0
    #: The client closed the connection because the deadline passed. This is what we CAN observe from
    #: the application; whether the serving engine then stopped generating is not observable here.
    connection_closed_on_deadline: bool = False

    def as_dict(self) -> dict:
        d = asdict(self)
        for k in ("queue_ms", "retry_ms", "provider_ms", "total_ms", "ttft_ms", "tokens_per_second", "started_at",
                  "deadline_ms", "overrun_ms"):
            if d[k] is not None:
                d[k] = round(d[k], 2)
        return d


@contextlib.contextmanager
def llm_scope(
    *, trace_id: Optional[str] = None, purpose: Optional[str] = None, tenant_id: Optional[str] = None,
) -> Iterator[None]:
    """Attribute every model call made inside the block to `trace_id` / `purpose` / `tenant_id`.
    The tenant is used for admission fairness only (never logged with content)."""
    tokens = []
    if tenant_id is not None:
        tokens.append((_tenant, _tenant.set(str(tenant_id))))
    if trace_id is not None:
        tokens.append((_trace, _trace.set(trace_id)))
    if purpose is not None:
        tokens.append((_purpose, _purpose.set(purpose)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


@contextlib.contextmanager
def request_scope(request_id: Optional[str] = None) -> Iterator[str]:
    """Group the model calls of ONE logical request (a rerank pass, a verification round) under an id."""
    import uuid

    rid = request_id or uuid.uuid4().hex[:12]
    token = _request.set(rid)
    try:
        yield rid
    finally:
        _request.reset(token)


def current_request_id() -> Optional[str]:
    return _request.get()


def current_tenant_id() -> Optional[str]:
    return _tenant.get()


def current_trace_id() -> Optional[str]:
    explicit = _trace.get()
    if explicit:
        return explicit
    try:  # the telemetry middleware binds one per request when contextvars did propagate
        from app.telemetry import context as tctx
        return tctx.get_trace_id()
    except Exception:  # noqa: BLE001
        return None


def current_purpose() -> Optional[str]:
    return _purpose.get()


def submit_in_context(pool: Executor, fn: Callable, *args, **kwargs) -> Future:
    """`pool.submit`, but the worker sees the caller's contextvars (trace + purpose).
    Plain `submit` does not copy them, so pooled model calls lost their trace."""
    ctx = contextvars.copy_context()
    return pool.submit(ctx.run, fn, *args, **kwargs)


def _pct(values: List[float], q: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 1)


class LLMLedger:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ring: Deque[CallRecord] = deque(maxlen=_RING)
        self._by_trace: "Dict[str, List[CallRecord]]" = {}
        self._trace_order: Deque[str] = deque()
        self._cache_hits: Dict[str, int] = {}
        self._by_request: "Dict[str, List[CallRecord]]" = {}
        self._request_order: Deque[str] = deque()
        self._started = time.time()

    # -- write ----------------------------------------------------------
    def record(self, rec: CallRecord) -> None:
        with self._lock:
            self._ring.append(rec)
            if rec.trace_id:
                bucket = self._by_trace.get(rec.trace_id)
                if bucket is None:
                    bucket = self._by_trace[rec.trace_id] = []
                    self._trace_order.append(rec.trace_id)
                    while len(self._trace_order) > 500:
                        self._by_trace.pop(self._trace_order.popleft(), None)
                if len(bucket) < _TRACE_CAP:
                    bucket.append(rec)
            if rec.request_id:
                rb = self._by_request.get(rec.request_id)
                if rb is None:
                    rb = self._by_request[rec.request_id] = []
                    self._request_order.append(rec.request_id)
                    while len(self._request_order) > 1000:
                        self._by_request.pop(self._request_order.popleft(), None)
                if len(rb) < _TRACE_CAP:
                    rb.append(rec)

    def cache_hit(self, purpose: str) -> None:
        with self._lock:
            self._cache_hits[purpose] = self._cache_hits.get(purpose, 0) + 1

    # -- read -----------------------------------------------------------
    def for_trace(self, trace_id: str) -> List[dict]:
        with self._lock:
            return [r.as_dict() for r in self._by_trace.get(trace_id, [])]

    def for_request(self, request_id: str) -> List[CallRecord]:
        with self._lock:
            return list(self._by_request.get(request_id, []))

    def trace_summary(self, trace_id: str) -> dict:
        """Per-purpose roll-up for one request: what each kind of call cost."""
        with self._lock:
            records = list(self._by_trace.get(trace_id, []))
        return summarize(records)

    def snapshot(self) -> dict:
        with self._lock:
            records = list(self._ring)
            hits = dict(self._cache_hits)
        out = summarize(records)
        out["cache_hits"] = hits
        out["since"] = self._started
        return out

    def reset(self) -> None:  # tests
        with self._lock:
            self._ring.clear()
            self._by_trace.clear()
            self._trace_order.clear()
            self._by_request.clear()
            self._request_order.clear()
            self._cache_hits.clear()


def summarize(records: List[CallRecord]) -> dict:
    by: Dict[str, List[CallRecord]] = {}
    for r in records:
        by.setdefault(r.purpose, []).append(r)
    purposes = {}
    for name, rs in sorted(by.items()):
        tps = [r.tokens_per_second for r in rs if r.tokens_per_second]
        ttft = [r.ttft_ms for r in rs if r.ttft_ms is not None]
        purposes[name] = {
            "calls": len(rs),
            "errors": sum(1 for r in rs if r.status != "ok"),
            "hit_token_cap": sum(1 for r in rs if r.hit_cap),
            "outcomes": {o: sum(1 for r in rs if r.outcome == o) for o in sorted({r.outcome for r in rs})},
            "overrun_ms_max": round(max((r.overrun_ms for r in rs), default=0.0), 1),
            "closed_on_deadline": sum(1 for r in rs if r.connection_closed_on_deadline),
            "retries": sum(max(0, r.attempts - 1) for r in rs),
            "prompt_tokens": sum(r.prompt_tokens for r in rs),
            "completion_tokens": sum(r.completion_tokens for r in rs),
            "queue_ms": round(sum(r.queue_ms for r in rs), 1),
            "provider_ms": round(sum(r.provider_ms for r in rs), 1),
            "total_ms_p50": _pct([r.total_ms for r in rs], 0.5),
            "total_ms_p95": _pct([r.total_ms for r in rs], 0.95),
            "ttft_ms_p50": _pct(ttft, 0.5),
            "tokens_per_second_p50": _pct(tps, 0.5),
        }
    return {
        "calls": len(records),
        "prompt_tokens": sum(r.prompt_tokens for r in records),
        "completion_tokens": sum(r.completion_tokens for r in records),
        "queue_ms": round(sum(r.queue_ms for r in records), 1),
        "provider_ms": round(sum(r.provider_ms for r in records), 1),
        "purposes": purposes,
    }


_LEDGER = LLMLedger()


def get_ledger() -> LLMLedger:
    return _LEDGER
