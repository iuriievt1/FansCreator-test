FROM ghcr.io/astral-sh/uv:0.13.1 AS uv

FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/srv \
    PYTHONUNBUFFERED=1 \
    MODEL_DIR=/models \
    HF_HUB_DISABLE_TELEMETRY=1
WORKDIR /srv
RUN useradd --uid 10001 --no-create-home service

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY app/__init__.py app/config.py app/download.py ./app/
RUN python -m app.download && chown -R service /models
COPY app ./app
ENV HF_HUB_OFFLINE=1
USER service
EXPOSE 8002
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8002"]
