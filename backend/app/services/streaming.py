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

    # Persist to Postgres (source of truth) before updating Redis cache.
    async with SessionLocal() as db:
        postgres_saved = await save_postgres_turn(
            db,
            conversation_id,
            user_id,
            user_message,
            model_response,
            context_summary=compacted.summary,
            retained_count=len(compacted.messages),
        )

    if not postgres_saved:
        logger.error(
            "Failed to persist turn to Postgres for conversation %s; leaving Redis unchanged",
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
        logger.info("Saved turn for user %s, conversation %s", user_id, conversation_id)
    else:
        logger.warning(
            "Turn saved to Postgres but Redis cache update failed for conversation %s; invalidating cache",
            conversation_id,
        )
        await memory_service.invalidate_conversation_state(user_id, conversation_id)
