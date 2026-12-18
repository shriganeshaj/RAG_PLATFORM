"""
Reranking: a relevance re-scoring pass applied to retrieved candidates.

Retrieval optimizes for recall (cast a wide net); reranking optimizes for
precision (put the truly relevant chunks on top). Because the platform has no
local cross-encoder, the default implementation is LLM-based (reuses the Gemma
endpoint via chat_completion) using listwise scoring — one call scores all
candidates. The `Reranker` Protocol keeps this swappable: a cross-encoder or a
hosted BGE-reranker only needs to implement `rerank()`.

Robustness: reranking must never break the pipeline. Any scoring failure
(network error, malformed JSON, wrong score count) falls back to the original
retrieval order.
"""
from __future__ import annotations

import contextvars
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core import cache_service as cs
from app.core.llm_governor import (
    CancelToken,
    LLMAdmissionError,
    deadline_expired,
    deadline_scope,
    is_timeout_exception,
    remaining_seconds,
)
from app.core.logger import get_logger
from app.core.llm_ledger import request_scope, submit_in_context
from app.core.prompts import RERANK_SYSTEM_PROMPT, RERANK_TEMPLATE
from app.core.token_budget import TokenBudget, split_by_tokens
from app.core.tokens import count_tokens
from app.models.schemas import RetrievedChunk
from app.services.retrieval.retrieval_cache import (
    collection_tag, document_tag, get_caches, normalize_query, rerank_cache_key,
)

logger = get_logger(__name__)

#: Changes whenever the reranker's prompt text does, so a prompt edit orphans every cached ranking.
_RERANK_PROMPT_VERSION = cs.stable_hash("rerank-prompt", RERANK_SYSTEM_PROMPT, RERANK_TEMPLATE, length=16)

ScoreFn = Callable[[str, list[RetrievedChunk]], list[float]]

#: The stats object of the rerank call running in this context, so the scorer can report how many
#: model calls it made even when the call is abandoned at its deadline and never returns.
_current_stats: contextvars.ContextVar = contextvars.ContextVar("rerank_stats", default=None)

#: Long-lived pool for the timed rerank call. Same reasoning as the retrieval
#: pool: a per-call `with ThreadPoolExecutor(...)` would block on shutdown
#: waiting for the very call the timeout exists to abandon.
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="rerank")

#: Pool for the batches of ONE rerank call. Separate from `_POOL` on purpose: the rerank call
#: itself runs on `_POOL` and waits for its batches, so sharing a pool could deadlock with every
#: worker waiting on work queued behind it.
_BATCH_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="rerank-batch")

#: Reply budget for one scoring call: a JSON list of one short number per passage.
_SCORE_MAX_OUTPUT = 400
#: Most passages scored in one call; keeps "one score per passage, in order" reliable for a
#: small model and the reply far under `_SCORE_MAX_OUTPUT`.
_MAX_PASSAGES_PER_CALL = 24
#: Largest prompt (input tokens, after the calibration below) planned for one scoring call.
_MAX_CALL_TOKENS = 6000
#: Served-tokenizer / counted-tokens ratio, rounded up with headroom.
_TOKEN_UNDERCOUNT = 1.2


