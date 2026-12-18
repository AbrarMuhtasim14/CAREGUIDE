FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    XDG_DATA_HOME=/tmp/.local/share \
    XDG_CONFIG_HOME=/tmp/.config \
    XDG_CACHE_HOME=/tmp/.cache \
    CREWAI_DISABLE_TELEMETRY=true \
    OTEL_SDK_DISABLED=true

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY scripts ./scripts
COPY data/contracts ./data/contracts
COPY data/sample_invoices ./data/sample_invoices

RUN mkdir -p /app/data/uploads

ENV PYTHONPATH=/app/src
EXPOSE 8000

CMD ["sh", "-c", "uv run uvicorn p2p_flow.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
