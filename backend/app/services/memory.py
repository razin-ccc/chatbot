from typing import TYPE_CHECKING, Optional, Tuple
from uuid import UUID

import redis.asyncio as redis

from core.config import getSettings
from core.logging import logger
from schemas.chat import MessageParam

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from services.gemini import Gemini

_CONSUME_RATE_LIMIT_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
elseif redis.call('TTL', KEYS[1]) < 0 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return current
"""

DOC_QUEUE_KEY = "doc_ingest:queue"
DOC_PROCESSING_KEY = "doc_ingest:processing"


class RedisMemoryService:
    def __init__(self):
        settings = getSettings()
        self.redis_client = redis.from_url(settings.REDIS_URL, decode_responses=True)
        self.conversation_ttl = 86400

    def _history_key(self, user_id: UUID, conversation_id: UUID) -> str:
        return f"chat:user:{user_id}:conversation:{conversation_id}"

    def _summary_key(self, user_id: UUID, conversation_id: UUID) -> str:
        return f"chat:user:{user_id}:conversation:{conversation_id}:summary"

    def _rate_limit_key(self, user_id: str | UUID, action: str) -> str:
        return f"rate_limit:{action}:{user_id}"

    async def try_acquire_rate_limit(
        self, user_id: str | UUID, action: str, limit_seconds: int = 3600
    ) -> bool:
        """
        Atomically reserve a single-shot rate-limit slot (SET NX).
        Returns True when the slot was acquired; False when the user is already limited.
        """
        key = self._rate_limit_key(user_id, action)
        try:
            result = await self.redis_client.set(key, "1", ex=limit_seconds, nx=True)
            return bool(result)
        except Exception as e:
            logger.exception(
                "Failed to acquire rate limit for %s user %s: %s", action, user_id, e
            )
            return False

    async def release_rate_limit(self, user_id: str | UUID, action: str) -> None:
        """Release a rate-limit key."""
        key = self._rate_limit_key(user_id, action)
        try:
            await self.redis_client.delete(key)
        except Exception as e:
            logger.exception(
                "Failed to release rate limit for %s user %s: %s", action, user_id, e
            )

    async def check_rate_limit_quota(
        self, key_id: str | UUID, action: str, max_attempts: int
    ) -> bool:
        """Return True if current counter is below max_attempts."""
        key = self._rate_limit_key(key_id, action)
        try:
            raw = await self.redis_client.get(key)
            if raw is None:
                return True
            return int(raw) < max_attempts
        except Exception as e:
            logger.exception(
                "Failed to check rate limit quota for %s key %s: %s", action, key_id, e
            )
            return False

    async def increment_rate_limit_counter(
        self, key_id: str | UUID, action: str, window_seconds: int
    ) -> int:
        """Atomically increment a fixed-window rate limit counter and return the new count."""
        key = self._rate_limit_key(key_id, action)
        try:
            count = await self.redis_client.eval(
                _CONSUME_RATE_LIMIT_LUA, 1, key, str(window_seconds)
            )
            return int(count)
        except Exception as e:
            logger.exception(
                "Failed to increment rate limit for %s key %s: %s", action, key_id, e
            )
            return 0

    async def consume_rate_limit_quota(
        self,
        key_id: str | UUID,
        action: str,
        max_attempts: int,
        window_seconds: int,
    ) -> bool:
        """Atomically consume one slot from a windowed counter. Returns True if allowed."""
        key = self._rate_limit_key(key_id, action)
        try:
            count = await self.redis_client.eval(
                _CONSUME_RATE_LIMIT_LUA, 1, key, str(window_seconds)
            )
            return int(count) <= max_attempts
        except Exception as e:
            logger.exception(
                "Failed to consume rate limit quota for %s key %s: %s",
                action,
                key_id,
                e,
            )
            return False

    async def get_rate_limit_ttl(
        self, user_id: str | UUID, action: str
    ) -> Optional[int]:
        """Return remaining cooldown seconds, or None when not rate limited."""
        key = self._rate_limit_key(user_id, action)
        try:
            ttl = await self.redis_client.ttl(key)
            return ttl if ttl > 0 else None
        except Exception as e:
            logger.exception(
                "Failed to read rate limit TTL for %s user %s: %s", action, user_id, e
            )
            return None

    async def acquire_lock(
        self, resource: str, owner_token: str, ttl_seconds: int = 30
    ) -> bool:
        """Acquire a short-lived distributed lock using SET NX EX."""
        key = f"lock:{resource}"
        try:
            return bool(
                await self.redis_client.set(key, owner_token, ex=ttl_seconds, nx=True)
            )
        except Exception as e:
            logger.exception("Failed to acquire lock %s: %s", resource, e)
            return False

    async def has_lock(self, resource: str) -> bool:
        """Check whether a distributed lock currently exists."""
        try:
            return bool(await self.redis_client.exists(f"lock:{resource}"))
        except Exception as e:
            logger.exception("Failed to inspect lock %s: %s", resource, e)
            return False

    async def release_lock(self, resource: str, owner_token: str) -> None:
        """Release a distributed lock only if owned by owner_token."""
        script = (
            "if redis.call('GET', KEYS[1]) == ARGV[1] then "
            "return redis.call('DEL', KEYS[1]) else return 0 end"
        )
        try:
            await self.redis_client.eval(script, 1, f"lock:{resource}", owner_token)
        except Exception as e:
            logger.exception("Failed to release lock %s: %s", resource, e)

    async def enqueue_document_job(self, payload: str) -> None:
        """Push a serialized document ingestion job to the Redis queue."""
        await self.redis_client.lpush(DOC_QUEUE_KEY, payload)

    async def pop_document_job(self, timeout: int = 1) -> Optional[str]:
        """Atomically move one job from queue to processing list."""
        return await self.redis_client.blmove(
            DOC_QUEUE_KEY, DOC_PROCESSING_KEY, timeout, "RIGHT", "LEFT"
        )

    async def ack_document_job(self, payload: str) -> None:
        """Remove a completed or failed job from the processing list."""
        await self.redis_client.lrem(DOC_PROCESSING_KEY, 1, payload)

    async def recover_processing_document_jobs(self) -> list[str]:
        """Re-queue any jobs left in processing after an ungraceful shutdown."""
        recovered: list[str] = []
        while True:
            item = await self.redis_client.lmove(
                DOC_PROCESSING_KEY, DOC_QUEUE_KEY, "RIGHT", "LEFT"
            )
            if item is None:
                break
            recovered.append(item)
        return recovered

    async def get_history(
        self, user_id: UUID, conversation_id: UUID
    ) -> list[MessageParam]:
        """Fetches conversation message history from Redis."""
        key = self._history_key(user_id, conversation_id)

        try:
            raw_messages = await self.redis_client.lrange(key, 0, -1)
            return [MessageParam.model_validate_json(msg) for msg in raw_messages]
        except Exception as e:
            logger.exception(
                "Failed to fetch history for %s: %s", conversation_id, e
            )
            return []

    async def get_summary(self, user_id: UUID, conversation_id: UUID) -> Optional[str]:
        key = self._summary_key(user_id, conversation_id)
        try:
            return await self.redis_client.get(key)
        except Exception as e:
            logger.exception(
                "Failed to fetch summary for %s: %s", conversation_id, e
            )
            return None

    async def invalidate_conversation_state(
        self, user_id: UUID, conversation_id: UUID
    ) -> None:
        """Delete cached history and summary keys so next read rehydrates from Postgres."""
        try:
            await self.redis_client.delete(
                self._history_key(user_id, conversation_id),
                self._summary_key(user_id, conversation_id),
            )
        except Exception as e:
            logger.exception(
                "Failed to invalidate Redis state for %s: %s", conversation_id, e
            )

    async def set_conversation_state(
        self,
        user_id: UUID,
        conversation_id: UUID,
        messages: list[MessageParam],
        summary: Optional[str],
    ) -> bool:
        """Atomically write compacted history and summary to Redis via a transaction pipeline."""
        history_key = self._history_key(user_id, conversation_id)
        summary_key = self._summary_key(user_id, conversation_id)
        try:
            async with self.redis_client.pipeline(transaction=True) as pipe:
                pipe.delete(history_key)
                if messages:
                    pipe.rpush(
                        history_key,
                        *[
                            message.model_dump_json(by_alias=True)
                            for message in messages
                        ],
                    )
                    pipe.expire(history_key, self.conversation_ttl)

                if summary:
                    pipe.set(summary_key, summary, ex=self.conversation_ttl)
                else:
                    pipe.delete(summary_key)

                await pipe.execute()
            return True
        except Exception as e:
            logger.exception(
                "Failed to set conversation state for %s: %s", conversation_id, e
            )
            return False

    async def get_conversation_state(
        self,
        user_id: UUID,
        conversation_id: UUID,
        db: Optional["AsyncSession"] = None,
        gemini: Optional["Gemini"] = None,
    ) -> Tuple[list[MessageParam], Optional[str]]:
        """
        Fetch the current conversation working set from Redis.
        Hydrates deterministically from Postgres (messages + persisted summary) when cold.
        """
        history = await self.get_history(
            user_id=user_id, conversation_id=conversation_id
        )
        summary = await self.get_summary(user_id, conversation_id)

        if not history and db is not None:
            from services.conversation import get_user_conversation
            from services.message import get_history as get_postgres_history

            conversation = await get_user_conversation(db, conversation_id, user_id)
            all_history = await get_postgres_history(db, conversation_id, user_id)
            persisted_summary = conversation.context_summary
            summarized_count = conversation.summarized_count or 0

            if 0 < summarized_count <= len(all_history):
                unsummarized = all_history[summarized_count:]
                await self.set_conversation_state(
                    user_id,
                    conversation_id,
                    unsummarized,
                    persisted_summary,
                )
                return unsummarized, persisted_summary

            if all_history and gemini is not None:
                from services.context_budget import compact_history

                compacted = await compact_history(
                    gemini=gemini,
                    history=all_history,
                    summary=persisted_summary or summary,
                    prompt="",
                )
                await self.set_conversation_state(
                    user_id,
                    conversation_id,
                    compacted.messages,
                    compacted.summary,
                )
                return compacted.messages, compacted.summary

            if all_history:
                await self.set_conversation_state(
                    user_id,
                    conversation_id,
                    all_history,
                    persisted_summary or summary,
                )
                return all_history, persisted_summary or summary

        return history, summary
