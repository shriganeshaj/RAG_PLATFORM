"""Query-aware retrieval: one orchestrator that gives each kind of question the
retrieval it actually needs.

`RetrievalService.retrieve_multimodal` answers "which chunks look most like this
string". That is the right primitive and the wrong plan for several questions:

    comparison      "Compare A, B and C"       needs evidence about EACH of A, B, C
    compound        "What is X, and who is Y?" needs an answer to EACH clause
    cross-document  "which regions do both..." needs chunks from SEVERAL documents
    versioned       "the 2023 pricing sheet"   needs the document the user NAMED --
                                               or, unasked, every version of it
    table / calc    "how much more is ..."     needs the table, not prose about it
    multi-hop       "who leads the team that   needs a second search, for something
                     is paged ..."             only the first search's evidence names

This module runs the primitive several times, in parallel where it can, and
merges the results with a record of which request each chunk answered
(`RetrievedChunk.subqueries`) so the coverage pass downstream (coverage.py) can
guarantee none of them is lost. Everything it ADDS is bounded:

  * at most `MAX_SUBQUERIES` pieces per question,
  * a `RetrievalLedger` that refuses a repeated (query, document) pair and caps
    the total number of retrieval calls per request,
  * one second hop at most (`MAX_RETRIEVAL_HOPS`), and only if that hop returns
    evidence the first did not.

Every strategy degrades to a single plain retrieval: a substituted retriever with
no metadata store, a plan that decomposes to nothing, a resolver that finds no
documents. Planning can improve retrieval but never prevents it.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Optional

from app.core.logger import get_logger
from app.models.schemas import NodeType, RetrievalPlan, RetrievalRoutingStrategy, RetrievedChunk
from app.services.retrieval.coverage import ATTACHED_VIA, select_with_coverage
from app.services.retrieval.retrieval_service import RetrievalResult, run_retrieval
from app.services.retrieval.subqueries import MAX_SUBQUERIES, SubQuery, plan_subqueries

logger = get_logger(__name__)

MAX_RETRIEVAL_HOPS = 2

#: Runs the sub-retrievals. Separate from RetrievalService's own pool on purpose:
#: each sub-retrieval submits its dense/sparse searches to THAT pool and waits for
#: them, so running these tasks on it too could deadlock with every worker waiting
#: on work queued behind it.
_PLAN_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="plan-retrieval")

#: Weight of each kind of list in the merge. A list found by searching for the
#: user's own words leads; scoped lookups that exist to guarantee presence follow.
_WEIGHTS = {"base": 1.0, "entity": 1.0, "clause": 1.0, "operand": 1.0, "hop": 1.0, "pinned": 1.0,
            "document": 0.6, "version": 0.5, "table": 0.6, "image": 0.6, "diverse": 0.5}

#: Searches whose results compete for rank. Everything else is a PRESENCE search: it
#: exists to make sure something is in the candidate pool (a named document, a table,
#: another version), not to say it is better than what the user's own words found.
_PRIMARY_KINDS = frozenset({"base", "entity", "clause", "operand", "hop", "pinned"})
#: Presence results enter the pool after this many primary results, so the head of
#: the ranking -- the part a reranker with a small window (and a deployment with
#: reranking off) actually reads -- stays driven by the question itself.
PRESENCE_AFTER = 6
PRESENCE_PER_LIST = {"table": 3, "image": 3, "document": 2, "diverse": 2, "version": 1}


def _flag(settings, name: str) -> bool:
    """A feature switch on the retriever's settings.

    No settings object at all (a substituted retriever) means the feature has
    nothing to be switched off BY, so it is on -- it only ever runs if the
    retriever offers what it needs. A settings object that does not define the
    switch is a partial one from before the feature existed, and by this
    codebase's convention absence means off.
    """
    return True if settings is None else bool(getattr(settings, name, False))


@dataclass
class PlannedRetrievalResult:
    result: RetrievalResult
    # [{"hop_number", "query_used", "evidence_retrieved", ...}] -- one entry per
    # retrieval beyond the first, kept as plain dicts so callers can drop it
    # straight into a trace span. (Phase 2 §5's telemetry requirement.)
    hops: list[dict] = field(default_factory=list)
    # The decomposition used, index-aligned with RetrievedChunk.subqueries.
    subqueries: list[SubQuery] = field(default_factory=list)
    telemetry_extra: dict = field(default_factory=dict)

    def telemetry(self) -> dict:
        data = {"hops": self.hops, "subqueries": [s.telemetry() for s in self.subqueries]}
        data.update(self.telemetry_extra)
        return data


class RetrievalLedger:
    """Bounds and de-duplicates the retrievals one request may perform."""

    def __init__(self, max_calls: int = 8):
        self.max_calls = max(1, max_calls)
        self.calls = 0
        self._seen: set[tuple[str, Optional[str], str]] = set()
        self.refused: list[str] = []

    @staticmethod
    def _norm(query: str) -> str:
        return " ".join((query or "").lower().split())

    def admit(self, query: str, document_id: Optional[str] = None, variant: str = "") -> bool:
        """Whether this search may run. `variant` separates searches that share
        text and scope but differ in HOW they search (a table-only pass): those
        are different searches, not repeats."""
        key = (self._norm(query), document_id, variant)
        if key in self._seen:
            self.refused.append(f"duplicate:{query[:60]}")
            return False
        if self.calls >= self.max_calls:
            self.refused.append(f"budget:{query[:60]}")
            return False
        self._seen.add(key)
        self.calls += 1
        return True


@dataclass
class _Task:
    label: str
    kind: str                         # base | entity | clause | operand | hop | document | version | table | diverse
    query: str
    kwargs: dict
    sub_index: Optional[int] = None   # index into the sub-query list, or None (untagged)
    weight: float = 1.0
    result: Optional[RetrievalResult] = None
    error: Optional[str] = None
    elapsed_ms: float = 0.0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run_planned_retrieval(
    retrieval, retrieval_plan: Optional[RetrievalPlan] = None, multi_hop_planner=None, **kwargs,
) -> PlannedRetrievalResult:
    """Plan and run retrieval, then screen what came back (app/guardrails/context_guard.py).

    The screen sits HERE, at the single exit both orchestrators (linear and LangGraph) already
    share, so candidates are re-verified against the caller's scope and screened for embedded
    instructions before the reranker (itself an LLM call) or any prompt ever reads them."""
    planned = _run_planned_retrieval(retrieval, retrieval_plan, multi_hop_planner, **kwargs)
    return _screen_candidates(retrieval, planned, kwargs.get("access"))


def _screen_candidates(retrieval, planned: PlannedRetrievalResult, access) -> PlannedRetrievalResult:
    try:
        from app.guardrails import get_guardrails

        guardrails = get_guardrails()
        screened = guardrails.screen_context(
            planned.result.chunks, access=access, store_=getattr(retrieval, "metadata_store", None),
        )
        if screened.decision.reason.value != "ok":
            guardrails.record(
                screened.decision, tenant_id=getattr(access, "tenant_id", "") or "",
                user_id=getattr(access, "user_id", "") or "",
            )
        if screened.dropped or screened.flagged:
            planned.result.chunks = screened.chunks
        planned.telemetry_extra["guardrail"] = {
            "decision": screened.decision.as_dict(), "dropped": screened.counts(),
            "flagged": len(screened.flagged), "stale": len(screened.stale_ids),
        }
    except Exception:  # noqa: BLE001 — fail closed: a broken screen must not pass candidates through
        logger.exception("Context guardrail could not run; withholding retrieved candidates.")
        planned.result.chunks = []
        planned.telemetry_extra["guardrail"] = {"decision": {"action": "ERROR", "effective": "REJECT", "reason": "guard_failure"}}
    return planned


def _run_planned_retrieval(
    retrieval, retrieval_plan: Optional[RetrievalPlan] = None, multi_hop_planner=None, **kwargs,
) -> PlannedRetrievalResult:
    query = kwargs.get("query", "")
    settings = getattr(retrieval, "settings", None)
    ledger = RetrievalLedger(int(getattr(settings, "max_retrieval_calls", 8) or 8))

    strategy = retrieval_plan.retrieval_strategy if retrieval_plan else RetrievalRoutingStrategy.STANDARD
    pinned_by_user = bool(kwargs.get("document_id"))

    subs: list[SubQuery] = []
    if retrieval_plan is not None and _flag(settings, "subquery_retrieval_enabled"):
        subs = plan_subqueries(query, retrieval_plan)[:MAX_SUBQUERIES]

    resolver = getattr(retrieval, "resolver", None)
    resolution = None
    access = kwargs.get("access")
    allowed = getattr(access, "allowed_document_ids", None)
    if (
        resolver is not None and not pinned_by_user
        and _flag(settings, "document_mention_enabled")
    ):
        try:
            resolution = resolver.resolve(query, kwargs.get("collection_id", ""), allowed)
        except Exception:  # noqa: BLE001 -- resolution only ever adds to retrieval
            logger.debug("Document resolution failed; continuing without it.", exc_info=True)

    # CROSS_DOCUMENT with no decomposition of its own: the documents the question
    # names ARE the pieces. Each gets a scoped search and each must keep a chunk.
    if (
        not subs and strategy == RetrievalRoutingStrategy.CROSS_DOCUMENT
        and resolution is not None and len(resolution.named) >= 2
    ):
        names = _doc_names(resolver, kwargs.get("collection_id", ""), allowed)
        subs = [SubQuery(text=query, label=names.get(d, d), kind="document", meta={"document_id": d})
                for d in resolution.named[:MAX_SUBQUERIES]]

    # Nothing to do beyond one plain retrieval? Take the fast path (and keep the
    # exact call shape of the pre-planning pipeline for a substituted retriever).
    wants_tables = bool(
        retrieval_plan is not None
        and (getattr(retrieval_plan, "wants_tables", False)
             or strategy in (RetrievalRoutingStrategy.TABLE_ANALYSIS, RetrievalRoutingStrategy.CALCULATION))
    )
    wants_versions = resolver is not None and not pinned_by_user and _flag(settings, "sibling_versions_enabled")
    wants_extras = bool(
        subs or wants_tables or wants_versions or (resolution and (resolution.named or resolution.siblings))
        or strategy in (
            RetrievalRoutingStrategy.TABLE_ANALYSIS, RetrievalRoutingStrategy.CALCULATION,
            RetrievalRoutingStrategy.IMAGE_ANALYSIS, RetrievalRoutingStrategy.MULTI_HOP,
            RetrievalRoutingStrategy.CROSS_DOCUMENT,
        )
    )
    if not wants_extras:
        return PlannedRetrievalResult(result=run_retrieval(retrieval, **kwargs))

    top_k = int(kwargs.get("top_k", 5) or 5)
    tasks: list[_Task] = []

    def add(label: str, kind: str, q: str, sub_index: Optional[int] = None, document_id=None,
            top: Optional[int] = None, **override) -> None:
        if not ledger.admit(q, document_id, variant=kind if kind in ("table", "image") else ""):
            return
        kw = dict(kwargs)
        kw["query"] = q
        kw["top_k"] = top if top is not None else top_k
        if document_id:
            kw["document_id"] = document_id
        kw.update(override)
        tasks.append(_Task(label=label, kind=kind, query=q, kwargs=kw, sub_index=sub_index,
                           weight=_WEIGHTS.get(kind, 1.0)))

    add("question", "base", query)
    per_sub_k = max(3, top_k // 2 + 1)
    for i, s in enumerate(subs):
        did = (s.meta or {}).get("document_id")
        add(s.label, s.kind, s.text, sub_index=i, document_id=did, top=per_sub_k)

    # Documents the question names that are not already a piece of its own.
    if resolution is not None and not (strategy == RetrievalRoutingStrategy.CROSS_DOCUMENT and subs and subs[0].kind == "document"):
        names = _doc_names(resolver, kwargs.get("collection_id", ""), allowed)
        for d in (resolution.pinned or resolution.named)[:3]:
            # A version the question explicitly chose is a primary result; a
            # document merely mentioned is presence.
            add(names.get(d, d), "pinned" if d in resolution.pinned else "document", query, document_id=d, top=3)

    modality_free = not kwargs.get("modalities")
    if modality_free and wants_tables:
        add("tables", "table", query, top=4, modalities=[NodeType.TABLE])
    if modality_free and strategy == RetrievalRoutingStrategy.IMAGE_ANALYSIS:
        add("figures", "image", query, top=3, modalities=[NodeType.IMAGE])

    started = time.perf_counter()
    _execute(retrieval, tasks)
    fan_out_ms = (time.perf_counter() - started) * 1000.0

    base = tasks[0]
    if base.result is None:
        # The question itself failed to retrieve: that is a real failure, not a
        # degradation. Surface the original error.
        raise RuntimeError(base.error or "retrieval failed")

    # Other versions of the documents the question did not disambiguate --
    # whichever of them retrieval already surfaced. Asking about "the refund
    # window" must show the reader BOTH policies when they disagree.
    version_tasks, siblings = _sibling_tasks(retrieval, tasks, kwargs, query, allowed, resolution, ledger, settings)
    if version_tasks:
        started = time.perf_counter()
        _execute(retrieval, version_tasks)
        fan_out_ms += (time.perf_counter() - started) * 1000.0
        tasks.extend(version_tasks)

    # Cross-document with fewer than two documents in hand: look in the others.
    if strategy == RetrievalRoutingStrategy.CROSS_DOCUMENT and not (subs and subs[0].kind == "document"):
        diverse = _diversify_task(retrieval, tasks, kwargs, query, allowed, ledger)
        if diverse is not None:
            started = time.perf_counter()
            _execute(retrieval, [diverse])
            fan_out_ms += (time.perf_counter() - started) * 1000.0
            tasks.append(diverse)

    if len(tasks) == 1 and not siblings and strategy != RetrievalRoutingStrategy.MULTI_HOP:
        # Nothing was added to the plain search: hand back its result untouched
        # (same scores, same order) rather than re-fusing a single list.
        return PlannedRetrievalResult(result=base.result)

    merged = _assemble(tasks, top_k + len(subs) + 2, siblings)

    hops = _hop_records(tasks)
    sub_list = list(subs)

    if strategy == RetrievalRoutingStrategy.MULTI_HOP and multi_hop_planner is not None:
        hop_task = _second_hop(retrieval, multi_hop_planner, merged, tasks, kwargs, query, ledger, top_k, len(sub_list))
        if hop_task is not None:
            sub_list.append(SubQuery(text=hop_task.query, label="second hop", kind="hop"))
            started = time.perf_counter()
            _execute(retrieval, [hop_task])
            fan_out_ms += (time.perf_counter() - started) * 1000.0
            tasks.append(hop_task)
            before = {c.chunk_id for c in merged}
            merged = _assemble(tasks, top_k + len(sub_list) + 2, siblings)
            hops = _hop_records(tasks)
            gained = [c for c in merged if c.chunk_id not in before]
            if hop_task.result is not None and not gained:
                logger.info("Second hop returned no evidence the first had not; keeping hop-1 evidence.")

    # Trim to the candidate budget while guaranteeing every piece keeps a chunk.
    # `top_k` is the candidate budget the caller asked for (the reranker's input
    # size); with no pieces required this is a plain truncation.
    final, coverage = select_with_coverage(
        merged, limit=top_k, required=list(range(len(sub_list))), rank_is_score=True,
    )

    result = RetrievalResult(
        chunks=final, intent=base.result.intent,
        expansion=[r for t in tasks if t.result for r in (t.result.expansion or [])],
        modality_filter=kwargs.get("modalities"),
        timings=dict(base.result.timings), stats=dict(base.result.stats),
        fallbacks=sorted({f for t in tasks if t.result for f in (t.result.fallbacks or [])}),
        routing=base.result.routing, cache_hit=all(t.result.cache_hit for t in tasks if t.result),
    )
    result.timings["planned_fan_out"] = fan_out_ms
    result.stats["planned_calls"] = ledger.calls
    result.stats["subquery_count"] = len(sub_list)
    return PlannedRetrievalResult(
        result=result, hops=hops, subqueries=sub_list,
        telemetry_extra={
            "coverage": coverage.telemetry(),
            "ledger": {"calls": ledger.calls, "refused": ledger.refused},
            "document_resolution": resolution.telemetry() if resolution else None,
            "strategy": strategy.value,
        },
    )


# ---------------------------------------------------------------------------
# Execution and merging
# ---------------------------------------------------------------------------

def _execute(retrieval, tasks: list[_Task]) -> None:
    """Run tasks concurrently; a failed task records its error and yields no
    chunks (only the base task's failure is fatal -- the caller checks)."""
    def run(task: _Task) -> None:
        started = time.perf_counter()
        try:
            task.result = run_retrieval(retrieval, **task.kwargs)
        except Exception as exc:  # noqa: BLE001
            task.error = repr(exc)
            logger.warning("Planned retrieval task %r failed: %s", task.label, exc)
        finally:
            task.elapsed_ms = (time.perf_counter() - started) * 1000.0

    if len(tasks) == 1:
        run(tasks[0])
        return
    futures = [_PLAN_POOL.submit(run, t) for t in tasks]
    for future, task in zip(futures, tasks):
        try:
            future.result(timeout=60)
        except FutureTimeout:
            task.error = "timeout"
            logger.warning("Planned retrieval task %r timed out.", task.label)


def _merge(tasks: list[_Task], limit: Optional[int] = None, rrf_k: int = 60) -> list[RetrievedChunk]:
    """One candidate list from several searches, one chunk object per id, each tagged
    with every sub-query it was found for.

    How the lists are combined depends on what they ARE:

      * Sub-query results (a comparison's subjects, a compound question's clauses)
        are COMPLEMENTARY, not corroborating, so they are interleaved round-robin:
        the best of each, then the second best of each. Summing reciprocal ranks
        instead rewards a chunk that appears in several lists -- and for
        "compare A and B", the chunks that show up in both A's and B's results are
        the generic look-alikes (other products' datasheets), which then outrank the
        one document about A and the one about B.
      * A single primary list (the question, plus a version the question chose) is
        fused by reciprocal rank as before.
      * Presence results (named documents, a table-only pass, another version) are
        inserted after the first PRESENCE_AFTER primary results.

    Nothing is truncated here: trimming to the candidate budget is the coverage
    pass's job, and it can only keep a low-ranked subject's chunk if it sees it.
    `limit` is accepted for call compatibility and ignored.
    """
    live = [t for t in tasks if t.result is not None]

    def hits(task: _Task) -> list[RetrievedChunk]:
        return [c for c in task.result.chunks if c.retrieved_via not in ATTACHED_VIA]

    tags: dict[str, set[int]] = {}
    for t in live:
        if t.sub_index is not None:
            for c in hits(t):
                tags.setdefault(c.chunk_id, set()).add(t.sub_index)

    primary = [t for t in live if t.kind in _PRIMARY_KINDS or t.sub_index is not None]
    presence = [t for t in live if t not in primary]

    ordered: list[RetrievedChunk] = []
    seen: set[str] = set()

    def take(chunk: RetrievedChunk) -> bool:
        if chunk.chunk_id in seen:
            return False
        seen.add(chunk.chunk_id)
        ordered.append(chunk)
        return True

    if any(t.sub_index is not None for t in primary):
        lists = [hits(t) for t in sorted(primary, key=lambda t: (t.sub_index is not None, t.sub_index or 0))]
        for depth in range(max((len(x) for x in lists), default=0)):
            for lst in lists:
                if depth < len(lst):
                    take(lst[depth])
    else:
        fused: dict[str, list] = {}
        for t in primary:
            for rank, chunk in enumerate(hits(t)):
                entry = fused.setdefault(chunk.chunk_id, [0.0, chunk])
                entry[0] += t.weight / (rrf_k + rank + 1)
        for _, chunk in sorted(fused.values(), key=lambda e: e[0], reverse=True):
            take(chunk)

    extras: list[RetrievedChunk] = []
    queues = [(t, hits(t)[: PRESENCE_PER_LIST.get(t.kind, 2)]) for t in presence]
    for depth in range(max((len(q) for _, q in queues), default=0)):
        for _, q in queues:
            if depth < len(q) and q[depth].chunk_id not in seen:
                seen.add(q[depth].chunk_id)
                extras.append(q[depth])
    ordered = ordered[:PRESENCE_AFTER] + extras + ordered[PRESENCE_AFTER:]

    for position, chunk in enumerate(ordered):
        chunk.score = round(1.0 / (rrf_k + position + 1), 6)
        chunk.subqueries = sorted(tags.get(chunk.chunk_id, ()))

    # Attached context (graph / entity / neighbour) follows its parent.
    kept = {c.chunk_id for c in ordered}
    attached: list[RetrievedChunk] = []
    for t in live:
        for c in t.result.chunks:
            if c.retrieved_via in ATTACHED_VIA and c.chunk_id not in kept:
                kept.add(c.chunk_id)
                attached.append(c)
    parents = {c.chunk_id for c in ordered}
    return ordered + [a for a in attached if not a.graph_parent_id or a.graph_parent_id in parents]


def _hop_records(tasks: list[_Task]) -> list[dict]:
    """One record per retrieval beyond the first, with how much NEW evidence it
    contributed (not already returned by an earlier task)."""
    seen: set[str] = set()
    records: list[dict] = []
    for number, task in enumerate(tasks, start=1):
        ids = [c.chunk_id for c in (task.result.chunks if task.result else [])]
        new = [i for i in ids if i not in seen]
        seen.update(ids)
        rec = {
            "hop_number": number, "query_used": task.query, "evidence_retrieved": len(new),
            "kind": task.kind, "latency_ms": round(task.elapsed_ms, 1),
        }
        if task.kind in ("entity",):
            rec["comparison_entity"] = task.label
        if task.error:
            rec["error"] = task.error
        records.append(rec)
    return records


# ---------------------------------------------------------------------------
# Follow-up retrievals
# ---------------------------------------------------------------------------

def _doc_names(resolver, collection_id: str, allowed) -> dict[str, str]:
    """{document_id: filename} for the documents resolution considered."""
    try:
        return {lab.id: lab.filename for lab in resolver.labels(collection_id, allowed)}
    except Exception:  # noqa: BLE001 -- labels are cosmetic here
        return {}


def _sibling_tasks(
    retrieval, tasks, kwargs, query, allowed, resolution, ledger, settings,
) -> tuple[list[_Task], dict[str, list[str]]]:
    """Scoped searches for other versions of the documents retrieval surfaced, and
    the {document: [its other versions]} map (empty when the question picks a
    version, or the feature is off)."""
    resolver = getattr(retrieval, "resolver", None)
    if (
        resolver is None or kwargs.get("document_id")
        or not _flag(settings, "sibling_versions_enabled")
    ):
        return [], {}
    base = tasks[0].result
    if base is None:
        return [], {}
    present_docs: list[str] = []
    for c in sorted(base.chunks, key=lambda c: c.score, reverse=True):
        if c.retrieved_via not in ("graph", "entity", "neighbor") and c.document_id not in present_docs:
            present_docs.append(c.document_id)
    in_pool = {c.document_id for t in tasks if t.result for c in t.result.chunks}
    try:
        siblings = resolver.siblings_of(
            present_docs[:3], kwargs.get("collection_id", ""), allowed, query=query,
        )
    except Exception:  # noqa: BLE001
        logger.debug("Sibling lookup failed.", exc_info=True)
        return [], {}
    out: list[_Task] = []
    wanted: list[str] = []
    for others in siblings.values():
        for d in others:
            if d not in in_pool and d not in wanted:
                wanted.append(d)
    for d in wanted[:3]:
        if not ledger.admit(query, d):
            continue
        kw = dict(kwargs)
        kw["document_id"] = d
        kw["top_k"] = 2
        out.append(_Task(label=f"version:{d}", kind="version", query=query, kwargs=kw, weight=_WEIGHTS["version"]))
    return out, siblings


def _assemble(tasks: list[_Task], limit: int, siblings: dict[str, list[str]]) -> list[RetrievedChunk]:
    merged = _merge(tasks, limit)
    return _attach_versions(merged, siblings, tasks) if siblings else merged


def _attach_versions(
    merged: list[RetrievedChunk], siblings: dict[str, list[str]], tasks: list[_Task],
) -> list[RetrievedChunk]:
    """Keep other versions of a document WITH the version the question matched.

    The reranker scores each chunk against the question and discards low scorers.
    Asked "can a customer still request a refund by email?", it rates the old
    policy (which says email) high and the new one (which says the support portal)
    low -- so the newer policy, the one that CONTRADICTS the answer, is exactly
    what gets dropped. The answer then cites a rule that no longer applies, with
    every claim "supported".

    So a sibling version is not ranked at all: it is attached to the best chunk of
    the document it is a version of, the way a caption is attached to its figure.
    It is held out of scoring, and kept if and only if its parent survives. Its
    block in the prompt says `context_for_block(rel=other_version)` and names its
    document, which is what lets the generator report that the sources disagree.
    """
    ranked = [c for c in merged if c.retrieved_via not in ATTACHED_VIA]
    attached = [c for c in merged if c.retrieved_via in ATTACHED_VIA]

    # Best chunk of each document across every search, in search order.
    best: dict[str, RetrievedChunk] = {}
    for task in tasks:
        for c in (task.result.chunks if task.result else []):
            if c.retrieved_via not in ATTACHED_VIA and c.document_id not in best:
                best[c.document_id] = c

    for parent_doc, others in siblings.items():
        parent = next((c for c in ranked if c.document_id == parent_doc), None)
        if parent is None:
            continue
        for other in others:
            candidate = best.get(other)
            if candidate is None:
                continue
            ranked = [c for c in ranked if c.chunk_id != candidate.chunk_id]
            attached = [a for a in attached if a.chunk_id != candidate.chunk_id]
            attached.append(candidate.model_copy(update={
                "retrieved_via": "graph", "graph_parent_id": parent.chunk_id,
                "graph_rel_type": "other_version", "score": round(parent.score * 0.5, 6),
                "subqueries": [],
            }))
    return ranked + attached


def _diversify_task(retrieval, tasks, kwargs, query, allowed, ledger) -> Optional[_Task]:
    """Cross-document questions need more than one document. When the pool holds
    chunks from a single document, search the documents it does NOT contain, by
    narrowing the authorized set -- the same pre-filter mechanism authorization
    uses, so no unauthorized document can enter."""
    resolver = getattr(retrieval, "resolver", None)
    if resolver is None or kwargs.get("document_id"):
        return None
    pool_docs = {c.document_id for t in tasks if t.result for c in t.result.chunks}
    if len(pool_docs) >= 2:
        return None
    try:
        labels = resolver.labels(kwargs.get("collection_id", ""), allowed)
    except Exception:  # noqa: BLE001
        return None
    # `labels` is already scoped to `allowed`, but the guarantee that this search
    # can only SHRINK the caller's authorization should not depend on that.
    others = [
        lab.id for lab in labels
        if lab.id not in pool_docs and (allowed is None or lab.id in allowed)
    ]
    if not others or not ledger.admit(query, None, variant="diverse"):
        return None
    access = kwargs.get("access")
    narrowed = SimpleNamespace(
        allowed_document_ids=frozenset(others),
        tenant_id=getattr(access, "tenant_id", "default"),
        telemetry=lambda: {"narrowed_for": "cross_document_diversity"},
    )
    kw = dict(kwargs)
    kw["access"] = narrowed
    kw["top_k"] = 4
    return _Task(label="other documents", kind="diverse", query=query, kwargs=kw, weight=_WEIGHTS["diverse"])


def _second_hop(retrieval, planner, merged, tasks, kwargs, query, ledger, top_k, n_subs) -> Optional[_Task]:
    """At most one more retrieval, written from what the first round found, and
    only if it asks for something not already searched."""
    next_query = planner.next_hop_query(query, [c for c in merged if c.retrieved_via not in ("graph", "entity", "neighbor")])
    next_query = (next_query or "").strip()
    if not next_query:
        logger.info("Multi-hop retrieval: first-hop evidence judged sufficient, no second hop.")
        return None
    if not ledger.admit(next_query, None):
        logger.info("Multi-hop retrieval: second-hop query repeats an earlier search; skipped.")
        return None
    kw = dict(kwargs)
    kw["query"] = next_query
    kw["top_k"] = max(3, top_k // 2 + 1)
    return _Task(label="second hop", kind="hop", query=next_query, kwargs=kw, sub_index=n_subs, weight=_WEIGHTS["hop"])
