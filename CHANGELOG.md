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

- Offline evaluation harness (`learning/evaluation`, C22): runs any model route on frozen
  suites through the production tool-calling loop with scripted tools (writes never
  execute), scores calls, arguments and replies deterministically, checks thresholds
  from `configs/evaluations/` and writes JSON and Markdown reports (`make eval`).
- First evaluation suites in `benchmarks/` (all `review: draft`): `karryam` (51 cases,
  33% Pidgin), `safety` (10 prompt-injection and invented-data cases) and `general`
  (32 reasoning and knowledge cases, no tools).
- `products/catalog.py`: one list of every product's tools, used by the API and the harness.

- Training-data builder (`data/datasets`, C18): scenario sets draft requests with known
  answers and varied facts, the teacher (Groq gpt-oss-120b) answers through the
  production loop with scripted tools, and only code-verified answers are kept
  (no invented amounts, no malformed calls, eligible teacher). Evaluation cases are
  kept out (0.9 similarity). Resumable; writes chat-format JSONL, a manifest and a
  summary (`make dataset`). Scenario sets: `karryam` (20 scenarios, English and
  Pidgin) and `general` (arithmetic and reasoning).
- Teacher eligibility list (`learning/teacher_student`, C19).
- Evaluation replies are compared in plain characters (look-alike hyphens and spaces).

- Kaggle fine-tuning (`learning/training`, C20): `prepare` checks and merges datasets
  (eligible teacher, synthetic data class, unchanged files, valid examples) into a
  private Kaggle dataset and notebook with lineage; the notebook script trains a LoRA
  adapter with Unsloth on assistant turns only, checkpoints, stops before the session
  limit, samples, exports a Q4_K_M GGUF and writes `report.json`. `upload`, `push`,
  `status` and `download` drive the Kaggle CLI (`make train`).

- Public brain `POST /v1/brain/messages` (C01): anyone can ask anything without signing
  in. Stateless (the caller sends recent history; nothing is stored), no tools, public
  knowledge only. Own model first (`BRAIN_ROUTE_ORDER`, default `cpu,groq,openrouter`).
  Rate limited per caller in Valkey (`security/abuse`; IPs are hashed; fails open).
- Knowledge base (`knowledge/`, C13): collections in `configs/knowledge/collections.yaml`,
  Markdown/text ingestion with heading-aware chunking, hybrid search (PostgreSQL
  full-text + pgvector, merged by reciprocal rank; keyword-only without an embedding
  route), scoped by tenant, data class (`policy.allowed`) and product
  (`python -m cosmicforge_ai.knowledge`, `make knowledge`).
- Chat history like a chat app (`gateway/sessions`, C02/C15): every chat is kept per user
  and product; `GET /v1/sessions` lists chats (newest first, titled from the first
  message), `PATCH` renames, `DELETE` removes one or all. Continuing an old chat is
  sending to its `session_id`.
- Recall of earlier chats: before each answer, what the user said in their other chats in
  the same app is searched (full-text) and given to the model with the answer it got then.
  Never across users or apps, never after deletion, never in health apps
  (`policy` `CHAT_RECALL`).
- Look up first, then answer (`core/intelligence/grounding.py`): before every answer the
  user's earlier chats and the knowledge they may see are searched and given to the model
  as marked data with source ids (`c1`, `k1`); replies return `sources`. If the search
  fails, the model is told it can't check rather than guess.
- Embedding route (`EMBEDDING_BASE_URL`, any OpenAI-compatible `/embeddings`).
- Migration `0003`: pgvector extension, `knowledge_documents`, `knowledge_chunks`, chat
  titles and full-text search on chat messages.
- `rag` evaluation suite (13 cases): grounded answers, citations, earlier chats,
  "I don't know", search failure and instructions hidden in passages.

- Central authentication for the assistant API (`security/authentication`, C09/C29): the
  assistant knows which product and which user from one token. A product's backend calls
  `POST /v1/auth/token` with a 60-second Ed25519-signed service assertion (single use) and
  the user's own login; the platform checks the product's registered key, that the
  product is switched on, asks the product who the user is and whether their role is
  served, and returns a 5-minute assistant token bound to that product and user (never
  longer than the user's own login). The user's login is kept only server-side in Valkey
  for that time; `DELETE /v1/auth/token` signs out at once. Product and user come from the
  token, never from a header. Fails closed when keys, the replay store or status can't be read.
- Product registry (`products/registry`, `configs/products/*.yaml`, migration `0004`):
  reviewed product settings in YAML; status and public keys in the database. Command line:
  `python -m cosmicforge_ai.products.registry` (list, add, pause, resume, keys, add-key,
  revoke-key; `dev-setup` and `dev-assertion` in development only).
- Product kill switch (`security/kill_switches`): a paused product gets `503 PRODUCT_PAUSED`
  for new and existing tokens within 10 seconds (`KILL_SWITCH_CACHE_SECONDS`).
- `sandbox` product (development and CI only) to test sign-in, chats and knowledge without a
  product backend.
- Guide for product teams: `docs/integration/product-onboarding.md` (key pair, the
  `/ai-token` endpoint with Python and Node examples, the five capabilities, the app side).

### Changed
- Signing in with the user's own product token plus `X-CF-Product` is now legacy: on in
  development and CI only (`LEGACY_PRODUCT_HEADER_AUTH`), off in staging and production.
- Staging and production need `ASSISTANT_TOKEN_SIGNING_KEY` (the API refuses to start without it).

### Fixed
- `models/` in `.gitignore` also excluded the `models` source packages and `configs/models/`.
