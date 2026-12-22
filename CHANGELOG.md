# Changelog

All notable changes to this project are recorded here.

## [Unreleased]

### Added
- Sandbox demo app at `/demo/sandbox.html` (development only): sign in as a sandbox user, chats, streamed answers with tool steps, confirmation cards, the live chat stream with action progress, and an event log. `/demo/guide.html` explains sessions, streaming, confirmation and connecting a product.
- Single-VPS deployment: production (`main`, https://ai.cosmicforgetech.com) and staging (`staging`, https://dev-ai.cosmicforgetech.com) side by side with one shared CPU model (`docker-compose.vps.yml`, `deployments/nginx/`).
- Sandbox evaluation suite (`benchmarks/sandbox/`, 34 cases, 38% Pidgin): rides, orders, clarification, refusals, out-of-scope and hidden instructions, with fixtures taken from the sandbox product itself. The benchmark's `assistant` task now uses `sandbox` + `safety` while the Karryam cases await review.
- Model benchmark on a free Kaggle GPU (`python -m cosmicforge_ai.models.benchmark.kaggle_job`, `make benchmark-kaggle`): private dataset and notebook, the laptop's exact model file (verified by SHA-256) and llama.cpp release; secrets, data and documents are never bundled.
- `CHAT_ROUTE_ORDER` (default `cpu,groq,openrouter`): signed-in chats ask our own model first, like the brain. `CPU_MODEL_TIMEOUT_SECONDS` (default 90) before the next route answers.
- Plainly broken model answers (unknown tool, arguments not a JSON object, empty reply) go to the next route and are recorded as `rejected` in usage.
- Milestone 25.1 ride scenario on the sandbox product: places, product-computed fares, ride booking with idempotency, read-back verification, status lookup and cancel (`products/sandbox/rides.py`, mock backend `/places`, `/rides…`, `/_control/surge`).
- Milestone 25.1 acceptance test (`tests/integration/test_milestone_25_1.py`): missing pickup asked for, mock quote, exact card, worker killed mid-booking, repeated confirmation without duplicates, all on the fallback model with the primary provider switched off.
- Live milestone check against real models: `examples/ride-milestone/check.py`.
- Model usage metering (`models/usage`, table `usage_records`): one record per model call (ok, failed, stopped) with product, user, chat, answer and action; measured or estimated tokens; list-price cost; written in the background so answers never wait.
- Model registry (`configs/models/registry.yaml`, `models/registry`): licence, data classes, training-use flag, price and certified tasks per model. The router skips models not allowed the data class, and uncertified models outside development.
- Budgets per provider (reroute) and per product (`429 PRODUCT_BUDGET_REACHED`), reported to HQ as `budget.reached` in the audit log.
- Usage reports: `GET /v1/admin/usage` (Central Admin, R0) and `GET /v1/usage` (a product's own usage, signed assertion).
- Model benchmark (`python -m cosmicforge_ai.models.benchmark`): every candidate on the same suites per task, latency p50/p95, tokens and cost per case, cheapest qualifying model per task; resumable; runs stored in `evaluation_runs` / `evaluation_results`.
- Streamed model calls ask providers for token counts.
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

- Durable writes, the week-1 gate (`core/orchestration`, `core/verification`,
  `tools/idempotency`, ADR 0002): confirmed actions run in a DBOS **worker**
  (`python -m cosmicforge_ai.workers`) and survive crashes. Every confirmation card has a
  workflow: it waits for the decision (and expires by itself), sends the write once
  (`sent_at` recorded first; a re-run after a crash reconciles instead of resending),
  verifies it by reading it back, and reconciles unclear outcomes through the product's
  status lookup for up to 24 hours. Gate passed with the real worker killed mid-step:
  one order, never resent (`tests/integration/test_dbos_gate.py`).
- Business workflow states of section 12.3 (`workflows` table) with one transition
  function, tested with property-based tests (`hypothesis`).
- Delegation vault (`security/authentication/delegation.py`): the user's product login handed
  to the worker encrypted (AES-256-GCM), per card, no longer than the login lasts.
- Inbound `Idempotency-Key` on `POST /v1/sessions` and `POST /v1/sessions/{id}/messages`:
  a retried request returns the first response.
- Write tools may declare `verify` and `status_lookup` (optional; existing tools unchanged).
- `sandbox` test product with write tools (place and cancel a test order) and a mock backend
  (`make sandbox`) that honours `Idempotency-Key`, offers a status lookup and can be made
  to hang or fail on purpose. Development and tests only.
- Migration `0005`: `workflows`, `idempotency_keys`, `tool_executions.sent_at`.
- `worker` and `sandbox-mock` compose services; `make worker`, `make sandbox`.

- Central Admin (`administration`, `/v1/admin`, ADR 0003): the platform's own HQ staff
  sign-in (Argon2id passwords, **mandatory TOTP MFA** with encrypted secrets and one-time
  recovery codes, opaque revocable sessions, 300-second step-up, lockout, rate limits),
  roles `viewer` / `operator` / `security_admin` / `owner`, HQ risk classes R0–R4, and
  two-person approvals (no self-approval; owner-only for owner access). First owner:
  `python -m cosmicforge_ai.administration create-owner`.
- Kill switches (spec 17.7, `security/kill_switches`): `platform`, `writes` (read-only
  mode), `product`, `provider`, `model`, `tool`, `agent`. Checked at sign-in, the public
  brain, card creation, Confirm, the worker before sending, the tool menu and the model
  router. A Valkey signal reaches every process at once; a ≤ 10 s cache is the fallback;
  fail closed. Turning one on is R2 (one person); off is R3 (a second person approves).
  Break-glass command line: `python -m cosmicforge_ai.security.kill_switches`.
- Append-only, hash-chained audit log (`security/auditing`): a database trigger refuses
  changes; `GET /v1/admin/audit/verify` detects tampering.
- `GET /v1/status?product=`: available, read_only, paused or unavailable (no sign-in).
- Migration `0006`: kill switches, audit log, staff accounts, MFA, recovery codes, sessions,
  challenges, approval requests.
- Runbook: `docs/security/kill-switch-procedure.md`.

- Streaming (PDR C02, spec 10.4): sending a message streams the answer as Server-Sent
  Events by default (`message.started`, `tool.*`, `message.delta`, `confirmation.required`,
  `message.completed` / `error`); `Accept: application/json` still returns one JSON reply.
  Answers run in the background, so a dropped connection loses nothing.
  `GET /v1/sessions/{id}/stream` replays from `Last-Event-ID` (events kept 24 h in
  `stream_events`, numbered per chat with no gaps) and stays open for live events, with a
  Valkey bell and 15-second heartbeats. Resending with the same `Idempotency-Key` replays the
  answer instead of asking twice. The worker streams action progress (`workflow.progress`,
  `workflow.completed`, `workflow.failed`, `confirmation.expired`) to the chat the card came
  from.
- Model streaming (`models/gateway`, `models/providers`): providers stream text and fragmented
  tool calls; `FailoverModel.stream` switches routes invisibly, continuing a reply that a
  failing route left half-written.
- The public brain streams too (`POST /v1/brain/messages`), with nothing stored.
- Test page for the public brain: `examples/brain-chat`, served at `/demo` in development.
- Guides: `docs/api/streaming.md` (apps), `docs/core/streaming.md` (server). Migration `0007`:
  `stream_events`, `confirmations.session_id`.

### Changed
- The Kaggle CLI helpers moved to `infrastructure/kaggle`, shared by training and the benchmark.
- `POST /v1/sessions/{id}/messages` and `POST /v1/brain/messages` stream by default; send
  `Accept: application/json` for the previous JSON reply. Replies now include `turn_id`.
- Confirm hands the action to the worker and waits up to `CONFIRM_WAIT_SECONDS` (25 s);
  `execution.status` can now also be `executing` (poll the card).
- Signing in with the user's own product token plus `X-CF-Product` is now legacy: on in
  development and CI only (`LEGACY_PRODUCT_HEADER_AUTH`), off in staging and production.
- Staging and production need `ASSISTANT_TOKEN_SIGNING_KEY` (the API refuses to start without it).

### Fixed
- Failed model calls are no longer charged a cost in usage records.
- `models/` in `.gitignore` also excluded the `models` source packages and `configs/models/`.
