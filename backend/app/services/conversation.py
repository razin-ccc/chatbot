import logging
from typing import Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import NotFoundError
from schemas.models import Conversation

logger = logging.getLogger(__name__)

MAX_PAGE_LIMIT = 100


def _clamp_limit(limit: Optional[int]) -> int:
    if limit is None or limit <= 0:
        return 50
    return min(limit, MAX_PAGE_LIMIT)


async def create_conversation(
    db: AsyncSession, user_id: UUID, title: str = "New Conversation"
) -> Conversation:
    conversation = Conversation(user_id=user_id, title=title)
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def list_user_conversations(
    db: AsyncSession, user_id: UUID, limit: Optional[int] = 50, offset: int = 0
) -> list[Conversation]:
    limit = _clamp_limit(limit)
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all())


async def count_user_conversations(db: AsyncSession, user_id: UUID) -> int:
    result = await db.execute(
        select(func.count()).select_from(Conversation).where(
            Conversation.user_id == user_id
        )
    )
    return int(result.scalar_one())


async def delete_conversation(
    db: AsyncSession,
    conversation_id: UUID,
    user_id: UUID,
    vector_store=None,
) -> None:
    """Delete a conversation, its messages, documents, and vector chunks."""
    conversation = await get_user_conversation(db, conversation_id, user_id)

    # Remove vector chunks before the document rows are cascade-deleted.
    from services.documents import list_conversation_documents

    documents = await list_conversation_documents(db, user_id, conversation_id)
    if vector_store is not None:
        for doc in documents:
            try:
                await vector_store.delete_document(
                    user_id=user_id, document_id=doc.id
                )
            except Exception:
                # Log and continue; Postgres cleanup is the source of truth.
                logger.exception(
                    "Failed to delete vector chunks for document %s", doc.id
                )

    await db.delete(conversation)
    await db.commit()


async def get_user_conversation(
    db: AsyncSession, conversation_id: UUID, user_id: UUID
) -> Conversation:
    result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
    )
    conversation = result.scalar_one_or_none()
    if conversation is None:
        raise NotFoundError("Conversation not found")
    return conversation
