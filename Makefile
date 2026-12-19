install:
	uv sync

run:
	uv run uvicorn cosmicforge_ai.main:app --reload --host 0.0.0.0 --port 8000

up:
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres valkey

down:
	docker compose down

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests
	uv run pyright

format:
	uv run ruff check --fix src tests
	uv run ruff format src tests

test:
	uv run pytest --cov

eval:
	uv run python -m cosmicforge_ai.learning.evaluation $(ARGS)

dataset:
	uv run python -m cosmicforge_ai.data.datasets $(ARGS)

knowledge:
	uv run python -m cosmicforge_ai.knowledge $(ARGS)

train:
	uv run python -m cosmicforge_ai.learning.training $(ARGS)

migrate:
	uv run alembic upgrade head

revision:
	uv run alembic revision --autogenerate -m "$(m)"

.PHONY: install run up down lint format test eval dataset knowledge train migrate revision
