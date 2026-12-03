# 0001. Architecture baseline

- Status: accepted
- Date: 2026-12-02

## Context

CosmicForge AI must serve Karryam, CF Meet, HealthNet, Central Admin, the CosmicForge Trading Bot and future products from one platform, on standard Linux VPS infrastructure, within 16 weeks.

## Decision

- One repository and one modular monolith (Python 3.12, FastAPI) with DBOS durable workflow workers. Products only consume it through the client SDK and the central API; central adapters call each product's existing APIs.
- PostgreSQL 16 with pgvector is the single source of truth, including workflow state. Valkey is cache and signalling only.
- Pydantic AI for agents; LiteLLM beneath the CosmicForge router; multi-provider failover from day 1 (commercial APIs, hosted open-weight endpoints, CPU models on the VPS; own GPU from week 5).
- Langfuse for AI tracing; Infisical for secrets.
- Trading runs in an isolated trading engine with a deterministic risk engine; no model call in the order path.

## Consequences

- DBOS must pass the week-1 proof of concept (survive a worker kill mid-step, wait for confirmation, never book twice). If it fails, the fallback is Celery with a PostgreSQL state machine, recorded in a new ADR.
- New infrastructure (Temporal, Kafka, a dedicated vector store, Kubernetes) is adopted only when a measured limit is reached.
