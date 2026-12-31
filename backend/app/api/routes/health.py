from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from core.database import engine
from core.logging import logger

h_router = APIRouter(prefix="/health")


async def _check_redis(request: Request) -> bool:
    redis_service = getattr(request.app.state, "redis_service", None)
    if redis_service is None:
        return False
    try:
        await redis_service.redis_client.ping()
        return True
    except Exception:
        logger.exception("Redis health check failed")
        return False


async def _check_postgres() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        logger.exception("Postgres health check failed")
        return False


async def _check_pinecone(request: Request) -> bool:
    vector_store = getattr(request.app.state, "vector_store_service", None)
    if vector_store is None:
        return False
    try:
        settings = getSettings()
        return await vector_store._client.has_index(settings.PINECONE_INDEX_NAME)
    except Exception:
        logger.exception("Pinecone health check failed")
        return False


async def _check_gemini() -> bool:
    settings = getSettings()
    try:
        return bool(settings.GEMINI_API)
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
                        "redis": False,
                        "postgres": False,
                        "pinecone": False,
                        "gemini": False,
                    }
                }
            }
        },
    },
)
async def root(request: Request):
    logger.debug("GET /health/ endpoint was hit")

    checks = {
        "redis": await _check_redis(request),
        "postgres": await _check_postgres(),
        "pinecone": await _check_pinecone(request),
        "gemini": await _check_gemini(),
    }

    healthy = all(checks.values())
    body = {"health": healthy, **checks}

    if not healthy:
        return JSONResponse(status_code=503, content=body)
    return body