@dataclass
class RerankStats:
    """What the rerank pass cost and did. Reranking is the single most
    expensive optional stage on this pipeline (one listwise LLM call, measured
    at ~7s for 20 candidates against the deployed endpoint), so it has to be
    independently measurable rather than folded into a total."""

    candidates_in: int = 0
    scored: int = 0
    final_count: int = 0
    latency_ms: float = 0.0
    cache_hit: bool = False
    filtered_below_min_score: int = 0
    fallbacks: list[str] = field(default_factory=list)
    # Scoring calls the candidates were packed into (1 = a single listwise call).
    batches: int = 0
    # Which scorer ran ("llm" | "cross_encoder" | "onnx") and the deadline it ran under.
    backend: str = "llm"
    deadline_ms: float = 0.0
    # --- lifecycle (see CallRecord in app/core/llm_ledger.py; filled from the ledger at the end) -----
    request_id: str = ""
    model_calls: int = 0
    queue_wait_ms: float = 0.0          # longest wait for a slot among this pass's calls (critical path)
    provider_ms: float = 0.0            # longest time inside the provider among them
    cancel_attempted: bool = False      # the deadline passed / the token was set while work was running
    connection_closed_on_deadline: bool = False   # the client closed the socket (observable here)
    abandoned: bool = False             # the caller returned while a worker was still running
    # Where a cached ranking came from: hit (Redis) | peer (another worker computed it) | collapsed (a concurrent
    # identical request in this process) | "" (not cached). model_calls stays the calls THIS pass really made.
    cache_source: str = ""

    #: fallback code -> (outcome, error category). The first fallback recorded decides.
    _OUTCOMES = {
        "rerank_timeout": ("timed_out", "timeout"), "rerank_deadline": ("timed_out", "timeout"),
        "rerank_cancelled": ("cancelled", "cancelled"),
        "rerank_queue_full": ("skipped_overloaded", "overloaded"),
        "rerank_breaker_open": ("skipped_overloaded", "breaker_open"),
        "rerank_error": ("provider_error", "provider_error"),
        "score_count_mismatch": ("provider_error", "score_mismatch"),
    }

    @property
    def outcome(self) -> str:
        """completed | timed_out | cancelled | skipped_overloaded | provider_error | skipped.
        Anything but `completed` means the order the caller got is the RETRIEVAL order (`fallback_used`)."""
        if self.fallbacks:
            return self._OUTCOMES.get(self.fallbacks[0], ("provider_error", "provider_error"))[0]
        if self.cache_hit or self.scored > 0:
            return "completed"
        return "skipped"

    @property
    def fallback_used(self) -> bool:
        return bool(self.fallbacks)

    @property
    def error_category(self) -> str:
        if not self.fallbacks:
            return ""
        return self._OUTCOMES.get(self.fallbacks[0], ("", "provider_error"))[1]

    @property
    def status(self) -> str:
        """"ok" only when the candidates were really re-scored. "degraded" means the order the caller
        got is the RETRIEVAL order (timeout, error, wrong score count, overloaded, breaker open): nothing
        was reranked and nothing may report that it was. "cached" is a replay of a previous real ranking.
        "skipped" = nothing to rank."""
        if self.fallbacks:
            return "degraded"
        if self.cache_hit:
            return "cached"
        return "ok" if self.scored > 0 else "skipped"

    @property
    def reranked(self) -> bool:
        return self.status in ("ok", "cached")

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "outcome": self.outcome,
            "fallback_used": self.fallback_used,
            "error_category": self.error_category,
            "request_id": self.request_id,
            "model_calls": self.model_calls,
            "queue_wait_ms": round(self.queue_wait_ms, 1),
            "provider_ms": round(self.provider_ms, 1),
            "cancel_attempted": self.cancel_attempted,
            "connection_closed_on_deadline": self.connection_closed_on_deadline,
            "abandoned": self.abandoned,
            "reranked": self.reranked,
            "backend": self.backend,
            "deadline_ms": round(self.deadline_ms, 1),
            "candidates_in": self.candidates_in,
            "scored": self.scored,
            "final_count": self.final_count,
            "latency_ms": round(self.latency_ms, 2),
            "cache_hit": self.cache_hit,
            "cache_source": self.cache_source,
            "filtered_below_min_score": self.filtered_below_min_score,
            "fallbacks": list(self.fallbacks),
            "batches": self.batches,
        }


#: retrieved_via values meaning "attached context, not a ranked hit". Kept in
#: step with app.services.retrieval.diversity.ATTACHED_VIA — both stages must
#: agree on what is and is not a scoreable candidate.
_ATTACHED_VIA = ("graph", "entity", "neighbor")


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _describe_candidate(chunk: RetrievedChunk) -> str:
    """Present a candidate to the ranker with its modality and caption.

    Without this a table arrives as a wall of pipes and a figure as a paragraph
    of prose that reads like ordinary body text — and the ranker, unable to
    tell what it is looking at, systematically underrates both. Naming the
    modality is what lets it judge "this table has the column the question
    asks about" on its merits.
    """
    label = chunk.node_type.value.upper()
    header = f"({label}"
    if chunk.caption:
        header += f" — {chunk.caption}"
    if chunk.section_path:
        header += f" | section: {chunk.section_path}"
    header += ")"
    return f"{header}\n{chunk.text}"


