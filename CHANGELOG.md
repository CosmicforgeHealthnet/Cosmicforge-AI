# Changelog

All notable changes to this project are recorded here.

## [Unreleased]

### Added
- Repository structure for the complete platform as defined in the System Architecture and Technology Specification v2.0 (end state at week 16).
- Project configuration: `pyproject.toml`, Docker, Compose, Alembic, CI, pre-commit.
- FastAPI application factory with liveness and readiness endpoints.
- Configuration for all 24 agents (status: planned).
- Master PDR v3.0 and Development Specification v2.0 in `docs/requirements/`.
- API startup: database and Valkey connections, readiness checks, request ids and JSON logs.
- Karryam (KarryGo) integration: shared product HTTP client (timeouts, read retries, error
  mapping, unknown-outcome detection) and login check against KarryGo `/me`.
- Tool registry with read and write tools; Karryam tools for place lookup (Google Places),
  truck availability, fares, bookings, driver location, wallet balance, booking, cancelling
  and support complaints.
- Confirmation cards with binding hash, single execution per card, re-check of live facts on
  confirm, reconciliation of unclear writes, and spending limits (`confirmations` and
  `tool_executions` tables, migration `0001`).
- `/v1/tools` and `/v1/confirmations` API with Swagger docs, the generated contract
  `contracts/openapi/openapi.json` (checked in CI) and the app guide `docs/api/README.md`.
- CI runs PostgreSQL, checks migrations and runs the database tests.

### Fixed
- `models/` in `.gitignore` also excluded the `models` source packages and `configs/models/`.
