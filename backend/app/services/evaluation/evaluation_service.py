"""
Evaluation engine. Computes the four core Ragas-style metrics plus optional
answer_correctness when ground truth is supplied.

This skeleton implements lightweight LLM-judged versions of each metric
rather than depending on the full `ragas` library (which expects a HF
`datasets.Dataset` and pulls in a heavier dependency tree). The interface
and metric definitions match Ragas exactly, so swapping in real `ragas`
later — see docs/ARCHITECTURE.md §8 — only touches this one file:

    from ragas import evaluate
    from ragas.metrics import context_precision, context_recall, faithfulness, answer_relevancy

Metric definitions (consistent with Ragas):
- context_precision: of the retrieved chunks, what fraction are actually
  relevant to answering the query?
- context_recall: does the retrieved context contain all the information
  needed to answer the query?
- faithfulness: is the generated answer fully supported by the retrieved
  context (no hallucinated claims)?
- answer_relevance: does the answer actually address the query asked?
- answer_correctness (optional): how well does the answer match supplied
  ground truth?
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Union

from app.core.llm_client import chat_completion, current_chat_model
from app.core.llm_governor import deadline_scope
from app.core.prompts import (
    EVALUATION_SYSTEM_PROMPT,
    EVALUATION_CONTEXT_PRECISION_TEMPLATE,
    EVALUATION_CONTEXT_RECALL_TEMPLATE,
    EVALUATION_FAITHFULNESS_TEMPLATE,
    EVALUATION_ANSWER_RELEVANCE_TEMPLATE,
    EVALUATION_ANSWER_CORRECTNESS_TEMPLATE,
)
from app.core.logger import get_logger
from app.core.llm_ledger import submit_in_context
from app.models.schemas import EvaluationMetrics, EvidenceItem, RetrievedChunk

logger = get_logger(__name__)

# Either shape is accepted at the evaluation boundary — see _judge_text()
# below, the ONE place that decides which text represents a context item.
ContextItem = Union[RetrievedChunk, EvidenceItem]


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


class _JudgeCache:
    """Reuse of a judge's result when -- and only when -- everything that determines it is identical.

    The key is a hash of the judge's name, its prompt template, the judge model, the evaluation backend
    and the EXACT inputs it was given (query / evidence text / answer). A different answer, a different
    chunk, an edited prompt or a switched model is a different key, so a hit is by construction the
    result a fresh call would have been asked for. Only SUCCESSFUL verdicts are stored: a failure, a
    timeout or an unparseable reply is never replayed as if it were a judgement.
    """

    def __init__(self, max_entries: int = 1024, ttl_seconds: float = 3600.0):
        self._max, self._ttl = max_entries, ttl_seconds
        self._data: "OrderedDict[str, tuple[float, object]]" = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str):
        with self._lock:
            entry = self._data.get(key)
            if entry is None or time.time() - entry[0] > self._ttl:
                self._data.pop(key, None)
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return entry[1]

    def put(self, key: str, value) -> None:
        with self._lock:
            self._data[key] = (time.time(), value)
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = self.misses = 0


_JUDGE_CACHE = _JudgeCache()


def get_judge_cache() -> _JudgeCache:
    return _JUDGE_CACHE


def _judge_key(name: str, template: str, model: str, *inputs: str) -> str:
    h = hashlib.sha256()
    for part in (name, hashlib.sha256(template.encode("utf-8")).hexdigest(), model, *inputs):
        h.update(str(part).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


def reusable_faithfulness(grounding) -> Optional[float]:
    """The faithfulness figure claim verification ALREADY computed for this answer, or None.

    The faithfulness judge asks "what fraction of the answer's claims does the context support?". The claim
    pipeline answers the same question claim by claim, against cited evidence ids, and stricter -- so
    running the judge as well is paying twice for one number. Reused only when that pipeline really ran
    on this answer: it must have extracted at least one claim and produced a support rate. A grounding
    that failed, abstained, or has no claims falls through to the judge (never "assumed faithful").
    """
    if grounding is None:
        return None
    count = getattr(grounding, "claim_count", 0) or 0
    rate = getattr(grounding, "claim_support_rate", None)
    if count <= 0 or rate is None or getattr(grounding, "failure_reason", None) == "claim_verification_failed":
        return None
    return _clamp01(float(rate))


def _judge_text(item: ContextItem) -> str:
    """The single place that resolves 'what text represents this context
    item for a judge prompt'. An EvidenceItem uses its own
    to_evaluation_text() (Section 15 of the grounded-synthesis upgrade:
    generation and evaluation must serialize the SAME evidence the SAME
    way, not each re-derive their own view of it) — a plain RetrievedChunk
    (every caller that never built an EvidenceItem — evaluation is still
    fully usable stand-alone) falls back to `.text`, exactly as before.
    Never duplicate this branch anywhere else in this module."""
    if isinstance(item, EvidenceItem):
        return item.to_evaluation_text()
    return item.text


class EvaluationJudgeError(Exception):
    """Raised by `_judge_json` when the judge call could not be parsed into a
    usable verdict (LLM error, unparseable/malformed JSON). Callers catch
    this per-metric and surface it via EvaluationMetrics.evaluation_status
    rather than silently substituting a neutral score — see EvaluationService
    .evaluate()'s docstring and Settings.evaluation_fail_closed."""


