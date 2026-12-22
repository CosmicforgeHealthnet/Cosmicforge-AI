install:
	uv sync

run:
	uv run uvicorn cosmicforge_ai.main:app --reload --host 0.0.0.0 --port 8000

worker:
	uv run python -m cosmicforge_ai.workers

sandbox:
	uv run uvicorn cosmicforge_ai.products.sandbox.mock_backend:app --port 8190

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

benchmark:
	uv run python -m cosmicforge_ai.models.benchmark $(ARGS)

benchmark-kaggle:
	uv run python -m cosmicforge_ai.models.benchmark.kaggle_job $(ARGS)

migrate:
	uv run alembic upgrade head

revision:
	uv run alembic revision --autogenerate -m "$(m)"

.PHONY: install run worker sandbox up down lint format test eval dataset knowledge train benchmark benchmark-kaggle migrate revision
