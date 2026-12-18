"""
Saved chat history for the signed-in user.

Every route needs a signed-in account (401 otherwise) and only ever sees that
account's own conversations. There is deliberately no admin override: an
administrator can manage accounts and documents, not read other people's chats.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, get_db
from app.auth.models import User
from app.db import conversations as store

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


class ConversationCreate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=store.MAX_TITLE * 2)
    collection_id: str = Field(default="", max_length=64)
    document_id: str = Field(default="", max_length=64)
    messages: list[dict[str, Any]] = Field(default_factory=list)


class ConversationUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=store.MAX_TITLE * 2)
    collection_id: Optional[str] = Field(default=None, max_length=64)
    document_id: Optional[str] = Field(default=None, max_length=64)
    messages: Optional[list[dict[str, Any]]] = None


def _raise(exc: store.ConversationError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("")
def list_conversations(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return store.list_conversations(db, user.user_id, limit, offset)


@router.post("", status_code=201)
def create_conversation(
    payload: ConversationCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return store.create_conversation(
            db, user.user_id, user.tenant_id, payload.title, payload.collection_id,
            payload.document_id, payload.messages,
        )
    except store.ConversationError as exc:
        raise _raise(exc) from None


@router.get("/{conversation_id}")
def get_conversation(
    conversation_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return store.get_conversation(db, user.user_id, conversation_id)
    except store.ConversationError as exc:
        raise _raise(exc) from None


@router.put("/{conversation_id}")
def update_conversation(
    conversation_id: str, payload: ConversationUpdate, db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return store.update_conversation(
            db, user.user_id, conversation_id, payload.title, payload.collection_id,
            payload.document_id, payload.messages,
        )
    except store.ConversationError as exc:
        raise _raise(exc) from None


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
) -> Response:
    try:
        store.delete_conversation(db, user.user_id, conversation_id)
    except store.ConversationError as exc:
        raise _raise(exc) from None
    return Response(status_code=204)
