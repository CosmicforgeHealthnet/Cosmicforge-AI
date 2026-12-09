# CosmicForge AI

CosmicForge AI is the central artificial intelligence platform for the CosmicForge ecosystem. All AI code is built here, in this one repository. Karryam, CF Meet, HealthNet, Central Admin, the CosmicForge Trading Bot and future products (Real Estate, Cloud and others) only consume it: their apps embed the client SDK, and this platform calls each product's existing APIs through central adapters.

| | |
| --- | --- |
| Language and framework | Python 3.12, FastAPI, Pydantic v2 |
| Architecture | Modular monolith with DBOS durable workflow workers |
| Data | PostgreSQL 16 + pgvector (single source of truth), S3-compatible object storage, Valkey cache |
| Intelligence | Pydantic AI agents, LiteLLM beneath the CosmicForge router, multi-provider failover from day 1, open-source models on CPU (day 1) and GPU (week 5) |
| Scope | 30 functional modules (C01–C30), 24 agents, delivered in 16 weeks |

## Documents

- [`docs/requirements/`](docs/requirements/): CosmicForge AI Master PDR v3.0 and the System Architecture and Technology Specification v2.0 (the development specification).
- [`docs/architecture/REPO_STRUCTURE.md`](docs/architecture/REPO_STRUCTURE.md): the annotated map of this repository, with the week in which each folder is built.
- [`AGENTS.md`](AGENTS.md): ownership and engineering rules every contributor and coding assistant must follow.

## Repository layout

Only folders with working code exist. [`docs/architecture/REPO_STRUCTURE.md`](docs/architecture/REPO_STRUCTURE.md)
is the target layout; each folder is created when its work starts.

```
src/cosmicforge_ai/
  gateway/            the HTTP API: /v1/sessions (the assistant), /v1/confirmations, /health
  core/intelligence/  understanding and the tool-calling loop (the model proposes, code decides)
  models/             model gateway, routes (Groq, llama.cpp, OpenRouter) and failover
  tools/              tool registry, confirmation cards, verified execution
  products/karryam/   thin adapters to the KarryGo services
  security/  policy/  authentication, spending limits, what data may go where
  prompts/            versioned assistant prompts
  database/  shared/  infrastructure/  observability/  research/
configs/agents/       agent configuration (Karryam)
contracts/openapi/    the generated API contract (CI checks it is current)
migrations/           Alembic database migrations
tests/                unit, integration and contract tests
docs/                 API guide, architecture, ADRs, requirements, traceability
```

## Getting started

Requirements: Docker with Compose, and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env   # then set GROQ_API_KEY (free key: console.groq.com)
make install        # uv sync
make up             # PostgreSQL (pgvector) and Valkey
make run            # API on http://localhost:8000
make test
```

`GET /health/live` returns the application status. API documentation is served at `/docs`;
the guide for product apps is [`docs/api/README.md`](docs/api/README.md).

## Delivery plan

| Week | Milestone |
| --- | --- |
| 2 | Foundation: mock Karryam booking end to end, failover to a second model provider, kill switch, evaluation harness |
| 6 | Karryam pilot live |
| 10 | Core coverage: all Karryam roles, CF Meet, HQ reporting, cross-product, automations, markets agent and backtesting, production standby |
| 14 | HealthNet, voice, proactive notifications, research, forecasting, Trading Bot in limited live trading, first fine-tuned model |
| 16 | All 30 modules and 24 agents certified |

## License

Proprietary. Copyright © 2026 CosmicForge Tech Limited. All rights reserved.
