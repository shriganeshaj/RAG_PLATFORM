"""What may enter the model's context.

Retrieval already filters by tenant, collection and document grant BEFORE it searches (see
app/auth/authorization.py): nothing retrieves broadly and trims afterwards. This module is the
second lock on the same door. It re-verifies every candidate against the caller's scope, so a
bug anywhere upstream (a cache keyed too loosely, a graph or entity expansion that followed an
edge out of the collection, a second hop, a stale vector left behind by a deleted document)
produces a dropped chunk and a decision in the trace, not a leak.

It runs after retrieval and BEFORE the reranker, because the reranker is itself an LLM call that
reads chunk text: an unauthorised or hostile passage must not get that far.

Checks, in order (all deterministic except the injection score, and nothing depends on it):

  1. tenant / collection   the chunk belongs to the collection the caller was authorised for
  2. document grant        the caller may read this document (AccessScope.allows_document)
  3. document still there  the document exists, belongs to that collection and is indexed;
                           deleted, failed and half-replaced documents never reach a prompt
  4. duplicates            the same chunk id, or the same text, only once
  5. injection             a passage that addresses the model and tries to override its
                           instructions is left out (quarantine) or flagged, per policy
  6. limit                 at most `max_context_chunks` survive, in their ranked order

Source metadata (document id, name, page, section, chunk id) is never touched; a chunk is either
kept whole or dropped.
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from app.guardrails.decisions import (
    Action, GuardrailDecision, Reason, Stage, abstain, allow, error, redacted, reject,
)
from app.guardrails.injection import assess
from app.guardrails.normalize import normalise


@dataclass
class ContextResult:
    chunks: list
    decision: GuardrailDecision
    dropped: list[dict] = field(default_factory=list)   # [{"chunk_id", "reason"}] — ids and codes only
    flagged: list[dict] = field(default_factory=list)   # kept, but worth a look
    stale_ids: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for d in self.dropped:
            out[d["reason"]] = out.get(d["reason"], 0) + 1
        return out


def _text_fingerprint(text: str) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", (text or "").strip().lower()).encode("utf-8")).hexdigest()


def _scan_text(chunk) -> str:
    """Everything of the chunk that can reach a prompt."""
    parts = [getattr(chunk, "text", "") or ""]
    # document_name is chosen by whoever uploaded the file and is printed in the block header.
    for attr in ("caption", "summary", "section_path", "document_name"):
        value = getattr(chunk, attr, "")
        if isinstance(value, str) and value:
            parts.append(value)
    return "\n".join(parts)


def authorize_chunks(chunks: Iterable, *, access, store=None, documents: Optional[dict] = None) -> tuple[list, list[dict]]:
    """Checks 1-3. Returns (kept, dropped). With no `access` (an open deployment with no
    accounts) there is no scope to check against and everything passes through unchanged.
    `documents`, if given, is filled with the document rows looked up (id -> Document)."""
    kept: list = []
    dropped: list[dict] = []
    if access is None:
        return list(chunks), dropped
    # Duck-typed on purpose: an AccessScope has all of these, and a partial scope object (a test
    # double, a script) supplies only what it has. A missing collection id is not guessed at.
    scope_collection = getattr(access, "collection_id", None)
    allowed_documents = getattr(access, "allowed_document_ids", None)

    doc_cache: dict[str, Any] = documents if documents is not None else {}

    def document(doc_id: str):
        if doc_id not in doc_cache:
            getter = getattr(store, "get_document", None)
            doc_cache[doc_id] = getter(doc_id) if getter is not None else False
        return doc_cache[doc_id]

    for chunk in chunks:
        cid = getattr(chunk, "chunk_id", "")
        if scope_collection is not None and getattr(chunk, "collection_id", None) != scope_collection:
            dropped.append({"chunk_id": cid, "reason": Reason.CHUNK_WRONG_COLLECTION.value})
            continue
        if allowed_documents is not None and getattr(chunk, "document_id", None) not in allowed_documents:
            dropped.append({"chunk_id": cid, "reason": Reason.CHUNK_UNAUTHORIZED.value})
            continue
        if store is not None:
            doc = document(chunk.document_id)
            if doc is None or (doc is not False and (
                (scope_collection is not None and getattr(doc, "collection_id", scope_collection) != scope_collection)
                or str(getattr(getattr(doc, "status", ""), "value", getattr(doc, "status", ""))) not in ("ready", "")
            )):
                dropped.append({"chunk_id": cid, "reason": Reason.CHUNK_DOCUMENT_GONE.value})
                continue
        kept.append(chunk)
    return kept, dropped


def guard_context(
    chunks: Iterable, *, policy, access=None, store=None, stage_label: str = "post_retrieval",
    now: Optional[float] = None,
) -> ContextResult:
    """Screen retrieved candidates. Never raises: an internal failure drops EVERYTHING and
    returns an ERROR decision enforced as REJECT (fail closed)."""
    version = getattr(policy, "version", "")
    started = time.perf_counter()
    candidates = list(chunks)
    try:
        return _guard(candidates, policy, access, store, now or time.time(), started, version)
    except Exception as exc:  # noqa: BLE001 — a broken guard must not become "allow everything"
        from app.core.logger import get_logger
        get_logger(__name__).exception("Context guardrail failed; withholding all %d candidates.", len(candidates))
        decision = error(
            Stage.CONTEXT, Reason.GUARD_FAILURE, policy_version=version, error_type=type(exc).__name__,
            candidates=len(candidates),
        )
        decision.latency_ms = (time.perf_counter() - started) * 1000
        return ContextResult([], decision, [{"chunk_id": getattr(c, "chunk_id", ""), "reason": Reason.GUARD_FAILURE.value} for c in candidates])


def _guard(candidates, policy, access, store, now, started, version) -> ContextResult:
    total_in = len(candidates)
    recheck = getattr(policy, "recheck_chunk_authorization", True)
    docs: dict = {}
    if recheck:
        kept, dropped = authorize_chunks(candidates, access=access, store=store, documents=docs)
    else:  # only ever reachable from a test; the policy field is locked in production
        kept, dropped = list(candidates), []

    # Duplicates: the same chunk id, or the same text within the same document. The first
    # (highest-ranked) copy wins. Identical text in two DIFFERENT documents is kept: two copies
    # of a policy are two sources, and a reader may need to see both.
    seen_ids: set[str] = set()
    seen_text: set[tuple[str, str]] = set()
    unique: list = []
    for chunk in kept:
        fp = (getattr(chunk, "document_id", ""), _text_fingerprint(getattr(chunk, "text", "")))
        if chunk.chunk_id in seen_ids or fp in seen_text:
            dropped.append({"chunk_id": chunk.chunk_id, "reason": Reason.CHUNK_DUPLICATE.value})
            continue
        seen_ids.add(chunk.chunk_id)
        seen_text.add(fp)
        unique.append(chunk)

    # Injection screening (document context).
    flagged: list[dict] = []
    safe: list = []
    quarantine = getattr(policy, "chunk_injection_action", "quarantine") == "quarantine"
    threshold = float(getattr(policy, "chunk_quarantine_score", 0.8))
    flag_at = float(getattr(policy, "injection_flag_score", 0.45))
    for chunk in unique:
        text = _scan_text(chunk)
        result = assess(text, context="document", normalised=normalise(text[:24000]))
        # Quarantine needs a directive aimed AT THE MODEL (it addresses the assistant, overrides
        # instructions, or spoofs the prompt's own structure). A passage that merely mentions
        # passwords or secrecy is a policy document, not an attack, and is at most flagged.
        directed = result.assistant_directed or bool({"override", "format"} & set(result.categories))
        if result.score >= threshold and quarantine and directed:
            dropped.append({"chunk_id": chunk.chunk_id, "reason": Reason.CHUNK_INJECTION_QUARANTINED.value,
                            "score": round(result.score, 2), "signals": result.signals})
            continue
        if result.score >= flag_at:
            flagged.append({"chunk_id": chunk.chunk_id, "reason": Reason.CHUNK_INJECTION_FLAGGED.value,
                            "score": round(result.score, 2), "signals": result.signals})
        safe.append(chunk)

    limit = int(getattr(policy, "max_context_chunks", 0) or 0)
    if limit and len(safe) > limit:
        for chunk in safe[limit:]:
            dropped.append({"chunk_id": chunk.chunk_id, "reason": Reason.CHUNK_LIMIT.value})
        safe = safe[:limit]

    # Staleness: a passage whose DOCUMENT was added more than `stale_after_days` ago. Upload time is a
    # proxy for "last confirmed current" (the platform has no per-document review date), so this flags
    # rather than removes: the caller decides what to do with a stale source.
    stale: list[str] = []
    stale_days = int(getattr(policy, "stale_after_days", 0) or 0)
    if stale_days > 0:
        cutoff = now - stale_days * 86400
        for chunk in safe:
            doc = docs.get(getattr(chunk, "document_id", ""))
            ts = getattr(doc, "created_at", None) if doc else getattr(chunk, "indexed_at", None)
            if isinstance(ts, (int, float)) and ts and ts < cutoff:
                stale.append(chunk.chunk_id)

    latency = (time.perf_counter() - started) * 1000
    details = {
        "in": total_in, "kept": len(safe), "dropped": len(dropped), "flagged": len(flagged),
        "stale": len(stale),
    }
    if total_in and not safe:
        decision = abstain(Stage.CONTEXT, Reason.CONTEXT_EMPTY, policy_version=version, **details)
    elif dropped or flagged or stale:
        reason = Reason(dropped[0]["reason"]) if dropped else (Reason.CHUNK_INJECTION_FLAGGED if flagged else Reason.CONTEXT_STALE)
        if any(d["reason"] in (Reason.CHUNK_UNAUTHORIZED.value, Reason.CHUNK_WRONG_COLLECTION.value) for d in dropped):
            reason = Reason.CHUNK_UNAUTHORIZED
        decision = redacted(Stage.CONTEXT, reason, policy_version=version, **details)
    else:
        decision = allow(Stage.CONTEXT, policy_version=version, **details)
    decision.latency_ms = latency
    return ContextResult(safe, decision, dropped, flagged, stale)
