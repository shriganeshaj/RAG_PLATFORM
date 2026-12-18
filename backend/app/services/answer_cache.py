"""Answer cache. DISABLED BY DEFAULT (`ANSWER_CACHE_ENABLED=false`), and not to be enabled lightly.

A cached answer is the most dangerous thing in a RAG cache: it is a finished statement the platform already vouched for, and
it will be returned again without anything being re-checked unless this module re-checks it. So the design is "a hit must
prove it still applies", not "a hit is probably fine":

KEY (everything that could make yesterday's answer wrong today)
    tenant, user, role, permission set, document-scope digest     who is asking, and what they may read
    collection epoch, access epoch                                 the content and the rules, as durable counters
    exact query (case preserved), answer style, document filter    what is being asked
    EVIDENCE FINGERPRINT                                           the ordered, exact text the model is shown
    prompt digest, prompt versions, model, generation config,      what the model is asked and how
    compression version
    quality-gate label                                             the thresholds the answer had to pass (platform + tenant)
    conversation fingerprint                                       "-": this platform answers single-turn questions

STORE only an answer that
    * went through claim verification and validation        grounding.verified, verdict pass/repaired, status "grounded",
                                                              nothing unverified or removed
    * cites real sources                                     non-empty sources, every one among the evidence it was built from
    * passed the quality gate and the output guard           mcp allow, not blocked
    * is a real answer                                        not a refusal / abstention / fallback / "insufficient evidence"
    * was built from a complete, undegraded retrieval        no retrieval fallback, the reranker really scored, retrieval not exhausted
    * was produced for an identified requester under a scope  an AccessScope, every cited document inside it
  Streaming partial output is never a candidate: the store happens at the single point where the final answer exists.

HIT re-validates the entry against the live request before it is used: the binding stored inside the entry must equal the binding
recomputed now (a defence against a key bug, not a substitute for the key); the stored verification flags must still say
"verified"; every cited chunk must be among the evidence retrieved FOR THIS REQUEST (which was authorized afresh) and inside the
caller's document scope. Any mismatch is a miss. Nothing here ever answers from query similarity -- the key is exact.

A hit saves generation and claim extraction/verification/repair. Retrieval, reranking, evidence assembly, evaluation and the quality
gate all still run on every request, so a hit is gated by the CURRENT thresholds on the CURRENT evidence.

WHERE IT APPLIES: the LangGraph workflow (`WORKFLOW_BACKEND=langgraph`). The default linear orchestrator streams its answer and is
not wired to this cache -- enabling the flag there is a no-op (a startup warning says so). Wiring the streaming path needs a replay
of the stored answer as an event stream and is a prerequisite for turning this on in the default deployment.

DATA AT REST: unlike every other category, this one stores the ANSWER TEXT (and its source snippets) in Redis. Redis must therefore be
network-restricted and, outside a single-host dev setup, authenticated and encrypted; nothing here logs a key or an answer.
"""
from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import Any, Optional

from app.core import cache_service as cs
from app.core import cache_versions as cv
from app.core.config import get_settings
from app.core.logger import get_logger
from app.models.schemas import GroundingInfo, SourceAttribution
from app.services.mcp.mcp_service import FALLBACK_MESSAGE

logger = get_logger(__name__)

#: Bump to orphan every stored answer when the entry layout changes.
ANSWER_SCHEMA = 1
_OK_VERDICTS = ("pass", "repaired")
_ATTACHED_VIA = ("graph", "entity", "neighbor")


@dataclass
class CachedAnswer:
    answer: str
    sources: list[SourceAttribution]
    grounding: GroundingInfo


def enabled() -> bool:
    return cs.category_enabled(cs.ANSWER)


# ------------------------------------------------------------------------------------------- fingerprints

def evidence_fingerprint(chunks, evidence) -> str:
    """Digest of exactly what the model was shown: each evidence item's id, location and content, then the chunk behind it,
    in order. Re-ingesting or editing a document changes a chunk's text, which changes this, which changes the key."""
    parts: list[str] = []
    for e in evidence or []:
        parts.append("|".join(str(x) for x in (
            e.evidence_id, e.chunk_id, e.document_id, e.document_name, e.page_number, e.page_end, e.section_path,
            e.caption, hashlib.sha256((e.content or "").encode("utf-8")).hexdigest(),
        )))
    for c in chunks or []:
        parts.append("|".join(str(x) for x in (
            c.chunk_id, c.document_id, getattr(c, "document_name", ""), c.page_number,
            hashlib.sha256((c.display_text or "").encode("utf-8")).hexdigest(),
        )))
    return cs.stable_hash("evidence", *parts)


