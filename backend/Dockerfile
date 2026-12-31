# syntax=docker/dockerfile:1
# BuildKit required for cache mounts (DOCKER_BUILDKIT=1 or Docker Desktop default).

FROM python:3.14-slim AS builder

WORKDIR /app

# Reuse official uv binary — avoids pip download on every cold build.
COPY --from=ghcr.io/astral-sh/uv:0.7 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

# Layer 1: deps — only rebuilds when lock/manifest change.
COPY app/pyproject.toml app/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Layer 2: project — rebuilds on code changes; deps stay cached above.
COPY app/ ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

FROM python:3.14-slim AS runtime

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    # Run as a non-root user for least privilege.
    && groupadd -r appuser && useradd -r -g appuser appuser \
    && mkdir -p /app/logs && chown -R appuser:appuser /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=builder /app /app

# The ONNX embedding model is expected at runtime (mounted or self-healed by
# EmbeddingService). It is deliberately NOT downloaded here: that build-time
# download had no checksum and is an unauthenticated supply-chain path.

EXPOSE 8000

USER appuser

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
