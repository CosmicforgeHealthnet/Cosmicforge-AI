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

### Fixed
- `models/` in `.gitignore` also excluded the `models` source packages and `configs/models/`.
