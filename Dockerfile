# API image.
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app

FROM base AS build
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev

FROM base AS runtime
RUN useradd --create-home --uid 10001 app
COPY --from=build /app /app
COPY alembic.ini ./
COPY migrations ./migrations
COPY configs ./configs
# Served at /demo in development only (staging); production never mounts it.
COPY examples ./examples
ENV PATH="/app/.venv/bin:$PATH"
USER app
EXPOSE 8000
CMD ["uvicorn", "cosmicforge_ai.main:app", "--host", "0.0.0.0", "--port", "8000"]
