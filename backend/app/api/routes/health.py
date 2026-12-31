import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from core.database import SessionLocal
from core.logging import logger

h_router = APIRouter(prefix="/health")

_CHECK_TIMEOUT_SECONDS = 3.0


async def _check_redis(request: Request) -> bool:
    redis_service = getattr(request.app.state, "redis_service", None)
    if redis_service is None:
        return False
    try:
        await asyncio.wait_for(
            redis_service.redis_client.ping(), timeout=_CHECK_TIMEOUT_SECONDS
        )
        return True
    except Exception:
        logger.exception("Redis health check failed")
        return False


async def _check_postgres() -> bool:
    try:
        async def _ping_db() -> None:
            async with SessionLocal() as db:
                await db.execute(text("SELECT 1"))

        await asyncio.wait_for(_ping_db(), timeout=_CHECK_TIMEOUT_SECONDS)
        return True
    except Exception:
        logger.exception("Postgres health check failed")
        return False


async def _check_pinecone(request: Request) -> bool:
    vector_store = getattr(request.app.state, "vector_store_service", None)
    if vector_store is None:
        return False
    try:
        return bool(
            await asyncio.wait_for(
                vector_store.health_check(), timeout=_CHECK_TIMEOUT_SECONDS
            )
        )
    except Exception:
        logger.exception("Pinecone health check failed")
        return False


async def _check_gemini(request: Request) -> bool:
    gemini_service = getattr(request.app.state, "gemini_service", None)
    if gemini_service is None:
        return False
    try:
        return bool(
            await asyncio.wait_for(
                gemini_service.health_check(), timeout=_CHECK_TIMEOUT_SECONDS
            )
        )
    except Exception:
        logger.exception("Gemini health check failed")
        return False


@h_router.get(
    "/",
    responses={
        200: {
            "content": {
                "application/json": {
                    "example": {
                        "health": True,
                        "redis": True,
                        "postgres": True,
                        "pinecone": True,
                        "gemini": True,
                    }
                }
            }
        },
        503: {
            "content": {
                "application/json": {
                    "example": {
                        "health": False,
                        "redis": True,
                        "postgres": False,
                        "pinecone": True,
                        "gemini": True,
                    }
                }
            }
        },
    },
)
async def root(request: Request):
    redis_ok, postgres_ok, pinecone_ok, gemini_ok = await asyncio.gather(
        _check_redis(request),
        _check_postgres(),
        _check_pinecone(request),
        _check_gemini(request),
    )
    all_ok = redis_ok and postgres_ok and pinecone_ok and gemini_ok
    body = {
        "health": all_ok,
        "redis": redis_ok,
        "postgres": postgres_ok,
        "pinecone": pinecone_ok,
        "gemini": gemini_ok,
    }
    if not all_ok:
        return JSONResponse(status_code=503, content=body)
    return body
