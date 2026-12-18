from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from app.api.deps import get_metadata_store_dep, get_observability_service_dep
from app.auth.authorization import AuthorizationService, Identity
from app.api.scoping import readable_collection_ids
from app.auth.deps import (
    OPS_ROLES,
    _admin_token_matches,
    _machine_identity,
    authorize_collection,
    get_current_user_optional,
    refuse_anonymous,
    require_ops_access,
    tenant_scope,
)
from app.auth.rbac import Permission
from app.db.metadata_store import MetadataStore
from app.models.schemas import Trace
from app.services.observability.observability_service import ObservabilityService

router = APIRouter(prefix="/api/traces", tags=["traces"])


#: Short descriptive labels that name WHICH strategy ran, never what was asked or retrieved.
#: Everything else that is a string (prompt, answer, chunk ids, filters) stays out.
SAFE_SPAN_LABELS = frozenset({
    "strategy", "query_class", "task_type", "retrieval_strategy", "planner", "embedding_version",
    "retrieval_version", "status",
    # Guardrail spans: what was decided and why, by code. Never what was judged.
    "action", "reason", "stage", "policy_version",
})


def _numbers_only(span):
    """A span with only its numeric/boolean data (timings, counts) and a few strategy labels,
    never the prompt, the retrieved passages or the answer text a span also carries."""
    kept = {
        k: v for k, v in (span.data or {}).items()
        if (isinstance(v, (int, float, bool)) and not isinstance(v, str))
        or (k in SAFE_SPAN_LABELS and isinstance(v, str) and len(v) <= 64)
    }
    return span.model_copy(update={"data": kept})


def redact_trace(trace: Trace, *, keep_text: bool) -> Trace:
    """A copy of `trace` without prompts or retrieved text.

    Spans keep their timings and counts. `keep_text` leaves the question and the
    answer in place for the person who asked them; everyone else gets neither, since
    the answer can quote a document they were not granted."""
    update = {"spans": {name: _numbers_only(span) for name, span in trace.spans.items()}}
    if not keep_text:
        # The pinned document's id and the asker's id are as revealing as the text:
        # the first is what a restricted document is addressed by.
        update.update({"query": "", "answer": None, "document_id": None, "user_id": None, "versions": {}})
    return trace.model_copy(update=update)


def _restricted_for(identity: Identity, collection_id: str, store: MetadataStore) -> bool:
    """True when the collection holds documents this caller may NOT read."""
    if tenant_scope(identity) is None:
        return False  # platform operator or the machine token: sees everything
    return AuthorizationService(metadata_store=store).allowed_document_ids(
        identity, collection_id, Permission.DOCUMENT_READ,
    ) is not None


@router.get("", response_model=list[Trace])
def list_traces(
    limit: int = Query(default=50, ge=1, le=500),
    collection_id: Optional[str] = None,
    observability: ObservabilityService = Depends(get_observability_service_dep),
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(require_ops_access),
) -> list[Trace]:
    """Traces carry the user's question and the generated answer, so they are
    confined in the query itself to the knowledge bases the caller may READ - not
    merely the caller's tenant, or a manager would read the questions and
    answers of a private knowledge base they have no access to. In a knowledge base
    with restricted documents, other people's traces are returned without their
    prompts and answer text, which can quote what the caller was not granted."""
    if collection_id:
        authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
        traces = observability.list_traces(limit=limit, collection_id=collection_id)
    else:
        traces = observability.list_traces(
            limit=limit, collection_ids=readable_collection_ids(store, identity),
        )
    restricted: dict[str, bool] = {}
    out: list[Trace] = []
    for trace in traces:
        if trace.collection_id not in restricted:
            restricted[trace.collection_id] = _restricted_for(identity, trace.collection_id, store)
        if restricted[trace.collection_id] and trace.user_id != identity.user_id:
            out.append(redact_trace(trace, keep_text=False))
        else:
            out.append(trace)
    return out


def _trace_reader(
    x_admin_token: Optional[str] = Header(default=None),
    user=Depends(get_current_user_optional),
) -> Identity:
    """Who is reading a single trace: operators (manager and above, or the machine
    token) for their tenant, and ANY signed-in user for the traces of their own
    questions. The latter is what lets the chat screen show the quality-gate verdict
    of an answer after it streamed, and an async summary arrive, for an ordinary
    `user`/`viewer` account (see get_trace)."""
    if _admin_token_matches(x_admin_token):
        return _machine_identity()
    if user is None:
        refuse_anonymous()
        return Identity.anonymous(_open_tenant())
    return Identity.from_user(user)


def _open_tenant() -> str:
    from app.core.config import get_settings

    return get_settings().default_tenant_id


@router.get("/{trace_id}", response_model=Trace)
def get_trace(
    trace_id: str,
    observability: ObservabilityService = Depends(get_observability_service_dep),
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(_trace_reader),
) -> Trace:
    trace = observability.get_trace(trace_id)
    if not trace:
        raise HTTPException(status_code=404, detail="Trace not found")

    is_ops = identity.user_id is None or identity.role in OPS_ROLES
    is_owner = identity.user_id is not None and trace.user_id == identity.user_id
    if not is_ops:
        # An ordinary account sees only the trace of its own question, and only the
        # verdict, answer and timings - never the prompt or the retrieved passages.
        # Anyone else's is "not found": confirming it exists is itself a disclosure.
        if not is_owner:
            raise HTTPException(status_code=404, detail="Trace not found")
        try:
            authorize_collection(identity, trace.collection_id, Permission.KNOWLEDGE_BASE_READ, store=store)
        except HTTPException:
            raise HTTPException(status_code=404, detail="Trace not found") from None
        return redact_trace(trace, keep_text=True)

    if tenant_scope(identity) is not None:
        try:
            authorize_collection(
                identity, trace.collection_id, Permission.DOCUMENT_READ, store=store,
            )
        except HTTPException:
            raise HTTPException(status_code=404, detail="Trace not found") from None
        if not is_owner and _restricted_for(identity, trace.collection_id, store):
            return redact_trace(trace, keep_text=False)
    return trace
