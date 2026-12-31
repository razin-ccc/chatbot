from typing import Optional
from uuid import UUID

from core.database import SessionLocal
from core.logging import logger
from schemas.chat import MessageParam
from services.context_budget import compact_history
from services.gemini import Gemini
from services.memory import RedisMemoryService
from services.message import save_turn as save_postgres_turn


async def persist_turn(
    *,
    memory_service: RedisMemoryService,
    gemini: Gemini,
    user_id: UUID,
    conversation_id: UUID,
    user_message: str,
    model_response: str,
    prepared_messages: list[MessageParam],
    context_summary: Optional[str] = None,
) -> None:
    if not model_response:
        return

    new_history = [
        *prepared_messages,
        MessageParam(role="user", content=user_message),
        MessageParam(role="model", content=model_response),
    ]
    compacted = await compact_history(
        gemini=gemini,
        history=new_history,
        summary=context_summary,
        prompt="",
    )

    # Postgres is the durable source of truth; write it first. Redis is a hot
    # cache and is updated best-effort afterward so the two stores cannot
    # diverge silently (a Redis failure never loses the durable record).
    postgres_saved = False
    async with SessionLocal() as db:
        postgres_saved = await save_postgres_turn(
            db,
            conversation_id,
            user_id,
            user_message,
            model_response,
        )

    if not postgres_saved:
        logger.warning(
            "Turn failed to persist in Postgres for conversation %s; skipping Redis cache update",
            conversation_id,
        )
        return

    redis_saved = await memory_service.set_conversation_state(
        user_id=user_id,
        conversation_id=conversation_id,
        messages=compacted.messages,
        summary=compacted.summary,
    )

    if redis_saved:
        logger.info(f"Saved turn for user {user_id}, conversation {conversation_id}")
    else:
        logger.warning(
            "Turn saved to Postgres but failed to update Redis context for conversation %s. "
            "The next read rehydrates from Postgres.",
            conversation_id,
        )
