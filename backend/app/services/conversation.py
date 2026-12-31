import os
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import getSettings
from core.errors import NotFoundError
from schemas.models import Conversation, Document
from services.memory import RedisMemoryService
from services.vector_store import VectorStoreService


async def create_conversation(
    db: AsyncSession, user_id: UUID, title: str = "New Conversation"
) -> Conversation:
    conversation = Conversation(user_id=user_id, title=title)
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def list_user_conversations(
    db: AsyncSession,
    user_id: UUID,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[Conversation]:
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(result.scalars().all())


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


async def rename_user_conversation(
    db: AsyncSession,
    conversation_id: UUID,
    user_id: UUID,
    title: str,
) -> Conversation:
    conversation = await get_user_conversation(db, conversation_id, user_id)
    conversation.title = title
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def delete_user_conversation(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    user_id: UUID,
    vector_store: VectorStoreService,
    memory_service: Optional[RedisMemoryService] = None,
) -> None:
    conversation = await get_user_conversation(db, conversation_id, user_id)

    docs_result = await db.execute(
        select(Document).where(
            Document.conversation_id == conversation_id,
            Document.user_id == user_id,
        )
    )
    docs = list(docs_result.scalars().all())

    for doc in docs:
        await vector_store.delete_document(user_id=user_id, document_id=doc.id)

    staging_dir = getSettings().DOCUMENT_STAGING_DIR
    staged_paths = []
    for doc in docs:
        ext = f".{doc.filename.rsplit('.', 1)[-1].lower()}" if "." in doc.filename else ""
        staged_paths.append(os.path.join(staging_dir, f"{doc.id}{ext}"))

    await db.delete(conversation)
    await db.commit()

    for staged_path in staged_paths:
        if os.path.exists(staged_path):
            os.remove(staged_path)

    if memory_service is not None:
        await memory_service.invalidate_conversation_state(user_id, conversation_id)