class Reranker(Protocol):
    def rerank(
        self, query: str, chunks: list[RetrievedChunk], top_k: Optional[int] = None
    ) -> list[RetrievedChunk]: ...


class LLMReranker:
    """Listwise LLM reranker. `score_fn` is injectable for testing."""

    def __init__(self, score_fn: Optional[ScoreFn] = None, settings=None):
        self._score_fn = score_fn or self._llm_scores
        self.settings = settings or get_settings()
        self._tls = threading.local()
        self.backend = "llm"
        # Populated by every rerank() call, so the caller can put real numbers
        # on the span without the reranker having to know about tracing.
        self._stats_tls = threading.local()
        self._last_stats_any = RerankStats()

    @property
    def last_stats(self) -> RerankStats:
        """Stats of the most recent rerank() ON THIS THREAD. The reranker is a process-wide singleton,
        so a plain attribute was overwritten by whichever concurrent request finished last -- and a
        request could then report another request's `rerank_ok` / fallbacks. Callers read it straight
        after rerank() in the same step, which is the same thread."""
        return getattr(self._stats_tls, "value", None) or self._last_stats_any

    @last_stats.setter
    def last_stats(self, value: RerankStats) -> None:
        self._stats_tls.value = value
        self._last_stats_any = value

    def rerank(
        self, query: str, chunks: list[RetrievedChunk], top_k: Optional[int] = None
    ) -> list[RetrievedChunk]:
        import uuid

        stats = RerankStats(candidates_in=len(chunks), backend=self.backend, request_id=uuid.uuid4().hex[:12])
        self.last_stats = stats
        if not chunks:
            return []

        started = time.perf_counter()
        try:
            return self._rerank(query, chunks, top_k, stats)
        finally:
            stats.latency_ms = (time.perf_counter() - started) * 1000.0
            self._fold_ledger(stats)

    @staticmethod
    def _fold_ledger(stats: RerankStats) -> None:
        """Read this pass's own model calls back from the ledger (they share `stats.request_id`) so the
        span reports queue wait, provider time and how each call ended without a second bookkeeping path."""
        try:
            from app.core.llm_ledger import get_ledger

            records = get_ledger().for_request(stats.request_id)
            if not records:
                return
            stats.model_calls = len(records)
            stats.queue_wait_ms = max(r.queue_ms for r in records)
            stats.provider_ms = max(r.provider_ms for r in records)
            stats.connection_closed_on_deadline = any(r.connection_closed_on_deadline for r in records)
            stats.cancel_attempted = stats.cancel_attempted or any(
                r.outcome in ("timed_out", "cancelled") for r in records
            )
        except Exception:  # noqa: BLE001 - reporting never fails a rerank
            logger.debug("rerank ledger fold-in failed", exc_info=True)

    def _rerank(
        self, query: str, chunks: list[RetrievedChunk], top_k: Optional[int],
        stats: RerankStats,
    ) -> list[RetrievedChunk]:
        # Nodes pulled in by relationship expansion are held out of ranking
        # entirely. Their value is contextual, not standalone: a caption reading
        # "Figure 4: Throughput by region" scores near zero against most
        # queries and would be dropped by the min_score filter — discarding
        # exactly the context that made retrieving the figure worthwhile. They
        # are already capped by GRAPH_EXPANSION_MAX_NODES, so re-appending them
        # is bounded.
        attached = [c for c in chunks if c.retrieved_via in _ATTACHED_VIA]
        candidates = [c for c in chunks if c.retrieved_via not in _ATTACHED_VIA]
        if not candidates:
            return chunks

        # Candidate reduction: the listwise call's cost is bound to how many
        # candidates go into the one prompt, so this is the knob that actually
        # moves rerank latency. Anything beyond the budget keeps its retrieval
        # rank and is appended after the reranked head rather than discarded —
        # trimming the pool must not lose recall the retriever already earned.
        budget = self._candidate_budget()
        overflow: list[RetrievedChunk] = []
        if budget and len(candidates) > budget:
            overflow = candidates[budget:]
            candidates = candidates[:budget]
            logger.debug(
                "Rerank scoring the top %d of %d candidates (rerank_top_k).",
                budget, budget + len(overflow),
            )
        stats.scored = len(candidates)

        if cs.configured() and getattr(self.settings, "cache_enabled", False):
            # Redis tier. While Redis is configured the process-local rerank cache is off (see the retrieval service for
            # why); a request that cannot use the tier just scores.
            filtered = self._rerank_via_redis(query, candidates, top_k, stats)
        else:
            cached = self._cached_order(query, candidates, top_k)
            if cached is not None:
                stats.cache_hit = True
                return self._combine(cached, attached, top_k, overflow)
            filtered = self._score_and_filter(query, candidates, stats)
            if filtered is not None:
                self._cache_order(query, candidates, top_k, filtered)
        if filtered is None:                  # scoring unavailable or unusable: keep the retrieval order
            return self._combine(candidates, attached, top_k, overflow)
        return self._combine(filtered, attached, top_k, overflow)

    def _score_and_filter(
        self, query: str, candidates: list[RetrievedChunk], stats: RerankStats,
    ) -> Optional[list[RetrievedChunk]]:
        """Score the candidates and return the ranked, min-score-filtered list -- or None to mean "keep the retrieval
        order" (the scorer timed out, failed, or returned the wrong number of scores; `stats.fallbacks` says which)."""
        scores = self._score_with_timeout(query, candidates, stats)
        if scores is None:
            return None

        if not isinstance(scores, list) or len(scores) != len(candidates):
            logger.warning(
                "Reranker returned %s scores for %d chunks; keeping original order.",
                len(scores) if isinstance(scores, list) else type(scores).__name__,
                len(candidates),
            )
            stats.fallbacks.append("score_count_mismatch")
            return None

        for chunk, score in zip(candidates, scores):
            chunk.score = _clamp01(float(score))
            chunk.relevance = chunk.score
        # Stable sort preserves original retrieval order among score ties.
        reranked = sorted(candidates, key=lambda c: c.score, reverse=True)

        # Drop candidates the reranker judged clearly irrelevant instead of
        # padding the context out to top_k with noise. Always keep at least
        # the single best-scoring chunk, so a pessimistic/miscalibrated
        # rerank pass can never zero out the context entirely.
        min_score = getattr(self.settings, "rerank_min_score", 0.0)
        filtered = [c for c in reranked if c.score >= min_score] or reranked[:1]
        stats.filtered_below_min_score = len(reranked) - len(filtered)
        if stats.filtered_below_min_score:
            logger.info(
                "Rerank filtered %d/%d candidates below min_score=%.2f.",
                stats.filtered_below_min_score, len(reranked), min_score,
            )

        logger.info(
            "Reranked %d candidates (top score %.3f).",
            len(reranked), reranked[0].score if reranked else 0.0,
        )
        return filtered

    # -- Redis tier ----------------------------------------------------------

    def _redis_key(self, query: str, candidates: list[RetrievedChunk], top_k: Optional[int]) -> Optional[str]:
        """Content-addressed: the key covers what the scorer actually SEES -- each candidate's id AND its rendered text
        (`_describe_candidate`: modality, caption, section, body) in presentation order -- plus the reranker's own
        version, prompt and settings. A re-ingested chunk that keeps its id but changes its text therefore changes the
        key, so this entry needs no invalidation and cannot outlive the content it ranked."""
        version = getattr(self.settings, "reranker_version", None)
        if not version:
            return None
        fingerprint = cs.stable_hash(*(f"{c.chunk_id}\x1e{cs.stable_hash(_describe_candidate(c))}" for c in candidates))
        return cs.get_cache().make_key(
            cs.RERANK, "rerank", version, _RERANK_PROMPT_VERSION, getattr(self.settings, "rerank_backend", "llm"),
            normalize_query(query), top_k or "-", self._candidate_budget(),
            getattr(self.settings, "rerank_min_score", 0.0), getattr(self.settings, "llm_context_tokens", ""),
            ",".join(sorted({c.collection_id for c in candidates})),
            # Who the candidates were authorized for (stamped by retrieval); "-" for a caller that did not come
            # through retrieval. Two scopes never share an entry even if their candidate texts happen to coincide.
            ",".join(sorted({c.cache_scope or "-" for c in candidates})), fingerprint,
        )

    def _rerank_via_redis(
        self, query: str, candidates: list[RetrievedChunk], top_k: Optional[int], stats: RerankStats,
    ) -> Optional[list[RetrievedChunk]]:
        key = self._redis_key(query, candidates, top_k)
        if key is None or not cs.category_enabled(cs.RERANK):
            return self._score_and_filter(query, candidates, stats)

        def decode(data, _meta):
            """Replay a stored ranking onto THIS request's own chunk objects, only if it matches them exactly."""
            by_id = {c.chunk_id: c for c in candidates}
            if not isinstance(data, list) or not data:
                return None
            picked = []
            for item in data:
                try:
                    chunk, score = by_id.get(item[0]), float(item[1])
                except (IndexError, TypeError, ValueError):
                    return None
                if chunk is None or not 0.0 <= score <= 1.0:
                    return None
                picked.append((chunk, score))
            for chunk, score in picked:
                chunk.score = score
                chunk.relevance = score
            return [chunk for chunk, _ in picked]

        ranked, source = cs.get_cache().get_or_compute(
            cs.RERANK, key,
            lambda: self._score_and_filter(query, candidates, stats),
            encode=lambda filtered: ([[c.chunk_id, c.score] for c in filtered], {}),
            decode=decode,
            # Only a ranking the scorer really produced: a fallback (None) and any recorded fallback are never stored.
            cacheable=lambda filtered: filtered is not None and not stats.fallbacks,
            calls=lambda _filtered: int(stats.batches or 0),
            ledger_purpose="rerank",
        )
        if source in ("hit", "peer", "collapsed"):
            stats.cache_hit = True
            stats.cache_source = source
            stats.scored = len(candidates)
        return ranked

    # -- Budget, timeout, cache --------------------------------------------

    def _candidate_budget(self) -> int:
        value = getattr(self.settings, "resolved_rerank_top_k", None)
        if not value:
            value = getattr(self.settings, "rerank_input_k", 0)
        return max(0, int(value or 0))

    def _timeout_ms(self) -> float:
        """The deadline for one rerank call: tight for a local scorer, generous for a remote LLM."""
        if getattr(self.settings, "rerank_backend", "llm") in ("cross_encoder", "onnx"):
            local = getattr(self.settings, "rerank_local_timeout_ms", 0) or 0
            if local > 0:
                return float(local)
        return float(getattr(self.settings, "rerank_timeout_ms", 0) or 0)

    def _score_with_timeout(
        self, query: str, candidates: list[RetrievedChunk], stats: RerankStats,
    ) -> Optional[list[float]]:
        """Score under a REAL deadline, returning None to mean "keep the retrieval order".

        A reranker that hangs must not hold a request open indefinitely -- and must not keep running
        after the request has moved on. The old version only stopped WAITING (`future.result(timeout)`):
        the worker threads went on holding their HTTP requests open until the 120 s read timeout, then
        re-sent them (`_with_retry`, plus the halves retry), so one slow rerank became several inference
        requests that kept consuming a shared endpoint.

        Now the deadline is bound to the worker's context: every model call under it has its queue wait,
        its retries and its HTTP read timeout clipped to what is left, and `token.cancel()` stops anything
        still queued. When the deadline passes the sockets close, which is how the serving engine learns
        to abort the request. Losing the rerank costs precision; losing the request costs the answer.
        """
        milliseconds = self._timeout_ms()
        stats.deadline_ms = milliseconds
        timeout = (milliseconds / 1000.0) if milliseconds > 0 else None
        token = CancelToken()

        def run() -> tuple[list[float], int]:
            _current_stats.set(stats)
            with request_scope(stats.request_id), deadline_scope(timeout, token):
                scores = self._score_fn(query, candidates)
            return scores, int(getattr(self._tls, "batches", 0) or 0)

        future = submit_in_context(_POOL, run)
        try:
            # A small grace over the deadline lets the worker raise its own deadline error (which names
            # the cause) instead of racing it.
            scores, batches = future.result(timeout=None if timeout is None else timeout + 0.5)
            stats.batches = batches or stats.batches
            return scores
        except FutureTimeout:
            token.cancel()
            stats.cancel_attempted = True
            if not future.cancel() and not future.done():
                # The worker is still running although the caller is leaving. Count it: with the deadline
                # bound to the HTTP timeout it should end within moments, and `abandoned_active` returning
                # to 0 is the evidence. If it never does, this gauge is how the leak is seen.
                from app.core.llm_governor import get_governor

                stats.abandoned = True
                governor = get_governor()
                governor.abandoned_start()
                future.add_done_callback(lambda _f: governor.abandoned_end())
            stats.fallbacks.append("rerank_timeout")
            logger.warning(
                "Reranker exceeded %.1fs; cancelled, keeping retrieval order for this request.", timeout
            )
        except LLMAdmissionError as exc:
            token.cancel()
            stats.cancel_attempted = exc.reason in ("deadline", "cancelled")
            stats.fallbacks.append(f"rerank_{exc.reason}")
            logger.warning("Rerank not run (%s); keeping retrieval order for this request.", exc)
        except Exception as exc:
            token.cancel()
            deadline_hit = _looks_like_timeout(exc)
            stats.fallbacks.append("rerank_timeout" if deadline_hit else "rerank_error")
            if deadline_hit:
                logger.warning("Reranker hit its %.1fs deadline; keeping retrieval order.", timeout or 0.0)
            else:
                logger.exception("Reranker scoring failed; keeping original order.")
        return None

    def _cache_key(
        self, query: str, candidates: list[RetrievedChunk], top_k: Optional[int],
    ) -> Optional[str]:
        if not getattr(self.settings, "cache_enabled", False):
            return None
        version = getattr(self.settings, "reranker_version", None)
        if not version:
            return None
        return rerank_cache_key(
            query=query, candidate_ids=[c.chunk_id for c in candidates],
            version=version, top_k=top_k,
            scope=[c.collection_id for c in candidates],
        )

    def _cached_order(
        self, query: str, candidates: list[RetrievedChunk], top_k: Optional[int],
    ) -> Optional[list[RetrievedChunk]]:
        """Reuse a previous ranking of this exact candidate list.

        Only the ORDER and the scores are cached, keyed by chunk id — never the
        chunk objects, which downstream stages mutate. The order is replayed
        onto the caller's own live objects.
        """
        key = self._cache_key(query, candidates, top_k)
        if not key:
            return None
        entry = get_caches().rerank.get(key)
        if not entry:
            return None
        by_id = {c.chunk_id: c for c in candidates}
        ordered: list[RetrievedChunk] = []
        for chunk_id, score in entry:
            chunk = by_id.get(chunk_id)
            if chunk is None:
                # The candidate set no longer matches what was cached; the key
                # should have prevented this, so treat it as a miss rather than
                # returning a partial ranking.
                return None
            chunk.score = score
            chunk.relevance = score
            ordered.append(chunk)
        logger.debug("Rerank cache hit (%d candidates).", len(ordered))
        return ordered

    def _cache_order(
        self, query: str, candidates: list[RetrievedChunk], top_k: Optional[int],
        ranked: list[RetrievedChunk],
    ) -> None:
        key = self._cache_key(query, candidates, top_k)
        if key:
            tags = {collection_tag(c.collection_id) for c in candidates} | {
                document_tag(c.document_id) for c in candidates
            }
            get_caches().rerank.put(key, [(c.chunk_id, c.score) for c in ranked], tags=tags)

    def _combine(
        self, ranked: list[RetrievedChunk], attached: list[RetrievedChunk],
        top_k: Optional[int], overflow: Optional[list[RetrievedChunk]] = None,
    ) -> list[RetrievedChunk]:
        """Trim ranked hits to top_k, then re-attach expanded context.

        Only context whose parent survived the trim is kept — a caption for a
        figure that got cut is noise.

        `overflow` holds candidates that were never scored because they fell
        outside the rerank budget. They keep their retrieval rank and are only
        reached when the scored head cannot fill top_k, so trimming the rerank
        pool for latency never costs recall.
        """
        head = ranked if top_k is None else ranked[:top_k]
        if overflow and top_k is not None and len(head) < top_k:
            head = head + overflow[: top_k - len(head)]
        kept = head
        self.last_stats.final_count = len(kept)
        if not attached:
            return kept
        surviving_ids = {c.chunk_id for c in kept}
        still_relevant = [
            c for c in attached
            if not c.graph_parent_id or c.graph_parent_id in surviving_ids
        ]
        if len(still_relevant) < len(attached):
            logger.debug(
                "Dropped %d attached node(s) whose parent did not survive reranking.",
                len(attached) - len(still_relevant),
            )
        combined = kept + still_relevant
        self.last_stats.final_count = len(combined)
        return combined

    # -- Listwise LLM scoring, packed to the model window --------------------

    def _plan_batches(
        self, query: str, chunks: list[RetrievedChunk],
    ) -> tuple[list[list[int]], dict[int, str]]:
        """Pack candidates (in retrieval order) into the fewest calls that fit the window.

        One prompt carrying every candidate used to overflow the window with full-size
        chunks, so the endpoint answered HTTP 400 and the whole rerank fell back to
        retrieval order. Each call is sized from the platform's TokenBudget (window - system
        - template - reply - margin). No candidate is dropped: one that alone exceeds a
        whole call is truncated to fit, everything else goes in whole.
        """
        budget = TokenBudget.from_settings(self.settings)
        room = budget.input_budget(
            RERANK_SYSTEM_PROMPT, _SCORE_MAX_OUTPUT,
            RERANK_TEMPLATE.format(query=query, numbered_blocks=""),
        )
        # Never plan a call larger than _MAX_CALL_TOKENS even when the window would allow it:
        # prompt processing time grows with prompt size, and the batches run concurrently, so
        # several mid-size calls finish sooner than one that fills the window.
        room = max(min(room, _MAX_CALL_TOKENS), 256)

        def cost_of(text: str) -> int:
            # The counter under-reads the served tokenizer by ~10% on table/figure-heavy text
            # (measured: counted 14,590 vs >=15,985 actual), so costs are inflated to match.
            return int(count_tokens(text) * _TOKEN_UNDERCOUNT) + 8     # + "[n] " and separator

        texts: dict[int, str] = {}
        costs: dict[int, int] = {}
        for i, chunk in enumerate(chunks):
            text = _describe_candidate(chunk)
            cost = cost_of(text)
            if cost > room:
                text = split_by_tokens(text, max(64, int(room / _TOKEN_UNDERCOUNT) - 16), 0)[0]
                cost = cost_of(text)
            texts[i], costs[i] = text, cost
        batches: list[list[int]] = []
        current: list[int] = []
        used = 0
        for i in range(len(chunks)):
            if current and (used + costs[i] > room or len(current) >= _MAX_PASSAGES_PER_CALL):
                batches.append(current)
                current, used = [], 0
            current.append(i)
            used += costs[i]
        if current:
            batches.append(current)
        return batches, texts

    def _llm_scores(self, query: str, chunks: list[RetrievedChunk]) -> list[float]:
        batches, texts = self._plan_batches(query, chunks)
        self._tls.batches = len(batches)
        live = _current_stats.get()
        if live is not None:
            live.batches = len(batches)
        if len(batches) == 1:
            return self._score_batch_retrying(query, [texts[i] for i in batches[0]])
        # Batches are independent, so they run concurrently: wall time is the slowest batch,
        # not the sum. A failed batch is retried once before the whole rerank is abandoned,
        # because a half-scored list cannot be ordered.
        futures = [
            (idx, submit_in_context(_BATCH_POOL, self._score_batch_retrying, query, [texts[i] for i in idx]))
            for idx in batches
        ]
        scores = [0.0] * len(chunks)
        try:
            for idx, future in futures:
                for i, value in zip(idx, future.result()):
                    scores[i] = value
        except BaseException:
            for _, future in futures:
                future.cancel()               # batches still queued never start
            raise
        return scores

    def _score_batch_retrying(self, query: str, passages: list[str]) -> list[float]:
        try:
            return self._score_batch(query, passages)
        except LLMAdmissionError:
            raise                              # nothing was sent; a retry cannot succeed
        except Exception:  # noqa: BLE001 - one retry, then the caller's fallback decides
            if deadline_expired() or _too_little_time_left():
                raise                          # the caller has already given up: do not send more work
            if len(passages) < 2:
                logger.warning("Rerank call for a single passage failed; retrying once.", exc_info=True)
                return self._score_batch(query, passages, strict=True)
            # A rejected prompt (HTTP 400 over the window) fails identically if repeated, and an
            # unusable reply tends to repeat on the same input, so the retry halves the batch and
            # restates the format; a transient error just reruns as two smaller calls.
            logger.warning("Rerank batch of %d failed; retrying as two halves.", len(passages), exc_info=True)
            mid = len(passages) // 2
            return (
                self._score_batch(query, passages[:mid], strict=True)
                + self._score_batch(query, passages[mid:], strict=True)
            )

    def _score_batch(self, query: str, passages: list[str], strict: bool = False) -> list[float]:
        n = len(passages)
        numbered = "\n\n".join(f"[{i + 1}] {text}" for i, text in enumerate(passages))
        prompt = RERANK_TEMPLATE.format(query=query, numbered_blocks=numbered)
        prompt += f"\n\nThere are exactly {n} passages: return exactly {n} scores."
        if strict:
            prompt += ' Reply with ONLY this JSON and nothing else: {"scores": [0.0, 0.5, ...]}'
        raw = chat_completion(
            messages=[
                {"role": "system", "content": RERANK_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=_SCORE_MAX_OUTPUT,
        )
        return _parse_scores(raw, n)


def _looks_like_timeout(exc: BaseException) -> bool:
    """A deadline/timeout, however it surfaced (our own admission error, httpx, builtin)."""
    return is_timeout_exception(exc) or deadline_expired()


def _too_little_time_left(minimum: float = 1.0) -> bool:
    """A retry needs time to run; with under `minimum` s left it can only add load."""
    left = remaining_seconds()
    return left is not None and left < minimum


def _parse_scores(raw: str, n: int) -> list[float]:
    """Exactly `n` scores from the reranker's reply, or ValueError.

    Accepts `{"scores": [...]}`, the same list under another key, a numbered object
    (`{"1": 0.9, "2": 0.1}`) and a reply cut off by the token cap that already carried `n` scores.
    A reply with FEWER than `n` scores is a failure, not padded with 0.0: a passage the model did
    not score is unknown, and 0.0 would read as "irrelevant" and get it filtered out.
    """
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    data = None
    if match:
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            data = None
    scores = None
    if isinstance(data, dict):
        if isinstance(data.get("scores"), list):
            scores = data["scores"]
        else:
            numbered = {str(k).strip(): v for k, v in data.items() if str(k).strip().isdigit()}
            if all(str(i) in numbered for i in range(1, n + 1)):
                scores = [numbered[str(i)] for i in range(1, n + 1)]
            else:
                lists = [v for v in data.values() if isinstance(v, list) and len(v) == n]
                if len(lists) == 1:
                    scores = lists[0]
    if scores is None:
        cut = re.search(r'"scores"\s*:\s*\[([^\]]*)', raw)
        if cut:
            scores = re.findall(r"-?\d+(?:\.\d+)?", cut.group(1))
    if scores is None:
        raise ValueError("Reranker response had no usable scores.")
    try:
        values = [float(x) for x in scores]
    except (TypeError, ValueError) as exc:
        raise ValueError("Reranker scores were not numbers.") from exc
    if len(values) < n:
        raise ValueError(f"Reranker returned {len(values)} scores for {n} passages.")
    return values[:n]


_reranker: Optional[LLMReranker] = None


def build_reranker(settings=None) -> LLMReranker:
    """The configured reranker: listwise LLM scoring by default, or a local cross-encoder
    (RERANK_BACKEND=cross_encoder) / its ONNX Runtime build (RERANK_BACKEND=onnx) as the score function.
    The local scorers are process-wide singletons: the model is never loaded per request."""
    settings = settings or get_settings()
    backend = getattr(settings, "rerank_backend", "llm")
    if backend in ("cross_encoder", "onnx"):
        from app.services.reranking.cross_encoder import get_cross_encoder

        reranker = LLMReranker(score_fn=get_cross_encoder(settings), settings=settings)
        reranker.backend = backend
        return reranker
    return LLMReranker(settings=settings)


def get_reranker() -> LLMReranker:
    global _reranker
    if _reranker is None:
        _reranker = build_reranker()
    return _reranker
