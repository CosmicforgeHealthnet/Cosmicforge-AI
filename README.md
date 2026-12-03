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

```
src/cosmicforge_ai/   runtime code: gateway, core, agents, models, tools, products,
                      markets, trading, identity, security, policy, data, knowledge,
                      memory, learning, automation, analytics, administration, …
contracts/            generated OpenAPI, event and card schemas, tool manifests
configs/              agents (YAML), models, routing, providers, products, policy, budgets
benchmarks/           evaluation and safety suites
tests/                unit, state machine, integration, contracts, security, resilience, …
sdks/                 client SDKs that products embed
migrations/           Alembic database migrations
deployments/          Docker, Compose, Nginx, Terraform, environments
monitoring/           Prometheus, Grafana, Loki, OpenTelemetry, Langfuse, DCGM
scripts/              operator scripts: bootstrap, database, backup, GPU, data, release
docs/                 requirements, architecture, ADRs, runbooks, traceability
```

Each folder carries a short description of its purpose and the delivery weeks in which it is built. Folders for work planned after week 16 (new product onboarding, live meeting assistance, telephony, distillation and reinforcement learning, video, knowledge graph, Go and Rust SDKs, Kubernetes) are added when that work starts.

## Getting started

Requirements: Docker with Compose, and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env
make install        # uv sync
make up             # PostgreSQL (pgvector) and Valkey
make run            # API on http://localhost:8000
make test
```

`GET /health/live` returns the application status. API documentation is served at `/docs`.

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
