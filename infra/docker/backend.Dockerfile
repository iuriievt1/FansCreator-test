FROM ghcr.io/astral-sh/uv:0.13.1 AS uv

FROM python:3.12.16-slim AS runtime
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/srv \
    PYTHONUNBUFFERED=1 \
    UPLOAD_DIR=/data/uploads
WORKDIR /srv
RUN useradd --uid 10001 --no-create-home service \
    && mkdir -p "$UPLOAD_DIR" \
    && chown service "$UPLOAD_DIR"

COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev
COPY alembic.ini ./
COPY migrations ./migrations
COPY scripts ./scripts
COPY app ./app
USER service
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS test
USER root
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen
COPY tests ./tests
USER service
CMD ["pytest", "-p", "no:cacheprovider"]