def _judge_raw(prompt: str, max_tokens: int = 300) -> str:
    """One judge call; any transport failure becomes an EvaluationJudgeError."""
    logger.debug("Calling LLM for evaluation JSON extraction...")
    try:
        return chat_completion(
            messages=[
                {
                    "role": "system",
                    "content": EVALUATION_SYSTEM_PROMPT,
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=max_tokens,
        )
    except Exception as exc:  # noqa: BLE001 — normalized into EvaluationJudgeError below
        raise EvaluationJudgeError(f"judge LLM call failed: {exc}") from exc


def _judge_json(prompt: str) -> dict:
    """
    Ask the LLM to score something and return JSON. Raises EvaluationJudgeError
    on any failure (LLM call, missing JSON, malformed JSON) instead of
    silently returning {} — callers are responsible for catching this and
    recording an explicit failure. Evaluation as a WHOLE must still never
    crash the request pipeline; that resilience now lives in
    EvaluationService.evaluate()'s per-metric try/except, not in a fabricated
    neutral score here.
    """
    raw = _judge_raw(prompt)
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        raise EvaluationJudgeError("judge response contained no JSON object")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise EvaluationJudgeError(f"judge JSON was malformed: {exc}") from exc


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "relevant", "1")
    return bool(value)


def _parse_relevance(raw: str, n: int) -> list[bool]:
    """One verdict per block from the judge's reply, or EvaluationJudgeError.

    Accepts the requested `{"relevance_array": [...]}`, the numbered-object shape the model
    sometimes returns instead (`{"1": true, "2": false}`), and a reply cut off by the token cap
    when it had ALREADY given a verdict for every block (the model sometimes keeps repeating
    `false` after the real answer). For those two shapes, a reply that does not cover every
    block is a failure rather than padded: a verdict it did not give is not "irrelevant". A
    complete-JSON `relevance_array` that is short keeps its long-standing padding.
    """
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            arr = data.get("relevance_array")
            if isinstance(arr, list):
                return [_as_bool(x) for x in arr][:n]
            numbered = {k: v for k, v in data.items() if str(k).strip().isdigit()}
            if len(numbered) >= n and all(str(i) in {str(k).strip() for k in numbered} for i in range(1, n + 1)):
                by_key = {str(k).strip(): v for k, v in numbered.items()}
                return [_as_bool(by_key[str(i)]) for i in range(1, n + 1)]
            raise EvaluationJudgeError("judge response missing a 'relevance_array' list")
    truncated = re.search(r'"relevance_array"\s*:\s*\[([^\]]*)', raw)
    if truncated:
        tokens = re.findall(r"\b(true|false)\b", truncated.group(1), re.IGNORECASE)
        if len(tokens) >= n:
            return [t.lower() == "true" for t in tokens[:n]]
        raise EvaluationJudgeError(f"judge gave {len(tokens)} verdicts for {n} blocks")
    raise EvaluationJudgeError("judge response contained no JSON object")


_RELEVANCE_RETRY = (
    "\n\nYour previous reply was not usable. Reply with ONLY this JSON, with exactly {n} booleans "
    'and nothing else: {{"relevance_array": [true, false, ...]}}'
)


def _judge_relevance(prompt: str, n: int) -> list[bool]:
    """Per-block relevance, one stricter retry on an unusable reply (a decision at temperature 0
    would repeat the same unusable reply, so the retry restates the format)."""
    max_tokens = 48 + 8 * n          # a verdict is ~5 tokens; the cap also stops a runaway repeat early
    try:
        return _parse_relevance(_judge_raw(prompt, max_tokens), n)
    except EvaluationJudgeError as first:
        if "LLM call failed" in str(first):
            raise
        logger.info("Relevance judge reply unusable (%s); retrying once.", first)
        return _parse_relevance(_judge_raw(prompt + _RELEVANCE_RETRY.format(n=n), max_tokens), n)


class EvaluationService:
    @staticmethod
    def _settings():
        from app.core.config import get_settings

        return get_settings()

    def evaluate(
        self,
        query: str,
        chunks: list[RetrievedChunk],
        answer: str,
        ground_truth: str | None = None,
        evidence: Optional[list[EvidenceItem]] = None,
        grounding=None,
    ) -> EvaluationMetrics:
        """Compute all metrics, catching each judge call's failure
        INDEPENDENTLY rather than letting one bad LLM response crash the
        whole evaluation (preserves the old resilience property) — but,
        unlike before, a failure no longer fabricates a neutral 0.5 score.
        It records 0.0 for that metric (unmistakably a failing value, never
        confusable with a genuine mid-confidence judgment) and sets
        evaluation_status="failed" with a short reason. See
        Settings.evaluation_fail_closed / MCPService.decide() for how the
        gate treats this — by default it blocks rather than silently
        comparing a fabricated score against the threshold.

        `evidence`, when supplied by a caller that already ran
        EvidenceAssembler (claim_verification_enabled), is used INSTEAD of
        `chunks` for every judge prompt below, via `_judge_text()` ->
        EvidenceItem.to_evaluation_text() — the same canonical text
        generation renders (see generation_service.py's `_block_body`).
        `chunks` is still required (ranking/context_precision are keyed off
        it structurally) and remains the sole source when no EvidenceItem
        set exists, so every pre-existing caller is unaffected.

        The judge calls below (ranking, context_recall, faithfulness,
        answer_relevance, answer_correctness) are independent — none reads
        another's output — so they run CONCURRENTLY on a thread pool, same
        justification and same pattern as retrieval_service._dense_and_sparse's
        parallel dense/BM25 search: chat_completion is a blocking httpx call
        with no awaitable form, so threads are what actually overlap the
        network round trips. Measured live: ~4 sequential judge calls at
        roughly 1-1.5s each was the dominant cost of the evaluation stage
        (evaluation_ms consistently 3.8-5.2s across varied real queries);
        wall-clock is now bounded by the SLOWEST single judge call instead
        of their sum. Every failure mode is unchanged: each call is still
        wrapped by `_safe`, still catches only EvaluationJudgeError, still
        records a 0.0/default and a failure message rather than fabricating
        a passing score, and any OTHER exception still propagates out of
        evaluate() exactly as before (future.result() re-raises it)."""
        logger.debug("Starting evaluation for query: '%s'", query)
        context_items: list[ContextItem] = evidence if evidence else list(chunks)
        settings = self._settings()
        judge_deadline = float(getattr(settings, "evaluation_judge_deadline_s", 120.0) or 0)
        cache_on = bool(getattr(settings, "evaluation_cache_enabled", True))
        model = current_chat_model(settings)
        backend = str(getattr(settings, "evaluation_backend", "inhouse"))
        sources: dict[str, str] = {}
        cache = get_judge_cache()

        def _safe(name: str, fn, default, key: Optional[str] = None):
            t0 = time.perf_counter()
            elapsed = lambda: round((time.perf_counter() - t0) * 1000, 2)  # noqa: E731
            if cache_on and key is not None:
                hit = cache.get(key)
                if hit is not None:
                    sources[name] = "cache"
                    return hit, None, elapsed()
            try:
                # Every judge call runs under its own deadline: a wedged call ends (its connection is
                # closed) instead of holding a slot for the 120 s HTTP default, per retry.
                with deadline_scope(judge_deadline or None):
                    value = fn()
            except EvaluationJudgeError as exc:
                logger.warning("Evaluation metric '%s' failed: %s", name, exc)
                return default, f"{name}: {exc}", elapsed()
            sources[name] = "llm_judge"
            if cache_on and key is not None:
                cache.put(key, value)         # successes only; a failure is never replayed
            return value, None, elapsed()

        texts = [_judge_text(c) for c in context_items]
        ctx_key = "\n\x1e".join(texts)
        reused_faithfulness = reusable_faithfulness(grounding)
        # Fixed order (ranking, context_recall, faithfulness, answer_relevance): failure messages are
        # reported in this order whichever call finishes first.
        jobs: dict[str, tuple] = {
            "ranking": (
                lambda: self._evaluate_ranking(query, context_items),
                {"context_precision": 0.0, "hit_rate": 0.0, "mrr": 0.0, "ndcg": 0.0},
                _judge_key("ranking", EVALUATION_CONTEXT_PRECISION_TEMPLATE, model, backend, query, ctx_key),
            ),
            "context_recall": (
                lambda: self._context_recall(query, context_items), 0.0,
                _judge_key("context_recall", EVALUATION_CONTEXT_RECALL_TEMPLATE, model, backend, query, ctx_key),
            ),
        }
        if reused_faithfulness is None:
            jobs["faithfulness"] = (
                lambda: self._faithfulness(context_items, answer), 0.0,
                _judge_key("faithfulness", EVALUATION_FAITHFULNESS_TEMPLATE, model, backend, ctx_key, answer),
            )
        else:
            # Claim verification already measured this on this answer; a second LLM pass would only
            # re-derive it (see reusable_faithfulness).
            sources["faithfulness"] = "claim_verification"
        jobs["answer_relevance"] = (
            lambda: self._answer_relevance(query, answer), 0.0,
            _judge_key("answer_relevance", EVALUATION_ANSWER_RELEVANCE_TEMPLATE, model, backend, query, answer),
        )
        if ground_truth:
            jobs["answer_correctness"] = (
                lambda: self._answer_correctness(answer, ground_truth), 0.0,
                _judge_key("answer_correctness", EVALUATION_ANSWER_CORRECTNESS_TEMPLATE, model, backend,
                           answer, ground_truth),
            )

        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = {
                name: submit_in_context(pool, _safe, name, fn, default, key)
                for name, (fn, default, key) in jobs.items()
            }
            # Collected in a FIXED (submission) order, not completion order —
            # keeps `failures`/evaluation_error message ordering identical to
            # the old sequential code regardless of which judge call happens
            # to finish first.
            results = {name: future.result() for name, future in futures.items()}
        if reused_faithfulness is not None:
            results["faithfulness"] = (reused_faithfulness, None, 0.0)

        failures = [msg for _, msg, _ in results.values() if msg]
        judge_latency_ms = {name: elapsed for name, (_, _, elapsed) in results.items()}
        ranking_metrics = results["ranking"][0]
        context_recall = results["context_recall"][0]
        faithfulness = results["faithfulness"][0]
        answer_relevance = results["answer_relevance"][0]
        answer_correctness = results["answer_correctness"][0] if "answer_correctness" in results else None

        metrics = EvaluationMetrics(
            context_precision=ranking_metrics["context_precision"],
            hit_rate=ranking_metrics["hit_rate"],
            mrr=ranking_metrics["mrr"],
            ndcg=ranking_metrics["ndcg"],
            context_recall=context_recall,
            faithfulness=faithfulness,
            answer_relevance=answer_relevance,
            answer_correctness=answer_correctness,
            evaluation_status="failed" if failures else "ok",
            evaluation_error="; ".join(failures) if failures else None,
            judge_latency_ms=judge_latency_ms,
            judge_sources=dict(sources),
        )
        if sources.get("faithfulness") == "claim_verification":
            metrics.metric_basis = {**metrics.metric_basis, "faithfulness": "claim_verification_support_rate"}
        logger.info(
            "Evaluation complete (status=%s). Precision: %.2f, Hit: %.2f, MRR: %.2f, NDCG: %.2f, Recall: %.2f, Faithfulness: %.2f, Relevance: %.2f",
            metrics.evaluation_status,
            ranking_metrics["context_precision"], ranking_metrics["hit_rate"], ranking_metrics["mrr"], ranking_metrics["ndcg"], context_recall, faithfulness, answer_relevance
        )
        return metrics

    def evaluate_ranking(self, query: str, chunks: list[ContextItem]) -> dict[str, float]:
        """Public: rank-based metrics (hit_rate, mrr, ndcg, context_precision)
        from one LLM relevance judgment. Reused by the RAGAS evaluator, which
        does not compute rank-based metrics. Accepts RetrievedChunk OR
        EvidenceItem — see _judge_text()."""
        return self._evaluate_ranking(query, chunks)

    def _evaluate_ranking(self, query: str, chunks: list[ContextItem]) -> dict[str, float]:
        if not chunks:
            return {"context_precision": 0.0, "hit_rate": 0.0, "mrr": 0.0, "ndcg": 0.0}

        numbered = "\n\n".join(f"[{i+1}] {_judge_text(c)}" for i, c in enumerate(chunks))
        prompt = EVALUATION_CONTEXT_PRECISION_TEMPLATE.format(
            query=query, numbered_blocks=numbered, total_chunks=len(chunks)
        )
        # A missing/malformed relevance_array is a judge failure, not a
        # signal to assume every chunk is relevant — the old "default to
        # [True] * len(chunks)" behavior silently fabricated perfect
        # precision on failure, which is the same fail-open bug this pass
        # fixes for the other metrics below. `_judge_relevance` raises on it.
        relevance_array = _judge_relevance(prompt, len(chunks))

        # Ensure array matches chunk length
        relevance_array = relevance_array[:len(chunks)]
        while len(relevance_array) < len(chunks):
            relevance_array.append(False)
            
        # 1. Context Precision (Precision@K)
        relevant_count = sum(1 for x in relevance_array if x)
        context_precision = _clamp01(relevant_count / len(chunks))
        
        # 2. Hit Rate
        hit_rate = 1.0 if relevant_count > 0 else 0.0
        
        # 3. MRR (Mean Reciprocal Rank)
        mrr = 0.0
        for i, is_relevant in enumerate(relevance_array):
            if is_relevant:
                mrr = 1.0 / (i + 1)
                break
                
        # 4. NDCG
        dcg = 0.0
        for i, is_relevant in enumerate(relevance_array):
            if is_relevant:
                dcg += 1.0 / math.log2(i + 2) # i=0 -> log2(2)=1
                
        # IDCG (Ideal DCG where all relevant chunks are at the top)
        idcg = 0.0
        for i in range(relevant_count):
            idcg += 1.0 / math.log2(i + 2)
            
        ndcg = dcg / idcg if idcg > 0 else 0.0
        
        return {
            "context_precision": context_precision,
            "hit_rate": hit_rate,
            "mrr": mrr,
            "ndcg": ndcg
        }

    def _context_recall(self, query: str, chunks: list[ContextItem]) -> float:
        if not chunks:
            return 0.0
        context_text = "\n\n".join(_judge_text(c) for c in chunks)
        prompt = EVALUATION_CONTEXT_RECALL_TEMPLATE.format(
            query=query, context_text=context_text
        )
        result = _judge_json(prompt)
        score = result.get("recall_score")
        if score is None:
            raise EvaluationJudgeError("judge response missing 'recall_score'")
        return _clamp01(float(score))

    def _faithfulness(self, chunks: list[ContextItem], answer: str) -> float:
        if not chunks:
            return 0.0
        context_text = "\n\n".join(_judge_text(c) for c in chunks)
        prompt = EVALUATION_FAITHFULNESS_TEMPLATE.format(
            context_text=context_text, answer=answer
        )
        result = _judge_json(prompt)
        supported = result.get("supported_claims")
        total = result.get("total_claims")
        if not total:
            # No claims at all is a genuine (not a failure) case only when the
            # judge explicitly says so via total_claims == 0; anything else
            # missing is a parse failure, not "fully faithful by default".
            if total == 0:
                return 1.0
            raise EvaluationJudgeError("judge response missing 'total_claims'")
        if supported is None:
            raise EvaluationJudgeError("judge response missing 'supported_claims'")
        return _clamp01(supported / total)

    def _answer_relevance(self, query: str, answer: str) -> float:
        prompt = EVALUATION_ANSWER_RELEVANCE_TEMPLATE.format(
            query=query, answer=answer
        )
        result = _judge_json(prompt)
        score = result.get("relevance_score")
        if score is None:
            raise EvaluationJudgeError("judge response missing 'relevance_score'")
        return _clamp01(float(score))

    def _answer_correctness(self, answer: str, ground_truth: str) -> float:
        prompt = EVALUATION_ANSWER_CORRECTNESS_TEMPLATE.format(
            ground_truth=ground_truth, answer=answer
        )
        result = _judge_json(prompt)
        score = result.get("correctness_score")
        if score is None:
            raise EvaluationJudgeError("judge response missing 'correctness_score'")
        return _clamp01(float(score))
