"""
Saved conversations: a user's chat history, kept on the server so it survives a
page refresh, a new tab, another device and a sign-out/sign-in.

One row per conversation, with the messages held as a JSON document. A
conversation is only ever read and written as a whole by its owner, so a separate
messages table would add joins and nothing else.

Privacy: a conversation belongs to exactly one account and every query filters on
that account IN SQL. Administrators get no read access to other people's chats —
nothing in the admin API touches this table.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import DateTime, Index, Integer, String, Text, delete, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.auth.models import utcnow
from app.db.sql import Base

#: Most conversations one account may keep, and the most a single conversation
#: may hold. Both stop one account from filling the database.
MAX_CONVERSATIONS_PER_USER = 1000
MAX_MESSAGES = 400
MAX_MESSAGES_BYTES = 2_000_000
MAX_TITLE = 200


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    title: Mapped[str] = mapped_column(String(MAX_TITLE), nullable=False, default="New chat")
    collection_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    document_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    messages: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    __table_args__ = (Index("ix_conversations_user_updated", "user_id", "updated_at"),)


class ConversationError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def new_conversation_id() -> str:
    return f"conv_{uuid.uuid4().hex[:16]}"


def _clean_title(title: Optional[str], fallback: str = "New chat") -> str:
    cleaned = " ".join((title or "").split())[:MAX_TITLE]
    return cleaned or fallback


def _encode_messages(messages: list[dict[str, Any]]) -> str:
    """Validate and serialize a message list. Raises ConversationError (413 when
    too large, 422 when malformed)."""
    if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
        raise ConversationError("messages must be a list of objects.", 422)
    if len(messages) > MAX_MESSAGES:
        raise ConversationError(f"A conversation may hold at most {MAX_MESSAGES} messages.", 413)
    for message in messages:
        if message.get("role") not in ("user", "bot"):
            raise ConversationError("Every message needs role 'user' or 'bot'.", 422)
    try:
        blob = json.dumps(messages, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        raise ConversationError("messages must be JSON-serializable.", 422) from None
    if len(blob.encode("utf-8")) > MAX_MESSAGES_BYTES:
        raise ConversationError("This conversation is too large to save. Start a new chat.", 413)
    return blob


def _summary(row: Conversation) -> dict[str, Any]:
    return {
        "id": row.id, "title": row.title, "collection_id": row.collection_id,
        "document_id": row.document_id, "message_count": row.message_count,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _full(row: Conversation) -> dict[str, Any]:
    try:
        messages = json.loads(row.messages or "[]")
    except ValueError:
        messages = []
    return {**_summary(row), "messages": messages}


def _owned(db: Session, user_id: str, conversation_id: str) -> Optional[Conversation]:
    # Filtering on the owner in SQL: another account's id is indistinguishable from
    # an id that does not exist.
    return db.scalar(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id)
    )


def list_conversations(db: Session, user_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    total = int(db.scalar(select(func.count(Conversation.id)).where(Conversation.user_id == user_id)) or 0)
    rows = db.scalars(
        select(Conversation).where(Conversation.user_id == user_id)
        .order_by(Conversation.updated_at.desc()).limit(limit).offset(offset)
    ).all()
    return {"conversations": [_summary(r) for r in rows], "total": total, "limit": limit, "offset": offset}


def create_conversation(
    db: Session, user_id: str, tenant_id: str, title: Optional[str] = None, collection_id: str = "",
    document_id: str = "", messages: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    count = int(db.scalar(select(func.count(Conversation.id)).where(Conversation.user_id == user_id)) or 0)
    if count >= MAX_CONVERSATIONS_PER_USER:
        raise ConversationError("You have reached the saved-conversation limit. Delete some to save more.", 409)
    blob = _encode_messages(messages or [])
    now = utcnow()
    row = Conversation(
        id=new_conversation_id(), user_id=user_id, tenant_id=tenant_id or "default",
        title=_clean_title(title), collection_id=collection_id or "", document_id=document_id or "",
        messages=blob, message_count=len(messages or []), created_at=now, updated_at=now,
    )
    db.add(row)
    db.commit()
    return _full(row)


def get_conversation(db: Session, user_id: str, conversation_id: str) -> dict[str, Any]:
    row = _owned(db, user_id, conversation_id)
    if row is None:
        raise ConversationError("Conversation not found.", 404)
    return _full(row)


def update_conversation(
    db: Session, user_id: str, conversation_id: str, title: Optional[str] = None,
    collection_id: Optional[str] = None, document_id: Optional[str] = None,
    messages: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    row = _owned(db, user_id, conversation_id)
    if row is None:
        raise ConversationError("Conversation not found.", 404)
    if title is not None:
        row.title = _clean_title(title, row.title)
    if collection_id is not None:
        row.collection_id = collection_id
    if document_id is not None:
        row.document_id = document_id
    if messages is not None:
        row.messages = _encode_messages(messages)
        row.message_count = len(messages)
    row.updated_at = utcnow()
    db.commit()
    return _full(row)


def delete_conversation(db: Session, user_id: str, conversation_id: str) -> None:
    result = db.execute(
        delete(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id)
    )
    db.commit()
    if not result.rowcount:
        raise ConversationError("Conversation not found.", 404)
