from typing import Optional
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from schemas.chat import MessageParam
from schemas.models import Conversation, Message
from services.conversation import get_user_conversation


async def list_messages(
    db: AsyncSession,
    conversation_id: UUID,
    user_id: UUID,
    *,
    limit: Optional[int] = None,
    offset: int = 0,
) -> list[Message]:
    await get_user_conversation(db, conversation_id, user_id)

    stmt = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc())
        .offset(offset)
    )
    if limit is not None:
        stmt = stmt.limit(limit)

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_history(
    db: AsyncSession, conversation_id: UUID, user_id: UUID
) -> list[MessageParam]:
    rows = await list_messages(db, conversation_id, user_id)
    return [
        MessageParam(role=row.role, content=row.content, timestamp=row.created_at)
        for row in rows
    ]


async def save_turn(
    db: AsyncSession,
    conversation_id: UUID,
    user_id: UUID,
    user_message: str,
    model_response: str,
    *,
    context_summary: Optional[str] = None,
    retained_count: Optional[int] = None,
) -> bool:
    """Persist user/model messages and summary metadata in a single Postgres transaction."""
    try:
        db.add(
            Message(
                conversation_id=conversation_id,
                role="user",
                content=user_message,
            )
        )
        db.add(
            Message(
                conversation_id=conversation_id,
                role="model",
                content=model_response,
            )
        )
        await db.flush()

        if retained_count is not None or context_summary is not None:
            total_result = await db.execute(
                select(func.count(Message.id)).where(
                    Message.conversation_id == conversation_id
                )
            )
            total_messages = int(total_result.scalar_one() or 0)
            summarized_count = (
                max(0, total_messages - retained_count)
                if retained_count is not None
                else 0
            )
            await db.execute(
                update(Conversation)
                .where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                )
                .values(
                    context_summary=context_summary,
                    summarized_count=summarized_count,
                )
            )

        await db.commit()
        return True
    except Exception:
        await db.rollback()
        return False
