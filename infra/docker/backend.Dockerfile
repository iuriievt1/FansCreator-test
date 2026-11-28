FROM ghcr.io/astral-sh/uv:0.13.1 AS uv

FROM python:3.12-slim AS runtime
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/srv \
    PYTHONUNBUFFERED=1
WORKDIR /srv
RUN useradd --uid 10001 --no-create-home service \
    && mkdir -p /data/uploads \
    && chown service /data/uploads

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY alembic.ini ./
COPY migrations ./migrations
COPY scripts ./scripts
COPY app ./app
USER service
EXPOSE 8000

FROM runtime AS test
USER root
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen
COPY tests ./tests
USER service
CMD ["pytest", "-p", "no:cacheprovider"]