def _generation_ingredients(settings) -> dict:
    from app.core.llm_client import current_chat_model
    from app.core.versions import compression_version, generation_config_version, prompt_digest

    return {
        "model": current_chat_model(settings),
        "prompt_digest": prompt_digest(),
        "generation_prompt_version": getattr(settings, "generation_prompt_version", ""),
        "claim_verifier_prompt_version": getattr(settings, "claim_verifier_prompt_version", ""),
        "generation_config": generation_config_version(settings),
        "compression": compression_version(settings),
    }


def _gate_label(tenant_id: Optional[str]) -> str:
    try:
        from app.services.mcp import gate_config

        return gate_config.effective(tenant_id).label
    except Exception:  # noqa: BLE001 -- an unreadable gate configuration makes the answer unprovable: no cache
        return ""


class AnswerCache:
    def __init__(self, store=None) -> None:
        self._store = store
        self.rejections: dict[str, int] = {}
        self._lock = threading.Lock()

    @property
    def store(self):
        if self._store is None:
            from app.db.metadata_store import get_metadata_store

            self._store = get_metadata_store()
        return self._store

    # -- binding / key -------------------------------------------------------------------------------------

    def binding(self, state: dict, settings=None) -> Optional[dict]:
        """Everything the key is made of, or None when any ingredient is unavailable (then there is no cache for this
        request). Also embedded in the stored entry, so a hit can be checked against it."""
        settings = settings or get_settings()
        access = state.get("access")
        if access is None or not state.get("collection_id") or not state.get("evidence"):
            return None
        tenant = getattr(access, "tenant_id", None) or cv.DEFAULT_TENANT
        coll_scope, acl_scope = cv.collection_scope(state["collection_id"]), cv.acl_scope(tenant)
        epochs = cv.read_epochs(self.store, [coll_scope, acl_scope])
        gate = _gate_label(tenant)
        if epochs is None or not gate:
            return None
        from app.services.retrieval.retrieval_redis_cache import scope_digest

        permissions = sorted(getattr(p, "value", str(p)) for p in (getattr(access, "permissions", None) or ()))
        return {
            "schema": ANSWER_SCHEMA,
            "tenant": tenant,
            "user": cs.stable_hash("user", getattr(access, "user_id", None) or "-", length=16),
            "role": getattr(getattr(access, "role", None), "value", str(getattr(access, "role", ""))),
            "permissions": cs.stable_hash("perms", *permissions, length=16),
            "scope": scope_digest(getattr(access, "allowed_document_ids", None)),
            "collection": state["collection_id"],
            "collection_epoch": epochs[coll_scope], "acl_epoch": epochs[acl_scope],
            "query": cs.query_fingerprint(state.get("query", "")),
            "answer_style": state.get("answer_style") or "auto",
            "document_id": state.get("document_id") or "-",
            "evidence": evidence_fingerprint(state.get("chunks"), state.get("evidence")),
            "gate": gate,
            "conversation": "-",
            **_generation_ingredients(settings),
        }

    def key_for(self, binding: dict) -> str:
        return cs.get_cache().make_key(cs.ANSWER, "answer", *(f"{k}={binding[k]}" for k in sorted(binding)))

    # -- lookup ---------------------------------------------------------------------------------------------

    def lookup(self, state: dict) -> Optional[CachedAnswer]:
        if not enabled():
            return None
        binding = self.binding(state)
        if binding is None:
            cs.metrics().count(cs.ANSWER, "bypass")
            return None
        allowed = getattr(state.get("access"), "allowed_document_ids", None)
        present = {c.chunk_id for c in state.get("chunks") or []}

        def decode(data, _meta) -> Optional[CachedAnswer]:
            return self._validate(data, binding, present, allowed)

        return cs.get_cache().lookup(cs.ANSWER, self.key_for(binding), decode, ledger_purpose="generation")

    @staticmethod
    def _validate(data: Any, binding: dict, present: set, allowed) -> Optional[CachedAnswer]:
        """A stored answer is used only if it proves it still applies to this request."""
        try:
            if not isinstance(data, dict) or data.get("binding") != binding:
                return None
            answer = data.get("answer")
            if not isinstance(answer, str) or not answer.strip() or answer.strip() == FALLBACK_MESSAGE:
                return None
            grounding = GroundingInfo.model_validate(data["grounding"])
            if not (grounding.verified and grounding.verdict in _OK_VERDICTS and grounding.grounding_status == "grounded"
                    and not grounding.unverified_claims and not grounding.removed_unsupported):
                return None
            sources = [SourceAttribution.model_validate(s) for s in data["sources"]]
            if not sources:
                return None
            for s in sources:
                # Every citation must point at evidence retrieved for THIS request, inside THIS caller's scope.
                if s.chunk_id not in present or (allowed is not None and s.document_id not in allowed):
                    return None
            return CachedAnswer(answer=answer, sources=sources, grounding=grounding)
        except Exception:  # noqa: BLE001 -- anything malformed is a miss
            return None

    # -- store ----------------------------------------------------------------------------------------------

    def eligibility(self, state: dict, final_answer: str) -> tuple[bool, str]:
        """(ok, reason). The reason names the FIRST failed condition, so rejections are countable and explainable."""
        grounding: Optional[GroundingInfo] = state.get("grounding")
        decision = state.get("mcp_decision")
        sources = state.get("final_sources") or state.get("sources") or []
        chunks = state.get("chunks") or []
        checks = [
            ("answer_cache_hit", not state.get("answer_cache_hit")),
            ("no_identified_scope", state.get("access") is not None),
            ("grounded_pipeline_off", bool(state.get("grounded_pipeline_enabled"))),
            ("no_grounding", grounding is not None),
            ("not_verified", bool(grounding and grounding.verified)),
            ("verdict", bool(grounding and grounding.verdict in _OK_VERDICTS)),
            ("not_grounded", bool(grounding and grounding.grounding_status == "grounded")),
            ("unverified_claims", bool(grounding and not grounding.unverified_claims and not grounding.removed_unsupported)),
            ("failure_reason", bool(grounding and not grounding.failure_reason)),
            ("gate_not_allowed", bool(decision is not None and decision.allow)),
            ("blocked", not state.get("blocked")),
            ("empty_answer", bool((final_answer or "").strip())),
            ("refusal_or_fallback", (final_answer or "").strip() != FALLBACK_MESSAGE and not state.get("no_answer_reason")),
            ("no_sources", bool(sources)),
            ("retrieval_degraded", not state.get("retrieval_fallbacks")),
            ("retrieval_exhausted", not state.get("retrieval_exhausted")),
            ("rerank_unscored", (not state.get("rerank_enabled")) or any(c.relevance is not None for c in chunks)),
        ]
        for name, ok in checks:
            if not ok:
                return False, name
        present = {c.chunk_id for c in chunks}
        allowed = getattr(state.get("access"), "allowed_document_ids", None)
        for s in sources:
            if s.chunk_id not in present:
                return False, "source_not_in_evidence"
            if allowed is not None and s.document_id not in allowed:
                return False, "source_outside_scope"
        return True, "ok"

    def store_answer(self, state: dict, final_answer: str) -> bool:
        if not enabled():
            return False
        ok, reason = self.eligibility(state, final_answer)
        if not ok:
            with self._lock:
                self.rejections[reason] = self.rejections.get(reason, 0) + 1
            cs.metrics().count(cs.ANSWER, "write_skipped")
            return False
        binding = self.binding(state)
        if binding is None:
            cs.metrics().count(cs.ANSWER, "bypass")
            return False
        sources = state.get("final_sources") or state.get("sources") or []
        data = {
            "binding": binding, "answer": final_answer,
            "sources": [s.model_dump(mode="json") for s in sources],
            # Without `evidence`: that is document text, and a hit re-attaches the CURRENT evidence of the request (whose
            # fingerprint is in the key) rather than replaying a stored copy.
            "grounding": state["grounding"].model_dump(mode="json", exclude={"evidence"}),
        }
        return cs.get_cache().store(
            cs.ANSWER, self.key_for(binding), data, {"ms": float(sum(
                v for k, v in (state.get("latency") or {}).items()
                if k.startswith(("generation", "claim", "answer_repair", "citation")) and isinstance(v, (int, float))
            )), "calls": 0},
        )


_answer_cache: Optional[AnswerCache] = None


def get_answer_cache() -> AnswerCache:
    global _answer_cache
    if _answer_cache is None:
        _answer_cache = AnswerCache()
    return _answer_cache


def reset_for_tests() -> None:
    global _answer_cache
    _answer_cache = None
