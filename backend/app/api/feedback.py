"""
Feedback submission (§10).

The point of carrying `request_id` and `trace_id` on the submission is that a
thumbs-down becomes actionable: the dashboard can walk feedback → request →
trace_id → the Langfuse trace of the exact generation the user disliked, without
this layer storing the answer itself.

`trace_id` is accepted from the client because that is who knows which answer is
being rated — it comes straight back from the chat response.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import get_metadata_store_dep, get_observability_service_dep
from app.auth.authorization import Identity, can_manage_job
from app.auth.deps import authorize_collection, get_identity
from app.auth.rbac import Permission
from app.core.logger import get_logger
from app.db.metadata_store import MetadataStore
from app.services.observability.observability_service import ObservabilityService
from app.telemetry.tracker import get_tracker

router = APIRouter(prefix="/api", tags=["feedback"])
logger = get_logger(__name__)


class FeedbackRequest(BaseModel):
    # -1 / +1 for thumbs, or 1-5 for a scale. Anything > 0 counts as positive.
    rating: int = Field(ge=-5, le=5)
    feedback: str = Field(default="", max_length=2000)
    # Both optional: feedback on something other than a chat answer (a general
    # comment) is still worth capturing, just without a trace to link to.
    request_id: Optional[str] = Field(default=None, max_length=64)
    trace_id: Optional[str] = Field(default=None, max_length=64)


class FeedbackResponse(BaseModel):
    feedback_id: str
    recorded: bool


@router.post("/feedback", response_model=FeedbackResponse, status_code=201)
def submit_feedback(
    payload: FeedbackRequest,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    # get_identity, not the optional user: an anonymous caller is refused when
    # authentication is on, so feedback cannot be written (and analytics
    # polluted) by someone with no account.
    identity: Identity = Depends(get_identity),
) -> FeedbackResponse:
    if payload.trace_id:
        _require_own_trace(payload.trace_id, identity, store, observability)
    feedback_id = get_tracker().track_feedback(
        rating=payload.rating,
        feedback=payload.feedback,
        request_id=payload.request_id,
        trace_id=payload.trace_id,
        user_id=identity.user_id,
        session_id=getattr(request.state, "session_id", None),
    )
    # `recorded` is honest about the write being asynchronous: the submission was
    # accepted and queued, and a telemetry outage would drop it rather than
    # failing the user's request.
    return FeedbackResponse(feedback_id=feedback_id, recorded=True)


def _require_own_trace(
    trace_id: str, identity: Identity, store: MetadataStore, observability: ObservabilityService,
) -> None:
    """`trace_id` comes from the client, so it must be checked like any other id.

    A rating is attached to a trace, and the dashboard walks from the rating to
    that trace's question and answer. Accepting any id would let a caller steer
    their feedback onto another tenant's (or another user's) answers. The trace
    must be in a knowledge base the caller can read and be theirs - or the
    caller a manager. A trace that does not exist yet/anymore is let through:
    there is nothing to protect, and a general comment is legitimate feedback.
    """
    collection_id = observability.collection_of(trace_id)
    if collection_id is None:
        return
    try:
        authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
    except HTTPException:
        raise HTTPException(status_code=404, detail="Trace not found") from None
    if not can_manage_job(identity, observability.owner_of(trace_id)):
        raise HTTPException(status_code=404, detail="Trace not found")
