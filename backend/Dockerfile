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

# Ensure verified ONNX model weights and tokenizer are present (replace LFS pointers if needed)
RUN python -c " \
import hashlib, os, tempfile, urllib.request; \
files = [ \
    ('models/onnx/baai-bge-small/model.onnx', 'https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/main/onnx/model.onnx', 'af4928a9b98be756aab9ee173511e4ed6c30a4a16b310687cf0901352fbfb13d'), \
    ('models/onnx/baai-bge-small/tokenizer.json', 'https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/main/tokenizer.json', 'fdc154bbab2030fc5268e7e765203efd3253e38ac176aca0ddf87c0ab78c306a'), \
]; \
sha = lambda p: hashlib.sha256(open(p, 'rb').read()).hexdigest(); \
os.makedirs('models/onnx/baai-bge-small', exist_ok=True); \
for path, url, expected in files: \
    if not os.path.exists(path) or sha(path) != expected: \
        print(f'Downloading verified {path}...'); \
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path)); \
        os.close(fd); \
        urllib.request.urlretrieve(url, tmp); \
        actual = sha(tmp); \
        assert actual == expected, f'Checksum mismatch for {path}: {actual} != {expected}'; \
        os.replace(tmp, path)"

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

FROM python:3.14-slim AS runtime

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && addgroup --system app \
    && adduser --system --ingroup app --home /app app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --from=builder --chown=app:app /app/alembic /app/alembic
COPY --from=builder --chown=app:app /app/alembic.ini /app/alembic.ini
COPY --from=builder --chown=app:app /app/api /app/api
COPY --from=builder --chown=app:app /app/auth /app/auth
COPY --from=builder --chown=app:app /app/core /app/core
COPY --from=builder --chown=app:app /app/models /app/models
COPY --from=builder --chown=app:app /app/schemas /app/schemas
COPY --from=builder --chown=app:app /app/services /app/services
COPY --from=builder --chown=app:app /app/main.py /app/main.py
COPY --from=builder --chown=app:app /app/seed.py /app/seed.py
COPY --from=builder --chown=app:app /app/pyproject.toml /app/pyproject.toml

RUN mkdir -p /app/logs /app/uploads_staging \
    && chown -R app:app /app/logs /app/uploads_staging

USER app

EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
